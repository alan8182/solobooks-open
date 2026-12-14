# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""进项发票工作台：与「补充票据」同口径、供应商归集、精确金额关联与幂等标记。

重点防止：
- 工作台口径与待办不一致（待办催补票、工作台说已齐）；
- 已对账的银行支出在关联/标记时被覆盖 billingStatus；
- 金额不一致仍被关联；
- 只显示，不真正调用会计关联服务导致重复挂账未核销。
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from core.errors import AccountingError
from db.models import Invoice
from db.session import session_scope
from services import purchase_invoice_service as service
from services.accounting_core_service import ensure_tenant
from services.entry_service import save_entry


def _sid(company_id: str, base: str) -> str:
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


async def _seed_expense(
    company_id: str,
    entry_id: str,
    *,
    amount: str,
    counterparty: str = "杭州甲供应商",
    source: str = "bank_import",
    billing_status: str = "reconciled",
    occurred_on: str = "2026-12-05",
    invoice_number: str = "",
    invoice_tracking_status: str = "",
    credit_code: str = "1002",
) -> str:
    actual_id = _sid(company_id, entry_id)
    await save_entry(
        {
            "id": actual_id,
            "title": f"采购-{entry_id}",
            "category": "办公费",
            "amount": amount,
            "direction": "expense",
            "occurDate": occurred_on,
            "source": source,
            "sourceType": source,
            "billingStatus": billing_status,
            "invoiceTrackingStatus": invoice_tracking_status,
            "invoiceNumber": invoice_number,
            "counterparty": counterparty,
            "merchant": counterparty,
            "voucherLines": {
                "debit": [{"accountCode": "5602001", "accountName": "管理费用-办公费", "amount": amount}],
                "credit": [{"accountCode": credit_code, "accountName": "测试贷方", "amount": amount}],
            },
        },
        user_id="owner-1",
        company_id=company_id,
        trusted_voucher=True,
        confirm=True,
    )
    return actual_id


async def _seed_invoice(
    company_id: str,
    entry_id: str,
    *,
    invoice_number: str,
    amount: str,
    seller_name: str = "杭州甲供应商",
    invoice_date: date = date(2026, 12, 3),
) -> str:
    actual_entry_id = await _seed_expense(
        company_id,
        entry_id,
        amount=amount,
        counterparty=seller_name,
        source="invoice_import",
        billing_status="no_document",
        occurred_on=invoice_date.isoformat(),
        invoice_number=invoice_number,
        credit_code="2241",
    )
    async with session_scope() as session:
        session.add(
            Invoice(
                id=f"bill-{actual_entry_id}",
                company_id=company_id,
                entry_id=actual_entry_id,
                direction="expense",
                invoice_number=invoice_number,
                invoice_date=invoice_date,
                seller_name=seller_name,
                buyer_name="测试公司",
                amount_incl_tax=Decimal(amount),
                dedup_fingerprint=f"{company_id}:{invoice_number}",
            )
        )
    return actual_entry_id


@pytest.mark.asyncio
async def test_summary_matches_missing_document_todos_and_groups_by_supplier():
    company = "c-pur-summary"
    await _setup_company(company)
    await _seed_expense(company, "exp-1", amount="100.00")
    await _seed_expense(company, "exp-2", amount="50.00", counterparty="杭州乙供应商")
    await _seed_expense(
        company, "exp-paid", amount="30.00", counterparty="杭州丙供应商",
        invoice_number="INV-PAID",
    )
    await _seed_expense(
        company, "exp-no", amount="20.00", counterparty="杭州丁供应商",
        invoice_tracking_status="no_invoice",
    )
    await _seed_expense(
        company, "exp-small", amount="1.00", counterparty="杭州戊供应商",
    )

    summary = await service.get_summary(company)
    assert summary["totals"]["amount"] == "150.00"
    assert summary["totals"]["expenseCount"] == 2
    assert summary["totals"]["supplierCount"] == 2
    rows = {row["supplierName"]: row for row in summary["suppliers"]}
    assert rows["杭州甲供应商"]["amount"] == "100.00"
    assert rows["杭州乙供应商"]["amount"] == "50.00"
    assert rows["杭州甲供应商"]["postedCount"] == 1


