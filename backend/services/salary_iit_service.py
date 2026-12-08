# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""工资薪金个人所得税（累计预扣法）试算。

工资表里的「个税代扣」原本纯手填：小微企业没有 HR，老板要自己算一个人该扣多少
税，很容易漏掉累计口径导致某个月多扣/少扣。这里按国家税务总局公告 2018 年第 61 号
的累计预扣法给出试算，结果只是建议值，最终以个税扣缴端申报数为准。

口径：
    累计应纳税所得额 = 累计收入 − 累计减除费用 − 累计专项扣除（个人社保公积金）
                       − 累计专项附加扣除 − 累计其他扣除
    本期应预扣 = 累计应纳税额 − 累计已预扣（本年前几个月实际扣的个税）
累计收入/专项扣除/已预扣取自已计提（accrued/paid）的历史工资表，草稿月份不算。
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, Optional

from core.money import ZERO, money
from services.company_entity_service import get_company_entity_type, pays_corporate_income_tax
from services.database import get_conn

OWNER_BUSINESS_INCOME_IIT_NOTICE = (
    "个体工商户/个人独资企业业主报酬属于经营所得，不得按工资薪金代扣综合所得个税"
    "（避免与经营所得 B 表调增重复缴税）；日常提款可直接走业主往来/提款，无需走工资表。"
)

# 每月基本减除费用（起征点）
BASIC_DEDUCTION = Decimal("5000.00")

# 综合所得预扣率表（累计应纳税所得额，税率，速算扣除数）
PREPAY_BRACKETS: tuple[tuple[Optional[Decimal], Decimal, str], ...] = (
    (Decimal("36000"), Decimal("0.03"), "0"),
    (Decimal("144000"), Decimal("0.10"), "2520"),
    (Decimal("300000"), Decimal("0.20"), "16920"),
    (Decimal("420000"), Decimal("0.25"), "31920"),
    (Decimal("660000"), Decimal("0.30"), "52920"),
    (Decimal("960000"), Decimal("0.35"), "85920"),
    (None, Decimal("0.45"), "181920"),
)

# 已计入成本的工资表状态：只有这些月份的收入/代扣算进累计口径
COUNTED_STATUSES = ("accrued", "paid")

# 全年一次性奖金单独计税：月度换算税率表（财政部 税务总局公告 2023 年第 30 号，延续至 2027-12-31）
# 口径：以全年一次性奖金收入 ÷ 12 得到的商数对照按月换算后的综合所得税率表确定适用税率和速算扣除数，
#      应纳税额 = 全年一次性奖金收入 × 适用税率 − 速算扣除数
ANNUAL_BONUS_MONTHLY_BRACKETS: tuple[tuple[Optional[Decimal], Decimal, str], ...] = (
    (Decimal("3000"), Decimal("0.03"), "0"),
    (Decimal("12000"), Decimal("0.10"), "210"),
    (Decimal("25000"), Decimal("0.20"), "1410"),
    (Decimal("35000"), Decimal("0.25"), "2660"),
    (Decimal("55000"), Decimal("0.30"), "4410"),
    (Decimal("80000"), Decimal("0.35"), "7160"),
    (None, Decimal("0.45"), "15160"),
)

# 年终奖单独计税 6 大跳档盲区：(低档上限, 税后追平上限, 建议安全目标)
# 落在 (low, high] 区间时，按低档上限发反而税后到手更多、公司税前支出也更少
ANNUAL_BONUS_BLIND_SPOTS: tuple[tuple[Decimal, Decimal, Decimal], ...] = (
    (Decimal("36000.00"), Decimal("38566.67"), Decimal("36000.00")),
    (Decimal("144000.00"), Decimal("160500.00"), Decimal("144000.00")),
    (Decimal("300000.00"), Decimal("318333.33"), Decimal("300000.00")),
    (Decimal("420000.00"), Decimal("447500.00"), Decimal("420000.00")),
    (Decimal("660000.00"), Decimal("706538.46"), Decimal("660000.00")),
    (Decimal("960000.00"), Decimal("1120000.00"), Decimal("960000.00")),
)


