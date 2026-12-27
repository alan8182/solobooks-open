# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""月度 CFO 深度经营诊断服务：确定性 5 维事实包 + 结构化 AI 报告 + 数据指纹缓存。"""
from __future__ import annotations

import asyncio
import calendar
import hashlib
import json
import logging
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.errors import AccountingError
from core.money import ZERO, money, money_text
from db.models import CfoMonthlyReport
from db.session import session_scope
from services import company_entity_service
from services.accounting_core_service import (
    ensure_tenant,
    period_close_checks,
    posted_entries_for_reports,
)
from services.aging_service import query_ap_aging, query_ar_aging
from services.auxiliary_ledger_service import query_auxiliary_balances
from services.cash_forecast_service import calculate_cash_forecast
from services.cfo_boss_view_service import build_cfo_boss_view
from services.cit_adjustment_service import build_cit_adjustments
from services.diagnosis_prompts import CFO_DIAGNOSIS_PROMPT
from services.invoice_tracking import has_compliant_expense_document
from services.llm import chat_text_json
from services.tax_filing_export_service import build_statement_data
from services.tax_rules import sanitize_risk_tags
from services.todo_service import list_todos
from services.variance_attribution_service import get_business_attribution
from services.vat_filing_service import build_small_scale_vat_assist
from services.vat_service import UnsupportedTaxpayerType, get_vat_config_from_session

logger = logging.getLogger(__name__)

ALLOWED_ROUTES = {
    "/todo",
    "/tax-filing",
    "/reports",
    "/closing-wizard",
    "/ledger",
    "/salary",
    "/copilot",
}

DEFAULT_DISCLAIMER = (
    "以上分析基于本月已过账账务数据生成，仅供经营复盘参考，"
    "具体涉税决策请以税务机关规定及专业财税人员意见为准。"
)

# CFO 简报后台 AI 升级：POST 立即返回确定性简报，LLM 在后台按指纹去重升级缓存。
_CFO_LLM_MAX_TOKENS = 1600
_CFO_LLM_TIMEOUT_S = 45
_AI_UPGRADE_TASKS: dict[tuple[str, str, str], asyncio.Task[None]] = {}

# 固定/刚性成本识别关键词（用于估算固定开支占比与盈亏平衡线）
_FIXED_COST_KEYWORDS = (
    "工资", "薪酬", "人力", "社保", "公积金",
    "房租", "租金", "物业", "水电", "宽带",
    "折旧", "摊销", "软件", "订阅", "云服务", "服务器", "代账", "顾问",
)

_NON_PNL_EXPENSE_CATEGORIES = {
    "原材料采购", "商品采购", "固定资产", "设备采购", "无形资产", "预付账款",
}
_ASSET_DEBIT_PREFIXES = ("14", "16", "17", "1123", "160")
# 天然无需发票即可税前扣除/合规入账的成本费用（工资表、社保单、银行回单、完税证明、折旧表等）
_INVOICE_EXEMPT_KEYWORDS = (
    "工资", "薪酬", "人力", "奖金", "社保", "公积金", "五险一金", "残保金",
    "手续费", "利息", "汇兑", "折旧", "摊销",
    "税金", "附加", "印花税", "所得税", "滞纳金", "罚款",
)
_INVOICE_EXEMPT_DEBIT_PREFIXES = ("5403", "5603", "5801")
_INVOICE_EXEMPT_CREDIT_PREFIXES = ("2211", "1602", "1702", "2221")

# 现金流量表收付分项：仅用于老板一页纸展示“实收/实付现金”，口径与现金流量表一致
_CASH_INFLOW_COMPONENTS = (
    "sales_cash",
    "other_operating_in",
    "investment_in",
    "investment_income",
    "asset_disposal_cash",
    "borrow_cash",
    "capital_cash",
)
_CASH_OUTFLOW_COMPONENTS = (
    "purchase_cash",
    "salary_cash",
    "tax_cash",
    "other_operating_out",
    "investment_out",
    "fixed_asset_cash",
    "repay_borrow_cash",
    "interest_cash",
    "profit_distribution_cash",
)


def _fmt_cny(val: Decimal | float | int | str | None, *, signed: bool = False, decimals: int = 2) -> str:
    """统一人民币格式：负号/正号一律在 ¥ 之前，带千分位（如 -¥995.01 / +¥8,297.03）。"""
    amt = money(val or ZERO)
    abs_text = f"{abs(amt):,.0f}" if decimals == 0 else f"{abs(amt):,.2f}"
    if amt < ZERO:
        return f"-¥{abs_text}"
    if signed and amt > ZERO:
        return f"+¥{abs_text}"
    return f"¥{abs_text}"


def _is_invoice_exempt_expense(entry: dict[str, Any]) -> bool:
    text = f"{entry.get('category') or ''} {entry.get('title') or ''} {entry.get('accountName') or ''}"
    if any(kw in text for kw in _INVOICE_EXEMPT_KEYWORDS):
        return True
    voucher = entry.get("voucherLines") or {}
    debit_codes = [str(line.get("accountCode") or "") for line in voucher.get("debit", []) or []]
    if debit_codes and all(code.startswith(_INVOICE_EXEMPT_DEBIT_PREFIXES) for code in debit_codes):
        return True
    credit_codes = [str(line.get("accountCode") or "") for line in voucher.get("credit", []) or []]
    if credit_codes and all(code.startswith(_INVOICE_EXEMPT_CREDIT_PREFIXES) for code in credit_codes):
        return True
    return False


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_month(month: str) -> tuple[int, int, date, date]:
    try:
        year_s, mon_s = str(month or "").strip().split("-", 1)
        year, mon = int(year_s), int(mon_s)
        start = date(year, mon, 1)
        end = date(year, mon, calendar.monthrange(year, mon)[1])
        return year, mon, start, end
    except (TypeError, ValueError) as exc:
        raise AccountingError("INVALID_PERIOD", "账期格式应为 YYYY-MM", 422) from exc


def _shift_month(year: int, mon: int, delta: int) -> str:
    total = year * 12 + (mon - 1) + delta
    y, m0 = divmod(total, 12)
    return f"{y:04d}-{m0 + 1:02d}"


def _quarter_of_month(year: int, mon: int) -> str:
    return f"{year}-Q{(mon - 1) // 3 + 1}"


def _is_pnl_expense(entry: dict[str, Any]) -> bool:
    if entry.get("direction") != "expense":
        return False
    if entry.get("isClosingTransfer") or entry.get("entryType") in ("opening", "closing"):
        return False
    category = str(entry.get("category") or "")
    if category in _NON_PNL_EXPENSE_CATEGORIES:
        return False
    voucher = entry.get("voucherLines") or {}
    debit_codes = [str(line.get("accountCode") or "") for line in voucher.get("debit", []) or []]
    if debit_codes and all(code.startswith(_ASSET_DEBIT_PREFIXES) for code in debit_codes):
        return False
    return True


def _is_fixed_cost_entry(entry: dict[str, Any]) -> bool:
    text = f"{entry.get('category') or ''} {entry.get('title') or ''} {entry.get('accountName') or ''}"
    return any(kw in text for kw in _FIXED_COST_KEYWORDS)


def _fmt_num(val: Decimal | float | int | str | None) -> float:
    return float(money(val or ZERO))


def _build_invoice_compliance(pnl_expense_entries: list[dict[str, Any]]) -> dict[str, Any]:
    """按权威凭证口径汇总费用合规率与缺票清单（财政非税票据不误判为待补发票）。"""
    invoice_required_entries = [e for e in pnl_expense_entries if not _is_invoice_exempt_expense(e)]
    with_document = [e for e in invoice_required_entries if has_compliant_expense_document(e)]
    missing_invoice_items = [
        {
            "title": str(e.get("title") or e.get("category") or "无票支出"),
            "category": str(e.get("category") or "日常费用"),
            "amount": _fmt_num(e.get("amount") or ZERO),
        }
        for e in sorted(
            (e for e in invoice_required_entries if not has_compliant_expense_document(e)),
            key=lambda x: money(x.get("amount") or ZERO),
            reverse=True,
        )[:3]
    ]
    return {
        "invoiceRequiredCount": len(invoice_required_entries),
        "invoiceExemptCount": len(pnl_expense_entries) - len(invoice_required_entries),
        "withInvoiceCount": len(with_document),
        "invoiceCompliancePct": (
            round(len(with_document) / len(invoice_required_entries) * 100, 1)
            if invoice_required_entries
            else 100.0
        ),
        "missingInvoiceItems": missing_invoice_items,
    }


