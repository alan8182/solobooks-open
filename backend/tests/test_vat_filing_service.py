# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

from decimal import Decimal

from services.vat_filing_service import build_small_scale_vat_assist


def entry(entry_id, occurred_on, debit_code, credit_code, amount, **extra):
    return {
        "id": entry_id,
        "occurDate": occurred_on,
        "category": extra.pop("category", "主营业务收入"),
        "title": extra.pop("title", entry_id),
        "voucherLines": {
            "debit": [{"accountCode": debit_code, "amount": amount}],
            "credit": [{"accountCode": credit_code, "amount": amount}],
        },
        **extra,
    }


def test_vat_assist_uses_posted_revenue_accounts_and_excludes_cash_transfers_and_interest():
    entries = [
        entry("sale", "2026-06-10", "1012", "5001", "78.00"),
        entry("settlement", "2026-06-18", "1002", "1012", "77.30", category="微信支付结算"),
        entry("interest", "2026-06-21", "1002", "5603005", "4.15", category="利息收入"),
        entry("verification", "2026-06-06", "1002", "5301", "0.01", category="营业外收入"),
    ]

    result = build_small_scale_vat_assist(entries, "2026-Q2", "quarter")

    # 申报表销售额是不含税口径：78.00 含税按 1% 还原为 77.23
    assert result["serviceSales"] == Decimal("77.23")
    assert result["goodsLaborSales"] == Decimal("0.00")
    assert result["totalSales"] == Decimal("77.23")
    assert result["isBelowThreshold"] is True
    assert result["vatExemption"] == Decimal("2.32")
    assert result["totalVatPayable"] == Decimal("0.00")
    assert result["sourceEntryCount"] == 1
    assert result["readyToFile"] is False
    assert "缺少发票类型或号码" in result["blockingIssues"][0]
    fields = {field["code"]: field for field in result["filingFields"]}
    assert fields["simple.services.rate_1"]["amount"] == Decimal("77.23")
    assert fields["simple.services.rate_1"]["editable"] is True
    assert fields["simple.services.rate_3"]["amount"] == Decimal("0.00")
    assert fields["simple.services.exempt"]["amount"] == Decimal("77.23")
    assert fields["simple.services.exempt"]["editable"] is False


def test_vat_assist_marks_complete_below_threshold_sales_ready_for_review():
    entries = [entry(
        "sale", "2026-06-10", "1012", "5001", "78.00",
        invoiceType="增值税普通发票", invoiceNumber="INV-001", vatSalesCategory="services",
    )]

    result = build_small_scale_vat_assist(entries, "2026-06", "month")

    assert result["readyToFile"] is True
    assert result["warnings"] == []
    assert result["totalVatPayable"] == Decimal("0.00")


def test_vat_assist_applies_one_percent_rate_above_threshold():
    entries = [entry(
        "sale", "2026-06-10", "1002", "5001", "202000.00",
        invoiceType="增值税普通发票", invoiceNumber="INV-002", vatSalesCategory="services",
    )]

    result = build_small_scale_vat_assist(entries, "2026-06", "month")

    assert result["isBelowThreshold"] is False
    assert result["taxableBase"] == Decimal("200000.00")
    assert result["vatBeforeRelief"] == Decimal("6000.00")
    assert result["vatReduction"] == Decimal("4000.00")
    assert result["totalVatPayable"] == Decimal("2000.00")
    assert result["cityMaintenanceTax"] == Decimal("70.00")
    assert result["educationSurcharge"] == Decimal("30.00")
    assert result["localEducationSurcharge"] == Decimal("20.00")
    fields = {field["code"]: field for field in result["filingFields"]}
    assert fields["simple.services.rate_1"]["amount"] == Decimal("200000.00")
    assert fields["simple.services.exempt"]["amount"] == Decimal("0.00")


def test_vat_assist_respects_confirmed_billing_status():
    """待办里已给出开票结论的销售（未开票收入/已开票）不再计入缺票拦截。

    口径脱节回归（2026-10-25）：老板在待办把销售标为未开票收入/已开票后，
    待办消失，但申报页仍提示「N笔销售缺少发票类型或号码」反复拦截。
    """
    entries = [
        entry("confirmed-no-invoice", "2026-06-10", "1012", "5001", "50.00",
              billingStatus="no_invoice", vatSalesCategory="services"),
        entry("confirmed-issued", "2026-06-11", "1012", "5001", "30.00",
              billingStatus="issued", vatSalesCategory="services"),
        entry("unconfirmed", "2026-06-12", "1012", "5001", "20.00",
              vatSalesCategory="services"),
    ]

    result = build_small_scale_vat_assist(entries, "2026-Q2", "quarter")

    assert result["blockingIssues"] == [
        "1笔销售缺少发票类型或号码，需确认是否开具专票、放弃免税或未开票"
    ]
    assert result["readyToFile"] is False

    # 全部给出结论后不再拦截
    entries[2]["billingStatus"] = "has_invoice"
    result = build_small_scale_vat_assist(entries, "2026-Q2", "quarter")
    assert result["blockingIssues"] == []
    assert result["readyToFile"] is True


