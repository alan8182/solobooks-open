# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""平台收款按客户待开票工作台：归集口径、发票关联与跟踪字段写回。

重点防止：
- 账单汇总/手续费/退款被错误计入可开票收款；
- 发票金额不匹配、已关联其他发票、退款行仍被关联；
- 已与银行核销的收款在关联/取消关联时被覆盖 billingStatus；
- 指向已冲销凭证的失效发票链接被静默算作已开票。
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from core.errors import AccountingError
from db.models import Invoice, Partner
from db.session import session_scope
from services import receivable_invoice_service as service
from services.accounting_core_service import create_entry, ensure_tenant


def _sid(company_id: str, base: str) -> str:
    """测试库主键全局唯一；同一公司内复用的短名自动带上账套前缀。"""
    return f"{company_id}-{base}"


async def _ensure_tables() -> None:
    from db.base import Base
    import db.models  # noqa: F401
    from db.session import get_engine

    engine = get_engine()
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)


async def _setup_company(company_id: str) -> None:
    await _ensure_tables()
    async with session_scope() as session:
        await ensure_tenant(session, company_id, "owner-1")


async def _seed_partner(
    company_id: str, partner_id: str, name: str, *, partner_type: str = "customer", active: bool = True
) -> str:
    actual_id = _sid(company_id, partner_id)
    async with session_scope() as session:
        session.add(
            Partner(
                id=actual_id,
                company_id=company_id,
                code=f"C-{partner_id}",
                name=name,
                type=partner_type,
                is_active=active,
            )
        )
    return actual_id


async def _seed_entry(
    company_id: str,
    entry_id: str,
    *,
    amount: str,
    source: str = "huilaimi_bill",
    direction: str = "income",
    category: str = "主营业务收入",
    platform_status: str = "SUCCESS",
    occurred_on: str = "2026-10-27",
    partner_id: str = "",
    partner_name: str = "",
    billing_status: str = "",
    invoice_number: str = "",
    invoice_type: str = "",
    linked_invoice_entry_id: str = "",
    is_monthly_summary: bool = False,
    counterparty: str = "",
    debit_code: str = "1012099",
    credit_code: str = "5001",
) -> str:
    actual_id = _sid(company_id, entry_id)
    total = abs(Decimal(amount))
    if direction == "income" and Decimal(amount) < 0:
        # 退款凭证：红字收入，借 5001 / 贷 结算科目（与账单导入口径一致）
        debit_code, credit_code = credit_code, debit_code
    debit = [{"accountCode": debit_code, "accountName": "测试借方", "amount": total}]
    credit = [{"accountCode": credit_code, "accountName": "测试贷方", "amount": total}]
    payload = {
        "id": actual_id,
        "direction": direction,
        "amount": amount,
        "title": f"平台收款-{entry_id}",
        "category": category,
        "occurDate": occurred_on,
        "source": source,
        "sourceType": source,
        "platform_status": platform_status,
        "platform_order_no": f"ORDER-{actual_id}",
        "platform_merchant_order_no": f"MERCHANT-{actual_id}",
        "dedupFingerprint": f"fp:{actual_id}",
        "billingStatus": billing_status,
        "invoiceNumber": invoice_number,
        "invoiceType": invoice_type,
        "linkedInvoiceEntryId": linked_invoice_entry_id,
        "partnerId": partner_id,
        "partnerName": partner_name,
        "counterparty": counterparty,
        "is_monthly_summary": is_monthly_summary,
        "voucherLines": {"debit": debit, "credit": credit},
    }
    async with session_scope() as session:
        await create_entry(
            session,
            payload,
            company_id=company_id,
            user_id="owner-1",
            request_id=f"seed-{actual_id}",
            confirm=True,
        )
    return actual_id


async def _seed_invoice(
    company_id: str,
    entry_id: str,
    *,
    invoice_number: str,
    amount: str,
    partner_id: str = "",
    buyer_name: str = "",
) -> str:
    actual_entry_id = await _seed_entry(
        company_id,
        entry_id,
        amount=amount,
        source="invoice_import",
        direction="income",
        partner_id=partner_id,
    )
    async with session_scope() as session:
        session.add(
            Invoice(
                id=f"inv-row-{actual_entry_id}",
                company_id=company_id,
                entry_id=actual_entry_id,
                direction="income",
                invoice_number=invoice_number,
                invoice_date=date(2026, 10, 20),
                seller_name="测试公司",
                buyer_name=buyer_name,
                amount_incl_tax=Decimal(amount),
                partner_id=partner_id or None,
                dedup_fingerprint=invoice_number,
            )
        )
    return actual_entry_id


