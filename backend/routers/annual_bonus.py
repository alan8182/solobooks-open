# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""FastAPI router for Annual Bonus (年终奖) sheets, dual-mode IIT preview, and ledger vouchers."""
from __future__ import annotations

from decimal import Decimal
from typing import List, Optional
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from deps.auth import AuthContext, require_auth, require_posting_role
import services.annual_bonus_service as service

router = APIRouter(
    prefix="/api/salary/annual-bonus",
    tags=["annual-bonus"],
    dependencies=[Depends(require_auth)],
)


class AnnualBonusCreateRequest(BaseModel):
    fiscalYear: int = Field(..., ge=2000, le=2100)
    accrualMonth: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}$")
    title: Optional[str] = Field(default=None, max_length=128)


class AnnualBonusRecordUpdateItem(BaseModel):
    id: str = Field(..., min_length=1)
    bonus_amount: Decimal = Field(..., ge=0)
    tax_mode: str = Field(default="separate", pattern=r"^(separate|combined)$")
    personal_tax: Decimal = Field(default=Decimal("0"), ge=0)
    tax_overridden: bool | int = False


class AnnualBonusUpdateRequest(BaseModel):
    title: Optional[str] = Field(default=None, max_length=128)
    accrualMonth: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}$")
    records: Optional[List[AnnualBonusRecordUpdateItem]] = None


class AnnualBonusTaxPreviewRequest(BaseModel):
    employeeId: str = Field(..., min_length=1)
    fiscalYear: int = Field(..., ge=2000, le=2100)
    accrualMonth: str = Field(..., pattern=r"^\d{4}-\d{2}$")
    bonusAmount: Decimal = Field(default=Decimal("0"), ge=0)
    excludeSheetId: Optional[str] = None
    specialAdditional: Optional[Decimal] = Field(default=None, ge=0)
    otherDeduction: Decimal = Field(default=Decimal("0"), ge=0)


class AnnualBonusUnaccrueRequest(BaseModel):
    reason: str = Field(default="年终奖数据核对有误，冲销重算", min_length=1, max_length=200)
    includePayments: bool = False


class AnnualBonusPayRequest(BaseModel):
    payDate: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class AnnualBonusTaxCombinedRequest(BaseModel):
    note: str = Field(default="", max_length=255)
    undo: bool = False


class AnnualBonusPaymentApplyRequest(BaseModel):
    sheetId: str = Field(..., min_length=1)
    kind: str = Field(..., pattern=r"^(pay|tax)$")
    statementId: str = Field(..., min_length=1)


