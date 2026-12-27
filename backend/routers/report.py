# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""V3 报表路由：月报 + 增值税/CIT/归档/税负/健康评分"""
import asyncio
import logging
from typing import Literal, Optional
from datetime import date, datetime
from decimal import Decimal
from urllib.parse import quote
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from core.money import ZERO, money, money_text
from deps.auth import AuthContext, require_auth, require_posting_role
from models.schemas import (
    d2,
    MonthlyReportRequest, MonthlyReportResponse,
    ReportDiagnosisRequest, ReportDiagnosisResponse,
    HealthScoreRequest, HealthScoreResponse,
    VatAssistRequest, VatAssistResponse, VatAssistItem,
    CitAssistRequest, CitAssistResponse,
    ArchiveChecklistRequest, ArchiveChecklistResponse, ArchiveItem,
    BalanceSheetRequest, BalanceSheetResponse, BalanceSheetItem,
    StandardStatementRow, BalanceSheetStandard,
    CashFlowRequest, CashFlowResponse, CashFlowItem,
    EquityChangeRequest,
    IncomeStatementRequest, IncomeStatementResponse, IncomeStatementRow,
    ComparisonRequest, ComparisonResponse, ComparisonItem,
    CashForecastRequest, CashForecastResponse, CashForecastConfigPayload,
    BusinessAttributionRequest, BusinessAttributionResponse,
)
from core.errors import AccountingError
from services.llm import chat_text_json, chat_text
from services.ocr import HEALTH_SCORE_V3_PROMPT
from services.attachment_storage_service import attachment_counts_by_entries
from services.diagnosis_prompts import CFO_DIAGNOSIS_PROMPT
from services.tax_rules import compute_vat, lookup_tax, sanitize_risk_tags
from services.platform_bill_common import is_platform_settlement_source
from db.session import get_db_session
from services.accounting_core_service import (
    VAT_REVENUE_ACCOUNT_CODES,
    ensure_tenant,
    journal_entries_for_reports,
    posted_entries_for_reports,
)
from services.tax_filing_export_service import (
    _is_reversal_of_opening,
    build_statement_data,
    default_completed_period,
)
from services.equity_service import get_equity_changes
from services.vat_filing_service import build_small_scale_vat_assist
from services.vat_service import VAT_PAYABLE_ACCOUNT
from services.health_score_service import (
    build_live_balance_rows_for_health,
    calculate_health_score,
)
from services.cit_adjustment_service import build_cit_adjustments
from services.account_service import get_user_profile
from services import company_entity_service, headcount_service
from services.cash_forecast_service import (
    calculate_cash_forecast,
    get_cash_forecast_config,
    save_cash_forecast_config,
)
from services.variance_attribution_service import get_business_attribution

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["report"], dependencies=[Depends(require_auth)])


