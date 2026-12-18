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
from services.cit_adjustment_service import build_cit_adjustments
from services.diagnosis_prompts import CFO_DIAGNOSIS_PROMPT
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
        "v": 1,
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

    # ── 维度 2：波动归因 + 利现桥 + 60 天现金流预测 ──────────────────────────
    attribution_data: dict[str, Any] = {}
    try:
        att = await get_business_attribution(company_id, month, compare_mode="mom")
        attribution_data = {
            "compareMonth": att.get("compareMonth"),
            "profitDelta": _fmt_num(att.get("profitDelta", ZERO)),
            "topIncomeDrivers": [
                {
                    "category": d.get("category"),
                    "baseAmount": _fmt_num(d.get("baseAmount", ZERO)),
                    "compareAmount": _fmt_num(d.get("compareAmount", ZERO)),
                    "delta": _fmt_num(d.get("delta", ZERO)),
                }
                for d in (att.get("topIncomeDrivers") or [])[:3]
            ],
            "topExpenseDrivers": [
                {
                    "category": d.get("category"),
                    "baseAmount": _fmt_num(d.get("baseAmount", ZERO)),
                    "compareAmount": _fmt_num(d.get("compareAmount", ZERO)),
                    "delta": _fmt_num(d.get("delta", ZERO)),
                }
                for d in (att.get("topExpenseDrivers") or [])[:3]
            ],
            "anomalies": [
                {
                    "category": a.get("category"),
                    "reason": a.get("reason"),
                    "amount": _fmt_num(a.get("currentAmount", ZERO)),
                }
                for a in (att.get("anomalies") or [])[:3]
            ],
            "bridgeSteps": [
                {
                    "label": s.get("label"),
                    "amount": _fmt_num(s.get("amount", ZERO)),
                    "explanation": s.get("explanation", ""),
                }
                for s in (att.get("bridgeSteps") or [])[:6]
            ],
            "profitToCashDiscrepancy": _fmt_num(att.get("profitToCashDiscrepancy", ZERO)),
            "plainSummary": str(att.get("plainSummary") or ""),
        }
    except Exception:
        logger.debug("CFO 报告归因分析读取失败 company=%s month=%s", company_id, month)

    cash_forecast_data: dict[str, Any] = {}
    try:
        fc = await calculate_cash_forecast(company_id, as_of="", horizon_days=60, scenario="neutral")
        cash_forecast_data = {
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

    ar_aging_summary: dict[str, Any] = {"total": _fmt_num(ar_balance), "overdueTotal": 0.0, "topOverdue": []}
    ap_aging_summary: dict[str, Any] = {"total": _fmt_num(ap_balance), "overdueTotal": 0.0, "topOverdue": []}
    try:
        ar_res = await query_ar_aging(company_id, as_of=month_end.isoformat(), group_by="partner")
        overdue_ar, top_ar = _collect_overdue(ar_res, "未指定客户")
        ar_aging_summary = {
            "total": _fmt_num(ar_res.get("total", ar_balance)),
            "overdueTotal": _fmt_num(overdue_ar),
            "topOverdue": top_ar[:3],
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
    vat_summary: dict[str, Any] = {"applicable": False}
    try:
        vat_cfg = await get_vat_config_from_session(session, company_id)
        vat_q = build_small_scale_vat_assist(all_entries, quarter_label, "quarter", rate_value=vat_cfg.rate)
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

    # 发票合规率与待办（特别是逾期申报、缺票）
    with_invoice = sum(
        1 for e in pnl_expense_entries
        if e.get("billingStatus") in ("has_invoice", "has_receipt") or bool(e.get("invoiceNumber"))
    )
    invoice_compliance_pct = round(with_invoice / len(pnl_expense_entries) * 100, 1) if pnl_expense_entries else 100.0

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
            "profitVsOperatingCashGap": _fmt_num(money(operating_cash_net - net_profit)),
            "forecast": cash_forecast_data,
        },
        "workingCapital": {
            "ar": ar_aging_summary,
            "ap": ap_aging_summary,
            "bossAdvancesThisMonthCount": len(boss_month_entries),
            "bossAdvancesThisMonthAmount": _fmt_num(boss_month_amount),
            "unreimbursedAdvancesTotal": _fmt_num(unreimbursed_advances_total),
            "safeTaxFreeReimbursementHeadroom": _fmt_num(min(ending_cash, unreimbursed_advances_total)) if ending_cash > ZERO else 0.0,
            "advanceTopItems": advance_items,
        },
        "taxAndCompliance": {
            "vat": vat_summary,
            "incomeTax": income_tax_summary,
            "citAdjustments": cit_adjustments_summary,
            "invoiceCompliancePct": invoice_compliance_pct,
            "expenseCount": len(pnl_expense_entries),
            "withInvoiceCount": with_invoice,
            "overdueFilings": overdue_filings[:5],
            "upcomingFilings": upcoming_filings[:5],
            "pendingTodoCount": pending_todo_count,
            "riskEntries": risk_entries,
        },
    }
    return _json_safe(facts), data_fingerprint


