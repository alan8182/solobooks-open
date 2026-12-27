# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""CFO 老板一页纸展示视图：由权威事实包与既有报告派生，供页面与 PDF 共用。

本模块只做展示映射，不重新计算账务口径，也不修改任何事实包字段：
- 金额统一基于 core.money 做两位小数运算与展示；
- 返回的 label / tip / tone / progressPct 是前后端与 PDF 的唯一展示来源；
- 旧缓存 facts_json 缺少新增字段时按“暂不可用”降级，不伪造 0。
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from core.money import ZERO, money

_LOW_TIER_THRESHOLD = Decimal("3000000")
_SMALL_PROFIT_CIT_RATE = Decimal("0.05")


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _amount(value: Any) -> Decimal | None:
    """将事实包数值规范为两位小数金额；缺失/非法返回 None，避免把缺失当成 0。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        return money(value)
    except Exception:
        return None


def _amount_or_zero(value: Any) -> Decimal:
    amt = _amount(value)
    return amt if amt is not None else ZERO


def _float_or_none(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(money(value))
    except Exception:
        return None


def _f(value: Decimal | None) -> float | None:
    return float(value) if value is not None else None


def _fmt_money(value: Decimal | None, placeholder: str = "—") -> str:
    if value is None:
        return placeholder
    amt = money(value)
    abs_text = f"{abs(amt):,.0f}" if amt == amt.to_integral_value() else f"{abs(amt):,.2f}"
    if amt < ZERO:
        return f"-¥{abs_text}"
    return f"¥{abs_text}"


def _fmt_pct(value: float | None) -> str:
    if value is None:
        return "—"
    rounded = round(value, 1)
    if abs(rounded - round(rounded)) < 0.05:
        return f"{rounded:.0f}%"
    return f"{rounded:.1f}%"


def _clamp_progress(value: float | None) -> int | None:
    if value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return 0
    if num != num:  # NaN
        return 0
    return int(max(0, min(100, round(num))))


def _status_view(facts: dict[str, Any], tc: dict[str, Any]) -> dict[str, Any]:
    period_status = _text(facts.get("periodStatus") or "open")
    closed = period_status == "closed"
    overdue_count = len([x for x in (tc.get("overdueFilings") or []) if isinstance(x, dict)])
    upcoming_count = len([x for x in (tc.get("upcomingFilings") or []) if isinstance(x, dict)])

    parts = ["账期已关账" if closed else "账期未关账"]
    if overdue_count > 0:
        parts.append(f"有 {overdue_count} 项逾期申报")
    elif upcoming_count > 0:
        parts.append(f"{upcoming_count} 项申报待办")
    else:
        parts.append("暂无逾期申报")

    if overdue_count > 0:
        tone = "danger"
    elif not closed or upcoming_count > 0:
        tone = "warn"
    else:
        tone = "good"

    return {
        "periodStatus": period_status,
        "closed": closed,
        "label": " · ".join(parts),
        "tone": tone,
        "overdueFilingCount": overdue_count,
        "upcomingFilingCount": upcoming_count,
    }


def _cash_overview(
    facts: dict[str, Any],
    report: dict[str, Any],
    ps: dict[str, Any],
    cf: dict[str, Any],
) -> dict[str, Any]:
    fc = _dict(cf.get("forecast"))
    # 区分“字段缺失/不可用”和真实的 0
    inflow = _amount(cf.get("cashInflow")) if "cashInflow" in cf else None
    outflow = _amount(cf.get("cashOutflow")) if "cashOutflow" in cf else None
    net_profit = _amount_or_zero(ps.get("netProfit"))
    net_margin = _float_or_none(ps.get("netMarginPct"))
    ending_cash = _amount_or_zero(cf.get("endingCash"))
    net_cash_increase = _amount_or_zero(cf.get("netCashIncrease"))
    runway = _float_or_none(fc.get("runwayMonths"))
    is_deficit = bool(fc.get("isDeficitProjected"))

    if net_profit > ZERO:
        profit_tone = "good"
    elif net_profit < ZERO:
        profit_tone = "danger"
    else:
        profit_tone = "neutral"

    if is_deficit:
        cash_sub = "60 天内预计触及现金警戒线"
        cash_tone = "warn"
    elif runway is not None:
        cash_sub = f"约可覆盖 {runway:g} 个月固定开支"
        cash_tone = "good"
    else:
        cash_sub = "期末账面可用现金"
        cash_tone = "good"

    cards = [
        {
            "key": "inflow",
            "label": "本月实收现金",
            "value": _f(inflow),
            "valueText": _fmt_money(inflow),
            "sub": "已到账回款与往来收款" if inflow is not None else "历史缓存暂未包含，重新生成后补齐",
            "tone": "neutral",
            "emphasis": False,
        },
        {
            "key": "outflow",
            "label": "本月实付现金",
            "value": _f(outflow),
            "valueText": _fmt_money(outflow),
            "sub": "公户与已认领垫付" if outflow is not None else "历史缓存暂未包含，重新生成后补齐",
            "tone": "neutral",
            "emphasis": False,
        },
        {
            "key": "netProfit",
            "label": "本月经营净利润",
            "value": _f(net_profit),
            "valueText": _fmt_money(net_profit),
            "sub": f"净利率 {_fmt_pct(net_margin)}" if net_margin is not None else "净利率暂不可用",
            "tone": profit_tone,
            "emphasis": True,
        },
        {
            "key": "endingCash",
            "label": "当前可用活钱",
            "value": _f(ending_cash),
            "valueText": _fmt_money(ending_cash),
            "sub": cash_sub,
            "tone": cash_tone,
            "emphasis": True,
        },
    ]

    profit_cash_diff = money(net_cash_increase - net_profit)
    if profit_cash_diff > ZERO:
        delta_text = (
            f"卡里净增现金 {_fmt_money(net_cash_increase)}，"
            f"较经营净利润多 {_fmt_money(profit_cash_diff)}"
        )
    elif profit_cash_diff < ZERO:
        delta_text = (
            f"卡里净增现金 {_fmt_money(net_cash_increase)}，"
            f"较经营净利润少 {_fmt_money(money(-profit_cash_diff))}"
        )
    else:
        delta_text = f"卡里净增现金与经营净利润一致（{_fmt_money(net_cash_increase)}）"

    explanation = _text(_dict(report.get("cashFlowInsight")).get("summary"))
    if not explanation:
        explanation = _text(_dict(facts.get("attribution")).get("plainSummary"))
    if not explanation:
        explanation = "账面利润与实际现金变动存在时间差，建议结合应收回款、应付付款与资产采购节奏一起看。"

    return {
        "inflow": _f(inflow),
        "outflow": _f(outflow),
        "netProfit": _f(net_profit),
        "netMarginPct": net_margin,
        "endingCash": _f(ending_cash),
        "runwayMonths": runway,
        "netCashIncrease": _f(net_cash_increase),
        "profitCashDiff": _f(profit_cash_diff),
        "cards": cards,
        "deltaText": delta_text,
        "explanation": explanation,
    }


def _receivables_view(wc: dict[str, Any]) -> dict[str, Any]:
    ar = _dict(wc.get("ar"))
    total = _amount_or_zero(ar.get("total"))
    overdue_total = _amount_or_zero(ar.get("overdueTotal"))
    items: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    for row in ar.get("topOverdue") or []:
        if len(items) >= 3:
            break
        if not isinstance(row, dict):
            continue
        name = _text(row.get("name")) or "未指定客户"
        amt = _amount_or_zero(row.get("overdueAmount"))
        if name in seen_names or amt <= ZERO:
            continue
        seen_names.add(name)
        items.append({
            "name": name,
            "amount": _f(amt),
            "amountText": _fmt_money(amt),
            "badge": "已逾期 31 天以上",
            "tone": "danger",
        })

    for row in ar.get("topCustomers") or []:
        if len(items) >= 3:
            break
        if not isinstance(row, dict):
            continue
        name = _text(row.get("name")) or "未指定客户"
        amt = _amount_or_zero(row.get("amount"))
        if name in seen_names or amt <= ZERO:
            continue
        seen_names.add(name)
        items.append({
            "name": name,
            "amount": _f(amt),
            "amountText": _fmt_money(amt),
            "badge": "待回款",
            "tone": "warn" if overdue_total > ZERO else "neutral",
        })

    if total <= ZERO:
        empty_text = "当前暂无应收账款，回款状态良好。"
    elif not items:
        empty_text = "当前暂无客户明细，建议到账本核对应收余额。"
    else:
        empty_text = ""

    return {
        "total": _f(total),
        "totalText": _fmt_money(total),
        "overdueTotal": _f(overdue_total),
        "overdueTotalText": _fmt_money(overdue_total),
        "items": items[:3],
        "emptyText": empty_text,
    }


def _advances_view(wc: dict[str, Any], tc: dict[str, Any]) -> dict[str, Any]:
    income_tax = _dict(tc.get("incomeTax"))
    entity_type = _text(income_tax.get("entityType"))
    is_ltd = entity_type == "ltd"

    total = _amount_or_zero(wc.get("unreimbursedAdvancesTotal"))
    month_count = int(wc.get("bossAdvancesThisMonthCount") or 0)
    month_amount = _amount_or_zero(wc.get("bossAdvancesThisMonthAmount"))
    safe = _amount_or_zero(wc.get("safeTaxFreeReimbursementHeadroom"))
    constrained = bool(wc.get("reimbursementConstrainedByCash"))

    if month_count > 0:
        detail_text = (
            f"本月垫付 {month_count} 笔，共 {_fmt_money(month_amount)}；"
            f"累计未报销 {_fmt_money(total)}。"
        )
    else:
        detail_text = f"本月暂无新增垫付；累计未报销 {_fmt_money(total)}。"

    estimated_tax_saving: Decimal | None = None
    if is_ltd and safe > ZERO:
        estimated_tax_saving = money(safe * _SMALL_PROFIT_CIT_RATE)

    if total <= ZERO:
        benefit_text = "当前没有待报销个人垫付，公私往来清晰。"
        tone = "good"
    elif constrained:
        remaining = money(max(ZERO, total - safe))
        benefit_text = (
            f"现金需优先保障经营储备，当前可安全报销 {_fmt_money(safe)}，"
            f"剩余 {_fmt_money(remaining)} 建议待回款后处理。"
        )
        tone = "warn"
    elif is_ltd and estimated_tax_saving is not None:
        benefit_text = (
            f"可从公户安全转回 {_fmt_money(safe)}；按小微 5% 估算，"
            f"合规少交约 {_fmt_money(estimated_tax_saving)} 企业所得税。"
        )
        tone = "good"
    else:
        benefit_text = f"可从公户安全转回 {_fmt_money(safe)}。"
        tone = "good"

    if constrained and estimated_tax_saving is not None:
        tax_saving_note = f"按可安全报销额 {_fmt_money(safe)} 的小微 5% 估算"
    elif estimated_tax_saving is not None:
        tax_saving_note = "按小微 5% 估算"
    else:
        tax_saving_note = ""

    return {
        "total": _f(total),
        "totalText": _fmt_money(total),
        "monthCount": month_count,
        "monthAmount": _f(month_amount),
        "monthAmountText": _fmt_money(month_amount),
        "safeReimbursable": _f(safe),
        "safeReimbursableText": _fmt_money(safe),
        "constrained": constrained,
        "estimatedTaxSaving": _f(estimated_tax_saving),
        "estimatedTaxSavingText": _fmt_money(estimated_tax_saving) if estimated_tax_saving is not None else "",
        "taxSavingNote": tax_saving_note,
        "detailText": detail_text,
        "benefitText": benefit_text,
        "tone": tone,
    }


def _tax_safety_view(wc: dict[str, Any], tc: dict[str, Any]) -> list[dict[str, Any]]:
    vat = _dict(tc.get("vat"))
    income_tax = _dict(tc.get("incomeTax"))
    entity_type = _text(income_tax.get("entityType"))
    taxpayer_type = _text(vat.get("taxpayerType"))

    # 1) 季度小规模增值税免税线
    if taxpayer_type == "small_scale":
        q_sales = _amount_or_zero(vat.get("quarterSales"))
        threshold = _amount_or_zero(vat.get("quarterThreshold"))
        used_pct = _float_or_none(vat.get("usedPct")) or 0.0
        remaining = _amount_or_zero(vat.get("remainingQuota"))
        below = bool(vat.get("isBelowThreshold", True))
        if not below or used_pct >= 100:
            vat_tone = "danger"
            vat_tip = "已超过季度免税线，请尽快确认申报与税额，避免额外增值税。"
        elif used_pct >= 85:
            vat_tone = "warn"
            vat_tip = (
                f"距免税线仅剩 {_fmt_money(remaining)}，月底前开票请先确认节奏，"
                "避免超线多交增值税。"
            )
        else:
            vat_tone = "good"
            vat_tip = f"当前位于免税安全区，还剩 {_fmt_money(remaining)} 免税额度。"
        quarter = _text(vat.get("quarter"))
        vat_row = {
            "key": "vat",
            "applicable": True,
            "label": f"{quarter} 季度小规模免税线" if quarter else "季度小规模免税线",
            "caption": "本季累计销售额 / 免税线",
            "value": _f(q_sales),
            "threshold": _f(threshold),
            "usedPct": round(used_pct, 1),
            "progressPct": _clamp_progress(used_pct),
            "valueText": f"{_fmt_money(q_sales)} / {_fmt_money(threshold)}（{_fmt_pct(used_pct)}）",
            "tone": vat_tone,
            "tip": vat_tip,
        }
    elif taxpayer_type == "general":
        vat_row = {
            "key": "vat",
            "applicable": False,
            "label": "季度小规模免税线",
            "caption": "一般纳税人",
            "value": None,
            "threshold": None,
            "usedPct": None,
            "progressPct": None,
            "valueText": "一般纳税人 · 不适用",
            "tone": "neutral",
            "tip": "一般纳税人按销项减进项计税，不适用季度 30 万免税线。",
        }
    else:
        vat_row = {
            "key": "vat",
            "applicable": False,
            "label": "季度小规模免税线",
            "caption": "暂无数据",
            "value": None,
            "threshold": None,
            "usedPct": None,
            "progressPct": None,
            "valueText": "—",
            "tone": "neutral",
            "tip": "暂未取得纳税人类型或增值税免税进度数据。",
        }

    # 2) 年度小微企业低税档（5%）
    if entity_type == "ltd":
        taxable = _amount(income_tax.get("ytdTaxableEstimate"))
        if taxable is None:
            tier_row = {
                "key": "incomeTaxTier",
                "applicable": False,
                "label": "年度小微企业低税档（5%）",
                "caption": "按年累计应纳税所得额估算",
                "value": None,
                "threshold": _f(_LOW_TIER_THRESHOLD),
                "usedPct": None,
                "progressPct": None,
                "valueText": "—",
                "tone": "neutral",
                "tip": "暂未取得年累计应纳税所得额测算数据。",
            }
        else:
            taxable = max(ZERO, taxable)
            used_pct = float(money((taxable / _LOW_TIER_THRESHOLD) * Decimal("100")))
            if used_pct >= 100:
                tier_tone = "danger"
                tier_tip = "已超过 300 万应纳税所得额，超出部分不再适用小微 5% 优惠。"
            elif used_pct >= 80:
                tier_tone = "warn"
                tier_tip = "已接近 300 万低税档上限，注意控制年内利润与纳税调增项。"
            else:
                tier_tone = "good"
                tier_tip = "当前位于小微企业低税负安全区，年内暂无跳档压力。"
            tier_row = {
                "key": "incomeTaxTier",
                "applicable": True,
                "label": "年度小微企业低税档（5%）",
                "caption": "按年累计应纳税所得额估算",
                "value": _f(taxable),
                "threshold": _f(_LOW_TIER_THRESHOLD),
                "usedPct": round(used_pct, 1),
                "progressPct": _clamp_progress(used_pct),
                "valueText": (
                    f"{_fmt_money(taxable)} / {_fmt_money(_LOW_TIER_THRESHOLD)}"
                    f"（{_fmt_pct(used_pct)}）"
                ),
                "tone": tier_tone,
                "tip": tier_tip,
            }
    elif entity_type:
        tier_row = {
            "key": "incomeTaxTier",
            "applicable": False,
            "label": "年度小微企业低税档（5%）",
            "caption": "非有限公司",
            "value": None,
            "threshold": None,
            "usedPct": None,
            "progressPct": None,
            "valueText": "非有限公司 · 不适用",
            "tone": "neutral",
            "tip": "个体工商户/个人独资企业按经营所得计税，不适用企业所得税低税档。",
        }
    else:
        tier_row = {
            "key": "incomeTaxTier",
            "applicable": False,
            "label": "年度小微企业低税档（5%）",
            "caption": "暂无数据",
            "value": None,
            "threshold": None,
            "usedPct": None,
            "progressPct": None,
            "valueText": "—",
            "tone": "neutral",
            "tip": "暂未取得企业类型或所得税测算数据。",
        }

    # 3) 公私往来安全灯（资产负债表 1221 其他应收款）
    other_receivable = (
        _amount(wc.get("otherReceivableTotal")) if "otherReceivableTotal" in wc else None
    )
    if entity_type == "ltd":
        if other_receivable is None:
            pp_row = {
                "key": "publicPrivate",
                "applicable": False,
                "label": "公私往来安全灯",
                "caption": "资产负债表 1221 其他应收款",
                "value": None,
                "threshold": None,
                "usedPct": None,
                "progressPct": None,
                "valueText": "其他应收款 —",
                "tone": "neutral",
                "tip": "历史缓存未包含其他应收款余额，重新生成后可查看公私往来风险。",
            }
        else:
            current = max(ZERO, other_receivable)
            if current <= ZERO:
                pp_tone = "good"
                pp_tip = "公私边界清晰，无年底按 20% 视同分红补税风险。"
            else:
                pp_tone = "warn"
                pp_tip = (
                    f"其他应收款 {_fmt_money(current)} 若为股东/个人长期借款，"
                    "年底未还可能按 20% 视同分红补税，建议及时清理。"
                )
            pp_row = {
                "key": "publicPrivate",
                "applicable": True,
                "label": "公私往来安全灯",
                "caption": "资产负债表 1221 其他应收款",
                "value": _f(current),
                "threshold": None,
                "usedPct": None,
                "progressPct": None,
                "valueText": f"股东/个人往来其他应收款 {_fmt_money(current)}",
                "tone": pp_tone,
                "tip": pp_tip,
            }
    elif entity_type:
        pp_row = {
            "key": "publicPrivate",
            "applicable": False,
            "label": "公私往来安全灯",
            "caption": "非有限公司",
            "value": None,
            "threshold": None,
            "usedPct": None,
            "progressPct": None,
            "valueText": "非有限公司 · 不适用",
            "tone": "neutral",
            "tip": "个体工商户/个人独资企业不适用股东视同分红规则。",
        }
    else:
        pp_row = {
            "key": "publicPrivate",
            "applicable": False,
            "label": "公私往来安全灯",
            "caption": "暂无数据",
            "value": None,
            "threshold": None,
            "usedPct": None,
            "progressPct": None,
            "valueText": "—",
            "tone": "neutral",
            "tip": "暂未取得企业类型或其他应收款余额数据。",
        }

    return [vat_row, tier_row, pp_row]


def _top_spending_view(ps: dict[str, Any]) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for row in (ps.get("topExpenseCategories") or [])[:3]:
        if not isinstance(row, dict):
            continue
        category = _text(row.get("category")) or "其他费用"
        amount = _amount_or_zero(row.get("amount"))
        share_pct = _float_or_none(row.get("sharePct")) or 0.0
        items.append({
            "category": category,
            "amount": _f(amount),
            "amountText": _fmt_money(amount),
            "sharePct": round(share_pct, 1),
            "shareText": _fmt_pct(share_pct),
            "barPct": _clamp_progress(share_pct) or 0,
        })
    return {
        "items": items,
        "emptyText": "本月暂无费用支出记录。",
    }


def _reminders_view(report: dict[str, Any]) -> list[dict[str, Any]]:
    reminders: list[dict[str, Any]] = []
    for row in report.get("actionPlan") or []:
        if len(reminders) >= 2:
            break
        if not isinstance(row, dict):
            continue
        title = _text(row.get("title"))
        if not title:
            continue
        reminders.append({
            "priority": _text(row.get("priority") or "P1"),
            "title": title,
            "detail": _text(row.get("detail")),
            "impact": _text(row.get("impact")),
            "route": _text(row.get("route")),
            "routeLabel": _text(row.get("routeLabel") or "去处理"),
        })
    return reminders


def build_cfo_boss_view(
    report: dict[str, Any],
    facts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """把 CFO 报告与权威事实包映射为老板一页纸视图（纯展示派生，不落库）。"""
    report_dict = _dict(report)
    facts_dict = facts if isinstance(facts, dict) else _dict(report_dict.get("facts"))
    ps = _dict(facts_dict.get("profitStructure"))
    cf = _dict(facts_dict.get("cashFlow"))
    wc = _dict(facts_dict.get("workingCapital"))
    tc = _dict(facts_dict.get("taxAndCompliance"))

    return {
        "status": _status_view(facts_dict, tc),
        "hero": {
            "headline": _text(report_dict.get("headline")),
            "summary": _text(report_dict.get("executiveSummary") or report_dict.get("diagnosis")),
            "rating": _text(report_dict.get("healthRating") or "attention"),
            "ratingLabel": _text(report_dict.get("healthLabel") or "经营复盘"),
        },
        "cashOverview": _cash_overview(facts_dict, report_dict, ps, cf),
        "watchItems": {
            "receivables": _receivables_view(wc),
            "advances": _advances_view(wc, tc),
        },
        "taxSafety": _tax_safety_view(wc, tc),
        "topSpending": _top_spending_view(ps),
        "reminders": _reminders_view(report_dict),
    }
