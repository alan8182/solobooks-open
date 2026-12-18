# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""发票「前期已付款入账」：跨期候选检测与挂接。

场景：DeepSeek 充值即开票——5-31 公户付款已被自动入账为费用（过账、当月关账），
6-02 收到发票生成挂账草稿（借 费用 / 贷 2241）。挂接后发票主数据迁到前期凭证、
草稿删除、6 月不再重复入账；候选检测必须排除金额不符/日期晚于发票/已冲销/
发票本体/已被其他发票占用的凭证。
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

import db.models  # noqa: F401
from core.errors import AccountingError
from db.base import Base
from db.models import AuditEvent, ChartAccount, Invoice, JournalEntry, JournalLine, LegacyEntryProjection, Partner
from services.accounting_core_service import (
    _partner_account_debit_balance,
    create_entry,
    ensure_tenant,
    period_close_checks,
    post_journal,
    preview_voucher_lines,
    update_draft,
)
from services.invoice_prior_payment_service import (
    find_advance_offset_candidates,
    find_duplicate_prior_payment_invoices,
    find_prepaid_offset_candidates,
    find_prior_payment_candidates,
    link_prior_payment,
    list_company_advance_offset_pool,
)

COMPANY = "c-prior"
SELLER = "杭州深度求索人工智能基础技术研究有限公司"


@pytest.fixture
async def sessions():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        poolclass=StaticPool,
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.exec_driver_sql(
            "CREATE TABLE bank_statements ("
            "id TEXT PRIMARY KEY, company_id TEXT NOT NULL, transaction_date TEXT NOT NULL, "
            "description TEXT NOT NULL, amount NUMERIC(20,2) NOT NULL, "
            "balance NUMERIC(20,2) NOT NULL, statement_id TEXT NOT NULL, "
            "matched_entry_id TEXT, description_normalized INTEGER NOT NULL, created_at TEXT NOT NULL, "
            "transaction_reference TEXT, source_row_index INTEGER)"
        )
        await connection.exec_driver_sql(
            "CREATE TABLE bank_statement_matches (statement_id TEXT, company_id TEXT, entry_id TEXT, "
            "previous_billing_status TEXT, previous_payment_date TEXT, created_at TEXT, "
            "PRIMARY KEY(statement_id,entry_id))"
        )
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


def prior_payment_payload(
    entry_id: str = "prior-pay-1",
    *,
    occurred: str = "2026-05-31",
    amount: str = "500.00",
    title: str | None = None,
) -> dict:
    """付款月被系统规则入账的费用凭证：借 费用 / 贷 1002（已过账）。"""
    return {
        "id": entry_id,
        "direction": "expense",
        "amount": amount,
        "title": title or ("信息技术服务费-" + occurred),
        "category": "其他支出",
        "occurDate": occurred,
        "sourceType": "bank_import",
        "source": "bank_import",
        "voucherLines": {
            "debit": [{"accountCode": "5602999", "accountName": "管理费用-其他", "amount": amount}],
            "credit": [{"accountCode": "1002", "accountName": "银行存款", "amount": amount}],
        },
    }


def invoice_draft_payload(
    entry_id: str = "invoice-draft-1",
    *,
    occurred: str = "2026-06-02",
    amount: str = "500.00",
    invoice_number: str = "26332000004655508586",
) -> dict:
    """收票月挂账草稿：借 费用 / 贷 2241（未过账）。"""
    return {
        "id": entry_id,
        "direction": "expense",
        "amount": amount,
        "title": f"发票-{SELLER}",
        "category": "其他支出",
        "occurDate": occurred,
        "sourceType": "invoice_import",
        "source": "invoice_import",
        "invoiceNumber": invoice_number,
        "voucherLines": {
            "debit": [{"accountCode": "5602999", "accountName": "管理费用-其他", "amount": amount}],
            "credit": [{"accountCode": "2241", "accountName": "其他应付款-发票待付款", "amount": amount}],
        },
    }


async def add_invoice_row(
    session,
    entry_id: str,
    invoice_id: str = "inv-prior-1",
    *,
    seller_name: str = SELLER,
    invoice_date: date = date(2026, 6, 2),
    amount: str = "500.00",
) -> None:
    session.add(
        Invoice(
            id=invoice_id,
            company_id=COMPANY,
            entry_id=entry_id,
            direction="expense",
            invoice_number="26332000004655508586",
            invoice_date=invoice_date,
            seller_name=seller_name,
            amount_excl_tax=Decimal(amount) * Decimal("0.9434"),
            tax_amount=Decimal(amount) - Decimal(amount) * Decimal("0.9434"),
            amount_incl_tax=Decimal(amount),
            dedup_fingerprint=f"fp-{invoice_id}",
        )
    )


async def link_statement_description(session, entry_id: str, description: str, statement_id: str = "bs-1") -> None:
    """给前期付款凭证挂上流水描述（模拟银行导入后的匹配现状）。"""
    await session.execute(
        text(
            "INSERT INTO bank_statements (id, company_id, transaction_date, description, amount, "
            "balance, statement_id, matched_entry_id, description_normalized, created_at) "
            "VALUES (:id, :cid, '2026-05-31 10:22:55', :desc, -500.00, 0.00, :sid, :eid, 0, '2026-05-31')"
        ),
        {"id": statement_id, "cid": COMPANY, "desc": description, "sid": statement_id, "eid": entry_id},
    )
    await session.execute(
        text(
            "INSERT INTO bank_statement_matches (statement_id, company_id, entry_id, "
            "previous_billing_status, previous_payment_date, created_at) "
            "VALUES (:sid, :cid, :eid, NULL, NULL, '2026-05-31')"
        ),
        {"sid": statement_id, "cid": COMPANY, "eid": entry_id},
    )


@pytest.mark.asyncio
async def test_candidates_find_cross_period_payment_and_rank_by_counterparty(sessions):
    """跨期命中：5 月付款 → 6 月发票；流水对方含销方名时排强置信。"""
    async with sessions() as session:
        async with session.begin():
            await create_entry(
                session, prior_payment_payload(), company_id=COMPANY, user_id="owner",
                request_id="req-create-prior", confirm=True,
            )
            await create_entry(
                session, invoice_draft_payload(), company_id=COMPANY, user_id="owner",
                request_id="req-create-draft", confirm=False,
            )
            await add_invoice_row(session, "invoice-draft-1")
            await link_statement_description(
                session, "prior-pay-1", "汇兑 | 附言: 往来款 (对方: " + SELLER + ")"
            )
            result = await find_prior_payment_candidates(session, company_id=COMPANY, invoice_entry_id="invoice-draft-1")

    candidates = result["candidates"]
    assert len(candidates) == 1
    assert candidates[0]["entryId"] == "prior-pay-1"
    assert candidates[0]["occurredOn"] == "2026-05-31"
    assert candidates[0]["status"] == "posted"
    assert candidates[0]["confidence"] == "counterparty"
    assert "杭州深度求索" in candidates[0]["statementDescription"]


