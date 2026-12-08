# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""主体永久删除（purge）：清空该主体下全部业务数据，不可恢复。

设计要点：
- 只允许主体所有者删除，且必须精确输入主体名称；
- 正在使用中的主体不允许删除（前端先切换）；
- 按「先子表后父表」顺序清理，兼容 PG 的 RESTRICT 外键；
- 表清单按 `company_id` 列动态发现，新增业务表无需改这里；
- PostgreSQL 的不可变触发器通过会话级 GUC `solobooks.allow_tenant_purge`
  受控放行（见迁移 c1d3e5f7a9b2），正常业务路径不受影响；
- 删除完成后在 `admin_audit_logs` 留一条平台级记录（不含业务数据），
  这是唯一保留的痕迹。
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Dict, Set

from sqlalchemy import and_, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from config import TENANT_PURGE_DATABASE_URL
from db.models import AdminAuditLog, AuthUser, Company, CompanyMember
from db.session import database_url, session_scope

logger = logging.getLogger(__name__)

# PG 中这些表对 rd_projects 是 RESTRICT 外键，必须先删
_PRIORITY_TABLES = (
    "rd_journal_line_details",
    "rd_salary_allocations",
    "rd_evidence_documents",
    # FK → journal_entries：必须先删，否则 PostgreSQL 拒删凭证
    "reconciliation_links",
)

# 不按 company_id 关联、需要特殊清理的表
_SALARY_RECORDS_SQL = (
    "DELETE FROM salary_records WHERE sheet_id IN "
    "(SELECT id FROM salary_sheets WHERE company_id = :cid)"
)
_ANNUAL_BONUS_RECORDS_SQL = (
    "DELETE FROM annual_bonus_records WHERE sheet_id IN "
    "(SELECT id FROM annual_bonus_sheets WHERE company_id = :cid)"
)
_JOURNAL_LINES_SQL = (
    "DELETE FROM journal_lines WHERE journal_entry_id IN "
    "(SELECT id FROM journal_entries WHERE company_id = :cid)"
)


class CompanyDeleteError(ValueError):
    """删除主体失败（可展示给用户）。"""


class CompanyNotFoundError(CompanyDeleteError):
    """主体不存在或非本人所有。"""


class CurrentCompanyDeleteError(CompanyDeleteError):
    """正在使用中的主体不允许删除。"""


def _is_postgres() -> bool:
    return database_url().startswith("postgresql")


def _normalize_purge_url(raw: str) -> str:
    """把专用连接串归一化为 asyncpg 异步方言；空值直接拒绝（失败关闭）。

    与 db.session.database_url 的归一化口径保持一致，但**不回落到**应用
    DATABASE_URL——应用角色不是数据库属主，拿它执行删除只会被触发器拒绝，
    这正是收紧后的预期结果。
    """
    value = (raw or "").strip()
    if not value:
        raise ValueError(
            "主体删除未配置专用数据库连接（TENANT_PURGE_DATABASE_URL 或 "
            "MIGRATION_DATABASE_URL），拒绝执行"
        )
    if value.startswith("postgres://"):
        return "postgresql+asyncpg://" + value[len("postgres://"):]
    if value.startswith("postgresql://"):
        return "postgresql+asyncpg://" + value[len("postgresql://"):]
    if value.startswith("postgresql+psycopg://"):
        return "postgresql+asyncpg://" + value[len("postgresql+psycopg://"):]
    return value


@asynccontextmanager
async def _purge_session() -> AsyncIterator[AsyncSession]:
    """主体删除专用会话。

    PostgreSQL 上必须用数据库属主连接：不可变触发器只允许属主在
    `solobooks.allow_tenant_purge=on` 时删除 posted/reversed 凭证与审计事件，
    应用角色自己设置该 GUC 不再生效（迁移 e7c1a4d9f2b8）。
    SQLite 仅测试/演练环境，沿用普通会话。
    """
    if not _is_postgres():
        async with session_scope() as session:
            yield session
        return

    try:
        url = _normalize_purge_url(TENANT_PURGE_DATABASE_URL)
    except ValueError as exc:
        raise CompanyDeleteError(str(exc)) from exc

    engine = create_async_engine(url, pool_pre_ping=True)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            async with session.begin():
                await session.execute(
                    text("SELECT set_config('solobooks.allow_tenant_purge', 'on', true)")
                )
                yield session
    finally:
        await engine.dispose()


