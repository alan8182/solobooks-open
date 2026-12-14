# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""企业成员与邀请管理路由。"""
from __future__ import annotations

from uuid import uuid4

from fastapi import APIRouter, Depends, Header, Request
from sqlalchemy.ext.asyncio import AsyncSession

from core.errors import FORBIDDEN, AccountingError
from db.session import get_db_session
from deps.auth import AuthContext, require_auth, require_user_auth
from models.schemas import (
    CompanyInvitationCreate,
    CompanyMemberCreate,
    CompanyMemberUpdate,
)
from services.accounting_core_service import (
    get_idempotent_response,
    save_idempotent_response,
)
from services import member_service as svc

router = APIRouter(prefix="/api/auth", tags=["members"])


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", None) or request.headers.get("X-Request-Id") or str(uuid4())


@router.get("/companies/{company_id}/members")
async def list_members_route(
    company_id: str,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    if company_id != ctx.company_id:
        raise AccountingError(FORBIDDEN, "不能查看其他企业成员", 403)
    return await svc.list_members(session, company_id, ctx.user_id)


@router.post("/companies/{company_id}/members")
async def add_member_route(
    company_id: str,
    body: CompanyMemberCreate,
    request: Request,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    if company_id != ctx.company_id:
        raise AccountingError(FORBIDDEN, "不能管理其他企业成员", 403)
    operation = f"upsert_member:{body.userId}"
    payload = body.model_dump()
    cached = await get_idempotent_response(
        session, company_id=company_id, key=idempotency_key, operation=operation, payload=payload
    )
    if cached is not None:
        return cached
    response = await svc.upsert_member(
        session,
        company_id,
        ctx.user_id,
        target_user_id=body.userId,
        role=body.role,
        request_id=_request_id(request),
    )
    await save_idempotent_response(
        session,
        company_id=company_id,
        key=idempotency_key,
        operation=operation,
        payload=payload,
        status=200,
        response=response,
    )
    return response


@router.patch("/companies/{company_id}/members/{user_id}")
async def update_member_route(
    company_id: str,
    user_id: str,
    body: CompanyMemberUpdate,
    request: Request,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    if company_id != ctx.company_id:
        raise AccountingError(FORBIDDEN, "不能管理其他企业成员", 403)
    operation = f"update_member:{user_id}"
    payload = body.model_dump(exclude_unset=True)
    cached = await get_idempotent_response(
        session, company_id=company_id, key=idempotency_key, operation=operation, payload=payload
    )
    if cached is not None:
        return cached
    response = await svc.update_member(
        session,
        company_id,
        ctx.user_id,
        target_user_id=user_id,
        role=body.role,
        status=body.status,
        request_id=_request_id(request),
    )
    await save_idempotent_response(
        session,
        company_id=company_id,
        key=idempotency_key,
        operation=operation,
        payload=payload,
        status=200,
        response=response,
    )
    return response


@router.delete("/companies/{company_id}/members/{user_id}")
async def delete_member_route(
    company_id: str,
    user_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    if company_id != ctx.company_id:
        raise AccountingError(FORBIDDEN, "不能管理其他企业成员", 403)
    return await svc.remove_member(
        session,
        company_id,
        ctx.user_id,
        target_user_id=user_id,
        request_id=_request_id(request),
    )


@router.post("/companies/{company_id}/leave")
async def leave_company_route(
    company_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_user_auth),
    session: AsyncSession = Depends(get_db_session),
):
    """受邀成员主动退出协作企业。"""
    return await svc.leave_company(
        session,
        company_id,
        ctx.user_id,
        request_id=_request_id(request),
    )


@router.post("/companies/{company_id}/invitations")
async def create_invitation_route(
    company_id: str,
    body: CompanyInvitationCreate,
    request: Request,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    if company_id != ctx.company_id:
        raise AccountingError(FORBIDDEN, "不能为其他企业发起邀请", 403)
    return await svc.create_invitation(
        session,
        company_id,
        ctx.user_id,
        role=body.role,
        invitee_phone=body.inviteePhone,
        note=body.note,
        expires_in_days=body.expiresInDays,
        request_id=_request_id(request),
    )


@router.get("/companies/{company_id}/invitations")
async def list_invitations_route(
    company_id: str,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    if company_id != ctx.company_id:
        raise AccountingError(FORBIDDEN, "不能查看其他企业邀请", 403)
    return await svc.list_invitations(session, company_id, ctx.user_id)


@router.post("/companies/{company_id}/invitations/{invitation_id}/revoke")
async def revoke_invitation_route(
    company_id: str,
    invitation_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    if company_id != ctx.company_id:
        raise AccountingError(FORBIDDEN, "不能撤销其他企业邀请", 403)
    return await svc.revoke_invitation(
        session,
        company_id,
        invitation_id,
        ctx.user_id,
        request_id=_request_id(request),
    )


@router.get("/invitations/{token}")
async def get_invitation_preview_route(
    token: str,
    session: AsyncSession = Depends(get_db_session),
):
    """公开只读接口：返回脱敏邀请概览，供受邀人确认加入。"""
    return await svc.get_invitation_preview(session, token)


@router.post("/invitations/{token}/accept")
async def accept_invitation_route(
    token: str,
    request: Request,
    ctx: AuthContext = Depends(require_user_auth),
    session: AsyncSession = Depends(get_db_session),
):
    """接受企业邀请并签发携带目标企业上下文的新 JWT。"""
    return await svc.accept_invitation(
        session,
        token,
        ctx.user_id,
        request_id=_request_id(request),
    )
