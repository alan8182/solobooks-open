# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""Regression tests for /report/archive-checklist compliance classification (2026 rules)."""
from __future__ import annotations

from decimal import Decimal

from services.archive_checklist_service import classify_archive_entry, small_expense_threshold


def test_internal_closing_entries_do_not_require_external_docs():
    v1 = classify_archive_entry(
        {
            "id": "closing-pnl-c1-2026-06-v1",
            "title": "2026 年 6 月期末损益结转",
            "category": "期末损益结转",
            "billingStatus": "no_document",
        },
        attachments=[],
        amt=Decimal("300.70"),
        month="2026-06",
    )
    assert v1["complianceStatus"] == "compliant"
    assert v1["compliance"] == "无需外部单据"
    assert v1["scenarioCode"] == "internal_closing"

    v2 = classify_archive_entry(
        {
            "id": "v-vat-exempt",
            "title": "2026 年第 2 季度小规模纳税人免征增值税转出",
            "category": "免征增值税转入",
            "billingStatus": "no_document",
        },
        attachments=[],
        amt=Decimal("0.77"),
        month="2026-06",
    )
    assert v2["complianceStatus"] == "compliant"
    assert v2["compliance"] == "无需外部单据"


def test_invoice_number_without_xml_is_questionable_suggesting_original():
    verdict = classify_archive_entry(
        {
            "id": "v-inv",
            "title": "发票-深圳市腾讯计算机系统有限公司",
            "category": "办公费",
            "direction": "expense",
            "billingStatus": "reconciled",
            "invoiceNumber": "26957000000148730058",
        },
        attachments=[],
        amt=Decimal("1200.00"),
        has_linked_bank_statement=True,
        month="2026-06",
    )
    assert verdict["complianceStatus"] == "questionable"
    assert verdict["compliance"] == "建议补原件"
    assert verdict["missingXml"] is True
    assert "XML" in verdict["missingReason"]


def test_invoice_xml_and_bank_receipt_together_are_fully_compliant():
    verdict = classify_archive_entry(
        {
            "id": "v-inv-full",
            "title": "采购云服务器费用",
            "category": "服务费",
            "direction": "expense",
            "billingStatus": "reconciled",
            "invoiceNumber": "26957000000148730059",
        },
        attachments=[
            {"documentType": "einvoice_xml", "fileName": "inv.xml"},
            {"documentType": "bank_receipt", "fileName": "receipt.png"},
        ],
        amt=Decimal("1200.00"),
        has_linked_bank_statement=True,
        month="2026-06",
    )
    assert verdict["complianceStatus"] == "compliant"
    assert verdict["compliance"] == "合规"
    assert verdict["hasOriginalXml"] is True
    assert verdict["hasBankReceipt"] is True


def test_invoice_xml_without_bank_receipt_suggests_receipt():
    verdict = classify_archive_entry(
        {
            "id": "v-inv-no-bank",
            "title": "采购办公电脑",
            "category": "办公费",
            "direction": "expense",
            "billingStatus": "reconciled",
            "invoiceNumber": "26957000000148730060",
        },
        attachments=[{"documentType": "einvoice_xml", "fileName": "inv.xml"}],
        amt=Decimal("4500.00"),
        has_linked_bank_statement=True,
        month="2026-06",
    )
    assert verdict["complianceStatus"] == "questionable"
    assert verdict["compliance"] == "建议补回单"
    assert verdict["missingBankReceipt"] is True


def test_bank_native_and_income_entries_suggest_receipt_when_missing_and_comply_when_present():
    for title, category, direction in (
        ("银行结息-2026-06-21", "利息收入", "income"),
        ("微信支付提现到账-2026-06-18", "微信支付结算", "transfer"),
        ("报销垫付款-发票-深圳市腾讯计算机系统有限公司", "股东垫付报销", "expense"),
        ("微信支付月度汇总-2026-06", "主营业务收入", "income"),
    ):
        missing_v = classify_archive_entry(
            {
                "id": "v-bank",
                "title": title,
                "category": category,
                "direction": direction,
                "billingStatus": "reconciled",
            },
            attachments=[],
            amt=Decimal("78.00"),
            has_linked_bank_statement=True,
            month="2026-06",
        )
        assert missing_v["complianceStatus"] == "questionable", title
        assert missing_v["compliance"] == "建议补回单", title

        done_v = classify_archive_entry(
            {
                "id": "v-bank",
                "title": title,
                "category": category,
                "direction": direction,
                "billingStatus": "reconciled",
            },
            attachments=[{"documentType": "bank_receipt", "fileName": "r.png"}],
            amt=Decimal("78.00"),
            has_linked_bank_statement=True,
            month="2026-06",
        )
        assert done_v["complianceStatus"] == "compliant", title


