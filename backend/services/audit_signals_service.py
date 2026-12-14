# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""只读财税风险探针与草稿分布概览（Solo Audit Share 与后台体检共用唯一真值）。

严守 A2/PRODUCT.md 边界：
- 纯只读函数，不写入任何业务表；
- 表达温和、专业、讲清商业与合规逻辑，不制造恐慌。
"""
from __future__ import annotations

from collections import Counter
from decimal import Decimal
from typing import Any

from db.models import JournalEntry, JournalLine, SourceTransaction


def is_ytd_pnl_opening(entry: JournalEntry) -> bool:
    """判断是否为年中迁移的「损益本年累计」过渡期初凭证。"""
    return entry.entry_type == "opening" and (
        str(entry.id or "").endswith("-ytd")
        or "损益累计" in str(entry.summary or "")
    )


def detect_audit_signals(
    *,
    taxpayer_type: str,
    entries: list[JournalEntry],
    lines_by_entry: dict[str, list[JournalLine]],
    source_transactions: list[SourceTransaction],
) -> list[dict[str, str]]:
    """纯规则只读财税风险探针：区分「历史遗留待清理」与「当期经营合规」。"""
    signals: list[dict[str, str]] = []
    drafts = [e for e in entries if e.status == "draft"]
    posted_openings = [
        e for e in entries if e.status == "posted" and e.entry_type == "opening"
    ]

    # 1. 期初前历史草稿冲突（迁移账套未过滤期初之前单据）
    bs_openings = [e for e in posted_openings if not is_ytd_pnl_opening(e)]
    opening_date = None
    if bs_openings:
        opening_date = max(e.occurred_on for e in bs_openings if e.occurred_on is not None)
    elif posted_openings:
        opening_date = max(
            e.occurred_on for e in posted_openings if e.occurred_on is not None
        )

    if opening_date is not None:
        pre_drafts = [
            e for e in drafts if e.occurred_on is not None and e.occurred_on < opening_date
        ]
        if pre_drafts:
            months = sorted({str(e.occurred_on)[:7] for e in pre_drafts})
            signals.append(
                {
                    "code": "PRE_OPENING_DRAFTS",
                    "level": "high",
                    "category": "historical",
                    "title": "迁移重账风险：存在早于期初日期的草稿",
                    "detail": (
                        f"期初生效日为 {opening_date}，当前仍有 {len(pre_drafts)} 张草稿"
                        f"发生日期早于该日（涉及月份：{', '.join(months)}），直接过账会导致历史期间重复记账。"
                    ),
                    "suggestedAction": (
                        "先与老板核实这批单据是否已包含在期初余额及累计损益中；"
                        "已包含的建议作废归档，确属原账漏记的再补记至当前开放期。"
                    ),
                }
            )

    # 汇总期初余额（资产负债类期初）
    opening_net_dr: dict[str, Decimal] = {}
    for entry in bs_openings:
        for ln in lines_by_entry.get(entry.id, []):
            delta = ln.amount if ln.direction == "debit" else -ln.amount
            opening_net_dr[ln.account_code] = (
                opening_net_dr.get(ln.account_code, Decimal("0")) + delta
            )

    # 2. 股东/关联方其他应收款过高
    sh_receivable = opening_net_dr.get("122102", Decimal("0"))
    all_1221_dr = sum(
        (val for code, val in opening_net_dr.items() if code.startswith("1221") and val > 0),
        Decimal("0"),
    )
    paid_in_cap_cr = -opening_net_dr.get("3001", Decimal("0"))
    if sh_receivable >= Decimal("100000") or (
        all_1221_dr >= Decimal("100000") and all_1221_dr >= paid_in_cap_cr
    ):
        signals.append(
            {
                "code": "HIGH_SHAREHOLDER_RECEIVABLE",
                "level": "high",
                "category": "historical",
                "title": "公私往来待理顺：其他应收款/股东挂账较高",
                "detail": (
                    f"期初 122102 股东往来借方净额 {sh_receivable:,.2f} 元，"
                    f"1221 合计 {all_1221_dr:,.2f} 元（实收资本 {paid_in_cap_cr:,.2f} 元）；"
                    "个人与公司往来长期挂账未清，易在年底影响公司治理规范度评估并产生分红个税涉税关注。"
                ),
                "suggestedAction": (
                    "建议先忠实承接期初不擅改，再按季度分步核查：补齐确属公司经营的垫付票据、"
                    "对冲同主体 2241 应付款，或结合合理薪酬与实际归还逐期化解。"
                ),
            }
        )

    # 3. 库存现金畸高
    cash_bal = opening_net_dr.get("1001", Decimal("0"))
    bank_bal = opening_net_dr.get("1002", Decimal("0"))
    if cash_bal >= Decimal("100000") and cash_bal > bank_bal:
        signals.append(
            {
                "code": "HIGH_CASH_BALANCE",
                "level": "medium",
                "category": "historical",
                "title": "账实偏差待核对：期初库存现金高于银行存款",
                "detail": (
                    f"期初 1001 库存现金 {cash_bal:,.2f} 元，高于 1002 银行存款 "
                    f"{bank_bal:,.2f} 元，通常反映历史私户代收付或零星现金支出未及时理顺。"
                ),
                "suggestedAction": (
                    "切忌单月直接大额冲减盘亏；建议结合实际盘点与历史未入账零星经营支出，"
                    "在后续季度中按凭证合规逐笔理顺。"
                ),
            }
        )

    # 4. 业务招待费超税前扣除上限（营收 5‰）
    revenue = Decimal("0")
    entertainment = Decimal("0")
    for entry in entries:
        if entry.status == "reversed":
            continue
        lns = lines_by_entry.get(entry.id, [])
        if is_ytd_pnl_opening(entry):
            # 损益累计期初分录每行借贷同时记录同等金额，仅取 debit 侧计一次
            for ln in lns:
                if ln.direction != "debit":
                    continue
                if ln.account_code.startswith("5001"):
                    revenue += ln.amount
                elif ln.account_code.startswith("5602002"):
                    entertainment += ln.amount
        elif entry.entry_type != "opening":
            for ln in lns:
                if ln.account_code.startswith("5001"):
                    revenue += ln.amount if ln.direction == "credit" else -ln.amount
                elif ln.account_code.startswith("5602002"):
                    entertainment += ln.amount if ln.direction == "debit" else -ln.amount

    deduct_limit = revenue * Decimal("0.005")
    if entertainment >= Decimal("1000") and entertainment > deduct_limit:
        signals.append(
            {
                "code": "ENTERTAINMENT_OVER_LIMIT",
                "level": "high",
                "category": "current",
                "title": "税前扣除提醒：业务招待费超出营收 5‰ 参考线",
                "detail": (
                    f"累计业务招待费 {entertainment:,.2f} 元，当前主营收入 {revenue:,.2f} 元"
                    f"（5‰ 税前扣除参考上限约 {deduct_limit:,.2f} 元），超出部分年底汇算清缴需作纳税调增。"
                ),
                "suggestedAction": (
                    "复核餐饮类单据业务实质：将符合条件的出差餐补归入差旅费、"
                    "员工内部团建聚餐归入职工福利费，避免后续继续误归招待费。"
                ),
            }
        )

    # 5. 本期实收资本入账（资金账簿印花税提醒）
    capital_added = Decimal("0")
    for entry in entries:
        if entry.status == "reversed" or entry.entry_type == "opening":
            continue
        for ln in lines_by_entry.get(entry.id, []):
            if ln.account_code.startswith("3001") and ln.direction == "credit":
                capital_added += ln.amount
    if capital_added > 0:
        signals.append(
            {
                "code": "PAID_IN_CAPITAL_STAMP_DUTY",
                "level": "medium",
                "category": "current",
                "title": "实收资本入账：建议核对资金账簿印花税",
                "detail": (
                    f"本期非期初凭证存在 3001 实收资本贷方发生额 {capital_added:,.2f} 元，"
                    "按规定实收资本增加需在当期或按季申报资金账簿印花税。"
                ),
                "suggestedAction": (
                    "与老板确认当期是否已在电子税务局完成资金账簿印花税申报"
                    "（小规模纳税人可依法享受减半优惠）。"
                ),
            }
        )

    # 6. 小规模账套误挂一般纳税人应交增值税二级科目（含销项税额方向倒挂检查）
    is_small_scale = "小规模" in taxpayer_type or "small_scale" in taxpayer_type.lower()
    if is_small_scale:
        bad_vat_lines = [
            ln
            for entry in entries
            if entry.status != "reversed"
            for ln in lines_by_entry.get(entry.id, [])
            if ln.account_code.startswith("2221001")
        ]
        bad_vat_codes = sorted({f"{ln.account_code} {ln.account_name}".strip() for ln in bad_vat_lines})
        if bad_vat_codes:
            output_vat_dr = sum(
                (ln.amount if ln.direction == "debit" else -ln.amount)
                for ln in bad_vat_lines
                if ln.account_code.startswith("222100105") or "销项税额" in (ln.account_name or "")
            )
            direction_note = (
                f"；其中销项税额在借方净挂 {output_vat_dr:,.2f} 元（正常应在贷方），疑为历史缴税或红冲未对冲"
                if output_vat_dr > 0
                else ""
            )
            signals.append(
                {
                    "code": "SMALL_SCALE_GENERAL_VAT_ACCOUNT",
                    "level": "medium",
                    "category": "historical",
                    "title": "科目口径核对：小规模账套出现一般纳税人增值税科目",
                    "detail": (
                        f"检测到科目 {', '.join(bad_vat_codes)}。"
                        "小规模纳税人即使开具增值税专用发票，会计科目也统一用 2221026（应交增值税-小规模专用），"
                        f"不设「销项税额/进项税额」专栏{direction_note}。"
                    ),
                    "suggestedAction": (
                        "先核对是否从早期一般纳税人转小规模遗留、或老代账拆挂未对冲；"
                        "若属期初遗留串科目，建议在本季按规则凭证结转归位至 2221026，同时保持期初原账不变。"
                    ),
                }
            )

    # 7. 未匹配银行流水积压
    bank_candidates = sum(
        1
        for tx in source_transactions
        if "bank" in str(tx.source_type or "").lower() and tx.status == "candidate"
    )
    if bank_candidates >= 20:
        signals.append(
            {
                "code": "UNMATCHED_BANK_BACKLOG",
                "level": "medium",
                "category": "current",
                "title": "对账进度提示：待认领银行流水积压较多",
                "detail": (
                    f"共有 {bank_candidates} 条银行流水处于待认领（candidate）状态，"
                    "需确认是否混入期初前历史流水或尚未开启回款/报销匹配。"
                ),
                "suggestedAction": (
                    "建议先清理早于期初余额日期的冗余流水，再引导老板按月对剩余流水做回款核销与费用归类。"
                ),
            }
        )

    return signals


def summarize_drafts(
    entries: list[JournalEntry],
    lines_by_entry: dict[str, list[JournalLine]],
    *,
    top_n: int = 10,
) -> dict[str, Any]:
    """统计待过账草稿的月份分布、不平数及高频借贷科目组合。"""
    drafts = [e for e in entries if e.status == "draft"]
    month_counter: Counter[str] = Counter()
    pair_counter: Counter[tuple[str, str]] = Counter()
    unbalanced = 0

    for entry in drafts:
        month_key = str(entry.occurred_on or entry.period_start or "")[:7]
        if month_key:
            month_counter[month_key] += 1
        lns = lines_by_entry.get(entry.id, [])
        dr_sum = sum((ln.amount for ln in lns if ln.direction == "debit"), Decimal("0"))
        cr_sum = sum((ln.amount for ln in lns if ln.direction == "credit"), Decimal("0"))
        if abs(dr_sum - cr_sum) > Decimal("0.01"):
            unbalanced += 1
        dr_labels = sorted(
            {f"{ln.account_code} {ln.account_name}".strip() for ln in lns if ln.direction == "debit"}
        )
        cr_labels = sorted(
            {f"{ln.account_code} {ln.account_name}".strip() for ln in lns if ln.direction == "credit"}
        )
        if dr_labels or cr_labels:
            pair_counter[(" + ".join(dr_labels), " + ".join(cr_labels))] += 1

    return {
        "total": len(drafts),
        "unbalanced": unbalanced,
        "byMonth": [{"month": m, "count": cnt} for m, cnt in sorted(month_counter.items())],
        "topAccountPairs": [
            {"debit": drp, "credit": crp, "count": cnt}
            for (drp, crp), cnt in pair_counter.most_common(top_n)
        ],
    }
