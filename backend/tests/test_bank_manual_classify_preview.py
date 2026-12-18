# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""银行流水「修改分类与记账明细」往来客商预览与显式 partnerId 落账回归测试。"""
import sqlite3
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

sqlite3.register_adapter(Decimal, lambda value: format(value, "f"))


async def _setup_company(company_id: str) -> None:
    from sqlalchemy import select

    from db.base import Base
    import db.models  # noqa: F401
    from db.models import Company
    from db.session import get_engine, session_scope
    from services.accounting_core_service import ensure_tenant

    engine = get_engine()
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    async with session_scope() as session:
        await ensure_tenant(session, company_id, "owner-1")
        company = (
            await session.execute(select(Company).where(Company.company_id == company_id))
        ).scalar_one()
        company.payload = {**(company.payload or {}), "taxId": "91330100MA2TEST002"}


async def _seed_statement(company_id: str, tx_date: str, description: str, amount: str) -> str:
    from sqlalchemy import select

    from db.models import SourceTransaction
    from db.session import session_scope
    from services.bank_service import _ensure_schema as ensure_bank_schema
    from services.bank_service import import_statements_core

    await ensure_bank_schema()
    async with session_scope() as session:
        await import_statements_core(
            session,
            company_id=company_id,
            user_id="owner-1",
            rows=[
                {
                    "transaction_date": tx_date,
                    "description": description,
                    "amount": amount,
                    "balance": "7749.84",
                }
            ],
            statement_id=f"upload-{company_id}-{tx_date}",
            request_id=f"req-stmt-{company_id}-{tx_date}",
        )
        stmt_id = str(
            (
                await session.execute(
                    select(SourceTransaction.external_key).where(
                        SourceTransaction.company_id == company_id,
                        SourceTransaction.source_type == "bank",
                    )
                )
            ).scalar_one()
        )
    return stmt_id


