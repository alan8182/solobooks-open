# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""企业多账号成员与邀请管理服务。"""
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from config import JWT_EXPIRES_IN
from core.errors import FORBIDDEN, NOT_FOUND, AccountingError
from db.models import AuthUser, Company, CompanyInvitation, CompanyMember, MCPAccessToken
from db.session import session_scope
from services.accounting_core_service import ensure_tenant, record_audit, require_role
from services.token_service import create_access_token

INVITABLE_ROLES = frozenset({"accountant", "preparer", "viewer"})
_PHONE_RE = re.compile(r"^1\d{10}$")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def hash_invite_token(raw: str) -> str:
    return hashlib.sha256((raw or "").strip().encode("utf-8")).hexdigest()


def mask_phone(phone: str | None) -> str:
    text = (phone or "").strip()
    if not text:
        return ""
    if len(text) >= 7:
        return f"{text[:3]}****{text[-4:]}"
    return text[:2] + "***"


def normalize_optional_phone(phone: str | None) -> str:
    text = (phone or "").strip()
    if not text:
        return ""
    if not _PHONE_RE.match(text):
        raise AccountingError("INVALID_PHONE", "请输入正确的 11 位手机号", 422)
    return text


async def is_valid_pending_invitation(token: str | None) -> bool:
    """登录/注册链路判断：是否为有效且未过期的待接受邀请。"""
    cleaned = (token or "").strip()
    if not cleaned:
        return False
    digest = hash_invite_token(cleaned)
    async with session_scope() as session:
        inv = (
            await session.execute(
                select(CompanyInvitation).where(CompanyInvitation.token_hash == digest)
            )
        ).scalar_one_or_none()
        if inv is None or inv.status != "pending":
            return False
        exp = _as_utc(inv.expires_at)
        return exp is not None and exp > _utcnow()


async def list_members(session: AsyncSession, company_id: str, actor_user_id: str) -> dict[str, Any]:
    company, _ = await ensure_tenant(session, company_id, actor_user_id)
    rows = (
        await session.execute(
            select(CompanyMember, AuthUser)
            .outerjoin(AuthUser, AuthUser.user_id == CompanyMember.user_id)
            .where(CompanyMember.company_id == company_id)
            .order_by(CompanyMember.created_at.asc())
        )
    ).all()

    members: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for member, user in rows:
        seen_ids.add(member.user_id)
        is_owner = member.user_id == company.owner_user_id or member.role == "owner"
        members.append(
            {
                "userId": member.user_id,
                "role": member.role,
                "status": member.status,
                "isOwner": is_owner,
                "nickname": (user.nickname if user else "") or "",
                "avatar": (user.avatar if user else "") or "",
                "phoneMasked": mask_phone(user.phone if user else ""),
                "joinedAt": member.created_at.isoformat() if member.created_at else None,
            }
        )

    if company.owner_user_id and company.owner_user_id not in seen_ids:
        owner_user = await session.get(AuthUser, company.owner_user_id)
        members.insert(
            0,
            {
                "userId": company.owner_user_id,
                "role": "owner",
                "status": "active",
                "isOwner": True,
                "nickname": (owner_user.nickname if owner_user else "") or "",
                "avatar": (owner_user.avatar if owner_user else "") or "",
                "phoneMasked": mask_phone(owner_user.phone if owner_user else ""),
                "joinedAt": company.created_at,
            },
        )

    members.sort(key=lambda item: (0 if item["isOwner"] else 1, item.get("joinedAt") or ""))
    return {
        "members": members,
        "postingPolicy": company.posting_policy or "owner_self_post",
    }


async def upsert_member(
    session: AsyncSession,
    company_id: str,
    actor_user_id: str,
    *,
    target_user_id: str,
    role: str,
    request_id: str,
) -> dict[str, Any]:
    company, _ = await ensure_tenant(session, company_id, actor_user_id)
    await require_role(session, company_id, actor_user_id, {"owner"})
    if role not in INVITABLE_ROLES:
        raise AccountingError("INVALID_ROLE", "不支持的目标角色", 422)
    if target_user_id == company.owner_user_id:
        raise AccountingError(FORBIDDEN, "不能修改企业所有者的成员角色", 403)
    if await session.get(AuthUser, target_user_id) is None:
        raise AccountingError(NOT_FOUND, "目标用户不存在", 404)

    member = await session.get(CompanyMember, {"company_id": company_id, "user_id": target_user_id})
    if member is None:
        member = CompanyMember(
            company_id=company_id,
            user_id=target_user_id,
            role=role,
            status="active",
        )
        session.add(member)
    else:
        member.role = role
        member.status = "active"
    await session.flush()
    await record_audit(
        session,
        company_id=company_id,
        user_id=actor_user_id,
        action="upsert_company_member",
        entity_type="company_member",
        entity_id=target_user_id,
        request_id=request_id,
        after={"role": member.role, "status": member.status},
    )
    return {"userId": member.user_id, "role": member.role, "status": member.status}


