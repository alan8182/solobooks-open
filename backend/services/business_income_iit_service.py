# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""经营所得个人所得税（个人独资企业 / 个体工商户）测算引擎。

适用口径（与计划文档 plans/business-income-iit-plan.md 一致）：

- **只服务查账征收**；核定征收（定期定额/核定应税所得率）不属于服务范围。
- 计税依据 = 收入总额 − 成本费用 − 损失（P1 直接取利润表累计利润总额，
  纳税调整——业主工资调增、无票支出等——属 P2 汇算范围）。
- 税率：5%–35% 五级超额累进 + 速算扣除数（经营所得税率表，
  **不是**综合所得税率表）。
- 减半：个体工商户年应纳税所得额不超过 200 万元的部分减半征收
  （财政部 税务总局公告 2023 年第 12 号，政策执行至 2027-12-31）；
  **个人独资企业不享受减半**。
- 预缴按**累计**应纳税所得额取税率表（国家税务总局公告 2019 年第 46 号
  预缴口径），不是单期独立计算。
- 预缴 A 表期限：月报次月 15 日内 / 季报季终后 15 日内；
  汇算 B 表：次年 3 月 31 日前（与企税 5-31 无关）。

计算结果是申报底稿的"系统测算默认值"，正式申报以电子税务局为准。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from core.money import ZERO, money
from services.company_entity_service import (
    ENTITY_INDIVIDUAL_BUSINESS,
    ENTITY_LTD,
    normalize_entity_type,
)

# 经营所得个人所得税税率表（年应纳税所得额，元）
# (级距上限 None=无上限, 税率, 速算扣除数)
PROGRESSIVE_BRACKETS: tuple[tuple[Decimal | None, Decimal, Decimal], ...] = (
    (Decimal("30000"), Decimal("0.05"), ZERO),
    (Decimal("90000"), Decimal("0.10"), Decimal("1500")),
    (Decimal("300000"), Decimal("0.20"), Decimal("10500")),
    (Decimal("500000"), Decimal("0.30"), Decimal("40500")),
    (None, Decimal("0.35"), Decimal("65500")),
)

# 个体工商户经营所得减半：年应纳税所得额不超过 200 万的部分（2023-12 号公告）
HALVING_CAP = Decimal("2000000")
HALVING_POLICY_END = date(2027, 12, 31)

INCOME_ACCOUNT_CODES = ("5001", "5051")


@dataclass
class BusinessIncomeTaxResult:
    taxable_income: Decimal
    tax: Decimal
    halving_reduction: Decimal
    rate: Decimal
    bracket_label: str
    halving_applied: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "taxableIncome": self.taxable_income,
            "tax": self.tax,
            "halvingReduction": self.halving_reduction,
            "rate": self.rate,
            "bracketLabel": self.bracket_label,
            "halvingApplied": self.halving_applied,
        }


def progressive_tax(taxable_income: Decimal) -> Decimal:
    """按年应纳税所得额计算经营所得税额（五级超额累进 + 速算扣除数）。"""
    taxable = money(max(Decimal("0"), taxable_income))
    for cap, rate, quick_deduction in PROGRESSIVE_BRACKETS:
        if cap is None or taxable <= cap:
            return money(taxable * rate - quick_deduction)
    return ZERO


def halving_eligible(entity_type: str, as_of: date | None = None) -> bool:
    """个体工商户且在减半政策执行期内（至 2027-12-31）。个人独资企业不享受。"""
    normalized = normalize_entity_type(entity_type)
    if normalized != ENTITY_INDIVIDUAL_BUSINESS:
        return False
    if as_of is None:
        as_of = date.today()
    return as_of <= HALVING_POLICY_END


def _bracket_label(taxable: Decimal) -> tuple[Decimal, str]:
    for cap, rate, quick in PROGRESSIVE_BRACKETS:
        if cap is None or taxable <= cap:
            upper = "以上" if cap is None else f"{cap:,.0f}"
            return rate, f"不超过 {upper} 元部分" if cap is not None else f"超过 500,000 元部分（{rate:.0%}）"
    return PROGRESSIVE_BRACKETS[-1][1], ""


