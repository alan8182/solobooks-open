# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""受控手工调账 / 科目重分类凭证服务。

支持 1 借 1 贷及多行平衡分录（科目对科目重分类、期初/导入错挂科目当期调账、
资产与往来内部对转）。所有写操作统一走 ``accounting_core_service.create_entry``，
确保借贷平衡、末级启用科目、辅助核算主数据、期间可写与审计留痕全部收敛于单一权威路径。
"""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.errors import AccountingError
from core.money import ZERO, money_text
from db.models import ChartAccount, JournalEntry
from services.accounting_core_service import (
    _display_account_name,
    _load_accounts,
    _normalize_manual_voucher_lines,
    _parse_date,
    create_entry,
    ensure_tenant,
)
from services.auxiliary_service import normalize_line_auxiliary

# 与科目重分类同口径：本年利润 / 利润分配禁止在日常调账中直接选用，防止绕过结账流程。
FORBIDDEN_MANUAL_VOUCHER_CODES = frozenset({"3103"})
FORBIDDEN_MANUAL_VOUCHER_PREFIXES = ("3104",)


def _is_forbidden_account(code: str) -> bool:
    return code in FORBIDDEN_MANUAL_VOUCHER_CODES or code.startswith(FORBIDDEN_MANUAL_VOUCHER_PREFIXES)


def _freeze_aux(aux: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    return tuple(sorted((str(k), str(v)) for k, v in aux.items() if v not in (None, "")))


async def validate_manual_voucher_lines(
    session: AsyncSession,
    company_id: str,
    raw_lines: Any,
) -> tuple[list[dict[str, Any]], Decimal]:
    """校验并规范化手工调账分录行。

    返回 ``(resolved_lines, debit_total)``，其中每行包含规范化后的
    ``direction / accountCode / accountName / amount (Decimal) / auxiliary``。
    """
    normalized = _normalize_manual_voucher_lines(raw_lines)
    for line in normalized:
        # _normalize_manual_voucher_lines 为行改单保留的内部标志，不能漏进业务 payload。
        line.pop("_auxiliaryExplicit", None)
        code = str(line.get("accountCode") or "").strip()
        if _is_forbidden_account(code):
            raise AccountingError(
                "MANUAL_VOUCHER_ACCOUNT_FORBIDDEN",
                f"科目 {code}（本年利润/利润分配）不能用于日常调账凭证",
                422,
                {"accountCode": code},
            )

    accounts = await _load_accounts(
        session,
        company_id,
        [line["accountCode"] for line in normalized],
        enforce_leaf=True,
    )
    parent_codes = {a.parent_code for a in accounts.values() if a.parent_code}
    parent_names: dict[str, str] = {}
    if parent_codes:
        parent_rows = (
            await session.execute(
                select(ChartAccount).where(
                    ChartAccount.company_id == company_id,
                    ChartAccount.code.in_(parent_codes),
                )
            )
        ).scalars().all()
        parent_names = {p.code: p.name for p in parent_rows}

    resolved: list[dict[str, Any]] = []
    net_by_bucket: dict[tuple[str, tuple[tuple[str, str], ...]], Decimal] = defaultdict(lambda: ZERO)
    for line in normalized:
        code = line["accountCode"]
        account = accounts[code]
        aux = await normalize_line_auxiliary(
            session,
            company_id,
            account.code,
            line.get("auxiliary") if isinstance(line.get("auxiliary"), dict) else {},
        )
        display_name = _display_account_name(account, parent_names)
        amt = line["amount"]
        signed = amt if line["direction"] == "debit" else -amt
        net_by_bucket[(account.code, _freeze_aux(aux))] += signed
        resolved.append(
            {
                "direction": line["direction"],
                "accountCode": account.code,
                "accountName": display_name,
                "amount": amt,
                "auxiliary": aux,
            }
        )

    if all(net == ZERO for net in net_by_bucket.values()):
        raise AccountingError(
            "SELF_OFFSET_VOUCHER",
            "借贷双方为相同科目与相同辅助核算，属于无效自抵消分录",
            422,
        )

    debit_total = sum((line["amount"] for line in resolved if line["direction"] == "debit"), ZERO)
    return resolved, debit_total


async def create_manual_voucher(
    session: AsyncSession,
    *,
    title: str,
    occur_date: str | None,
    reason: str,
    lines: Any,
    company_id: str,
    user_id: str,
    request_id: str,
    confirm: bool = True,
    allow_backfill: bool = False,
    backfill_reason: str | None = None,
    source: str = "agent_manual_adjustment",
) -> JournalEntry:
    """创建受控手工调账凭证（遵循公司过账策略，支持跨期补记）。"""
    clean_title = str(title or "").strip()
    if not clean_title:
        raise AccountingError("MANUAL_VOUCHER_TITLE_REQUIRED", "请填写调账凭证摘要", 422)
    clean_reason = str(reason or "").strip()
    if not clean_reason:
        raise AccountingError("MANUAL_VOUCHER_REASON_REQUIRED", "请填写调账原因", 422)

    await ensure_tenant(session, company_id, user_id)
    resolved_lines, debit_total = await validate_manual_voucher_lines(session, company_id, lines)

    voucher_lines: dict[str, list[dict[str, Any]]] = {"debit": [], "credit": []}
    for line in resolved_lines:
        voucher_lines[line["direction"]].append(
            {
                "accountCode": line["accountCode"],
                "accountName": line["accountName"],
                "amount": money_text(line["amount"]),
                "auxiliary": line["auxiliary"],
            }
        )

    parsed_date = _parse_date(occur_date)
    payload: dict[str, Any] = {
        "id": str(uuid4()),
        "title": clean_title,
        "occurDate": parsed_date.isoformat(),
        "amount": money_text(debit_total),
        "direction": "owner_transfer",
        "category": "科目调账",
        "payer": "company_account",
        "source": source,
        "sourceType": source,
        "entryType": "standard",
        "ruleVersion": "manual-adjustment-v1",
        "voucherManuallyAdjusted": True,
        "adjustmentReason": clean_reason,
        "remark": clean_reason,
        "voucherLines": voucher_lines,
        "allowBackfill": bool(allow_backfill),
        "backfillReason": str(backfill_reason or "").strip(),
    }
    return await create_entry(
        session,
        payload,
        company_id=company_id,
        user_id=user_id,
        request_id=request_id,
        confirm=confirm,
    )