def annual_bonus_separate_tax(bonus_amount: Any) -> tuple[Decimal, Decimal, Decimal]:
    """按全年一次性奖金单独计税口径计算 (税额, 适用税率, 速算扣除数)。"""
    bonus = money(bonus_amount, allow_negative=False)
    if bonus <= ZERO:
        return ZERO, ZERO, ZERO
    # 必须保留高精度 Decimal 商数再比区间，不能先两位小数取整（36000.01/12 > 3000）
    monthly_avg = bonus / Decimal("12")
    for upper, tax_rate, quick in ANNUAL_BONUS_MONTHLY_BRACKETS:
        if upper is None or monthly_avg <= upper:
            quick_amount = money(quick)
            tax = money(bonus * tax_rate - quick_amount)
            return (tax if tax > ZERO else ZERO), tax_rate, quick_amount
    return ZERO, ZERO, ZERO


def detect_annual_bonus_blind_spot(bonus_amount: Any) -> Optional[dict[str, str]]:
    """检测年终奖单独计税是否落入「多发反而少拿」的跳档盲区。"""
    bonus = money(bonus_amount, allow_negative=False)
    if bonus <= ZERO:
        return None
    current_tax, _, _ = annual_bonus_separate_tax(bonus)
    current_net = money(bonus - current_tax)
    for low, high, safe_target in ANNUAL_BONUS_BLIND_SPOTS:
        if low < bonus <= high:
            safe_tax, _, _ = annual_bonus_separate_tax(safe_target)
            safe_net = money(safe_target - safe_tax)
            if safe_net > current_net:
                return {
                    "safeTarget": format(safe_target, ".2f"),
                    "currentNet": format(current_net, ".2f"),
                    "safeNet": format(safe_net, ".2f"),
                    "extraNetGain": format(money(safe_net - current_net), ".2f"),
                    "companySaving": format(money(bonus - safe_target), ".2f"),
                }
    return None


async def _table_exists(conn, table_name: str) -> bool:
    """跨 SQLite / PostgreSQL 兼容检查表是否存在（避免缺失表查询中止 PG 事务）。"""
    cursor = await conn.execute(
        f"SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = '{table_name}'"
    )
    return (await cursor.fetchone()) is not None


async def _load_combined_annual_bonus_prior(
    conn,
    company_id: str,
    employee_ids: list[str],
    january: str,
    end_month: str,
    *,
    inclusive_end: bool = False,
    exclude_sheet_id: Optional[str] = None,
) -> dict[str, tuple[Decimal, Decimal]]:
    """读取本年内已计提/已发放且选择「并入综合所得」的年终奖收入与已扣个税。

    单独计税（tax_mode='separate'）的年终奖不进入月度累计预扣口径，避免次年 1 月
    发上年年终奖或同年度单独计税时污染后续月份税基。
    """
    if not employee_ids:
        return {}
    if not (await _table_exists(conn, "annual_bonus_sheets") and await _table_exists(conn, "annual_bonus_records")):
        return {}
    placeholders = ", ".join("?" for _ in employee_ids)
    statuses = ", ".join("?" for _ in COUNTED_STATUSES)
    month_op = "<=" if inclusive_end else "<"
    params: list[Any] = [company_id, *employee_ids, january, end_month, *COUNTED_STATUSES]
    exclude_sql = ""
    if exclude_sheet_id:
        exclude_sql = " AND bsheet.id != ?"
        params.append(exclude_sheet_id)
    cursor = await conn.execute(
        "SELECT brec.employee_id, "
        "       COALESCE(SUM(brec.bonus_amount), 0) AS gross, "
        "       COALESCE(SUM(brec.personal_tax), 0) AS tax "
        "FROM annual_bonus_records brec "
        "JOIN annual_bonus_sheets bsheet ON bsheet.id = brec.sheet_id "
        f"WHERE bsheet.company_id = ? AND brec.employee_id IN ({placeholders}) "
        "      AND brec.tax_mode = 'combined' AND brec.bonus_amount > 0 "
        f"      AND bsheet.accrual_month >= ? AND bsheet.accrual_month {month_op} ? "
        f"      AND bsheet.status IN ({statuses}){exclude_sql} "
        "GROUP BY brec.employee_id",
        tuple(params),
    )
    rows = await cursor.fetchall()
    return {
        str(row["employee_id"]): (
            money(row["gross"] or ZERO, allow_negative=False),
            money(row["tax"] or ZERO, allow_negative=False),
        )
        for row in rows
    }