def tax_payable(
    taxable_income: Decimal,
    entity_type: str,
    as_of: date | None = None,
) -> BusinessIncomeTaxResult:
    """应纳税额：全额计税；个体户对 ≤200 万部分的对应税额减半。

    减半的精确实现：应纳税所得额超过 200 万时，超过部分对应的税额
    （全额税 − 200 万级距税）不减半，200 万以内部分对应的税额减半。
    """
    taxable = money(max(Decimal("0"), taxable_income))
    full_tax = progressive_tax(taxable)
    if full_tax <= ZERO:
        rate, label = PROGRESSIVE_BRACKETS[0][1], "不超过 30,000 元部分"
        return BusinessIncomeTaxResult(taxable, ZERO, ZERO, rate, label, False)

    if not halving_eligible(entity_type, as_of):
        rate, label = _bracket_label(taxable)
        return BusinessIncomeTaxResult(taxable, full_tax, ZERO, rate, label, False)

    if taxable <= HALVING_CAP:
        tax = money(full_tax * Decimal("0.5"))
    else:
        tax_at_cap = progressive_tax(HALVING_CAP)
        tax = money(tax_at_cap * Decimal("0.5") + (full_tax - tax_at_cap))
    rate, label = _bracket_label(taxable)
    return BusinessIncomeTaxResult(taxable, tax, money(full_tax - tax), rate, label, True)


def _extract_filed_tax_amount(evidence: Any) -> Decimal:
    """从申报回执 JSON 中提取实缴税额（reportedMetrics.actualTaxPayable → reconciliation.reportedTaxAmount → reportedAmount）。"""
    if not isinstance(evidence, dict):
        return ZERO
    candidates = (
        (evidence.get("reportedMetrics") or {}).get("actualTaxPayable")
        if isinstance(evidence.get("reportedMetrics"), dict)
        else None,
        (evidence.get("reconciliation") or {}).get("reportedTaxAmount")
        if isinstance(evidence.get("reconciliation"), dict)
        else None,
        evidence.get("reportedAmount"),
    )
    for raw in candidates:
        if raw is None or str(raw).strip() == "":
            continue
        try:
            return max(ZERO, money(raw))
        except Exception:  # noqa: BLE001 —— 异常脏数据按 0 兜底
            continue
    return ZERO


async def _sum_prepaid_business_iit(
    company_id: str,
    fiscal_year: int,
    *,
    before_date: date | None = None,
    period_end: date | None = None,
) -> tuple[Decimal, str]:
    """汇总本年度经营所得已预缴税额（往期已申报 A 表回执 + 同年度期初备忘 prepaidCitTax）。"""
    from sqlalchemy import select
    from db.models import FilingDeadline
    from db.session import session_scope
    from services.cit_tax_opening import get_tax_opening_memo, tax_opening_fiscal_year
    from services.tax_filing_export_service import parse_period

    receipts_total = ZERO
    try:
        async with session_scope() as session:
            rows = (
                await session.execute(
                    select(FilingDeadline).where(
                        FilingDeadline.company_id == company_id,
                        FilingDeadline.tax_kind == "business_income_iit_prepay",
                        FilingDeadline.status == "filed",
                        FilingDeadline.period.like(f"{fiscal_year}-%"),
                    )
                )
            ).scalars().all()
        for row in rows:
            if before_date is not None:
                p = str(row.period or "")
                ptype = "quarter" if "Q" in p.upper() else "month"
                try:
                    if parse_period(p, ptype).end >= before_date:
                        continue
                except ValueError:
                    continue
            receipts_total = money(receipts_total + _extract_filed_tax_amount(row.filed_evidence))
    except Exception:  # noqa: BLE001 —— 无征期表或查询异常时降级为 0
        receipts_total = ZERO

    opening_prepaid = ZERO
    memo = await get_tax_opening_memo(company_id)
    if memo and tax_opening_fiscal_year(memo) == fiscal_year:
        include_opening = True
        start_period = str(memo.get("startPeriod") or "").strip()
        if period_end is not None and len(start_period) >= 7:
            try:
                opening_start = parse_period(start_period[:7], "month").start
                if period_end < opening_start:
                    include_opening = False
            except ValueError:
                include_opening = True
        if include_opening:
            try:
                opening_prepaid = max(money(memo.get("prepaidCitTax") or 0), ZERO)
            except Exception:  # noqa: BLE001
                opening_prepaid = ZERO

    total = money(receipts_total + opening_prepaid)
    if receipts_total > ZERO and opening_prepaid > ZERO:
        source = "filed_receipts+opening_memo"
    elif receipts_total > ZERO:
        source = "filed_receipts"
    elif opening_prepaid > ZERO:
        source = "opening_memo"
    else:
        source = "none"
    return total, source


