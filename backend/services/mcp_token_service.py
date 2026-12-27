# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""MCP 个人访问令牌（PAT）签发与校验。

安全模型（见《MCP接入方案.md》§3.2）：
- 库里只存 sha256(token_hash)，明文 `sbk_*` 仅签发时返回一次；
- token 绑定单一公司作用域 + scopes（M0 仅 read）；
- 校验失败（不存在/吊销/过期/用户被禁用）统一返回 None，不区分原因。
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from deps.auth import AuthContext
from db.models import MCPAccessToken
from db.session import session_scope

TOKEN_PREFIX = "sbk_"
DEFAULT_SCOPES = "read"
DEFAULT_EXPIRES_DAYS = 365
# scope 常量单一出处（agent/mcp_server 与 routers/mcp_tokens 共用）
SCOPE_READ = "read"
SCOPE_WRITE = "write:draft"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def hash_token(raw: str) -> str:
    normalized = raw.strip()
    if normalized.lower().startswith("bearer "):
        normalized = normalized.split(" ", 1)[1].strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


@dataclass
class PatIdentity:
    """一次通过校验的 PAT 身份。"""

    context: AuthContext
    token_id: str
    scopes: frozenset[str]

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes


async def issue_token(
    *,
    user_id: str,
    company_id: str,
    name: str,
    scopes: str = DEFAULT_SCOPES,
    expires_days: int | None = DEFAULT_EXPIRES_DAYS,
) -> tuple[str, MCPAccessToken]:
    """签发新 PAT，返回 (明文 token, 落库行)。明文仅此一次。"""
    raw = TOKEN_PREFIX + secrets.token_urlsafe(32)
    row = MCPAccessToken(
        user_id=user_id,
        company_id=company_id,
        name=name or "default",
        token_hash=hash_token(raw),
        scopes=scopes or DEFAULT_SCOPES,
        expires_at=_utcnow() + timedelta(days=expires_days) if expires_days else None,
    )
    async with session_scope() as session:
        session.add(row)
        await session.flush()
    return raw, row


def _is_active_token_row(row: MCPAccessToken | None) -> bool:
    if row is None or row.revoked_at is not None:
        return False
    expires_at = row.expires_at
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at is not None and expires_at <= _utcnow():
        return False
    return True


async def get_company_role(session, *, user_id: str, company_id: str) -> str | None:
    """查询用户在指定公司的有效角色；无访问权返回 None。

    与 ensure_tenant 门禁严格同口径：
    - 成员行存在时：仅 status == 'active' 返回 member.role（owner 行被停用同样拒绝）；
    - 成员行缺失且 company.owner_user_id == user_id 时返回 'owner'；
    - 其余返回 None。
    """
    from sqlalchemy import select

    from db.models import Company, CompanyMember

    if not company_id:
        return None

    member = (
        await session.execute(
            select(CompanyMember.status, CompanyMember.role).where(
                CompanyMember.user_id == user_id,
                CompanyMember.company_id == company_id,
            )
        )
    ).first()
    if member is not None:
        return str(member[1]) if member[0] == "active" else None

    owner = (
        await session.execute(
            select(Company.owner_user_id).where(Company.company_id == company_id)
        )
    ).first()
    if owner is not None and owner[0] == user_id:
        return "owner"
    from services.firm_service import is_firm_admin_for_company

    if await is_firm_admin_for_company(session, user_id=user_id, company_id=company_id):
        return "accountant"
    return None


async def has_company_access(session, *, user_id: str, company_id: str) -> bool:
    """用户对该公司的访问权，与 ensure_tenant 门禁严格同口径。"""
    return (await get_company_role(session, user_id=user_id, company_id=company_id)) is not None


async def validate_token(raw: str) -> PatIdentity | None:
    """校验 Bearer 凭证；任何失败（未知/吊销/过期/禁用/公司错绑）返回 None。"""
    if not raw or not raw.strip():
        return None
    digest = hash_token(raw)

    from sqlalchemy import select

    from db.models import AuthUser

    async with session_scope() as session:
        row = (
            await session.execute(
                select(MCPAccessToken).where(MCPAccessToken.token_hash == digest)
            )
        ).scalars().first()
        if not _is_active_token_row(row):
            return None

        # 与 require_auth 同口径：被禁用账号的 token 立即失效
        flags = (
            await session.execute(
                select(AuthUser.is_disabled).where(AuthUser.user_id == row.user_id)
            )
        ).first()
        if flags is None or flags[0]:
            return None

        # 与 ensure_tenant 同口径：持有人必须是绑定公司的 owner/有效成员。
        # 离线签发路径（如开发脚本）曾造出「测试账号令牌绑到他人公司」的错绑，
        # 读类工具只按 company_id 过滤，不校验此处就会跨账号读账本（2026-10-20）。
        role = await get_company_role(session=session, user_id=row.user_id, company_id=row.company_id)
        if role is None:
            return None

        row.last_used_at = _utcnow()
        return PatIdentity(
            context=AuthContext(user_id=row.user_id, company_id=row.company_id, role=role),
            token_id=row.id,
            scopes=frozenset(s.strip() for s in row.scopes.split(",") if s.strip()),
        )