def cumulative_tax(taxable: Decimal) -> tuple[Decimal, Decimal, Decimal]:
    """按预扣率表算累计应纳税额，返回 (税额, 税率, 速算扣除数)。"""
    taxable = money(taxable, allow_negative=False)
    if taxable <= ZERO:
        return ZERO, ZERO, ZERO
    for upper, rate, quick in PREPAY_BRACKETS:
        if upper is None or taxable <= upper:
            quick_amount = money(quick)
            return money(taxable * rate - quick_amount), rate, quick_amount
    # 上面的 None 分支必然命中，兜底保持返回形态一致
    return ZERO, ZERO, ZERO


def _month_index(month: str) -> int:
    """YYYY-MM → 顺序月序号，便于算跨年跨度。"""
    year, mon = (int(part) for part in month.split("-"))
    return year * 12 + mon


def _months_inclusive(start_month: str, end_month: str) -> int:
    return max(0, _month_index(end_month) - _month_index(start_month) + 1)


def employment_start_month(month: str, hire_date: Optional[str]) -> str:
    """本年内的起算月：入职晚于 1 月就从入职当月起算减除费用。"""
    year = month.split("-")[0]
    january = f"{year}-01"
    text = str(hire_date or "").strip()
    if len(text) >= 7 and text[:4] == year:
        candidate = text[:7]
        # 入职月晚于目标月份（补发历史工资）时仍按 1 月起算，避免负数月份
        if _month_index(candidate) <= _month_index(month):
            return candidate
    return january


def resolve_start_month(month: str, hire_date: Optional[str], first_sheet_month: Optional[str]) -> str:
    """实际起算月 = max(入职月, 本账套首个已计提工资月)。

    只按 1 月起算会让年中启用的账套凭空多出几个月减除费用（5000×月数），
    把个税算成 0；而 hire_date 经常没人填。所以用「账套里该员工最早一笔已计提
    工资」兜底，没有历史时从当月（1 个月）起算。
    """
    start = employment_start_month(month, hire_date)
    floor = first_sheet_month or month
    return floor if _month_index(floor) > _month_index(start) else start


