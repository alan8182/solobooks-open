# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""Opening balances backed by a system-generated journal."""
from decimal import Decimal
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from deps.auth import AuthContext, require_auth, require_posting_role
from db.session import get_db_session
from services.opening_balance_service import (
    check_balanced,
    get_opening_balances,
    get_opening_details,
    preview_opening_health_baseline,
    reset_opening_balances,
    save_opening_balances,
    save_tax_opening_memory,
)
from services.accounting_core_service import get_idempotent_response, save_idempotent_response
from services.bank_account_service import sync_bank_accounts_from_opening

router = APIRouter(prefix="/api/opening", tags=["opening"], dependencies=[Depends(require_auth)])


class OpeningBalanceItem(BaseModel):
    model_config = ConfigDict(extra="ignore")
    account_code: str
    account_name: Optional[str] = None
    debit_balance: Decimal = Decimal("0")
    credit_balance: Decimal = Decimal("0")
    partner_name: Optional[str] = None
    # 期初分录不做辅助核算归一化，partner_id 只能由调用方带进来。
    # 缺失时服务层按 partner_name 解析（见 _resolve_opening_partners）。
    partner_id: Optional[str] = None
    bank_account_id: Optional[str] = None
    bank_account_name: Optional[str] = None


class TaxOpeningMemory(BaseModel):
    model_config = ConfigDict(extra="ignore")
    prior_year_loss: Decimal = Decimal("0")
    prepaid_cit_tax: Decimal = Decimal("0")
    migration_note: str = ""


class TrialBalanceItem(BaseModel):
    """导入原表的只读快照行；只落 metadata 供核对，不参与凭证生成。"""
    model_config = ConfigDict(extra="ignore")
    row_no: int = 0
    original_code: str = ""
    original_name: str = ""
    partner_name: str = ""
    year_start_debit: Optional[Decimal] = None
    year_start_credit: Optional[Decimal] = None
    ytd_debit: Optional[Decimal] = None
    ytd_credit: Optional[Decimal] = None
    ending_debit: Optional[Decimal] = None
    ending_credit: Optional[Decimal] = None
    target_code: str = ""
    target_name: str = ""
    status: str = "unmatched"
    note: str = ""


class OpeningBankAccountItem(BaseModel):
    """期初余额表识别出的对公银行账户分户信息（不改变 1002 总账凭证，用于同步 bank_accounts 档案）。"""
    model_config = ConfigDict(extra="ignore")
    name: str
    bank_name: str = ""
    account_no: str = ""
    account_type: str = "general"
    opening_balance: Decimal = Decimal("0")
    note: str = ""


class SaveOpeningRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    fiscal_year: int
    start_period: Optional[str] = None  # 如 "2026-06"，为空默认 "{fiscal_year}-01"
    items: List[OpeningBalanceItem]
    ytd_items: Optional[List[OpeningBalanceItem]] = None  # 年中建账损益本年累计发生额
    # 年初（1 月 1 日）余额快照：只填报表「年初余额」列，不进凭证
    year_start_items: Optional[List[OpeningBalanceItem]] = None
    # 全 0 的年初快照也要标记为「已知」，否则当年成立的公司会被当成无从得知
    year_start_known: Optional[bool] = None
    tax_memory: Optional[TaxOpeningMemory] = None
    fixed_assets: Optional[List[dict]] = None
    # 导入原表快照：随期初凭证 metadata 落库，供事后核对，不参与分录
    trial_balance_items: Optional[List[TrialBalanceItem]] = None
    trial_balance_columns: Optional[dict[str, str]] = None
    # 期初余额表识别出的多对公银行账户（可选，随期初保存一键建档）
    bank_accounts: Optional[List[OpeningBankAccountItem]] = None
    # 锁账前预检缓存的 AI 语义复核结果（经服务端二次校验防伪造，不阻塞锁账）
    ai_review: Optional[dict[str, Any]] = None
    # 锁账前期初余额排查底稿导出回执（图片/PDF，可选审计留痕）
    baseline_export_receipt: Optional[dict[str, Any]] = None


class PreviewOpeningBaselineRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    fiscal_year: int
    start_period: Optional[str] = None
    items: List[OpeningBalanceItem]
    ytd_items: Optional[List[OpeningBalanceItem]] = None
    use_ai: bool = False


class ResetOpeningRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    fiscal_year: int
    reason: Optional[str] = "期初数据冲销重置"


class UpdateTaxMemoryRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    fiscal_year: int
    start_period: Optional[str] = None
    prior_year_loss: Decimal = Decimal("0")
    prepaid_cit_tax: Decimal = Decimal("0")
    carryforward_advertising: Optional[Decimal] = None
    carryforward_education: Optional[Decimal] = None
    carryforward_donations: Optional[List[dict]] = None