@pytest.mark.asyncio
async def test_manual_classify_preview_shows_posted_draft_fuzzy_and_future_balance():
    """复现海南广联达通场景：11 月草稿发票 + 期初相近名贷余 + 12 月合并凭证。"""
    from db.models import JournalEntry, JournalLine, Partner
    from db.session import session_scope
    from routers.bank import ManualClassifyPreviewRequest, manual_classify_preview
    from services.accounting_core_service import create_entry

    company_id = "c-manual-preview-gldt"
    await _setup_company(company_id)

    async with session_scope() as session:
        old_partner = Partner(
            id="pt-gldt-old",
            company_id=company_id,
            code="B0009",
            name="海南广联达通科技股份有限公司",
            type="both",
            is_active=False,
        )
        new_partner = Partner(
            id="pt-gldt-new",
            company_id=company_id,
            code="C0003",
            name="海南广联达通科技有限公司",
            type="customer",
            is_active=True,
        )
        session.add_all([old_partner, new_partner])

        opening = JournalEntry(
            id="opening-gldt-manual-preview-2026-10",
            company_id=company_id,
            entry_type="opening",
            status="posted",
            occurred_on=date(2026, 10, 1),
            period_start=date(2026, 10, 1),
            summary="2026 年 10 月期初余额",
            created_by="owner-1",
            metadata_json={"source": "opening_balance"},
        )
        session.add(opening)
        await session.flush()
        session.add_all(
            [
                JournalLine(
                    id="op-gldt-manual-preview-l1",
                    company_id=company_id,
                    journal_entry_id=opening.id,
                    line_no=1,
                    direction="credit",
                    account_id=f"acct-{company_id}-1122",
                    account_code="1122",
                    account_name="应收账款",
                    amount=Decimal("450.00"),
                    auxiliary={"partner_id": old_partner.id, "partner_name": old_partner.name},
                ),
                JournalLine(
                    id="op-gldt-manual-preview-l2",
                    company_id=company_id,
                    journal_entry_id=opening.id,
                    line_no=2,
                    direction="debit",
                    account_id=f"acct-{company_id}-1002",
                    account_code="1002",
                    account_name="银行存款",
                    amount=Decimal("450.00"),
                    auxiliary={},
                ),
            ]
        )

        # 2026-11 新名待过账草稿销项发票 2450（故意不带 auxiliary，验证只读兜底能识别草稿）
        await create_entry(
            session,
            {
                "id": "inv-gldt-manual-preview-2450",
                "source": "invoice_import",
                "sourceType": "invoice_import",
                "direction": "income",
                "amount": "2450.00",
                "title": f"发票-{new_partner.name}",
                "buyerName": new_partner.name,
                "category": "主营业务收入",
                "occurDate": "2026-11-25",
                "voucherLines": {
                    "debit": [{"accountCode": "1122", "accountName": "应收账款", "amount": "2450.00"}],
                    "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "2450.00"}],
                },
            },
            company_id=company_id,
            user_id="owner-1",
            request_id="req-inv-gldt-manual-preview-2450",
            confirm=False,
        )

        # 2026-12 已过账客商合并结转 450
        merge_je = JournalEntry(
            id="reclass-gldt-dec",
            company_id=company_id,
            entry_type="standard",
            status="posted",
            occurred_on=date(2026, 12, 1),
            period_start=date(2026, 12, 1),
            summary=f"客商合并结转：{old_partner.name} → {new_partner.name}",
            created_by="owner-1",
            metadata_json={"sourceType": "reclassification"},
        )
        session.add(merge_je)
        await session.flush()
        session.add_all(
            [
                JournalLine(
                    id="merge-gldt-l1",
                    company_id=company_id,
                    journal_entry_id=merge_je.id,
                    line_no=1,
                    direction="debit",
                    account_id=f"acct-{company_id}-1122",
                    account_code="1122",
                    account_name="应收账款",
                    amount=Decimal("450.00"),
                    auxiliary={"partner_id": old_partner.id, "partner_name": old_partner.name},
                ),
                JournalLine(
                    id="merge-gldt-l2",
                    company_id=company_id,
                    journal_entry_id=merge_je.id,
                    line_no=2,
                    direction="credit",
                    account_id=f"acct-{company_id}-1122",
                    account_code="1122",
                    account_name="应收账款",
                    amount=Decimal("450.00"),
                    auxiliary={"partner_id": new_partner.id, "partner_name": new_partner.name},
                ),
            ]
        )

    stmt_id = await _seed_statement(
        company_id,
        "2026-11-06",
        f"小额普通 | 附言: 回款 (对方: {new_partner.name})",
        "2000.00",
    )

    ctx = SimpleNamespace(company_id=company_id, user_id="owner-1", role="owner")
    async with session_scope() as session:
        res = await manual_classify_preview(
            ManualClassifyPreviewRequest(
                statement_id=stmt_id,
                direction="income",
                category="收回客户欠款",
                account_code="1122",
                account_name="应收账款",
                period="2026-11",
            ),
            ctx=ctx,
            session=session,
        )

    assert res["showPartnerPreview"] is True
    assert res["resolutionSource"] == "statement_exact"
    assert res["resolvedPartner"] == {
        "id": "pt-gldt-new",
        "name": "海南广联达通科技有限公司",
        "isNew": False,
    }
    assert res["postedSigned"] == "0.00"
    assert res["draftSigned"] == "2450.00"
    assert res["draftCount"] == 1
    assert res["afterSigned"] == "450.00"
    assert res["warning"] == ""
    assert res["futurePostedSigned"] == "-450.00"
    assert "后续期间已从「海南广联达通科技股份有限公司」合并结转" in res["futureNote"]
    assert res["fuzzyMatches"] == []
    assert res["voucherLines"][0]["direction"] == "debit"
    assert res["voucherLines"][0]["accountCode"] == "1002"
    assert res["voucherLines"][0]["amount"] == "2000.00"
    assert res["voucherLines"][1] == {
        "direction": "credit",
        "accountCode": "1122",
        "accountName": "应收账款",
        "amount": "2000.00",
        "partnerName": "海南广联达通科技有限公司",
    }


