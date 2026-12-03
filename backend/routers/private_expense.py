# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""老板私账路由：体外收支、非对公平台账与公账转入闭环。"""
from decimal import Decimal
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from deps.auth import AuthContext, require_auth, require_posting_role, require_write_role
from services.private_expense_service import (
    create_expense,
    delete_expense,
    get_expense,
    get_expense_summary,
    link_existing_entry,
    list_expenses,
    settle_expense,
    transfer_to_ledger,
    update_expense,
)

router = APIRouter(
    prefix="/api/private-expenses",
    tags=["private-expenses"],
    dependencies=[Depends(require_auth)],
)


class CreateRequest(BaseModel):
    title: str
    amount: Decimal
    direction: str = "expense"
    record_type: Optional[str] = None
    platform: str = ""
    category: str = ""
    occur_date: str = ""
    payer: str = ""
    owner_name: str = "本人"
    private_account: str = ""
    is_available: bool = True
    memo: str = ""
    invoice_status: str = "no_invoice"
    tax_deduct_expectation: Optional[str] = None
    settlement_status: Optional[str] = None
    linked_entry_id: str = ""
    linked_voucher_no: str = ""
    settled_at: str = ""
    settled_note: str = ""
    substitute_entry_id: str = ""
    substitute_memo: str = ""


class UpdateRequest(BaseModel):
    title: Optional[str] = None
    amount: Optional[Decimal] = None
    direction: Optional[str] = None
    record_type: Optional[str] = None
    platform: Optional[str] = None
    category: Optional[str] = None
    occur_date: Optional[str] = None
    payer: Optional[str] = None
    owner_name: Optional[str] = None
    private_account: Optional[str] = None
    is_available: Optional[bool] = None
    memo: Optional[str] = None
    invoice_status: Optional[str] = None
    tax_deduct_expectation: Optional[str] = None
    settlement_status: Optional[str] = None
    linked_entry_id: Optional[str] = None
    linked_voucher_no: Optional[str] = None
    settled_at: Optional[str] = None
    settled_note: Optional[str] = None
    substitute_entry_id: Optional[str] = None
    substitute_memo: Optional[str] = None


class TransferToLedgerRequest(BaseModel):
    title: Optional[str] = None
    category: Optional[str] = None
    occur_date: Optional[str] = None
    payer: Optional[str] = None
    fund_destination: str = "private_account"  # private_account(122102) | company_account(1002)
    billing_status: Optional[str] = None  # has_invoice | no_invoice
    invoice_number: str = ""
    mark_tax_adjustment: bool = False
    confirm: bool = True
    allow_backfill: bool = False
    backfill_reason: str = ""
    note: str = ""


class LinkEntryRequest(BaseModel):
    entry_id: str
    note: str = ""


class SettleRequest(BaseModel):
    status: str  # returned | archived_offbook | open
    settled_at: str = ""
    note: str = ""


@router.get("")
async def list_private_expenses(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    owner_name: str = Query(""),
    direction: str = Query(""),
    record_type: str = Query(""),
    platform: str = Query(""),
    settlement_status: str = Query(""),
    invoice_status: str = Query(""),
    start_date: str = Query(""),
    end_date: str = Query(""),
    ctx: AuthContext = Depends(require_auth),
):
    """分页获取私账列表。"""
    return await list_expenses(
        ctx.company_id,
        page=page,
        page_size=page_size,
        owner_name=owner_name,
        direction=direction,
        record_type=record_type,
        platform=platform,
        settlement_status=settlement_status,
        invoice_status=invoice_status,
        start_date=start_date,
        end_date=end_date,
    )


@router.get("/summary")
async def private_expense_summary(
    owner_name: str = Query(""),
    direction: str = Query(""),
    record_type: str = Query(""),
    platform: str = Query(""),
    settlement_status: str = Query(""),
    invoice_status: str = Query(""),
    start_date: str = Query(""),
    end_date: str = Query(""),
    ctx: AuthContext = Depends(require_auth),
):
    """获取私账实时联动汇总（4 维看板 + 平台分组）。"""
    return await get_expense_summary(
        ctx.company_id,
        owner_name=owner_name,
        direction=direction,
        record_type=record_type,
        platform=platform,
        settlement_status=settlement_status,
        invoice_status=invoice_status,
        start_date=start_date,
        end_date=end_date,
    )


@router.post("")
async def create_private_expense(req: CreateRequest, ctx: AuthContext = Depends(require_write_role)):
    """创建私账记录。"""
    return await create_expense(ctx.company_id, ctx.user_id, req.model_dump())


@router.get("/{expense_id}")
async def get_private_expense(expense_id: str, ctx: AuthContext = Depends(require_auth)):
    """获取单条私账记录。"""
    result = await get_expense(ctx.company_id, expense_id)
    if not result:
        raise HTTPException(status_code=404, detail="记录不存在")
    return result


@router.put("/{expense_id}")
async def update_private_expense(
    expense_id: str, req: UpdateRequest, ctx: AuthContext = Depends(require_write_role),
):
    """更新私账记录。"""
    clean = {k: v for k, v in req.model_dump().items() if v is not None}
    result = await update_expense(ctx.company_id, expense_id, ctx.user_id, clean)
    if not result:
        raise HTTPException(status_code=404, detail="记录不存在")
    return result


@router.delete("/{expense_id}")
async def delete_private_expense(
    expense_id: str, ctx: AuthContext = Depends(require_write_role),
):
    """删除私账记录。"""
    ok = await delete_expense(ctx.company_id, expense_id, ctx.user_id)
    if not ok:
        raise HTTPException(status_code=404, detail="记录不存在")
    return {"ok": True}


@router.post("/{expense_id}/transfer-to-ledger")
async def transfer_private_expense_to_ledger(
    expense_id: str,
    req: TransferToLedgerRequest,
    ctx: AuthContext = Depends(require_posting_role),
):
    """一键将私账转入公司正式公账（生成凭证并回写关联）。"""
    return await transfer_to_ledger(
        ctx.company_id, expense_id, ctx.user_id, req.model_dump()
    )


@router.post("/{expense_id}/link-entry")
async def link_private_expense_to_entry(
    expense_id: str,
    req: LinkEntryRequest,
    ctx: AuthContext = Depends(require_posting_role),
):
    """将私账记录关联至已有正式公账凭证（支出/收入双向支持）。"""
    return await link_existing_entry(
        ctx.company_id, expense_id, ctx.user_id, req.entry_id, note=req.note
    )


@router.post("/{expense_id}/settle")
async def settle_private_expense(
    expense_id: str,
    req: SettleRequest,
    ctx: AuthContext = Depends(require_posting_role),
):
    """更新私账结清状态（押金已退回 / 确认仅留体外 / 恢复待处理）。"""
    return await settle_expense(
        ctx.company_id,
        expense_id,
        ctx.user_id,
        status=req.status,
        settled_at=req.settled_at,
        note=req.note,
    )