async def update_member(
    session: AsyncSession,
    company_id: str,
    actor_user_id: str,
    *,
    target_user_id: str,
    role: str | None,
    status: str | None,
    request_id: str,
) -> dict[str, Any]:
    company, _ = await ensure_tenant(session, company_id, actor_user_id)
    await require_role(session, company_id, actor_user_id, {"owner"})
    member = await session.get(CompanyMember, {"company_id": company_id, "user_id": target_user_id})
    if member is None:
        raise AccountingError(NOT_FOUND, "企业成员不存在", 404)
    if member.role == "owner" or target_user_id == company.owner_user_id:
        raise AccountingError(FORBIDDEN, "不能停用或降级企业所有者", 403)
    if role is not None and role not in INVITABLE_ROLES:
        raise AccountingError("INVALID_ROLE", "不支持的目标角色", 422)

    before = {"role": member.role, "status": member.status}
    if role is not None:
        member.role = role
    if status is not None:
        member.status = status
    await session.flush()

    if member.status == "disabled":
        await session.execute(
            update(AuthUser)
            .where(AuthUser.user_id == target_user_id, AuthUser.current_company_id == company_id)
            .values(current_company_id="")
        )

    after = {"role": member.role, "status": member.status}
    await record_audit(
        session,
        company_id=company_id,
        user_id=actor_user_id,
        action="update_company_member",
        entity_type="company_member",
        entity_id=target_user_id,
        request_id=request_id,
        before=before,
        after=after,
    )
    return {"userId": member.user_id, **after}