@pytest.mark.asyncio
async def test_manual_classify_preview_warns_when_offset_turns_balance_reverse():
    """1122 无欠款时选「收回客户欠款」2000，应提示形成贷方余额。"""
    from db.models import Partner
    from db.session import session_scope
    from routers.bank import ManualClassifyPreviewRequest, manual_classify_preview

    company_id = "c-manual-preview-reverse"
    await _setup_company(company_id)

    async with session_scope() as session:
        session.add(
            Partner(
                id="pt-rev-1",
                company_id=company_id,
                code="C-REV",
                name="海南测试科技有限公司",
                type="customer",
                is_active=True,
            )
        )

    stmt_id = await _seed_statement(
        company_id,
        "2026-11-08",
        "转账收入 (对方: 海南测试科技有限公司)",
        "2000.00",
    )
    ctx = SimpleNamespace(company_id=company_id, user_id="owner-1", role="owner")
    async with session_scope() as session:
        res = await manual_classify_preview(
            ManualClassifyPreviewRequest(
                statement_id=stmt_id,
                direction="income",
                category="收回客户欠款",
                account_code="1122",
                account_name="应收账款",
                period="2026-11",
            ),
            ctx=ctx,
            session=session,
        )

    assert res["showPartnerPreview"] is True
    assert res["afterSigned"] == "-2000.00"
    assert "贷方余额 ¥2,000.00" in res["warning"]


@pytest.mark.asyncio
async def test_confirm_suggestion_explicit_partner_id_binds_selected_partner_and_blocks_cross_tenant():
    """显式传入 partnerId 时应绑定指定客商（第三方代付），跨租户 partnerId 必须 422 拦断。"""
    from sqlalchemy import select

    from core.errors import AccountingError
    from db.models import JournalLine, Partner
    from db.session import session_scope
    from routers.bank import ConfirmSuggestionRequest, confirm_suggestion

    company_id = "c-manual-explicit-partner"
    other_company_id = "c-manual-other-tenant"
    await _setup_company(company_id)
    await _setup_company(other_company_id)

    async with session_scope() as session:
        session.add_all(
            [
                Partner(
                    id="pt-payer-a",
                    company_id=company_id,
                    code="C-A",
                    name="代付方甲有限公司",
                    type="customer",
                    is_active=True,
                ),
                Partner(
                    id="pt-target-b",
                    company_id=company_id,
                    code="C-B",
                    name="实际欠款乙有限公司",
                    type="customer",
                    is_active=True,
                ),
                Partner(
                    id="pt-foreign-c",
                    company_id=other_company_id,
                    code="C-FOREIGN",
                    name="外租户丙有限公司",
                    type="customer",
                    is_active=True,
                ),
            ]
        )

    stmt_id = await _seed_statement(
        company_id,
        "2026-11-10",
        "转账收入 | 附言: 代付货款 (对方: 代付方甲有限公司)",
        "1500.00",
    )
    ctx = SimpleNamespace(company_id=company_id, user_id="owner-1", role="owner")

    # 跨租户 partnerId 必须被拦断
    with pytest.raises(AccountingError) as exc_info:
        async with session_scope() as session:
            await confirm_suggestion(
                ConfirmSuggestionRequest(
                    statement_id=stmt_id,
                    type="new",
                    new_entry={
                        "title": "收乙公司欠款",
                        "category": "收回客户欠款",
                        "direction": "income",
                        "amount": 1500.00,
                        "occurDate": "2026-11-10",
                        "partnerId": "pt-foreign-c",
                    },
                ),
                ctx=ctx,
                request=None,
                session=session,
                idempotency_key="req-cross-tenant-partner",
            )
    assert exc_info.value.status_code == 422

    # 本公司显式 partnerId 正确绑定到乙公司
    async with session_scope() as session:
        resp = await confirm_suggestion(
            ConfirmSuggestionRequest(
                statement_id=stmt_id,
                type="new",
                new_entry={
                    "title": "收乙公司欠款",
                    "category": "收回客户欠款",
                    "direction": "income",
                    "amount": 1500.00,
                    "occurDate": "2026-11-10",
                    "partnerId": "pt-target-b",
                },
            ),
            ctx=ctx,
            request=None,
            session=session,
            idempotency_key="req-explicit-partner-b",
        )

    assert resp["status"] == "created"
    async with session_scope() as session:
        lines = (
            await session.execute(
                select(JournalLine).where(
                    JournalLine.company_id == company_id,
                    JournalLine.journal_entry_id == resp["entryId"],
                )
            )
        ).scalars().all()
    ar_line = next(line for line in lines if line.account_code == "1122")
    assert ar_line.auxiliary.get("partner_id") == "pt-target-b"
    assert ar_line.auxiliary.get("partner_name") == "实际欠款乙有限公司"