@pytest.mark.asyncio
async def test_candidates_exclude_irrelevant_entries(sessions):
    """排除：金额不符 / 日期晚于发票 / 已冲销 / 发票本体 / 归档底稿 / 已被其他发票占用。"""
    async with sessions() as session:
        async with session.begin():
            # 合规付款（唯一应命中的）
            await create_entry(
                session, prior_payment_payload(), company_id=COMPANY, user_id="owner",
                request_id="req-1", confirm=True,
            )
            # 金额不符
            wrong_amount = prior_payment_payload("prior-wrong-amount", amount="480.00")
            await create_entry(session, wrong_amount, company_id=COMPANY, user_id="owner",
                               request_id="req-2", confirm=True)
            # 日期晚于发票日（6 月之后才付款）
            late = prior_payment_payload("prior-late", occurred="2026-06-10")
            await create_entry(session, late, company_id=COMPANY, user_id="owner",
                               request_id="req-3", confirm=True)
            # 发票本体（另一张发票的挂账凭证，同金额）
            other_draft = invoice_draft_payload("other-invoice-draft", invoice_number="11111111111111111111")
            await create_entry(session, other_draft, company_id=COMPANY, user_id="owner",
                               request_id="req-4", confirm=False)
            # 归档底稿（不参与配对）
            archive_only = prior_payment_payload("prior-archive", occurred="2026-05-30")
            archive_only["isArchiveOnly"] = True
            await create_entry(session, archive_only, company_id=COMPANY, user_id="owner",
                               request_id="req-5", confirm=True)
            # 已被其他发票占用的付款凭证（投影 payload 带发票号）
            occupied = prior_payment_payload("prior-occupied", occurred="2026-05-29")
            await create_entry(session, occupied, company_id=COMPANY, user_id="owner",
                               request_id="req-6", confirm=True)
            await create_entry(
                session, invoice_draft_payload(), company_id=COMPANY, user_id="owner",
                request_id="req-7", confirm=False,
            )
            await add_invoice_row(session, "invoice-draft-1")
            projection = await session.get(LegacyEntryProjection, "prior-occupied")
            projection.payload = '{"invoiceNumber": "11111111111111111111"}'
            result = await find_prior_payment_candidates(session, company_id=COMPANY, invoice_entry_id="invoice-draft-1")

    entry_ids = [c["entryId"] for c in result["candidates"]]
    assert "prior-pay-1" in entry_ids
    for excluded in ("prior-wrong-amount", "prior-late", "other-invoice-draft", "prior-archive", "prior-occupied"):
        assert excluded not in entry_ids, excluded


@pytest.mark.asyncio
async def test_candidates_generic_word_overlap_is_not_text_confidence(sessions):
    """回归 2026-10 误报：「报销」两字交集曾把无关的报销付款推成中置信建议。

    王翼 10-31 的发票（¥300）被挂到 6-26「报销垫付款-发票-深圳市腾讯」——
    两份摘要只有「报销」一词相同。通用词交集必须降级为 amount_only，
    由「前期已付款」列表人工判断，不当强建议推给用户。
    """
    async with sessions() as session:
        async with session.begin():
            await create_entry(
                session,
                prior_payment_payload(
                    "prior-baoxiao-626",
                    occurred="2026-06-26",
                    amount="300.00",
                    title="报销垫付款-发票-深圳市腾讯计算机系统有限公司",
                ),
                company_id=COMPANY, user_id="owner", request_id="req-1", confirm=True,
            )
            await create_entry(
                session,
                invoice_draft_payload("invoice-draft-wangyi", occurred="2026-10-31", amount="300.00"),
                company_id=COMPANY, user_id="owner", request_id="req-2", confirm=False,
            )
            await add_invoice_row(
                session, "invoice-draft-wangyi", invoice_id="inv-wangyi",
                seller_name="王翼", invoice_date=date(2026, 10, 31), amount="300.00",
            )
            await link_statement_description(
                session, "prior-baoxiao-626", "汇兑 | 附言: 报销微信开放平台认证费用 (对方: 杨云飞)",
                statement_id="bs-baoxiao",
            )
            result = await find_prior_payment_candidates(
                session, company_id=COMPANY, invoice_entry_id="invoice-draft-wangyi"
            )

    candidates = result["candidates"]
    assert len(candidates) == 1
    assert candidates[0]["confidence"] == "amount_only"


@pytest.mark.asyncio
async def test_candidates_exclude_reversed_payment(sessions):
    """已冲销的付款凭证不能作为挂接目标（挂上去会指向无效凭证）。"""
    from services.accounting_core_service import reverse_journal

    async with sessions() as session:
        async with session.begin():
            await create_entry(
                session, prior_payment_payload(), company_id=COMPANY, user_id="owner",
                request_id="req-1", confirm=True,
            )
            await create_entry(
                session, invoice_draft_payload(), company_id=COMPANY, user_id="owner",
                request_id="req-2", confirm=False,
            )
            await add_invoice_row(session, "invoice-draft-1")
            await reverse_journal(
                session, "prior-pay-1", company_id=COMPANY, user_id="owner",
                request_id="req-3", reason="测试冲销",
            )
            result = await find_prior_payment_candidates(session, company_id=COMPANY, invoice_entry_id="invoice-draft-1")

    assert result["candidates"] == []


@pytest.mark.asyncio
async def test_link_rebinds_invoice_deletes_draft_and_writes_evidence(sessions):
    """挂接：entry_id 迁移 + 发票号写入前期凭证投影 + 草稿删除 + 审计留痕。"""
    async with sessions() as session:
        async with session.begin():
            await create_entry(
                session, prior_payment_payload(), company_id=COMPANY, user_id="owner",
                request_id="req-1", confirm=True,
            )
            await create_entry(
                session, invoice_draft_payload(), company_id=COMPANY, user_id="owner",
                request_id="req-2", confirm=False,
            )
            await add_invoice_row(session, "invoice-draft-1")
            result = await link_prior_payment(
                session,
                company_id=COMPANY,
                invoice_entry_id="invoice-draft-1",
                prior_entry_id="prior-pay-1",
                user_id="owner",
                request_id="req-link",
            )

        assert result["priorEntry"]["id"] == "prior-pay-1"
        invoice = (await session.execute(select(Invoice).where(Invoice.id == "inv-prior-1"))).scalar_one()
        assert invoice.entry_id == "prior-pay-1"  # 主数据指向活凭证（A3）
        assert await session.get(JournalEntry, "invoice-draft-1") is None  # 草稿已删
        projection = await session.get(LegacyEntryProjection, "prior-pay-1")
        assert "26332000004655508586" in str(projection.payload)  # 前期凭证带发票号证据
        audits = (
            await session.execute(
                select(AuditEvent).where(
                    AuditEvent.company_id == COMPANY,
                    AuditEvent.action.in_(("rebind_invoice_entry", "delete_draft")),
                )
            )
        ).scalars().all()
        assert {audit.action for audit in audits} == {"rebind_invoice_entry", "delete_draft"}
        rebind = next(audit for audit in audits if audit.action == "rebind_invoice_entry")
        assert rebind.after["reason"] == "prior_paid_link"

        # 挂接后再查候选：草稿已不存在，返回空
        result = await find_prior_payment_candidates(session, company_id=COMPANY, invoice_entry_id="invoice-draft-1")
        assert result["candidates"] == []


@pytest.mark.asyncio
async def test_link_rejects_posted_invoice_entry(sessions):
    """发票凭证已过账：不能改挂，走冲销/重新选择。"""
    from services.accounting_core_service import get_journal

    async with sessions() as session:
        async with session.begin():
            await create_entry(
                session, prior_payment_payload(), company_id=COMPANY, user_id="owner",
                request_id="req-1", confirm=True,
            )
            await create_entry(
                session, invoice_draft_payload(), company_id=COMPANY, user_id="owner",
                request_id="req-2", confirm=True,  # 直接过账
            )
            await add_invoice_row(session, "invoice-draft-1")
            with pytest.raises(AccountingError) as exc_info:
                await link_prior_payment(
                    session, company_id=COMPANY, invoice_entry_id="invoice-draft-1",
                    prior_entry_id="prior-pay-1", user_id="owner", request_id="req-link",
                )
    assert exc_info.value.code == "ENTRY_POSTED_IMMUTABLE"


@pytest.mark.asyncio
async def test_link_rejects_amount_mismatch_and_late_date(sessions):
    """金额不一致 / 前期凭证晚于发票日，均不可挂接。"""
    async with sessions() as session:
        async with session.begin():
            await create_entry(
                session, prior_payment_payload("prior-wrong", amount="480.00"),
                company_id=COMPANY, user_id="owner", request_id="req-1", confirm=True,
            )
            await create_entry(
                session, prior_payment_payload("prior-late", occurred="2026-06-10"),
                company_id=COMPANY, user_id="owner", request_id="req-2", confirm=True,
            )
            await create_entry(
                session, invoice_draft_payload(), company_id=COMPANY, user_id="owner",
                request_id="req-3", confirm=False,
            )
            await add_invoice_row(session, "invoice-draft-1")
            with pytest.raises(AccountingError) as amount_error:
                await link_prior_payment(
                    session, company_id=COMPANY, invoice_entry_id="invoice-draft-1",
                    prior_entry_id="prior-wrong", user_id="owner", request_id="req-4",
                )
            assert amount_error.value.code == "PRIOR_PAYMENT_AMOUNT_MISMATCH"
            with pytest.raises(AccountingError) as late_error:
                await link_prior_payment(
                    session, company_id=COMPANY, invoice_entry_id="invoice-draft-1",
                    prior_entry_id="prior-late", user_id="owner", request_id="req-5",
                )
            assert late_error.value.code == "PRIOR_ENTRY_AFTER_INVOICE"


