# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""发票主数据（P0 WP1）：导入双写、去重换表、台账查询、存量回填。

锁定三条口径：
1. 发票导入成功后 invoices 表有行且 entry_id 关联凭证；
2. 同一张发票重导被拦（发票号路径 + 无号指纹路径各一条）；
3. 存量 payload 回填幂等，重跑不重复建行。
"""
from __future__ import annotations

import json

import pytest

from services.accounting_core_service import ensure_tenant
from core.errors import AccountingError
from services.invoice_ledger_service import (
    backfill_invoices,
    discard_invoice,
    invoice_summary,
    list_invoices,
    list_invoices_with_attachments,
    rebook_invoice,
)
from services.invoice_service import import_invoices


async def _ensure_tables() -> None:
    from db.base import Base
    import db.models  # noqa: F401
    from db.session import get_engine

    engine = get_engine()
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)


async def _setup_company(company_id: str) -> None:
    from db.session import session_scope

    await _ensure_tables()
    async with session_scope() as session:
        await ensure_tenant(session, company_id, "owner-1")


def _expense_row(**overrides):
    row = {
        "invoice_number": "INV-0001",
        "invoice_date": "2026-10-08",
        "total_amount": "106.00",
        "tax_amount": "6.00",
        "seller_name": "杭州甲科技有限公司",
        "buyer_name": "默认账本",
        "direction": "expense",
        "item_name": "办公用品",
        "tax_rate": "6%",
    }
    row.update(overrides)
    return row


@pytest.mark.asyncio
async def test_import_writes_invoice_ledger_and_partner():
    company_id = "c-inv-write"
    await _setup_company(company_id)

    result = await import_invoices(company_id, "owner-1", [_expense_row()], classify=False)
    assert result["imported"] == 1
    assert result["invoicesWritten"] == 1
    assert result["partnersLinked"] == 1

    listing = await list_invoices(company_id)
    assert listing["total"] == 1
    item = listing["items"][0]
    assert item["invoiceNumber"] == "INV-0001"
    assert item["direction"] == "expense"
    assert item["entryId"]
    assert item["partnerId"]
    # 导入的发票凭证是 draft 待审，尚未分配凭证号；台账要能跳转到该凭证
    assert item["voucherRef"] == ""

    # 往来单位自动建档，且挂账分录（2241）带上 partner_id
    from sqlalchemy import select

    from db.models import JournalLine, Partner
    from db.session import session_scope

    async with session_scope() as session:
        partner = (
            await session.execute(select(Partner).where(Partner.company_id == company_id))
        ).scalar_one()
        assert partner.name == "杭州甲科技有限公司"
        lines = (
            await session.execute(
                select(JournalLine).where(
                    JournalLine.company_id == company_id,
                    JournalLine.account_code == "2241",
                )
            )
        ).scalars().all()
        assert lines and lines[0].auxiliary.get("partner_id") == partner.id
        assert lines[0].auxiliary.get("partner_name") == partner.name


@pytest.mark.asyncio
async def test_reimport_is_blocked_by_invoice_number():
    company_id = "c-inv-dedup"
    await _setup_company(company_id)

    first = await import_invoices(company_id, "owner-1", [_expense_row()], classify=False)
    assert first["imported"] == 1

    second = await import_invoices(company_id, "owner-1", [_expense_row()], classify=False)
    assert second["imported"] == 0
    assert second["ignored_duplicates"] == 1
    assert (await list_invoices(company_id))["total"] == 1


@pytest.mark.asyncio
async def test_reimport_without_invoice_number_uses_fingerprint():
    company_id = "c-inv-fingerprint"
    await _setup_company(company_id)
    row = _expense_row(invoice_number="", total_amount="88.00", tax_amount="0")

    first = await import_invoices(company_id, "owner-1", [row], classify=False)
    assert first["imported"] == 1
    second = await import_invoices(company_id, "owner-1", [row], classify=False)
    assert second["ignored_duplicates"] == 1
    assert (await list_invoices(company_id))["total"] == 1


@pytest.mark.asyncio
async def test_manual_reversal_returns_invoice_to_ledger_for_rebook():
    """手动红冲发票凭证：台账行保留并退回待重记；重记生成草稿并回绑，无需重导。

    防的根因：旧行为删除 invoices 行，用户红冲后必须重新导入；新行为保留
    发票行 + rebook_payload，台账「重新入账」直接生成草稿，且不会静默过账。
    """
    from sqlalchemy import select

    from db.models import AuditEvent, Invoice, SourceTransaction
    from db.session import session_scope
    from services.accounting_core_service import post_journal, reverse_journal

    company_id = "c-inv-reversal-release"
    await _setup_company(company_id)

    first = await import_invoices(company_id, "owner-1", [_expense_row()], classify=False)
    assert first["imported"] == 1
    old_entry_id = first["entries"][0]["id"]

    async with session_scope() as session:
        await post_journal(
            session, old_entry_id, company_id=company_id, user_id="owner-1", request_id="req-post"
        )
        reversal = await reverse_journal(
            session,
            old_entry_id,
            company_id=company_id,
            user_id="owner-1",
            request_id="req-reverse",
            reason="记账口径有误，改按老板垫付重记",
            release_invoice_binding=True,
        )
        assert reversal.status == "posted"
        # 台账行保留、entry_id 置空，并写入原凭证快照；来源置 void 供重记复活
        remaining = (
            await session.execute(select(Invoice).where(Invoice.company_id == company_id))
        ).scalars().all()
        assert len(remaining) == 1
        invoice = remaining[0]
        assert invoice.entry_id is None
        assert invoice.rebook_payload["originalEntryId"] == old_entry_id
        assert invoice.rebook_payload["payload"]["invoiceNumber"] == "INV-0001"
        assert invoice.rebook_payload["payload"]["voucherLines"]
        source = (
            await session.execute(
                select(SourceTransaction).where(
                    SourceTransaction.company_id == company_id,
                    SourceTransaction.source_type == "invoice_import",
                    SourceTransaction.external_key == "INV-0001",
                )
            )
        ).scalar_one()
        assert source.status == "void"
        audit = (
            await session.execute(
                select(AuditEvent).where(
                    AuditEvent.company_id == company_id,
                    AuditEvent.action == "reverse_release_invoice_binding",
                )
            )
        ).scalars().all()
        assert audit and audit[0].before["invoices"][0]["invoiceNumber"] == "INV-0001"
        assert audit[0].after["rebookAvailable"] is True

    listing = await list_invoices(company_id)
    assert listing["total"] == 1
    item = listing["items"][0]
    assert item["entryId"] is None
    assert item["rebookAvailable"] is True

    # 台账行仍在，重复导入按去重跳过（用户走「重新入账」，不是重导）
    duplicate = await import_invoices(company_id, "owner-1", [_expense_row()], classify=False)
    assert duplicate["imported"] == 0
    assert duplicate["ignored_duplicates"] == 1

    # 回填（台账页「回填历史发票」按钮/首次访问自动触发）不得为已冲销凭证复活第二条台账行
    backfill = await backfill_invoices(company_id, force=True)
    assert backfill["created"] == 0
    assert (await list_invoices(company_id))["total"] == 1

    # 重新入账：新草稿、回绑发票、清空快照、复活来源；不会直接过账
    result = await rebook_invoice(
        item["id"], company_id=company_id, user_id="owner-1", request_id="req-rebook"
    )
    assert result["entryId"] != old_entry_id
    assert result["voucherStatus"] == "draft"
    listing = await list_invoices(company_id)
    rebooked = listing["items"][0]
    assert rebooked["entryId"] == result["entryId"]
    assert rebooked["rebookAvailable"] is False
    async with session_scope() as session:
        invoice = (
            await session.execute(select(Invoice).where(Invoice.id == item["id"]))
        ).scalar_one()
        assert invoice.entry_id == result["entryId"]
        assert invoice.rebook_payload is None
        source = (
            await session.execute(
                select(SourceTransaction).where(
                    SourceTransaction.company_id == company_id,
                    SourceTransaction.source_type == "invoice_import",
                    SourceTransaction.external_key == "INV-0001",
                )
            )
        ).scalar_one()
        assert source.status == "candidate"
        audit = (
            await session.execute(
                select(AuditEvent).where(
                    AuditEvent.company_id == company_id,
                    AuditEvent.action == "invoice_rebooked",
                )
            )
        ).scalars().all()
        assert audit and audit[0].after["entryId"] == result["entryId"]

    # 二次重记被拒，避免同一张发票被重复占用
    with pytest.raises(AccountingError) as exc_info:
        await rebook_invoice(
            item["id"], company_id=company_id, user_id="owner-1", request_id="req-rebook-2"
        )
    assert exc_info.value.code == "INVOICE_ALREADY_BOOKED"


@pytest.mark.asyncio
async def test_manual_reversal_can_discard_released_invoice_and_park_attachments():
    """红冲后确认不再入账：删除未关联凭证的台账行，原件退回未匹配暂存。"""
    from sqlalchemy import select

    from db.models import Attachment, Invoice
    from db.session import session_scope
    from services.accounting_core_service import post_journal, reverse_journal

    company_id = "c-inv-reversal-discard"
    await _setup_company(company_id)

    first = await import_invoices(company_id, "owner-1", [_expense_row(invoice_number="INV-DISCARD")], classify=False)
    old_entry_id = first["entries"][0]["id"]

    async with session_scope() as session:
        await post_journal(
            session, old_entry_id, company_id=company_id, user_id="owner-1", request_id="req-post"
        )
        await reverse_journal(
            session,
            old_entry_id,
            company_id=company_id,
            user_id="owner-1",
            request_id="req-reverse",
            reason="这张票不入了",
            release_invoice_binding=True,
        )
        invoice = (
            await session.execute(
                select(Invoice).where(Invoice.company_id == company_id)
            )
        ).scalar_one()
        invoice_id = invoice.id
        session.add(
            Attachment(
                company_id=company_id,
                invoice_id=invoice.id,
                document_type="other",
                file_name="notice.pdf",
                file_ext="pdf",
                size_bytes=10,
                content_sha256="d" * 64,
                stored_name="notice.pdf",
                status="active",
                source="upload",
                created_by="owner-1",
            )
        )
        await session.flush()

    await discard_invoice(
        invoice_id, company_id=company_id, user_id="owner-1", request_id="req-discard"
    )
    assert (await list_invoices(company_id))["total"] == 0
    async with session_scope() as session:
        assert (
            await session.execute(select(Invoice).where(Invoice.id == invoice_id))
        ).scalar_one_or_none() is None
        attachment = (
            await session.execute(
                select(Attachment).where(Attachment.file_name == "notice.pdf")
            )
        ).scalar_one()
        assert attachment.invoice_id is None


@pytest.mark.asyncio
async def test_rebook_rebinds_all_invoices_sharing_the_same_original_entry():
    """合并入账的多张发票：任一张重新入账，整组回绑同一条新凭证，防止重复入账。"""
    from datetime import date
    from decimal import Decimal

    from sqlalchemy import select

    from db.models import Invoice, JournalEntry
    from db.session import session_scope
    from services.accounting_core_service import post_journal, reverse_journal

    company_id = "c-inv-rebook-group"
    await _setup_company(company_id)

    first = await import_invoices(
        company_id, "owner-1", [_expense_row(invoice_number="INV-GRP-1")], classify=False
    )
    old_entry_id = first["entries"][0]["id"]

    async with session_scope() as session:
        await post_journal(
            session, old_entry_id, company_id=company_id, user_id="owner-1", request_id="req-post"
        )
        # 人工把第二张发票挂到同一张凭证上，模拟合并入账
        session.add(
            Invoice(
                company_id=company_id,
                entry_id=old_entry_id,
                direction="expense",
                invoice_number="INV-GRP-2",
                invoice_date=date(2026, 10, 8),
                seller_name="杭州甲科技有限公司",
                amount_excl_tax=Decimal("100.00"),
                tax_amount=Decimal("6.00"),
                amount_incl_tax=Decimal("106.00"),
                source="invoice_import",
                dedup_fingerprint="INV-GRP-2",
            )
        )
        await session.flush()
        await reverse_journal(
            session,
            old_entry_id,
            company_id=company_id,
            user_id="owner-1",
            request_id="req-reverse",
            reason="合并凭证整组重记",
            release_invoice_binding=True,
        )

    async with session_scope() as session:
        rows = (
            await session.execute(select(Invoice).where(Invoice.company_id == company_id))
        ).scalars().all()
        assert len(rows) == 2
        assert all(row.entry_id is None and row.rebook_payload for row in rows)
        invoice_ids = [row.id for row in rows]

    result = await rebook_invoice(
        invoice_ids[0], company_id=company_id, user_id="owner-1", request_id="req-rebook-group"
    )
    assert result["voucherStatus"] == "draft"

    async with session_scope() as session:
        rows = (
            await session.execute(select(Invoice).where(Invoice.company_id == company_id))
        ).scalars().all()
        assert {row.entry_id for row in rows} == {result["entryId"]}
        assert all(row.rebook_payload is None for row in rows)
        entries = (
            await session.execute(
                select(JournalEntry).where(JournalEntry.company_id == company_id)
            )
        ).scalars().all()
        # 原凭证 + 红冲凭证 + 重记草稿，只有一条新凭证
        assert len(entries) == 3

    listing = await list_invoices(company_id)
    assert listing["total"] == 2
    assert all(item["entryId"] == result["entryId"] for item in listing["items"])
    assert all(item["rebookAvailable"] is False for item in listing["items"])

    # 整组已回绑，第二张不能再重记
    with pytest.raises(AccountingError) as exc_info:
        await rebook_invoice(
            invoice_ids[1], company_id=company_id, user_id="owner-1", request_id="req-rebook-group-2"
        )
    assert exc_info.value.code == "INVOICE_ALREADY_BOOKED"


@pytest.mark.asyncio
async def test_list_filters_and_summary():
    company_id = "c-inv-query"
    await _setup_company(company_id)
    await import_invoices(
        company_id,
        "owner-1",
        [
            _expense_row(invoice_number="INV-A", invoice_date="2026-10-08", seller_name="甲公司"),
            _expense_row(
                invoice_number="INV-B",
                invoice_date="2026-09-20",
                seller_name="乙公司",
                total_amount="212.00",
                tax_amount="12.00",
            ),
        ],
        classify=False,
    )

    october = await list_invoices(company_id, month_from="2026-10", month_to="2026-10")
    assert october["total"] == 1
    assert october["items"][0]["invoiceNumber"] == "INV-A"

    keyword = await list_invoices(company_id, keyword="乙公司")
    assert keyword["total"] == 1

    summary = await invoice_summary(company_id, month_from="2026-09", month_to="2026-10")
    months = {item["month"]: item for item in summary["months"]}
    assert set(months) == {"2026-09", "2026-10"}
    assert months["2026-10"]["expenseCount"] == 1
    assert float(summary["totals"]["expenseAmount"]) == pytest.approx(318.0)


@pytest.mark.asyncio
async def test_backfill_is_idempotent():
    """存量 payload 回填：首次建行，重跑不重复。"""
    from db.models import LegacyEntryProjection
    from db.session import session_scope

    company_id = "c-inv-backfill"
    await _setup_company(company_id)
    payload = {
        "id": "legacy-entry-1",
        "title": "旧发票",
        "amount": "53.00",
        "direction": "expense",
        "source": "invoice_import",
        "invoiceNumber": "OLD-777",
        "occurDate": "2026-03-05",
        "seller_name": "老供应商",
        "tax_amount": "3.00",
    }
    async with session_scope() as session:
        session.add(
            LegacyEntryProjection(
                id="legacy-entry-1",
                user_id="owner-1",
                company_id=company_id,
                payload=json.dumps(payload, ensure_ascii=False),
                created_at="2026-03-05T00:00:00+00:00",
                updated_at="2026-03-05T00:00:00+00:00",
            )
        )
        await session.flush()

    first = await backfill_invoices(company_id)
    assert first["created"] == 1
    second = await backfill_invoices(company_id)
    assert second["created"] == 0


@pytest.mark.asyncio
async def test_red_letter_expense_imports_as_reversal():
    """红冲进项（负金额）导入为冲销凭证：借 2241 / 贷费用，金额取正。"""
    company_id = "c-inv-reversal"
    await _setup_company(company_id)

    result = await import_invoices(
        company_id,
        "owner-1",
        [_expense_row(invoice_number="INV-RED", total_amount="-106.00", tax_amount="-6.00")],
        classify=False,
    )
    assert result["imported"] == 1
    assert result["invoicesWritten"] == 1

    from sqlalchemy import select

    from db.models import JournalLine
    from db.session import session_scope

    async with session_scope() as session:
        lines = (
            await session.execute(
                select(JournalLine).where(JournalLine.company_id == company_id)
            )
        ).scalars().all()
        debit_lines = [line for line in lines if line.direction == "debit"]
        credit_lines = [line for line in lines if line.direction == "credit"]
        assert [line.account_code for line in debit_lines] == ["2241"]
        assert credit_lines and all(line.account_code != "2241" for line in credit_lines)
        assert sum(float(line.amount) for line in debit_lines) == pytest.approx(106.0)
        assert sum(float(line.amount) for line in credit_lines) == pytest.approx(106.0)
    assert (await list_invoices(company_id))["total"] == 1


@pytest.mark.asyncio
async def test_red_letter_income_imports_as_reversal_and_offsets_ledger_and_vat():
    """红冲销项（负金额）导入为冲销凭证：借 5001+2221026 / 贷 1122，并对冲台账与申报税额。"""
    from decimal import Decimal
    from sqlalchemy import select

    from db.models import Invoice, JournalLine
    from db.session import session_scope
    from services.entry_service import list_entries
    from services.vat_filing_service import build_small_scale_vat_assist
    from services.vat_service import vat_amount_from_voucher_lines

    company_id = "c-inv-income-reversal"
    await _setup_company(company_id)

    blue_row = {
        "invoice_number": "INV-INC-BLUE",
        "invoice_date": "2026-10-14",
        "total_amount": "1800.00",
        "amount": "1800.00",
        "tax_amount": "17.82",
        "tax_rate": "1%",
        "seller_name": "默认账本",
        "buyer_name": "三亚甲公司",
        "direction": "income",
        "item_name": "商标代理服务",
    }
    red_row = {
        "invoice_number": "INV-INC-RED",
        "invoice_date": "2026-10-20",
        "total_amount": "-1800.00",
        "amount": "-1800.00",
        "tax_amount": "-17.82",
        "tax_rate": "1%",
        "seller_name": "默认账本",
        "buyer_name": "三亚甲公司",
        "direction": "income",
        "item_name": "商标代理服务",
    }

    blue_result = await import_invoices(
        company_id,
        "owner-1",
        [blue_row],
        classify=False,
    )
    assert blue_result["imported"] == 1
    assert blue_result["invoicesWritten"] == 1

    red_result = await import_invoices(
        company_id,
        "owner-1",
        [red_row],
        classify=False,
    )
    assert red_result["imported"] == 1
    assert red_result["invoicesWritten"] == 1

    async with session_scope() as session:
        red_inv = (
            await session.execute(
                select(Invoice).where(
                    Invoice.company_id == company_id,
                    Invoice.invoice_number == "INV-INC-RED",
                )
            )
        ).scalar_one()
        red_entry_id = red_inv.entry_id
        assert red_inv.partner_id
        assert red_inv.amount_excl_tax == Decimal("-1782.18")
        assert red_inv.tax_amount == Decimal("-17.82")
        assert red_inv.amount_incl_tax == Decimal("-1800.00")

        lines = (
            await session.execute(
                select(JournalLine).where(
                    JournalLine.company_id == company_id,
                    JournalLine.journal_entry_id == red_entry_id,
                )
            )
        ).scalars().all()
        debit_by_code = {line.account_code: line.amount for line in lines if line.direction == "debit"}
        credit_lines = [line for line in lines if line.direction == "credit"]
        assert debit_by_code == {"5001": Decimal("1782.18"), "2221026": Decimal("17.82")}
        assert len(credit_lines) == 1
        assert credit_lines[0].account_code == "1122"
        assert credit_lines[0].amount == Decimal("1800.00")
        assert (credit_lines[0].auxiliary or {}).get("partner_id") == red_inv.partner_id

    assert (await list_invoices(company_id))["total"] == 2
    summary = await invoice_summary(company_id)
    assert summary["totals"]["incomeAmount"] == "0.00"
    assert summary["totals"]["incomeTax"] == "0.00"

    entries = await list_entries("owner-1", company_id)
    vat_assist = build_small_scale_vat_assist(entries, "2026-10", "month")
    assert vat_assist["totalSales"] == Decimal("0.00")
    assert vat_assist["totalVatPayable"] == Decimal("0.00")
    assert sum((vat_amount_from_voucher_lines(e.get("voucherLines")) for e in entries), Decimal("0")) == Decimal("0.00")


@pytest.mark.asyncio
async def test_red_letter_income_without_explicit_tax_uses_company_vat_rate():
    """未带显式税额的红冲销项按公司征收率拆分：借 5001+2221026 / 贷 1122。"""
    from decimal import Decimal
    from sqlalchemy import select

    from db.models import Invoice, JournalLine
    from db.session import session_scope

    company_id = "c-inv-income-rev-notax"
    await _setup_company(company_id)

    result = await import_invoices(
        company_id,
        "owner-1",
        [
            {
                "invoice_number": "INV-INC-RED-NOTAX",
                "invoice_date": "2026-10-21",
                "total_amount": "-1010.00",
                "amount": "-1010.00",
                "tax_amount": "0",
                "seller_name": "默认账本",
                "buyer_name": "海口乙公司",
                "direction": "income",
                "item_name": "咨询服务",
            }
        ],
        classify=False,
    )
    assert result["imported"] == 1
    assert result["invoicesWritten"] == 1

    ledger = await list_invoices(company_id)
    assert ledger["total"] == 1
    inv_item = ledger["items"][0]
    assert inv_item["amountExclTax"] == "-1000.00"
    assert inv_item["taxAmount"] == "-10.00"
    assert inv_item["amountInclTax"] == "-1010.00"

    async with session_scope() as session:
        inv = (
            await session.execute(
                select(Invoice).where(Invoice.company_id == company_id)
            )
        ).scalar_one()
        lines = (
            await session.execute(
                select(JournalLine).where(
                    JournalLine.company_id == company_id,
                    JournalLine.journal_entry_id == inv.entry_id,
                )
            )
        ).scalars().all()
        debit_by_code = {line.account_code: line.amount for line in lines if line.direction == "debit"}
        credit_lines = [line for line in lines if line.direction == "credit"]
        assert debit_by_code == {"5001": Decimal("1000.00"), "2221026": Decimal("10.00")}
        assert [(line.account_code, line.amount) for line in credit_lines] == [("1122", Decimal("1010.00"))]


@pytest.mark.asyncio
async def test_imported_special_invoice_flows_into_vat_filing_special_sales():
    """导入带 invoice_type 的数电专票与普票后，序列化凭证与申报专票口径应准确识别。"""
    from decimal import Decimal
    from services.entry_service import list_entries
    from services.vat_filing_service import build_small_scale_vat_assist

    company_id = "c-inv-special-vat"
    await _setup_company(company_id)

    sp_res = await import_invoices(
        company_id,
        "owner-1",
        [
            {
                "invoice_number": "SP-IMPORT-01",
                "invoice_date": "2026-10-28",
                "total_amount": "5900.00",
                "amount": "5900.00",
                "tax_amount": "58.42",
                "tax_rate": "1%",
                "invoice_type": "数电发票（增值税专用发票）",
                "seller_name": "默认账本",
                "buyer_name": "海南甲公司",
                "direction": "income",
                "item_name": "咨询服务",
            }
        ],
        classify=False,
    )
    assert sp_res["imported"] == 1

    norm_res = await import_invoices(
        company_id,
        "owner-1",
        [
            {
                "invoice_number": "NORM-IMPORT-01",
                "invoice_date": "2026-10-29",
                "total_amount": "680.00",
                "amount": "680.00",
                "tax_amount": "6.73",
                "tax_rate": "1%",
                "invoice_type": "数电发票（普通发票）",
                "seller_name": "默认账本",
                "buyer_name": "海南乙公司",
                "direction": "income",
                "item_name": "商标代理服务",
            }
        ],
        classify=False,
    )
    assert norm_res["imported"] == 1

    entries = await list_entries("owner-1", company_id)
    by_no = {e.get("invoiceNumber"): e for e in entries}
    assert by_no["SP-IMPORT-01"]["invoiceType"] == "数电发票（增值税专用发票）"
    assert by_no["NORM-IMPORT-01"]["invoiceType"] == "数电发票（普通发票）"

    vat_assist = build_small_scale_vat_assist(entries, "2026-Q4", "quarter")
    assert vat_assist["specialInvoiceSales"] == Decimal("5841.58")
    assert vat_assist["totalVatPayable"] == Decimal("58.42")
    assert vat_assist["vatExemption"] == Decimal("6.73")


@pytest.mark.asyncio
async def test_invoice_title_uses_buyer_for_income_and_keeps_seller_for_expense():
    """销项发票默认标题用购方客户名，进项发票保持销方供应商名，预览改方向也可纠正。"""
    from services.entry_service import list_entries
    from services.invoice_service import parse_invoice_rows

    company_id = "c-inv-title-dir"
    await _setup_company(company_id)

    parsed = await parse_invoice_rows(
        [
            {
                "invoice_number": "INC-TITLE-1",
                "invoice_date": "2026-12-07",
                "total_amount": "1000.00",
                "seller_name": "自己公司",
                "buyer_name": "客户甲公司",
                "direction": "income",
            },
            {
                "invoice_number": "EXP-TITLE-1",
                "invoice_date": "2026-12-07",
                "total_amount": "500.00",
                "seller_name": "供应商乙公司",
                "buyer_name": "自己公司",
                "direction": "expense",
            },
        ],
        company_id=company_id,
    )
    assert parsed["valid"][0]["title"] == "发票-客户甲公司"
    assert parsed["valid"][1]["title"] == "发票-供应商乙公司"

    await import_invoices(
        company_id,
        "owner-1",
        [
            {
                "invoice_number": "INC-TITLE-1",
                "invoice_date": "2026-12-07",
                "total_amount": "1000.00",
                "amount": "1000.00",
                "seller_name": "自己公司",
                "buyer_name": "客户甲公司",
                "direction": "income",
                # 模拟预览从进项改成销项时仍带着旧默认标题
                "title": "发票-自己公司",
                "item_name": "技术服务",
            },
        ],
        classify=False,
    )
    await import_invoices(
        company_id,
        "owner-1",
        [
            {
                "invoice_number": "EXP-TITLE-1",
                "invoice_date": "2026-12-08",
                "total_amount": "500.00",
                "amount": "500.00",
                "seller_name": "供应商乙公司",
                "buyer_name": "自己公司",
                "direction": "expense",
                "item_name": "办公用品",
            },
        ],
        classify=False,
    )

    entries = await list_entries("owner-1", company_id)
    by_no = {e.get("invoiceNumber"): e for e in entries}
    assert by_no["INC-TITLE-1"]["title"] == "发票-客户甲公司"
    assert by_no["EXP-TITLE-1"]["title"] == "发票-供应商乙公司"


# ── 先付款、后收票：发票导入自动冲抵往来暂付款（第二期） ────────────────────

async def _seed_wanglai(
    company_id: str,
    entry_id: str,
    *,
    amount: str = "500.00",
    occur: str = "2026-05-20",
    direction: str = "expense",
    confirm: bool = False,
) -> None:
    """种一张往来暂付（expense：借 122199/贷 1002）或暂收（income：借 1002/贷 2241）凭证。"""
    from services.entry_service import save_entry

    if direction == "expense":
        voucher = {
            "debit": [{"accountCode": "122199", "accountName": "其他应收款-待收款项", "amount": amount}],
            "credit": [{"accountCode": "1002", "accountName": "银行存款", "amount": amount}],
        }
    else:
        voucher = {
            "debit": [{"accountCode": "1002", "accountName": "银行存款", "amount": amount}],
            "credit": [{"accountCode": "2241", "accountName": "其他应付款-其他", "amount": amount}],
        }
    await save_entry(
        {
            "id": entry_id,
            "title": f"往来暂付-{occur}",
            "category": "往来款",
            "amount": amount,
            "direction": direction,
            "occurDate": occur,
            "source": "bank_import",
            "voucherLines": voucher,
        },
        user_id="owner-1",
        company_id=company_id,
        trusted_voucher=True,
        confirm=confirm,
    )


def _offset_expense_row(invoice_number: str, *, amount="500.00", invoice_date="2026-06-05", seller="杭州乙网络科技有限公司"):
    return _expense_row(
        invoice_number=invoice_number,
        invoice_date=invoice_date,
        total_amount=amount,
        amount=amount,
        tax_amount="0",
        seller_name=seller,
        item_name="技术服务费",
    )


@pytest.mark.asyncio
async def test_expense_invoice_auto_offsets_prior_wanglai():
    """6 月费用票导入时命中 5 月等额往来暂付款 → 贷方直接 122199 对冲并双向标记。"""
    company_id = "c-inv-offset"
    await _setup_company(company_id)
    await _seed_wanglai(company_id, "wanglai-may", occur="2026-05-20")

    result = await import_invoices(
        company_id, "owner-1", [_offset_expense_row("INV-OFFSET-1")], classify=False
    )
    assert result["imported"] == 1
    assert len(result["offsets"]) == 1
    assert result["offsets"][0]["offsetEntryId"] == "wanglai-may"
    assert result["offsets"][0]["amount"] == "500.00"

    from sqlalchemy import select

    from db.models import JournalEntry, JournalLine
    from db.session import session_scope

    async with session_scope() as session:
        invoice_entry_id = result["entries"][0]["id"]
        inv_entry = await session.get(JournalEntry, invoice_entry_id)
        assert inv_entry.metadata_json.get("offsetFromEntryId") == "wanglai-may"
        credit_lines = (
            await session.execute(
                select(JournalLine).where(
                    JournalLine.journal_entry_id == invoice_entry_id,
                    JournalLine.direction == "credit",
                )
            )
        ).scalars().all()
        assert [line.account_code for line in credit_lines] == ["122199"]
        assert credit_lines[0].account_name == "其他应收款-待收款项"
        # 冲抵行的往来单位辅助（partner）自动挂上
        assert credit_lines[0].auxiliary.get("partner_name") == "杭州乙网络科技有限公司"
        # 暂付款被标记已冲抵
        wanglai = await session.get(JournalEntry, "wanglai-may")
        assert wanglai.metadata_json.get("linkedInvoiceEntryId") == invoice_entry_id


@pytest.mark.asyncio
async def test_wanglai_offset_not_reused_for_second_invoice():
    """同一笔暂付款不被二次冲抵：第二张同额发票回落 2241 挂账。"""
    company_id = "c-inv-offset-once"
    await _setup_company(company_id)
    await _seed_wanglai(company_id, "wanglai-once", occur="2026-05-20")

    first = await import_invoices(
        company_id, "owner-1", [_offset_expense_row("INV-OFFSET-A")], classify=False
    )
    second = await import_invoices(
        company_id, "owner-1", [_offset_expense_row("INV-OFFSET-B")], classify=False
    )
    assert first["imported"] == 1 and second["imported"] == 1
    assert len(first["offsets"]) == 1
    assert second["offsets"] == []

    from sqlalchemy import select

    from db.models import JournalLine
    from db.session import session_scope

    async with session_scope() as session:
        second_credit = (
            await session.execute(
                select(JournalLine).where(
                    JournalLine.journal_entry_id == second["entries"][0]["id"],
                    JournalLine.direction == "credit",
                )
            )
        ).scalars().all()
        assert [line.account_code for line in second_credit] == ["2241"]


@pytest.mark.asyncio
async def test_posted_wanglai_marked_via_projection():
    """已过账暂付款的冲抵标记走投影白名单（linkedInvoiceEntryId）。"""
    company_id = "c-inv-offset-posted"
    await _setup_company(company_id)
    await _seed_wanglai(company_id, "wanglai-posted", occur="2026-05-20", confirm=True)

    result = await import_invoices(
        company_id, "owner-1", [_offset_expense_row("INV-OFFSET-P")], classify=False
    )
    assert result["imported"] == 1 and len(result["offsets"]) == 1

    from sqlalchemy import select

    from db.models import LegacyEntryProjection
    from db.session import session_scope

    async with session_scope() as session:
        projection = (
            await session.execute(
                select(LegacyEntryProjection).where(LegacyEntryProjection.id == "wanglai-posted")
            )
        ).scalar_one()
        payload = json.loads(projection.payload) if isinstance(projection.payload, str) else projection.payload
        assert payload.get("linkedInvoiceEntryId") == result["entries"][0]["id"]


@pytest.mark.asyncio
async def test_income_invoice_offsets_prior_temp_receipt():
    """收入票对称：5 月往来暂收款（贷 2241）+ 6 月销售票 → 借方冲 2241。"""
    company_id = "c-inv-offset-income"
    await _setup_company(company_id)
    await _seed_wanglai(company_id, "wanglai-receipt", occur="2026-05-20", direction="income")

    row = {
        "invoice_number": "INV-OFFSET-I",
        "invoice_date": "2026-06-05",
        "total_amount": "500.00",
        "amount": "500.00",
        "tax_amount": "0",
        "buyer_name": "杭州丙贸易有限公司",
        "seller_name": "默认账本",
        "direction": "income",
        "item_name": "技术服务费",
        "category": "主营业务收入",
    }
    result = await import_invoices(company_id, "owner-1", [row], classify=False)
    assert result["imported"] == 1 and len(result["offsets"]) == 1

    from sqlalchemy import select

    from db.models import JournalLine
    from db.session import session_scope

    async with session_scope() as session:
        debit_lines = (
            await session.execute(
                select(JournalLine).where(
                    JournalLine.journal_entry_id == result["entries"][0]["id"],
                    JournalLine.direction == "debit",
                )
            )
        ).scalars().all()
        assert [line.account_code for line in debit_lines] == ["2241"]


def test_validate_invoice_voucher_offset_whitelist():
    """offset 白名单：冲抵模式放行 122199（费用贷）/2241（收入借），默认模式不变。"""
    from services.invoice_service import _validate_invoice_voucher

    expense_voucher = {
        "debit": [{"accountCode": "5602999", "accountName": "管理费用-其他", "amount": "500"}],
        "credit": [{"accountCode": "122199", "accountName": "其他应收款-待收款项", "amount": "500"}],
    }
    assert _validate_invoice_voucher("expense", expense_voucher, offset=True) == expense_voucher
    with pytest.raises(ValueError):
        _validate_invoice_voucher("expense", expense_voucher)

    income_voucher = {
        "debit": [{"accountCode": "2241", "accountName": "其他应付款-其他", "amount": "500"}],
        "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "500"}],
    }
    assert _validate_invoice_voucher("income", income_voucher, offset=True) == income_voucher
    with pytest.raises(ValueError):
        _validate_invoice_voucher("income", income_voucher)


# ── 导入时确认付款方：老板/员工垫付 → 2241 挂个人往来 ──────────────────────


async def _entry_and_payable_lines(entry_id: str):
    from sqlalchemy import select

    from db.models import JournalEntry, JournalLine
    from db.session import session_scope

    async with session_scope() as session:
        entry = await session.get(JournalEntry, entry_id)
        lines = (
            await session.execute(
                select(JournalLine).where(
                    JournalLine.journal_entry_id == entry_id,
                    JournalLine.account_code == "2241",
                )
            )
        ).scalars().all()
        return (
            dict(entry.metadata_json or {}),
            [dict(line.auxiliary or {}) for line in lines],
        )


@pytest.mark.asyncio
async def test_boss_paid_expense_invoice_links_shareholder_partner():
    """老板垫付导入：2241 的往来单位是股东（P-BOSS），不是票面供应商。"""
    from sqlalchemy import select

    from db.models import Partner
    from db.session import session_scope

    company_id = "c-inv-payer-boss"
    await _setup_company(company_id)

    result = await import_invoices(
        company_id,
        "owner-1",
        [_expense_row(invoice_number="INV-BOSS-1", payer="boss_personal")],
        classify=False,
    )
    assert result["imported"] == 1

    metadata, payables = await _entry_and_payable_lines(result["entries"][0]["id"])
    assert metadata["payer"] == "boss_personal"
    assert metadata["paymentStatus"] == "paid"
    assert len(payables) == 1
    assert payables[0]["partner_name"] == "股东"

    async with session_scope() as session:
        partner = await session.get(Partner, payables[0]["partner_id"])
        assert partner.code == "P-BOSS"
        assert partner.type == "person"


@pytest.mark.asyncio
async def test_employee_paid_expense_invoice_links_employee_partner():
    """员工垫付导入：2241 挂到该员工（带姓名的 employee_personal）。"""
    from sqlalchemy import select

    from db.models import Partner
    from db.session import session_scope

    company_id = "c-inv-payer-employee"
    await _setup_company(company_id)

    result = await import_invoices(
        company_id,
        "owner-1",
        [_expense_row(invoice_number="INV-EMP-1", payer="employee_personal:张三")],
        classify=False,
    )
    assert result["imported"] == 1

    metadata, payables = await _entry_and_payable_lines(result["entries"][0]["id"])
    assert metadata["payer"] == "employee_personal:张三"
    assert metadata["paymentStatus"] == "paid"
    assert payables[0]["partner_name"] == "张三"

    async with session_scope() as session:
        partner = await session.get(Partner, payables[0]["partner_id"])
        assert partner.type == "person"
        assert partner.code != "P-BOSS"


@pytest.mark.asyncio
async def test_company_account_invoice_keeps_supplier_partner():
    """公司账户付款（默认）：既有行为不变，2241 仍挂票面供应商，不建个人往来。"""
    from sqlalchemy import select

    from db.models import Partner
    from db.session import session_scope

    company_id = "c-inv-payer-company"
    await _setup_company(company_id)

    result = await import_invoices(
        company_id, "owner-1", [_expense_row(invoice_number="INV-CO-1")], classify=False
    )
    assert result["imported"] == 1

    metadata, payables = await _entry_and_payable_lines(result["entries"][0]["id"])
    assert metadata["payer"] == "company_account"
    assert "paymentStatus" not in metadata
    assert payables[0]["partner_name"] == "杭州甲科技有限公司"

    async with session_scope() as session:
        people = (
            await session.execute(
                select(Partner).where(
                    Partner.company_id == company_id, Partner.type == "person"
                )
            )
        ).scalars().all()
        assert people == []


@pytest.mark.asyncio
async def test_unpaid_invoice_keeps_supplier_partner_even_with_boss_payer():
    """未付款票：即使选了老板垫付，对手方仍是供应商，个人往来不抢位。"""
    from sqlalchemy import select

    from db.models import Partner
    from db.session import session_scope

    company_id = "c-inv-payer-unpaid"
    await _setup_company(company_id)

    result = await import_invoices(
        company_id,
        "owner-1",
        [_expense_row(
            invoice_number="INV-UNPAID-1",
            payer="boss_personal",
            paymentStatus="unpaid",
        )],
        classify=False,
    )
    assert result["imported"] == 1

    metadata, payables = await _entry_and_payable_lines(result["entries"][0]["id"])
    assert metadata["payer"] == "boss_personal"
    assert metadata["paymentStatus"] == "unpaid"
    assert payables[0]["partner_name"] == "杭州甲科技有限公司"

    async with session_scope() as session:
        people = (
            await session.execute(
                select(Partner).where(
                    Partner.company_id == company_id, Partner.type == "person"
                )
            )
        ).scalars().all()
        assert people == []


@pytest.mark.asyncio
async def test_tech_service_invoice_not_auto_archived():
    """普通供应商的技术服务费发票不再被"平台手续费"启发式误归档（DeepSeek 实测坑）；
    支付平台（财付通等）卖方的仍按底稿归档。"""
    company_id = "c-inv-techfee"
    await _setup_company(company_id)
    # 顺序导入（同批并发行有既有的 partner 建档竞态，与本用例无关）
    first = await import_invoices(
        company_id, "owner-1", [_expense_row(
            invoice_number="INV-TECH-1",
            seller_name="杭州深度求索人工智能基础技术研究有限公司",
            item_name="*生产生活服务*技术服务费",
        )], classify=False,
    )
    second = await import_invoices(
        company_id, "owner-1", [_expense_row(
            invoice_number="INV-TECH-2",
            seller_name="财付通支付科技有限公司",
            item_name="*信息技术服务*技术服务费",
        )], classify=False,
    )
    assert first["imported"] == 1 and second["imported"] == 1

    from sqlalchemy import select

    from db.models import JournalEntry
    from db.session import session_scope

    async with session_scope() as session:
        metas = {}
        for row in (await session.execute(select(JournalEntry).where(
            JournalEntry.company_id == company_id,
        ))).scalars().all():
            metas[row.metadata_json.get("invoiceNumber")] = row.metadata_json
    # 普通供应商技术服务票：不归档（进待办撮合池、可参与正常记账）
    assert metas["INV-TECH-1"].get("isArchiveOnly") in (None, False, "")
    # 支付平台卖方：仍自动归档为底稿
    assert metas["INV-TECH-2"].get("isArchiveOnly") is True


@pytest.mark.asyncio
async def test_link_invoice_to_expense_rebooks_payable_hang():
    """付款凭证借应付款（跨期"发票先到"形态）：关联核销不得红冲唯一费用记账，
    而是把发票挂账行 2241→2202 重订到付款对手科目，双方对冲平账。"""
    company_id = "c-inv-link-payable"
    await _setup_company(company_id)

    from services.entry_service import save_entry
    from services.todo_service import link_invoice_to_expense

    await save_entry(
        {
            "id": "inv-posted",
            "title": "发票-杭州深度求索人工智能基础技术研究有限公司",
            "category": "其他支出",
            "amount": "500.00",
            "direction": "expense",
            "occurDate": "2026-06-02",
            "source": "invoice_import",
            "invoiceNumber": "INV-LINK-1",
            "merchant": "杭州深度求索人工智能基础技术研究有限公司",
            "billingStatus": "has_invoice",
            "isArchiveOnly": True,
            "voucherLines": {
                "debit": [{"accountCode": "5602999", "accountName": "管理费用-其他", "amount": "500.00"}],
                "credit": [{
                    "accountCode": "2241", "accountName": "其他应付款", "amount": "500.00",
                    "auxiliary": {"partner_name": "杭州深度求索人工智能基础技术研究有限公司"},
                }],
            },
        },
        user_id="owner-1", company_id=company_id, trusted_voucher=True, confirm=True,
    )
    await save_entry(
        {
            "id": "pay-entry",
            "title": "支付杭州深度求索人工智能基础技术研究有限公司往来款",
            "category": "供应商付款",
            "amount": "500.00",
            "direction": "expense",
            "occurDate": "2026-05-31",
            "source": "bank_import",
            "billingStatus": "reconciled",
            "voucherLines": {
                "debit": [{"accountCode": "2202", "accountName": "应付账款", "amount": "500.00"}],
                "credit": [{"accountCode": "1002", "accountName": "银行存款", "amount": "500.00"}],
            },
        },
        user_id="owner-1", company_id=company_id, trusted_voucher=True, confirm=True,
    )

    result = await link_invoice_to_expense(
        "inv-posted", "pay-entry", user_id="owner-1", company_id=company_id,
    )
    assert result["status"] == "linked"
    new_voucher_id = result["linkedInvoiceVoucherId"]
    assert new_voucher_id and new_voucher_id != "inv-posted"

    from sqlalchemy import select

    from db.models import JournalEntry, JournalLine, LegacyEntryProjection
    from db.session import session_scope

    async with session_scope() as session:
        # 新发票凭证：费用借方行原样保留，贷方挂账重订为付款对手科目 2202，往来单位辅助沿用
        debit_lines = (await session.execute(select(JournalLine).where(
            JournalLine.journal_entry_id == new_voucher_id, JournalLine.direction == "debit",
        ))).scalars().all()
        credit_lines = (await session.execute(select(JournalLine).where(
            JournalLine.journal_entry_id == new_voucher_id, JournalLine.direction == "credit",
        ))).scalars().all()
        assert [(line.account_code, str(line.amount)) for line in debit_lines] == [("5602999", "500.00")]
        assert [(line.account_code, str(line.amount)) for line in credit_lines] == [("2202", "500.00")]
        assert credit_lines[0].auxiliary.get("partner_name") == "杭州深度求索人工智能基础技术研究有限公司"
        new_entry = await session.get(JournalEntry, new_voucher_id)
        assert new_entry.status == "posted"
        assert new_entry.metadata_json.get("invoiceNumber") == "INV-LINK-1"
        assert not new_entry.metadata_json.get("isArchiveOnly")

        # 原发票凭证已红冲并标归档
        old_entry = await session.get(JournalEntry, "inv-posted")
        assert old_entry.status == "reversed"

        # 付款凭证（银行关联不动）拿到发票元数据，指向重订后的活凭证
        pay_projection = await session.get(LegacyEntryProjection, "pay-entry")
        pay_payload = json.loads(pay_projection.payload) if isinstance(pay_projection.payload, str) else pay_projection.payload
        assert pay_payload.get("billingStatus") == "reconciled"
        assert pay_payload.get("invoiceTrackingStatus") == "has_invoice"
        assert pay_payload.get("linkedInvoiceEntryId") == new_voucher_id
        assert pay_payload.get("invoiceNumber") == "INV-LINK-1"


@pytest.mark.asyncio
async def test_classify_invoice_strips_own_company_name_and_uscc_before_llm(monkeypatch):
    """发票文本分类发往 LLM 前必须剥离我方真实企业名与统一社会信用代码。"""
    from services import invoice_service

    captured_prompts: list[str] = []

    def fake_chat(system_prompt, prompt, **kwargs):
        captured_prompts.append(prompt)
        return {"category": "办公费", "reason": "办公用品采购"}

    monkeypatch.setattr(invoice_service, "safe_chat_text_json", fake_chat)

    own_name = "芥子星辰（杭州）智能科技有限公司"
    own_uscc = "91330106MA2K8X9912"

    # 场景 1：进项票（我方为购买方）
    res_exp = await invoice_service.classify_invoice(
        {
            "seller_name": "杭州办公用品批发行",
            "buyer_name": own_name,
            "item_name": "定制特殊物料礼盒",
            "amount": "100.00",
            "total_amount": "100.00",
            "business_context": f"供 {own_name} 税号 {own_uscc} 日常使用",
        },
        company_name=own_name,
    )
    assert res_exp["direction"] == "expense"

    # 场景 2：销项票（我方为销售方）
    res_inc = await invoice_service.classify_invoice(
        {
            "seller_name": own_name,
            "buyer_name": "外部客户甲",
            "item_name": "定制项目开发交付款",
            "amount": "5000.00",
            "total_amount": "5000.00",
        },
        company_name=own_name,
    )
    assert res_inc["direction"] == "income"

    assert len(captured_prompts) == 2
    for prompt in captured_prompts:
        assert own_name not in prompt
        assert own_uscc not in prompt
        assert "我方企业" in prompt



async def test_list_invoices_with_attachments_exposes_verify_and_aggregates():
    """台账列表（附件聚合版）必须同源输出 verifyStatus 与附件计数字段（A3）。

    防的是：前端另起一套判断/前端没字段可用导致「原件」「查验」列无真相来源。
    """
    company_id = "c-ledger-agg"
    await _setup_company(company_id)
    await import_invoices(company_id, "owner-1", [_expense_row()], classify=False)

    listing = await list_invoices_with_attachments(company_id)
    item = listing["items"][0]
    assert item["verifyStatus"] == "unverified"
    assert item["verifiedAt"] == ""
    assert item["attachmentCount"] == 0
    assert item["hasOriginalXml"] is False


async def test_list_invoices_exposes_voucher_status_and_delete_draft_unparks_attachment():
    """台账列表同源透出 voucherStatus；删草稿同时删台账行并把原件退回暂存，已过账凭证不可删（A1/A3）。"""
    from core.errors import ENTRY_POSTED_IMMUTABLE, AccountingError
    from db.models import Attachment, Invoice
    from db.session import session_scope
    from services.accounting_core_service import delete_draft, post_journal

    company_id = "c-ledger-delete"
    await _setup_company(company_id)

    draft_res = await import_invoices(
        company_id, "owner-1", [_expense_row(invoice_number="INV-DEL-DRAFT")], classify=False
    )
    posted_res = await import_invoices(
        company_id, "owner-1", [_expense_row(invoice_number="INV-DEL-POSTED")], classify=False
    )
    draft_entry_id = draft_res["entries"][0]["id"]
    posted_entry_id = posted_res["entries"][0]["id"]

    async with session_scope() as session:
        await post_journal(
            session, posted_entry_id, company_id=company_id, user_id="owner-1", request_id="post-1"
        )

    listing = await list_invoices(company_id)
    by_number = {item["invoiceNumber"]: item for item in listing["items"]}
    assert by_number["INV-DEL-DRAFT"]["voucherStatus"] == "draft"
    assert by_number["INV-DEL-POSTED"]["voucherStatus"] == "posted"

    draft_invoice_id = by_number["INV-DEL-DRAFT"]["id"]
    async with session_scope() as session:
        session.add(
            Attachment(
                id="att-draft-1",
                company_id=company_id,
                invoice_id=draft_invoice_id,
                document_type="einvoice_xml",
                file_name="inv.xml",
                file_ext=".xml",
                size_bytes=128,
                content_sha256="a" * 64,
                stored_name="att-draft-1.xml",
                status="active",
                source="upload",
                created_by="owner-1",
            )
        )

    async with session_scope() as session:
        await delete_draft(
            session, draft_entry_id, company_id=company_id, user_id="owner-1", request_id="del-1"
        )

    async with session_scope() as session:
        assert await session.get(Invoice, draft_invoice_id) is None
        att = await session.get(Attachment, "att-draft-1")
        assert att is not None
        assert att.invoice_id is None

        with pytest.raises(AccountingError) as exc_info:
            await delete_draft(
                session, posted_entry_id, company_id=company_id, user_id="owner-1", request_id="del-2"
            )
        assert exc_info.value.code == ENTRY_POSTED_IMMUTABLE
        assert exc_info.value.status_code == 409

    after_listing = await list_invoices(company_id)
    assert [item["invoiceNumber"] for item in after_listing["items"]] == ["INV-DEL-POSTED"]


async def test_import_red_invoice_persists_structured_offset_metadata():
    """导入红字发票时在 metadata 写入 isRedInvoice 与 redOffsetInvoiceNumber 供对账/待办直接消费。"""
    from db.models import JournalEntry
    from db.session import session_scope

    company_id = "c-red-meta"
    await _setup_company(company_id)

    res = await import_invoices(
        company_id,
        "owner-1",
        [
            {
                "invoice_number": "26462000000773671216",
                "invoice_date": "2026-10-20",
                "total_amount": "-1800.00",
                "amount": "-1800.00",
                "tax_amount": "-17.82",
                "tax_rate": "1%",
                "seller_name": "默认账本",
                "buyer_name": "三亚甲公司",
                "direction": "income",
                "item_name": "商标代理服务",
                "remark": "被红冲蓝字数电发票号码：26462000000764570551 红字发票信息确认单编号：46010626101000511677",
            }
        ],
        classify=False,
    )
    assert res["imported"] == 1
    entry_id = res["entries"][0]["id"]
    async with session_scope() as session:
        entry = await session.get(JournalEntry, entry_id)
        assert entry is not None
        meta = entry.metadata_json or {}
        assert meta.get("isRedInvoice") is True
        assert meta.get("redOffsetInvoiceNumber") == "26462000000764570551"


@pytest.mark.asyncio
async def test_closed_period_invoice_parse_and_import_auto_backfills_and_blocks_cross_year(monkeypatch):
    """同年度已关账发票在 parse 标注提示并由 import 自动补记到开放期，跨年发票保持拦截。"""
    from datetime import date
    from sqlalchemy import select
    from db.models import AccountingPeriod, JournalEntry, PeriodBackfill
    from db.session import session_scope
    from services.invoice_service import parse_invoice_rows

    company_id = "c-inv-closed-backfill"
    await _setup_company(company_id)
    monkeypatch.setattr("services.period_resolution_service._current_month", lambda: date(2026, 12, 1))

    async with session_scope() as session:
        session.add(AccountingPeriod(company_id=company_id, period_start=date(2026, 9, 1), status="closed"))
        session.add(AccountingPeriod(company_id=company_id, period_start=date(2026, 10, 1), status="closed"))
        session.add(AccountingPeriod(company_id=company_id, period_start=date(2025, 12, 1), status="closed"))

    rows = [
        {
            "invoice_number": "INV-CLOSED-EXP-01",
            "invoice_date": "2026-10-16",
            "total_amount": "810.00",
            "tax_amount": "0",
            "seller_name": "杭州乙供应商",
            "buyer_name": "默认账本",
            "direction": "expense",
            "item_name": "办公用品",
            "category": "办公费",
        },
        {
            "invoice_number": "INV-CLOSED-INC-01",
            "invoice_date": "2026-09-20",
            "total_amount": "1010.00",
            "tax_amount": "10.00",
            "tax_rate": "1%",
            "seller_name": "默认账本",
            "buyer_name": "三亚甲客户",
            "direction": "income",
            "item_name": "咨询服务",
            "category": "主营业务收入",
        },
        {
            "invoice_number": "INV-CROSS-YEAR-01",
            "invoice_date": "2025-12-18",
            "total_amount": "500.00",
            "tax_amount": "0",
            "seller_name": "去年供应商",
            "buyer_name": "默认账本",
            "direction": "expense",
            "item_name": "办公用品",
            "category": "办公费",
        },
    ]

    parsed = await parse_invoice_rows(rows, company_id=company_id)
    assert parsed["closed_period_count"] == 2
    assert parsed["closed_period_income_count"] == 1
    assert parsed["closed_period_cross_quarter_income_count"] == 1
    assert parsed["closed_period_blocked_count"] == 1
    assert parsed["closed_period_from_months"] == ["2026-09", "2026-10"]
    assert parsed["closed_period_to_months"] == ["2026-11"]
    assert "销项发票" in parsed["closed_period_hint"]

    by_no = {r["invoice_number"]: r for r in parsed["valid"]}
    assert by_no["INV-CLOSED-EXP-01"]["is_closed_period"] is True
    assert by_no["INV-CLOSED-EXP-01"]["backfill_target_period"] == "2026-11"
    assert by_no["INV-CLOSED-EXP-01"]["closed_period_blocked"] is False
    assert by_no["INV-CLOSED-INC-01"]["backfill_cross_quarter"] is True
    assert by_no["INV-CROSS-YEAR-01"]["closed_period_blocked"] is True
    assert by_no["INV-CROSS-YEAR-01"]["backfill_cross_year"] is True

    imported = await import_invoices(company_id, "owner-1", rows, classify=False)
    assert imported["imported"] == 2
    assert imported["closed_period_backfilled"] == 2
    assert imported["closed_period_income_backfilled"] == 1
    assert imported["closed_period_cross_quarter_income"] == 1
    assert imported["closed_period_from_months"] == ["2026-09", "2026-10"]
    assert imported["closed_period_to_months"] == ["2026-11"]

    entry_by_title = {e["title"]: e for e in imported["entries"]}
    cross_year_res = entry_by_title["发票-去年供应商"]
    assert cross_year_res["success"] is False
    assert cross_year_res["errorCode"] == "BACKFILL_CROSS_YEAR"

    async with session_scope() as session:
        entries = (
            await session.execute(
                select(JournalEntry).where(JournalEntry.company_id == company_id)
            )
        ).scalars().all()
        assert len(entries) == 2
        assert all(e.period_start == date(2026, 11, 1) for e in entries)
        assert {e.occurred_on for e in entries} == {date(2026, 10, 16), date(2026, 9, 20)}

        ledgers = (
            await session.execute(
                select(PeriodBackfill).where(PeriodBackfill.company_id == company_id)
            )
        ).scalars().all()
        assert len(ledgers) == 2
        assert all(row.posting_period == date(2026, 11, 1) and row.status == "active" for row in ledgers)


@pytest.mark.asyncio
async def test_invoice_reserves_deduction_status_and_certified_period_defaults():
    """发票台账默认预埋 deductionStatus=not_applicable 与 certifiedPeriod=''，为一般纳税人预留。"""
    from services.invoice_ledger_service import list_invoices, record_invoices_bulk

    company_id = "c-inv-deduction-reserve"
    written = await record_invoices_bulk(
        company_id,
        [
            (
                None,
                {
                    "direction": "expense",
                    "invoiceNumber": "26519999000011112222",
                    "invoice_type": "电子普通发票",
                    "invoice_date": "2026-11-15",
                    "seller_name": "杭州测试供应商有限公司",
                    "amount": "106.00",
                    "tax_amount": "6.00",
                    "amountExcludingTax": "100.00",
                    "tax_rate": "6%",
                },
                None,
            )
        ],
    )
    assert written == 1
    result = await list_invoices(company_id, page=1, page_size=10)
    assert result["total"] == 1
    item = result["items"][0]
    assert item["deductionStatus"] == "not_applicable"
    assert item["certifiedPeriod"] == ""