def test_small_expense_threshold_uses_1000_from_2026_and_500_before():
    assert small_expense_threshold("2026-01") == Decimal("1000")
    assert small_expense_threshold("2025-12") == Decimal("500")

    # 800 元在 2026 年属于小额支出（≤1000元）
    v_2026 = classify_archive_entry(
        {
            "id": "v-exp-800",
            "title": "零星维修费",
            "category": "办公费",
            "direction": "expense",
            "occurDate": "2026-06-15",
            "billingStatus": "reconciled",
        },
        attachments=[],
        amt=Decimal("800.00"),
        month="2026-06",
    )
    assert v_2026["complianceStatus"] == "missing"
    assert v_2026["scenarioCode"] == "small_expense"
    assert "1000 元以下" in v_2026["missingReason"]

    # 800 元在 2025 年超过 500 元起征点，属一般大额缺票
    v_2025 = classify_archive_entry(
        {
            "id": "v-exp-800-old",
            "title": "零星维修费",
            "category": "办公费",
            "direction": "expense",
            "occurDate": "2025-11-15",
            "billingStatus": "reconciled",
        },
        attachments=[],
        amt=Decimal("800.00"),
        month="2025-11",
    )
    assert v_2025["complianceStatus"] == "missing"
    assert v_2025["scenarioCode"] == "general_expense"
    assert "超 500 元" in v_2025["missingReason"]


def test_high_value_intangible_service_recommends_contract():
    verdict = classify_archive_entry(
        {
            "id": "v-outsource",
            "title": "小程序UI外包开发服务",
            "category": "技术服务费",
            "direction": "expense",
            "occurDate": "2026-06-10",
            "billingStatus": "reconciled",
            "invoiceNumber": "26957000000148730099",
        },
        attachments=[
            {"documentType": "einvoice_xml", "fileName": "inv.xml"},
            {"documentType": "bank_receipt", "fileName": "bank.png"},
        ],
        amt=Decimal("12000.00"),
        has_linked_bank_statement=True,
        month="2026-06",
    )
    assert verdict["complianceStatus"] == "questionable"
    assert "合同" in verdict["missingReason"]


