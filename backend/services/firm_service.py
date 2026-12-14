# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""财税机构工作台 MVP 服务层。

核心模型：
- Firm（财税机构）：含唯一 bind_code（老板自助绑定码）
- FirmMember（团队成员）：两级权限 admin（主管）/ accountant（主办会计）
- FirmClient（客户账套绑定）：支持双路径建账（firm_created 代建认领 / owner_bound 老板自助绑定）
- 独立自记账老板完全无感：无 active FirmClient 绑定时，所有既有流程零变更。
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import date, datetime, timedelta, timezone
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession

from core.errors import AccountingError, FORBIDDEN, NOT_FOUND
from db.models import (
    AccountingPeriod,
    AdminAuditLog,
    AuthUser,
    Company,
    CompanyMember,
    Firm,
    FirmClient,
    FirmMember,
)
from services.accounting_core_service import record_audit, seed_accounts
from services.token_service import create_access_token, decode_access_token

SHANGHAI = ZoneInfo("Asia/Shanghai")
BIND_CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
CLAIM_TOKEN_DAYS = 30
TEAM_INVITE_DAYS = 14
VALID_FIRM_ROLES = {"admin", "accountant"}
VALID_MEMBER_STATUSES = {"active", "disabled"}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso_now() -> str:
    return _utcnow().isoformat()


def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.strip().encode("utf-8")).hexdigest()


def _mask_phone(phone: str) -> str:
    digits = str(phone or "").strip()
    if len(digits) == 11 and digits.isdigit():
        return f"{digits[:3]}****{digits[-4:]}"
    return digits


def _default_month() -> str:
    return datetime.now(SHANGHAI).strftime("%Y-%m")


def _parse_month_start(month: str | None) -> date:
    raw = str(month or "").strip() or _default_month()
    if len(raw) == 7:
        raw = f"{raw}-01"
    try:
        parsed = date.fromisoformat(raw[:10])
    except ValueError as exc:
        raise AccountingError("INVALID_MONTH", "月份格式必须为 YYYY-MM", 422) from exc
    return parsed.replace(day=1)


async def _generate_bind_code(session: AsyncSession) -> str:
    for _ in range(20):
        suffix = "".join(secrets.choice(BIND_CODE_ALPHABET) for _ in range(6))
        code = f"SL-{suffix}"
        exists = (
            await session.execute(select(Firm.id).where(Firm.bind_code == code))
        ).first()
        if exists is None:
            return code
    raise AccountingError("BIND_CODE_GENERATION_FAILED", "生成机构绑定码失败，请重试", 500)


def _record_firm_admin_audit(
    session: AsyncSession,
    *,
    operator_id: str,
    action: str,
    target_type: str,
    target_id: str,
    request_id: str,
    detail: dict[str, Any] | None = None,
) -> None:
    """机构级操作（无 client company_id）写入 AdminAuditLog，避免触发 audit_events 外键约束。"""
    payload = dict(detail or {})
    payload["requestId"] = request_id
    session.add(
        AdminAuditLog(
            operator_id=operator_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            detail=payload,
        )
    )


async def is_firm_admin_for_company(
    session: AsyncSession, *, user_id: str, company_id: str
) -> bool:
    """判断 user_id 是否为管理 company_id 的财税机构在职主管（admin）。"""
    if not user_id or not company_id:
        return False
    try:
        row = (
            await session.execute(
                select(FirmClient.id)
                .join(Firm, Firm.id == FirmClient.firm_id)
                .join(FirmMember, FirmMember.firm_id == Firm.id)
                .where(
                    FirmClient.company_id == company_id,
                    FirmClient.status == "active",
                    Firm.status == "active",
                    FirmMember.user_id == user_id,
                    FirmMember.role == "admin",
                    FirmMember.status == "active",
                )
                .limit(1)
            )
        ).first()
        return row is not None
    except (OperationalError, ProgrammingError):
        return False


async def get_active_firm_binding(
    session: AsyncSession, company_id: str
) -> tuple[FirmClient, Firm] | None:
    """查询某账套当前生效的财税机构绑定；无绑定（独立自记账老板）返回 None。"""
    if not company_id:
        return None
    try:
        row = (
            await session.execute(
                select(FirmClient, Firm)
                .join(Firm, Firm.id == FirmClient.firm_id)
                .where(
                    FirmClient.company_id == company_id,
                    FirmClient.status == "active",
                    Firm.status == "active",
                )
                .limit(1)
            )
        ).first()
        if row is None:
            return None
        return row[0], row[1]
    except (OperationalError, ProgrammingError):
        return None


async def get_user_firm_context(
    session: AsyncSession, user_id: str
) -> tuple[Firm, FirmMember] | None:
    """获取用户在职的财税机构上下文（MVP 一人隶属一个活跃机构）。"""
    if not user_id:
        return None
    try:
        rows = (
            await session.execute(
                select(Firm, FirmMember)
                .join(FirmMember, FirmMember.firm_id == Firm.id)
                .where(
                    FirmMember.user_id == user_id,
                    FirmMember.status == "active",
                    Firm.status == "active",
                )
                .order_by(FirmMember.created_at.asc())
            )
        ).all()
    except (OperationalError, ProgrammingError):
        return None
    if not rows:
        return None
    for firm, member in rows:
        if member.role == "admin":
            return firm, member
    return rows[0][0], rows[0][1]


async def require_firm_member(
    session: AsyncSession, user_id: str, *, require_admin: bool = False
) -> tuple[Firm, FirmMember]:
    ctx = await get_user_firm_context(session, user_id)
    if ctx is None:
        raise AccountingError(FORBIDDEN, "当前账号未加入任何财税机构", 403)
    firm, member = ctx
    if require_admin and member.role != "admin":
        raise AccountingError(FORBIDDEN, "仅财税机构主管可执行此操作", 403)
    return firm, member


def _serialize_firm(firm: Firm) -> dict[str, Any]:
    return {
        "id": firm.id,
        "name": firm.name,
        "ownerUserId": firm.owner_user_id,
        "bindCode": firm.bind_code,
        "status": firm.status,
        "createdAt": firm.created_at.isoformat() if firm.created_at else None,
    }


