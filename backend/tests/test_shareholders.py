# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""股东主数据：CRUD、单一老板唯一性、税务域单向同步、老板名解析分层。

锁定四条口径：
1. 股东可多个，「经营者（老板）」单一——设新老板同事务清旧标记（部分唯一索引兜底）；
2. 垫付识别的老板姓名权威来源是股东档案，员工档案 is_owner 只是 fallback；
3. ``shareholder_personal:<姓名>`` 按姓名建往来档案，不被分类旁路抢进 P-BOSS 单桶；
4. 员工域同步（syncEmployeeOwner）只在用户显式勾选时单向写 employees.is_owner。
"""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import select

from core.errors import AccountingError
from db.models import Shareholder
from db.session import session_scope
from services.accounting_core_service import ensure_tenant
from services.auxiliary_service import resolve_entry_person
from services.shareholder_service import (
    create_shareholder,
    deactivate_shareholder,
    delete_shareholder,
    ensure_shareholder_from_owner,
    get_boss_person_name,
    import_owners,
    list_shareholders,
    update_shareholder,
)


async def _ensure_tables() -> None:
    from db.base import Base
    import db.models  # noqa: F401
    from db.session import get_engine

    engine = get_engine()
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)


async def _setup_company(company_id: str) -> None:
    await _ensure_tables()
    async with session_scope() as session:
        await ensure_tenant(session, company_id, "owner-1")


async def _insert_owner_employee(company_id: str, name: str) -> None:
    from datetime import datetime, timezone

    from db.models import Employee
    from db.session import session_scope

    now = datetime.now(timezone.utc).isoformat()
    async with session_scope() as session:
        session.add(Employee(
            id=f"emp-{company_id}-{abs(hash(name)) % 10**8}",
            company_id=company_id,
            name=name,
            department="",
            is_owner=1,
            hire_date="2026-01-01",
            created_at=now,
            updated_at=now,
        ))


async def _get_employee_is_owner(company_id: str, name: str) -> int:
    from db.models import Employee
    from db.session import session_scope

    async with session_scope() as session:
        row = (
            await session.execute(
                select(Employee.is_owner).where(
                    Employee.company_id == company_id, Employee.name == name
                )
            )
        ).scalar_one_or_none()
    return int(row or 0)


# ── CRUD 与单一老板 ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_shareholder_crud_and_duplicate_name():
    company_id = "c-sh-crud"
    await _setup_company(company_id)

    created = await create_shareholder(company_id, {
        "name": "杨云飞",
        "entityType": "natural",
        "subscribedCapital": "500000",
        "capitalRatio": "60%",
        "taxId": "3301...",
        "note": "创始人",
    })
    assert created["isController"] is False
    assert created["subscribedCapital"] == "500000.00"

    with pytest.raises(AccountingError) as exc:
        await create_shareholder(company_id, {"name": "杨云飞"})
    assert exc.value.code == "DUPLICATE_SHAREHOLDER"

    with pytest.raises(AccountingError) as exc:
        await create_shareholder(company_id, {"name": "  "})
    assert exc.value.code == "INVALID_SHAREHOLDER_NAME"

    rows = (await list_shareholders(company_id))["items"]
    assert [row["name"] for row in rows] == ["杨云飞"]


@pytest.mark.asyncio
async def test_controller_flag_is_single_per_company():
    """设新老板同事务清旧标记：任何时点最多一位经营者（索引兜底 + 业务层保证）。"""
    company_id = "c-sh-controller"
    await _setup_company(company_id)

    boss_a = await create_shareholder(company_id, {"name": "杨云飞", "isController": True})
    await create_shareholder(company_id, {"name": "李四"})
    boss_b = await create_shareholder(company_id, {"name": "王五", "isController": True})

    rows = {row["id"]: row for row in (await list_shareholders(company_id))["items"]}
    assert rows[boss_a["id"]]["isController"] is False
    assert rows[boss_b["id"]]["isController"] is True

    # 取消唯一老板后再设新老板：不冲突
    await update_shareholder(company_id, boss_b["id"], {"isController": False})
    boss_c = await create_shareholder(company_id, {"name": "赵六", "isController": True})
    rows = {row["id"]: row for row in (await list_shareholders(company_id))["items"]}
    assert rows[boss_c["id"]]["isController"] is True
    assert rows[boss_b["id"]]["isController"] is False

    updated = await update_shareholder(company_id, boss_c["id"], {"capitalRatio": "80%", "note": "实控人"})
    assert updated["capitalRatio"] == "80%"

    deactivated = await deactivate_shareholder(company_id, boss_c["id"])
    assert deactivated["isActive"] is False
    assert deactivated["isController"] is False

    deleted = await delete_shareholder(company_id, boss_a["id"])
    assert deleted["deleted"] is True
    with pytest.raises(AccountingError):
        await delete_shareholder(company_id, "sh-not-exist")


# ── 老板名解析分层 ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_boss_name_prefers_shareholder_master_data():
    """股东档案经营者优先；无股东档案时退到员工档案 is_owner。"""
    company_id = "c-sh-boss-name"
    await _setup_company(company_id)
    await _insert_owner_employee(company_id, "杨云飞")

    async with session_scope() as session:
        assert await get_boss_person_name(session, company_id) is None

    # 员工域 fallback：老板名解析走 resolve_entry_person（P-BOSS 档案名 = 员工业主）
    async with session_scope() as session:
        person = await resolve_entry_person(
            session, company_id, payer="boss_personal", user_id="owner-1"
        )
    assert person is not None and person["name"] == "杨云飞"

    # 股东档案接管后：P-BOSS 档案名跟随股东经营者
    await create_shareholder(company_id, {"name": "王五", "isController": True})
    async with session_scope() as session:
        assert await get_boss_person_name(session, company_id) == "王五"
        person = await resolve_entry_person(
            session, company_id, payer="boss_personal", user_id="owner-1"
        )
    assert person["name"] == "王五"


@pytest.mark.asyncio
async def test_shareholder_named_payer_gets_own_partner_not_p_boss():
    """非老板股东以 shareholder_personal:姓名 结算：挂本人档案，不被分类抢进 P-BOSS。"""
    company_id = "c-sh-named-payer"
    await _setup_company(company_id)
    await create_shareholder(company_id, {"name": "杨云飞", "isController": True})
    await create_shareholder(company_id, {"name": "李四"})

    async with session_scope() as session:
        person = await resolve_entry_person(
            session,
            company_id,
            payer="shareholder_personal:李四",
            category="股东垫付报销",
            user_id="owner-1",
        )
    assert person is not None
    assert person["name"] == "李四"

    # 裁员场景对照：老板仍走 P-BOSS
    async with session_scope() as session:
        boss = await resolve_entry_person(
            session,
            company_id,
            payer="boss_personal",
            category="股东垫付报销",
            user_id="owner-1",
        )
    assert boss["name"] == "杨云飞"


# ── 员工「是老板」→ 股东页便捷联动 ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_ensure_shareholder_from_owner_creates_controller_once():
    """员工勾业主后股东页要有同名档案；首个业主成为老板，后来者不抢标记。"""
    company_id = "c-sh-from-owner"
    await _setup_company(company_id)

    first = await ensure_shareholder_from_owner(company_id, "杨云飞")
    assert first is not None and first["created"] is True
    assert first["name"] == "杨云飞" and first["isController"] is True

    # 幂等：同名再调不重复建
    again = await ensure_shareholder_from_owner(company_id, "杨云飞")
    assert again["created"] is False
    assert again["id"] == first["id"]

    # 第二位业主：补档案但不抢单一老板标记
    second = await ensure_shareholder_from_owner(company_id, "李四")
    assert second["created"] is True
    assert second["isController"] is False
    rows = {row["name"]: row for row in (await list_shareholders(company_id))["items"]}
    assert rows["杨云飞"]["isController"] is True
    assert rows["李四"]["isController"] is False


@pytest.mark.asyncio
async def test_import_owners_backfills_existing_owner_employees():
    """存量修复入口：把员工档案里在职业主导入股东页，幂等。"""
    from datetime import datetime, timezone

    from db.models import Employee
    from db.session import session_scope

    company_id = "c-sh-import-owners"
    await _setup_company(company_id)
    await _insert_owner_employee(company_id, "杨云飞")
    # 非业主员工不应被导入
    now = datetime.now(timezone.utc).isoformat()
    async with session_scope() as session:
        session.add(Employee(
            id="emp-plain", company_id=company_id, name="王五", department="",
            is_owner=0, hire_date="2026-01-01", created_at=now, updated_at=now,
        ))

    result = await import_owners(company_id)
    assert result["created"] == ["杨云飞"]
    assert result["total"] == 1

    # 再导一次：已存在，不重复
    again = await import_owners(company_id)
    assert again["created"] == []
    assert again["existed"] == ["杨云飞"]

    rows = (await list_shareholders(company_id))["items"]
    assert [row["name"] for row in rows] == ["杨云飞"]
    assert rows[0]["isController"] is True


# ── 税务域单向同步 ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_sync_employee_owner_writes_tax_domain():
    company_id = "c-sh-sync"
    await _setup_company(company_id)
    await _insert_owner_employee(company_id, "李四")

    created = await create_shareholder(company_id, {
        "name": "李四",
        "isController": True,
        "syncEmployeeOwner": True,
    })
    assert created.get("employeeOwnerSynced") is True
    assert await _get_employee_is_owner(company_id, "李四") == 1

    # 无同名在职员工：不阻断保存，只提示未同步
    created2 = await create_shareholder(company_id, {
        "name": "王五",
        "isController": False,
        "syncEmployeeOwner": True,
    })
    assert created2.get("employeeOwnerSynced") is False

    # 取消经营者 + 显式同步 → 员工 is_owner 归零
    await update_shareholder(company_id, created["id"], {
        "isController": False,
        "syncEmployeeOwner": True,
    })
    assert await _get_employee_is_owner(company_id, "李四") == 0


# ── 迁移回填（直接调用迁移模块的回填函数，幂等） ─────────────────────────────


def _load_migration_module():
    path = Path(__file__).resolve().parent.parent / "alembic" / "versions" / "a1b3c5d7e9f1_shareholders_master.py"
    spec = importlib.util.spec_from_file_location("shareholders_master_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.asyncio
async def test_migration_backfill_is_idempotent():
    company_id = "c-sh-backfill"
    await _setup_company(company_id)
    await _insert_owner_employee(company_id, "杨云飞")
    # 对照公司：没有业主员工，不应被回填
    other_id = "c-sh-backfill-empty"
    await _setup_company(other_id)
    await _insert_owner_employee(other_id, "")  # 空姓名行，回填必须跳过
    # 第三个公司：与第一个公司老板同名——回填 id 必须按「公司:姓名」生成，
    # 否则两家公司的同名老板会撞主键（全量 pytest 曾实测 UNIQUE constraint failed）
    twin_id = "c-sh-backfill-twin"
    await _setup_company(twin_id)
    await _insert_owner_employee(twin_id, "杨云飞")

    from types import SimpleNamespace

    from sqlalchemy import create_engine

    from db.session import database_url, get_engine

    migration = _load_migration_module()
    get_engine()  # 确保测试库已按 DATABASE_URL 初始化

    async def _run_backfill() -> None:
        # 回填是纯同步 SQL（bind 上执行）；AsyncConnection 不支持 inspect，
        # 用同一 SQLite 文件的同步连接作为 alembic bind。真实迁移由 alembic
        # 管理事务提交；测试里的裸连接要自己 commit。
        sync_url = database_url().replace("sqlite+aiosqlite", "sqlite")
        sync_engine = create_engine(sync_url)
        try:
            with sync_engine.connect() as conn:
                original_op = migration.op
                try:
                    migration.op = SimpleNamespace(get_bind=lambda: conn)
                    migration._backfill_from_owner_employees()
                    conn.commit()
                finally:
                    migration.op = original_op
        finally:
            sync_engine.dispose()

    await _run_backfill()

    async with session_scope() as session:
        rows = (
            await session.execute(
                select(Shareholder).where(Shareholder.company_id == company_id)
            )
        ).scalars().all()
        twin_rows = (
            await session.execute(
                select(Shareholder).where(Shareholder.company_id == twin_id)
            )
        ).scalars().all()
    assert len(rows) == 1
    assert rows[0].name == "杨云飞"
    assert bool(rows[0].is_controller) is True
    # 同名老板分属两家公司：各自一行、id 不冲突
    assert len(twin_rows) == 1
    assert twin_rows[0].name == "杨云飞"
    assert twin_rows[0].id != rows[0].id

    # 重跑：公司已有股东行 → 整体跳过，不产生重复
    await _run_backfill()
    async with session_scope() as session:
        count = len((
            await session.execute(
                select(Shareholder).where(Shareholder.company_id == company_id)
            )
        ).scalars().all())
    assert count == 1

    # 空姓名公司：始终无股东行
    async with session_scope() as session:
        other_rows = (
            await session.execute(
                select(Shareholder).where(Shareholder.company_id == other_id)
            )
        ).scalars().all()
    assert other_rows == []