@pytest.mark.asyncio
async def test_link_rejects_invoice_source_prior_entry(sessions):
    """前期凭证若是别的发票凭证/发票付款，不能当作付款挂接。"""
    async with sessions() as session:
        async with session.begin():
            await create_entry(
                session, invoice_draft_payload("other-invoice-draft", occurred="2026-05-31", invoice_number="11111111111111111111"),
                company_id=COMPANY, user_id="owner", request_id="req-1", confirm=True,
            )
            await create_entry(
                session, invoice_draft_payload(), company_id=COMPANY, user_id="owner",
                request_id="req-2", confirm=False,
            )
            await add_invoice_row(session, "invoice-draft-1", invoice_id="inv-prior-2")
            with pytest.raises(AccountingError) as exc_info:
                await link_prior_payment(
                    session, company_id=COMPANY, invoice_entry_id="invoice-draft-1",
                    prior_entry_id="other-invoice-draft", user_id="owner", request_id="req-3",
                )
    assert exc_info.value.code == "PRIOR_ENTRY_NOT_PAYMENT"


@pytest.mark.asyncio
async def test_preview_prepaid_balance_insufficient_warning(sessions):
    """预存扣款守门：1123 余额不足以冲减时，预览必须给出警告与数字。"""
    def prepaid_payload(entry_id: str, amount: str) -> dict:
        return {
            "id": entry_id,
            "direction": "expense",
            "amount": amount,
            "title": "供应商预付款",
            "category": "预付账款",
            "occurDate": "2026-05-20",
            "sourceType": "manual",
            "voucherLines": {
                "debit": [{"accountCode": "1123", "accountName": "预付账款", "amount": amount}],
                "credit": [{"accountCode": "1002", "accountName": "银行存款", "amount": amount}],
            },
        }

    def big_expense_payload(entry_id: str, amount: str = "500.00") -> dict:
        return {
            "id": entry_id,
            "direction": "expense",
            "amount": amount,
            "title": "发票-杭州深度求索人工智能基础技术研究有限公司",
            "category": "其他支出",
            "occurDate": "2026-06-02",
            "sourceType": "invoice_import",
            "source": "invoice_import",
            "voucherLines": {
                "debit": [{"accountCode": "5602999", "accountName": "管理费用-其他", "amount": amount}],
                "credit": [{"accountCode": "2241", "accountName": "其他应付款-发票待付款", "amount": amount}],
            },
        }

    async with sessions() as session:
        async with session.begin():
            # 余额不足：预付 100 < 冲减 500
            await create_entry(session, prepaid_payload("prepay-small", "100.00"),
                               company_id=COMPANY, user_id="owner", request_id="req-1", confirm=True)
            await create_entry(session, big_expense_payload("invoice-draft-1"),
                               company_id=COMPANY, user_id="owner", request_id="req-2", confirm=False)
            preview = await preview_voucher_lines(
                session, "invoice-draft-1", company_id=COMPANY, payer="prepaid_deduct",
            )
            codes = [warning["code"] for warning in preview["warnings"]]
            assert "PREPAID_BALANCE_INSUFFICIENT" in codes
            warning = next(w for w in preview["warnings"] if w["code"] == "PREPAID_BALANCE_INSUFFICIENT")
            assert warning["currentBalance"] == "100.00"
            assert warning["deductAmount"] == "500.00"

            # 余额充足：预付 600 ≥ 500，不告警
            await create_entry(session, prepaid_payload("prepay-large", "600.00"),
                               company_id=COMPANY, user_id="owner", request_id="req-3", confirm=True)
            preview_ok = await preview_voucher_lines(
                session, "invoice-draft-1", company_id=COMPANY, payer="prepaid_deduct",
            )
            assert "PREPAID_BALANCE_INSUFFICIENT" not in [w["code"] for w in preview_ok["warnings"]]
            assert [line["accountCode"] for line in preview_ok["credit"]] == ["1123"]


@pytest.mark.asyncio
async def test_candidates_match_truncated_and_core_company_name(sessions):
    """户名匹配增强：银行截断户名及去后缀核心字号（≥4字）命中强置信，2字短名不误报。"""
    async with sessions() as session:
        async with session.begin():
            # 1. 银行流水对方被截断：「杭州深度求索人工智能基础技术」vs 发票全称「杭州深度求索人工智能基础技术研究有限公司」
            await create_entry(
                session,
                prior_payment_payload("prior-trunc", occurred="2026-05-31", amount="500.00"),
                company_id=COMPANY, user_id="owner", request_id="req-t1", confirm=True,
            )
            await link_statement_description(
                session,
                "prior-trunc",
                "汇兑 | 附言: 往来款 (对方: 杭州深度求索人工智能基础技术)",
                statement_id="bs-trunc",
            )
            # 2. 附言含核心字号「深度求索」
            await create_entry(
                session,
                prior_payment_payload("prior-core", occurred="2026-05-30", amount="500.00"),
                company_id=COMPANY, user_id="owner", request_id="req-t2", confirm=True,
            )
            await link_statement_description(
                session,
                "prior-core",
                "汇兑 | 附言: 深度求索充值",
                statement_id="bs-core",
            )
            await create_entry(
                session,
                invoice_draft_payload("inv-ds", occurred="2026-06-02", amount="500.00"),
                company_id=COMPANY, user_id="owner", request_id="req-t3", confirm=False,
            )
            await add_invoice_row(session, "inv-ds", invoice_id="inv-ds-row", seller_name=SELLER, amount="500.00")
            res = await find_prior_payment_candidates(session, company_id=COMPANY, invoice_entry_id="inv-ds")

            by_id = {c["entryId"]: c for c in res["candidates"]}
            assert by_id["prior-trunc"]["confidence"] == "counterparty"
            assert by_id["prior-core"]["confidence"] == "counterparty"

            # 3. 短个人姓名（2字）不应误判为强置信 counterparty
            await create_entry(
                session,
                prior_payment_payload("prior-short", occurred="2026-05-28", amount="300.00"),
                company_id=COMPANY, user_id="owner", request_id="req-t4", confirm=True,
            )
            await link_statement_description(
                session, "prior-short", "汇兑 | 附言: 测试费 (对方: 李四)", statement_id="bs-short"
            )
            await create_entry(
                session,
                invoice_draft_payload("inv-short", occurred="2026-06-02", amount="300.00", invoice_number="99999999"),
                company_id=COMPANY, user_id="owner", request_id="req-t5", confirm=False,
            )
            await add_invoice_row(
                session, "inv-short", invoice_id="inv-short-row", seller_name="王翼", amount="300.00"
            )
            res_short = await find_prior_payment_candidates(session, company_id=COMPANY, invoice_entry_id="inv-short")
            assert all(c["confidence"] != "counterparty" for c in res_short["candidates"])