async def _ensure_user_exists(session: AsyncSession, user_id: str) -> AuthUser:
    user = await session.get(AuthUser, user_id)
    if user is None:
        raise AccountingError(NOT_FOUND, "用户不存在", 404)
    return user


async def _is_company_owner(session: AsyncSession, company: Company, user_id: str) -> bool:
    member = await session.get(CompanyMember, {"company_id": company.company_id, "user_id": user_id})
    if member is not None:
        return member.status == "active" and member.role == "owner"
    return company.owner_user_id == user_id


async def _sync_accountant_company_member(
    session: AsyncSession,
    *,
    company: Company,
    old_accountant_id: str | None,
    new_accountant_id: str | None,
) -> None:
    """同步主办会计在 client company 的 company_members 行（不动 owner 身份）。"""
    if (
        old_accountant_id
        and old_accountant_id != new_accountant_id
        and old_accountant_id != company.owner_user_id
    ):
        old_member = await session.get(
            CompanyMember, {"company_id": company.company_id, "user_id": old_accountant_id}
        )
        if old_member is not None and old_member.role == "accountant":
            old_member.status = "disabled"
            old_member.updated_at = _utcnow()

    if new_accountant_id and new_accountant_id != company.owner_user_id:
        new_member = await session.get(
            CompanyMember, {"company_id": company.company_id, "user_id": new_accountant_id}
        )
        if new_member is None:
            session.add(
                CompanyMember(
                    company_id=company.company_id,
                    user_id=new_accountant_id,
                    role="accountant",
                    status="active",
                )
            )
        elif new_member.role != "owner":
            new_member.role = "accountant"
            new_member.status = "active"
            new_member.updated_at = _utcnow()
    await session.flush()


async def create_firm(
    session: AsyncSession,
    *,
    user_id: str,
    name: str,
    display_name: str = "",
    request_id: str,
) -> dict[str, Any]:
    clean_name = str(name or "").strip()
    if not clean_name:
        raise AccountingError("FIRM_NAME_REQUIRED", "请填写财税机构名称", 422)
    user = await _ensure_user_exists(session, user_id)
    existing = await get_user_firm_context(session, user_id)
    if existing is not None:
        raise AccountingError("ALREADY_IN_FIRM", "当前账号已加入财税机构，暂不支持重复创建", 409)

    bind_code = await _generate_bind_code(session)
    firm = Firm(
        id=f"firm_{uuid4().hex[:12]}",
        name=clean_name,
        owner_user_id=user_id,
        bind_code=bind_code,
        status="active",
    )
    session.add(firm)
    await session.flush()

    member = FirmMember(
        firm_id=firm.id,
        user_id=user_id,
        role="admin",
        display_name=str(display_name or "").strip() or user.nickname or _mask_phone(user.phone) or "主管",
        status="active",
    )
    session.add(member)
    await session.flush()

    _record_firm_admin_audit(
        session,
        operator_id=user_id,
        action="create_firm",
        target_type="firm",
        target_id=firm.id,
        request_id=request_id,
        detail={"name": clean_name, "bindCode": bind_code},
    )
    await session.flush()

    return {
        "hasFirm": True,
        "firm": _serialize_firm(firm),
        "member": {
            "userId": member.user_id,
            "role": member.role,
            "displayName": member.display_name,
            "status": member.status,
        },
    }


async def get_firm_me(session: AsyncSession, *, user_id: str) -> dict[str, Any]:
    ctx = await get_user_firm_context(session, user_id)
    if ctx is None:
        return {"hasFirm": False, "firm": None, "member": None, "stats": None}
    firm, member = ctx
    total_clients = int(
        (
            await session.execute(
                select(func.count(FirmClient.id)).where(
                    FirmClient.firm_id == firm.id,
                    FirmClient.status == "active",
                )
            )
        ).scalar_one()
    )
    my_clients = int(
        (
            await session.execute(
                select(func.count(FirmClient.id)).where(
                    FirmClient.firm_id == firm.id,
                    FirmClient.status == "active",
                    FirmClient.assigned_accountant_id == user_id,
                )
            )
        ).scalar_one()
    )
    active_members = int(
        (
            await session.execute(
                select(func.count(FirmMember.user_id)).where(
                    FirmMember.firm_id == firm.id,
                    FirmMember.status == "active",
                )
            )
        ).scalar_one()
    )
    return {
        "hasFirm": True,
        "firm": _serialize_firm(firm),
        "member": {
            "userId": member.user_id,
            "role": member.role,
            "displayName": member.display_name,
            "status": member.status,
        },
        "stats": {
            "activeClientCount": total_clients,
            "myAssignedCount": my_clients,
            "activeMemberCount": active_members,
        },
    }


async def list_firm_members(session: AsyncSession, *, user_id: str) -> dict[str, Any]:
    firm, caller = await require_firm_member(session, user_id)
    query = (
        select(FirmMember, AuthUser)
        .join(AuthUser, AuthUser.user_id == FirmMember.user_id)
        .where(FirmMember.firm_id == firm.id)
        .order_by(FirmMember.role.asc(), FirmMember.created_at.asc())
    )
    if caller.role != "admin":
        query = query.where(FirmMember.status == "active")
    rows = (await session.execute(query)).all()

    assigned_counts_rows = (
        await session.execute(
            select(FirmClient.assigned_accountant_id, func.count(FirmClient.id))
            .where(
                FirmClient.firm_id == firm.id,
                FirmClient.status == "active",
                FirmClient.assigned_accountant_id.isnot(None),
            )
            .group_by(FirmClient.assigned_accountant_id)
        )
    ).all()
    assigned_map = {str(uid): int(cnt) for uid, cnt in assigned_counts_rows if uid}

    items = []
    for fm, user in rows:
        items.append(
            {
                "userId": fm.user_id,
                "role": fm.role,
                "displayName": fm.display_name or user.nickname or _mask_phone(user.phone) or fm.user_id,
                "nickname": user.nickname or "",
                "phone": user.phone if caller.role == "admin" else _mask_phone(user.phone),
                "status": fm.status,
                "assignedClientCount": assigned_map.get(fm.user_id, 0),
                "createdAt": fm.created_at.isoformat() if fm.created_at else None,
            }
        )
    return {"firmId": firm.id, "items": items}


