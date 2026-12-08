# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""2021 版研发支出辅助账汇总表计算服务（国税总局公告 2021 年第 28 号）。

口径要点：
1. 第 6 列（前五项小计）= 人员人工 + 直接投入 + 折旧 + 无形资产摊销 + 新产品设计费等。
2. 第 7.2 列（经限额调整后的其他相关费用）：
   - 金额合计行 = min(7.1 合计, 第 6 列合计 × 10% / (1 − 10%))；
   - 资本化项目行及资本化小计按 7.1 占合计 7.1 的比例分摊（合计 7.1 为 0 时取 0）；
   - 费用化项目行留空（None）。
3. 第 8.2 列（允许加计扣除的委托境内研发费用）= 第 8.1 列 × 80%。
4. 第 8.4 列（经限额调整后的委托境外研发费用）：
   - 金额合计行 = min((第 6 列 + 7.2 + 8.2) × 2/3, 第 8.3 列 × 80%)；
   - 资本化项目行及资本化小计按 8.3 占合计 8.3 的比例分摊（合计 8.3 为 0 时取 0）；
   - 费用化项目行留空（None）。
5. 汇总平衡：费用化金额小计 = 金额合计 − 资本化金额小计（分摊尾差归于费用化小计）。
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.errors import AccountingError
from core.money import ZERO, money, money_text
from db.models import Company, IntangibleAsset, JournalEntry, JournalLine, RdJournalLineDetail, RdProject
from services.accounting_core_service import ensure_tenant
from services.rd_auxiliary_data import (
    capitalized_ended_projects,
    load_live_rd_rows,
    official_col_key,
    project_completion,
)

POLICY_BASIS = "财税〔2015〕119号；国家税务总局公告2021年第28号"

_BASE_KEYS = (
    "personnel",
    "directInput",
    "depreciation",
    "amortization",
    "design",
    "otherRelated",
    "outsourcedDomestic",
    "outsourcedOverseas",
)
_FIRST_FIVE_KEYS = ("personnel", "directInput", "depreciation", "amortization", "design")
_ALL_AMOUNT_KEYS = (
    "personnel",
    "directInput",
    "depreciation",
    "amortization",
    "design",
    "firstFiveSubtotal",
    "otherRelated",
    "otherRelatedAdjusted",
    "outsourcedDomestic",
    "outsourcedDomesticAllowed",
    "outsourcedOverseas",
    "outsourcedOverseasAdjusted",
    "allowedTotal",
)
_COL_KEY_TO_FIELD = {
    "personnel": "personnel",
    "direct_input": "directInput",
    "depreciation": "depreciation",
    "amortization": "amortization",
    "design": "design",
    "other": "otherRelated",
    "outsourced_domestic": "outsourcedDomestic",
    "outsourced_overseas": "outsourcedOverseas",
}

_RATE_80 = Decimal("0.8")
_NINE = Decimal("9")
_TWO = Decimal("2")
_THREE = Decimal("3")


def _zero_amounts() -> dict[str, Any]:
    return {key: ZERO for key in _ALL_AMOUNT_KEYS}


def _proportional(total_adjusted: Decimal, part_actual: Decimal, total_actual: Decimal) -> Decimal:
    if total_actual <= ZERO or part_actual <= ZERO or total_adjusted <= ZERO:
        return ZERO
    return money(total_adjusted * part_actual / total_actual)


def _serialize_row_amounts(row: dict[str, Any]) -> dict[str, Any]:
    result = dict(row)
    for key in _ALL_AMOUNT_KEYS:
        val = result.get(key)
        result[key] = None if val is None else money_text(val)
    return result