def test_vat_assist_splits_invoiced_and_uninvoiced_sales_for_form_mode():
    """填表式申报要把未开票收入单独拆出来填附列资料（一）附1。

    未确认开票状态的销售既不算已开票、也不算未开票收入，仍由 blockingIssues
    拦截，不能被手卡默认当成未开票申报。
    """
    entries = [
        entry("invoice", "2026-06-10", "1012", "5001", "30.00",
              invoiceType="增值税普通发票", invoiceNumber="INV-001",
              vatSalesCategory="services", vatSeparated=True),
        entry("uninvoiced-sale", "2026-06-11", "1012", "5001", "50.00",
              billingStatus="no_invoice", vatSalesCategory="services", vatSeparated=True),
        entry("uninvoiced-refund", "2026-06-12", "5001", "1012", "20.00",
              billingStatus="no_invoice", vatSalesCategory="services", vatSeparated=True),
        entry("unconfirmed", "2026-06-13", "1012", "5001", "10.00",
              vatSalesCategory="services", vatSeparated=True),
    ]

    result = build_small_scale_vat_assist(entries, "2026-Q2", "quarter")

    assert result["invoicedSales"] == Decimal("30.00")
    assert result["uninvoicedPositiveSales"] == Decimal("50.00")
    assert result["uninvoicedNegativeSales"] == Decimal("-20.00")
    assert result["uninvoicedSales"] == Decimal("30.00")
    assert result["negativeSales"] == Decimal("-20.00")
    assert result["totalSales"] == Decimal("70.00")
    assert result["readyToFile"] is False
    assert "1笔销售缺少发票类型或号码" in result["blockingIssues"][0]


def test_small_scale_vat_exact_threshold_300k_is_exempt():
    """季度不含税销售额恰好等于 300,000.00（含本数）应免征增值税及附加。"""
    entries = [
        entry(
            "exact-300k", "2026-06-15", "1002", "5001", "300000.00",
            invoiceType="增值税普通发票", invoiceNumber="INV-300K",
            vatSalesCategory="services", vatSeparated=True,
        ),
    ]

    result = build_small_scale_vat_assist(entries, "2026-Q2", "quarter")

    assert result["totalSales"] == Decimal("300000.00")
    assert result["isBelowThreshold"] is True
    assert result["exemptionApplied"] is True
    assert result["specialInvoiceSales"] == Decimal("0.00")
    assert result["vatExemption"] == Decimal("9000.00")
    assert result["vatReduction"] == Decimal("0.00")
    assert result["totalVatPayable"] == Decimal("0.00")
    assert result["cityMaintenanceTax"] == Decimal("0.00")
    assert result["educationSurcharge"] == Decimal("0.00")
    assert result["localEducationSurcharge"] == Decimal("0.00")
    fields = {field["code"]: field for field in result["filingFields"]}
    assert fields["simple.services.exempt"]["amount"] == Decimal("300000.00")


def test_small_scale_vat_below_threshold_with_special_invoice_taxes_special_only():
    """未超起征点但开具专票：仅专票部分按 1% 计税并缴城建税，普票/未开票仍免征，两项教育附加免征。"""
    entries = [
        entry(
            "special-sale", "2026-05-10", "1002", "5001", "100000.00",
            invoiceType="数电专票", invoiceNumber="SP-001",
            vatSalesCategory="services", vatSeparated=True,
        ),
        entry(
            "general-sale", "2026-05-20", "1002", "5001", "50000.00",
            invoiceType="增值税普通发票", invoiceNumber="GP-001",
            vatSalesCategory="services", vatSeparated=True,
        ),
        entry(
            "unbilled-goods", "2026-06-05", "1002", "5001", "30000.00",
            billingStatus="no_invoice",
            vatSalesCategory="goods_labor", vatSeparated=True,
        ),
    ]

    result = build_small_scale_vat_assist(entries, "2026-Q2", "quarter")

    assert result["totalSales"] == Decimal("180000.00")
    assert result["specialInvoiceSales"] == Decimal("100000.00")
    assert result["isBelowThreshold"] is True
    assert result["vatReduction"] == Decimal("2000.00")
    assert result["totalVatPayable"] == Decimal("1000.00")
    assert result["vatExemption"] == Decimal("2400.00")
    assert result["cityMaintenanceTax"] == Decimal("35.00")
    assert result["educationSurcharge"] == Decimal("0.00")
    assert result["localEducationSurcharge"] == Decimal("0.00")
    assert result["surchargeTotal"] == Decimal("35.00")
    fields = {field["code"]: field for field in result["filingFields"]}
    assert fields["simple.services.rate_1"]["amount"] == Decimal("100000.00")
    assert fields["simple.goods.rate_1"]["amount"] == Decimal("0.00")
    assert fields["simple.services.exempt"]["amount"] == Decimal("50000.00")
    assert fields["simple.goods.exempt"]["amount"] == Decimal("30000.00")
    assert any("专用发票" in w for w in result["warnings"])