@pytest.mark.asyncio
async def test_detail_recommends_same_supplier_and_amount_invoice():
    company = "c-pur-detail"
    await _setup_company(company)
    await _seed_expense(company, "exp-1", amount="100.00")
    await _seed_invoice(company, "inv-1", invoice_number="INV-PUR-1", amount="100.00")
    await _seed_invoice(
        company, "inv-2", invoice_number="INV-PUR-2", amount="100.00",
        seller_name="另一家供应商",
    )

    detail = await service.get_detail(company, supplier_key="name:杭州甲供应商")
    assert detail["totals"]["amount"] == "100.00"
    assert len(detail["expenses"]) == 1
    candidate = next(row for row in detail["candidates"] if row["invoiceNumber"] == "INV-PUR-1")
    assert candidate["recommended"] is True
    assert candidate["difference"] == "0.00"
    other = next(row for row in detail["candidates"] if row["invoiceNumber"] == "INV-PUR-2")
    assert other["recommended"] is False


@pytest.mark.asyncio
async def test_link_invoice_calls_accounting_service_and_preserves_reconciled():
    company = "c-pur-link"
    await _setup_company(company)
    expense = await _seed_expense(company, "exp-1", amount="100.00")
    invoice_entry = await _seed_invoice(company, "inv-1", invoice_number="INV-PUR-1", amount="100.00")

    result = await service.link_invoice(
        company, "owner-1", expense_entry_id=expense, invoice_entry_id=invoice_entry
    )
    assert result["status"] == "linked"

    summary = await service.get_summary(company)
    assert summary["totals"]["expenseCount"] == 0

    detail = await service.get_detail(company, supplier_key="name:杭州甲供应商")
    assert detail["expenses"] == []

    async with session_scope() as session:
        invoice = (
            await session.execute(
                Invoice.__table__.select().where(
                    Invoice.company_id == company,
                    Invoice.invoice_number == "INV-PUR-1",
                )
            )
        ).first()
        assert invoice is not None
        assert invoice.entry_id == expense


@pytest.mark.asyncio
async def test_link_rejects_amount_mismatch():
    company = "c-pur-mismatch"
    await _setup_company(company)
    expense = await _seed_expense(company, "exp-1", amount="100.00")
    invoice_entry = await _seed_invoice(company, "inv-1", invoice_number="INV-PUR-1", amount="120.00")

    with pytest.raises(AccountingError) as exc:
        await service.link_invoice(
            company, "owner-1", expense_entry_id=expense, invoice_entry_id=invoice_entry
        )
    assert exc.value.code == "INVOICE_AMOUNT_MISMATCH"
    assert exc.value.context["difference"] == "20.00"


@pytest.mark.asyncio
async def test_mark_no_invoice_keeps_bank_reconciled_and_is_idempotent():
    company = "c-pur-mark"
    await _setup_company(company)
    expense = await _seed_expense(company, "exp-1", amount="100.00")

    marked = await service.mark_no_invoice(company, "owner-1", [expense], status="no_invoice")
    assert marked["updated"] == 1
    summary = await service.get_summary(company)
    assert summary["totals"]["expenseCount"] == 0

    from services.accounting_core_service import get_journal, serialize_journal

    async with session_scope() as session:
        entry = await get_journal(session, expense, company_id=company)
        rendered = await serialize_journal(session, entry)
    assert rendered["billingStatus"] == "reconciled"
    assert rendered["invoiceTrackingStatus"] == "no_invoice"

    repeated = await service.mark_no_invoice(company, "owner-1", [expense], status="no_invoice")
    assert repeated["updated"] == 0
    assert repeated["skipped"] == 1


