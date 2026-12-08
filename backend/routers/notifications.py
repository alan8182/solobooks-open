# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""主动提醒设置、订阅额度上报与发送审计路由。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from deps.auth import AuthContext, require_auth
from services.notification_service import (
    get_preference,
    list_logs,
    record_wechat_subscribe,
    save_preference,
    send_test_notification,
)

router = APIRouter(
    prefix="/api/notifications",
    tags=["notifications"],
    dependencies=[Depends(require_auth)],
)


class NotificationPreferenceUpdate(BaseModel):
    enabled: bool = True
    tax_remind_days: str = "7,3,1"
    remind_pending_actions: bool = True
    remind_high_todos: bool = True
    webhook_url: str = ""
    webhook_type: str = "auto"
    email: str = ""


class WechatSubscribeReportRequest(BaseModel):
    accepted_count: int = 1


@router.get("/preferences")
async def get_notification_preferences(ctx: AuthContext = Depends(require_auth)):
    """获取当前用户-账套的提醒设置与可用通道能力。"""
    return await get_preference(ctx.user_id, ctx.company_id)


@router.put("/preferences")
async def update_notification_preferences(
    req: NotificationPreferenceUpdate,
    ctx: AuthContext = Depends(require_auth),
):
    """保存提醒设置（强制校验 Webhook 官方域名白名单与邮箱格式）。"""
    try:
        return await save_preference(ctx.user_id, ctx.company_id, req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/wechat-subscribe")
async def post_wechat_subscribe(
    req: WechatSubscribeReportRequest,
    ctx: AuthContext = Depends(require_auth),
):
    """上报小程序订阅消息授权成功次数，累加可推送额度。"""
    try:
        return await record_wechat_subscribe(ctx.user_id, ctx.company_id, req.accepted_count)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/test")
async def post_test_notification(ctx: AuthContext = Depends(require_auth)):
    """立即向已配置的通道发送一条测试提醒。"""
    return await send_test_notification(ctx.user_id, ctx.company_id)


@router.get("/logs")
async def get_notification_logs(
    limit: int = Query(20, ge=1, le=100),
    ctx: AuthContext = Depends(require_auth),
):
    """查看最近提醒发送记录。"""
    items = await list_logs(ctx.user_id, ctx.company_id, limit=limit)
    return {"items": items}
