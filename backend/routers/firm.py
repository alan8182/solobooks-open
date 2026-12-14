# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""财税机构工作台 API 路由（/api/firm/*）。"""
from __future__ import annotations

from typing import Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, Query
from pydantic import BaseModel, Field

from db.session import session_scope
from deps.auth import AuthContext, require_auth, require_user_auth
from services import firm_service

router = APIRouter(prefix="/api/firm", tags=["firm"])


def _req_id(x_request_id: Optional[str]) -> str:
    return (x_request_id or "").strip() or str(uuid4())


class CreateFirmRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    displayName: str = Field(default="", max_length=128)


class AddFirmMemberRequest(BaseModel):
    phone: Optional[str] = Field(default=None, max_length=32)
    userId: Optional[str] = Field(default=None, max_length=128)
    role: str = Field(default="accountant", max_length=32)
    displayName: str = Field(default="", max_length=128)


class UpdateFirmMemberRequest(BaseModel):
    role: Optional[str] = Field(default=None, max_length=32)
    displayName: Optional[str] = Field(default=None, max_length=128)
    status: Optional[str] = Field(default=None, max_length=16)
    reassignToUserId: Optional[str] = Field(default=None, max_length=128)


class CreateFirmClientRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    taxpayerType: str = Field(default="small_scale", max_length=32)
    companyType: str = Field(default="llc", max_length=32)
    startDate: str = Field(default="", max_length=16)
    assignedAccountantId: Optional[str] = Field(default=None, max_length=128)
    serviceTag: str = Field(default="", max_length=64)
    note: str = Field(default="", max_length=255)


class BindCompanyRequest(BaseModel):
    bindCode: str = Field(..., min_length=1, max_length=32)
    companyId: Optional[str] = Field(default=None, max_length=128)
    serviceTag: str = Field(default="", max_length=64)
    note: str = Field(default="", max_length=255)


class ClaimClientRequest(BaseModel):
    token: str = Field(..., min_length=1, max_length=255)


class JoinFirmTeamRequest(BaseModel):
    token: str = Field(..., min_length=1, max_length=1024)
    displayName: str = Field(default="", max_length=128)


class AssignClientRequest(BaseModel):
    assignedAccountantId: Optional[str] = Field(default=None, max_length=128)


class UnbindClientRequest(BaseModel):
    reason: str = Field(default="", max_length=255)


@router.get("/me")
async def get_firm_me(ctx: AuthContext = Depends(require_user_auth)):
    async with session_scope() as session:
        return await firm_service.get_firm_me(session, user_id=ctx.user_id)


@router.post("")
async def create_firm(
    body: CreateFirmRequest,
    ctx: AuthContext = Depends(require_user_auth),
    x_request_id: Optional[str] = Header(default=None, alias="X-Request-Id"),
):
    async with session_scope() as session:
        return await firm_service.create_firm(
            session,
            user_id=ctx.user_id,
            name=body.name,
            display_name=body.displayName,
            request_id=_req_id(x_request_id),
        )


@router.get("/members")
async def list_firm_members(ctx: AuthContext = Depends(require_user_auth)):
    async with session_scope() as session:
        return await firm_service.list_firm_members(session, user_id=ctx.user_id)


@router.post("/members")
async def add_firm_member(
    body: AddFirmMemberRequest,
    ctx: AuthContext = Depends(require_user_auth),
    x_request_id: Optional[str] = Header(default=None, alias="X-Request-Id"),
):
    async with session_scope() as session:
        return await firm_service.add_firm_member(
            session,
            operator_user_id=ctx.user_id,
            phone=body.phone,
            target_user_id=body.userId,
            role=body.role,
            display_name=body.displayName,
            request_id=_req_id(x_request_id),
        )


@router.patch("/members/{target_user_id}")
async def update_firm_member(
    target_user_id: str,
    body: UpdateFirmMemberRequest,
    ctx: AuthContext = Depends(require_user_auth),
    x_request_id: Optional[str] = Header(default=None, alias="X-Request-Id"),
):
    async with session_scope() as session:
        return await firm_service.update_firm_member(
            session,
            operator_user_id=ctx.user_id,
            target_user_id=target_user_id,
            role=body.role,
            display_name=body.displayName,
            status=body.status,
            reassign_to_user_id=body.reassignToUserId,
            request_id=_req_id(x_request_id),
        )


@router.post("/members/invite-token")
async def create_team_invite_token(
    ctx: AuthContext = Depends(require_user_auth),
    x_request_id: Optional[str] = Header(default=None, alias="X-Request-Id"),
):
    async with session_scope() as session:
        return await firm_service.create_team_invite_token(
            session,
            operator_user_id=ctx.user_id,
            request_id=_req_id(x_request_id),
        )


@router.get("/members/invite/preview")
async def preview_team_invite_token(token: str = Query(..., min_length=1)):
    async with session_scope() as session:
        return await firm_service.preview_team_invite_token(session, raw_token=token)