@pytest.mark.asyncio
async def test_summary_groups_by_customer_and_excludes_fee_and_summary_entries():
    company = "c-rec-summary"
    await _setup_company(company)
    partner = await _seed_partner(company, "pt-a", "杭州甲客户")
    await _seed_entry(company, "rec-1", amount="100.00", partner_id=partner)
    await _seed_entry(company, "rec-2", amount="50.00")
    await _seed_entry(
        company, "rec-3", amount="-20.00", platform_status="REFUND", partner_id=partner
    )
    await _seed_entry(
        company, "rec-fee", amount="2.04", direction="expense",
        category="银行及金融手续费", platform_status="FEE",
        debit_code="5603002",
    )
    await _seed_entry(
        company, "rec-summary", amount="500.00", platform_status="SUMMARY",
        is_monthly_summary=True,
    )

    summary = await service.get_summary(
        company, month_from="2026-10", month_to="2026-10", platform="huilaimi"
    )

    assert summary["totals"]["receiptAmount"] == "150.00"
    assert summary["totals"]["refundAmount"] == "20.00"
    assert summary["totals"]["customerCount"] == 1
    assert summary["totals"]["unassignedCount"] == 1
    rows = {row["customerId"]: row for row in summary["customers"]}
    assert rows[service.UNASSIGNED_KEY]["receiptAmount"] == "50.00"
    assert rows[partner]["customerName"] == "杭州甲客户"
    assert rows[partner]["receiptAmount"] == "100.00"
    assert rows[partner]["refundAmount"] == "20.00"
    assert rows[partner]["uninvoicedAmount"] == "100.00"
    # 未归属组排在最前
    assert summary["customers"][0]["unassigned"] is True


@pytest.mark.asyncio
async def test_link_invoice_updates_receipt_tracking_and_candidate_remainder():
    company = "c-rec-link"
    await _setup_company(company)
    partner = await _seed_partner(company, "pt-a", "杭州甲客户")
    receipt = await _seed_entry(
        company, "rec-1", amount="113.00", partner_id=partner, partner_name="杭州甲客户"
    )
    invoice_entry = await _seed_invoice(
        company, "inv-entry-1", invoice_number="INV-001", amount="113.00",
        partner_id=partner, buyer_name="杭州甲客户",
    )

    before = await service.get_detail(company, customer_id=partner)
    assert before["entries"][0]["invoiceState"] == "uninvoiced"
    assert len(before["candidates"]) == 1
    assert before["candidates"][0]["remainingAmount"] == "113.00"

    result = await service.link_invoice(
        company, "owner-1", [receipt], invoice_entry_id=invoice_entry
    )
    assert result["updated"] == 1

    after = await service.get_detail(company, customer_id=partner)
    entry = after["entries"][0]
    assert entry["invoiceState"] == "invoiced"
    assert entry["linkStatus"] == "valid"
    assert entry["invoiceNumber"] == "INV-001"
    assert after["candidates"][0]["linkedReceiptAmount"] == "113.00"
    assert after["candidates"][0]["remainingAmount"] == "0.00"

    # 重复关联同一张发票幂等
    repeated = await service.link_invoice(
        company, "owner-1", [receipt], invoice_entry_id=invoice_entry
    )
    assert repeated["updated"] == 0
    assert repeated["skipped"] == 1


@pytest.mark.asyncio
async def test_link_invoice_sums_multiple_receipts_and_checks_amount():
    company = "c-rec-link-batch"
    await _setup_company(company)
    partner = await _seed_partner(company, "pt-a", "杭州甲客户")
    receipt_1 = await _seed_entry(company, "rec-1", amount="50.00", partner_id=partner)
    receipt_2 = await _seed_entry(company, "rec-2", amount="63.00", partner_id=partner)
    invoice_entry = await _seed_invoice(
        company, "inv-entry-1", invoice_number="INV-002", amount="113.00",
        partner_id=partner, buyer_name="杭州甲客户",
    )

    result = await service.link_invoice(
        company, "owner-1", [receipt_1, receipt_2], invoice_entry_id=invoice_entry
    )
    assert result["updated"] == 2

    # 金额不足时报差额
    receipt_3 = await _seed_entry(company, "rec-3", amount="100.00", partner_id=partner)
    invoice_2 = await _seed_invoice(
        company, "inv-entry-2", invoice_number="INV-003", amount="113.00",
        partner_id=partner, buyer_name="杭州甲客户",
    )
    with pytest.raises(AccountingError) as exc:
        await service.link_invoice(
            company, "owner-1", [receipt_3], invoice_entry_id=invoice_2
        )
    assert exc.value.code == "INVOICE_AMOUNT_MISMATCH"
    assert exc.value.context["difference"] == "13.00"