def compute_deduction_summary(
    project_rows: list[dict[str, Any]],
    other_items: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """按 2021 版汇总表规则计算项目行、小计行、合计行与限额明细（纯 Decimal 两位小数）。"""
    normalized_rows: list[dict[str, Any]] = []
    for raw in project_rows:
        row: dict[str, Any] = {
            "projectId": raw["projectId"],
            "projectCode": raw["projectCode"],
            "projectName": raw["projectName"],
            "completion": raw["completion"],
            "expenditureType": raw["expenditureType"],
        }
        for key in _BASE_KEYS:
            row[key] = money(raw.get(key) or ZERO)
        row["firstFiveSubtotal"] = money(sum((row[k] for k in _FIRST_FIVE_KEYS), ZERO))
        row["outsourcedDomesticAllowed"] = money(row["outsourcedDomestic"] * _RATE_80)
        row["otherRelatedAdjusted"] = ZERO
        row["outsourcedOverseasAdjusted"] = ZERO
        row["allowedTotal"] = ZERO
        normalized_rows.append(row)

    other_row = _zero_amounts()
    raw_other = other_items or {}
    for key in _BASE_KEYS:
        other_row[key] = money(raw_other.get(key) or ZERO)
    other_row["firstFiveSubtotal"] = money(sum((other_row[k] for k in _FIRST_FIVE_KEYS), ZERO))
    other_row["outsourcedDomesticAllowed"] = money(other_row["outsourcedDomestic"] * _RATE_80)

    expensed_rows = [r for r in normalized_rows if r["expenditureType"] == "费用化"]
    capitalized_rows = [r for r in normalized_rows if r["expenditureType"] == "资本化"]

    cap_subtotal = _zero_amounts()
    for key in (*_BASE_KEYS, "firstFiveSubtotal"):
        cap_subtotal[key] = money(sum((r[key] for r in capitalized_rows), ZERO))
    cap_subtotal["outsourcedDomesticAllowed"] = money(cap_subtotal["outsourcedDomestic"] * _RATE_80)

    total_row = _zero_amounts()
    for key in (*_BASE_KEYS, "firstFiveSubtotal"):
        exp_sum = sum((r[key] for r in expensed_rows), ZERO)
        total_row[key] = money(cap_subtotal[key] + exp_sum + other_row[key])
    total_row["firstFiveSubtotal"] = money(sum((total_row[k] for k in _FIRST_FIVE_KEYS), ZERO))
    total_row["outsourcedDomesticAllowed"] = money(total_row["outsourcedDomestic"] * _RATE_80)

    # 7.2 经限额调整后的其他相关费用：min(7.1合计, 第6列 × 10%/(1-10%))
    other_actual = total_row["otherRelated"]
    other_cap = money(total_row["firstFiveSubtotal"] / _NINE)
    other_adjusted = min(other_actual, other_cap)
    total_row["otherRelatedAdjusted"] = other_adjusted

    # 8.4 经限额调整后的委托境外研发费用：min((第6列 + 7.2 + 8.2) × 2/3, 8.3 × 80%)
    overseas_actual = total_row["outsourcedOverseas"]
    overseas_base80 = money(overseas_actual * _RATE_80)
    overseas_cap = money(
        (total_row["firstFiveSubtotal"] + other_adjusted + total_row["outsourcedDomesticAllowed"])
        * _TWO
        / _THREE
    )
    overseas_adjusted = min(overseas_base80, overseas_cap)
    total_row["outsourcedOverseasAdjusted"] = overseas_adjusted

    # 资本化行与资本化小计：7.2、8.4 按比例分摊；费用化项目行留空
    for row in capitalized_rows:
        row["otherRelatedAdjusted"] = _proportional(other_adjusted, row["otherRelated"], other_actual)
        row["outsourcedOverseasAdjusted"] = _proportional(
            overseas_adjusted, row["outsourcedOverseas"], overseas_actual
        )
        row["allowedTotal"] = money(
            row["firstFiveSubtotal"]
            + row["otherRelatedAdjusted"]
            + row["outsourcedDomesticAllowed"]
            + row["outsourcedOverseasAdjusted"]
        )

    for row in expensed_rows:
        row["otherRelatedAdjusted"] = None
        row["outsourcedOverseasAdjusted"] = None
        row["allowedTotal"] = money(row["firstFiveSubtotal"] + row["outsourcedDomesticAllowed"])

    other_row["otherRelatedAdjusted"] = _proportional(other_adjusted, other_row["otherRelated"], other_actual)
    other_row["outsourcedOverseasAdjusted"] = _proportional(
        overseas_adjusted, other_row["outsourcedOverseas"], overseas_actual
    )
    other_row["allowedTotal"] = money(
        other_row["firstFiveSubtotal"]
        + other_row["otherRelatedAdjusted"]
        + other_row["outsourcedDomesticAllowed"]
        + other_row["outsourcedOverseasAdjusted"]
    )

    cap_subtotal["otherRelatedAdjusted"] = _proportional(
        other_adjusted, cap_subtotal["otherRelated"], other_actual
    )
    cap_subtotal["outsourcedOverseasAdjusted"] = _proportional(
        overseas_adjusted, cap_subtotal["outsourcedOverseas"], overseas_actual
    )
    cap_subtotal["allowedTotal"] = money(
        cap_subtotal["firstFiveSubtotal"]
        + cap_subtotal["otherRelatedAdjusted"]
        + cap_subtotal["outsourcedDomesticAllowed"]
        + cap_subtotal["outsourcedOverseasAdjusted"]
    )

    total_row["allowedTotal"] = money(
        total_row["firstFiveSubtotal"]
        + total_row["otherRelatedAdjusted"]
        + total_row["outsourcedDomesticAllowed"]
        + total_row["outsourcedOverseasAdjusted"]
    )

    exp_subtotal = {
        key: money(total_row[key] - cap_subtotal[key]) for key in _ALL_AMOUNT_KEYS
    }

    return {
        "rows": [_serialize_row_amounts(row) for row in normalized_rows],
        "capitalizedSubtotal": _serialize_row_amounts(cap_subtotal),
        "expensedSubtotal": _serialize_row_amounts(exp_subtotal),
        "otherItems": _serialize_row_amounts(other_row),
        "total": _serialize_row_amounts(total_row),
        "limits": {
            "otherRelated": {
                "actual": money_text(other_actual),
                "cap": money_text(other_cap),
                "adjusted": money_text(other_adjusted),
                "isLimited": other_actual > other_cap,
            },
            "overseas": {
                "actual": money_text(overseas_actual),
                "base80": money_text(overseas_base80),
                "cap": money_text(overseas_cap),
                "adjusted": money_text(overseas_adjusted),
                "isLimited": overseas_base80 > overseas_cap,
            },
        },
        "projectCount": len(normalized_rows),
    }


async def build_deduction_summary(
    session: AsyncSession,
    company_id: str,
    user_id: str,
    start_date: date,
    end_date: date,
) -> dict[str, Any]:
    """构建属期（单年度内）2021 版研发支出辅助账汇总表数据。"""
    await ensure_tenant(session, company_id, user_id)
    if start_date > end_date:
        raise AccountingError("INVALID_PERIOD", "开始日期不能晚于结束日期", 422)
    if start_date.year != end_date.year:
        raise AccountingError(
            "RD_DEDUCTION_PERIOD_CROSS_YEAR",
            "研发支出辅助账汇总表按纳税年度计算，请选择同一年度内的期间",
            422,
        )

    company_row = await session.get(Company, company_id)
    company_payload = dict((company_row.payload if company_row else None) or {})
    company_name = str(company_payload.get("name") or "")
    tax_id = str(company_payload.get("taxId") or "")

    projects = (
        await session.execute(
            select(RdProject).where(RdProject.company_id == company_id).order_by(RdProject.code)
        )
    ).scalars().all()
    project_map = {p.id: p for p in projects}

    ended_map = await capitalized_ended_projects(session, company_id, start_date, end_date)
    live_rows, credit_map = await load_live_rd_rows(session, company_id, None, end_date)

    expensed_buckets: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(lambda: ZERO))
    capitalized_buckets: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(lambda: ZERO))
    for item in live_rows:
        col_key = official_col_key(item, credit_map)
        field = _COL_KEY_TO_FIELD[col_key]
        if item["stage"] == "capitalized":
            capitalized_buckets[item["projectId"]][field] += item["rdAmount"]
        elif item["date"] >= start_date:
            expensed_buckets[item["projectId"]][field] += item["rdAmount"]

    raw_rows: list[dict[str, Any]] = []
    for project in projects:
        if project.id in expensed_buckets:
            raw_rows.append(
                {
                    "projectId": project.id,
                    "projectCode": project.code,
                    "projectName": project.name,
                    "completion": project_completion(project, "expensed", end_date, ended_map),
                    "expenditureType": "费用化",
                    **expensed_buckets[project.id],
                }
            )
        if project.id in ended_map and project.id in capitalized_buckets:
            raw_rows.append(
                {
                    "projectId": project.id,
                    "projectCode": project.code,
                    "projectName": project.name,
                    "completion": "已结束",
                    "expenditureType": "资本化",
                    **capitalized_buckets[project.id],
                }
            )

    computed = compute_deduction_summary(raw_rows)

    warnings: list[dict[str, Any]] = []
    unalloc_count = int(
        (
            await session.execute(
                select(func.count())
                .select_from(JournalLine)
                .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
                .outerjoin(RdJournalLineDetail, RdJournalLineDetail.journal_line_id == JournalLine.id)
                .where(
                    JournalEntry.company_id == company_id,
                    JournalEntry.status.in_(("draft", "pending_review", "posted")),
                    JournalEntry.entry_type.in_(("standard", "accrual")),
                    JournalEntry.occurred_on >= start_date,
                    JournalEntry.occurred_on <= end_date,
                    JournalLine.company_id == company_id,
                    JournalLine.direction == "debit",
                    JournalLine.account_code.startswith("4301"),
                    RdJournalLineDetail.journal_line_id.is_(None),
                )
            )
        ).scalar_one()
    )
    if unalloc_count > 0:
        warnings.append(
            {
                "code": "UNALLOCATED_RD_LINES",
                "level": "warning",
                "message": f"属期内仍有 {unalloc_count} 笔研发支出未归集到研发项目，未纳入本汇总表计算",
            }
        )

    prior_ended_ids = set(
        (
            await session.execute(
                select(IntangibleAsset.rd_project_id)
                .join(JournalEntry, JournalEntry.id == IntangibleAsset.source_entry_id)
                .where(
                    IntangibleAsset.company_id == company_id,
                    IntangibleAsset.acquisition_type == "self_developed",
                    IntangibleAsset.rd_project_id.is_not(None),
                    IntangibleAsset.deleted_at.is_(None),
                    JournalEntry.company_id == company_id,
                    JournalEntry.status == "posted",
                    IntangibleAsset.acquisition_date < start_date,
                )
            )
        )
        .scalars()
        .all()
    )
    pending_cap_codes = [
        project_map[pid].code
        for pid in sorted(capitalized_buckets)
        if pid in project_map
        and pid not in ended_map
        and pid not in prior_ended_ids
        and sum(capitalized_buckets[pid].values(), ZERO) > ZERO
    ]
    if pending_cap_codes:
        warnings.append(
            {
                "code": "CAPITALIZED_NOT_ENDED",
                "level": "info",
                "message": (
                    f"项目 {'、'.join(pending_cap_codes)} 处于资本化阶段但属期内尚未形成无形资产，"
                    "按 2021 版口径仅出辅助账，暂不列入本汇总表"
                ),
            }
        )

    if ended_map:
        asset_totals_rows = (
            await session.execute(
                select(IntangibleAsset.rd_project_id, func.coalesce(func.sum(IntangibleAsset.original_value), 0))
                .join(JournalEntry, JournalEntry.id == IntangibleAsset.source_entry_id)
                .where(
                    IntangibleAsset.company_id == company_id,
                    IntangibleAsset.acquisition_type == "self_developed",
                    IntangibleAsset.rd_project_id.in_(list(ended_map)),
                    IntangibleAsset.deleted_at.is_(None),
                    JournalEntry.company_id == company_id,
                    JournalEntry.status == "posted",
                    IntangibleAsset.acquisition_date <= end_date,
                )
                .group_by(IntangibleAsset.rd_project_id)
            )
        ).all()
        asset_totals = {pid: money(val) for pid, val in asset_totals_rows}
        for pid in sorted(ended_map):
            proj = project_map.get(pid)
            if proj is None:
                continue
            cap_sum = money(sum(capitalized_buckets.get(pid, {}).values(), ZERO))
            asset_sum = asset_totals.get(pid, ZERO)
            if cap_sum != asset_sum:
                warnings.append(
                    {
                        "code": "CAPITALIZED_AMOUNT_DIFF",
                        "level": "warning",
                        "message": (
                            f"项目 {proj.code} 累计资本化支出（{money_text(cap_sum)} 元）与已入账"
                            f"自研无形资产原值（{money_text(asset_sum)} 元）不一致，请复核"
                        ),
                    }
                )

    return {
        "year": start_date.year,
        "startDate": start_date.isoformat(),
        "endDate": end_date.isoformat(),
        "taxId": tax_id,
        "companyName": company_name,
        "policyBasis": POLICY_BASIS,
        "warnings": warnings,
        **computed,
    }