async def add_firm_member(
    session: AsyncSession,
    *,
    operator_user_id: str,
    phone: str | None = None,
    target_user_id: str | None = None,
    role: str = "accountant",
    display_name: str = "",
    request_id: str,
) -> dict[str, Any]:
    firm, _ = await require_firm_member(session, operator_user_id, require_admin=True)
    clean_role = str(role or "accountant").strip()
    if clean_role not in VALID_FIRM_ROLES:
        raise AccountingError("INVALID_FIRM_ROLE", "成员角色仅支持 admin 或 accountant", 422)

    target_user: AuthUser | None = None
    clean_uid = str(target_user_id or "").strip()
    clean_phone = str(phone or "").strip()
    if clean_uid:
        target_user = await session.get(AuthUser, clean_uid)
    elif clean_phone:
        target_user = (
            await session.execute(
                select(AuthUser).where(AuthUser.phone == clean_phone).limit(1)
            )
        ).scalar_one_or_none()
    else:
        raise AccountingError("MEMBER_TARGET_REQUIRED", "请提供会计手机号或用户 ID", 422)

    if target_user is None:
        raise AccountingError(
            "USER_NOT_FOUND",
            "未找到该账号，请让该会计先登录一次梭罗记账再添加",
            404,
        )

    other_active = (
        await session.execute(
            select(FirmMember.firm_id)
            .join(Firm, Firm.id == FirmMember.firm_id)
            .where(
                FirmMember.user_id == target_user.user_id,
                FirmMember.status == "active",
                Firm.status == "active",
                FirmMember.firm_id != firm.id,
            )
            .limit(1)
        )
    ).first()
    if other_active is not None:
        raise AccountingError("USER_IN_ANOTHER_FIRM", "该账号已隶属其他财税机构", 409)

    existing = await session.get(
        FirmMember, {"firm_id": firm.id, "user_id": target_user.user_id}
    )
    resolved_name = (
        str(display_name or "").strip()
        or (existing.display_name if existing else "")
        or target_user.nickname
        or _mask_phone(target_user.phone)
        or target_user.user_id
    )
    if existing is not None:
        if existing.status == "active":
            raise AccountingError("MEMBER_ALREADY_EXISTS", "该会计已在当前团队中", 409)
        existing.status = "active"
        existing.role = clean_role
        existing.display_name = resolved_name
        existing.updated_at = _utcnow()
        member = existing
        action = "reactivate_firm_member"
    else:
        member = FirmMember(
            firm_id=firm.id,
            user_id=target_user.user_id,
            role=clean_role,
            display_name=resolved_name,
            status="active",
        )
        session.add(member)
        action = "add_firm_member"
    await session.flush()

    _record_firm_admin_audit(
        session,
        operator_id=operator_user_id,
        action=action,
        target_type="firm_member",
        target_id=f"{firm.id}:{target_user.user_id}",
        request_id=request_id,
        detail={
            "firmId": firm.id,
            "userId": target_user.user_id,
            "role": member.role,
            "displayName": member.display_name,
        },
    )
    await session.flush()

    return {
        "userId": member.user_id,
        "role": member.role,
        "displayName": member.display_name,
        "phone": target_user.phone,
        "status": member.status,
    }


async def update_firm_member(
    session: AsyncSession,
    *,
    operator_user_id: str,
    target_user_id: str,
    role: str | None = None,
    display_name: str | None = None,
    status: str | None = None,
    reassign_to_user_id: str | None = None,
    request_id: str,
) -> dict[str, Any]:
    firm, _ = await require_firm_member(session, operator_user_id, require_admin=True)
    member = await session.get(FirmMember, {"firm_id": firm.id, "user_id": target_user_id})
    if member is None:
        raise AccountingError(NOT_FOUND, "未找到该团队成员", 404)

    next_role = str(role).strip() if role is not None else member.role
    next_status = str(status).strip() if status is not None else member.status
    if next_role not in VALID_FIRM_ROLES:
        raise AccountingError("INVALID_FIRM_ROLE", "成员角色仅支持 admin 或 accountant", 422)
    if next_status not in VALID_MEMBER_STATUSES:
        raise AccountingError("INVALID_MEMBER_STATUS", "成员状态仅支持 active 或 disabled", 422)

    losing_admin = member.role == "admin" and member.status == "active" and (
        next_role != "admin" or next_status != "active"
    )
    if losing_admin:
        other_admins = int(
            (
                await session.execute(
                    select(func.count(FirmMember.user_id)).where(
                        FirmMember.firm_id == firm.id,
                        FirmMember.role == "admin",
                        FirmMember.status == "active",
                        FirmMember.user_id != target_user_id,
                    )
                )
            ).scalar_one()
        )
        if other_admins <= 0:
            raise AccountingError(
                "LAST_FIRM_ADMIN",
                "至少需要保留一名在职主管，不能降级或停用最后一位主管",
                409,
            )

    reassigned_company_ids: list[str] = []
    if next_status == "disabled" and member.status == "active":
        assigned_clients = (
            await session.execute(
                select(FirmClient).where(
                    FirmClient.firm_id == firm.id,
                    FirmClient.status == "active",
                    FirmClient.assigned_accountant_id == target_user_id,
                )
            )
        ).scalars().all()
        if assigned_clients:
            clean_reassign = str(reassign_to_user_id or "").strip()
            if not clean_reassign:
                raise AccountingError(
                    "MEMBER_HAS_ASSIGNED_CLIENTS",
                    f"该成员名下仍有 {len(assigned_clients)} 家负责的客户账套，停用前请先指定交接会计",
                    409,
                    {
                        "assignedCount": len(assigned_clients),
                        "companyIds": [c.company_id for c in assigned_clients],
                    },
                )
            if clean_reassign == target_user_id:
                raise AccountingError("INVALID_REASSIGN_TARGET", "交接目标不能是被停用成员本人", 422)
            target_member = await session.get(
                FirmMember, {"firm_id": firm.id, "user_id": clean_reassign}
            )
            if target_member is None or target_member.status != "active":
                raise AccountingError("INVALID_REASSIGN_TARGET", "交接目标必须是当前机构在职成员", 422)

            for fc in assigned_clients:
                company = await session.get(Company, fc.company_id)
                fc.assigned_accountant_id = clean_reassign
                fc.updated_at = _utcnow()
                if company is not None:
                    await _sync_accountant_company_member(
                        session,
                        company=company,
                        old_accountant_id=target_user_id,
                        new_accountant_id=clean_reassign,
                    )
                await record_audit(
                    session,
                    company_id=fc.company_id,
                    user_id=operator_user_id,
                    action="firm_client_assigned",
                    entity_type="firm_client",
                    entity_id=fc.id,
                    request_id=request_id,
                    before={"assignedAccountantId": target_user_id},
                    after={"assignedAccountantId": clean_reassign},
                    reason="会计离职停用自动交接",
                )
                reassigned_company_ids.append(fc.company_id)

    before = {
        "role": member.role,
        "displayName": member.display_name,
        "status": member.status,
    }
    member.role = next_role
    member.status = next_status
    if display_name is not None:
        member.display_name = str(display_name).strip() or member.display_name
    member.updated_at = _utcnow()
    await session.flush()

    _record_firm_admin_audit(
        session,
        operator_id=operator_user_id,
        action="disable_firm_member" if next_status == "disabled" and before["status"] == "active" else "update_firm_member",
        target_type="firm_member",
        target_id=f"{firm.id}:{target_user_id}",
        request_id=request_id,
        detail={
            "firmId": firm.id,
            "userId": target_user_id,
            "before": before,
            "after": {
                "role": member.role,
                "displayName": member.display_name,
                "status": member.status,
            },
            "reassignedCompanyIds": reassigned_company_ids,
        },
    )
    await session.flush()

    return {
        "userId": member.user_id,
        "role": member.role,
        "displayName": member.display_name,
        "status": member.status,
        "reassignedCount": len(reassigned_company_ids),
    }