@pytest.mark.asyncio
async def test_link_invoice_rejects_refund_and_other_invoice_link():
    company = "c-rec-link-reject"
    await _setup_company(company)
    partner = await _seed_partner(company, "pt-a", "杭州甲客户")
    refund = await _seed_entry(
        company, "rec-refund", amount="-20.00", platform_status="REFUND", partner_id=partner
    )
    with pytest.raises(AccountingError) as exc:
        await service.link_invoice(company, "owner-1", [refund], invoice_number="INV-009")
    assert exc.value.code == "REFUND_NOT_INVOICED"

    receipt = await _seed_entry(company, "rec-1", amount="10.00", partner_id=partner)
    invoice_1 = await _seed_invoice(
        company, "inv-entry-1", invoice_number="INV-010", amount="10.00",
        partner_id=partner, buyer_name="杭州甲客户",
    )
    invoice_2 = await _seed_invoice(
        company, "inv-entry-2", invoice_number="INV-011", amount="10.00",
        partner_id=partner, buyer_name="杭州甲客户",
    )
    await service.link_invoice(company, "owner-1", [receipt], invoice_entry_id=invoice_1)
    with pytest.raises(AccountingError) as exc:
        await service.link_invoice(company, "owner-1", [receipt], invoice_entry_id=invoice_2)
    assert exc.value.code == "RECEIPT_ALREADY_LINKED"


@pytest.mark.asyncio
async def test_unlink_and_mark_no_invoice_flow():
    company = "c-rec-unlink"
    await _setup_company(company)
    partner = await _seed_partner(company, "pt-a", "杭州甲客户")
    receipt = await _seed_entry(company, "rec-1", amount="113.00", partner_id=partner)
    invoice_entry = await _seed_invoice(
        company, "inv-entry-1", invoice_number="INV-001", amount="113.00",
        partner_id=partner, buyer_name="杭州甲客户",
    )
    await service.link_invoice(company, "owner-1", [receipt], invoice_entry_id=invoice_entry)

    # 已关联时不能直接标记不开票
    with pytest.raises(AccountingError) as exc:
        await service.mark_no_invoice(company, "owner-1", [receipt])
    assert exc.value.code == "RECEIPT_INVOICE_LINKED"

    unlink = await service.unlink_invoice(company, "owner-1", [receipt])
    assert unlink["updated"] == 1
    detail = await service.get_detail(company, customer_id=partner)
    entry = detail["entries"][0]
    assert entry["invoiceState"] == "uninvoiced"
    assert entry["invoiceNumber"] == ""
    assert entry["billingStatus"] == "no_document"

    marked = await service.mark_no_invoice(company, "owner-1", [receipt])
    assert marked["updated"] == 1
    detail = await service.get_detail(company, customer_id=partner)
    entry = detail["entries"][0]
    # 新结论写 invoiceTrackingStatus，并镜像到未对账凭证的旧字段 billingStatus。
    assert entry["billingStatus"] == "no_invoice"
    assert entry["invoiceTrackingStatus"] == "no_invoice"
    assert entry["invoiceState"] == "no_invoice"

    repeated = await service.mark_no_invoice(company, "owner-1", [receipt])
    assert repeated["updated"] == 0
    assert repeated["skipped"] == 1


@pytest.mark.asyncio
async def test_bank_receipt_included_and_source_filtered():
    """银行导入收入是经营收款：进入待开票，并按来源筛选，不污染平台口径。"""
    company = "c-rec-bank"
    await _setup_company(company)
    partner = await _seed_partner(company, "pt-a", "杭州甲客户")
    bank_receipt = await _seed_entry(
        company,
        "bank-rec-1",
        amount="200.00",
        source="bank_import",
        partner_id=partner,
        billing_status="reconciled",
        counterparty="杭州乙公司",
        debit_code="1002",
    )
    await _seed_entry(company, "platform-rec-1", amount="100.00", partner_id=partner)
    # 发票导入凭证本身不是客户收款，不能重复计入
    await _seed_invoice(
        company, "inv-entry-1", invoice_number="INV-200", amount="200.00",
        partner_id=partner, buyer_name="杭州甲客户",
    )

    summary = await service.get_summary(company)
    assert summary["totals"]["receiptAmount"] == "300.00"

    bank_summary = await service.get_summary(company, source="bank")
    assert bank_summary["totals"]["receiptAmount"] == "200.00"
    platform_summary = await service.get_summary(company, source="platform")
    assert platform_summary["totals"]["receiptAmount"] == "100.00"

    detail = await service.get_detail(company, customer_id=partner, source="bank")
    entry = detail["entries"][0]
    assert entry["source"] == "bank_import"
    assert entry["sourceKey"] == "bank"
    assert entry["counterparty"] == "杭州乙公司"
    assert entry["invoiceState"] == "uninvoiced"

    invoice_entry = await _seed_invoice(
        company, "inv-entry-2", invoice_number="INV-200-B", amount="200.00",
        partner_id=partner, buyer_name="杭州甲客户",
    )
    await service.link_invoice(
        company, "owner-1", [bank_receipt], invoice_entry_id=invoice_entry
    )
    detail = await service.get_detail(company, customer_id=partner, source="bank")
    entry = detail["entries"][0]
    assert entry["billingStatus"] == "reconciled"
    assert entry["invoiceTrackingStatus"] == "has_invoice"
    assert entry["invoiceState"] == "invoiced"


