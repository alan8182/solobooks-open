# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""Close checks against authoritative journals, in the caller's transaction."""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from core.money import ZERO, money, money_text
from db.models import JournalEntry, JournalLine, ReconciliationLink, SourceTransaction
from services.platform_bill_common import (
    ALIPAY_CLEARING_CODE,
    LEGACY_PLATFORM_CLEARING_CODE,
    WECHAT_CLEARING_CODE,
)

# 银行摘要 → 平台。与 bank_service 的候选匹配规则保持同一套关键词与订单号字段：
# 判断「到账是否重复记为收入」只能在该平台自己的账单凭证里找，跨平台比对会误判。
_PLATFORM_INCOME_RULES = (
    ("alipay", "支付宝", re.compile(r"支付宝|Alipay|蚂蚁金服", re.I), "alipay_bill",
     "platform_order_no", ALIPAY_CLEARING_CODE),
    ("wechat", "微信", re.compile(r"微信|财付通|WeChat|Tenpay", re.I), "wechat_bill",
     "wechat_order_no", WECHAT_CLEARING_CODE),
)


async def possible_duplicate_platform_income(
    session: AsyncSession, entry: JournalEntry,
) -> dict[str, Any] | None:
    """Flag a bank import booked as revenue when original platform settlement groups exist.

    微信/支付宝同一口径：银行到账若被直接记成收入（借 1002 贷 5001），而平台上
    已有净额相符的收入/手续费账单凭证，就是同一笔钱记了两遍。这里只提示复核、
    不自动配对、不改数据。

    返回 ``{"platform", "label", "candidateEntryIds"}``；无重复返回 ``None``。
    """
    from services.bank_service import RECONCILIATION_AMOUNT_TOLERANCE

    metadata = entry.metadata_json or {}
    if str(metadata.get("source") or metadata.get("sourceType") or "") != "bank_import":
        return None
    rule = next((item for item in _PLATFORM_INCOME_RULES if item[2].search(entry.summary or "")), None)
    if rule is None:
        return None
    platform, label, _, source, order_field, clearing_code = rule
    own_lines = (await session.execute(select(JournalLine).where(
        JournalLine.journal_entry_id == entry.id, JournalLine.company_id == entry.company_id,
    ))).scalars().all()
    bank_effect = sum((money(line.amount) * (1 if line.direction == "debit" else -1)
                       for line in own_lines if line.account_code == "1002"), ZERO)
    if bank_effect <= ZERO or not any(line.account_code in {"5001", "5051"} for line in own_lines):
        return None
    candidates = (await session.execute(select(JournalEntry, JournalLine).join(
        JournalLine, JournalLine.journal_entry_id == JournalEntry.id,
    ).where(
        JournalEntry.company_id == entry.company_id,
        JournalLine.company_id == entry.company_id,
        JournalEntry.occurred_on >= entry.occurred_on - timedelta(days=5),
        JournalEntry.occurred_on <= entry.occurred_on,
        JournalEntry.status.in_(("draft", "pending_review", "posted")),
        # 1012 是历史平台待结算编码，存量微信/支付宝凭证都可能落在这里，
        # 下方按 metadata.source 再按平台隔离。
        JournalLine.account_code.in_((clearing_code, LEGACY_PLATFORM_CLEARING_CODE)),
    ))).all()
    groups: dict[tuple, dict[str, Any]] = {}
    days: dict[date, dict[str, Any]] = {}
    for candidate, line in candidates:
        candidate_meta = candidate.metadata_json or {}
        if (candidate_meta.get("source") != source
                or candidate_meta.get("is_archive_only") or candidate_meta.get("isArchiveOnly")):
            continue
        key = (candidate.occurred_on, candidate_meta.get(order_field) or candidate.id)
        group = groups.setdefault(key, {"amount": ZERO, "ids": set()})
        group["amount"] += money(line.amount) * (1 if line.direction == "debit" else -1)
        group["ids"].add(candidate.id)
    # Exclude fully refunded orders before forming a complete settlement day.
    for (day, _), group in groups.items():
        if group["amount"] == ZERO:
            continue
        daily = days.setdefault(day, {"amount": ZERO, "ids": set()})
        daily["amount"] += group["amount"]
        daily["ids"].update(group["ids"])
    ids: set[str] = set()
    for group in [*groups.values(), *days.values()]:
        if abs(group["amount"] - bank_effect) <= RECONCILIATION_AMOUNT_TOLERANCE:
            ids.update(group["ids"])
    if not ids:
        return None
    return {"platform": platform, "label": label, "candidateEntryIds": sorted(ids)}