async def build_prepayment_assist(user_id: str, company_id: str, period: str) -> dict[str, Any]:
    """经营所得 A 表预缴作业包（累计口径）。

    period 支持 ``YYYY-MM``（月报）与 ``YYYY-Qn``（季报）——两种口径的
    ``profit_ytd`` 都是「年初至本期末」的累计数，符合 46 号公告的
    累计预缴法。已预缴税额自动汇总本年往期已申报回执与同年度期初备忘。
    """
    from services.tax_filing_export_service import build_statement_data, parse_period

    entity_type = await _entity_type(user_id, company_id)
    if normalize_entity_type(entity_type) == ENTITY_LTD:
        return {"applicable": False, "reason": "entity_type_not_applicable"}

    period_type = "quarter" if "Q" in (period or "").upper() else "month"
    statement = await build_statement_data(user_id, company_id, period, period_type)
    period_range = parse_period(period, period_type)

    # 收入取不含税口径（与利润表一致），成本费用为损益支出合计
    revenue = money(statement.profit_ytd.get("revenue") or ZERO)
    profit_total = money(statement.profit_ytd.get("total_profit") or ZERO)
    net_profit = money(statement.profit_ytd.get("net_profit") or ZERO)
    expenses = money(revenue - profit_total)

    # 计税依据 = 收入总额 − 成本费用 − 损失 ≈ 利润总额（P1 无纳税调整）
    # 不为负（亏损时可结转弥补，预缴不退税）
    taxable = max(Decimal("0"), profit_total)
    result = tax_payable(taxable, entity_type, period_range.end)
    previously_paid, prepaid_source = await _sum_prepaid_business_iit(
        company_id,
        period_range.start.year,
        before_date=period_range.start,
        period_end=period_range.end,
    )
    suggested_payable = money(max(Decimal("0"), result.tax - previously_paid))

    notes = _notes(entity_type, taxable)
    if previously_paid > ZERO:
        notes.append(
            f"已自动汇总本年往期已申报回执/期初已预缴 {previously_paid} 元并抵减应缴税额；"
            "如与自然人电子税务局实际已预缴数不一致，请以税局为准。"
        )

    cycle = "quarter" if period_type == "quarter" else "month"
    return {
        "applicable": True,
        "period": period,
        "periodType": period_type,
        "filingCycle": cycle,
        "entityType": normalize_entity_type(entity_type),
        "revenue": revenue,
        "expenses": expenses,
        "profitTotal": profit_total,
        "netProfit": net_profit,
        **result.as_dict(),
        "previouslyPaid": previously_paid,
        "previouslyPaidSource": prepaid_source,
        "suggestedPayable": suggested_payable,
        "notes": notes,
    }


def _notes(entity_type: str, taxable: Decimal) -> list[str]:
    label = "个体工商户" if normalize_entity_type(entity_type) == ENTITY_INDIVIDUAL_BUSINESS else "个人独资企业"
    notes = [
        "本卡按查账征收口径测算；核定征收（定期定额/核定应税所得率）不适用本系统。",
        "累计应纳税所得额为系统按账面利润测算，业主本人工资不得税前扣除，"
        "汇算时需调增（B 表汇算作业包见本卡下方）。",
        "已预缴税额请按上期申报回执填写核对。",
        MULTI_SOURCE_C_TABLE_NOTE,
    ]
    if halving_eligible(entity_type):
        notes.append(
            f"{label}年应纳税所得额不超过 200 万元的部分减半征收（政策至 2027-12-31），"
            "已按减半口径测算。"
        )
    elif normalize_entity_type(entity_type) == ENTITY_INDIVIDUAL_BUSINESS:
        notes.append("累计应纳税所得额已超 200 万元，超出部分不减半。")
    else:
        notes.append("个人独资企业不适用「200 万以下减半」优惠，已按全额测算。")
    return notes


