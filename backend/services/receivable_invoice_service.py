# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""销项发票工作台：所有经营收入按客户归集与待开票跟踪。

只做「跟踪」不做「会计」：客户归属、发票号、发票凭证关联都写在凭证的
metadata / legacy 投影跟踪字段上，不创建/过账/冲销发票凭证，也不改借贷。

纳入范围：平台逐笔明细、银行导入、手工录入等所有经营性收入凭证（销售与退款）。
排除：账单汇总凭证、发票导入/发票付款凭证、内部划转/结息/注资/往来款等
非应税收入，以及冲销/期初/结账凭证。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Iterable, Optional
from uuid import uuid4

from sqlalchemy import String, and_, cast, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.errors import AccountingError
from core.money import ZERO, money, money_text
from db.models import Invoice, JournalEntry, LegacyEntryProjection, Partner
from db.session import session_scope
from services.accounting_core_service import serialize_journals, update_draft
from services.auxiliary_service import resolve_active_partners
from services.invoice_tracking import effective_invoice_status, silent_non_invoice_income_reason
from services.platform_bill_registry import list_platform_metas
from services.platform_statement.profile_store import load_company_profile_map


def _platform_sources(extra_profiles: Optional[dict[str, dict[str, Any]]] = None) -> dict[str, str]:
    return {
        str(meta["key"]): str(meta["source"])
        for meta in list_platform_metas(extra_profiles=extra_profiles)
    }


def _source_to_platform(extra_profiles: Optional[dict[str, dict[str, Any]]] = None) -> dict[str, str]:
    return {source: key for key, source in _platform_sources(extra_profiles).items()}


def _all_platform_sources(extra_profiles: Optional[dict[str, dict[str, Any]]] = None) -> set[str]:
    return set(_platform_sources(extra_profiles).values())


def _source_filters(extra_profiles: Optional[dict[str, dict[str, Any]]] = None) -> tuple[str, ...]:
    return ("all", "platform", *_platform_sources(extra_profiles).keys(), "bank", "other")


# 兼容外部直接引用；内部逻辑全部走动态函数，确保新增 Profile 立即生效。
PLATFORM_SOURCES = _platform_sources()
SOURCE_TO_PLATFORM = _source_to_platform()
ALL_PLATFORM_SOURCES = _all_platform_sources()
# 这些来源是发票/付款凭证本身，不是客户收款；纳入会把发票金额重复统计成收款。
INVOICE_ENTRY_SOURCES = {"invoice_import", "invoice_payment", "receipt_import"}
SOURCE_FILTERS = _source_filters()
UNASSIGNED_KEY = "__unassigned__"
RECEIPT_STATUSES = ("draft", "pending_review", "posted")
_STATE_INVOICED = "invoiced"
_STATE_UNINVOICED = "uninvoiced"
_STATE_NO_INVOICE = "no_invoice"
_CANDIDATE_MONTH_WINDOW = 3


@dataclass
class Receipt:
    entry_id: str
    occurred_on: date
    source: str
    title: str
    amount: Decimal
    is_refund: bool
    order_no: str
    merchant_order_no: str
    partner_id: str
    partner_name: str
    billing_status: str
    invoice_tracking_status: str
    invoice_number: str
    invoice_type: str
    linked_invoice_entry_id: str
    entry_status: str
    platform: str = ""
    counterparty: str = ""
    link_status: str = ""
    _state: str = field(default="", repr=False)

    @property
    def group_key(self) -> str:
        return self.partner_id or UNASSIGNED_KEY

    @property
    def invoice_state(self) -> str:
        return self._state