async def preview_individual_income_tax(
    company_id: str,
    employee_id: str,
    month: str,
    *,
    gross: Any,
    withheld: Any,
    special_additional: Any = None,
    other_deduction: Any = ZERO,
) -> Dict[str, Any]:
    """试算某员工在指定月份应预扣的个税。

    gross            本期应发工资（基本+奖金+津贴−考勤扣款）
    withheld         本期个人社保公积金（专项扣除）
    special_additional 月度专项附加扣除合计；None 时取员工档案
    other_deduction  其他扣除（年金、商业健康险等，月度）
    """
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT id, name, hire_date, special_additional_deduction, is_owner FROM employees "
            "WHERE company_id = ? AND id = ?",
            (company_id, employee_id),
        )
        employee = await cursor.fetchone()
        if not employee:
            raise ValueError("员工不存在")

        stored_special = money(employee["special_additional_deduction"] or ZERO, allow_negative=False)
        monthly_special = (
            stored_special if special_additional is None
            else money(special_additional, allow_negative=False)
        )
        monthly_other = money(other_deduction or ZERO, allow_negative=False)

        year = month.split("-")[0]
        january = f"{year}-01"
        statuses = ", ".join("?" for _ in COUNTED_STATUSES)
        cursor = await conn.execute(
            "SELECT COALESCE(SUM(sr.base_salary + sr.bonus + sr.allowance - sr.deduction), 0) AS gross, "
            "       COALESCE(SUM(sr.personal_social_security), 0) AS withheld, "
            "       COALESCE(SUM(sr.personal_tax), 0) AS tax, "
            "       MIN(ss.month) AS first_month "
            "FROM salary_records sr JOIN salary_sheets ss ON ss.id = sr.sheet_id "
            "WHERE ss.company_id = ? AND sr.employee_id = ? "
            f"      AND ss.month >= ? AND ss.month < ? AND ss.status IN ({statuses})",
            (company_id, employee_id, january, month, *COUNTED_STATUSES),
        )
        history = await cursor.fetchone()
        bonus_prior = await _load_combined_annual_bonus_prior(
            conn, company_id, [employee_id], january, month, inclusive_end=False
        )
    finally:
        await conn.close()

    ab_gross, ab_tax = bonus_prior.get(employee_id, (ZERO, ZERO))
    prior_gross = money((history["gross"] if history else ZERO) + ab_gross, allow_negative=False)
    prior_withheld = money(history["withheld"] if history else ZERO, allow_negative=False)
    prior_tax = money((history["tax"] if history else ZERO) + ab_tax, allow_negative=False)

    current_gross = money(gross, allow_negative=False)
    current_withheld = money(withheld, allow_negative=False)

    start_month = resolve_start_month(
        month,
        employee["hire_date"],
        str(history["first_month"]) if history and history["first_month"] else None,
    )
    months = _months_inclusive(start_month, month)

    cumulative_income = money(prior_gross + current_gross)
    cumulative_basic = money(BASIC_DEDUCTION * months)
    cumulative_withheld = money(prior_withheld + current_withheld)
    cumulative_special = money(monthly_special * months)
    cumulative_other = money(monthly_other * months)
    taxable = money(
        cumulative_income
        - cumulative_basic
        - cumulative_withheld
        - cumulative_special
        - cumulative_other
    )
    if taxable < ZERO:
        taxable = ZERO

    entity_type = await get_company_entity_type(company_id)
    owner_exempt = (not pays_corporate_income_tax(entity_type)) and bool(employee["is_owner"])

    if owner_exempt:
        taxable = ZERO
        cumulative_taxable_amount, tax_rate, quick_deduction, due = ZERO, ZERO, ZERO, ZERO
    else:
        cumulative_taxable_amount, tax_rate, quick_deduction = cumulative_tax(taxable)
        due = money(cumulative_taxable_amount - prior_tax)
        if due < ZERO:
            # 本期算出来是负数时不退税，结转下期抵减（与扣缴端一致）
            due = ZERO

    return {
        "employeeId": str(employee["id"]),
        "employeeName": str(employee["name"]),
        "month": month,
        "months": months,
        "startMonth": start_month,
        # 没填入职日期时起算月靠工资数据兜底，累计口径可能偏低，前端要提示
        "hireDateMissing": not str(employee["hire_date"] or "").strip(),
        "currentGross": str(current_gross),
        "currentWithheld": str(current_withheld),
        "priorGross": str(prior_gross),
        "priorWithheld": str(prior_withheld),
        "priorTax": str(prior_tax),
        "cumulativeIncome": str(cumulative_income),
        "cumulativeBasicDeduction": str(cumulative_basic),
        "cumulativeSpecialDeduction": str(cumulative_withheld),
        "cumulativeAdditionalDeduction": str(cumulative_special),
        "cumulativeOtherDeduction": str(cumulative_other),
        "taxableIncome": str(taxable),
        "taxRate": str(tax_rate),
        "quickDeduction": str(quick_deduction),
        "cumulativeTax": str(cumulative_taxable_amount),
        "prepaidTax": str(prior_tax),
        "taxDue": str(due),
        "monthlySpecialAdditional": str(monthly_special),
        "ownerIitExempt": owner_exempt,
        "ownerIitNotice": OWNER_BUSINESS_INCOME_IIT_NOTICE if owner_exempt else "",
    }


