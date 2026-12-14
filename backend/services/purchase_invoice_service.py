# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""进项发票工作台：已发生但未取得发票的支出，按供应商归集与关联。

口径与「补充票据」待办完全一致：直接复用 invoice_tracking 的共享谓词，
避免待办说缺票、工作台说已齐的两套真相。

只做「跟踪 + 关联」：
- 标记无票/有收据写 invoiceTrackingStatus，不改借贷、不覆盖银行对账状态；
- 关联已导入进项发票调用 todo_service.link_invoice_to_expense，由该服务按
  A1/A3 规则处理重复挂账、冲销重记与发票台账重指向，工作台不重复实现会计逻辑。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Iterable, Optional
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.errors import AccountingError
from core.money import ZERO, money, money_text
from db.models import Invoice, JournalEntry, Partner
from db.session import session_scope
from services.accounting_core_service import serialize_journals, update_draft
from services.bank_service import get_matched_entry_ids
from services.invoice_tracking import (
    derive_linkable_purchase_invoices,
    derive_missing_document_candidates,
    effective_document_status,
    effective_invoice_status,
    normalize_supplier_name,
)

ENTRY_STATUSES = ("draft", "pending_review", "posted")
UNASSIGNED_SUPPLIER = "__unassigned__"
_CANDIDATE_MONTH_WINDOW = 3
_MATCH_DAYS = 95
STATUS_FILTERS = ("pending", "resolved", "all")
_NO_INVOICE_STATUSES = {"no_invoice", "has_receipt", "no_document"}


@dataclass
class SupplierRef:
    key: str
    name: str
    partner_id: str = ""


