# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""其他入账凭证（非税票据 / 完税证明 / 境外账单 / 收据）上传与导入路由。"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, File, Query, UploadFile
from pydantic import BaseModel

from deps.auth import AuthContext, require_auth, require_write_role
from services.audit_service import log_action
from services.receipt_import_service import (
    confirm_receipt_import,
    list_receipt_imports,
    preview_receipt_files,
)
from services.setup_readiness_service import require_migration_opening_ready

router = APIRouter(
    prefix="/api/receipt-import",
    tags=["receipt-import"],
    dependencies=[Depends(require_auth)],
)


class ConfirmReceiptImportRequest(BaseModel):
    items: list[dict[str, Any]]


@router.post("/preview")
async def preview_receipts(
    files: list[UploadFile] = File(...),
    ctx: AuthContext = Depends(require_write_role),
):
    """上传其他入账凭证（图片/PDF）进行 AI 识别预览，单张增值税发票将被直接拦截。"""
    await require_migration_opening_ready(ctx.company_id)
    prepared: list[dict[str, Any]] = []
    for upload in files:
        payload = await upload.read()
        prepared.append({
            "file_name": upload.filename or "",
            "payload": payload,
        })
    return await preview_receipt_files(ctx.company_id, ctx.user_id, prepared)


@router.post("/confirm")
async def confirm_receipts(
    req: ConfirmReceiptImportRequest,
    ctx: AuthContext = Depends(require_write_role),
):
    """确认导入其他入账凭证，生成待付款费用草稿并绑定原件附件。"""
    await require_migration_opening_ready(ctx.company_id)
    result = await confirm_receipt_import(ctx.company_id, ctx.user_id, req.items)
    await log_action(
        ctx.company_id,
        ctx.user_id,
        "import",
        "receipt_import",
        None,
        {"imported": result.get("imported"), "total": result.get("total")},
    )
    return result


@router.get("/list")
async def get_receipt_imports(
    month_from: Optional[str] = Query(None, description="起始期间 YYYY-MM"),
    month_to: Optional[str] = Query(None, description="截止期间 YYYY-MM"),
    document_kind: Optional[str] = Query(None, description="单据类型"),
    posting: Optional[str] = Query(None, description="pending / posted"),
    keyword: Optional[str] = Query(None, description="收款方/票号/摘要关键字"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    ctx: AuthContext = Depends(require_auth),
):
    """查询已导入的其他入账凭证列表与汇总（含原件附件）。"""
    return await list_receipt_imports(
        ctx.company_id,
        month_from=month_from,
        month_to=month_to,
        document_kind=document_kind,
        posting=posting,
        keyword=keyword,
        page=page,
        page_size=page_size,
    )