@pytest.mark.asyncio
async def test_preview_voucher_lines_warns_on_prior_payment_duplicate_risk(sessions):
    """事前防呆：进项票预览选老板垫付/员工垫付/还没付款且命中近90天公户付款时，返回重复风险告警。"""
    async with sessions() as session:
        async with session.begin():
            await ensure_tenant(session, COMPANY, "owner")
            await create_entry(
                session,
                prior_payment_payload("prior-pay-1", occurred="2026-05-31", amount="500.00"),
                company_id=COMPANY, user_id="owner", request_id="req-p1", confirm=True,
            )
            await link_statement_description(
                session,
                "prior-pay-1",
                f"汇兑 | 附言: 往来款 (对方: {SELLER})",
                statement_id="bs-p1",
            )
            await create_entry(
                session,
                invoice_draft_payload("invoice-draft-1", occurred="2026-06-02", amount="500.00"),
                company_id=COMPANY, user_id="owner", request_id="req-p2", confirm=False,
            )
            await add_invoice_row(session, "invoice-draft-1")

            prev_boss = await preview_voucher_lines(
                session, "invoice-draft-1", company_id=COMPANY, payer="boss_personal"
            )
            boss_warn = next((w for w in prev_boss["warnings"] if w["code"] == "PRIOR_PAYMENT_DUPLICATE_RISK"), None)
            assert boss_warn is not None
            assert boss_warn["priorEntryId"] == "prior-pay-1"
            assert boss_warn["priorAmount"] == "500.00"

            prev_unpaid = await preview_voucher_lines(
                session, "invoice-draft-1", company_id=COMPANY, payment_status="unpaid"
            )
            assert any(w["code"] == "PRIOR_PAYMENT_DUPLICATE_RISK" for w in prev_unpaid["warnings"])

            prev_company = await preview_voucher_lines(
                session, "invoice-draft-1", company_id=COMPANY, payer="company_account"
            )
            assert not any(w["code"] == "PRIOR_PAYMENT_DUPLICATE_RISK" for w in prev_company["warnings"])


@pytest.mark.asyncio
async def test_period_close_checks_emits_duplicate_prior_payment_notice(sessions):
    """事后兜底：结账体检检测到本月老板垫付进项票与前期公户付款重复时，输出 DUPLICATE_PRIOR_PAYMENT_INVOICE 提示。"""
    async with sessions() as session:
        async with session.begin():
            await ensure_tenant(session, COMPANY, "owner")
            await create_entry(
                session,
                prior_payment_payload("prior-pay-1", occurred="2026-05-31", amount="500.00"),
                company_id=COMPANY, user_id="owner", request_id="req-c1", confirm=True,
            )
            await link_statement_description(
                session,
                "prior-pay-1",
                f"汇兑 | 附言: 往来款 (对方: {SELLER})",
                statement_id="bs-c1",
            )
            dup_inv = invoice_draft_payload("invoice-dup-602", occurred="2026-06-02", amount="500.00")
            dup_inv["payer"] = "boss_personal"
            dup_inv["voucherLines"] = {
                "debit": [{"accountCode": "5602015", "accountName": "管理费用-信息技术服务费", "amount": "500.00"}],
                "credit": [{"accountCode": "2241", "accountName": "其他应付款", "amount": "500.00"}],
            }
            await create_entry(
                session, dup_inv, company_id=COMPANY, user_id="owner", request_id="req-c2", confirm=True,
            )
            await add_invoice_row(session, "invoice-dup-602")

            scan = await find_duplicate_prior_payment_invoices(
                session, company_id=COMPANY, month_start=date(2026, 6, 1)
            )
            assert scan["count"] == 1
            assert scan["amount"] == "500.00"
            assert scan["records"][0]["priorEntryId"] == "prior-pay-1"

            checks = await period_close_checks(session, COMPANY, "2026-06")
            dup_notice = next(
                (n for n in checks["notices"] if n["code"] == "DUPLICATE_PRIOR_PAYMENT_INVOICE"), None
            )
            assert dup_notice is not None
            assert dup_notice["count"] == 1
            assert dup_notice["amount"] == "500.00"
            assert dup_notice["records"][0]["entryId"] == "invoice-dup-602"
            assert dup_notice["records"][0]["priorEntryId"] == "prior-pay-1"


@pytest.mark.asyncio
async def test_prepaid_offset_candidates_detects_misclassified_2203_debit_balance(sessions):
    """期初 2203 借方挂错的供应商预付余额，应被 prepaidOffsets 探测并标记 isMisclassified。"""
    async with sessions() as session:
        async with session.begin():
            await ensure_tenant(session, COMPANY, "owner")
            supplier = Partner(
                id="partner-saio",
                company_id=COMPANY,
                code="P-SAIO",
                name="湖北赛欧企业咨询有限公司",
                type="supplier",
                is_active=True,
            )
            session.add(supplier)
            opening = JournalEntry(
                id="opening-2026-10",
                company_id=COMPANY,
                entry_type="opening",
                status="posted",
                occurred_on=date(2026, 10, 1),
                period_start=date(2026, 10, 1),
                summary="期初余额",
                created_by="owner",
                metadata_json={"source": "opening_balance"},
            )
            session.add(opening)
            await session.flush()
            session.add_all([
                JournalLine(
                    id="op-l1", company_id=COMPANY, journal_entry_id=opening.id, line_no=1,
                    direction="debit", account_id=f"acct-{COMPANY}-2203", account_code="2203", account_name="预收账款",
                    amount=Decimal("1200.00"),
                    auxiliary={"partner_id": supplier.id, "partner_name": supplier.name},
                ),
                JournalLine(
                    id="op-l2", company_id=COMPANY, journal_entry_id=opening.id, line_no=2,
                    direction="debit", account_id=f"acct-{COMPANY}-1123", account_code="1123", account_name="预付账款",
                    amount=Decimal("35.51"), auxiliary={},
                ),
                JournalLine(
                    id="op-l3", company_id=COMPANY, journal_entry_id=opening.id, line_no=3,
                    direction="credit", account_id=f"acct-{COMPANY}-1002", account_code="1002", account_name="银行存款",
                    amount=Decimal("1235.51"), auxiliary={},
                ),
            ])

            inv_payload = invoice_draft_payload("invoice-saio-1", occurred="2026-10-15", amount="1200.00")
            inv_payload["merchant"] = "湖北赛欧企业咨询有限公司"
            await create_entry(
                session, inv_payload, company_id=COMPANY, user_id="owner", request_id="req-saio-1", confirm=False,
            )
            await add_invoice_row(
                session, "invoice-saio-1", seller_name="湖北赛欧企业咨询有限公司", amount="1200.00",
            )

            offsets = await find_prepaid_offset_candidates(
                session, company_id=COMPANY, invoice_entry_id="invoice-saio-1"
            )
            assert len(offsets) == 1
            assert offsets[0]["accountCode"] == "2203"
            assert offsets[0]["partnerId"] == supplier.id
            assert offsets[0]["partnerName"] == "湖北赛欧企业咨询有限公司"
            assert offsets[0]["availableBalance"] == "1200.00"
            assert offsets[0]["coversFullAmount"] is True
            assert offsets[0]["exactAmountMatch"] is True
            assert offsets[0]["isMisclassified"] is True