async def verify_token_alive_role(token_id: str) -> str | None:
    """复核已签发 token_id 是否仍然有效，并返回持有人在绑定公司的最新角色（失效返回 None）。

    用于 stdio 模式等长驻进程在工具调用时复核（避免启动后吊销、禁用或角色降级仍被滥用），
    同时刷新 last_used_at。
    """
    from sqlalchemy import select

    from db.models import AuthUser
    from db.session import session_scope

    async with session_scope() as session:
        row = await session.get(MCPAccessToken, token_id)
        if not _is_active_token_row(row):
            return None

        flags = (
            await session.execute(
                select(AuthUser.is_disabled).where(AuthUser.user_id == row.user_id)
            )
        ).first()
        if flags is None or flags[0]:
            return None

        role = await get_company_role(session=session, user_id=row.user_id, company_id=row.company_id)
        if role is None:
            return None

        row.last_used_at = _utcnow()
        return role


async def verify_token_alive(token_id: str) -> bool:
    """复核已签发 token_id 是否仍然有效（未吊销/未过期/用户未禁用/公司未错绑），并刷新 last_used_at。"""
    return (await verify_token_alive_role(token_id)) is not None


async def list_tokens(*, user_id: str) -> list[dict]:
    """列出用户自己的令牌（不含 hash），按创建时间倒序，附带绑定公司名称。"""
    from sqlalchemy import select

    from db.models import Company
    from db.session import session_scope

    async with session_scope() as session:
        rows = (
            await session.execute(
                select(MCPAccessToken, Company.payload)
                .outerjoin(Company, Company.company_id == MCPAccessToken.company_id)
                .where(MCPAccessToken.user_id == user_id)
                .order_by(MCPAccessToken.created_at.desc())
            )
        ).all()
        return [
            {
                "id": row.id,
                "name": row.name,
                "companyId": row.company_id,
                "companyName": str(company_payload.get("name") or "") if isinstance(company_payload, dict) else "",
                "scopes": row.scopes,
                "lastUsedAt": row.last_used_at.isoformat() if row.last_used_at else None,
                "expiresAt": row.expires_at.isoformat() if row.expires_at else None,
                "revokedAt": row.revoked_at.isoformat() if row.revoked_at else None,
                "createdAt": row.created_at.isoformat() if row.created_at else None,
            }
            for row, company_payload in rows
        ]


async def is_company_member(*, user_id: str, company_id: str) -> bool:
    """校验用户是否可访问该公司（owner 或**有效**成员），签发令牌前必须通过。

    与产品访问门禁同口径：`ensure_tenant` 只放行 owner 与 `status == 'active'` 的成员，
    被 owner 停用（status='disabled'）的成员不应再能签发令牌。仅查行存在会
    让签发门禁弱于数据门禁（2026-10-12 修正）；owner 无成员行时与 ensure_tenant
    的自动补建口径保持一致放行（2026-10-20 收敛为统一的 has_company_access）。
    """
    async with session_scope() as session:
        return await has_company_access(session=session, user_id=user_id, company_id=company_id)


async def get_user_company_role(*, user_id: str, company_id: str) -> str | None:
    """独立查询用户在目标公司的有效角色（供签发 MCP 令牌等路由校验）。"""
    async with session_scope() as session:
        return await get_company_role(session=session, user_id=user_id, company_id=company_id)


async def revoke_token(
    *,
    token_id: str,
    user_id: str,
    company_id: str | None = None,
    allow_company_owner: bool = False,
) -> bool:
    """吊销 token（本人可吊销，或企业所有者可吊销本公司名下令牌），返回是否发生实际变更。"""
    async with session_scope() as session:
        row = await session.get(MCPAccessToken, token_id)
        if row is None or row.revoked_at is not None:
            return False
        if row.user_id != user_id:
            if not (allow_company_owner and company_id and row.company_id == company_id):
                return False
        row.revoked_at = _utcnow()
        return True