def _csv_response(body: str, filename: str) -> Response:
    from services.backfill_service import csv_response_body

    return Response(
        content=csv_response_body(body),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.get("/sheets")
async def list_sheets(
    year: Optional[int] = Query(default=None, ge=2000, le=2100),
    ctx: AuthContext = Depends(require_auth),
):
    """列出账套年终奖批次（可按年度过滤）。"""
    try:
        items = await service.list_annual_bonus_sheets(ctx.company_id, fiscal_year=year)
        return {"items": items}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/sheets")
async def create_sheet(
    req: AnnualBonusCreateRequest,
    ctx: AuthContext = Depends(require_posting_role),
):
    """新建指定年度的年终奖批次，默认自动带出在职员工花名册。"""
    try:
        return await service.create_annual_bonus_sheet(
            ctx.company_id,
            req.fiscalYear,
            accrual_month=req.accrualMonth,
            title=req.title,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/sheets/{sheet_id}")
async def get_sheet(sheet_id: str, ctx: AuthContext = Depends(require_auth)):
    """获取单个年终奖批次详情及盲区/研发工时预览。"""
    try:
        return await service.get_annual_bonus_sheet(ctx.company_id, sheet_id)
    except ValueError as exc:
        raise HTTPException(status_code=404 if "不存在" in str(exc) else 400, detail=str(exc)) from exc


@router.put("/sheets/{sheet_id}")
async def update_sheet(
    sheet_id: str,
    req: AnnualBonusUpdateRequest,
    ctx: AuthContext = Depends(require_posting_role),
):
    """保存草稿态年终奖金额、计税方式与手工个税覆盖。"""
    try:
        return await service.update_annual_bonus_sheet(
            ctx.company_id,
            sheet_id,
            title=req.title,
            accrual_month=req.accrualMonth,
            records=[item.model_dump() for item in req.records] if req.records is not None else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/sheets/{sheet_id}")
async def delete_sheet(sheet_id: str, ctx: AuthContext = Depends(require_posting_role)):
    """删除尚未入账的草稿年终奖批次。"""
    try:
        await service.delete_draft_annual_bonus_sheet(ctx.company_id, sheet_id)
        return {"success": True}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/sheets/{sheet_id}/accrue")
async def accrue_sheet(sheet_id: str, ctx: AuthContext = Depends(require_posting_role)):
    """确认年终奖并生成计提凭证。"""
    try:
        return await service.accrue_annual_bonus_sheet(ctx.company_id, ctx.user_id, sheet_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/sheets/{sheet_id}/unaccrue")
async def unaccrue_sheet(
    sheet_id: str,
    request: Request,
    req: Optional[AnnualBonusUnaccrueRequest] = None,
    ctx: AuthContext = Depends(require_posting_role),
):
    """撤销年终奖确认并级联红字冲销/解除银行对账。"""
    reason = (req.reason if req else "年终奖数据核对有误，冲销重算").strip()
    if not reason:
        raise HTTPException(status_code=400, detail="请填写撤销原因")
    request_id = request.headers.get("X-Request-Id") or f"ab-unaccrue-{uuid4().hex}"
    try:
        return await service.unaccrue_annual_bonus_sheet(
            ctx.company_id,
            ctx.user_id,
            sheet_id,
            reason=reason,
            request_id=request_id,
            include_payments=bool(req.includePayments) if req else False,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/sheets/{sheet_id}/pay")
async def pay_sheet(
    sheet_id: str,
    req: Optional[AnnualBonusPayRequest] = None,
    ctx: AuthContext = Depends(require_posting_role),
):
    """登记年终奖独立发放（生成借 221101 / 贷 1002 凭证）。"""
    try:
        return await service.pay_annual_bonus_sheet(
            ctx.company_id,
            ctx.user_id,
            sheet_id,
            pay_date=req.payDate if req else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/sheets/{sheet_id}/pay-tax")
async def pay_tax(
    sheet_id: str,
    req: Optional[AnnualBonusPayRequest] = None,
    ctx: AuthContext = Depends(require_posting_role),
):
    """单独缴纳年终奖代扣个税。"""
    try:
        return await service.pay_annual_bonus_tax(
            ctx.company_id,
            ctx.user_id,
            sheet_id,
            pay_date=req.payDate if req else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/sheets/{sheet_id}/tax-combined")
async def mark_tax_combined(
    sheet_id: str,
    req: Optional[AnnualBonusTaxCombinedRequest] = None,
    ctx: AuthContext = Depends(require_posting_role),
):
    """标记或撤销「已随当月工资个税合并扣缴」。"""
    try:
        return await service.mark_annual_bonus_tax_combined(
            ctx.company_id,
            ctx.user_id,
            sheet_id,
            note=req.note if req else "",
            undo=bool(req.undo) if req else False,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/tax/preview")
async def preview_tax(
    req: AnnualBonusTaxPreviewRequest,
    ctx: AuthContext = Depends(require_auth),
):
    """双口径比优试算年终奖个税（单独计税 vs 并入综合所得）及跳档盲区检测。"""
    from services.salary_iit_service import preview_annual_bonus_tax

    try:
        return await preview_annual_bonus_tax(
            ctx.company_id,
            req.employeeId,
            req.fiscalYear,
            req.accrualMonth,
            req.bonusAmount,
            exclude_sheet_id=req.excludeSheetId,
            special_additional=req.specialAdditional,
            other_deduction=req.otherDeduction,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/payments/suggestions")
async def payment_suggestions(ctx: AuthContext = Depends(require_auth)):
    """匹配未核销银行流水与已计提年终奖发放/缴税候选。"""
    return await service.list_annual_bonus_payment_suggestions(ctx.company_id)


@router.post("/payments/apply")
async def apply_payment(
    req: AnnualBonusPaymentApplyRequest,
    ctx: AuthContext = Depends(require_posting_role),
):
    """确认流水为年终奖发放或个税缴纳：生成凭证并按流水日期核销。"""
    try:
        return await service.apply_annual_bonus_payment_from_statement(
            ctx.company_id,
            ctx.user_id,
            req.sheetId,
            req.kind,
            req.statementId,
            request_id=f"ab-payment-{uuid4().hex}",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/sheets/{sheet_id}/export")
async def export_sheet(sheet_id: str, ctx: AuthContext = Depends(require_auth)):
    """导出整批年终奖发放明细表 CSV。"""
    try:
        body, filename = await service.export_annual_bonus_sheet_csv(ctx.company_id, sheet_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _csv_response(body, filename)


@router.get("/sheets/{sheet_id}/slip/{record_id}")
async def export_slip(sheet_id: str, record_id: str, ctx: AuthContext = Depends(require_auth)):
    """导出单人年终奖明细条 CSV。"""
    try:
        body, filename = await service.export_annual_bonus_slip_csv(ctx.company_id, sheet_id, record_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _csv_response(body, filename)