@pytest.mark.asyncio
async def test_prepaid_deduct_offset_account_preview_and_update_attaches_partner(sessions):
    """prepaid_deduct 指定 offsetAccountCode=2203 时，预览、草稿落账及已过账重记均应贷 2203 并挂供应商 partner_id。"""
    async with sessions() as session:
        async with session.begin():
            await ensure_tenant(session, COMPANY, "owner")
            supplier = Partner(
                id="partner-saio",
                company_id=COMPANY,
                code="P-SAIO",
                name="湖北赛欧企业咨询有限公司",
                type="supplier",
                is_active=True,
            )
            session.add(supplier)
            opening = JournalEntry(
                id="opening-2026-10",
                company_id=COMPANY,
                entry_type="opening",
                status="posted",
                occurred_on=date(2026, 10, 1),
                period_start=date(2026, 10, 1),
                summary="期初余额",
                created_by="owner",
                metadata_json={"source": "opening_balance"},
            )
            session.add(opening)
            await session.flush()
            session.add_all([
                JournalLine(
                    id="op-l1", company_id=COMPANY, journal_entry_id=opening.id, line_no=1,
                    direction="debit", account_id=f"acct-{COMPANY}-2203", account_code="2203", account_name="预收账款",
                    amount=Decimal("1200.00"),
                    auxiliary={"partner_id": supplier.id, "partner_name": supplier.name},
                ),
                JournalLine(
                    id="op-l2", company_id=COMPANY, journal_entry_id=opening.id, line_no=2,
                    direction="debit", account_id=f"acct-{COMPANY}-1123", account_code="1123", account_name="预付账款",
                    amount=Decimal("35.51"), auxiliary={},
                ),
                JournalLine(
                    id="op-l3", company_id=COMPANY, journal_entry_id=opening.id, line_no=3,
                    direction="credit", account_id=f"acct-{COMPANY}-1002", account_code="1002", account_name="银行存款",
                    amount=Decimal("1235.51"), auxiliary={},
                ),
            ])

            inv_payload = invoice_draft_payload("invoice-saio-1", occurred="2026-10-15", amount="1200.00")
            inv_payload["merchant"] = "湖北赛欧企业咨询有限公司"
            await create_entry(
                session, inv_payload, company_id=COMPANY, user_id="owner", request_id="req-saio-2", confirm=False,
            )
            await add_invoice_row(
                session, "invoice-saio-1", seller_name="湖北赛欧企业咨询有限公司", amount="1200.00",
            )

            # 1) 预览：2203 余额充足，不报 PREPAID_BALANCE_INSUFFICIENT 且带出客商名
            prev_2203 = await preview_voucher_lines(
                session,
                "invoice-saio-1",
                company_id=COMPANY,
                payer="prepaid_deduct",
                category="咨询费",
                offset_account_code="2203",
            )
            assert prev_2203["credit"][0]["accountCode"] == "2203"
            assert prev_2203["credit"][0]["partnerName"] == "湖北赛欧企业咨询有限公司"
            assert not any(w["code"] == "PREPAID_BALANCE_INSUFFICIENT" for w in prev_2203["warnings"])

            # 2) 预览：1123 按该供应商余额为 0，应提示余额不足
            prev_1123 = await preview_voucher_lines(
                session,
                "invoice-saio-1",
                company_id=COMPANY,
                payer="prepaid_deduct",
                category="咨询费",
                offset_account_code="1123",
            )
            assert any(w["code"] == "PREPAID_BALANCE_INSUFFICIENT" for w in prev_1123["warnings"])

            # 3) 预览：白名单外科目应 422 拒绝
            with pytest.raises(AccountingError) as exc_info:
                await preview_voucher_lines(
                    session,
                    "invoice-saio-1",
                    company_id=COMPANY,
                    payer="prepaid_deduct",
                    category="咨询费",
                    offset_account_code="9999",
                )
            assert exc_info.value.status_code == 422
            assert exc_info.value.code == "INVALID_OFFSET_ACCOUNT"

            # 4) 草稿落账：贷 2203 并强制挂供应商 partner_id
            updated = await update_draft(
                session,
                "invoice-saio-1",
                {"payer": "prepaid_deduct", "offsetAccountCode": "2203", "category": "咨询费"},
                company_id=COMPANY,
                user_id="owner",
                request_id="req-saio-upd",
            )
            lines = (
                await session.execute(
                    select(JournalLine).where(JournalLine.journal_entry_id == updated.id)
                )
            ).scalars().all()
            credit_line = next(l for l in lines if l.direction == "credit")
            assert credit_line.account_code == "2203"
            assert (credit_line.auxiliary or {}).get("partner_id") == supplier.id
            assert (credit_line.auxiliary or {}).get("partner_name") == "湖北赛欧企业咨询有限公司"

            # 5) 已过账凭证 autoReverseRepost 切换冲减科目：重记凭证仍保留供应商 partner_id
            posted_payload = invoice_draft_payload(
                "invoice-saio-posted",
                occurred="2026-10-18",
                amount="1200.00",
                invoice_number="26332000004655508587",
            )
            posted_payload["merchant"] = "湖北赛欧企业咨询有限公司"
            posted_payload["payer"] = "boss_personal"
            await create_entry(
                session, posted_payload, company_id=COMPANY, user_id="owner", request_id="req-saio-p", confirm=True,
            )
            await add_invoice_row(
                session,
                "invoice-saio-posted",
                invoice_id="inv-saio-posted",
                seller_name="湖北赛欧企业咨询有限公司",
                amount="1200.00",
            )
            reposted = await update_draft(
                session,
                "invoice-saio-posted",
                {
                    "payer": "prepaid_deduct",
                    "offsetAccountCode": "2203",
                    "category": "咨询费",
                    "autoReverseRepost": True,
                },
                company_id=COMPANY,
                user_id="owner",
                request_id="req-saio-repost",
            )
            reposted_lines = (
                await session.execute(
                    select(JournalLine).where(JournalLine.journal_entry_id == reposted.id)
                )
            ).scalars().all()
            reposted_credit = next(l for l in reposted_lines if l.direction == "credit")
            assert reposted_credit.account_code == "2203"
            assert (reposted_credit.auxiliary or {}).get("partner_id") == supplier.id