def _as_bool(value) -> Optional[bool]:
    """把历史 payload 里的布尔值归一（兼容 "yes"/"no"/"是"/"否"/0/1/""）。

    返回 None 表示"未确认"，而不是 False——避免老数据把未填写误判为"非限制行业"。
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("yes", "true", "1", "是"):
            return True
        if text in ("no", "false", "0", "否"):
            return False
    return None


def _scope_entries(entries: list[dict], company_id: str) -> list[dict]:
    """Filter incoming entries by company_id to enforce isolation."""
    return [
        e
        for e in entries
        if (e.get("company_id") or e.get("companyId") or "c1") == company_id
    ]


async def _authoritative_entries(session: AsyncSession, ctx: AuthContext) -> list[dict]:
    await ensure_tenant(session, ctx.company_id, ctx.user_id)
    return await posted_entries_for_reports(session, ctx.company_id)


async def _management_entries(
    session: AsyncSession,
    ctx: AuthContext,
    *,
    include_drafts: bool,
) -> list[dict]:
    await ensure_tenant(session, ctx.company_id, ctx.user_id)
    return await journal_entries_for_reports(
        session, ctx.company_id, include_drafts=include_drafts,
    )


def _voucher_account_effect(entry: dict, account_code: str) -> Decimal:
    """Return debit-credit balance effect for an account from explicit voucherLines."""
    voucher = entry.get("voucherLines") or {}
    effect = Decimal("0")
    for line in voucher.get("debit", []) or []:
        if line.get("accountCode") == account_code:
            effect += d2(line.get("amount", 0) or 0)
    for line in voucher.get("credit", []) or []:
        if line.get("accountCode") == account_code:
            effect -= d2(line.get("amount", 0) or 0)
    return effect


INCOME_STATEMENT_ROW_DEFS = [
    ("operating_revenue", "一、营业收入", 0, False),
    ("operating_cost", "    减：营业成本", 1, False),
    ("tax_surcharges", "    税金及附加", 1, False),
    ("consumption_tax", "       其中：消费税", 2, False),
    ("business_tax", "       营业税", 2, False),
    ("city_maintenance_tax", "       城市维护建设税", 2, False),
    ("resource_tax", "       资源税", 2, False),
    ("land_vat", "       土地增值税", 2, False),
    ("property_related_taxes", "       城镇土地使用税、房产税、车船税、印花税", 2, False),
    ("education_surcharges", "       教育费附加、矿产资源补偿费、排污费", 2, False),
    ("selling_expenses", "    销售费用", 1, False),
    ("repair_cost", "       其中：商品维修费", 2, False),
    ("advertising_expense", "       广告费和业务宣传费", 2, False),
    ("admin_expenses", "    管理费用", 1, False),
    ("startup_expense", "       其中：开办费", 2, False),
    ("business_entertainment", "       业务招待费", 2, False),
    ("research_expense", "       研究费用", 2, False),
    ("finance_expenses", "    财务费用", 1, False),
    ("interest_expense", "       其中：利息费用（收入以“-”号填列）", 2, False),
    ("investment_income", "    加：投资收益", 1, False),
    ("operating_profit", '二、营业利润（亏损以"－"号填列）', 0, True),
    ("nonoperating_income", "    加：营业外收入", 1, False),
    ("government_grant", "       其中：政府补助", 2, False),
    ("nonoperating_expense", "    减：营业外支出", 1, False),
    ("bad_debt_loss", "       其中：坏账损失", 2, False),
    ("long_bond_loss", "       无法收回的长期债券投资损失", 2, False),
    ("long_equity_loss", "       无法收回的长期股权投资损失", 2, False),
    ("disaster_loss", "       自然灾害等不可抗力因素造成的损失", 2, False),
    ("tax_late_fee", "       税收滞纳金", 2, False),
    ("profit_total", '三、利润总额（亏损总额以"－"号填列）', 0, True),
    ("income_tax_expense", "    减：所得税费用", 1, False),
    ("net_profit", '四、净利润（净亏损以"－"号填列）', 0, True),
]

INCOME_STATEMENT_KEYS = [row[0] for row in INCOME_STATEMENT_ROW_DEFS]


def _empty_income_statement_values() -> dict[str, Decimal]:
    return {key: Decimal("0") for key in INCOME_STATEMENT_KEYS}


def _entry_month(entry: dict, basis: str = "posting") -> Optional[str]:
    """凭证归属月份。

    basis="posting"：按**记账期间**（法定口径，与账簿/申报一致）；
    basis="business"：按**业务日期**（管理口径，能看出业务实际发生在哪个月）。
    两者只在跨期补记时不同——补记凭证的 period 是本期，occurDate 是上个月。
    """
    if basis == "business":
        candidates = (entry.get("occurDate"), entry.get("date"), entry.get("time"))
    else:
        candidates = (entry.get("period"), entry.get("occurDate"), entry.get("date"), entry.get("time"))
    date_value = next((value for value in candidates if value), "") or entry.get("created_at") or ""
    if isinstance(date_value, str) and len(date_value) >= 7:
        return date_value[:7]
    return None


async def _backfill_impact(session: AsyncSession, company_id: str, months: list[str]) -> dict:
    """本期（或本报告期）内的补记笔数与金额，按原期间分组。

    只读 period_backfills 台账，不改任何金额——它回答「这张表里有多少东西
    其实不是这个月的业务」。
    """
    from db.models import PeriodBackfill

    if not months:
        return {"count": 0, "amount": "0.00", "periods": []}
    period_starts = [date(int(m[:4]), int(m[5:7]), 1) for m in months]
    rows = (
        await session.execute(
            select(
                PeriodBackfill.original_period,
                func.count(PeriodBackfill.id),
                func.coalesce(func.sum(PeriodBackfill.amount), 0),
            )
            .where(
                PeriodBackfill.company_id == company_id,
                PeriodBackfill.posting_period.in_(period_starts),
                PeriodBackfill.status == "active",
            )
            .group_by(PeriodBackfill.original_period)
            .order_by(PeriodBackfill.original_period)
        )
    ).all()
    periods = [
        {
            "originalPeriod": row[0].strftime("%Y-%m"),
            "count": int(row[1] or 0),
            "amount": money_text(money(row[2] or 0)),
        }
        for row in rows
    ]
    return {
        "count": sum(item["count"] for item in periods),
        "amount": money_text(sum((money(item["amount"]) for item in periods), ZERO)),
        "periods": periods,
    }


def _report_months(report_month: str, view_mode: str) -> list[str]:
    year = int(report_month[:4])
    last = int(report_month[5:7])
    if view_mode == "quarterly":
        return [f"{year}-{month:02d}" for month in range(1, last + 1)]
    return [report_month]


def _income_statement_columns(view_mode: str) -> list[dict]:
    if view_mode == "quarterly":
        return [
            {"key": "ytd", "label": "本年累计"},
            {"key": "q1", "label": "第一季度"},
            {"key": "q2", "label": "第二季度"},
            {"key": "q3", "label": "第三季度"},
            {"key": "q4", "label": "第四季度"},
        ]
    return [
        {"key": "current", "label": "本月数"},
        {"key": "ytd", "label": "本年累计"},
    ]


def _is_pnl_expense(entry: dict) -> bool:
    """月度报表的"支出"必须是费用口径，而不是资金流出口径。

    存货/设备/预付类支出在复式账里是资产，不进利润表；若按 direction 聚合，
    买一台 Mac 会让当月"支出"暴增、利润虚减，与利润表净利润对不上。
    以凭证借方科目为准判断。
    """
    if entry.get("direction") != "expense":
        return False
    category = str(entry.get("category") or "")
    if category in _NON_PNL_EXPENSE_CATEGORIES:
        return False
    voucher = entry.get("voucherLines") or {}
    debit_codes = [str(line.get("accountCode") or "") for line in voucher.get("debit", []) or []]
    if debit_codes and all(code.startswith(_ASSET_DEBIT_PREFIXES) for code in debit_codes):
        return False
    return True


_NON_PNL_EXPENSE_CATEGORIES = {"原材料采购", "商品采购", "固定资产", "设备采购", "无形资产", "预付账款"}
_ASSET_DEBIT_PREFIXES = ("14", "16", "17", "1123", "160")


def _quarter_key(month_num: int) -> str:
    return f"q{((month_num - 1) // 3) + 1}"


def _classify_statement_account(code: str, name: str, category: str) -> Optional[tuple[str, str]]:
    text = f"{code} {name} {category}"
    if code.startswith(("5001", "5051")) or "主营业务收入" in text or "其他业务收入" in text:
        return "operating_revenue", "income"
    if code.startswith("5301") or "营业外收入" in text:
        return "nonoperating_income", "income"
    if "投资收益" in text:
        return "investment_income", "income"
    if code.startswith(("5401", "5402")) or "主营业务成本" in text or "生产成本" in text or "人力成本" in text:
        return "operating_cost", "expense"
    if code.startswith("5403") or "税金及附加" in text:
        return "tax_surcharges", "expense"
    if code.startswith("5601") or "销售费用" in text or "推广费" in text:
        return "selling_expenses", "expense"
    if code.startswith("4301002"):
        return None  # 研发支出-资本化是资产（开发支出），不进利润表
    if code.startswith(("5602", "4301")) or "管理费用" in text or "研发支出" in text:
        return "admin_expenses", "expense"
    if code.startswith("5603") or "财务费用" in text or "银行及金融手续费" in text or "利息" in text:
        return "finance_expenses", "expense"
    if code.startswith("5711") or "营业外支出" in text:
        return "nonoperating_expense", "expense"
    if code.startswith("5801") or "所得税费用" in text:
        return "income_tax_expense", "expense"
    return None


def _fallback_statement_bucket(entry: dict) -> Optional[tuple[str, str, Decimal]]:
    direction = entry.get("direction", "")
    category = str(entry.get("category") or "")
    code = str(entry.get("accountCode") or "")
    name = str(entry.get("accountName") or "")
    amount = d2(entry.get("amount", 0) or 0)

    classified = _classify_statement_account(code, name, category)
    if classified:
        bucket, nature = classified
        if direction == "income" and bucket == "finance_expenses":
            return bucket, nature, -amount
        return bucket, nature, amount

    if direction == "income":
        if category in ("营业外收入", "非流动资产处置净收益", "政府补助", "捐赠收益", "盘盈收益"):
            return "nonoperating_income", "income", amount
        if "投资收益" in category:
            return "investment_income", "income", amount
        if "利息收入" in category:
            return "finance_expenses", "expense", -amount
        return "operating_revenue", "income", amount

    if direction == "expense":
        asset_categories = ("原材料采购", "商品采购", "固定资产", "设备采购", "无形资产", "预付账款")
        if category in asset_categories or code in ("1403", "1405", "1601", "1701", "1123", "2221"):
            return None
        if category in ("生产成本", "人力成本"):
            return "operating_cost", "expense", amount
        if category in ("推广费", "广告费", "业务宣传费", "展览费", "商品维修费", "装卸费", "包装费", "保险费"):
            return "selling_expenses", "expense", amount
        if category in ("银行及金融手续费", "利息费用", "汇兑损益", "现金折扣"):
            return "finance_expenses", "expense", amount
        if category in (
            "营业外支出", "坏账损失", "税收滞纳金", "罚款支出", "捐赠支出", "赞助支出",
            "非流动资产处置净损失", "盘亏损失", "存货毁损报废损失",
            "长期债券投资损失", "长期股权投资损失", "自然灾害损失",
        ):
            return "nonoperating_expense", "expense", amount
        if category == "所得税费用":
            return "income_tax_expense", "expense", amount
        if category == "税费缴纳":
            return "tax_surcharges", "expense", amount
        return "admin_expenses", "expense", amount

    return None


def _add_statement_details(values: dict[str, Decimal], bucket: str, amount: Decimal, text: str) -> None:
    if bucket == "tax_surcharges":
        if "消费税" in text:
            values["consumption_tax"] += amount
        elif "营业税" in text:
            values["business_tax"] += amount
        elif "城市维护建设税" in text or "城建税" in text:
            values["city_maintenance_tax"] += amount
        elif "资源税" in text:
            values["resource_tax"] += amount
        elif "土地增值税" in text:
            values["land_vat"] += amount
        elif any(token in text for token in ("城镇土地使用税", "房产税", "车船税", "印花税")):
            values["property_related_taxes"] += amount
        elif any(token in text for token in ("教育费附加", "矿产资源补偿费", "排污费")):
            values["education_surcharges"] += amount
    elif bucket == "selling_expenses":
        if "维修" in text:
            values["repair_cost"] += amount
        if "广告" in text or "宣传" in text or "推广" in text:
            values["advertising_expense"] += amount
    elif bucket == "admin_expenses":
        if "开办费" in text:
            values["startup_expense"] += amount
        if "业务招待" in text or "餐饮" in text:
            values["business_entertainment"] += amount
        if "研究" in text or "研发" in text:
            values["research_expense"] += amount
    elif bucket == "finance_expenses":
        if "利息" in text:
            values["interest_expense"] += amount
    elif bucket == "nonoperating_income":
        if "政府补助" in text or "补助" in text:
            values["government_grant"] += amount
    elif bucket == "nonoperating_expense":
        if "坏账" in text:
            values["bad_debt_loss"] += amount
        elif "长期债券" in text:
            values["long_bond_loss"] += amount
        elif "长期股权" in text:
            values["long_equity_loss"] += amount
        elif "自然灾害" in text or "不可抗力" in text:
            values["disaster_loss"] += amount
        elif "滞纳金" in text:
            values["tax_late_fee"] += amount


def _income_statement_entry_values(entry: dict) -> dict[str, Decimal]:
    values = _empty_income_statement_values()
    if is_platform_settlement_source(entry.get("source")) or entry.get("isClosingTransfer"):
        return values
    # 冲销期初凭证的冲销凭证与期初同进同出，一并排除（期初重设后不排除会把
    # 启用前损益反向冲一遍）
    if _is_reversal_of_opening(entry):
        return values
    # 期初凭证不进利润表；但年中建账「已过账」的 YTD 过渡凭证承载启用前损益，
    # 必须计入（旧代 YTD 已冲销，只认 posted，避免与新代重复）
    is_ytd_opening = (
        entry.get("entryType") == "opening"
        and str(entry.get("id") or "").endswith("-ytd")
        and entry.get("voucherStatus") == "posted"
    )
    if entry.get("entryType") == "opening" and not is_ytd_opening:
        return values

    voucher = entry.get("voucherLines") or {}
    has_voucher = bool(voucher.get("debit") or voucher.get("credit"))
    if has_voucher:
        for side in ("debit", "credit"):
            for line in voucher.get(side, []) or []:
                amount = d2(line.get("amount", 0) or 0)
                code = str(line.get("accountCode") or "")
                name = str(line.get("accountName") or "")
                category = str(entry.get("category") or "")
                # Explicit journal lines are authoritative. Entry-level category must
                # not turn the balancing bank/cash line into a second P&L line.
                classified = _classify_statement_account(
                    code,
                    name,
                    "" if code or name else category,
                )
                if not classified:
                    continue
                bucket, nature = classified
                natural_side = "credit" if nature == "income" else "debit"
                # 5603005 财务费用-利息收入属费用备抵（贷方自然方向冲减财务费用）
                is_contra_expense = code.startswith("5603005")
                if is_ytd_opening:
                    if is_contra_expense:
                        # YTD 方向毛额：利息收入只取贷方冲减额（借方是月末结转损益的对称数）
                        if side != "credit":
                            continue
                        signed = -amount
                    else:
                        # 方向毛额：只取天然方向一侧（收入贷方/费用借方），对侧是原账本
                        # 的结转毛额不是真实发生额；净额口径会把月结型老账读成全 0
                        if side != natural_side:
                            continue
                        signed = amount
                else:
                    signed = amount if side == natural_side else -amount
                values[bucket] += signed
                _add_statement_details(values, bucket, signed, f"{name} {category}")
        return values

    fallback = _fallback_statement_bucket(entry)
    if fallback:
        bucket, _nature, amount = fallback
        values[bucket] += amount
        _add_statement_details(
            values,
            bucket,
            amount,
            f"{entry.get('accountName') or ''} {entry.get('category') or ''} {entry.get('title') or ''}",
        )
    return values


def _finalize_income_statement_values(values: dict[str, Decimal]) -> dict[str, Decimal]:
    values["operating_profit"] = (
        values["operating_revenue"]
        - values["operating_cost"]
        - values["tax_surcharges"]
        - values["selling_expenses"]
        - values["admin_expenses"]
        - values["finance_expenses"]
        + values["investment_income"]
    )
    values["profit_total"] = (
        values["operating_profit"]
        + values["nonoperating_income"]
        - values["nonoperating_expense"]
    )
    values["net_profit"] = values["profit_total"] - values["income_tax_expense"]
    return values


def _income_statement_period_keys(entry_month: str, report_month: str, view_mode: str) -> list[str]:
    report_year = int(report_month[:4])
    report_month_num = int(report_month[5:7])
    entry_year = int(entry_month[:4])
    entry_month_num = int(entry_month[5:7])

    if entry_year != report_year or entry_month_num > report_month_num:
        return []
    if view_mode == "quarterly":
        return ["ytd", _quarter_key(entry_month_num)]
    if entry_month == report_month:
        return ["current", "ytd"]
    return ["ytd"]


def _money(value) -> Decimal:
    return d2(value)


def _filter_period(entries: list, period: str, period_type: str = "month") -> list:
    """Filter entries by period based on periodType ('month', 'quarter', 'year')."""
    if not period:
        return entries
    if period_type == "year":
        year_str = period[:4]
        return [e for e in entries if (e.get("occurDate") or "").startswith(year_str)]
    if period_type == "quarter":
        year_str = period[:4]
        try:
            q = int(period[-1])
        except (ValueError, IndexError):
            q = 1
        months = [f"{year_str}-{(q - 1) * 3 + i:02d}" for i in (1, 2, 3)]
        return [e for e in entries if any((e.get("occurDate") or "").startswith(m) for m in months)]
    return [e for e in entries if (e.get("occurDate") or "").startswith(period[:7])]


def _period_end_month(period: str, period_type: str) -> str:
    now = datetime.now()
    if not period:
        return f"{now.year}-{now.month:02d}"
    if period_type == "year":
        year = int(period[:4])
        return f"{year}-{now.month:02d}" if year == now.year else f"{year}-12"
    if period_type == "quarter":
        try:
            q = int(period[-1])
        except (ValueError, IndexError):
            q = 1
        return f"{period[:4]}-{q * 3:02d}"
    return period[:7]


@router.post("/report/monthly", response_model=MonthlyReportResponse)
async def monthly_report(
    req: MonthlyReportRequest,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    period_type = req.periodType or "month"
    resolved_period = req.period or req.month or ""
    include_drafts = bool(req.includeDrafts)
    all_entries = await _management_entries(
        session, ctx, include_drafts=include_drafts,
    )
    entries = _filter_period(all_entries, resolved_period, period_type)
    income = sum(e.get("amount", 0) for e in entries if e.get("direction") == "income")
    # 支出按费用口径聚合（资产采购不进当期支出），与复式利润表一致
    pnl_entries = [e for e in entries if _is_pnl_expense(e)]
    expense = sum(e.get("amount", 0) for e in pnl_entries)
    asset_purchase = d2(sum(
        (d2(e.get("amount", 0)) for e in entries
         if e.get("direction") == "expense" and not _is_pnl_expense(e)),
        Decimal("0"),
    ))

    breakdown = {}
    for e in pnl_entries:
        cat = e.get("category", "其他")
        breakdown[cat] = breakdown.get(cat, 0) + e.get("amount", 0)

    # 增值税取账面已计提额（2221026 凭证行），不再累加 payload 里按 6% 估算的历史 vatAmount
    total_vat = sum(
        (d2(line.get("amount") or 0) for e in entries
         for line in (e.get("voucherLines") or {}).get("credit", [])
         if str(line.get("accountCode") or "") == "2221026"),
        Decimal("0"),
    )
    # 小微企业所得税实际税负为5%（20% × 25%计入应纳税所得额），实际以年度汇算为准
    net_profit = income - expense
    estimated_cit = d2(max(Decimal("0"), net_profit) * Decimal("0.05"))

    if period_type == "year":
        cit_note = "按小微企业所得税实际税负5%测算（年应纳税所得额300万以下，实际以年度汇算清缴结果为准）"
    elif period_type == "quarter":
        cit_note = "按小微企业所得税实际税负5%季度预缴估算（实际以年度汇算清缴结果为准）"
    else:
        cit_note = "按小微企业所得税实际税负5%粗略估算（实际以年度汇算清缴结果为准）"

    tax_summary = {
        "estimatedVat": round(total_vat, 2),
        "estimatedCit": estimated_cit,
        "citNote": cit_note,
    }

    summary = None
    if req.includeSummary:
        # ponytail: LLM summary only generated when explicitly requested; default returns instantly
        try:
            result = await asyncio.to_thread(
                chat_text_json,
                system_prompt="你是经营助手，生成经营总结。只输出JSON: {\"summary\": \"...\"}",
                user_message=f"统计周期:{period_type}, 期间:{resolved_period}, 收入:{income}, 支出:{expense}, 净利润:{net_profit}, 分类:{breakdown}",
                max_tokens=512,
                scene="report",
                user_id=ctx.user_id,
                company_id=ctx.company_id,
            )
            summary = result.get("summary", "经营报表已生成")
        except AccountingError:
            raise  # 配额超限保持 402
        except Exception:
            summary = "经营报表已生成"

    available_cash = None
    pending_receivables = None
    pending_payables = None
    try:
        end_month = _period_end_month(resolved_period, period_type)
        statement = await build_statement_data(
            ctx.user_id,
            ctx.company_id,
            end_month,
            "month",
            include_drafts=include_drafts,
        )
        available_cash = d2(statement.balance_current.get("cash", Decimal("0")))
        pending_receivables = d2(
            statement.balance_current.get("accounts_receivable", Decimal("0"))
            + statement.balance_current.get("other_receivable", Decimal("0"))
        )
        pending_payables = d2(
            statement.balance_current.get("accounts_payable", Decimal("0"))
            + statement.balance_current.get("other_payable", Decimal("0"))
        )
    except Exception:
        pass

    return MonthlyReportResponse(
        summary=summary, monthIncome=income, monthExpense=expense,
        netProfit=net_profit, categoryBreakdown=breakdown,
        taxSummary=tax_summary,
        availableCash=available_cash,
        pendingReceivables=pending_receivables,
        pendingPayables=pending_payables,
        assetPurchase=asset_purchase,
        period=resolved_period,
        periodType=period_type,
    )


@router.post("/report/diagnosis", response_model=ReportDiagnosisResponse)
async def report_diagnosis(
    req: ReportDiagnosisRequest,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    # ponytail: manual on-demand AI diagnosis trigger, avoiding blocking normal report loading
    period_type = req.periodType or "month"
    resolved_period = req.period or req.month or ""
    include_drafts = bool(req.includeDrafts)
    all_entries = await _management_entries(
        session, ctx, include_drafts=include_drafts,
    )
    entries = _filter_period(all_entries, resolved_period, period_type)
    income = sum(e.get("amount", 0) for e in entries if e.get("direction") == "income")
    # 支出按费用口径聚合（资产采购不进当期支出），与复式利润表一致
    pnl_entries = [e for e in entries if _is_pnl_expense(e)]
    expense = sum(e.get("amount", 0) for e in pnl_entries)
    asset_purchase = d2(sum(
        (d2(e.get("amount", 0)) for e in entries
         if e.get("direction") == "expense" and not _is_pnl_expense(e)),
        Decimal("0"),
    ))

    breakdown = {}
    for e in pnl_entries:
        cat = e.get("category", "其他")
        breakdown[cat] = breakdown.get(cat, 0) + e.get("amount", 0)

    net_profit = income - expense

    try:
        result = await asyncio.to_thread(
            chat_text_json,
            system_prompt="你是经营助手，生成经营总结。只输出JSON: {\"summary\": \"...\"}",
            user_message=f"统计周期:{period_type}, 期间:{resolved_period}, 收入:{income}, 支出:{expense}, 净利润:{net_profit}, 分类:{breakdown}",
            max_tokens=512,
            scene="report",
            user_id=ctx.user_id,
            company_id=ctx.company_id,
        )
        summary = result.get("summary", "经营报表已生成")
    except AccountingError:
        raise  # 配额超限保持 402
    except Exception:
        summary = "经营报表已生成"

    return ReportDiagnosisResponse(summary=summary)


@router.post("/health-score", response_model=HealthScoreResponse)
async def health_score(
    req: HealthScoreRequest,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    all_entries = await _authoritative_entries(session, ctx)
    target_month = req.month or max((_entry_month(entry) for entry in all_entries if _entry_month(entry)), default="")
    entries = _filter_month(all_entries, target_month) if target_month else all_entries

    checks = None
    try:
        from services.accounting_core_service import period_close_checks
        checks = await period_close_checks(session, ctx.company_id, target_month)
    except Exception:
        checks = None

    todos = None
    try:
        from services.todo_service import list_todos
        todos = await list_todos(ctx.user_id, ctx.company_id)
    except Exception:
        todos = None

    entity_type = await company_entity_service.get_company_entity_type(ctx.company_id)

    balance_rows: list[dict] = []
    partner_rows: list[dict] = []
    company_profile: Optional[dict] = None
    try:
        balance_rows, partner_rows = await build_live_balance_rows_for_health(
            session, ctx.company_id, target_month
        )
    except Exception:
        logger.warning("health-score 实时余额聚合失败 company=%s", ctx.company_id, exc_info=True)

    try:
        from services.opening_health_baseline_service import _map_company_profile
        profile_res = await get_user_profile(ctx.user_id)
        company_payload = (profile_res or {}).get("current_company") or {}
        company_profile = _map_company_profile(company_payload, target_month or "")
    except Exception:
        company_profile = None

    score_result = calculate_health_score(
        entries=entries,
        all_entries=all_entries,
        target_month=target_month,
        checks=checks,
        todos=todos,
        entity_type=entity_type,
        balance_rows=balance_rows,
        partner_rows=partner_rows,
        company_profile=company_profile,
    )

    if req.includeDiagnosis:
        try:
            prompt = f"""基于以下确定性财务体检结果生成一段简明通俗的 CFO 点评（2-3句话）与改进建议：