async def preview_sheet_individual_income_tax(
    company_id: str,
    month: str,
    items: list[Dict[str, Any]],
) -> Dict[str, Any]:
    """批量试算整张工资表员工在指定月份应预扣的个税。"""
    if not items:
        return {"items": [], "totalTaxDue": "0.00"}

    employee_ids = [str(item["employeeId"]) for item in items if item.get("employeeId")]
    if not employee_ids:
        return {"items": [], "totalTaxDue": "0.00"}

    placeholders = ", ".join("?" for _ in employee_ids)
    year = month.split("-")[0]
    january = f"{year}-01"
    statuses = ", ".join("?" for _ in COUNTED_STATUSES)

    conn = await get_conn()
    try:
        cursor = await conn.execute(
            f"SELECT id, name, hire_date, special_additional_deduction, is_owner FROM employees "
            f"WHERE company_id = ? AND id IN ({placeholders})",
            (company_id, *employee_ids),
        )
        emp_rows = await cursor.fetchall()
        employees_by_id = {str(row["id"]): dict(row) for row in emp_rows}

        cursor = await conn.execute(
            "SELECT sr.employee_id, "
            "       COALESCE(SUM(sr.base_salary + sr.bonus + sr.allowance - sr.deduction), 0) AS gross, "
            "       COALESCE(SUM(sr.personal_social_security), 0) AS withheld, "
            "       COALESCE(SUM(sr.personal_tax), 0) AS tax, "
            "       MIN(ss.month) AS first_month "
            "FROM salary_records sr JOIN salary_sheets ss ON ss.id = sr.sheet_id "
            f"WHERE ss.company_id = ? AND sr.employee_id IN ({placeholders}) "
            f"      AND ss.month >= ? AND ss.month < ? AND ss.status IN ({statuses}) "
            "GROUP BY sr.employee_id",
            (company_id, *employee_ids, january, month, *COUNTED_STATUSES),
        )
        hist_rows = await cursor.fetchall()
        history_by_id = {str(row["employee_id"]): dict(row) for row in hist_rows}
        bonus_prior_by_id = await _load_combined_annual_bonus_prior(
            conn, company_id, employee_ids, january, month, inclusive_end=False
        )
    finally:
        await conn.close()

    entity_type = await get_company_entity_type(company_id)
    is_non_ltd = not pays_corporate_income_tax(entity_type)

    result_items: list[Dict[str, Any]] = []
    total_due = ZERO

    for item in items:
        eid = str(item.get("employeeId") or "")
        emp = employees_by_id.get(eid)
        if not emp:
            continue
        hist = history_by_id.get(eid) or {}
        owner_exempt = is_non_ltd and bool(emp.get("is_owner"))

        stored_special = money(emp.get("special_additional_deduction") or ZERO, allow_negative=False)
        special_param = item.get("specialAdditional")
        monthly_special = (
            stored_special if special_param is None
            else money(special_param, allow_negative=False)
        )
        monthly_other = money(item.get("otherDeduction") or ZERO, allow_negative=False)

        ab_gross, ab_tax = bonus_prior_by_id.get(eid, (ZERO, ZERO))
        prior_gross = money((hist.get("gross") if hist else ZERO) + ab_gross, allow_negative=False)
        prior_withheld = money(hist.get("withheld") if hist else ZERO, allow_negative=False)
        prior_tax = money((hist.get("tax") if hist else ZERO) + ab_tax, allow_negative=False)

        current_gross = money(item.get("gross") or ZERO, allow_negative=False)
        current_withheld = money(item.get("withheld") or ZERO, allow_negative=False)

        start_month = resolve_start_month(
            month,
            emp.get("hire_date"),
            str(hist.get("first_month")) if hist and hist.get("first_month") else None,
        )
        months = _months_inclusive(start_month, month)

        cumulative_income = money(prior_gross + current_gross)
        cumulative_basic = money(BASIC_DEDUCTION * months)
        cumulative_withheld = money(prior_withheld + current_withheld)
        cumulative_special = money(monthly_special * months)
        cumulative_other = money(monthly_other * months)
        taxable = money(
            cumulative_income
            - cumulative_basic
            - cumulative_withheld
            - cumulative_special
            - cumulative_other
        )
        if taxable < ZERO:
            taxable = ZERO

        if owner_exempt:
            taxable = ZERO
            cumulative_taxable_amount, tax_rate, quick_deduction, due = ZERO, ZERO, ZERO, ZERO
        else:
            cumulative_taxable_amount, tax_rate, quick_deduction = cumulative_tax(taxable)
            due = money(cumulative_taxable_amount - prior_tax)
            if due < ZERO:
                due = ZERO

        total_due = money(total_due + due)
        result_items.append({
            "employeeId": eid,
            "employeeName": str(emp["name"]),
            "month": month,
            "months": months,
            "startMonth": start_month,
            "hireDateMissing": not str(emp.get("hire_date") or "").strip(),
            "currentGross": str(current_gross),
            "currentWithheld": str(current_withheld),
            "priorGross": str(prior_gross),
            "priorWithheld": str(prior_withheld),
            "priorTax": str(prior_tax),
            "cumulativeIncome": str(cumulative_income),
            "cumulativeBasicDeduction": str(cumulative_basic),
            "cumulativeSpecialDeduction": str(cumulative_withheld),
            "cumulativeAdditionalDeduction": str(cumulative_special),
            "cumulativeOtherDeduction": str(cumulative_other),
            "taxableIncome": str(taxable),
            "taxRate": str(tax_rate),
            "quickDeduction": str(quick_deduction),
            "cumulativeTax": str(cumulative_taxable_amount),
            "prepaidTax": str(prior_tax),
            "taxDue": str(due),
            "monthlySpecialAdditional": str(monthly_special),
            "ownerIitExempt": owner_exempt,
            "ownerIitNotice": OWNER_BUSINESS_INCOME_IIT_NOTICE if owner_exempt else "",
        })

    return {
        "items": result_items,
        "totalTaxDue": str(total_due),
    }