def test_small_scale_vat_below_threshold_special_invoice_respects_3pct_rate():
    """未超起征点但公司按 3% 征收率开具专票时，专票按 3% 计税且不计 1% 减税额。"""
    entries = [
        entry(
            "special-3pct", "2026-05-10", "1002", "5001", "100000.00",
            invoiceType="增值税专用发票", invoiceNumber="SP-3PCT",
            vatSalesCategory="services", vatSeparated=True,
        ),
    ]

    result = build_small_scale_vat_assist(entries, "2026-Q2", "quarter", rate_value=Decimal("0.03"))

    assert result["isBelowThreshold"] is True
    assert result["vatReduction"] == Decimal("0.00")
    assert result["totalVatPayable"] == Decimal("3000.00")
    assert result["cityMaintenanceTax"] == Decimal("105.00")
    assert result["educationSurcharge"] == Decimal("0.00")
    assert result["localEducationSurcharge"] == Decimal("0.00")
    fields = {field["code"]: field for field in result["filingFields"]}
    assert fields["simple.services.rate_3"]["amount"] == Decimal("100000.00")
    assert fields["simple.services.rate_1"]["amount"] == Decimal("0.00")


def test_small_scale_vat_above_threshold_applies_half_surcharges():
    """超过起征点后全额按 1% 计税，且城建税/教育费附加/地方教育附加均按减半征收计提。"""
    entries = [
        entry(
            "above-400k", "2026-06-15", "1002", "5001", "400000.00",
            invoiceType="增值税普通发票", invoiceNumber="INV-400K",
            vatSalesCategory="goods_labor", vatSeparated=True,
        ),
    ]

    result = build_small_scale_vat_assist(entries, "2026-Q2", "quarter")

    assert result["isBelowThreshold"] is False
    assert result["totalVatPayable"] == Decimal("4000.00")
    assert result["vatReduction"] == Decimal("8000.00")
    assert result["vatExemption"] == Decimal("0.00")
    assert result["cityMaintenanceTax"] == Decimal("140.00")
    assert result["educationSurcharge"] == Decimal("60.00")
    assert result["localEducationSurcharge"] == Decimal("40.00")
    assert result["surchargeTotal"] == Decimal("240.00")


def test_special_invoice_recognized_from_snake_case_invoice_type():
    """历史或导入凭证仅带 snake_case invoice_type 时，仍须识别为专票并参与红蓝对冲。"""
    entries = [
        entry(
            "sp-blue-1", "2026-10-26", "1122", "5001", "1782.18",
            invoice_type="数电发票（增值税专用发票）", invoiceNumber="SP-BLUE-1",
            vatSalesCategory="services", vatSeparated=True,
        ),
        entry(
            "sp-red-1", "2026-10-26", "5001", "1122", "1782.18",
            invoice_type="数电发票（增值税专用发票）", invoiceNumber="SP-RED-1",
            vatSalesCategory="services", vatSeparated=True,
        ),
        entry(
            "sp-blue-2", "2026-10-28", "1122", "5001", "5841.58",
            invoice_type="数电发票（增值税专用发票）", invoiceNumber="SP-BLUE-2",
            vatSalesCategory="services", vatSeparated=True,
        ),
    ]

    result = build_small_scale_vat_assist(entries, "2026-Q4", "quarter")

    assert result["isBelowThreshold"] is True
    assert result["specialInvoiceSales"] == Decimal("5841.58")
    assert result["totalVatPayable"] == Decimal("58.42")
    assert result["vatExemption"] == Decimal("0.00")


def test_vat_config_accepts_period_and_exposes_account_routing():
    from datetime import date
    from services.vat_service import (
        VAT_PAYABLE_ACCOUNT,
        VAT_PAYABLE_ACCOUNT_NAME,
        get_vat_config,
        normalize_vat_period,
    )

    assert normalize_vat_period("2026-11") == "2026-11"
    assert normalize_vat_period("2026-11-29") == "2026-11"
    assert normalize_vat_period(date(2026, 11, 29)) == "2026-11"
    assert normalize_vat_period("") is None

    cfg = get_vat_config({"taxpayerType": "small_scale"}, period="2026-11")
    assert cfg.is_small_scale is True
    assert cfg.sales_vat_account == VAT_PAYABLE_ACCOUNT
    assert cfg.sales_vat_account_name == VAT_PAYABLE_ACCOUNT_NAME
    assert cfg.payment_vat_account == VAT_PAYABLE_ACCOUNT
    assert cfg.payment_vat_account_name == VAT_PAYABLE_ACCOUNT_NAME