- 月份：{target_month}
- 健康总分：{score_result['totalScore']} ({score_result['level']})
- 扣分项与问题：{[p['title'] for p in score_result['penalties']]}
- 核心指标：{score_result['keyMetrics']}"""
            llm_res = await asyncio.to_thread(
                chat_text_json,
                "你是企业 CFO 经营专家。请输出简明 JSON: {\"overview\": \"...\", \"actionPriorities\": [\"...\"]}",
                prompt,
                max_tokens=512,
                scene="report",
                user_id=ctx.user_id,
                company_id=ctx.company_id,
            )
            score_result["aiDiagnosis"] = llm_res
        except AccountingError:
            raise
        except Exception:
            score_result["aiDiagnosis"] = {
                "overview": score_result["summary"],
                "actionPriorities": score_result["suggestions"],
            }

    return HealthScoreResponse(**score_result)


@router.post("/report/vat-assist", response_model=VatAssistResponse)
async def vat_assist(
    req: VatAssistRequest,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    """按已过账营业收入分录生成小规模纳税人简易申报辅助字段。"""
    period_type = "month" if req.month and not req.period else req.periodType
    period = req.period or req.month or default_completed_period(period_type)
    entries = await _authoritative_entries(session, ctx)
    from services.vat_service import UnsupportedTaxpayerType, get_vat_config_from_session

    try:
        config = await get_vat_config_from_session(session, ctx.company_id)
    except UnsupportedTaxpayerType as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return VatAssistResponse(
        **build_small_scale_vat_assist(entries, period, period_type, rate_value=config.rate)
    )


@router.post("/report/cit-assist", response_model=CitAssistResponse)
async def cit_assist(
    req: CitAssistRequest,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    """按2025版A200000结构生成季度企业所得税预缴辅助字段。"""
    period = req.period or req.month or default_completed_period("quarter")
    statement = await build_statement_data(ctx.user_id, ctx.company_id, period, "quarter")
    profit = statement.profit_ytd
    profile = await get_user_profile(ctx.user_id)
    company = (profile or {}).get("current_company") or {}

    revenue = d2(profit.get("revenue", 0))
    operating_cost = d2(profit.get("cost", 0))
    tax_surcharge = d2(profit.get("tax_surcharge", 0))
    selling_expense = d2(profit.get("sales_expense", 0))
    research_expense = d2(profit.get("research_expense", 0))
    management_expense = d2(profit.get("management_expense", 0) - research_expense)
    finance_expense = d2(profit.get("finance_expense", 0))
    investment_income = d2(profit.get("investment_income", 0))
    operating_profit = d2(profit.get("operating_profit", 0))
    non_operating_income = d2(profit.get("non_operating_income", 0))
    non_operating_expense = d2(profit.get("non_operating_expense", 0))
    total_profit = d2(profit.get("total_profit", 0))

    # 纳税调增/结转抵减的确定性计算：招待费 60%/5‰、广宣费 15%、三项经费 14%/2%/8%、公益捐赠 12%、罚款滞纳金、无票支出。
    # 这是 A105000 的简化口径，结果作为第 19-24 行的系统测算默认值，用户可修改。
    from services.cit_carryforward_service import compute_carryforward_ledger
    from services.cit_tax_opening import apply_tax_opening, get_tax_opening_memo

    tax_memo = await get_tax_opening_memo(ctx.company_id, session=session)
    if session is not None:
        all_entries = await posted_entries_for_reports(session, ctx.company_id)
        year_entries = [
            entry for entry in all_entries
            if (occurred := str(entry.get("occurDate") or "")[:10])
            and statement.period.fiscal_year_start.isoformat() <= occurred <= statement.period.end.isoformat()
        ]
    else:
        all_entries = []
        year_entries = []
    ledger = compute_carryforward_ledger(
        all_entries,
        statement.period.fiscal_year_start.year,
        profit,
        entity_type="ltd",
        opening_memo=tax_memo,
        target_period_end=statement.period.end,
    )
    adjustments = build_cit_adjustments(
        year_entries,
        profit,
        statement.period.fiscal_year_start,
        statement.period.end,
        carryforward_ledger=ledger,
    )
    auto_adjustment_total = d2(adjustments["totalIncrease"])
    auto_decrease_total = d2(adjustments["totalDecrease"])
    net_adjustment = d2(adjustments["netAdjustment"])

    profit_before_loss = d2(
        total_profit + net_adjustment + req.specificBusinessIncome - req.nonTaxableIncome
        - req.acceleratedDepreciationReduction - req.exemptDeduction
        - req.incomeExemption
    )

    # 未传第 24/30 行时回退期初税务备忘（仅其所属纳税年度生效）
    opening = apply_tax_opening(
        profit_before_loss,
        tax_memo,
        statement.period.fiscal_year_start.year,
    )
    prior_loss = req.priorYearLoss if req.priorYearLoss is not None else opening["lossDeducted"]
    prior_loss = min(max(d2(prior_loss), Decimal("0")), max(profit_before_loss, Decimal("0")))
    prior_loss_source = (
        "人工确认" if req.priorYearLoss is not None
        else ("期初税务备忘" if prior_loss > 0 else "未登记")
    )
    prepaid_tax = max(
        d2(req.prepaidTax if req.prepaidTax is not None else opening["prepaidCitTax"]),
        Decimal("0"),
    )
    prepaid_source = (
        "人工确认" if req.prepaidTax is not None
        else ("期初税务备忘" if prepaid_tax > 0 else "未登记")
    )
    actual_profit = d2(profit_before_loss - prior_loss)
    taxable_base = max(Decimal("0"), actual_profit)
    standard_tax = d2(taxable_base * Decimal("0.25"))

    asset_total_start = d2(statement.balance_period_opening.get("asset_total", 0) / Decimal("10000"))
    asset_total_end = d2(statement.balance_current.get("asset_total", 0) / Decimal("10000"))
    # 小型微利资格由客观条件组合判定（非限制行业/从业人数/资产总额/应纳税所得额）。
    # 从业人数从员工名册派生（公司制下限 1），payload 里的历史 employeeCount 不再读取。
    asset_average = d2((asset_total_start + asset_total_end) / 2)
    restricted_industry = _as_bool(company.get("restrictedIndustry"))
    company_tax_profile_complete = restricted_industry is not None

    employee_average = None
    headcount_failed = False
    company_id = company.get("company_id") or ctx.company_id
    try:
        headcount = await headcount_service.get_headcount(
            company_id, company_entity_service.normalize_entity_type(company.get("type"))
        )
        employee_average = d2(headcount.count)
    except Exception:  # noqa: BLE001 —— 名册读取失败不拖垮整个测算
        headcount_failed = True
        logger.warning("cit-assist 从业人数读取失败 company=%s", company_id, exc_info=True)
        # 仅此场景回退到请求体（季初/季末平均），并把失败暴露为阻断项
        if req.employeeCountStart is not None and req.employeeCountEnd is not None:
            employee_average = d2((Decimal(req.employeeCountStart) + Decimal(req.employeeCountEnd)) / 2)

    eligibility_known = employee_average is not None and restricted_industry is not None
    if not eligibility_known:
        eligibility = "undetermined"
    elif (
        restricted_industry is False
        and employee_average <= Decimal("300")
        and asset_average <= Decimal("5000")
        and taxable_base <= Decimal("3000000")
    ):
        eligibility = "eligible"
    else:
        eligibility = "ineligible"

    preferential_tax = d2(taxable_base * Decimal("0.05"))
    tax_reduction = d2(standard_tax - preferential_tax) if eligibility == "eligible" else Decimal("0.00")
    estimated_tax = d2(max(
        Decimal("0"),
        standard_tax - tax_reduction - req.taxCredit
        - prepaid_tax - req.specialBusinessPrepaidTax,
    ))

    fields = [
        ("1", "营业收入", revenue, False, "已过账利润表本年累计"),
        ("2", "减：营业成本", operating_cost, False, "已过账利润表本年累计"),
        ("3", "减：税金及附加", tax_surcharge, False, "已过账利润表本年累计"),
        ("4", "减：销售费用", selling_expense, False, "已过账利润表本年累计"),
        ("5", "减：管理费用", management_expense, False, "已过账利润表本年累计"),
        ("6", "减：研发费用", research_expense, False, "已过账利润表本年累计"),
        ("7", "减：财务费用", finance_expense, False, "已过账利润表本年累计"),
        ("9", "加：投资收益", investment_income, False, "已过账利润表本年累计"),
        ("15", "营业利润", operating_profit, False, "确定性计算"),
        ("16", "加：营业外收入", non_operating_income, False, "已过账利润表本年累计"),
        ("17", "减：营业外支出", non_operating_expense, False, "已过账利润表本年累计"),
        ("18", "利润总额", total_profit, False, "与利润表勾稽"),
        ("18A", "加：纳税调增（系统测算）", auto_adjustment_total, False, "招待费/广宣费限额、罚款滞纳金、无票支出"),
        ("19", "加：特定业务计算的应纳税所得额", req.specificBusinessIncome, True, "人工确认"),
        ("20", "减：不征税收入", req.nonTaxableIncome, True, "人工确认"),
        ("21", "减：资产加速折旧、摊销调减额", req.acceleratedDepreciationReduction, True, "人工确认"),
        ("22", "减：免税收入、减计收入、加计扣除", req.exemptDeduction, True, "人工确认"),
        ("23", "减：所得减免", req.incomeExemption, True, "人工确认"),
        ("24", "减：弥补以前年度亏损", prior_loss, True, prior_loss_source),
        ("25", "实际利润额", actual_profit, False, "确定性计算"),
        ("26", "税率（25%）", Decimal("25.00"), False, "法定税率"),
        ("27", "应纳所得税额", standard_tax, False, "实际利润额×25%"),
        ("28", "减：减免所得税额", tax_reduction, False, "小型微利企业资格判断"),
        ("29", "减：抵免所得税额", req.taxCredit, True, "人工确认"),
        ("30", "减：本年累计已预缴所得税额", prepaid_tax, True, prepaid_source),
        ("31", "减：特定业务预缴所得税额", req.specialBusinessPrepaidTax, True, "人工确认"),
        ("32", "本期应补（退）所得税额", estimated_tax, False, "确定性计算"),
    ]

    blocking_issues = []
    if restricted_industry is None:
        blocking_issues.append("请在「我的 → 主体管理」补充所属行业（系统按行业自动判定是否属于限制/禁止行业）")
    if employee_average is None:
        blocking_issues.append("暂时无法读取员工名册，请先在「薪酬社保」录入在职员工")
    if not req.manualAdjustmentsConfirmed:
        blocking_issues.append("请确认第19—24行纳税调整、以前年度亏损及第29—31行已预缴税额")
    warnings = []
    if headcount_failed and employee_average is not None:
        warnings.append("员工名册读取失败，本次从业人数使用申报表填报值")
    if eligibility == "ineligible":
        warnings.append("当前信息不满足小型微利企业条件，未计算优惠减免")
    if total_profit != statement.profit_ytd.get("net_profit", total_profit) + profit.get("income_tax", 0):
        warnings.append("利润总额与净利润勾稽存在差异，请检查所得税费用")
    if auto_adjustment_total > 0:
        warnings.append(f"系统已按规则自动纳税调增 {auto_adjustment_total}（明细见 autoAdjustments），补票后可转回")

    beginner_ready = (
        company_tax_profile_complete
        and employee_average is not None
        and req.operatingCostConfirmed
        and req.totalProfitConfirmed
        and req.assetLoss is False
    )

    return CitAssistResponse(
        period=statement.period.label,
        periodStart=statement.period.fiscal_year_start.isoformat(),
        periodEnd=statement.period.end.isoformat(),
        cumulativeRevenue=revenue,
        cumulativeOperatingCost=operating_cost,
        cumulativeProfit=total_profit,
        actualProfit=actual_profit,
        standardTax=standard_tax,
        taxReduction=tax_reduction,
        estimatedTax=estimated_tax,
        smallMicroEligibility=eligibility,
        employeeAverage=employee_average,
        assetAverage=asset_average,
        filingFields=[{"line": line, "label": label, "amount": amount, "editable": editable, "source": source} for line, label, amount, editable, source in fields],
        blockingIssues=blocking_issues,
        warnings=warnings,
        readyToFile=not blocking_issues,
        policyVersion="A200000-2025-17 / CIT-SME-2023-6",
        assetTotalStart=asset_total_start,
        assetTotalEnd=asset_total_end,
        operatingCostConfirmed=req.operatingCostConfirmed,
        totalProfitConfirmed=req.totalProfitConfirmed,
        assetLoss=req.assetLoss,
        companyTaxProfileComplete=company_tax_profile_complete,
        beginnerReady=beginner_ready,
        autoAdjustmentTotal=auto_adjustment_total,
        autoDecreaseTotal=auto_decrease_total,
        autoAdjustments=adjustments["items"],
        carryforwardLedger=adjustments["carryforwardLedger"],
    )


def _classify_archive_compliance(
    entry: dict,
    attachment_count: int,
    amt: Decimal,
) -> tuple[str, str, str]:
    """兼容旧调用签名：委托给 archive_checklist_service.classify_archive_entry。"""
    from services.archive_checklist_service import classify_archive_entry

    synthetic_atts = [{"documentType": "einvoice_xml"}] * max(0, int(attachment_count or 0))
    verdict = classify_archive_entry(entry, synthetic_atts, amt)
    return verdict["compliance"], verdict["complianceStatus"], verdict["missingReason"]


@router.post("/report/archive-checklist", response_model=ArchiveChecklistResponse)
async def archive_checklist(
    req: ArchiveChecklistRequest,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    """单据归档清单：按业务场景与 2026 财税档案口径核验凭证原件完备度与合规度。"""
    from services.archive_checklist_service import build_archive_checklist

    entries = _filter_month(await _authoritative_entries(session, ctx), req.month)
    result = await build_archive_checklist(ctx.company_id, req.month, entries)
    return ArchiveChecklistResponse(**result)


@router.post("/report/archive-package")
async def export_archive_package_zip(
    req: ArchiveChecklistRequest,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    """一键导出当期电子会计档案归档包（ZIP：清单 CSV/JSON + 按凭证分目录的原件 + 月度银行对账单）。"""
    from services.account_service import get_company
    from services.archive_checklist_service import build_archive_package_zip

    entries = _filter_month(await _authoritative_entries(session, ctx), req.month)
    company_name = ""
    try:
        company = await get_company(ctx.company_id)
        company_name = str((company or {}).get("name") or "")
    except Exception:  # noqa: BLE001
        company_name = ""

    zip_bytes, _stats = await build_archive_package_zip(
        ctx.company_id,
        req.month,
        entries,
        company_name=company_name,
    )
    filename = f"单据归档包_{req.month}.zip"
    encoded = quote(filename)
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="archive_package_{req.month}.zip"; filename*=UTF-8\'\'{encoded}',
        },
    )




_BOSS_GROUP_BY_BUCKET: dict[str, str] = {
    "operating_revenue": "income",
    "nonoperating_income": "income",
    "investment_income": "income",
    "operating_cost": "directCost",
    "selling_expenses": "operatingExpense",
    "admin_expenses": "operatingExpense",
    "finance_expenses": "operatingExpense",
    "tax_surcharges": "taxAndOther",
    "income_tax_expense": "taxAndOther",
    "nonoperating_expense": "taxAndOther",
}

_GENERIC_BOSS_CATEGORIES = {
    "",
    "其他",
    "管理费用",
    "销售费用",
    "财务费用",
    "主营业务收入",
    "其他业务收入",
    "营业收入",
    "营业成本",
    "主营业务成本",
    "税金及附加",
    "营业外收入",
    "营业外支出",
}

_BUCKET_FALLBACK_LABELS = {
    "operating_revenue": "主营业务收入",
    "nonoperating_income": "营业外收入",
    "investment_income": "投资收益",
    "operating_cost": "直接业务成本",
    "selling_expenses": "销售推广费",
    "admin_expenses": "日常管理费",
    "finance_expenses": "财务手续费/利息",
    "tax_surcharges": "税金及附加",
    "income_tax_expense": "企业所得税",
    "nonoperating_expense": "营业外支出",
}


def _prev_month(month: str) -> str:
    year = int(month[:4])
    m = int(month[5:7])
    if m == 1:
        return f"{year - 1}-12"
    return f"{year}-{m - 1:02d}"


def _pct_change(prev: Decimal, curr: Decimal) -> Optional[Decimal]:
    if not prev:
        return None
    return d2((curr - prev) / abs(prev) * Decimal("100"))


def _boss_item_label(
    bucket: str,
    account_name: str,
    category: str,
    *,
    is_ytd_opening: bool,
) -> str:
    """将凭证科目/分类转为老板能直接看懂的业务项目名。"""
    clean_name = (account_name or "").strip()
    clean_cat = (category or "").strip()

    sub_name = ""
    for sep in ("-", "—", "/"):
        if sep in clean_name:
            parts = [p.strip() for p in clean_name.split(sep, 1)]
            if len(parts) == 2 and parts[1]:
                sub_name = parts[1]
                break

    if sub_name and sub_name not in ("其他", "其他费用", "其他收入"):
        return sub_name
    if not is_ytd_opening and clean_cat and clean_cat not in _GENERIC_BOSS_CATEGORIES:
        return clean_cat
    if clean_name:
        return clean_name
    if clean_cat:
        return clean_cat
    return _BUCKET_FALLBACK_LABELS.get(bucket, "其他")


def _extract_boss_entry_lines(entry: dict) -> list[tuple[str, str, Decimal, str, str]]:
    """返回 [(group, label, signed_amount, account_code, account_name)]，口径与利润表同源。"""
    if is_platform_settlement_source(entry.get("source")) or entry.get("isClosingTransfer"):
        return []
    if _is_reversal_of_opening(entry):
        return []
    is_ytd_opening = (
        entry.get("entryType") == "opening"
        and str(entry.get("id") or "").endswith("-ytd")
        and entry.get("voucherStatus") == "posted"
    )
    if entry.get("entryType") == "opening" and not is_ytd_opening:
        return []

    category = str(entry.get("category") or "")
    voucher = entry.get("voucherLines") or {}
    has_voucher = bool(voucher.get("debit") or voucher.get("credit"))
    result: list[tuple[str, str, Decimal, str, str]] = []

    if has_voucher:
        for side in ("debit", "credit"):
            for line in voucher.get(side, []) or []:
                amount = d2(line.get("amount", 0) or 0)
                code = str(line.get("accountCode") or "")
                name = str(line.get("accountName") or "")
                classified = _classify_statement_account(
                    code,
                    name,
                    "" if code or name else category,
                )
                if not classified:
                    continue
                bucket, nature = classified
                natural_side = "credit" if nature == "income" else "debit"
                is_contra_expense = code.startswith("5603005")
                if is_ytd_opening:
                    if is_contra_expense:
                        if side != "credit":
                            continue
                        signed = -amount
                    else:
                        if side != natural_side:
                            continue
                        signed = amount
                else:
                    signed = amount if side == natural_side else -amount
                group = _BOSS_GROUP_BY_BUCKET.get(bucket)
                if not group:
                    continue
                label = _boss_item_label(bucket, name, category, is_ytd_opening=is_ytd_opening)
                result.append((group, label, signed, code, name or label))
        return result

    fallback = _fallback_statement_bucket(entry)
    if fallback:
        bucket, _nature, amount = fallback
        group = _BOSS_GROUP_BY_BUCKET.get(bucket)
        if group:
            code = str(entry.get("accountCode") or "")
            name = str(entry.get("accountName") or "")
            label = _boss_item_label(bucket, name, category, is_ytd_opening=False)
            result.append((group, label, amount, code, name or label))
    return result


def _summarize_boss_values(vals: dict[str, Decimal]) -> dict[str, Decimal]:
    revenue = vals["operating_revenue"]
    other_income = vals["investment_income"] + vals["nonoperating_income"]
    total_income = revenue + other_income
    direct_cost = vals["operating_cost"]
    gross_profit = revenue - direct_cost
    operating_expense = vals["selling_expenses"] + vals["admin_expenses"] + vals["finance_expenses"]
    tax_expense = vals["tax_surcharges"] + vals["income_tax_expense"]
    non_operating_expense = vals["nonoperating_expense"]
    expense_and_tax = operating_expense + tax_expense + non_operating_expense
    total_expense = direct_cost + expense_and_tax
    net_profit = vals["net_profit"]
    return {
        "revenue": revenue,
        "otherIncome": other_income,
        "totalIncome": total_income,
        "directCost": direct_cost,
        "grossProfit": gross_profit,
        "operatingExpense": operating_expense,
        "taxExpense": tax_expense,
        "nonOperatingExpense": non_operating_expense,
        "expenseAndTax": expense_and_tax,
        "totalExpense": total_expense,
        "netProfit": net_profit,
    }


def _build_boss_income_breakdown(
    entries: list[dict],
    report_month: str,
    view_mode: str,
    basis: str,
    columns: list[dict],
    period_values: dict[str, dict[str, Decimal]],
) -> dict:
    """构造老板视图「赚亏明细」所需数据：盈利漏斗 + 环比 + 按业务分类拆解。"""
    compare_month = _prev_month(report_month)
    primary_key = "current" if view_mode == "summary" else "ytd"
    col_keys = [col["key"] for col in columns]

    prev_vals = _empty_income_statement_values()
    group_buckets: dict[str, dict[str, dict]] = {
        "income": {},
        "directCost": {},
        "operatingExpense": {},
        "taxAndOther": {},
    }

    for entry in entries:
        month = _entry_month(entry, basis)
        if not month:
            continue
        pkeys = _income_statement_period_keys(month, report_month, view_mode)
        is_prev = month == compare_month
        if not pkeys and not is_prev:
            continue

        if is_prev:
            ev = _income_statement_entry_values(entry)
            for k, amt in ev.items():
                prev_vals[k] += amt

        entry_id = str(entry.get("id") or "")
        for group, label, signed, code, name in _extract_boss_entry_lines(entry):
            bucket = group_buckets[group].get(label)
            if bucket is None:
                bucket = {
                    "values": {ck: Decimal("0") for ck in col_keys},
                    "prev": Decimal("0"),
                    "entryIds": set(),
                    "accountWeights": {},
                }
                group_buckets[group][label] = bucket

            for pk in pkeys:
                bucket["values"][pk] += signed
            if primary_key in pkeys and entry_id:
                bucket["entryIds"].add(entry_id)
            if is_prev:
                bucket["prev"] += signed
            if code and (primary_key in pkeys or "ytd" in pkeys):
                acc_key = (code, name)
                bucket["accountWeights"][acc_key] = (
                    bucket["accountWeights"].get(acc_key, Decimal("0")) + abs(signed)
                )

    prev_vals = _finalize_income_statement_values(prev_vals)
    primary_sum = _summarize_boss_values(period_values[primary_key])
    ytd_sum = _summarize_boss_values(period_values["ytd"])
    prev_sum = _summarize_boss_values(prev_vals)

    groups_out: dict[str, list[dict]] = {}
    for group_name, items_map in group_buckets.items():
        active_items = []
        for label, data in items_map.items():
            if not any(v != 0 for v in data["values"].values()):
                continue
            active_items.append((label, data))

        group_abs_total = sum(
            (abs(data["values"][primary_key]) for _, data in active_items),
            Decimal("0"),
        )
        rows_out = []
        for label, data in active_items:
            primary_amt = data["values"][primary_key]
            ytd_amt = data["values"]["ytd"]
            prev_amt = data["prev"]
            share_pct = (
                d2(abs(primary_amt) / group_abs_total * Decimal("100"))
                if group_abs_total > 0
                else Decimal("0.00")
            )
            acc_code = ""
            acc_name = ""
            if data["accountWeights"]:
                (acc_code, acc_name), _ = max(
                    data["accountWeights"].items(),
                    key=lambda kv: kv[1],
                )
            rows_out.append({
                "key": f"{group_name}:{label}",
                "name": label,
                "currentAmount": _money(primary_amt),
                "prevAmount": _money(prev_amt),
                "changePercent": _pct_change(prev_amt, primary_amt) if view_mode == "summary" else None,
                "ytdAmount": _money(ytd_amt),
                "sharePercent": share_pct,
                "values": {ck: _money(data["values"][ck]) for ck in col_keys},
                "accountCode": acc_code or None,
                "accountName": acc_name or None,
                "entryCount": len(data["entryIds"]),
            })

        rows_out.sort(
            key=lambda item: (-abs(item["currentAmount"]), -abs(item["ytdAmount"]), item["name"])
        )
        groups_out[group_name] = rows_out

    rev = primary_sum["revenue"]
    gross_margin = d2(primary_sum["grossProfit"] / rev * Decimal("100")) if rev > 0 else None
    net_margin = d2(primary_sum["netProfit"] / rev * Decimal("100")) if rev > 0 else None

    summary = {
        "revenue": _money(primary_sum["revenue"]),
        "otherIncome": _money(primary_sum["otherIncome"]),
        "totalIncome": _money(primary_sum["totalIncome"]),
        "directCost": _money(primary_sum["directCost"]),
        "grossProfit": _money(primary_sum["grossProfit"]),
        "grossMarginPercent": gross_margin,
        "operatingExpense": _money(primary_sum["operatingExpense"]),
        "taxExpense": _money(primary_sum["taxExpense"]),
        "nonOperatingExpense": _money(primary_sum["nonOperatingExpense"]),
        "expenseAndTax": _money(primary_sum["expenseAndTax"]),
        "totalExpense": _money(primary_sum["totalExpense"]),
        "netProfit": _money(primary_sum["netProfit"]),
        "netMarginPercent": net_margin,
        "hasDirectCost": bool(primary_sum["directCost"] != 0 or ytd_sum["directCost"] != 0),
        "prevRevenue": _money(prev_sum["revenue"]),
        "prevDirectCost": _money(prev_sum["directCost"]),
        "prevGrossProfit": _money(prev_sum["grossProfit"]),
        "prevExpenseAndTax": _money(prev_sum["expenseAndTax"]),
        "prevTotalExpense": _money(prev_sum["totalExpense"]),
        "prevNetProfit": _money(prev_sum["netProfit"]),
        "revenueChangePercent": _pct_change(prev_sum["revenue"], primary_sum["revenue"]) if view_mode == "summary" else None,
        "expenseChangePercent": _pct_change(prev_sum["totalExpense"], primary_sum["totalExpense"]) if view_mode == "summary" else None,
        "netProfitChangePercent": _pct_change(prev_sum["netProfit"], primary_sum["netProfit"]) if view_mode == "summary" else None,
        "ytdRevenue": _money(ytd_sum["revenue"]),
        "ytdOtherIncome": _money(ytd_sum["otherIncome"]),
        "ytdDirectCost": _money(ytd_sum["directCost"]),
        "ytdGrossProfit": _money(ytd_sum["grossProfit"]),
        "ytdOperatingExpense": _money(ytd_sum["operatingExpense"]),
        "ytdTaxExpense": _money(ytd_sum["taxExpense"]),
        "ytdExpenseAndTax": _money(ytd_sum["expenseAndTax"]),
        "ytdTotalExpense": _money(ytd_sum["totalExpense"]),
        "ytdNetProfit": _money(ytd_sum["netProfit"]),
    }

    return {
        "compareMonth": compare_month,
        "summary": summary,
        "groups": groups_out,
    }


def _build_income_statement_vat_summary(
    entries: list[dict],
    report_month: str,
    view_mode: str,
    basis: str,
    ytd_revenue: Decimal,
) -> dict:
    """§10 三项常驻字段：严格按当前报告期间过滤，并排除期末损益结转凭证。"""
    revenue_codes = VAT_REVENUE_ACCOUNT_CODES
    net_sales = Decimal("0")
    vat_accrued = Decimal("0")
    ytd_entries: list[dict] = []

    for entry in entries:
        month = _entry_month(entry, basis)
        if not month:
            continue
        pkeys = _income_statement_period_keys(month, report_month, view_mode)
        if not pkeys:
            continue
        if is_platform_settlement_source(entry.get("source")) or entry.get("isClosingTransfer"):
            continue
        if _is_reversal_of_opening(entry):
            continue
        is_ytd_opening = (
            entry.get("entryType") == "opening"
            and str(entry.get("id") or "").endswith("-ytd")
            and entry.get("voucherStatus") == "posted"
        )
        if entry.get("entryType") == "opening" and not is_ytd_opening:
            continue

        ytd_entries.append(entry)
        in_vat_scope = ("current" in pkeys) if view_mode == "summary" else True
        if not in_vat_scope:
            continue

        lines = entry.get("voucherLines") or {}
        for side, sign in (("credit", 1), ("debit", -1)):
            for line in lines.get(side) or []:
                code = str(line.get("accountCode") or "")
                if code in revenue_codes:
                    net_sales += sign * d2(line.get("amount") or 0)
                elif code == VAT_PAYABLE_ACCOUNT:
                    vat_accrued += sign * d2(line.get("amount") or 0)

    adjustments = build_cit_adjustments(
        ytd_entries,
        {"revenue": max(ytd_revenue, Decimal("0"))},
    )
    return {
        "netSales": _money(net_sales),
        "vatAccrued": _money(vat_accrued),
        "pendingCitAdjustment": _money(adjustments["totalIncrease"]),
        "pendingCitItems": len(adjustments["items"]),
    }


@router.post("/report/income-statement", response_model=IncomeStatementResponse)
async def income_statement(
    req: IncomeStatementRequest,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    """利润表：支持总表（本月数/本年累计）与季报（本年累计/四季度）。"""
    entries = await _authoritative_entries(session, ctx)
    columns = _income_statement_columns(req.viewMode)
    period_values = {col["key"]: _empty_income_statement_values() for col in columns}

    for entry in entries:
        month = _entry_month(entry, req.basis)
        if not month:
            continue
        period_keys = _income_statement_period_keys(month, req.month, req.viewMode)
        if not period_keys:
            continue

        entry_values = _income_statement_entry_values(entry)
        for period_key in period_keys:
            for key, amount in entry_values.items():
                period_values[period_key][key] += amount

    for key in period_values:
        period_values[key] = _finalize_income_statement_values(period_values[key])

    rows = []
    for key, label, level, is_subtotal in INCOME_STATEMENT_ROW_DEFS:
        rows.append(IncomeStatementRow(
            key=key,
            label=label,
            level=level,
            values={col["key"]: _money(period_values[col["key"]][key]) for col in columns},
            isSubtotal=is_subtotal,
        ))

    totals = {
        "operatingProfit": {col["key"]: _money(period_values[col["key"]]["operating_profit"]) for col in columns},
        "profitTotal": {col["key"]: _money(period_values[col["key"]]["profit_total"]) for col in columns},
        "netProfit": {col["key"]: _money(period_values[col["key"]]["net_profit"]) for col in columns},
    }

    vat_summary = _build_income_statement_vat_summary(
        entries,
        req.month,
        req.viewMode,
        req.basis,
        period_values["ytd"]["operating_revenue"],
    )
    boss_breakdown = _build_boss_income_breakdown(
        entries,
        req.month,
        req.viewMode,
        req.basis,
        columns,
        period_values,
    )

    backfill_impact = await _backfill_impact(
        session, ctx.company_id, _report_months(req.month, req.viewMode)
    )
    return IncomeStatementResponse(
        month=req.month,
        viewMode=req.viewMode,
        columns=columns,
        rows=rows,
        totals=totals,
        vatSummary=vat_summary,
        basis=req.basis,
        backfillImpact=backfill_impact,
        bossBreakdown=boss_breakdown,
    )


def _period_label(month: str, period_type: str) -> str:
    """month 钉住期间 + periodType → 期间标签（month 原样；quarter 取所在季度）。"""
    if period_type != "quarter":
        return month
    year = int(month[:4])
    month_num = int(month[5:7])
    return f"{year}-Q{(month_num - 1) // 3 + 1}"


@router.post("/report/balance-sheet", response_model=BalanceSheetResponse)
async def balance_sheet(
    req: BalanceSheetRequest,
    ctx: AuthContext = Depends(require_auth),
):
    """资产负债表：与税务报表共用已过账复式分录及科目余额口径；支持月报/季报。

    同一份数据返回两种视图：boss（非零科目明细）与 standard（会小企01表全量行次，
    含年初/期末两列）。年初余额取自 balance_opening——优先用期初导入时存的年初快照，
    1 月建账没有快照时用期初本身（见 opening_balance_service.get_year_start_balances）。
    """
    period = _period_label(req.month, req.periodType)
    statement = await build_statement_data(ctx.user_id, ctx.company_id, period, req.periodType)
    balance = statement.balance_current
    opening = statement.balance_opening
    # retained_earnings 由净额口径的 profit_ytd_net 累计而成，权益分解必须用同一
    # 口径；profit_ytd 现含 YTD 方向毛额（利润表本年累计），不能在这里混用
    current_profit = statement.profit_ytd_net.get("net_profit", Decimal("0"))
    prior_retained = balance.get("retained_earnings", Decimal("0")) - current_profit

    def item(code: str, name: str, key: str, sign: int = 1) -> BalanceSheetItem:
        return BalanceSheetItem(
            accountCode=code,
            accountName=name,
            currentAmount=d2(balance.get(key, Decimal("0")) * sign),
            previousAmount=d2(opening.get(key, Decimal("0")) * sign),
        )

    def nonzero_items(rows: list[tuple[str, str, str, int]]) -> list[BalanceSheetItem]:
        result: list[BalanceSheetItem] = []
        for code, name, key, sign in rows:
            amount = balance.get(key, Decimal("0")) * sign
            if amount:
                result.append(item(code, name, key, sign))
        return result

    assets = [item("1002", "货币资金", "cash")]
    assets.extend(nonzero_items([
        ("1101", "短期投资", "short_investment", 1),
        ("1121", "应收票据", "notes_receivable", 1),
        ("1122", "应收账款", "accounts_receivable", 1),
        ("1123", "预付账款", "prepaid", 1),
        ("1131", "应收股利", "dividends_receivable", 1),
        ("1132", "应收利息", "interest_receivable", 1),
        ("1221", "其他应收款", "other_receivable", 1),
        ("1405", "存货", "inventory", 1),
        ("1501", "长期债券投资", "long_bond_investment", 1),
        ("1511", "长期股权投资", "long_equity_investment", 1),
        ("1601", "固定资产原价", "fixed_asset_cost", 1),
        ("1602", "累计折旧", "accumulated_depreciation", -1),
        ("1604", "在建工程", "construction", 1),
        ("1701", "无形资产", "intangible_asset_book_value", 1),
        ("1801", "长期待摊费用", "long_prepaid", 1),
        ("4301002", "开发支出", "dev_expense", 1),
    ]))

    liabilities = nonzero_items([
        ("2001", "短期借款", "short_borrow", 1),
        ("2201", "应付票据", "notes_payable", 1),
        ("2202", "应付账款", "accounts_payable", 1),
        ("2203", "预收账款", "advance_receipt", 1),
        ("2211", "应付职工薪酬", "salary_payable", 1),
        ("2221", "应交税费", "tax_payable", 1),
        ("2231", "应付利息", "interest_payable", 1),
        ("2232", "应付利润", "profit_payable", 1),
        ("2241", "其他应付款", "other_payable", 1),
        ("2501", "长期借款", "long_borrow", 1),
        ("2701", "长期应付款", "long_payable", 1),
        ("2401", "递延收益", "deferred_income", 1),
    ])

    equity = nonzero_items([
        ("3001", "实收资本", "paid_in_capital", 1),
        ("3002", "资本公积", "capital_reserve", 1),
        ("3101", "盈余公积", "surplus_reserve", 1),
    ])
    total_assets = d2(balance.get("asset_total", Decimal("0")))
    total_liabilities = d2(balance.get("liability_total", Decimal("0")))
    total_equity = d2(balance.get("equity_total", Decimal("0")))

    # 会计视图恒等口径：未分配利润 = 资产 − 负债 − 显式权益组件（残差），
    # 期末/年初同式。账套存在未月结/年结月份时 5xxx 余额尚未滚入 3103/3104，
    # 直接取科目会让报表两侧不平；boss 视图保留科目口径并用 isBalanced 提示，
    # standard.balanced 记录「科目口径是否天然平衡」供前端展示提示条。
    current_equity_total = d2(total_assets - total_liabilities)
    current_retained_std = d2(
        current_equity_total
        - balance.get("paid_in_capital", ZERO)
        - balance.get("capital_reserve", ZERO)
        - balance.get("surplus_reserve", ZERO)
    )
    opening_equity_total = d2(
        opening.get("asset_total", ZERO) - opening.get("liability_total", ZERO)
    )
    opening_retained = d2(
        opening_equity_total
        - opening.get("paid_in_capital", ZERO)
        - opening.get("capital_reserve", ZERO)
        - opening.get("surplus_reserve", ZERO)
    )
    equity.append(BalanceSheetItem(
        accountCode="3103", accountName="本年利润",
        currentAmount=d2(current_profit), previousAmount=ZERO,
    ))
    equity.append(BalanceSheetItem(
        accountCode="3104", accountName="利润分配-未分配利润",
        currentAmount=d2(prior_retained), previousAmount=opening_retained,
    ))

    def std_row(
        row_no: int, name: str, key: str | None, *,
        code: str | None = None, sign: int = 1, level: int = 0,
        kind: Literal["item", "section", "subtotal", "total"] = "item",
    ) -> StandardStatementRow:
        src, src_open = balance, opening
        if key:
            return StandardStatementRow(
                rowNo=row_no, name=name, level=level, kind=kind, accountCode=code,
                openingAmount=d2(src_open.get(key, Decimal("0")) * sign),
                currentAmount=d2(src.get(key, Decimal("0")) * sign),
            )
        return StandardStatementRow(rowNo=row_no, name=name, level=level, kind=kind)

    std_assets = [
        StandardStatementRow(name="流动资产：", kind="section"),
        std_row(1, "货币资金", "cash", code="1002"),
        std_row(2, "短期投资", "short_investment", code="1101"),
        std_row(3, "应收票据", "notes_receivable", code="1121"),
        std_row(4, "应收账款", "accounts_receivable", code="1122"),
        std_row(5, "预付账款", "prepaid", code="1123"),
        std_row(6, "应收股利", "dividends_receivable", code="1131"),
        std_row(7, "应收利息", "interest_receivable", code="1132"),
        std_row(8, "其他应收款", "other_receivable", code="1221"),
        std_row(9, "存货", "inventory", code="1405"),
        std_row(10, "其中：原材料", "raw_material", code="1403", level=1),
        std_row(11, "在产品", None, level=1),
        std_row(12, "库存商品", "goods", code="1405", level=1),
        std_row(13, "周转材料", None, level=1),
        std_row(14, "其他流动资产", "other_current_asset", code="1901"),
        std_row(15, "流动资产合计", "current_asset_total", kind="subtotal"),
        StandardStatementRow(name="非流动资产：", kind="section"),
        std_row(16, "长期债券投资", "long_bond_investment", code="1501"),
        std_row(17, "长期股权投资", "long_equity_investment", code="1511"),
        std_row(18, "固定资产原价", "fixed_asset_cost", code="1601"),
        std_row(19, "减：累计折旧", "accumulated_depreciation", code="1602", level=1),
        std_row(20, "固定资产账面价值", "fixed_asset_book_value"),
        std_row(21, "在建工程", "construction", code="1604"),
        std_row(22, "工程物资", None),
        std_row(23, "固定资产清理", None),
        std_row(24, "生产性生物资产", None),
        std_row(25, "无形资产", "intangible_asset_book_value", code="1701"),
        std_row(26, "开发支出", "dev_expense", code="4301002"),
        std_row(27, "长期待摊费用", "long_prepaid", code="1801"),
        std_row(28, "其他非流动资产", None),
        std_row(29, "非流动资产合计", "non_current_asset_total", kind="subtotal"),
        std_row(30, "资产总计", "asset_total", kind="total"),
    ]

    std_rights = [
        StandardStatementRow(name="流动负债：", kind="section"),
        std_row(31, "短期借款", "short_borrow", code="2001"),
        std_row(32, "应付票据", "notes_payable", code="2201"),
        std_row(33, "应付账款", "accounts_payable", code="2202"),
        std_row(34, "预收账款", "advance_receipt", code="2203"),
        std_row(35, "应付职工薪酬", "salary_payable", code="2211"),
        std_row(36, "应交税费", "tax_payable", code="2221"),
        std_row(37, "应付利息", "interest_payable", code="2231"),
        std_row(38, "应付利润", "profit_payable", code="2232"),
        std_row(39, "其他应付款", "other_payable", code="2241"),
        std_row(40, "其他流动负债", None),
        std_row(41, "流动负债合计", "current_liability_total", kind="subtotal"),
        StandardStatementRow(name="非流动负债：", kind="section"),
        std_row(42, "长期借款", "long_borrow", code="2501"),
        std_row(43, "长期应付款", "long_payable", code="2701"),
        std_row(44, "递延收益", "deferred_income", code="2401"),
        std_row(45, "其他非流动负债", None),
        std_row(46, "非流动负债合计", "non_current_liability_total", kind="subtotal"),
        std_row(47, "负债合计", "liability_total", kind="subtotal"),
        StandardStatementRow(name="所有者权益（或股东权益）：", kind="section"),
        std_row(48, "实收资本（或股本）", "paid_in_capital", code="3001"),
        std_row(49, "资本公积", "capital_reserve", code="3002"),
        std_row(50, "盈余公积", "surplus_reserve", code="3101"),
        std_row(51, "未分配利润", "retained_earnings"),
        std_row(52, "所有者权益（或股东权益）合计", "equity_total", kind="subtotal"),
        std_row(53, "负债和所有者权益（或股东权益）总计", "liability_equity_total", kind="total"),
    ]

    # 权益三行（未分配利润 / 权益合计 / 右侧总计）双列改用残差口径
    opening_assets = d2(opening.get("asset_total", Decimal("0")))
    for row in std_rights:
        if row.name == "未分配利润":
            row.openingAmount = opening_retained
            row.currentAmount = current_retained_std
        elif row.name == "所有者权益（或股东权益）合计":
            row.openingAmount = opening_equity_total
            row.currentAmount = current_equity_total
        elif row.name == "负债和所有者权益（或股东权益）总计":
            row.openingAmount = opening_assets
            row.currentAmount = total_assets

    standard = BalanceSheetStandard(
        assets=std_assets,
        rights=std_rights,
        # 科目口径（3103/3104 直接取数）是否天然平衡：存在未月结/年结月份时为 False，
        # 此时残差列与 boss 视图的权益合计会有差异，前端据此展示提示条。
        balanced=(
            total_assets == d2(balance.get("liability_equity_total", Decimal("0")))
            and opening_assets == d2(opening.get("liability_equity_total", Decimal("0")))
        ),
        openingKnown=statement.year_start_known,
    )

    return BalanceSheetResponse(
        month=req.month,
        periodType=req.periodType,
        period=period,
        assets=assets,
        liabilities=liabilities,
        equity=equity,
        totalAssets=total_assets,
        totalLiabilities=total_liabilities,
        totalEquity=total_equity,
        isBalanced=total_assets == total_liabilities + total_equity,
        standard=standard,
    )


@router.post("/report/cash-flow", response_model=CashFlowResponse)
async def cash_flow(
    req: CashFlowRequest,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    """现金流量表：仅从已过账凭证的现金科目及对方科目归集；支持月报/季报。"""
    period = _period_label(req.month, req.periodType)
    statement = await build_statement_data(ctx.user_id, ctx.company_id, period, req.periodType)
    cash = statement.cash_current
    balance_sheet_cash = d2(statement.balance_current.get("cash", Decimal("0")))

    def cfi(cat: str, desc: str, inflow: Decimal = Decimal("0"), outflow: Decimal = Decimal("0")):
        return CashFlowItem(
            category=cat, description=desc,
            inflow=d2(inflow), outflow=d2(outflow),
            netAmount=d2(inflow - outflow),
        )

    operating = [
        cfi("经营活动", "销售产成品、商品、提供劳务收到的现金", cash["sales_cash"]),
        cfi("经营活动", "收到其他与经营活动有关的现金", cash["other_operating_in"]),
        cfi("经营活动", "购买原材料、商品、接受劳务支付的现金", outflow=cash["purchase_cash"]),
        cfi("经营活动", "支付的职工薪酬", outflow=cash["salary_cash"]),
        cfi("经营活动", "支付的税费", outflow=cash["tax_cash"]),
        cfi("经营活动", "支付其他与经营活动有关的现金", outflow=cash["other_operating_out"]),
    ]
    investing = [
        cfi("投资活动", "收回投资收到的现金", cash["investment_in"]),
        cfi("投资活动", "取得投资收益收到的现金", cash["investment_income"]),
        cfi("投资活动", "处置固定资产、无形资产和其他非流动资产收回的现金净额", cash["asset_disposal_cash"]),
        cfi("投资活动", "投资支付的现金", outflow=cash["investment_out"]),
        cfi("投资活动", "购建固定资产、无形资产和其他非流动资产支付的现金", outflow=cash["fixed_asset_cash"]),
    ]
    financing = [
        cfi("筹资活动", "取得借款收到的现金", cash["borrow_cash"]),
        cfi("筹资活动", "吸收投资者投资收到的现金", cash["capital_cash"]),
        cfi("筹资活动", "偿还借款本金支付的现金", outflow=cash["repay_borrow_cash"]),
        cfi("筹资活动", "偿还借款利息支付的现金", outflow=cash["interest_cash"]),
        cfi("筹资活动", "分配利润支付的现金", outflow=cash["profit_distribution_cash"]),
    ]

    op_net = d2(cash["operating_net"])
    inv_net = d2(cash["investing_net"])
    fin_net = d2(cash["financing_net"])
    net_increase = d2(cash["net_increase"])
    opening_cash = d2(cash["opening_cash"])
    ending_cash = d2(cash["ending_cash"])
    classification_difference = d2(op_net + inv_net + fin_net - net_increase)
    roll_forward_difference = d2(opening_cash + net_increase - ending_cash)
    balance_sheet_difference = d2(ending_cash - balance_sheet_cash)

    return CashFlowResponse(
        month=req.month,
        periodType=req.periodType,
        period=period,
        operating=operating,
        investing=investing,
        financing=financing,
        operatingNet=d2(op_net),
        investingNet=d2(inv_net),
        financingNet=d2(fin_net),
        netIncrease=net_increase,
        openingCash=opening_cash,
        endingCash=ending_cash,
        balanceSheetCash=balance_sheet_cash,
        classificationDifference=classification_difference,
        cashRollForwardDifference=roll_forward_difference,
        balanceSheetCashDifference=balance_sheet_difference,
        classificationBalanced=classification_difference == 0,
        cashRollForwardBalanced=roll_forward_difference == 0,
        balanceSheetCashBalanced=balance_sheet_difference == 0,
    )


@router.post("/report/equity-changes")
async def equity_changes(
    req: EquityChangeRequest,
    ctx: AuthContext = Depends(require_auth),
):
    """所有者权益变动表（小企业准则简化年度版，口径见 equity_service 模块注释）。"""
    return await get_equity_changes(ctx.company_id, req.year)


def _filter_month(entries: list, month: str) -> list:
    """Filter entries by occurDate prefix (YYYY-MM)."""
    return [e for e in entries if (e.get("occurDate") or "").startswith(month)]


def _compute_totals(entries: list) -> tuple:
    income = sum(e.get("amount", 0) for e in entries if e.get("direction") == "income")
    expense = sum(e.get("amount", 0) for e in entries if _is_pnl_expense(e))
    profit = income - expense
    return d2(income), d2(expense), d2(profit)


def _category_breakdown(entries: list) -> dict:
    breakdown = {}
    for e in entries:
        cat = e.get("category", "其他")
        direction = e.get("direction", "expense")
        key = f"{direction}:{cat}"
        breakdown[key] = breakdown.get(key, 0) + e.get("amount", 0)
    return breakdown


def _compute_change(base: Decimal, compare: Decimal) -> Optional[Decimal]:
    if base and base != 0:
        return d2((compare - base) / base * Decimal("100"))
    return None


@router.post("/report/comparison", response_model=ComparisonResponse)
async def comparison(
    req: ComparisonRequest,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    """同比/环比分析"""
    entries = await _authoritative_entries(session, ctx)

    base_entries = _filter_month(entries, req.base_month)

    # Determine compare month
    base_year = int(req.base_month[:4])
    base_month = int(req.base_month[5:7])
    if req.compare_mode == "mom":
        if base_month == 1:
            compare_month = f"{base_year - 1}-12"
        else:
            compare_month = f"{base_year}-{base_month - 1:02d}"
    else:  # yoy
        compare_month = f"{base_year - 1}-{base_month:02d}"

    compare_entries = _filter_month(entries, compare_month)

    base_inc, base_exp, base_prof = _compute_totals(base_entries)
    comp_inc, comp_exp, comp_prof = _compute_totals(compare_entries)

    # Category breakdown
    base_cats = _category_breakdown(base_entries)
    comp_cats = _category_breakdown(compare_entries)

    all_cats = set(list(base_cats.keys()) + list(comp_cats.keys()))
    breakdown = []
    for cat in sorted(all_cats):
        b_amt = d2(base_cats.get(cat, 0))
        c_amt = d2(comp_cats.get(cat, 0))
        change = _compute_change(b_amt, c_amt)
        breakdown.append(ComparisonItem(
            category=cat,
            base_amount=b_amt,
            compare_amount=c_amt,
            change_percent=change,
        ))

    return ComparisonResponse(
        base_month=req.base_month,
        compare_month=compare_month,
        base_income=base_inc,
        base_expense=base_exp,
        base_profit=base_prof,
        compare_income=comp_inc,
        compare_expense=comp_exp,
        compare_profit=comp_prof,
        income_change_percent=_compute_change(base_inc, comp_inc),
        expense_change_percent=_compute_change(base_exp, comp_exp),
        profit_change_percent=_compute_change(base_prof, comp_prof),
        category_breakdown=breakdown,
    )


class AIDiagnosisRequest(BaseModel):
    month: str
    forceRefresh: bool = False


@router.get("/report/ai-diagnosis")
async def get_cached_ai_diagnosis(
    month: str = Query(..., description="账期 YYYY-MM"),
    light: bool = Query(False, description="轻量轮询：仅读缓存与 AI 升级状态，跳过指纹重算"),
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    """只读获取已缓存的月度 CFO 经营诊断（绝不触发 LLM 消耗，附带账务指纹过期检测）。"""
    from services.cfo_report_service import get_cached_cfo_report

    cached = await get_cached_cfo_report(
        session,
        ctx.user_id,
        ctx.company_id,
        month,
        check_stale=not light,
    )
    return {"exists": cached is not None, "report": cached}


@router.post("/report/ai-diagnosis")
async def ai_diagnosis(
    req: AIDiagnosisRequest,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    """AI 财务官月度深度经营诊断（5 维权威事实包 + 结构化 JSON + 指纹缓存）。"""
    from services.cfo_report_service import generate_cfo_report

    return await generate_cfo_report(
        session,
        ctx.user_id,
        ctx.company_id,
        req.month,
        force_refresh=req.forceRefresh,
    )


class CfoPdfRequest(BaseModel):
    month: str


@router.post("/report/cfo-pdf")
async def export_cfo_report_pdf(
    req: CfoPdfRequest,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    """导出独立《月度 CFO 经营简报 PDF》（优先使用已缓存报告，无缓存时用确定性事实简报，不消耗 LLM）。"""
    from services.cfo_report_pdf_service import render_cfo_report_pdf
    from services.cfo_report_service import (
        _attach_meta,
        _build_fallback_report,
        build_cfo_facts,
        get_cached_cfo_report,
    )

    report = await get_cached_cfo_report(session, ctx.user_id, ctx.company_id, req.month)
    if report is None:
        facts, fp = await build_cfo_facts(session, ctx.user_id, ctx.company_id, req.month)
        report = _attach_meta(
            _build_fallback_report(facts),
            month=req.month,
            facts=facts,
            data_fingerprint=fp,
            generated_at=_now_iso(),
            cached=False,
            is_stale=False,
            source="deterministic_fallback",
        )
    company_name = str((report.get("facts") or {}).get("companyName") or "")
    pdf_bytes = await asyncio.to_thread(
        render_cfo_report_pdf,
        report,
        company_name=company_name,
        month=req.month,
    )
    filename = f"CFO经营简报_{req.month}.pdf"
    encoded = quote(filename)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f"attachment; filename=\"cfo_report_{req.month}.pdf\"; filename*=UTF-8''{encoded}",
        },
    )


@router.post("/report/cash-forecast", response_model=CashForecastResponse)
async def cash_forecast(
    req: CashForecastRequest,
    ctx: AuthContext = Depends(require_auth),
):
    """滚动现金流预测（30 / 60 / 90 天，支持乐观/基准/悲观压力测试）。"""
    result = await calculate_cash_forecast(
        ctx.company_id,
        as_of=req.as_of,
        horizon_days=req.horizon_days,
        scenario=req.scenario,
    )
    return CashForecastResponse(**result)


@router.get("/report/cash-forecast-config")
async def get_forecast_config(
    ctx: AuthContext = Depends(require_auth),
):
    """获取公司的现金流预测与周期性收支配置。"""
    return await get_cash_forecast_config(ctx.company_id)


@router.put("/report/cash-forecast-config")
async def update_forecast_config(
    payload: CashForecastConfigPayload,
    ctx: AuthContext = Depends(require_posting_role),
):
    """更新公司的现金流预测与周期性收支配置。"""
    saved = await save_cash_forecast_config(ctx.company_id, payload.model_dump())
    return saved


@router.post("/report/attribution", response_model=BusinessAttributionResponse)
async def business_attribution(
    req: BusinessAttributionRequest,
    ctx: AuthContext = Depends(require_auth),
):
    """业务波动归因分析与利现差额桥（Profit-to-Cash Bridge）。"""
    result = await get_business_attribution(
        ctx.company_id,
        base_month=req.base_month,
        compare_mode=req.compare_mode,
    )
    return BusinessAttributionResponse(**result)


def _now_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()