async def list_firm_clients(
    session: AsyncSession,
    *,
    user_id: str,
    month: str | None = None,
    accountant_id: str | None = None,
    review_status: str | None = None,
    period_status: str | None = None,
    keyword: str | None = None,
) -> dict[str, Any]:
    firm, member = await require_firm_member(session, user_id)
    month_start = _parse_month_start(month)
    month_str = month_start.strftime("%Y-%m")

    query = (
        select(FirmClient, Company)
        .join(Company, Company.company_id == FirmClient.company_id)
        .where(
            FirmClient.firm_id == firm.id,
            FirmClient.status == "active",
        )
        .order_by(FirmClient.created_at.desc())
    )
    # 两级权限隔离：主办会计只能看到分配给自己的客户
    if member.role != "admin":
        query = query.where(FirmClient.assigned_accountant_id == user_id)

    client_rows = (await session.execute(query)).all()
    company_ids = [fc.company_id for fc, _ in client_rows]

    periods_by_company: dict[str, AccountingPeriod] = {}
    if company_ids:
        period_rows = (
            await session.execute(
                select(AccountingPeriod).where(
                    AccountingPeriod.company_id.in_(company_ids),
                    AccountingPeriod.period_start == month_start,
                )
            )
        ).scalars().all()
        periods_by_company = {p.company_id: p for p in period_rows}

    member_rows = (
        await session.execute(
            select(FirmMember, AuthUser)
            .join(AuthUser, AuthUser.user_id == FirmMember.user_id)
            .where(FirmMember.firm_id == firm.id)
        )
    ).all()
    accountant_names = {
        fm.user_id: fm.display_name or u.nickname or _mask_phone(u.phone) or fm.user_id
        for fm, u in member_rows
    }

    summary = {
        "total": len(client_rows),
        "unsubmitted": 0,
        "pendingReview": 0,
        "returned": 0,
        "closed": 0,
        "unclaimed": 0,
        "unassigned": 0,
    }

    items: list[dict[str, Any]] = []
    clean_kw = str(keyword or "").strip().lower()
    clean_acct_filter = str(accountant_id or "").strip()
    clean_review_filter = str(review_status or "").strip()
    clean_period_filter = str(period_status or "").strip()

    for fc, company in client_rows:
        payload = company.payload or {}
        company_name = str(payload.get("name") or company.company_id)
        period = periods_by_company.get(fc.company_id)
        p_status = period.status if period is not None else "open"
        r_status = period.review_status if period is not None else "none"
        claimed = fc.claimed_by is not None

        if p_status == "closed":
            summary["closed"] += 1
        elif r_status == "submitted":
            summary["pendingReview"] += 1
        elif r_status == "returned":
            summary["returned"] += 1
            summary["unsubmitted"] += 1
        else:
            summary["unsubmitted"] += 1

        if fc.onboarding_source == "firm_created" and not claimed:
            summary["unclaimed"] += 1
        if not fc.assigned_accountant_id:
            summary["unassigned"] += 1

        # 筛选条件仅过滤列表，不影响总览 KPI
        if member.role == "admin" and clean_acct_filter:
            if clean_acct_filter == "unassigned":
                if fc.assigned_accountant_id is not None:
                    continue
            elif fc.assigned_accountant_id != clean_acct_filter:
                continue
        if clean_review_filter and r_status != clean_review_filter:
            continue
        if clean_period_filter and p_status != clean_period_filter:
            continue
        if clean_kw:
            haystack = f"{company_name} {fc.service_tag} {fc.note}".lower()
            if clean_kw not in haystack:
                continue

        items.append(
            {
                "id": fc.id,
                "companyId": fc.company_id,
                "companyName": company_name,
                "taxpayerType": str(payload.get("taxpayerType") or "small_scale"),
                "companyType": str(payload.get("type") or "llc"),
                "onboardingSource": fc.onboarding_source,
                "claimed": claimed,
                "claimedBy": fc.claimed_by,
                "claimedAt": fc.claimed_at.isoformat() if fc.claimed_at else None,
                "claimExpiresAt": fc.claim_expires_at.isoformat() if fc.claim_expires_at else None,
                "assignedAccountantId": fc.assigned_accountant_id,
                "assignedAccountantName": (
                    accountant_names.get(fc.assigned_accountant_id, "")
                    if fc.assigned_accountant_id
                    else ""
                ),
                "serviceTag": fc.service_tag,
                "note": fc.note,
                "period": month_str,
                "periodStatus": p_status,
                "reviewStatus": r_status,
                "submittedAt": period.submitted_at.isoformat() if period and period.submitted_at else None,
                "closedAt": period.closed_at.isoformat() if period and period.closed_at else None,
                "reviewNote": period.review_note if period else None,
                "createdAt": fc.created_at.isoformat() if fc.created_at else None,
            }
        )

    return {
        "firmId": firm.id,
        "month": month_str,
        "role": member.role,
        "summary": summary,
        "items": items,
    }