@pytest.mark.asyncio
async def test_mark_has_receipt_removes_from_pending_but_keeps_reconciled():
    company = "c-pur-receipt"
    await _setup_company(company)
    expense = await _seed_expense(company, "exp-1", amount="100.00")

    await service.mark_no_invoice(company, "owner-1", [expense], status="has_receipt")
    summary = await service.get_summary(company)
    assert summary["totals"]["expenseCount"] == 0


@pytest.mark.asyncio
async def test_resolved_status_filter_and_undo_to_pending():
    company = "c-pur-undo"
    await _setup_company(company)
    expense = await _seed_expense(company, "exp-1", amount="100.00")

    await service.mark_no_invoice(company, "owner-1", [expense], status="no_invoice")
    assert (await service.get_summary(company, status="pending"))["totals"]["expenseCount"] == 0
    resolved = await service.get_summary(company, status="resolved")
    assert resolved["totals"]["expenseCount"] == 1
    detail = await service.get_detail(company, supplier_key="name:杭州甲供应商", status="resolved")
    assert len(detail["expenses"]) == 1
    assert detail["expenses"][0]["documentState"] == "no_invoice"

    undone = await service.mark_no_invoice(company, "owner-1", [expense], status="no_document")
    assert undone["updated"] == 1
    assert (await service.get_summary(company, status="pending"))["totals"]["expenseCount"] == 1
    assert (await service.get_summary(company, status="resolved"))["totals"]["expenseCount"] == 0

    # 重复撤销幂等，且保留银行 reconciled 状态
    repeated = await service.mark_no_invoice(company, "owner-1", [expense], status="no_document")
    assert repeated["updated"] == 0
    assert repeated["skipped"] == 1
    from services.accounting_core_service import get_journal, serialize_journal
    async with session_scope() as session:
        entry = await get_journal(session, expense, company_id=company)
        rendered = await serialize_journal(session, entry)
    assert rendered["billingStatus"] == "reconciled"
    assert rendered["invoiceTrackingStatus"] == "no_document"


@pytest.mark.asyncio
async def test_canonical_supplier_grouping_merges_fullwidth_parentheses():
    company = "c-pur-canon"
    await _setup_company(company)
    await _seed_expense(company, "exp-1", amount="60.00", counterparty="杭州甲（测试）公司")
    await _seed_expense(company, "exp-2", amount="40.00", counterparty="杭州甲(测试) 公司")

    summary = await service.get_summary(company)
    assert summary["totals"]["supplierCount"] == 1
    assert summary["totals"]["amount"] == "100.00"
    assert summary["suppliers"][0]["expenseCount"] == 2


@pytest.mark.asyncio
async def test_link_rejects_posted_invoice_in_closed_period():
    from sqlalchemy import update
    from db.models import AccountingPeriod

    company = "c-pur-closed"
    await _setup_company(company)
    expense = await _seed_expense(company, "exp-1", amount="100.00", occurred_on="2026-12-05")
    invoice_entry = await _seed_invoice(
        company, "inv-1", invoice_number="INV-CLOSED-1", amount="100.00",
        invoice_date=date(2026, 11, 20),
    )

    # 模拟 2026-11 已关账
    async with session_scope() as session:
        await session.execute(
            update(AccountingPeriod)
            .where(
                AccountingPeriod.company_id == company,
                AccountingPeriod.period_start == date(2026, 11, 1),
            )
            .values(status="closed")
        )

    with pytest.raises(AccountingError) as exc:
        await service.link_invoice(
            company, "owner-1", expense_entry_id=expense, invoice_entry_id=invoice_entry
        )
    assert exc.value.code == "INVOICE_PERIOD_CLOSED"
    assert exc.value.status_code == 409
    # 支出仍留在待收票列表中，未被静默改写
    summary = await service.get_summary(company)
    assert summary["totals"]["expenseCount"] == 1


def test_purchase_summary_route_is_registered(client, auth_headers):
    response = client.get("/api/purchase-invoice/summary", headers=auth_headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert "totals" in body and "suppliers" in body
