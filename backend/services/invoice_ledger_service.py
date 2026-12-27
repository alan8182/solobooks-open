# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""发票台账：把发票从 entries.payload 的影子数据提升为一等实体。

设计要点（对齐 P0 计划 WP1）：
- 写路径双写：发票导入成功后同批写入 ``invoices``，``entry_id`` 关联凭证；
  唯一约束 ``(company_id, dedup_fingerprint)`` 让重跑天然幂等，不必先查后写。
- 去重换表：解析阶段由 ``existing_invoice_numbers`` 走索引查询，
  不再 ``json_extract(payload, '$.invoiceNumber')`` 全表扫。
- 存量回填：老账套的发票只在 payload 里。首次访问台账时按公司幂等回填一次，
  回填完成在公司 payload 打 ``invoice_backfill_done`` 标记，之后不再扫。
- 读侧不做 UNION：回填是幂等的且在公司粒度上一次性完成，
  双读兼容层只会长期存在、掩盖漂移，不如让表成为唯一事实源。
"""
from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Iterable
from uuid import uuid4

from sqlalchemy import func, or_, select, update

from core.errors import NOT_FOUND, AccountingError
from core.money import ZERO, money, money_text
from db.models import Attachment, Invoice, JournalEntry, LegacyEntryProjection
from db.session import session_scope
from services.database import get_conn

INVOICE_DIRECTIONS = ("income", "expense")
INVOICE_STATUSES = {"normal", "red", "reversed"}
_BACKFILL_FLAG = "invoice_backfill_done"
logger = logging.getLogger(__name__)


def _as_date(value: Any) -> date | None:
    text = str(value or "").strip()[:10]
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _text(value: Any, limit: int = 255) -> str:
    return str(value or "").strip()[:limit]


def _money(value: Any) -> Decimal:
    try:
        return money(str(value).replace(",", "").strip() or "0")
    except (ValueError, TypeError):
        return ZERO


def _normalize_direction(value: Any) -> str:
    text = str(value or "").strip().lower()
    return "income" if text == "income" else "expense"


def build_fingerprint(
    *,
    direction: str,
    invoice_number: str,
    invoice_date: date | None,
    counterparty: str,
    amount: Decimal,
) -> str:
    """去重指纹：发票号是最强业务键，缺失时退化为 日期+对方+金额+方向。"""
    number = _text(invoice_number, 64)
    if number:
        return number
    return ":".join(
        [
            "inv",
            invoice_date.isoformat() if invoice_date else "",
            _text(counterparty, 128).replace("（", "(").replace("）", ")").lower(),
            money_text(amount),
            direction,
        ]
    )


def invoice_fields_from_entry(payload: dict[str, Any], *, direction: str | None = None) -> dict[str, Any]:
    """从凭证 payload 提取发票字段（导入与回填共用同一套口径）。"""
    resolved_direction = _normalize_direction(direction or payload.get("direction"))
    amount_incl = _money(payload.get("amount"))
    tax_amount = _money(payload.get("tax_amount") if payload.get("tax_amount") not in (None, "") else payload.get("vatAmount"))
    amount_excl = payload.get("amountExcludingTax")
    if amount_excl in (None, ""):
        amount_excl = amount_incl - tax_amount
    invoice_date = _as_date(payload.get("invoice_date") or payload.get("occurDate") or payload.get("date"))
    seller = _text(payload.get("seller_name") or payload.get("merchant"))
    buyer = _text(payload.get("buyer_name"))
    counterparty = buyer if resolved_direction == "income" else seller
    return {
        "direction": resolved_direction,
        "invoice_number": _text(payload.get("invoiceNumber") or payload.get("invoice_number"), 64),
        "invoice_code": _text(payload.get("invoice_code"), 64),
        "invoice_type": _text(payload.get("invoice_type") or payload.get("invoiceType"), 64),
        # 台账状态是系统枚举（ck_invoice_status）；Excel 带来的"正常/红冲"等原值
        # 只在命中枚举时透传，否则一律落 normal，红字口径由金额符号表达
        "invoice_status": _text(payload.get("invoice_status"), 32) if _text(payload.get("invoice_status"), 32) in INVOICE_STATUSES else "normal",
        "invoice_date": invoice_date,
        "buyer_name": buyer,
        "buyer_tax_id": _text(payload.get("buyer_tax_id") or payload.get("buyerTaxId"), 64),
        "seller_name": seller,
        "seller_tax_id": _text(payload.get("seller_tax_id") or payload.get("sellerTaxId"), 64),
        "amount_excl_tax": money(_money(amount_excl)),
        "tax_amount": money(tax_amount),
        "amount_incl_tax": money(amount_incl),
        "tax_rate": _text(payload.get("tax_rate") or payload.get("vatRate"), 16),
        "item_name": _text(payload.get("item_name")),
        "remark": _text(payload.get("remark"), 1000),
        "dedup_fingerprint": build_fingerprint(
            direction=resolved_direction,
            invoice_number=_text(payload.get("invoiceNumber") or payload.get("invoice_number"), 64),
            invoice_date=invoice_date,
            counterparty=counterparty,
            amount=amount_incl,
        ),
    }


def _apply_fields(invoice: Invoice, fields: dict[str, Any], *, entry_id: str | None, partner_id: str | None) -> None:
    for key, value in fields.items():
        setattr(invoice, key, value)
    if entry_id:
        invoice.entry_id = entry_id
    if partner_id:
        invoice.partner_id = partner_id
    invoice.updated_at = datetime.now(timezone.utc)


async def record_invoices_bulk(
    company_id: str,
    records: Iterable[tuple[str | None, dict[str, Any], str | None]],
) -> int:
    """批量写发票主数据：``(entry_id, entry_payload, partner_id)``。

    单 session、按指纹幂等——已存在的行只补 entry_id/partner_id，不覆盖金额，
    避免回填/重导把人工修正过的台账数据冲掉。
    """
    prepared: list[tuple[str | None, dict[str, Any], str | None]] = []
    for entry_id, payload, partner_id in records:
        if not isinstance(payload, dict):
            continue
        fields = invoice_fields_from_entry(payload)
        if not fields["invoice_number"] and fields["amount_incl_tax"] == ZERO:
            continue
        prepared.append((entry_id, fields, partner_id))
    if not prepared:
        return 0

    written = 0
    async with session_scope() as session:
        fingerprints = {fields["dedup_fingerprint"] for _, fields, _ in prepared}
        existing = {
            row.dedup_fingerprint: row
            for row in (
                await session.execute(
                    select(Invoice).where(
                        Invoice.company_id == company_id,
                        Invoice.dedup_fingerprint.in_(fingerprints),
                    )
                )
            ).scalars().all()
        }
        for entry_id, fields, partner_id in prepared:
            invoice = existing.get(fields["dedup_fingerprint"])
            if invoice is None:
                invoice = Invoice(id=f"inv-{uuid4().hex[:16]}", company_id=company_id)
                _apply_fields(invoice, fields, entry_id=entry_id, partner_id=partner_id)
                session.add(invoice)
                existing[fields["dedup_fingerprint"]] = invoice
            else:
                if entry_id and not invoice.entry_id:
                    invoice.entry_id = entry_id
                if partner_id and not invoice.partner_id:
                    invoice.partner_id = partner_id
            written += 1
        await session.flush()
    return written


async def existing_invoice_numbers(company_id: str) -> set[str]:
    """去重预检：只查发票号列（走 (company_id, invoice_number) 索引）。"""
    async with session_scope() as session:
        rows = (
            await session.execute(
                select(Invoice.invoice_number).where(
                    Invoice.company_id == company_id,
                    Invoice.invoice_number != "",
                )
            )
        ).scalars().all()
    return {str(row).strip() for row in rows if row}


async def existing_fingerprints(company_id: str) -> set[str]:
    async with session_scope() as session:
        rows = (
            await session.execute(
                select(Invoice.dedup_fingerprint).where(Invoice.company_id == company_id)
            )
        ).scalars().all()
    return {str(row) for row in rows if row}


async def backfill_invoices(company_id: str, *, force: bool = False) -> dict[str, Any]:
    """把存量 payload 里的发票回填进 invoices 表（幂等）。"""
    async with session_scope() as session:
        known = {
            str(value)
            for value in (
                await session.execute(
                    select(Invoice.dedup_fingerprint).where(Invoice.company_id == company_id)
                )
            ).scalars().all()
            if value
        }
        projections = (
            await session.execute(
                select(LegacyEntryProjection).where(LegacyEntryProjection.company_id == company_id)
            )
        ).scalars().all()
        # 已冲销凭证是死凭证：不为其重建台账行，否则手动红冲的善后删除会被
        # 回填"复活"（红冲后重新导入回绑的路径就永远进不去）。无 journal 行的
        # 存量投影保持原行为继续回填。
        entry_statuses: dict[str, str] = {}
        if projections:
            entry_statuses = dict((await session.execute(
                select(JournalEntry.id, JournalEntry.status).where(
                    JournalEntry.company_id == company_id,
                    JournalEntry.id.in_([projection.id for projection in projections]),
                )
            )).all())

    candidates: list[tuple[str, dict[str, Any], None]] = []
    for projection in projections:
        if entry_statuses.get(projection.id) == "reversed":
            continue
        try:
            payload = json.loads(projection.payload) if isinstance(projection.payload, str) else (projection.payload or {})
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        # 非发票类其他入账凭证（财政非税票据、境外账单、收据等）绝不写入发票台账
        if payload.get("source") == "receipt_import":
            continue
        # 只回填"确实是发票"的行：有发票号，或来源是发票导入
        if not (payload.get("invoiceNumber") or payload.get("source") == "invoice_import"):
            continue
        fields = invoice_fields_from_entry(payload)
        if fields["dedup_fingerprint"] in known:
            continue
        known.add(fields["dedup_fingerprint"])
        candidates.append((projection.id, payload, None))

    created = await record_invoices_bulk(company_id, candidates)
    if not force:
        await _mark_backfilled(company_id)
    return {"scanned": len(projections), "created": created}


async def _mark_backfilled(company_id: str) -> None:
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT payload FROM auth_companies WHERE company_id = ?", (company_id,)
        )
        row = await cursor.fetchone()
        if not row:
            return
        payload = row["payload"]
        data = json.loads(payload) if isinstance(payload, str) else dict(payload or {})
        if data.get(_BACKFILL_FLAG):
            return
        data[_BACKFILL_FLAG] = datetime.now(timezone.utc).isoformat()
        await conn.execute(
            "UPDATE auth_companies SET payload = ? WHERE company_id = ?",
            (json.dumps(data, ensure_ascii=False), company_id),
        )
        await conn.commit()
    finally:
        await conn.close()


async def ensure_backfilled(company_id: str) -> None:
    """首次访问台账时补一次回填；已打标则零成本跳过。"""
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT payload FROM auth_companies WHERE company_id = ?", (company_id,)
        )
        row = await cursor.fetchone()
    finally:
        await conn.close()
    if row:
        payload = row["payload"]
        data = json.loads(payload) if isinstance(payload, str) else dict(payload or {})
        if not data.get(_BACKFILL_FLAG):
            await backfill_invoices(company_id)
    else:
        await backfill_invoices(company_id)
    try:
        from services.demo_book_service import ensure_demo_invoices

        await ensure_demo_invoices(company_id)
    except Exception:  # noqa: BLE001 - 演示样本增强失败不影响真实台账
        logger.warning("演示账套：发票补齐失败（company=%s）", company_id, exc_info=True)


def _serialize(invoice: Invoice) -> dict[str, Any]:
    return {
        "id": invoice.id,
        "entryId": invoice.entry_id,
        "direction": invoice.direction,
        "invoiceNumber": invoice.invoice_number,
        "invoiceCode": invoice.invoice_code,
        "invoiceType": invoice.invoice_type,
        "invoiceStatus": invoice.invoice_status,
        "invoiceDate": invoice.invoice_date.isoformat() if invoice.invoice_date else "",
        "buyerName": invoice.buyer_name,
        "buyerTaxId": invoice.buyer_tax_id,
        "sellerName": invoice.seller_name,
        "sellerTaxId": invoice.seller_tax_id,
        "amountExclTax": money_text(invoice.amount_excl_tax),
        "taxAmount": money_text(invoice.tax_amount),
        "amountInclTax": money_text(invoice.amount_incl_tax),
        "taxRate": invoice.tax_rate,
        "itemName": invoice.item_name,
        "remark": invoice.remark,
        "partnerId": invoice.partner_id,
        "source": invoice.source,
        # 手动红冲释放后可「重新入账」：仍有无有效凭证 + 有原凭证快照。
        "rebookAvailable": bool(invoice.entry_id is None and invoice.rebook_payload),
        # 电子税务局查验状态（用户人工标记，财会〔2020〕6号「查验合法真实」）
        "verifyStatus": getattr(invoice, "verify_status", "unverified") or "unverified",
        "verifiedAt": invoice.verified_at.isoformat() if getattr(invoice, "verified_at", None) else "",
        # 一般纳税人进项抵扣与认证属期预留字段
        "deductionStatus": getattr(invoice, "deduction_status", "not_applicable") or "not_applicable",
        "certifiedPeriod": getattr(invoice, "certified_period", None) or "",
    }


def _month_bounds(month_from: str | None, month_to: str | None) -> tuple[date | None, date | None]:
    start = None
    end = None
    if month_from:
        try:
            year, month = (int(part) for part in month_from[:7].split("-", 1))
            start = date(year, month, 1)
        except (TypeError, ValueError):
            start = None
    if month_to:
        try:
            year, month = (int(part) for part in month_to[:7].split("-", 1))
            import calendar

            end = date(year, month, calendar.monthrange(year, month)[1])
        except (TypeError, ValueError):
            end = None
    return start, end


async def list_invoices(
    company_id: str,
    *,
    month_from: str | None = None,
    month_to: str | None = None,
    direction: str | None = None,
    keyword: str | None = None,
    status: str | None = None,
    posting: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    await ensure_backfilled(company_id)
    start, end = _month_bounds(month_from, month_to)
    conditions = [Invoice.company_id == company_id]
    if start:
        conditions.append(Invoice.invoice_date >= start)
    if end:
        conditions.append(Invoice.invoice_date <= end)
    if direction in INVOICE_DIRECTIONS:
        conditions.append(Invoice.direction == direction)
    if status:
        conditions.append(Invoice.invoice_status == status)
    if posting == "pending":
        # 待过账：凭证还是草稿/待复核，或台账行尚未关联到凭证
        sub = select(JournalEntry.id).where(
            JournalEntry.company_id == company_id,
            JournalEntry.status.in_(("draft", "pending_review")),
        )
        conditions.append(or_(Invoice.entry_id.is_(None), Invoice.entry_id.in_(sub)))
    elif posting == "posted":
        sub = select(JournalEntry.id).where(
            JournalEntry.company_id == company_id,
            JournalEntry.status == "posted",
        )
        conditions.append(Invoice.entry_id.in_(sub))
    elif posting == "rebook":
        # 手动红冲退回台账、等待重新入账：未绑定凭证但有原凭证重记快照
        conditions.append(Invoice.entry_id.is_(None))
        conditions.append(Invoice.rebook_payload.is_not(None))
    keyword = (keyword or "").strip()
    if keyword:
        like = f"%{keyword}%"
        conditions.append(
            or_(
                Invoice.invoice_number.like(like),
                Invoice.seller_name.like(like),
                Invoice.buyer_name.like(like),
                Invoice.item_name.like(like),
            )
        )

    page = max(1, int(page or 1))
    page_size = min(200, max(1, int(page_size or 20)))
    async with session_scope() as session:
        total = (
            await session.execute(select(func.count()).select_from(Invoice).where(*conditions))
        ).scalar_one()
        rows = (
            await session.execute(
                select(Invoice, JournalEntry.voucher_no, JournalEntry.status)
                .outerjoin(JournalEntry, JournalEntry.id == Invoice.entry_id)
                .where(*conditions)
                .order_by(
                    Invoice.invoice_date.is_(None),
                    Invoice.invoice_date.desc(),
                    Invoice.created_at.desc(),
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).all()
    return {
        "items": [
            {**_serialize(invoice), "voucherRef": voucher_no or "", "voucherStatus": voucher_status or ""}
            for invoice, voucher_no, voucher_status in rows
        ],
        "total": int(total or 0),
        "page": page,
        "pageSize": page_size,
    }


async def list_invoices_with_attachments(
    company_id: str,
    **kwargs: Any,
) -> dict[str, Any]:
    """台账列表 + 附件聚合（原件张数 / 是否有 XML 原件）。

    聚合来自 attachments 表（active 行），与列表同源派生，前端不再另算（A3）。
    """
    result = await list_invoices(company_id, **kwargs)
    from services.attachment_storage_service import attachment_aggregates

    invoice_ids = [item["id"] for item in result.get("items", [])]
    aggregates = await attachment_aggregates(company_id, invoice_ids)
    for item in result.get("items", []):
        agg = aggregates.get(item["id"], {})
        item["attachmentCount"] = int(agg.get("count") or 0)
        item["hasOriginalXml"] = bool(agg.get("hasOriginalXml"))
    return result


async def invoice_summary(
    company_id: str,
    *,
    month_from: str | None = None,
    month_to: str | None = None,
) -> dict[str, Any]:
    """按月汇总进/销项（金额在 Python 侧聚合，避免各数据库日期函数差异）。"""
    await ensure_backfilled(company_id)
    start, end = _month_bounds(month_from, month_to)
    conditions = [Invoice.company_id == company_id]
    if start:
        conditions.append(Invoice.invoice_date >= start)
    if end:
        conditions.append(Invoice.invoice_date <= end)
    async with session_scope() as session:
        rows = (
            await session.execute(
                select(
                    Invoice.direction,
                    Invoice.invoice_date,
                    Invoice.amount_incl_tax,
                    Invoice.tax_amount,
                ).where(*conditions)
            )
        ).all()

    months: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "month": "",
            "incomeCount": 0,
            "incomeAmount": ZERO,
            "incomeTax": ZERO,
            "expenseCount": 0,
            "expenseAmount": ZERO,
            "expenseTax": ZERO,
        }
    )
    totals = {
        "incomeCount": 0,
        "incomeAmount": ZERO,
        "incomeTax": ZERO,
        "expenseCount": 0,
        "expenseAmount": ZERO,
        "expenseTax": ZERO,
    }
    for direction, invoice_date, amount, tax in rows:
        if invoice_date is None:
            continue
        key = invoice_date.strftime("%Y-%m")
        bucket = months[key]
        bucket["month"] = key
        prefix = "income" if direction == "income" else "expense"
        bucket[f"{prefix}Count"] += 1
        bucket[f"{prefix}Amount"] += money(amount)
        bucket[f"{prefix}Tax"] += money(tax)
        totals[f"{prefix}Count"] += 1
        totals[f"{prefix}Amount"] += money(amount)
        totals[f"{prefix}Tax"] += money(tax)

    output = []
    for key in sorted(months, reverse=True):
        bucket = months[key]
        output.append(
            {
                **{name: (money_text(value) if isinstance(value, Decimal) else value) for name, value in bucket.items()}
            }
        )
    return {
        "months": output,
        "totals": {
            **{name: (money_text(value) if isinstance(value, Decimal) else value) for name, value in totals.items()},
            "netTax": money_text(totals["incomeTax"] - totals["expenseTax"]),
        },
    }


async def attach_invoice_partners(company_id: str, mapping: dict[str, str]) -> None:
    """发票导入后回填往来单位：``{发票号: partner_id}``。"""
    if not mapping:
        return
    async with session_scope() as session:
        rows = (
            await session.execute(
                select(Invoice).where(
                    Invoice.company_id == company_id,
                    Invoice.invoice_number.in_(list(mapping.keys())),
                )
            )
        ).scalars().all()
        for invoice in rows:
            partner_id = mapping.get(invoice.invoice_number)
            if partner_id:
                invoice.partner_id = partner_id
        await session.flush()


async def voucher_ids_for_invoices(company_id: str) -> dict[str, str]:
    """发票号 → 凭证号，台账行点击跳转用。"""
    async with session_scope() as session:
        rows = (
            await session.execute(
                select(Invoice.invoice_number, JournalEntry.voucher_no)
                .join(JournalEntry, JournalEntry.id == Invoice.entry_id)
                .where(Invoice.company_id == company_id)
            )
        ).all()
    return {str(number): str(voucher or "") for number, voucher in rows if number}


# 手动红冲释放时写入 invoices.rebook_payload；重记前必须剔除的凭证运行时字段。
_REBOOK_DROP_KEYS = {
    "id",
    "company_id",
    "companyId",
    "voucherStatus",
    "voucherRef",
    "voucherNo",
    "voucher_no",
    "entryType",
    "entry_type",
    "reversalOf",
    "reversalOfId",
    "isReversal",
    "createdByName",
    "reviewedByName",
    "postedByName",
    "created_at",
    "updated_at",
    "version",
    "sourceTransactionId",
    "source_transaction_id",
    "dedupFingerprint",
    "bankStatementId",
    "linkedStatementId",
    "matchedEntryId",
    "matched_entry_id",
    "reconciliationType",
    "paymentDate",
    "isBackfill",
    "backfillFromPeriod",
    "backfillReason",
    "backfillSource",
    "allowBackfill",
    "is_archive_only",
    "isArchiveOnly",
    "linkedInvoiceEntryId",
    "linkedExpenseEntryId",
    "period",
    "voucherLines",
}

_LIVE_ENTRY_STATUSES = ("draft", "pending_review", "posted")


def _rebook_payload_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return {}
    return dict(raw) if isinstance(raw, dict) else {}


async def rebook_invoice(
    invoice_id: str,
    *,
    company_id: str,
    user_id: str,
    request_id: str,
) -> dict[str, Any]:
    """把手动红冲后退回台账的发票重新生成一张草稿凭证。

    只允许未关联有效凭证的发票；原凭证 payload/分录行来自红冲时写入的
    ``rebook_payload``，因此不需要重新导入或重新解析电子原件。新凭证以
    draft 落库，必须由用户复核后过账/关账，避免红冲后静默复活原费用。
    """
    from services.accounting_core_service import create_entry, record_audit

    async with session_scope() as session:
        invoice = (
            await session.execute(
                select(Invoice)
                .where(Invoice.id == invoice_id, Invoice.company_id == company_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if invoice is None:
            raise AccountingError(NOT_FOUND, "发票不存在", 404)
        before_entry_id = invoice.entry_id
        if invoice.entry_id:
            linked = await session.get(JournalEntry, invoice.entry_id)
            if linked is not None and linked.status in _LIVE_ENTRY_STATUSES:
                raise AccountingError(
                    "INVOICE_ALREADY_BOOKED",
                    "该发票已关联有效凭证，不能重复入账",
                    409,
                    {"entryId": linked.id, "voucherStatus": linked.status},
                )
            # 历史遗留的 reversed 指针：先解除，再按快照判断能否重记。
            invoice.entry_id = None
        snapshot = _rebook_payload_dict(invoice.rebook_payload)
        payload = _rebook_payload_dict(snapshot.get("payload"))
        if not payload:
            raise AccountingError(
                "INVOICE_REBOOK_UNAVAILABLE",
                "该发票没有可用的重记数据，请重新导入后入账",
                409,
            )
        voucher_lines = payload.get("voucherLines")
        for key in _REBOOK_DROP_KEYS:
            payload.pop(key, None)
        payload["source"] = "invoice_import"
        payload["sourceType"] = "invoice_import"
        payload["invoiceNumber"] = str(payload.get("invoiceNumber") or invoice.invoice_number or "").strip()
        payload["dedupFingerprint"] = str(invoice.dedup_fingerprint or payload["invoiceNumber"] or "").strip()
        payload["direction"] = str(payload.get("direction") or invoice.direction or "expense")
        payload["amount"] = payload.get("amount") or money_text(invoice.amount_incl_tax)
        payload["occurDate"] = str(
            payload.get("occurDate")
            or (invoice.invoice_date.isoformat() if invoice.invoice_date else "")
            or date.today().isoformat()
        )[:10]
        payload["billingStatus"] = payload.get("billingStatus") or "has_invoice"
        # 有原始分录行时分类只作台账展示（不可空会阻断重记）；
        # 没有分录行才依赖分类重新生成借贷行，缺分类必须请用户重导。
        has_voucher_lines = isinstance(voucher_lines, dict) and (
            voucher_lines.get("debit") or voucher_lines.get("credit")
        )
        if not has_voucher_lines and not str(payload.get("category") or "").strip():
            raise AccountingError(
                "INVOICE_REBOOK_UNAVAILABLE",
                "重记数据缺少分类，请重新导入后入账",
                409,
            )
        title = str(payload.get("title") or "").strip()
        # 原凭证若是补记，摘要带「补记YYYY-MM｜」前缀；重记由 create_entry
        # 按新期间重新判定并加前缀，这里先剥掉，避免出现「补记：补记」。
        title = re.sub(r"^补记\d{4}-\d{2}｜", "", title).strip()
        if not title:
            counterparty = invoice.seller_name if payload["direction"] == "expense" else invoice.buyer_name
            title = f"发票-{counterparty}".rstrip("-") if counterparty else "发票"
        payload["title"] = title
        if has_voucher_lines:
            payload["voucherLines"] = voucher_lines
        payload["rebookedFromEntryId"] = str(snapshot.get("originalEntryId") or "")
        payload["rebookedFromVoucherNo"] = str(snapshot.get("originalVoucherNo") or "")
        payload["rebookReason"] = str(snapshot.get("reason") or "")

        # 同一张原凭证可能挂多张发票（合并入账）。重记必须整组回绑，
        # 否则每张发票各自重记会把同一笔费用重复入账。
        original_entry_id = str(snapshot.get("originalEntryId") or "")
        rebook_group: list[Invoice] = [invoice]
        if original_entry_id:
            candidates = (
                await session.execute(
                    select(Invoice)
                    .where(
                        Invoice.company_id == company_id,
                        Invoice.entry_id.is_(None),
                        Invoice.rebook_payload.is_not(None),
                    )
                    .order_by(Invoice.id)
                    .with_for_update()
                )
            ).scalars().all()
            rebook_group = [
                row
                for row in candidates
                if _rebook_payload_dict(row.rebook_payload).get("originalEntryId")
                == original_entry_id
            ]
            if invoice not in rebook_group:
                rebook_group.append(invoice)
        created = await create_entry(
            session,
            payload,
            company_id=company_id,
            user_id=user_id,
            request_id=f"{request_id}:rebook",
            confirm=False,
        )
        rebound_invoice_ids: list[str] = []
        for row in rebook_group:
            row.entry_id = created.id
            row.rebook_payload = None
            row.updated_at = datetime.now(timezone.utc)
            rebound_invoice_ids.append(row.id)
        await session.flush()
        await record_audit(
            session,
            company_id=company_id,
            user_id=user_id,
            action="invoice_rebooked",
            entity_type="invoice",
            entity_id=invoice.id,
            request_id=request_id,
            before={
                "invoiceId": invoice.id,
                "invoiceNumber": invoice.invoice_number,
                "entryId": before_entry_id,
            },
            after={
                "entryId": created.id,
                "voucherStatus": created.status,
                "voucherNo": created.voucher_no or "",
                "invoiceIds": rebound_invoice_ids,
            },
            reason="手动红冲后重新入账",
        )
        return {
            "entryId": created.id,
            "voucherStatus": created.status,
            "voucherRef": created.voucher_no or "",
        }


async def discard_invoice(
    invoice_id: str,
    *,
    company_id: str,
    user_id: str,
    request_id: str,
) -> dict[str, Any]:
    """手动红冲后确认不再入账：删除发票台账行，原件退回未匹配暂存。"""
    from services.accounting_core_service import record_audit

    async with session_scope() as session:
        invoice = (
            await session.execute(
                select(Invoice)
                .where(Invoice.id == invoice_id, Invoice.company_id == company_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if invoice is None:
            raise AccountingError(NOT_FOUND, "发票不存在", 404)
        if invoice.entry_id:
            linked = await session.get(JournalEntry, invoice.entry_id)
            if linked is not None and linked.status in _LIVE_ENTRY_STATUSES:
                raise AccountingError(
                    "INVOICE_ALREADY_BOOKED",
                    "该发票仍关联有效凭证，请先处理凭证",
                    409,
                    {"entryId": linked.id, "voucherStatus": linked.status},
                )
        before = _serialize(invoice)
        attachment_count = (
            await session.execute(
                select(func.count())
                .select_from(Attachment)
                .where(
                    Attachment.company_id == company_id,
                    Attachment.invoice_id == invoice.id,
                    Attachment.status == "active",
                )
            )
        ).scalar_one()
        await session.execute(
            update(Attachment)
            .values(invoice_id=None)
            .where(
                Attachment.company_id == company_id,
                Attachment.invoice_id == invoice.id,
            )
        )
        await session.delete(invoice)
        await session.flush()
        await record_audit(
            session,
            company_id=company_id,
            user_id=user_id,
            action="invoice_discarded",
            entity_type="invoice",
            entity_id=invoice_id,
            request_id=request_id,
            before=before,
            after={"discarded": True, "attachmentsReleased": int(attachment_count or 0)},
            reason="手动红冲后确认不再入账",
        )
        return {"discarded": True}