async def _entity_type(user_id: str, company_id: str) -> str:
    from services.account_service import get_company

    payload = await get_company(company_id) or {}
    return normalize_entity_type(payload.get("type"))


def annual_due_date(fiscal_year: int) -> date:
    """B 表汇算清缴截止：次年 3 月 31 日。与企税 5-31 无关，不可复用。"""
    return date(fiscal_year + 1, 3, 31)


# ── B 表：年度汇算清缴 ──


async def _annual_expense_scan(
    company_id: str,
    fiscal_year: int,
    profit_ytd: dict[str, Any] | None = None,
    *,
    entity_type: str = "individual_business",
    exclude_salary: Decimal = ZERO,
    pre_deductions: Decimal = ZERO,
    prior_year_loss: Decimal = ZERO,
) -> dict[str, Any]:
    """年度费用扫描：复用 CIT 确定性调增引擎，并统计全年人力成本发放基数。

    无票支出、招待费 60%/5‰ 限额、广宣费 15% 限额、三项经费（14%/2%/2.5%）、
    公益性捐赠（30%）、罚款滞纳金统一复用 ``build_cit_adjustments``
    （《个体工商户个人所得税计税办法》第 27 条及财税〔2019〕99 号），
    不二次发明规则；人力成本按 sourceType 精确筛选：工资模块四张凭证
    （salary_accrual / salary_pay / salary_social / salary_iit）的 category
    都是"人力成本"，只有 sourceType="salary_pay" 才是真正的工资发放额。
    手工录入的"人力成本"凭证（无 sourceType 或 sourceType=manual）仍按原口径计入。
    """
    from db.session import session_scope
    from services.accounting_core_service import posted_entries_for_reports
    from services.cit_adjustment_service import (
        _entry_amount,
        _entry_text,
        _in_period,
        build_cit_adjustments,
    )
    from services.cit_carryforward_service import compute_carryforward_ledger
    from services.cit_tax_opening import get_tax_opening_memo

    period_start = f"{fiscal_year}-01-01"
    period_end = f"{fiscal_year}-12-31"
    async with session_scope() as session:
        entries = await posted_entries_for_reports(session, company_id)

    year_entries = [
        entry for entry in entries
        if _in_period(entry, period_start, period_end)
    ]

    salary_paid = ZERO
    for entry in year_entries:
        if entry.get("direction") != "expense":
            continue
        amount = _entry_amount(entry)
        if amount <= ZERO:
            continue
        source_type = _entry_text(entry, "sourceType")
        if source_type in ("salary_pay", "annual_bonus_pay"):
            salary_paid += amount
        elif source_type in ("", "manual") and _entry_text(entry, "category") == "人力成本":
            salary_paid += amount

    tax_memo = await get_tax_opening_memo(company_id)
    ledger = compute_carryforward_ledger(
        entries,
        fiscal_year,
        profit_ytd or {},
        entity_type=entity_type,
        opening_memo=tax_memo,
        target_exclude_salary=exclude_salary,
        target_period_end=period_end,
    )
    cit_adjustments = build_cit_adjustments(
        year_entries,
        profit_ytd or {},
        period_start,
        period_end,
        entity_type=entity_type,
        exclude_salary=exclude_salary,
        pre_deductions=pre_deductions,
        prior_year_loss=prior_year_loss,
        carryforward_ledger=ledger,
    )
    undocumented_item = next(
        (item for item in cit_adjustments.get("items") or [] if item.get("code") == "A105000-30"),
        None,
    )
    undocumented = money(undocumented_item["amount"]) if undocumented_item else ZERO
    undocumented_detail = list(undocumented_item.get("detail") or []) if undocumented_item else []

    return {
        "undocumented": undocumented,
        "undocumentedDetail": undocumented_detail,
        "salaryPaid": money(salary_paid),
        "citAdjustments": cit_adjustments,
    }


