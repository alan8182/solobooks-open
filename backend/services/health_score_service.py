# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""确定性经营健康评分与财税体检引擎 (Unified Deterministic Health Engine).

融合两层确定性规则（总耗时 < 15ms，不依赖 LLM，可解释、可复现、可测试）：
1. 月度动态经营检查（本月单据发票附着率、单笔超千元无票、结账检查、报税逾期、月度现金流与盈亏）；
2. 账面存量深度体检（复用 ``health_scan_service.run_health_scan(mode="balance", use_ai=False)``
   的 R-01～R-20 规则库，覆盖股东借款 1221、个人垫资 2241、账面假现金 1001、负库存 1405、
   零折旧 1601/1602、招待费超 5‰、增值税串户、小规模 500 万临界、往来倒挂/串户/无主挂账、
   大额预付、资不抵债与零散尾差）。
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
import re
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.money import ZERO, money, money_text
from services.company_entity_service import pays_corporate_income_tax
from services.health_scan_service import run_health_scan
from services.invoice_tracking import (
    effective_invoice_status,
    has_invoice,
    silent_non_invoice_expense_reason,
)

ENGINE_VERSION = "UNIFIED-HEALTH-V2"

_SALARY_SETTLEMENT_SOURCES = frozenset(
    {
        "salary_pay", "salary_social", "salary_housing_fund", "salary_iit",
        "annual_bonus_pay", "annual_bonus_iit",
    }
)
_INTERNAL_ASSET_SOURCES = frozenset(
    {"fixed_asset_depreciation", "intangible_amortization"}
)
_AR_AP_ROOTS = frozenset({"1122", "1123", "1221", "2202", "2203", "2205", "2241"})
_REVENUE_YTD_PREFIXES = ("5001", "5051", "5301", "6001", "6051", "6301")
_EXPENSE_YTD_PREFIXES = ("5401", "5402", "5403", "5601", "5602", "5603", "5711", "5801", "4301", "6401", "6402", "6403", "6601", "6602", "6603", "6711", "6801")

# 将 health_scan_service 的 R-01～R-20 规则映射到经营健康 5 大维度
_BALANCE_RULE_DIM_MAP: Dict[str, str] = {
    "R-04": "integrity",
    "R-16": "integrity",
    "R-17": "integrity",
    "R-20": "integrity",
    "R-10": "invoice",
    "R-15": "invoice",
    "R-18": "invoice",
    "R-02": "cashflow",
    "R-07": "cashflow",
    "R-08": "cashflow",
    "R-01": "tax",
    "R-05": "tax",
    "R-06": "tax",
    "R-11": "tax",
    "R-12": "tax",
    "R-13": "tax",
    "R-03": "profit",
    "R-09": "profit",
    "R-19": "profit",
}

_BALANCE_RULE_ROUTES: Dict[str, Tuple[str, str, str]] = {
    # code: (boss_route, accounting_route, action_label)
    "R-01": ("/reports/advance-balances", "/reports/sub-ledger", "排查往来余额"),
    "R-02": ("/reports/advance-balances", "/reports/sub-ledger", "查看垫付台账"),
    "R-03": ("/reports/income-statement", "/reports/income-statement", "查看赚亏明细"),
    "R-04": ("/closing-wizard", "/closing-wizard", "去核对结账"),
    "R-05": ("/reports/balance-sheet", "/reports/sub-ledger", "查看研发科目"),
    "R-06": ("/assets", "/assets", "去核对固定资产"),
    "R-07": ("/reports/balance-sheet", "/reports/sub-ledger", "核对现金余额"),
    "R-08": ("/reports/balance-sheet", "/reports/sub-ledger", "核对预收款项"),
    "R-09": ("/reports/balance-sheet", "/reports/balance-sheet", "查看资产负债表"),
    "R-10": ("/reports/balance-sheet", "/reports/sub-ledger", "排查存货异常"),
    "R-11": ("/tax-filing", "/tax-filing", "查看税务测算"),
    "R-12": ("/tax-filing", "/reports/sub-ledger", "核对应交增值税"),
    "R-13": ("/tax-filing", "/tax-filing", "查看纳税申报"),
    "R-15": ("/reports/advance-balances", "/reports/sub-ledger", "核对往来倒挂"),
    "R-16": ("/reports/advance-balances", "/reports/sub-ledger", "核对串户往来"),
    "R-17": ("/reports/advance-balances", "/reports/sub-ledger", "补齐往来客商"),
    "R-18": ("/reports/balance-sheet", "/reports/sub-ledger", "核对预付账款"),
    "R-19": ("/reports/balance-sheet", "/reports/balance-sheet", "查看净资产状况"),
    "R-20": ("/reports/advance-balances", "/reports/sub-ledger", "清理小额尾差"),
}


def _to_decimal(val: Any) -> Decimal:
    if val is None:
        return Decimal("0")
    if isinstance(val, Decimal):
        return val
    try:
        return Decimal(str(val))
    except Exception:
        return Decimal("0")