def _json_safe(value: Any) -> Any:
    """事实包会进 LLM prompt 与 JSONB 缓存，递归消除 Decimal 等非 JSON 类型。"""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def _pct(num: Decimal, den: Decimal) -> float | None:
    if den == ZERO:
        return None
    return float(money((num / den) * Decimal("100")))


def _compute_fingerprint(
    company_id: str,
    month: str,
    period_status: str,
    snapshot_hash: str,
    entries: list[dict[str, Any]],
) -> str:
    """对当月及年内已过账凭证与关账状态生成稳定指纹，用于判断缓存是否过期。"""
    year_prefix = month[:4]
    relevant = [
        (
            str(e.get("id") or ""),
            str(e.get("occurDate") or ""),
            str(e.get("voucherStatus") or ""),
            money_text(money(e.get("amount") or ZERO)),
            str(e.get("billingStatus") or ""),
            str(e.get("updated_at") or e.get("updatedAt") or ""),
        )
        for e in entries
        if str(e.get("occurDate") or "").startswith(year_prefix)
    ]
    relevant.sort()
    payload = {
        "v": 2,
        "companyId": company_id,
        "month": month,
        "periodStatus": period_status,
        "snapshotHash": snapshot_hash,
        "entries": relevant,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


async def build_cfo_facts(
    session: AsyncSession,
    user_id: str,
    company_id: str,
    month: str,
) -> tuple[dict[str, Any], str]:
    """聚合 5 维权威账务事实包与数据指纹，任何单一子服务异常均优雅降级不阻断。"""
    year, mon, month_start, month_end = _parse_month(month)
    prev_month = _shift_month(year, mon, -1)
    prev2_month = _shift_month(year, mon, -2)
    quarter_label = _quarter_of_month(year, mon)

    await ensure_tenant(session, company_id, user_id)
    all_entries = await posted_entries_for_reports(session, company_id)
    month_entries = [
        e for e in all_entries
        if (e.get("occurDate") or "").startswith(month)
        and not e.get("isClosingTransfer")
        and e.get("entryType") != "opening"
    ]

    # ── 关账状态与快照哈希 ────────────────────────────────────────────────────
    period_status = "open"
    snapshot_hash = ""
    try:
        close_info = await period_close_checks(session, company_id, month)
        period_status = str(close_info.get("periodStatus") or close_info.get("status") or "open")
        snapshot_hash = str(close_info.get("snapshotHash") or "")
    except Exception:
        logger.debug("CFO 报告读取关账状态失败 company=%s month=%s", company_id, month)

    data_fingerprint = _compute_fingerprint(company_id, month, period_status, snapshot_hash, all_entries)

    # ── 维度 1：权威损益表 + 成本结构 + 环比/近三月对比 ───────────────────────
    company_name = ""
    statement_cur = None
    statement_prev = None
    cash_inflow: Decimal | None = None
    cash_outflow: Decimal | None = None
    other_receivable_balance: Decimal | None = None
    try:
        statement_cur = await build_statement_data(user_id, company_id, month, "month", session=session)
        company_name = statement_cur.company_name
    except Exception:
        logger.warning("build_statement_data 失败 company=%s month=%s", company_id, month, exc_info=True)

    try:
        statement_prev = await build_statement_data(user_id, company_id, prev_month, "month", session=session)
    except Exception:
        statement_prev = None

    if statement_cur is not None:
        cur_p = statement_cur.profit_current
        ytd_p = statement_cur.profit_ytd
        bal_c = statement_cur.balance_current
        cash_c = statement_cur.cash_current

        revenue = money(cur_p.get("revenue", ZERO))
        operating_cost = money(cur_p.get("cost", ZERO))
        tax_surcharge = money(cur_p.get("tax_surcharge", ZERO))
        sales_exp = money(cur_p.get("sales_expense", ZERO))
        mgmt_exp = money(cur_p.get("management_expense", ZERO))
        fin_exp = money(cur_p.get("finance_expense", ZERO))
        non_op_in = money(cur_p.get("non_operating_income", ZERO))
        non_op_out = money(cur_p.get("non_operating_expense", ZERO))
        income_tax = money(cur_p.get("income_tax", ZERO))
        net_profit = money(cur_p.get("net_profit", ZERO))
        total_expense = money(
            operating_cost + tax_surcharge + sales_exp + mgmt_exp + fin_exp + non_op_out + income_tax
        )
        ytd_revenue = money(ytd_p.get("revenue", ZERO))
        ytd_net_profit = money(ytd_p.get("net_profit", ZERO))
        ending_cash = money(bal_c.get("cash", ZERO))
        operating_cash_net = money(cash_c.get("operating_net", ZERO))
        net_cash_increase = money(cash_c.get("net_increase", ZERO))
        ar_balance = money(bal_c.get("accounts_receivable", ZERO))
        ap_balance = money(bal_c.get("accounts_payable", ZERO))
        other_payable_balance = money(bal_c.get("other_payable", ZERO))
        other_receivable_balance = money(bal_c.get("other_receivable", ZERO))
        cash_inflow = money(
            sum((money(cash_c.get(key, ZERO)) for key in _CASH_INFLOW_COMPONENTS), ZERO)
        )
        cash_outflow = money(
            sum((money(cash_c.get(key, ZERO)) for key in _CASH_OUTFLOW_COMPONENTS), ZERO)
        )
    else:
        revenue = sum((money(e.get("amount") or ZERO) for e in month_entries if e.get("direction") == "income"), ZERO)
        total_expense = sum((money(e.get("amount") or ZERO) for e in month_entries if _is_pnl_expense(e)), ZERO)
        net_profit = money(revenue - total_expense)
        operating_cost = ZERO
        ytd_revenue = revenue
        ytd_net_profit = net_profit
        ending_cash = ZERO
        operating_cash_net = ZERO
        net_cash_increase = ZERO
        ar_balance = ZERO
        ap_balance = ZERO
        other_payable_balance = ZERO

    prev_revenue = money(statement_prev.profit_current.get("revenue", ZERO)) if statement_prev else ZERO
    prev_net_profit = money(statement_prev.profit_current.get("net_profit", ZERO)) if statement_prev else ZERO

    # 费用明细拆分 + 固定 vs 变动成本估算
    pnl_expense_entries = [e for e in month_entries if _is_pnl_expense(e)]
    asset_purchase_amount = sum(
        (
            money(e.get("amount") or ZERO)
            for e in month_entries
            if e.get("direction") == "expense" and not _is_pnl_expense(e)
        ),
        ZERO,
    )
    fixed_cost = sum((money(e.get("amount") or ZERO) for e in pnl_expense_entries if _is_fixed_cost_entry(e)), ZERO)
    variable_cost = max(ZERO, money(total_expense - fixed_cost))
    # 盈亏平衡收入估算：固定成本 / (1 - 变动成本率)
    if revenue > ZERO and variable_cost < revenue:
        contrib_margin_ratio = (revenue - variable_cost) / revenue
        breakeven_revenue = money(fixed_cost / contrib_margin_ratio) if contrib_margin_ratio > ZERO else None
    elif fixed_cost > ZERO:
        breakeven_revenue = fixed_cost
    else:
        breakeven_revenue = ZERO

    expense_by_cat: dict[str, Decimal] = {}
    for e in pnl_expense_entries:
        cat = str(e.get("category") or "其他费用")
        expense_by_cat[cat] = money(expense_by_cat.get(cat, ZERO) + money(e.get("amount") or ZERO))
    top_expense_categories = [
        {
            "category": cat,
            "amount": _fmt_num(amt),
            "sharePct": _pct(amt, total_expense) or 0.0,
        }
        for cat, amt in sorted(expense_by_cat.items(), key=lambda kv: kv[1], reverse=True)[:5]
    ]

    # 近 3 个月平均收入/净利润（含本月）
    recent_months = [prev2_month, prev_month, month]
    recent_rev_list: list[Decimal] = []
    recent_prof_list: list[Decimal] = []
    for rm in recent_months:
        rm_entries = [
            e for e in all_entries
            if (e.get("occurDate") or "").startswith(rm)
            and not e.get("isClosingTransfer")
            and e.get("entryType") != "opening"
        ]
        if rm_entries or rm == month:
            r_inc = sum((money(e.get("amount") or ZERO) for e in rm_entries if e.get("direction") == "income"), ZERO)
            r_exp = sum((money(e.get("amount") or ZERO) for e in rm_entries if _is_pnl_expense(e)), ZERO)
            recent_rev_list.append(r_inc)
            recent_prof_list.append(money(r_inc - r_exp))
    avg3_revenue = money(sum(recent_rev_list, ZERO) / Decimal(len(recent_rev_list))) if recent_rev_list else ZERO
    avg3_profit = money(sum(recent_prof_list, ZERO) / Decimal(len(recent_prof_list))) if recent_prof_list else ZERO

    # ── 维度 2：波动归因 + 利现桥 + 期末往后 60 天现金流预测 ──────────────────
    attribution_data: dict[str, Any] = {}
    try:
        att = await get_business_attribution(company_id, month, compare_mode="mom")
        attribution_data = {
            "compareMonth": att.get("compareMonth"),
            "profitDelta": _fmt_num(att.get("profitDelta", ZERO)),
            "topIncomeDrivers": [
                {
                    "category": d.get("name") or d.get("category") or "未指定客户",
                    "baseAmount": _fmt_num(d.get("baseAmount", ZERO)),
                    "compareAmount": _fmt_num(d.get("compareAmount", ZERO)),
                    "delta": _fmt_num(d.get("deltaAmount") if d.get("deltaAmount") is not None else d.get("delta", ZERO)),
                    "tag": str(d.get("tag") or ""),
                }
                for d in (att.get("topIncomeDrivers") or [])[:3]
            ],
            "topExpenseDrivers": [
                {
                    "category": d.get("name") or d.get("category") or "其他费用",
                    "baseAmount": _fmt_num(d.get("baseAmount", ZERO)),
                    "compareAmount": _fmt_num(d.get("compareAmount", ZERO)),
                    "delta": _fmt_num(d.get("deltaAmount") if d.get("deltaAmount") is not None else d.get("delta", ZERO)),
                    "tag": str(d.get("tag") or ""),
                }
                for d in (att.get("topExpenseDrivers") or [])[:3]
            ],
            "anomalies": [
                {
                    "category": a.get("category") or a.get("title") or "异常支出",
                    "reason": a.get("reason") or "",
                    "amount": _fmt_num(a.get("amount") if a.get("amount") is not None else a.get("currentAmount", ZERO)),
                }
                for a in (att.get("anomalies") or [])[:3]
            ],
            "bridgeSteps": [
                {
                    "label": str(s.get("name") or s.get("label") or "调节项"),
                    "amount": _fmt_num(s.get("amount", ZERO)),
                    "type": str(s.get("type") or ""),
                    "explanation": str(s.get("note") or s.get("explanation") or ""),
                }
                for s in (att.get("bridgeSteps") or [])[:6]
            ],
            "netCashFlow": _fmt_num(att.get("netCashFlow", ZERO)),
            "profitToCashDiscrepancy": _fmt_num(att.get("profitToCashDiscrepancy", ZERO)),
            "plainSummary": str(att.get("plainSummary") or ""),
        }
    except Exception:
        logger.debug("CFO 报告归因分析读取失败 company=%s month=%s", company_id, month)

    cash_forecast_data: dict[str, Any] = {}
    try:
        # 固定以账期末（month_end）为基准往后推演 60 天，确保历史月报口径自洽不穿越
        fc = await calculate_cash_forecast(
            company_id,
            as_of=month_end.isoformat(),
            horizon_days=60,
            scenario="neutral",
        )
        cash_forecast_data = {
            "asOf": fc.get("asOf") or month_end.isoformat(),
            "horizonDays": int(fc.get("horizonDays") or 60),
            "currentCash": _fmt_num(fc.get("currentCash", ending_cash)),
            "endingCash60d": _fmt_num(fc.get("endingCash", ending_cash)),
            "minBalance60d": _fmt_num(fc.get("minBalance", ending_cash)),
            "minBalanceDate": fc.get("minBalanceDate") or "",
            "safetyThreshold": _fmt_num(fc.get("safetyThreshold", ZERO)),
            "runwayMonths": fc.get("runwayMonths"),
            "monthlyBurnRate": _fmt_num(fc.get("monthlyBurnRate", ZERO)),
            "isDeficitProjected": bool(fc.get("isDeficitProjected")),
            "deficitDate": fc.get("deficitDate") or "",
            "scenarioSummary": str(fc.get("scenarioSummary") or ""),
        }
    except Exception:
        logger.debug("CFO 报告现金预测读取失败 company=%s month=%s", company_id, month)

    # ── 维度 3：应收应付账龄 + 2241 老板/员工累计未报销垫付 ───────────────────
    def _overdue_from_aging_group(group: dict[str, Any]) -> Decimal:
        buckets = group.get("buckets")
        overdue_labels = {"31-60天", "61-90天", "91-120天", "120天以上"}
        if isinstance(buckets, list):
            return sum(
                (
                    money(b.get("total", ZERO))
                    for b in buckets
                    if isinstance(b, dict) and b.get("label") in overdue_labels
                ),
                ZERO,
            )
        if isinstance(buckets, dict):
            return sum((money(buckets.get(k, ZERO)) for k in overdue_labels), ZERO)
        return ZERO

    def _collect_overdue(aging_res: dict[str, Any], default_label: str) -> tuple[Decimal, list[dict[str, Any]]]:
        overdue_total = ZERO
        top_items: list[dict[str, Any]] = []
        all_groups = list(aging_res.get("groups") or [])
        if isinstance(aging_res.get("unassigned"), dict):
            all_groups.append(aging_res["unassigned"])
        for g in all_groups:
            over_30 = _overdue_from_aging_group(g)
            if over_30 > ZERO:
                overdue_total = money(overdue_total + over_30)
                top_items.append(
                    {
                        "name": g.get("partnerName") or g.get("name") or default_label,
                        "overdueAmount": _fmt_num(over_30),
                    }
                )
        top_items.sort(key=lambda x: x["overdueAmount"], reverse=True)
        return overdue_total, top_items

    def _collect_top_partners(aging_res: dict[str, Any], default_label: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        all_groups = list(aging_res.get("groups") or [])
        if isinstance(aging_res.get("unassigned"), dict):
            all_groups.append(aging_res["unassigned"])
        for g in all_groups:
            amt = money(g.get("total", ZERO))
            if amt > ZERO:
                items.append({
                    "name": g.get("partnerName") or g.get("name") or default_label,
                    "amount": _fmt_num(amt),
                })
        items.sort(key=lambda x: x["amount"], reverse=True)
        return items[:3]

    ar_aging_summary: dict[str, Any] = {
        "total": _fmt_num(ar_balance),
        "overdueTotal": 0.0,
        "topOverdue": [],
        "topCustomers": [],
    }
    ap_aging_summary: dict[str, Any] = {
        "total": _fmt_num(ap_balance),
        "overdueTotal": 0.0,
        "topOverdue": [],
        "topSuppliers": [],
    }
    try:
        ar_res = await query_ar_aging(company_id, as_of=month_end.isoformat(), group_by="partner")
        overdue_ar, top_ar = _collect_overdue(ar_res, "未指定客户")
        ar_aging_summary = {
            "total": _fmt_num(ar_res.get("total", ar_balance)),
            "overdueTotal": _fmt_num(overdue_ar),
            "topOverdue": top_ar[:3],
            "topCustomers": _collect_top_partners(ar_res, "未指定客户"),
        }
    except Exception:
        logger.debug("CFO 报告 AR 账龄读取失败 company=%s", company_id)

    try:
        ap_res = await query_ap_aging(company_id, as_of=month_end.isoformat(), group_by="partner")
        overdue_ap, top_ap = _collect_overdue(ap_res, "未指定供应商")
        ap_aging_summary = {
            "total": _fmt_num(ap_res.get("total", ap_balance)),
            "overdueTotal": _fmt_num(overdue_ap),
            "topOverdue": top_ap[:3],
            "topSuppliers": _collect_top_partners(ap_res, "未指定供应商"),
        }
    except Exception:
        logger.debug("CFO 报告 AP 账龄读取失败 company=%s", company_id)

    # 2241 累计未报销垫付款（贷方余额表示公司欠老板/员工，可免税打款报销）
    boss_month_entries = [
        e for e in month_entries
        if str(e.get("payer") or "") in ("boss_personal", "shareholder_personal")
    ]
    boss_month_amount = sum((money(e.get("amount") or ZERO) for e in boss_month_entries), ZERO)
    unreimbursed_advances_total = max(ZERO, other_payable_balance)
    advance_items: list[dict[str, Any]] = []
    try:
        aux_2241 = await query_auxiliary_balances(company_id, "partner", month, account_code="2241")
        credit_items: list[dict[str, Any]] = []
        for row in aux_2241.get("items") or []:
            if row.get("closingDirection") == "credit":
                amt = money(row.get("closingAbs") or ZERO)
                if amt > ZERO:
                    credit_items.append({"name": row.get("itemName") or "往来方", "amount": _fmt_num(amt)})
        credit_items.sort(key=lambda x: x["amount"], reverse=True)
        advance_items = credit_items[:4]
        if aux_2241.get("totalClosingDirection") == "credit":
            unreimbursed_advances_total = max(unreimbursed_advances_total, money(aux_2241.get("totalClosingAbs") or ZERO))
    except Exception:
        logger.debug("CFO 报告 2241 辅助核算余额读取失败 company=%s", company_id)

    # ── 维度 4：税务红线（小规模季度 30 万免税进度 + 所得税汇算调增 + 申报待办）──
    entries_up_to_month = [
        e for e in all_entries
        if str(e.get("occurDate") or "")[:10] <= month_end.isoformat()
    ]
    vat_summary: dict[str, Any] = {"applicable": False}
    try:
        vat_cfg = await get_vat_config_from_session(session, company_id)
        vat_q = build_small_scale_vat_assist(entries_up_to_month, quarter_label, "quarter", rate_value=vat_cfg.rate)
        q_sales = money(vat_q.get("totalSales", ZERO))
        q_threshold = money(vat_q.get("threshold", Decimal("300000")))
        q_used_pct = float(money((q_sales / q_threshold) * Decimal("100"))) if q_threshold > ZERO else 0.0
        q_remaining = max(ZERO, money(q_threshold - q_sales))
        vat_summary = {
            "applicable": True,
            "taxpayerType": "small_scale",
            "quarter": quarter_label,
            "quarterSales": _fmt_num(q_sales),
            "quarterThreshold": _fmt_num(q_threshold),
            "usedPct": round(q_used_pct, 1),
            "remainingQuota": _fmt_num(q_remaining),
            "isBelowThreshold": bool(vat_q.get("isBelowThreshold", True)),
            "specialInvoiceSales": _fmt_num(vat_q.get("specialInvoiceSales", ZERO)),
            "vatPayable": _fmt_num(vat_q.get("totalVatPayable", ZERO)),
            "vatExemption": _fmt_num(vat_q.get("vatExemption", ZERO)),
        }
    except UnsupportedTaxpayerType:
        vat_summary = {"applicable": True, "taxpayerType": "general"}
    except Exception:
        logger.debug("CFO 报告增值税测算失败 company=%s month=%s", company_id, month)

    entity_type = "ltd"
    income_tax_summary: dict[str, Any] = {}
    cit_adjustments_summary: dict[str, Any] = {
        "totalIncrease": 0.0,
        "itemCount": 0,
        "topItems": [],
    }
    try:
        entity_type = await company_entity_service.get_company_entity_type(company_id)
        year_entries = [
            e for e in all_entries
            if str(e.get("occurDate") or "")[:10] >= f"{year}-01-01"
            and str(e.get("occurDate") or "")[:10] <= month_end.isoformat()
        ]
        profit_dict = (
            statement_cur.profit_ytd
            if statement_cur is not None
            else {"revenue": ytd_revenue, "net_profit": ytd_net_profit, "total_profit": ytd_net_profit}
        )
        adj = build_cit_adjustments(
            year_entries,
            profit_dict,
            date(year, 1, 1),
            month_end,
            entity_type=entity_type,
        )
        cit_adjustments_summary = {
            "totalIncrease": _fmt_num(adj.get("totalIncrease", ZERO)),
            "totalDecrease": _fmt_num(adj.get("totalDecrease", ZERO)),
            "netAdjustment": _fmt_num(adj.get("netAdjustment", ZERO)),
            "itemCount": len(adj.get("items") or []),
            "topItems": [
                {
                    "label": str(item.get("label") or item.get("category") or "纳税调增项"),
                    "amount": _fmt_num(item.get("adjustmentAmount") or item.get("amount") or ZERO),
                    "reason": str(item.get("reason") or item.get("rule") or ""),
                }
                for item in (adj.get("items") or [])[:4]
            ],
        }
        if company_entity_service.pays_corporate_income_tax(entity_type):
            est_cit_ytd = money(max(ZERO, ytd_net_profit + money(adj.get("netAdjustment", ZERO))) * Decimal("0.05"))
            income_tax_summary = {
                "entityType": entity_type,
                "taxKind": "企业所得税（小微 5% 优惠测算）",
                "ytdTaxableEstimate": _fmt_num(max(ZERO, ytd_net_profit + money(adj.get("netAdjustment", ZERO)))),
                "ytdTaxEstimate": _fmt_num(est_cit_ytd),
            }
        else:
            from services import business_income_iit_service
            iit = await business_income_iit_service.build_prepayment_assist(user_id, company_id, month)
            income_tax_summary = {
                "entityType": entity_type,
                "taxKind": f"经营所得个人所得税（{iit.get('filingCycle') or '季'}报）",
                "ytdRevenue": _fmt_num(iit.get("revenue", ZERO)),
                "ytdTaxableEstimate": _fmt_num(iit.get("taxableIncome", ZERO)),
                "ytdTaxEstimate": _fmt_num(iit.get("tax", ZERO)),
                "halvingApplied": bool(iit.get("halvingApplied")),
            }
    except Exception:
        logger.debug("CFO 报告所得税与汇算调增读取失败 company=%s month=%s", company_id, month)

    # 发票合规率（仅以需索取发票的成本费用为分母，排除工资/社保/手续费/折旧等天然免票支出）
    invoice_compliance = _build_invoice_compliance(pnl_expense_entries)

    overdue_filings: list[dict[str, Any]] = []
    upcoming_filings: list[dict[str, Any]] = []
    pending_todo_count = 0
    try:
        todos = await list_todos(user_id, company_id)
        pending_todos = [t for t in todos if not t.get("done") and not t.get("dismissed")]
        pending_todo_count = len(pending_todos)
        today_str = date.today().isoformat()
        for t in pending_todos:
            if t.get("category") == "filing" or t.get("type") == "filing":
                dl = str(t.get("deadline") or "")
                item_info = {"title": str(t.get("title") or ""), "deadline": dl}
                if dl and dl < today_str:
                    overdue_filings.append(item_info)
                else:
                    upcoming_filings.append(item_info)
    except Exception:
        logger.debug("CFO 报告待办读取失败 company=%s", company_id)
    other_todo_count = max(0, pending_todo_count - len(overdue_filings) - len(upcoming_filings))

    # 安全免税报销额度：需先预留安全现金储备线，避免资金紧张时误导提现
    safety_reserve = money(cash_forecast_data.get("safetyThreshold") or ZERO)
    cash_surplus = max(ZERO, money(ending_cash - safety_reserve)) if ending_cash > ZERO else ZERO
    safe_reimbursement_headroom = min(cash_surplus, unreimbursed_advances_total)
    reimbursement_constrained = bool(
        unreimbursed_advances_total > ZERO and safe_reimbursement_headroom < unreimbursed_advances_total
    )

    risk_entries = [
        {
            "title": str(e.get("title") or ""),
            "category": str(e.get("category") or ""),
            "amount": _fmt_num(e.get("amount") or ZERO),
            "tags": sanitize_risk_tags(e.get("riskTags", [])),
        }
        for e in month_entries
        if sanitize_risk_tags(e.get("riskTags", []))
    ][:5]

    net_margin_pct = _pct(net_profit, revenue)
    mom_revenue_pct = _pct(money(revenue - prev_revenue), prev_revenue) if prev_revenue != ZERO else None
    mom_profit_delta = money(net_profit - prev_net_profit)

    facts: dict[str, Any] = {
        "month": month,
        "companyName": company_name,
        "periodStatus": period_status,
        "entryCount": len(month_entries),
        "profitStructure": {
            "revenue": _fmt_num(revenue),
            "totalExpense": _fmt_num(total_expense),
            "netProfit": _fmt_num(net_profit),
            "netMarginPct": net_margin_pct,
            "ytdRevenue": _fmt_num(ytd_revenue),
            "ytdNetProfit": _fmt_num(ytd_net_profit),
            "prevMonth": prev_month,
            "prevRevenue": _fmt_num(prev_revenue),
            "prevNetProfit": _fmt_num(prev_net_profit),
            "momRevenueChangePct": mom_revenue_pct,
            "momProfitDelta": _fmt_num(mom_profit_delta),
            "avg3mRevenue": _fmt_num(avg3_revenue),
            "avg3mNetProfit": _fmt_num(avg3_profit),
            "fixedCost": _fmt_num(fixed_cost),
            "variableCost": _fmt_num(variable_cost),
            "fixedCostRatioPct": _pct(fixed_cost, total_expense) or 0.0,
            "breakevenRevenue": _fmt_num(breakeven_revenue) if breakeven_revenue is not None else None,
            "assetPurchaseAmount": _fmt_num(asset_purchase_amount),
            "topExpenseCategories": top_expense_categories,
        },
        "attribution": attribution_data,
        "cashFlow": {
            "endingCash": _fmt_num(ending_cash),
            "operatingCashNet": _fmt_num(operating_cash_net),
            "netCashIncrease": _fmt_num(net_cash_increase),
            "cashInflow": _fmt_num(cash_inflow) if cash_inflow is not None else None,
            "cashOutflow": _fmt_num(cash_outflow) if cash_outflow is not None else None,
            "profitVsOperatingCashGap": _fmt_num(money(operating_cash_net - net_profit)),
            "forecast": cash_forecast_data,
        },
        "workingCapital": {
            "ar": ar_aging_summary,
            "ap": ap_aging_summary,
            "bossAdvancesThisMonthCount": len(boss_month_entries),
            "bossAdvancesThisMonthAmount": _fmt_num(boss_month_amount),
            "unreimbursedAdvancesTotal": _fmt_num(unreimbursed_advances_total),
            "safeTaxFreeReimbursementHeadroom": _fmt_num(safe_reimbursement_headroom),
            "reimbursementConstrainedByCash": reimbursement_constrained,
            "otherReceivableTotal": (
                _fmt_num(other_receivable_balance) if other_receivable_balance is not None else None
            ),
            "advanceTopItems": advance_items,
        },
        "taxAndCompliance": {
            "vat": vat_summary,
            "incomeTax": income_tax_summary,
            "citAdjustments": cit_adjustments_summary,
            "invoiceCompliancePct": invoice_compliance["invoiceCompliancePct"],
            "expenseCount": len(pnl_expense_entries),
            "invoiceRequiredCount": invoice_compliance["invoiceRequiredCount"],
            "invoiceExemptCount": invoice_compliance["invoiceExemptCount"],
            "withInvoiceCount": invoice_compliance["withInvoiceCount"],
            "missingInvoiceItems": invoice_compliance["missingInvoiceItems"],
            "overdueFilings": overdue_filings[:5],
            "upcomingFilings": upcoming_filings[:5],
            "otherTodoCount": other_todo_count,
            "pendingTodoCount": pending_todo_count,
            "riskEntries": risk_entries,
        },
    }
    return _json_safe(facts), data_fingerprint


def _build_fallback_report(facts: dict[str, Any]) -> dict[str, Any]:
    """基于权威事实包生成确定性简报骨架（同时作为 LLM 不可用时的兜底）。

    该骨架是 healthRating、keyMetrics、各板块 highlights、urgentActions 与
    disclaimer 的唯一权威来源；LLM 只允许覆盖 headline、executiveSummary、
    各板块 summary 和 actionPlan 等定性字段。
    """
    ps = facts["profitStructure"]
    cf = facts["cashFlow"]
    fc = cf.get("forecast") or {}
    att = facts.get("attribution") or {}
    wc = facts["workingCapital"]
    tc = facts["taxAndCompliance"]
    vat = tc.get("vat") or {}
    cit_adj = tc.get("citAdjustments") or {}
    overdue = tc.get("overdueFilings") or []
    upcoming = tc.get("upcomingFilings") or []

    rev = ps["revenue"]
    exp = ps["totalExpense"]
    prof = ps["netProfit"]
    margin = ps["netMarginPct"]
    ending_cash = cf["endingCash"]
    runway = fc.get("runwayMonths")
    is_deficit = bool(fc.get("isDeficitProjected"))
    cit_inc = cit_adj.get("totalIncrease", 0.0)
    ar_total = wc["ar"]["total"]
    ar_overdue = wc["ar"]["overdueTotal"]
    top_customers = wc["ar"].get("topCustomers") or []
    safe_reimb = wc.get("safeTaxFreeReimbursementHeadroom", 0.0)
    unreimb_total = wc.get("unreimbursedAdvancesTotal", 0.0)
    reimb_constrained = bool(wc.get("reimbursementConstrainedByCash"))

    if is_deficit or len(overdue) > 0:
        rating, label = "warning", "存在风险预警"
    elif prof < 0 or cit_inc > 500 or ar_overdue > 0:
        rating, label = "attention", "需重点关注"
    else:
        rating, label = "healthy", "经营稳健"

    if prof >= 0:
        headline = f"本月净赚 {_fmt_cny(prof)}，期末现金 {_fmt_cny(ending_cash)}"
    else:
        headline = f"本月净亏损 {_fmt_cny(abs(prof))}，期末现金 {_fmt_cny(ending_cash)}"

    exec_parts = [
        f"{facts['month']} 营业收入 {_fmt_cny(rev)}、费用 {_fmt_cny(exp)}，经营净现金流 {_fmt_cny(cf['operatingCashNet'])}。",
    ]
    if overdue:
        exec_parts.append(f"当前有 {len(overdue)} 项逾期申报待办，请优先处理以免产生滞纳金。")
    elif is_deficit:
        exec_parts.append(
            f"按期末账面往后 60 天测算，预计 {fc.get('deficitDate') or '近期'} 触及安全警戒线（{_fmt_cny(fc.get('safetyThreshold', 0))}），需优先盯紧现金回流与支出节奏。"
        )
    elif ar_total > max(rev, 1000.0):
        exec_parts.append(f"期末应收账款 {_fmt_cny(ar_total)} 已高于当月营收，建议加快回款以补充可用现金。")
    if cit_inc > 0:
        exec_parts.append(f"本年累计潜在汇算纳税调增 {_fmt_cny(cit_inc)}，建议年度汇算前补齐合规票据。")
    exec_summary = "".join(exec_parts)

    vat_val = f"{vat.get('usedPct', 0)}%" if vat.get("taxpayerType") == "small_scale" else "一般纳税人"
    vat_comment = (
        f"剩余免税额度 {_fmt_cny(vat.get('remainingQuota', 0), decimals=0)}"
        if vat.get("taxpayerType") == "small_scale"
        else "按销项减进项计税"
    )
    runway_val = f"{runway}个月" if runway is not None else _fmt_cny(ending_cash, decimals=0)
    inv_req_cnt = int(tc.get("invoiceRequiredCount") or 0)
    inv_comment = (
        f"需票支出合规率 {tc['invoiceCompliancePct']}%"
        if inv_req_cnt > 0
        else "本月支出均属免票合规项"
    )

    key_metrics = [
        {
            "label": "本月净利率",
            "value": f"{margin:.1f}%" if margin is not None else "—",
            "trend": "up" if prof > 0 else ("down" if prof < 0 else "stable"),
            "comment": f"净利润 {_fmt_cny(prof)}",
        },
        {
            "label": "现金跑道",
            "value": runway_val,
            "trend": "warning" if is_deficit else "stable",
            "comment": "期末往后60天触及警戒线" if is_deficit else f"期末现金 {_fmt_cny(ending_cash, decimals=0)}",
        },
        {
            "label": "季度免税进度",
            "value": vat_val,
            "trend": "warning" if vat.get("usedPct", 0) >= 85 else "stable",
            "comment": vat_comment,
        },
        {
            "label": "税务调增风险",
            "value": _fmt_cny(cit_inc, decimals=0),
            "trend": "warning" if cit_inc > 0 else "stable",
            "comment": inv_comment,
        },
    ]

    actions: list[dict[str, Any]] = []
    if overdue:
        actions.append({
            "priority": "P0",
            "title": f"处理 {len(overdue)} 项逾期税费申报",
            "detail": f"优先申报：{overdue[0]['title']}（截止 {overdue[0]['deadline']}）",
            "impact": "避免滞纳金与纳税信用降级",
            "route": "/tax-filing",
            "routeLabel": "去报税",
        })
    if is_deficit:
        deficit_detail = (
            f"基于 {fc.get('asOf') or facts['month']} 账面预测，60天内预计于 {fc.get('deficitDate') or '近期'} "
            f"低于警戒线 {_fmt_cny(fc.get('safetyThreshold', 0))}，最低水位 {_fmt_cny(fc.get('minBalance60d', ending_cash))}。"
        )
        actions.append({
            "priority": "P0",
            "title": "提前防范未来60天现金缺口",
            "detail": deficit_detail,
            "impact": "保障房租、发薪等刚性支出不断档",
            "route": "/reports",
            "routeLabel": "看现金预测",
        })
    if ar_overdue > 0 or (ar_total > rev and ar_total >= 1000.0):
        top_ar_hint = (
            f"重点跟进「{top_customers[0]['name']}」({_fmt_cny(top_customers[0]['amount'])})"
            if top_customers
            else "核对往来账龄并跟进回款节奏"
        )
        actions.append({
            "priority": "P1",
            "title": f"跟进 {_fmt_cny(ar_total, decimals=0)} 应收账款回款",
            "detail": f"期末应收余额 {_fmt_cny(ar_total)}（超30天 {_fmt_cny(ar_overdue)}），{top_ar_hint}。",
            "impact": f"回款到位可显著提升公户现金水位",
            "route": "/ledger",
            "routeLabel": "查往来",
        })
    if cit_inc > 0:
        top_cit = (cit_adj.get("topItems") or [])
        cit_hint = (
            f"主要来源：「{top_cit[0]['label']}」{_fmt_cny(top_cit[0]['amount'])}"
            if top_cit
            else "检查超 500 元无票支出与限额费用"
        )
        actions.append({
            "priority": "P1",
            "title": f"补齐票据降低 {_fmt_cny(cit_inc, decimals=0)} 调增",
            "detail": f"{cit_hint}，建议在年度汇算前补全合规发票。",
            "impact": f"可减少约 {_fmt_cny(cit_inc * 0.05, decimals=0)}—{_fmt_cny(cit_inc * 0.25, decimals=0)} 所得税风险",
            "route": "/todo",
            "routeLabel": "去处理",
        })
    breakeven = ps.get("breakevenRevenue")
    if prof < 0 and breakeven is not None and breakeven > rev:
        gap = breakeven - rev
        top_cats = ps.get("topExpenseCategories") or []
        top_cat_hint = f"最大支出为「{top_cats[0]['category']}」{_fmt_cny(top_cats[0]['amount'])}" if top_cats else ""
        actions.append({
            "priority": "P2",
            "title": f"补足 {_fmt_cny(gap, decimals=0)} 营收跨过盈亏线",
            "detail": f"本月距月度盈亏平衡线（{_fmt_cny(breakeven)}）还差 {_fmt_cny(gap)}，{top_cat_hint}。",
            "impact": "推动单月经营转正，缓解现金消耗",
            "route": "/reports",
            "routeLabel": "看报表",
        })
    if unreimb_total > 0 and not is_deficit and safe_reimb > 0:
        actions.append({
            "priority": "P2",
            "title": "按需安排老板垫付款免税报销",
            "detail": f"账面累计未报销垫付 {_fmt_cny(unreimb_total)}，扣除安全储备后可免税打款归还 {_fmt_cny(safe_reimb)}。",
            "impact": "厘清公私账务边界，安全合规提取资金",
            "route": "/ledger",
            "routeLabel": "查账本",
        })
    if not actions:
        actions.append({
            "priority": "P1",
            "title": "持续复盘营收与固定开支目标",
            "detail": f"本月固定开支约 {_fmt_cny(ps['fixedCost'])}，建议结合报表跟踪后续回款节奏。",
            "impact": "保持健康现金流与正向利润",
            "route": "/reports",
            "routeLabel": "看报表",
        })

    top_cats = ps.get("topExpenseCategories") or []
    profit_highlights: list[str] = []
    if top_cats:
        cat_desc = "、".join(
            f"「{c['category']}」{_fmt_cny(c['amount'])}（{c['sharePct']:.1f}%）"
            for c in top_cats[:2]
        )
        profit_highlights.append(f"主要支出项：{cat_desc}")
    if breakeven is not None and breakeven > 0:
        if rev >= breakeven:
            profit_highlights.append(f"本月营收已超月度盈亏平衡线（{_fmt_cny(breakeven)}）{_fmt_cny(rev - breakeven)}")
        else:
            profit_highlights.append(f"距月度盈亏平衡收入线（{_fmt_cny(breakeven)}）还差 {_fmt_cny(breakeven - rev)}")
    profit_highlights.append(f"本年累计营收 {_fmt_cny(ps['ytdRevenue'])}，累计净利润 {_fmt_cny(ps['ytdNetProfit'])}")

    forecast_as_of = fc.get("asOf") or facts["month"]
    cf_highlights: list[str] = []
    if fc.get("scenarioSummary"):
        cf_highlights.append(f"截至 {forecast_as_of} 往后 60 天 · {fc['scenarioSummary']}")
    else:
        cf_highlights.append(
            f"截至 {forecast_as_of} 往后 60 天预计最低现金水位 {_fmt_cny(fc.get('minBalance60d', ending_cash))}"
        )
    if att.get("plainSummary"):
        cf_highlights.append(att["plainSummary"])

    wc_highlights: list[str] = []
    if top_customers:
        cust_text = "、".join(f"「{c['name']}」{_fmt_cny(c['amount'])}" for c in top_customers[:2])
        wc_highlights.append(f"主要应收客户：{cust_text}")
    if unreimb_total > 0:
        if reimb_constrained:
            if safe_reimb > 0:
                wc_highlights.append(
                    f"扣除安全现金储备后，当前建议最多免税报销 {_fmt_cny(safe_reimb)}（账面累计垫付 {_fmt_cny(unreimb_total)}）"
                )
            else:
                wc_highlights.append(
                    f"账面累计垫付 {_fmt_cny(unreimb_total)}，但当前现金接近安全储备线，建议待回款充裕后再安排免税报销"
                )
        else:
            wc_highlights.append(f"扣除安全储备后，公户可免税打款报销额度 {_fmt_cny(safe_reimb)}")
    else:
        wc_highlights.append("当前无累计未报销老板/员工垫付款，公私账务清晰")

    tax_highlights: list[str] = []
    top_cit_items = cit_adj.get("topItems") or []
    if top_cit_items:
        cit_text = "、".join(f"「{it['label']}」{_fmt_cny(it['amount'])}" for it in top_cit_items[:2])
        tax_highlights.append(f"潜在调增构成：{cit_text}")
    exempt_cnt = int(tc.get("invoiceExemptCount") or 0)
    if inv_req_cnt > 0:
        exempt_suffix = f"（另有 {exempt_cnt} 笔工资/社保/手续费等免票支出）" if exempt_cnt > 0 else ""
        tax_highlights.append(
            f"需票支出合规率 {tc['invoiceCompliancePct']}%（{tc['withInvoiceCount']}/{inv_req_cnt} 笔）{exempt_suffix}"
        )
    else:
        tax_highlights.append(f"本月 {exempt_cnt} 笔费用均属工资/社保/手续费等免票合规项")
    missing_items = tc.get("missingInvoiceItems") or []
    if missing_items:
        miss_text = "、".join(f"「{m['title']}」{_fmt_cny(m['amount'])}" for m in missing_items[:2])
        tax_highlights.append(f"待补发票大额项：{miss_text}")
    other_cnt = int(tc.get("otherTodoCount") or 0)
    tax_highlights.append(
        f"当前实时待办：逾期申报 {len(overdue)} 项、临近申报 {len(upcoming)} 项、其他业务待办 {other_cnt} 项"
    )

    mom_diff = rev - ps["prevRevenue"]
    return {
        "healthRating": rating,
        "healthLabel": label,
        "headline": headline,
        "executiveSummary": exec_summary,
        "diagnosis": exec_summary,
        "keyMetrics": key_metrics,
        "profitAnalysis": {
            "summary": (
                f"本月收入 {_fmt_cny(rev)}（较上月 {_fmt_cny(mom_diff, signed=True)}），"
                f"费用 {_fmt_cny(exp)}（固定开支占比 {ps['fixedCostRatioPct']:.1f}%），净利润 {_fmt_cny(prof)}。"
            ),
            "highlights": profit_highlights,
        },
        "cashFlowInsight": {
            "summary": (
                f"期末货币资金 {_fmt_cny(ending_cash)}，本月经营净现金流 {_fmt_cny(cf['operatingCashNet'])}，"
                f"与账面净利润差额 {_fmt_cny(cf['profitVsOperatingCashGap'], signed=True)}。"
            ),
            "highlights": cf_highlights[:2],
        },
        "workingCapitalAndAdvances": {
            "summary": (
                f"期末应收 {_fmt_cny(ar_total)}（超30天 {_fmt_cny(ar_overdue)}），"
                f"应付 {_fmt_cny(wc['ap']['total'])}，累计未报销垫付 {_fmt_cny(unreimb_total)}。"
            ),
            "highlights": wc_highlights[:3],
        },
        "taxAndCompliance": {
            "summary": (
                f"截至期末本季累计销售额 {_fmt_cny(vat.get('quarterSales', 0))}（30万免税额度已用 {vat.get('usedPct', 0)}%），"
                f"潜在纳税调增 {_fmt_cny(cit_inc)}。"
                if vat.get("taxpayerType") == "small_scale"
                else f"本年累计潜在纳税调增 {_fmt_cny(cit_inc)}，需票支出合规率 {tc['invoiceCompliancePct']}%。"
            ),
            "highlights": tax_highlights[:3],
        },
        "actionPlan": actions[:3],
        "urgentActions": [a["title"] for a in actions[:3]],
        "disclaimer": DEFAULT_DISCLAIMER,
    }


_QUALITATIVE_SECTION_KEYS = (
    "profitAnalysis",
    "cashFlowInsight",
    "workingCapitalAndAdvances",
    "taxAndCompliance",
)


def _extract_section_summary(raw_value: Any) -> str:
    """兼容新版定性字符串与旧缓存 {summary, highlights} 对象。"""
    if isinstance(raw_value, str):
        return raw_value.strip()
    if isinstance(raw_value, dict):
        return str(raw_value.get("summary") or "").strip()
    return ""


def _has_qualitative_content(raw: Any) -> bool:
    if not isinstance(raw, dict):
        return False
    if str(raw.get("headline") or "").strip():
        return True
    if str(raw.get("executiveSummary") or raw.get("diagnosis") or "").strip():
        return True
    return any(_extract_section_summary(raw.get(key)) for key in _QUALITATIVE_SECTION_KEYS)


def _normalize_report(raw: Any, facts: dict[str, Any]) -> dict[str, Any]:
    """确定性骨架 + LLM 定性增强，保证前后端字段结构 100% 稳定。

    数字相关字段（评级、KPI、各板块 highlights、免责声明）永远来自事实包骨架；
    LLM 只覆盖 headline、executiveSummary、各板块 summary 和 actionPlan。
    """
    skeleton = _build_fallback_report(facts)
    if not isinstance(raw, dict):
        return skeleton

    headline = str(raw.get("headline") or "").strip() or skeleton["headline"]
    exec_summary = (
        str(raw.get("executiveSummary") or raw.get("diagnosis") or "").strip()
        or skeleton["executiveSummary"]
    )

    sections: dict[str, dict[str, Any]] = {}
    for key in _QUALITATIVE_SECTION_KEYS:
        summary = _extract_section_summary(raw.get(key)) or skeleton[key]["summary"]
        sections[key] = {
            "summary": summary,
            "highlights": list(skeleton[key]["highlights"]),
        }

    raw_actions = raw.get("actionPlan")
    action_plan: list[dict[str, Any]] = []
    if isinstance(raw_actions, list):
        for a in raw_actions[:4]:
            if isinstance(a, dict) and a.get("title"):
                priority = str(a.get("priority") or "P1").strip().upper()
                if priority not in ("P0", "P1", "P2"):
                    priority = "P1"
                route = str(a.get("route") or "/todo").strip()
                if route not in ALLOWED_ROUTES:
                    route = "/todo"
                action_plan.append({
                    "priority": priority,
                    "title": str(a.get("title")).strip(),
                    "detail": str(a.get("detail") or "").strip(),
                    "impact": str(a.get("impact") or "").strip(),
                    "route": route,
                    "routeLabel": str(a.get("routeLabel") or "去查看").strip(),
                })
    if not action_plan:
        action_plan = skeleton["actionPlan"]

    return {
        "healthRating": skeleton["healthRating"],
        "healthLabel": skeleton["healthLabel"],
        "headline": headline,
        "executiveSummary": exec_summary,
        "diagnosis": exec_summary,
        "keyMetrics": skeleton["keyMetrics"],
        "profitAnalysis": sections["profitAnalysis"],
        "cashFlowInsight": sections["cashFlowInsight"],
        "workingCapitalAndAdvances": sections["workingCapitalAndAdvances"],
        "taxAndCompliance": sections["taxAndCompliance"],
        "actionPlan": action_plan,
        "urgentActions": [a["title"] for a in action_plan[:3]],
        "disclaimer": skeleton["disclaimer"],
    }


def _attach_meta(
    report: dict[str, Any],
    *,
    month: str,
    facts: dict[str, Any],
    data_fingerprint: str,
    generated_at: str,
    cached: bool,
    is_stale: bool,
    source: str,
    ai_pending: bool = False,
) -> dict[str, Any]:
    return {
        **report,
        "month": month,
        "facts": facts,
        "dataFingerprint": data_fingerprint,
        "generatedAt": generated_at,
        "cached": cached,
        "isStale": is_stale,
        "source": source,
        "aiPending": ai_pending,
        # 派生展示视图只在读取/导出时附加，不写入 cfo_monthly_reports.report_json
        "bossView": build_cfo_boss_view(report, facts),
    }


async def _load_persisted(
    session: AsyncSession,
    company_id: str,
    month: str,
) -> CfoMonthlyReport | None:
    try:
        return (
            await session.execute(
                select(CfoMonthlyReport).where(
                    CfoMonthlyReport.company_id == company_id,
                    CfoMonthlyReport.period_month == month,
                )
            )
        ).scalar_one_or_none()
    except Exception:
        # 迁移尚未执行时不阻塞主流程
        logger.debug("读取 cfo_monthly_reports 失败，降级无缓存 company=%s month=%s", company_id, month)
        return None


async def _persist_report(
    session: AsyncSession,
    *,
    company_id: str,
    month: str,
    user_id: str,
    data_fingerprint: str,
    report: dict[str, Any],
    facts: dict[str, Any],
    source: str,
    now: datetime,
    expected_fingerprint: str | None = None,
) -> None:
    existing = await _load_persisted(session, company_id, month)
    if (
        expected_fingerprint is not None
        and existing is not None
        and existing.data_fingerprint != expected_fingerprint
    ):
        # 后台 AI 结果只能覆盖同一账务快照，绝不回写覆盖更新后的确定性/新报告
        return
    if existing is not None:
        existing.data_fingerprint = data_fingerprint
        existing.report_json = report
        existing.facts_json = facts
        existing.source = source
        existing.generated_by = user_id
        existing.generated_at = now
        existing.updated_at = now
    else:
        session.add(
            CfoMonthlyReport(
                company_id=company_id,
                period_month=month,
                data_fingerprint=data_fingerprint,
                report_json=report,
                facts_json=facts,
                source=source,
                generated_by=user_id,
                generated_at=now,
                updated_at=now,
            )
        )
    await session.commit()


async def _save_persisted(
    session: AsyncSession,
    *,
    company_id: str,
    month: str,
    user_id: str,
    data_fingerprint: str,
    report: dict[str, Any],
    facts: dict[str, Any],
    source: str,
) -> str:
    now = datetime.now(timezone.utc)
    try:
        if session.get_bind().dialect.name == "sqlite":
            # SQLite WAL：请求 session 可能停在旧读快照，直接升级写事务会立即报
            # database is locked（SQLITE_BUSY_SNAPSHOT）。缓存是独立副作用，改用
            # 新 session 从新快照写入；PostgreSQL 仍复用请求事务。
            async with session_scope() as cache_session:
                await _persist_report(
                    cache_session,
                    company_id=company_id,
                    month=month,
                    user_id=user_id,
                    data_fingerprint=data_fingerprint,
                    report=report,
                    facts=facts,
                    source=source,
                    now=now,
                )
        else:
            await _persist_report(
                session,
                company_id=company_id,
                month=month,
                user_id=user_id,
                data_fingerprint=data_fingerprint,
                report=report,
                facts=facts,
                source=source,
                now=now,
            )
    except Exception:
        logger.warning("持久化 cfo_monthly_reports 失败 company=%s month=%s", company_id, month, exc_info=True)
        if session.get_bind().dialect.name != "sqlite":
            await session.rollback()
    return now.isoformat()


def _ai_upgrade_key(company_id: str, month: str, data_fingerprint: str) -> tuple[str, str, str]:
    return (company_id, month, data_fingerprint)


def _ai_upgrade_pending(company_id: str, month: str, data_fingerprint: str) -> bool:
    if not data_fingerprint:
        return False
    task = _AI_UPGRADE_TASKS.get(_ai_upgrade_key(company_id, month, data_fingerprint))
    return task is not None and not task.done()


def _generate_llm_report_sync(
    facts: dict[str, Any],
    *,
    month: str,
    user_id: str,
    company_id: str,
) -> dict[str, Any] | None:
    """同步调用 LLM 生成结构化简报；失败或返回无效时返回 None，由调用方保留确定性简报。"""
    user_message = (
        f"请基于以下 {month} 已核对权威账务事实包，生成结构化《月度 CFO 经营诊断简报》JSON：\n\n"
        + json.dumps(facts, ensure_ascii=False, separators=(",", ":"))
    )
    try:
        raw_result = chat_text_json(
            CFO_DIAGNOSIS_PROMPT,
            user_message,
            max_tokens=_CFO_LLM_MAX_TOKENS,
            retry_on_parse=True,
            # 后台升级不阻塞首屏：单次超时 45s、关闭 SDK 自动重试、解析失败最多重试 1 次；
            # 即使失败也保留已返回的确定性事实简报，用户无需等待。
            timeout=_CFO_LLM_TIMEOUT_S,
            max_retries=1,
            sdk_max_retries=0,
            scene="report",
            user_id=user_id,
            company_id=company_id,
        )
    except AccountingError as exc:
        logger.warning("AI 财务官深度诊断因业务限制跳过 month=%s: %s", month, exc)
        return None
    except Exception:
        logger.exception("AI 财务官深度诊断调用失败，保留确定性事实简报 month=%s", month)
        return None

    # 若 LLM 返回非结构化结果或定性字段全部缺失，保留确定性简报而非冒充 llm
    if not _has_qualitative_content(raw_result):
        logger.warning("AI 财务官深度诊断返回缺少定性内容，保留确定性事实简报 month=%s", month)
        return None
    return _normalize_report(raw_result, facts)


async def _upgrade_cfo_report_async(
    *,
    company_id: str,
    month: str,
    user_id: str,
    facts: dict[str, Any],
    data_fingerprint: str,
) -> None:
    try:
        normalized = await asyncio.to_thread(
            _generate_llm_report_sync,
            facts,
            month=month,
            user_id=user_id,
            company_id=company_id,
        )
        if normalized is None:
            return
        async with session_scope() as session:
            existing = await _load_persisted(session, company_id, month)
            if existing is not None and existing.data_fingerprint != data_fingerprint:
                logger.info(
                    "CFO 报告后台 AI 升级丢弃：账务指纹已变化 company=%s month=%s",
                    company_id,
                    month,
                )
                return
            await _persist_report(
                session,
                company_id=company_id,
                month=month,
                user_id=user_id,
                data_fingerprint=data_fingerprint,
                report=normalized,
                facts=facts,
                source="llm",
                now=datetime.now(timezone.utc),
                expected_fingerprint=data_fingerprint,
            )
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("CFO 报告后台 AI 升级失败，保留确定性事实简报 company=%s month=%s", company_id, month)


def _schedule_ai_upgrade(
    *,
    company_id: str,
    month: str,
    user_id: str,
    facts: dict[str, Any],
    data_fingerprint: str,
) -> bool:
    """调度后台 AI 升级（按公司+账期+账务指纹去重）；返回当前是否处于生成中。"""
    key = _ai_upgrade_key(company_id, month, data_fingerprint)
    existing = _AI_UPGRADE_TASKS.get(key)
    if existing is not None and not existing.done():
        return True
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.warning("无运行中的事件循环，跳过 CFO 报告后台 AI 升级 company=%s month=%s", company_id, month)
        return False
    task = loop.create_task(
        _upgrade_cfo_report_async(
            company_id=company_id,
            month=month,
            user_id=user_id,
            facts=facts,
            data_fingerprint=data_fingerprint,
        )
    )
    _AI_UPGRADE_TASKS[key] = task

    def _cleanup(done: asyncio.Task[None]) -> None:
        if _AI_UPGRADE_TASKS.get(key) is done:
            _AI_UPGRADE_TASKS.pop(key, None)

    task.add_done_callback(_cleanup)
    return True


async def get_cached_cfo_report(
    session: AsyncSession,
    user_id: str,
    company_id: str,
    month: str,
    *,
    check_stale: bool = True,
) -> dict[str, Any] | None:
    """只读查询已缓存的月度 CFO 报告（绝不触发 LLM）。

    check_stale=False 用于轻量轮询：直接读缓存快照与后台 AI 升级状态，跳过指纹重算，
    避免每 2 秒轮询一次都重跑 build_cfo_facts。
    """
    _parse_month(month)
    row = await _load_persisted(session, company_id, month)
    if row is None or not isinstance(row.report_json, dict) or not row.report_json:
        return None

    snapshot_facts = row.facts_json if isinstance(row.facts_json, dict) and row.facts_json else None
    current_fp = row.data_fingerprint or ""
    if check_stale or not snapshot_facts:
        facts, current_fp = await build_cfo_facts(session, user_id, company_id, month)
        is_stale = bool(row.data_fingerprint and row.data_fingerprint != current_fp)
        if snapshot_facts is None:
            snapshot_facts = facts
    else:
        is_stale = False

    # 缓存命中时优先使用报告生成时配对的 facts 快照，避免“旧文案 + 新图表数据”打架
    normalized = _normalize_report(row.report_json, snapshot_facts)
    gen_at = row.generated_at.isoformat() if isinstance(row.generated_at, datetime) else str(row.generated_at or _now_iso())
    stored_fp = row.data_fingerprint or current_fp
    return _attach_meta(
        normalized,
        month=month,
        facts=snapshot_facts,
        data_fingerprint=stored_fp,
        generated_at=gen_at,
        cached=True,
        is_stale=is_stale,
        source=str(row.source or "llm"),
        ai_pending=_ai_upgrade_pending(company_id, month, stored_fp),
    )


async def generate_cfo_report(
    session: AsyncSession,
    user_id: str,
    company_id: str,
    month: str,
    *,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """生成或命中缓存的月度 CFO 报告。

    快速优先：接口先立即返回并持久化确定性事实简报，LLM 深度解读在后台按
    账务指纹异步生成；前端通过轻量 GET 轮询替换为最终 AI 报告。
    """
    _parse_month(month)
    facts, current_fp = await build_cfo_facts(session, user_id, company_id, month)

    if not force_refresh:
        row = await _load_persisted(session, company_id, month)
        if row is not None and isinstance(row.report_json, dict) and row.report_json:
            if row.data_fingerprint == current_fp:
                gen_at = (
                    row.generated_at.isoformat()
                    if isinstance(row.generated_at, datetime)
                    else str(row.generated_at or _now_iso())
                )
                snapshot_facts = row.facts_json if isinstance(row.facts_json, dict) and row.facts_json else facts
                source = str(row.source or "llm")
                if source == "llm":
                    ai_pending = False
                else:
                    ai_pending = _schedule_ai_upgrade(
                        company_id=company_id,
                        month=month,
                        user_id=user_id,
                        facts=snapshot_facts,
                        data_fingerprint=current_fp,
                    )
                return _attach_meta(
                    _normalize_report(row.report_json, snapshot_facts),
                    month=month,
                    facts=snapshot_facts,
                    data_fingerprint=current_fp,
                    generated_at=gen_at,
                    cached=True,
                    is_stale=False,
                    source=source,
                    ai_pending=ai_pending,
                )

    deterministic = _build_fallback_report(facts)
    generated_at = await _save_persisted(
        session,
        company_id=company_id,
        month=month,
        user_id=user_id,
        data_fingerprint=current_fp,
        report=deterministic,
        facts=facts,
        source="deterministic_fallback",
    )
    ai_pending = _schedule_ai_upgrade(
        company_id=company_id,
        month=month,
        user_id=user_id,
        facts=facts,
        data_fingerprint=current_fp,
    )
    return _attach_meta(
        deterministic,
        month=month,
        facts=facts,
        data_fingerprint=current_fp,
        generated_at=generated_at,
        cached=False,
        is_stale=False,
        source="deterministic_fallback",
        ai_pending=ai_pending,
    )
