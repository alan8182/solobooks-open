# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""辅助核算主数据路由（P0 WP2 + 职员扩展）：往来单位 / 部门 / 项目 / 职员。

四个维度的形状高度一致，用一张路由表生成 CRUD，避免复制粘贴的端点
在字段校验上慢慢漂移。业务规则全部在 ``services/auxiliary_service``。
"""
from __future__ import annotations

from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Body, Depends, Header, Query, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from db.session import get_db_session
from deps.auth import AuthContext, require_auth, require_write_role
from services.accounting_core_service import get_idempotent_response, save_idempotent_response
from services.auxiliary_service import (
    create_master,
    deactivate_master,
    delete_master,
    list_master,
    merge_partner,
    preview_partner_merge,
    resolve_auxiliary_options,
    update_master,
)

router = APIRouter(prefix="/api", tags=["auxiliary"], dependencies=[Depends(require_auth)])


class PartnerMergeRequest(BaseModel):
    targetPartnerId: str
    occurDate: str | None = None
    reason: str = ""
    rebindDrafts: bool = True
    deactivateSource: bool = True


@router.get("/partners/{item_id}/merge-preview", summary="辅助核算-往来单位合并预览")
async def preview_partner_merge_route(
    item_id: str,
    target_partner_id: str | None = Query(None, alias="targetPartnerId"),
    ctx: AuthContext = Depends(require_auth),
) -> dict[str, Any]:
    return await preview_partner_merge(ctx.company_id, item_id, target_id=target_partner_id)


@router.post("/partners/{item_id}/merge", summary="辅助核算-往来单位合并结转")
async def merge_partner_route(
    item_id: str,
    body: PartnerMergeRequest,
    request: Request,
    ctx: AuthContext = Depends(require_write_role),
    session: AsyncSession = Depends(get_db_session),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    payload = body.model_dump()
    operation = f"merge_partner:{item_id}"
    cached = await get_idempotent_response(
        session,
        company_id=ctx.company_id,
        key=idempotency_key,
        operation=operation,
        payload=payload,
    )
    if cached is not None:
        return cached
    req_id = request.headers.get("X-Request-ID") or str(uuid4())
    response = await merge_partner(
        ctx.company_id,
        item_id,
        payload,
        user_id=ctx.user_id,
        request_id=req_id,
        session=session,
    )
    await save_idempotent_response(
        session,
        company_id=ctx.company_id,
        key=idempotency_key,
        operation=operation,
        payload=payload,
        status=200,
        response=response,
    )
    return response

# kind → 路由前缀；与 auxiliary_service.KINDS 保持一致
_ROUTES = (
    ("partners", "partner"),
    ("departments", "department"),
    ("projects", "project"),
    ("employees", "employee"),
)


@router.get("/auxiliary/options")
async def auxiliary_options(
    keyword: str = Query("", description="名称/编码模糊匹配"),
    limit: int = Query(20, ge=1, le=100),
    ctx: AuthContext = Depends(require_auth),
):
    """录一笔账时的辅助核算下拉（四维度一次返回）。"""
    return await resolve_auxiliary_options(ctx.company_id, keyword=keyword, limit=limit)


for _path, _kind in _ROUTES:

    def _list_endpoint(
        kind: str = _kind,
    ):
        async def endpoint(
            keyword: str = Query(""),
            include_inactive: bool = Query(False, alias="includeInactive"),
            page: int = Query(1, ge=1),
            page_size: int = Query(100, ge=1, le=500, alias="pageSize"),
            ctx: AuthContext = Depends(require_auth),
        ) -> dict[str, Any]:
            return await list_master(
                ctx.company_id,
                kind,
                keyword=keyword,
                include_inactive=include_inactive,
                page=page,
                page_size=page_size,
            )

        return endpoint

    def _create_endpoint(kind: str = _kind):
        async def endpoint(
            payload: dict[str, Any] = Body(default_factory=dict),
            ctx: AuthContext = Depends(require_write_role),
        ) -> dict[str, Any]:
            return await create_master(ctx.company_id, kind, payload, user_id=ctx.user_id)

        return endpoint

    def _update_endpoint(kind: str = _kind):
        async def endpoint(
            item_id: str,
            payload: dict[str, Any] = Body(default_factory=dict),
            ctx: AuthContext = Depends(require_write_role),
        ) -> dict[str, Any]:
            return await update_master(
                ctx.company_id, kind, item_id, payload, user_id=ctx.user_id
            )

        return endpoint

    def _deactivate_endpoint(kind: str = _kind):
        async def endpoint(item_id: str, ctx: AuthContext = Depends(require_write_role)) -> dict[str, Any]:
            return await deactivate_master(ctx.company_id, kind, item_id, user_id=ctx.user_id)

        return endpoint

    def _delete_endpoint(kind: str = _kind):
        async def endpoint(item_id: str, ctx: AuthContext = Depends(require_write_role)) -> dict[str, Any]:
            return await delete_master(ctx.company_id, kind, item_id, user_id=ctx.user_id)

        return endpoint

    router.add_api_route(
        f"/{_path}", _list_endpoint(), methods=["GET"], name=f"list_{_path}",
        summary=f"辅助核算-{_kind}列表",
    )
    router.add_api_route(
        f"/{_path}", _create_endpoint(), methods=["POST"], name=f"create_{_path}",
        summary=f"辅助核算-新建{_kind}",
    )
    router.add_api_route(
        f"/{_path}/{{item_id}}", _update_endpoint(), methods=["PUT"], name=f"update_{_path}",
        summary=f"辅助核算-更新{_kind}",
    )
    router.add_api_route(
        f"/{_path}/{{item_id}}/deactivate", _deactivate_endpoint(), methods=["POST"],
        name=f"deactivate_{_path}", summary=f"辅助核算-停用{_kind}",
    )
    router.add_api_route(
        f"/{_path}/{{item_id}}", _delete_endpoint(), methods=["DELETE"], name=f"delete_{_path}",
        summary=f"辅助核算-删除{_kind}（未被引用才允许）",
    )