async def bank_close_validation(session: AsyncSession, company_id: str, month_start: date) -> dict:
    from services.bank_service import (
        RECONCILIATION_AMOUNT_TOLERANCE,
        _order_statements_chronologically,
        build_multi_account_balance_reconciliation,
        diagnose_matched_statement_effect,
    )
    from services.accounting_core_service import serialize_journal
    from services.bank_account_service import list_bank_accounts

    next_month = (month_start.replace(day=28) + timedelta(days=4)).replace(day=1)
    sources = (await session.execute(select(SourceTransaction).where(
        SourceTransaction.company_id == company_id,
        SourceTransaction.source_type.in_(("bank", "bank_statement")),
        SourceTransaction.status != "void",
        SourceTransaction.occurred_on >= month_start, SourceTransaction.occurred_on < next_month,
    ))).scalars().all()
    all_links = (await session.execute(select(ReconciliationLink, SourceTransaction).join(
        SourceTransaction, SourceTransaction.id == ReconciliationLink.source_transaction_id,
    ).where(
        ReconciliationLink.company_id == company_id, ReconciliationLink.status == "confirmed",
        SourceTransaction.company_id == company_id, SourceTransaction.status != "void",
        SourceTransaction.source_type.in_(("bank", "bank_statement")),
    ))).all()
    by_source: dict[str, list] = {}
    by_entry: dict[str, set[str]] = {}
    for link, source in all_links:
        by_source.setdefault(source.id, []).append(link)
        by_entry.setdefault(link.journal_entry_id, set()).add(source.id)
    # Read actual statement balances in this transaction; never trust projection
    # billing flags or a separate connection's possibly stale view at close time.
    # 兼容未建 bank_account_id 列的早期隔离测试表（见各 test_*.py 内联建表）；
    # 用 savepoint 包裹探测，避免在 PostgreSQL 事务中触发 InFailedSqlTransaction。
    has_account_col = True
    try:
        async with session.begin_nested():
            statements = [dict(row) for row in (await session.execute(text(
                "SELECT id, transaction_date, amount, balance, source_row_index, bank_account_id FROM bank_statements "
                "WHERE company_id = :company AND transaction_date >= :start AND transaction_date < :end "
                # 同秒多笔只靠日期分不出先后，按导入时保存的文件行序；与 bank_service
                # 的 _STATEMENT_ORDER 保持一致，避免结账校验与余额核对各算一套顺序。
                "ORDER BY transaction_date, source_row_index IS NULL, source_row_index, id"
            ), {"company": company_id, "start": month_start.isoformat(), "end": next_month.isoformat()})).mappings()]
    except Exception:
        has_account_col = False
        statements = [dict(row) for row in (await session.execute(text(
            "SELECT id, transaction_date, amount, balance, source_row_index FROM bank_statements "
            "WHERE company_id = :company AND transaction_date >= :start AND transaction_date < :end "
            "ORDER BY transaction_date, source_row_index IS NULL, source_row_index, id"
        ), {"company": company_id, "start": month_start.isoformat(), "end": next_month.isoformat()})).mappings()]
    stmt_amount_by_id = {stmt["id"]: stmt.get("amount") for stmt in statements}

    # 一笔流水的身份是银行流水号（external_key），不是 source_transactions 的行。
    # 同一笔流水可能有两行：导入时建的 bank 锚点，加上入账凭证的出处行
    # （2026-11-27：AI 入账按 sourceType=bank_statement 建了第二行）。按行逐条
    # 统计会把已核对的流水再报一次「未核对入账」，出处行的摘要还只有分类名，
    # 用户在银行页找不到对应流水。组内已有确认核销链的行时以这些行为准；
    # 整组都没有链路时只报一条，且优先用 bank 锚点（摘要/金额最完整）。
    groups: dict[str, list] = {}
    for source in sources:
        groups.setdefault(source.external_key or source.id, []).append(source)
    evaluated: list = []
    for group in groups.values():
        linked_sources = [source for source in group if by_source.get(source.id)]
        if linked_sources:
            evaluated.extend(linked_sources)
            continue
        evaluated.append(
            next((source for source in group if source.source_type == "bank"), group[0])
        )

    issues = []
    for source in evaluated:
        links = by_source.get(source.id, [])
        base = {"statementId": source.external_key, "date": source.occurred_on.isoformat(), "description": source.description}
        if source.status != "reconciled" or not links:
            issues.append({**base, "type": "unreconciled", "reason": "流水尚未关联有效核销凭证"})
            continue
        payloads = []
        for link in links:
            entry = await session.get(JournalEntry, link.journal_entry_id)
            if entry is None or entry.company_id != company_id:
                issues.append({**base, "type": "broken_link", "reason": "核销凭证不存在", "entryId": link.journal_entry_id})
                continue
            if len(by_entry[entry.id]) > 1:
                issues.append({**base, "type": "duplicate_match", "reason": "同一凭证重复核销多笔流水", "entryId": entry.id})
            if entry.status not in {"posted", "reversed"}:
                issues.append({**base, "type": "unposted_match", "reason": "核销凭证尚未过账", "entryId": entry.id})
                continue
            payloads.append(await serialize_journal(session, entry, api_money=False))
            duplicate = await possible_duplicate_platform_income(session, entry)
            if duplicate:
                issues.append({
                    **base, "type": "possible_duplicate_income",
                    "reason": f"银行到账可能重复记为{duplicate['label']}收入，请核对原收入与结算凭证",
                    "entryId": entry.id,
                    "platform": duplicate["platform"],
                    "candidateEntryIds": duplicate["candidateEntryIds"],
                })
        raw_payload = source.raw_payload or {}
        # ponytail: 兼容 SQLite→PG 迁移生成的 bank_statement 记录（带符号金额存于 amount 字段或 bank_statements 表）
        signed = raw_payload.get("signedAmount")
        if signed is None:
            signed = raw_payload.get("amount")
        if signed is None and source.external_key in stmt_amount_by_id:
            signed = stmt_amount_by_id[source.external_key]
        if signed is None:
            issues.append({**base, "type": "missing_direction", "reason": "缺少流水收支方向，不能验证银行科目影响"})
        elif payloads:
            effect_issue = diagnose_matched_statement_effect({
                "id": source.external_key, "transaction_date": source.occurred_on.isoformat(),
                "description": source.description, "amount": signed,
            }, payloads)
            if effect_issue:
                issues.append(effect_issue)

    source_keys = {source.external_key for source in sources}
    for statement in statements:
        if statement["id"] not in source_keys:
            issues.append({"statementId": statement["id"], "type": "missing_source", "reason": "银行流水缺少有效权威来源记录"})
    raw_bank_lines = (await session.execute(select(JournalLine, JournalEntry).join(
        JournalEntry, JournalEntry.id == JournalLine.journal_entry_id,
    ).where(
        JournalEntry.company_id == company_id, JournalLine.company_id == company_id,
        JournalEntry.period_start <= month_start, JournalEntry.status.in_(("posted", "reversed")),
        JournalLine.account_code == "1002",
    ))).all()
    # ponytail: 仅归档不记账条目不参与银行对公存款余额核对；挂账/垫付类单据的凭证本身不含 1002 行，
    # 无需在此过滤（过滤会掩盖"凭证仍贷记银行存款"的真实差错）。
    # 冲销对（红字凭证 + 被冲销原凭证）的 1002 行相互抵消，不作为"未关联流水"问题上报
    reversal_ids = {
        str(entry.reversal_of_id) for _, entry in raw_bank_lines
        if entry.entry_type == "reversal" and entry.reversal_of_id
    }
    bank_lines = [
        (line, entry) for line, entry in raw_bank_lines
        if not ((entry.metadata_json or {}).get("is_archive_only") or (entry.metadata_json or {}).get("isArchiveOnly"))
        and entry.entry_type != "reversal" and str(entry.id) not in reversal_ids
    ]
    balance = sum((money(line.amount) * (1 if line.direction == "debit" else -1) for line, _ in bank_lines), ZERO)
    for line, entry in bank_lines:
        if entry.period_start == month_start and entry.entry_type != "opening" and entry.id not in by_entry:
            issues.append({"entryId": entry.id, "type": "book_only", "reason": "银行存款分录未关联银行流水"})
    try:
        async with session.begin_nested():
            bank_accounts = await list_bank_accounts(company_id, include_inactive=True, session=session)
    except Exception:
        bank_accounts = []
    default_acct = next((a for a in bank_accounts if a.get("isActive") and a.get("isDefault")), None) or (
        next((a for a in bank_accounts if a.get("isActive")), None)
    )
    default_acct_id = str(default_acct["id"]) if default_acct else ""

    prior_latest_by_account: dict[str, dict] = {}
    if has_account_col and len([a for a in bank_accounts if a.get("isActive")]) >= 2:
        prior_rows = [dict(row) for row in (await session.execute(text(
            "SELECT id, transaction_date, amount, balance, source_row_index, bank_account_id "
            "FROM bank_statements WHERE company_id = :company AND transaction_date < :start "
            "ORDER BY transaction_date, source_row_index IS NULL, source_row_index, id"
        ), {"company": company_id, "start": month_start.isoformat()})).mappings()]
        prior_groups: dict[str, list[dict]] = {}
        for pr in prior_rows:
            aid = str(pr.get("bank_account_id") or "").strip() or default_acct_id or "__default__"
            prior_groups.setdefault(aid, []).append(pr)
        for aid, items in prior_groups.items():
            ordered_prior = _order_statements_chronologically(items)
            if ordered_prior:
                prior_latest_by_account[aid] = ordered_prior[-1]

    reconciliation = build_multi_account_balance_reconciliation(
        statements,
        balance,
        accounts=bank_accounts,
        prior_latest_by_account=prior_latest_by_account,
    )
    if reconciliation["has_data"]:
        draft_bank_lines = (await session.execute(select(JournalLine, JournalEntry).join(
            JournalEntry, JournalEntry.id == JournalLine.journal_entry_id,
        ).where(
            JournalEntry.company_id == company_id,
            JournalLine.company_id == company_id,
            JournalEntry.period_start == month_start,
            JournalEntry.status == "draft",
            JournalLine.account_code == "1002",
        ))).all()
        draft_delta = sum(
            (
                money(line.amount) * (1 if line.direction == "debit" else -1)
                for line, entry in draft_bank_lines
                if not ((entry.metadata_json or {}).get("is_archive_only") or (entry.metadata_json or {}).get("isArchiveOnly"))
            ),
            ZERO,
        )
        projected_balance = balance + draft_delta
        projected_diff = money(reconciliation["bank_closing_balance"]) - projected_balance
        reconciliation["projected_book_bank_balance"] = float(projected_balance)
        reconciliation["projected_book_difference"] = float(projected_diff)
        if not reconciliation["flow_balanced"]:
            broken = [
                a for a in (reconciliation.get("accounts") or [])
                if not a.get("flow_balanced", True)
            ]
            if reconciliation.get("is_multi_account") and broken:
                names = "、".join(str(a.get("account_name") or "未命名账户") for a in broken)
                issues.append({
                    "type": "statement_balance_mismatch",
                    "reason": f"银行账户「{names}」的流水金额与期末余额不连续",
                    "accountIds": [a.get("account_id") for a in broken],
                })
            else:
                issues.append({"type": "statement_balance_mismatch", "reason": "流水金额与银行期末余额不连续"})
        if abs(reconciliation["book_difference"]) > RECONCILIATION_AMOUNT_TOLERANCE:
            issues.append({"type": "bank_balance_mismatch", "reason": "账面银行存款与银行期末余额不一致", "difference": money_text(reconciliation["book_difference"])})
    return {"issues": issues, "issueCount": len(issues), "balanceReconciliation": reconciliation}
