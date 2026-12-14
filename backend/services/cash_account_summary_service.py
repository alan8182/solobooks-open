# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""全口径资金账户汇总与分户账实核对引擎（1001 现金 / 1002 多银行卡 / 1012* 三方支付）。

单一真相口径（与资产负债表「货币资金」逐分勾稽）：
- 总账层：从权威表 `journal_entries` + `journal_lines` 汇总截至目标月末的
  `1001*`（库存现金）、`1002*`（银行存款）、`1012*`（其他货币资金：1012001 微信 /
  1012002 支付宝 / 1012003 银行互转在途 / 1012099 其他 / 1012 历史）净额。
- 银行分户层：按 `line.auxiliary['bank_account_id']` 汇总每张银行卡的账面余额；
  历史未挂辅助核算的 `1002` 分录只读不改（严守 A1/A2 不可变），按
  `bank_statement_matches` / `bank_statements.matched_entry_id` 反推归属卡，
  仅单账户公司兜底归入默认户，仍无法归属的显式归入 `unassignedBankBookBalance`。
- 守恒不变量：`sum(各账户账面余额) + unassignedBankBookBalance + inTransitBalance + otherClearingBalance == totalBookBalance`。
"""
from __future__ import annotations

import calendar
import re
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from core.money import ZERO, money, money_text
from db.models import (
    BankAccount,
    JournalEntry,
    JournalLine,
    PlatformBillReviewItem,
)
from db.session import session_scope
from services.alipay_bill_service import list_platform_balance_snapshots
from services.bank_account_service import account_no_last4, list_bank_accounts
from services.database import get_conn

POSTED_STATUSES = ("posted", "reversed")
UNASSIGNED_BANK_KEY = "__unassigned__"


def _month_bounds(month: str) -> tuple[date, date]:
    clean = str(month or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}", clean):
        raise ValueError("month 格式必须为 YYYY-MM")
    year, month_no = (int(part) for part in clean.split("-", 1))
    last_day = calendar.monthrange(year, month_no)[1]
    return date(year, month_no, 1), date(year, month_no, last_day)


async def _load_statement_entry_account_map(
    session: AsyncSession,
    company_id: str,
) -> dict[str, set[str]]:
    """只读映射：从流水配对表反推历史未带 bank_account_id 凭证归属的银行卡。"""
    entry_map: dict[str, set[str]] = {}
    try:
        rows = (
            await session.execute(
                text(
                    "SELECT m.entry_id, s.bank_account_id "
                    "FROM bank_statement_matches m "
                    "JOIN bank_statements s ON s.id = m.statement_id AND s.company_id = m.company_id "
                    "WHERE m.company_id = :cid AND s.bank_account_id IS NOT NULL AND s.bank_account_id != '' "
                    "UNION ALL "
                    "SELECT matched_entry_id AS entry_id, bank_account_id "
                    "FROM bank_statements "
                    "WHERE company_id = :cid AND matched_entry_id IS NOT NULL AND matched_entry_id != '' "
                    "AND bank_account_id IS NOT NULL AND bank_account_id != ''"
                ),
                {"cid": company_id},
            )
        ).all()
        for entry_id, ba_id in rows:
            eid = str(entry_id or "").strip()
            aid = str(ba_id or "").strip()
            if eid and aid:
                entry_map.setdefault(eid, set()).add(aid)
    except Exception:
        pass
    return entry_map


async def compute_bank_book_balances_by_account(
    session: AsyncSession,
    company_id: str,
    up_to_month: str,
) -> dict[str, Any]:
    """计算截至目标月末 `1002` 银行存款按账户拆分的账面余额（与 1002 总账严格守恒）。"""
    _, month_end = _month_bounds(up_to_month)

    acct_rows = (
        await session.execute(
            select(BankAccount)
            .where(BankAccount.company_id == company_id)
            .order_by(
                BankAccount.is_active.desc(),
                BankAccount.is_default.desc(),
                BankAccount.created_at.asc(),
                BankAccount.id.asc(),
            )
        )
    ).scalars().all()
    active_accts = [a for a in acct_rows if a.is_active]
    valid_ba_ids = {str(a.id) for a in acct_rows}
    default_acct = next((a for a in active_accts if a.is_default), None) or (
        active_accts[0] if active_accts else None
    )
    single_fallback_id = (
        str(default_acct.id) if (len(acct_rows) <= 1 and default_acct is not None) else ""
    )

    line_rows = (
        await session.execute(
            select(JournalEntry.id, JournalLine)
            .join(JournalLine, JournalLine.journal_entry_id == JournalEntry.id)
            .where(
                JournalEntry.company_id == company_id,
                JournalEntry.status.in_(POSTED_STATUSES),
                JournalEntry.period_start <= month_end,
                JournalLine.company_id == company_id,
                JournalLine.account_code.startswith("1002"),
            )
        )
    ).all()

    if not line_rows:
        return {
            "hasLines": False,
            "byAccount": {},
            "unassigned": ZERO,
            "total": ZERO,
        }

    entry_to_ba_ids = await _load_statement_entry_account_map(session, company_id)
    by_account: dict[str, Decimal] = {}
    unassigned = ZERO
    total = ZERO

    for entry_id, line in line_rows:
        amt = money(line.amount)
        signed = amt if line.direction == "debit" else -amt
        total = money(total + signed)

        aux = line.auxiliary if isinstance(line.auxiliary, dict) else {}
        ba_id = str(aux.get("bank_account_id") or "").strip()
        if ba_id and ba_id not in valid_ba_ids:
            ba_id = ""
        if not ba_id:
            matched_ids = {
                mid for mid in entry_to_ba_ids.get(str(entry_id), set()) if mid in valid_ba_ids
            }
            if len(matched_ids) == 1:
                ba_id = next(iter(matched_ids))
            elif single_fallback_id:
                ba_id = single_fallback_id

        if ba_id:
            by_account[ba_id] = money(by_account.get(ba_id, ZERO) + signed)
        else:
            unassigned = money(unassigned + signed)

    return {
        "hasLines": True,
        "byAccount": by_account,
        "unassigned": unassigned,
        "total": money(total),
    }


async def _load_statement_stats_by_account(
    company_id: str,
    month: str,
    default_account_id: str,
) -> dict[str, dict[str, Any]]:
    """按银行账户统计当月未匹配笔数与截至当月最新流水日期。"""
    stats: dict[str, dict[str, Any]] = {}
    conn = await get_conn()
    try:
        try:
            cursor = await conn.execute(
                "SELECT bank_account_id, transaction_date, matched_entry_id "
                "FROM bank_statements "
                "WHERE company_id = ? AND substr(transaction_date, 1, 7) <= ?",
                (company_id, month),
            )
            rows = await cursor.fetchall()
        except Exception:
            rows = []
    finally:
        await conn.close()

    for row in rows:
        aid = str(row["bank_account_id"] or "").strip() or default_account_id or UNASSIGNED_BANK_KEY
        bucket = stats.setdefault(aid, {"unmatchedCount": 0, "latestDate": "", "hasAnyStatement": False})
        bucket["hasAnyStatement"] = True
        tx_date = str(row["transaction_date"] or "")[:10]
        if tx_date > bucket["latestDate"]:
            bucket["latestDate"] = tx_date
        if tx_date[:7] == month and not str(row["matched_entry_id"] or "").strip():
            bucket["unmatchedCount"] += 1
    return stats


def _decimal_or_none(value: Any) -> Decimal | None:
    if value is None:
        return None
    return money(value)


def _float_or_none(value: Decimal | None) -> float | None:
    if value is None:
        return None
    return float(money(value))


async def get_cash_accounts_summary(
    company_id: str,
    month: str | None = None,
) -> dict[str, Any]:
    """返回全口径资金账户总览（多银行账户 + 企业支付宝 + 微信商户号 + 库存现金）。"""
    from services.bank_service import get_difference_report

    clean_month = str(month or "").strip() or date.today().strftime("%Y-%m")
    month_start, month_end = _month_bounds(clean_month)

    async with session_scope() as session:
        bank_accounts = await list_bank_accounts(company_id, include_inactive=True, session=session)
        bank_book_info = await compute_bank_book_balances_by_account(session, company_id, clean_month)
        snapshots = await list_platform_balance_snapshots(
            company_id, up_to_month=clean_month, session=session
        )

        # 汇总 1001 / 1002 / 1012* 全口径货币资金（与资产负债表同源）
        cash_rows = (
            await session.execute(
                select(JournalEntry.period_start, JournalLine.account_code, JournalLine.direction, JournalLine.amount)
                .join(JournalLine, JournalLine.journal_entry_id == JournalEntry.id)
                .where(
                    JournalEntry.company_id == company_id,
                    JournalEntry.status.in_(POSTED_STATUSES),
                    JournalEntry.period_start <= month_end,
                    JournalLine.company_id == company_id,
                    (
                        JournalLine.account_code.startswith("1001")
                        | JournalLine.account_code.startswith("1002")
                        | JournalLine.account_code.startswith("1012")
                    ),
                )
            )
        ).all()

        # 待确认的支付宝资金动账笔数（当月）
        try:
            alipay_pending_rows = (
                await session.execute(
                    select(PlatformBillReviewItem.id).where(
                        PlatformBillReviewItem.company_id == company_id,
                        PlatformBillReviewItem.platform == "alipay",
                        PlatformBillReviewItem.status == "pending",
                        PlatformBillReviewItem.occurred_on.like(f"{clean_month}-%"),
                    )
                )
            ).all()
            alipay_pending_count = len(alipay_pending_rows)
        except Exception:
            alipay_pending_count = 0

    total_book_balance = ZERO
    cash_1001_balance = ZERO
    cash_1001_activity = False
    alipay_balance = ZERO
    alipay_activity = False
    wechat_balance = ZERO
    wechat_activity = False
    in_transit_balance = ZERO
    other_clearing_balance = ZERO

    for period_start, code, direction, raw_amt in cash_rows:
        amt = money(raw_amt)
        signed = amt if direction == "debit" else -amt
        total_book_balance = money(total_book_balance + signed)
        in_month = period_start >= month_start
        if code.startswith("1001"):
            cash_1001_balance = money(cash_1001_balance + signed)
            if in_month:
                cash_1001_activity = True
        elif code.startswith("1012002"):
            alipay_balance = money(alipay_balance + signed)
            if in_month:
                alipay_activity = True
        elif code.startswith("1012001") or code == "1012":
            wechat_balance = money(wechat_balance + signed)
            if in_month:
                wechat_activity = True
        elif code.startswith("1012003"):
            in_transit_balance = money(in_transit_balance + signed)
        elif code.startswith("1012"):
            other_clearing_balance = money(other_clearing_balance + signed)

    diff_report = await get_difference_report(company_id, clean_month)
    recon = diff_report.get("balance_reconciliation") or {}
    recon_by_acct = {
        str(item.get("account_id") or ""): item
        for item in (recon.get("accounts") or [])
        if isinstance(item, dict) and item.get("account_id")
    }

    active_banks = [a for a in bank_accounts if a.get("isActive", True)]
    default_bank = next((a for a in active_banks if a.get("isDefault")), None) or (
        active_banks[0] if active_banks else None
    )
    default_bank_id = str(default_bank["id"]) if default_bank else ""
    stmt_stats = await _load_statement_stats_by_account(company_id, clean_month, default_bank_id)

    bank_book_by_acct: dict[str, Decimal] = dict(bank_book_info["byAccount"])
    unassigned_bank_book = money(bank_book_info["unassigned"])
    bank_total_book = money(bank_book_info["total"])

    # 若权威账簿尚无 1002 行，但 legacy diff_report 已有 book_bank_balance，兼容展示
    if not bank_book_info["hasLines"] and money(recon.get("book_bank_balance") or 0) != ZERO:
        legacy_book = money(recon.get("book_bank_balance") or 0)
        bank_total_book = legacy_book
        total_book_balance = money(total_book_balance + legacy_book)
        if default_bank_id:
            bank_book_by_acct[default_bank_id] = legacy_book
        else:
            unassigned_bank_book = legacy_book

    accounts_out: list[dict[str, Any]] = []
    bank_total_actual = ZERO
    latest_bank_date = ""
    unmatched_bank_total = int(diff_report.get("bank_only_count") or 0) + int(
        diff_report.get("book_only_count") or 0
    )

    for acct in bank_accounts:
        aid = str(acct["id"])
        is_active = bool(acct.get("isActive", True))
        book_bal = money(bank_book_by_acct.get(aid, ZERO))
        recon_item = recon_by_acct.get(aid)
        stat = stmt_stats.get(aid) or {}

        recon_has_stmt = bool(
            recon_item is not None
            and (
                recon_item.get("has_data")
                or recon_item.get("balance_source") == "prior_statement"
            )
        )
        actual_bal: Decimal | None = None
        actual_source = ""
        if recon_has_stmt and recon_item is not None:
            actual_bal = money(recon_item.get("bank_closing_balance") or 0)
            actual_source = str(recon_item.get("balance_source") or "month_statement")

        if not is_active and book_bal == ZERO and (actual_bal is None or actual_bal == ZERO):
            continue

        if actual_bal is not None:
            bank_total_actual = money(bank_total_actual + actual_bal)
        tx_date = str(stat.get("latestDate") or "")
        if tx_date > latest_bank_date:
            latest_bank_date = tx_date

        diff_val = money(actual_bal - book_bal) if actual_bal is not None else None
        flow_balanced = (
            bool(recon_item.get("flow_balanced", True))
            if recon_has_stmt and recon_item is not None
            else True
        )
        acct_unmatched = int(stat.get("unmatchedCount") or 0)
        reconciled = (
            actual_bal is not None
            and diff_val is not None
            and abs(diff_val) <= Decimal("0.01")
            and flow_balanced
            and acct_unmatched == 0
        )

        last4 = str(acct.get("accountNoLast4") or account_no_last4(acct.get("accountNo")))
        type_label = (
            "基本户"
            if acct.get("accountType") == "basic"
            else ("经营专卡" if acct.get("accountType") == "personal_biz" else "一般户")
        )
        sub_label = f"{type_label} · 尾号 {last4}" if last4 else type_label

        accounts_out.append({
            "id": aid,
            "kind": "bank",
            "accountCode": "1002",
            "name": str(acct.get("name") or "未命名银行账户"),
            "subLabel": sub_label,
            "bankName": str(acct.get("bankName") or ""),
            "accountNoLast4": last4,
            "accountType": str(acct.get("accountType") or "general"),
            "isDefault": bool(acct.get("isDefault")),
            "isActive": is_active,
            "hasStatements": bool(stat.get("hasAnyStatement")),
            "bookBalance": float(book_bal),
            "bookBalanceText": money_text(book_bal),
            "actualBalance": _float_or_none(actual_bal),
            "actualBalanceText": money_text(actual_bal) if actual_bal is not None else None,
            "actualBalanceSource": actual_source,
            "actualBalanceDate": tx_date,
            "difference": _float_or_none(diff_val),
            "differenceText": money_text(diff_val) if diff_val is not None else None,
            "reconciled": reconciled,
            "flowBalanced": flow_balanced,
            "unmatchedCount": acct_unmatched,
            "pendingReviewCount": 0,
        })

    # 若尚未建任何 BankAccount 档案但存在流水余额，仍保证汇总可用
    if not bank_accounts and (recon.get("has_data") or bank_total_book != ZERO):
        actual_bal = _decimal_or_none(recon.get("bank_closing_balance")) if recon.get("has_data") else None
        if actual_bal is not None:
            bank_total_actual = actual_bal
        stat = stmt_stats.get(UNASSIGNED_BANK_KEY) or {}
        latest_bank_date = str(stat.get("latestDate") or "")

    # 企业支付宝（1012002）
    alipay_snap = snapshots.get("alipay")
    alipay_configured = (
        alipay_balance != ZERO
        or alipay_activity
        or alipay_snap is not None
        or alipay_pending_count > 0
    )
    if alipay_configured:
        actual_bal = money(alipay_snap["closingBalanceText"]) if alipay_snap else None
        diff_val = money(actual_bal - alipay_balance) if actual_bal is not None else None
        reconciled = (
            actual_bal is not None
            and diff_val is not None
            and abs(diff_val) <= Decimal("0.01")
            and alipay_pending_count == 0
        )
        accounts_out.append({
            "id": "platform:alipay",
            "kind": "alipay",
            "accountCode": "1012002",
            "name": "企业支付宝",
            "subLabel": (
                f"账号 {alipay_snap['accountLabel']}"
                if alipay_snap and alipay_snap.get("accountLabel")
                else "1012002 · 三方资金账户"
            ),
            "bankName": "支付宝",
            "accountNoLast4": "",
            "accountType": "alipay",
            "isDefault": False,
            "isActive": True,
            "hasStatements": bool(alipay_snap),
            "bookBalance": float(alipay_balance),
            "bookBalanceText": money_text(alipay_balance),
            "actualBalance": _float_or_none(actual_bal),
            "actualBalanceText": money_text(actual_bal) if actual_bal is not None else None,
            "actualBalanceSource": str(alipay_snap.get("source") or "") if alipay_snap else "",
            "actualBalanceDate": str(alipay_snap.get("asOfDate") or alipay_snap.get("month") or "") if alipay_snap else "",
            "actualBalanceMonth": str(alipay_snap.get("month") or "") if alipay_snap else "",
            "isPriorMonthSnapshot": bool(alipay_snap.get("isPriorMonth")) if alipay_snap else False,
            "difference": _float_or_none(diff_val),
            "differenceText": money_text(diff_val) if diff_val is not None else None,
            "reconciled": reconciled,
            "flowBalanced": True,
            "unmatchedCount": 0,
            "pendingReviewCount": alipay_pending_count,
        })

    # 微信商户号（1012001 / 历史 1012）
    wechat_snap = snapshots.get("wechat")
    wechat_configured = wechat_balance != ZERO or wechat_activity or wechat_snap is not None
    if wechat_configured:
        actual_bal = money(wechat_snap["closingBalanceText"]) if wechat_snap else None
        diff_val = money(actual_bal - wechat_balance) if actual_bal is not None else None
        reconciled = (
            actual_bal is not None
            and diff_val is not None
            and abs(diff_val) <= Decimal("0.01")
        )
        accounts_out.append({
            "id": "platform:wechat",
            "kind": "wechat",
            "accountCode": "1012001",
            "name": "微信商户号",
            "subLabel": "1012001 · 三方资金账户",
            "bankName": "微信支付",
            "accountNoLast4": "",
            "accountType": "wechat",
            "isDefault": False,
            "isActive": True,
            "hasStatements": bool(wechat_snap),
            "bookBalance": float(wechat_balance),
            "bookBalanceText": money_text(wechat_balance),
            "actualBalance": _float_or_none(actual_bal),
            "actualBalanceText": money_text(actual_bal) if actual_bal is not None else None,
            "actualBalanceSource": str(wechat_snap.get("source") or "") if wechat_snap else "",
            "actualBalanceDate": str(wechat_snap.get("asOfDate") or wechat_snap.get("month") or "") if wechat_snap else "",
            "actualBalanceMonth": str(wechat_snap.get("month") or "") if wechat_snap else "",
            "isPriorMonthSnapshot": bool(wechat_snap.get("isPriorMonth")) if wechat_snap else False,
            "difference": _float_or_none(diff_val),
            "differenceText": money_text(diff_val) if diff_val is not None else None,
            "reconciled": reconciled,
            "flowBalanced": True,
            "unmatchedCount": 0,
            "pendingReviewCount": 0,
        })

    # 库存现金（1001）
    if cash_1001_balance != ZERO or cash_1001_activity:
        accounts_out.append({
            "id": "cash:1001",
            "kind": "cash",
            "accountCode": "1001",
            "name": "库存现金",
            "subLabel": "1001 · 手头现金",
            "bankName": "",
            "accountNoLast4": "",
            "accountType": "cash",
            "isDefault": False,
            "isActive": True,
            "hasStatements": False,
            "bookBalance": float(cash_1001_balance),
            "bookBalanceText": money_text(cash_1001_balance),
            "actualBalance": None,
            "actualBalanceText": None,
            "actualBalanceSource": "",
            "actualBalanceDate": "",
            "difference": None,
            "differenceText": None,
            "reconciled": True,
            "flowBalanced": True,
            "unmatchedCount": 0,
            "pendingReviewCount": 0,
        })

    bank_items = [a for a in accounts_out if a["kind"] == "bank"]
    return {
        "month": clean_month,
        "totalBookBalance": float(total_book_balance),
        "totalBookBalanceText": money_text(total_book_balance),
        "bankTotalBookBalance": float(bank_total_book),
        "bankTotalBookBalanceText": money_text(bank_total_book),
        "bankTotalActualBalance": float(bank_total_actual),
        "bankTotalActualBalanceText": money_text(bank_total_actual),
        "unassignedBankBookBalance": float(unassigned_bank_book),
        "unassignedBankBookBalanceText": money_text(unassigned_bank_book),
        "inTransitBalance": float(in_transit_balance),
        "inTransitBalanceText": money_text(in_transit_balance),
        "otherClearingBalance": float(other_clearing_balance),
        "otherClearingBalanceText": money_text(other_clearing_balance),
        "unmatchedBankCount": unmatched_bank_total,
        "allBankReconciled": bool(recon.get("fully_reconciled")),
        "hasBankStatements": bool(recon.get("has_data")) or any(b["hasStatements"] for b in bank_items),
        "latestBankDate": latest_bank_date,
        "isMultiBankAccount": len(active_banks) >= 2,
        "alipayConfigured": alipay_configured,
        "wechatConfigured": wechat_configured,
        "accounts": accounts_out,
    }