@pytest.mark.asyncio
async def test_manual_classify_preview_hides_panel_for_non_partner_or_person_advance_category():
    """非往来科目（5001 主营业务收入）与个人垫付报销类（2241 股东垫付报销）均不展示客商预览区。"""
    from db.session import session_scope
    from routers.bank import ManualClassifyPreviewRequest, manual_classify_preview

    company_id = "c-manual-hide-panel"
    await _setup_company(company_id)

    stmt_id = await _seed_statement(
        company_id,
        "2026-11-12",
        "转账支出 (对方: 张三)",
        "-300.00",
    )
    ctx = SimpleNamespace(company_id=company_id, user_id="owner-1", role="owner")
    async with session_scope() as session:
        rev_res = await manual_classify_preview(
            ManualClassifyPreviewRequest(
                statement_id=stmt_id,
                direction="income",
                category="主营业务收入",
                account_code="5001",
                account_name="主营业务收入",
            ),
            ctx=ctx,
            session=session,
        )
        person_res = await manual_classify_preview(
            ManualClassifyPreviewRequest(
                statement_id=stmt_id,
                direction="expense",
                category="股东垫付报销",
                account_code="2241",
                account_name="其他应付款",
            ),
            ctx=ctx,
            session=session,
        )

    assert rev_res["showPartnerPreview"] is False
    assert person_res["showPartnerPreview"] is False