def test_pack_archive_zip_contains_manifest_voucher_files_and_period_statements():
    import hashlib
    import io
    import json
    import zipfile
    from services.archive_checklist_service import pack_archive_zip

    xml_bytes = b"<EInvoice><InvoiceNumber>269570000001</InvoiceNumber></EInvoice>"
    png_bytes = b"\x89PNG\r\n\x1a\nfake-bank-receipt"
    stmt_bytes = b"%PDF-1.4 fake-bank-statement"

    checklist = {
        "month": "2026-06",
        "totalCount": 1,
        "compliantCount": 1,
        "questionableCount": 0,
        "missingCount": 0,
        "items": [
            {
                "id": "e1",
                "voucherNo": "记-001",
                "date": "2026-06-05",
                "summary": "采购云服务器/阿里云",
                "scenarioCode": "general_expense",
                "scenarioLabel": "对公采购/费用支出",
                "amount": Decimal("1200.00"),
                "invoiceNumber": "269570000001",
                "compliance": "合规",
                "complianceStatus": "compliant",
                "policyBasis": "国税公告2018年第28号第9条",
                "missingReason": "已归档 2 份原件，证据链完整",
                "evidenceSlots": [
                    {"key": "invoice", "label": "发票 XML 原件", "status": "satisfied"},
                    {"key": "bank_receipt", "label": "银行付款回单", "status": "satisfied"},
                ],
            }
        ],
        "policyMeta": {"smallExpenseThreshold": Decimal("1000")},
    }
    entry_files_map = {
        "e1": [
            {
                "id": "att-1",
                "fileName": "dzfp_001.xml",
                "documentType": "einvoice_xml",
                "contentSha256": hashlib.sha256(xml_bytes).hexdigest(),
                "relation": "invoice",
            },
            {
                "id": "att-2",
                "fileName": "receipt.png",
                "documentType": "bank_receipt",
                "contentSha256": hashlib.sha256(png_bytes).hexdigest(),
                "relation": "bank_statement",
            },
            # 同名文件应自动去重命名不覆盖
            {
                "id": "att-3",
                "fileName": "receipt.png",
                "documentType": "bank_receipt",
                "contentSha256": hashlib.sha256(png_bytes).hexdigest(),
                "relation": "direct",
            },
        ]
    }
    period_statements = [
        {
            "id": "att-stmt-1",
            "fileName": "2026-06_招行对账单.pdf",
            "documentType": "bank_statement_pdf",
            "contentSha256": hashlib.sha256(stmt_bytes).hexdigest(),
        }
    ]
    blob_store = {
        "att-1": xml_bytes,
        "att-2": png_bytes,
        "att-3": png_bytes,
        "att-stmt-1": stmt_bytes,
    }

    zip_bytes, stats = pack_archive_zip(
        "2026-06",
        checklist,
        entry_files_map,
        period_statements,
        lambda att: blob_store[att["id"]],
        company_name="芥子星辰（杭州）智能科技有限公司",
    )
    assert stats["packedVoucherFiles"] == 3
    assert stats["packedStatementFiles"] == 1
    assert stats["warnings"] == []

    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        names = set(zf.namelist())
        assert "单据归档包_2026-06/00_归档清单_2026-06.csv" in names
        assert "单据归档包_2026-06/00_归档清单_2026-06.json" in names
        assert "单据归档包_2026-06/README_归档说明.txt" in names
        assert "单据归档包_2026-06/02_月度银行对账单/2026-06_招行对账单.pdf" in names
        assert "单据归档包_2026-06/01_凭证原件/记-001_2026-06-05_采购云服务器_阿里云/[发票XML]_dzfp_001.xml" in names
        assert "单据归档包_2026-06/01_凭证原件/记-001_2026-06-05_采购云服务器_阿里云/[银行回单]_receipt.png" in names
        assert "单据归档包_2026-06/01_凭证原件/记-001_2026-06-05_采购云服务器_阿里云/[银行回单]_receipt_2.png" in names

        manifest = json.loads(zf.read("单据归档包_2026-06/00_归档清单_2026-06.json").decode("utf-8"))
        assert manifest["summary"]["totalPackedFiles"] == 4
        assert manifest["items"][0]["archivedFiles"][0]["sha256"] == hashlib.sha256(xml_bytes).hexdigest()


def test_pack_archive_zip_records_integrity_warnings_without_failing():
    import io
    import json
    import zipfile
    from services.archive_checklist_service import pack_archive_zip

    checklist = {
        "month": "2026-06",
        "totalCount": 1,
        "compliantCount": 0,
        "questionableCount": 1,
        "missingCount": 0,
        "items": [
            {
                "id": "e-warn",
                "voucherNo": "记-002",
                "date": "2026-06-10",
                "summary": "受损附件测试",
                "amount": Decimal("500.00"),
                "compliance": "建议补原件",
                "complianceStatus": "questionable",
                "evidenceSlots": [],
            }
        ],
    }
    entry_files_map = {
        "e-warn": [
            {
                "id": "att-missing",
                "fileName": "gone.xml",
                "documentType": "einvoice_xml",
                "contentSha256": "abc",
            },
            {
                "id": "att-tampered",
                "fileName": "tampered.pdf",
                "documentType": "einvoice_pdf",
                "contentSha256": "0" * 64,
            },
        ]
    }

    def reader(att):
        if att["id"] == "att-missing":
            raise FileNotFoundError("存储卷中未找到该原件文件")
        return b"modified-bytes"

    zip_bytes, stats = pack_archive_zip("2026-06", checklist, entry_files_map, [], reader)
    assert stats["packedFiles"] == 0
    assert len(stats["warnings"]) == 2

    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        manifest = json.loads(zf.read("单据归档包_2026-06/00_归档清单_2026-06.json").decode("utf-8"))
        assert len(manifest["integrityWarnings"]) == 2
        readme = zf.read("单据归档包_2026-06/README_归档说明.txt").decode("utf-8")
        assert "原件完整性告警" in readme
        assert "gone.xml" in readme
        assert "tampered.pdf" in readme