async def _revoke_member_mcp_tokens(
    session: AsyncSession, company_id: str, user_id: str, now: datetime
) -> int:
    """吊销指定成员在该企业下尚未吊销的 MCP PAT 令牌。"""
    res = await session.execute(
        update(MCPAccessToken)
        .where(
            MCPAccessToken.company_id == company_id,
            MCPAccessToken.user_id == user_id,
            MCPAccessToken.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    return int(getattr(res, "rowcount", 0) or 0)


async def remove_member(
    session: AsyncSession,
    company_id: str,
    actor_user_id: str,
    *,
    target_user_id: str,
    request_id: str,
) -> dict[str, Any]:
    company, _ = await ensure_tenant(session, company_id, actor_user_id)
    await require_role(session, company_id, actor_user_id, {"owner"})
    member = await session.get(CompanyMember, {"company_id": company_id, "user_id": target_user_id})
    if member is None:
        raise AccountingError(NOT_FOUND, "企业成员不存在", 404)
    if member.role == "owner" or target_user_id == company.owner_user_id:
        raise AccountingError(FORBIDDEN, "不能取消企业所有者的授权", 403)

    before = {"role": member.role, "status": member.status}
    await session.delete(member)
    await session.flush()

    await session.execute(
        update(AuthUser)
        .where(AuthUser.user_id == target_user_id, AuthUser.current_company_id == company_id)
        .values(current_company_id="")
    )
    revoked_tokens = await _revoke_member_mcp_tokens(session, company_id, target_user_id, _utcnow())

    await record_audit(
        session,
        company_id=company_id,
        user_id=actor_user_id,
        action="remove_company_member",
        entity_type="company_member",
        entity_id=target_user_id,
        request_id=request_id,
        before=before,
        after={"removed": True, "revokedMcpTokens": revoked_tokens},
    )
    return {"userId": target_user_id, "role": before["role"], "status": "removed", "removed": True}


async def leave_company(
    session: AsyncSession,
    company_id: str,
    actor_user_id: str,
    *,
    request_id: str,
) -> dict[str, Any]:
    company = await session.get(Company, company_id)
    if company is None:
        raise AccountingError(NOT_FOUND, "企业不存在", 404)
    if company.owner_user_id == actor_user_id:
        raise AccountingError(FORBIDDEN, "企业所有者不能退出自己的企业", 403)

    member = await session.get(CompanyMember, {"company_id": company_id, "user_id": actor_user_id})
    if member is None:
        raise AccountingError(NOT_FOUND, "您不是该企业的协作成员", 404)
    if member.role == "owner":
        raise AccountingError(FORBIDDEN, "企业所有者不能退出自己的企业", 403)

    before = {"role": member.role, "status": member.status}
    await session.delete(member)
    await session.flush()

    await session.execute(
        update(AuthUser)
        .where(AuthUser.user_id == actor_user_id, AuthUser.current_company_id == company_id)
        .values(current_company_id="")
    )
    revoked_tokens = await _revoke_member_mcp_tokens(session, company_id, actor_user_id, _utcnow())

    await record_audit(
        session,
        company_id=company_id,
        user_id=actor_user_id,
        action="leave_company",
        entity_type="company_member",
        entity_id=actor_user_id,
        request_id=request_id,
        before=before,
        after={"left": True, "revokedMcpTokens": revoked_tokens},
    )
    return {"companyId": company_id, "userId": actor_user_id, "left": True}


def _effective_invitation_status(inv: CompanyInvitation, now: datetime) -> str:
    if inv.status == "pending":
        exp = _as_utc(inv.expires_at)
        if exp is not None and exp <= now:
            return "expired"
    return inv.status


def _serialize_invitation(inv: CompanyInvitation, now: datetime) -> dict[str, Any]:
    return {
        "id": inv.id,
        "role": inv.role,
        "inviteePhoneMasked": mask_phone(inv.invitee_phone),
        "requiresPhoneMatch": bool(inv.invitee_phone),
        "note": inv.note or "",
        "status": _effective_invitation_status(inv, now),
        "expiresAt": _as_utc(inv.expires_at).isoformat() if inv.expires_at else None,
        "acceptedBy": inv.accepted_by,
        "acceptedAt": _as_utc(inv.accepted_at).isoformat() if inv.accepted_at else None,
        "revokedAt": _as_utc(inv.revoked_at).isoformat() if inv.revoked_at else None,
        "createdAt": _as_utc(inv.created_at).isoformat() if inv.created_at else None,
    }


async def create_invitation(
    session: AsyncSession,
    company_id: str,
    actor_user_id: str,
    *,
    role: str,
    invitee_phone: str | None,
    note: str | None,
    expires_in_days: int,
    request_id: str,
) -> dict[str, Any]:
    await ensure_tenant(session, company_id, actor_user_id)
    await require_role(session, company_id, actor_user_id, {"owner"})
    if role not in INVITABLE_ROLES:
        raise AccountingError("INVALID_ROLE", "不支持邀请该角色", 422)
    phone = normalize_optional_phone(invitee_phone)
    cleaned_note = (note or "").strip()[:255]
    days = max(1, min(30, int(expires_in_days or 7)))

    plain = secrets.token_urlsafe(24)
    now = _utcnow()
    expires_at = now + timedelta(days=days)
    inv = CompanyInvitation(
        company_id=company_id,
        token_hash=hash_invite_token(plain),
        role=role,
        invitee_phone=phone,
        note=cleaned_note,
        status="pending",
        invited_by=actor_user_id,
        expires_at=expires_at,
    )
    session.add(inv)
    await session.flush()

    await record_audit(
        session,
        company_id=company_id,
        user_id=actor_user_id,
        action="create_company_invitation",
        entity_type="company_invitation",
        entity_id=inv.id,
        request_id=request_id,
        after={
            "role": role,
            "inviteePhoneMasked": mask_phone(phone),
            "note": cleaned_note,
            "expiresAt": expires_at.isoformat(),
        },
    )
    return {
        **_serialize_invitation(inv, now),
        "token": plain,
        "invitePath": f"/invite/{plain}",
    }


async def list_invitations(
    session: AsyncSession, company_id: str, actor_user_id: str
) -> dict[str, Any]:
    await ensure_tenant(session, company_id, actor_user_id)
    await require_role(session, company_id, actor_user_id, {"owner"})
    rows = (
        await session.execute(
            select(CompanyInvitation)
            .where(CompanyInvitation.company_id == company_id)
            .order_by(CompanyInvitation.created_at.desc())
        )
    ).scalars().all()
    now = _utcnow()
    return {"invitations": [_serialize_invitation(inv, now) for inv in rows]}


async def revoke_invitation(
    session: AsyncSession,
    company_id: str,
    invitation_id: str,
    actor_user_id: str,
    *,
    request_id: str,
) -> dict[str, Any]:
    await ensure_tenant(session, company_id, actor_user_id)
    await require_role(session, company_id, actor_user_id, {"owner"})
    inv = (
        await session.execute(
            select(CompanyInvitation).where(
                CompanyInvitation.id == invitation_id,
                CompanyInvitation.company_id == company_id,
            )
        )
    ).scalar_one_or_none()
    if inv is None:
        raise AccountingError(NOT_FOUND, "邀请记录不存在", 404)
    now = _utcnow()
    eff = _effective_invitation_status(inv, now)
    if eff != "pending":
        raise AccountingError("INVITATION_NOT_PENDING", f"当前邀请状态为 {eff}，不可撤销", 409)
    inv.status = "revoked"
    inv.revoked_at = now
    await session.flush()
    await record_audit(
        session,
        company_id=company_id,
        user_id=actor_user_id,
        action="revoke_company_invitation",
        entity_type="company_invitation",
        entity_id=inv.id,
        request_id=request_id,
        before={"status": "pending"},
        after={"status": "revoked"},
    )
    return _serialize_invitation(inv, now)


async def get_invitation_preview(session: AsyncSession, token: str) -> dict[str, Any]:
    digest = hash_invite_token(token)
    inv = (
        await session.execute(
            select(CompanyInvitation).where(CompanyInvitation.token_hash == digest)
        )
    ).scalar_one_or_none()
    if inv is None:
        raise AccountingError(NOT_FOUND, "邀请链接不存在或已失效", 404)

    company = await session.get(Company, inv.company_id)
    if company is None:
        raise AccountingError(NOT_FOUND, "目标企业已不存在", 404)

    inviter = await session.get(AuthUser, inv.invited_by)
    now = _utcnow()
    payload = company.payload or {}
    company_name = str(payload.get("name") or "未命名企业").strip()
    inviter_name = (
        (inviter.nickname if inviter else "")
        or mask_phone(inviter.phone if inviter else "")
        or "企业所有者"
    )
    return {
        "companyName": company_name,
        "role": inv.role,
        "status": _effective_invitation_status(inv, now),
        "expiresAt": _as_utc(inv.expires_at).isoformat() if inv.expires_at else None,
        "requiresPhoneMatch": bool(inv.invitee_phone),
        "inviteePhoneMasked": mask_phone(inv.invitee_phone),
        "inviterName": inviter_name,
        "note": inv.note or "",
    }


async def accept_invitation(
    session: AsyncSession,
    token: str,
    user_id: str,
    *,
    request_id: str,
) -> dict[str, Any]:
    digest = hash_invite_token(token)
    inv = (
        await session.execute(
            select(CompanyInvitation).where(CompanyInvitation.token_hash == digest)
        )
    ).scalar_one_or_none()
    if inv is None:
        raise AccountingError(NOT_FOUND, "邀请链接不存在或已失效", 404)

    now = _utcnow()
    eff = _effective_invitation_status(inv, now)
    if eff == "revoked":
        raise AccountingError("INVITATION_REVOKED", "该邀请已被撤销", 409)
    if eff == "accepted":
        raise AccountingError("INVITATION_ACCEPTED", "该邀请已被使用，请勿重复接受", 409)
    if eff == "expired":
        raise AccountingError("INVITATION_EXPIRED", "该邀请已过期，请联系企业所有者重新发送", 409)

    user = await session.get(AuthUser, user_id)
    if user is None or user.is_disabled:
        raise AccountingError(FORBIDDEN, "当前账号不可用", 403)

    company = await session.get(Company, inv.company_id)
    if company is None:
        raise AccountingError(NOT_FOUND, "目标企业已不存在", 404)

    if inv.invitee_phone and user.phone != inv.invitee_phone:
        raise AccountingError(
            FORBIDDEN,
            f"该邀请仅限手机号 {mask_phone(inv.invitee_phone)} 使用，请切换对应账号登录后再试",
            403,
        )

    if company.owner_user_id == user_id:
        raise AccountingError(
            "ALREADY_COMPANY_OWNER",
            "您已是该企业的所有者，无需通过邀请加入",
            409,
        )

    # 原子占位：并发接受同一条邀请时只有一个请求能把 status 从 pending 变为 accepted
    cas = await session.execute(
        update(CompanyInvitation)
        .where(CompanyInvitation.id == inv.id, CompanyInvitation.status == "pending")
        .values(status="accepted", accepted_by=user_id, accepted_at=now)
    )
    if int(getattr(cas, "rowcount", 0) or 0) != 1:
        raise AccountingError("INVITATION_ACCEPTED", "该邀请已被使用", 409)

    member = await session.get(
        CompanyMember, {"company_id": inv.company_id, "user_id": user_id}
    )
    before = {"role": member.role, "status": member.status} if member else None
    if member is None:
        member = CompanyMember(
            company_id=inv.company_id,
            user_id=user_id,
            role=inv.role,
            status="active",
        )
        session.add(member)
    else:
        member.role = inv.role
        member.status = "active"

    user.current_company_id = inv.company_id
    await session.flush()

    await record_audit(
        session,
        company_id=inv.company_id,
        user_id=user_id,
        action="accept_company_invitation",
        entity_type="company_invitation",
        entity_id=inv.id,
        request_id=request_id,
        before=before,
        after={"role": inv.role, "status": "active", "userId": user_id},
    )

    access_token = create_access_token({"sub": user_id, "company_id": inv.company_id})
    company_payload = company.payload or {}
    return {
        "access_token": access_token,
        "token_type": "Bearer",
        "user_id": user_id,
        "company_id": inv.company_id,
        "company_name": str(company_payload.get("name") or ""),
        "role": inv.role,
        "expires_in": str(JWT_EXPIRES_IN),
    }