@pytest.mark.asyncio
async def test_update_draft_unpaid_invoice_preserves_partner_auxiliary():
    """销项/进项发票草稿点「客户未付款 / 还没付款」走 update_draft 时，必须保留 1122/2202 客商辅助。"""
    from sqlalchemy import select

    from db.models import Invoice, JournalLine, Partner
    from db.session import session_scope
    from services.accounting_core_service import create_entry, update_draft

    company_id = "c-unpaid-invoice-keeps-partner"
    await _setup_company(company_id)

    async with session_scope() as session:
        cust = Partner(
            id="pt-cust-unpaid",
            company_id=company_id,
            code="C-UNPAID",
            name="海南广联达通科技有限公司",
            type="customer",
            is_active=True,
        )
        supp = Partner(
            id="pt-supp-unpaid",
            company_id=company_id,
            code="S-UNPAID",
            name="海口测试供应商有限公司",
            type="supplier",
            is_active=True,
        )
        session.add_all([cust, supp])
        await session.flush()

        await create_entry(
            session,
            {
                "id": "inv-sales-unpaid",
                "source": "invoice_import",
                "sourceType": "invoice_import",
                "direction": "income",
                "amount": "2450.00",
                "title": f"发票-{cust.name}",
                "buyer_name": cust.name,
                "category": "主营业务收入",
                "occurDate": "2026-11-25",
                "voucherLines": {
                    "debit": [
                        {
                            "accountCode": "1122",
                            "accountName": "应收账款",
                            "amount": "2450.00",
                            "auxiliary": {"partner_id": cust.id, "partner_name": cust.name},
                        }
                    ],
                    "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "2450.00"}],
                },
            },
            company_id=company_id,
            user_id="owner-1",
            request_id="req-create-sales-unpaid",
            confirm=False,
        )
        session.add(
            Invoice(
                id="inv-row-sales",
                company_id=company_id,
                entry_id="inv-sales-unpaid",
                direction="income",
                invoice_number="26460001",
                invoice_date=date(2026, 11, 25),
                buyer_name=cust.name,
                seller_name="测试开票方",
                amount_excl_tax=Decimal("2425.74"),
                tax_amount=Decimal("24.26"),
                amount_incl_tax=Decimal("2450.00"),
                partner_id=cust.id,
                dedup_fingerprint="26460001",
            )
        )

        await create_entry(
            session,
            {
                "id": "inv-purchase-unpaid",
                "source": "invoice_import",
                "sourceType": "invoice_import",
                "direction": "expense",
                "amount": "500.00",
                "title": f"发票-{supp.name}",
                "seller_name": supp.name,
                "category": "办公费",
                "occurDate": "2026-11-25",
                "voucherLines": {
                    "debit": [{"accountCode": "5602001", "accountName": "管理费用-办公费", "amount": "500.00"}],
                    "credit": [
                        {
                            "accountCode": "2241",
                            "accountName": "其他应付款",
                            "amount": "500.00",
                            "auxiliary": {"partner_id": supp.id, "partner_name": supp.name},
                        }
                    ],
                },
            },
            company_id=company_id,
            user_id="owner-1",
            request_id="req-create-purchase-unpaid",
            confirm=False,
        )
        session.add(
            Invoice(
                id="inv-row-purchase",
                company_id=company_id,
                entry_id="inv-purchase-unpaid",
                direction="expense",
                invoice_number="26460002",
                invoice_date=date(2026, 11, 25),
                buyer_name="本公司",
                seller_name=supp.name,
                amount_excl_tax=Decimal("500.00"),
                tax_amount=Decimal("0.00"),
                amount_incl_tax=Decimal("500.00"),
                partner_id=supp.id,
                dedup_fingerprint="26460002",
            )
        )

    async with session_scope() as session:
        await update_draft(
            session,
            "inv-sales-unpaid",
            {"payer": "company_account", "paymentStatus": "unpaid"},
            company_id=company_id,
            user_id="owner-1",
            request_id="req-update-sales-unpaid",
        )
        await update_draft(
            session,
            "inv-purchase-unpaid",
            {"payer": "company_account", "paymentStatus": "unpaid"},
            company_id=company_id,
            user_id="owner-1",
            request_id="req-update-purchase-unpaid",
        )

    async with session_scope() as session:
        sales_lines = (
            await session.execute(
                select(JournalLine).where(
                    JournalLine.company_id == company_id,
                    JournalLine.journal_entry_id == "inv-sales-unpaid",
                )
            )
        ).scalars().all()
        purchase_lines = (
            await session.execute(
                select(JournalLine).where(
                    JournalLine.company_id == company_id,
                    JournalLine.journal_entry_id == "inv-purchase-unpaid",
                )
            )
        ).scalars().all()

    ar_line = next(line for line in sales_lines if line.account_code == "1122")
    assert ar_line.auxiliary.get("partner_id") == cust.id
    assert ar_line.auxiliary.get("partner_name") == cust.name

    ap_line = next(line for line in purchase_lines if line.account_code in ("2202", "2241"))
    assert ap_line.auxiliary.get("partner_id") == supp.id
    assert ap_line.auxiliary.get("partner_name") == supp.name