async def create_firm_client(
    session: AsyncSession,
    *,
    operator_user_id: str,
    name: str,
    taxpayer_type: str = "small_scale",
    company_type: str = "llc",
    start_date: str = "",
    assigned_accountant_id: str | None = None,
    service_tag: str = "",
    note: str = "",
    request_id: str,
) -> dict[str, Any]:
    firm, _ = await require_firm_member(session, operator_user_id, require_admin=True)
    clean_name = str(name or "").strip()
    if not clean_name:
        raise AccountingError("COMPANY_NAME_REQUIRED", "请填写客户企业名称", 422)

    clean_acct_id = str(assigned_accountant_id or "").strip() or None
    if clean_acct_id:
        acct_member = await session.get(
            FirmMember, {"firm_id": firm.id, "user_id": clean_acct_id}
        )
        if acct_member is None or acct_member.status != "active":
            raise AccountingError("INVALID_ACCOUNTANT", "所选主办会计不是当前机构的在职成员", 422)

    now_dt = _utcnow()
    now_iso = now_dt.isoformat()
    company_id = f"comp_{uuid4().hex[:12]}"
    company_payload: dict[str, Any] = {
        "name": clean_name,
        "taxpayerType": str(taxpayer_type or "small_scale").strip() or "small_scale",
        "type": str(company_type or "llc").strip() or "llc",
    }
    if str(start_date or "").strip():
        company_payload["startDate"] = str(start_date).strip()[:10]

    company = Company(
        company_id=company_id,
        owner_user_id=operator_user_id,
        payload=company_payload,
        base_currency="CNY",
        accounting_standard="small_enterprise_cn",
        posting_policy="owner_self_post",
        timezone="Asia/Shanghai",
        created_at=now_iso,
        updated_at=now_iso,
    )
    session.add(company)
    await session.flush()

    session.add(
        CompanyMember(
            company_id=company_id,
            user_id=operator_user_id,
            role="owner",
            status="active",
        )
    )
    if clean_acct_id and clean_acct_id != operator_user_id:
        session.add(
            CompanyMember(
                company_id=company_id,
                user_id=clean_acct_id,
                role="accountant",
                status="active",
            )
        )
    await session.flush()

    raw_claim_token = f"claim_{secrets.token_urlsafe(24)}"
    claim_expires_at = now_dt + timedelta(days=CLAIM_TOKEN_DAYS)

    fc = FirmClient(
        firm_id=firm.id,
        company_id=company_id,
        assigned_accountant_id=clean_acct_id,
        onboarding_source="firm_created",
        claim_token_hash=_hash_token(raw_claim_token),
        claim_expires_at=claim_expires_at,
        service_tag=str(service_tag or "").strip(),
        note=str(note or "").strip(),
        status="active",
        created_by=operator_user_id,
    )
    session.add(fc)
    await session.flush()

    await seed_accounts(session, company_id)

    await record_audit(
        session,
        company_id=company_id,
        user_id=operator_user_id,
        action="firm_client_created",
        entity_type="firm_client",
        entity_id=fc.id,
        request_id=request_id,
        after={
            "firmId": firm.id,
            "companyId": company_id,
            "companyName": clean_name,
            "onboardingSource": "firm_created",
            "assignedAccountantId": clean_acct_id,
        },
    )

    return {
        "id": fc.id,
        "firmId": firm.id,
        "companyId": company_id,
        "companyName": clean_name,
        "onboardingSource": "firm_created",
        "assignedAccountantId": clean_acct_id,
        "claimToken": raw_claim_token,
        "claimExpiresAt": claim_expires_at.isoformat(),
    }


async def regenerate_claim_token(
    session: AsyncSession,
    *,
    operator_user_id: str,
    company_id: str,
    request_id: str,
) -> dict[str, Any]:
    firm, _ = await require_firm_member(session, operator_user_id, require_admin=True)
    fc = (
        await session.execute(
            select(FirmClient).where(
                FirmClient.firm_id == firm.id,
                FirmClient.company_id == company_id,
                FirmClient.status == "active",
            )
        )
    ).scalar_one_or_none()
    if fc is None:
        raise AccountingError(NOT_FOUND, "未找到该客户账套绑定记录", 404)
    if fc.onboarding_source != "firm_created":
        raise AccountingError("CLAIM_NOT_APPLICABLE", "老板自助绑定的账套无需认领链接", 409)
    if fc.claimed_by is not None:
        raise AccountingError("ALREADY_CLAIMED", "该客户账套已被老板认领", 409)

    raw_claim_token = f"claim_{secrets.token_urlsafe(24)}"
    claim_expires_at = _utcnow() + timedelta(days=CLAIM_TOKEN_DAYS)
    fc.claim_token_hash = _hash_token(raw_claim_token)
    fc.claim_expires_at = claim_expires_at
    fc.updated_at = _utcnow()
    await session.flush()

    await record_audit(
        session,
        company_id=company_id,
        user_id=operator_user_id,
        action="firm_client_claim_token_rotated",
        entity_type="firm_client",
        entity_id=fc.id,
        request_id=request_id,
        after={"claimExpiresAt": claim_expires_at.isoformat()},
    )
    return {
        "companyId": company_id,
        "claimToken": raw_claim_token,
        "claimExpiresAt": claim_expires_at.isoformat(),
    }