def _build_fallback_report(facts: dict[str, Any]) -> dict[str, Any]:
    """当 LLM 不可用或解析异常时，基于确定性事实包生成可用的结构化简报。"""
    ps = facts["profitStructure"]
    cf = facts["cashFlow"]
    fc = cf.get("forecast") or {}
    wc = facts["workingCapital"]
    tc = facts["taxAndCompliance"]
    vat = tc.get("vat") or {}
    cit_adj = tc.get("citAdjustments") or {}
    overdue = tc.get("overdueFilings") or []

    rev = ps["revenue"]
    exp = ps["totalExpense"]
    prof = ps["netProfit"]
    margin = ps["netMarginPct"]
    ending_cash = cf["endingCash"]
    runway = fc.get("runwayMonths")
    is_deficit = bool(fc.get("isDeficitProjected"))
    cit_inc = cit_adj.get("totalIncrease", 0.0)

    if is_deficit or len(overdue) > 0:
        rating, label = "warning", "存在风险预警"
    elif prof < 0 or cit_inc > 500 or wc["ar"]["overdueTotal"] > 0:
        rating, label = "attention", "需重点关注"
    else:
        rating, label = "healthy", "经营稳健"

    if prof >= 0:
        headline = f"本月净赚 ¥{prof:,.2f}，期末现金 ¥{ending_cash:,.2f}"
    else:
        headline = f"本月净亏损 ¥{abs(prof):,.2f}，期末现金 ¥{ending_cash:,.2f}"

    exec_parts = [
        f"{facts['month']} 营业收入 ¥{rev:,.2f}、费用 ¥{exp:,.2f}，实现净利润 ¥{prof:,.2f}。",
        f"期末可用货币资金 ¥{ending_cash:,.2f}，经营净现金流 ¥{cf['operatingCashNet']:,.2f}。",
    ]
    if overdue:
        exec_parts.append(f"当前有 {len(overdue)} 项逾期申报待办，请优先处理以免产生滞纳金。")
    elif cit_inc > 0:
        exec_parts.append(f"本年累计检测到潜在汇算纳税调增 ¥{cit_inc:,.2f}，建议尽快补齐合规票据。")
    exec_summary = "".join(exec_parts)

    vat_val = f"{vat.get('usedPct', 0)}%" if vat.get("taxpayerType") == "small_scale" else "一般纳税人"
    vat_comment = (
        f"剩余免税额度 ¥{vat.get('remainingQuota', 0):,.0f}"
        if vat.get("taxpayerType") == "small_scale"
        else "按销项减进项计税"
    )
    runway_val = f"{runway}个月" if runway is not None else f"¥{ending_cash:,.0f}"

    key_metrics = [
        {
            "label": "本月净利率",
            "value": f"{margin:.1f}%" if margin is not None else "—",
            "trend": "up" if prof > 0 else ("down" if prof < 0 else "stable"),
            "comment": f"净利润 ¥{prof:,.2f}",
        },
        {
            "label": "现金安全垫",
            "value": runway_val,
            "trend": "warning" if is_deficit else "stable",
            "comment": "预计60天内触及警戒线" if is_deficit else f"期末现金 ¥{ending_cash:,.0f}",
        },
        {
            "label": "季度免税进度",
            "value": vat_val,
            "trend": "warning" if vat.get("usedPct", 0) >= 85 else "stable",
            "comment": vat_comment,
        },
        {
            "label": "税务调增风险",
            "value": f"¥{cit_inc:,.0f}",
            "trend": "warning" if cit_inc > 0 else "stable",
            "comment": f"发票合规率 {tc['invoiceCompliancePct']}%",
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
    if cit_inc > 0:
        actions.append({
            "priority": "P1",
            "title": f"补齐票据降低 ¥{cit_inc:,.0f} 调增",
            "detail": "检查超 500 元无票支出与限额费用，在年度汇算前补全合规发票。",
            "impact": f"可减少约 ¥{cit_inc * 0.05:,.0f}—¥{cit_inc * 0.25:,.0f} 所得税风险",
            "route": "/todo",
            "routeLabel": "去处理",
        })
    if wc["unreimbursedAdvancesTotal"] > 0:
        actions.append({
            "priority": "P2",
            "title": "按需安排老板垫付款免税报销",
            "detail": f"账面累计未报销垫付 ¥{wc['unreimbursedAdvancesTotal']:,.2f}，公户可免税打款归还。",
            "impact": "厘清公私账务边界，安全合规提取资金",
            "route": "/ledger",
            "routeLabel": "查账本",
        })
    if not actions:
        actions.append({
            "priority": "P1",
            "title": "复盘下月营收与固定开支目标",
            "detail": f"本月固定开支约 ¥{ps['fixedCost']:,.2f}，建议结合报表跟踪下月回款节奏。",
            "impact": "保持健康现金流与正向利润",
            "route": "/reports",
            "routeLabel": "看报表",
        })

    top_cats = ps.get("topExpenseCategories") or []
    profit_highlights = [
        f"固定开支约 ¥{ps['fixedCost']:,.2f}（占总费用 {ps['fixedCostRatioPct']:.1f}%），变动成本 ¥{ps['variableCost']:,.2f}",
    ]
    if top_cats:
        profit_highlights.append(
            f"最大支出项为「{top_cats[0]['category']}」¥{top_cats[0]['amount']:,.2f}（占比 {top_cats[0]['sharePct']:.1f}%）"
        )
    if ps.get("breakevenRevenue") is not None:
        profit_highlights.append(f"估算月度盈亏平衡收入线约 ¥{ps['breakevenRevenue']:,.2f}")

    return {
        "healthRating": rating,
        "healthLabel": label,
        "headline": headline,
        "executiveSummary": exec_summary,
        "diagnosis": exec_summary,
        "keyMetrics": key_metrics,
        "profitAnalysis": {
            "summary": f"本月收入 ¥{rev:,.2f}（较上月变动 ¥{rev - ps['prevRevenue']:+,.2f}），净利润 ¥{prof:,.2f}，本年累计净利润 ¥{ps['ytdNetProfit']:,.2f}。",
            "highlights": profit_highlights,
        },
        "cashFlowInsight": {
            "summary": f"期末货币资金 ¥{ending_cash:,.2f}，本月经营净现金流 ¥{cf['operatingCashNet']:,.2f}，与账面净利润差额 ¥{cf['profitVsOperatingCashGap']:+,.2f}。",
            "highlights": [
                fc.get("scenarioSummary") or f"未来 60 天预计最低现金水位 ¥{fc.get('minBalance60d', ending_cash):,.2f}",
            ],
        },
        "workingCapitalAndAdvances": {
            "summary": f"期末应收 ¥{wc['ar']['total']:,.2f}（超30天 ¥{wc['ar']['overdueTotal']:,.2f}），应付 ¥{wc['ap']['total']:,.2f}，累计未报销垫付 ¥{wc['unreimbursedAdvancesTotal']:,.2f}。",
            "highlights": [
                f"公户可免税打款报销安全额度约 ¥{wc['safeTaxFreeReimbursementHeadroom']:,.2f}",
            ],
        },
        "taxAndCompliance": {
            "summary": (
                f"本季累计销售额 ¥{vat.get('quarterSales', 0):,.2f}（30万免税额度已用 {vat.get('usedPct', 0)}%），"
                f"潜在纳税调增 ¥{cit_inc:,.2f}，待处理待办 {tc['pendingTodoCount']} 项。"
                if vat.get("taxpayerType") == "small_scale"
                else f"潜在纳税调增 ¥{cit_inc:,.2f}，发票合规率 {tc['invoiceCompliancePct']}%，待处理待办 {tc['pendingTodoCount']} 项。"
            ),
            "highlights": [
                f"本月支出发票合规率 {tc['invoiceCompliancePct']}%（{tc['withInvoiceCount']}/{tc['expenseCount']} 笔）",
                f"逾期申报待办 {len(overdue)} 项，临近申报 {len(tc.get('upcomingFilings') or [])} 项",
            ],
        },
        "actionPlan": actions[:3],
        "urgentActions": [a["title"] for a in actions[:3]],
        "disclaimer": DEFAULT_DISCLAIMER,
    }


def _normalize_report(raw: Any, facts: dict[str, Any]) -> dict[str, Any]:
    """将 LLM 输出与确定性兜底合并归一，保证前后端字段结构 100% 稳定。"""
    fallback = _build_fallback_report(facts)
    if not isinstance(raw, dict):
        return fallback

    rating = str(raw.get("healthRating") or fallback["healthRating"]).strip().lower()
    if rating not in ("healthy", "attention", "warning"):
        rating = fallback["healthRating"]
    label_map = {"healthy": "经营稳健", "attention": "需重点关注", "warning": "存在风险预警"}
    health_label = str(raw.get("healthLabel") or label_map[rating]).strip() or label_map[rating]

    exec_summary = str(raw.get("executiveSummary") or raw.get("diagnosis") or fallback["executiveSummary"]).strip()
    diagnosis = str(raw.get("diagnosis") or exec_summary).strip()
    headline = str(raw.get("headline") or fallback["headline"]).strip()

    def _norm_section(key: str) -> dict[str, Any]:
        sec = raw.get(key)
        fb = fallback[key]
        if not isinstance(sec, dict):
            return fb
        summary = str(sec.get("summary") or fb["summary"]).strip()
        highlights = [str(h).strip() for h in (sec.get("highlights") or []) if str(h).strip()]
        return {"summary": summary, "highlights": highlights or fb["highlights"]}

    raw_metrics = raw.get("keyMetrics")
    key_metrics: list[dict[str, Any]] = []
    if isinstance(raw_metrics, list):
        for m in raw_metrics[:4]:
            if isinstance(m, dict) and m.get("label"):
                trend = str(m.get("trend") or "stable").strip().lower()
                if trend not in ("up", "down", "stable", "warning"):
                    trend = "stable"
                key_metrics.append({
                    "label": str(m.get("label")).strip(),
                    "value": str(m.get("value") or "—").strip(),
                    "trend": trend,
                    "comment": str(m.get("comment") or "").strip(),
                })
    if len(key_metrics) < 3:
        key_metrics = fallback["keyMetrics"]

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
        action_plan = fallback["actionPlan"]

    raw_urgent = raw.get("urgentActions")
    urgent_actions = (
        [str(u).strip() for u in raw_urgent if str(u).strip()][:3]
        if isinstance(raw_urgent, list)
        else []
    )
    if not urgent_actions:
        urgent_actions = [a["title"] for a in action_plan[:3]]

    return {
        "healthRating": rating,
        "healthLabel": health_label,
        "headline": headline,
        "executiveSummary": exec_summary,
        "diagnosis": diagnosis,
        "keyMetrics": key_metrics,
        "profitAnalysis": _norm_section("profitAnalysis"),
        "cashFlowInsight": _norm_section("cashFlowInsight"),
        "workingCapitalAndAdvances": _norm_section("workingCapitalAndAdvances"),
        "taxAndCompliance": _norm_section("taxAndCompliance"),
        "actionPlan": action_plan,
        "urgentActions": urgent_actions,
        "disclaimer": str(raw.get("disclaimer") or DEFAULT_DISCLAIMER).strip(),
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
) -> None:
    existing = await _load_persisted(session, company_id, month)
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


async def get_cached_cfo_report(
    session: AsyncSession,
    user_id: str,
    company_id: str,
    month: str,
) -> dict[str, Any] | None:
    """只读查询已缓存的月度 CFO 报告（绝不触发 LLM），并检测账务指纹是否过期。"""
    _parse_month(month)
    row = await _load_persisted(session, company_id, month)
    if row is None or not isinstance(row.report_json, dict) or not row.report_json:
        return None

    facts, current_fp = await build_cfo_facts(session, user_id, company_id, month)
    is_stale = bool(row.data_fingerprint and row.data_fingerprint != current_fp)
    normalized = _normalize_report(row.report_json, facts)
    gen_at = row.generated_at.isoformat() if isinstance(row.generated_at, datetime) else str(row.generated_at or _now_iso())
    return _attach_meta(
        normalized,
        month=month,
        facts=facts,
        data_fingerprint=row.data_fingerprint or current_fp,
        generated_at=gen_at,
        cached=True,
        is_stale=is_stale,
        source=str(row.source or "llm"),
    )


async def generate_cfo_report(
    session: AsyncSession,
    user_id: str,
    company_id: str,
    month: str,
    *,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """生成或命中缓存的月度 CFO 深度经营诊断报告。"""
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
                return _attach_meta(
                    _normalize_report(row.report_json, facts),
                    month=month,
                    facts=facts,
                    data_fingerprint=current_fp,
                    generated_at=gen_at,
                    cached=True,
                    is_stale=False,
                    source=str(row.source or "llm"),
                )

    user_message = (
        f"请基于以下 {month} 已核对权威账务事实包，生成结构化《月度 CFO 经营诊断简报》JSON：\n\n"
        + json.dumps(facts, ensure_ascii=False, indent=2)
    )

    source = "llm"
    try:
        raw_result = await asyncio.to_thread(
            chat_text_json,
            CFO_DIAGNOSIS_PROMPT,
            user_message,
            max_tokens=2800,
            retry_on_parse=True,
            scene="report",
            user_id=user_id,
            company_id=company_id,
        )
        normalized = _normalize_report(raw_result, facts)
    except AccountingError:
        raise  # 配额超限等显式业务错误保持透传（如 402）
    except Exception:
        logger.exception("AI 财务官深度诊断调用失败，降级使用确定性事实简报 month=%s", month)
        source = "deterministic_fallback"
        normalized = _build_fallback_report(facts)

    generated_at = await _save_persisted(
        session,
        company_id=company_id,
        month=month,
        user_id=user_id,
        data_fingerprint=current_fp,
        report=normalized,
        facts=facts,
        source=source,
    )
    return _attach_meta(
        normalized,
        month=month,
        facts=facts,
        data_fingerprint=current_fp,
        generated_at=generated_at,
        cached=False,
        is_stale=False,
        source=source,
    )