async def _all_tables(session) -> Set[str]:
    if _is_postgres():
        rows = await session.execute(
            text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
            )
        )
        return {str(row[0]) for row in rows}
    rows = await session.execute(
        text("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")
    )
    return {str(row[0]) for row in rows}


async def _tables_with_company_id(session, all_tables: Set[str]) -> Set[str]:
    if _is_postgres():
        rows = await session.execute(
            text(
                "SELECT table_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND column_name = 'company_id'"
            )
        )
        return {str(row[0]) for row in rows} & all_tables
    found: Set[str] = set()
    for name in all_tables:
        info = await session.execute(text(f'PRAGMA table_info("{name}")'))
        if any(str(col[1]) == "company_id" for col in info):
            found.add(name)
    return found


async def purge_company(
    user_id: str, company_id: str, confirm_name: str
) -> Dict[str, Any]:
    """永久删除主体及其全部业务数据；返回各表删除行数。"""
    async with _purge_session() as session:
        company = await session.get(Company, company_id)
        if company is None or company.owner_user_id != user_id:
            raise CompanyNotFoundError("主体不存在或无权删除")

        payload = company.payload or {}
        # 双侧都 strip：历史数据可能存有前导/尾随空格（创建入口早期未 trim），
        # 只对输入 strip 会让用户永远对不上看不见的空格
        company_name = str(payload.get("name") or "").strip()
        if (confirm_name or "").strip() != company_name:
            raise CompanyDeleteError("主体名称不匹配，请输入完整名称后再试")

        user = await session.get(AuthUser, user_id)
        if user is not None and user.current_company_id == company_id:
            raise CurrentCompanyDeleteError("请先切换到其他主体，再删除当前主体")

        all_tables = await _all_tables(session)
        counts: Dict[str, int] = {}

        async def _delete(sql: str, table: str) -> None:
            result = await session.execute(text(sql), {"cid": company_id})
            deleted = int(result.rowcount or 0)
            if deleted:
                counts[table] = counts.get(table, 0) + deleted

        # 1) 无 company_id 的子表，先于父表清理
        if {"salary_records", "salary_sheets"} <= all_tables:
            await _delete(_SALARY_RECORDS_SQL, "salary_records")
        if {"annual_bonus_records", "annual_bonus_sheets"} <= all_tables:
            await _delete(_ANNUAL_BONUS_RECORDS_SQL, "annual_bonus_records")
        if {"journal_lines", "journal_entries"} <= all_tables:
            await _delete(_JOURNAL_LINES_SQL, "journal_lines")

        # 2) 含 company_id 的表：RESTRICT 子表优先，其余随后
        owned = await _tables_with_company_id(session, all_tables)
        owned.discard("auth_companies")
        ordered = [t for t in _PRIORITY_TABLES if t in owned]
        ordered += [t for t in sorted(owned) if t not in _PRIORITY_TABLES]
        for table in ordered:
            await _delete(f'DELETE FROM "{table}" WHERE company_id = :cid', table)

        # 3) 主体行本身
        await session.execute(
            text("DELETE FROM auth_companies WHERE company_id = :cid"), {"cid": company_id}
        )
        # 4) 其他成员/用户仍指向该主体的当前账套，清空避免悬空引用
        #    注意：auth_users.current_company_id 是 NOT NULL（默认空串），
        #    置 NULL 会在 PG/SQLite 上直接触发约束错误，必须写空串。
        await session.execute(
            text("UPDATE auth_users SET current_company_id = '' WHERE current_company_id = :cid"),
            {"cid": company_id},
        )

        # 5) 平台级留痕（不在主体数据范围内，删除后仍保留）
        session.add(
            AdminAuditLog(
                operator_id=user_id,
                action="delete_company",
                target_type="company",
                target_id=company_id,
                detail={
                    "companyName": company_name,
                    "deletedRows": counts,
                    "purgedAt": datetime.now(timezone.utc).isoformat(),
                },
            )
        )

        logger.warning(
            "主体已永久删除 company=%s name=%s operator=%s rows=%s",
            company_id,
            company_name,
            user_id,
            sum(counts.values()),
        )
        return {
            "deleted": True,
            "companyId": company_id,
            "companyName": company_name,
            "deletedRows": counts,
        }