async def bind_company_to_firm(
    session: AsyncSession,
    *,
    user_id: str,
    bind_code: str,
    company_id: str,
    service_tag: str = "",
    note: str = "",
    request_id: str,
) -> dict[str, Any]:
    """路径 B（老板自助建账后授权）：老板输入财税机构 bind_code 绑定当前企业账套。"""
    clean_code = str(bind_code or "").strip().upper()
    if not clean_code:
        raise AccountingError("BIND_CODE_REQUIRED", "请输入财税机构绑定码", 422)

    firm = (
        await session.execute(
            select(Firm).where(Firm.bind_code == clean_code, Firm.status == "active")
        )
    ).scalar_one_or_none()
    if firm is None:
        raise AccountingError("FIRM_NOT_FOUND", "绑定码无效或对应财税机构已停用", 404)

    company = await session.get(Company, company_id)
    if company is None:
        raise AccountingError(NOT_FOUND, "企业账套不存在", 404)
    if not await _is_company_owner(session, company, user_id):
        raise AccountingError(FORBIDDEN, "仅企业所有者（老板）可将账套绑定至财税机构", 403)

    existing = await get_active_firm_binding(session, company_id)
    if existing is not None:
        raise AccountingError("COMPANY_ALREADY_BOUND", "该账套已绑定财税机构，如需更换请先解除绑定", 409)

    now_dt = _utcnow()
    fc = FirmClient(
        firm_id=firm.id,
        company_id=company_id,
        assigned_accountant_id=None,
        onboarding_source="owner_bound",
        claimed_by=user_id,
        claimed_at=now_dt,
        service_tag=str(service_tag or "").strip(),
        note=str(note or "").strip(),
        status="active",
        created_by=user_id,
    )
    session.add(fc)
    await session.flush()

    await record_audit(
        session,
        company_id=company_id,
        user_id=user_id,
        action="firm_client_bound",
        entity_type="firm_client",
        entity_id=fc.id,
        request_id=request_id,
        after={
            "firmId": firm.id,
            "firmName": firm.name,
            "companyId": company_id,
            "onboardingSource": "owner_bound",
        },
    )
    return {
        "id": fc.id,
        "firm": _serialize_firm(firm),
        "companyId": company_id,
        "onboardingSource": "owner_bound",
        "boundAt": now_dt.isoformat(),
    }


def _check_claim_valid(fc: FirmClient | None) -> FirmClient:
    if fc is None or fc.status != "active":
        raise AccountingError("INVALID_CLAIM_TOKEN", "认领链接无效或已失效", 404)
    if fc.claimed_by is not None:
        raise AccountingError("CLAIM_TOKEN_ALREADY_USED", "该账套已被认领，无需重复操作", 409)
    expires_at = fc.claim_expires_at
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at is None or expires_at <= _utcnow():
        raise AccountingError("CLAIM_TOKEN_EXPIRED", "认领链接已过期，请联系财税机构重新生成", 410)
    return fc


async def preview_claim_token(session: AsyncSession, *, raw_token: str) -> dict[str, Any]:
    if not str(raw_token or "").strip():
        raise AccountingError("INVALID_CLAIM_TOKEN", "缺少认领凭证", 422)
    digest = _hash_token(raw_token)
    row = (
        await session.execute(
            select(FirmClient, Firm, Company)
            .join(Firm, Firm.id == FirmClient.firm_id)
            .join(Company, Company.company_id == FirmClient.company_id)
            .where(FirmClient.claim_token_hash == digest)
        )
    ).first()
    if row is None:
        raise AccountingError("INVALID_CLAIM_TOKEN", "认领链接无效或已失效", 404)
    fc, firm, company = row
    _check_claim_valid(fc)
    return {
        "companyId": company.company_id,
        "companyName": str((company.payload or {}).get("name") or company.company_id),
        "firmId": firm.id,
        "firmName": firm.name,
        "expiresAt": fc.claim_expires_at.isoformat() if fc.claim_expires_at else None,
    }


async def claim_firm_client(
    session: AsyncSession,
    *,
    user_id: str,
    raw_token: str,
    request_id: str,
) -> dict[str, Any]:
    """路径 A（代建认领）：老板凭一次性认领链接接管公司所有者权限。"""
    if not str(raw_token or "").strip():
        raise AccountingError("INVALID_CLAIM_TOKEN", "缺少认领凭证", 422)
    user = await _ensure_user_exists(session, user_id)
    digest = _hash_token(raw_token)
    row = (
        await session.execute(
            select(FirmClient, Firm, Company)
            .join(Firm, Firm.id == FirmClient.firm_id)
            .join(Company, Company.company_id == FirmClient.company_id)
            .where(FirmClient.claim_token_hash == digest)
        )
    ).first()
    if row is None:
        raise AccountingError("INVALID_CLAIM_TOKEN", "认领链接无效或已失效", 404)
    fc, firm, company = row
    _check_claim_valid(fc)

    old_owner_id = company.owner_user_id
    now_dt = _utcnow()
    company.owner_user_id = user_id
    company.updated_at = now_dt.isoformat()

    # 授予认领人 owner 权限
    claimant_member = await session.get(
        CompanyMember, {"company_id": company.company_id, "user_id": user_id}
    )
    if claimant_member is None:
        session.add(
            CompanyMember(
                company_id=company.company_id,
                user_id=user_id,
                role="owner",
                status="active",
            )
        )
    else:
        claimant_member.role = "owner"
        claimant_member.status = "active"
        claimant_member.updated_at = now_dt

    # 降级/清理原代建人的 owner 身份（若原代建人同时是主办会计，保留 accountant；若是机构主管仍保留穿透权限）
    if old_owner_id and old_owner_id != user_id:
        old_member = await session.get(
            CompanyMember, {"company_id": company.company_id, "user_id": old_owner_id}
        )
        if old_member is not None:
            old_member.role = "accountant"
            old_member.status = (
                "active" if fc.assigned_accountant_id == old_owner_id else "disabled"
            )
            old_member.updated_at = now_dt

    fc.claimed_by = user_id
    fc.claimed_at = now_dt
    fc.claim_token_hash = None
    fc.claim_expires_at = None
    fc.updated_at = now_dt

    user.current_company_id = company.company_id
    user.updated_at = now_dt.isoformat()
    await session.flush()

    await record_audit(
        session,
        company_id=company.company_id,
        user_id=user_id,
        action="firm_client_claimed",
        entity_type="firm_client",
        entity_id=fc.id,
        request_id=request_id,
        before={"ownerUserId": old_owner_id, "claimed": False},
        after={"ownerUserId": user_id, "claimed": True, "firmId": firm.id},
    )

    access_token = create_access_token({"sub": user_id, "company_id": company.company_id})
    return {
        "accessToken": access_token,
        "companyId": company.company_id,
        "companyName": str((company.payload or {}).get("name") or company.company_id),
        "firm": _serialize_firm(firm),
        "role": "owner",
    }


