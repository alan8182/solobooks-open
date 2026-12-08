# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""Copilot 对话临时图片路由：上传、预览、删除。

图片只作为对话理解与记账动作的证据，不进入会计原件台账；过期的临时文件由
``services.copilot_attachment_service.cleanup_expired_copilot_images`` 清理。
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from urllib.parse import quote

from deps.auth import AuthContext, require_auth
from services.copilot_attachment_service import (
    MAX_IMAGE_BYTES,
    CopilotImageError,
    delete_copilot_images,
    read_copilot_image,
    save_copilot_image,
)

router = APIRouter(prefix="/api/copilot", tags=["copilot-images"], dependencies=[Depends(require_auth)])


def _http_error(exc: CopilotImageError) -> HTTPException:
    status = exc.status_code if exc.status_code in (400, 404, 410, 413, 415, 422) else 400
    return HTTPException(status_code=status, detail=exc.message)


@router.post("/attachments")
async def upload_copilot_attachment(
    file: UploadFile = File(...),
    ctx: AuthContext = Depends(require_auth),
):
    """上传一张对话图片（服务端归一化为 JPEG 副本，TTL 96 小时）。"""
    payload = await file.read(MAX_IMAGE_BYTES + 1)
    if len(payload) > MAX_IMAGE_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"单张图片不能超过 {MAX_IMAGE_BYTES // (1024 * 1024)}MB，请压缩后重试",
        )
    try:
        attachment = await save_copilot_image(
            ctx.company_id,
            ctx.user_id,
            file.filename or "image",
            payload,
        )
    except CopilotImageError as exc:
        raise _http_error(exc) from exc
    return {"attachment": attachment}


@router.get("/attachments/{image_id}/preview")
async def preview_copilot_attachment(
    image_id: str,
    ctx: AuthContext = Depends(require_auth),
):
    try:
        data, mime_type, file_name = await read_copilot_image(ctx.company_id, image_id)
    except CopilotImageError as exc:
        raise _http_error(exc) from exc
    return Response(
        content=data,
        media_type=mime_type,
        headers={
            "Cache-Control": "private, max-age=3600",
            "Content-Disposition": f"inline; filename*=UTF-8''{quote(file_name or 'image.jpg')}",
        },
    )


@router.delete("/attachments")
async def delete_copilot_attachments(
    ids: Optional[list[str]] = Query(default=None),
    ctx: AuthContext = Depends(require_auth),
):
    """清空对话时批量删除临时图片（只删当前账套下的图片）。"""
    deleted = await delete_copilot_images(ctx.company_id, list(ids or []))
    return {"deleted": deleted}