def _unique_ids(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values or []:
        entry_id = str(value or "").strip()
        if entry_id and entry_id not in seen:
            seen.add(entry_id)
            result.append(entry_id)
    return result


def _parse_month(value: str) -> Optional[date]:
    text = str(value or "").strip()
    if not text:
        return None
    if not re.fullmatch(r"\d{4}-\d{2}", text):
        raise AccountingError("INVALID_MONTH", "月份格式必须为 YYYY-MM", 422, {"month": text})
    return date.fromisoformat(f"{text}-01")


def _month_end_exclusive(value: str) -> Optional[date]:
    start = _parse_month(value)
    if start is None:
        return None
    if start.month == 12:
        return date(start.year + 1, 1, 1)
    return date(start.year, start.month + 1, 1)


def _add_months(day: date, delta: int) -> date:
    month_index = day.year * 12 + (day.month - 1) + delta
    return date(month_index // 12, month_index % 12 + 1, 1)


def _entry_date(entry: dict[str, Any]) -> Optional[date]:
    try:
        return date.fromisoformat(
            str(entry.get("occurDate") or entry.get("invoiceDate") or entry.get("date") or "")[:10]
        )
    except ValueError:
        return None


def _in_range(entry: dict[str, Any], start: Optional[date], end: Optional[date]) -> bool:
    occurred = _entry_date(entry)
    if occurred is None:
        return start is None and end is None
    if start is not None and occurred < start:
        return False
    if end is not None and occurred >= end:
        return False
    return True


def _text_key(value: Any) -> str:
    return re.sub(r"\s+", "", normalize_supplier_name(value)).lower()


def _supplier_of(entry: dict[str, Any], partner_names: dict[str, str]) -> SupplierRef:
    partner_id = str(entry.get("partnerId") or entry.get("partner_id") or "").strip()
    fallback_name = str(
        entry.get("partnerName")
        or entry.get("counterparty")
        or entry.get("merchant")
        or entry.get("sellerName")
        or entry.get("seller_name")
        or ""
    ).strip()
    if partner_id:
        return SupplierRef(
            key=f"partner:{partner_id}",
            name=partner_names.get(partner_id) or fallback_name,
            partner_id=partner_id,
        )
    for candidate_key in ("counterparty", "merchant", "sellerName", "seller_name"):
        text = str(entry.get(candidate_key) or "").strip()
        if text:
            return SupplierRef(key=f"name:{_text_key(text)}", name=text)
    return SupplierRef(key=UNASSIGNED_SUPPLIER, name="未指定供应商")


async def _load_partner_names(session: AsyncSession, company_id: str, partner_ids: set[str]) -> dict[str, str]:
    if not partner_ids:
        return {}
    rows = (
        await session.execute(
            select(Partner.id, Partner.name).where(
                Partner.company_id == company_id,
                Partner.id.in_(partner_ids),
            )
        )
    ).all()
    return {str(row[0]): str(row[1]) for row in rows}


async def _load_entries(session: AsyncSession, company_id: str) -> list[dict[str, Any]]:
    rows = list(
        (await session.execute(
            select(JournalEntry)
            .where(
                JournalEntry.company_id == company_id,
                JournalEntry.status.in_(ENTRY_STATUSES),
                JournalEntry.entry_type == "standard",
            )
            .order_by(JournalEntry.occurred_on.desc(), JournalEntry.created_at.desc())
        )).scalars().all()
    )
    if not rows:
        return []
    return await serialize_journals(session, rows, lite=True)


async def _load_linked_invoice_entry_ids(session: AsyncSession, company_id: str) -> set[str]:
    rows = (
        await session.execute(
            select(Invoice.entry_id).where(
                Invoice.company_id == company_id,
                Invoice.entry_id.is_not(None),
                Invoice.invoice_status == "normal",
            )
        )
    ).scalars().all()
    return {str(entry_id) for entry_id in rows if entry_id}


async def _load_invoice_rows(
    session: AsyncSession,
    company_id: str,
    entry_ids: set[str],
) -> dict[str, Invoice]:
    if not entry_ids:
        return {}
    rows = (
        await session.execute(
            select(Invoice).where(
                Invoice.company_id == company_id,
                Invoice.entry_id.in_(entry_ids),
                Invoice.direction == "expense",
                Invoice.invoice_status == "normal",
            )
        )
    ).scalars().all()
    return {str(invoice.entry_id): invoice for invoice in rows if invoice.entry_id}


def _candidate_payload(
    invoice: Invoice,
    entry: dict[str, Any],
) -> dict[str, Any]:
    amount = money(invoice.amount_incl_tax or 0)
    payload = {
        "invoiceEntryId": entry.get("id"),
        "invoiceNumber": invoice.invoice_number,
        "invoiceType": invoice.invoice_type,
        "invoiceDate": invoice.invoice_date.isoformat() if invoice.invoice_date else "",
        "sellerName": invoice.seller_name or "",
        "buyerName": invoice.buyer_name or "",
        "amountInclTax": money_text(amount),
        "entryStatus": entry.get("voucherStatus") or "",
        "voucherNo": entry.get("voucherRef") or "",
        "source": entry.get("source") or "",
        "matchScore": 0,
        "matchReason": "",
        "recommended": False,
    }
    return payload


def _score_match(
    expense: dict[str, Any],
    invoice: dict[str, Any],
    expense_supplier: SupplierRef,
    invoice_supplier: SupplierRef,
) -> tuple[int, str]:
    score = 0
    reasons: list[str] = []
    if expense_supplier.partner_id and expense_supplier.partner_id == invoice_supplier.partner_id:
        score += 60
        reasons.append("同一供应商")
    elif expense_supplier.key != UNASSIGNED_SUPPLIER and expense_supplier.key == invoice_supplier.key:
        score += 50
        reasons.append("供应商名称一致")
    expense_amount = money(expense.get("amount") or 0)
    invoice_amount = money(invoice.get("amountInclTax") or 0)
    if expense_amount == invoice_amount:
        score += 40
        reasons.append("金额完全一致")
    expense_date = _entry_date(expense)
    invoice_date = _entry_date(invoice)
    if expense_date and invoice_date:
        day_diff = abs((invoice_date - expense_date).days)
        if day_diff <= _MATCH_DAYS:
            score += max(0, 30 - day_diff // 4)
            if day_diff <= 31:
                reasons.append("开票日期接近")
    return score, "；".join(reasons)


async def _load_summary_inputs(
    session: AsyncSession, company_id: str
) -> tuple[list[dict[str, Any]], set[str], dict[str, str]]:
    entries = await _load_entries(session, company_id)
    linked_ids = await _load_linked_invoice_entry_ids(session, company_id)
    partner_ids = {
        str(entry.get("partnerId") or entry.get("partner_id") or "")
        for entry in entries
        if entry.get("partnerId") or entry.get("partner_id")
    } - {""}
    partner_names = await _load_partner_names(session, company_id, partner_ids)
    return entries, linked_ids, partner_names


def _normalize_status_filter(status: str = "pending") -> str:
    key = str(status or "pending").strip() or "pending"
    if key not in STATUS_FILTERS:
        raise AccountingError(
            "INVALID_STATUS_FILTER",
            f"暂不支持的状态筛选：{key}",
            422,
            {"status": key, "supported": list(STATUS_FILTERS)},
        )
    return key


def _document_state(entry: dict[str, Any]) -> str:
    doc_status = effective_document_status(entry)
    if doc_status in ("no_invoice", "has_receipt"):
        return doc_status
    return "pending"


def _resolved_no_invoice_candidates(
    entries: list[dict[str, Any]],
    linked_ids: set[str],
) -> list[dict[str, Any]]:
    """复原已标记无票/有收据（且无真实发票关联）的支出，口径与待收票完全一致，供查看与撤销。"""
    probe_entries: list[dict[str, Any]] = []
    original_by_id: dict[str, dict[str, Any]] = {}
    for entry in entries:
        entry_id = str(entry.get("id") or "")
        if not entry_id:
            continue
        doc_status = effective_document_status(entry)
        if (
            doc_status in ("no_invoice", "has_receipt")
            and not entry.get("invoiceNumber")
            and not entry.get("linkedInvoiceEntryId")
            and entry_id not in linked_ids
        ):
            original_by_id[entry_id] = entry
            probe_entries.append({
                **entry,
                "invoiceTrackingStatus": "no_document",
                "billingStatus": "reconciled" if str(entry.get("billingStatus") or "") == "reconciled" else "no_document",
            })
        else:
            probe_entries.append(entry)
    if not original_by_id:
        return []
    matched_ids = {
        str(item.get("id"))
        for item in derive_missing_document_candidates(probe_entries, linked_ids)
        if str(item.get("id")) in original_by_id
    }
    return [entry for entry in entries if str(entry.get("id")) in matched_ids]


def _pending_expenses(
    entries: list[dict[str, Any]],
    linked_ids: set[str],
    *,
    month_from: str = "",
    month_to: str = "",
    supplier_key: str = "",
    status: str = "pending",
    partner_names: dict[str, str],
) -> list[tuple[dict[str, Any], SupplierRef]]:
    status_filter = _normalize_status_filter(status)
    start = _parse_month(month_from)
    end = _month_end_exclusive(month_to)
    if status_filter == "pending":
        selected = derive_missing_document_candidates(entries, linked_ids)
    elif status_filter == "resolved":
        selected = _resolved_no_invoice_candidates(entries, linked_ids)
    else:
        pending_ids = {str(e.get("id")) for e in derive_missing_document_candidates(entries, linked_ids)}
        resolved_ids = {str(e.get("id")) for e in _resolved_no_invoice_candidates(entries, linked_ids)}
        allowed_ids = pending_ids | resolved_ids
        selected = [entry for entry in entries if str(entry.get("id")) in allowed_ids]
    result: list[tuple[dict[str, Any], SupplierRef]] = []
    for entry in selected:
        if not _in_range(entry, start, end):
            continue
        supplier = _supplier_of(entry, partner_names)
        if supplier_key and supplier.key != supplier_key:
            continue
        result.append((entry, supplier))
    return result


def _bucket(supplier: SupplierRef) -> dict[str, Any]:
    return {
        "supplierKey": supplier.key,
        "supplierId": supplier.partner_id,
        "supplierName": supplier.name if supplier.key != UNASSIGNED_SUPPLIER else "未指定供应商",
        "unassigned": supplier.key == UNASSIGNED_SUPPLIER,
        "expenseCount": 0,
        "draftCount": 0,
        "postedCount": 0,
        "amount": ZERO,
        "earliestDate": "",
    }


def _accumulate(bucket: dict[str, Any], entry: dict[str, Any]) -> None:
    entry_date = _entry_date(entry)
    bucket["expenseCount"] += 1
    bucket["amount"] += money(entry.get("amount") or 0)
    if str(entry.get("voucherStatus") or "") == "posted":
        bucket["postedCount"] += 1
    else:
        bucket["draftCount"] += 1
    if entry_date is not None:
        text = entry_date.isoformat()
        if not bucket["earliestDate"] or text < bucket["earliestDate"]:
            bucket["earliestDate"] = text


def _finalize_bucket(bucket: dict[str, Any], today: date) -> dict[str, Any]:
    earliest = bucket["earliestDate"]
    oldest_days = 0
    if earliest:
        oldest_days = max(0, (today - date.fromisoformat(earliest)).days)
    return {
        **bucket,
        "amount": money_text(bucket["amount"]),
        "oldestDays": oldest_days,
    }


async def get_summary(
    company_id: str,
    *,
    month_from: str = "",
    month_to: str = "",
    supplier_key: str = "",
    status: str = "pending",
) -> dict[str, Any]:
    status_filter = _normalize_status_filter(status)
    async with session_scope() as session:
        entries, linked_ids, partner_names = await _load_summary_inputs(session, company_id)
    pending = _pending_expenses(
        entries,
        linked_ids,
        month_from=month_from,
        month_to=month_to,
        supplier_key=supplier_key,
        status=status_filter,
        partner_names=partner_names,
    )
    today = date.today()
    buckets: dict[str, dict[str, Any]] = {}
    for entry, supplier in pending:
        bucket = buckets.setdefault(supplier.key, _bucket(supplier))
        _accumulate(bucket, entry)
    rows = [_finalize_bucket(bucket, today) for bucket in buckets.values()]
    rows.sort(
        key=lambda row: (
            0 if row["unassigned"] else 1,
            -money(row["amount"]),
            row["supplierName"],
        )
    )
    total_amount = sum((money(row["amount"]) for row in rows), ZERO)
    total_count = sum(int(row["expenseCount"]) for row in rows)
    draft_count = sum(int(row["draftCount"]) for row in rows)
    posted_count = sum(int(row["postedCount"]) for row in rows)
    oldest_days = max((int(row["oldestDays"]) for row in rows), default=0)
    return {
        "monthFrom": month_from,
        "monthTo": month_to,
        "status": status_filter,
        "totals": {
            "amount": money_text(total_amount),
            "expenseCount": total_count,
            "supplierCount": sum(1 for row in rows if not row["unassigned"]),
            "unassignedCount": sum(1 for row in rows if row["unassigned"]),
            "draftCount": draft_count,
            "postedCount": posted_count,
            "oldestDays": oldest_days,
        },
        "suppliers": rows,
    }


def _candidate_window(expense: dict[str, Any], invoice: dict[str, Any]) -> bool:
    expense_date = _entry_date(expense)
    invoice_date = _entry_date(invoice)
    if expense_date is None or invoice_date is None:
        return True
    return abs((invoice_date - expense_date).days) <= _MATCH_DAYS


async def _load_candidate_pool(
    session: AsyncSession,
    company_id: str,
    entries: list[dict[str, Any]],
    partner_names: dict[str, str],
) -> list[tuple[dict[str, Any], dict[str, Any], SupplierRef]]:
    matched_ids = await get_matched_entry_ids(company_id)
    invoice_entries = derive_linkable_purchase_invoices(entries, matched_ids)
    invoice_rows = await _load_invoice_rows(
        session, company_id, {str(entry.get("id")) for entry in invoice_entries}
    )
    pool: list[tuple[dict[str, Any], dict[str, Any], SupplierRef]] = []
    for entry in invoice_entries:
        invoice = invoice_rows.get(str(entry.get("id")))
        if invoice is None:
            continue
        payload = _candidate_payload(invoice, entry)
        supplier = _supplier_of(
            {
                "partnerId": entry.get("partnerId") or "",
                "partnerName": entry.get("partnerName") or "",
                "counterparty": entry.get("counterparty") or "",
                "merchant": entry.get("merchant") or invoice.seller_name or "",
                "sellerName": invoice.seller_name or "",
            },
            partner_names,
        )
        pool.append((entry, payload, supplier))
    return pool


def _rank_candidates(
    expenses: list[tuple[dict[str, Any], SupplierRef]],
    pool: list[tuple[dict[str, Any], dict[str, Any], SupplierRef]],
) -> list[dict[str, Any]]:
    scored: list[dict[str, Any]] = []
    for entry, payload, invoice_supplier in pool:
        best: Optional[tuple[int, str, dict[str, Any], SupplierRef]] = None
        for expense, expense_supplier in expenses:
            if not _candidate_window(expense, payload):
                continue
            score, reason = _score_match(
                expense, payload, expense_supplier, invoice_supplier
            )
            if score <= 0:
                continue
            if best is None or score > best[0]:
                best = (score, reason, expense, expense_supplier)
        if best is None:
            continue
        score, reason, expense, expense_supplier = best
        row = {
            **payload,
            "expenseEntryId": expense.get("id"),
            "difference": money_text(
                money(payload["amountInclTax"]) - money(expense.get("amount") or 0)
            ),
            "matchScore": score,
            "matchReason": reason,
            "recommended": (
                money(payload["amountInclTax"]) == money(expense.get("amount") or 0)
                and expense_supplier.key == invoice_supplier.key
                and invoice_supplier.key != UNASSIGNED_SUPPLIER
            ),
        }
        scored.append(row)
    scored.sort(
        key=lambda row: (
            0 if row["recommended"] else 1,
            -int(row["matchScore"]),
            row["invoiceDate"],
        )
    )
    return scored


async def get_detail(
    company_id: str,
    *,
    supplier_key: str,
    month_from: str = "",
    month_to: str = "",
    status: str = "pending",
) -> dict[str, Any]:
    key = str(supplier_key or "").strip()
    if not key:
        raise AccountingError("SUPPLIER_REQUIRED", "请选择供应商", 422)
    status_filter = _normalize_status_filter(status)
    async with session_scope() as session:
        entries, linked_ids, partner_names = await _load_summary_inputs(session, company_id)
        selected = _pending_expenses(
            entries,
            linked_ids,
            month_from=month_from,
            month_to=month_to,
            supplier_key=key,
            status=status_filter,
            partner_names=partner_names,
        )
        pending_only = [(entry, sup) for entry, sup in selected if _document_state(entry) == "pending"]
        pool = await _load_candidate_pool(session, company_id, entries, partner_names)
    candidates = _rank_candidates(pending_only, pool)
    supplier = selected[0][1] if selected else SupplierRef(key=key, name="")
    bucket = _bucket(supplier)
    for entry, _ in selected:
        _accumulate(bucket, entry)
    finalized_bucket = _finalize_bucket(bucket, date.today())
    return {
        "supplierKey": key,
        "supplierName": supplier.name,
        "status": status_filter,
        "totals": finalized_bucket,
        "expenses": [
            {
                "entryId": entry.get("id"),
                "occurDate": entry.get("occurDate") or entry.get("date") or "",
                "title": entry.get("title") or entry.get("merchant") or "",
                "amount": money_text(money(entry.get("amount") or 0)),
                "category": entry.get("category") or "",
                "source": entry.get("source") or "",
                "payer": entry.get("payer") or "",
                "counterparty": entry.get("counterparty") or "",
                "merchant": entry.get("merchant") or "",
                "entryStatus": entry.get("voucherStatus") or "",
                "voucherNo": entry.get("voucherRef") or "",
                "invoiceTrackingStatus": effective_document_status(entry),
                "documentState": _document_state(entry),
            }
            for entry, _ in selected
        ],
        "candidates": candidates,
    }


async def get_candidates(
    company_id: str,
    *,
    expense_entry_id: str,
) -> dict[str, Any]:
    expense_id = str(expense_entry_id or "").strip()
    if not expense_id:
        raise AccountingError("EXPENSE_REQUIRED", "请选择支出记录", 422)
    async with session_scope() as session:
        entries, linked_ids, partner_names = await _load_summary_inputs(session, company_id)
        expense = next((entry for entry in entries if str(entry.get("id")) == expense_id), None)
        if expense is None:
            raise AccountingError("EXPENSE_NOT_FOUND", "未找到该支出凭证", 404)
        pending_ids = {
            str(entry.get("id"))
            for entry in derive_missing_document_candidates(entries, linked_ids)
        }
        if expense_id not in pending_ids:
            return {
                "expenseEntryId": expense_id,
                "expense": None,
                "candidates": [],
                "message": "该支出已取得票据或已标记无票，无需补票",
            }
        supplier = _supplier_of(expense, partner_names)
        pool = await _load_candidate_pool(session, company_id, entries, partner_names)
    candidates = _rank_candidates([(expense, supplier)], pool)
    return {
        "expenseEntryId": expense_id,
        "expense": {
            "entryId": expense.get("id"),
            "occurDate": expense.get("occurDate") or expense.get("date") or "",
            "title": expense.get("title") or expense.get("merchant") or "",
            "amount": money_text(money(expense.get("amount") or 0)),
            "supplierKey": supplier.key,
            "supplierName": supplier.name,
        },
        "candidates": candidates,
    }


async def link_invoice(
    company_id: str,
    user_id: str,
    *,
    expense_entry_id: str,
    invoice_entry_id: str,
) -> dict[str, Any]:
    expense_id = str(expense_entry_id or "").strip()
    invoice_id = str(invoice_entry_id or "").strip()
    if not expense_id or not invoice_id:
        raise AccountingError("LINK_TARGET_REQUIRED", "请选择支出记录和进项发票", 422)

    async with session_scope() as session:
        entries, linked_ids, partner_names = await _load_summary_inputs(session, company_id)
        expense = next((entry for entry in entries if str(entry.get("id")) == expense_id), None)
        if expense is None:
            raise AccountingError("EXPENSE_NOT_FOUND", "未找到该支出凭证", 404)
        pending_ids = {
            str(entry.get("id"))
            for entry in derive_missing_document_candidates(entries, linked_ids)
        }
        if expense_id not in pending_ids:
            if effective_invoice_status(expense) in ("has_invoice", "issued") or expense.get("invoiceNumber"):
                return {
                    "status": "skipped",
                    "reason": "该支出已关联发票",
                    "expenseEntryId": expense_id,
                    "invoiceEntryId": invoice_id,
                }
            raise AccountingError(
                "EXPENSE_NOT_PENDING",
                "该支出已不在待收票范围（可能已标记无票/有收据），请刷新后重试",
                409,
                {"entryId": expense_id},
            )

        matched_ids = await get_matched_entry_ids(company_id)
        pool_entries = derive_linkable_purchase_invoices(entries, matched_ids)
        invoice_entry = next(
            (entry for entry in pool_entries if str(entry.get("id")) == invoice_id), None
        )
        invoice_rows = await _load_invoice_rows(session, company_id, {invoice_id})
        invoice = invoice_rows.get(invoice_id)
        if invoice_entry is None or invoice is None:
            raise AccountingError(
                "INVOICE_NOT_LINKABLE",
                "该发票不在可关联的进项发票池（可能已付款、已冲销或已归档）",
                409,
                {"invoiceEntryId": invoice_id},
            )
        expense_amount = money(expense.get("amount") or 0)
        invoice_amount = money(invoice.amount_incl_tax or 0)
        if expense_amount != invoice_amount:
            raise AccountingError(
                "INVOICE_AMOUNT_MISMATCH",
                (
                    f"支出金额 {money_text(expense_amount)} 与发票价税合计 "
                    f"{money_text(invoice_amount)} 不一致；工作台只做一对一精确关联，"
                    "多笔合并请到发票台账处理"
                ),
                422,
                {
                    "expenseEntryId": expense_id,
                    "invoiceEntryId": invoice_id,
                    "expenseAmount": money_text(expense_amount),
                    "invoiceAmount": money_text(invoice_amount),
                    "difference": money_text(invoice_amount - expense_amount),
                },
            )

    from services.todo_service import link_invoice_to_expense

    result = await link_invoice_to_expense(
        invoice_id,
        expense_id,
        user_id=user_id,
        company_id=company_id,
        reject_closed_invoice_period=True,
    )
    return {
        "status": "linked",
        "expenseEntryId": expense_id,
        "invoiceEntryId": invoice_id,
        "amount": money_text(invoice_amount),
        **result,
    }


async def mark_no_invoice(
    company_id: str,
    user_id: str,
    entry_ids: Iterable[str],
    *,
    status: str = "no_invoice",
) -> dict[str, Any]:
    target_status = str(status or "no_invoice").strip()
    if target_status not in _NO_INVOICE_STATUSES:
        raise AccountingError(
            "INVALID_DOCUMENT_STATUS",
            "只能标记为无票、已有收据或恢复待收票",
            422,
            {"status": target_status},
        )
    ids = _unique_ids(entry_ids)
    if not ids:
        raise AccountingError("EXPENSE_SELECTION_REQUIRED", "请选择支出记录", 422)

    request_id = f"purchase-no-invoice-{uuid4().hex}"
    updated_ids: list[str] = []
    skipped = 0
    async with session_scope() as session:
        entries, linked_ids, partner_names = await _load_summary_inputs(session, company_id)
        by_id = {str(entry.get("id")): entry for entry in entries}
        missing = [entry_id for entry_id in ids if entry_id not in by_id]
        if missing:
            raise AccountingError(
                "EXPENSE_NOT_FOUND", "部分支出凭证不存在或不可编辑", 404, {"entryIds": missing}
            )
        for entry_id in ids:
            entry = by_id[entry_id]
            if str(entry.get("direction") or "") != "expense":
                raise AccountingError(
                    "NOT_EXPENSE_ENTRY", "只能对支出凭证标记无票/有收据", 422,
                    {"entryId": entry_id},
                )
            if entry.get("linkedInvoiceEntryId") or entry.get("invoiceNumber") or effective_invoice_status(entry) in ("has_invoice", "issued"):
                raise AccountingError(
                    "EXPENSE_INVOICE_LINKED",
                    "该支出已关联发票或已填写发票号，请先在发票台账取消关联",
                    409,
                    {"entryId": entry_id},
                )
            current_status = effective_document_status(entry)
            if target_status == "no_document" and current_status in ("", "no_document"):
                skipped += 1
                continue
            if current_status == target_status:
                skipped += 1
                continue
            await update_draft(
                session,
                entry_id,
                {"invoiceTrackingStatus": target_status},
                company_id=company_id,
                user_id=user_id,
                request_id=request_id,
            )
            updated_ids.append(entry_id)
    return {
        "updated": len(updated_ids),
        "skipped": skipped,
        "entryIds": updated_ids,
        "status": target_status,
    }
