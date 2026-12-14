# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""共享开票/单据谓词的回归测试。

BillingStatus 曾同时承担银行对账与开票结论，导致银行导入的 reconciled 凭证
无法标记「不开票」；本组用例锁定：新字段优先、reconciled 永不当作开票结论。
"""
from services.invoice_tracking import (
    derive_income_invoice_candidates,
    derive_linkable_purchase_invoices,
    derive_missing_document_candidates,
    effective_invoice_status,
    has_document,
    has_invoice,
)


def _income(**extra):
    base = {
        "id": "income-1",
        "direction": "income",
        "amount": "1000.00",
        "title": "客户货款",
        "category": "主营业务收入",
        "accountCode": "5001",
        "source": "bank_import",
        "billingStatus": "reconciled",
        "occurDate": "2026-12-01",
        "voucherStatus": "posted",
    }
    base.update(extra)
    return base


def _expense(**extra):
    base = {
        "id": "expense-1",
        "direction": "expense",
        "amount": "800.00",
        "title": "办公用品",
        "category": "办公费",
        "accountCode": "5602001",
        "source": "bank_import",
        "billingStatus": "reconciled",
        "occurDate": "2026-12-02",
        "voucherStatus": "posted",
    }
    base.update(extra)
    return base


def test_invoice_tracking_status_takes_priority_over_billing_status():
    entry = _income(invoiceTrackingStatus="no_invoice", billingStatus="reconciled")
    assert effective_invoice_status(entry) == "no_invoice"
    assert not has_invoice(entry)


def test_reconciled_is_not_an_invoice_status():
    entry = _income(billingStatus="reconciled")
    assert effective_invoice_status(entry) == ""
    assert not has_invoice(entry)


def test_legacy_invoice_status_still_falls_back():
    entry = _income(billingStatus="has_invoice")
    assert effective_invoice_status(entry) == "has_invoice"
    assert has_invoice(entry)


def test_new_no_document_status_overrides_legacy_invoice_flag():
    entry = _expense(invoiceTrackingStatus="no_document", billingStatus="reconciled")
    assert not has_document(entry)


def test_income_candidates_include_bank_receipts_but_not_non_taxable_income():
    bank_income = _income()
    platform_settlement = _income(
        id="income-settle",
        title="提现到账",
        category="微信支付结算",
        accountCode="1012",
    )
    candidates = derive_income_invoice_candidates([bank_income, platform_settlement])
    assert [entry["id"] for entry in candidates] == ["income-1"]

    bank_income["invoiceTrackingStatus"] = "no_invoice"
    assert derive_income_invoice_candidates([bank_income]) == []


def test_missing_document_candidates_respect_new_document_status():
    reconciled_expense = _expense(billingStatus="reconciled")
    assert [entry["id"] for entry in derive_missing_document_candidates([reconciled_expense])] == ["expense-1"]

    reconciled_expense["invoiceTrackingStatus"] = "has_receipt"
    assert derive_missing_document_candidates([reconciled_expense]) == []


def test_linkable_purchase_invoices_keep_legacy_reconciled_exclusion():
    invoice_entry = _expense(
        id="invoice-1",
        source="invoice_import",
        billingStatus="no_document",
        invoiceNumber="INV-1",
    )
    reconciled_invoice = _expense(
        id="invoice-2",
        source="invoice_import",
        billingStatus="reconciled",
        invoiceNumber="INV-2",
    )
    candidates = derive_linkable_purchase_invoices([invoice_entry, reconciled_invoice])
    assert [entry["id"] for entry in candidates] == ["invoice-1"]


def test_normalize_supplier_name_handles_fullwidth_parentheses_and_spaces():
    from services.invoice_tracking import normalize_supplier_name

    assert normalize_supplier_name("  杭州甲（测试） 有限公司 ") == "杭州甲(测试) 有限公司"
    assert normalize_supplier_name("杭州甲(测试)有限公司") == "杭州甲(测试)有限公司"


def test_report_archive_compliance_reads_invoice_tracking_status():
    from decimal import Decimal
    from routers.report import _classify_archive_compliance

    with_receipt = _expense(
        id="exp-has-receipt",
        billingStatus="reconciled",
        invoiceTrackingStatus="has_receipt",
        occurDate="2026-12-02",
    )
    pending = _expense(
        id="exp-pending",
        billingStatus="reconciled",
        occurDate="2026-12-03",
    )
    assert _classify_archive_compliance(with_receipt, 0, Decimal("800.00"))[1] == "compliant"
    assert _classify_archive_compliance(pending, 0, Decimal("800.00"))[1] == "missing"
