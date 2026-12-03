# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""股东主数据：认缴/实缴出资、出资比例与单一「经营者（老板）」标记。

两域分设（2026-11 决策）：本表的 is_controller 管「垫付往来识别」——
结算/建议层据此认出「还老板垫付款」；employees.is_owner 继续管税务
（经营所得 B 表业主工资调增）。股东表单提供单向显式同步
（sync_employee_owner → 按姓名写 employees.is_owner），不做反向联动。

老板单一由 (company_id) WHERE is_controller 部分唯一索引兜底，业务层
在设新老板时同事务清掉旧标记。
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.errors import AccountingError
from core.money import money
from db.models import Employee, Partner, Shareholder
from db.session import session_scope

ENTITY_TYPES = ("natural", "corporate")


def _serialize(model: Shareholder) -> dict[str, Any]:
    return {
        "id": model.id,
        "companyId": model.company_id,
        "name": model.name,
        "entityType": model.entity_type,
        "subscribedCapital": None if model.subscribed_capital is None else str(model.subscribed_capital),
        "capitalRatio": model.capital_ratio or "",
        "taxId": model.tax_id or "",
        "isController": bool(model.is_controller),
        "partnerId": model.partner_id,
        "note": model.note or "",
        "isActive": bool(model.is_active),
        "createdAt": model.created_at.isoformat() if model.created_at else "",
        "updatedAt": model.updated_at.isoformat() if model.updated_at else "",
    }