@pytest.mark.asyncio
async def test_advance_offset_detects_negative_receivable_subaccount_and_offsets_with_partner(sessions):
    """期初 112201 应收账款贷方余额（-5900）应被销项探测识别，并在预览/落账/重记中冲减 112201 且挂客户 partner_id 归零。"""
    customer_name = "海南宏翔金属处理材料有限公司"
    async with sessions() as session:
        async with session.begin():
            await ensure_tenant(session, COMPANY, "owner")
            # 1) 建账科目表新增 112201 子科目（期初导入保留的应收子目）
            session.add(
                ChartAccount(
                    id=f"acct-{COMPANY}-112201",
                    company_id=COMPANY,
                    code="112201",
                    name="应收账款",
                    parent_code="1122",
                    level=2,
                    category="资产",
                    type="资产",
                    normal_side="debit",
                    is_leaf=True,
                    is_system=False,
                    is_active=True,
                    created_at="2026-10-01T00:00:00+00:00",
                    updated_at="2026-10-01T00:00:00+00:00",
                )
            )
            customer = Partner(
                id="partner-hongxiang",
                company_id=COMPANY,
                code="C-HX",
                name=customer_name,
                type="customer",
                is_active=True,
            )
            session.add(customer)
            opening = JournalEntry(
                id="opening-hx-2026-10",
                company_id=COMPANY,
                entry_type="opening",
                status="posted",
                occurred_on=date(2026, 10, 1),
                period_start=date(2026, 10, 1),
                summary="期初余额",
                created_by="owner",
                metadata_json={"source": "opening_balance"},
            )
            session.add(opening)
            await session.flush()
            session.add_all([
                JournalLine(
                    id="op-hx-l1",
                    company_id=COMPANY,
                    journal_entry_id=opening.id,
                    line_no=1,
                    direction="credit",
                    account_id=f"acct-{COMPANY}-112201",
                    account_code="112201",
                    account_name="应收账款",
                    amount=Decimal("5900.00"),
                    auxiliary={"partner_id": customer.id, "partner_name": customer_name},
                ),
                JournalLine(
                    id="op-hx-l2",
                    company_id=COMPANY,
                    journal_entry_id=opening.id,
                    line_no=2,
                    direction="debit",
                    account_id=f"acct-{COMPANY}-1002",
                    account_code="1002",
                    account_name="银行存款",
                    amount=Decimal("5900.00"),
                    auxiliary={},
                ),
            ])

            # 2) 创建 10 月销项发票草稿（¥5,900）
            sale_payload = {
                "id": "invoice-hx-1",
                "direction": "income",
                "amount": "5900.00",
                "vatRate": "0.01",
                "title": f"发票-{customer_name}",
                "merchant": customer_name,
                "category": "主营业务收入",
                "occurDate": "2026-10-28",
                "sourceType": "invoice_import",
                "source": "invoice_import",
                "invoiceNumber": "26462000000012345678",
                "voucherLines": {
                    "debit": [{"accountCode": "1122", "accountName": "应收账款-发票待收", "amount": "5900.00"}],
                    "credit": [
                        {"accountCode": "5001", "accountName": "主营业务收入", "amount": "5841.58"},
                        {"accountCode": "2221026", "accountName": "应交增值税（小规模纳税人专用）", "amount": "58.42"},
                    ],
                },
            }
            await create_entry(
                session, sale_payload, company_id=COMPANY, user_id="owner", request_id="req-hx-1", confirm=False,
            )
            session.add(
                Invoice(
                    id="inv-hx-1",
                    company_id=COMPANY,
                    entry_id="invoice-hx-1",
                    direction="income",
                    invoice_number="26462000000012345678",
                    invoice_date=date(2026, 10, 28),
                    seller_name="测试开票方",
                    buyer_name=customer_name,
                    partner_id=customer.id,
                    amount_excl_tax=Decimal("5841.58"),
                    tax_amount=Decimal("58.42"),
                    amount_incl_tax=Decimal("5900.00"),
                    dedup_fingerprint="fp-inv-hx-1",
                )
            )
            await session.flush()

            # 3) 探测：应命中 112201 贷方 ¥5,900.00
            candidates = await find_advance_offset_candidates(
                session, company_id=COMPANY, invoice_entry_id="invoice-hx-1",
            )
            assert len(candidates) == 1
            assert candidates[0]["accountCode"] == "112201"
            assert candidates[0]["availableBalance"] == "5900.00"
            assert candidates[0]["coversFullAmount"] is True
            assert candidates[0]["exactAmountMatch"] is True
            assert candidates[0]["isMisclassified"] is True

            # 4) 预览：冲 112201 无余额不足警告，且带出客商名
            prev_112201 = await preview_voucher_lines(
                session,
                "invoice-hx-1",
                company_id=COMPANY,
                payer="advance_offset",
                category="主营业务收入",
                offset_account_code="112201",
            )
            assert prev_112201["debit"][0]["accountCode"] == "112201"
            assert prev_112201["debit"][0]["partnerName"] == customer_name
            assert not any(w["code"] == "ADVANCE_BALANCE_INSUFFICIENT" for w in prev_112201["warnings"])

            # 5) 预览：选 2203 余额为 0，应提示 ADVANCE_BALANCE_INSUFFICIENT
            prev_2203 = await preview_voucher_lines(
                session,
                "invoice-hx-1",
                company_id=COMPANY,
                payer="advance_offset",
                category="主营业务收入",
                offset_account_code="2203",
            )
            assert any(w["code"] == "ADVANCE_BALANCE_INSUFFICIENT" for w in prev_2203["warnings"])

            # 6) 预览：白名单外科目 422 拒绝
            with pytest.raises(AccountingError) as exc_info:
                await preview_voucher_lines(
                    session,
                    "invoice-hx-1",
                    company_id=COMPANY,
                    payer="advance_offset",
                    category="主营业务收入",
                    offset_account_code="9999",
                )
            assert exc_info.value.status_code == 422
            assert exc_info.value.code == "INVALID_OFFSET_ACCOUNT"

            # 7) 确认草稿落账 + 过账：借 112201 且挂客户 partner_id，112201 净余额精确归零
            updated = await update_draft(
                session,
                "invoice-hx-1",
                {"payer": "advance_offset", "offsetAccountCode": "112201", "category": "主营业务收入"},
                company_id=COMPANY,
                user_id="owner",
                request_id="req-hx-upd",
            )
            await post_journal(session, updated.id, company_id=COMPANY, user_id="owner", request_id="req-hx-post")
            lines = (
                await session.execute(
                    select(JournalLine).where(JournalLine.journal_entry_id == updated.id)
                )
            ).scalars().all()
            debit_line = next(l for l in lines if l.direction == "debit")
            assert debit_line.account_code == "112201"
            assert (debit_line.auxiliary or {}).get("partner_id") == customer.id
            assert (debit_line.auxiliary or {}).get("partner_name") == customer_name
            net_bal = await _partner_account_debit_balance(
                session, COMPANY, "112201", customer.id, customer_name,
            )
            assert net_bal == Decimal("0.00")

            # 8) 已过账后从 2203 改冲 112201（autoReverseRepost）仍保留客户 partner_id
            sale_posted = dict(sale_payload)
            sale_posted["id"] = "invoice-hx-posted"
            sale_posted["invoiceNumber"] = "26462000000012345679"
            sale_posted["payer"] = "advance_offset"
            sale_posted["offsetAccountCode"] = "2203"
            await create_entry(
                session, sale_posted, company_id=COMPANY, user_id="owner", request_id="req-hx-p2", confirm=True,
            )
            session.add(
                Invoice(
                    id="inv-hx-posted",
                    company_id=COMPANY,
                    entry_id="invoice-hx-posted",
                    direction="income",
                    invoice_number="26462000000012345679",
                    invoice_date=date(2026, 10, 28),
                    seller_name="测试开票方",
                    buyer_name=customer_name,
                    partner_id=customer.id,
                    amount_excl_tax=Decimal("5841.58"),
                    tax_amount=Decimal("58.42"),
                    amount_incl_tax=Decimal("5900.00"),
                    dedup_fingerprint="fp-inv-hx-posted",
                )
            )
            await session.flush()
            reposted = await update_draft(
                session,
                "invoice-hx-posted",
                {
                    "payer": "advance_offset",
                    "offsetAccountCode": "112201",
                    "category": "主营业务收入",
                    "autoReverseRepost": True,
                },
                company_id=COMPANY,
                user_id="owner",
                request_id="req-hx-repost",
            )
            reposted_lines = (
                await session.execute(
                    select(JournalLine).where(JournalLine.journal_entry_id == reposted.id)
                )
            ).scalars().all()
            reposted_debit = next(l for l in reposted_lines if l.direction == "debit")
            assert reposted_debit.account_code == "112201"
            assert (reposted_debit.auxiliary or {}).get("partner_id") == customer.id


@pytest.mark.asyncio
async def test_advance_offset_matches_fuzzy_legal_suffix_and_marks_partial_balance(sessions):
    """期初客商名带「股份有限公司」而本月销项发票写「有限公司」时，仍应检出挂账并标记 fuzzyPartnerMatch 与 partial coversFullAmount=False。"""
    opening_name = "海南广联达通科技股份有限公司"
    invoice_name = "海南广联达通科技有限公司"
    async with sessions() as session:
        async with session.begin():
            await ensure_tenant(session, COMPANY, "owner")
            p_opening = Partner(
                id="partner-gldt-opening",
                company_id=COMPANY,
                code="C-GLDT-1",
                name=opening_name,
                type="customer",
                is_active=True,
            )
            p_invoice = Partner(
                id="partner-gldt-inv",
                company_id=COMPANY,
                code="C-GLDT-2",
                name=invoice_name,
                type="customer",
                is_active=True,
            )
            session.add_all([p_opening, p_invoice])
            opening = JournalEntry(
                id="opening-gldt-2026-10",
                company_id=COMPANY,
                entry_type="opening",
                status="posted",
                occurred_on=date(2026, 10, 1),
                period_start=date(2026, 10, 1),
                summary="期初余额",
                created_by="owner",
                metadata_json={"source": "opening_balance"},
            )
            session.add(opening)
            await session.flush()
            session.add_all([
                JournalLine(
                    id="op-gldt-l1",
                    company_id=COMPANY,
                    journal_entry_id=opening.id,
                    line_no=1,
                    direction="credit",
                    account_id=f"acct-{COMPANY}-1122",
                    account_code="1122",
                    account_name="应收账款",
                    amount=Decimal("450.00"),
                    auxiliary={"partner_id": p_opening.id, "partner_name": opening_name},
                ),
                JournalLine(
                    id="op-gldt-l2",
                    company_id=COMPANY,
                    journal_entry_id=opening.id,
                    line_no=2,
                    direction="debit",
                    account_id=f"acct-{COMPANY}-1002",
                    account_code="1002",
                    account_name="银行存款",
                    amount=Decimal("450.00"),
                    auxiliary={},
                ),
            ])

            sale_payload = {
                "id": "invoice-gldt-1",
                "direction": "income",
                "amount": "2450.00",
                "vatRate": "0.01",
                "title": f"发票-{invoice_name}",
                "merchant": invoice_name,
                "category": "主营业务收入",
                "occurDate": "2026-11-25",
                "sourceType": "invoice_import",
                "source": "invoice_import",
                "invoiceNumber": "26462000000099887766",
                "voucherLines": {
                    "debit": [{"accountCode": "1122", "accountName": "应收账款", "amount": "2450.00"}],
                    "credit": [
                        {"accountCode": "5001", "accountName": "主营业务收入", "amount": "2425.74"},
                        {"accountCode": "2221026", "accountName": "应交增值税（小规模纳税人专用）", "amount": "24.26"},
                    ],
                },
            }
            await create_entry(
                session, sale_payload, company_id=COMPANY, user_id="owner", request_id="req-gldt-1", confirm=False,
            )
            session.add(
                Invoice(
                    id="inv-gldt-1",
                    company_id=COMPANY,
                    entry_id="invoice-gldt-1",
                    direction="income",
                    invoice_number="26462000000099887766",
                    invoice_date=date(2026, 11, 25),
                    seller_name="测试开票方",
                    buyer_name=invoice_name,
                    partner_id=p_invoice.id,
                    amount_excl_tax=Decimal("2425.74"),
                    tax_amount=Decimal("24.26"),
                    amount_incl_tax=Decimal("2450.00"),
                    dedup_fingerprint="fp-inv-gldt-1",
                )
            )
            await session.flush()

            candidates = await find_advance_offset_candidates(
                session, company_id=COMPANY, invoice_entry_id="invoice-gldt-1",
            )
            assert len(candidates) == 1
            assert candidates[0]["accountCode"] == "1122"
            assert candidates[0]["partnerName"] == opening_name
            assert candidates[0]["availableBalance"] == "450.00"
            assert candidates[0]["coversFullAmount"] is False
            assert candidates[0]["fuzzyPartnerMatch"] is True


