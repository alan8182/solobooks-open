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