def _unique_ids(entry_ids: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in entry_ids or []:
        entry_id = str(value or "").strip()
        if entry_id and entry_id not in seen:
            seen.add(entry_id)
            result.append(entry_id)
    return result


def _month_start(value: str) -> Optional[date]:
    text = str(value or "").strip()
    if not text:
        return None
    if not re.fullmatch(r"\d{4}-\d{2}", text):
        raise AccountingError("INVALID_MONTH", "月份格式必须为 YYYY-MM", 422, {"month": text})
    return date.fromisoformat(f"{text}-01")


def _month_end_exclusive(value: str) -> Optional[date]:
    start = _month_start(value)
    if start is None:
        return None
    if start.month == 12:
        return date(start.year + 1, 1, 1)
    return date(start.year, start.month + 1, 1)


def _normalize_source(
    source: str = "",
    platform: str = "",
    *,
    extra_profiles: Optional[dict[str, dict[str, Any]]] = None,
) -> str:
    """source 优先；保留旧的 platform 参数以兼容已有调用。"""
    key = str(source or "").strip()
    if not key:
        key = str(platform or "all").strip()
    key = key or "all"
    supported = _source_filters(extra_profiles)
    if key not in supported:
        raise AccountingError(
            "INVALID_SOURCE",
            f"暂不支持的收款来源：{key}",
            422,
            {"source": key, "supported": list(supported)},
        )
    return key


def _source_matches(
    entry_source: str,
    source_filter: str,
    *,
    extra_profiles: Optional[dict[str, dict[str, Any]]] = None,
) -> bool:
    platform_sources = _platform_sources(extra_profiles)
    all_platform_sources = set(platform_sources.values())
    if source_filter == "all":
        return True
    if source_filter == "platform":
        return entry_source in all_platform_sources
    if source_filter in platform_sources:
        return entry_source == platform_sources[source_filter]
    if source_filter == "bank":
        return entry_source == "bank_import"
    if source_filter == "other":
        return entry_source not in all_platform_sources and entry_source != "bank_import"
    return False


def _source_key(
    entry_source: str,
    *,
    extra_profiles: Optional[dict[str, dict[str, Any]]] = None,
) -> str:
    if entry_source in _all_platform_sources(extra_profiles):
        return "platform"
    if entry_source == "bank_import":
        return "bank"
    return "other"


def _is_archived(payload: dict[str, Any]) -> bool:
    return bool(payload.get("is_archive_only") or payload.get("isArchiveOnly"))


def _parse_receipt(
    entry: JournalEntry,
    payload: dict[str, Any],
    *,
    extra_profiles: Optional[dict[str, dict[str, Any]]] = None,
) -> Optional[Receipt]:
    source = str(payload.get("source") or payload.get("sourceType") or "").strip()
    if source in INVOICE_ENTRY_SOURCES:
        return None
    if str(payload.get("direction") or "") != "income":
        return None
    if payload.get("is_monthly_summary") or _is_archived(payload):
        return None
    # 银行结息、平台提现结算、股东注资、往来款等不属于应税销售收入，不进开票工作台。
    if silent_non_invoice_income_reason(payload):
        return None
    platform_status = str(payload.get("platform_status") or "").upper()
    source_to_platform = _source_to_platform(extra_profiles)
    if source in source_to_platform and platform_status not in ("SUCCESS", "REFUND"):
        return None
    amount = money(payload.get("amount") or 0)
    if amount == ZERO:
        return None
    raw_billing_status = str(payload.get("billingStatus") or "").strip()
    return Receipt(
        entry_id=entry.id,
        occurred_on=entry.occurred_on,
        source=source,
        platform=source_to_platform.get(source, ""),
        title=entry.summary,
        amount=amount,
        is_refund=amount < ZERO or platform_status == "REFUND",
        order_no=str(payload.get("platform_order_no") or ""),
        merchant_order_no=str(payload.get("platform_merchant_order_no") or ""),
        partner_id=str(payload.get("partnerId") or payload.get("partner_id") or "").strip(),
        partner_name=str(payload.get("partnerName") or payload.get("partner_name") or "").strip(),
        billing_status=raw_billing_status,
        invoice_tracking_status=effective_invoice_status(payload),
        invoice_number=str(payload.get("invoiceNumber") or "").strip(),
        invoice_type=str(payload.get("invoiceType") or payload.get("invoice_type") or "").strip(),
        linked_invoice_entry_id=str(payload.get("linkedInvoiceEntryId") or "").strip(),
        entry_status=entry.status,
        # 银行流水里的对方户名是付款方提示，不自动猜客户；归属仍由人工确认。
        counterparty=str(
            payload.get("counterparty") or payload.get("merchant") or payload.get("payer_name") or ""
        ).strip(),
    )


def _apply_invoice_state(receipts: list[Receipt]) -> None:
    for receipt in receipts:
        if receipt.linked_invoice_entry_id:
            receipt._state = (
                _STATE_INVOICED if receipt.link_status == "valid" else _STATE_UNINVOICED
            )
        elif receipt.invoice_number:
            receipt._state = _STATE_INVOICED
        elif receipt.invoice_tracking_status == "no_invoice":
            receipt._state = _STATE_NO_INVOICE
        elif receipt.invoice_tracking_status in ("has_invoice", "issued"):
            receipt._state = _STATE_INVOICED
        else:
            receipt._state = _STATE_UNINVOICED


async def _load_receipts(
    session: AsyncSession,
    company_id: str,
    *,
    month_from: str = "",
    month_to: str = "",
    platform: str = "all",
    source: str = "",
    extra_profiles: Optional[dict[str, dict[str, Any]]] = None,
) -> list[Receipt]:
    source_filter = _normalize_source(source, platform, extra_profiles=extra_profiles)
    start = _month_start(month_from)
    end = _month_end_exclusive(month_to)
    stmt = select(JournalEntry).where(
        JournalEntry.company_id == company_id,
        JournalEntry.status.in_(RECEIPT_STATUSES),
        JournalEntry.entry_type == "standard",
    )
    if start is not None:
        stmt = stmt.where(JournalEntry.occurred_on >= start)
    if end is not None:
        stmt = stmt.where(JournalEntry.occurred_on < end)
    entries = list(
        (await session.execute(
            stmt.order_by(JournalEntry.occurred_on.desc(), JournalEntry.created_at.desc())
        )).scalars().all()
    )
    if not entries:
        return []
    payloads = await serialize_journals(session, entries, lite=True)
    receipts = [
        receipt
        for entry, payload in zip(entries, payloads)
        if (receipt := _parse_receipt(entry, payload, extra_profiles=extra_profiles)) is not None
        and _source_matches(receipt.source, source_filter, extra_profiles=extra_profiles)
    ]

    # 发票链接有效性：指向已冲销/已删除凭证的关联按无效处理，不做静默猜测
    linked_ids = {r.linked_invoice_entry_id for r in receipts if r.linked_invoice_entry_id}
    if linked_ids:
        rows = (
            await session.execute(
                select(JournalEntry.id, JournalEntry.status).where(
                    JournalEntry.company_id == company_id,
                    JournalEntry.id.in_(linked_ids),
                )
            )
        ).all()
        active_ids = {row[0] for row in rows if row[1] in RECEIPT_STATUSES}
        for receipt in receipts:
            if receipt.linked_invoice_entry_id:
                receipt.link_status = (
                    "valid" if receipt.linked_invoice_entry_id in active_ids else "invalid"
                )

    # 客户名称以主数据当前名称为准；档案被删时回落到凭证里冗余名称
    partner_ids = {r.partner_id for r in receipts if r.partner_id}
    if partner_ids:
        partner_rows = (
            await session.execute(
                select(Partner.id, Partner.name).where(
                    Partner.company_id == company_id,
                    Partner.id.in_(partner_ids),
                )
            )
        ).all()
        names = {row[0]: str(row[1]) for row in partner_rows}
        for receipt in receipts:
            if receipt.partner_id and receipt.partner_id in names:
                receipt.partner_name = names[receipt.partner_id]

    _apply_invoice_state(receipts)
    return receipts


def _bucket(receipt: Receipt) -> dict[str, Any]:
    return {
        "customerId": receipt.group_key,
        "customerName": receipt.partner_name if receipt.partner_id else "",
        "unassigned": not receipt.partner_id,
        "receiptCount": 0,
        "refundCount": 0,
        "invalidLinkCount": 0,
        "receiptAmount": ZERO,
        "refundAmount": ZERO,
        "invoicedAmount": ZERO,
        "uninvoicedAmount": ZERO,
        "noInvoiceAmount": ZERO,
    }


def _accumulate(bucket: dict[str, Any], receipt: Receipt) -> None:
    if receipt.is_refund:
        bucket["refundCount"] += 1
        bucket["refundAmount"] += abs(receipt.amount)
        return
    bucket["receiptCount"] += 1
    bucket["receiptAmount"] += receipt.amount
    if receipt.link_status == "invalid":
        bucket["invalidLinkCount"] += 1
    if receipt.invoice_state == _STATE_INVOICED:
        bucket["invoicedAmount"] += receipt.amount
    elif receipt.invoice_state == _STATE_NO_INVOICE:
        bucket["noInvoiceAmount"] += receipt.amount
    else:
        bucket["uninvoicedAmount"] += receipt.amount


def _finalize_bucket(bucket: dict[str, Any]) -> dict[str, Any]:
    net = bucket["receiptAmount"] - bucket["refundAmount"]
    return {
        **bucket,
        "netAmount": money_text(net),
        "receiptAmount": money_text(bucket["receiptAmount"]),
        "refundAmount": money_text(bucket["refundAmount"]),
        "invoicedAmount": money_text(bucket["invoicedAmount"]),
        "uninvoicedAmount": money_text(bucket["uninvoicedAmount"]),
        "noInvoiceAmount": money_text(bucket["noInvoiceAmount"]),
    }


def _group_receipts(receipts: list[Receipt]) -> list[dict[str, Any]]:
    buckets: dict[str, dict[str, Any]] = {}
    for receipt in receipts:
        bucket = buckets.setdefault(receipt.group_key, _bucket(receipt))
        _accumulate(bucket, receipt)
    rows = [_finalize_bucket(bucket) for bucket in buckets.values()]
    for row in rows:
        if row["unassigned"]:
            row["customerName"] = "未归属客户"
    rows.sort(
        key=lambda row: (
            0 if row["unassigned"] else 1,
            -money(row["receiptAmount"]),
            row["customerName"],
        )
    )
    return rows


def _build_totals(rows: list[dict[str, Any]]) -> dict[str, Any]:
    totals = {
        "receiptAmount": ZERO,
        "refundAmount": ZERO,
        "invoicedAmount": ZERO,
        "uninvoicedAmount": ZERO,
        "noInvoiceAmount": ZERO,
        "receiptCount": 0,
        "refundCount": 0,
        "customerCount": 0,
        "unassignedCount": 0,
        "unassignedAmount": ZERO,
        "invalidLinkCount": 0,
    }
    for row in rows:
        totals["receiptAmount"] += money(row["receiptAmount"])
        totals["refundAmount"] += money(row["refundAmount"])
        totals["invoicedAmount"] += money(row["invoicedAmount"])
        totals["uninvoicedAmount"] += money(row["uninvoicedAmount"])
        totals["noInvoiceAmount"] += money(row["noInvoiceAmount"])
        totals["receiptCount"] += int(row["receiptCount"])
        totals["refundCount"] += int(row["refundCount"])
        totals["invalidLinkCount"] += int(row["invalidLinkCount"])
        if row["unassigned"]:
            totals["unassignedCount"] += int(row["receiptCount"])
            totals["unassignedAmount"] += money(row["receiptAmount"])
        else:
            totals["customerCount"] += 1
    net = totals["receiptAmount"] - totals["refundAmount"]
    return {
        "receiptAmount": money_text(totals["receiptAmount"]),
        "refundAmount": money_text(totals["refundAmount"]),
        "netAmount": money_text(net),
        "invoicedAmount": money_text(totals["invoicedAmount"]),
        "uninvoicedAmount": money_text(totals["uninvoicedAmount"]),
        "noInvoiceAmount": money_text(totals["noInvoiceAmount"]),
        "unassignedAmount": money_text(totals["unassignedAmount"]),
        "receiptCount": totals["receiptCount"],
        "refundCount": totals["refundCount"],
        "customerCount": totals["customerCount"],
        "unassignedCount": totals["unassignedCount"],
        "invalidLinkCount": totals["invalidLinkCount"],
    }


async def get_summary(
    company_id: str,
    *,
    month_from: str = "",
    month_to: str = "",
    platform: str = "all",
    source: str = "",
) -> dict[str, Any]:
    extra_profiles = await load_company_profile_map(company_id)
    source_filter = _normalize_source(source, platform, extra_profiles=extra_profiles)
    async with session_scope() as session:
        receipts = await _load_receipts(
            session,
            company_id,
            month_from=month_from,
            month_to=month_to,
            source=source_filter,
            extra_profiles=extra_profiles,
        )
    rows = _group_receipts(receipts)
    return {
        "monthFrom": month_from,
        "monthTo": month_to,
        "source": source_filter,
        # 兼容旧前端/调用方：platform 字段保留，值同 source。
        "platform": source_filter,
        "totals": _build_totals(rows),
        "customers": rows,
    }


def _add_months(day: date, delta: int) -> date:
    month_index = day.year * 12 + (day.month - 1) + delta
    return date(month_index // 12, month_index % 12 + 1, 1)


async def _load_candidates(
    session: AsyncSession,
    company_id: str,
    *,
    customer_id: str,
    customer_name: str,
    month_from: str = "",
    month_to: str = "",
) -> list[dict[str, Any]]:
    if not customer_id or customer_id == UNASSIGNED_KEY:
        return []
    start = _month_start(month_from)
    end = _month_end_exclusive(month_to)
    # 先收款后开票、跨月开票很常见：候选窗口放宽到所选期间前后各 3 个月，
    # 仍由精确金额校验兜底，避免把远处同金额发票误配。
    if start is not None:
        start = _add_months(start, -_CANDIDATE_MONTH_WINDOW)
    if end is not None:
        end = _add_months(end, _CANDIDATE_MONTH_WINDOW)
    owner_filter = Invoice.partner_id == customer_id
    if customer_name:
        owner_filter = or_(
            owner_filter,
            and_(Invoice.partner_id.is_(None), Invoice.buyer_name == customer_name),
        )
    stmt = (
        select(Invoice, JournalEntry)
        .join(JournalEntry, JournalEntry.id == Invoice.entry_id)
        .where(
            Invoice.company_id == company_id,
            Invoice.direction == "income",
            Invoice.invoice_status == "normal",
            Invoice.entry_id.is_not(None),
            JournalEntry.company_id == company_id,
            JournalEntry.status.in_(RECEIPT_STATUSES),
            owner_filter,
        )
    )
    if start is not None:
        stmt = stmt.where(Invoice.invoice_date >= start)
    if end is not None:
        stmt = stmt.where(Invoice.invoice_date < end)
    rows = (await session.execute(stmt.order_by(Invoice.invoice_date.desc(), Invoice.created_at.desc()))).all()

    # 已关联金额必须跨月、跨来源统计，但只扫描携带 linkedInvoiceEntryId 的凭证，避免全表序列化。
    candidate_ids = {entry.id for _, entry in rows}
    linked_amounts = await _load_linked_receipt_amounts(session, company_id, candidate_ids)

    candidates: list[dict[str, Any]] = []
    for invoice, entry in rows:
        amount = money(invoice.amount_incl_tax or 0)
        linked = linked_amounts.get(entry.id, ZERO)
        candidates.append({
            "invoiceEntryId": entry.id,
            "invoiceNumber": invoice.invoice_number,
            "invoiceType": invoice.invoice_type,
            "invoiceDate": invoice.invoice_date.isoformat() if invoice.invoice_date else "",
            "buyerName": invoice.buyer_name,
            "amountInclTax": money_text(amount),
            "linkedReceiptAmount": money_text(linked),
            "remainingAmount": money_text(amount - linked),
            "entryStatus": entry.status,
            "voucherNo": entry.voucher_no or "",
        })
    return candidates


def _serialize_receipt(receipt: Receipt) -> dict[str, Any]:
    return {
        "entryId": receipt.entry_id,
        "occurredOn": receipt.occurred_on.isoformat(),
        "title": receipt.title,
        "amount": money_text(receipt.amount),
        "isRefund": receipt.is_refund,
        "source": receipt.source,
        "sourceKey": _source_key(receipt.source),
        "platform": receipt.platform,
        "counterparty": receipt.counterparty,
        "orderNo": receipt.order_no,
        "merchantOrderNo": receipt.merchant_order_no,
        "entryStatus": receipt.entry_status,
        "billingStatus": receipt.billing_status,
        "invoiceTrackingStatus": receipt.invoice_tracking_status,
        "invoiceState": receipt.invoice_state,
        "invoiceNumber": receipt.invoice_number,
        "invoiceType": receipt.invoice_type,
        "linkedInvoiceEntryId": receipt.linked_invoice_entry_id,
        "linkStatus": receipt.link_status,
    }


async def get_detail(
    company_id: str,
    *,
    customer_id: str,
    month_from: str = "",
    month_to: str = "",
    platform: str = "all",
    source: str = "",
) -> dict[str, Any]:
    customer_key = str(customer_id or "").strip() or UNASSIGNED_KEY
    extra_profiles = await load_company_profile_map(company_id)
    source_filter = _normalize_source(source, platform, extra_profiles=extra_profiles)
    async with session_scope() as session:
        receipts = await _load_receipts(
            session,
            company_id,
            month_from=month_from,
            month_to=month_to,
            source=source_filter,
            extra_profiles=extra_profiles,
        )
        group = [r for r in receipts if r.group_key == customer_key]
        customer_name = ""
        if customer_key != UNASSIGNED_KEY:
            row = (
                await session.execute(
                    select(Partner.name).where(
                        Partner.company_id == company_id,
                        Partner.id == customer_key,
                    )
                )
            ).first()
            if row:
                customer_name = str(row[0])
            else:
                customer_name = next((r.partner_name for r in group if r.partner_name), "")
        candidates = await _load_candidates(
            session,
            company_id,
            customer_id=customer_key,
            customer_name=customer_name,
            month_from=month_from,
            month_to=month_to,
        )
    bucket = _finalize_bucket(_bucket_of(group, customer_key))
    if customer_key == UNASSIGNED_KEY:
        customer_name = "未归属客户"
    bucket["customerName"] = customer_name
    bucket["unassigned"] = customer_key == UNASSIGNED_KEY
    return {
        "customerId": customer_key,
        "customerName": customer_name,
        "unassigned": customer_key == UNASSIGNED_KEY,
        "source": source_filter,
        "totals": bucket,
        "entries": [_serialize_receipt(r) for r in group],
        "candidates": candidates,
    }


def _bucket_of(receipts: list[Receipt], customer_key: str) -> dict[str, Any]:
    if receipts:
        return _bucket(receipts[0])
    return {
        "customerId": customer_key,
        "customerName": "",
        "unassigned": customer_key == UNASSIGNED_KEY,
        "receiptCount": 0,
        "refundCount": 0,
        "invalidLinkCount": 0,
        "receiptAmount": ZERO,
        "refundAmount": ZERO,
        "invoicedAmount": ZERO,
        "uninvoicedAmount": ZERO,
        "noInvoiceAmount": ZERO,
    }


async def _load_receipts_for_write(
    session: AsyncSession,
    company_id: str,
    entry_ids: Iterable[str],
) -> list[Receipt]:
    ids = _unique_ids(entry_ids)
    if not ids:
        raise AccountingError("RECEIPT_SELECTION_REQUIRED", "请选择收款记录", 422)
    entries = list(
        (await session.execute(
            select(JournalEntry).where(
                JournalEntry.company_id == company_id,
                JournalEntry.id.in_(ids),
            )
        )).scalars().all()
    )
    by_id = {entry.id: entry for entry in entries}
    missing = [entry_id for entry_id in ids if entry_id not in by_id]
    if missing:
        raise AccountingError(
            "RECEIPT_NOT_FOUND",
            "部分收款记录不存在或不属于当前账套",
            404,
            {"entryIds": missing},
        )
    ordered = [by_id[entry_id] for entry_id in ids]
    payloads = await serialize_journals(session, ordered, lite=True)
    receipts: list[Receipt] = []
    for entry, payload in zip(ordered, payloads):
        if entry.status not in RECEIPT_STATUSES or entry.entry_type != "standard":
            raise AccountingError(
                "RECEIPT_NOT_WRITABLE",
                f"凭证「{entry.summary}」当前状态不允许更新开票跟踪字段",
                409,
                {"entryId": entry.id, "status": entry.status, "entryType": entry.entry_type},
            )
        receipt = _parse_receipt(entry, payload)
        if receipt is None:
            raise AccountingError(
                "NOT_INVOICEABLE_RECEIPT",
                f"凭证「{entry.summary}」不是可跟踪开票的经营收入凭证",
                422,
                {"entryId": entry.id},
            )
        receipts.append(receipt)
    return receipts


async def _load_linked_receipt_amounts(
    session: AsyncSession,
    company_id: str,
    invoice_entry_ids: set[str],
    *,
    exclude_ids: Optional[set[str]] = None,
) -> dict[str, Decimal]:
    """定向聚合已关联到指定销项发票的收款合计，避免全量加载历史凭证。"""
    if not invoice_entry_ids:
        return {}
    excluded = exclude_ids or set()
    stmt = (
        select(JournalEntry)
        .outerjoin(LegacyEntryProjection, LegacyEntryProjection.id == JournalEntry.id)
        .where(
            JournalEntry.company_id == company_id,
            JournalEntry.status.in_(RECEIPT_STATUSES),
            JournalEntry.entry_type == "standard",
            or_(
                cast(JournalEntry.metadata_json, String).like("%linkedInvoiceEntryId%"),
                cast(LegacyEntryProjection.payload, String).like("%linkedInvoiceEntryId%"),
            ),
        )
    )
    entries = list((await session.execute(stmt)).scalars().all())
    if not entries:
        return {}
    payloads = await serialize_journals(session, entries, lite=True)
    totals: dict[str, Decimal] = {}
    for entry, payload in zip(entries, payloads):
        if entry.id in excluded:
            continue
        receipt = _parse_receipt(entry, payload)
        if (
            receipt is None
            or receipt.is_refund
            or receipt.linked_invoice_entry_id not in invoice_entry_ids
        ):
            continue
        totals[receipt.linked_invoice_entry_id] = (
            totals.get(receipt.linked_invoice_entry_id, ZERO) + receipt.amount
        )
    return totals


async def _linked_receipt_total(
    session: AsyncSession,
    company_id: str,
    invoice_entry_id: str,
    *,
    exclude_ids: set[str],
) -> Decimal:
    totals = await _load_linked_receipt_amounts(
        session, company_id, {invoice_entry_id}, exclude_ids=exclude_ids
    )
    return totals.get(invoice_entry_id, ZERO)


async def _load_income_invoice(
    session: AsyncSession,
    company_id: str,
    invoice_entry_id: str,
) -> tuple[Invoice, JournalEntry]:
    invoice = (
        await session.execute(
            select(Invoice).where(
                Invoice.company_id == company_id,
                Invoice.entry_id == invoice_entry_id,
            )
        )
    ).scalars().first()
    if invoice is None:
        raise AccountingError(
            "INVOICE_NOT_FOUND", "未找到该发票的台账记录", 404, {"invoiceEntryId": invoice_entry_id}
        )
    if invoice.direction != "income":
        raise AccountingError("INVOICE_DIRECTION_INVALID", "只能关联销项发票", 422)
    if invoice.invoice_status != "normal":
        raise AccountingError(
            "INVOICE_STATUS_INVALID", "已红冲/作废的发票不能关联收款", 409,
            {"invoiceEntryId": invoice_entry_id, "invoiceStatus": invoice.invoice_status},
        )
    entry = await session.get(JournalEntry, invoice_entry_id)
    if (
        entry is None
        or entry.company_id != company_id
        or entry.status not in RECEIPT_STATUSES
    ):
        raise AccountingError(
            "INVOICE_ENTRY_INACTIVE",
            "该发票凭证已冲销或不存在，请改用其他发票",
            409,
            {"invoiceEntryId": invoice_entry_id},
        )
    return invoice, entry


async def assign_customer(
    company_id: str,
    user_id: str,
    entry_ids: Iterable[str],
    customer_id: str = "",
) -> dict[str, Any]:
    target_id = str(customer_id or "").strip()
    target_name = ""
    if target_id:
        partners = await resolve_active_partners(company_id, [target_id])
        partner = partners.get(target_id)
        if partner is None:
            raise AccountingError(
                "PARTNER_INVALID", "客户不存在或已停用", 422, {"customerId": target_id}
            )
        target_name = partner["name"]

    request_id = f"receivable-assign-{uuid4().hex}"
    updated_ids: list[str] = []
    skipped = 0
    async with session_scope() as session:
        receipts = await _load_receipts_for_write(session, company_id, entry_ids)
        for receipt in receipts:
            if receipt.partner_id == target_id and (
                not target_id or receipt.partner_name == target_name
            ):
                skipped += 1
                continue
            await update_draft(
                session,
                receipt.entry_id,
                {"partnerId": target_id, "partnerName": target_name},
                company_id=company_id,
                user_id=user_id,
                request_id=request_id,
            )
            updated_ids.append(receipt.entry_id)
    return {
        "updated": len(updated_ids),
        "skipped": skipped,
        "entryIds": updated_ids,
        "customerId": target_id,
        "customerName": target_name,
    }


async def link_invoice(
    company_id: str,
    user_id: str,
    entry_ids: Iterable[str],
    *,
    invoice_entry_id: str = "",
    invoice_number: str = "",
    invoice_type: str = "",
) -> dict[str, Any]:
    target_entry_id = str(invoice_entry_id or "").strip()
    target_number = str(invoice_number or "").strip()
    if not target_entry_id and not target_number:
        raise AccountingError("INVOICE_REQUIRED", "请选择发票或填写发票号", 422)

    request_id = f"receivable-link-{uuid4().hex}"
    async with session_scope() as session:
        receipts = await _load_receipts_for_write(session, company_id, entry_ids)
        for receipt in receipts:
            if receipt.is_refund:
                raise AccountingError(
                    "REFUND_NOT_INVOICED", "退款行不能关联发票", 422,
                    {"entryId": receipt.entry_id},
                )
            if (
                receipt.linked_invoice_entry_id
                and receipt.linked_invoice_entry_id != target_entry_id
            ):
                raise AccountingError(
                    "RECEIPT_ALREADY_LINKED",
                    "该收款已关联其他发票，请先取消关联",
                    409,
                    {
                        "entryId": receipt.entry_id,
                        "linkedInvoiceEntryId": receipt.linked_invoice_entry_id,
                    },
                )

        invoice: Optional[Invoice] = None
        if not target_entry_id:
            matches = (
                await session.execute(
                    select(Invoice, JournalEntry.status)
                    .join(JournalEntry, JournalEntry.id == Invoice.entry_id)
                    .where(
                        Invoice.company_id == company_id,
                        Invoice.direction == "income",
                        Invoice.invoice_status == "normal",
                        Invoice.invoice_number == target_number,
                        JournalEntry.status.in_(RECEIPT_STATUSES),
                    )
                )
            ).all()
            if len(matches) > 1:
                raise AccountingError(
                    "INVOICE_AMBIGUOUS",
                    "该发票号对应多张发票，请从候选列表中选择",
                    409,
                    {"invoiceNumber": target_number, "count": len(matches)},
                )
            if matches:
                invoice, _ = matches[0]
                target_entry_id = invoice.entry_id or ""

        if target_entry_id:
            invoice, _ = await _load_income_invoice(session, company_id, target_entry_id)
            target_number = invoice.invoice_number or target_number
            target_type = invoice.invoice_type or str(invoice_type or "")
            batch_total = sum(
                (receipt.amount for receipt in receipts if not receipt.is_refund), ZERO
            )
            linked_total = await _linked_receipt_total(
                session,
                company_id,
                target_entry_id,
                exclude_ids={receipt.entry_id for receipt in receipts},
            )
            expected = money(invoice.amount_incl_tax or 0)
            if linked_total + batch_total != expected:
                raise AccountingError(
                    "INVOICE_AMOUNT_MISMATCH",
                    (
                        f"本次收款合计 {money_text(batch_total)}，发票已关联 "
                        f"{money_text(linked_total)}，与发票价税合计 "
                        f"{money_text(expected)} 不一致"
                    ),
                    422,
                    {
                        "invoiceEntryId": target_entry_id,
                        "invoiceAmount": money_text(expected),
                        "linkedAmount": money_text(linked_total),
                        "batchAmount": money_text(batch_total),
                        "difference": money_text(expected - linked_total - batch_total),
                    },
                )
        else:
            target_type = str(invoice_type or "")

        updated_ids: list[str] = []
        skipped = 0
        for receipt in receipts:
            updates = {
                "invoiceTrackingStatus": "has_invoice",
                "invoiceNumber": target_number,
                "invoiceType": target_type,
                "linkedInvoiceEntryId": target_entry_id,
            }
            if (
                receipt.invoice_tracking_status == "has_invoice"
                and receipt.invoice_number == target_number
                and receipt.invoice_type == target_type
                and receipt.linked_invoice_entry_id == target_entry_id
            ):
                skipped += 1
                continue
            await update_draft(
                session,
                receipt.entry_id,
                updates,
                company_id=company_id,
                user_id=user_id,
                request_id=request_id,
            )
            updated_ids.append(receipt.entry_id)
    return {
        "updated": len(updated_ids),
        "skipped": skipped,
        "entryIds": updated_ids,
        "invoiceEntryId": target_entry_id,
        "invoiceNumber": target_number,
        "invoiceType": target_type,
    }


async def unlink_invoice(
    company_id: str,
    user_id: str,
    entry_ids: Iterable[str],
) -> dict[str, Any]:
    request_id = f"receivable-unlink-{uuid4().hex}"
    updated_ids: list[str] = []
    skipped = 0
    async with session_scope() as session:
        receipts = await _load_receipts_for_write(session, company_id, entry_ids)
        for receipt in receipts:
            if (
                not receipt.linked_invoice_entry_id
                and not receipt.invoice_number
                and receipt.invoice_tracking_status not in ("has_invoice", "issued")
            ):
                skipped += 1
                continue
            # 银行核销状态是「已匹配」的真相，不因取消发票关联被覆盖；只清发票跟踪字段。
            await update_draft(
                session,
                receipt.entry_id,
                {
                    "invoiceTrackingStatus": "no_document",
                    "invoiceNumber": "",
                    "invoiceType": "",
                    "linkedInvoiceEntryId": "",
                },
                company_id=company_id,
                user_id=user_id,
                request_id=request_id,
            )
            updated_ids.append(receipt.entry_id)
    return {"updated": len(updated_ids), "skipped": skipped, "entryIds": updated_ids}


async def mark_no_invoice(
    company_id: str,
    user_id: str,
    entry_ids: Iterable[str],
) -> dict[str, Any]:
    request_id = f"receivable-no-invoice-{uuid4().hex}"
    updated_ids: list[str] = []
    skipped = 0
    async with session_scope() as session:
        receipts = await _load_receipts_for_write(session, company_id, entry_ids)
        for receipt in receipts:
            if receipt.is_refund:
                raise AccountingError(
                    "REFUND_NOT_INVOICED", "退款行不能标记不开票", 422,
                    {"entryId": receipt.entry_id},
                )
            if receipt.linked_invoice_entry_id or receipt.invoice_number:
                raise AccountingError(
                    "RECEIPT_INVOICE_LINKED",
                    "该收款已关联发票或已填写发票号，请先取消关联",
                    409,
                    {"entryId": receipt.entry_id},
                )
            if receipt.invoice_tracking_status in ("has_invoice", "issued"):
                raise AccountingError(
                    "RECEIPT_INVOICE_LINKED",
                    "该收款已标记为已开票，请先取消关联",
                    409,
                    {"entryId": receipt.entry_id},
                )
            if receipt.invoice_tracking_status == "no_invoice":
                skipped += 1
                continue
            await update_draft(
                session,
                receipt.entry_id,
                {"invoiceTrackingStatus": "no_invoice"},
                company_id=company_id,
                user_id=user_id,
                request_id=request_id,
            )
            updated_ids.append(receipt.entry_id)
    return {"updated": len(updated_ids), "skipped": skipped, "entryIds": updated_ids}
