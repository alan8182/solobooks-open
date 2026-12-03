# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""股东主数据路由：列表 / 新建 / 更新 / 停用 / 删除。

业务规则（老板唯一性、税务域单向同步）在 ``services/shareholder_service``。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query

from deps.auth import AuthContext, require_auth, require_posting_role
from services.shareholder_service import (
    create_shareholder,
    deactivate_shareholder,
    delete_shareholder,
    import_owners,
    list_active_shareholders,
    list_shareholders,
    update_shareholder,
)

router = APIRouter(prefix="/api", tags=["shareholders"], dependencies=[Depends(require_auth)])


@router.get("/shareholders")
async def shareholders_list(
    keyword: str = Query(""),
    include_inactive: bool = Query(False, alias="includeInactive"),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=500, alias="pageSize"),
    ctx: AuthContext = Depends(require_auth),
) -> dict[str, Any]:
    return await list_shareholders(
        ctx.company_id,
        keyword=keyword,
        include_inactive=include_inactive,
        page=page,
        page_size=page_size,
    )


@router.get("/shareholders/options")
async def shareholders_options(ctx: AuthContext = Depends(require_auth)) -> list[dict[str, Any]]:
    """录账下拉用轻量名单（含谁是老板）。"""
    return await list_active_shareholders(ctx.company_id)


@router.post("/shareholders/import-owners")
async def shareholders_import_owners(ctx: AuthContext = Depends(require_posting_role)) -> dict[str, Any]:
    """把员工档案里标记「是老板」的在职员工导入为股东档案（幂等，补存量）。"""
    return await import_owners(ctx.company_id, user_id=ctx.user_id)


@router.post("/shareholders")
async def shareholders_create(
    payload: dict[str, Any] = Body(default_factory=dict),
    ctx: AuthContext = Depends(require_posting_role),
) -> dict[str, Any]:
    return await create_shareholder(ctx.company_id, payload, user_id=ctx.user_id)


@router.put("/shareholders/{item_id}")
async def shareholders_update(
    item_id: str,
    payload: dict[str, Any] = Body(default_factory=dict),
    ctx: AuthContext = Depends(require_posting_role),
) -> dict[str, Any]:
    return await update_shareholder(ctx.company_id, item_id, payload, user_id=ctx.user_id)


@router.post("/shareholders/{item_id}/deactivate")
async def shareholders_deactivate(
    item_id: str,
    ctx: AuthContext = Depends(require_posting_role),
) -> dict[str, Any]:
    return await deactivate_shareholder(ctx.company_id, item_id, user_id=ctx.user_id)


@router.delete("/shareholders/{item_id}")
async def shareholders_delete(
    item_id: str,
    ctx: AuthContext = Depends(require_posting_role),
) -> dict[str, Any]:
    return await delete_shareholder(ctx.company_id, item_id, user_id=ctx.user_id)