async def has_used_separate_annual_bonus(
    conn,
    company_id: str,
    employee_ids: list[str],
    fiscal_year: int,
    *,
    exclude_sheet_id: Optional[str] = None,
) -> set[str]:
    """查询本年度内已在其他已确认/已发放年终奖批次里使用过「单独计税」的员工集合。

    国家规定：在一个纳税年度内，对每一个纳税人，全年一次性奖金单独计税办法只允许采用一次。
    """
    if not employee_ids:
        return set()
    if not (await _table_exists(conn, "annual_bonus_sheets") and await _table_exists(conn, "annual_bonus_records")):
        return set()
    placeholders = ", ".join("?" for _ in employee_ids)
    statuses = ", ".join("?" for _ in COUNTED_STATUSES)
    params: list[Any] = [company_id, int(fiscal_year), *employee_ids, *COUNTED_STATUSES]
    exclude_sql = ""
    if exclude_sheet_id:
        exclude_sql = " AND bsheet.id != ?"
        params.append(exclude_sheet_id)
    cursor = await conn.execute(
        "SELECT DISTINCT brec.employee_id "
        "FROM annual_bonus_records brec "
        "JOIN annual_bonus_sheets bsheet ON bsheet.id = brec.sheet_id "
        f"WHERE bsheet.company_id = ? AND bsheet.fiscal_year = ? "
        f"      AND brec.employee_id IN ({placeholders}) "
        "      AND brec.tax_mode = 'separate' AND brec.bonus_amount > 0 "
        f"      AND bsheet.status IN ({statuses}){exclude_sql}",
        tuple(params),
    )
    rows = await cursor.fetchall()
    return {str(row["employee_id"]) for row in rows}