def _fallback_priority(row: Company, user_id: str) -> int:
    payload = row.payload or {}
    if payload.get("isDemo"):
        return 2
    return 0 if row.owner_user_id == user_id else 1


async def find_fallback_company(
    session: AsyncSession,
    user_id: str,
    exclude_company_id: str,
    *,
    include_demo: bool = True,
) -> Company | None:
    """按优先级查找用户可接替的另一本账套（自建正式 > 受邀协作 > 演示账套）。"""
    stmt = (
        select(Company)
        .outerjoin(
            CompanyMember,
            and_(
                CompanyMember.company_id == Company.company_id,
                CompanyMember.user_id == user_id,
            ),
        )
        .where(
            Company.company_id != exclude_company_id,
            or_(
                and_(CompanyMember.user_id.is_not(None), CompanyMember.status == "active"),
                and_(CompanyMember.user_id.is_(None), Company.owner_user_id == user_id),
            ),
        )
        .order_by(Company.created_at.asc())
    )
    rows = (await session.execute(stmt)).scalars().all()
    if not include_demo:
        rows = [row for row in rows if not (row.payload or {}).get("isDemo")]
    if not rows:
        return None
    return min(rows, key=lambda row: _fallback_priority(row, user_id))


async def delete_company_for_user(
    user_id: str,
    company_id: str,
    confirm_name: str,
    *,
    jwt_company_id: str | None = None,
) -> Dict[str, Any]:
    """删除用户主体；若为当前账套且名下另有账套，则自动切换并签发新 JWT。"""
    from services.token_service import create_access_token

    next_company_id: str | None = None
    next_company_name: str | None = None
    switched_from_current = False

    async with session_scope() as session:
        company = await session.get(Company, company_id)
        if company is None or company.owner_user_id != user_id:
            raise CompanyNotFoundError("主体不存在或无权删除")

        company_name = str((company.payload or {}).get("name") or "").strip()
        if (confirm_name or "").strip() != company_name:
            raise CompanyDeleteError("主体名称不匹配，请输入完整名称后再试")

        user = await session.get(AuthUser, user_id)
        is_current = user is not None and user.current_company_id == company_id
        if is_current:
            fallback = await find_fallback_company(
                session,
                user_id,
                exclude_company_id=company_id,
                include_demo=True,
            )
            if fallback is None:
                raise CurrentCompanyDeleteError("这是您唯一的账套，请先新建其他主体后再删除")
            next_company_id = fallback.company_id
            next_company_name = str((fallback.payload or {}).get("name") or "").strip()
            user.current_company_id = next_company_id
            switched_from_current = True
        elif jwt_company_id == company_id and user is not None and user.current_company_id:
            cur_co = await session.get(Company, user.current_company_id)
            if cur_co is not None:
                next_company_id = cur_co.company_id
                next_company_name = str((cur_co.payload or {}).get("name") or "").strip()

    try:
        result = await purge_company(user_id, company_id, confirm_name)
    except Exception:
        if switched_from_current and next_company_id:
            try:
                async with session_scope() as restore_session:
                    restore_user = await restore_session.get(AuthUser, user_id)
                    if (
                        restore_user is not None
                        and restore_user.current_company_id == next_company_id
                    ):
                        restore_user.current_company_id = company_id
            except Exception:  # noqa: BLE001 - 恢复失败不掩盖原始异常
                logger.exception(
                    "恢复用户当前主体失败 user=%s original=%s", user_id, company_id
                )
        raise

    access_token = (
        create_access_token({"sub": user_id, "company_id": next_company_id})
        if next_company_id
        else None
    )
    return {
        **result,
        "nextCompanyId": next_company_id,
        "nextCompanyName": next_company_name,
        "accessToken": access_token,
    }