@pytest.mark.asyncio
async def test_advance_offset_cross_partner_pool_preview_draft_and_repost(sessions):
    """「冲前期预收」指定跨客商公共预收池（如广州合利宝 2203）：预览、草稿、重记、清零重置与越权校验。"""
    async with sessions() as session:
        async with session.begin():
            await ensure_tenant(session, COMPANY, "owner")
            helipay = Partner(
                id="p-helipay",
                company_id=COMPANY,
                code="C-HLP",
                name="广州合利宝支付科技有限公司",
                type="customer",
                is_active=True,
            )
            buyer = Partner(
                id="p-zg",
                company_id=COMPANY,
                code="C-ZG",
                name="海南止观山芝健康产业有限公司",
                type="customer",
                is_active=True,
            )
            other_tenant_partner = Partner(
                id="p-other-co",
                company_id="other-co",
                code="C-OT",
                name="其他租户客商",
                type="customer",
                is_active=True,
            )
            session.add_all([helipay, buyer, other_tenant_partner])
            await session.flush()

            # 期初 2203 广州合利宝贷余 16176.67；1122 止观山芝借余 2200.00
            opening = JournalEntry(
                id="open-pool-1",
                company_id=COMPANY,
                entry_type="opening",
                status="posted",
                occurred_on=date(2026, 10, 1),
                period_start=date(2026, 10, 1),
                summary="期初余额",
                created_by="owner",
                metadata_json={"source": "opening_balance"},
            )
            session.add(opening)
            await session.flush()
            session.add_all([
                JournalLine(
                    id="open-pool-l1",
                    company_id=COMPANY,
                    journal_entry_id=opening.id,
                    line_no=1,
                    direction="debit",
                    account_id=f"acct-{COMPANY}-1122",
                    account_code="1122",
                    account_name="应收账款",
                    amount=Decimal("2200.00"),
                    auxiliary={"partner_id": buyer.id, "partner_name": buyer.name},
                ),
                JournalLine(
                    id="open-pool-l2",
                    company_id=COMPANY,
                    journal_entry_id=opening.id,
                    line_no=2,
                    direction="debit",
                    account_id=f"acct-{COMPANY}-1002",
                    account_code="1002",
                    account_name="银行存款",
                    amount=Decimal("16176.67"),
                    auxiliary={},
                ),
                JournalLine(
                    id="open-pool-l3",
                    company_id=COMPANY,
                    journal_entry_id=opening.id,
                    line_no=3,
                    direction="credit",
                    account_id=f"acct-{COMPANY}-2203",
                    account_code="2203",
                    account_name="预收账款",
                    amount=Decimal("16176.67"),
                    auxiliary={"partner_id": helipay.id, "partner_name": helipay.name},
                ),
                JournalLine(
                    id="open-pool-l4",
                    company_id=COMPANY,
                    journal_entry_id=opening.id,
                    line_no=4,
                    direction="credit",
                    account_id=f"acct-{COMPANY}-3001",
                    account_code="3001",
                    account_name="实收资本",
                    amount=Decimal("2200.00"),
                    auxiliary={},
                ),
            ])

            # 11 月开给止观山芝的销项发票草稿 1260.00
            await create_entry(
                session,
                {
                    "id": "inv-zg-entry",
                    "direction": "income",
                    "amount": "1260.00",
                    "title": f"发票-{buyer.name}",
                    "merchant": buyer.name,
                    "category": "主营业务收入",
                    "occurDate": "2026-11-25",
                    "sourceType": "invoice_import",
                    "source": "invoice_import",
                    "invoiceNumber": "26462000000870538591",
                    "voucherLines": {
                        "debit": [{"accountCode": "1122", "accountName": "应收账款", "amount": "1260.00"}],
                        "credit": [
                            {"accountCode": "5001", "accountName": "主营业务收入", "amount": "1247.52"},
                            {"accountCode": "2221026", "accountName": "应交增值税（小规模纳税人专用）", "amount": "12.48"},
                        ],
                    },
                },
                company_id=COMPANY,
                user_id="owner",
                request_id="req-inv-zg",
                confirm=False,
            )
            session.add(
                Invoice(
                    id="inv-zg-row",
                    company_id=COMPANY,
                    entry_id="inv-zg-entry",
                    direction="income",
                    invoice_number="26462000000870538591",
                    invoice_date=date(2026, 11, 25),
                    seller_name="测试开票方",
                    buyer_name=buyer.name,
                    partner_id=buyer.id,
                    amount_excl_tax=Decimal("1247.52"),
                    tax_amount=Decimal("12.48"),
                    amount_incl_tax=Decimal("1260.00"),
                    dedup_fingerprint="fp-inv-zg",
                )
            )
            await session.flush()

            pool = await list_company_advance_offset_pool(
                session, company_id=COMPANY, as_of_period=date(2026, 11, 1)
            )
            assert any(
                item["accountCode"] == "2203"
                and item["partnerId"] == helipay.id
                and item["availableBalance"] == "16176.67"
                for item in pool
            )

            # 预览指定合利宝：借方 2203 带出合利宝往来，且无余额不足警告
            prev = await preview_voucher_lines(
                session,
                "inv-zg-entry",
                company_id=COMPANY,
                payer="advance_offset",
                category="主营业务收入",
                offset_account_code="2203",
                offset_partner_id=helipay.id,
            )
            assert prev["debit"][0]["accountCode"] == "2203"
            assert prev["debit"][0]["partnerName"] == helipay.name
            assert not any(w["code"] == "ADVANCE_BALANCE_INSUFFICIENT" for w in prev["warnings"])

            # 越权/不存在客商 422 拦截
            with pytest.raises(AccountingError) as exc_info:
                await preview_voucher_lines(
                    session,
                    "inv-zg-entry",
                    company_id=COMPANY,
                    payer="advance_offset",
                    category="主营业务收入",
                    offset_account_code="2203",
                    offset_partner_id="p-other-co",
                )
            assert exc_info.value.status_code == 422
            assert exc_info.value.code == "INVALID_OFFSET_PARTNER"

            # 草稿落账 + 过账：借方 2203 挂合利宝，合利宝贷余减少 1260.00，止观山芝 2203 仍为 0
            updated = await update_draft(
                session,
                "inv-zg-entry",
                {
                    "payer": "advance_offset",
                    "offsetAccountCode": "2203",
                    "offsetPartnerId": helipay.id,
                    "category": "主营业务收入",
                },
                company_id=COMPANY,
                user_id="owner",
                request_id="req-zg-upd",
            )
            assert updated.metadata_json.get("offsetPartnerId") == helipay.id
            assert updated.metadata_json.get("offsetPartnerName") == helipay.name
            await post_journal(session, updated.id, company_id=COMPANY, user_id="owner", request_id="req-zg-post")
            lines = (
                await session.execute(select(JournalLine).where(JournalLine.journal_entry_id == updated.id))
            ).scalars().all()
            debit_line = next(l for l in lines if l.direction == "debit")
            assert debit_line.account_code == "2203"
            assert (debit_line.auxiliary or {}).get("partner_id") == helipay.id
            assert (debit_line.auxiliary or {}).get("partner_name") == helipay.name
            helipay_bal = -(await _partner_account_debit_balance(session, COMPANY, "2203", helipay.id, helipay.name))
            assert helipay_bal == Decimal("14916.67")
            buyer_adv_bal = -(await _partner_account_debit_balance(session, COMPANY, "2203", buyer.id, buyer.name))
            assert buyer_adv_bal == Decimal("0.00")

            # 已过账后清除 offsetPartnerId（autoReverseRepost）会红冲重记并恢复到发票购方止观山芝
            reposted = await update_draft(
                session,
                updated.id,
                {
                    "payer": "advance_offset",
                    "offsetAccountCode": "2203",
                    "offsetPartnerId": "",
                    "category": "主营业务收入",
                    "autoReverseRepost": True,
                },
                company_id=COMPANY,
                user_id="owner",
                request_id="req-zg-repost",
            )
            assert reposted.id != updated.id
            assert not reposted.metadata_json.get("offsetPartnerId")
            repost_lines = (
                await session.execute(select(JournalLine).where(JournalLine.journal_entry_id == reposted.id))
            ).scalars().all()
            repost_debit = next(l for l in repost_lines if l.direction == "debit")
            assert (repost_debit.auxiliary or {}).get("partner_id") == buyer.id
            assert (repost_debit.auxiliary or {}).get("partner_name") == buyer.name