@pytest.mark.asyncio
async def test_assign_customer_and_clear_keeps_summary_consistent():
    company = "c-rec-assign"
    await _setup_company(company)
    partner = await _seed_partner(company, "pt-a", "杭州甲客户")
    receipt = await _seed_entry(company, "rec-1", amount="88.00")

    assigned = await service.assign_customer(company, "owner-1", [receipt], partner)
    assert assigned["updated"] == 1
    summary = await service.get_summary(company)
    rows = {row["customerId"]: row for row in summary["customers"]}
    assert rows[partner]["receiptAmount"] == "88.00"
    assert service.UNASSIGNED_KEY not in rows

    cleared = await service.assign_customer(company, "owner-1", [receipt], "")
    assert cleared["updated"] == 1
    summary = await service.get_summary(company)
    rows = {row["customerId"]: row for row in summary["customers"]}
    assert rows[service.UNASSIGNED_KEY]["receiptAmount"] == "88.00"
    assert partner not in rows

    with pytest.raises(AccountingError) as exc:
        await service.assign_customer(company, "owner-1", [receipt], "pt-missing")
    assert exc.value.code == "PARTNER_INVALID"


@pytest.mark.asyncio
async def test_invalid_invoice_link_counts_as_uninvoiced():
    company = "c-rec-invalid-link"
    await _setup_company(company)
    partner = await _seed_partner(company, "pt-a", "杭州甲客户")
    await _seed_entry(
        company,
        "rec-1",
        amount="60.00",
        partner_id=partner,
        billing_status="has_invoice",
        invoice_number="INV-GONE",
        linked_invoice_entry_id="missing-entry",
    )

    summary = await service.get_summary(company)
    rows = {row["customerId"]: row for row in summary["customers"]}
    assert rows[partner]["uninvoicedAmount"] == "60.00"
    assert rows[partner]["invoicedAmount"] == "0.00"
    assert rows[partner]["invalidLinkCount"] == 1

    detail = await service.get_detail(company, customer_id=partner)
    entry = detail["entries"][0]
    assert entry["linkStatus"] == "invalid"
    assert entry["invoiceState"] == "uninvoiced"


@pytest.mark.asyncio
async def test_reconciled_status_is_not_overwritten_by_invoice_tracking():
    company = "c-rec-reconciled"
    await _setup_company(company)
    partner = await _seed_partner(company, "pt-a", "杭州甲客户")
    receipt = await _seed_entry(
        company, "rec-1", amount="113.00", partner_id=partner, billing_status="reconciled"
    )
    invoice_entry = await _seed_invoice(
        company, "inv-entry-1", invoice_number="INV-001", amount="113.00",
        partner_id=partner, buyer_name="杭州甲客户",
    )

    await service.link_invoice(company, "owner-1", [receipt], invoice_entry_id=invoice_entry)
    detail = await service.get_detail(company, customer_id=partner)
    assert detail["entries"][0]["billingStatus"] == "reconciled"
    assert detail["entries"][0]["invoiceState"] == "invoiced"

    await service.unlink_invoice(company, "owner-1", [receipt])
    detail = await service.get_detail(company, customer_id=partner)
    assert detail["entries"][0]["billingStatus"] == "reconciled"
    assert detail["entries"][0]["invoiceState"] == "uninvoiced"

    marked = await service.mark_no_invoice(company, "owner-1", [receipt])
    assert marked["updated"] == 1
    detail = await service.get_detail(company, customer_id=partner)
    entry = detail["entries"][0]
    # 银行对账状态保持 reconciled；开票结论写独立字段，不再被对账状态拦截。
    assert entry["billingStatus"] == "reconciled"
    assert entry["invoiceTrackingStatus"] == "no_invoice"
    assert entry["invoiceState"] == "no_invoice"


def test_summary_route_is_registered(client, auth_headers):
    response = client.get(
        "/api/receivable-invoice/summary",
        params={"month_from": "2026-10", "month_to": "2026-10"},
        headers=auth_headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert "totals" in body and "customers" in body
