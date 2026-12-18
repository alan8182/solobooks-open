# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""结账向导第二步：待确认单据的借贷预览。

预览与落账必须同口径（preview == post），否则「认可入账」又会变成盲选。
已过账凭证改分类只能红冲重记，不能被静默改写。
"""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from core.errors import ENTRY_POSTED_IMMUTABLE, AccountingError
from db.base import Base
from db.models import JournalEntry, JournalLine
import db.models  # noqa: F401
from services.accounting_core_service import (
    create_entry,
    preview_voucher_lines,
    update_draft,
)


@pytest.fixture
async def preview_sessions():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        poolclass=StaticPool,
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


def expense_payload(
    entry_id: str = "preview-expense",
    *,
    category: str = "业务招待费",
    amount: str = "481.33",
) -> dict:
    """无付款人、无显式分录：走系统建议（贷银行存款），与待确认卡片一致。"""
    return {
        "id": entry_id,
        "direction": "expense",
        "amount": amount,
        "title": "腾讯云服务器",
        "category": category,
        "occurDate": "2026-08-18",
        "sourceType": "manual",
    }


async def _lines(session, entry_id: str) -> list[JournalLine]:
    return list(
        (
            await session.execute(
                select(JournalLine)
                .where(JournalLine.journal_entry_id == entry_id)
                .order_by(JournalLine.line_no)
            )
        ).scalars().all()
    )


def _preview_pairs(preview: dict) -> list[tuple[str, str, str]]:
    return sorted(
        [(direction, line["accountCode"], line["amount"])
         for direction in ("debit", "credit")
         for line in preview[direction]]
    )


def _written_pairs(lines: list[JournalLine]) -> list[tuple[str, str, str]]:
    return sorted((line.direction, line.account_code, f"{line.amount:.2f}") for line in lines)


@pytest.mark.asyncio
async def test_preview_boss_paid_expense_shows_account_and_person_partner(preview_sessions):
    async with preview_sessions() as session:
        async with session.begin():
            await create_entry(
                session,
                expense_payload(),
                company_id="c-preview",
                user_id="owner",
                request_id="req-preview-create",
                confirm=False,
            )
            preview = await preview_voucher_lines(
                session,
                "preview-expense",
                company_id="c-preview",
                payer="boss_personal",
            )

    assert preview["direction"] == "expense"
    assert preview["category"] == "业务招待费"
    assert preview["payer"] == "boss_personal"
    assert preview["amount"] == "481.33"
    assert preview["source"] == "rule"
    assert [line["accountCode"] for line in preview["debit"]] == ["5602002"]
    assert preview["debit"][0]["accountName"] == "管理费用-业务招待费"
    assert preview["debit"][0]["amount"] == "481.33"
    assert [line["accountCode"] for line in preview["credit"]] == ["2241"]
    # 垫付人的身份靠往来单位区分，预览必须显示出来
    assert preview["credit"][0]["partnerName"] == "股东"


@pytest.mark.asyncio
async def test_preview_category_change_moves_debit_account(preview_sessions):
    async with preview_sessions() as session:
        async with session.begin():
            await create_entry(
                session,
                expense_payload(),
                company_id="c-preview-cat",
                user_id="owner",
                request_id="req-preview-cat",
                confirm=False,
            )
            preview = await preview_voucher_lines(
                session,
                "preview-expense",
                company_id="c-preview-cat",
                payer="boss_personal",
                category="信息技术服务费",
            )

    assert preview["category"] == "信息技术服务费"
    assert preview["debit"][0]["accountCode"] == "5602015"
    assert preview["debit"][0]["accountName"] == "管理费用-信息技术服务费"
    assert preview["credit"][0]["accountCode"] == "2241"


@pytest.mark.asyncio
async def test_preview_falls_back_for_unknown_category(preview_sessions):
    async with preview_sessions() as session:
        async with session.begin():
            await create_entry(
                session,
                expense_payload(),
                company_id="c-preview-fallback",
                user_id="owner",
                request_id="req-preview-fallback",
                confirm=False,
            )
            preview = await preview_voucher_lines(
                session,
                "preview-expense",
                company_id="c-preview-fallback",
                payer="boss_personal",
                category="不存在的分类",
            )

    assert preview["source"] == "fallback"
    assert preview["debit"][0]["accountCode"] == "5602999"


@pytest.mark.asyncio
async def test_preview_unpaid_employee_and_prepaid_counterparties(preview_sessions):
    async with preview_sessions() as session:
        async with session.begin():
            await create_entry(
                session,
                expense_payload(),
                company_id="c-preview-payers",
                user_id="owner",
                request_id="req-preview-payers",
                confirm=False,
            )
            unpaid = await preview_voucher_lines(
                session,
                "preview-expense",
                company_id="c-preview-payers",
                payment_status="unpaid",
            )
            employee = await preview_voucher_lines(
                session,
                "preview-expense",
                company_id="c-preview-payers",
                payer="employee_personal:张三",
            )
            anonymous_employee = await preview_voucher_lines(
                session,
                "preview-expense",
                company_id="c-preview-payers",
                payer="employee_personal",
            )
            prepaid = await preview_voucher_lines(
                session,
                "preview-expense",
                company_id="c-preview-payers",
                payer="prepaid_deduct",
            )

    # 未付款：挂应付，往来对手是供应商，不显示个人
    assert unpaid["credit"][0]["accountCode"] == "2241"
    assert "partnerName" not in unpaid["credit"][0]
    # 具名员工：挂同名往来单位；裸 employee_personal 不知道是谁，不挂
    assert employee["credit"][0]["accountCode"] == "2241"
    assert employee["credit"][0]["partnerName"] == "张三"
    assert anonymous_employee["credit"][0]["accountCode"] == "2241"
    assert "partnerName" not in anonymous_employee["credit"][0]
    # 预存扣款：贷预付账款
    assert prepaid["credit"][0]["accountCode"] == "1123"


@pytest.mark.asyncio
async def test_preview_matches_draft_lines_written_by_update_draft(preview_sessions):
    async with preview_sessions() as session:
        async with session.begin():
            await create_entry(
                session,
                expense_payload(),
                company_id="c-preview-parity",
                user_id="owner",
                request_id="req-preview-parity",
                confirm=False,
            )
            preview = await preview_voucher_lines(
                session,
                "preview-expense",
                company_id="c-preview-parity",
                payer="boss_personal",
                category="信息技术服务费",
            )
            await update_draft(
                session,
                "preview-expense",
                {"payer": "boss_personal", "category": "信息技术服务费"},
                company_id="c-preview-parity",
                user_id="owner",
                request_id="req-preview-parity-update",
            )
            written = await _lines(session, "preview-expense")

    assert _preview_pairs(preview) == _written_pairs(written)
    person_line = next(line for line in written if line.account_code == "2241")
    assert (person_line.auxiliary or {}).get("partner_name") == "股东"


@pytest.mark.asyncio
async def test_preview_matches_reposted_posted_entry(preview_sessions):
    async with preview_sessions() as session:
        async with session.begin():
            await create_entry(
                session,
                expense_payload(),
                company_id="c-preview-posted",
                user_id="owner",
                request_id="req-preview-posted",
                confirm=True,
            )
            preview = await preview_voucher_lines(
                session,
                "preview-expense",
                company_id="c-preview-posted",
                payer="boss_personal",
                category="信息技术服务费",
            )
            reposted = await update_draft(
                session,
                "preview-expense",
                {
                    "payer": "boss_personal",
                    "category": "信息技术服务费",
                    "autoReverseRepost": True,
                },
                company_id="c-preview-posted",
                user_id="owner",
                request_id="req-preview-posted-update",
            )
            written = await _lines(session, reposted.id)
            original = await session.get(JournalEntry, "preview-expense")

    assert reposted.id != "preview-expense"
    assert reposted.status == "posted"
    assert original.status == "reversed"
    assert _preview_pairs(preview) == _written_pairs(written)
    person_line = next(line for line in written if line.account_code == "2241")
    assert (person_line.auxiliary or {}).get("partner_name") == "股东"


@pytest.mark.asyncio
async def test_posted_category_change_requires_auto_reverse_repost(preview_sessions):
    async with preview_sessions() as session:
        async with session.begin():
            await create_entry(
                session,
                expense_payload(),
                company_id="c-preview-locked",
                user_id="owner",
                request_id="req-preview-locked",
                confirm=True,
            )
            with pytest.raises(AccountingError) as excinfo:
                await update_draft(
                    session,
                    "preview-expense",
                    {"category": "信息技术服务费"},
                    company_id="c-preview-locked",
                    user_id="owner",
                    request_id="req-preview-locked-update",
                )
            assert excinfo.value.code == ENTRY_POSTED_IMMUTABLE
            original = await session.get(JournalEntry, "preview-expense")

    # 没有 autoReverseRepost：已过账凭证的借贷一个字都不能动
    assert original.status == "posted"


@pytest.mark.asyncio
async def test_posted_category_unchanged_only_updates_tracking_fields(preview_sessions):
    async with preview_sessions() as session:
        async with session.begin():
            await create_entry(
                session,
                expense_payload(),
                company_id="c-preview-same-cat",
                user_id="owner",
                request_id="req-preview-same-cat",
                confirm=True,
            )
            unchanged = await update_draft(
                session,
                "preview-expense",
                {"category": "业务招待费", "billingStatus": "reconciled"},
                company_id="c-preview-same-cat",
                user_id="owner",
                request_id="req-preview-same-cat-update",
            )
            lines = await _lines(session, "preview-expense")

    assert unchanged.id == "preview-expense"
    assert [line.account_code for line in lines] == ["5602002", "1002"]


@pytest.mark.asyncio
async def test_platform_fee_deduct_restores_gross_revenue_with_company_sales_vat_rate(preview_sessions):
    """第三方平台收款坐扣（还原毛收入）须按本公司销售征收率拆分 5001 与 2221026，不能误用供应商进项税率。"""
    payload = {
        "id": "inv-helipay-fee",
        "direction": "expense",
        "amount": "22.02",
        "title": "发票-广州合利宝支付科技有限公司",
        "category": "信息技术服务费",
        "occurDate": "2026-10-14",
        "sourceType": "invoice_import",
        "vatRate": "0.06",
        "vatAmount": "1.25",
    }
    async with preview_sessions() as session:
        async with session.begin():
            await create_entry(
                session,
                payload,
                company_id="c-platform-fee",
                user_id="owner",
                request_id="req-platform-fee-create",
                confirm=False,
            )
            preview = await preview_voucher_lines(
                session,
                "inv-helipay-fee",
                company_id="c-platform-fee",
                payer="platform_fee_deduct",
            )
            await update_draft(
                session,
                "inv-helipay-fee",
                {"payer": "platform_fee_deduct"},
                company_id="c-platform-fee",
                user_id="owner",
                request_id="req-platform-fee-update",
            )
            written = await _lines(session, "inv-helipay-fee")

    assert _preview_pairs(preview) == [
        ("credit", "2221026", "0.22"),
        ("credit", "5001", "21.80"),
        ("debit", "5602015", "22.02"),
    ]
    assert _preview_pairs(preview) == _written_pairs(written)


@pytest.mark.asyncio
async def test_platform_fee_receivable_credits_1122_and_warns_when_balance_insufficient(preview_sessions):
    """平台坐扣冲应收贷记 1122；当 1122 已过账余额不足时给出提示，有足够应收余额后告警消失。"""
    fee_payload = {
        "id": "inv-helipay-recv",
        "direction": "expense",
        "amount": "22.02",
        "title": "发票-广州合利宝支付科技有限公司",
        "category": "信息技术服务费",
        "occurDate": "2026-10-14",
        "sourceType": "invoice_import",
    }
    async with preview_sessions() as session:
        async with session.begin():
            await create_entry(
                session,
                fee_payload,
                company_id="c-platform-recv",
                user_id="owner",
                request_id="req-recv-create",
                confirm=False,
            )
            warn_preview = await preview_voucher_lines(
                session,
                "inv-helipay-recv",
                company_id="c-platform-recv",
                payer="platform_fee_receivable",
            )

    assert _preview_pairs(warn_preview) == [
        ("credit", "1122", "22.02"),
        ("debit", "5602015", "22.02"),
    ]
    assert any(w["code"] == "RECEIVABLE_BALANCE_INSUFFICIENT" for w in warn_preview["warnings"])

    async with preview_sessions() as session:
        async with session.begin():
            await create_entry(
                session,
                {
                    "id": "sales-unpaid-700",
                    "direction": "income",
                    "amount": "700.00",
                    "title": "客户全额销项发票",
                    "category": "主营业务收入",
                    "paymentStatus": "unpaid",
                    "occurDate": "2026-10-10",
                    "sourceType": "manual",
                },
                company_id="c-platform-recv",
                user_id="owner",
                request_id="req-sales-unpaid",
                confirm=True,
            )
            ok_preview = await preview_voucher_lines(
                session,
                "inv-helipay-recv",
                company_id="c-platform-recv",
                payer="platform_fee_receivable",
            )

    assert not any(w["code"] == "RECEIVABLE_BALANCE_INSUFFICIENT" for w in ok_preview["warnings"])


@pytest.mark.asyncio
async def test_switching_posted_non_bank_payer_to_platform_fee_deduct_reverses_and_reposts(preview_sessions):
    """已过账非公户凭证（如老板垫付）改选「平台坐扣」时，必须红冲原凭证并重记为 5001+2221026。"""
    payload = {
        "id": "inv-helipay-posted",
        "direction": "expense",
        "amount": "22.02",
        "title": "发票-广州合利宝支付科技有限公司",
        "category": "信息技术服务费",
        "payer": "boss_personal",
        "occurDate": "2026-10-14",
        "sourceType": "invoice_import",
    }
    async with preview_sessions() as session:
        async with session.begin():
            await create_entry(
                session,
                payload,
                company_id="c-platform-repost",
                user_id="owner",
                request_id="req-repost-1",
                confirm=True,
            )
            reposted = await update_draft(
                session,
                "inv-helipay-posted",
                {"payer": "platform_fee_deduct", "autoReverseRepost": True},
                company_id="c-platform-repost",
                user_id="owner",
                request_id="req-repost-2",
            )
            original = await session.get(JournalEntry, "inv-helipay-posted")
            written = await _lines(session, reposted.id)

    assert reposted.id != "inv-helipay-posted"
    assert reposted.status == "posted"
    assert original.status == "reversed"
    assert _written_pairs(written) == [
        ("credit", "2221026", "0.22"),
        ("credit", "5001", "21.80"),
        ("debit", "5602015", "22.02"),
    ]


@pytest.mark.asyncio
async def test_preview_matches_update_draft_when_resetting_unreconciled_invoice_draft(preview_sessions):
    """未对账销项/进项发票草稿切回公户且清空 paymentStatus 时，预览与落账同为 1122/2241。"""
    async with preview_sessions() as session:
        async with session.begin():
            await create_entry(
                session,
                {
                    "id": "preview-inv-income",
                    "direction": "income",
                    "amount": "2450.00",
                    "title": "发票-客户A",
                    "buyerName": "客户A",
                    "category": "主营业务收入",
                    "occurDate": "2026-11-25",
                    "source": "invoice_import",
                    "sourceType": "invoice_import",
                    "billingStatus": "has_invoice",
                    "paymentStatus": "unpaid",
                    "payer": "company_account",
                    "voucherLines": {
                        "debit": [{"accountCode": "1122", "accountName": "应收账款", "amount": "2450.00"}],
                        "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "2450.00"}],
                    },
                },
                company_id="c-preview-inv-reset",
                user_id="owner",
                request_id="req-preview-inv-in",
                confirm=False,
            )
            await create_entry(
                session,
                {
                    "id": "preview-inv-expense",
                    "direction": "expense",
                    "amount": "300.00",
                    "title": "发票-供应商B",
                    "merchant": "供应商B",
                    "category": "信息技术服务费",
                    "occurDate": "2026-11-25",
                    "source": "invoice_import",
                    "sourceType": "invoice_import",
                    "billingStatus": "has_invoice",
                    "payer": "boss_personal",
                    "voucherLines": {
                        "debit": [{"accountCode": "5602015", "accountName": "管理费用-信息技术服务费", "amount": "300.00"}],
                        "credit": [{"accountCode": "2241", "accountName": "其他应付款", "amount": "300.00"}],
                    },
                },
                company_id="c-preview-inv-reset",
                user_id="owner",
                request_id="req-preview-inv-ex",
                confirm=False,
            )

            preview_in = await preview_voucher_lines(
                session,
                "preview-inv-income",
                company_id="c-preview-inv-reset",
                payer="company_account",
                payment_status="",
            )
            await update_draft(
                session,
                "preview-inv-income",
                {"paymentStatus": None, "payer": "company_account"},
                company_id="c-preview-inv-reset",
                user_id="owner",
                request_id="req-preview-inv-in-upd",
            )
            written_in = await _lines(session, "preview-inv-income")

            preview_ex = await preview_voucher_lines(
                session,
                "preview-inv-expense",
                company_id="c-preview-inv-reset",
                payer="company_account",
                payment_status="",
            )
            await update_draft(
                session,
                "preview-inv-expense",
                {"paymentStatus": None, "payer": "company_account"},
                company_id="c-preview-inv-reset",
                user_id="owner",
                request_id="req-preview-inv-ex-upd",
            )
            written_ex = await _lines(session, "preview-inv-expense")

    assert _preview_pairs(preview_in) == _written_pairs(written_in)
    assert any(line.direction == "debit" and line.account_code == "1122" for line in written_in)
    assert _preview_pairs(preview_ex) == _written_pairs(written_ex)
    assert any(line.direction == "credit" and line.account_code == "2241" for line in written_ex)