@router.get("/balances")
async def get_balances(
    fiscal_year: int,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    """获取期初完整信息，包含资产负债期初、损益本年累计与持久化税务备忘。"""
    return await get_opening_details(ctx.company_id, fiscal_year, session=session)


@router.put("/balances")
async def save_balances(
    req: SaveOpeningRequest,
    request: Request,
    ctx: AuthContext = Depends(require_posting_role),
    session: AsyncSession = Depends(get_db_session),
    step_up_token: str | None = Header(default=None, alias="Step-Up-Token"),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    payload = req.model_dump()
    operation = f"opening_balance:{req.fiscal_year}:{req.start_period or '01'}"
    cached = await get_idempotent_response(
        session,
        company_id=ctx.company_id,
        key=idempotency_key,
        operation=operation,
        payload=payload,
    )
    if cached is not None:
        return cached

    synced_bank_accounts = None
    if req.bank_accounts:
        synced_bank_accounts = await sync_bank_accounts_from_opening(
            ctx.company_id,
            [acct.model_dump() for acct in req.bank_accounts],
            session=session,
        )
    entry = await save_opening_balances(
        ctx.company_id,
        req.fiscal_year,
        [item.model_dump() for item in req.items],
        user_id=ctx.user_id,
        step_up_token=step_up_token,
        request_id=request.headers.get("X-Request-ID") or f"opening:{ctx.company_id}:{req.fiscal_year}",
        start_period=req.start_period,
        ytd_items=[item.model_dump() for item in req.ytd_items] if req.ytd_items else None,
        year_start_items=(
            [item.model_dump() for item in req.year_start_items] if req.year_start_items else None
        ),
        year_start_known=req.year_start_known,
        tax_memory=req.tax_memory.model_dump() if req.tax_memory else None,
        fixed_assets=req.fixed_assets,
        trial_balance_items=(
            [item.model_dump() for item in req.trial_balance_items]
            if req.trial_balance_items
            else None
        ),
        trial_balance_columns=req.trial_balance_columns,
        bank_accounts=synced_bank_accounts,
        cached_ai_review=req.ai_review,
        baseline_export_receipt=req.baseline_export_receipt,
        session=session,
    )
    response = {"ok": True, "entry": entry}
    if entry.get("healthBaseline") is not None:
        response["health_baseline"] = entry["healthBaseline"]
    if synced_bank_accounts is not None:
        response["bankAccounts"] = synced_bank_accounts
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


@router.post("/reset")
async def reset_balances(
    req: ResetOpeningRequest,
    request: Request,
    ctx: AuthContext = Depends(require_posting_role),
    session: AsyncSession = Depends(get_db_session),
    step_up_token: str | None = Header(default=None, alias="Step-Up-Token"),
):
    """冲销已过账的期初凭证，以便重新调整或重新导入。"""
    request_id = request.headers.get("X-Request-ID") or f"reset-opening:{ctx.company_id}:{req.fiscal_year}"
    return await reset_opening_balances(
        ctx.company_id,
        req.fiscal_year,
        user_id=ctx.user_id,
        step_up_token=step_up_token,
        request_id=request_id,
        reason=req.reason or "期初数据冲销重置",
        session=session,
    )


@router.post("/health-baseline/preview")
async def preview_health_baseline(
    req: PreviewOpeningBaselineRequest,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    """锁账前实时预览期初健康基线（无写库副作用，供导入与试算平衡后即时展示）。"""
    baseline = await preview_opening_health_baseline(
        ctx.company_id,
        req.fiscal_year,
        [item.model_dump() for item in req.items],
        start_period=req.start_period,
        ytd_items=[item.model_dump() for item in req.ytd_items] if req.ytd_items else None,
        use_ai=req.use_ai,
        session=session,
    )
    return {"ok": True, "health_baseline": baseline}


@router.get("/balanced")
async def balance_status(
    fiscal_year: int,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    return await check_balanced(ctx.company_id, fiscal_year, session=session)


@router.put("/tax-memory")
async def update_tax_memory(
    req: UpdateTaxMemoryRequest,
    request: Request,
    ctx: AuthContext = Depends(require_posting_role),
    session: AsyncSession = Depends(get_db_session),
):
    """独立保存企业所得税期初抵扣基数（不触及期初会计凭证，锁账后也可补填）。"""
    request_id = (
        request.headers.get("X-Request-ID")
        or f"opening-tax-memory:{ctx.company_id}:{req.fiscal_year}"
    )
    tax_memory = await save_tax_opening_memory(
        ctx.company_id,
        req.fiscal_year,
        prior_year_loss=req.prior_year_loss,
        prepaid_cit_tax=req.prepaid_cit_tax,
        start_period=req.start_period,
        carryforward_advertising=req.carryforward_advertising,
        carryforward_education=req.carryforward_education,
        carryforward_donations=req.carryforward_donations,
        user_id=ctx.user_id,
        request_id=request_id,
        session=session,
    )
    return {"ok": True, "tax_memory": tax_memory}