def _parse_target_month(target_month: str) -> Optional[Tuple[int, int]]:
    m = re.fullmatch(r"(\d{4})-(0[1-9]|1[0-2])", str(target_month or "").strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


async def build_live_balance_rows_for_health(
    session: AsyncSession,
    company_id: str,
    target_month: str = "",
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """从已过账凭证分录实时聚合截至 target_month 的科目余额表与客商往来明细。

    返回的 ``(balance_rows, partner_rows)`` 可直接喂给
    ``health_scan_service.run_health_scan(mode="balance")``：
    - ``balance_rows``：末级科目余额（已剔除父子前缀重叠），含本年累计损益 ``ytd_debit/ytd_credit``（排除结转凭证）；
    - ``partner_rows``：应收/应付/预收/预付/其他应收应付的客商级净余额，用于 R-15/R-16/R-17/R-20。
    """
    from db.models import JournalEntry, JournalLine

    parsed = _parse_target_month(target_month)
    if parsed:
        year, month_num = parsed
        cutoff_period = date(year, month_num, 1)
        fiscal_year_start = date(year, 1, 1)
    else:
        today = date.today()
        cutoff_period = date(today.year, today.month, 1)
        fiscal_year_start = date(today.year, 1, 1)

    stmt = (
        select(
            JournalLine.account_code,
            JournalLine.account_name,
            JournalLine.direction,
            JournalLine.amount,
            JournalLine.auxiliary,
            JournalEntry.id,
            JournalEntry.period_start,
            JournalEntry.entry_type,
            JournalEntry.metadata_json,
        )
        .join(JournalEntry, JournalLine.journal_entry_id == JournalEntry.id)
        .where(
            JournalEntry.company_id == company_id,
            JournalEntry.status == "posted",
            JournalEntry.period_start <= cutoff_period,
        )
    )
    result = await session.execute(stmt)
    raw_lines = result.all()
    if not raw_lines:
        return [], []

    account_buckets: Dict[str, Dict[str, Any]] = {}
    partner_buckets: Dict[Tuple[str, str], Dict[str, Any]] = {}

    for (
        acc_code_raw,
        acc_name_raw,
        direction,
        amount_raw,
        auxiliary,
        entry_id,
        period_start,
        entry_type,
        meta,
    ) in raw_lines:
        code = str(acc_code_raw or "").strip()
        if not code:
            continue
        name = str(acc_name_raw or "").strip()
        amt = money(amount_raw or ZERO)
        if amt <= ZERO:
            continue

        bucket = account_buckets.setdefault(
            code,
            {
                "account_code": code,
                "account_name": name,
                "debit": ZERO,
                "credit": ZERO,
                "ytd_debit": ZERO,
                "ytd_credit": ZERO,
            },
        )
        if not bucket["account_name"] and name:
            bucket["account_name"] = name

        if direction == "debit":
            bucket["debit"] += amt
        elif direction == "credit":
            bucket["credit"] += amt

        # 本年累计损益发生额（供 R-11 业务招待费 5‰、R-13 小规模 500 万红线使用）
        if period_start is not None and fiscal_year_start <= period_start <= cutoff_period:
            meta_dict = meta if isinstance(meta, dict) else {}
            is_closing = entry_type == "closing" or bool(meta_dict.get("isClosingTransfer"))
            is_opening = entry_type == "opening"
            is_ytd_opening = is_opening and str(entry_id or "").endswith("-ytd")

            if not is_closing and (not is_opening or is_ytd_opening):
                if is_ytd_opening:
                    # 年中建账 YTD 过渡凭证：按自然方向取数，避免对冲边重复统计
                    if direction == "credit" and code.startswith(_REVENUE_YTD_PREFIXES):
                        bucket["ytd_credit"] += amt
                    elif direction == "debit" and code.startswith(_EXPENSE_YTD_PREFIXES):
                        bucket["ytd_debit"] += amt
                else:
                    if code.startswith(_REVENUE_YTD_PREFIXES) or code.startswith(_EXPENSE_YTD_PREFIXES):
                        if direction == "debit":
                            bucket["ytd_debit"] += amt
                        elif direction == "credit":
                            bucket["ytd_credit"] += amt

        # 客商级往来余额归集（R-15 / R-16 / R-17 / R-20）
        if code[:4] in _AR_AP_ROOTS:
            aux = auxiliary if isinstance(auxiliary, dict) else {}
            partner_name = str(
                aux.get("partnerName")
                or aux.get("partner_name")
                or aux.get("counterparty")
                or ""
            ).strip()
            pkey = (code, partner_name)
            pb = partner_buckets.setdefault(
                pkey,
                {
                    "account_code": code,
                    "account_name": name,
                    "partner_name": partner_name,
                    "debit": ZERO,
                    "credit": ZERO,
                },
            )
            if not pb["account_name"] and name:
                pb["account_name"] = name
            if direction == "debit":
                pb["debit"] += amt
            elif direction == "credit":
                pb["credit"] += amt

    # 剔除父子前缀重叠（防御性保护 health_scan_service._normalize_rows）
    numeric_codes = sorted(c for c in account_buckets if re.fullmatch(r"\d{4,}", c))
    parent_codes_to_drop: set[str] = set()
    for idx, code in enumerate(numeric_codes):
        for nxt in numeric_codes[idx + 1 :]:
            if nxt.startswith(code):
                parent_codes_to_drop.add(code)
                break
            if not nxt.startswith(code[:4]):
                break

    balance_rows: List[Dict[str, Any]] = []
    for code in sorted(account_buckets):
        if code in parent_codes_to_drop:
            continue
        b = account_buckets[code]
        net_val = b["debit"] - b["credit"]
        end_debit = net_val if net_val > ZERO else ZERO
        end_credit = -net_val if net_val < ZERO else ZERO
        if end_debit == ZERO and end_credit == ZERO and b["ytd_debit"] == ZERO and b["ytd_credit"] == ZERO:
            continue
        balance_rows.append(
            {
                "account_code": code,
                "account_name": b["account_name"],
                "debit_balance": money_text(end_debit),
                "credit_balance": money_text(end_credit),
                "ytd_debit": money_text(b["ytd_debit"]),
                "ytd_credit": money_text(b["ytd_credit"]),
            }
        )

    partner_rows: List[Dict[str, Any]] = []
    for (_, _), pb in sorted(partner_buckets.items()):
        net_val = pb["debit"] - pb["credit"]
        if net_val == ZERO:
            continue
        partner_rows.append(
            {
                "account_code": pb["account_code"],
                "account_name": pb["account_name"],
                "partner_name": pb["partner_name"],
                "debit_balance": money_text(net_val if net_val > ZERO else ZERO),
                "credit_balance": money_text(-net_val if net_val < ZERO else ZERO),
            }
        )

    return balance_rows, partner_rows


def _normalize_severity(raw_severity: str) -> str:
    s = str(raw_severity or "").strip().upper()
    if s in ("CRITICAL", "HIGH"):
        return "high"
    if s == "LOW":
        return "low"
    return "medium"


def _scale_balance_deduction(raw_deduction: int, severity: str) -> int:
    """将余额表体检扣分缩放到五维加权体系中，避免单项存量风险直接打穿整维。"""
    if raw_deduction <= 0:
        return 0
    if severity == "high":
        return min(max(4, round(raw_deduction * 0.5)), 8)
    if severity == "low":
        return min(max(2, round(raw_deduction * 0.4)), 4)
    return min(max(3, round(raw_deduction * 0.45)), 6)


def _balance_flag_dual_copy(flag: Dict[str, Any], *, is_non_ltd: bool) -> Dict[str, str]:
    """为账面存量规则生成老板大白话 + 会计专业双视角文案。"""
    code = str(flag.get("code") or "")
    amount = str(flag.get("amount") or "")
    amt_suffix = f"（{amount}）" if amount else ""
    boss_title = str(flag.get("painTitle") or flag.get("name") or code)
    boss_desc = str(flag.get("desc") or "")
    fix = str(flag.get("fix") or "")
    if fix and fix not in boss_desc:
        boss_desc = f"{boss_desc} 建议：{fix}" if boss_desc else fix

    accounting_titles = {
        "R-01": f"1221 其他应收款借方挂账偏高{amt_suffix}",
        "R-02": f"2241 其他应付款贷方挂账偏高{amt_suffix}",
        "R-03": f"3104 未分配利润净额异常贴近零{amt_suffix}",
        "R-04": f"科目余额表借贷试算不平{amt_suffix}",
        "R-05": "研发支出未配套研发费用辅助账",
        "R-06": f"1601 固定资产有余额但 1602 累计折旧为零{amt_suffix}",
        "R-07": f"1001 库存现金借方余额异常偏高{amt_suffix}",
        "R-08": f"2203/2205 预收款项大额挂账{amt_suffix}",
        "R-09": "3001 实收资本期末余额为零",
        "R-10": f"存货科目（1403/1405/1408）贷方负库存{amt_suffix}",
        "R-11": f"本年累计 5602002 业务招待费超营收 5‰ 限额{amt_suffix}",
        "R-12": f"2221 应交增值税科目串户或销项税额借方倒挂{amt_suffix}",
        "R-13": f"本年累计营收逼近小规模 500 万临界值{amt_suffix}",
        "R-15": f"往来科目存在反向余额（借贷倒挂）{amt_suffix}",
        "R-16": f"同科目借贷等额未对冲（疑似客商串户）{amt_suffix}",
        "R-17": f"往来科目缺失客商辅助核算{amt_suffix}",
        "R-18": f"1123 预付账款占流动资金/资产比例异常{amt_suffix}",
        "R-19": f"所有者权益为负或累计未弥补亏损侵蚀权益{amt_suffix}",
        "R-20": f"往来科目存在多笔零散小额尾差{amt_suffix}",
    }
    acc_title = accounting_titles.get(code) or f"{code} {flag.get('name') or ''}".strip()
    acc_desc = str(flag.get("desc") or "")
    if code == "R-01" and not is_non_ltd and flag.get("estimatedExposure"):
        acc_desc = f"{acc_desc} {flag['estimatedExposure']}。"
    if fix and fix not in acc_desc:
        acc_desc = f"{acc_desc} 处理建议：{fix}" if acc_desc else fix

    boss_route, acc_route, action_label = _BALANCE_RULE_ROUTES.get(
        code, ("/reports/balance-sheet", "/reports/sub-ledger", "去核对明细")
    )
    return {
        "bossTitle": boss_title,
        "bossDescription": boss_desc,
        "accountingTitle": acc_title,
        "accountingDescription": acc_desc,
        "targetRoute": boss_route,
        "targetRouteAccounting": acc_route,
        "actionLabel": action_label,
    }


def _synthesize_perspectives(
    *,
    scan: Optional[Dict[str, Any]],
    penalties: List[Dict[str, Any]],
    tax_score: int,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """合成税局稽查视角 & 银行尽调视角（融合存量扫描结果与本月动态扣分）。"""
    monthly_tax_hits = [
        p for p in penalties
        if p.get("source") == "monthly" and p.get("dimensionCode") in ("tax", "invoice")
    ]
    monthly_bank_hits = [
        p for p in penalties
        if p.get("source") == "monthly" and p.get("dimensionCode") in ("integrity", "cashflow", "profit")
    ]

    if scan and isinstance(scan.get("taxBureauView"), dict) and scan.get("totalScore") is not None:
        tax_view = dict(scan["taxBureauView"])
        if monthly_tax_hits:
            cur_level = str(tax_view.get("riskLevel") or "low")
            has_high_m = any(p["severity"] == "high" for p in monthly_tax_hits)
            if has_high_m:
                tax_view["riskLevel"] = "high"
            elif cur_level == "low":
                tax_view["riskLevel"] = "medium"
            extra_titles = "、".join(f"「{p['title']}」" for p in monthly_tax_hits[:2])
            if cur_level == "low":
                tax_view["details"] = f"账面存量未触红线，但本月存在{extra_titles}，建议尽快补齐合规凭据或完成申报。"
            else:
                tax_view["details"] = f"{tax_view.get('details', '')} 同时本月叠加{extra_titles}。".strip()
            existing_chain = str(tax_view.get("checkChain") or "")
            m_codes = "、".join(str(p.get("code") or "") for p in monthly_tax_hits if p.get("code"))
            tax_view["checkChain"] = "、".join(x for x in (existing_chain, m_codes) if x)
    else:
        if monthly_tax_hits:
            has_high = any(p["severity"] == "high" for p in monthly_tax_hits)
            tax_level = "high" if has_high or tax_score < 12 else "medium"
            names = "、".join(f"「{p['title']}」" for p in monthly_tax_hits[:3])
            tax_details = f"本月排查到{names}，建议及时补齐合规发票、核验涉税往来并按期申报。"
        else:
            tax_level = "low"
            tax_details = "当期发票附着、敏感往来与纳税申报均在可控区间，未触发高频涉税红线。"
        tax_view = {
            "ruleId": "TAX-UNIFIED-V2",
            "riskLevel": tax_level,
            "details": tax_details,
            "checkChain": "、".join(str(p.get("code") or "") for p in monthly_tax_hits if p.get("code")),
        }

    if scan and isinstance(scan.get("bankFunderView"), dict) and scan.get("totalScore") is not None:
        bank_view = dict(scan["bankFunderView"])
        if monthly_bank_hits:
            cur_credit = str(bank_view.get("creditLevel") or "high")
            has_high_b = any(p["severity"] == "high" for p in monthly_bank_hits)
            if has_high_b:
                bank_view["creditLevel"] = "low"
            elif cur_credit == "high":
                bank_view["creditLevel"] = "medium"
            extra_titles = "、".join(f"「{p['title']}」" for p in monthly_bank_hits[:2])
            if cur_credit == "high":
                bank_view["details"] = f"账面底子较稳健，但当月存在{extra_titles}，建议结账整理后再用于对外融资展示。"
            else:
                bank_view["details"] = f"{bank_view.get('details', '')} 且本月存在{extra_titles}。".strip()
            existing_chain = str(bank_view.get("checkChain") or "")
            m_codes = "、".join(str(p.get("code") or "") for p in monthly_bank_hits if p.get("code"))
            bank_view["checkChain"] = "、".join(x for x in (existing_chain, m_codes) if x)
    else:
        if monthly_bank_hits:
            has_high = any(p["severity"] == "high" for p in monthly_bank_hits)
            credit_level = "low" if has_high else "medium"
            names = "、".join(f"「{p['title']}」" for p in monthly_bank_hits[:3])
            bank_details = f"受{names}影响，报表连续性与现金安全垫承压，建议先结清待办并改善经营回款。"
        else:
            credit_level = "high"
            bank_details = "账务试算平衡、现金流与盈利表现稳定，具备良好的银行尽调与信用基础。"
        bank_view = {
            "ruleId": "BANK-UNIFIED-V2",
            "creditLevel": credit_level,
            "details": bank_details,
            "checkChain": "、".join(str(p.get("code") or "") for p in monthly_bank_hits if p.get("code")),
        }

    return tax_view, bank_view


def calculate_health_score(
    entries: List[Dict[str, Any]],
    all_entries: Optional[List[Dict[str, Any]]] = None,
    target_month: str = "",
    checks: Optional[Dict[str, Any]] = None,
    todos: Optional[List[Dict[str, Any]]] = None,
    *,
    entity_type: str = "ltd",
    balance_rows: Optional[List[Dict[str, Any]]] = None,
    partner_rows: Optional[List[Dict[str, Any]]] = None,
    company_profile: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """计算百分制经营健康度评分（月度动态检查 + 账面存量深度体检双引擎融合）。

    维度权重（总计 100 分）：
    1. 账务完整性 (integrity): 20 分
    2. 发票合规度 (invoice):   25 分
    3. 资金安全度 (cashflow):  20 分
    4. 税务合规度 (tax):       20 分
    5. 盈利与成本 (profit):    15 分
    """
    if all_entries is None:
        all_entries = entries

    is_non_ltd = not pays_corporate_income_tax(entity_type)
    penalties: List[Dict[str, Any]] = []
    passed_checks: List[Dict[str, Any]] = []
    penalty_counter = 0

    def add_penalty(
        dim_code: str,
        title: str,
        desc: str,
        deduction: int,
        severity: str,
        route: str = "",
        action: str = "",
        *,
        code: str = "",
        source: str = "monthly",
        amount: str = "",
        estimated_exposure: str = "",
        legal_basis: str = "",
        boss_title: str = "",
        boss_desc: str = "",
        accounting_title: str = "",
        accounting_desc: str = "",
        route_accounting: str = "",
    ) -> None:
        nonlocal penalty_counter
        penalty_counter += 1
        penalties.append({
            "id": f"p-{penalty_counter}",
            "dimensionCode": dim_code,
            "title": title,
            "description": desc,
            "deduction": deduction,
            "severity": severity,
            "targetRoute": route,
            "actionLabel": action,
            "code": code or f"M-{penalty_counter:02d}",
            "source": source,
            "amount": amount or None,
            "estimatedExposure": estimated_exposure or None,
            "legalBasis": legal_basis or None,
            "bossTitle": boss_title or title,
            "bossDescription": boss_desc or desc,
            "accountingTitle": accounting_title or title,
            "accountingDescription": accounting_desc or desc,
            "targetRouteAccounting": route_accounting or route,
        })

    # 1. 基础收支统计
    income = Decimal("0")
    expense = Decimal("0")
    expense_count = 0
    invoice_count = 0
    large_unbilled_expenses: List[Dict[str, Any]] = []

    for e in entries:
        direction = e.get("direction")
        amount = _to_decimal(e.get("amount", 0))
        if direction == "income":
            income += amount
        elif direction == "expense":
            source_type = str(e.get("sourceType") or e.get("source") or "").strip()
            # 工资发放/社保公积金个税缴纳是负债清偿（借2211/2221 贷1002），费用已在计提时计入，不重复拉低盈利分
            if source_type not in _SALARY_SETTLEMENT_SOURCES:
                expense += amount
            category = str(e.get("category") or "").strip()
            is_non_invoice_exempt = (
                bool(silent_non_invoice_expense_reason(e))
                or source_type.startswith(("salary_", "annual_bonus_"))
                or source_type in _INTERNAL_ASSET_SOURCES
                or category in ("折旧", "摊销")
            )
            if not is_non_invoice_exempt:
                expense_count += 1
                if effective_invoice_status(e) in ("has_invoice", "has_receipt") or has_invoice(e):
                    invoice_count += 1
                elif amount >= Decimal("1000"):
                    large_unbilled_expenses.append(e)

    # ----------------------------------------------------
    # 维度 1: 账务完整性 (integrity) - 满分 20
    # ----------------------------------------------------
    integrity_score = 20
    integrity_highlight = "记账规范完整"
    monthly_trial_balance_failed = False

    if checks:
        if not checks.get("canClose", True):
            raw_checks = checks.get("checks")
            if isinstance(raw_checks, dict):
                if raw_checks.get("trial_balance") is False:
                    monthly_trial_balance_failed = True
                    integrity_score -= 8
                    add_penalty(
                        "integrity", "期末试算平衡不平", "借贷总额存在偏差，账套数据不平衡", 8, "high",
                        "/closing-wizard", "去核对结账",
                        code="M-TB",
                        boss_title="本月账目借贷未对齐",
                        boss_desc="系统检测到当期记账存在差额，请先在结账向导核对平衡后再对外提供报表。",
                        accounting_title="期末试算平衡不平（借贷合计不等）",
                        accounting_desc="当期借贷总额存在偏差，账套数据不平衡，需在结账向导排查异常分录。",
                    )
                if raw_checks.get("numbering_gap") is True:
                    integrity_score -= 4
                    add_penalty(
                        "integrity", "记账凭证存在断号", "凭证编号不连续，需重新整理凭证号", 4, "medium",
                        "/closing-wizard", "去整理凭证",
                        code="M-GAP",
                        boss_title="本月凭证编号不连续",
                        boss_desc="存在凭证断号，整理连续后便于后续归档和税务备查。",
                        accounting_title="记账凭证存在断号",
                        accounting_desc="凭证编号不连续，请在结账向导一键重排凭证号。",
                    )
                if raw_checks.get("profit_transfer") is False:
                    integrity_score -= 4
                    add_penalty(
                        "integrity", "期末损益未完成结转", "当期存在未结转的收入或费用科目余额", 4, "medium",
                        "/closing-wizard", "去结转损益",
                        code="M-PNL",
                        boss_title="本月尚未完成月末结账",
                        boss_desc="当月收支还没结转汇总到本年利润，点一下结账向导即可完成。",
                        accounting_title="期末损益未完成结转",
                        accounting_desc="当期存在未结转的 5xxx 损益类科目余额，请在结账向导执行损益结转。",
                    )
            elif isinstance(raw_checks, list):
                by_code = {
                    str(item.get("code") or ""): item
                    for item in raw_checks
                    if isinstance(item, dict)
                }
                if (by_code.get("LEDGER_TO_LEDGER") or {}).get("status") == "blocking":
                    monthly_trial_balance_failed = True
                    integrity_score -= 8
                    add_penalty(
                        "integrity", "期末试算平衡不平", "借贷总额存在偏差，账套数据不平衡", 8, "high",
                        "/closing-wizard", "去核对结账",
                        code="M-TB",
                        boss_title="本月账目借贷未对齐",
                        boss_desc="系统检测到当期记账存在差额，请先在结账向导核对平衡。",
                        accounting_title="期末试算平衡不平（LEDGER_TO_LEDGER）",
                        accounting_desc="借贷总额存在偏差，账套数据不平衡。",
                    )
                if (by_code.get("VOUCHER_TO_SOURCE") or {}).get("status") == "blocking":
                    integrity_score -= 4
                    add_penalty(
                        "integrity", "存在待过账或缺少来源的凭证", "部分凭证尚未过账或缺少原始单据关联，需在结账向导核对", 4, "medium",
                        "/closing-wizard", "去核对凭证",
                        code="M-SRC",
                        boss_title="还有凭证未过账或缺少单据关联",
                        boss_desc="部分记账还未正式入账或没挂原始单据，建议在结账向导核对完成。",
                        accounting_title="存在待过账或缺少来源凭证（VOUCHER_TO_SOURCE）",
                        accounting_desc="部分凭证尚未过账或缺少原始单据关联，需在结账向导核对。",
                    )
                if (by_code.get("BOOK_TO_ACTUAL") or {}).get("status") == "blocking":
                    integrity_score -= 4
                    add_penalty(
                        "integrity", "存在未完成的银行或资产账实核对", "当期银行流水或固定资产总账尚未核对一致", 4, "medium",
                        "/closing-wizard", "去账实核对",
                        code="M-ACT",
                        boss_title="银行存款或资产账实尚未核对一致",
                        boss_desc="账面余额与银行流水或固定资产卡片还有差额，建议先核对平账。",
                        accounting_title="银行或固定资产账实核对未通过（BOOK_TO_ACTUAL）",
                        accounting_desc="当期银行流水或固定资产 1601/1602 总账与卡片尚未核对一致。",
                    )
        else:
            passed_checks.append({
                "code": "M-CLOSE",
                "name": "当期结账前核验",
                "dimension": "integrity",
                "observed": "试算平衡、凭证来源与账实核对均已通过",
                "source": "monthly",
            })
    else:
        draft_count = sum(1 for e in entries if e.get("status") in ("draft", "pending", "pending_review"))
        if draft_count > 0:
            ded = min(draft_count * 2, 8)
            integrity_score -= ded
            add_penalty(
                "integrity", f"存在 {draft_count} 笔待确认记账草稿", "草稿未过账前不计入正式报表", ded, "medium",
                f"/ledger?status=draft&month={target_month}", "去审核入账",
                code="M-DRAFT",
                boss_title=f"有 {draft_count} 笔草稿还没正式入账",
                boss_desc="未确认的草稿不会计入利润表和报税数据，建议及时确认过账。",
            )
        elif entries:
            passed_checks.append({
                "code": "M-DRAFT",
                "name": "当期草稿凭证核查",
                "dimension": "integrity",
                "observed": "当期所有记账条目均已确认过账",
                "source": "monthly",
            })

    if not entries:
        integrity_score = 14
        integrity_highlight = "当期暂无经营流水"
    elif integrity_score == 20:
        integrity_highlight = "试算平衡且分录完备"
    else:
        integrity_highlight = f"扣除 {20 - max(0, integrity_score)} 分，待整理凭证"

    # ----------------------------------------------------
    # 维度 2: 发票合规度 (invoice) - 满分 25
    # ----------------------------------------------------
    invoice_score = 25
    if expense_count == 0:
        compliance_rate = 100
        invoice_highlight = "当期无支出发生"
    else:
        compliance_rate = round(invoice_count / expense_count * 100)
        invoice_highlight = f"发票附着率 {compliance_rate}%"

    if compliance_rate < 85:
        rate_deduction = min(round((85 - compliance_rate) * 0.2), 12)
        invoice_score -= rate_deduction
        add_penalty(
            "invoice", f"发票附着率偏低 ({compliance_rate}%)",
            "低于 85% 行业平均合规线，易被税局关注无票列支",
            rate_deduction, "high",
            f"/ledger?billingStatus=missing&month={target_month}", "去补充发票",
            code="M-INV-RATE",
            boss_title=f"本月支出缺票较多（合规率 {compliance_rate}%）",
            boss_desc="有票支出比例低于 85% 安全线，缺票部分年底可能无法税前抵扣，导致多交所得税。",
            accounting_title=f"当期支出发票附着率偏低（{compliance_rate}%）",
            accounting_desc="低于 85% 行业平均合规线，易被税局关注无票列支并在汇算清缴时产生纳税调增。",
        )
    elif expense_count > 0:
        passed_checks.append({
            "code": "M-INV-RATE",
            "name": "当月支出发票附着率",
            "dimension": "invoice",
            "observed": f"当月支出发票/合规凭据附着率 {compliance_rate}%，高于 85% 合规线",
            "source": "monthly",
        })

    if large_unbilled_expenses:
        large_cnt = len(large_unbilled_expenses)
        large_ded = min(large_cnt * 3, 10)
        invoice_score -= large_ded
        large_total = sum((_to_decimal(e.get("amount", 0)) for e in large_unbilled_expenses), Decimal("0"))
        unbilled_desc = (
            "大额支出无合规凭据，企业所得税汇算清缴时需调增补税"
            if not is_non_ltd
            else "大额支出无合规凭据，经营所得年度汇算清缴（B 表）时需调增补税"
        )
        add_penalty(
            "invoice",
            f"{large_cnt} 笔单笔超千元无票支出 (共 ¥{large_total:,.2f})",
            unbilled_desc,
            large_ded,
            "high",
            f"/ledger?billingStatus=missing&minAmount=1000&month={target_month}",
            "排查大额无票",
            code="M-INV-LARGE",
            amount=f"¥{large_total:,.2f}",
            boss_title=f"有 {large_cnt} 笔超千元花销还没拿到发票",
            boss_desc=f"合计 ¥{large_total:,.2f}，{unbilled_desc}，建议尽快向供应商催票。",
            accounting_title=f"{large_cnt} 笔单笔超千元无票支出（共 ¥{large_total:,.2f}）",
            accounting_desc=unbilled_desc,
        )

    # ----------------------------------------------------
    # 维度 3: 资金安全度 (cashflow) - 满分 20
    # ----------------------------------------------------
    cashflow_score = 20
    net_flow = income - expense

    if net_flow > Decimal("0"):
        cashflow_highlight = f"月净流入 +¥{net_flow:,.2f}"
    elif net_flow == Decimal("0"):
        cashflow_highlight = "月度收支平衡"
    else:
        cashflow_highlight = f"月净流出 -¥{abs(net_flow):,.2f}"

    if income == Decimal("0") and expense > Decimal("5000"):
        cashflow_score -= 6
        add_penalty(
            "cashflow", "当期产生净流出且无营业收入", "需关注公司现金储备跑道与客户回款节点", 6, "medium",
            "/reports/cash-flow", "查看现金流量",
            code="M-CF-ZERO",
            amount=f"¥{expense:,.2f}",
            boss_title="本月只有支出没有进账",
            boss_desc=f"本月净流出 ¥{expense:,.2f} 且暂无营业收入，建议留意账户现金跑道和客户催款。",
        )
    elif net_flow < Decimal("0") and abs(net_flow) > (income * Decimal("1.5")):
        cashflow_score -= 4
        add_penalty(
            "cashflow", "支出明显超出当期营收", "经营活动现金流承压，建议排查应收账款到账情况", 4, "medium",
            "/reports/aging-list", "查看催款清单",
            code="M-CF-DEFICIT",
            amount=f"¥{abs(net_flow):,.2f}",
            boss_title="本月花出去的钱远超进账",
            boss_desc=f"本月净流出 ¥{abs(net_flow):,.2f}，建议去催款清单盯紧未收回的客户欠款。",
            accounting_title="当期经营净流出超过营收 1.5 倍",
            accounting_desc="经营活动现金流承压，建议核查应收账款账龄与大额费用支出。",
        )

    # ----------------------------------------------------
    # 维度 4: 税务合规度 (tax) - 满分 20
    # ----------------------------------------------------
    tax_score = 20
    tax_highlight = "暂无明显税务风险"

    high_risk_entries = []
    for e in entries:
        tags = [str(t) for t in (e.get("riskTags") or []) if t]
        if any(kw in "".join(tags) for kw in ("股东借款", "个人往来", "私户", "大额提现", "跨期", "滞纳金", "罚款")):
            high_risk_entries.append(e)

    if high_risk_entries:
        risk_cnt = len(high_risk_entries)
        risk_ded = min(risk_cnt * 4, 10)
        tax_score -= risk_ded
        tax_highlight = f"排查到 {risk_cnt} 项敏感涉税业务"
        add_penalty(
            "tax",
            f"存在 {risk_cnt} 笔敏感涉税交易（股东往来/跨期等）",
            "股东长期借款或私户关联交易易引发个税与增值税穿透稽查风险",
            risk_ded,
            "high",
            f"/ledger?hasRisk=1&month={target_month}",
            "核验风险标签",
            code="M-TAX-TAG",
            boss_title=f"本月有 {risk_cnt} 笔涉税敏感交易（公私往来/跨期等）",
            boss_desc="涉及股东借款、私户往来或滞纳金等高敏标签，容易触发税务穿透核查，建议逐笔确认凭证。",
        )
    elif entries:
        passed_checks.append({
            "code": "M-TAX-TAG",
            "name": "当月涉税敏感交易筛查",
            "dimension": "tax",
            "observed": "当月凭证未触发股东借款、私户混同或罚款滞纳金等高敏标签",
            "source": "monthly",
        })

    if todos:
        tax_todos = [t for t in todos if "税" in str(t.get("title", "")) or t.get("type") == "tax"]
        overdue_tax = [t for t in tax_todos if t.get("level") in ("urgent", "danger") or t.get("status") == "overdue"]
        if overdue_tax:
            tax_score -= 8
            add_penalty(
                "tax", "存在逾期或即将截止的报税待办", "未按期申报将产生税务罚款及纳税信用降级", 8, "high",
                "/tax-filing", "去处理申报",
                code="M-TAX-OVERDUE",
                boss_title="有逾期或临近截止的报税任务",
                boss_desc="超期未申报会产生滞纳金并影响企业纳税信用等级，请尽快完成申报。",
            )
        else:
            passed_checks.append({
                "code": "M-TAX-TODO",
                "name": "纳税申报时效核查",
                "dimension": "tax",
                "observed": "暂无逾期或紧急未申报税种",
                "source": "monthly",
            })

    # ----------------------------------------------------
    # 维度 5: 盈利与成本 (profit) - 满分 15
    # ----------------------------------------------------
    profit_score = 15
    if income > Decimal("0"):
        profit_rate = round((income - expense) / income * Decimal("100"), 1)
        if profit_rate >= Decimal("20"):
            profit_highlight = f"净利率健康 ({profit_rate}%)"
        elif profit_rate >= Decimal("0"):
            profit_highlight = f"微利状态 (净利率 {profit_rate}%)"
            profit_score -= 2
        else:
            profit_highlight = f"当期亏损 (净利率 {profit_rate}%)"
            profit_score -= 5
            add_penalty(
                "profit", "当期经营出现亏损", "营收无法覆盖当期营业成本及各项费用，需优化毛利与开支", 5, "medium",
                "/reports/income-statement", "查看赚亏明细",
                code="M-LOSS",
                amount=f"¥{abs(income - expense):,.2f}",
                boss_title=f"本月出现亏损（净利率 {profit_rate}%）",
                boss_desc="本月收入未能覆盖成本与日常开销，可点击查看赚亏明细定位大额支出项。",
                accounting_title=f"当期经营亏损（净利率 {profit_rate}%）",
                accounting_desc="营业收入未能覆盖当期营业成本及期间费用，需关注毛利率与费用占比。",
            )
    else:
        profit_highlight = "暂无营业收入"
        if expense > Decimal("0"):
            profit_score -= 4

    # ----------------------------------------------------
    # 融合层：账面存量深度体检（复用 health_scan_service R-01～R-20）
    # ----------------------------------------------------
    dim_scores: Dict[str, int] = {
        "integrity": integrity_score,
        "invoice": invoice_score,
        "cashflow": cashflow_score,
        "tax": tax_score,
        "profit": profit_score,
    }
    dim_max: Dict[str, int] = {
        "integrity": 20,
        "invoice": 25,
        "cashflow": 20,
        "tax": 20,
        "profit": 15,
    }
    dim_balance_hits: Dict[str, List[str]] = {k: [] for k in dim_scores}
    scan_result: Optional[Dict[str, Any]] = None
    balance_triggered_count = 0
    balance_passed_count = 0

    if balance_rows:
        effective_profile = dict(company_profile or {})
        if not effective_profile.get("companyType"):
            effective_profile["companyType"] = "INDIVIDUAL" if is_non_ltd else "LTD"
        if target_month and not effective_profile.get("period"):
            effective_profile["period"] = target_month

        try:
            scan_result = run_health_scan(
                mode="balance",
                rows=balance_rows,
                answers={},
                profile=effective_profile,
                balanceMeta={
                    "period": target_month or "",
                    "balanceType": "ending",
                    "currencyUnit": "yuan",
                    "confirmed": True,
                    "complete": True,
                },
                use_ai=False,
                partner_rows=partner_rows,
            )
        except Exception:
            scan_result = None

    if scan_result:
        for flag in scan_result.get("flags") or []:
            code = str(flag.get("code") or "")
            # 去重：如果月度结账检查已对试算不平扣分，不再重复触发 R-04
            if code == "R-04" and monthly_trial_balance_failed:
                continue
            target_dim = _BALANCE_RULE_DIM_MAP.get(code, "integrity")
            sev = _normalize_severity(flag.get("severity") or "MEDIUM")
            scaled_ded = _scale_balance_deduction(int(flag.get("deduction") or 0), sev)
            copy = _balance_flag_dual_copy(flag, is_non_ltd=is_non_ltd)

            dim_scores[target_dim] -= scaled_ded
            dim_balance_hits[target_dim].append(copy["bossTitle"])
            balance_triggered_count += 1

            add_penalty(
                target_dim,
                copy["bossTitle"],
                copy["bossDescription"],
                scaled_ded,
                sev,
                copy["targetRoute"],
                copy["actionLabel"],
                code=code,
                source="balance",
                amount=str(flag.get("amount") or ""),
                estimated_exposure=str(flag.get("estimatedExposure") or ""),
                legal_basis=str(flag.get("legalBasis") or ""),
                boss_title=copy["bossTitle"],
                boss_desc=copy["bossDescription"],
                accounting_title=copy["accountingTitle"],
                accounting_desc=copy["accountingDescription"],
                route_accounting=copy["targetRouteAccounting"],
            )

        for chk in scan_result.get("checks") or []:
            if chk.get("status") != "PASS":
                continue
            code = str(chk.get("code") or "")
            passed_checks.append({
                "code": code,
                "name": str(chk.get("name") or code),
                "dimension": _BALANCE_RULE_DIM_MAP.get(code, "integrity"),
                "observed": str(chk.get("observed") or "已通过"),
                "source": "balance",
            })
            balance_passed_count += 1

    # 钳位五维得分
    for k in dim_scores:
        dim_scores[k] = max(0, min(dim_max[k], dim_scores[k]))

    integrity_score = dim_scores["integrity"]
    invoice_score = dim_scores["invoice"]
    cashflow_score = dim_scores["cashflow"]
    tax_score = dim_scores["tax"]
    profit_score = dim_scores["profit"]

    # 如果账面存量规则命中某维度但该维度月度 highlight 仍显示“无风险”，更新 highlight
    if dim_balance_hits["tax"] and tax_highlight == "暂无明显税务风险":
        tax_highlight = f"账面检出 {len(dim_balance_hits['tax'])} 项存量涉税隐患"
    if dim_balance_hits["integrity"] and integrity_highlight in ("记账规范完整", "试算平衡且分录完备"):
        integrity_highlight = f"账面检出 {len(dim_balance_hits['integrity'])} 项往来/科目隐患"
    if dim_balance_hits["invoice"] and invoice_highlight == "当期无支出发生":
        invoice_highlight = f"账面检出 {len(dim_balance_hits['invoice'])} 项存货/往来缺票隐患"
    if dim_balance_hits["cashflow"] and cashflow_highlight == "月度收支平衡":
        cashflow_highlight = f"账面检出 {len(dim_balance_hits['cashflow'])} 项资金挂账隐患"
    if dim_balance_hits["profit"] and profit_highlight == "暂无营业收入":
        profit_highlight = f"账面检出 {len(dim_balance_hits['profit'])} 项权益/亏损隐患"

    # 扣分项按严重程度 + 扣分值排序，确保高危隐患优先排在最前
    sev_order = {"high": 0, "medium": 1, "low": 2}
    penalties.sort(key=lambda p: (sev_order.get(p["severity"], 9), -int(p["deduction"]), p["id"]))

    # ----------------------------------------------------
    # 总分与等级综合计算
    # ----------------------------------------------------
    total_score = integrity_score + invoice_score + cashflow_score + tax_score + profit_score
    total_score = max(0, min(100, total_score))

    if total_score >= 85:
        level_code = "excellent"
        level_str = "优秀"
        level_label = "稳健优秀"
        summary = "各项财税指标均处于良性区间，账务与发票合规度高，暂无重大风控隐患。"
    elif total_score >= 70:
        level_code = "good"
        level_str = "良好"
        level_label = "运营良好"
        summary = "整体经营状况平稳，核心账目清晰，可重点跟进缺票与局部存量挂账。"
    elif total_score >= 55:
        level_code = "fair"
        level_str = "一般"
        level_label = "存在隐患"
        summary = "发现若干发票缺漏、未结账待办或账面存量挂账，建议尽快排查整改，防范财税合规风险。"
    else:
        level_code = "poor"
        level_str = "需改善"
        level_label = "急需整改"
        summary = "账务完整性、发票合规率或账面存量风险较突出，需立即梳理原始凭证与重点挂账。"

    # 构造前端五维指标详情
    dimension_details = [
        {
            "code": "integrity",
            "name": "账务完整性",
            "score": round(integrity_score / 20 * 100),
            "weight": 20,
            "rawScore": integrity_score,
            "status": "pass" if integrity_score >= 16 else ("warning" if integrity_score >= 12 else "danger"),
            "highlight": integrity_highlight,
            "tips": "衡量结账核验、试算平衡、客商串户与尾差清理情况",
        },
        {
            "code": "invoice",
            "name": "发票合规度",
            "score": round(invoice_score / 25 * 100),
            "weight": 25,
            "rawScore": invoice_score,
            "status": "pass" if invoice_score >= 20 else ("warning" if invoice_score >= 15 else "danger"),
            "highlight": invoice_highlight,
            "tips": "考核支出发票附着率、大额无票、负库存与往来倒挂",
        },
        {
            "code": "cashflow",
            "name": "资金安全度",
            "score": round(cashflow_score / 20 * 100),
            "weight": 20,
            "rawScore": cashflow_score,
            "status": "pass" if cashflow_score >= 16 else ("warning" if cashflow_score >= 12 else "danger"),
            "highlight": cashflow_highlight,
            "tips": "评估月度净现金流、库存现金虚高与大额垫资/预收挂账",
        },
        {
            "code": "tax",
            "name": "税务合规度",
            "score": round(tax_score / 20 * 100),
            "weight": 20,
            "rawScore": tax_score,
            "status": "pass" if tax_score >= 16 else ("warning" if tax_score >= 12 else "danger"),
            "highlight": tax_highlight,
            "tips": "监测股东借款、招待费 5‰、增值税口径、500 万红线与申报时效",
        },
        {
            "code": "profit",
            "name": "盈利与成本",
            "score": round(profit_score / 15 * 100),
            "weight": 15,
            "rawScore": profit_score,
            "status": "pass" if profit_score >= 12 else ("warning" if profit_score >= 9 else "danger"),
            "highlight": profit_highlight,
            "tips": "考察净利率水平、累计亏损侵蚀与实收资本结构",
        },
    ]

    dimensions_dict = {d["name"]: d["score"] for d in dimension_details}

    suggestions: List[str] = []
    if penalties:
        for p in penalties[:3]:
            suggestions.append(f"{p['title']}：{p['description']}")
    else:
        suggestions.append("本月各项财务动作规范，建议保持并及时完成期末关账")

    key_metrics = [
        {"label": "发票合规率", "value": f"{compliance_rate}%", "status": "pass" if compliance_rate >= 85 else "warning"},
        {"label": "当月净收支", "value": f"{'+' if net_flow > 0 else ''}¥{net_flow:,.2f}", "status": "pass" if net_flow >= 0 else "danger"},
        {"label": "待排查扣分项", "value": f"{len(penalties)} 项", "status": "pass" if not penalties else ("warning" if len(penalties) <= 2 else "danger")},
    ]

    tax_bureau_view, bank_funder_view = _synthesize_perspectives(
        scan=scan_result,
        penalties=penalties,
        tax_score=tax_score,
    )

    return {
        "month": target_month,
        "totalScore": total_score,
        "level": level_str,
        "levelCode": level_code,
        "levelLabel": level_label,
        "summary": summary,
        "dimensions": dimensions_dict,
        "dimensionDetails": dimension_details,
        "penalties": penalties,
        "suggestions": suggestions,
        "keyMetrics": key_metrics,
        "taxRiskScore": 100 - round(tax_score / 20 * 100),
        "taxRiskLevel": "低" if tax_score >= 18 else ("中" if tax_score >= 12 else "高"),
        "riskItems": [p["title"] for p in penalties if p["dimensionCode"] == "tax"],
        "taxBureauView": tax_bureau_view,
        "bankFunderView": bank_funder_view,
        "passedChecks": passed_checks,
        "balanceScanSummary": {
            "scannedAccounts": len(balance_rows or []),
            "triggeredCount": balance_triggered_count,
            "passedCount": balance_passed_count,
        },
        "engineVersion": ENGINE_VERSION,
    }
