# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""进项发票工作台：待收票支出按供应商归集、关联进项发票、标记无票/有收据。"""
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from deps.auth import AuthContext, require_auth, require_write_role
from services import purchase_invoice_service as service
from services.audit_service import log_action

router = APIRouter(
    prefix="/api/purchase-invoice",
    tags=["purchase-invoice"],
    dependencies=[Depends(require_auth)],
)


class LinkInvoiceRequest(BaseModel):
    expenseEntryId: str
    invoiceEntryId: str


class MarkNoInvoiceRequest(BaseModel):
    entryIds: List[str]
    status: Optional[Literal["no_invoice", "has_receipt", "no_document"]] = "no_invoice"


@router.get("/summary")
async def purchase_invoice_summary(
    month_from: str = Query(""),
    month_to: str = Query(""),
    supplier_key: str = Query(""),
    status: str = Query("pending"),
    ctx: AuthContext = Depends(require_auth),
):
    """按供应商汇总待收票（或已标无票/收据）支出。"""
    return await service.get_summary(
        ctx.company_id,
        month_from=month_from,
        month_to=month_to,
        supplier_key=supplier_key,
        status=status,
    )


@router.get("/detail")
async def purchase_invoice_detail(
    supplier_key: str = Query(...),
    month_from: str = Query(""),
    month_to: str = Query(""),
    status: str = Query("pending"),
    ctx: AuthContext = Depends(require_auth),
):
    """单个供应商的支出明细与候选进项发票。"""
    return await service.get_detail(
        ctx.company_id,
        supplier_key=supplier_key,
        month_from=month_from,
        month_to=month_to,
        status=status,
    )


@router.get("/candidates")
async def purchase_invoice_candidates(
    expense_entry_id: str = Query(...),
    ctx: AuthContext = Depends(require_auth),
):
    """单笔支出的候选进项发票。"""
    return await service.get_candidates(ctx.company_id, expense_entry_id=expense_entry_id)


@router.post("/link")
async def purchase_invoice_link(
    req: LinkInvoiceRequest,
    ctx: AuthContext = Depends(require_write_role),
):
    """关联一笔缺票支出与一张等额进项发票；会计处理复用「补充票据」待办服务。"""
    result = await service.link_invoice(
        ctx.company_id,
        ctx.user_id,
        expense_entry_id=req.expenseEntryId,
        invoice_entry_id=req.invoiceEntryId,
    )
    await log_action(
        ctx.company_id, ctx.user_id, "link_purchase_invoice", "purchase_invoice", None,
        {
            "expenseEntryId": req.expenseEntryId,
            "invoiceEntryId": req.invoiceEntryId,
            "status": result.get("status"),
            "amount": result.get("amount"),
        },
    )
    return result


@router.post("/mark-no-invoice")
async def purchase_invoice_mark_no_invoice(
    req: MarkNoInvoiceRequest,
    ctx: AuthContext = Depends(require_write_role),
):
    """标记支出无票或已有收据；重复提交幂等。"""
    result = await service.mark_no_invoice(
        ctx.company_id,
        ctx.user_id,
        req.entryIds,
        status=req.status or "no_invoice",
    )
    await log_action(
        ctx.company_id, ctx.user_id, "mark_purchase_no_invoice", "purchase_invoice", None,
        {
            "updated": result["updated"],
            "skipped": result["skipped"],
            "status": result["status"],
        },
    )
    return result
