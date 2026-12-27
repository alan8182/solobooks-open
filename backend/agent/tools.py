# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""Agent 工具注册表：对现有 services 的薄包装。

- 只读工具直接执行；
- 写工具（propose_voucher）只产生"待确认动作"，不入账。
"""
from __future__ import annotations

import json
import logging
import math
import re
import time
from datetime import datetime
from decimal import Decimal
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional
from urllib.parse import urlencode

from agent import actions as agent_actions
from agent.memory import get_profile
from core.errors import AccountingError

logger = logging.getLogger(__name__)

MONTH_PATTERN = r"^\d{4}-(0[1-9]|1[0-2])$"
DATE_PATTERN = r"^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$"
PERIOD_PATTERN = r"^\d{4}-(Q[1-4]|0[1-9]|1[0-2])$"

# ponytail: 结账检查/申报包等复杂报表短时间（15s）进程内缓存，防止 agent 在单轮多步对话中高频重算拖垮 DB
_ANALYSIS_CACHE: Dict[tuple[str, str, str], tuple[float, Any]] = {}
_ANALYSIS_CACHE_TTL = 15.0


def _get_analysis_cache(tool_name: str, company_id: str, key_arg: str) -> Any | None:
    cache_key = (tool_name, company_id, key_arg)
    if cache_key in _ANALYSIS_CACHE:
        cached_at, val = _ANALYSIS_CACHE[cache_key]
        if time.monotonic() - cached_at < _ANALYSIS_CACHE_TTL:
            return val
    return None


def _set_analysis_cache(tool_name: str, company_id: str, key_arg: str, val: Any) -> None:
    now = time.monotonic()
    if len(_ANALYSIS_CACHE) > 64:
        stale = [k for k, (ts, _) in _ANALYSIS_CACHE.items() if now - ts >= _ANALYSIS_CACHE_TTL]
        for k in stale:
            _ANALYSIS_CACHE.pop(k, None)
    _ANALYSIS_CACHE[(tool_name, company_id, key_arg)] = (now, val)


def build_pending_actions_url(company_id: str, action_id: Optional[str] = None) -> str:
    """Build the login-protected narrow-pane URL for confirming pending drafts."""
    import config

    public_url = str(config.APP_PUBLIC_URL or "").strip().rstrip("/")
    params: list[tuple[str, str]] = []
    clean_action_id = str(action_id or "").strip()
    clean_company_id = str(company_id or "").strip()
    if clean_action_id:
        params.append(("actionId", clean_action_id))
    if clean_company_id:
        params.append(("companyId", clean_company_id))
    query = urlencode(params)
    return f"{public_url}/pending-actions?{query}" if query else f"{public_url}/pending-actions"


@dataclass
class ToolContext:
    user_id: str
    company_id: str
    source: str = "product"
    conversation_id: Optional[str] = None
    # 本轮用户消息附带的临时图片 id（仅记账动作写 evidence，工具本身不读图）
    source_images: List[str] = field(default_factory=list)


ToolHandler = Callable[..., Awaitable[Any]]


@dataclass
class Tool:
    name: str
    description: str
    parameters: Dict[str, Any]
    handler: ToolHandler

    def openai_schema(self) -> Dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


# ---------------------------------------------------------------------------
# 结果裁剪：控制进入上下文的体积
# ---------------------------------------------------------------------------

def _pick(item: Dict[str, Any], keys: tuple, fallback_limit: int = 400) -> Dict[str, Any]:
    out = {k: item[k] for k in keys if item.get(k) not in (None, "")}
    if not out:  # 字段名与预期不符时，退回原始数据（截断长值）
        for k, v in item.items():
            out[k] = v if not isinstance(v, str) or len(v) <= fallback_limit else v[:fallback_limit] + "…"
    return out


def _truncate(value: Any, limit: int) -> Any:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    if len(text) <= limit:
        return value
    return text[:limit] + "…（结果过长已截断）"


def _month_prefix(value: Any) -> str:
    text = str(value or "")
    return text[:7].replace("/", "-")


# ---------------------------------------------------------------------------
# 只读工具
# ---------------------------------------------------------------------------

async def _get_month_summary(ctx: ToolContext, month: str) -> Any:
    from services.ledger_service import get_balance_summary

    return await get_balance_summary(ctx.company_id, month)


async def _list_entries(
    ctx: ToolContext,
    month: Optional[str] = None,
    keyword: Optional[str] = None,
    billing_status: Optional[str] = None,
    has_invoice: Optional[bool] = None,
    limit: int = 30,
) -> Any:
    from services.entry_service import list_entries
    from services.invoice_tracking import effective_invoice_status

    rows = await list_entries(ctx.user_id, ctx.company_id)
    out: List[Dict[str, Any]] = []
    for row in rows:
        row_month = _month_prefix(row.get("occurDate") or row.get("occur_date") or row.get("createdAt") or row.get("created_at"))
        if month and month != row_month:
            continue
        if keyword:
            hay = " ".join(str(row.get(k) or "") for k in ("title", "category", "merchant", "note", "remark", "sellerName", "buyerName", "invoiceNumber")).lower()
            if keyword.lower() not in hay:
                continue
        status_value = effective_invoice_status(row)
        if has_invoice is not None:
            row_has_inv = bool(row.get("invoiceNumber") or row.get("invoiceType") or status_value)
            if row_has_inv != bool(has_invoice):
                continue
        if billing_status is not None:
            # reconciled 是银行对账维度，单独按原字段过滤；开票/单据结论优先读新字段。
            # 空字符串表示「完全未标记」：既没有开票结论，也不能带着 reconciled 等对账状态。
            if billing_status == "reconciled":
                actual = str(row.get("billingStatus") or "")
            elif billing_status == "":
                actual = status_value or str(row.get("billingStatus") or "")
            else:
                actual = status_value
            if actual != billing_status:
                continue
        out.append(
            _pick(
                row,
                (
                    "id", "direction", "amount", "title", "category", "occurDate", "createdAt",
                    "payer", "status", "invoiceNumber", "invoiceType", "sellerName", "buyerName",
                    "billingStatus", "invoiceTrackingStatus",
                ),
            )
        )
    cap = max(1, min(int(limit or 30), 100))
    return {"count": len(out[:cap]), "total": len(out), "entries": out[:cap]}


async def _list_invoice_entries(
    ctx: ToolContext, status: Optional[str] = None, limit: int = 30
) -> Any:
    """发票信息随账目 payload 存储（无独立发票表），此处过滤带发票字段的账目。"""
    from services.entry_service import list_entries
    from services.invoice_tracking import effective_invoice_status

    rows = await list_entries(ctx.user_id, ctx.company_id)
    out: List[Dict[str, Any]] = []
    for row in rows:
        status_value = effective_invoice_status(row)
        has_invoice = bool(row.get("invoiceNumber") or row.get("invoiceType") or status_value)
        if not has_invoice:
            continue
        if status:
            actual = str(row.get("billingStatus") or "") if status == "reconciled" else status_value
            if actual != status:
                continue
        out.append(_pick(row, ("id", "title", "amount", "direction", "category", "invoiceNumber", "invoiceType", "billingStatus", "invoiceTrackingStatus", "occurDate", "sellerName", "buyerName")))
        if len(out) >= max(1, min(int(limit or 30), 100)):
            break
    return {"count": len(out), "invoices": out}


async def _list_bank_statements(
    ctx: ToolContext,
    month: Optional[str] = None,
    matched: Optional[bool] = None,
    limit: int = 30,
) -> Any:
    from services.bank_service import get_statements

    rows = await get_statements(ctx.company_id)
    out: List[Dict[str, Any]] = []
    for row in rows:
        if month and month != _month_prefix(row.get("transaction_date")):
            continue
        matched_ids = row.get("matched_entry_ids") or ([row["matched_entry_id"]] if row.get("matched_entry_id") else [])
        is_matched = bool(matched_ids)
        if matched is not None and is_matched is not matched:
            continue
        out.append({"id": row.get("id"), "date": str(row.get("transaction_date") or "")[:10],
                    "amount": row.get("amount"), "description": row.get("description"),
                    "counterparty": row.get("counterparty") or "",
                    "direction": "income" if Decimal(str(row.get("amount") or 0)) >= 0 else "expense",
                    "matched": is_matched, "matchedEntryIds": matched_ids})
    cap = max(1, min(int(limit or 30), 100))
    return {"count": len(out[:cap]), "total": len(out), "statements": out[:cap]}


async def _list_fixed_assets(
    ctx: ToolContext,
    keyword: Optional[str] = None,
    status: Optional[str] = None,
    category: Optional[str] = None,
    page: int = 1,
    page_size: int = 50,
) -> Any:
    """固定资产台账：回答「有哪些资产/每月折旧多少/净值还剩多少」，结账账实核对入口。"""
    from db.session import session_scope
    from services.fixed_asset_service import list_assets

    safe_page = max(1, min(int(page or 1), 1000))
    safe_size = max(1, min(int(page_size or 50), 100))
    async with session_scope() as session:
        result = await list_assets(
            session,
            company_id=ctx.company_id,
            user_id=ctx.user_id,
            status=status or None,
            category=category or None,
            keyword=keyword or None,
            page=safe_page,
            page_size=safe_size,
        )
    # 投影：卡片 25+ 字段只留台账盘点/折旧核对所需，控上下文体积
    items = [
        _pick(a, (
            "id", "code", "name", "category", "categoryName", "status",
            "acquisitionDate", "originalValue", "accumulatedDepreciation",
            "netValue", "monthlyDepreciation", "remainingMonths",
            "depreciationMethod", "lastDepreciatedPeriod",
        ))
        for a in result.get("items", [])
    ]
    return {
        "total": result.get("total", 0),
        "count": len(items),
        "page": result.get("page", safe_page),
        "pageSize": result.get("pageSize", safe_size),
        "assets": items,
    }


async def _list_intangible_assets(
    ctx: ToolContext,
    keyword: Optional[str] = None,
    status: Optional[str] = None,
    category: Optional[str] = None,
    expiring_in_days: Optional[int] = None,
    page: int = 1,
    page_size: int = 50,
) -> Any:
    """无形资产台账：查询软件著作权、商标、专利、域名等无形资产原值、累计摊销、净值与权利到期日。"""
    from db.session import session_scope
    from services.intangible_asset_service import list_assets

    safe_page = max(1, min(int(page or 1), 1000))
    safe_size = max(1, min(int(page_size or 50), 100))
    safe_days = max(1, min(int(expiring_in_days), 3650)) if expiring_in_days is not None else None
    async with session_scope() as session:
        result = await list_assets(
            session,
            company_id=ctx.company_id,
            user_id=ctx.user_id,
            status=status or None,
            category=category or None,
            keyword=keyword or None,
            expiring_in_days=safe_days,
            page=safe_page,
            page_size=safe_size,
        )
    # 投影：只保留台账盘点、摊销核对与权利到期预警所需字段，控上下文体积
    items = [
        _pick(
            a,
            (
                "id",
                "code",
                "name",
                "category",
                "categoryName",
                "status",
                "originalValue",
                "accumulatedAmortization",
                "netValue",
                "usefulLifeMonths",
                "remainingMonths",
                "lastAmortizedPeriod",
                "amortizationEndPeriod",
                "legalCertNo",
                "expiryDate",
                "rdProjectId",
            ),
        )
        for a in result.get("items", [])
    ]
    return {
        "total": result.get("total", 0),
        "count": len(items),
        "page": result.get("page", safe_page),
        "pageSize": result.get("pageSize", safe_size),
        "assets": items,
    }


async def _list_assets(
    ctx: ToolContext,
    asset_type: str = "all",
    keyword: Optional[str] = None,
    status: Optional[str] = None,
    category: Optional[str] = None,
    expiring_in_days: Optional[int] = None,
    page: int = 1,
    page_size: int = 50,
) -> Any:
    """统一资产台账查询：按 asset_type=fixed/intangible/all 返回固定资产与无形资产原值、累计折旧/摊销与净值。"""
    kind = str(asset_type or "all").strip().lower()
    if kind == "fixed":
        res = await _list_fixed_assets(
            ctx, keyword=keyword, status=status, category=category, page=page, page_size=page_size
        )
        return {"assetType": "fixed", "fixedAssets": res}
    if kind == "intangible":
        res = await _list_intangible_assets(
            ctx,
            keyword=keyword,
            status=status,
            category=category,
            expiring_in_days=expiring_in_days,
            page=page,
            page_size=page_size,
        )
        return {"assetType": "intangible", "intangibleAssets": res}
    fixed = await _list_fixed_assets(
        ctx, keyword=keyword, status=status, category=category, page=page, page_size=page_size
    )
    intangible = await _list_intangible_assets(
        ctx,
        keyword=keyword,
        status=status,
        category=category,
        expiring_in_days=expiring_in_days,
        page=page,
        page_size=page_size,
    )
    return {
        "assetType": "all",
        "totalFixed": fixed.get("total", 0),
        "totalIntangible": intangible.get("total", 0),
        "fixedAssets": fixed,
        "intangibleAssets": intangible,
    }


async def _get_advance_balances(ctx: ToolContext, month: Optional[str] = None) -> Any:
    """股东/员工垫付台账：按垫付人汇总其他应付款的期初、本期发生、报销冲销与期末未报余额。"""
    from datetime import datetime, timezone
    from services.ledger_service import query_advance_balances

    target_month = month or datetime.now(timezone.utc).strftime("%Y-%m")
    return await query_advance_balances(ctx.company_id, target_month)


async def _list_auxiliary_items(
    ctx: ToolContext,
    kind: str,
    keyword: str = "",
    include_inactive: bool = False,
    limit: int = 50,
) -> Any:
    """查询辅助核算档案（往来单位 / 部门 / 项目 / 职员）。"""
    from services.auxiliary_service import list_master

    safe_limit = max(1, min(int(limit or 50), 100))
    return await list_master(
        ctx.company_id,
        kind,
        keyword=str(keyword or ""),
        include_inactive=bool(include_inactive),
        page=1,
        page_size=safe_limit,
    )


async def _get_auxiliary_balances(
    ctx: ToolContext,
    kind: str,
    month: Optional[str] = None,
    account_code: Optional[str] = None,
    include_zero: bool = False,
) -> Any:
    """查询核算项目余额表（往来单位 / 部门 / 项目 / 职员）。"""
    from datetime import datetime, timezone
    from services.auxiliary_ledger_service import query_auxiliary_balances

    target_month = month or datetime.now(timezone.utc).strftime("%Y-%m")
    return await query_auxiliary_balances(
        ctx.company_id,
        kind,
        target_month,
        account_code=account_code,
        include_zero=bool(include_zero),
    )


async def _get_auxiliary_sub_ledger(
    ctx: ToolContext,
    kind: str,
    item_id: str,
    month: Optional[str] = None,
    account_code: Optional[str] = None,
) -> Any:
    """查询核算项目明细账（逐笔凭证分录与滚动余额）。"""
    from datetime import datetime, timezone
    from services.auxiliary_ledger_service import query_auxiliary_sub_ledger

    target_month = month or datetime.now(timezone.utc).strftime("%Y-%m")
    return await query_auxiliary_sub_ledger(
        ctx.company_id,
        kind,
        item_id,
        target_month,
        account_code=account_code,
    )


async def _get_auxiliary_combination(
    ctx: ToolContext,
    row_dim: str,
    col_dim: str,
    month: Optional[str] = None,
    metric: str = "net",
    account_code: Optional[str] = None,
) -> Any:
    """查询核算项目组合表（两维交叉统计矩阵）。"""
    from datetime import datetime, timezone
    from services.auxiliary_ledger_service import query_auxiliary_combination

    target_month = month or datetime.now(timezone.utc).strftime("%Y-%m")
    return await query_auxiliary_combination(
        ctx.company_id,
        row_dim,
        col_dim,
        target_month,
        metric=str(metric or "net"),
        account_code=account_code,
    )


async def _list_private_expenses(
    ctx: ToolContext,
    owner_name: Optional[str] = None,
    direction: Optional[str] = None,
    record_type: Optional[str] = None,
    platform: Optional[str] = None,
    settlement_status: Optional[str] = None,
    invoice_status: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    page: int = 1,
    page_size: int = 50,
) -> Any:
    """查询老板私账台账与收支汇总（体外无票支出、非对公平台收支与在途押金）。"""
    from services.private_expense_service import get_expense_summary, list_expenses

    safe_page = max(1, min(int(page or 1), 1000))
    safe_size = max(1, min(int(page_size or 50), 100))
    resolved_owner = str(owner_name or "").strip()
    filter_kwargs = {
        "owner_name": resolved_owner,
        "direction": str(direction or "").strip(),
        "record_type": str(record_type or "").strip(),
        "platform": str(platform or "").strip(),
        "settlement_status": str(settlement_status or "").strip(),
        "invoice_status": str(invoice_status or "").strip(),
        "start_date": str(start_date or "").strip(),
        "end_date": str(end_date or "").strip(),
    }
    result = await list_expenses(
        company_id=ctx.company_id,
        page=safe_page,
        page_size=safe_size,
        **filter_kwargs,
    )
    summary = await get_expense_summary(company_id=ctx.company_id, **filter_kwargs)

    # 投影：保留私账核心字段，控制上下文体积
    items = [
        _pick(
            it,
            (
                "id",
                "title",
                "amount",
                "direction",
                "record_type",
                "platform",
                "category",
                "occur_date",
                "owner_name",
                "private_account",
                "invoice_status",
                "tax_deduct_expectation",
                "settlement_status",
                "linked_entry_id",
                "linked_voucher_no",
                "memo",
            ),
        )
        for it in result.get("items", [])
    ]
    return {
        "total": result.get("total", 0),
        "count": len(items),
        "page": safe_page,
        "pageSize": safe_size,
        "items": items,
        "summary": {
            "totalCount": summary.get("count", 0),
            "openExpenseAmount": summary.get("open_expense_amount", "0.00"),
            "openNetIncomeAmount": summary.get("open_net_income_amount", "0.00"),
            "openDepositAmount": summary.get("open_deposit_amount", "0.00"),
            "transferredCount": summary.get("transferred_count", 0),
            "transferredAmount": summary.get("transferred_amount", "0.00"),
            "expenseAmount": summary.get("expense_amount", "0.00"),
            "incomeAmount": summary.get("income_amount", "0.00"),
            "availableIncomeAmount": summary.get("available_income_amount", "0.00"),
            "offsetAmount": summary.get("offset_amount", "0.00"),
            "balanceAmount": summary.get("balance_amount", "0.00"),
        },
    }


async def _record_private_expense(
    ctx: ToolContext,
    title: str,
    amount: float,
    direction: str = "expense",
    record_type: Optional[str] = None,
    platform: Optional[str] = None,
    category: Optional[str] = None,
    occur_date: Optional[str] = None,
    owner_name: Optional[str] = None,
    private_account: Optional[str] = None,
    invoice_status: str = "no_invoice",
    tax_deduct_expectation: Optional[str] = None,
    memo: Optional[str] = None,
) -> Any:
    """直接记入老板私账（体外无票支出、非对公平台收支/退货佣金或平台押金）。"""
    from datetime import date
    from services.private_expense_service import create_expense

    target_date = str(occur_date or date.today().isoformat())[:10]
    data = {
        "title": str(title).strip(),
        "amount": amount,
        "direction": str(direction or "expense").strip(),
        "record_type": str(record_type or "").strip() or None,
        "platform": str(platform or "").strip(),
        "category": str(category or "").strip(),
        "occur_date": target_date,
        "payer": "boss_personal",
        "owner_name": str(owner_name or "本人").strip() or "本人",
        "private_account": str(private_account or "").strip(),
        "is_available": True,
        "memo": str(memo or "").strip(),
        "invoice_status": str(invoice_status or "no_invoice").strip(),
        "tax_deduct_expectation": str(tax_deduct_expectation or "").strip() or None,
    }
    created = await create_expense(company_id=ctx.company_id, user_id=ctx.user_id, data=data)
    return {
        "success": True,
        "expense": created,
        "message": f"已记入老板私账：{created['title']} {created['amount']} 元（{target_date}）",
    }


async def _get_aging(ctx: ToolContext, kind: str = "ar", group_by: str = "none") -> Any:
    from services.aging_service import query_ap_aging, query_ar_aging

    # group_by=partner 时按往来单位分组（P0 WP2 升级），默认 none 保持旧结构
    resolved = "partner" if str(group_by or "").lower() == "partner" else "none"
    if str(kind).lower() == "ap":
        return await query_ap_aging(ctx.company_id, group_by=resolved)
    return await query_ar_aging(ctx.company_id, group_by=resolved)


async def _get_cash_forecast(
    ctx: ToolContext,
    horizon_days: int = 60,
    scenario: str = "neutral",
) -> Any:
    """滚动现金流预测（回答'钱还能撑多久/什么时候跌破安全线/客户拖欠会怎样'）。"""
    from services.cash_forecast_service import calculate_cash_forecast

    safe_days = max(7, min(int(horizon_days or 60), 180))
    res = await calculate_cash_forecast(
        ctx.company_id,
        horizon_days=safe_days,
        scenario=str(scenario or "neutral"),
    )
    return {
        "asOf": res.get("asOf"),
        "horizonDays": res.get("horizonDays"),
        "scenario": res.get("scenario"),
        "currentCash": str(res.get("currentCash")),
        "endingCash": str(res.get("endingCash")),
        "minBalance": str(res.get("minBalance")),
        "minBalanceDate": res.get("minBalanceDate"),
        "safetyThreshold": str(res.get("safetyThreshold")),
        "runwayMonths": str(res.get("runwayMonths")) if res.get("runwayMonths") is not None else None,
        "isDeficitProjected": res.get("isDeficitProjected"),
        "deficitDate": res.get("deficitDate"),
        "overdueReceivables": res.get("overdueReceivables", [])[:5],
        "scenarioSummary": res.get("scenarioSummary"),
    }


async def _record_cash_forecast_event(
    ctx: ToolContext,
    name: str,
    amount: float,
    type: str = "outflow",
    date: Optional[str] = None,
    repeat: str = "none",
    repeat_day: Optional[int] = None,
    confidence: str = "high",
    memo: Optional[str] = None,
) -> Any:
    """登记一笔未来的现金收支预期事件（如未签合同的口头回款、一次性设备采购、临时分红或大额预算支出），用于滚动现金流推演与资金跑道测算。"""
    from services.cash_forecast_service import (
        get_cash_forecast_config,
        save_cash_forecast_config,
        calculate_cash_forecast,
    )
    import uuid

    cfg = await get_cash_forecast_config(ctx.company_id)
    events = list(cfg.get("manualCashEvents") or [])

    new_event = {
        "id": f"evt_{uuid.uuid4().hex[:8]}",
        "name": str(name).strip(),
        "type": "inflow" if str(type).lower() == "inflow" else "outflow",
        "amount": str(round(float(amount), 2)),
        "date": str(date or "")[:10],
        "repeat": repeat if repeat in ("monthly", "quarterly", "yearly") else "none",
        "repeatDay": int(repeat_day) if repeat_day else None,
        "confidence": confidence if confidence in ("high", "medium", "low") else "high",
        "enabled": True,
    }
    events.append(new_event)
    cfg["manualCashEvents"] = events
    await save_cash_forecast_config(ctx.company_id, cfg)

    fc = await calculate_cash_forecast(ctx.company_id, horizon_days=60, scenario="neutral")

    direction_text = "预期流入" if new_event["type"] == "inflow" else "预期支出"
    return {
        "status": "success",
        "event": new_event,
        "message": f"已成功登记【{new_event['name']}】{direction_text} ¥{new_event['amount']}，已纳入滚动现金流预测日程。",
        "currentCash": str(fc.get("currentCash")),
        "endingCash": str(fc.get("endingCash")),
        "minBalance": str(fc.get("minBalance")),
        "runwayMonths": str(fc.get("runwayMonths") or "充裕"),
        "isDeficitProjected": fc.get("isDeficitProjected"),
        "deficitDate": fc.get("deficitDate"),
    }


async def _get_business_attribution(
    ctx: ToolContext,
    month: Optional[str] = None,
    compare_mode: str = "mom",
) -> Any:
    """利润去向分析与利现对齐（回答'为什么利润降了/钱去哪了/为什么账面有利润却没现钱'）。"""
    from datetime import datetime, timezone
    from services.variance_attribution_service import get_business_attribution

    target_month = month or datetime.now(timezone.utc).strftime("%Y-%m")
    res = await get_business_attribution(
        ctx.company_id,
        base_month=target_month,
        compare_mode=str(compare_mode or "mom"),
    )
    return {
        "baseMonth": res.get("baseMonth"),
        "compareMonth": res.get("compareMonth"),
        "baseProfit": str(res.get("baseProfit")),
        "compareProfit": str(res.get("compareProfit")),
        "profitDelta": str(res.get("profitDelta")),
        "topIncomeDrivers": res.get("topIncomeDrivers", [])[:5],
        "topExpenseDrivers": res.get("topExpenseDrivers", [])[:5],
        "anomalies": res.get("anomalies", []),
        "netCashFlow": str(res.get("netCashFlow")),
        "bridgeSummary": res.get("plainSummary"),
    }


async def _get_income_statement(
    ctx: ToolContext,
    month: Optional[str] = None,
    view_mode: str = "summary",
    basis: str = "posting",
) -> Any:
    """利润表（含老板视角经营拆解、费用结构与法定口径/业务口径切换）。"""
    from datetime import datetime, timezone
    from db.session import session_scope
    from deps.auth import AuthContext
    from routers.report import IncomeStatementRequest, income_statement

    target_month = month or datetime.now(timezone.utc).strftime("%Y-%m")
    auth = AuthContext(user_id=ctx.user_id, company_id=ctx.company_id)
    req = IncomeStatementRequest(
        month=target_month,
        viewMode=view_mode if view_mode in ("summary", "quarterly") else "summary",
        basis=basis if basis in ("posting", "business") else "posting",
    )
    async with session_scope() as session:
        res = await income_statement(req, auth, session)
    data = res.model_dump(mode="json")
    # 裁剪零发生额非小计行，控制 MCP 上下文体积
    data["rows"] = [
        row
        for row in (data.get("rows") or [])
        if row.get("isSubtotal")
        or any(float(v or 0) != 0 for v in (row.get("values") or {}).values())
    ]
    return data


async def _get_balance_sheet(
    ctx: ToolContext,
    month: Optional[str] = None,
    period_type: str = "month",
) -> Any:
    """资产负债表（资产、负债、权益合计、配平状态与主要科目余额）。"""
    from datetime import datetime, timezone
    from deps.auth import AuthContext
    from routers.report import BalanceSheetRequest, balance_sheet

    target_month = month or datetime.now(timezone.utc).strftime("%Y-%m")
    auth = AuthContext(user_id=ctx.user_id, company_id=ctx.company_id)
    req = BalanceSheetRequest(
        month=target_month,
        periodType=period_type if period_type in ("month", "quarter") else "month",
    )
    res = await balance_sheet(req, auth)
    data = res.model_dump(mode="json")
    std = data.pop("standard", None)
    if isinstance(std, dict):
        data["standardBalanced"] = std.get("balanced")
        data["openingKnown"] = std.get("openingKnown")
    return data


async def _get_cash_flow_statement(
    ctx: ToolContext,
    month: Optional[str] = None,
    period_type: str = "month",
) -> Any:
    """现金流量表（经营/投资/筹资活动现金净额、期初期末现金与配平校验，过滤全零行）。"""
    from datetime import datetime, timezone
    from db.session import session_scope
    from deps.auth import AuthContext
    from routers.report import CashFlowRequest, cash_flow

    target_month = month or datetime.now(timezone.utc).strftime("%Y-%m")
    auth = AuthContext(user_id=ctx.user_id, company_id=ctx.company_id)
    req = CashFlowRequest(
        month=target_month,
        periodType=period_type if period_type in ("month", "quarter") else "month",
    )
    async with session_scope() as session:
        res = await cash_flow(req, auth, session)
    data = res.model_dump(mode="json")
    for section in ("operating", "investing", "financing"):
        rows = data.get(section)
        if isinstance(rows, list):
            data[section] = [
                it
                for it in rows
                if float(it.get("inflow") or 0) != 0
                or float(it.get("outflow") or 0) != 0
                or float(it.get("netAmount") or 0) != 0
            ]
    return data


async def _get_sub_ledger(
    ctx: ToolContext,
    account_code: str,
    month: Optional[str] = None,
    partner_id: Optional[str] = None,
    limit: int = 50,
) -> Any:
    """按会计科目编码查指定月份明细账（逐笔借贷发生额与滚动余额）。"""
    from datetime import datetime, timezone
    from services.ledger_service import query_sub_ledger

    clean_code = str(account_code or "").strip()
    if not clean_code:
        return {"error": "account_code 不能为空（例如 1002、1122、2202、6001）"}
    target_month = month or datetime.now(timezone.utc).strftime("%Y-%m")
    rows = await query_sub_ledger(
        ctx.company_id,
        clean_code,
        target_month,
        partner_id=str(partner_id).strip() if partner_id else None,
    )
    cap = max(1, min(int(limit or 50), 100))
    items = rows[:cap]
    return {
        "accountCode": clean_code,
        "month": target_month,
        "total": len(rows),
        "count": len(items),
        "truncated": len(rows) > cap,
        "closingBalance": rows[-1]["balance"] if rows else "0.00",
        "items": items,
    }


async def _get_salary_summary(
    ctx: ToolContext,
    month: Optional[str] = None,
) -> Any:
    """月度工资表与薪酬成本汇总（严格只读，不自动建表、不返回身份证与银行卡号）。"""
    from datetime import datetime, timezone
    from core.money import ZERO, money, money_text
    from services.database import get_conn
    from services.salary_service import _ensure_db_ready

    target_month = month or datetime.now(timezone.utc).strftime("%Y-%m")
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        cur_sheet = await conn.execute(
            "SELECT id, status, accrual_voucher_id, payment_voucher_id, "
            "ss_paid_voucher_id, hf_paid_voucher_id, tax_paid_voucher_id, "
            "personal_housing_fund_total, company_housing_fund_total "
            "FROM salary_sheets WHERE company_id = ? AND month = ?",
            (ctx.company_id, target_month),
        )
        sheet = await cur_sheet.fetchone()
        if not sheet:
            cur_emp = await conn.execute(
                "SELECT COUNT(*) AS cnt FROM employees WHERE company_id = ? AND is_active = 1",
                (ctx.company_id,),
            )
            emp_row = await cur_emp.fetchone()
            emp_count = int(emp_row["cnt"] or 0) if emp_row else 0
            return {
                "month": target_month,
                "exists": False,
                "status": "not_created",
                "activeEmployeeCount": emp_count,
                "headcount": 0,
                "totals": {
                    "grossSalary": "0.00",
                    "personalSocialSecurity": "0.00",
                    "personalHousingFund": "0.00",
                    "personalTax": "0.00",
                    "netSalary": "0.00",
                    "companySocialSecurity": "0.00",
                    "companyHousingFund": "0.00",
                    "totalCost": "0.00",
                },
                "records": [],
            }

        cur_recs = await conn.execute(
            "SELECT sr.employee_id, sr.employee_name, e.department, e.is_owner, "
            "sr.base_salary, sr.bonus, sr.allowance, sr.deduction, "
            "sr.personal_social_security, sr.personal_tax, sr.company_social_security, "
            "sr.net_salary, sr.total_cost, sr.personal_housing_fund, sr.company_housing_fund, "
            "sr.remark "
            "FROM salary_records sr "
            "LEFT JOIN employees e ON e.id = sr.employee_id AND e.company_id = ? "
            "WHERE sr.sheet_id = ? "
            "ORDER BY sr.employee_name ASC",
            (ctx.company_id, sheet["id"]),
        )
        rec_rows = await cur_recs.fetchall()
    finally:
        await conn.close()

    gross_sum = ZERO
    personal_ss_sum = ZERO
    personal_hf_sum = ZERO
    tax_sum = ZERO
    net_sum = ZERO
    company_ss_sum = ZERO
    company_hf_sum = ZERO
    cost_sum = ZERO
    records: List[Dict[str, Any]] = []

    for r in rec_rows:
        gross = money(
            money(r["base_salary"] or ZERO)
            + money(r["bonus"] or ZERO)
            + money(r["allowance"] or ZERO)
            - money(r["deduction"] or ZERO)
        )
        p_ss = money(r["personal_social_security"] or ZERO)
        p_hf = money(r["personal_housing_fund"] or ZERO)
        p_tax = money(r["personal_tax"] or ZERO)
        net = money(r["net_salary"] or ZERO)
        c_ss = money(r["company_social_security"] or ZERO)
        c_hf = money(r["company_housing_fund"] or ZERO)
        cost = money(r["total_cost"] or ZERO)

        gross_sum += gross
        personal_ss_sum += p_ss
        personal_hf_sum += p_hf
        tax_sum += p_tax
        net_sum += net
        company_ss_sum += c_ss
        company_hf_sum += c_hf
        cost_sum += cost

        records.append(
            {
                "employeeName": r["employee_name"],
                "department": r["department"] or "",
                "isOwner": bool(r["is_owner"]),
                "grossSalary": money_text(gross),
                "personalSocialSecurity": money_text(p_ss),
                "personalHousingFund": money_text(p_hf),
                "personalTax": money_text(p_tax),
                "netSalary": money_text(net),
                "companySocialSecurity": money_text(c_ss),
                "companyHousingFund": money_text(c_hf),
                "totalCost": money_text(cost),
                "remark": r["remark"] or "",
            }
        )

    if personal_hf_sum == ZERO and sheet["personal_housing_fund_total"]:
        personal_hf_sum = money(sheet["personal_housing_fund_total"])
    if company_hf_sum == ZERO and sheet["company_housing_fund_total"]:
        company_hf_sum = money(sheet["company_housing_fund_total"])

    return {
        "month": target_month,
        "exists": True,
        "status": sheet["status"],
        "headcount": len(records),
        "vouchers": {
            "hasAccrualVoucher": bool(sheet["accrual_voucher_id"]),
            "hasPaymentVoucher": bool(sheet["payment_voucher_id"]),
            "hasSocialSecurityVoucher": bool(sheet["ss_paid_voucher_id"]),
            "hasHousingFundVoucher": bool(sheet["hf_paid_voucher_id"]),
            "hasTaxVoucher": bool(sheet["tax_paid_voucher_id"]),
        },
        "totals": {
            "grossSalary": money_text(money(gross_sum)),
            "personalSocialSecurity": money_text(money(personal_ss_sum)),
            "personalHousingFund": money_text(money(personal_hf_sum)),
            "personalTax": money_text(money(tax_sum)),
            "netSalary": money_text(money(net_sum)),
            "companySocialSecurity": money_text(money(company_ss_sum)),
            "companyHousingFund": money_text(money(company_hf_sum)),
            "totalCost": money_text(money(cost_sum)),
        },
        "records": records,
    }


async def _get_health_score(
    ctx: ToolContext,
    month: Optional[str] = None,
) -> Any:
    """企业健康评分与财税体检（综合得分、维度明细、扣分项、税局/银行视角与整改建议）。"""
    from datetime import datetime, timezone
    from db.session import session_scope
    from deps.auth import AuthContext
    from routers.report import HealthScoreRequest, health_score

    target_month = month or datetime.now(timezone.utc).strftime("%Y-%m")
    auth = AuthContext(user_id=ctx.user_id, company_id=ctx.company_id)
    req = HealthScoreRequest(month=target_month, includeDiagnosis=False)
    async with session_scope() as session:
        res = await health_score(req, auth, session)
    return res.model_dump(mode="json")


async def _list_todos(
    ctx: ToolContext,
    type: Optional[str] = None,
    level: Optional[str] = None,
    limit: int = 50,
) -> Any:
    from services.todo_service import list_todos

    rows = await list_todos(ctx.user_id, ctx.company_id)
    filtered: List[Dict[str, Any]] = []
    for t in rows:
        if type and str(t.get("type") or "") != type:
            continue
        if level and str(t.get("level") or "") != level:
            continue
        filtered.append(_pick(t, ("rule_id", "type", "level", "title", "desc", "amount", "entryId"), fallback_limit=200))
    cap = max(1, min(int(limit or 50), 200))
    return {"count": len(filtered[:cap]), "total": len(filtered), "todos": filtered[:cap]}


async def _list_pending_actions(
    ctx: ToolContext,
    status: str = "pending",
    limit: int = 20,
) -> Any:
    """查询 AI 起草的待确认动作列表与最新状态（只读）。"""
    resolved_status = str(status or "pending").strip().lower()
    safe_limit = max(1, min(int(limit or 20), 50))
    rows = await agent_actions.list_actions(
        ctx.company_id,
        status=None if resolved_status == "all" else resolved_status,
        limit=safe_limit,
    )
    items: List[Dict[str, Any]] = []
    for row in rows:
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        batch = payload.get("items") if isinstance(payload.get("items"), list) else None
        item: Dict[str, Any] = {
            "actionId": row.get("id"),
            "actionType": row.get("actionType"),
            "title": row.get("title"),
            "status": row.get("status"),
            "itemCount": len(batch) if batch is not None else 1,
            "createdAt": row.get("createdAt"),
            "expiresAt": row.get("expiresAt"),
        }
        if row.get("resolvedAt"):
            item["resolvedAt"] = row.get("resolvedAt")
        if row.get("status") == "pending":
            item["confirmUrl"] = build_pending_actions_url(ctx.company_id, row.get("id"))
        items.append(item)
    return {"count": len(items), "statusFilter": resolved_status, "actions": items}


async def _search_books(ctx: ToolContext, query: str) -> Any:
    from services.search_service import search_all

    return _truncate(await search_all(ctx.company_id, str(query or "")), 6000)


async def _get_company_profile(ctx: ToolContext) -> Any:
    profile = await get_profile(ctx.company_id)
    # 员工名单：让 agent 能核实"员工小李垫的"里的姓名是否真实存在，
    # 避免它凭空编一个名字写进「其他应付款-员工往来」。员工模块没启用时留空数组。
    try:
        from services.salary_service import list_employees

        employees = await list_employees(ctx.company_id)
        profile["employees"] = [
            {
                "name": e.get("name"),
                "department": e.get("department"),
                "isOwner": bool(e.get("is_owner")),
            }
            for e in employees
        ]
    except Exception:  # 员工档案读取失败不阻塞画像查询
        profile["employees"] = []
    return profile


async def _update_company_profile(
    ctx: ToolContext,
    industry: Optional[str] = None,
    taxpayer_type: Optional[str] = None,
    merchant_category: Optional[dict] = None,
    notes: Optional[str] = None,
) -> Any:
    """更新公司画像（低风险记忆写操作，直接生效并记审计）。

    merchant_category 形如 {"UU跑腿": "交通费"}，表示"以后这类商家就记这个分类"。
    """
    from agent.memory import save_profile, get_profile

    profile = await get_profile(ctx.company_id)
    changed = []
    if industry:
        profile["industry"] = industry
        changed.append("行业")
    if taxpayer_type:
        profile["taxpayerType"] = taxpayer_type
        changed.append("纳税人身份")
    if notes:
        profile["notes"] = notes
        changed.append("备注")
    if merchant_category and isinstance(merchant_category, dict):
        prefs = dict(profile.get("categoryPreferences") or {})
        for merchant, category in merchant_category.items():
            entry = dict(prefs.get(str(merchant)) or {})
            entry["category"] = str(category)
            entry["count"] = int(entry.get("count") or 0) + 2
            prefs[str(merchant)] = entry
        profile["categoryPreferences"] = prefs
        changed.append("分类习惯")
    if not changed:
        return {"updated": False, "message": "没有提供任何可更新的字段"}
    await save_profile(ctx.company_id, profile)
    from services.audit_service import log_action

    await log_action(
        ctx.company_id, ctx.user_id, "agent_profile_update", "company_profile", ctx.company_id,
        {"changed": changed},
    )
    return {"updated": True, "changed": changed, "profile": profile}


async def _get_entry_detail(ctx: ToolContext, entry_id: str) -> Any:
    from services.entry_service import get_entry

    row = await get_entry(str(entry_id), user_id=ctx.user_id, company_id=ctx.company_id)
    if row is None:
        return {"found": False, "message": f"未找到条目 {entry_id}"}
    return {"found": True, "entry": _truncate(row, 5000)}


# ---------------------------------------------------------------------------
# 结账工具（M2）
# ---------------------------------------------------------------------------

async def _run_close_checks(
    ctx: ToolContext,
    month: str,
    findingLimit: int = 100,
    findingCursor: int = 0,
) -> Any:
    """运行结账五项检查（账证/账账/账实/账表/税表）。"""
    month_str = str(month)

    from db.session import session_scope
    from services.closing_workflow_service import get_closing_snapshot

    async with session_scope() as session:
        return await get_closing_snapshot(
            session,
            ctx.company_id,
            month_str,
            user_id=ctx.user_id,
            compact=True,
            finding_limit=findingLimit,
            finding_cursor=findingCursor,
        )


async def _list_unmatched(
    ctx: ToolContext,
    month: Optional[str] = None,
    limit: int = 20,
    snapshotHash: Optional[str] = None,
    findingLimit: int = 20,
    findingCursor: int = 0,
) -> Any:
    """票/流/账差异：未匹配流水清单（带 ID）+ AI 对账建议（带可直接用的 ID 对）。"""
    from datetime import datetime, timezone
    from services.bank_service import get_difference_report, ai_suggest_matches, get_statements
    from services.accounting_core_service import period_start_for

    target_month = str(month or "").strip() or datetime.now(timezone.utc).strftime("%Y-%m")
    month = period_start_for(target_month).strftime("%Y-%m")
    from db.session import session_scope
    from services.closing_workflow_service import get_closing_snapshot, validate_snapshot_hash

    async with session_scope() as session:
        if snapshotHash:
            snapshot = await validate_snapshot_hash(
                session,
                ctx.company_id,
                month,
                snapshotHash,
                user_id=ctx.user_id,
            )
        else:
            snapshot = await get_closing_snapshot(
                session,
                ctx.company_id,
                month,
                user_id=ctx.user_id,
            )
    diff = await get_difference_report(ctx.company_id, month)

    # 本月未匹配流水的真实 ID 清单（difference report 只有摘要，没有 ID）
    unmatched_rows = sorted([
        row for row in await get_statements(ctx.company_id)
        if str(row.get("transaction_date") or "")[:7] == month
        and not row.get("matched_entry_ids") and not row.get("matched_entry_id")
    ], key=lambda row: (str(row.get("transaction_date") or ""), str(row.get("id") or "")))

    # Preserve the complete group: income plus fees may settle one statement.
    suggestions_error: Optional[str] = None
    try:
        raw_suggestions = await ai_suggest_matches(ctx.company_id, limit=max(1, min(int(limit or 20), 10)), month=month, user_id=ctx.user_id)
    except AccountingError:
        raise  # 配额超限对 MCP 客户端可见（工具报错），不能伪装成「无建议」
    except Exception:
        # 降级必须对 agent 可见：空数组与「无可匹配」从外部看一模一样，会误导对账决策
        logger.exception("ai_suggest_matches failed")
        raw_suggestions = []
        suggestions_error = "AI 对账建议生成失败（已跳过），请人工核对或稍后重试 list_unmatched"
    suggestions = [
        {
            "statementId": s.get("statementId"),
            "statement": s.get("statement"),
            "matchedEntryId": s.get("matchedEntryId"),
            "matchedEntry": s.get("matchedEntry"),
            "matchedEntryIds": s.get("matchedEntryIds") or ([s["matchedEntryId"]] if s.get("matchedEntryId") else []),
            "matchedEntries": s.get("matchedEntries"),
            "type": s.get("type"),
            "reason": s.get("reason"),
            "amountDifference": s.get("amountDifference"),
        }
        for s in raw_suggestions
        if isinstance(s, dict) and s.get("statementId") in {row["id"] for row in unmatched_rows}
    ]

    book_findings = [
        item
        for item in (snapshot.get("findings") or [])
        if item.get("checkCode") == "BOOK_TO_ACTUAL"
    ]
    cursor = max(0, int(findingCursor or 0))
    page_size = max(1, min(int(findingLimit or 20), 100))
    page = book_findings[cursor:cursor + page_size]
    next_cursor = cursor + len(page)

    async with session_scope() as session:
        await validate_snapshot_hash(
            session,
            ctx.company_id,
            month,
            snapshot.get("snapshotHash"),
            user_id=ctx.user_id,
        )

    return {
        "month": month,
        "schemaVersion": snapshot.get("schemaVersion"),
        "snapshotHash": snapshot.get("snapshotHash"),
        "periodVersion": snapshot.get("periodVersion"),
        "generatedAt": snapshot.get("generatedAt"),
        "findings": page,
        "findingsTotal": len(book_findings),
        "nextFindingCursor": next_cursor if next_cursor < len(book_findings) else None,
        "unmatchedStatements": [
            {
                "statementId": r["id"],
                "date": str(r["transaction_date"]),
                "description": r["description"],
                "amount": float(r["amount"] or 0),
            }
            for r in unmatched_rows
        ],
        "aiSuggestions": suggestions,
        "aiSuggestionsError": suggestions_error,
        "usage": (
            "AI 建议只用于展示，执行时必须使用 findings[].findingId、snapshotHash 和权威 statementId。"
            "已有凭证的匹配将完整 matchedEntryIds 传入 propose_match；没有对应凭证的流水使用 "
            "propose_statement_vouchers，逐笔传 statementId 与服务端有效 category。"
            "其他类型需人工核对；金额、方向、日期、摘要一律以工具返回为准。"
        ),
        "differenceSummary": _truncate(diff, 3000),
    }


def _signed_to_debit_credit(signed_val: Any, normal_side: str, account_code: str) -> Dict[str, str]:
    val = Decimal(str(signed_val or "0"))
    if normal_side == "debit":
        debit_val = val if val > Decimal("0") else Decimal("0")
        credit_val = -val if val < Decimal("0") else Decimal("0")
    else:
        credit_val = val if val > Decimal("0") else Decimal("0")
        debit_val = -val if val < Decimal("0") else Decimal("0")
    return {
        "accountCode": account_code,
        "debit": f"{debit_val.quantize(Decimal('0.01')):.2f}",
        "credit": f"{credit_val.quantize(Decimal('0.01')):.2f}",
    }


def _is_exception_suggestion(sug: Dict[str, Any]) -> bool:
    payroll_mode = str(((sug.get("payrollSettlement") or {}).get("mode")) or "")
    return bool(
        sug.get("requiresReview")
        or sug.get("type") == "difference"
        or sug.get("counterpartyMismatch")
        or payroll_mode in ("salary_module_required", "opening_balance_missing")
        or sug.get("differenceMatch")
        or sug.get("receivableSettlement")
    )


def _norm_emp_name(name: Any) -> str:
    return re.sub(r"\s+", "", str(name or "")).lower()


async def _inspect_reconciliation_exceptions(
    ctx: ToolContext,
    month: str,
    statement_ids: Optional[List[str]] = None,
    snapshotHash: Optional[str] = None,
    limit: int = 10,
) -> Any:
    """一次性拼装疑难未平流水的跨表会诊档案（只读 · 确定性）。"""
    from datetime import date
    from sqlalchemy import select
    from db.models import Employee
    from db.session import session_scope
    from services.accounting_core_service import period_start_for
    from services.bank_service import (
        ai_suggest_matches,
        extract_statement_counterparty,
        preview_bank_manual_classify,
    )
    from services.closing_workflow_service import get_closing_snapshot, validate_snapshot_hash
    from services.invoice_prior_payment_service import list_company_advance_offset_pool
    from services.salary_service import diagnose_unmatched_salary_statements

    canonical_month = period_start_for(str(month)).strftime("%Y-%m")
    as_of_period = date(int(canonical_month[:4]), int(canonical_month[5:7]), 1)
    safe_limit = max(1, min(int(limit or 10), 15))
    requested_ids = list(
        dict.fromkeys(str(s or "").strip() for s in (statement_ids or []) if str(s or "").strip())
    )[:15]

    async with session_scope() as session:
        if snapshotHash:
            snapshot = await validate_snapshot_hash(
                session, ctx.company_id, canonical_month, snapshotHash, user_id=ctx.user_id
            )
        else:
            snapshot = await get_closing_snapshot(
                session, ctx.company_id, canonical_month, user_id=ctx.user_id
            )

    book_findings = [
        item
        for item in (snapshot.get("findings") or [])
        if item.get("checkCode") == "BOOK_TO_ACTUAL"
        and (set(item.get("allowedRepairs") or []) & {"match", "statement_voucher"})
    ]
    summary_finding = next(
        (item for item in book_findings if item.get("kind") == "unreconciled_summary"),
        book_findings[0] if book_findings else None,
    )
    finding_id = summary_finding.get("findingId") if summary_finding else None

    raw_suggestions = await ai_suggest_matches(
        ctx.company_id, limit=200, month=canonical_month, user_id=ctx.user_id
    )
    suggestions = [s for s in raw_suggestions if isinstance(s, dict) and s.get("statementId")]
    sug_by_id = {str(s["statementId"]): s for s in suggestions}
    total_unmatched = len(suggestions)
    all_exceptions = [s for s in suggestions if _is_exception_suggestion(s)]
    auto_ready_count = max(0, total_unmatched - len(all_exceptions))

    if requested_ids:
        selected = [sug_by_id[sid] for sid in requested_ids if sid in sug_by_id][:15]
        truncated = False
    else:
        selected = all_exceptions[:safe_limit]
        truncated = len(all_exceptions) > len(selected)

    # 批量只读诊断漏计提/异常薪酬流水（优先复用 ai_suggest_matches 已附带的 diagnosis）
    diag_map: Dict[str, Dict[str, Any]] = {}
    diag_inputs: List[Dict[str, Any]] = []
    for sug in selected:
        sid = str(sug["statementId"])
        ps = sug.get("payrollSettlement") or {}
        if ps.get("mode") == "salary_module_required":
            if isinstance(ps.get("diagnosis"), dict):
                diag_map[sid] = dict(ps["diagnosis"])
                continue
            stmt_meta = sug.get("statement") or {}
            stmt_date = str(stmt_meta.get("date") or "")
            stmt_month = stmt_date[:7] if len(stmt_date) >= 7 else canonical_month
            matched_emp = sug.get("matchedEmployee") or {}
            diag_inputs.append(
                {
                    "statementId": sid,
                    "targetMonth": str(ps.get("suggestedMonth") or stmt_month),
                    "statementMonth": stmt_month,
                    "employeeName": str(matched_emp.get("name") or ""),
                    "amount": stmt_meta.get("amount") or 0,
                }
            )
    if diag_inputs:
        try:
            diag_map.update(await diagnose_unmatched_salary_statements(ctx.company_id, diag_inputs))
        except Exception:
            logger.exception("diagnose_unmatched_salary_statements failed in inspect_reconciliation_exceptions")

    exceptions_out: List[Dict[str, Any]] = []
    async with session_scope() as session:
        emp_rows = (
            await session.execute(
                select(Employee.id, Employee.name, Employee.department).where(
                    Employee.company_id == ctx.company_id,
                    Employee.is_active == 1,
                )
            )
        ).all()
        emp_by_norm = {
            _norm_emp_name(name): {"employeeId": str(eid), "name": str(name), "department": str(dept or "")}
            for eid, name, dept in emp_rows
            if str(name or "").strip()
        }

        raw_pools = await list_company_advance_offset_pool(
            session, company_id=ctx.company_id, as_of_period=as_of_period
        )
        public_pools = [
            {
                "partnerId": str(pool.get("partnerId") or ""),
                "name": str(pool.get("partnerName") or ""),
                "accountCode": str(pool.get("accountCode") or ""),
                "availableCredit": str(pool.get("availableBalance") or "0.00"),
            }
            for pool in raw_pools[:10]
        ]

        for sug in selected:
            sid = str(sug["statementId"])
            stmt_meta = sug.get("statement") or {}
            stmt_date = str(stmt_meta.get("date") or "")[:10]
            stmt_desc = str(stmt_meta.get("description") or "")
            raw_amt = float(stmt_meta.get("amount") or 0)
            direction = "income" if raw_amt >= 0 else "expense"
            counterparty = extract_statement_counterparty(stmt_desc)
            entry_sug = sug.get("suggestedEntry") or {}
            receivable_s = sug.get("receivableSettlement") or {}
            payroll_s = sug.get("payrollSettlement") or {}

            preview_dir = str(entry_sug.get("direction") or direction)
            preview_cat = str(entry_sug.get("category") or "").strip()
            if not preview_cat:
                preview_cat = "收回客户欠款" if direction == "income" else "往来款"
            preview_code = str(entry_sug.get("accountCode") or "").strip()
            preview_pid = str(receivable_s.get("partnerId") or "").strip() or None

            preview: Dict[str, Any] = {}
            try:
                preview = await preview_bank_manual_classify(
                    session,
                    company_id=ctx.company_id,
                    statement_id=sid,
                    direction=preview_dir,
                    category=preview_cat,
                    account_code=preview_code,
                    partner_id=preview_pid,
                    period=canonical_month,
                )
            except Exception:
                logger.debug("preview_bank_manual_classify skipped for %s (%s)", sid, preview_cat, exc_info=True)

            # 候选凭证摘要（兼容 matchedEntries / matchedEntry）
            cand_raw: List[Dict[str, Any]] = []
            if isinstance(sug.get("matchedEntries"), list):
                cand_raw.extend(e for e in sug["matchedEntries"] if isinstance(e, dict))
            if isinstance(sug.get("matchedEntry"), dict):
                cand_raw.append(sug["matchedEntry"])
            seen_cids: set[str] = set()
            candidate_entries: List[Dict[str, Any]] = []
            for cand in cand_raw:
                cid = str(cand.get("id") or cand.get("entryId") or "").strip()
                if not cid or cid in seen_cids:
                    continue
                seen_cids.add(cid)
                cand_item: Dict[str, Any] = {
                    "entryId": cid,
                    "occurDate": str(cand.get("occurDate") or "")[:10],
                    "title": cand.get("title") or "",
                    "amount": cand.get("amount"),
                    "status": cand.get("status") or "draft",
                    "counterpartyMismatch": bool(sug.get("counterpartyMismatch")),
                }
                if cand.get("buyerName"):
                    cand_item["buyerName"] = cand["buyerName"]
                if cand.get("sellerName"):
                    cand_item["sellerName"] = cand["sellerName"]
                candidate_entries.append(cand_item)

            # 往来客商上下文
            partner_ctx: Optional[Dict[str, Any]] = None
            if preview.get("showPartnerPreview") or (direction == "income" and public_pools):
                acct_code = str(preview.get("accountCode") or receivable_s.get("accountCode") or "1122")
                normal_side = str(preview.get("normalSide") or "debit")
                resolved_p = preview.get("resolvedPartner")
                if not resolved_p and receivable_s.get("partnerId"):
                    resolved_p = {
                        "id": receivable_s.get("partnerId"),
                        "name": receivable_s.get("counterparty") or "",
                    }
                similar_partners = [
                    {
                        "partnerId": m.get("partnerId") or None,
                        "name": m.get("partnerName") or "",
                        "accountCode": acct_code,
                        "balanceSide": m.get("balanceSide") or "",
                        "balanceAbs": m.get("balanceAbs") or "0.00",
                    }
                    for m in (preview.get("fuzzyMatches") or [])
                ]
                partner_ctx = {
                    "resolvedPartner": resolved_p,
                    "postedBalance": (
                        _signed_to_debit_credit(preview.get("postedSigned"), normal_side, acct_code)
                        if preview.get("showPartnerPreview")
                        else None
                    ),
                    "draftBalance": (
                        _signed_to_debit_credit(preview.get("draftSigned"), normal_side, acct_code)
                        if preview.get("showPartnerPreview")
                        else None
                    ),
                    "similarPartners": similar_partners,
                    "publicPrepaymentPools": public_pools if direction == "income" else [],
                }
                if preview.get("futureNote"):
                    partner_ctx["futureNote"] = preview["futureNote"]
                if preview.get("warning"):
                    partner_ctx["warning"] = preview["warning"]

            # 薪酬诊断上下文
            payroll_ctx: Optional[Dict[str, Any]] = None
            payroll_mode = str(payroll_s.get("mode") or "")
            raw_matched_emp = sug.get("matchedEmployee") or {}
            emp_name_hint = str(
                raw_matched_emp.get("name") or payroll_s.get("employeeName") or ""
            ).strip()
            if payroll_mode or emp_name_hint:
                emp_info = emp_by_norm.get(_norm_emp_name(emp_name_hint)) if emp_name_hint else None
                if not emp_info and emp_name_hint:
                    emp_info = {
                        "employeeId": None,
                        "name": emp_name_hint,
                        "department": str(raw_matched_emp.get("department") or ""),
                    }
                if payroll_mode == "salary_sheet":
                    rec_id = payroll_s.get("recordId")
                    payroll_ctx = {
                        "matchedEmployee": emp_info,
                        "sheetExists": True,
                        "recordId": rec_id,
                        "salaryMonth": payroll_s.get("month") or canonical_month,
                        "statementIds": payroll_s.get("statementIds") or [sid],
                        "diagnosis": "salary_sheet_match",
                        "summary": str(sug.get("reason") or payroll_s.get("label") or ""),
                        "availableActions": ["payroll_settle_record"] if rec_id else [],
                    }
                elif payroll_mode == "salary_module_required":
                    diag = diag_map.get(sid) or {}
                    can_supp = bool(diag.get("canSupplementCurrentPeriod"))
                    sheet_exists = bool(diag.get("statementSheetStatus") or diag.get("targetSheetStatus"))
                    diag_code = (
                        "active_employee_missing_accrual"
                        if (emp_info and can_supp)
                        else ("missing_payroll_accrual" if not sheet_exists else "payroll_amount_mismatch")
                    )
                    payroll_ctx = {
                        "matchedEmployee": emp_info,
                        "sheetExists": sheet_exists,
                        "recordId": None,
                        "salaryMonth": diag.get("recommendedMonth") or diag.get("targetMonth") or canonical_month,
                        "diagnosis": diag_code,
                        "summary": str(diag.get("summary") or sug.get("reason") or ""),
                        "availableActions": ["payroll_supplement_and_pay"] if can_supp else [],
                    }
                elif payroll_mode == "opening_balance_missing":
                    payroll_ctx = {
                        "matchedEmployee": emp_info,
                        "sheetExists": False,
                        "recordId": None,
                        "salaryMonth": canonical_month,
                        "diagnosis": "opening_balance_missing",
                        "summary": str(sug.get("reason") or ""),
                        "availableActions": [],
                    }

            # 归集异常标签
            exception_types: List[str] = []
            amt_diff = sug.get("amountDifference")
            has_diff = sug.get("type") == "difference" or (
                amt_diff not in (None, 0, "0", "0.00", Decimal("0"))
            )
            if has_diff:
                exception_types.append("difference_match")
            if sug.get("counterpartyMismatch"):
                exception_types.append("counterparty_mismatch")
            if (
                (partner_ctx and (partner_ctx.get("similarPartners") or partner_ctx.get("futureNote") or partner_ctx.get("warning")))
                or receivable_s.get("fuzzyPartnerMatch")
            ):
                exception_types.append("partner_ambiguity")
            if partner_ctx and partner_ctx.get("publicPrepaymentPools"):
                exception_types.append("cross_partner_prepayment_pool")
            if payroll_mode == "salary_module_required":
                exception_types.append("missing_payroll_accrual")
            elif payroll_mode == "opening_balance_missing":
                exception_types.append("opening_payroll_missing")
            elif payroll_mode == "salary_sheet":
                exception_types.append("payroll_sheet_match")
            if sug.get("requiresReview") and not exception_types:
                exception_types.append("needs_review")

            # 合成反问老板的业务问题（白话、不抛会计术语）
            questions: List[str] = []
            abs_text = f"{abs(raw_amt):,.2f}"
            if has_diff and candidate_entries:
                cand0 = candidate_entries[0]
                diff_val = abs(float(amt_diff or 0))
                questions.append(
                    f"这笔 {abs_text} 元{'收款' if direction == 'income' else '付款'}是否对应 {cand0['occurDate']} 的「{cand0['title']}」（{cand0['amount']} 元，差额 {diff_val:,.2f} 元）？差额是部分结清还是手续费/扣款？"
                )
            if sug.get("counterpartyMismatch"):
                questions.append(
                    f"流水对方「{counterparty or '未知'}」与单据记录不一致，这笔是否确实由第三方代付/代收、实际归属同一业务往来？"
                )
            if partner_ctx and (partner_ctx.get("similarPartners") or partner_ctx.get("futureNote")):
                p_name = ((partner_ctx.get("resolvedPartner") or {}).get("name")) or counterparty or "当前客商"
                questions.append(f"客商名称存在相近历史记录或跨期合并，确认是否统一归入「{p_name}」名下？")
            if direction == "income" and public_pools and not receivable_s:
                top_pool = public_pools[0]
                questions.append(
                    f"账上存在预收/代收余额（如「{top_pool['name']}」{top_pool['availableCredit']} 元），本笔收款是否需要指定挂账客户或冲抵其预收？"
                )
            if payroll_ctx and payroll_mode == "salary_module_required":
                emp_label = ((payroll_ctx.get("matchedEmployee") or {}).get("name")) or counterparty or "该员工"
                questions.append(
                    f"这笔 {abs_text} 元付款对方是在职员工「{emp_label}」，但工资表未包含该笔——是本月漏算的提成/奖金需要当月补发，还是另有原因？"
                )
            if not questions:
                questions.append(
                    f"请确认 {stmt_date} 这笔 {abs_text} 元（{stmt_desc[:40]}）的具体业务内容与对应往来方。"
                )

            current_sug: Dict[str, Any] = {
                "type": sug.get("type"),
                "category": entry_sug.get("category") or "",
                "reason": sug.get("reason") or "",
                "requiresReview": bool(sug.get("requiresReview")),
            }
            if amt_diff not in (None, ""):
                current_sug["amountDifference"] = float(amt_diff)

            exc_record: Dict[str, Any] = {
                "statementId": sid,
                "date": stmt_date,
                "amount": round(abs(raw_amt), 2),
                "signedAmount": round(raw_amt, 2),
                "direction": direction,
                "description": stmt_desc,
                "counterparty": counterparty,
                "exceptionTypes": exception_types,
                "currentSuggestion": current_sug,
                "candidateEntries": candidate_entries,
                "questionsToClarify": questions[:2],
            }
            if partner_ctx is not None:
                exc_record["partnerContext"] = partner_ctx
            if payroll_ctx is not None:
                exc_record["payrollContext"] = payroll_ctx
            exceptions_out.append(exc_record)

        await validate_snapshot_hash(
            session, ctx.company_id, canonical_month, snapshot.get("snapshotHash"), user_id=ctx.user_id
        )

    return {
        "month": canonical_month,
        "snapshotHash": snapshot.get("snapshotHash"),
        "periodVersion": snapshot.get("periodVersion"),
        "findingId": finding_id,
        "summary": {
            "totalUnmatched": total_unmatched,
            "autoReadyCount": auto_ready_count,
            "exceptionCount": len(all_exceptions) if not requested_ids else len(exceptions_out),
            "truncated": truncated,
        },
        "exceptions": exceptions_out,
        "usage": (
            "逐项用白话向老板确认业务事实（不要抛会计科目术语）；拿到明确答复后，"
            "一次性调用 propose_closing_bundle 打包生成待确认卡片。"
        ),
    }


async def _preview_accruals(
    ctx: ToolContext,
    month: str,
    snapshotHash: Optional[str] = None,
) -> Any:
    """预览本月待计提事项：折旧（未计提的在用固定资产）、摊销（未计提的在用无形资产）与工资（工资表状态）。"""
    from services.database import get_conn

    period = str(month)
    from db.session import session_scope
    from services.closing_workflow_service import get_closing_snapshot, validate_snapshot_hash

    async with session_scope() as session:
        if snapshotHash:
            snapshot = await validate_snapshot_hash(
                session,
                ctx.company_id,
                period,
                snapshotHash,
                user_id=ctx.user_id,
            )
        else:
            snapshot = await get_closing_snapshot(
                session,
                ctx.company_id,
                period,
                user_id=ctx.user_id,
            )
    result: Dict[str, Any] = {
        "month": period,
        "schemaVersion": snapshot.get("schemaVersion"),
        "snapshotHash": snapshot.get("snapshotHash"),
        "periodVersion": snapshot.get("periodVersion"),
        "findings": [
            item
            for item in (snapshot.get("findings") or [])
            if item.get("checkCode")
            in {
                "FIXED_ASSET_DEPRECIATION",
                "INTANGIBLE_AMORTIZATION",
                "PAYROLL_ACCRUAL",
            }
        ],
    }

    # 折旧：在用固定资产中本期 planned 且未过账的（P1 WP-B 起读核心 ORM）
    pending_depreciation: List[Dict[str, Any]] = []
    dep_total = Decimal("0")
    try:
        from sqlalchemy import select

        from db.models import FixedAsset, FixedAssetDepreciationSchedule
        from db.session import session_scope

        async with session_scope() as session:
            rows = (
                await session.execute(
                    select(FixedAssetDepreciationSchedule, FixedAsset)
                    .join(FixedAsset, FixedAsset.id == FixedAssetDepreciationSchedule.asset_id)
                    .where(
                        FixedAssetDepreciationSchedule.company_id == ctx.company_id,
                        FixedAssetDepreciationSchedule.period_start == period,
                        FixedAssetDepreciationSchedule.status == "planned",
                        FixedAsset.deleted_at.is_(None),
                        FixedAsset.status.in_(("active", "idle")),
                    )
                    .order_by(FixedAssetDepreciationSchedule.sequence_no.asc())
                )
            ).all()
            for row, asset in rows:
                amount = Decimal(str(row.amount or 0))
                dep_total += amount
                pending_depreciation.append({"assetId": asset.id, "name": asset.name, "monthly": float(amount)})
    except Exception:
        logger.exception("fixed asset depreciation preview failed")
    result["depreciation"] = {
        "pendingCount": len(pending_depreciation),
        "pendingTotal": float(dep_total),
        "assets": pending_depreciation[:10],
    }

    # 摊销：在用无形资产中本期 planned 且未过账的
    pending_amortization: List[Dict[str, Any]] = []
    amort_total = Decimal("0")
    try:
        from sqlalchemy import select

        from db.models import IntangibleAsset, IntangibleAmortizationSchedule
        from db.session import session_scope

        async with session_scope() as session:
            amort_rows = (
                await session.execute(
                    select(IntangibleAmortizationSchedule, IntangibleAsset)
                    .join(IntangibleAsset, IntangibleAsset.id == IntangibleAmortizationSchedule.asset_id)
                    .where(
                        IntangibleAmortizationSchedule.company_id == ctx.company_id,
                        IntangibleAmortizationSchedule.period_start == period,
                        IntangibleAmortizationSchedule.status == "planned",
                        IntangibleAsset.deleted_at.is_(None),
                        IntangibleAsset.status.in_(("active", "idle")),
                    )
                    .order_by(IntangibleAmortizationSchedule.sequence_no.asc())
                )
            ).all()
            for row, asset in amort_rows:
                amount = Decimal(str(row.amount or 0))
                amort_total += amount
                pending_amortization.append({"assetId": asset.id, "name": asset.name, "monthly": float(amount)})
    except Exception:
        logger.exception("intangible asset amortization preview failed")
    result["amortization"] = {
        "pendingCount": len(pending_amortization),
        "pendingTotal": float(amort_total),
        "assets": pending_amortization[:10],
    }

    # 工资：工资表状态
    try:
        conn = await get_conn()
        try:
            cursor = await conn.execute(
                "SELECT status FROM salary_sheets WHERE company_id = ? AND month = ?",
                (ctx.company_id, period),
            )
            sheet = await cursor.fetchone()
        finally:
            await conn.close()
        # 与个税扣缴/小型微利同口径：只算在职员工（is_active = 1）
        from services.headcount_service import count_active_employees

        emp_count = await count_active_employees(ctx.company_id)
        result["salary"] = {
            "sheetExists": bool(sheet),
            "status": str(sheet["status"]) if sheet else None,
            "employeeCount": emp_count,
            "message": (
                f"工资表状态 {sheet['status']}" if sheet
                else ("有员工但本月工资表未创建，请先在薪酬管理页创建工资表" if emp_count else "未配置员工，无需工资计提")
            ),
        }
    except Exception:
        logger.exception("salary preview failed")
        result["salary"] = {"sheetExists": False, "status": None, "employeeCount": 0, "message": "工资模块未初始化"}
    async with session_scope() as session:
        await validate_snapshot_hash(
            session,
            ctx.company_id,
            period,
            snapshot.get("snapshotHash"),
            user_id=ctx.user_id,
        )
    return result


async def _propose_match(
    ctx: ToolContext,
    statement_id: str,
    entry_ids: List[str],
    month: str,
    snapshotHash: str,
    findingId: str,
    note: Optional[str] = None,
) -> Any:
    """创建银行流水↔账目对账建议（待用户确认后落账）。"""
    from agent.actions import create_action
    from services.database import get_conn

    statement_id = str(statement_id or "").strip()
    clean_ids = [str(e or "").strip() for e in (entry_ids or []) if str(e or "").strip()]
    if not statement_id or not clean_ids:
        return {"error": "需要 statement_id 与至少一笔 entry_id"}

    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT transaction_date, description, amount FROM bank_statements WHERE id = ? AND company_id = ?",
            (statement_id, ctx.company_id),
        )
        stmt = await cursor.fetchone()
        if not stmt:
            return {"error": f"流水 {statement_id} 不存在"}
        placeholders = ",".join("?" for _ in clean_ids)
        cursor = await conn.execute(
            f"SELECT id, payload FROM entries WHERE company_id = ? AND id IN ({placeholders})",
            (ctx.company_id, *clean_ids),
        )
        entry_rows = await cursor.fetchall()
    finally:
        await conn.close()

    entries_display = []
    for row in entry_rows:
        try:
            payload = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(payload, dict):
            entries_display.append({
                "id": str(row["id"]),
                "title": payload.get("title"),
                "amount": payload.get("amount"),
                "direction": payload.get("direction"),
            })
    if not entries_display:
        return {"error": "账目记录不存在"}

    payload = {
        "statementId": statement_id,
        "entryIds": clean_ids,
        "statement": {
            "date": str(stmt["transaction_date"]),
            "description": stmt["description"],
            "amount": float(stmt["amount"] or 0),
        },
        "entries": entries_display,
    }
    from db.session import session_scope
    from services.closing_workflow_service import (
        closing_action_binding,
        validate_closing_action_binding,
    )

    binding_request = {
        "month": str(month),
        "findingId": str(findingId),
        "baseSnapshotHash": str(snapshotHash),
        "periodVersion": None,
        "surface": ctx.source,
    }
    async with session_scope() as session:
        snapshot, finding = await validate_closing_action_binding(
            session,
            ctx.company_id,
            "propose_match",
            payload,
            binding_request,
            user_id=ctx.user_id,
        )
    closing_binding = closing_action_binding(snapshot, finding, surface=ctx.source)

    action = await create_action(
        company_id=ctx.company_id,
        user_id=ctx.user_id,
        action_type="propose_match",
        title="银行流水对账建议",
        payload=payload,
        evidence={
            "note": note or "",
            "created_via": "agent_closing_repair",
            "closingBinding": closing_binding,
            "actionVersion": 1,
        },
        conversation_id=ctx.conversation_id,
    )
    return {
        "actionId": action["id"],
        "status": action["status"],
        "snapshotHash": snapshotHash,
        "findingId": findingId,
        "confirmUrl": build_pending_actions_url(ctx.company_id, action["id"]),
        "message": "对账草稿已创建，等待用户确认；当前尚未执行匹配",
    }


async def _propose_accrual(
    ctx: ToolContext,
    kind: str,
    month: str,
    snapshotHash: str,
    findingId: str,
    note: Optional[str] = None,
) -> Any:
    """创建计提确认草稿（折旧/摊销/工资），用户确认后执行现有计提服务。"""
    from agent.actions import create_action

    kind = str(kind or "").strip().lower()
    month = str(month or "").strip()
    if kind not in ("depreciation", "amortization", "salary"):
        return {"error": "kind 必须是 depreciation、amortization 或 salary"}
    if not month:
        return {"error": "需要月份（YYYY-MM）"}

    preview = await _preview_accruals(ctx, month, snapshotHash=snapshotHash)
    kind_preview = preview.get(kind) or {}

    title_map = {
        "depreciation": "折旧计提",
        "amortization": "无形资产摊销",
        "salary": "工资计提",
    }
    title = f"{title_map.get(kind, '计提')}（{month}）"

    payload = {
        "kind": kind,
        "month": month,
        "preview": kind_preview,
    }
    from db.session import session_scope
    from services.closing_workflow_service import (
        closing_action_binding,
        validate_closing_action_binding,
    )

    binding_request = {
        "month": month,
        "findingId": str(findingId),
        "baseSnapshotHash": str(snapshotHash),
        "periodVersion": None,
        "surface": ctx.source,
    }
    async with session_scope() as session:
        snapshot, finding = await validate_closing_action_binding(
            session,
            ctx.company_id,
            "propose_accrual",
            payload,
            binding_request,
            user_id=ctx.user_id,
        )
    closing_binding = closing_action_binding(snapshot, finding, surface=ctx.source)

    action = await create_action(
        company_id=ctx.company_id,
        user_id=ctx.user_id,
        action_type="propose_accrual",
        title=title,
        payload=payload,
        evidence={
            "note": note or "",
            "created_via": "agent_closing_repair",
            "closingBinding": closing_binding,
            "actionVersion": 1,
        },
        conversation_id=ctx.conversation_id,
    )
    return {
        "actionId": action["id"],
        "status": action["status"],
        "snapshotHash": snapshotHash,
        "findingId": findingId,
        "preview": kind_preview,
        "confirmUrl": build_pending_actions_url(ctx.company_id, action["id"]),
        "message": "计提草稿已创建，等待用户确认；当前尚未执行计提",
    }


async def _preview_asset_actions(
    ctx: ToolContext,
    month: str,
    snapshotHash: Optional[str] = None,
) -> Any:
    """预览资产处理：缺卡交易、待提折旧/摊销、阻塞项。"""
    from services.asset_closure_service import preview_asset_closure
    from db.session import session_scope
    from services.closing_workflow_service import get_closing_snapshot, validate_snapshot_hash

    async with session_scope() as session:
        if snapshotHash:
            snapshot = await validate_snapshot_hash(
                session,
                ctx.company_id,
                str(month),
                snapshotHash,
                user_id=ctx.user_id,
            )
        else:
            snapshot = await get_closing_snapshot(
                session,
                ctx.company_id,
                str(month),
                user_id=ctx.user_id,
            )
    preview = await preview_asset_closure(ctx.company_id, ctx.user_id, str(month))
    async with session_scope() as session:
        await validate_snapshot_hash(
            session,
            ctx.company_id,
            str(month),
            snapshot.get("snapshotHash"),
            user_id=ctx.user_id,
        )
    return {
        **preview,
        "schemaVersion": snapshot.get("schemaVersion"),
        "snapshotHash": snapshot.get("snapshotHash"),
        "periodVersion": snapshot.get("periodVersion"),
        "findings": [
            item
            for item in (snapshot.get("findings") or [])
            if item.get("checkCode")
            in {
                "ASSET_CLOSURE",
                "FIXED_ASSET_DEPRECIATION",
                "INTANGIBLE_AMORTIZATION",
                "FIXED_ASSET_RECONCILIATION",
                "IMPAIRMENT_TEST_DUE",
            }
        ],
    }


async def _propose_asset_closure(
    ctx: ToolContext,
    month: str,
    snapshotHash: str,
    findingId: str,
    note: Optional[str] = None,
) -> Any:
    """把建卡和折旧/摊销补提合成一张待确认动作。"""
    from services.asset_closure_service import (
        build_asset_closure_payload,
        preview_asset_closure,
    )

    await _preview_asset_actions(ctx, str(month), snapshotHash=snapshotHash)
    preview = await preview_asset_closure(ctx.company_id, ctx.user_id, str(month))
    payload = build_asset_closure_payload(preview)
    has_processable = bool(
        payload["fixedCards"]
        or payload["intangibleCards"]
        or payload["runFixedDepreciation"]
        or payload["runIntangibleAmortization"]
    )
    if not has_processable:
        return {
            "actionId": None,
            "status": "nothing_to_do",
            "preview": preview,
            "message": "当前没有可处理的资产建卡或待补提折旧/摊销事项。",
        }

    from db.session import session_scope
    from services.closing_workflow_service import (
        closing_action_binding,
        validate_closing_action_binding,
    )

    binding_request = {
        "month": str(month),
        "findingId": str(findingId),
        "baseSnapshotHash": str(snapshotHash),
        "periodVersion": None,
        "surface": ctx.source,
    }
    async with session_scope() as session:
        snapshot, finding = await validate_closing_action_binding(
            session,
            ctx.company_id,
            "propose_accrual",
            payload,
            binding_request,
            user_id=ctx.user_id,
        )
    closing_binding = closing_action_binding(snapshot, finding, surface=ctx.source)

    action = await agent_actions.create_action(
        company_id=ctx.company_id,
        user_id=ctx.user_id,
        action_type="propose_accrual",
        title=f"资产处理确认（{month}）",
        payload=payload,
        evidence={
            "note": note or "",
            "created_via": "agent_closing_repair",
            "closingBinding": closing_binding,
            "actionVersion": 1,
        },
        conversation_id=ctx.conversation_id,
    )
    return {
        "actionId": action["id"],
        "status": action["status"],
        "snapshotHash": snapshotHash,
        "findingId": findingId,
        "preview": preview,
        "confirmUrl": build_pending_actions_url(ctx.company_id, action["id"]),
        "message": "资产处理草稿已创建，等待老板确认；当前尚未建卡或计提。",
    }


async def _generate_close_report(ctx: ToolContext, month: str) -> Any:
    """生成结账检查报告（markdown）：五项检查 + 差异 + 计提状态 + 下一步建议。"""
    month = str(month)
    checks = await _run_close_checks(ctx, month)
    try:
        unmatched = await _list_unmatched(
            ctx,
            month,
            snapshotHash=checks.get("snapshotHash"),
        )
    except Exception:
        logger.exception("list_unmatched for report failed")
        unmatched = {"status": "unavailable", "message": "票流账差异查询失败，未完成核验，请重试"}
    try:
        accruals = await _preview_accruals(
            ctx,
            month,
            snapshotHash=checks.get("snapshotHash"),
        )
    except Exception:
        logger.exception("preview_accruals for report failed")
        accruals = {"status": "unavailable", "message": "计提状态查询失败，未完成核验，请重试"}
    report_can_close = (
        bool(checks.get("canClose"))
        and unmatched.get("status") != "unavailable"
        and accruals.get("status") != "unavailable"
    )

    lines: List[str] = [f"# 结账检查报告（{month}）", ""]
    lines.append(f"期间状态：{checks.get('periodStatus')}；可结账：{'是' if report_can_close else '否'}（核心检查 {checks.get('blockingCount')} 项阻塞）")
    lines.append("")
    lines.append("| 检查项 | 状态 | 说明 |")
    lines.append("|---|---|---|")
    for check in checks.get("checks", []):
        status = "✅ 通过" if check.get("status") == "passed" else "⛔ 阻塞" if check.get("status") == "blocking" else "⏳ 待核验"
        detail_parts = []
        for key, label in (
            ("draftCount", "待过账"),
            ("pendingReviewCount", "待复核"),
            ("orphanVoucherCount", "孤立凭证"),
            ("unreconciledBankCount", "未对账流水"),
            ("missingRuleVersionCount", "缺规则版本"),
            ("blockedByPendingCount", "尚未过账"),
            ("issueCount", "银行核对问题"),
        ):
            if check.get(key):
                detail_parts.append(f"{label} {check[key]}")
        if check.get("code") == "LEDGER_TO_LEDGER":
            detail_parts.append(f"借 {check.get('debit')} / 贷 {check.get('credit')}")
        lines.append(f"| {check.get('name')} | {status} | {'；'.join(detail_parts) or '—'} |")
    if unmatched.get("status") == "unavailable":
        lines.extend(["", "## 票流账差异：未完成核验", "", unmatched["message"], "不能将查询失败理解为没有差异。"])

    diff = unmatched.get("differenceSummary") or {}
    if isinstance(diff, dict) and (diff.get("bank_only") or diff.get("book_only")):
        lines.extend(["", "## 票流账差异", ""])
        lines.append("详细清单见下方 differenceSummary 数据（bank_only=银行有账上没有；book_only=账上有银行没有）。")
    if unmatched.get("aiSuggestions"):
        lines.append(f"AI 对账建议 {len(unmatched['aiSuggestions'])} 条，可用 propose_match 发起确认。")
    if unmatched.get("unmatchedStatements"):
        lines.append(f"未匹配银行流水 {len(unmatched['unmatchedStatements'])} 笔。")

    findings = checks.get("findings") or []
    if findings:
        lines.extend(["", "## 可处理问题", "", "| findingId | 问题 | 笔数 | 金额 | 可发起动作 |", "|---|---|---:|---:|---|"])
        for finding in findings[:30]:
            repairs = "、".join(finding.get("allowedRepairs") or []) or "需人工处理"
            lines.append(
                f"| {finding.get('findingId')} | {finding.get('title')} | "
                f"{finding.get('count', 0)} | {finding.get('amount') or '—'} | {repairs} |"
            )

    dep = accruals.get("depreciation") or {}
    amo = accruals.get("amortization") or {}
    sal = accruals.get("salary") or {}
    lines.extend(["", "## 计提状态", ""])
    lines.append(f"- 折旧：待计提 {dep.get('pendingCount', 0)} 项，合计 {dep.get('pendingTotal', 0)} 元")
    lines.append(f"- 摊销：待计提 {amo.get('pendingCount', 0)} 项，合计 {amo.get('pendingTotal', 0)} 元")
    lines.append(f"- 工资：{sal.get('message', '未知')}")

    lines.extend(["", "## 下一步", ""])
    if not report_can_close:
        lines.append("1. 处理上方阻塞项（对账/待处理凭证），完成后重新运行检查")
    lines.append("1. 需要计提的先发起计提确认")
    from services.closing_workflow_service import manual_close_guidance

    # Report-level readiness can be stricter than the core snapshot (for
    # example when a supplementary query failed), so align the link text with
    # the report's final conclusion while keeping the same authoritative URL.
    manual_close = manual_close_guidance(month, report_can_close)
    lines.append(
        f"1. 全部通过后由用户打开[月度结账向导]({manual_close['url']})点击锁账"
        "（AI 和 MCP 不会代为锁账）"
    )
    lines.extend(["", "## 网页锁账入口", "", f"[{manual_close['label']}]({manual_close['url']})", "", manual_close["message"]])

    from services.audit_service import log_action
    from db.session import session_scope
    from services.closing_workflow_service import validate_snapshot_hash

    await log_action(ctx.company_id, ctx.user_id, "agent_close_report", "period", month, {"canClose": checks.get("canClose")})
    async with session_scope() as session:
        await validate_snapshot_hash(
            session,
            ctx.company_id,
            month,
            checks.get("snapshotHash"),
            user_id=ctx.user_id,
        )
    return {
        "month": month,
        "schemaVersion": checks.get("schemaVersion"),
        "snapshotHash": checks.get("snapshotHash"),
        "periodVersion": checks.get("periodVersion"),
        "canClose": report_can_close,
        "differenceStatus": unmatched.get("status", "available"),
        "report": "\n".join(lines),
        "manualClose": manual_close,
        "checks": checks,
        "accruals": accruals,
    }


# ---------------------------------------------------------------------------
# 写工具：批量起草（一张清单确认）
# ---------------------------------------------------------------------------

_PAYER_SCHEMA = {
    "type": "string",
    "description": (
        "付款方/资金渠道：company_account=公司对公账户（默认）；"
        "boss_personal=老板/经营者个人垫付（贷「其他应付款-股东」）；"
        "employee_personal:<姓名>=员工个人垫付（贷「其他应付款-员工往来(姓名)」）；"
        "shareholder_personal:<姓名>=其他股东个人垫付/代收（贷 2241 或借 122102，按姓名挂辅助核算）；"
        "receivable=待到账/挂应收账款（收入类款项尚未到账、跨期到账或待银行流水核销时使用，借「应收账款」）。"
        "员工垫付但用户没说是谁时只传 employee_personal，让用户在确认卡里选人。"
        "用户说“我垫的/我自己付的/老板付的”用 boss_personal；"
        "绝不要编造员工姓名，不确定就只传 employee_personal。"
    ),
}

_VOUCHER_PROPOSAL_SCHEMA = {
    "type": "object",
    "properties": {
        "direction": {"type": "string", "enum": ["income", "expense", "owner_transfer"]},
        "amount": {"type": "number", "description": "金额（元），正数", "exclusiveMinimum": 0},
        "title": {"type": "string", "description": "事项摘要"},
        "category": {
            "type": "string",
            "description": "费用/收入一级分类（如：交通费、餐饮费、办公费、通讯费、差旅费、咨询服务收入、技术服务收入）。不确定时可先调用 get_company_profile 读取公司分类习惯",
        },
        "occur_date": {"type": "string", "description": "业务发生日期 YYYY-MM-DD，可选", "pattern": DATE_PATTERN},
        "payer": _PAYER_SCHEMA,
        "merchant": {"type": "string", "description": "对方商户/单位，可选"},
        "partner_id": {"type": "string", "description": "往来单位档案 ID（可先通过 list_auxiliary_items 获取），可选"},
        "department_id": {"type": "string", "description": "部门档案 ID，可选"},
        "project_id": {"type": "string", "description": "项目档案 ID，可选"},
        "employee_id": {"type": "string", "description": "职员档案 ID，可选"},
        "note": {"type": "string", "description": "给用户的备注，可选"},
        "source_image_index": {
            "type": "integer",
            "minimum": 0,
            "description": "本次用户消息中作为记账依据的图片序号（从 0 开始）；仅从图片记账时传",
        },
        "statementId": {
            "type": "string",
            "description": "仅供服务端拒绝误用；银行流水必须调用 propose_statement_vouchers，不要使用本工具",
        },
    },
    "required": ["direction", "amount", "title", "category"],
}

_STATEMENT_VOUCHER_PROPOSAL_SCHEMA = {
    "type": "object",
    "properties": {
        "statementId": {
            "type": "string",
            "description": "list_unmatched 返回的银行流水 statementId；必须原样传入，禁止改写",
        },
        "category": {
            "type": "string",
            "description": (
                "流水对应的有效分类，如办公费、营业外收入、股东投入、往来款。"
                "分类方向必须与流水收支方向一致"
            ),
        },
        "note": {"type": "string", "description": "给用户的分类依据说明，可选"},
    },
    "required": ["statementId", "category"],
}


def _assert_real_date(raw: Optional[str], prefix: str = "") -> None:
    """DATE_PATTERN 只能保证形状（2026-02-30 也匹配），真实历法日期在此校验。"""
    value = str(raw or "").strip()
    if not value:
        return
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        raise ValueError(f"{prefix}occur_date 必须是真实存在的日期（YYYY-MM-DD），收到 {value!r}")


async def _propose_vouchers(ctx: ToolContext, proposals: List[dict], note: Optional[str] = None) -> Any:
    """批量创建记账凭证草稿（一张清单，用户一次性确认/排除行/改分类）。"""
    from services.account_mapper import normalize_payer

    items = []
    for i, p in enumerate(proposals):
        if not isinstance(p, dict):
            raise ValueError(f"proposals[{i}] 应为对象")
        cleaned = _enforce_schema(p, _VOUCHER_PROPOSAL_SCHEMA, f"proposals[{i}]")
        if cleaned.get("statementId"):
            raise ValueError(
                f"proposals[{i}] 来自银行流水，必须调用 propose_statement_vouchers，不能使用 propose_vouchers"
            )
        _assert_real_date(cleaned.get("occur_date"), f"proposals[{i}].")
        item = {
            "direction": cleaned.get("direction"),
            "amount": cleaned.get("amount"),
            "title": cleaned.get("title"),
            "category": cleaned.get("category"),
            "payer": normalize_payer(cleaned.get("payer")),
        }
        for optional_key, payload_key in (
            ("occur_date", "occurDate"),
            ("merchant", "merchant"),
            ("partner_id", "partner_id"),
            ("department_id", "department_id"),
            ("project_id", "project_id"),
            ("employee_id", "employee_id"),
        ):
            if cleaned.get(optional_key):
                item[payload_key] = cleaned[optional_key]
        if cleaned.get("note"):
            item["note"] = cleaned["note"]
        if cleaned.get("source_image_index") is not None:
            item["sourceImageIndex"] = int(cleaned["source_image_index"])
        items.append(item)
    if not items:
        return {"error": "proposals 为空"}

    from agent.actions import create_action

    action = await create_action(
        company_id=ctx.company_id,
        user_id=ctx.user_id,
        action_type="propose_vouchers",
        title=f"批量记账（{len(items)} 笔）",
        payload={"items": items},
        evidence={
            "note": note or "",
            "created_via": "agent_chat_batch",
            "sourceImages": list(ctx.source_images),
        },
    )
    income_total = sum(
        (Decimal(str(item.get("amount") or 0)) for item in items if item.get("direction") == "income"),
        Decimal("0"),
    )
    expense_total = sum(
        (Decimal(str(item.get("amount") or 0)) for item in items if item.get("direction") == "expense"),
        Decimal("0"),
    )
    return {
        "actionId": action["id"],
        "status": action["status"],
        "count": len(items),
        "totals": {
            "income": float(income_total),
            "expense": float(expense_total),
        },
        "items": [
            {
                "index": index,
                "title": item.get("title"),
                "direction": item.get("direction"),
                "amount": item.get("amount"),
                "occurDate": item.get("occurDate"),
            }
            for index, item in enumerate(items)
        ],
        "confirmUrl": build_pending_actions_url(ctx.company_id, action["id"]),
        "message": "待确认清单已创建，尚未生成凭证，也未入账；用户确认后才执行",
    }


def _extract_statement_title(statement: Dict[str, Any], normalize_fn: Callable[[str], str]) -> str:
    """从银行流水摘要提取展示标题（供流水批量记账与结账修复包共用）。"""
    normalized = normalize_fn(str(statement.get("description") or ""))
    title_parts = [part.strip() for part in normalized.split("|") if part.strip()]
    remarks = [
        re.sub(r"^(?:附言|备注|用途)\s*[:：]\s*", "", part)
        for part in title_parts
        if re.match(r"^(?:附言|备注|用途)\s*[:：]", part)
    ]
    title = (remarks[-1] if remarks else (title_parts[0] if title_parts else normalized)).strip()
    title = re.sub(r"\s*\(对方\s*[:：].*\)\s*$", "", title).strip()
    if not title or title == "-":
        title = f"银行流水 {str(statement.get('transaction_date') or '')[:10]}"
    return title[:120]


async def _propose_statement_vouchers(
    ctx: ToolContext,
    proposals: List[dict],
    month: Optional[str] = None,
    snapshotHash: Optional[str] = None,
    findingId: Optional[str] = None,
    note: Optional[str] = None,
) -> Any:
    """按银行流水 ID 创建待确认凭证清单。

    金额、方向、日期、摘要和对方均由数据库原始流水决定。模型只负责分类，
    因此无法通过自由改写 amount/title/occur_date 制造不存在的流水凭证。
    """
    from services.bank_service import (
        extract_statement_counterparty,
        get_statements,
        normalize_statement_description,
    )
    from services.category_service import list_categories

    if not proposals:
        return {"error": "proposals 为空"}

    statement_rows = await get_statements(ctx.company_id)
    statements = {str(row.get("id") or ""): row for row in statement_rows}
    categories = {str(row.get("name") or ""): row for row in await list_categories(ctx.company_id)}

    items: List[Dict[str, Any]] = []
    statement_ids: List[str] = []
    signed_net = Decimal("0")
    inflow_total = Decimal("0")
    outflow_total = Decimal("0")
    absolute_total = Decimal("0")

    for index, raw in enumerate(proposals):
        cleaned = _enforce_schema(
            raw,
            _STATEMENT_VOUCHER_PROPOSAL_SCHEMA,
            f"proposals[{index}]",
        )
        statement_id = str(cleaned.get("statementId") or "").strip()
        if not statement_id:
            raise ValueError(f"proposals[{index}] 缺少 statementId")
        if statement_id in statement_ids:
            raise ValueError(f"银行流水 {statement_id} 在同一清单中重复出现")
        statement = statements.get(statement_id)
        if statement is None:
            raise ValueError(f"银行流水 {statement_id} 不存在或不属于当前账套")
        if statement.get("matched_entry_ids") or statement.get("matched_entry_id"):
            raise ValueError(f"银行流水 {statement_id} 已完成对账，不能再次生成凭证")

        category = str(cleaned.get("category") or "").strip()
        category_row = categories.get(category)
        if category_row is None:
            raise ValueError(
                f"分类 {category!r} 不在当前账套的有效分类中；"
                "请使用系统分类（如股东投入、办公费、营业外收入、往来款）"
            )
        direction = str(category_row.get("direction") or "").strip()
        if direction not in ("income", "expense", "owner_transfer"):
            raise ValueError(f"分类 {category!r} 缺少有效方向")

        signed_amount = Decimal(str(statement.get("amount") or 0))
        if signed_amount == 0:
            raise ValueError(f"银行流水 {statement_id} 金额为 0，不能生成凭证")
        if direction == "income" and signed_amount <= 0:
            raise ValueError(f"流水 {statement_id} 是支出，不能使用收入分类 {category!r}")
        if direction == "expense" and signed_amount >= 0:
            raise ValueError(f"流水 {statement_id} 是收入，不能使用支出分类 {category!r}")

        title = _extract_statement_title(statement, normalize_statement_description)
        merchant = extract_statement_counterparty(str(statement.get("description") or ""))
        occur_date = str(statement.get("transaction_date") or "")[:10]

        amount = signed_amount if direction == "owner_transfer" else abs(signed_amount)
        item: Dict[str, Any] = {
            "direction": direction,
            "amount": float(amount),
            "title": title,
            "category": category,
            "payer": "company_account",
            "occurDate": occur_date,
            "paymentDate": occur_date,
            "statementId": statement_id,
            "sourceType": "bank_statement",
            "dedupFingerprint": statement_id,
            "linkedStatementId": statement_id,
        }
        if merchant:
            item["merchant"] = merchant
        raw_desc = str(statement.get("description") or "").strip()
        if raw_desc:
            item["statementDescription"] = raw_desc[:240]
        if cleaned.get("note"):
            item["note"] = cleaned["note"]
        items.append(item)
        statement_ids.append(statement_id)

        signed_net += signed_amount
        if signed_amount > 0:
            inflow_total += signed_amount
        else:
            outflow_total += abs(signed_amount)
        absolute_total += abs(signed_amount)

    binding_inputs = [month, snapshotHash, findingId]
    if any(binding_inputs) and not all(binding_inputs):
        raise ValueError("结账修复必须同时提供 month、snapshotHash 和 findingId")

    closing_binding = None
    evidence: Dict[str, Any] = {
        "note": note or "",
        "created_via": "agent_chat_bank_statement_batch",
        "sourceType": "bank_statement",
        "statementIds": statement_ids,
        "totals": {
            "signedNet": float(signed_net),
            "inflow": float(inflow_total),
            "outflow": float(outflow_total),
            "absolute": float(absolute_total),
        },
    }
    if all(binding_inputs):
        from db.session import session_scope
        from services.closing_workflow_service import (
            closing_action_binding,
            validate_closing_action_binding,
        )

        payload = {"items": items}
        binding_request = {
            "month": str(month),
            "findingId": str(findingId),
            "baseSnapshotHash": str(snapshotHash),
            "periodVersion": None,
            "surface": ctx.source,
        }
        async with session_scope() as session:
            snapshot, finding = await validate_closing_action_binding(
                session,
                ctx.company_id,
                "propose_vouchers",
                payload,
                binding_request,
                user_id=ctx.user_id,
            )
        closing_binding = closing_action_binding(snapshot, finding, surface=ctx.source)
        evidence.update({
            "created_via": "agent_closing_repair",
            "closingBinding": closing_binding,
            "actionVersion": 1,
        })

    action = await agent_actions.create_action(
        company_id=ctx.company_id,
        user_id=ctx.user_id,
        action_type="propose_vouchers",
        title=f"银行流水待确认记账（{len(items)} 笔）",
        payload={"items": items},
        evidence=evidence,
        conversation_id=ctx.conversation_id,
    )
    return {
        "actionId": action["id"],
        "status": action["status"],
        "source": "bank_statement",
        "snapshotHash": snapshotHash if closing_binding else None,
        "findingId": findingId if closing_binding else None,
        "count": len(items),
        "totals": {
            "signedNet": float(signed_net),
            "inflow": float(inflow_total),
            "outflow": float(outflow_total),
            "absolute": float(absolute_total),
        },
        "items": [
            {
                "index": index,
                "statementId": item["statementId"],
                "title": item["title"],
                "direction": item["direction"],
                "amount": item["amount"],
                "occurDate": item["occurDate"],
                "category": item["category"],
            }
            for index, item in enumerate(items)
        ],
        "confirmUrl": build_pending_actions_url(ctx.company_id, action["id"]),
        "message": "待确认清单已创建，尚未生成凭证，也未入账",
        "onApproval": "仅在用户确认后生成凭证，并同步匹配清单内对应的银行流水；放弃则不生成凭证，流水保持未匹配",
    }


_BUNDLE_OPS = (
    "match_statement",
    "classify_statement_with_partner",
    "payroll_supplement_and_pay",
    "payroll_settle_record",
)


async def _propose_closing_bundle(
    ctx: ToolContext,
    month: str,
    snapshotHash: str,
    findingId: str,
    operations: List[dict],
    note: Optional[str] = None,
) -> Any:
    """将老板确认后的多笔不同类型修复动作打包成一张分节待确认卡片。"""
    from sqlalchemy import select
    from core.money import ZERO, money, money_text
    from db.models import Employee, JournalEntry
    from db.session import session_scope
    from services.account_mapper import _CATEGORY_DIRECTION_OVERRIDES
    from services.accounting_core_service import (
        _resolve_explicit_offset_partner,
        period_start_for,
    )
    from services.bank_service import (
        _direction_matches_statement,
        extract_statement_counterparty,
        get_statements,
        normalize_statement_description,
        preview_bank_manual_classify,
    )
    from services.category_service import list_categories
    from services.closing_workflow_service import (
        closing_action_binding,
        validate_closing_action_binding,
        validate_snapshot_hash,
    )
    from services.database import get_conn
    import services.salary_service as salary_service

    canonical_month = period_start_for(str(month)).strftime("%Y-%m")
    if not isinstance(operations, list) or not operations:
        raise ValueError("operations 不能为空")
    if len(operations) > 50:
        raise ValueError("单次修复包最多包含 50 项操作")

    statement_rows = await get_statements(ctx.company_id)
    statements = {str(row.get("id") or ""): row for row in statement_rows}
    categories = {str(row.get("name") or ""): row for row in await list_categories(ctx.company_id)}

    def _require_unmatched_statement(sid: str) -> Dict[str, Any]:
        clean_sid = str(sid or "").strip()
        if not clean_sid:
            raise ValueError("缺少 statementId")
        stmt = statements.get(clean_sid)
        if stmt is None:
            raise ValueError(f"银行流水 {clean_sid} 不存在或不属于当前账套")
        if stmt.get("matched_entry_ids") or stmt.get("matched_entry_id"):
            raise ValueError(f"银行流水 {clean_sid} 已完成对账，不能重复纳入修复包")
        if money(stmt.get("amount") or ZERO) == ZERO:
            raise ValueError(f"银行流水 {clean_sid} 金额为 0，不能生成修复动作")
        return stmt

    seen_statement_ids: set[str] = set()

    def _claim_statement_id(sid: str) -> None:
        if sid in seen_statement_ids:
            raise ValueError(f"银行流水 {sid} 在同一修复包中重复出现")
        seen_statement_ids.add(sid)

    # 先拉取未发放工资表建议（供 payroll_supplement_and_pay 预检防重复计提）
    has_supplement = any(
        isinstance(op, dict) and op.get("op") == "payroll_supplement_and_pay" for op in operations
    )
    unpaid_salary_stmt_ids: set[str] = set()
    if has_supplement:
        sugs = (await salary_service.list_salary_payment_suggestions(ctx.company_id)).get("suggestions") or []
        for s_item in sugs:
            for x in s_item.get("statementIds") or []:
                if x:
                    unpaid_salary_stmt_ids.add(str(x))
            primary_sid = str((s_item.get("statement") or {}).get("id") or "")
            if primary_sid:
                unpaid_salary_stmt_ids.add(primary_sid)

    items: List[Dict[str, Any]] = []
    section_counts: Dict[str, int] = {}

    async with session_scope() as session:
        active_emp_rows = (
            await session.execute(
                select(Employee.id, Employee.name).where(
                    Employee.company_id == ctx.company_id,
                    Employee.is_active == 1,
                )
            )
        ).all()
        active_emp_map = {
            _norm_emp_name(name): str(name)
            for _, name in active_emp_rows
            if str(name or "").strip()
        }

        for idx, raw_op in enumerate(operations):
            if not isinstance(raw_op, dict):
                raise ValueError(f"operations[{idx}] 应为对象")
            op_name = str(raw_op.get("op") or "").strip()
            if op_name not in _BUNDLE_OPS:
                raise ValueError(f"operations[{idx}].op 不支持：{op_name!r}")
            reason = str(raw_op.get("reason") or "").strip()
            if not reason:
                raise ValueError(f"operations[{idx}] 缺少 reason")

            if op_name == "match_statement":
                sid = str(raw_op.get("statementId") or "").strip()
                stmt = _require_unmatched_statement(sid)
                _claim_statement_id(sid)
                entry_ids = list(
                    dict.fromkeys(str(e or "").strip() for e in (raw_op.get("entryIds") or []) if str(e or "").strip())
                )
                if not entry_ids:
                    raise ValueError(f"operations[{idx}] (match_statement) 需要非空 entryIds")
                je_rows = (
                    await session.execute(
                        select(JournalEntry).where(
                            JournalEntry.company_id == ctx.company_id,
                            JournalEntry.id.in_(entry_ids),
                            JournalEntry.status.in_(("draft", "pending_review", "posted")),
                        )
                    )
                ).scalars().all()
                je_by_id = {str(r.id): r for r in je_rows}
                missing_eids = [eid for eid in entry_ids if eid not in je_by_id]
                if missing_eids:
                    raise ValueError(
                        f"operations[{idx}] 引用的凭证不存在、已冲销或不属于当前账套：{', '.join(missing_eids)}"
                    )
                signed_amt = money(stmt.get("amount") or ZERO)
                entries_view = [
                    {
                        "id": eid,
                        "title": je_by_id[eid].summary,
                        "occurDate": je_by_id[eid].occurred_on.isoformat(),
                        "status": je_by_id[eid].status,
                        "voucherNo": je_by_id[eid].voucher_no or "",
                        "amount": (je_by_id[eid].metadata_json or {}).get("amount"),
                    }
                    for eid in entry_ids
                ]
                built = {
                    "op": op_name,
                    "statementId": sid,
                    "date": str(stmt.get("transaction_date") or "")[:10],
                    "amount": float(abs(signed_amt)),
                    "statementAmount": float(signed_amt),
                    "direction": "income" if signed_amt >= ZERO else "expense",
                    "description": str(stmt.get("description") or ""),
                    "counterparty": extract_statement_counterparty(str(stmt.get("description") or "")),
                    "entryIds": entry_ids,
                    "entries": entries_view,
                    "previewLines": [],
                    "reason": reason,
                }

            elif op_name == "classify_statement_with_partner":
                sid = str(raw_op.get("statementId") or "").strip()
                stmt = _require_unmatched_statement(sid)
                _claim_statement_id(sid)
                category = str(raw_op.get("category") or "").strip()
                cat_row = categories.get(category)
                if cat_row is None:
                    raise ValueError(f"operations[{idx}] 分类 {category!r} 不在当前账套有效分类中")
                resolved_direction = (
                    _CATEGORY_DIRECTION_OVERRIDES.get(category)
                    or str(cat_row.get("direction") or "").strip()
                )
                if resolved_direction == "expense" and category in ("股东垫付报销", "员工垫付报销"):
                    resolved_direction = "owner_transfer"
                if resolved_direction not in ("income", "expense", "owner_transfer"):
                    raise ValueError(f"operations[{idx}] 分类 {category!r} 缺少有效方向")

                signed_amt = money(stmt.get("amount") or ZERO)
                if not _direction_matches_statement(signed_amt, resolved_direction):
                    raise ValueError(
                        f"operations[{idx}] 流水 {sid} 方向与分类 {category!r}（{resolved_direction}）不匹配"
                    )

                clean_pid = str(raw_op.get("partnerId") or "").strip()
                clean_offset_pid = str(raw_op.get("offsetPartnerId") or "").strip()
                clean_acct_code = str(raw_op.get("accountCode") or "").strip()
                if clean_pid:
                    await _resolve_explicit_offset_partner(session, ctx.company_id, clean_pid)
                if clean_offset_pid:
                    await _resolve_explicit_offset_partner(session, ctx.company_id, clean_offset_pid)
                effective_pid = clean_pid or clean_offset_pid or None

                preview = await preview_bank_manual_classify(
                    session,
                    company_id=ctx.company_id,
                    statement_id=sid,
                    direction=resolved_direction,
                    category=category,
                    account_code=clean_acct_code,
                    partner_id=effective_pid,
                    period=canonical_month,
                )
                title = _extract_statement_title(stmt, normalize_statement_description)
                counterparty = extract_statement_counterparty(str(stmt.get("description") or ""))
                occur_date = str(stmt.get("transaction_date") or "")[:10]
                voucher_amt = signed_amt if resolved_direction == "owner_transfer" else abs(signed_amt)
                stmt_ba_id = str(stmt.get("bank_account_id") or "").strip()
                built = {
                    "op": op_name,
                    "statementId": sid,
                    "date": occur_date,
                    "amount": float(voucher_amt),
                    "statementAmount": float(signed_amt),
                    "direction": resolved_direction,
                    "title": title,
                    "category": category,
                    "accountCode": clean_acct_code or str(preview.get("accountCode") or ""),
                    "partnerId": clean_pid or None,
                    "offsetPartnerId": clean_offset_pid or None,
                    "partnerName": str(((preview.get("resolvedPartner") or {}).get("name")) or counterparty or ""),
                    "counterparty": counterparty,
                    "bankAccountId": stmt_ba_id or None,
                    "statementDescription": str(stmt.get("description") or "")[:240],
                    "previewLines": list(preview.get("voucherLines") or []),
                    "balanceWarning": str(preview.get("warning") or ""),
                    "afterSigned": preview.get("afterSigned"),
                    "futureNote": str(preview.get("futureNote") or ""),
                    "reason": reason,
                }

            elif op_name == "payroll_supplement_and_pay":
                sid = str(raw_op.get("statementId") or "").strip()
                stmt = _require_unmatched_statement(sid)
                _claim_statement_id(sid)
                signed_amt = money(stmt.get("amount") or ZERO)
                if signed_amt >= ZERO:
                    raise ValueError(f"operations[{idx}] 补计提发放只能用于银行付款流水（金额为负）")
                raw_emp = str(raw_op.get("employeeName") or "").strip()
                if not raw_emp:
                    raise ValueError(f"operations[{idx}] (payroll_supplement_and_pay) 缺少 employeeName")
                canonical_emp = active_emp_map.get(_norm_emp_name(raw_emp))
                if not canonical_emp:
                    raise ValueError(f"operations[{idx}] 员工 {raw_emp!r} 不在当前账套在职花名册中")
                if sid in unpaid_salary_stmt_ids:
                    raise ValueError(
                        f"operations[{idx}] 流水 {sid} 已匹配到未发放工资表，请改用 payroll_settle_record 核销"
                    )
                abs_amt = abs(signed_amt)
                amt_str = money_text(abs_amt)
                built = {
                    "op": op_name,
                    "statementId": sid,
                    "date": str(stmt.get("transaction_date") or "")[:10],
                    "amount": float(abs_amt),
                    "statementAmount": float(signed_amt),
                    "direction": "expense",
                    "employeeName": canonical_emp,
                    "description": str(stmt.get("description") or ""),
                    "previewLines": [
                        {"direction": "debit", "accountCode": "560201", "accountName": "管理费用-职工薪酬", "amount": amt_str},
                        {"direction": "credit", "accountCode": "221101", "accountName": "应付职工薪酬-工资", "amount": amt_str},
                        {"direction": "debit", "accountCode": "221101", "accountName": "应付职工薪酬-工资", "amount": amt_str},
                        {"direction": "credit", "accountCode": "1002", "accountName": "银行存款", "amount": amt_str},
                    ],
                    "reason": reason,
                }

            else:  # payroll_settle_record
                salary_month = str(raw_op.get("salaryMonth") or "").strip()
                record_id = str(raw_op.get("recordId") or "").strip()
                if not re.fullmatch(MONTH_PATTERN, salary_month):
                    raise ValueError(f"operations[{idx}] (payroll_settle_record) salaryMonth 格式应为 YYYY-MM")
                if not record_id:
                    raise ValueError(f"operations[{idx}] (payroll_settle_record) 缺少 recordId")
                target_sids = list(
                    dict.fromkeys(
                        str(s or "").strip()
                        for s in [*(raw_op.get("statementIds") or []), raw_op.get("statementId")]
                        if str(s or "").strip()
                    )
                )
                if not target_sids:
                    raise ValueError(f"operations[{idx}] (payroll_settle_record) 缺少 statementId/statementIds")
                win_start, win_end = salary_service._salary_payment_window(salary_month)
                total_abs = ZERO
                dates: List[str] = []
                for sid in target_sids:
                    stmt = _require_unmatched_statement(sid)
                    _claim_statement_id(sid)
                    signed_amt = money(stmt.get("amount") or ZERO)
                    if signed_amt >= ZERO:
                        raise ValueError(f"operations[{idx}] 工资发放只能匹配银行付款流水（{sid}）")
                    tx_date = str(stmt.get("transaction_date") or "")[:10]
                    if not (win_start <= tx_date <= win_end):
                        raise ValueError(
                            f"operations[{idx}] 流水 {sid} 日期 {tx_date} 不在 {salary_month} 工资发放窗口 {win_start} 至 {win_end} 内"
                        )
                    total_abs = money(total_abs + abs(signed_amt))
                    dates.append(tx_date)

                conn = await get_conn()
                try:
                    sheet_row = await (
                        await conn.execute(
                            "SELECT * FROM salary_sheets WHERE company_id = ? AND month = ?",
                            (ctx.company_id, salary_month),
                        )
                    ).fetchone()
                    if not sheet_row:
                        raise ValueError(f"operations[{idx}] {salary_month} 工资表不存在")
                    sheet = await salary_service._sync_sheet_lifecycle(conn, dict(sheet_row))
                    if sheet["status"] != "accrued" or sheet.get("payment_voucher_id"):
                        raise ValueError(f"operations[{idx}] {salary_month} 工资表必须处于已计提未全部发放状态")
                    rec_row = await (
                        await conn.execute(
                            "SELECT * FROM salary_records WHERE id = ? AND sheet_id = ?",
                            (record_id, sheet["id"]),
                        )
                    ).fetchone()
                    if not rec_row:
                        raise ValueError(f"operations[{idx}] 工资记录 {record_id} 不存在")
                    rec = dict(rec_row)
                    voucher_statuses = sheet.get("voucherStatuses") or {}
                    existing_vids = salary_service._record_payment_vids(rec)
                    debit_totals = await salary_service._entry_payroll_debit_totals(ctx.company_id, existing_vids)
                    _, _, remaining_net, is_full = salary_service._compute_record_payment_state(
                        rec, voucher_statuses, debit_totals
                    )
                    if is_full or remaining_net <= ZERO:
                        raise ValueError(f"operations[{idx}] 员工「{rec['employee_name']}」本月工资已发完")
                    if total_abs != remaining_net:
                        raise ValueError(
                            f"operations[{idx}] 流水合计 {money_text(total_abs)} 与员工「{rec['employee_name']}」"
                            f"待发金额 {money_text(remaining_net)} 不一致"
                        )
                finally:
                    await conn.close()

                amt_str = money_text(total_abs)
                built = {
                    "op": op_name,
                    "statementId": target_sids[0],
                    "statementIds": target_sids,
                    "date": dates[0],
                    "amount": float(total_abs),
                    "statementAmount": float(-total_abs),
                    "direction": "expense",
                    "salaryMonth": salary_month,
                    "recordId": record_id,
                    "employeeName": str(rec["employee_name"]),
                    "previewLines": [
                        {"direction": "debit", "accountCode": "221101", "accountName": "应付职工薪酬-工资", "amount": amt_str},
                        {"direction": "credit", "accountCode": "1002", "accountName": "银行存款", "amount": amt_str},
                    ],
                    "reason": reason,
                }

            items.append(built)
            section_counts[op_name] = section_counts.get(op_name, 0) + 1

        payload: Dict[str, Any] = {"month": canonical_month, "items": items}
        snap_check = await validate_snapshot_hash(
            session,
            ctx.company_id,
            canonical_month,
            str(snapshotHash),
            user_id=ctx.user_id,
        )
        binding_request = {
            "month": canonical_month,
            "findingId": str(findingId),
            "baseSnapshotHash": str(snapshotHash),
            "periodVersion": snap_check.get("periodVersion"),
            "surface": ctx.source,
        }
        snapshot, finding = await validate_closing_action_binding(
            session,
            ctx.company_id,
            "propose_closing_bundle",
            payload,
            binding_request,
            user_id=ctx.user_id,
        )

    closing_binding = closing_action_binding(snapshot, finding, surface=ctx.source)
    action = await agent_actions.create_action(
        company_id=ctx.company_id,
        user_id=ctx.user_id,
        action_type="propose_closing_bundle",
        title=f"月度结账修复包（{canonical_month} · {len(items)} 项）",
        payload=payload,
        evidence={
            "note": note or "",
            "created_via": "agent_closing_bundle",
            "closingBinding": closing_binding,
            "actionVersion": 1,
        },
        conversation_id=ctx.conversation_id,
    )
    sections = [{"op": op_key, "count": cnt} for op_key, cnt in section_counts.items()]
    items_summary = [
        {
            "index": index,
            "op": item["op"],
            "statementId": item.get("statementId"),
            **({"statementIds": item["statementIds"]} if item.get("statementIds") else {}),
            "date": item.get("date"),
            "amount": item.get("amount"),
            **({"category": item["category"]} if item.get("category") else {}),
            **({"partnerName": item["partnerName"]} if item.get("partnerName") else {}),
            **({"employeeName": item["employeeName"]} if item.get("employeeName") else {}),
            **({"entryIds": item["entryIds"]} if item.get("entryIds") else {}),
            "previewLines": item.get("previewLines") or [],
            **({"balanceWarning": item["balanceWarning"]} if item.get("balanceWarning") else {}),
            "reason": item.get("reason"),
        }
        for index, item in enumerate(items)
    ]
    return {
        "actionId": action["id"],
        "status": action["status"],
        "actionType": "propose_closing_bundle",
        "snapshotHash": snapshot.get("snapshotHash"),
        "findingId": finding.get("findingId"),
        "count": len(items),
        "sections": sections,
        "items": items_summary,
        "confirmUrl": build_pending_actions_url(ctx.company_id, action["id"]),
        "message": f"月度结账修复包已创建（共 {len(items)} 项），用户确认后将按同一账期快照一次性执行",
    }


# ---------------------------------------------------------------------------
# 写工具（唯一）：产生待确认动作
# ---------------------------------------------------------------------------

async def _propose_voucher(
    ctx: ToolContext,
    direction: str,
    amount: float,
    title: str,
    category: str,
    occur_date: Optional[str] = None,
    payer: str = "company_account",
    merchant: Optional[str] = None,
    partner_id: Optional[str] = None,
    department_id: Optional[str] = None,
    project_id: Optional[str] = None,
    employee_id: Optional[str] = None,
    note: Optional[str] = None,
    evidence: Optional[dict] = None,
    source_image_index: Optional[int] = None,
) -> Any:
    """创建凭证草稿（不入账），等待用户在界面上确认。"""
    from services.account_mapper import normalize_payer

    _assert_real_date(occur_date)
    payload: Dict[str, Any] = {
        "direction": direction,
        "amount": amount,
        "title": title,
        "category": category,
        "payer": normalize_payer(payer),
    }
    if occur_date:
        payload["occurDate"] = occur_date
    if merchant:
        payload["merchant"] = merchant
    for aux_key, aux_val in (
        ("partner_id", partner_id),
        ("department_id", department_id),
        ("project_id", project_id),
        ("employee_id", employee_id),
    ):
        if aux_val:
            payload[aux_key] = aux_val
    action = await agent_actions.create_action(
        company_id=ctx.company_id,
        user_id=ctx.user_id,
        action_type="propose_voucher",
        title=title,
        payload=payload,
        evidence={
            "note": note or "",
            "user_request": evidence or "",
            "created_via": "agent_chat",
            "sourceImages": list(ctx.source_images),
            "sourceImageIndex": source_image_index,
        },
    )
    return {
        "actionId": action["id"],
        "status": action["status"],
        "confirmUrl": build_pending_actions_url(ctx.company_id, action["id"]),
        "message": "草稿已创建，等待用户确认后才会入账",
    }


_MANUAL_VOUCHER_AUX_KEYS = (
    "partner_id",
    "partner_name",
    "department_id",
    "department_name",
    "project_id",
    "project_name",
    "employee_id",
    "employee_name",
    "bank_account_id",
    "bank_account_name",
)


def _normalize_manual_tool_line(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("每行分录必须是对象")
    aux = dict(raw.get("auxiliary") or {}) if isinstance(raw.get("auxiliary"), dict) else {}
    for key in _MANUAL_VOUCHER_AUX_KEYS:
        val = raw.get(key)
        if val not in (None, "") and key not in aux:
            aux[key] = str(val).strip()
    return {
        "direction": raw.get("direction") or raw.get("side"),
        "accountCode": raw.get("account_code") or raw.get("accountCode") or raw.get("code"),
        "amount": raw.get("amount"),
        "auxiliary": aux,
    }


async def _propose_manual_voucher(
    ctx: ToolContext,
    title: str,
    lines: List[dict],
    reason: str,
    occur_date: Optional[str] = None,
    note: Optional[str] = None,
) -> Any:
    """创建受控调账/重分类手工分录草稿（不入账），等待用户确认后才会过账。"""
    from core.money import money_text
    from db.session import session_scope
    from services.accounting_core_service import _parse_date, ensure_tenant
    from services.manual_voucher_service import validate_manual_voucher_lines

    clean_title = str(title or "").strip()
    if not clean_title:
        raise ValueError("title 摘要不能为空")
    clean_reason = str(reason or "").strip()
    if not clean_reason:
        raise ValueError("reason 调账原因不能为空")
    _assert_real_date(occur_date)
    effective_date = str(occur_date or "").strip() or _parse_date(None).isoformat()
    raw_lines = [_normalize_manual_tool_line(item) for item in (lines or [])]

    async with session_scope() as session:
        await ensure_tenant(session, ctx.company_id, ctx.user_id)
        resolved_lines, debit_total = await validate_manual_voucher_lines(
            session, ctx.company_id, raw_lines
        )

    serialized_lines = [
        {
            "direction": line["direction"],
            "accountCode": line["accountCode"],
            "accountName": line["accountName"],
            "amount": money_text(line["amount"]),
            "auxiliary": line["auxiliary"],
        }
        for line in resolved_lines
    ]
    amount_text = money_text(debit_total)
    payload: Dict[str, Any] = {
        "title": clean_title,
        "occurDate": effective_date,
        "reason": clean_reason,
        "amount": amount_text,
        "lines": serialized_lines,
    }
    action = await agent_actions.create_action(
        company_id=ctx.company_id,
        user_id=ctx.user_id,
        action_type="propose_manual_voucher",
        title=clean_title,
        payload=payload,
        evidence={
            "note": note or "",
            "created_via": "agent_chat",
        },
    )
    return {
        "actionId": action["id"],
        "status": action["status"],
        "confirmUrl": build_pending_actions_url(ctx.company_id, action["id"]),
        "amount": amount_text,
        "occurDate": effective_date,
        "lines": serialized_lines,
        "message": "调账凭证草稿已创建，等待用户确认后才会入账",
    }


# ---------------------------------------------------------------------------
# 建账工具（新公司从零建账 / 代账旧账迁入；期初余额走网页工作台，不由对话生成）
# ---------------------------------------------------------------------------



async def _propose_company_setup(
    ctx: ToolContext,
    onboarding_type: str,
    name: str,
    tax_id: Optional[str] = None,
    company_type: str = "有限责任公司",
    taxpayer_type: str = "小规模纳税人",
    start_date: Optional[str] = None,
    incorporation_date: Optional[str] = None,
    industry: Optional[str] = None,
    vat_filing_cycle: str = "quarter",
    note: Optional[str] = None,
) -> Any:
    """创建建账/迁入主体配置草稿（待老板在卡片中确认后生效）。"""
    from services.account_service import get_company

    clean_name = str(name or "").strip()
    if not clean_name:
        return {"error": "缺少公司名称（name）"}

    resolved_start = str(start_date or "").strip() or f"{datetime.now().strftime('%Y-%m')}-01"
    _assert_real_date(resolved_start, "start_date ")

    current = await get_company(ctx.company_id) or {}
    is_from_demo = bool(current.get("isDemo"))
    clean_tax_id = str(tax_id or current.get("taxId") or "").strip().upper()

    payload: Dict[str, Any] = {
        "onboardingType": onboarding_type,
        "name": clean_name,
        "taxId": clean_tax_id,
        "type": company_type or "有限责任公司",
        "taxpayerType": taxpayer_type or "小规模纳税人",
        "startDate": resolved_start,
        "incorporationDate": str(incorporation_date or "").strip(),
        "industry": str(industry or current.get("industry") or "").strip(),
        "vatFilingCycle": vat_filing_cycle or "quarter",
        "isFromDemo": is_from_demo,
    }
    title = "新公司从零建账确认" if onboarding_type == "new" else "代账/旧账迁入建账确认"
    action = await agent_actions.create_action(
        company_id=ctx.company_id,
        user_id=ctx.user_id,
        action_type="propose_company_setup",
        title=title,
        payload=payload,
        evidence={"note": note or "", "created_via": "agent_onboarding"},
    )
    return {
        "actionId": action["id"],
        "status": action["status"],
        "onboardingType": onboarding_type,
        "isFromDemo": is_from_demo,
        "message": "主体建账确认卡已创建，等待老板在卡片中核对并点击确认",
    }


# ---------------------------------------------------------------------------
# 报税作业包工具（M3，只读）
# ---------------------------------------------------------------------------

async def _get_filing_deadlines(ctx: ToolContext, upcoming_days: int = 45) -> Any:
    from services.filing_deadline_service import list_deadlines, refresh_deadlines

    try:
        await refresh_deadlines(ctx.company_id)
    except Exception:
        logger.exception("refresh deadlines failed")
    rows = await list_deadlines(ctx.company_id, upcoming_days=max(1, min(int(upcoming_days or 45), 120)))
    pending = [d for d in rows if d["status"] == "pending"]
    return {
        "pendingCount": len(pending),
        "deadlines": rows,
        "usage": "用户要报税时：根据税种匹配当期作业包（generate_filing_package），按作业包字段引导申报。",
    }


async def _generate_filing_package(ctx: ToolContext, period: str) -> Any:
    """生成申报作业包（实时计算）。period 形如 2026-Q3（季报）或 2026-09（月度）。"""
    period_str = str(period)
    cached = _get_analysis_cache("generate_filing_package", ctx.company_id, period_str)
    if cached is not None:
        return cached

    from services.filing_package_service import build_filing_package

    package = await build_filing_package(ctx.user_id, ctx.company_id, period_str)
    # 精简给模型的视图：保留决策需要的关键数据
    vat = package.get("vat") or {}
    cit = package.get("cit") or {}
    iit = package.get("businessIncomeIit") or {}
    result = {
        "period": package["period"],
        "summary": package["summary"],
        "vat": {
            "totalSales": vat.get("totalSales"),
            "isBelowThreshold": vat.get("isBelowThreshold"),
            "totalVatPayable": vat.get("totalVatPayable"),
            "surchargeTotal": vat.get("surchargeTotal"),
            "filingFields": vat.get("filingFields"),
            "blockingIssues": vat.get("blockingIssues"),
            "warnings": vat.get("warnings"),
            "deadline": vat.get("deadline"),
        },
        "cit": (
            {
                k: cit.get(k)
                for k in (
                    "revenue",
                    "cost",
                    "totalProfit",
                    "autoAdjustmentTotal",
                    "taxableIncome",
                    "preferentialTax",
                    "priorYearLoss",
                    "prepaidCitTax",
                    "taxPayable",
                    "fields",
                    "note",
                    "deadline",
                )
            }
            if cit
            else None
        ),
        "citNotice": package.get("citNotice"),
        # 经营所得个税（个体户/个独）：查账征收 A 表预缴测算，5%-35% 五级累进
        "businessIncomeIit": (
            {
                k: iit.get(k)
                for k in (
                    "applicable", "period", "filingCycle", "entityType",
                    "revenue", "expenses", "profitTotal", "taxableIncome",
                    "tax", "halvingReduction", "halvingApplied",
                    "suggestedPayable", "previouslyPaid", "notes", "deadline",
                )
            }
            if iit
            else None
        ),
        "crossCheck": package.get("crossCheck"),
        "preferences": package.get("preferences"),
        "checklist": [
            {k: item.get(k) for k in ("taxKind", "name", "guide", "hint", "status", "dueDate", "deadlineId")}
            for item in package.get("checklist", [])
        ],
        "usage": (
            "引导用户报税：先报 summary 与核对结果；逐字段给申报表草稿（vat.filingFields）；"
            "清单事项完成后引导用户在「税务申报」页标记完成（AI 不能代操作）。"
            "若 citNotice.citApplicable 为 false（个人独资企业/个体工商户），"
            "不要报企业所得税，也不要按企业所得税预缴表引导；"
            "改用 businessIncomeIit 卡按 A 表（自然人电子税务局经营所得预缴）引导，"
            "数字为累计口径且个体户已含减半优惠（halvingApplied），"
            "口径声明：仅查账征收，核定征收不适用本系统。"
            "年度汇算（B 表）走 POST /api/tax-filing/iit-annual-assist 测算，"
            "截止次年 3 月 31 日；两处以上经营所得需合并 C 表。"
            "提交申报必须由用户本人在电子税务局完成。"
        ),
    }
    _set_analysis_cache("generate_filing_package", ctx.company_id, period_str, result)
    return result




# ---------------------------------------------------------------------------
# 注册表
# ---------------------------------------------------------------------------

async def _search_tax_policy(ctx: ToolContext, query: str, include_content: bool = False) -> Any:
    from services.web_search_service import search_tax_policy

    return await search_tax_policy(
        query,
        count=5,
        need_content=include_content,
        user_id=ctx.user_id,
        company_id=ctx.company_id,
    )


def _obj(properties: Dict[str, Any], required: Optional[List[str]] = None) -> Dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required or []}


TOOLS: List[Tool] = [
    Tool(
        name="get_month_summary",
        description="查询某个月份的科目余额汇总（收入/支出/各科目借贷发生额）。month 格式 YYYY-MM。",
        parameters=_obj({"month": {"type": "string", "description": "月份，格式 YYYY-MM", "pattern": MONTH_PATTERN}}, ["month"]),
        handler=_get_month_summary,
    ),
    Tool(
        name="list_entries",
        description=(
            "查询账目与发票记录列表（含发票号、发票类型、销方/购方与开票状态），"
            "可按月份、关键词、开票/对账状态或是否带发票过滤。"
            "total 为过滤后总命中数（count 是本次返回数），超出 limit 时可调大 limit 或加过滤条件分页看。"
        ),
        parameters=_obj(
            {
                "month": {"type": "string", "description": "可选，月份格式 YYYY-MM", "pattern": MONTH_PATTERN},
                "keyword": {"type": "string", "description": "可选，关键词（匹配标题/分类/商户/销方/购方/发票号）"},
                "billing_status": {
                    "type": "string",
                    "description": "可选，按开票/单据状态过滤：has_invoice/no_invoice/no_document/issued/has_receipt；reconciled 仅按银行对账状态过滤；传空字符串可只看未标记状态的账目",
                },
                "has_invoice": {"type": "boolean", "description": "可选，true 只看带发票信息的账目 / false 只看无发票信息账目"},
                "limit": {"type": "integer", "description": "返回条数上限，默认 30"},
            }
        ),
        handler=_list_entries,
    ),
    Tool(
        name="list_invoice_entries",
        description="专查带发票信息的账目明细（含发票号、发票类型、销方/购方与开票状态）；需按月份或关键词筛普通账目时请改用 list_entries。",
        parameters=_obj(
            {
                "status": {
                    "type": "string",
                    "enum": ["has_invoice", "no_invoice", "no_document", "issued", "has_receipt", "reconciled"],
                    "description": "可选，开票/单据状态：has_invoice=已有发票 / no_invoice=无发票 / no_document=缺单据 / issued=已开票 / has_receipt=有收据 / reconciled=已银行对账",
                },
                "limit": {"type": "integer", "description": "返回条数上限，默认 30"},
            }
        ),
        handler=_list_invoice_entries,
    ),
    Tool(
        name="list_bank_statements",
        description=(
            "查询银行/微信流水及与账目的匹配状态，可按月份、匹配状态过滤。"
            "对账场景用 matched=false 只看未匹配流水，避免全量拉取。"
        ),
        parameters=_obj(
            {
                "month": {"type": "string", "description": "可选，月份格式 YYYY-MM", "pattern": MONTH_PATTERN},
                "matched": {"type": "boolean", "description": "可选，true 只看已匹配 / false 只看未匹配；不传返回全部"},
                "limit": {"type": "integer", "description": "返回条数上限，默认 30"},
            }
        ),
        handler=_list_bank_statements,
    ),
    Tool(
        name="get_aging",
        description="查询应收(ar)/应付(ap)账龄汇总，回答'谁欠我钱/我欠谁钱'；group_by=partner 可按往来单位分组。",
        parameters=_obj(
            {
                "kind": {"type": "string", "enum": ["ar", "ap"], "description": "ar=应收，ap=应付"},
                "group_by": {
                    "type": "string",
                    "enum": ["none", "partner"],
                    "description": "可选，partner=按往来单位分组（返回 groups 数组）；默认 none",
                },
            },
            ["kind"],
        ),
        handler=_get_aging,
    ),
    Tool(
        name="get_cash_forecast",
        description="查询未来 30/60/90 天滚动现金流预测与资金跑道（回答'账上的钱能撑多久/什么时候跌破安全线/客户拖欠会怎样'）。",
        parameters=_obj(
            {
                "horizon_days": {
                    "type": "integer",
                    "description": "预测天数，通常为 30、60 或 90，默认 60",
                },
                "scenario": {
                    "type": "string",
                    "enum": ["neutral", "optimistic", "pessimistic"],
                    "description": "预测情景：neutral=基准，optimistic=乐观回款，pessimistic=悲观压力测试（客户推迟30天且逾期不回）",
                },
            }
        ),
        handler=_get_cash_forecast,
    ),
    Tool(
        name="record_cash_forecast_event",
        description=(
            "登记一笔未来的现金收支预期事件（如未签合同的口头承诺回款、一次性采购/分红/大额支出、周期性租金/发薪日等），"
            "立即更新未来 30/60/90 天滚动现金流推演与资金跑道（Runway）。"
        ),
        parameters=_obj(
            {
                "name": {"type": "string", "description": "事项名称，如'客户尾款预期回款'、'采购电脑设备'、'四季度办公室租金'"},
                "amount": {"type": "number", "description": "金额（元），正数", "exclusiveMinimum": 0},
                "type": {
                    "type": "string",
                    "enum": ["inflow", "outflow"],
                    "description": "资金流向：inflow=预期流入/收款，outflow=预期支出/付款（默认）",
                },
                "date": {"type": "string", "description": "预计发生日期 YYYY-MM-DD，可选", "pattern": DATE_PATTERN},
                "repeat": {
                    "type": "string",
                    "enum": ["none", "monthly", "quarterly", "yearly"],
                    "description": "重复周期：none=一次性（默认），monthly=每月固定，quarterly=每季度，yearly=每年",
                },
                "repeat_day": {"type": "integer", "description": "每月/每季固定几号（1-31），如 10 代表每月10号", "minimum": 1, "maximum": 31},
                "confidence": {
                    "type": "string",
                    "enum": ["high", "medium", "low"],
                    "description": "置信度：high=高/已确认（默认），medium=中/口头约定，low=低/意向沟通。悲观情景压力测试将自动过滤非高置信流入。",
                },
                "memo": {"type": "string", "description": "补充说明，可选"},
            },
            ["name", "amount"],
        ),
        handler=_record_cash_forecast_event,
    ),
    Tool(
        name="get_business_attribution",
        description="查询利润去向分析与利现对齐（回答'为什么利润降了/钱花哪了/为什么账面有利润却没现钱'）。",
        parameters=_obj(
            {
                "month": {
                    "type": "string",
                    "description": "分析月份 YYYY-MM，默认当前月",
                    "pattern": MONTH_PATTERN,
                },
                "compare_mode": {
                    "type": "string",
                    "enum": ["mom", "yoy"],
                    "description": "对比口径：mom=环比（上月），yoy=同比（去年同期），默认 mom",
                },
            }
        ),
        handler=_get_business_attribution,
    ),
    Tool(
        name="get_income_statement",
        description="查询利润表（含营业收入、成本费用、净利润、增值税汇总、老板视角经营拆解与法定/业务口径切换）。",
        parameters=_obj(
            {
                "month": {
                    "type": "string",
                    "description": "账期月份 YYYY-MM，默认当前月",
                    "pattern": MONTH_PATTERN,
                },
                "view_mode": {
                    "type": "string",
                    "enum": ["summary", "quarterly"],
                    "description": "展示形态：summary=月度总表（默认），quarterly=季度趋势",
                },
                "basis": {
                    "type": "string",
                    "enum": ["posting", "business"],
                    "description": "口径：posting=法定过账口径（默认），business=按业务发生日期口径",
                },
            }
        ),
        handler=_get_income_statement,
    ),
    Tool(
        name="get_balance_sheet",
        description="查询资产负债表（资产/负债/所有者权益明细与合计、配平状态），用于核查现金、应收应付、留存收益与家底结构。",
        parameters=_obj(
            {
                "month": {
                    "type": "string",
                    "description": "账期月份 YYYY-MM，默认当前月",
                    "pattern": MONTH_PATTERN,
                },
                "period_type": {
                    "type": "string",
                    "enum": ["month", "quarter"],
                    "description": "期间类型：month=月度（默认），quarter=季度",
                },
            }
        ),
        handler=_get_balance_sheet,
    ),
    Tool(
        name="get_health_score",
        description="查询企业健康评分与财税体检（综合得分、各维度评分与明细、扣分项、税局稽查/银行尽调视角与整改建议）。",
        parameters=_obj(
            {
                "month": {
                    "type": "string",
                    "description": "体检月份 YYYY-MM，默认当前月",
                    "pattern": MONTH_PATTERN,
                },
            }
        ),
        handler=_get_health_score,
    ),
    Tool(
        name="get_advance_balances",
        description=(
            "查询股东/员工垫付台账（期初/垫付/报销冲销/期末未报余额），回答「老板/员工垫了多少钱、"
            "还有多少没报销、本期报销了多少」；用于清点 2241 其他应付款个人往来。month 格式 YYYY-MM，默认当前月。"
        ),
        parameters=_obj(
            {
                "month": {
                    "type": "string",
                    "description": "可选，账期月份 YYYY-MM，默认当前月",
                    "pattern": MONTH_PATTERN,
                },
            }
        ),
        handler=_get_advance_balances,
    ),
    Tool(
        name="list_auxiliary_items",
        description="查询辅助核算档案（往来单位 partner / 部门 department / 项目 project / 职员 employee）。",
        parameters=_obj(
            {
                "kind": {
                    "type": "string",
                    "enum": ["partner", "department", "project", "employee"],
                    "description": "辅助核算维度：partner=往来单位，department=部门，project=项目，employee=职员",
                },
                "keyword": {"type": "string", "description": "可选，名称/编码关键字过滤"},
                "include_inactive": {"type": "boolean", "description": "是否包含已停用档案，默认 false"},
                "limit": {"type": "integer", "description": "返回条数上限，默认 50，最大 100"},
            },
            ["kind"],
        ),
        handler=_list_auxiliary_items,
    ),
    Tool(
        name="get_auxiliary_balances",
        description=(
            "查询核算项目余额表（支持往来单位 / 部门 / 项目 / 职员），汇总期初、本期借贷、本年累计与期末余额。"
        ),
        parameters=_obj(
            {
                "kind": {
                    "type": "string",
                    "enum": ["partner", "department", "project", "employee"],
                    "description": "辅助核算维度",
                },
                "month": {"type": "string", "description": "账期 YYYY-MM，默认当前月", "pattern": MONTH_PATTERN},
                "account_code": {"type": "string", "description": "可选，科目编码前缀（如 1122、5602）"},
                "include_zero": {"type": "boolean", "description": "是否包含零余额启用档案，默认 false"},
            },
            ["kind"],
        ),
        handler=_get_auxiliary_balances,
    ),
    Tool(
        name="get_auxiliary_sub_ledger",
        description="查询核算项目明细账：指定维度与档案项（或 __unassigned__）的期初、逐笔发生、滚动余额与期末。",
        parameters=_obj(
            {
                "kind": {
                    "type": "string",
                    "enum": ["partner", "department", "project", "employee"],
                    "description": "辅助核算维度",
                },
                "item_id": {"type": "string", "description": "档案 ID，或 __unassigned__ 查看未指定项"},
                "month": {"type": "string", "description": "账期 YYYY-MM，默认当前月", "pattern": MONTH_PATTERN},
                "account_code": {"type": "string", "description": "可选，科目编码前缀"},
            },
            ["kind", "item_id"],
        ),
        handler=_get_auxiliary_sub_ledger,
    ),
    Tool(
        name="get_auxiliary_combination",
        description=(
            "查询核算项目组合表（二维交叉表，如部门×项目、科目×部门、科目×职员、往来单位×科目）。"
        ),
        parameters=_obj(
            {
                "row_dim": {
                    "type": "string",
                    "enum": ["account", "partner", "department", "project", "employee"],
                    "description": "行维度",
                },
                "col_dim": {
                    "type": "string",
                    "enum": ["account", "partner", "department", "project", "employee"],
                    "description": "列维度（不能与行维度相同）",
                },
                "month": {"type": "string", "description": "账期 YYYY-MM，默认当前月", "pattern": MONTH_PATTERN},
                "metric": {
                    "type": "string",
                    "enum": ["net", "debit", "credit", "closing"],
                    "description": "统计口径：net=本期净发生（借-贷），debit=本期借方，credit=本期贷方，closing=期末余额",
                },
                "account_code": {"type": "string", "description": "可选，科目范围前缀"},
            },
            ["row_dim", "col_dim"],
        ),
        handler=_get_auxiliary_combination,
    ),
    Tool(
        name="list_private_expenses",
        description=(
            "查询老板私账台账（体外无票支出、非对公平台收支/退货佣金、在途押金及已转公账状态汇总）。"
            "支持按业务类型(expense/income/platform_deduction/deposit)、平台、结清状态(open/transferred/returned/archived_offbook)、日期及归属人过滤。"
        ),
        parameters=_obj(
            {
                "owner_name": {"type": "string", "description": "可选，归属人姓名"},
                "direction": {"type": "string", "enum": ["expense", "income"], "description": "可选，expense=支出，income=收入"},
                "record_type": {
                    "type": "string",
                    "enum": ["expense", "income", "platform_deduction", "deposit"],
                    "description": "可选，业务类型：expense=无票/待补票支出，income=私下/平台收款，platform_deduction=平台退货/佣金，deposit=押金保证金",
                },
                "platform": {"type": "string", "description": "可选，平台/渠道名，如 视频号小店、小红书、海外订阅"},
                "settlement_status": {
                    "type": "string",
                    "enum": ["open", "transferred", "returned", "archived_offbook"],
                    "description": "可选，处理状态：open=体外待处理，transferred=已转公账，returned=已退回/结清，archived_offbook=确认留体外",
                },
                "invoice_status": {
                    "type": "string",
                    "enum": ["no_invoice", "has_invoice", "substitute"],
                    "description": "可选，发票状态：no_invoice=无发票，has_invoice=有发票，substitute=后续补票/冲抵",
                },
                "start_date": {"type": "string", "description": "起始日期 YYYY-MM-DD，可选", "pattern": DATE_PATTERN},
                "end_date": {"type": "string", "description": "截止日期 YYYY-MM-DD，可选", "pattern": DATE_PATTERN},
                "page": {"type": "integer", "description": "页码，默认 1"},
                "page_size": {"type": "integer", "description": "每页条数，默认 50"},
            }
        ),
        handler=_list_private_expenses,
    ),
    Tool(
        name="record_private_expense",
        description=(
            "记入老板私账台账（体外无票支出、非对公平台收款/退货佣金或平台押金，非正式凭证）。"
            "当老板明确说'记私账'、'记小私账'、'无票先记私账'或记录视频号/小红书等非对公平台收支时调用此工具。"
        ),
        parameters=_obj(
            {
                "title": {"type": "string", "description": "事项摘要，如'claude max 12月'、'视频号小店退货'"},
                "amount": {"type": "number", "description": "金额（元），正数", "exclusiveMinimum": 0},
                "direction": {"type": "string", "enum": ["expense", "income"], "description": "方向：expense=支出（默认），income=收入"},
                "record_type": {
                    "type": "string",
                    "enum": ["expense", "income", "platform_deduction", "deposit"],
                    "description": "业务类型：expense=无票/待补票支出，income=私下/平台收款，platform_deduction=平台退货/佣金，deposit=押金保证金",
                },
                "platform": {"type": "string", "description": "所属平台/渠道，如 视频号小店、小红书、海外订阅，可选"},
                "category": {"type": "string", "description": "分类，如 AI/软件订阅、平台服务费、客户回款、押金保证金，可选"},
                "occur_date": {"type": "string", "description": "业务发生日期 YYYY-MM-DD，可选，默认当天", "pattern": DATE_PATTERN},
                "owner_name": {"type": "string", "description": "归属人，默认'本人'，可选"},
                "private_account": {"type": "string", "description": "私账账户/渠道，如'个人微信'、'个人支付宝'、'个人银行卡'、'平台待结算'，可选"},
                "invoice_status": {
                    "type": "string",
                    "enum": ["no_invoice", "has_invoice", "substitute"],
                    "description": "发票状态，默认 no_invoice（无发票），可选",
                },
                "tax_deduct_expectation": {
                    "type": "string",
                    "enum": ["pending_invoice", "permanent_no_invoice", "invoiced", "not_applicable"],
                    "description": "票据预期：pending_invoice=待补发票，permanent_no_invoice=永久无票，invoiced=已有发票",
                },
                "memo": {"type": "string", "description": "补充备注，可选"},
            },
            ["title", "amount"],
        ),
        handler=_record_private_expense,
    ),
    Tool(
        name="list_todos",
        description=(
            "查询当前待办与风险事项（申报、缺票、报销、开票、资产等），可按类型/级别过滤。"
            "只需某一类待办时务必带过滤参数，避免全量拉取。"
        ),
        parameters=_obj(
            {
                "type": {"type": "string", "description": "可选，按类型过滤：filing 申报 / receipt 补票据 / tax 开票确认 / task 任务 / risk 风险"},
                "level": {"type": "string", "enum": ["high", "medium", "low"], "description": "可选，按级别过滤"},
                "limit": {"type": "integer", "description": "返回条数上限，默认 50"},
            }
        ),
        handler=_list_todos,
    ),
    Tool(
        name="list_pending_actions",
        description=(
            "查询 AI 起草的待确认草稿列表与最新处理状态（pending/approved/rejected/expired），"
            "用于核对还有哪些草稿未确认、刚起草的动作是否已被用户在网页确认。"
        ),
        parameters=_obj(
            {
                "status": {
                    "type": "string",
                    "enum": ["pending", "approved", "rejected", "expired", "all"],
                    "description": "可选，按状态过滤，默认 pending（仅看待确认）；传 all 可看近期全部状态",
                },
                "limit": {"type": "integer", "description": "返回条数上限，默认 20，最大 50"},
            }
        ),
        handler=_list_pending_actions,
    ),
    Tool(
        name="get_sub_ledger",
        description=(
            "按会计科目编码查指定月份的科目明细账（逐笔凭证号、日期、摘要、借方、贷方、滚动余额与往来对象），"
            "回答「银行存款/应收账款/管理费用本月具体有哪些发生额」；支持按往来对象过滤。"
        ),
        parameters=_obj(
            {
                "account_code": {"type": "string", "description": "会计科目编码（支持前缀，如 1002、1122、2202、6001、6602）"},
                "month": {"type": "string", "description": "月份 YYYY-MM，省略则默认当月", "pattern": MONTH_PATTERN},
                "partner_id": {"type": "string", "description": "可选，往来对象 ID，按指定客户/供应商过滤"},
                "limit": {"type": "integer", "description": "返回条数上限，默认 50，最大 100"},
            },
            required=["account_code"],
        ),
        handler=_get_sub_ledger,
    ),
    Tool(
        name="get_cash_flow_statement",
        description=(
            "获取指定月份或季度的现金流量表（经营/投资/筹资活动现金流入流出与净额、期初期末现金及配平校验），"
            "自动过滤全零行，回答「本月经营现金流净额多少、钱花在经营还是投资/筹资上」。"
        ),
        parameters=_obj(
            {
                "month": {"type": "string", "description": "月份 YYYY-MM，省略则默认当月", "pattern": MONTH_PATTERN},
                "period_type": {
                    "type": "string",
                    "enum": ["month", "quarter"],
                    "description": "报表口径：month=月报（默认），quarter=季报",
                },
            }
        ),
        handler=_get_cash_flow_statement,
    ),
    Tool(
        name="get_salary_summary",
        description=(
            "查询指定月份的工资表与用工成本汇总（应发工资、个人/企业社保公积金、个税、实发工资、企业总成本与计提/发放状态），"
            "严格只读且不返回身份证号和银行卡号。"
        ),
        parameters=_obj(
            {
                "month": {"type": "string", "description": "月份 YYYY-MM，省略则默认当月", "pattern": MONTH_PATTERN},
            }
        ),
        handler=_get_salary_summary,
    ),
    Tool(
        name="list_assets",
        description=(
            "查询公司资产台账（合并固定资产与无形资产：原值、累计折旧/摊销、净值、月折旧/摊销额与权利到期日），"
            "回答「公司有哪些资产、每月折旧摊销多少、哪些软件著作权/商标即将到期」。支持按 asset_type=fixed/intangible/all 过滤。"
        ),
        parameters=_obj(
            {
                "asset_type": {
                    "type": "string",
                    "enum": ["all", "fixed", "intangible"],
                    "description": "可选，资产类别：all=全部（默认）/ fixed=仅固定资产 / intangible=仅无形资产",
                },
                "keyword": {"type": "string", "description": "可选，按资产名称或编号模糊匹配"},
                "status": {"type": "string", "description": "可选，按资产状态过滤（如 in_use/active/idle/fully_depreciated/disposed 等）"},
                "category": {"type": "string", "description": "可选，按资产细分分类过滤"},
                "expiring_in_days": {"type": "integer", "description": "可选（仅无形资产），查未来 N 天内到期的权利，如 90"},
                "page": {"type": "integer", "description": "页码，默认 1"},
                "page_size": {"type": "integer", "description": "每页条数，默认 50，最大 100"},
            }
        ),
        handler=_list_assets,
    ),
    Tool(
        name="list_fixed_assets",
        description=(
            "查询固定资产台账（原值/累计折旧/净值/月折旧/剩余期数），回答「公司有哪些资产、"
            "每月折旧多少、某资产还剩几期折旧」；结账账实核对先拉这里。支持名称/编号关键词、状态、类别过滤与分页。"
        ),
        parameters=_obj(
            {
                "keyword": {"type": "string", "description": "可选，按资产名称或编号模糊匹配"},
                "status": {
                    "type": "string",
                    "enum": [
                        "in_use", "active", "idle", "fully_depreciated",
                        "pending_review", "draft", "disposing", "disposed", "scrapped",
                    ],
                    "description": "可选，in_use=在用（含正常/闲置/已提完）",
                },
                "category": {"type": "string", "description": "可选，按资产类别代码过滤（如 electronics）"},
                "page": {"type": "integer", "description": "可选，页码，默认 1"},
                "page_size": {"type": "integer", "description": "可选，每页条数（≤100），默认 50"},
            }
        ),
        handler=_list_fixed_assets,
    ),
    Tool(
        name="list_intangible_assets",
        description=(
            "查询无形资产台账（软件著作权/专利/商标/域名等，含原值/累计摊销/净值/剩余月数/到期日），"
            "回答「公司有哪些无形资产、每月摊销多少、权利证书何时到期、研发资本化资产」；结账账实核对入口。"
            "支持关键词、状态、分类、临期天数（expiring_in_days）过滤与分页。"
        ),
        parameters=_obj(
            {
                "keyword": {"type": "string", "description": "可选，按资产名称、编号或证书号模糊匹配"},
                "status": {
                    "type": "string",
                    "enum": [
                        "in_use",
                        "active",
                        "idle",
                        "fully_amortized",
                        "pending_review",
                        "draft",
                        "disposed",
                    ],
                    "description": "可选，in_use=在用（含正常/闲置/已提完）",
                },
                "category": {
                    "type": "string",
                    "description": "可选，按无形资产分类代码过滤（如 software, trademark, patent, copyright）",
                },
                "expiring_in_days": {
                    "type": "integer",
                    "description": "可选，筛选未来 N 天内权利到期的在用资产（如 30、90）",
                },
                "page": {"type": "integer", "description": "可选，页码，默认 1"},
                "page_size": {"type": "integer", "description": "可选，每页条数（≤100），默认 50"},
            }
        ),
        handler=_list_intangible_assets,
    ),
    Tool(
        name="search_books",
        description="按关键词全局搜索账目与会计科目。",
        parameters=_obj({"query": {"type": "string", "description": "关键词"}}, ["query"]),
        handler=_search_books,
    ),
    Tool(
        name="get_entry_detail",
        description="查看单条账目的完整详情（用于补全证据、核对发票/流水关联）。",
        parameters=_obj({"entry_id": {"type": "string", "description": "条目 ID"}}, ["entry_id"]),
        handler=_get_entry_detail,
    ),
    Tool(
        name="run_close_checks",
        description=(
            "运行指定月份的确定性结账检查，返回 closing.v1 快照、snapshotHash、periodVersion "
            "、可处理 findings 和 manualClose 网页入口。金额、笔数、状态与权威 ID 只能原样引用；"
            "最终锁账必须由用户在网页完成。"
        ),
        parameters=_obj(
            {
                "month": {"type": "string", "description": "月份，格式 YYYY-MM", "pattern": MONTH_PATTERN},
                "findingLimit": {"type": "integer", "description": "问题分页条数，默认 100，最大 100"},
                "findingCursor": {"type": "integer", "description": "问题分页游标，默认 0"},
            },
            ["month"],
        ),
        handler=_run_close_checks,
    ),
    Tool(
        name="list_unmatched",
        description="列出票/流/账差异：银行流水差异报告（银行有账上没有、账上有银行没有）+ AI 对账建议。",
        parameters=_obj(
            {
                "month": {"type": "string", "description": "月份，格式 YYYY-MM，缺省取当月", "pattern": MONTH_PATTERN},
                "limit": {"type": "integer", "description": "建议条数上限，默认 20"},
                "snapshotHash": {"type": "string", "description": "可选；传入 run_close_checks 返回的哈希时校验数据是否已变化"},
                "findingLimit": {"type": "integer", "description": "问题分页条数，默认 20，最大 100"},
                "findingCursor": {"type": "integer", "description": "问题分页游标，默认 0"},
            },
        ),
        handler=_list_unmatched,
    ),
    Tool(
        name="inspect_reconciliation_exceptions",
        description=(
            "一次性把指定账期（或指定流水 ID）疑难未平流水的跨表线索（差额匹配、往来客商/相近名/后续合并余额、"
            "跨客商公共预收池、花名册与工资表诊断）拼装成确定性会诊档案，用于直接向老板核实业务事实。"
        ),
        parameters=_obj(
            {
                "month": {"type": "string", "description": "结账月份 YYYY-MM", "pattern": MONTH_PATTERN},
                "statement_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选；从 Step 2 现场拉起时传入待会诊的流水 ID（上限 15 笔）；不传则自动筛选当月需人工拍板的疑难项",
                },
                "snapshotHash": {"type": "string", "description": "可选；传入 run_close_checks 返回的 snapshotHash 校验一致性"},
                "limit": {"type": "integer", "minimum": 1, "description": "最多返回疑难笔数，默认 10，服务端上限 15"},
            },
            ["month"],
        ),
        handler=_inspect_reconciliation_exceptions,
    ),
    Tool(
        name="preview_accruals",
        description=(
            "预览本月常规待计提事项：在用固定资产折旧、无形资产摊销与月度工资表状态；"
            "若结账检查报 ASSET_CLOSURE（缺资产卡片或需跨期补提），请改用 preview_asset_actions。"
        ),
        parameters=_obj(
            {
                "month": {"type": "string", "description": "月份，格式 YYYY-MM", "pattern": MONTH_PATTERN},
                "snapshotHash": {"type": "string", "description": "可选；结账修复前应传最新快照哈希"},
            },
            ["month"],
        ),
        handler=_preview_accruals,
    ),
    Tool(
        name="preview_asset_actions",
        description=(
            "专用于 ASSET_CLOSURE 资产闭环预览：缺固定资产/无形资产卡片的原交易、待跨期补提折旧/摊销期间、"
            "以及不能处理的原因；常规单月折旧/摊销/工资计提请用 preview_accruals。"
        ),
        parameters=_obj(
            {
                "month": {"type": "string", "description": "月份，格式 YYYY-MM", "pattern": MONTH_PATTERN},
                "snapshotHash": {"type": "string", "description": "可选；结账修复前应传最新快照哈希"},
            },
            ["month"],
        ),
        handler=_preview_asset_actions,
    ),
    Tool(
        name="propose_match",
        description=(
            "基于当前结账快照发起单笔银行流水↔账目的待确认对账草稿；"
            "若同时有多笔流水匹配、分类或薪酬核销，优先改用 propose_closing_bundle 一次打包避免快照过期。"
            "必须原样传 snapshotHash、findingId 和 list_unmatched 返回的权威 ID；"
            "创建后仍未匹配、未入账，用户确认后才执行。"
        ),
        parameters=_obj(
            {
                "statement_id": {"type": "string", "description": "银行流水 ID"},
                "entry_ids": {"type": "array", "items": {"type": "string"}, "description": "要匹配的账目 ID 列表"},
                "month": {"type": "string", "description": "结账月份 YYYY-MM", "pattern": MONTH_PATTERN},
                "snapshotHash": {"type": "string", "description": "run_close_checks 返回的 snapshotHash"},
                "findingId": {"type": "string", "description": "run_close_checks 返回的 findingId"},
                "note": {"type": "string", "description": "给用户的说明，可选"},
            },
            ["statement_id", "entry_ids", "month", "snapshotHash", "findingId"],
        ),
        handler=_propose_match,
    ),
    Tool(
        name="propose_accrual",
        description=(
            "基于当前结账快照发起本月常规计提确认草稿（kind=depreciation / amortization / salary）；"
            "若涉及缺资产卡片建卡或跨期补提（ASSET_CLOSURE），请改用 propose_asset_closure。"
            "必须传 snapshotHash 和 findingId；用户确认后才执行，当前不会生成任何凭证。"
        ),
        parameters=_obj(
            {
                "kind": {"type": "string", "enum": ["depreciation", "amortization", "salary"]},
                "month": {"type": "string", "description": "月份，格式 YYYY-MM", "pattern": MONTH_PATTERN},
                "snapshotHash": {"type": "string", "description": "run_close_checks 返回的 snapshotHash"},
                "findingId": {"type": "string", "description": "对应计提问题的 findingId"},
                "note": {"type": "string", "description": "给用户的说明，可选"},
            },
            ["kind", "month", "snapshotHash", "findingId"],
        ),
        handler=_propose_accrual,
    ),
    Tool(
        name="propose_asset_closure",
        description=(
            "基于当前结账快照发起 ASSET_CLOSURE 资产闭环确认草稿：缺卡建卡与跨期折旧/摊销补提；"
            "常规单月折旧/摊销/工资计提请用 propose_accrual。"
            "必须传 snapshotHash 和 ASSET_CLOSURE finding 的 findingId；"
            "只生成待确认动作，老板确认后才执行。"
        ),
        parameters=_obj(
            {
                "month": {"type": "string", "description": "月份，格式 YYYY-MM", "pattern": MONTH_PATTERN},
                "snapshotHash": {"type": "string", "description": "run_close_checks 返回的 snapshotHash"},
                "findingId": {"type": "string", "description": "资产/折旧/摊销问题的 findingId"},
                "note": {"type": "string", "description": "给老板的说明，可选"},
            },
            ["month", "snapshotHash", "findingId"],
        ),
        handler=_propose_asset_closure,
    ),
    Tool(
        name="generate_close_report",
        description="生成指定月份的结账检查报告（markdown）：五项检查结果 + 票流账差异 + 计提状态 + 下一步建议。",
        parameters=_obj({"month": {"type": "string", "description": "月份，格式 YYYY-MM", "pattern": MONTH_PATTERN}}, ["month"]),
        handler=_generate_close_report,
    ),
    Tool(
        name="get_filing_deadlines",
        description="查询未来征期（默认 45 天内）：税种、期间、截止日、剩余天数。用户问'什么时候报税/该报什么'时调用。",
        parameters=_obj({"upcoming_days": {"type": "integer", "description": "向前看的天数，默认 45"}}),
        handler=_get_filing_deadlines,
    ),
    Tool(
        name="search_tax_policy",
        description=(
            "检索税务政策（官方白名单：税务总局/财政部/国务院/国家法律法规数据库，服务端强制，无法绕过）。"
            "仅两个用途：核对「政策要点卡」之外的税务口径；临期政策查延续公告。"
            "query 只传政策关键词（税种/主题/优惠名/年份，如'设备器具 一次性扣除 2027 延续'），"
            "严禁包含公司名、金额、人名等经营信息。include_content=true 时结果附带网页正文（默认关闭省 token）。"
            "ok=false（disabled/timeout/empty/rate_limited 等）时按'未核实'处理：明确告知用户并给自查入口，禁止编造。"
        ),
        parameters=_obj(
            {
                "query": {"type": "string", "description": "政策关键词，多个用空格分隔；禁止公司名/金额/人名等经营信息"},
                "include_content": {"type": "boolean", "description": "可选，true 时结果附带网页正文；默认 false"},
            },
            ["query"],
        ),
        handler=_search_tax_policy,
    ),
    Tool(
        name="generate_filing_package",
        description=(
            "生成申报作业包：增值税申报表逐字段草稿、企业所得税预缴估算、账↔票↔流水三方核对、"
            "优惠勾选建议、申报事项清单。period 形如 2026-Q3（小规模季报）或 2026-09。"
        ),
        parameters=_obj({"period": {"type": "string", "description": "期间，YYYY-Qn（如 2026-Q3）或 YYYY-MM", "pattern": PERIOD_PATTERN}}, ["period"]),
        handler=_generate_filing_package,
    ),
    Tool(
        name="get_company_profile",
        description="读取本公司画像（行业、纳税人身份、常用分类习惯、往来单位名单、在职员工名单）。",
        parameters=_obj({}),
        handler=_get_company_profile,
    ),
    Tool(
        name="update_company_profile",
        description=(
            "更新公司画像（长期记忆，用户说'以后XX都记YY'时调用）。"
            "merchant_category 形如 {\"UU跑腿\": \"交通费\"}；industry/ taxpayer_type / notes 可选。"
        ),
        parameters=_obj(
            {
                "industry": {"type": "string", "description": "行业描述，可选"},
                "taxpayer_type": {"type": "string", "enum": ["small_scale", "general"], "description": "纳税人身份，可选"},
                "merchant_category": {"type": "object", "description": "商家→分类映射，可选"},
                "notes": {"type": "string", "description": "其他要记住的偏好，可选"},
            }
        ),
        handler=_update_company_profile,
    ),
    Tool(
        name="propose_voucher",
        description=(
            "创建单笔记账凭证草稿（不会直接入账，用户确认后才生效）；"
            "连续 2 笔及以上优先合并调用 propose_vouchers，银行流水请用 propose_statement_vouchers。"
            "direction=income/expense/owner_transfer；amount 为正数；"
            "category 使用系统常用分类（如 交通费、办公费、餐饮费、咨询服务收入 等）；"
            "occur_date 为业务发生日期 YYYY-MM-DD。信息不齐时先问用户，不要猜。"
        ),
        parameters=_obj(
            {
                "direction": {"type": "string", "enum": ["income", "expense", "owner_transfer"]},
                "amount": {"type": "number", "description": "金额（元），正数", "exclusiveMinimum": 0},
                "title": {"type": "string", "description": "事项摘要，如'打车去客户处'"},
                "category": {
                    "type": "string",
                    "description": "费用/收入一级分类（如：交通费、餐饮费、办公费、通讯费、差旅费、咨询服务收入、技术服务收入）。不确定时可先调用 get_company_profile 读取公司分类习惯",
                },
                "occur_date": {"type": "string", "description": "业务发生日期 YYYY-MM-DD，可选", "pattern": DATE_PATTERN},
                "payer": _PAYER_SCHEMA,
                "merchant": {"type": "string", "description": "对方商户/单位，可选"},
                "partner_id": {"type": "string", "description": "往来单位档案 ID，可选"},
                "department_id": {"type": "string", "description": "部门档案 ID，可选"},
                "project_id": {"type": "string", "description": "项目档案 ID，可选"},
                "employee_id": {"type": "string", "description": "职员档案 ID，可选"},
                "note": {"type": "string", "description": "给用户的备注说明，可选"},
                "evidence": {"type": "string", "description": "用户原话中与该笔相关的关键信息，可选"},
                "source_image_index": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "本次用户消息中作为记账依据的图片序号（从 0 开始）；仅从图片记账时传",
                },
            },
            ["direction", "amount", "title", "category"],
        ),
        handler=_propose_voucher,
    ),
    Tool(
        name="propose_manual_voucher",
        description=(
            "创建受控的手工调账 / 科目重分类凭证草稿（等待用户确认后才入账）。"
            "仅用于科目对科目重分类、更正期初或历史导入错挂科目、资产或往来内部对转（如 借 1012002 / 贷 1122-支付宝账户）。"
            "普通日常收支请用 propose_voucher，银行流水记账请用 propose_statement_vouchers。"
            "调用前须先用 search_books / list_auxiliary_items 查准末级科目编码与往来单位档案；"
            "服务端会校验借贷平衡、启用末级科目、禁止 3103/3104 及禁止完全自抵消。"
        ),
        parameters=_obj(
            {
                "title": {"type": "string", "description": "凭证摘要，如'重分类期初支付宝应收至支付宝待结算'"},
                "occur_date": {
                    "type": "string",
                    "description": "记账日期 YYYY-MM-DD（应与业务发生/发现日期一致；默认当天）",
                    "pattern": DATE_PATTERN,
                },
                "reason": {"type": "string", "description": "调账原因，如'原期初导入科目误挂1122，重分类至1012002'"},
                "lines": {
                    "type": "array",
                    "minItems": 2,
                    "description": "借贷分录行（至少一借一贷，借贷合计必须相等）",
                    "items": _obj(
                        {
                            "direction": {
                                "type": "string",
                                "enum": ["debit", "credit"],
                                "description": "debit=借方，credit=贷方",
                            },
                            "account_code": {"type": "string", "description": "启用中的末级会计科目编码，如 1012002 / 1122"},
                            "amount": {"type": "number", "exclusiveMinimum": 0, "description": "正数金额"},
                            "partner_id": {"type": "string", "description": "往来单位档案 ID（往来科目推荐传入）"},
                            "partner_name": {"type": "string", "description": "往来单位名称（未传 partner_id 时按名称精确匹配）"},
                            "department_id": {"type": "string", "description": "部门档案 ID，可选"},
                            "project_id": {"type": "string", "description": "项目档案 ID，可选"},
                            "employee_id": {"type": "string", "description": "职员档案 ID，可选"},
                            "bank_account_id": {"type": "string", "description": "银行账户 ID，可选"},
                        },
                        ["direction", "account_code", "amount"],
                    ),
                },
                "note": {"type": "string", "description": "给用户的白话解释（如对利润/税务无影响），可选"},
            },
            ["title", "reason", "lines"],
        ),
        handler=_propose_manual_voucher,
    ),
    Tool(
        name="propose_vouchers",
        description=(
            "批量创建用户口述或单据识别出的多条记账清单（一张清单，用户一次性确认；可逐行排除或修改分类）。"
            "仅适用于用户明确说出的业务；禁止用于银行流水。银行流水必须使用 propose_statement_vouchers，"
            "否则金额和日期可能被改写。"
            "每个元素字段与 propose_voucher 相同。信息不齐或没把握的行不要混进来，"
            "先单独向用户确认后再补一份草稿。"
        ),
        parameters=_obj(
            {
                "proposals": {
                    "type": "array",
                    "description": "草稿列表，每项含 direction/amount/title/category 等字段",
                    "items": _VOUCHER_PROPOSAL_SCHEMA,
                },
                "note": {"type": "string", "description": "给用户的整体备注，可选"},
            },
            ["proposals"],
        ),
        handler=_propose_vouchers,
    ),
    Tool(
        name="propose_statement_vouchers",
        description=(
            "按未匹配银行流水创建待确认记账清单。每个元素只需传 statementId 和有效 category；"
            "金额、收支方向、日期、摘要和对方均由服务端从银行流水原始记录读取，模型不得也不能改写。"
            "创建后仍只是待确认动作，尚未生成凭证、尚未入账；用户确认后才生成凭证并同步匹配流水。"
            "凡准备处理 list_unmatched 中的流水，必须使用本工具。用于结账修复时必须同时传 "
            "month、snapshotHash、findingId；日常流水记账可省略这三个字段。"
        ),
        parameters=_obj(
            {
                "proposals": {
                    "type": "array",
                    "description": "银行流水分类列表，每项含 statementId/category，可选 note",
                    "items": _STATEMENT_VOUCHER_PROPOSAL_SCHEMA,
                },
                "month": {"type": "string", "description": "结账修复时必填，YYYY-MM", "pattern": MONTH_PATTERN},
                "snapshotHash": {"type": "string", "description": "结账修复时必填，run_close_checks 返回的快照哈希"},
                "findingId": {"type": "string", "description": "结账修复时必填，对应流水问题的 findingId"},
                "note": {"type": "string", "description": "给用户的整体备注，可选"},
            },
            ["proposals"],
        ),
        handler=_propose_statement_vouchers,
    ),
    Tool(
        name="propose_closing_bundle",
        description=(
            "把老板拍板后的多笔不同类型结账修复动作（流水匹配、带客商/预收池改挂的流水分类、"
            "漏计提薪酬补提发放、员工工资分笔/合并核销）打包成一张分节待确认卡片。"
            "创建期做确定性预检，用户点一次确认后按同一张账期快照一次性执行，避免连续确认导致快照过期。"
        ),
        parameters=_obj(
            {
                "month": {"type": "string", "description": "结账月份 YYYY-MM", "pattern": MONTH_PATTERN},
                "snapshotHash": {"type": "string", "description": "inspect_reconciliation_exceptions 或 run_close_checks 返回的 snapshotHash"},
                "findingId": {"type": "string", "description": "对应的结账问题 findingId"},
                "note": {"type": "string", "description": "本次修复包的整体白话说明"},
                "operations": {
                    "type": "array",
                    "description": "待打包执行的修复操作列表（同一 statementId 在包内不可重复）",
                    "items": _obj(
                        {
                            "op": {
                                "type": "string",
                                "enum": [
                                    "match_statement",
                                    "classify_statement_with_partner",
                                    "payroll_supplement_and_pay",
                                    "payroll_settle_record",
                                ],
                                "description": (
                                    "操作类型：match_statement=流水与已有凭证匹配；"
                                    "classify_statement_with_partner=流水新建分类凭证（支持改挂客商/跨客商预收池冲抵）；"
                                    "payroll_supplement_and_pay=员工漏计提薪酬补提并发放；"
                                    "payroll_settle_record=按员工工资记录分笔/多笔合并核销"
                                ),
                            },
                            "statementId": {
                                "type": "string",
                                "description": "权威银行流水 ID（payroll_settle_record 多笔合并时可改用 statementIds）",
                            },
                            "statementIds": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "仅 payroll_settle_record 合并多笔流水核销同一员工工资时使用",
                            },
                            "entryIds": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "op=match_statement 时必填：要匹配的账目/发票 ID 列表",
                            },
                            "category": {
                                "type": "string",
                                "description": "op=classify_statement_with_partner 时必填：有效系统分类（如 收回客户欠款、预收账款、往来款 等）",
                            },
                            "partnerId": {
                                "type": "string",
                                "description": "op=classify_statement_with_partner 时可选：明确挂账的往来客商 ID（用于第三方代付改挂客商）",
                            },
                            "offsetPartnerId": {
                                "type": "string",
                                "description": "op=classify_statement_with_partner 时可选：跨客商公共预收/预付池冲抵客商 ID（如广州合利宝）",
                            },
                            "accountCode": {
                                "type": "string",
                                "description": "op=classify_statement_with_partner 时可选：显式指定末级科目编码",
                            },
                            "employeeName": {
                                "type": "string",
                                "description": "op=payroll_supplement_and_pay 时必填：花名册在职员工姓名",
                            },
                            "salaryMonth": {
                                "type": "string",
                                "pattern": MONTH_PATTERN,
                                "description": "op=payroll_settle_record 时必填：工资表归属月 YYYY-MM",
                            },
                            "recordId": {
                                "type": "string",
                                "description": "op=payroll_settle_record 时必填：员工工资记录 ID",
                            },
                            "reason": {
                                "type": "string",
                                "description": "给老板展示的本行白话依据（例如：按你的确认，广联达通 2 万冲抵 11 月发票应收）",
                            },
                        },
                        ["op", "reason"],
                    ),
                },
            },
            ["month", "snapshotHash", "findingId", "operations"],
        ),
        handler=_propose_closing_bundle,
    ),
    Tool(
        name="propose_company_setup",
        description=(
            "发起新公司从零建账或从其他代账/软件转入的主体建账确认卡（老板在卡片上核对/补填并确认后生效；"
            "若当前为演示账套会自动新建正式账套并切换）。"
            "onboarding_type=new（从零开始记账：公司成立早但以前没记过账也选这个）或 migration（接续旧账，从其他代账或财务软件转入）；"
            "start_date 为开始记账月份，统一用该月 1 日 YYYY-MM-01（默认当月 1 日；不要用营业执照成立日期代替；代账转入取交接起账月 1 日）；"
            "incorporation_date 为营业执照成立日期，成立早于开始记账月份时务必填写，否则期初损益累计会少算月份。"
        ),
        parameters=_obj(
            {
                "onboarding_type": {
                    "type": "string",
                    "enum": ["new", "migration"],
                    "description": "new=从零开始记账（公司成立早但以前没记过账也选这个），migration=接续旧账/从其他代账或旧账转入",
                },
                "name": {"type": "string", "description": "公司/主体全称"},
                "tax_id": {"type": "string", "description": "18 位统一社会信用代码，可选（不确定可留空让老板在卡片补填）"},
                "company_type": {
                    "type": "string",
                    "enum": ["有限责任公司", "个人独资企业", "个体工商户"],
                    "description": "主体类型，默认 有限责任公司",
                },
                "taxpayer_type": {
                    "type": "string",
                    "enum": ["小规模纳税人", "一般纳税人"],
                    "description": "纳税人身份，默认 小规模纳税人",
                },
                "start_date": {
                    "type": "string",
                    "description": "开始记账月份（该月 1 日，YYYY-MM-01），可选（默认当月 1 日；不要用营业执照成立日期代替）",
                    "pattern": DATE_PATTERN,
                },
                "incorporation_date": {
                    "type": "string",
                    "description": "营业执照成立日期 YYYY-MM-DD，可选；成立早于启用时用于期初损益累计起点",
                    "pattern": DATE_PATTERN,
                },
                "industry": {"type": "string", "description": "所属行业，可选"},
                "vat_filing_cycle": {
                    "type": "string",
                    "enum": ["quarter", "month"],
                    "description": "增值税申报周期：quarter=按季（小规模默认），month=按月",
                },
                "note": {"type": "string", "description": "给老板的建账提示，可选"},
            },
            ["onboarding_type", "name"],
        ),
        handler=_propose_company_setup,
    ),
]

TOOLS_BY_NAME: Dict[str, Tool] = {t.name: t for t in TOOLS}
TOOL_SCHEMAS: List[Dict[str, Any]] = [t.openai_schema() for t in TOOLS]

# 产品内 AI 与 MCP 共用同一组结账检查/修复草稿工具。最终锁账没有注册为工具，
# 仍只能由登录用户在 /closing-wizard 发起。
PRODUCT_AGENT_DISABLED_TOOLS = frozenset()
PRODUCT_AGENT_TOOL_SCHEMAS: List[Dict[str, Any]] = [
    schema
    for schema in TOOL_SCHEMAS
    if schema["function"]["name"] not in PRODUCT_AGENT_DISABLED_TOOLS
]


async def execute_tool(name: str, arguments: Dict[str, Any], ctx: ToolContext) -> Any:
    tool = TOOLS_BY_NAME.get(name)
    if tool is None:
        raise ValueError(f"unknown tool: {name}")
    return await tool.handler(ctx, **_enforce_schema(arguments, tool.parameters or {}))


def _enforce_schema(value: Any, schema: Dict[str, Any], path: str = "参数") -> Any:
    """按 JSON Schema 子集在服务端强制校验（required/未知字段/pattern/enum/type/有限性/下界）。

    schema 会随 tools/list 广播给客户端，但 FastMCP 不在服务端执行校验：
    不守约的客户端（或乱传参的 AI）会把脏参数直接打进 handler——枚举、负金额、
    非法月份、日历不存在的日期都会变成待确认草稿（2026-10-25 对抗测试实测）。
    MCP 与产品内 agent loop 均经 execute_tool，一处强制全部受益。
    """
    if "properties" in schema or schema.get("type") == "object":
        if not isinstance(value, dict):
            raise ValueError(f"{path} 应为对象")
        props = schema.get("properties") or {}
        for key in schema.get("required") or []:
            if value.get(key) is None:
                raise ValueError(f"{path} 缺少必填字段: {key}")
        cleaned: Dict[str, Any] = {}
        for key, item in value.items():
            spec = props.get(key)
            if spec is None:
                # 未声明字段：按 JSON Schema 惯例忽略，绝不透传给 handler
                continue
            cleaned[key] = _enforce_schema(item, spec, f"{path}.{key}") if item is not None else item
        return cleaned
    if schema.get("type") == "array":
        if not isinstance(value, list):
            raise ValueError(f"{path} 应为数组")
        items_spec = schema.get("items")
        if not items_spec:
            return value
        return [_enforce_schema(v, items_spec, f"{path}[{i}]") for i, v in enumerate(value)]
    if value is None:
        return value
    stype = schema.get("type")
    if stype == "string":
        if not isinstance(value, str):
            raise ValueError(f"{path} 应为字符串，收到 {type(value).__name__}")
        pattern = schema.get("pattern")
        if pattern and not re.fullmatch(pattern, value):
            raise ValueError(f"{path} 格式不符（应为 {pattern}）：{value!r}")
    elif stype == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"{path} 必须是有限数字，收到 {value!r}")
        minimum = schema.get("exclusiveMinimum")
        if minimum is not None and value <= minimum:
            raise ValueError(f"{path} 必须大于 {minimum}，收到 {value!r}")
        min_inc = schema.get("minimum")
        if min_inc is not None and value < min_inc:
            raise ValueError(f"{path} 不能小于 {min_inc}，收到 {value!r}")
    elif stype == "integer":
        is_int = isinstance(value, int) and not isinstance(value, bool)
        if not is_int and not (isinstance(value, float) and value.is_integer()):
            raise ValueError(f"{path} 应为整数，收到 {value!r}")
    elif stype == "boolean":
        if not isinstance(value, bool):
            raise ValueError(f"{path} 应为布尔值，收到 {type(value).__name__}")
    if schema.get("enum") and value not in schema["enum"]:
        raise ValueError(f"{path} 只能取 {'/'.join(str(x) for x in schema['enum'])}，收到 {value!r}")
    return value
