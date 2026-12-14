# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""销项发票工作台：按客户归集所有经营收款、关联发票、标记不开票。

只维护跟踪字段（invoiceTrackingStatus / invoiceNumber / invoiceType /
linkedInvoiceEntryId / partnerId / partnerName），不创建、过账或冲销发票凭证。
"""
from typing import List, Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from deps.auth import AuthContext, require_auth, require_write_role
from services.audit_service import log_action
from services import receivable_invoice_service as service

router = APIRouter(
    prefix="/api/receivable-invoice",
    tags=["receivable-invoice"],
    dependencies=[Depends(require_auth)],
)


class AssignCustomerRequest(BaseModel):
    entryIds: List[str]
    customerId: Optional[str] = ""


class LinkInvoiceRequest(BaseModel):
    entryIds: List[str]
    invoiceEntryId: Optional[str] = ""
    invoiceNumber: Optional[str] = ""
    invoiceType: Optional[str] = ""


class EntryIdsRequest(BaseModel):
    entryIds: List[str]


@router.get("/summary")
async def receivable_invoice_summary(
    month_from: str = Query(""),
    month_to: str = Query(""),
    source: str = Query(""),
    platform: str = Query(""),
    ctx: AuthContext = Depends(require_auth),
):
    """按客户汇总经营收款的开票情况。source=all/platform/<平台key>/bank/other。"""
    return await service.get_summary(
        ctx.company_id,
        month_from=month_from,
        month_to=month_to,
        source=source,
        platform=platform,
    )


@router.get("/detail")
async def receivable_invoice_detail(
    customer_id: str = Query(...),
    month_from: str = Query(""),
    month_to: str = Query(""),
    source: str = Query(""),
    platform: str = Query(""),
    ctx: AuthContext = Depends(require_auth),
):
    """单个客户（或未归属组）的收款明细与候选发票。"""
    return await service.get_detail(
        ctx.company_id,
        customer_id=customer_id,
        month_from=month_from,
        month_to=month_to,
        source=source,
        platform=platform,
    )


@router.post("/assign-customer")
async def receivable_invoice_assign_customer(
    req: AssignCustomerRequest,
    ctx: AuthContext = Depends(require_write_role),
):
    """批量归属客户；customerId 为空表示清空归属。"""
    result = await service.assign_customer(
        ctx.company_id,
        ctx.user_id,
        req.entryIds,
        customer_id=req.customerId or "",
    )
    await log_action(
        ctx.company_id, ctx.user_id, "assign_customer", "receivable_invoice", None,
        {
            "updated": result["updated"],
            "skipped": result["skipped"],
            "customerId": result["customerId"],
        },
    )
    return result


@router.post("/link-invoice")
async def receivable_invoice_link(
    req: LinkInvoiceRequest,
    ctx: AuthContext = Depends(require_write_role),
):
    """给收款关联发票（台账发票或仅发票号），写开票跟踪字段。"""
    result = await service.link_invoice(
        ctx.company_id,
        ctx.user_id,
        req.entryIds,
        invoice_entry_id=req.invoiceEntryId or "",
        invoice_number=req.invoiceNumber or "",
        invoice_type=req.invoiceType or "",
    )
    await log_action(
        ctx.company_id, ctx.user_id, "link_invoice", "receivable_invoice", None,
        {
            "updated": result["updated"],
            "skipped": result["skipped"],
            "invoiceEntryId": result["invoiceEntryId"],
            "invoiceNumber": result["invoiceNumber"],
        },
    )
    return result


@router.post("/unlink-invoice")
async def receivable_invoice_unlink(
    req: EntryIdsRequest,
    ctx: AuthContext = Depends(require_write_role),
):
    """取消收款的发票关联，回到待确认开票。"""
    result = await service.unlink_invoice(ctx.company_id, ctx.user_id, req.entryIds)
    await log_action(
        ctx.company_id, ctx.user_id, "unlink_invoice", "receivable_invoice", None,
        {"updated": result["updated"], "skipped": result["skipped"]},
    )
    return result


@router.post("/mark-no-invoice")
async def receivable_invoice_mark_no_invoice(
    req: EntryIdsRequest,
    ctx: AuthContext = Depends(require_write_role),
):
    """标记该收款无需开票。"""
    result = await service.mark_no_invoice(ctx.company_id, ctx.user_id, req.entryIds)
    await log_action(
        ctx.company_id, ctx.user_id, "mark_no_invoice", "receivable_invoice", None,
        {"updated": result["updated"], "skipped": result["skipped"]},
    )
    return result