async def assign_firm_client(
    session: AsyncSession,
    *,
    operator_user_id: str,
    company_id: str,
    assigned_accountant_id: str | None,
    request_id: str,
) -> dict[str, Any]:
    firm, _ = await require_firm_member(session, operator_user_id, require_admin=True)
    fc = (
        await session.execute(
            select(FirmClient).where(
                FirmClient.firm_id == firm.id,
                FirmClient.company_id == company_id,
                FirmClient.status == "active",
            )
        )
    ).scalar_one_or_none()
    if fc is None:
        raise AccountingError(NOT_FOUND, "未找到该客户账套绑定记录", 404)

    clean_acct_id = str(assigned_accountant_id or "").strip() or None
    if clean_acct_id:
        acct_member = await session.get(
            FirmMember, {"firm_id": firm.id, "user_id": clean_acct_id}
        )
        if acct_member is None or acct_member.status != "active":
            raise AccountingError("INVALID_ACCOUNTANT", "主办会计必须是当前机构的在职成员", 422)

    old_acct_id = fc.assigned_accountant_id
    company = await session.get(Company, company_id)
    if company is None:
        raise AccountingError(NOT_FOUND, "企业账套不存在", 404)

    fc.assigned_accountant_id = clean_acct_id
    fc.updated_at = _utcnow()
    await _sync_accountant_company_member(
        session,
        company=company,
        old_accountant_id=old_acct_id,
        new_accountant_id=clean_acct_id,
    )

    await record_audit(
        session,
        company_id=company_id,
        user_id=operator_user_id,
        action="firm_client_assigned",
        entity_type="firm_client",
        entity_id=fc.id,
        request_id=request_id,
        before={"assignedAccountantId": old_acct_id},
        after={"assignedAccountantId": clean_acct_id},
    )

    return {
        "companyId": company_id,
        "assignedAccountantId": clean_acct_id,
    }


async def unbind_firm_client(
    session: AsyncSession,
    *,
    user_id: str,
    company_id: str,
    reason: str = "",
    request_id: str,
) -> dict[str, Any]:
    binding = await get_active_firm_binding(session, company_id)
    if binding is None:
        raise AccountingError(NOT_FOUND, "该账套未绑定财税机构", 404)
    fc, firm = binding
    company = await session.get(Company, company_id)
    if company is None:
        raise AccountingError(NOT_FOUND, "企业账套不存在", 404)

    is_owner = await _is_company_owner(session, company, user_id)
    is_admin = await is_firm_admin_for_company(session, user_id=user_id, company_id=company_id)
    if not (is_owner or is_admin):
        raise AccountingError(FORBIDDEN, "仅企业所有者或财税机构主管可解除绑定", 403)

    old_acct_id = fc.assigned_accountant_id
    fc.status = "unbound"
    fc.claim_token_hash = None
    fc.claim_expires_at = None
    fc.updated_at = _utcnow()
    await _sync_accountant_company_member(
        session,
        company=company,
        old_accountant_id=old_acct_id,
        new_accountant_id=None,
    )

    await record_audit(
        session,
        company_id=company_id,
        user_id=user_id,
        action="firm_client_unbound",
        entity_type="firm_client",
        entity_id=fc.id,
        request_id=request_id,
        before={"firmId": firm.id, "assignedAccountantId": old_acct_id, "status": "active"},
        after={"firmId": firm.id, "status": "unbound"},
        reason=str(reason or "").strip() or None,
    )

    return {
        "companyId": company_id,
        "firmId": firm.id,
        "status": "unbound",
    }


async def enter_firm_client(
    session: AsyncSession,
    *,
    user_id: str,
    company_id: str,
    request_id: str,
) -> dict[str, Any]:
    """财税主管/主办会计一键进入指定客户账套，签发该账套的新 JWT。"""
    firm, member = await require_firm_member(session, user_id)
    fc = (
        await session.execute(
            select(FirmClient).where(
                FirmClient.firm_id == firm.id,
                FirmClient.company_id == company_id,
                FirmClient.status == "active",
            )
        )
    ).scalar_one_or_none()
    if fc is None:
        raise AccountingError(NOT_FOUND, "该客户账套不在当前财税机构名下", 404)
    if member.role != "admin" and fc.assigned_accountant_id != user_id:
        raise AccountingError(FORBIDDEN, "无权进入未分配给您的客户账套", 403)

    company = await session.get(Company, company_id)
    if company is None:
        raise AccountingError(NOT_FOUND, "企业账套不存在", 404)
    user = await _ensure_user_exists(session, user_id)
    user.current_company_id = company_id
    user.updated_at = _iso_now()
    await session.flush()

    access_token = create_access_token({"sub": user_id, "company_id": company_id})
    return {
        "accessToken": access_token,
        "companyId": company_id,
        "companyName": str((company.payload or {}).get("name") or company_id),
        "firm": _serialize_firm(firm),
        "role": "accountant",
        "firmRole": member.role,
    }