@router.post("/members/join")
async def join_firm_by_invite_token(
    body: JoinFirmTeamRequest,
    ctx: AuthContext = Depends(require_user_auth),
    x_request_id: Optional[str] = Header(default=None, alias="X-Request-Id"),
):
    async with session_scope() as session:
        return await firm_service.join_firm_by_invite_token(
            session,
            user_id=ctx.user_id,
            raw_token=body.token,
            display_name=body.displayName,
            request_id=_req_id(x_request_id),
        )


@router.get("/clients")
async def list_firm_clients(
    month: Optional[str] = Query(default=None),
    accountantId: Optional[str] = Query(default=None),
    reviewStatus: Optional[str] = Query(default=None),
    periodStatus: Optional[str] = Query(default=None),
    keyword: Optional[str] = Query(default=None),
    ctx: AuthContext = Depends(require_user_auth),
):
    async with session_scope() as session:
        return await firm_service.list_firm_clients(
            session,
            user_id=ctx.user_id,
            month=month,
            accountant_id=accountantId,
            review_status=reviewStatus,
            period_status=periodStatus,
            keyword=keyword,
        )


@router.post("/clients")
async def create_firm_client(
    body: CreateFirmClientRequest,
    ctx: AuthContext = Depends(require_user_auth),
    x_request_id: Optional[str] = Header(default=None, alias="X-Request-Id"),
):
    async with session_scope() as session:
        return await firm_service.create_firm_client(
            session,
            operator_user_id=ctx.user_id,
            name=body.name,
            taxpayer_type=body.taxpayerType,
            company_type=body.companyType,
            start_date=body.startDate,
            assigned_accountant_id=body.assignedAccountantId,
            service_tag=body.serviceTag,
            note=body.note,
            request_id=_req_id(x_request_id),
        )


@router.post("/clients/{company_id}/claim-token")
async def regenerate_claim_token(
    company_id: str,
    ctx: AuthContext = Depends(require_user_auth),
    x_request_id: Optional[str] = Header(default=None, alias="X-Request-Id"),
):
    async with session_scope() as session:
        return await firm_service.regenerate_claim_token(
            session,
            operator_user_id=ctx.user_id,
            company_id=company_id,
            request_id=_req_id(x_request_id),
        )


@router.get("/claim/preview")
async def preview_claim_token(token: str = Query(..., min_length=1)):
    async with session_scope() as session:
        return await firm_service.preview_claim_token(session, raw_token=token)


@router.post("/claim")
async def claim_firm_client(
    body: ClaimClientRequest,
    ctx: AuthContext = Depends(require_user_auth),
    x_request_id: Optional[str] = Header(default=None, alias="X-Request-Id"),
):
    async with session_scope() as session:
        return await firm_service.claim_firm_client(
            session,
            user_id=ctx.user_id,
            raw_token=body.token,
            request_id=_req_id(x_request_id),
        )


@router.post("/bind")
async def bind_company_to_firm(
    body: BindCompanyRequest,
    ctx: AuthContext = Depends(require_auth),
    x_request_id: Optional[str] = Header(default=None, alias="X-Request-Id"),
):
    target_company_id = (body.companyId or "").strip() or ctx.company_id
    async with session_scope() as session:
        return await firm_service.bind_company_to_firm(
            session,
            user_id=ctx.user_id,
            bind_code=body.bindCode,
            company_id=target_company_id,
            service_tag=body.serviceTag,
            note=body.note,
            request_id=_req_id(x_request_id),
        )


@router.get("/binding")
async def get_current_company_binding(ctx: AuthContext = Depends(require_auth)):
    async with session_scope() as session:
        return await firm_service.get_company_firm_binding(session, company_id=ctx.company_id)


@router.patch("/clients/{company_id}/assign")
async def assign_firm_client(
    company_id: str,
    body: AssignClientRequest,
    ctx: AuthContext = Depends(require_user_auth),
    x_request_id: Optional[str] = Header(default=None, alias="X-Request-Id"),
):
    async with session_scope() as session:
        return await firm_service.assign_firm_client(
            session,
            operator_user_id=ctx.user_id,
            company_id=company_id,
            assigned_accountant_id=body.assignedAccountantId,
            request_id=_req_id(x_request_id),
        )


@router.post("/clients/{company_id}/unbind")
async def unbind_firm_client(
    company_id: str,
    body: UnbindClientRequest = UnbindClientRequest(),
    ctx: AuthContext = Depends(require_user_auth),
    x_request_id: Optional[str] = Header(default=None, alias="X-Request-Id"),
):
    async with session_scope() as session:
        return await firm_service.unbind_firm_client(
            session,
            user_id=ctx.user_id,
            company_id=company_id,
            reason=body.reason,
            request_id=_req_id(x_request_id),
        )


@router.post("/clients/{company_id}/enter")
async def enter_firm_client(
    company_id: str,
    ctx: AuthContext = Depends(require_user_auth),
    x_request_id: Optional[str] = Header(default=None, alias="X-Request-Id"),
):
    async with session_scope() as session:
        return await firm_service.enter_firm_client(
            session,
            user_id=ctx.user_id,
            company_id=company_id,
            request_id=_req_id(x_request_id),
        )