@pytest.mark.asyncio
async def test_advance_offset_includes_same_period_draft_bank_receipt_in_candidates_and_preview(sessions):
    """第 2 步刚确认的银行收款草稿（贷 1122 ¥2,000）必须计入当期「冲前期预收」可用余额与预览校验，不被未确认发票草稿干扰。"""
    customer_name = "海南广联达通科技有限公司"
    async with sessions() as session:
        async with session.begin():
            await ensure_tenant(session, COMPANY, "owner")
            customer = Partner(
                id="pt-gldt-draft-offset",
                company_id=COMPANY,
                code="C-GLDT-DRAFT",
                name=customer_name,
                type="customer",
                is_active=True,
            )
            session.add(customer)
            acct_1122 = (
                await session.execute(
                    select(ChartAccount).where(ChartAccount.company_id == COMPANY, ChartAccount.code == "1122")
                )
            ).scalar_one()
            acct_1002 = (
                await session.execute(
                    select(ChartAccount).where(ChartAccount.company_id == COMPANY, ChartAccount.code == "1002")
                )
            ).scalar_one()

            # 1) 期初已过账 1122 贷方预收 ¥450
            opening = JournalEntry(
                id="opening-gldt-450",
                company_id=COMPANY,
                entry_type="opening",
                status="posted",
                occurred_on=date(2026, 10, 1),
                period_start=date(2026, 10, 1),
                summary="期初余额",
                created_by="owner",
                metadata_json={"source": "opening_balance"},
            )
            session.add(opening)
            await session.flush()
            session.add_all([
                JournalLine(
                    id="op-gldt-c1",
                    company_id=COMPANY,
                    journal_entry_id=opening.id,
                    line_no=1,
                    direction="credit",
                    account_id=acct_1122.id,
                    account_code="1122",
                    account_name="应收账款",
                    amount=Decimal("450.00"),
                    auxiliary={"partner_id": customer.id, "partner_name": customer.name},
                ),
                JournalLine(
                    id="op-gldt-d1",
                    company_id=COMPANY,
                    journal_entry_id=opening.id,
                    line_no=2,
                    direction="debit",
                    account_id=acct_1002.id,
                    account_code="1002",
                    account_name="银行存款",
                    amount=Decimal("450.00"),
                    auxiliary={},
                ),
            ])

            # 2) 当月 11-06 银行收款确认草稿（贷 1122 ¥2,000）
            await create_entry(
                session,
                {
                    "id": "bank-receipt-gldt-2000",
                    "direction": "income",
                    "amount": "2000.00",
                    "title": f"{customer_name} · 收回客户欠款",
                    "category": "收回客户欠款",
                    "counterparty": customer_name,
                    "occurDate": "2026-11-06",
                    "source": "bank_import",
                    "sourceType": "bank_import",
                },
                company_id=COMPANY,
                user_id="owner",
                request_id="req-bank-gldt-2000",
                confirm=False,
            )

            # 3) 同月另一张尚未确认去向的待核销销项发票草稿（借 1122 ¥800，不得抵扣可用预收）
            await create_entry(
                session,
                {
                    "id": "inv-gldt-unconfirmed-800",
                    "direction": "income",
                    "amount": "800.00",
                    "title": f"发票-{customer_name}",
                    "buyerName": customer_name,
                    "category": "主营业务收入",
                    "occurDate": "2026-11-18",
                    "source": "invoice_import",
                    "sourceType": "invoice_import",
                    "billingStatus": "has_invoice",
                    "payer": "company_account",
                    "voucherLines": {
                        "debit": [{"accountCode": "1122", "accountName": "应收账款", "amount": "800.00"}],
                        "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "800.00"}],
                    },
                },
                company_id=COMPANY,
                user_id="owner",
                request_id="req-inv-gldt-800",
                confirm=False,
            )

            # 4) 当前待冲销项发票草稿（¥2,450）
            await create_entry(
                session,
                {
                    "id": "inv-gldt-target-2450",
                    "direction": "income",
                    "amount": "2450.00",
                    "title": f"发票-{customer_name}",
                    "buyerName": customer_name,
                    "category": "主营业务收入",
                    "occurDate": "2026-11-25",
                    "source": "invoice_import",
                    "sourceType": "invoice_import",
                    "billingStatus": "has_invoice",
                    "payer": "company_account",
                    "voucherLines": {
                        "debit": [{"accountCode": "1122", "accountName": "应收账款", "amount": "2450.00"}],
                        "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "2450.00"}],
                    },
                },
                company_id=COMPANY,
                user_id="owner",
                request_id="req-inv-gldt-2450",
                confirm=False,
            )
            session.add(
                Invoice(
                    id="inv-row-gldt-target",
                    company_id=COMPANY,
                    entry_id="inv-gldt-target-2450",
                    direction="income",
                    invoice_number="26462000000870538291",
                    invoice_date=date(2026, 11, 25),
                    buyer_name=customer_name,
                    seller_name="测试公司",
                    amount_excl_tax=Decimal("2425.74"),
                    tax_amount=Decimal("24.26"),
                    amount_incl_tax=Decimal("2450.00"),
                    dedup_fingerprint="fp-inv-gldt-2450",
                )
            )
            await session.flush()

            candidates = await find_advance_offset_candidates(
                session, company_id=COMPANY, invoice_entry_id="inv-gldt-target-2450"
            )
            assert any(
                item["accountCode"] == "1122"
                and item["partnerId"] == customer.id
                and item["availableBalance"] == "2450.00"
                and item["coversFullAmount"] is True
                for item in candidates
            )

            pool = await list_company_advance_offset_pool(
                session, company_id=COMPANY, as_of_period=date(2026, 11, 1)
            )
            assert any(
                item["accountCode"] == "1122"
                and item["partnerId"] == customer.id
                and item["availableBalance"] == "2450.00"
                for item in pool
            )

            prev = await preview_voucher_lines(
                session,
                "inv-gldt-target-2450",
                company_id=COMPANY,
                payer="advance_offset",
                category="主营业务收入",
                offset_account_code="1122",
            )
            assert not any(w["code"] == "ADVANCE_BALANCE_INSUFFICIENT" for w in prev["warnings"])