async def get_company_firm_binding(
    session: AsyncSession, *, company_id: str
) -> dict[str, Any]:
    """查询当前账套的财税机构绑定状态（供老板在企业设置/结账向导展示）。"""
    binding = await get_active_firm_binding(session, company_id)
    if binding is None:
        return {"bound": False, "firm": None, "binding": None}
    fc, firm = binding
    accountant_name = ""
    if fc.assigned_accountant_id:
        fm = await session.get(
            FirmMember, {"firm_id": firm.id, "user_id": fc.assigned_accountant_id}
        )
        if fm is not None:
            accountant_name = fm.display_name
    return {
        "bound": True,
        "firm": {"id": firm.id, "name": firm.name},
        "binding": {
            "id": fc.id,
            "onboardingSource": fc.onboarding_source,
            "assignedAccountantId": fc.assigned_accountant_id,
            "assignedAccountantName": accountant_name,
            "claimed": fc.claimed_by is not None,
            "createdAt": fc.created_at.isoformat() if fc.created_at else None,
        },
    }


async def _decode_team_invite(
    session: AsyncSession, raw_token: str
) -> tuple[Firm, dict[str, Any]]:
    clean = str(raw_token or "").strip()
    if not clean:
        raise AccountingError("INVALID_TEAM_INVITE", "缺少团队邀请凭证", 422)
    try:
        payload = decode_access_token(clean)
    except ValueError as exc:
        raise AccountingError("INVALID_TEAM_INVITE", "团队邀请链接无效或已过期", 410) from exc

    if payload.get("purpose") != "firm_team_invite":
        raise AccountingError("INVALID_TEAM_INVITE", "团队邀请链接无效", 404)

    firm_id = str(payload.get("firm_id") or "").strip()
    bind_code = str(payload.get("bind_code") or "").strip()
    firm = await session.get(Firm, firm_id)
    if firm is None or firm.status != "active" or firm.bind_code != bind_code:
        raise AccountingError("INVALID_TEAM_INVITE", "团队邀请链接已失效，请联系机构主管重新获取", 404)
    return firm, payload


async def create_team_invite_token(
    session: AsyncSession,
    *,
    operator_user_id: str,
    request_id: str,
) -> dict[str, Any]:
    """机构主管生成可复用的团队邀请链接（默认 14 天有效，加入后默认为主办会计）。"""
    firm, _ = await require_firm_member(session, operator_user_id, require_admin=True)
    expires_seconds = TEAM_INVITE_DAYS * 86400
    expires_at = _utcnow() + timedelta(days=TEAM_INVITE_DAYS)
    invite_token = create_access_token(
        {
            "purpose": "firm_team_invite",
            "firm_id": firm.id,
            "bind_code": firm.bind_code,
            "role": "accountant",
        },
        expires_in=expires_seconds,
    )
    _record_firm_admin_audit(
        session,
        operator_id=operator_user_id,
        action="create_firm_team_invite",
        target_type="firm",
        target_id=firm.id,
        request_id=request_id,
        detail={"firmId": firm.id, "expiresAt": expires_at.isoformat()},
    )
    await session.flush()
    return {
        "firmId": firm.id,
        "firmName": firm.name,
        "inviteToken": invite_token,
        "expiresAt": expires_at.isoformat(),
    }


async def preview_team_invite_token(
    session: AsyncSession, *, raw_token: str
) -> dict[str, Any]:
    firm, payload = await _decode_team_invite(session, raw_token)
    exp_ts = int(payload.get("exp", 0))
    expires_at = (
        datetime.fromtimestamp(exp_ts, tz=timezone.utc).isoformat() if exp_ts > 0 else None
    )
    return {
        "firmId": firm.id,
        "firmName": firm.name,
        "role": "accountant",
        "expiresAt": expires_at,
    }


async def join_firm_by_invite_token(
    session: AsyncSession,
    *,
    user_id: str,
    raw_token: str,
    display_name: str = "",
    request_id: str,
) -> dict[str, Any]:
    """会计通过团队邀请链接自助加入财税机构（默认主办会计角色）。"""
    firm, _ = await _decode_team_invite(session, raw_token)
    user = await _ensure_user_exists(session, user_id)

    other_active = (
        await session.execute(
            select(FirmMember.firm_id)
            .join(Firm, Firm.id == FirmMember.firm_id)
            .where(
                FirmMember.user_id == user_id,
                FirmMember.status == "active",
                Firm.status == "active",
                FirmMember.firm_id != firm.id,
            )
            .limit(1)
        )
    ).first()
    if other_active is not None:
        raise AccountingError("USER_IN_ANOTHER_FIRM", "当前账号已隶属其他财税机构", 409)

    existing = await session.get(FirmMember, {"firm_id": firm.id, "user_id": user_id})
    if existing is not None:
        if existing.status == "active":
            return {
                "alreadyMember": True,
                "firm": _serialize_firm(firm),
                "member": {
                    "userId": existing.user_id,
                    "role": existing.role,
                    "displayName": existing.display_name,
                    "status": existing.status,
                },
            }
        raise AccountingError(
            "MEMBER_DISABLED",
            "您的账号已被该机构停用，如需恢复请联系机构主管",
            403,
        )

    resolved_name = (
        str(display_name or "").strip()
        or user.nickname
        or _mask_phone(user.phone)
        or user_id
    )
    member = FirmMember(
        firm_id=firm.id,
        user_id=user_id,
        role="accountant",
        display_name=resolved_name,
        status="active",
    )
    session.add(member)
    await session.flush()

    _record_firm_admin_audit(
        session,
        operator_id=user_id,
        action="join_firm_by_invite",
        target_type="firm_member",
        target_id=f"{firm.id}:{user_id}",
        request_id=request_id,
        detail={
            "firmId": firm.id,
            "userId": user_id,
            "role": member.role,
            "displayName": member.display_name,
        },
    )
    await session.flush()

    return {
        "alreadyMember": False,
        "firm": _serialize_firm(firm),
        "member": {
            "userId": member.user_id,
            "role": member.role,
            "displayName": member.display_name,
            "status": member.status,
        },
    }