async def preview_annual_bonus_tax(
    company_id: str,
    employee_id: str,
    fiscal_year: int,
    accrual_month: str,
    bonus_amount: Any,
    *,
    exclude_sheet_id: Optional[str] = None,
    special_additional: Any = None,
    other_deduction: Any = ZERO,
) -> Dict[str, Any]:
    """双口径试算员工年终奖个税（单独计税 vs 并入当年综合所得），返回推荐方案与跳档盲区预警。"""
    bonus = money(bonus_amount, allow_negative=False)
    year_str = f"{int(fiscal_year):04d}"
    january = f"{year_str}-01"
    if not accrual_month.startswith(f"{year_str}-"):
        raise ValueError("计提归属月份必须属于所选年终奖年度")

    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT id, name, hire_date, special_additional_deduction, is_owner FROM employees "
            "WHERE company_id = ? AND id = ?",
            (company_id, employee_id),
        )
        employee = await cursor.fetchone()
        if not employee:
            raise ValueError("员工不存在")

        stored_special = money(employee["special_additional_deduction"] or ZERO, allow_negative=False)
        monthly_special = (
            stored_special if special_additional is None
            else money(special_additional, allow_negative=False)
        )
        monthly_other = money(other_deduction or ZERO, allow_negative=False)

        statuses = ", ".join("?" for _ in COUNTED_STATUSES)
        cursor = await conn.execute(
            "SELECT COALESCE(SUM(sr.base_salary + sr.bonus + sr.allowance - sr.deduction), 0) AS gross, "
            "       COALESCE(SUM(sr.personal_social_security), 0) AS withheld, "
            "       COALESCE(SUM(sr.personal_tax), 0) AS tax, "
            "       MIN(ss.month) AS first_month "
            "FROM salary_records sr JOIN salary_sheets ss ON ss.id = sr.sheet_id "
            "WHERE ss.company_id = ? AND sr.employee_id = ? "
            f"      AND ((ss.month >= ? AND ss.month <= ? AND ss.status IN ({statuses})) "
            "            OR (ss.month = ? AND ss.status = 'draft'))",
            (company_id, employee_id, january, accrual_month, *COUNTED_STATUSES, accrual_month),
        )
        history = await cursor.fetchone()

        other_combined = await _load_combined_annual_bonus_prior(
            conn,
            company_id,
            [employee_id],
            january,
            accrual_month,
            inclusive_end=True,
            exclude_sheet_id=exclude_sheet_id,
        )
        used_separate_ids = await has_used_separate_annual_bonus(
            conn,
            company_id,
            [employee_id],
            fiscal_year,
            exclude_sheet_id=exclude_sheet_id,
        )
    finally:
        await conn.close()

    entity_type = await get_company_entity_type(company_id)
    owner_exempt = (not pays_corporate_income_tax(entity_type)) and bool(employee["is_owner"])

    if owner_exempt:
        separate_tax, sep_rate, sep_quick = ZERO, ZERO, ZERO
        separate_net = bonus
        blind_spot = None
        separate_already_used = employee_id in used_separate_ids
        other_bonus_gross, _ = other_combined.get(employee_id, (ZERO, ZERO))
        base_income = money((history["gross"] if history else ZERO) + other_bonus_gross, allow_negative=False)
        base_withheld = money(history["withheld"] if history else ZERO, allow_negative=False)
        start_month = resolve_start_month(
            accrual_month,
            employee["hire_date"],
            str(history["first_month"]) if history and history["first_month"] else None,
        )
        months = _months_inclusive(start_month, accrual_month)
        base_taxable, new_taxable = ZERO, ZERO
        combined_tax, comb_rate, comb_quick = ZERO, ZERO, ZERO
        combined_net = bonus
        recommended_mode = "combined" if separate_already_used else "separate"
        tax_saving = ZERO
    else:
        separate_tax, sep_rate, sep_quick = annual_bonus_separate_tax(bonus)
        separate_net = money(bonus - separate_tax)
        blind_spot = detect_annual_bonus_blind_spot(bonus)
        separate_already_used = employee_id in used_separate_ids

        other_bonus_gross, _ = other_combined.get(employee_id, (ZERO, ZERO))
        base_income = money((history["gross"] if history else ZERO) + other_bonus_gross, allow_negative=False)
        base_withheld = money(history["withheld"] if history else ZERO, allow_negative=False)
        start_month = resolve_start_month(
            accrual_month,
            employee["hire_date"],
            str(history["first_month"]) if history and history["first_month"] else None,
        )
        months = _months_inclusive(start_month, accrual_month)

        total_deductions = money(
            BASIC_DEDUCTION * months
            + base_withheld
            + monthly_special * months
            + monthly_other * months
        )
        base_taxable = money(base_income - total_deductions)
        if base_taxable < ZERO:
            base_taxable = ZERO
        new_taxable = money(base_income + bonus - total_deductions)
        if new_taxable < ZERO:
            new_taxable = ZERO

        tax_before, _, _ = cumulative_tax(base_taxable)
        tax_after, comb_rate, comb_quick = cumulative_tax(new_taxable)
        combined_tax = money(tax_after - tax_before)
        if combined_tax < ZERO:
            combined_tax = ZERO
        combined_net = money(bonus - combined_tax)

        if separate_already_used:
            recommended_mode = "combined"
            tax_saving = ZERO
        elif combined_tax < separate_tax:
            recommended_mode = "combined"
            tax_saving = money(separate_tax - combined_tax)
        else:
            recommended_mode = "separate"
            tax_saving = money(combined_tax - separate_tax)

    return {
        "employeeId": str(employee["id"]),
        "employeeName": str(employee["name"]),
        "fiscalYear": int(fiscal_year),
        "accrualMonth": accrual_month,
        "bonusAmount": format(bonus, ".2f"),
        "hireDateMissing": not str(employee["hire_date"] or "").strip(),
        "monthlySpecialAdditional": format(monthly_special, ".2f"),
        "separateAlreadyUsed": separate_already_used,
        "recommendedMode": recommended_mode,
        "taxSaving": format(tax_saving, ".2f"),
        "ownerIitExempt": owner_exempt,
        "ownerIitNotice": OWNER_BUSINESS_INCOME_IIT_NOTICE if owner_exempt else "",
        "separate": {
            "tax": format(separate_tax, ".2f"),
            "rate": str(sep_rate),
            "quickDeduction": format(sep_quick, ".2f"),
            "net": format(separate_net, ".2f"),
            "blindSpot": blind_spot,
        },
        "combined": {
            "tax": format(combined_tax, ".2f"),
            "rate": str(comb_rate),
            "quickDeduction": format(comb_quick, ".2f"),
            "net": format(combined_net, ".2f"),
            "baseIncome": format(base_income, ".2f"),
            "baseTaxableIncome": format(base_taxable, ".2f"),
            "newTaxableIncome": format(new_taxable, ".2f"),
            "months": months,
            "startMonth": start_month,
        },
    }
