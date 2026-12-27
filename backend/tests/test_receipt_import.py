# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""Tests for 「其他入账凭证 (图片/PDF)」 upload, strict VAT invoice rejection, CIT deductibility & data isolation."""
from __future__ import annotations

import io
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import fitz
import pytest
from PIL import Image

os.environ["ACCOUNTING_TEST_MODE"] = "1"

from core.errors import AccountingError
from services import (
    attachment_storage_service,
    bank_service,
    bank_settlement_service,
    cit_adjustment_service,
    invoice_ledger_service,
    receipt_import_service,
    tax_rules,
    todo_service,
)
from services.account_service import create_company


def _make_png_bytes(color=(240, 240, 240)) -> bytes:
    img = Image.new("RGB", (320, 200), color=color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_pdf_bytes(text: str) -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    # Use a built-in CJK-capable font or insert text safely via helv/china-s
    page.insert_text((50, 80), text, fontname="china-s", fontsize=14)
    data = doc.tobytes()
    doc.close()
    return data


@pytest.fixture(autouse=True)
def _stub_receipt_classify_llm(monkeypatch):
    """默认阻断真实外网 LLM 调用：未显式覆盖时让 classify_invoice 走兜底分支。"""
    from services import invoice_service

    monkeypatch.setattr(
        invoice_service,
        "safe_chat_text_json",
        lambda *_args, **_kwargs: {
            "direction": "expense",
            "category": "其他支出",
            "reason": "test fallback",
        },
    )


@pytest.fixture
async def company_ctx(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "test_receipt_import.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("ACCOUNTING_TEST_MODE", "1")
    monkeypatch.setattr(attachment_storage_service, "ATTACHMENTS_DIR", tmp_path / "attachments")
    monkeypatch.setattr(receipt_import_service, "ATTACHMENTS_DIR", tmp_path / "attachments")

    from db.session import dispose_engine, get_engine
    from db.base import Base
    import db.models  # noqa: F401

    await dispose_engine()
    async with get_engine().begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    user_id = "user-test-receipt"
    company = await create_company(
        user_id=user_id,
        name="杭州测试科技有限公司",
        extra={"taxId": "91330100MA2TEST001"},
    )
    yield user_id, company["company_id"]
    await dispose_engine()


@pytest.mark.asyncio
async def test_vat_invoice_pdf_hard_rejected_without_vlm(company_ctx):
    user_id, company_id = company_ctx
    vat_pdf = _make_pdf_bytes("电子发票（普通发票） 全国统一发票监制章 价税合计 1000.00")

    with patch("services.receipt_import_service.chat_vision_json") as mock_vlm:
        res = await receipt_import_service.preview_receipt_files(
            company_id,
            user_id,
            [{"file_name": "vat_invoice.pdf", "payload": vat_pdf}],
        )
        mock_vlm.assert_not_called()

    assert res["total"] == 1
    assert res["validCount"] == 0
    assert res["rejectedCount"] == 1
    assert res["vatRejectedCount"] == 1
    item = res["items"][0]
    assert item["rejected"] is True
    assert item["rejectCode"] == "VAT_INVOICE_NOT_ALLOWED"
    assert "不支持单张上传" in item["rejectReason"]
    assert not item.get("stagingToken")


@pytest.mark.asyncio
async def test_vat_invoice_image_hard_rejected_by_vlm(company_ctx):
    user_id, company_id = company_ctx
    png_bytes = _make_png_bytes((255, 250, 240))

    with patch(
        "services.receipt_import_service.chat_vision_json",
        return_value={
            "documentKind": "vat_invoice",
            "documentKindLabel": "增值税普通发票",
            "amount": 500,
        },
    ):
        res = await receipt_import_service.preview_receipt_files(
            company_id,
            user_id,
            [{"file_name": "fp.png", "payload": png_bytes}],
        )

    assert res["vatRejectedCount"] == 1
    assert res["validCount"] == 0
    item = res["items"][0]
    assert item["rejected"] is True
    assert item["rejectCode"] == "VAT_INVOICE_NOT_ALLOWED"
    assert not item.get("stagingToken")


@pytest.mark.asyncio
async def test_confirm_rejects_vat_invoice_directly(company_ctx):
    user_id, company_id = company_ctx
    with pytest.raises(AccountingError) as exc_info:
        await receipt_import_service.confirm_receipt_import(
            company_id,
            user_id,
            [
                {
                    "fileName": "fp.pdf",
                    "documentKind": "vat_invoice",
                    "amount": 1000,
                    "occurDate": "2026-09-29",
                    "category": "办公费",
                    "title": "测试发票",
                }
            ],
        )
    assert exc_info.value.code == "VAT_INVOICE_NOT_ALLOWED"
    assert exc_info.value.status_code == 422


@pytest.mark.asyncio
async def test_fiscal_receipt_end_to_end_and_invoice_isolation(company_ctx):
    user_id, company_id = company_ctx
    png_bytes = _make_png_bytes((235, 245, 255))

    mock_vlm_output = {
        "documentKind": "fiscal_receipt",
        "documentKindLabel": "财政非税票据",
        "receiptCode": "00010126",
        "receiptNumber": "0038997860",
        "checkCode": "N7UXWT",
        "payerName": "海口中旗红知识产权代理有限公司",
        "payeeName": "国家知识产权局商标局",
        "itemName": "受理商标注册费",
        "amount": 2700.00,
        "currency": "CNY",
        "date": "2026-09-29",
        "suggestedCategory": "办公费",
        "title": "商标局-受理商标注册费",
        "confidence": 0.98,
        "explanation": "中央非税收入统一票据（电子），财政部监制",
    }

    with patch("services.receipt_import_service.chat_vision_json", return_value=mock_vlm_output):
        preview = await receipt_import_service.preview_receipt_files(
            company_id,
            user_id,
            [{"file_name": "trademark_fee.png", "payload": png_bytes}],
        )

    assert preview["validCount"] == 1
    assert preview["rejectedCount"] == 0
    item = preview["items"][0]
    assert item["documentKind"] == "fiscal_receipt"
    assert item["billingStatus"] == "has_receipt"
    assert item["citDeductible"] is True
    assert item["category"] == "其他支出"
    assert item["categorySource"] == "fallback"
    assert item["stagingToken"]
    assert any("交款人抬头" in w for w in item["warnings"])

    confirm_payload = {k: v for k, v in item.items() if k != "category"}
    confirm_res = await receipt_import_service.confirm_receipt_import(
        company_id,
        user_id,
        [confirm_payload],
    )
    assert confirm_res["imported"] == 1
    assert confirm_res["errors"] == []

    saved = confirm_res["entries"][0]
    assert saved["source"] == "receipt_import"
    assert saved["documentKind"] == "fiscal_receipt"
    assert saved["billingStatus"] == "has_receipt"
    assert saved["taxDeductible"] is True
    assert saved["isPendingInvoice"] is True
    assert saved["category"] == "其他支出"
    assert saved["categorySource"] == "fallback"
    assert "待第二步确认分类" in saved["categoryReason"]
    assert bank_service._is_fallback_invoice_entry(saved) is True
    assert saved["receiptCode"] == "00010126"
    assert saved["receiptNumber"] == "0038997860"
    assert saved["checkCode"] == "N7UXWT"
    assert not saved.get("invoiceNumber")

    # Credit line is 2241 pending payable
    credit_codes = [line["accountCode"] for line in saved["voucherLines"]["credit"]]
    assert "2241" in credit_codes

    # Original file attached to journal_entry_id
    assert saved["attachment"] is not None
    assert saved["attachment"]["journalEntryId"] == saved["id"]
    assert saved["attachment"]["documentType"] == "fiscal_receipt"

    # Staging cleaned up
    assert receipt_import_service._load_staged_file(company_id, item["stagingToken"]) is None

    # Invoices ledger isolation: backfill must NOT pull receipt_import into invoices table
    await invoice_ledger_service.backfill_invoices(company_id, force=True)
    inv_list = await invoice_ledger_service.list_invoices(company_id)
    assert inv_list["total"] == 0

    # Bank matching, settlement & todo integration
    assert bank_settlement_service._pending_payment_kind(saved) == "expense"
    assert bank_service.entry_seller_name(saved) == "国家知识产权局商标局"
    todos = todo_service._derive_entry_todos([saved])
    rule_ids = {t["meta"]["ruleId"] for t in todos}
    assert "invoice_unpaid" in rule_ids
    assert "missing_document" not in rule_ids


def test_cit_deductibility_matrix_for_receipt_kinds():
    # Compliant non-VAT receipts: deductible, no A105000-30 add-back
    for kind in ("fiscal_receipt", "tax_payment_cert", "foreign_invoice"):
        assert tax_rules.is_tax_deductible("办公费", "expense", "has_receipt", False, document_kind=kind) is True
        assert cit_adjustment_service._missing_document({
            "direction": "expense",
            "billingStatus": "has_receipt",
            "documentKind": kind,
        }) is False
        # 银行对账覆盖 billingStatus 后，合规财政/境外票据仍不是缺票
        assert cit_adjustment_service._missing_document({
            "direction": "expense",
            "source": "receipt_import",
            "billingStatus": "reconciled",
            "documentKind": kind,
        }) is False

    # Informal receipt / payment screenshot: NOT deductible, triggers A105000-30 add-back
    assert tax_rules.is_tax_deductible("办公费", "expense", "no_invoice", False, document_kind="informal_receipt") is False
    assert cit_adjustment_service._missing_document({
        "direction": "expense",
        "billingStatus": "no_invoice",
        "documentKind": "informal_receipt",
    }) is True
    # Even if billingStatus were somehow reconciled later, informal_receipt still triggers add-back
    assert cit_adjustment_service._missing_document({
        "direction": "expense",
        "billingStatus": "reconciled",
        "documentKind": "informal_receipt",
    }) is True


@pytest.mark.asyncio
async def test_bank_mark_reconciled_preserves_invoice_tracking_status():
    """银行确认配对辅助函数写 reconciled 时同步保留原 has_receipt/has_invoice 结论。"""
    from services.bank_service import _mark_entry_reconciled

    calls = []

    class _FakeConn:
        async def execute(self, sql, params):
            calls.append((sql, params))

    await _mark_entry_reconciled(
        _FakeConn(),
        company_id="c1",
        entry_id="e1",
        payload={
            "source": "receipt_import",
            "documentKind": "fiscal_receipt",
            "billingStatus": "has_receipt",
        },
        payment_date="2026-10-20",
    )
    assert len(calls) == 1
    sql, params = calls[0]
    assert "'$.invoiceTrackingStatus'" in sql
    assert params == ("has_receipt", "2026-10-20", "c1", "e1")


@pytest.mark.asyncio
async def test_pre_start_date_receipt_warns_and_backfills_without_blocking(company_ctx):
    user_id, company_id = company_ctx
    from db.models import Company
    from db.session import session_scope

    # 设置账套启用日期为 2026-10-01，模拟导入 2026-09-29 的商标非税票据
    async with session_scope() as session:
        company = await session.get(Company, company_id)
        assert company is not None
        payload = dict(company.payload or {})
        payload["startDate"] = "2026-10-01"
        company.payload = payload

    png_bytes = _make_png_bytes((230, 240, 250))
    mock_vlm_output = {
        "documentKind": "fiscal_receipt",
        "documentKindLabel": "财政非税票据",
        "receiptCode": "00010126",
        "receiptNumber": "0038997860",
        "checkCode": "N7UXWT",
        "payerName": "海口中旗红知识产权代理有限公司",
        "payeeName": "国家知识产权局商标局",
        "itemName": "受理商标注册费",
        "amount": 2700.00,
        "currency": "CNY",
        "date": "2026-09-29",
        "suggestedCategory": "办公费",
        "title": "商标局-受理商标注册费",
        "confidence": 0.98,
        "explanation": "中央非税收入统一票据（电子）",
    }

    with patch("services.receipt_import_service.chat_vision_json", return_value=mock_vlm_output):
        preview = await receipt_import_service.preview_receipt_files(
            company_id,
            user_id,
            [{"file_name": "trademark_pre_start.png", "payload": png_bytes}],
        )

    assert preview["validCount"] == 1
    assert preview["rejectedCount"] == 0
    item = preview["items"][0]
    assert item["rejected"] is False
    assert item["isPreOpening"] is True
    assert item["cutoffDate"] == "2026-10-01"
    assert item["backfillDate"] == "2026-10-01"
    assert item["cutoffKind"] == "start_date"
    assert any("2026-09-29" in w and "2026-10-01" in w for w in item["warnings"])

    confirm_res = await receipt_import_service.confirm_receipt_import(
        company_id,
        user_id,
        [item],
    )
    assert confirm_res["imported"] == 1
    assert confirm_res["errors"] == []
    assert confirm_res["backfilledCount"] == 1
    assert len(confirm_res["warnings"]) == 1

    saved = confirm_res["entries"][0]
    assert saved["occurDate"] == "2026-10-01"
    assert saved["receiptDate"] == "2026-09-29"
    assert saved["backfillPriorPeriod"] is True
    assert saved["title"].startswith("[补记前期未入账] ")
    assert "原单据日期 2026-09-29" in saved["remark"]


@pytest.mark.asyncio
async def test_payer_name_one_char_ocr_typo_does_not_warn(company_ctx):
    user_id, _ = company_ctx
    ip_company = await create_company(
        user_id=user_id,
        name="海口中旗红知识产权代理有限公司",
        extra={"taxId": "91460100MA5TEST002"},
    )
    ip_company_id = ip_company["company_id"]
    png_bytes = _make_png_bytes((225, 235, 245))

    mock_vlm_output = {
        "documentKind": "fiscal_receipt",
        "documentKindLabel": "财政非税票据",
        "receiptCode": "00010126",
        "receiptNumber": "0038997861",
        "payerName": "海口巾旗红知识产权代理有限公司",
        "payeeName": "国家知识产权局商标局",
        "itemName": "受理商标注册费",
        "amount": 2700.00,
        "currency": "CNY",
        "date": "2026-10-15",
        "title": "商标局-受理商标注册费",
        "confidence": 0.96,
    }

    with patch("services.receipt_import_service.chat_vision_json", return_value=mock_vlm_output):
        preview = await receipt_import_service.preview_receipt_files(
            ip_company_id,
            user_id,
            [{"file_name": "trademark_ocr_typo.png", "payload": png_bytes}],
        )

    item = preview["items"][0]
    assert item["rejected"] is False
    assert not any("交款人抬头" in w for w in item["warnings"])
    assert receipt_import_service._is_similar_company_name(
        receipt_import_service._normalize_text("海口巾旗红知识产权代理有限公司"),
        receipt_import_service._normalize_text("海口中旗红知识产权代理有限公司"),
    ) is True
    assert receipt_import_service._is_similar_company_name(
        receipt_import_service._normalize_text("海口中旗红知识产权服务有限公司"),
        receipt_import_service._normalize_text("海口中旗红知识产权代理有限公司"),
    ) is False


@pytest.mark.asyncio
async def test_closed_period_receipt_warns_and_auto_backfills_preserving_date(company_ctx, monkeypatch):
    from datetime import date
    from sqlalchemy import select
    from db.models import AccountingPeriod, Attachment, PeriodBackfill
    from db.session import session_scope

    user_id, company_id = company_ctx
    monkeypatch.setattr("services.period_resolution_service._current_month", lambda: date(2026, 12, 1))

    async with session_scope() as session:
        session.add(
            AccountingPeriod(
                company_id=company_id,
                period_start=date(2026, 10, 1),
                status="closed",
            )
        )

    png_bytes = _make_png_bytes((210, 220, 230))
    mock_vlm_output = {
        "documentKind": "fiscal_receipt",
        "documentKindLabel": "财政非税票据",
        "receiptCode": "00010126",
        "receiptNumber": "0039083610",
        "checkCode": "ABC123",
        "payerName": "默认账本",
        "payeeName": "国家知识产权局商标局",
        "itemName": "受理商标注册费",
        "amount": 810.00,
        "currency": "CNY",
        "date": "2026-10-16",
        "suggestedCategory": "办公费",
        "title": "商标局-受理商标注册费",
        "confidence": 0.99,
    }

    with patch("services.receipt_import_service.chat_vision_json", return_value=mock_vlm_output):
        preview = await receipt_import_service.preview_receipt_files(
            company_id,
            user_id,
            [{"file_name": "trademark_closed_period.png", "payload": png_bytes}],
        )

    assert preview["validCount"] == 1
    item = preview["items"][0]
    assert item["rejected"] is False
    assert item["isClosedPeriod"] is True
    assert item["closedPeriod"] == "2026-10"
    assert item["backfillTargetPeriod"] == "2026-11"
    assert item["closedPeriodBlocked"] is False
    assert any("2026-10" in w and "2026-11" in w for w in item["warnings"])

    confirm_res = await receipt_import_service.confirm_receipt_import(company_id, user_id, [item])
    assert confirm_res["imported"] == 1
    assert confirm_res["errors"] == []
    assert confirm_res["closedPeriodBackfilledCount"] == 1
    assert confirm_res["closedPeriodFromMonths"] == ["2026-10"]
    assert confirm_res["closedPeriodToMonths"] == ["2026-11"]

    saved = confirm_res["entries"][0]
    assert saved["occurDate"] == "2026-10-16"
    assert saved["period"] == "2026-11"
    assert saved["isBackfill"] is True
    assert saved["backfillFromPeriod"] == "2026-10"
    assert saved["title"].startswith("补记2026-10｜")

    async with session_scope() as session:
        ledger = (
            await session.execute(
                select(PeriodBackfill).where(
                    PeriodBackfill.company_id == company_id,
                    PeriodBackfill.journal_entry_id == saved["id"],
                )
            )
        ).scalar_one()
        assert ledger.status == "active"
        assert ledger.original_period == date(2026, 10, 1)
        assert ledger.posting_period == date(2026, 11, 1)

        attachment = (
            await session.execute(
                select(Attachment).where(
                    Attachment.company_id == company_id,
                    Attachment.journal_entry_id == saved["id"],
                )
            )
        ).scalar_one()
        assert attachment.period == "2026-11"


@pytest.mark.asyncio
async def test_cross_year_closed_period_receipt_blocked(company_ctx, monkeypatch):
    from datetime import date
    from db.models import AccountingPeriod
    from db.session import session_scope

    user_id, company_id = company_ctx
    monkeypatch.setattr("services.period_resolution_service._current_month", lambda: date(2026, 2, 1))

    async with session_scope() as session:
        session.add(
            AccountingPeriod(
                company_id=company_id,
                period_start=date(2025, 12, 1),
                status="closed",
            )
        )

    png_bytes = _make_png_bytes((200, 210, 220))
    mock_vlm_output = {
        "documentKind": "fiscal_receipt",
        "documentKindLabel": "财政非税票据",
        "receiptCode": "00010125",
        "receiptNumber": "0039083611",
        "payerName": "默认账本",
        "payeeName": "国家知识产权局商标局",
        "itemName": "受理商标注册费",
        "amount": 500.00,
        "currency": "CNY",
        "date": "2025-12-18",
        "title": "商标局-跨年票据",
        "confidence": 0.95,
    }

    with patch("services.receipt_import_service.chat_vision_json", return_value=mock_vlm_output):
        preview = await receipt_import_service.preview_receipt_files(
            company_id,
            user_id,
            [{"file_name": "trademark_cross_year.png", "payload": png_bytes}],
        )

    item = preview["items"][0]
    assert item["isClosedPeriod"] is True
    assert item["crossYear"] is True
    assert item["closedPeriodBlocked"] is True
    assert "跨年" in item["closedPeriodBlockReason"]

    confirm_res = await receipt_import_service.confirm_receipt_import(company_id, user_id, [item])
    assert confirm_res["imported"] == 0
    assert len(confirm_res["errors"]) == 1
    assert confirm_res["errors"][0]["errorCode"] == "BACKFILL_CROSS_YEAR"


@pytest.mark.asyncio
async def test_list_receipt_imports_filters_aggregates_summary_and_attachments(company_ctx, monkeypatch):
    from datetime import date
    from db.models import AccountingPeriod
    from db.session import session_scope
    from services.invoice_service import import_invoices

    user_id, company_id = company_ctx
    monkeypatch.setattr("services.period_resolution_service._current_month", lambda: date(2026, 12, 1))

    async with session_scope() as session:
        session.add(
            AccountingPeriod(company_id=company_id, period_start=date(2026, 10, 1), status="closed")
        )

    # 1) 写入一张普通增值税发票，确认不会被其他票据列表混入
    await import_invoices(
        company_id,
        user_id,
        [
            {
                "invoice_number": "INV-ISOLATION-01",
                "invoice_date": "2026-11-05",
                "total_amount": "999.00",
                "tax_amount": "0",
                "seller_name": "隔离测试供应商",
                "buyer_name": "默认账本",
                "direction": "expense",
                "item_name": "办公用品",
                "category": "办公费",
            }
        ],
        classify=False,
    )

    # 2) 导入 1 张跨期补记的财政非税票据（原 2026-10 补记至 2026-11，合规扣除）
    #    和 1 张 2026-11 普通收据（汇算调增）
    fiscal_png = _make_png_bytes((205, 215, 225))
    receipt_png = _make_png_bytes((195, 205, 215))
    fiscal_data_url, _ = receipt_import_service._render_to_data_url("png", fiscal_png)
    receipt_data_url, _ = receipt_import_service._render_to_data_url("png", receipt_png)
    fiscal_result = {
        "documentKind": "fiscal_receipt",
        "documentKindLabel": "财政非税票据",
        "receiptCode": "00010126",
        "receiptNumber": "0039083699",
        "payerName": "默认账本",
        "payeeName": "国家知识产权局商标局",
        "itemName": "受理商标注册费",
        "amount": 810.00,
        "currency": "CNY",
        "date": "2026-10-16",
        "title": "商标局-受理商标注册费",
        "confidence": 0.98,
    }
    receipt_result = {
        "documentKind": "informal_receipt",
        "documentKindLabel": "普通收据/支付截图",
        "payerName": "默认账本",
        "payeeName": "楼下打印店",
        "itemName": "装订费",
        "amount": 190.00,
        "currency": "CNY",
        "date": "2026-11-08",
        "title": "打印店-装订费",
        "confidence": 0.90,
    }

    def _fake_vision(_prompt: str, data_url: str, **_kwargs):
        # 预览并发识别多个文件（asyncio.gather + to_thread），调用顺序不保证与文件
        # 顺序一致；按文件内容（data URL）返回结果，避免依赖调用顺序的偶发失败。
        if data_url == fiscal_data_url:
            return fiscal_result
        if data_url == receipt_data_url:
            return receipt_result
        raise AssertionError(f"unexpected receipt image: {data_url[:32]}")

    with patch(
        "services.receipt_import_service.chat_vision_json",
        side_effect=_fake_vision,
    ):
        preview = await receipt_import_service.preview_receipt_files(
            company_id,
            user_id,
            [
                {"file_name": "fiscal_202610.png", "payload": fiscal_png},
                {"file_name": "receipt_202611.png", "payload": receipt_png},
            ],
        )

    assert preview["validCount"] == 2
    confirm_res = await receipt_import_service.confirm_receipt_import(
        company_id, user_id, preview["items"]
    )
    assert confirm_res["imported"] == 2

    res = await receipt_import_service.list_receipt_imports(
        company_id, month_from="2026-11", month_to="2026-11"
    )
    assert res["total"] == 2
    assert res["summary"] == {
        "totalCount": 2,
        "totalAmount": "1000.00",
        "deductibleCount": 1,
        "deductibleAmount": "810.00",
        "nonDeductibleCount": 1,
        "nonDeductibleAmount": "190.00",
    }
    by_kind = {item["documentKind"]: item for item in res["items"]}
    assert set(by_kind.keys()) == {"fiscal_receipt", "informal_receipt"}
    assert by_kind["fiscal_receipt"]["isBackfill"] is True
    assert by_kind["fiscal_receipt"]["period"] == "2026-11"
    assert by_kind["fiscal_receipt"]["occurDate"] == "2026-10-16"
    assert by_kind["fiscal_receipt"]["citDeductible"] is True
    assert len(by_kind["fiscal_receipt"]["attachments"]) == 1
    assert by_kind["fiscal_receipt"]["attachments"][0]["fileName"] == "fiscal_202610.png"
    assert by_kind["informal_receipt"]["citDeductible"] is False

    # 类型与关键字过滤
    only_fiscal = await receipt_import_service.list_receipt_imports(
        company_id, month_from="2026-11", month_to="2026-11", document_kind="fiscal_receipt"
    )
    assert only_fiscal["total"] == 1
    assert only_fiscal["items"][0]["receiptNumber"] == "0039083699"

    by_kw = await receipt_import_service.list_receipt_imports(
        company_id, month_from="2026-11", month_to="2026-11", keyword="打印店"
    )
    assert by_kw["total"] == 1
    assert by_kw["items"][0]["merchant"] == "楼下打印店"


@pytest.mark.asyncio
async def test_confirm_receipt_import_classifies_trademark_official_fee_to_cost_with_industry_template(
    company_ctx, monkeypatch
):
    """知识产权公司上传商标局注册官费非税票据，确认导入时应带行业口诀自动归入主营业务成本（5401003）。"""
    from services import invoice_service

    user_id, _ = company_ctx
    ip_company = await create_company(
        user_id=user_id,
        name="海口中旗红知识产权有限公司",
        extra={"taxId": "91460100MA5IP00001", "industryCode": "ind___12_02"},
    )
    ip_company_id = ip_company["company_id"]

    captured_prompts: list[str] = []

    def fake_llm(_system_prompt: str, user_prompt: str, **_kwargs):
        captured_prompts.append(user_prompt)
        return {
            "direction": "expense",
            "category": "主营业务成本",
            "reason": "知产代理公司代缴商标注册官费属于主营业务成本",
        }

    monkeypatch.setattr(invoice_service, "safe_chat_text_json", fake_llm)

    items = [
        {
            "fileName": "trademark_fee_1.png",
            "documentKind": "fiscal_receipt",
            "receiptCode": "00010126",
            "receiptNumber": "0038998001",
            "payerName": "海口中旗红知识产权有限公司",
            "payeeName": "国家知识产权局商标局",
            "itemName": "受理商标注册费",
            "amount": "1890.00",
            "currency": "CNY",
            "occurDate": "2026-10-20",
            "title": "商标局-受理商标注册费",
        },
        {
            "fileName": "trademark_fee_2.png",
            "documentKind": "fiscal_receipt",
            "receiptCode": "00010126",
            "receiptNumber": "0038998002",
            "payerName": "海口中旗红知识产权有限公司",
            "payeeName": "国家知识产权局商标局",
            "itemName": "受理商标注册费",
            "amount": "1890.00",
            "currency": "CNY",
            "occurDate": "2026-10-20",
            "title": "商标局-受理商标注册费",
        },
    ]

    res = await receipt_import_service.confirm_receipt_import(ip_company_id, user_id, items)
    assert res["imported"] == 2
    assert res["errors"] == []

    # 同批同票据特征去重：只调用 1 次 LLM
    assert len(captured_prompts) == 1
    assert "商务服务业" in captured_prompts[0]
    assert "注册官费" in captured_prompts[0]
    assert "主营业务成本" in captured_prompts[0]

    for saved in res["entries"]:
        assert saved["category"] == "主营业务成本"
        assert saved["categorySource"] == "llm"
        assert bank_service._is_fallback_invoice_entry(saved) is False
        debit_codes = [line["accountCode"] for line in saved["voucherLines"]["debit"]]
        debit_names = [line["accountName"] for line in saved["voucherLines"]["debit"]]
        credit_codes = [line["accountCode"] for line in saved["voucherLines"]["credit"]]
        assert debit_codes == ["5401003"]
        assert debit_names == ["主营业务成本-服务交付"]
        assert "2241" in credit_codes


def _make_multipage_pdf_bytes(page_texts: list[str]) -> bytes:
    doc = fitz.open()
    for text in page_texts:
        page = doc.new_page()
        page.insert_text((50, 80), text, fontname="china-s", fontsize=14)
    data = doc.tobytes()
    doc.close()
    return data


@pytest.mark.asyncio
async def test_multipage_pdf_splits_pages_rejects_only_vat_page_and_attaches_distinct_pdfs(company_ctx):
    from sqlalchemy import select
    from db.models import Attachment
    from db.session import session_scope

    user_id, company_id = company_ctx
    multi_pdf = _make_multipage_pdf_bytes(
        [
            "中央非税收入统一票据 财政部监制 受理商标注册费 2700.00",
            "电子发票（普通发票） 全国统一发票监制章 价税合计 1000.00",
            "AWS Cloud Services Invoice Total USD 99.00",
        ]
    )

    doc = fitz.open(stream=multi_pdf, filetype="pdf")
    try:
        page1_url, _ = receipt_import_service._render_pdf_page_to_data_url(doc[0])
        page3_url, _ = receipt_import_service._render_pdf_page_to_data_url(doc[2])
    finally:
        doc.close()

    vlm_calls: list[str] = []

    def _fake_vision(_prompt: str, data_url: str, **_kwargs):
        vlm_calls.append(data_url)
        if data_url == page1_url:
            return {
                "documentKind": "fiscal_receipt",
                "documentKindLabel": "财政非税票据",
                "receiptCode": "00010126",
                "receiptNumber": "0038999001",
                "payerName": "杭州测试科技有限公司",
                "payeeName": "国家知识产权局商标局",
                "itemName": "受理商标注册费",
                "amount": 2700.00,
                "currency": "CNY",
                "date": "2026-10-12",
                "title": "商标局-受理商标注册费",
                "confidence": 0.98,
            }
        if data_url == page3_url:
            return {
                "documentKind": "foreign_invoice",
                "documentKindLabel": "境外账单",
                "receiptNumber": "AWS-2026-003",
                "payerName": "杭州测试科技有限公司",
                "payeeName": "Amazon Web Services",
                "itemName": "Cloud Services",
                "amount": 99.00,
                "currency": "USD",
                "date": "2026-10-15",
                "title": "AWS-云服务账单",
                "confidence": 0.95,
            }
        raise AssertionError("VAT page must be blocked by text layer without calling VLM")

    with patch("services.receipt_import_service.chat_vision_json", side_effect=_fake_vision):
        preview = await receipt_import_service.preview_receipt_files(
            company_id,
            user_id,
            [{"file_name": "bundle.pdf", "payload": multi_pdf}],
        )

    assert len(vlm_calls) == 2
    assert preview["total"] == 3
    assert preview["validCount"] == 2
    assert preview["rejectedCount"] == 1
    assert preview["vatRejectedCount"] == 1

    p1, p2, p3 = preview["items"]
    assert p1["rejected"] is False
    assert p1["fileName"] == "bundle_p1.pdf"
    assert p1["sourceFileName"] == "bundle.pdf"
    assert p1["pageNumber"] == 1
    assert p1["pageCount"] == 3

    assert p2["rejected"] is True
    assert p2["rejectCode"] == "VAT_INVOICE_NOT_ALLOWED"
    assert p2["pageNumber"] == 2
    assert p2["pageCount"] == 3

    assert p3["rejected"] is False
    assert p3["fileName"] == "bundle_p3.pdf"
    assert p3["sourceFileName"] == "bundle.pdf"
    assert p3["pageNumber"] == 3
    assert p3["pageCount"] == 3

    confirm_res = await receipt_import_service.confirm_receipt_import(
        company_id, user_id, [p1, p3]
    )
    assert confirm_res["imported"] == 2
    assert confirm_res["errors"] == []

    async with session_scope() as session:
        attachments = (
            await session.execute(
                select(Attachment).where(
                    Attachment.company_id == company_id,
                    Attachment.status == "active",
                )
            )
        ).scalars().all()
        assert len(attachments) == 2
        assert len({a.content_sha256 for a in attachments}) == 2
        assert len({a.journal_entry_id for a in attachments}) == 2
        assert {a.file_name for a in attachments} == {"bundle_p1.pdf", "bundle_p3.pdf"}
        assert all(a.file_ext == "pdf" for a in attachments)

    # 再次上传同一份多页 PDF：单页拆分字节具有确定性，应命中原件重复提醒
    with patch("services.receipt_import_service.chat_vision_json", side_effect=_fake_vision):
        reupload = await receipt_import_service.preview_receipt_files(
            company_id,
            user_id,
            [{"file_name": "bundle.pdf", "payload": multi_pdf}],
        )
    assert reupload["items"][0]["isDuplicate"] is True
    assert reupload["items"][0]["duplicateType"] == "file"
    assert reupload["items"][2]["isDuplicate"] is True
    assert reupload["items"][2]["duplicateType"] == "file"


@pytest.mark.asyncio
async def test_multipage_pdf_zero_amount_continuation_page_warns(company_ctx):
    user_id, company_id = company_ctx
    two_page_pdf = _make_multipage_pdf_bytes(["Invoice Total USD 300.00", "Line items continuation page"])

    doc = fitz.open(stream=two_page_pdf, filetype="pdf")
    try:
        p1_url, _ = receipt_import_service._render_pdf_page_to_data_url(doc[0])
        p2_url, _ = receipt_import_service._render_pdf_page_to_data_url(doc[1])
    finally:
        doc.close()

    def _fake_vision(_prompt: str, data_url: str, **_kwargs):
        if data_url == p1_url:
            return {
                "documentKind": "foreign_invoice",
                "documentKindLabel": "境外账单",
                "receiptNumber": "INV-CONT-1",
                "payeeName": "OpenAI",
                "amount": 300.00,
                "currency": "USD",
                "date": "2026-10-18",
                "title": "OpenAI-API账单",
            }
        if data_url == p2_url:
            return {
                "documentKind": "foreign_invoice",
                "documentKindLabel": "境外账单",
                "payeeName": "OpenAI",
                "amount": 0,
                "currency": "USD",
                "date": "2026-10-18",
                "explanation": "疑似续页/无独立金额",
            }
        raise AssertionError("unexpected page")

    with patch("services.receipt_import_service.chat_vision_json", side_effect=_fake_vision):
        preview = await receipt_import_service.preview_receipt_files(
            company_id,
            user_id,
            [{"file_name": "openai_2pages.pdf", "payload": two_page_pdf}],
        )

    assert preview["total"] == 2
    p1, p2 = preview["items"]
    assert p1["amount"] == "300.00"
    assert p2["amount"] == "0.00"
    assert any("明细续页或空白页" in w for w in p2["warnings"])


@pytest.mark.asyncio
async def test_zip_batch_upload_unpacks_images_and_multipage_pdf_with_batch_dedup(company_ctx):
    import zipfile

    user_id, company_id = company_ctx
    png_a = _make_png_bytes((220, 230, 240))
    two_page_pdf = _make_multipage_pdf_bytes(["Receipt Page 1", "Receipt Page 2"])

    png_url, _ = receipt_import_service._render_to_data_url("png", png_a)
    doc = fitz.open(stream=two_page_pdf, filetype="pdf")
    try:
        pdf_p1_url, _ = receipt_import_service._render_pdf_page_to_data_url(doc[0])
        pdf_p2_url, _ = receipt_import_service._render_pdf_page_to_data_url(doc[1])
    finally:
        doc.close()

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("img_a.png", png_a)
        zf.writestr("sub/two_pages.pdf", two_page_pdf)
        zf.writestr("img_a_copy.png", png_a)
        zf.writestr("__MACOSX/._img_a.png", b"junk")

    def _fake_vision(_prompt: str, data_url: str, **_kwargs):
        if data_url == png_url:
            return {
                "documentKind": "informal_receipt",
                "documentKindLabel": "普通收据/支付截图",
                "payeeName": "办公用品店",
                "amount": 50.00,
                "currency": "CNY",
                "date": "2026-10-20",
                "title": "办公用品收据",
            }
        if data_url == pdf_p1_url:
            return {
                "documentKind": "fiscal_receipt",
                "documentKindLabel": "财政非税票据",
                "receiptNumber": "ZIP-PDF-1",
                "payeeName": "专利局",
                "amount": 600.00,
                "currency": "CNY",
                "date": "2026-10-21",
                "title": "专利官费1",
            }
        if data_url == pdf_p2_url:
            return {
                "documentKind": "fiscal_receipt",
                "documentKindLabel": "财政非税票据",
                "receiptNumber": "ZIP-PDF-2",
                "payeeName": "专利局",
                "amount": 800.00,
                "currency": "CNY",
                "date": "2026-10-22",
                "title": "专利官费2",
            }
        raise AssertionError("unexpected data url")

    with patch("services.receipt_import_service.chat_vision_json", side_effect=_fake_vision):
        preview = await receipt_import_service.preview_receipt_files(
            company_id,
            user_id,
            [{"file_name": "receipts.zip", "payload": zip_buf.getvalue()}],
        )

    assert preview["total"] == 4
    assert preview["validCount"] == 4
    assert preview["rejectedCount"] == 0

    items = preview["items"]
    assert all(it["sourceArchiveName"] == "receipts.zip" for it in items)
    assert items[0]["fileName"] == "img_a.png"
    assert items[0]["isDuplicate"] is False

    assert items[1]["fileName"] == "two_pages_p1.pdf"
    assert items[1]["pageNumber"] == 1
    assert items[1]["pageCount"] == 2
    assert items[2]["fileName"] == "two_pages_p2.pdf"
    assert items[2]["pageNumber"] == 2
    assert items[2]["pageCount"] == 2

    assert items[3]["fileName"] == "img_a_copy.png"
    assert items[3]["isDuplicate"] is True
    assert items[3]["duplicateType"] == "batch"