def _parse_capital(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        capital = money(value)
    except Exception:
        return None
    return None if capital <= 0 else capital


async def _clear_other_controllers(session: AsyncSession, company_id: str, keep_id: str | None = None) -> None:
    rows = (
        await session.execute(
            select(Shareholder).where(
                Shareholder.company_id == company_id,
                Shareholder.is_controller.is_(True),
            )
        )
    ).scalars().all()
    for row in rows:
        if keep_id is None or row.id != keep_id:
            row.is_controller = False


async def _retire_stale_boss_partner(session: AsyncSession, company_id: str, controller_name: str) -> None:
    """经营者换了人时停用旧的 P-BOSS 往来档案，让新档按新姓名建立。

    只在姓名确实不同（归一化后）时动作——改名错别字不影响；但换了人是
    另一笔债权。历史凭证仍以 partner_id 指向旧档（审计保留原样），新记账
    由 ``ensure_person_partner`` 发现 P-BOSS 已停用后另建启用中的新档
    （该函数已有此分支，见 698-702 行）。
    """
    from services.auxiliary_service import BOSS_PARTNER_CODE, _normalize_name

    existing = (
        await session.execute(
            select(Partner).where(Partner.company_id == company_id, Partner.code == BOSS_PARTNER_CODE)
        )
    ).scalar_one_or_none()
    if existing is None or not existing.is_active:
        return
    if _normalize_name(existing.name) == _normalize_name(controller_name):
        return
    existing.is_active = False
    await session.flush()


async def _sync_employee_owner(company_id: str, name: str, is_owner: bool) -> bool:
    """单向显式同步：把经营者标记写进同名在职员工的 is_owner（税务域）。

    只在用户勾选「同步到员工档案」时触发；找不到同名在职员工返回 False，
    由调用方在响应里提示（不阻断股东保存）。
    """
    async with session_scope() as session:
        employee = (
            await session.execute(
                select(Employee).where(
                    Employee.company_id == company_id,
                    Employee.name == name,
                    Employee.is_active == 1,
                )
            )
        ).scalar_one_or_none()
        if employee is None:
            return False
        employee.is_owner = 1 if is_owner else 0
    return True


async def list_shareholders(
    company_id: str,
    *,
    keyword: str = "",
    include_inactive: bool = False,
    page: int = 1,
    page_size: int = 100,
) -> dict[str, Any]:
    conditions = [Shareholder.company_id == company_id]
    if not include_inactive:
        conditions.append(Shareholder.is_active.is_(True))
    keyword = (keyword or "").strip()
    if keyword:
        like = f"%{keyword}%"
        from sqlalchemy import or_

        conditions.append(or_(Shareholder.name.like(like), Shareholder.tax_id.like(like), Shareholder.note.like(like)))
    page = max(1, int(page or 1))
    page_size = min(500, max(1, int(page_size or 100)))
    async with session_scope() as session:
        total = (
            await session.execute(select(func.count()).select_from(Shareholder).where(*conditions))
        ).scalar_one()
        rows = (
            await session.execute(
                select(Shareholder)
                .where(*conditions)
                .order_by(Shareholder.is_controller.desc(), Shareholder.name)
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).scalars().all()
    return {"items": [_serialize(row) for row in rows], "total": int(total or 0), "page": page, "pageSize": page_size}


async def list_active_shareholders(company_id: str) -> list[dict[str, Any]]:
    """录账下拉用：在职股东名单（含谁是老板），轻量字段。"""
    async with session_scope() as session:
        rows = (
            await session.execute(
                select(Shareholder)
                .where(Shareholder.company_id == company_id, Shareholder.is_active.is_(True))
                .order_by(Shareholder.is_controller.desc(), Shareholder.name)
            )
        ).scalars().all()
    return [
        {"id": row.id, "name": row.name, "isController": bool(row.is_controller), "entityType": row.entity_type}
        for row in rows
    ]


async def create_shareholder(company_id: str, payload: dict[str, Any], *, user_id: str = "") -> dict[str, Any]:
    name = str(payload.get("name") or "").strip()
    if not name:
        raise AccountingError("INVALID_SHAREHOLDER_NAME", "股东姓名不能为空", 422)
    entity_type = str(payload.get("entityType") or "natural").strip()
    if entity_type not in ENTITY_TYPES:
        entity_type = "natural"
    is_controller = bool(payload.get("isController"))
    sync_employee_owner = bool(payload.get("syncEmployeeOwner"))
    async with session_scope() as session:
        duplicate = (
            await session.execute(
                select(Shareholder).where(
                    Shareholder.company_id == company_id,
                    Shareholder.name == name,
                    Shareholder.is_active.is_(True),
                )
            )
        ).scalar_one_or_none()
        if duplicate is not None:
            raise AccountingError("DUPLICATE_SHAREHOLDER", f"股东「{name}」已存在", 409, {"id": duplicate.id})
        if is_controller:
            await _clear_other_controllers(session, company_id)
        row = Shareholder(
            company_id=company_id,
            name=name,
            entity_type=entity_type,
            subscribed_capital=_parse_capital(payload.get("subscribedCapital")),
            capital_ratio=str(payload.get("capitalRatio") or "").strip()[:32],
            tax_id=str(payload.get("taxId") or "").strip()[:64],
            is_controller=is_controller,
            note=str(payload.get("note") or "").strip(),
        )
        session.add(row)
        await session.flush()
        if is_controller:
            await _retire_stale_boss_partner(session, company_id, name)
        data = _serialize(row)
    if sync_employee_owner:
        # 同步写入的是该股东的经营者状态（当前为非经营者时显式写 0，同样有意义）
        data["employeeOwnerSynced"] = await _sync_employee_owner(company_id, name, row.is_controller)
    return data


async def update_shareholder(
    company_id: str,
    item_id: str,
    payload: dict[str, Any],
    *,
    user_id: str = "",
) -> dict[str, Any]:
    async with session_scope() as session:
        row = (
            await session.execute(
                select(Shareholder).where(Shareholder.company_id == company_id, Shareholder.id == item_id)
            )
        ).scalar_one_or_none()
        if row is None:
            raise AccountingError("SHAREHOLDER_NOT_FOUND", "股东档案不存在", 404)
        if "name" in payload:
            name = str(payload.get("name") or "").strip()
            if not name:
                raise AccountingError("INVALID_SHAREHOLDER_NAME", "股东姓名不能为空", 422)
            duplicate = (
                await session.execute(
                    select(Shareholder).where(
                        Shareholder.company_id == company_id,
                        Shareholder.name == name,
                        Shareholder.is_active.is_(True),
                        Shareholder.id != item_id,
                    )
                )
            ).scalar_one_or_none()
            if duplicate is not None:
                raise AccountingError("DUPLICATE_SHAREHOLDER", f"股东「{name}」已存在", 409, {"id": duplicate.id})
            row.name = name
        if "entityType" in payload:
            entity_type = str(payload.get("entityType") or "natural").strip()
            row.entity_type = entity_type if entity_type in ENTITY_TYPES else "natural"
        if "subscribedCapital" in payload:
            row.subscribed_capital = _parse_capital(payload.get("subscribedCapital"))
        if "capitalRatio" in payload:
            row.capital_ratio = str(payload.get("capitalRatio") or "").strip()[:32]
        if "taxId" in payload:
            row.tax_id = str(payload.get("taxId") or "").strip()[:64]
        if "note" in payload:
            row.note = str(payload.get("note") or "").strip()
        if "isActive" in payload:
            row.is_active = bool(payload.get("isActive"))
        if "isController" in payload:
            is_controller = bool(payload.get("isController"))
            if is_controller:
                await _clear_other_controllers(session, company_id, keep_id=item_id)
            row.is_controller = is_controller
        if row.is_controller and row.is_active:
            # 经营者换了人（或改名）时刷新 P-BOSS 往来档案：历史凭证保留原指向，
            # 新记账按现任姓名建档
            await _retire_stale_boss_partner(session, company_id, row.name)
        sync_employee_owner = bool(payload.get("syncEmployeeOwner"))
        was_controller = bool(row.is_controller)
        updated_data = _serialize(row)
    if sync_employee_owner:
        synced = await _sync_employee_owner(company_id, updated_data["name"], was_controller)
        if synced:
            return {**updated_data, "employeeOwnerSynced": True}
    return updated_data


async def deactivate_shareholder(company_id: str, item_id: str, *, user_id: str = "") -> dict[str, Any]:
    async with session_scope() as session:
        row = (
            await session.execute(
                select(Shareholder).where(Shareholder.company_id == company_id, Shareholder.id == item_id)
            )
        ).scalar_one_or_none()
        if row is None:
            raise AccountingError("SHAREHOLDER_NOT_FOUND", "股东档案不存在", 404)
        row.is_active = False
        row.is_controller = False
        return _serialize(row)


async def delete_shareholder(company_id: str, item_id: str, *, user_id: str = "") -> dict[str, Any]:
    """物理删除：仅允许未被任何凭证引用的档案（当前无硬引用，保留口径）。"""
    async with session_scope() as session:
        row = (
            await session.execute(
                select(Shareholder).where(Shareholder.company_id == company_id, Shareholder.id == item_id)
            )
        ).scalar_one_or_none()
        if row is None:
            raise AccountingError("SHAREHOLDER_NOT_FOUND", "股东档案不存在", 404)
        await session.delete(row)
    return {"id": item_id, "deleted": True}


async def get_boss_person_name(session: AsyncSession, company_id: str) -> str | None:
    """经营者（老板）姓名：股东档案 is_controller 的唯一真值。

    与 auxiliary_service.get_boss_person_name（员工档案 fallback）分层：
    本函数只读股东表，拿不到返回 None，由调用方决定要不要退到员工档案。
    """
    row = (
        await session.execute(
            select(Shareholder.name)
            .where(
                Shareholder.company_id == company_id,
                Shareholder.is_controller.is_(True),
                Shareholder.is_active.is_(True),
            )
            .order_by(Shareholder.name)
            .limit(1)
        )
    ).scalar_one_or_none()
    name = str(row or "").strip()
    return name or None


async def get_controller_names(session: AsyncSession, company_id: str) -> list[str]:
    """经营者姓名集合（当前口径单一，返回列表为将来留扩展位）。"""
    name = await get_boss_person_name(session, company_id)
    return [name] if name else []


async def ensure_shareholder_from_owner(
    company_id: str,
    name: str,
    *,
    user_id: str = "",
) -> dict[str, Any] | None:
    """员工档案勾了「是否是老板」时，确保股东页有同名档案（反向便捷联动）。

    两域仍然分设：员工的 is_owner 管税务，本函数只是在缺失时补一条股东档案，
    让「勾了是老板 → 股东页能看到人」符合直觉。规则：
    - 同名在职股东已存在 → 原样返回，不重复建；
    - 公司还没有任何经营者（is_controller）→ 新档自动成为老板；
    - 已有其他老板 → 只补普通股东档，不抢「单一老板」标记。
    员工取消勾选不会删除股东档案（历史凭证与往来口径以股东档案为准）。
    """
    target = str(name or "").strip()
    if not target:
        return None
    async with session_scope() as session:
        existing = (
            await session.execute(
                select(Shareholder).where(
                    Shareholder.company_id == company_id,
                    Shareholder.name == target,
                    Shareholder.is_active.is_(True),
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            return {**_serialize(existing), "created": False}
        has_controller = (
            await session.execute(
                select(Shareholder.id)
                .where(
                    Shareholder.company_id == company_id,
                    Shareholder.is_controller.is_(True),
                    Shareholder.is_active.is_(True),
                )
                .limit(1)
            )
        ).scalar_one_or_none() is not None
        is_controller = not has_controller
        if is_controller:
            await _clear_other_controllers(session, company_id)
        row = Shareholder(
            company_id=company_id,
            name=target,
            entity_type="natural",
            is_controller=is_controller,
            note="",
        )
        session.add(row)
        await session.flush()
        if is_controller:
            await _retire_stale_boss_partner(session, company_id, target)
        return {**_serialize(row), "created": True}


async def import_owners(company_id: str, *, user_id: str = "") -> dict[str, Any]:
    """把员工档案里所有「是老板」的在职员工导入为股东档案（幂等）。

    用于补存量：迁移只在「当时已有业主员工」的账套回填过，之后才勾选
    业主的老账套需要用这个显式入口补齐（确认权属于用户，不静默写）。
    """
    async with session_scope() as session:
        rows = (
            await session.execute(
                select(Employee.name).where(
                    Employee.company_id == company_id,
                    Employee.is_owner == 1,
                    Employee.is_active == 1,
                )
            )
        ).scalars().all()
    created: list[str] = []
    existed: list[str] = []
    for raw_name in rows:
        name = str(raw_name or "").strip()
        if not name:
            continue
        data = await ensure_shareholder_from_owner(company_id, name, user_id=user_id)
        if data is None:
            continue
        if data.get("created"):
            created.append(name)
        else:
            existed.append(name)
    return {"created": created, "existed": existed, "total": len(created) + len(existed)}