# C 表：两处以上取得经营所得需合并申报（系统无外部数据源，仅提示）
MULTI_SOURCE_C_TABLE_NOTE = (
    "如果您在两处以上取得经营所得（如多家个体户/个独），年度需合并各处所得"
    "办理汇总年度申报（C 表），本表仅覆盖单一主体的所得。"
)


async def build_annual_settlement_assist(
    user_id: str,
    company_id: str,
    fiscal_year: int,
    *,
    owner_salary: Decimal | None = None,
    statutory_deduction: Decimal | None = None,
    special_deductions: Decimal = ZERO,
    special_additional_deductions: Decimal = ZERO,
    other_deductions: Decimal = ZERO,
    prepaid_total: Decimal | None = None,
    prior_year_loss: Decimal | None = None,
) -> dict[str, Any]:
    """经营所得 B 表汇算清缴作业包（年度口径）。

    应纳税所得额 = 利润总额 + 纳税调增（业主工资不得扣除、招待费 60%/5‰ 超限额、
    广宣费 15% 超限额、三项经费 14%/2%/2.5% 超限额、公益性捐赠 30% 超限额、
    罚款滞纳金、无票支出）− 扣除（减除费用 6 万/年、专项扣除、专项附加扣除、其他）
    − 弥补以前年度亏损（5 年内有效）。

    业主工资来源（自动优先、手工兜底）：
    - ``owner_salary`` 显式传入 → 手工确认口径（ownerSalarySource=manual）；
    - 未传入 → 自动取名册 is_owner 员工的年度应发工资合计
      （ownerSalarySource=auto）；名册未标记业主时为 0，卡片提示去标记。
    """
    from services.account_service import get_company
    from services.cit_tax_opening import get_tax_opening_memo, tax_opening_fiscal_year
    from services.tax_filing_export_service import build_statement_data

    entity_type = normalize_entity_type((await get_company(company_id) or {}).get("type"))
    if entity_type == ENTITY_LTD:
        return {"applicable": False, "reason": "entity_type_not_applicable"}

    # 年度累计 = Q4 季度视图的 profit_ytd（fiscal_year_start..12-31）
    statement = await build_statement_data(user_id, company_id, f"{fiscal_year}-Q4", "quarter")
    revenue = money(statement.profit_ytd.get("revenue") or ZERO)
    profit_total = money(statement.profit_ytd.get("total_profit") or ZERO)

    owner_salary_source = "manual"
    if owner_salary is None:
        owner_salary_source = "auto"
        owner_salary = await _auto_owner_salary(company_id, fiscal_year)
    owner_salary = money(max(Decimal("0"), owner_salary or ZERO))

    statutory = money(Decimal("60000") if statutory_deduction is None else max(Decimal("0"), statutory_deduction))
    deductions = money(
        statutory
        + max(Decimal("0"), special_deductions or ZERO)
        + max(Decimal("0"), special_additional_deductions or ZERO)
        + max(Decimal("0"), other_deductions or ZERO)
    )

    tax_memo = await get_tax_opening_memo(company_id)
    if prior_year_loss is None:
        if tax_memo and tax_opening_fiscal_year(tax_memo) == fiscal_year:
            prior_loss_available = max(money(tax_memo.get("priorYearLoss") or 0), ZERO)
            prior_loss_source = "auto" if prior_loss_available > ZERO else "none"
        else:
            prior_loss_available = ZERO
            prior_loss_source = "none"
    else:
        prior_loss_available = money(max(Decimal("0"), prior_year_loss or ZERO))
        prior_loss_source = "manual"

    scan = await _annual_expense_scan(
        company_id,
        fiscal_year,
        statement.profit_ytd,
        entity_type=entity_type,
        exclude_salary=owner_salary,
        pre_deductions=deductions,
        prior_year_loss=prior_loss_available,
    )
    undocumented = money(scan.get("undocumented") or ZERO)
    undocumented_detail = list(scan.get("undocumentedDetail") or [])
    salary_paid = money(scan.get("salaryPaid") or ZERO)
    cit_adjustments = scan.get("citAdjustments") or {}
    adj_items = list(cit_adjustments.get("items") or [])
    adj_by_code = {item.get("code"): money(item.get("amount") or ZERO) for item in adj_items}
    entertainment_excess = adj_by_code.get("A105000-14", ZERO)
    advertising_excess = adj_by_code.get("A105000-16", ZERO)
    welfare_excess = adj_by_code.get("A105000-02", ZERO)
    union_excess = adj_by_code.get("A105000-03", ZERO)
    education_excess = adj_by_code.get("A105000-04", ZERO)
    donation_excess = adj_by_code.get("A105000-17", ZERO)
    fines_and_penalties = adj_by_code.get("A105000-19", ZERO)
    mixed_use_excess = adj_by_code.get("IIT-MIXED-40", ZERO)
    salary_base = money(cit_adjustments.get("salaryBase") or ZERO)
    carryforward_decrease = money(cit_adjustments.get("totalDecrease") or ZERO)
    carryforward_ledger = list(cit_adjustments.get("carryforwardLedger") or [])

    net_adj = cit_adjustments.get("netAdjustment")
    if net_adj is None:
        net_adj = cit_adjustments.get("totalIncrease") or ZERO
    addbacks = money(owner_salary + money(net_adj))

    # 法定 B 表顺序：第 41 栏纳税调整后所得 → 第 42 栏弥补以前年度亏损 → 第 43-46 栏减除费用及专项扣除
    adjusted_income = money(profit_total + addbacks)
    loss_deducted = min(prior_loss_available, max(Decimal("0"), adjusted_income))
    taxable = max(Decimal("0"), money(adjusted_income - loss_deducted - deductions))
    result = tax_payable(taxable, entity_type, date(fiscal_year, 12, 31))
    if prepaid_total is None:
        prepaid, prepaid_source = await _sum_prepaid_business_iit(company_id, fiscal_year)
    else:
        prepaid = money(max(Decimal("0"), prepaid_total or ZERO))
        prepaid_source = "manual"
    balance = money(result.tax - prepaid)

    notes = [
        "应纳税所得额 = 账面利润 + 业主工资等纳税调增 − 减除费用与专项（附加）扣除，"
        "最终以电子税务局 B 表申报为准。",
        "业主/投资者本人的工资不得税前扣除，须全额调增；下方工资总额为账面全年发放数，"
        "请确认其中业主本人的部分后填入调增额。",
        MULTI_SOURCE_C_TABLE_NOTE,
    ]
    if statutory_deduction is None:
        notes.append(
            "已默认扣除减除费用 6 万/年；若业主已在工资薪金综合所得中扣除过 6 万，"
            "本表不得重复扣除，请把减除费用改为 0。"
        )
    if entertainment_excess > ZERO:
        notes.append(
            f"业务招待费超限额调增 {entertainment_excess} 元（按发生额 60% 与销售收入 5‰ 孰低扣除）。"
        )
    if advertising_excess > ZERO:
        notes.append(
            f"广告费和业务宣传费超限额调增 {advertising_excess} 元（超过销售收入 15% 部分可结转以后年度扣除）。"
        )
    if welfare_excess > ZERO:
        notes.append(
            f"职工福利费超限额调增 {welfare_excess} 元（按从业人员工资薪金总额 {salary_base} 元的 14% 限额扣除；"
            "业主本人相关费用可按当地上年度社平工资 3 倍为基数核算，请以电子税务局申报为准）。"
        )
    if union_excess > ZERO:
        notes.append(
            f"工会经费超限额调增 {union_excess} 元（按从业人员工资薪金总额 {salary_base} 元的 2% 限额扣除）。"
        )
    if education_excess > ZERO:
        notes.append(
            f"职工教育经费超限额调增 {education_excess} 元（个体户/个独按从业人员工资薪金总额 {salary_base} 元的 2.5% 扣除，超额可结转以后年度）。"
        )
    if donation_excess > ZERO:
        notes.append(
            f"公益性捐赠超限额调增 {donation_excess} 元（按扣除捐赠前应纳税所得额 30% 限额扣除；"
            "仅限公益捐赠票据且不得与综合所得重复扣除，直接捐赠须全额调增）。"
        )
    if fines_and_penalties > ZERO:
        notes.append(
            f"罚款、滞纳金 {fines_and_penalties} 元不得税前扣除，已全额调增。"
        )
    if undocumented > ZERO:
        notes.append(
            f"年度无票支出 {undocumented} 元已全额调增，取得合规凭证后可调减。"
        )
    if mixed_use_excess > ZERO:
        notes.append(
            f"生产经营与家庭混用费用不可扣除部分（60%）已调增 {mixed_use_excess} 元（依据 35 号令第 16 条，40% 准予扣除）。"
        )
    if carryforward_decrease > ZERO:
        notes.append(
            f"本年已自动抵减以前年度跨年结转费用 {carryforward_decrease} 元（含广宣费/职工教育经费结转，已计入纳税调减）。"
        )
    if profit_total < ZERO:
        notes.append(
            "账面亏损：经营所得可按规定结转以后年度弥补（最长 5 年），本年度预缴部分可申请退税。"
        )
    if loss_deducted > ZERO:
        notes.append(
            f"已按 B 表顺序先用纳税调整后所得弥补以前年度亏损 {loss_deducted} 元（5 年内有效），"
            "再扣减减除费用与专项（附加）扣除。"
        )
    if prepaid > ZERO and prepaid_source != "manual":
        notes.append(
            f"已自动汇总本年度已申报预缴/期初已预缴 {prepaid} 元，如与自然人电子税务局实际数不一致请手工修改。"
        )
    if owner_salary_source == "auto":
        if owner_salary > ZERO:
            notes.append(
                f"业主工资调增 {owner_salary} 元来自名册「业主/投资者」标记的年度应发工资"
                "（基本工资+奖金+津贴），如与实际不符请手工修改。"
            )
        else:
            notes.append(
                "名册中没有标记「业主/投资者」的员工，业主工资调增暂按 0；"
                "请在员工名册中标记业主后重新生成，或直接手工填入调增额。"
            )

    return {
        "applicable": True,
        "fiscalYear": fiscal_year,
        "entityType": entity_type,
        "revenue": revenue,
        "profitTotal": profit_total,
        "salaryPaidTotal": salary_paid,
        "adjustments": {
            "ownerSalary": owner_salary,
            "ownerSalarySource": owner_salary_source,
            "undocumentedExpenses": undocumented,
            "undocumentedDetail": undocumented_detail,
            "entertainmentExcess": entertainment_excess,
            "advertisingExcess": advertising_excess,
            "welfareExcess": welfare_excess,
            "unionExcess": union_excess,
            "educationExcess": education_excess,
            "donationExcess": donation_excess,
            "salaryBase": salary_base,
            "finesAndPenalties": fines_and_penalties,
            "mixedUseExcess": mixed_use_excess,
            "carryforwardDecrease": carryforward_decrease,
            "carryforwardLedger": carryforward_ledger,
            "items": adj_items,
            "total": addbacks,
        },
        "deductions": {
            "statutory": statutory,
            "specialDeductions": money(max(Decimal("0"), special_deductions or ZERO)),
            "specialAdditionalDeductions": money(max(Decimal("0"), special_additional_deductions or ZERO)),
            "otherDeductions": money(max(Decimal("0"), other_deductions or ZERO)),
            "total": deductions,
        },
        "taxableIncome": taxable,
        "priorYearLoss": prior_loss_available,
        "priorYearLossDeducted": loss_deducted,
        "priorYearLossSource": prior_loss_source,
        **result.as_dict(),
        "prepaidTotal": prepaid,
        "prepaidSource": prepaid_source,
        "finalPayable": max(Decimal("0"), balance),
        "finalRefund": max(Decimal("0"), -balance),
        "notes": notes,
    }


async def _auto_owner_salary(company_id: str, fiscal_year: int) -> Decimal:
    """名册业主标记的年度应发工资合计（salary_service 异常时降级为 0）。"""
    try:
        from services.salary_service import sum_owner_salary_cost

        return await sum_owner_salary_cost(company_id, fiscal_year)
    except Exception:  # noqa: BLE001 —— 名册缺失/表结构旧不拖垮 B 表测算
        return ZERO
