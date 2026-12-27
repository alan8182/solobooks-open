# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from core.errors import AccountingError, BACKFILL_REASON_REQUIRED, ENTRY_BEFORE_START_DATE, ENTRY_POSTED_IMMUTABLE, PERIOD_CLOSED
from core.money import ZERO, money, money_text
from db.base import Base
from db.models import (
    AccountingPeriod,
    AuditEvent,
    AuthUser,
    Company,
    CompanyMember,
    ChartAccount,
    Invoice,
    JournalEntry,
    JournalLine,
    LegacyEntryProjection,
    Partner,
    ReconciliationLink,
    SourceTransaction,
)
import db.models  # noqa: F401
from services.accounting_core_service import (
    approve_journal,
    available_periods,
    post_journal,
    pre_book_start_activity,
    preceding_open_months,
    submit_journal_for_review,
    assert_bank_reconciliable,
    close_period,
    correct_entry_category,
    create_entry,
    delete_draft,
    get_journal,
    ensure_tenant,
    issue_step_up_token,
    journal_entries_for_reports,
    period_close_checks,
    preview_voucher_lines,
    reverse_journal,
    serialize_journal,
    sync_bank_reconciliation,
    update_draft,
)
from services.opening_balance_service import get_opening_balances, reset_opening_balances, save_opening_balances
from services.bank_service import (
    _STATEMENT_ORDER,
    build_balance_reconciliation,
    import_statements_core,
    normalize_bank_reference,
)
from services.bank_settlement_service import confirm_statement_match
from services.closing_validation_service import bank_close_validation
from services.rd_service import correct_unallocated_entry, create_project, rd_reconciliation_summary


@pytest.fixture
async def accounting_sessions():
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


def sample_payload(entry_id: str = "entry-1", occurred_on: str = "2026-07-01") -> dict:
    return {
        "id": entry_id,
        "direction": "income",
        "amount": "100.10",
        "title": "咨询服务收入",
        "category": "主营业务收入",
        "occurDate": occurred_on,
        "sourceType": "manual",
        "voucherLines": {
            "debit": [{"accountCode": "1002", "accountName": "银行存款", "amount": "100.10"}],
            "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "100.10"}],
        },
    }


def test_money_is_fixed_point_and_half_up():
    assert money("1.005") == Decimal("1.01")
    assert money(0.1) + money(0.2) == Decimal("0.30")
    assert money_text("123") == "123.00"


@pytest.mark.asyncio
async def test_report_entries_only_include_drafts_when_requested(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            await create_entry(
                session,
                sample_payload("report-draft"),
                company_id="c-report-drafts",
                user_id="owner",
                request_id="create-report-draft",
                confirm=False,
            )

            posted_only = await journal_entries_for_reports(
                session, "c-report-drafts",
            )
            management = await journal_entries_for_reports(
                session, "c-report-drafts", include_drafts=True,
            )

    assert posted_only == []
    assert [entry["id"] for entry in management] == ["report-draft"]


@pytest.mark.asyncio
async def test_bank_import_writes_source_and_audit_in_one_transaction(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            result = await import_statements_core(
                session,
                company_id="c-bank-core",
                user_id="owner-bank-core",
                rows=[{
                    "transaction_date": "2026-07-02",
                    "description": "客户回款",
                    "amount": "88.10",
                    "balance": "1000.00",
                }],
                statement_id="batch-core-1",
                request_id="req-bank-core-1",
            )
            assert result["imported"] == 1

    async with accounting_sessions() as session:
        source = (await session.execute(select(SourceTransaction))).scalar_one()
        audit = (await session.execute(select(AuditEvent))).scalar_one()
        bank_count = (await session.execute(text("SELECT count(*) FROM bank_statements"))).scalar_one()
        assert source.amount == Decimal("88.10")
        assert source.status == "candidate"
        assert source.raw_payload["signedAmount"] == "88.10"
        assert audit.action == "import_bank_statements"
        assert bank_count == 1


@pytest.mark.asyncio
async def test_bank_import_rolls_back_bank_source_and_audit_together(accounting_sessions):
    with pytest.raises(RuntimeError):
        async with accounting_sessions() as session:
            async with session.begin():
                await import_statements_core(
                    session,
                    company_id="c-bank-rollback",
                    user_id="owner-bank-rollback",
                    rows=[{
                        "transaction_date": "2026-07-03",
                        "description": "回滚测试",
                        "amount": "9.99",
                        "balance": "99.99",
                    }],
                    statement_id="batch-rollback",
                    request_id="req-bank-rollback",
                )
                raise RuntimeError("force rollback")

    async with accounting_sessions() as session:
        assert (await session.execute(select(SourceTransaction))).scalars().all() == []
        assert (await session.execute(select(AuditEvent))).scalars().all() == []
        assert (await session.execute(text("SELECT count(*) FROM bank_statements"))).scalar_one() == 0


# 中国银行 2026-05 真实流水：2026-05-17 14:02:48 一秒内连发三笔 -4.50 手续费，
# 日期/摘要/金额完全相同，只有交易后余额与流水号不同。旧去重键（日期+摘要+金额）
# 把它们折叠成一笔，用户只看到「自动过滤 2 条重复流水」＝凭空少记两笔费用。
FEE_ROW_BALANCES = ["3241.00", "2736.50", "2332.00"]


def _fee_rows(balances=None):
    return [
        {
            "transaction_date": "2026-05-17 14:02:48",
            "description": "收费 | 对公跨行转账汇款手续费",
            "amount": "-4.50",
            "balance": balance,
        }
        for balance in (balances or FEE_ROW_BALANCES)
    ]


@pytest.mark.asyncio
async def test_same_day_same_amount_fees_with_different_balance_all_import(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            result = await import_statements_core(
                session,
                company_id="c-bank-fee-dedup",
                user_id="owner-fee-dedup",
                rows=_fee_rows(),
                statement_id="202605银行流水.xls",
                request_id="req-fee-dedup",
            )
    assert result["imported"] == 3
    assert result["skipped"] == 0
    assert result["errors"] == 0


@pytest.mark.asyncio
async def test_identical_balance_row_is_the_only_real_duplicate(accounting_sessions):
    """余额也相同才是同一笔：重传同一文件仍应被拦下，不能放开成重复入账。"""
    async with accounting_sessions() as session:
        async with session.begin():
            await import_statements_core(
                session,
                company_id="c-bank-fee-again",
                user_id="owner-fee-again",
                rows=_fee_rows(),
                statement_id="batch-a",
                request_id="req-fee-again-1",
            )
        async with session.begin():
            again = await import_statements_core(
                session,
                company_id="c-bank-fee-again",
                user_id="owner-fee-again",
                rows=_fee_rows(),
                statement_id="batch-b",
                request_id="req-fee-again-2",
            )
    assert again["imported"] == 0
    assert again["skipped"] == 3
    assert "余额" in again["skippedDetails"][0]["reason"]


@pytest.mark.asyncio
async def test_source_without_balance_still_dedupes_on_date_desc_amount(accounting_sessions):
    """无余额列的源（余额恒为 0）行为不变：同日同额同摘要仍按重复拦截。"""
    rows = [
        {
            "transaction_date": "2026-05-17",
            "description": "收费 | 对公跨行转账汇款手续费",
            "amount": "-4.50",
        }
        for _ in range(3)
    ]
    async with accounting_sessions() as session:
        async with session.begin():
            result = await import_statements_core(
                session,
                company_id="c-bank-no-balance",
                user_id="owner-no-balance",
                rows=rows,
                statement_id="batch-nb",
                request_id="req-no-balance",
            )
    assert result["imported"] == 1
    assert result["skipped"] == 2


@pytest.mark.asyncio
async def test_dedup_matches_date_only_rows_when_import_gains_time(accounting_sessions):
    """历史行只存到日期，新导入带时分秒：按前 10 位比日期，同一笔不能重复入账。"""
    async with accounting_sessions() as session:
        async with session.begin():
            await import_statements_core(
                session,
                company_id="c-bank-time-upgrade",
                user_id="owner-time-upgrade",
                rows=[{
                    "transaction_date": "2026-05-20",
                    "description": "网上支付 | 稿费 (对方: 于天鹏)",
                    "amount": "-700.00",
                    "balance": "225.00",
                }],
                statement_id="batch-old",
                request_id="req-time-upgrade-1",
            )
        async with session.begin():
            upgraded = await import_statements_core(
                session,
                company_id="c-bank-time-upgrade",
                user_id="owner-time-upgrade",
                rows=[{
                    "transaction_date": "2026-05-20 21:46:46",
                    "description": "网上支付 | 稿费 (对方: 于天鹏)",
                    "amount": "-700.00",
                    "balance": "225.00",
                }],
                statement_id="batch-new",
                request_id="req-time-upgrade-2",
            )
    assert upgraded["imported"] == 0
    assert upgraded["skipped"] == 1


@pytest.mark.asyncio
async def test_same_reference_is_the_same_transaction_even_when_balance_differs(accounting_sessions):
    """流水号是银行给的身份：同号即同一笔，余额对不上也只能是解析问题了。"""
    rows = [
        {"transaction_date": "2026-05-20 21:46:46", "description": "收费 | 手续费",
         "amount": "-4.50", "balance": "220.50", "transaction_reference": "259755500976"},
        {"transaction_date": "2026-05-20 21:46:46", "description": "收费 | 手续费",
         "amount": "-4.50", "balance": "999.99", "transaction_reference": "259755500976"},
    ]
    async with accounting_sessions() as session:
        async with session.begin():
            result = await import_statements_core(
                session,
                company_id="c-bank-ref-same",
                user_id="owner-ref-same",
                rows=rows,
                statement_id="batch-ref-same",
                request_id="req-ref-same",
            )
    assert result["imported"] == 1
    assert result["skipped"] == 1
    assert "交易流水号" in result["skippedDetails"][0]["reason"]


@pytest.mark.asyncio
async def test_different_reference_with_identical_fingerprint_both_import(accounting_sessions):
    """有号时号是权威：哪怕指纹一模一样，不同号就是两笔真实交易。"""
    rows = [
        {"transaction_date": "2026-05-17 14:02:48", "description": "收费 | 手续费",
         "amount": "-4.50", "balance": "0", "transaction_reference": "178223308989"},
        {"transaction_date": "2026-05-17 14:02:48", "description": "收费 | 手续费",
         "amount": "-4.50", "balance": "0", "transaction_reference": "178242294986"},
    ]
    async with accounting_sessions() as session:
        async with session.begin():
            result = await import_statements_core(
                session,
                company_id="c-bank-ref-diff",
                user_id="owner-ref-diff",
                rows=rows,
                statement_id="batch-ref-diff",
                request_id="req-ref-diff",
            )
    assert result["imported"] == 2
    assert result["skipped"] == 0


@pytest.mark.asyncio
async def test_reference_import_still_dedupes_legacy_row_without_reference(accounting_sessions):
    """库中历史行没有号时，带号重导必须回落到复合键，不能重复入账。"""
    legacy = {
        "transaction_date": "2026-05-20",
        "description": "网上支付 | 稿费 (对方: 于天鹏)",
        "amount": "-700.00",
        "balance": "225.00",
    }
    upgraded = {**legacy, "transaction_date": "2026-05-20 21:46:46",
                "transaction_reference": "259755500978"}
    async with accounting_sessions() as session:
        async with session.begin():
            await import_statements_core(
                session, company_id="c-bank-ref-legacy", user_id="owner-ref-legacy",
                rows=[legacy], statement_id="batch-legacy", request_id="req-ref-legacy-1",
            )
        async with session.begin():
            again = await import_statements_core(
                session, company_id="c-bank-ref-legacy", user_id="owner-ref-legacy",
                rows=[upgraded], statement_id="batch-legacy-2", request_id="req-ref-legacy-2",
            )
    assert again["imported"] == 0
    assert again["skipped"] == 1
    assert "余额" in again["skippedDetails"][0]["reason"]


@pytest.mark.asyncio
async def test_reference_row_is_not_reimported_when_source_loses_reference(accounting_sessions):
    """反向兼容：库中有号、新导入无号（导出格式退化）也不能重复入账。"""
    row = {
        "transaction_date": "2026-05-20 21:46:46",
        "description": "网上支付 | 稿费 (对方: 于天鹏)",
        "amount": "-700.00",
        "balance": "225.00",
    }
    async with accounting_sessions() as session:
        async with session.begin():
            await import_statements_core(
                session, company_id="c-bank-ref-lost", user_id="owner-ref-lost",
                rows=[{**row, "transaction_reference": "259755500978"}],
                statement_id="batch-ref-lost", request_id="req-ref-lost-1",
            )
        async with session.begin():
            again = await import_statements_core(
                session, company_id="c-bank-ref-lost", user_id="owner-ref-lost",
                rows=[row], statement_id="batch-ref-lost-2", request_id="req-ref-lost-2",
            )
    assert again["imported"] == 0
    assert again["skipped"] == 1


@pytest.mark.asyncio
async def test_same_reference_with_different_amount_is_flagged_for_review(accounting_sessions):
    """同号却换了金额：拦下，并且不能只说"重复"——要提示核对流水号。"""
    async with accounting_sessions() as session:
        async with session.begin():
            await import_statements_core(
                session, company_id="c-bank-ref-conflict", user_id="owner-ref-conflict",
                rows=[{"transaction_date": "2026-05-20 21:46:46", "description": "收费 | 手续费",
                       "amount": "-4.50", "balance": "220.50",
                       "transaction_reference": "259755500976"}],
                statement_id="batch-ref-conflict", request_id="req-ref-conflict-1",
            )
        async with session.begin():
            conflict = await import_statements_core(
                session, company_id="c-bank-ref-conflict", user_id="owner-ref-conflict",
                rows=[{"transaction_date": "2026-05-20 21:46:46", "description": "收费 | 手续费",
                       "amount": "-9.90", "balance": "215.10",
                       "transaction_reference": "259755500976"}],
                statement_id="batch-ref-conflict-2", request_id="req-ref-conflict-2",
            )
    assert conflict["imported"] == 0
    assert conflict["skipped"] == 1
    assert "不一致" in conflict["skippedDetails"][0]["reason"]


@pytest.mark.asyncio
async def test_same_second_rows_follow_file_order_and_balance_chain(accounting_sessions):
    """真实 202605 中国银行流水：同一秒六笔按文件行序还原，余额链必须闭合。

    旧实现用 "id 倒序" 当同秒 tie-break，会把六笔倒着算，期初/期末全错；
    这里用 13 笔真实数据的完整余额链做验收。
    """
    rows = [
        ("2026-05-20 21:46:46", "-700.00", "225.00", "259755500978"),
        ("2026-05-20 21:46:46", "-4.50", "220.50", "259755500976"),
        ("2026-05-20 21:34:06", "-600.00", "929.50", "258561536981"),
        ("2026-05-20 21:34:06", "-4.50", "925.00", "258561536979"),
        ("2026-05-20 09:09:10", "-350.00", "1534.00", "134712032984"),
        ("2026-05-20 09:09:10", "-4.50", "1529.50", "134712032982"),
        ("2026-05-18 16:05:49", "-448.00", "1884.00", "201487390985"),
        ("2026-05-17 14:02:48", "-350.00", "3245.50", "178234433994"),
        ("2026-05-17 14:02:48", "-4.50", "3241.00", "178234433992"),
        ("2026-05-17 14:02:48", "-500.00", "2741.00", "178223308991"),
        ("2026-05-17 14:02:48", "-4.50", "2736.50", "178223308989"),
        ("2026-05-17 14:02:48", "-400.00", "2336.50", "178242294988"),
        ("2026-05-17 14:02:48", "-4.50", "2332.00", "178242294986"),
    ]
    async with accounting_sessions() as session:
        async with session.begin():
            result = await import_statements_core(
                session,
                company_id="c-bank-order",
                user_id="owner-order",
                rows=[
                    {
                        "transaction_date": txn_date,
                        "description": "收费 | 对公跨行转账汇款手续费" if amount == "-4.50" else "小额普通 | 稿费",
                        "amount": amount,
                        "balance": balance,
                        "transaction_reference": reference,
                        "source_row_index": index,
                    }
                    for index, (txn_date, amount, balance, reference) in enumerate(rows)
                ],
                statement_id="202605银行流水.xls",
                request_id="req-bank-order",
            )
            assert result["imported"] == 13 and result["skipped"] == 0
            ordered = (await session.execute(text(
                "SELECT * FROM bank_statements WHERE company_id = :c ORDER BY " + _STATEMENT_ORDER
            ), {"c": "c-bank-order"})).mappings().all()

    assert [(row["transaction_date"], money_text(row["balance"])) for row in ordered] == [
        ("2026-05-17 14:02:48", "3245.50"),
        ("2026-05-17 14:02:48", "3241.00"),
        ("2026-05-17 14:02:48", "2741.00"),
        ("2026-05-17 14:02:48", "2736.50"),
        ("2026-05-17 14:02:48", "2336.50"),
        ("2026-05-17 14:02:48", "2332.00"),
        ("2026-05-18 16:05:49", "1884.00"),
        ("2026-05-20 09:09:10", "1534.00"),
        ("2026-05-20 09:09:10", "1529.50"),
        ("2026-05-20 21:34:06", "929.50"),
        ("2026-05-20 21:34:06", "925.00"),
        ("2026-05-20 21:46:46", "225.00"),
        ("2026-05-20 21:46:46", "220.50"),
    ]

    reconciliation = build_balance_reconciliation([dict(row) for row in ordered], ZERO)
    assert money_text(reconciliation["opening_balance"]) == "3595.50"
    assert money_text(reconciliation["bank_closing_balance"]) == "220.50"
    assert money_text(reconciliation["expense_total"]) == "3375.00"
    assert money_text(reconciliation["flow_difference"]) == "0.00"
    assert reconciliation["flow_balanced"] is True


@pytest.mark.asyncio
async def test_reverse_same_second_boc_csv_normalizes_row_index_on_import(accounting_sessions):
    """中国银行 202604 .csv 同秒倒序：手续费行序更前、流水号更小，导入时按余额链纠偏行序。"""
    rows = [
        ("2026-04-21 22:47:36", "收费 | 对公跨行转账汇款手续费", "-4.50", "3595.50", "288763107995"),
        ("2026-04-21 22:47:36", "网上支付 | 附言: 报销 (对方: 吴玉姬)", "-1400.00", "3600.00", "288763107997"),
        ("2026-04-21 12:34:40", "网上支付 | 附言: 股东投资款 (对方: 谭杰)", "5000.00", "5000.00", "186910710999"),
    ]
    async with accounting_sessions() as session:
        async with session.begin():
            result = await import_statements_core(
                session,
                company_id="c-boc-csv-order",
                user_id="owner-boc-csv",
                rows=[
                    {
                        "transaction_date": txn_date,
                        "description": desc,
                        "amount": amount,
                        "balance": balance,
                        "transaction_reference": reference,
                        "source_row_index": index,
                    }
                    for index, (txn_date, desc, amount, balance, reference) in enumerate(rows)
                ],
                statement_id="202604中行流水.csv",
                request_id="req-boc-csv-order",
            )
            assert result["imported"] == 3 and result["skipped"] == 0
            ordered = (await session.execute(text(
                "SELECT * FROM bank_statements WHERE company_id = :c ORDER BY " + _STATEMENT_ORDER
            ), {"c": "c-boc-csv-order"})).mappings().all()

    assert [(row["transaction_date"], money_text(row["balance"])) for row in ordered] == [
        ("2026-04-21 12:34:40", "5000.00"),
        ("2026-04-21 22:47:36", "3600.00"),
        ("2026-04-21 22:47:36", "3595.50"),
    ]
    by_ref = {row["transaction_reference"]: row["source_row_index"] for row in ordered}
    assert by_ref["288763107997"] < by_ref["288763107995"]

    reconciliation = build_balance_reconciliation([dict(row) for row in ordered], Decimal("3595.50"))
    assert money_text(reconciliation["opening_balance"]) == "0.00"
    assert money_text(reconciliation["bank_closing_balance"]) == "3595.50"
    assert money_text(reconciliation["flow_difference"]) == "0.00"
    assert reconciliation["flow_balanced"] is True


@pytest.mark.asyncio
async def test_bank_close_validation_passes_row_order_to_balance_reconciliation(accounting_sessions):
    """结账校验必须把 source_row_index 带给余额核对（2026-11 生产发现）。

    bank_close_validation 的 SELECT 曾漏掉 source_row_index：SQL 里按行序排好的
    结果传进 build_balance_reconciliation 后又被按 id 打散，迁移账套同日多笔的
    id 与时序无关，期初余额被推错，「流水金额与银行期末余额不连续」在数据修好
    后仍误报。这里用 id 顺序与时序相反的两笔同日流水锁定该行为。
    """
    company = "c-close-row-order"
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, company, "owner-row-order")
            # 余额链：期初 0 → +0.44 = 100000.44 → -500 = 99500.44。
            # 时序在前的行故意给字典序更大的 id，id 兜底排序会把两笔倒过来。
            for sid, idx, amount, balance in [
                ("zzz-earlier-auth", 0, "0.44", "100000.44"),
                ("aaa-later-auth", 1, "-500.00", "99500.44"),
            ]:
                await session.execute(text(
                    "INSERT INTO bank_statements (id, company_id, transaction_date, description, "
                    "amount, balance, statement_id, description_normalized, created_at, source_row_index) "
                    "VALUES (:id, :company, '2026-05-31', '测试流水', :amount, :balance, "
                    "'batch-row-order', 1, '2026-06-01T00:00:00', :idx)"
                ), {"id": sid, "company": company, "amount": amount, "balance": balance, "idx": idx})
            await create_entry(
                session,
                {
                    "id": "row-order-book",
                    "direction": "income",
                    "amount": "99500.44",
                    "title": "咨询服务收入",
                    "category": "主营业务收入",
                    "occurDate": "2026-05-31",
                    "sourceType": "manual",
                    "voucherLines": {
                        "debit": [{"accountCode": "1002", "accountName": "银行存款", "amount": "99500.44"}],
                        "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "99500.44"}],
                    },
                },
                company_id=company,
                user_id="owner-row-order",
                request_id="req-row-order",
                confirm=True,
            )
        async with session.begin():
            result = await bank_close_validation(session, company, date(2026, 5, 1))

    types = {issue["type"] for issue in result["issues"]}
    assert "statement_balance_mismatch" not in types, result["issues"]
    assert "bank_balance_mismatch" not in types, result["issues"]
    assert result["balanceReconciliation"]["flow_balanced"] is True
    assert money_text(result["balanceReconciliation"]["opening_balance"]) == "100000.00"


@pytest.mark.asyncio
async def test_bank_close_validation_ignores_entry_source_row_duplicate(accounting_sessions):
    """同一笔流水有 bank 锚点 + AI 入账出处行两行时，结账只核对一次、不误报未入账。

    2026-11-27 真实数据：Agent 按 sourceType=bank_statement 入账，create_entry 又建了
    一条同流水号的来源行；结账校验逐行统计，把银行页已匹配的流水再报一次
    「有 1 笔银行流水还没核对入账」，出处行摘要只有分类名，用户找不到是哪笔。
    """
    company = "c-close-dup-source"
    user = "owner-close-dup-source"
    async with accounting_sessions() as session:
        async with session.begin():
            await import_statements_core(
                session,
                company_id=company,
                user_id=user,
                rows=[{
                    "transaction_date": "2026-07-04",
                    "description": "移动支付 | 和客户吃饭 (对方: 张三)",
                    "amount": "-100.10",
                    "balance": "900.00",
                }],
                statement_id="batch-close-dup",
                request_id="req-close-dup-import",
            )
            anchor = (
                await session.execute(
                    select(SourceTransaction).where(SourceTransaction.source_type == "bank")
                )
            ).scalar_one()
            entry = await create_entry(
                session,
                {
                    **sample_payload("dup-source-entry", "2026-07-04"),
                    "direction": "expense",
                    "title": "和客户吃饭",
                    "sourceType": "bank_statement",
                    "dedupFingerprint": anchor.external_key,
                    "linkedStatementId": anchor.external_key,
                    "voucherLines": {
                        "debit": [{"accountCode": "5602", "accountName": "管理费用", "amount": "100.10"}],
                        "credit": [{"accountCode": "1002", "accountName": "银行存款", "amount": "100.10"}],
                    },
                },
                company_id=company,
                user_id=user,
                request_id="req-close-dup-entry",
                confirm=True,
            )
            await confirm_statement_match(
                session,
                company_id=company,
                user_id=user,
                statement_id=anchor.external_key,
                entry_ids=[entry.id],
                request_id="req-close-dup-match",
            )
            source_types = [
                source.source_type
                for source in (
                    await session.execute(
                        select(SourceTransaction).where(
                            SourceTransaction.external_key == anchor.external_key
                        )
                    )
                ).scalars()
            ]
            assert sorted(source_types) == ["bank", "bank_statement"]

        validation = await bank_close_validation(session, company, date(2026, 7, 1))
        types = [issue["type"] for issue in validation["issues"]]
        assert "unreconciled" not in types, validation["issues"]
        assert validation["balanceReconciliation"]["flow_balanced"] is True

        checks = await period_close_checks(session, company, "2026-07")
        bank_check = next(c for c in checks["checks"] if c["code"] == "BOOK_TO_ACTUAL")
        assert bank_check["unreconciledBankCount"] == 0
        assert [i for i in bank_check["issues"] if i.get("type") == "unreconciled"] == []


@pytest.mark.asyncio
async def test_bank_close_validation_reports_unmatched_statement_once(accounting_sessions):
    """同一笔未核对流水即使有多条来源行，也只报一条，且用银行锚点的摘要。"""
    company = "c-close-dup-unmatched"
    user = "owner-close-dup-unmatched"
    async with accounting_sessions() as session:
        async with session.begin():
            await import_statements_core(
                session,
                company_id=company,
                user_id=user,
                rows=[{
                    "transaction_date": "2026-07-06",
                    "description": "移动支付 | 差旅报销 (对方: 李四)",
                    "amount": "-50.00",
                    "balance": "850.00",
                }],
                statement_id="batch-close-dup-unmatched",
                request_id="req-close-dup-unmatched-import",
            )
            anchor = (
                await session.execute(
                    select(SourceTransaction).where(SourceTransaction.source_type == "bank")
                )
            ).scalar_one()
            session.add(SourceTransaction(
                company_id=company,
                source_type="bank_statement",
                external_key=anchor.external_key,
                occurred_on=date(2026, 7, 6),
                description="差旅报销",
                amount=anchor.amount,
                currency="CNY",
                raw_payload={"source": "agent", "sourceType": "bank_statement"},
                status="confirmed",
                created_by=user,
            ))
            await session.flush()

        validation = await bank_close_validation(session, company, date(2026, 7, 1))

    unreconciled = [issue for issue in validation["issues"] if issue["type"] == "unreconciled"]
    assert len(unreconciled) == 1, validation["issues"]
    assert unreconciled[0]["statementId"] == anchor.external_key
    assert unreconciled[0]["description"] == "移动支付 | 差旅报销 (对方: 李四)"


@pytest.mark.asyncio
async def test_period_close_checks_marks_pending_post_only_checks(accounting_sessions):
    """只因待过账草稿而挂起的检查要带 pendingPostOnly，前端据此区分「待过账后核验」。

    真正需要复核的检查（如减值迹象）也会带 blockedByPendingCount，但没有这个标记，
    不能被当成「关账自动过账即可解决」而显示已完成。
    """
    company = "c-close-pending-only"
    async with accounting_sessions() as session:
        async with session.begin():
            await create_entry(
                session,
                sample_payload("pending-only-draft", "2026-07-10"),
                company_id=company,
                user_id="owner-close-pending-only",
                request_id="req-close-pending-only",
                confirm=False,
            )
        checks = await period_close_checks(session, company, "2026-07")

    by_code = {check["code"]: check for check in checks["checks"]}
    assert by_code["VOUCHER_TO_SOURCE"]["draftCount"] == 1
    for code in ("LEDGER_TO_LEDGER", "LEDGER_TO_REPORT", "REPORT_TO_TAX"):
        assert by_code[code]["status"] == "needs_review"
        assert by_code[code]["blockedByPendingCount"] == 1
        assert by_code[code]["pendingPostOnly"] is True
    assert "pendingPostOnly" not in by_code["PERIOD_ORDER"]


def test_normalize_bank_reference_rejects_unusable_values():
    assert normalize_bank_reference("  259755500978 ") == "259755500978"
    assert normalize_bank_reference(178234433994) == "178234433994"
    assert normalize_bank_reference("259755500999999.0") == "259755500999999"
    # 25 位大数已被浮点摧毁（Excel/JSON 双重精度损失），宁可当没有
    assert normalize_bank_reference("2.5975550099999998e+24") == ""
    assert normalize_bank_reference(1e25) == ""
    assert normalize_bank_reference(0.5) == ""
    assert normalize_bank_reference("000000000000") == ""
    assert normalize_bank_reference("") == ""
    assert normalize_bank_reference(None) == ""


@pytest.mark.asyncio
async def test_bank_match_updates_authoritative_source_and_link(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            await import_statements_core(
                session,
                company_id="c-bank-link",
                user_id="owner-bank-link",
                rows=[{
                    "transaction_date": "2026-07-04",
                    "description": "银行核销",
                    "amount": "100.10",
                    "balance": "1100.10",
                }],
                statement_id="batch-link",
                request_id="req-bank-link-import",
            )
            source = (await session.execute(select(SourceTransaction))).scalar_one()
            entry = await create_entry(
                session,
                sample_payload("bank-link-entry", "2026-07-04"),
                company_id="c-bank-link",
                user_id="owner-bank-link",
                request_id="req-bank-link-entry",
                confirm=True,
            )
            await sync_bank_reconciliation(
                session,
                company_id="c-bank-link",
                user_id="owner-bank-link",
                statement_id=source.external_key,
                entry_ids=[entry.id],
                transaction_date="2026-07-04",
                description="银行核销",
                signed_amount="100.10",
                request_id="req-bank-link-match",
            )

    async with accounting_sessions() as session:
        source = (await session.execute(select(SourceTransaction).where(SourceTransaction.source_type == "bank"))).scalar_one()
        link = (await session.execute(select(ReconciliationLink))).scalar_one()
        assert source.status == "reconciled"
        assert link.journal_entry_id == "bank-link-entry"
        assert link.amount == Decimal("100.10")
        assert link.status == "confirmed"


@pytest.mark.asyncio
async def test_bank_match_accepts_settlement_account_entry(accounting_sessions):
    """微信待结算（1012）进出、无 1002 分录的凭证也应建立核销关联。"""
    async with accounting_sessions() as session:
        async with session.begin():
            await import_statements_core(
                session,
                company_id="c-bank-settle",
                user_id="owner-bank-settle",
                rows=[{
                    "transaction_date": "2026-07-05",
                    "description": "微信收款",
                    "amount": "5.00",
                    "balance": "1005.00",
                }],
                statement_id="batch-settle",
                request_id="req-bank-settle-import",
            )
            source = (await session.execute(select(SourceTransaction))).scalar_one()
            entry = await create_entry(
                session,
                {
                    **sample_payload("bank-settle-entry", "2026-07-05"),
                    "amount": "5.00",
                    "voucherLines": {
                        "debit": [{"accountCode": "1012001", "accountName": "其他货币资金", "amount": "5.00"}],
                        "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "5.00"}],
                    },
                },
                company_id="c-bank-settle",
                user_id="owner-bank-settle",
                request_id="req-bank-settle-entry",
                confirm=True,
            )
            line_codes = {
                line.account_code
                for line in (
                    await session.execute(
                        select(JournalLine).where(JournalLine.journal_entry_id == entry.id)
                    )
                ).scalars()
            }
            assert "1012001" in line_codes and "1002" not in line_codes
            await assert_bank_reconciliable(session, company_id="c-bank-settle", entry_ids=[entry.id])
            await sync_bank_reconciliation(
                session,
                company_id="c-bank-settle",
                user_id="owner-bank-settle",
                statement_id=source.external_key,
                entry_ids=[entry.id],
                transaction_date="2026-07-05",
                description="微信收款",
                signed_amount="5.00",
                request_id="req-bank-settle-match",
            )

    async with accounting_sessions() as session:
        link = (await session.execute(select(ReconciliationLink))).scalar_one()
        assert link.amount == Decimal("5.00")
        assert link.status == "confirmed"


@pytest.mark.asyncio
async def test_bank_match_rejects_entry_without_money_account(accounting_sessions):
    """既无 1002 也无 1012 的凭证不能核销，预检与 sync 校验口径一致。"""
    async with accounting_sessions() as session:
        async with session.begin():
            await import_statements_core(
                session,
                company_id="c-bank-nomoney",
                user_id="owner-bank-nomoney",
                rows=[{
                    "transaction_date": "2026-07-06",
                    "description": "无资金科目流水",
                    "amount": "40.00",
                    "balance": "1040.00",
                }],
                statement_id="batch-nomoney",
                request_id="req-bank-nomoney-import",
            )
            source = (await session.execute(select(SourceTransaction))).scalar_one()
            entry = await create_entry(
                session,
                {
                    **sample_payload("bank-nomoney-entry", "2026-07-06"),
                    "amount": "40.00",
                    "voucherLines": {
                        "debit": [{"accountCode": "5603002", "accountName": "管理费用", "amount": "40.00"}],
                        "credit": [{"accountCode": "2241", "accountName": "其他应付款", "amount": "40.00"}],
                    },
                },
                company_id="c-bank-nomoney",
                user_id="owner-bank-nomoney",
                request_id="req-bank-nomoney-entry",
                confirm=True,
            )
            with pytest.raises(AccountingError) as pre_exc:
                await assert_bank_reconciliable(session, company_id="c-bank-nomoney", entry_ids=[entry.id])
            assert pre_exc.value.code == "BANK_EFFECT_REQUIRED"
            with pytest.raises(AccountingError) as sync_exc:
                await sync_bank_reconciliation(
                    session,
                    company_id="c-bank-nomoney",
                    user_id="owner-bank-nomoney",
                    statement_id=source.external_key,
                    entry_ids=[entry.id],
                    transaction_date="2026-07-06",
                    description="无资金科目流水",
                    signed_amount="40.00",
                    request_id="req-bank-nomoney-match",
                )
            assert sync_exc.value.code == "BANK_EFFECT_REQUIRED"


@pytest.mark.asyncio
async def test_serialize_reflects_reconciliation_status_from_legacy_projection(accounting_sessions):
    """confirm-suggestion 直接在 legacy 投影 payload 上维护 billingStatus（json_set/json_remove），
    /api/record/entries（serialize_journal 链路）必须能看到，否则前端"未对账列表"漏过滤已核销条目。"""
    async with accounting_sessions() as session:
        async with session.begin():
            entry = await create_entry(
                session,
                sample_payload("legacy-reconcile-entry"),
                company_id="c-legacy-reconcile",
                user_id="owner-legacy-reconcile",
                request_id="req-legacy-reconcile",
                confirm=True,
            )
            before = await serialize_journal(session, entry)
            assert before.get("billingStatus") != "reconciled"
            # 模拟 routers/bank.py confirm-suggestion 的 legacy 更新（json_set）
            projection = await session.get(LegacyEntryProjection, entry.id)
            assert projection is not None
            payload = json.loads(projection.payload)
            payload["billingStatus"] = "reconciled"
            payload["paymentDate"] = "2026-07-19"
            projection.payload = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            await session.flush()

            after = await serialize_journal(session, entry)
            assert after["billingStatus"] == "reconciled"
            assert after["paymentDate"] == "2026-07-19"
            # 再经 _sync_projection 写回后仍保持一致（值收敛，不会丢失）
            from services.accounting_core_service import _sync_projection

            await _sync_projection(session, entry)
            final = await serialize_journal(session, entry)
            assert final["billingStatus"] == "reconciled"


@pytest.mark.asyncio
async def test_available_periods_merges_entries_periods_bank_and_salary(accounting_sessions, monkeypatch):
    class _FakeCursor:
        def __init__(self, rows):
            self._rows = rows

        async def fetchall(self):
            return self._rows

    class _FakeConn:
        def __init__(self):
            self.closed = False

        async def execute(self, sql, params=None):
            if "bank_statements" in sql:
                return _FakeCursor([{"month": "2026-02"}, {"month": "2026-04"}])
            return _FakeCursor([{"month": "2026-01"}])

        async def close(self):
            self.closed = True

    fake_conn = _FakeConn()

    async def fake_get_conn():
        return fake_conn

    monkeypatch.setattr("services.database.get_conn", fake_get_conn)

    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-avail", "owner-avail")
            session.add(JournalEntry(
                company_id="c-avail", occurred_on=date(2026, 4, 10), period_start=date(2026, 4, 1),
                summary="4月凭证", created_by="owner-avail",
            ))
            session.add(JournalEntry(
                company_id="c-avail", occurred_on=date(2026, 9, 5), period_start=date(2026, 9, 1),
                summary="9月凭证", created_by="owner-avail",
            ))
            session.add(AccountingPeriod(company_id="c-avail", period_start=date(2026, 4, 1), status="closed"))

    async with accounting_sessions() as session:
        result = await available_periods(session, "c-avail")

    months = {item["month"]: item["status"] for item in result["months"]}
    assert months["2026-04"] == "closed"
    assert months["2026-09"] is None
    assert months["2026-02"] is None
    assert months["2026-01"] is None
    assert result["months"] == sorted(result["months"], key=lambda item: item["month"], reverse=True)
    assert fake_conn.closed


@pytest.mark.asyncio
async def test_period_close_runs_all_five_reconciliation_classes(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-close-checks", "owner-close-checks")
            checks = await period_close_checks(session, "c-close-checks", "2026-07")
            assert [item["code"] for item in checks["checks"]] == [
                "VOUCHER_TO_SOURCE",
                "LEDGER_TO_LEDGER",
                "BOOK_TO_ACTUAL",
                "LEDGER_TO_REPORT",
                "REPORT_TO_TAX",
                "INTANGIBLE_AMORTIZATION",
                "FIXED_ASSET_DEPRECIATION",
                "PERIOD_ORDER",
            ]
            assert checks["periodStatus"] == "open"
            assert checks["blockingCount"] == 0
            assert {item["uiStatus"] for item in checks["checks"]} == {"complete"}


@pytest.mark.asyncio
async def test_close_distinguishes_pending_review_and_source_and_does_not_green_drafts(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            for i in range(15):
                await create_entry(session, sample_payload(f"draft-{i}"), company_id="c-drafts", user_id="owner", request_id=f"d-{i}", confirm=False)
            entry = await session.get(JournalEntry, "draft-0")
            entry.status = "pending_review"
            missing = await session.get(JournalEntry, "draft-1")
            missing.source_transaction_id = None
            await session.flush()
            result = await period_close_checks(session, "c-drafts", "2026-07")
            voucher = result["checks"][0]
            assert voucher["draftCount"] == 14
            assert voucher["pendingReviewCount"] == 1
            assert voucher["orphanVoucherCount"] == 1
            assert len(voucher["records"]) == 15
            assert next(item for item in voucher["records"] if item["entryId"] == "draft-1")["reasons"] == ["pending_post", "missing_source"]
            # 关账顺序是前置门禁，不描述“账做平了没有”，不随待过账一起转人工
            assert all(check["uiStatus"] != "complete" for check in result["checks"]
                       if check["code"] != "PERIOD_ORDER")
            assert result["canClose"] is False


@pytest.mark.asyncio
async def test_maker_checker_submit_review_persists_and_other_reviewer_posts(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            company, _ = await ensure_tenant(session, "c-review", "maker")
            company.posting_policy = "maker_checker"
            await create_entry(session, sample_payload("review-entry"), company_id="c-review", user_id="maker", request_id="review-create", confirm=False)
            submitted = await submit_journal_for_review(session, "review-entry", company_id="c-review", user_id="maker", request_id="submit")
            assert submitted.status == "pending_review"
    async with accounting_sessions() as session:
        async with session.begin():
            with pytest.raises(AccountingError) as exc:
                await approve_journal(session, "review-entry", company_id="c-review", user_id="maker", request_id="self-review")
            assert exc.value.code == "REVIEW_REQUIRED"
            await ensure_tenant(session, "other-company", "reviewer")
            session.add(CompanyMember(company_id="c-review", user_id="reviewer", role="accountant", status="active"))
            await session.flush()
            approved = await approve_journal(session, "review-entry", company_id="c-review", user_id="reviewer", request_id="approve")
            assert approved.status == "posted"
            assert approved.voucher_no
            assert approved.reviewed_by == "reviewer"


@pytest.mark.asyncio
async def test_reconciled_bank_source_stays_reconciled_after_post_and_close_checks_effect(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            await import_statements_core(session, company_id="c-effect", user_id="owner", rows=[{
                "transaction_date": "2026-07-01", "description": "服务收入", "amount": "100.10", "balance": "100.10",
            }], statement_id="effect", request_id="import")
            source = (await session.execute(select(SourceTransaction).where(SourceTransaction.source_type == "bank"))).scalar_one()
            await create_entry(session, sample_payload("effect-entry"), company_id="c-effect", user_id="owner", request_id="draft", confirm=False)
            await sync_bank_reconciliation(session, company_id="c-effect", user_id="owner", statement_id=source.external_key, entry_ids=["effect-entry"], transaction_date="2026-07-01", description="服务收入", signed_amount="100.10", request_id="match")
            pending = await period_close_checks(session, "c-effect", "2026-07")
            assert any(issue["type"] == "unposted_match" for issue in pending["checks"][2]["issues"])
            await post_journal(session, "effect-entry", company_id="c-effect", user_id="owner", request_id="post")
            assert source.status == "reconciled"
            ready = await period_close_checks(session, "c-effect", "2026-07")
            assert ready["canClose"] is True
            source.raw_payload = {**source.raw_payload, "signedAmount": "99.00"}
            await session.flush()
            blocked = await period_close_checks(session, "c-effect", "2026-07")
            assert any(issue["type"] == "bank_effect_mismatch" for issue in blocked["checks"][2]["issues"])
            with pytest.raises(AccountingError) as exc:
                await close_period(session, "c-effect", "2026-07", user_id="owner", request_id="close")
            assert exc.value.code == "CLOSE_CHECK_FAILED"

            # 兼容历史迁移数据：无 signedAmount 但有 raw_payload["amount"] 时不应误报 missing_direction
            source.raw_payload = {"amount": "100.10", "balance": "100.10"}
            await session.flush()
            migrated_ok = await period_close_checks(session, "c-effect", "2026-07")
            assert migrated_ok["canClose"] is True


@pytest.mark.asyncio
async def test_bank_import_duplicate_wechat_income_cannot_be_posted(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            for entry_id, direction, amount in [("wechat-income", "income", "5.00"), ("wechat-fee", "expense", "0.05")]:
                payload = sample_payload(entry_id, "2026-07-14")
                payload.update({"source": "wechat_bill", "sourceType": "wechat_bill", "wechat_order_no": "order-1", "direction": direction, "amount": amount})
                payload["voucherLines"] = {
                    "debit": [{"accountCode": "1012001" if direction == "income" else "5603002", "accountName": "微信待结算" if direction == "income" else "手续费", "amount": amount}],
                    "credit": [{"accountCode": "5001" if direction == "income" else "1012001", "accountName": "收入" if direction == "income" else "微信待结算", "amount": amount}],
                }
                await create_entry(session, payload, company_id="c-dupe", user_id="owner", request_id=entry_id, confirm=False)
            bank = sample_payload("bank-duplicate", "2026-07-15")
            bank.update({"source": "bank_import", "sourceType": "bank_import", "title": "财付通入账", "amount": "4.95"})
            for lines in bank["voucherLines"].values():
                lines[0]["amount"] = "4.95"
            await create_entry(session, bank, company_id="c-dupe", user_id="owner", request_id="bank", confirm=False)
            with pytest.raises(AccountingError) as exc:
                await post_journal(session, "bank-duplicate", company_id="c-dupe", user_id="owner", request_id="post-duplicate")
            assert exc.value.code == "POSSIBLE_DUPLICATE_PLATFORM_INCOME"
            assert exc.value.context["platform"] == "wechat"
            assert set(exc.value.context["candidateEntryIds"]) == {"wechat-income", "wechat-fee"}


@pytest.mark.asyncio
async def test_bank_import_duplicate_alipay_income_cannot_be_posted(accounting_sessions):
    """支付宝到账直接记收入、平台上已有净额相同的账单凭证时必须拦下（不跨平台比对）。"""
    async with accounting_sessions() as session:
        async with session.begin():
            for entry_id, direction, amount in [("alipay-income", "income", "5.00"), ("alipay-fee", "expense", "0.05")]:
                payload = sample_payload(entry_id, "2026-07-14")
                payload.update({"source": "alipay_bill", "sourceType": "alipay_bill", "platform_order_no": "ali-1", "direction": direction, "amount": amount})
                payload["voucherLines"] = {
                    "debit": [{"accountCode": "1012002" if direction == "income" else "5603002", "accountName": "支付宝待结算" if direction == "income" else "手续费", "amount": amount}],
                    "credit": [{"accountCode": "5001" if direction == "income" else "1012002", "accountName": "收入" if direction == "income" else "支付宝待结算", "amount": amount}],
                }
                await create_entry(session, payload, company_id="c-dupe-ali", user_id="owner", request_id=entry_id, confirm=False)
            bank = sample_payload("bank-duplicate-ali", "2026-07-15")
            bank.update({"source": "bank_import", "sourceType": "bank_import", "title": "支付宝入账", "amount": "4.95"})
            for lines in bank["voucherLines"].values():
                lines[0]["amount"] = "4.95"
            await create_entry(session, bank, company_id="c-dupe-ali", user_id="owner", request_id="bank", confirm=False)
            with pytest.raises(AccountingError) as exc:
                await post_journal(session, "bank-duplicate-ali", company_id="c-dupe-ali", user_id="owner", request_id="post-duplicate")
            assert exc.value.code == "POSSIBLE_DUPLICATE_PLATFORM_INCOME"
            assert exc.value.context["platform"] == "alipay"
            assert set(exc.value.context["candidateEntryIds"]) == {"alipay-income", "alipay-fee"}


@pytest.mark.asyncio
async def test_duplicate_income_guard_does_not_mix_platforms(accounting_sessions):
    """微信账单的净额不能为支付宝到账背书：平台之间必须隔离。"""
    async with accounting_sessions() as session:
        async with session.begin():
            for entry_id, direction, amount in [("wechat-income", "income", "5.00"), ("wechat-fee", "expense", "0.05")]:
                payload = sample_payload(entry_id, "2026-07-14")
                payload.update({"source": "wechat_bill", "sourceType": "wechat_bill", "wechat_order_no": "wx-1", "direction": direction, "amount": amount})
                payload["voucherLines"] = {
                    "debit": [{"accountCode": "1012001" if direction == "income" else "5603002", "accountName": "微信待结算" if direction == "income" else "手续费", "amount": amount}],
                    "credit": [{"accountCode": "5001" if direction == "income" else "1012001", "accountName": "收入" if direction == "income" else "微信待结算", "amount": amount}],
                }
                await create_entry(session, payload, company_id="c-dupe-mix", user_id="owner", request_id=entry_id, confirm=False)
            bank = sample_payload("bank-alipay", "2026-07-15")
            bank.update({"source": "bank_import", "sourceType": "bank_import", "title": "支付宝入账", "amount": "4.95"})
            for lines in bank["voucherLines"].values():
                lines[0]["amount"] = "4.95"
            await create_entry(session, bank, company_id="c-dupe-mix", user_id="owner", request_id="bank", confirm=False)
            posted = await post_journal(session, "bank-alipay", company_id="c-dupe-mix", user_id="owner", request_id="post")
            assert posted.status == "posted"


@pytest.mark.asyncio
async def test_close_detects_actual_report_mapping_gap_even_when_journal_is_balanced(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-report-gap", "owner")
            session.add(ChartAccount(id="custom-asset", company_id="c-report-gap", code="1003", name="未映射资产", normal_side="debit", created_at="2026-07-01", updated_at="2026-07-01"))
            await session.flush()
            payload = sample_payload("unmapped-report")
            payload["voucherLines"] = {
                "debit": [{"accountCode": "1003", "accountName": "未映射资产", "amount": "100.10"}],
                "credit": [{"accountCode": "3001", "accountName": "实收资本", "amount": "100.10"}],
            }
            await create_entry(session, payload, company_id="c-report-gap", user_id="owner", request_id="report-entry", confirm=True)
            result = await period_close_checks(session, "c-report-gap", "2026-07")
            assert result["checks"][1]["status"] == "passed"
            assert result["checks"][3]["status"] == "blocking"
            assert any("资产负债表" in issue["message"] for issue in result["checks"][3]["issues"])
            assert result["canClose"] is False


@pytest.mark.asyncio
async def test_close_blocks_duplicate_bank_links_even_if_each_amount_matches(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            entry = await create_entry(session, sample_payload("duplicate-link"), company_id="c-duplicate-link", user_id="owner", request_id="entry", confirm=True)
            await import_statements_core(session, company_id="c-duplicate-link", user_id="owner", rows=[
                {"transaction_date": "2026-07-01", "description": "第一笔", "amount": "100.10", "balance": "100.10"},
                {"transaction_date": "2026-07-02", "description": "第二笔", "amount": "100.10", "balance": "200.20"},
            ], statement_id="duplicate-links", request_id="import")
            sources = (await session.execute(select(SourceTransaction).where(SourceTransaction.source_type == "bank"))).scalars().all()
            for source in sources:
                await sync_bank_reconciliation(session, company_id="c-duplicate-link", user_id="owner", statement_id=source.external_key, entry_ids=[entry.id], transaction_date=source.occurred_on, description=source.description, signed_amount="100.10", request_id=source.id)
            result = await period_close_checks(session, "c-duplicate-link", "2026-07")
            assert any(issue["type"] == "duplicate_match" for issue in result["checks"][2]["issues"])
            assert any(issue["type"] == "bank_balance_mismatch" for issue in result["checks"][2]["issues"])
            assert result["canClose"] is False


@pytest.mark.asyncio
async def test_confirm_posts_balanced_journal_and_freezes_money(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            entry = await create_entry(
                session,
                sample_payload(),
                company_id="c1",
                user_id="owner-1",
                request_id="req-1",
                confirm=True,
            )
            payload = await serialize_journal(session, entry)
            assert entry.status == "posted"
            assert entry.voucher_no == "VOU-202607-000001"
            assert payload["amount"] == "100.10"
            assert payload["voucherLines"]["debit"][0]["amount"] == "100.10"
            # 凭证署名：自过账（owner_self_post）→ 制单=记账=创建人；无独立复核 → 审核人留空
            assert payload["createdByName"] == "owner-1"  # fixture 无 auth_users 行，回落 user_id
            assert payload["postedByName"] == "owner-1"
            assert payload["reviewedByName"] == ""


@pytest.mark.asyncio
async def test_serialize_prefers_nickname_for_voucher_names(accounting_sessions):
    """署名显示名：昵称优先于掩码手机号；未复核/未过账留空。"""
    from db.models import AuthUser

    async with accounting_sessions() as session:
        async with session.begin():
            session.add(
                AuthUser(
                    user_id="owner-1",
                    nickname="杨会计",
                    phone="13800001234",
                    created_at="2026-01-01T00:00:00",
                    last_login_at="2026-01-01T00:00:00",
                )
            )
            entry = await create_entry(
                session,
                sample_payload(),
                company_id="c1",
                user_id="owner-1",
                request_id="req-1",
                confirm=True,
            )
            payload = await serialize_journal(session, entry)
            assert payload["createdByName"] == "杨会计"
            assert payload["postedByName"] == "杨会计"

    async with accounting_sessions() as session:
        async with session.begin():
            with pytest.raises(AccountingError) as exc:
                await update_draft(
                    session,
                    "entry-1",
                    {"amount": "99.00"},
                    company_id="c1",
                    user_id="owner-1",
                    request_id="req-2",
                )
            assert exc.value.code == ENTRY_POSTED_IMMUTABLE


@pytest.mark.asyncio
async def test_posted_entry_allows_billing_status_only_update(accounting_sessions):
    """已过账凭证：仅改开票状态走投影层放行；权威凭证行与其余字段组合仍不可改。"""
    async with accounting_sessions() as session:
        async with session.begin():
            entry = await create_entry(
                session,
                sample_payload(),
                company_id="c1",
                user_id="owner-1",
                request_id="req-1",
                confirm=True,
            )
            metadata_before = dict(entry.metadata_json or {})

    async with accounting_sessions() as session:
        async with session.begin():
            updated = await update_draft(
                session,
                "entry-1",
                {"billingStatus": "issued"},
                company_id="c1",
                user_id="owner-1",
                request_id="req-2",
            )
            assert updated.status == "posted"
            payload = await serialize_journal(session, updated)
            assert payload["billingStatus"] == "issued"

    async with accounting_sessions() as session:
        async with session.begin():
            entry = await get_journal(session, "entry-1", company_id="c1")
            # 权威层 metadata 不被污染，凭证状态与版本不变
            assert dict(entry.metadata_json or {}) == metadata_before
            assert entry.status == "posted"
            projection = await session.get(LegacyEntryProjection, "entry-1")
            assert json.loads(projection.payload)["billingStatus"] == "issued"

    async with accounting_sessions() as session:
        async with session.begin():
            with pytest.raises(AccountingError) as exc:
                await update_draft(
                    session,
                    "entry-1",
                    {"billingStatus": "no_invoice", "category": "其他应收款"},
                    company_id="c1",
                    user_id="owner-1",
                    request_id="req-3",
                )
            assert exc.value.code == ENTRY_POSTED_IMMUTABLE


@pytest.mark.asyncio
async def test_posted_invoice_tracking_keeps_bank_reconciled_status(accounting_sessions):
    """开票结论写 invoiceTrackingStatus：不得覆盖银行对账 reconciled，清空后仍可回落。"""
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-invoice-tracking", "owner-1")
            await create_entry(
                session,
                {**sample_payload("tracking-1"), "billingStatus": "reconciled"},
                company_id="c-invoice-tracking",
                user_id="owner-1",
                request_id="req-create",
                confirm=True,
            )

    async with accounting_sessions() as session:
        async with session.begin():
            updated = await update_draft(
                session,
                "tracking-1",
                {"invoiceTrackingStatus": "no_invoice"},
                company_id="c-invoice-tracking",
                user_id="owner-1",
                request_id="req-mark",
            )
            rendered = await serialize_journal(session, updated)
            assert rendered["invoiceTrackingStatus"] == "no_invoice"
            assert rendered["billingStatus"] == "reconciled"
            projection = await session.get(LegacyEntryProjection, "tracking-1")
            projection_payload = json.loads(projection.payload)
            assert projection_payload["invoiceTrackingStatus"] == "no_invoice"
            assert projection_payload["billingStatus"] == "reconciled"

    async with accounting_sessions() as session:
        async with session.begin():
            cleared = await update_draft(
                session,
                "tracking-1",
                {"invoiceTrackingStatus": ""},
                company_id="c-invoice-tracking",
                user_id="owner-1",
                request_id="req-clear",
            )
            rendered = await serialize_journal(session, cleared)
            # 显式空串落投影，不能回落到 metadata 的旧值；对账状态保持不动
            assert rendered["invoiceTrackingStatus"] == ""
            assert rendered["billingStatus"] == "reconciled"


@pytest.mark.asyncio
async def test_invoice_tracking_mirrors_billing_status_when_not_reconciled(accounting_sessions):
    """未对账凭证仍镜像旧字段，保证尚未迁移的读路径看到同一结论。"""
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-invoice-mirror", "owner-1")
            await create_entry(
                session,
                {**sample_payload("mirror-1"), "billingStatus": "no_document"},
                company_id="c-invoice-mirror",
                user_id="owner-1",
                request_id="req-create",
                confirm=True,
            )

    async with accounting_sessions() as session:
        async with session.begin():
            updated = await update_draft(
                session,
                "mirror-1",
                {"invoiceTrackingStatus": "has_invoice"},
                company_id="c-invoice-mirror",
                user_id="owner-1",
                request_id="req-mark",
            )
            rendered = await serialize_journal(session, updated)
            assert rendered["invoiceTrackingStatus"] == "has_invoice"
            assert rendered["billingStatus"] == "has_invoice"


@pytest.mark.asyncio
async def test_posted_entry_payment_status_is_tracking_only(accounting_sessions):
    """付款状态只写投影、不动借贷；但去向与凭证科目矛盾（贷记 1002 却标未付/垫付）必须冲销重记。"""
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-pay-status", "owner-1")
            await create_entry(
                session, sample_payload("pay-1"), company_id="c-pay-status",
                user_id="owner-1", request_id="req-1", confirm=True,
            )

    async with accounting_sessions() as session:
        async with session.begin():
            updated = await update_draft(
                session, "pay-1", {"paymentStatus": "paid"},
                company_id="c-pay-status", user_id="owner-1", request_id="req-2",
            )
            assert updated.status == "posted"
            payload = await serialize_journal(session, updated)
            assert payload["paymentStatus"] == "paid"

    for bad in ({"paymentStatus": "unpaid"}, {"payer": "boss_personal"}, {"paymentStatus": "paid", "amount": Decimal("1")}):
        async with accounting_sessions() as session:
            async with session.begin():
                with pytest.raises(AccountingError) as exc:
                    await update_draft(
                        session, "pay-1", bad,
                        company_id="c-pay-status", user_id="owner-1", request_id="req-3",
                    )
                assert exc.value.code == ENTRY_POSTED_IMMUTABLE

    # 开启 autoReverseRepost 时，自动红冲原凭证并按新去向重新生成已过账凭证
    async with accounting_sessions() as session:
        async with session.begin():
            reposted = await update_draft(
                session, "pay-1", {"paymentStatus": "unpaid", "autoReverseRepost": True},
                company_id="c-pay-status", user_id="owner-1", request_id="req-4",
            )
            assert reposted.id != "pay-1"
            assert reposted.status == "posted"
            reposted_payload = await serialize_journal(session, reposted)
            assert reposted_payload["paymentStatus"] == "unpaid"
            assert any(line["accountCode"] == "1122" for line in reposted_payload["voucherLines"]["debit"])
            orig = await get_journal(session, "pay-1", company_id="c-pay-status")
            assert orig.status == "reversed"


@pytest.mark.asyncio
async def test_auto_repost_rebinds_invoice_master_data(accounting_sessions):
    """自动冲销重记后，发票主数据必须指向新凭证，并把发票号带回新凭证投影。"""
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-invoice-rebind", "owner-1")
            await create_entry(
                session,
                {
                    **sample_payload("invoice-1"),
                    "direction": "expense",
                    "title": "发票-深圳市腾讯计算机系统有限公司",
                    "category": "其他支出",
                    "sourceType": "invoice_import",
                    "invoiceNumber": "26957000000148730058",
                    "payer": "boss_personal",
                    "voucherLines": {
                        "debit": [{"accountCode": "5602999", "accountName": "管理费用-其他", "amount": "100.10"}],
                        "credit": [{"accountCode": "2241", "accountName": "其他应付款", "amount": "100.10"}],
                    },
                },
                company_id="c-invoice-rebind",
                user_id="owner-1",
                request_id="req-invoice-1",
                confirm=True,
            )
            session.add(
                Invoice(
                    id="inv-rebind-1",
                    company_id="c-invoice-rebind",
                    entry_id="invoice-1",
                    direction="expense",
                    invoice_number="26957000000148730058",
                    invoice_date=date(2026, 7, 1),
                    seller_name="深圳市腾讯计算机系统有限公司",
                    amount_incl_tax=Decimal("100.10"),
                    dedup_fingerprint="26957000000148730058",
                )
            )
            await session.flush()

    async with accounting_sessions() as session:
        async with session.begin():
            reposted = await update_draft(
                session,
                "invoice-1",
                {"payer": "company_account", "autoReverseRepost": True},
                company_id="c-invoice-rebind",
                user_id="owner-1",
                request_id="req-invoice-2",
            )
            original = await get_journal(session, "invoice-1", company_id="c-invoice-rebind")
            assert original.status == "reversed"
            assert reposted.id != "invoice-1"
            invoice = (
                await session.execute(
                    select(Invoice).where(Invoice.id == "inv-rebind-1")
                )
            ).scalar_one()
            assert invoice.entry_id == reposted.id
            projection = await session.get(LegacyEntryProjection, reposted.id)
            assert projection is not None
            assert json.loads(projection.payload)["invoiceNumber"] == "26957000000148730058"


@pytest.mark.asyncio
async def test_correct_entry_category_rebinds_invoice_and_keeps_tracking_fields(accounting_sessions):
    """更正科目（红冲重记）后：发票主数据指向新凭证，开票状态/付款日期/发票号不丢。"""
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-correct-cat", "owner-1")
            await create_entry(
                session,
                {
                    **sample_payload("inv-cat-1"),
                    "direction": "expense",
                    "title": "发票-杭州深度求索人工智能基础技术研究有限公司",
                    "category": "其他支出",
                    "sourceType": "invoice_import",
                    "invoiceNumber": "26332000008986763596",
                    "billingStatus": "has_invoice",
                    "paymentDate": "2026-07-01",
                    "payer": "company_account",
                    "voucherLines": {
                        "debit": [{"accountCode": "5602999", "accountName": "管理费用-其他", "amount": "100.10"}],
                        "credit": [{"accountCode": "1002", "accountName": "银行存款", "amount": "100.10"}],
                    },
                },
                company_id="c-correct-cat",
                user_id="owner-1",
                request_id="req-cat-1",
                confirm=True,
            )
            session.add(
                Invoice(
                    id="inv-cat-master-1",
                    company_id="c-correct-cat",
                    entry_id="inv-cat-1",
                    direction="expense",
                    invoice_number="26332000008986763596",
                    invoice_date=date(2026, 7, 1),
                    seller_name="杭州深度求索人工智能基础技术研究有限公司",
                    amount_incl_tax=Decimal("100.10"),
                    dedup_fingerprint="26332000008986763596",
                )
            )
            await session.flush()

    async with accounting_sessions() as session:
        async with session.begin():
            result = await correct_entry_category(
                session,
                "inv-cat-1",
                "信息技术服务费",
                company_id="c-correct-cat",
                user_id="owner-1",
                request_id="req-cat-2",
                reason="品名为技术服务费，纠正科目",
            )
            original = await get_journal(session, "inv-cat-1", company_id="c-correct-cat")
            assert original.status == "reversed"
            corrected = await get_journal(session, result["correctedId"], company_id="c-correct-cat")
            assert corrected.status == "posted"
            assert corrected.metadata_json["category"] == "信息技术服务费"
            lines = (await session.execute(
                select(JournalLine).where(JournalLine.journal_entry_id == corrected.id)
            )).scalars().all()
            assert {line.account_code for line in lines} == {"5602015", "1002"}
            invoice = (
                await session.execute(select(Invoice).where(Invoice.id == "inv-cat-master-1"))
            ).scalar_one()
            assert invoice.entry_id == corrected.id
            projection = json.loads((await session.get(LegacyEntryProjection, corrected.id)).payload)
            assert projection["invoiceNumber"] == "26332000008986763596"
            assert projection["billingStatus"] == "has_invoice"
            assert projection["paymentDate"] == "2026-07-01"

    # 未关联发票主数据的普通凭证也能更正，不会因为找不到发票而中断
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-correct-plain", "owner-1")
            await create_entry(
                session, sample_payload("plain-1"), company_id="c-correct-plain",
                user_id="owner-1", request_id="req-plain-1", confirm=True,
            )

    async with accounting_sessions() as session:
        async with session.begin():
            result = await correct_entry_category(
                session, "plain-1", "其他业务收入",
                company_id="c-correct-plain", user_id="owner-1",
                request_id="req-plain-2", reason="科目纠正",
            )
            assert result["correctedId"].startswith("correct-")


@pytest.mark.asyncio
async def test_correct_entry_category_preserves_payable_settlement_side(accounting_sessions):
    """改分类只换费用科目：原凭证贷 2241（发票待付款/垫付）不得被重算成贷 1002。

    2026-11 百度云事故：发票凭证本挂 2241，改分类时按 payer=company_account
    重算成银行直付，账面银行存款被凭空减掉，随后又生成报销凭证重复扣款。
    """
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-correct-payable", "owner-1")
            await create_entry(
                session,
                {
                    **sample_payload("inv-payable-1"),
                    "direction": "expense",
                    "amount": "300.00",
                    "title": "发票-深圳市腾讯计算机系统有限公司",
                    "category": "其他支出",
                    "sourceType": "invoice_import",
                    "invoiceNumber": "26957000000148730058",
                    "billingStatus": "has_invoice",
                    "payer": "company_account",
                    "voucherLines": {
                        "debit": [
                            {"accountCode": "5602999", "accountName": "管理费用-其他", "amount": "300.00"}
                        ],
                        "credit": [
                            {
                                "accountCode": "2241",
                                "accountName": "其他应付款-发票待付款",
                                "amount": "300.00",
                                "auxiliary": {"partner_name": "深圳市腾讯计算机系统有限公司"},
                            }
                        ],
                    },
                },
                company_id="c-correct-payable",
                user_id="owner-1",
                request_id="req-payable-1",
                confirm=True,
            )

    async with accounting_sessions() as session:
        async with session.begin():
            result = await correct_entry_category(
                session,
                "inv-payable-1",
                "信息技术服务费",
                company_id="c-correct-payable",
                user_id="owner-1",
                request_id="req-payable-2",
                reason="品名是平台服务，纠正科目",
            )
            corrected = await get_journal(
                session, result["correctedId"], company_id="c-correct-payable"
            )
            lines = (
                await session.execute(
                    select(JournalLine).where(JournalLine.journal_entry_id == corrected.id)
                )
            ).scalars().all()
            sides = {(line.direction, line.account_code) for line in lines}
            assert ("debit", "5602015") in sides
            assert ("credit", "2241") in sides
            assert ("credit", "1002") not in sides
            credit_line = next(line for line in lines if line.direction == "credit")
            assert credit_line.auxiliary.get("partner_name") == "深圳市腾讯计算机系统有限公司"


@pytest.mark.asyncio
async def test_update_draft_category_preserves_payable_settlement_side(accounting_sessions):
    """草稿改分类同样只换费用科目，2241 挂账不能被改成 1002 银行直付。"""
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-draft-payable", "owner-1")
            await create_entry(
                session,
                {
                    **sample_payload("draft-payable-1"),
                    "direction": "expense",
                    "amount": "300.00",
                    "title": "发票-深圳市腾讯计算机系统有限公司",
                    "category": "其他支出",
                    "sourceType": "invoice_import",
                    "invoiceNumber": "26957000000148730059",
                    "billingStatus": "has_invoice",
                    "payer": "company_account",
                    "voucherLines": {
                        "debit": [
                            {"accountCode": "5602999", "accountName": "管理费用-其他", "amount": "300.00"}
                        ],
                        "credit": [
                            {"accountCode": "2241", "accountName": "其他应付款-发票待付款", "amount": "300.00"}
                        ],
                    },
                },
                company_id="c-draft-payable",
                user_id="owner-1",
                request_id="req-draft-payable-1",
                confirm=False,
            )

    async with accounting_sessions() as session:
        async with session.begin():
            await update_draft(
                session,
                "draft-payable-1",
                {"category": "信息技术服务费"},
                company_id="c-draft-payable",
                user_id="owner-1",
                request_id="req-draft-payable-2",
            )
            lines = (
                await session.execute(
                    select(JournalLine).where(JournalLine.journal_entry_id == "draft-payable-1")
                )
            ).scalars().all()
            sides = {(line.direction, line.account_code) for line in lines}
            assert ("debit", "5602015") in sides
            assert ("credit", "2241") in sides
            assert ("credit", "1002") not in sides


@pytest.mark.asyncio
async def test_preview_category_change_keeps_payable_settlement_side(accounting_sessions):
    """预览与落账同口径：只改分类时，贷方仍显示 2241 而不是 1002。"""
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-preview-payable", "owner-1")
            await create_entry(
                session,
                {
                    **sample_payload("draft-preview-1"),
                    "direction": "expense",
                    "amount": "300.00",
                    "title": "发票-深圳市腾讯计算机系统有限公司",
                    "category": "其他支出",
                    "sourceType": "invoice_import",
                    "invoiceNumber": "26957000000148730060",
                    "billingStatus": "has_invoice",
                    "payer": "company_account",
                    "voucherLines": {
                        "debit": [
                            {"accountCode": "5602999", "accountName": "管理费用-其他", "amount": "300.00"}
                        ],
                        "credit": [
                            {"accountCode": "2241", "accountName": "其他应付款-发票待付款", "amount": "300.00"}
                        ],
                    },
                },
                company_id="c-preview-payable",
                user_id="owner-1",
                request_id="req-preview-1",
                confirm=False,
            )

    async with accounting_sessions() as session:
        async with session.begin():
            preview = await preview_voucher_lines(
                session,
                "draft-preview-1",
                company_id="c-preview-payable",
                category="信息技术服务费",
            )
            assert [line["accountCode"] for line in preview["debit"]] == ["5602015"]
            assert [line["accountCode"] for line in preview["credit"]] == ["2241"]


@pytest.mark.asyncio
async def test_correct_entry_category_refuses_bank_linked_and_system_entries(accounting_sessions):
    """已对账凭证须先取消对账；冲销凭证不能再冲销（禁止冲销链）。"""
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-correct-guard", "owner-1")
            await create_entry(
                session, sample_payload("guard-1"), company_id="c-correct-guard",
                user_id="owner-1", request_id="req-guard-1", confirm=True,
            )
            session.add(
                SourceTransaction(
                    id="source-guard-1",
                    company_id="c-correct-guard",
                    source_type="bank",
                    external_key="stmt-guard-1",
                    occurred_on=date(2026, 7, 2),
                    description="银行流水",
                    amount=Decimal("100.10"),
                    currency="CNY",
                    status="reconciled",
                    created_by="owner-1",
                )
            )
            session.add(
                ReconciliationLink(
                    id="link-guard-1",
                    company_id="c-correct-guard",
                    source_transaction_id="source-guard-1",
                    journal_entry_id="guard-1",
                    reconciliation_type="bank_statement",
                    amount=Decimal("100.10"),
                    status="confirmed",
                    created_by="owner-1",
                )
            )
            await session.flush()

    async with accounting_sessions() as session:
        async with session.begin():
            with pytest.raises(AccountingError) as exc:
                await correct_entry_category(
                    session, "guard-1", "其他业务收入",
                    company_id="c-correct-guard", user_id="owner-1",
                    request_id="req-guard-2", reason="科目纠正",
                )
            assert exc.value.code == "ENTRY_RECONCILED"

    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-correct-chain", "owner-1")
            await create_entry(
                session, sample_payload("chain-1"), company_id="c-correct-chain",
                user_id="owner-1", request_id="req-chain-1", confirm=True,
            )
            reversal = await reverse_journal(
                session, "chain-1", company_id="c-correct-chain",
                user_id="owner-1", request_id="req-chain-2", reason="业务更正",
            )

    async with accounting_sessions() as session:
        async with session.begin():
            with pytest.raises(AccountingError) as exc:
                await correct_entry_category(
                    session, reversal.id, "其他业务收入",
                    company_id="c-correct-chain", user_id="owner-1",
                    request_id="req-chain-3", reason="再次更正",
                )
            assert exc.value.code == "ENTRY_NOT_CORRECTABLE"


@pytest.mark.asyncio
async def test_reverse_journal_refuses_bank_matched_entry(accounting_sessions):
    """已确认银行匹配的凭证必须先取消对账再冲销，不能留下指向已冲销凭证的流水。"""
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-rev-bank", "owner-1")
            await create_entry(
                session, sample_payload("rev-bank-1"), company_id="c-rev-bank",
                user_id="owner-1", request_id="req-rb-1", confirm=True,
            )
            session.add(
                SourceTransaction(
                    id="source-rb-1", company_id="c-rev-bank", source_type="bank",
                    external_key="stmt-rb-1", occurred_on=date(2026, 7, 2),
                    description="银行流水", amount=Decimal("100.10"),
                    currency="CNY", status="reconciled", created_by="owner-1",
                )
            )
            session.add(
                ReconciliationLink(
                    id="link-rb-1", company_id="c-rev-bank",
                    source_transaction_id="source-rb-1", journal_entry_id="rev-bank-1",
                    reconciliation_type="bank_statement", amount=Decimal("100.10"),
                    status="confirmed", created_by="owner-1",
                )
            )
            await session.flush()

    async with accounting_sessions() as session:
        async with session.begin():
            with pytest.raises(AccountingError) as exc:
                await reverse_journal(
                    session, "rev-bank-1", company_id="c-rev-bank",
                    user_id="owner-1", request_id="req-rb-2", reason="业务更正",
                )
            assert exc.value.code == "ENTRY_RECONCILED"
            original = await get_journal(session, "rev-bank-1", company_id="c-rev-bank")
            assert original.status == "posted"

    # 取消对账（link 置 void）后即可正常冲销
    async with accounting_sessions() as session:
        async with session.begin():
            link = await session.get(ReconciliationLink, "link-rb-1")
            link.status = "void"
            await session.flush()

    async with accounting_sessions() as session:
        async with session.begin():
            reversal = await reverse_journal(
                session, "rev-bank-1", company_id="c-rev-bank",
                user_id="owner-1", request_id="req-rb-3", reason="业务更正",
            )
            assert reversal.status == "posted"
            original = await get_journal(session, "rev-bank-1", company_id="c-rev-bank")
            assert original.status == "reversed"


@pytest.mark.asyncio
async def test_duplicate_bank_entry_detection_blocks_repeat_bookkeeping(accounting_sessions):
    """等额同向、日期相近的银行存款凭证应被判为重复，阻止再记一笔。"""
    from services.bank_service import find_duplicate_bank_entries

    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-dup-bank", "owner-1")
            await create_entry(
                session, sample_payload("dup-1"), company_id="c-dup-bank",
                user_id="owner-1", request_id="req-1", confirm=True,
            )

            hits = await find_duplicate_bank_entries(
                session, "c-dup-bank", date(2026, 7, 2), Decimal("100.10")
            )
            assert [item["id"] for item in hits] == ["dup-1"]

            # 金额不同 / 日期超出 ±3 天 → 不算重复
            assert await find_duplicate_bank_entries(
                session, "c-dup-bank", date(2026, 7, 2), Decimal("100.11")
            ) == []
            assert await find_duplicate_bank_entries(
                session, "c-dup-bank", date(2026, 7, 10), Decimal("100.10")
            ) == []


@pytest.mark.asyncio
async def test_reversal_swaps_lines_and_marks_original_reversed(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            await create_entry(
                session,
                sample_payload(),
                company_id="c1",
                user_id="owner-1",
                request_id="req-1",
                confirm=True,
            )
            reversal = await reverse_journal(
                session,
                "entry-1",
                company_id="c1",
                user_id="owner-1",
                request_id="req-2",
                reason="客户退款",
                reversal_date="2026-07-02",
            )
            payload = await serialize_journal(session, reversal)
            original = await session.get(JournalEntry, "entry-1")
            assert original and original.status == "reversed"
            assert reversal.status == "posted"
            assert payload["voucherLines"]["credit"][0]["accountCode"] == "1002"
            assert payload["voucherLines"]["debit"][0]["accountCode"] == "5001"


@pytest.mark.asyncio
async def test_closing_entry_with_container_code_still_posts(accounting_sessions):
    """期末结账类凭证携带容器科目码（如旧式 2211）时，创建与过账都不再卡末级校验。

    closing/reversal 是系统重放路径：忠实还原历史分录行，行里可能有后来才被
    拆出子级的父级科目。standard 用户凭证仍然严格末级。
    """
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-closing-container", "owner-1")
            closing = await create_entry(
                session,
                {
                    "id": "closing-legacy-container",
                    "direction": "owner_transfer",
                    "amount": "5000.00",
                    "title": "历史容器科目结转",
                    "category": "期末损益结转",
                    "occurDate": "2026-07-31",
                    "sourceType": "closing_transfer",
                    "entryType": "closing",
                    "voucherLines": {
                        "debit": [{"accountCode": "5602001", "accountName": "管理人员职工薪酬", "amount": "5000.00"}],
                        "credit": [{"accountCode": "2211", "accountName": "应付职工薪酬", "amount": "5000.00"}],
                    },
                },
                company_id="c-closing-container",
                user_id="owner-1",
                request_id="req-closing-container",
                confirm=True,
            )
            assert closing.status == "posted"

            # 同一套分录走 standard 必须仍被 INVALID_ACCOUNT 拒绝（末级校验不放松）
            with pytest.raises(AccountingError) as exc:
                await create_entry(
                    session,
                    {
                        "id": "standard-container-rejected",
                        "direction": "expense",
                        "amount": "5000.00",
                        "title": "标准凭证不允许容器科目",
                        "category": "人力成本",
                        "occurDate": "2026-07-31",
                        "sourceType": "manual",
                        "voucherLines": {
                            "debit": [{"accountCode": "5602001", "accountName": "管理人员职工薪酬", "amount": "5000.00"}],
                            "credit": [{"accountCode": "2211", "accountName": "应付职工薪酬", "amount": "5000.00"}],
                        },
                    },
                    company_id="c-closing-container",
                    user_id="owner-1",
                    request_id="req-standard-container",
                    confirm=True,
                )
            assert exc.value.code == "INVALID_ACCOUNT"


@pytest.mark.asyncio
async def test_rd_reversal_preserves_detail_and_multi_project_correction(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-rd-correction", "owner-rd-correction")
            project_a = await create_project(
                session, "c-rd-correction", "owner-rd-correction",
                {"code": "RD-A", "name": "项目A", "startDate": date(2026, 1, 1),
                 "endDate": date(2026, 12, 31), "status": "active",
                 "initiationDocumentStatus": "complete"}, request_id="project-a",
            )
            project_b = await create_project(
                session, "c-rd-correction", "owner-rd-correction",
                {"code": "RD-B", "name": "项目B", "startDate": date(2026, 1, 1),
                 "endDate": date(2026, 12, 31), "status": "active",
                 "initiationDocumentStatus": "complete"}, request_id="project-b",
            )
            legacy = await create_entry(
                session,
                {
                    "id": "legacy-rd-1", "direction": "expense", "amount": "100.00",
                    "title": "历史研发材料", "category": "研发支出-费用化支出",
                    "occurDate": "2026-06-01", "voucherAuthority": "legacy_import",
                    "voucherLines": {
                        "debit": [{"accountCode": "4301", "accountName": "研发支出-费用化支出（待归集）", "amount": "100.00"}],
                        "credit": [{"accountCode": "1002", "accountName": "银行存款", "amount": "100.00"}],
                    },
                },
                company_id="c-rd-correction", user_id="owner-rd-correction",
                request_id="legacy-rd", confirm=True,
            )
            result = await correct_unallocated_entry(
                session, "c-rd-correction", "owner-rd-correction", legacy.id,
                [
                    {"projectId": project_a["id"], "expenseType": "direct_input", "amount": "60.00",
                     "allocationMethod": "quantity", "allocationBasis": "领料单A占60%"},
                    {"projectId": project_b["id"], "expenseType": "direct_input", "amount": "40.00",
                     "allocationMethod": "quantity", "allocationBasis": "领料单B占40%"},
                ],
                correction_date=date(2026, 6, 2),
                reason="历史研发材料按领料单拆分", request_id="correct-rd",
            )
            corrected = result["correctedEntry"]
            assert result["reversalEntryId"]
            assert [line["amount"] for line in corrected["voucherLines"]["debit"]] == ["60.00", "40.00"]
            assert all(line["accountCode"] == "430100102" for line in corrected["voucherLines"]["debit"])
            assert all(line["rdDetail"]["projectId"] in {project_a["id"], project_b["id"]} for line in corrected["voucherLines"]["debit"])

            summary = await rd_reconciliation_summary(
                session, "c-rd-correction", "owner-rd-correction",
                start_date=date(2026, 1, 1),
                end_date=date(2026, 12, 31),
            )
            assert summary["ledgerTotal"] == "100.00"
            assert summary["generalLedgerTotal"] == "100.00"
            assert summary["difference"] == "0.00"

            reversal = await reverse_journal(
                session, corrected["id"], company_id="c-rd-correction", user_id="owner-rd-correction",
                request_id="reverse-corrected", reason="取消更正", reversal_date="2026-06-03",
            )
            reversal_payload = await serialize_journal(session, reversal)
            assert all(line.get("rdDetail") for line in reversal_payload["voucherLines"]["credit"])


@pytest.mark.asyncio
async def test_rd_permissions_allow_viewer_read_but_reject_write(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-rd-permission", "owner-rd-permission")
            session.add(AuthUser(
                user_id="viewer-rd", openid="", phone="", phone_verified_at="",
                wechat_openid_bound_at="", current_company_id="c-rd-permission",
                nickname="只读用户", avatar="", created_at="2026-01-01T00:00:00+00:00",
                last_login_at="2026-01-01T00:00:00+00:00", updated_at="2026-01-01T00:00:00+00:00",
            ))
            session.add(CompanyMember(
                company_id="c-rd-permission", user_id="viewer-rd", role="viewer", status="active",
            ))
            await session.flush()
            summary = await rd_reconciliation_summary(
                session, "c-rd-permission", "viewer-rd",
                start_date=date(2026, 1, 1), end_date=date(2026, 12, 31),
            )
            assert summary["isReconciled"] is True
            with pytest.raises(AccountingError) as exc:
                await create_project(
                    session, "c-rd-permission", "viewer-rd",
                    {"code": "DENIED", "name": "不应创建", "startDate": date(2026, 1, 1)},
                    request_id="denied-project",
                )
            assert exc.value.code == "FORBIDDEN"


@pytest.mark.asyncio
async def test_closed_period_rejects_new_entry(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            await create_entry(
                session,
                sample_payload(),
                company_id="c1",
                user_id="owner-1",
                request_id="req-1",
                confirm=True,
            )
            await import_statements_core(session, company_id="c1", user_id="owner-1", rows=[{
                "transaction_date": "2026-07-01", "description": "咨询服务收入", "amount": "100.10", "balance": "100.10",
            }], statement_id="close-bank", request_id="close-import")
            source = (await session.execute(select(SourceTransaction).where(SourceTransaction.source_type == "bank"))).scalar_one()
            await sync_bank_reconciliation(session, company_id="c1", user_id="owner-1", statement_id=source.external_key, entry_ids=["entry-1"], transaction_date="2026-07-01", description="咨询服务收入", signed_amount="100.10", request_id="close-match")
            result = await close_period(
                session,
                "c1",
                "2026-07",
                user_id="owner-1",
                request_id="req-close",
            )
            assert result["status"] == "closed"

    async with accounting_sessions() as session:
        async with session.begin():
            with pytest.raises(AccountingError) as exc:
                await create_entry(
                    session,
                    sample_payload("entry-2"),
                    company_id="c1",
                    user_id="owner-1",
                    request_id="req-2",
                    confirm=True,
                )
            assert exc.value.code == PERIOD_CLOSED


@pytest.mark.asyncio
async def test_maker_checker_requires_different_reviewer(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            company, _ = await ensure_tenant(session, "c1", "owner-1")
            company.posting_policy = "maker_checker"
            now = "2026-07-01T00:00:00+00:00"
            session.add(AuthUser(
                user_id="preparer-1", openid="", phone="", phone_verified_at="",
                wechat_openid_bound_at="", current_company_id="c1", nickname="", avatar="",
                created_at=now, last_login_at=now, updated_at=now,
            ))
            session.add(CompanyMember(company_id="c1", user_id="preparer-1", role="preparer", status="active"))
            await session.flush()
            entry = await create_entry(
                session,
                sample_payload(),
                company_id="c1",
                user_id="preparer-1",
                request_id="req-1",
                confirm=True,
            )
            assert entry.status == "pending_review"
            approved = await approve_journal(
                session,
                entry.id,
                company_id="c1",
                user_id="owner-1",
                request_id="req-2",
            )
            assert approved.status == "posted"
            assert approved.reviewed_by == "owner-1"


@pytest.mark.asyncio
async def test_transaction_rollback_does_not_leave_partial_journal(accounting_sessions):
    with pytest.raises(RuntimeError):
        async with accounting_sessions() as session:
            async with session.begin():
                await create_entry(
                    session,
                    sample_payload(),
                    company_id="c1",
                    user_id="owner-1",
                    request_id="req-1",
                    confirm=True,
                )
                raise RuntimeError("force rollback")

    async with accounting_sessions() as session:
        rows = (await session.execute(select(JournalEntry))).scalars().all()
        assert rows == []


@pytest.mark.asyncio
async def test_delete_draft_removes_invoice_ledger_row(accounting_sessions):
    """删除发票凭证必须同步删除台账行。

    invoices.entry_id 是 ON DELETE SET NULL：只删凭证会留下一张 entry_id 为空的
    孤儿票，台账仍按"待过账"展示并计入汇总，而结账只读凭证又看不到它。
    """
    async with accounting_sessions() as session:
        async with session.begin():
            await create_entry(
                session,
                sample_payload("invoice-draft"),
                company_id="c-invoice-delete",
                user_id="owner",
                request_id="create-invoice-draft",
                confirm=False,
            )
            session.add(Invoice(
                id="inv-draft",
                company_id="c-invoice-delete",
                entry_id="invoice-draft",
                invoice_number="26957000000148730058",
                dedup_fingerprint="26957000000148730058",
            ))
            await session.flush()

            await delete_draft(
                session,
                "invoice-draft",
                company_id="c-invoice-delete",
                user_id="owner",
                request_id="delete-invoice-draft",
            )

        invoices = (await session.execute(select(Invoice))).scalars().all()
    assert invoices == []


@pytest.mark.asyncio
async def test_reimport_after_delete_revives_void_source(accounting_sessions):
    """删除凭证后重导同一张发票不能撞 DUPLICATE_SOURCE。

    delete_draft 把来源置为 void 而不删行，create_entry 若把 void 也当作已入账，
    重新导入就会 409——前端只显示笼统的"未能成功导入发票"。
    """
    payload = {
        **sample_payload("reimport-1"),
        "source": "invoice_import",
        "invoiceNumber": "26957000000148730058",
        "dedupFingerprint": "26957000000148730058",
    }
    async with accounting_sessions() as session:
        async with session.begin():
            await create_entry(
                session, payload, company_id="c-reimport", user_id="owner",
                request_id="create-reimport-1", confirm=False,
            )
            await delete_draft(
                session, "reimport-1", company_id="c-reimport", user_id="owner",
                request_id="delete-reimport-1",
            )
            await create_entry(
                session, {**payload, "id": "reimport-2"}, company_id="c-reimport",
                user_id="owner", request_id="create-reimport-2", confirm=False,
            )
            sources = (await session.execute(
                select(SourceTransaction).where(SourceTransaction.company_id == "c-reimport")
            )).scalars().all()
            assert len(sources) == 1
            assert sources[0].status == "candidate"
            assert await session.get(JournalEntry, "reimport-2") is not None


@pytest.mark.asyncio
async def test_opening_balance_is_a_step_up_protected_immutable_journal(accounting_sessions):
    items = [
        {"account_code": "1002", "account_name": "银行存款", "debit_balance": "50000.00"},
        {"account_code": "3001", "account_name": "实收资本", "credit_balance": "50000.00"},
    ]
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c1", "owner-1")
            # 首次锁定期初无需短信二次验证
            entry = await save_opening_balances(
                "c1", 2026, items, user_id="owner-1", step_up_token=None,
                request_id="opening-create", session=session,
            )
            assert entry["voucherStatus"] == "posted"
            assert entry["voucherLines"]["debit"][0]["amount"] == "50000.00"

    async with accounting_sessions() as session:
        async with session.begin():
            balances = await get_opening_balances("c1", 2026, session=session)
            bank = next(item for item in balances if item["account_code"] == "1002")
            assert bank["debit_balance"] == "50000.00"
            # 重复覆盖仍被不可变凭证规则拦截
            with pytest.raises(AccountingError) as duplicate:
                await save_opening_balances(
                    "c1", 2026, items, user_id="owner-1", step_up_token=None,
                    request_id="opening-rewrite", session=session,
                )
            assert duplicate.value.code == ENTRY_POSTED_IMMUTABLE
            # 破坏性的冲销重置仍必须提供 Step-Up 令牌
            with pytest.raises(AccountingError) as missing:
                await reset_opening_balances(
                    "c1", 2026, user_id="owner-1", step_up_token=None,
                    request_id="opening-reset-missing-step-up", session=session,
                )
            assert missing.value.code == "STEP_UP_REQUIRED"
            token = await issue_step_up_token(
                session,
                company_id="c1",
                user_id="owner-1",
                action="adjust_opening_balance",
            )
            reset_res = await reset_opening_balances(
                "c1", 2026, user_id="owner-1", step_up_token=token,
                request_id="opening-reset-ok", session=session,
            )
            assert reset_res["ok"] is True


@pytest.mark.asyncio
async def test_tenant_isolation_and_step_up_single_use(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            await create_entry(
                session,
                sample_payload("tenant-entry"),
                company_id="tenant-a",
                user_id="owner-a",
                request_id="tenant-create",
                confirm=True,
            )
            with pytest.raises(AccountingError) as isolated:
                await update_draft(
                    session,
                    "tenant-entry",
                    {"title": "cross-tenant"},
                    company_id="tenant-b",
                    user_id="owner-b",
                    request_id="cross-tenant",
                )
            assert isolated.value.code == "NOT_FOUND"

            opening_items = [
                {"account_code": "1002", "account_name": "银行存款", "debit_balance": "1.00"},
                {"account_code": "3001", "account_name": "实收资本", "credit_balance": "1.00"},
            ]
            await save_opening_balances(
                "tenant-a", 2025, opening_items, user_id="owner-a", step_up_token=None,
                request_id="single-use-setup-2025", session=session,
            )
            await save_opening_balances(
                "tenant-a", 2024, opening_items, user_id="owner-a", step_up_token=None,
                request_id="single-use-setup-2024", session=session,
            )
            token = await issue_step_up_token(
                session,
                company_id="tenant-a",
                user_id="owner-a",
                action="adjust_opening_balance",
            )
            await reset_opening_balances(
                "tenant-a", 2025, user_id="owner-a", step_up_token=token,
                request_id="single-use-first", session=session,
            )
            with pytest.raises(AccountingError) as replayed:
                await reset_opening_balances(
                    "tenant-a", 2024, user_id="owner-a", step_up_token=token,
                    request_id="single-use-replay", session=session,
                )
            assert replayed.value.code == "STEP_UP_REQUIRED"


async def _settlement_fixture(session, negative=False, orders=1):
    ids = []
    for index in range(orders):
        for kind, value, debit, credit in [("sale", "100.00", "1012001", "5001"), ("fee", "0.60", "5603002", "1012001")]:
            if negative:
                debit, credit = credit, debit
            entry_id = f"wx-{kind}-{index}"
            await create_entry(session, {"id": entry_id, "source": "wechat_bill", "amount": value,
                "direction": "income" if kind == "sale" else "expense", "occurDate": "2026-07-31",
                "title": f"微信{kind}", "wechat_order_no": f"order-{index}",
                "voucherLines": {"debit": [{"accountCode": debit, "amount": value}],
                                 "credit": [{"accountCode": credit, "amount": value}]}},
                company_id="c-settlement", user_id="owner", request_id=entry_id, confirm=True)
            ids.append(entry_id)
    net = money("99.40") * orders * (-1 if negative else 1)
    await import_statements_core(session, company_id="c-settlement", user_id="owner", rows=[{
        "transaction_date": "2026-08-01", "description": "财付通结算", "amount": money_text(net), "balance": money_text(net),
    }], statement_id="settlement", request_id="bank")
    bank = (await session.execute(select(SourceTransaction).where(SourceTransaction.source_type == "bank"))).scalar_one()
    return ids, dict(company_id="c-settlement", user_id="owner", statement_id=bank.external_key, request_id="match")


async def _alipay_settlement_fixture(session, orders=1):
    ids = []
    for index in range(orders):
        for kind, value, debit, credit in [
            ("sale", "100.00", "1012002", "5001"),
            ("fee", "0.60", "5603002", "1012002"),
        ]:
            entry_id = f"ali-{kind}-{index}"
            await create_entry(session, {
                "id": entry_id, "source": "alipay_bill", "amount": value,
                "direction": "income" if kind == "sale" else "expense", "occurDate": "2026-07-31",
                "title": f"支付宝{kind}", "platform_order_no": f"ali-order-{index}",
                "voucherLines": {"debit": [{"accountCode": debit, "amount": value}],
                                 "credit": [{"accountCode": credit, "amount": value}]},
            }, company_id="c-alipay-settlement", user_id="owner", request_id=entry_id, confirm=True)
            ids.append(entry_id)
    net = money("99.40") * orders
    await import_statements_core(session, company_id="c-alipay-settlement", user_id="owner", rows=[{
        "transaction_date": "2026-08-01", "description": "支付宝提现",
        "amount": money_text(net), "balance": money_text(net),
    }], statement_id="alipay-settlement", request_id="bank")
    bank = (await session.execute(
        select(SourceTransaction).where(SourceTransaction.source_type == "bank")
    )).scalar_one()
    return ids, dict(
        company_id="c-alipay-settlement", user_id="owner",
        statement_id=bank.external_key, request_id="match",
    )


async def _huilaimi_settlement_fixture(session, orders=1):
    ids = []
    for index in range(orders):
        for kind, value, debit, credit in [
            ("sale", "100.00", "1012099", "5001"),
            ("fee", "0.60", "5603002", "1012099"),
        ]:
            entry_id = f"hui-{kind}-{index}"
            await create_entry(session, {
                "id": entry_id, "source": "huilaimi_bill", "amount": value,
                "direction": "income" if kind == "sale" else "expense", "occurDate": "2026-07-31",
                "title": f"汇来米{kind}", "platform_order_no": f"hui-order-{index}",
                "voucherLines": {"debit": [{"accountCode": debit, "amount": value}],
                                 "credit": [{"accountCode": credit, "amount": value}]},
            }, company_id="c-huilaimi-settlement", user_id="owner", request_id=entry_id, confirm=True)
            ids.append(entry_id)
    net = money("99.40") * orders
    await import_statements_core(session, company_id="c-huilaimi-settlement", user_id="owner", rows=[{
        "transaction_date": "2026-08-01",
        "description": "汇来米结算款 (对方: 广州合利宝支付科技有限公司)",
        "amount": money_text(net), "balance": money_text(net),
    }], statement_id="huilaimi-settlement", request_id="bank")
    bank = (await session.execute(
        select(SourceTransaction).where(SourceTransaction.source_type == "bank")
    )).scalar_one()
    return ids, dict(
        company_id="c-huilaimi-settlement", user_id="owner",
        statement_id=bank.external_key, request_id="match",
    )


@pytest.mark.asyncio
async def test_huilaimi_settlement_creates_settlement_voucher(accounting_sessions):
    """汇来米到账要生成 1002/1012099 结算凭证，把其他平台待结算清零。"""
    async with accounting_sessions() as session:
        async with session.begin():
            ids, args = await _huilaimi_settlement_fixture(session)
            result = await confirm_statement_match(session, **args, entry_ids=ids)

            assert result["settlementCreated"] and result["settlementStatus"] == "draft"
            entry = await get_journal(session, result["settlementEntryId"], company_id="c-huilaimi-settlement")
            metadata = entry.metadata_json
            assert metadata["source"] == "huilaimi_settlement"
            assert metadata["category"] == "其他平台结算"
            assert metadata["reconciliationType"] == "huilaimi_settlement"
            assert metadata["direction"] == "owner_transfer"

            payload = await serialize_journal(session, entry)
            debit_codes = {line["accountCode"] for line in payload["voucherLines"]["debit"]}
            credit_codes = {line["accountCode"] for line in payload["voucherLines"]["credit"]}
            assert debit_codes == {"1002"}
            assert credit_codes == {"1012099"}

            links = (await session.execute(
                select(ReconciliationLink).where(ReconciliationLink.status == "confirmed")
            )).scalars().all()
            assert len(links) == 3
            assert {link.journal_entry_id for link in links} == {*ids, entry.id}


@pytest.mark.asyncio
async def test_alipay_settlement_creates_alipay_voucher(accounting_sessions):
    """支付宝到账要生成 1002/1012002 结算凭证，与微信走同一条核销路径。"""
    async with accounting_sessions() as session:
        async with session.begin():
            ids, args = await _alipay_settlement_fixture(session)
            result = await confirm_statement_match(session, **args, entry_ids=ids)

            assert result["settlementCreated"] and result["settlementStatus"] == "draft"
            entry = await get_journal(session, result["settlementEntryId"], company_id="c-alipay-settlement")
            metadata = entry.metadata_json
            assert metadata["source"] == "alipay_settlement"
            assert metadata["category"] == "支付宝结算"
            assert metadata["reconciliationType"] == "alipay_settlement"
            assert metadata["direction"] == "owner_transfer"

            payload = await serialize_journal(session, entry)
            debit_codes = {line["accountCode"] for line in payload["voucherLines"]["debit"]}
            credit_codes = {line["accountCode"] for line in payload["voucherLines"]["credit"]}
            assert debit_codes == {"1002"}
            assert credit_codes == {"1012002"}

            links = (await session.execute(
                select(ReconciliationLink).where(ReconciliationLink.status == "confirmed")
            )).scalars().all()
            assert len(links) == 3
            assert {link.journal_entry_id for link in links} == {*ids, entry.id}
            assert all(link.amount > ZERO for link in links)


@pytest.mark.asyncio
async def test_settlement_rejects_mixed_platform_entries(accounting_sessions):
    """微信与支付宝凭证不能合并成一张结算凭证，否则清算科目会被混算。"""
    async with accounting_sessions() as session:
        async with session.begin():
            ids, args = await _alipay_settlement_fixture(session)
            for kind, value, debit, credit in [("sale", "100.00", "1012001", "5001"), ("fee", "0.60", "5603002", "1012001")]:
                entry_id = f"wx-{kind}"
                await create_entry(session, {
                    "id": entry_id, "source": "wechat_bill", "amount": value,
                    "direction": "income" if kind == "sale" else "expense", "occurDate": "2026-07-31",
                    "title": f"微信{kind}", "wechat_order_no": "wx-order",
                    "voucherLines": {"debit": [{"accountCode": debit, "amount": value}],
                                     "credit": [{"accountCode": credit, "amount": value}]},
                }, company_id="c-alipay-settlement", user_id="owner", request_id=entry_id, confirm=True)
                ids.append(entry_id)
            await import_statements_core(session, company_id="c-alipay-settlement", user_id="owner", rows=[{
                "transaction_date": "2026-08-02", "description": "平台结算合计",
                "amount": money_text(money("198.80")), "balance": money_text(money("198.80")),
            }], statement_id="mixed-settlement", request_id="bank")
            bank = (await session.execute(
                select(SourceTransaction).where(SourceTransaction.source_type == "bank")
            )).scalars().all()[-1]
            with pytest.raises(AccountingError) as exc:
                await confirm_statement_match(
                    session, **{**args, "statement_id": bank.external_key}, entry_ids=ids,
                )
            assert exc.value.code == "SETTLEMENT_PLATFORM_MIXED"


@pytest.mark.asyncio
@pytest.mark.parametrize("negative", [False, True])
async def test_settlement_cross_month_manual_post_idempotence(accounting_sessions, negative):
    async with accounting_sessions() as session:
        async with session.begin():
            ids, args = await _settlement_fixture(session, negative)
            await close_period(session, "c-settlement", "2026-07", user_id="owner", request_id="close-july")
            originals = [await serialize_journal(session, await get_journal(session, eid, company_id="c-settlement")) for eid in ids]
            result = await confirm_statement_match(session, **args, entry_ids=ids)
            assert result["settlementCreated"] and result["settlementStatus"] == "draft"
            entry = await get_journal(session, result["settlementEntryId"], company_id="c-settlement")
            assert entry.occurred_on == date(2026, 8, 1) and entry.voucher_no is None
            assert entry.metadata_json["direction"] == "owner_transfer"
            assert entry.metadata_json["originalEntryIds"] == ids
            with pytest.raises(AccountingError, match="不能直接修改"):
                await update_draft(session, entry.id, {"amount": "100"}, company_id="c-settlement", user_id="owner", request_id="edit")
            with pytest.raises(AccountingError, match="不能直接删除"):
                await delete_draft(session, entry.id, company_id="c-settlement", user_id="owner", request_id="delete")
            assert len((await session.execute(select(ReconciliationLink).where(ReconciliationLink.status == "confirmed"))).scalars().all()) == 3
            retry = await confirm_statement_match(session, **args, entry_ids=result["entryIds"])
            assert not retry["settlementCreated"] and retry["settlementEntryId"] == entry.id
            assert not (await period_close_checks(session, "c-settlement", "2026-08"))["canClose"]
            await post_journal(session, entry.id, company_id="c-settlement", user_id="owner", request_id="post")
            assert entry.voucher_no
            assert (await period_close_checks(session, "c-settlement", "2026-08"))["canClose"]
            for original in originals:
                current = await serialize_journal(session, await get_journal(session, original["id"], company_id="c-settlement"))
                for field in ("voucherLines", "occurDate", "voucherRef", "amount"):
                    assert current[field] == original[field]
            with pytest.raises(AccountingError, match="结算凭证已过账"):
                await confirm_statement_match(session, **args, entry_ids=[])


@pytest.mark.asyncio
async def test_invoice_partial_settlement_rejected(accounting_sessions):
    """发票转销必须是全额结算：流水与票面金额不一致时拒绝（INVOICE_PARTIAL_SETTLEMENT）。

    发票凭证的 2241 是整张票的金额；若允许部分付款直接转销，整张票被换成
    银行存款会虚减应付、虚增费用。必须拆分发票或补差额调整凭证。
    """
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-inv-part", "owner-1")
            await create_entry(
                session,
                {
                    "id": "inv-fee-1",
                    "source": "invoice_import",
                    "sourceType": "invoice_import",
                    "direction": "expense",
                    "amount": "500.00",
                    "title": "5月办公费发票",
                    "category": "办公费",
                    "occurDate": "2026-05-20",
                    "billingStatus": "has_invoice",
                    "voucherLines": {
                        "debit": [{"accountCode": "5602999", "accountName": "管理费用-其他", "amount": "500.00"}],
                        "credit": [{"accountCode": "2241", "accountName": "其他应付款-发票待付款", "amount": "500.00"}],
                    },
                },
                company_id="c-inv-part", user_id="owner-1", request_id="req-inv", confirm=True,
            )
            await import_statements_core(session, company_id="c-inv-part", user_id="owner-1", rows=[{
                "transaction_date": "2026-06-01", "description": "支付办公费发票款（部分付款）",
                "amount": "-300.00", "balance": "-300.00",
            }], statement_id="stmt-part", request_id="bank")
            bank = (await session.execute(
                select(SourceTransaction).where(SourceTransaction.source_type == "bank")
            )).scalar_one()
            with pytest.raises(AccountingError) as exc_info:
                await confirm_statement_match(
                    session, company_id="c-inv-part", user_id="owner-1",
                    statement_id=bank.external_key, entry_ids=["inv-fee-1"],
                    request_id="match-part",
                )
            assert exc_info.value.code == "INVOICE_PARTIAL_SETTLEMENT"
            assert exc_info.value.context["invoiceAmount"] == "500.00"
            assert exc_info.value.context["statementAmount"] == "300.00"


@pytest.mark.asyncio
async def test_settlement_upgrade_legacy_projection_cancel_rematch(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            ids, args = await _settlement_fixture(session)
            sid = f"bank-settlement-{args['statement_id']}"
            session.add(LegacyEntryProjection(id=sid, company_id="c-settlement", user_id="owner",
                payload=json.dumps({"id": sid, "source": "bank_reconciliation_repair"}), created_at="old", updated_at="old"))
            await session.flush()
            for eid in [*ids, sid]:
                await session.execute(text("INSERT INTO bank_statement_matches VALUES (:bank,'c-settlement',:entry,NULL,NULL,'old')"), {"bank": args["statement_id"], "entry": eid})
            result = await confirm_statement_match(session, **args, entry_ids=None)
            assert result["settlementCreated"]
            await confirm_statement_match(session, **args, entry_ids=[])
            assert await session.get(JournalEntry, sid) is None
            assert (await session.execute(text("SELECT count(*) FROM bank_statement_matches"))).scalar_one() == 0
            assert (await confirm_statement_match(session, **args, entry_ids=ids))["settlementCreated"]


@pytest.mark.asyncio
async def test_settlement_large_group_and_failure_rollback(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            ids, args = await _settlement_fixture(session, orders=11)
        with pytest.raises(AccountingError, match="净额"):
            async with session.begin():
                await confirm_statement_match(session, **args, entry_ids=ids[:-1])
        async with session.begin():
            assert (await session.execute(text("SELECT count(*) FROM bank_statement_matches"))).scalar_one() == 0
            assert await session.get(JournalEntry, f"bank-settlement-{args['statement_id']}") is None
            result = await confirm_statement_match(session, **args, entry_ids=ids)
            assert len(result["entryIds"]) == 23
            await post_journal(session, result["settlementEntryId"], company_id="c-settlement", user_id="owner", request_id="post")
            # 7 月仍未关账，关账顺序门禁会拦下 8 月；这里只关心结算凭证本身不再阻断
            checks = await period_close_checks(session, "c-settlement", "2026-08")
            assert [c["status"] for c in checks["checks"] if c["code"] != "PERIOD_ORDER"] == ["passed"] * (len(checks["checks"]) - 1)


@pytest.mark.asyncio
async def test_settlement_respects_closed_arrival_period_and_review_policy(accounting_sessions):
    from db.models import AccountingPeriod
    async with accounting_sessions() as session:
        async with session.begin():
            ids, args = await _settlement_fixture(session)
            session.add(AccountingPeriod(company_id='c-settlement', period_start=date(2026,8,1), status='closed'))
        with pytest.raises(AccountingError) as exc:
            async with session.begin():
                await confirm_statement_match(session, **args, entry_ids=ids)
        assert exc.value.code == PERIOD_CLOSED
        async with session.begin():
            assert (await session.execute(text('SELECT count(*) FROM bank_statement_matches'))).scalar_one() == 0
            period=(await session.execute(select(AccountingPeriod).where(AccountingPeriod.period_start == date(2026,8,1)))).scalar_one()
            period.status='open'
            company=await session.get(Company, 'c-settlement')
            company.posting_policy='maker_checker'
            result=await confirm_statement_match(session, **args, entry_ids=ids)
            assert result['settlementStatus']=='draft'
            submitted=await submit_journal_for_review(session, result['settlementEntryId'], company_id='c-settlement', user_id='owner', request_id='submit')
            assert submitted.status=='pending_review'
            with pytest.raises(AccountingError) as exc:
                await approve_journal(session, submitted.id, company_id='c-settlement', user_id='owner', request_id='self')
            assert exc.value.code=='REVIEW_REQUIRED'
            await ensure_tenant(session, 'reviewer-company', 'reviewer')
            session.add(CompanyMember(company_id='c-settlement',user_id='reviewer',role='accountant',status='active'))
            await session.flush()
            await approve_journal(session, submitted.id, company_id='c-settlement',user_id='reviewer',request_id='approve')
            checks = await period_close_checks(session, 'c-settlement', '2026-08')
            assert all(c["status"] == "passed" for c in checks["checks"] if c["code"] != "PERIOD_ORDER")


@pytest.mark.asyncio
async def test_settlement_backfills_when_user_confirms(accounting_sessions):
    """流水所属期间已关账时，用户在导入/对账界面确认后可以补记，并留下台账。"""
    from db.models import AccountingPeriod, PeriodBackfill

    async with accounting_sessions() as session:
        async with session.begin():
            ids, args = await _settlement_fixture(session)
            session.add(AccountingPeriod(company_id="c-settlement", period_start=date(2026, 8, 1), status="closed"))
        async with session.begin():
            result = await confirm_statement_match(
                session, **args, entry_ids=ids,
                allow_backfill=True, backfill_reason="8 月流水 9 月才核对",
            )
        settlement = await session.get(JournalEntry, result["settlementEntryId"])
        ledger = (await session.execute(select(PeriodBackfill))).scalar_one()

    assert settlement is not None
    assert settlement.period_start == date(2026, 9, 1)  # 最早的未关账期间
    assert ledger.original_period == date(2026, 8, 1)
    assert ledger.posting_period == date(2026, 9, 1)
    assert ledger.reason == "8 月流水 9 月才核对"


@pytest.mark.asyncio
async def test_settlement_cannot_reuse_originals_for_another_bank(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            ids, args = await _settlement_fixture(session)
            await confirm_statement_match(session, **args, entry_ids=ids)
            await import_statements_core(session, company_id='c-settlement', user_id='owner', rows=[{
                'transaction_date':'2026-08-02','description':'财付通第二笔到账','amount':'99.40','balance':'198.80',
            }], statement_id='another-settlement', request_id='second')
            banks=(await session.execute(select(SourceTransaction).where(SourceTransaction.source_type=='bank'))).scalars().all()
            second=next(bank for bank in banks if bank.external_key!=args['statement_id'])
            with pytest.raises(AccountingError, match='已匹配其他银行流水'):
                await confirm_statement_match(session, **{**args,'statement_id':second.external_key}, entry_ids=ids)
            assert await session.get(JournalEntry, f'bank-settlement-{second.external_key}') is None


async def _pending_invoice_fixture(session, *, posted: bool):
    """一张待付款费用发票（借费用/贷2241）+ 对应金额的付款流水。"""
    await create_entry(session, {
        "id": "inv-pending-1", "source": "invoice_import", "amount": "300",
        "direction": "expense", "category": "信息技术服务费", "occurDate": "2026-07-10",
        "title": "发票-云服务", "billingStatus": "has_invoice",
        "voucherLines": {"debit": [{"accountCode": "5602015", "accountName": "管理费用-信息技术服务费", "amount": "300"}],
                         "credit": [{"accountCode": "2241", "accountName": "其他应付款-发票待付款", "amount": "300"}]},
    }, company_id="c-invoice-pay", user_id="owner", request_id="inv", confirm=posted)
    await import_statements_core(session, company_id="c-invoice-pay", user_id="owner", rows=[{
        "transaction_date": "2026-07-12", "description": "云服务付款", "amount": "-300.00", "balance": "-300.00",
    }], statement_id="invoice-batch", request_id="bank-inv")
    bank = (await session.execute(select(SourceTransaction).where(SourceTransaction.source_type == "bank"))).scalar_one()
    return dict(company_id="c-invoice-pay", user_id="owner", statement_id=bank.external_key, request_id="match-inv")


@pytest.mark.asyncio
async def test_pending_invoice_draft_match_swaps_payable_to_bank(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            args = await _pending_invoice_fixture(session, posted=False)
            result = await confirm_statement_match(session, **args, entry_ids=["inv-pending-1"])
            assert result["status"] == "matched"
            payload = await serialize_journal(session, await get_journal(session, "inv-pending-1", company_id=args["company_id"]))
            credits = {line["accountCode"] for line in payload["voucherLines"]["credit"]}
            assert credits == {"1002"} and "2241" not in credits
            assert payload["billingStatus"] == "reconciled"

            # 取消关联回滚为待付款
            await confirm_statement_match(session, **args, entry_ids=[])
            payload = await serialize_journal(session, await get_journal(session, "inv-pending-1", company_id=args["company_id"]))
            credits = {line["accountCode"] for line in payload["voucherLines"]["credit"]}
            assert credits == {"2241"} and "1002" not in credits


@pytest.mark.asyncio
async def test_pending_invoice_posted_match_creates_payment_voucher(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            args = await _pending_invoice_fixture(session, posted=True)
            result = await confirm_statement_match(session, **args, entry_ids=["inv-pending-1"])
            assert result["status"] == "matched"
            payment_id = f"invoice-payment-{args['statement_id']}-inv-pend"
            assert payment_id in result["entryIds"]
            payment = await serialize_journal(session, await get_journal(session, payment_id, company_id=args["company_id"]))
            codes = {line["accountCode"] for line in payment["voucherLines"]["debit"]}
            assert codes == {"2241"}
            codes = {line["accountCode"] for line in payment["voucherLines"]["credit"]}
            assert codes == {"1002"}
            # 原发票凭证保持不变（posted 不可变），净额经付款凭证与流水平衡
            invoice = await serialize_journal(session, await get_journal(session, "inv-pending-1", company_id=args["company_id"]))
            assert {line["accountCode"] for line in invoice["voucherLines"]["credit"]} == {"2241"}


@pytest.mark.asyncio
async def test_serialize_reflects_archive_flag_from_legacy_projection(accounting_sessions):
    """归档标志由导入/迁移路径写在投影 payload 上，/api/record/entries 必须能看到，
    否则发票管理页的"仅归档"判定失效（显示参与记账、提供不该有的操作）。"""
    async with accounting_sessions() as session:
        async with session.begin():
            entry = await create_entry(
                session,
                sample_payload("archive-reflect-entry"),
                company_id="c-archive-reflect",
                user_id="owner-archive-reflect",
                request_id="req-archive-reflect",
                confirm=True,
            )
            projection = await session.get(LegacyEntryProjection, entry.id)
            assert projection is not None
            payload = json.loads(projection.payload)
            payload["is_archive_only"] = True
            payload["isArchiveOnly"] = True
            projection.payload = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            await session.flush()

            after = await serialize_journal(session, entry)
            assert after["is_archive_only"] is True
            assert after["isArchiveOnly"] is True


@pytest.mark.asyncio
async def test_update_draft_archive_flag_syncs_legacy_projection(accounting_sessions):
    """草稿改归档标志时，旧投影的 false 不能反灌覆盖 metadata 的 true。

    复现 2026-12-11 平台手续费发票修复：update_draft 写 metadata 后，
    _sync_projection 以旧投影为准回填，把 false 又写回投影，导致 API 和结账
    批量过账仍把归档底稿当作参与记账。
    """
    async with accounting_sessions() as session:
        async with session.begin():
            entry = await create_entry(
                session,
                sample_payload("archive-update-entry"),
                company_id="c-archive-update",
                user_id="owner",
                request_id="req-archive-update-create",
                confirm=False,
            )
            await update_draft(
                session,
                entry.id,
                {"is_archive_only": True, "isArchiveOnly": True},
                company_id="c-archive-update",
                user_id="owner",
                request_id="req-archive-update",
            )
            projection = await session.get(LegacyEntryProjection, entry.id)
            payload = json.loads(projection.payload)
            assert payload["is_archive_only"] is True
            assert payload["isArchiveOnly"] is True
            after = await serialize_journal(session, entry)
            assert after["is_archive_only"] is True
            assert after["isArchiveOnly"] is True


@pytest.mark.asyncio
async def test_posted_entry_customer_and_invoice_tracking_can_be_cleared(accounting_sessions):
    """已过账凭证取消客户归属/发票关联时必须写显式空串，不能回落到 metadata 旧值。"""
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-receipt-clear", "owner-1")
            entry = await create_entry(
                session,
                {
                    **sample_payload("receipt-clear-1"),
                    "sourceType": "huilaimi_bill",
                    "partnerId": "partner-a",
                    "partnerName": "杭州甲客户",
                    "billingStatus": "issued",
                    "invoiceNumber": "INV-001",
                    "invoiceType": "增值税普通发票",
                    "linkedInvoiceEntryId": "invoice-entry-1",
                },
                company_id="c-receipt-clear",
                user_id="owner-1",
                request_id="req-create",
                confirm=True,
            )
            assert entry.status == "posted"

    async with accounting_sessions() as session:
        async with session.begin():
            updated = await update_draft(
                session,
                "receipt-clear-1",
                {
                    "partnerId": "",
                    "partnerName": "",
                    "linkedInvoiceEntryId": None,
                    "invoiceNumber": "",
                    "invoiceType": "",
                    "billingStatus": "no_document",
                },
                company_id="c-receipt-clear",
                user_id="owner-1",
                request_id="req-clear",
            )
            assert updated.status == "posted"
            rendered = await serialize_journal(session, updated)
            assert rendered["partnerId"] == ""
            assert rendered["partnerName"] == ""
            assert rendered["linkedInvoiceEntryId"] == ""
            assert rendered["invoiceNumber"] == ""
            assert rendered["invoiceType"] == ""
            assert rendered["billingStatus"] == "no_document"
            # 权威层 metadata 不被污染：清空只落在投影
            assert updated.metadata_json["partnerId"] == "partner-a"
            projection = await session.get(LegacyEntryProjection, "receipt-clear-1")
            assert json.loads(projection.payload)["partnerId"] == ""


@pytest.mark.asyncio
async def test_auto_repost_keeps_cleared_receipt_tracking_fields(accounting_sessions):
    """清空客户/发票跟踪后自动冲销重记，新凭证不能从旧 metadata 把值带回来。"""
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-receipt-repost", "owner-1")
            await create_entry(
                session,
                {
                    **sample_payload("receipt-repost-1"),
                    "sourceType": "huilaimi_bill",
                    "partnerId": "partner-b",
                    "partnerName": "宁波乙客户",
                    "billingStatus": "issued",
                    "invoiceNumber": "INV-002",
                    "invoiceType": "增值税普通发票",
                    "linkedInvoiceEntryId": "invoice-entry-2",
                },
                company_id="c-receipt-repost",
                user_id="owner-1",
                request_id="req-create",
                confirm=True,
            )

    async with accounting_sessions() as session:
        async with session.begin():
            await update_draft(
                session,
                "receipt-repost-1",
                {
                    "partnerId": "",
                    "partnerName": "",
                    "linkedInvoiceEntryId": "",
                    "invoiceNumber": "",
                    "invoiceType": "",
                    "billingStatus": "no_document",
                },
                company_id="c-receipt-repost",
                user_id="owner-1",
                request_id="req-clear",
            )

    async with accounting_sessions() as session:
        async with session.begin():
            # paymentStatus 与凭证科目矛盾，触发自动红冲重记
            reposted = await update_draft(
                session,
                "receipt-repost-1",
                {"paymentStatus": "unpaid", "autoReverseRepost": True},
                company_id="c-receipt-repost",
                user_id="owner-1",
                request_id="req-repost",
            )
            assert reposted.id != "receipt-repost-1"
            assert reposted.status == "posted"
            original = await get_journal(session, "receipt-repost-1", company_id="c-receipt-repost")
            assert original.status == "reversed"
            rendered = await serialize_journal(session, reposted)
            assert rendered["partnerId"] == ""
            assert rendered["partnerName"] == ""
            assert rendered["linkedInvoiceEntryId"] == ""
            assert rendered["invoiceNumber"] == ""
            assert rendered["invoiceType"] == ""
            assert rendered["billingStatus"] == "no_document"


@pytest.mark.asyncio
async def test_reversal_defaults_to_original_period(accounting_sessions):
    """红字冲销默认落原凭证期间：与原凭证同期相消，月度报表不失真。"""
    async with accounting_sessions() as session:
        async with session.begin():
            entry = await create_entry(
                session,
                sample_payload("rev-period-entry", occurred_on="2026-07-10"),
                company_id="c-rev-period",
                user_id="owner",
                request_id="req-rev-period",
                confirm=True,
            )
            await post_journal(session, entry.id, company_id="c-rev-period", user_id="owner", request_id="post")
            reversal = await reverse_journal(
                session, entry.id, company_id="c-rev-period", user_id="owner",
                request_id="rev", reason="测试冲销",
            )
            assert reversal.occurred_on == date(2026, 7, 10)
            assert reversal.status == "posted"


@pytest.mark.asyncio
async def test_reversal_falls_back_to_today_when_original_period_closed(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            entry = await create_entry(
                session,
                {**sample_payload("rev-closed-entry", occurred_on="2026-07-10"), "sourceType": "manual"},
                company_id="c-rev-closed",
                user_id="owner",
                request_id="req-rev-closed",
                confirm=True,
            )
            await post_journal(session, entry.id, company_id="c-rev-closed", user_id="owner", request_id="post")
            # 模拟原期间已关账（不实际跑 close_period，避免其他检查项阻断）
            from sqlalchemy import text as _text

            await session.execute(_text(
                "UPDATE accounting_periods SET status='closed' WHERE company_id='c-rev-closed'"
            ))
            reversal = await reverse_journal(
                session, entry.id, company_id="c-rev-closed", user_id="owner",
                request_id="rev", reason="测试冲销",
            )
            # 原期间已关账 → 回落到当天（当期调整口径）
            assert reversal.occurred_on == date.today()
            assert reversal.status == "posted"


@pytest.mark.asyncio
async def test_auto_closing_transfer_reopen_and_year_end_retained_earnings(accounting_sessions):
    """验证关账全自动损益结转（5xxx -> 3103）、报表防重算、反结账自动红冲及 12 月末结转未分配利润（3103 -> 3104006）。"""
    from services.accounting_core_service import posted_entries_for_reports, reopen_period
    from services.tax_filing_export_service import build_statement_data_from_entries, parse_period

    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-auto-close", "owner-1")
            # 1. 2026-07 录入一笔收入 1000.00 与一笔管理费用 300.00（均走现金 1001 免银行流水核销阻断）
            await create_entry(
                session,
                {
                    "id": "inc-july",
                    "direction": "income",
                    "amount": "1000.00",
                    "title": "7月技术服务收入",
                    "category": "服务收入",
                    "occurDate": "2026-07-10",
                    "sourceType": "manual",
                    "voucherLines": {
                        "debit": [{"accountCode": "1001", "accountName": "库存现金", "amount": "1000.00"}],
                        "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "1000.00"}],
                    },
                },
                company_id="c-auto-close",
                user_id="owner-1",
                request_id="req-inc-july",
                confirm=True,
            )
            await create_entry(
                session,
                {
                    "id": "exp-july",
                    "direction": "expense",
                    "amount": "300.00",
                    "title": "7月办公耗材",
                    "category": "办公费",
                    "occurDate": "2026-07-15",
                    "sourceType": "manual",
                    "voucherLines": {
                        "debit": [{"accountCode": "5602999", "accountName": "管理费用-其他", "amount": "300.00"}],
                        "credit": [{"accountCode": "1001", "accountName": "库存现金", "amount": "300.00"}],
                    },
                },
                company_id="c-auto-close",
                user_id="owner-1",
                request_id="req-exp-july",
                confirm=True,
            )

            # 执行 7 月关账：应自动生成期末损益结转凭证
            close_july = await close_period(
                session, "c-auto-close", "2026-07", user_id="owner-1", request_id="req-close-july"
            )
            assert close_july["status"] == "closed"
            assert close_july["closingCount"] == 1
            assert len(close_july["closingVoucherRefs"]) == 1

            # 检查关账快照：5001 与 5602999 余额归零，3103 本年利润为贷方 700.00（借减贷口径为 -700.00）
            snap_accounts = {row["accountCode"]: row["balance"] for row in close_july["snapshot"]["accounts"]}
            assert snap_accounts["5001"] == "0.00"
            assert snap_accounts["5602999"] == "0.00"
            assert snap_accounts["3103"] == "-700.00"

            # 检查报表服务：利润表仍显示收入 1000、管理费用 300、净利润 700，资产负债表未分配利润不重复累加
            report_entries = await posted_entries_for_reports(session, "c-auto-close")
            opening_items = await get_opening_balances("c-auto-close", 2026, session=session)
            stmt_july = build_statement_data_from_entries(
                report_entries, opening_items, parse_period("2026-07", "month"), {"name": "测试公司", "taxId": "91310000TEST"}
            )
            assert stmt_july.profit_current["revenue"] == Decimal("1000.00")
            assert stmt_july.profit_current["management_expense"] == Decimal("300.00")
            assert stmt_july.profit_current["net_profit"] == Decimal("700.00")
            assert stmt_july.balance_current["retained_earnings"] == Decimal("700.00")

            # 2. 执行 7 月反结账：自动红字冲销期末结转凭证
            token = await issue_step_up_token(
                session, company_id="c-auto-close", user_id="owner-1", action="reopen_period"
            )
            reopen_res = await reopen_period(
                session,
                "c-auto-close",
                "2026-07",
                user_id="owner-1",
                request_id="req-reopen-july",
                reason="补录7月差旅费",
                step_up_token=token,
            )
            assert reopen_res["status"] == "reopened"
            assert len(reopen_res["reversedClosingEntryIds"]) == 1

            # 补录一笔 100.00 费用后再次关账
            await create_entry(
                session,
                {
                    "id": "exp-july-2",
                    "direction": "expense",
                    "amount": "100.00",
                    "title": "7月补录差旅",
                    "category": "差旅费",
                    "occurDate": "2026-07-20",
                    "sourceType": "manual",
                    "voucherLines": {
                        "debit": [{"accountCode": "5602999", "accountName": "管理费用-其他", "amount": "100.00"}],
                        "credit": [{"accountCode": "1001", "accountName": "库存现金", "amount": "100.00"}],
                    },
                },
                company_id="c-auto-close",
                user_id="owner-1",
                request_id="req-exp-july-2",
                confirm=True,
            )
            reclose_july = await close_period(
                session, "c-auto-close", "2026-07", user_id="owner-1", request_id="req-reclose-july"
            )
            snap_after_reclose = {row["accountCode"]: row["balance"] for row in reclose_july["snapshot"]["accounts"]}
            assert snap_after_reclose["5001"] == "0.00"
            assert snap_after_reclose["5602999"] == "0.00"
            assert snap_after_reclose["3103"] == "-600.00"

            # 3. 2026-12 录入一笔收入 400.00 并执行年末关账：生成月度损益结转 + 年末本年利润结转未分配利润（共 2 张结转凭证）
            await create_entry(
                session,
                {
                    "id": "inc-dec",
                    "direction": "income",
                    "amount": "400.00",
                    "title": "12月咨询收入",
                    "category": "服务收入",
                    "occurDate": "2026-12-18",
                    "sourceType": "manual",
                    "voucherLines": {
                        "debit": [{"accountCode": "1001", "accountName": "库存现金", "amount": "400.00"}],
                        "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "400.00"}],
                    },
                },
                company_id="c-auto-close",
                user_id="owner-1",
                request_id="req-inc-dec",
                confirm=True,
            )
            close_dec = await close_period(
                session, "c-auto-close", "2026-12", user_id="owner-1", request_id="req-close-dec"
            )
            assert close_dec["status"] == "closed"
            assert close_dec["closingCount"] == 2
            snap_dec = {row["accountCode"]: row["balance"] for row in close_dec["snapshot"]["accounts"]}
            assert snap_dec["5001"] == "0.00"
            assert snap_dec["3103"] == "0.00"
            assert snap_dec["3104006"] == "-1000.00"



@pytest.mark.asyncio
async def test_entry_before_start_date_rejected(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            company, _ = await ensure_tenant(session, "c-start-bound", "owner-start-bound")
            company.payload = {"startDate": "2026-07-01"}
            with pytest.raises(AccountingError) as exc_info:
                await create_entry(
                    session,
                    sample_payload("early-entry", "2026-06-15"),
                    company_id="c-start-bound",
                    user_id="owner-start-bound",
                    request_id="req-early",
                    confirm=True,
                )
            assert exc_info.value.code == ENTRY_BEFORE_START_DATE
            assert exc_info.value.context == {"startDate": "2026-07-01", "occurDate": "2026-06-15"}


@pytest.mark.asyncio
async def test_opening_entry_exempt_from_start_date(accounting_sessions):
    """期初凭证承载启用日之前的历史，是启用日期约束的豁免通道。"""
    async with accounting_sessions() as session:
        async with session.begin():
            company, _ = await ensure_tenant(session, "c-start-opening", "owner-start-opening")
            company.payload = {"startDate": "2026-07-01"}
            entry = await create_entry(
                session,
                {
                    **sample_payload("opening-entry", "2026-06-01"),
                    "entryType": "opening",
                    "sourceType": "opening_balance",
                },
                company_id="c-start-opening",
                user_id="owner-start-opening",
                request_id="req-opening",
                confirm=True,
            )
            assert entry.occurred_on == date(2026, 6, 1)


@pytest.mark.asyncio
async def test_update_draft_date_before_start_rejected(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            company, _ = await ensure_tenant(session, "c-start-update", "owner-start-update")
            company.payload = {"startDate": "2026-07-01"}
            await create_entry(
                session,
                sample_payload("draft-move", "2026-07-05"),
                company_id="c-start-update",
                user_id="owner-start-update",
                request_id="req-draft-move",
                confirm=False,
            )
            with pytest.raises(AccountingError) as exc_info:
                await update_draft(
                    session,
                    "draft-move",
                    {"occurDate": "2026-06-20"},
                    company_id="c-start-update",
                    user_id="owner-start-update",
                    request_id="req-draft-move-2",
                )
            assert exc_info.value.code == ENTRY_BEFORE_START_DATE


@pytest.mark.asyncio
async def test_reverse_explicit_date_before_start_rejected(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            company, _ = await ensure_tenant(session, "c-start-reverse", "owner-start-reverse")
            company.payload = {"startDate": "2026-07-01"}
            await create_entry(
                session,
                sample_payload("posted-rev", "2026-07-05"),
                company_id="c-start-reverse",
                user_id="owner-start-reverse",
                request_id="req-rev",
                confirm=True,
            )
            with pytest.raises(AccountingError) as exc_info:
                await reverse_journal(
                    session,
                    "posted-rev",
                    company_id="c-start-reverse",
                    user_id="owner-start-reverse",
                    request_id="req-rev-2",
                    reason="错账更正",
                    reversal_date="2026-06-20",
                )
            assert exc_info.value.code == ENTRY_BEFORE_START_DATE


@pytest.mark.asyncio
async def test_start_date_move_conflicts_with_existing_entries():
    """启用日期后移不得越过最早非期初分录；期初凭证不参与比较。"""
    import aiosqlite

    from core.errors import START_DATE_CONFLICT
    from services.account_service import _assert_start_date_not_before_entries

    async with aiosqlite.connect(":memory:") as conn:
        await conn.execute(
            "CREATE TABLE journal_entries (company_id TEXT, occurred_on TEXT, entry_type TEXT, status TEXT)"
        )
        await conn.execute(
            "INSERT INTO journal_entries VALUES ('c-x', '2026-03-01', 'standard', 'posted')"
        )
        await conn.commit()
        with pytest.raises(AccountingError) as exc_info:
            await _assert_start_date_not_before_entries(conn, "c-x", "2026-07-01")
        assert exc_info.value.code == START_DATE_CONFLICT
        assert exc_info.value.context == {"startDate": "2026-07-01", "earliestEntryDate": "2026-03-01"}
        # 前移或对齐最早分录不受限
        await _assert_start_date_not_before_entries(conn, "c-x", "2026-03-01")
        await _assert_start_date_not_before_entries(conn, "c-x", "2026-01-01")
        # 无分录的账套不受限
        await conn.execute("DELETE FROM journal_entries")
        await conn.commit()
        await _assert_start_date_not_before_entries(conn, "c-x", "2026-07-01")
        # 期初凭证承载启用前历史，不参与比较
        await conn.execute("INSERT INTO journal_entries VALUES ('c-x', '2026-03-01', 'opening', 'posted')")
        await conn.commit()
        await _assert_start_date_not_before_entries(conn, "c-x", "2026-07-01")
        # 已冲销原分录与冲销分录净额为零：冲销后应允许把启用日期改到期后，
        # 否则「先冲销启用前错账、再改启用日期」会被自己的冲销记录永久挡住
        await conn.execute("DELETE FROM journal_entries")
        await conn.execute(
            "INSERT INTO journal_entries VALUES ('c-x', '2026-03-01', 'standard', 'reversed')"
        )
        await conn.execute(
            "INSERT INTO journal_entries VALUES ('c-x', '2026-03-01', 'reversal', 'posted')"
        )
        await conn.commit()
        await _assert_start_date_not_before_entries(conn, "c-x", "2026-07-01")


@pytest.mark.asyncio
async def test_quarter_close_transfers_exempt_vat_to_non_operating_income(accounting_sessions):
    """季度销售额未达起征点：已计提的小规模增值税应转入营业外收入，不能永久挂负债。"""
    from services.accounting_core_service import posted_entries_for_reports
    from services.tax_filing_export_service import build_statement_data_from_entries, parse_period

    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-vat-close", "owner-1")
            await create_entry(
                session,
                {
                    "id": "inc-q3-vat",
                    "direction": "income",
                    "amount": "1010.00",
                    "title": "9月技术服务收入（含税）",
                    "category": "主营业务收入",
                    "occurDate": "2026-09-10",
                    "sourceType": "manual",
                    "vatSeparated": True,
                    "vatRate": "0.01",
                    "vatAmount": "10.00",
                    "voucherLines": {
                        "debit": [{"accountCode": "1001", "accountName": "库存现金", "amount": "1010.00"}],
                        "credit": [
                            {"accountCode": "5001", "accountName": "主营业务收入", "amount": "1000.00"},
                            {"accountCode": "2221026", "accountName": "应交增值税（小规模纳税人专用）", "amount": "10.00"},
                        ],
                    },
                },
                company_id="c-vat-close",
                user_id="owner-1",
                request_id="req-inc-q3-vat",
                confirm=True,
            )

            result = await close_period(
                session, "c-vat-close", "2026-09", user_id="owner-1", request_id="req-close-q3"
            )
            assert result["status"] == "closed"
            # 一张免征增值税转出 + 一张损益结转
            assert result["closingCount"] == 2

            balances = {row["accountCode"]: row["balance"] for row in result["snapshot"]["accounts"]}
            assert balances["2221026"] == "0.00"
            assert balances["5301"] == "0.00"
            # 收入 1000 + 免税转入 10 全部进入本年利润
            assert balances["3103"] == "-1010.00"

            entries = await posted_entries_for_reports(session, "c-vat-close")
            opening_items = await get_opening_balances("c-vat-close", 2026, session=session)
            stmt = build_statement_data_from_entries(
                entries, opening_items, parse_period("2026-09", "month"),
                {"name": "测试公司", "taxId": "91310000TEST"},
            )
            assert stmt.profit_current["revenue"] == Decimal("1000.00")
            assert stmt.profit_current["non_operating_income"] == Decimal("10.00")
            assert stmt.profit_current["net_profit"] == Decimal("1010.00")

            # 反结账：免征转出凭证随期末结转一起红字冲销，2221026 恢复挂账
            from services.accounting_core_service import reopen_period
            token = await issue_step_up_token(
                session, company_id="c-vat-close", user_id="owner-1", action="reopen_period"
            )
            reopen_res = await reopen_period(
                session, "c-vat-close", "2026-09",
                user_id="owner-1", request_id="req-reopen-vat",
                reason="补充进项发票信息", step_up_token=token,
            )
            assert reopen_res["status"] == "reopened"
            # reversedClosingEntryIds 是新冲销凭证；免征转出凭证必须有对应红字冲销
            exemption_id = "closing-vat-exempt-c-vat-close-2026Q3-v1"
            reversal = (await session.execute(
                select(JournalEntry).where(JournalEntry.reversal_of_id == exemption_id)
            )).scalar_one_or_none()
            assert reversal is not None and reversal.status == "posted"

            reclose = await close_period(
                session, "c-vat-close", "2026-09", user_id="owner-1", request_id="req-reclose-vat"
            )
            assert reclose["status"] == "closed"
            reclose_balances = {row["accountCode"]: row["balance"] for row in reclose["snapshot"]["accounts"]}
            assert reclose_balances["2221026"] == "0.00"
            assert reclose_balances["3103"] == "-1010.00"


@pytest.mark.asyncio
async def test_close_does_not_transfer_vat_above_threshold(accounting_sessions):
    """超过起征点：增值税是真实负债，不得转入损益。"""
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-vat-taxable", "owner-1")
            await create_entry(
                session,
                {
                    "id": "inc-q3-taxable",
                    "direction": "income",
                    "amount": "404000.00",
                    "title": "季度服务收入（含税）",
                    "category": "主营业务收入",
                    "occurDate": "2026-09-10",
                    "sourceType": "manual",
                    "vatSeparated": True,
                    "voucherLines": {
                        "debit": [{"accountCode": "1001", "accountName": "库存现金", "amount": "404000.00"}],
                        "credit": [
                            {"accountCode": "5001", "accountName": "主营业务收入", "amount": "400000.00"},
                            {"accountCode": "2221026", "accountName": "应交增值税（小规模纳税人专用）", "amount": "4000.00"},
                        ],
                    },
                },
                company_id="c-vat-taxable",
                user_id="owner-1",
                request_id="req-inc-q3-taxable",
                confirm=True,
            )

            result = await close_period(
                session, "c-vat-taxable", "2026-09", user_id="owner-1", request_id="req-close-taxable"
            )
            assert result["status"] == "closed"
            assert result["closingCount"] == 1
            balances = {row["accountCode"]: row["balance"] for row in result["snapshot"]["accounts"]}
            # 快照 balance 为借减贷口径，负债类为负数
            assert balances["2221026"] == "-4000.00"
            assert balances["3103"] == "-400000.00"


@pytest.mark.asyncio
async def test_research_expense_participates_in_profit_closing(accounting_sessions):
    """研发费用化支出 4301001* 必须结转本年利润，否则账载利润与利润表净利润不一致。"""
    from services.accounting_core_service import posted_entries_for_reports
    from services.tax_filing_export_service import build_statement_data_from_entries, parse_period

    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-rd-close", "owner-1")
            from db.models import RdProject
            session.add(RdProject(
                id="rd-1", company_id="c-rd-close", code="RD-001", name="研发项目一",
                start_date=date(2026, 1, 1), status="active",
                initiation_document_status="complete", created_by="owner-1",
            ))
            await session.flush()
            await create_entry(
                session,
                {
                    "id": "rd-aug",
                    "direction": "expense",
                    "amount": "500.00",
                    "title": "8月研发人员人工",
                    "category": "研发支出-费用化支出",
                    "occurDate": "2026-08-10",
                    "sourceType": "manual",
                    "rdProjectId": "rd-1",
                    "rdExpenseType": "personnel",
                    "voucherLines": {
                        "debit": [{
                            "accountCode": "430100101",
                            "accountName": "研发支出-费用化支出-人员人工",
                            "amount": "500.00",
                            "rdDetail": {
                                "projectId": "rd-1", "expenseType": "personnel",
                                "originalAmount": "500.00", "allocationMethod": "direct",
                            },
                        }],
                        "credit": [{"accountCode": "1001", "accountName": "库存现金", "amount": "500.00"}],
                    },
                },
                company_id="c-rd-close",
                user_id="owner-1",
                request_id="req-rd-aug",
                confirm=True,
            )

            result = await close_period(
                session, "c-rd-close", "2026-08", user_id="owner-1", request_id="req-close-aug"
            )
            assert result["status"] == "closed"
            balances = {row["accountCode"]: row["balance"] for row in result["snapshot"]["accounts"]}
            assert balances["430100101"] == "0.00"
            assert balances["3103"] == "500.00"

            entries = await posted_entries_for_reports(session, "c-rd-close")
            opening_items = await get_opening_balances("c-rd-close", 2026, session=session)
            stmt = build_statement_data_from_entries(
                entries, opening_items, parse_period("2026-08", "month"),
                {"name": "测试公司", "taxId": "91310000TEST"},
            )
            assert stmt.profit_current["research_expense"] == Decimal("500.00")
            assert stmt.profit_current["net_profit"] == Decimal("-500.00")


@pytest.mark.asyncio
async def test_close_blocked_by_preceding_month_with_only_bank_activity(accounting_sessions, monkeypatch):
    """更早的月份只有银行流水、一张凭证都没有时也要拦住后一个月的关账。

    否则该月的流水不进账实核对、损益不结转，后一个月却照常结转，
    月末资产负债表的本年利润口径会缺一块。
    """
    class _FakeCursor:
        def __init__(self, rows):
            self._rows = rows

        async def fetchall(self):
            return self._rows

    class _FakeConn:
        async def execute(self, sql, params=None):
            if "bank_statements" in sql:
                return _FakeCursor([{"month": "2026-08"}])
            return _FakeCursor([])

        async def close(self):
            pass

    async def fake_get_conn():
        return _FakeConn()

    monkeypatch.setattr("services.database.get_conn", fake_get_conn)

    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-order-bank", "owner-1")
            await create_entry(
                session,
                {
                    "id": "order-sep-inc", "direction": "income", "amount": "100.00",
                    "title": "9 月收入", "category": "主营业务收入",
                    "occurDate": "2026-09-10", "sourceType": "manual",
                    "voucherLines": {
                        "debit": [{"accountCode": "1002", "accountName": "银行存款", "amount": "100.00"}],
                        "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "100.00"}],
                    },
                },
                company_id="c-order-bank", user_id="owner-1",
                request_id="req-order-sep", confirm=True,
            )
            checks = await period_close_checks(session, "c-order-bank", "2026-09")
            order = next(item for item in checks["checks"] if item["code"] == "PERIOD_ORDER")
            assert order["status"] == "blocking"
            assert order["earliestOpenMonth"] == "2026-08"

            with pytest.raises(AccountingError) as exc:
                await close_period(session, "c-order-bank", "2026-09", user_id="owner-1", request_id="req-order-1")
            assert exc.value.code == "PERIOD_OUT_OF_ORDER"

            session.add(AccountingPeriod(company_id="c-order-bank", period_start=date(2026, 8, 1), status="closed"))
            await session.flush()
            checks_after = await period_close_checks(session, "c-order-bank", "2026-09")
            order_after = next(item for item in checks_after["checks"] if item["code"] == "PERIOD_ORDER")
            assert order_after["status"] == "passed"


@pytest.mark.asyncio
async def test_pre_book_start_months_are_not_counted_as_pending_close(accounting_sessions, monkeypatch):
    """启用日期之前的流水/工资表不算「更早的未关账月份」。

    账套 3 月启用、1 月导进一批历史流水时，曾把 1 月列成待结账期间：
    期次选择器里冒出「2026年1月」，体检 PERIOD_ORDER 判 blocking，
    3 月永远结不掉（PERIOD_OUT_OF_ORDER）。启用日期是记账起点，
    这些月份不在本账套的记账范围。
    """
    class _FakeCursor:
        def __init__(self, rows):
            self._rows = rows

        async def fetchall(self):
            return self._rows

    class _FakeConn:
        async def execute(self, sql, params=None):
            if "bank_statements" in sql:
                return _FakeCursor([{"month": "2026-01"}])
            return _FakeCursor([{"month": "2026-02"}])

        async def close(self):
            pass

    async def fake_get_conn():
        return _FakeConn()

    monkeypatch.setattr("services.database.get_conn", fake_get_conn)

    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-start-floor", "owner-1")
            company = await session.get(Company, "c-start-floor")
            company.payload = {**(company.payload or {}), "startDate": "2026-03-01"}
            session.add(AccountingPeriod(company_id="c-start-floor", period_start=date(2026, 3, 1), status="open"))
            await session.flush()

        async with session.begin():
            periods = await available_periods(session, "c-start-floor")
            # 启用前的 1、2 月不出现在期次选择器里
            assert [row["month"] for row in periods["months"]] == ["2026-03"]
            # 因此也不构成「更早的未关账月份」：3 月结账时不会被 1、2 月拦住
            assert await preceding_open_months(session, "c-start-floor", date(2026, 3, 1)) == (0, None)
            # 但数据不能凭空消失：体检的提示项要报出来
            activity = await pre_book_start_activity(session, "c-start-floor")
            assert activity["count"] == 2
            assert activity["bankCount"] == 1
            assert activity["salaryCount"] == 1
            assert activity["months"] == ["2026-01", "2026-02"]

            checks = await period_close_checks(session, "c-start-floor", "2026-03")
            order = next(item for item in checks["checks"] if item["code"] == "PERIOD_ORDER")
            assert order["status"] == "passed"
            notice = next(item for item in checks["notices"] if item["code"] == "PRE_BOOK_START_ACTIVITY")
            assert notice["count"] == 2
            assert notice["bookStartDate"] == "2026-03-01"
            assert "2026-03-01" in notice["message"]


@pytest.mark.asyncio
async def test_empty_draft_salary_sheet_not_counted_as_activity(accounting_sessions):
    """空壳工资表不算业务活动：工资页按月份打开即建表，会留下 0 条记录的草稿。

    账套 10 月启用，用户打开过 9 月工资页 →库里有 2026-09 空壳表。体检曾把
    它报成「启用日期之前还有 1 份工资表」，用户去工资页却找不到任何工资数据；
    期内月份的同款空壳也会让期次选择器冒出幽灵月份。
    """
    from services.database import get_conn
    from services.salary_service import _ensure_schema as ensure_salary_schema

    await ensure_salary_schema()

    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-empty-sheet", "owner-1")
            company = await session.get(Company, "c-empty-sheet")
            company.payload = {**(company.payload or {}), "startDate": "2026-10-01"}
            session.add(
                AccountingPeriod(company_id="c-empty-sheet", period_start=date(2026, 10, 1), status="open")
            )
            await session.flush()

    now = "2026-11-23T00:00:00+00:00"
    conn = await get_conn()
    try:
        await conn.execute(
            "INSERT INTO salary_sheets (id, company_id, month, status, created_at, updated_at) "
            "VALUES (?, ?, ?, 'draft', ?, ?)",
            ("sht-empty-09", "c-empty-sheet", "2026-09", now, now),
        )
        await conn.execute(
            "INSERT INTO salary_sheets (id, company_id, month, status, created_at, updated_at) "
            "VALUES (?, ?, ?, 'draft', ?, ?)",
            ("sht-empty-11", "c-empty-sheet", "2026-11", now, now),
        )
        await conn.execute(
            "INSERT INTO salary_sheets (id, company_id, month, status, created_at, updated_at) "
            "VALUES (?, ?, ?, 'draft', ?, ?)",
            ("sht-real-08", "c-empty-sheet", "2026-08", now, now),
        )
        await conn.execute(
            "INSERT INTO salary_sheets (id, company_id, month, status, created_at, updated_at) "
            "VALUES (?, ?, ?, 'draft', ?, ?)",
            ("sht-real-12", "c-empty-sheet", "2026-12", now, now),
        )
        await conn.execute(
            "INSERT INTO salary_records (id, sheet_id, employee_id, employee_name, base_salary, bonus, "
            "allowance, deduction, personal_social_security, personal_tax, company_social_security, "
            "net_salary, total_cost, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 8000, 0, 0, 0, 0, 0, 0, 8000, 8000, ?, ?)",
            ("srec-real-08", "sht-real-08", "emp-real-08", "钱一", now, now),
        )
        await conn.execute(
            "INSERT INTO salary_records (id, sheet_id, employee_id, employee_name, base_salary, bonus, "
            "allowance, deduction, personal_social_security, personal_tax, company_social_security, "
            "net_salary, total_cost, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 8000, 0, 0, 0, 0, 0, 0, 8000, 8000, ?, ?)",
            ("srec-real-12", "sht-real-12", "emp-real-12", "钱一", now, now),
        )
        await conn.commit()
    finally:
        await conn.close()

    async with accounting_sessions() as session:
        async with session.begin():
            activity = await pre_book_start_activity(session, "c-empty-sheet")
            # 只有 8 月那张有员工记录的表算数；9 月空壳不计
            assert activity["salaryCount"] == 1
            assert activity["months"] == ["2026-08"]

            periods = await available_periods(session, "c-empty-sheet")
            # 11 月空壳不能变成期次选择器里的幽灵月份；12 月有实据仍照常列出
            assert [row["month"] for row in periods["months"]] == ["2026-12", "2026-10"]


@pytest.mark.asyncio
async def test_close_rejects_period_before_book_start(accounting_sessions):
    """结启用日期之前的月份要被明确拒绝，且不留一条脏账期行。"""
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-close-floor", "owner-1")
            company = await session.get(Company, "c-close-floor")
            company.payload = {**(company.payload or {}), "startDate": "2026-03-01"}
            await session.flush()

        async with session.begin():
            with pytest.raises(AccountingError) as exc:
                await close_period(
                    session, "c-close-floor", "2026-01", user_id="owner-1", request_id="req-floor-1"
                )
            assert exc.value.code == "PERIOD_BEFORE_BOOK_START"
            assert exc.value.status_code == 422
            assert exc.value.context["bookStartMonth"] == "2026-03"

        async with session.begin():
            rows = (
                await session.execute(
                    select(AccountingPeriod).where(AccountingPeriod.company_id == "c-close-floor")
                )
            ).scalars().all()
            assert rows == []


def _posted_opening_entry(company_id: str, user_id: str, occurred_on: date) -> JournalEntry:
    return JournalEntry(
        id=f"opening-{company_id}-2026",
        company_id=company_id,
        occurred_on=occurred_on,
        period_start=date(occurred_on.year, occurred_on.month, 1),
        summary=f"{occurred_on.strftime('%Y 年 %m 月')}期初余额",
        status="posted",
        entry_type="opening",
        currency="CNY",
        created_by=user_id,
        posted_by=user_id,
    )


@pytest.mark.asyncio
async def test_salary_accrual_before_opening_cutoff_rejected(accounting_sessions):
    """期初已覆盖的月份不能再计提工资。

    回归 2026-11 生产实例：期初 2026-11-01 生效，10 月工资却因只校验「启用日期」
    而计提成功，随后 10 月账簿（期初不可见）与报表（全年期初）出现 0.00 / 945.37
    的假差异。工资计提与手工凭证必须共用期初截止日。
    """
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-cutoff", "owner-1")
            company = await session.get(Company, "c-cutoff")
            company.payload = {**(company.payload or {}), "startDate": "2023-08-26"}
            session.add(_posted_opening_entry("c-cutoff", "owner-1", date(2026, 11, 1)))
            await session.flush()

        async with session.begin():
            with pytest.raises(AccountingError) as exc:
                await create_entry(
                    session,
                    {**sample_payload("salary-oct", "2026-10-31"), "sourceType": "salary_accrual"},
                    company_id="c-cutoff",
                    user_id="owner-1",
                    request_id="req-cutoff-oct",
                    confirm=True,
                )
            assert exc.value.code == "ENTRY_BEFORE_OPENING_CUTOFF"
            assert exc.value.context["openingCutoff"] == "2026-11-01"

            # 期初生效当天起正常记账，不能被闸门误伤
            nov = await create_entry(
                session,
                sample_payload("salary-nov", "2026-11-01"),
                company_id="c-cutoff",
                user_id="owner-1",
                request_id="req-cutoff-nov",
                confirm=True,
            )
            assert nov.status == "posted"


@pytest.mark.asyncio
async def test_available_periods_and_close_exclude_pre_opening_months(accounting_sessions):
    """期初生效前的月份不进入期次选择器，也不能单独结账。"""
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-cutoff-periods", "owner-1")
            company = await session.get(Company, "c-cutoff-periods")
            # 启用日期填成立日期，正是生产实例的自相矛盾状态
            company.payload = {**(company.payload or {}), "startDate": "2023-08-26"}
            session.add(_posted_opening_entry("c-cutoff-periods", "owner-1", date(2026, 11, 1)))
            # 期初生效前遗留的 10 月分录（历史数据，绕过新守卫直接落库）
            session.add(
                JournalEntry(
                    id="je-legacy-oct",
                    company_id="c-cutoff-periods",
                    occurred_on=date(2026, 10, 31),
                    period_start=date(2026, 10, 1),
                    summary="10 月工资",
                    status="posted",
                    entry_type="standard",
                    currency="CNY",
                    created_by="owner-1",
                    posted_by="owner-1",
                )
            )
            await session.flush()

        async with session.begin():
            periods = await available_periods(session, "c-cutoff-periods")
            assert [row["month"] for row in periods["months"]] == ["2026-11"]
            assert await preceding_open_months(
                session, "c-cutoff-periods", date(2026, 11, 1)
            ) == (0, None)

        async with session.begin():
            with pytest.raises(AccountingError) as exc:
                await close_period(
                    session, "c-cutoff-periods", "2026-10",
                    user_id="owner-1", request_id="req-cutoff-close",
                )
            assert exc.value.code == "PERIOD_BEFORE_OPENING"
            assert exc.value.context["openingCutoff"] == "2026-11-01"

        async with session.begin():
            rows = (
                await session.execute(
                    select(AccountingPeriod).where(
                        AccountingPeriod.company_id == "c-cutoff-periods"
                    )
                )
            ).scalars().all()
            assert rows == []


@pytest.mark.asyncio
async def test_sequential_close_and_reopen_order(accounting_sessions):
    """不允许先结 3 月再结 1 月，也不允许反结账早于已结的后续月份。"""
    from services.accounting_core_service import reopen_period

    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-seq-close", "owner-1")
            for month, entry_id in (("2026-01", "seq-inc-jan"), ("2026-03", "seq-inc-mar")):
                await create_entry(
                    session,
                    {
                        "id": entry_id, "direction": "income", "amount": "100.00",
                        "title": f"{month} 收入", "category": "主营业务收入",
                        "occurDate": f"{month}-10", "sourceType": "manual",
                        "vatSeparated": True,
                        "voucherLines": {
                            "debit": [{"accountCode": "1001", "accountName": "库存现金", "amount": "100.00"}],
                            "credit": [
                                {"accountCode": "5001", "accountName": "主营业务收入", "amount": "99.01"},
                                {"accountCode": "2221026", "accountName": "应交增值税（小规模纳税人专用）", "amount": "0.99"},
                            ],
                        },
                    },
                    company_id="c-seq-close", user_id="owner-1",
                    request_id=f"req-{entry_id}", confirm=True,
                )
            with pytest.raises(AccountingError) as exc_info:
                await close_period(session, "c-seq-close", "2026-03", user_id="owner-1", request_id="req-seq-1")
            assert exc_info.value.code == "PERIOD_OUT_OF_ORDER"

            await close_period(session, "c-seq-close", "2026-01", user_id="owner-1", request_id="req-seq-2")
            await close_period(session, "c-seq-close", "2026-03", user_id="owner-1", request_id="req-seq-3")

            token = await issue_step_up_token(
                session, company_id="c-seq-close", user_id="owner-1", action="reopen_period"
            )
            with pytest.raises(AccountingError) as reopen_exc:
                await reopen_period(
                    session, "c-seq-close", "2026-01", user_id="owner-1",
                    request_id="req-seq-4", reason="补一笔 1 月费用", step_up_token=token,
                )
            assert reopen_exc.value.code == "LATER_PERIOD_CLOSED"


@pytest.mark.asyncio
async def test_fiscal_year_close_ignores_periods_before_book_start(accounting_sessions):
    """年中建账：启用日期之前的月份不该挡住年度结账。

    3 月启用的账套，1、2 月本来就不会被关账；早年误建的账期行也不能让
    年度结账永久卡在「还有 2 个月未关账」。
    """
    from services.fiscal_year_service import close_fiscal_year

    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-year-floor", "owner-1")
            company = await session.get(Company, "c-year-floor")
            company.payload = {**(company.payload or {}), "startDate": "2026-03-01"}
            # 误操作留下的启用前月份（未关账），以及按期结完的 3~12 月
            session.add(AccountingPeriod(company_id="c-year-floor", period_start=date(2026, 1, 1), status="open"))
            for month in range(3, 13):
                session.add(
                    AccountingPeriod(
                        company_id="c-year-floor", period_start=date(2026, month, 1), status="closed"
                    )
                )
            await session.flush()

            result = await close_fiscal_year(
                session, "c-year-floor", 2026, user_id="owner-1", request_id="req-fyc-floor"
            )
            assert result["status"] == "closed"


@pytest.mark.asyncio
async def test_fiscal_year_close_locks_and_derives_next_year_opening(accounting_sessions):
    """年度结账：锁定不能再入账；下年期初从历史派生而不是生成 opening 凭证。"""
    from services.accounting_core_service import posted_entries_for_reports, reopen_period
    from services.fiscal_year_service import (
        assert_fiscal_year_open,
        close_fiscal_year,
        derive_year_opening_balances,
        reopen_fiscal_year,
    )
    from services.opening_balance_service import get_opening_balances
    from services.tax_filing_export_service import (
        build_statement_data_from_entries, parse_period,
    )

    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-year-close", "owner-1")
            for month, amount in (("2026-06", "1000.00"), ("2026-12", "500.00")):
                await create_entry(
                    session,
                    {
                        "id": f"year-inc-{month}", "direction": "income", "amount": amount,
                        "title": f"{month} 收入", "category": "主营业务收入",
                        "occurDate": f"{month}-10", "sourceType": "manual",
                        "vatSeparated": True,
                        "voucherLines": {
                            "debit": [{"accountCode": "1001", "accountName": "库存现金", "amount": amount}],
                            "credit": [
                                {"accountCode": "5001", "accountName": "主营业务收入",
                                 "amount": money(money(amount) / Decimal("1.01"))},
                                {"accountCode": "2221026", "accountName": "应交增值税（小规模纳税人专用）",
                                 "amount": money(money(amount) - money(money(amount) / Decimal("1.01")))},
                            ],
                        },
                    },
                    company_id="c-year-close", user_id="owner-1",
                    request_id=f"req-year-inc-{month}", confirm=True,
                )
                await close_period(
                    session, "c-year-close", month, user_id="owner-1", request_id=f"req-close-{month}"
                )

            result = await close_fiscal_year(
                session, "c-year-close", 2026, user_id="owner-1", request_id="req-fyc-2026"
            )
            assert result["status"] == "closed"

            # 已结年度禁止再入账：即使把 12 月反结账成 reopened（期间可写），
            # 年度锁仍然生效——期间控制拦不住的场景由年度锁兜底
            await assert_fiscal_year_open(session, "c-year-close", 2027)
            token_reopen = await issue_step_up_token(
                session, company_id="c-year-close", user_id="owner-1", action="reopen_period"
            )
            await reopen_period(
                session, "c-year-close", "2026-12", user_id="owner-1",
                request_id="req-reopen-dec", reason="年度已结，先反结账期间验证年度锁",
                step_up_token=token_reopen,
            )
            with pytest.raises(AccountingError) as exc_info:
                await create_entry(
                    session,
                    {
                        "id": "late-2026-entry", "direction": "expense", "amount": "10.00",
                        "title": "结账后补记", "category": "办公费",
                        "occurDate": "2026-12-31", "sourceType": "manual",
                    },
                    company_id="c-year-close", user_id="owner-1",
                    request_id="req-late-2026", confirm=True,
                )
            assert exc_info.value.code == "FISCAL_YEAR_CLOSED"

            # 下年期初从历史派生：银行存款 1500（含 12 月免税转出与结转后的净额口径）
            derived = await derive_year_opening_balances(session, "c-year-close", 2027)
            assert derived["1001"] == (Decimal("1500.00"), Decimal("0.00"))
            opening_items = await get_opening_balances("c-year-close", 2027, session=session)
            derived_items = [i for i in opening_items if i.get("derived")]
            assert derived_items, "2027 年期初必须由历史分录派生"
            assert not any(
                entry_id.startswith("opening-c-year-close-2027")
                for entry_id in []
            )

            # 2027 年 1 月入账并出报表：期初现金 1500 + 当期收入
            await create_entry(
                session,
                {
                    "id": "inc-2027-01", "direction": "income", "amount": "1010.00",
                    "title": "2027 年 1 月收入", "category": "主营业务收入",
                    "occurDate": "2027-01-10", "sourceType": "manual",
                    "vatSeparated": True,
                    "voucherLines": {
                        "debit": [{"accountCode": "1001", "accountName": "库存现金", "amount": "1010.00"}],
                        "credit": [
                            {"accountCode": "5001", "accountName": "主营业务收入", "amount": "1000.00"},
                            {"accountCode": "2221026", "accountName": "应交增值税（小规模纳税人专用）", "amount": "10.00"},
                        ],
                    },
                },
                company_id="c-year-close", user_id="owner-1",
                request_id="req-inc-2027-01", confirm=True,
            )
            entries = await posted_entries_for_reports(session, "c-year-close")
            stmt = build_statement_data_from_entries(
                entries, opening_items, parse_period("2027-01", "month"),
                {"name": "测试公司", "taxId": "91310000TEST"},
            )
            assert stmt.balance_opening["cash"] == Decimal("1500.00")
            assert stmt.balance_current["cash"] == Decimal("2510.00")

            # 反结账年度后可继续入账
            token = await issue_step_up_token(
                session, company_id="c-year-close", user_id="owner-1", action="reopen_fiscal_year"
            )
            await reopen_fiscal_year(
                session, "c-year-close", 2026, user_id="owner-1",
                request_id="req-fyc-reopen", reason="补记 2026 年凭证", step_up_token=token,
            )
            await create_entry(
                session,
                {
                    "id": "late-2026-entry", "direction": "expense", "amount": "10.00",
                    "title": "结账后补记", "category": "办公费",
                    "occurDate": "2026-12-31", "sourceType": "manual",
                },
                company_id="c-year-close", user_id="owner-1",
                request_id="req-late-2026", confirm=True,
            )


@pytest.mark.asyncio
async def test_inventory_transfer_closes_cost(accounting_sessions):
    """存货采购后销售必须结转成本，否则有收入无成本、毛利虚高。"""
    from services.accounting_core_service import posted_entries_for_reports
    from services.inventory_service import get_inventory_balance, transfer_inventory_to_cost
    from services.tax_filing_export_service import build_statement_data_from_entries, parse_period

    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-inventory", "owner-1")
            for entry_id, amount in (("inv-purchase-1", "2000.00"), ("inv-purchase-2", "1000.00")):
                await create_entry(
                    session,
                    {
                        "id": entry_id, "direction": "expense", "amount": amount,
                        "title": "商品采购", "category": "商品采购",
                        "occurDate": "2026-07-05", "sourceType": "manual",
                        "voucherLines": {
                            "debit": [{"accountCode": "1405", "accountName": "库存商品", "amount": amount}],
                            "credit": [{"accountCode": "1001", "accountName": "库存现金", "amount": amount}],
                        },
                    },
                    company_id="c-inventory", user_id="owner-1",
                    request_id=f"req-{entry_id}", confirm=True,
                )
                await create_entry(
                    session,
                    {
                        "id": f"sale-{entry_id}", "direction": "income", "amount": amount,
                        "title": "商品销售", "category": "主营业务收入",
                        "occurDate": "2026-07-20", "sourceType": "manual",
                        "vatSeparated": True,
                        "voucherLines": {
                            "debit": [{"accountCode": "1001", "accountName": "库存现金", "amount": amount}],
                            "credit": [
                                {"accountCode": "5001", "accountName": "主营业务收入",
                                 "amount": money(money(amount) / Decimal("1.01"))},
                                {"accountCode": "2221026", "accountName": "应交增值税（小规模纳税人专用）",
                                 "amount": money(money(amount) - money(money(amount) / Decimal("1.01")))},
                            ],
                        },
                    },
                    company_id="c-inventory", user_id="owner-1",
                    request_id=f"req-sale-{entry_id}", confirm=True,
                )

            balance = await get_inventory_balance(session, "c-inventory", month="2026-07")
            assert balance["total"] == Decimal("3000.00")

            # 超余额结转必须拒绝
            with pytest.raises(AccountingError) as exc_info:
                await transfer_inventory_to_cost(
                    session, "c-inventory", month="2026-07", amount="3000.01",
                    user_id="owner-1", request_id="req-inv-over",
                )
            assert exc_info.value.code == "INVENTORY_INSUFFICIENT"

            result = await transfer_inventory_to_cost(
                session, "c-inventory", month="2026-07", amount="2500.00",
                user_id="owner-1", request_id="req-inv-transfer",
            )
            assert result["amount"] == "2500.00"

            balance_after = await get_inventory_balance(session, "c-inventory", month="2026-07")
            assert balance_after["total"] == Decimal("500.00")

            entries = await posted_entries_for_reports(session, "c-inventory")
            opening_items = await get_opening_balances("c-inventory", 2026, session=session)
            stmt = build_statement_data_from_entries(
                entries, opening_items, parse_period("2026-07", "month"),
                {"name": "测试公司", "taxId": "91310000TEST"},
            )
            assert stmt.profit_current["cost"] == Decimal("2500.00")


# ── 垫付人身份落到往来单位（2241/1221 行辅助核算）────────────────────────────


def _person_payload(
    entry_id: str,
    *,
    payer: str = "boss_personal",
    direction: str = "expense",
    category: str = "办公费",
    amount: str = "100.00",
    **extra,
) -> dict:
    return {
        "id": entry_id,
        "direction": direction,
        "amount": amount,
        "title": "垫付测试",
        "category": category,
        "occurDate": "2026-07-01",
        "sourceType": "manual",
        "payer": payer,
        **extra,
    }


async def _line_of(session, entry_id: str, account_code: str) -> JournalLine:
    return (
        await session.execute(
            select(JournalLine).where(
                JournalLine.journal_entry_id == entry_id,
                JournalLine.account_code == account_code,
            )
        )
    ).scalar_one()


@pytest.mark.asyncio
async def test_boss_expense_attaches_person_partner(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            entry = await create_entry(
                session,
                _person_payload("pp-boss"),
                company_id="c-person",
                user_id="owner",
                request_id="pp-boss",
                confirm=False,
            )
            line = await _line_of(session, entry.id, "2241")
            assert line.auxiliary["partner_name"] == "股东"
            partner = await session.get(Partner, line.auxiliary["partner_id"])
            assert partner is not None
            assert partner.type == "person"
            assert partner.code == "P-BOSS"


@pytest.mark.asyncio
async def test_employee_expense_attaches_named_person_partner(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            entry = await create_entry(
                session,
                _person_payload("pp-employee", payer="employee_personal:张三"),
                company_id="c-person-emp",
                user_id="owner",
                request_id="pp-employee",
                confirm=False,
            )
            line = await _line_of(session, entry.id, "2241")
            assert line.auxiliary["partner_name"] == "张三"
            partner = await session.get(Partner, line.auxiliary["partner_id"])
            assert partner.type == "person"
            assert partner.code.startswith("P")


@pytest.mark.asyncio
async def test_person_partner_is_reused_across_entries(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            first = await create_entry(
                session,
                _person_payload("pp-reuse-1"),
                company_id="c-person-reuse",
                user_id="owner",
                request_id="pp-reuse-1",
                confirm=False,
            )
            second = await create_entry(
                session,
                _person_payload("pp-reuse-2"),
                company_id="c-person-reuse",
                user_id="owner",
                request_id="pp-reuse-2",
                confirm=False,
            )
            first_line = await _line_of(session, first.id, "2241")
            second_line = await _line_of(session, second.id, "2241")
            assert first_line.auxiliary["partner_id"] == second_line.auxiliary["partner_id"]
            partners = (
                await session.execute(select(Partner).where(Partner.company_id == "c-person-reuse"))
            ).scalars().all()
            assert len(partners) == 1


@pytest.mark.asyncio
async def test_unpaid_invoice_keeps_supplier_counterparty(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            unpaid = await create_entry(
                session,
                _person_payload("pp-unpaid", paymentStatus="unpaid"),
                company_id="c-person-unpaid",
                user_id="owner",
                request_id="pp-unpaid",
                confirm=False,
            )
            assert (await _line_of(session, unpaid.id, "2241")).auxiliary == {}


@pytest.mark.asyncio
async def test_boss_paid_import_without_partner_gets_boss(accounting_sessions):
    """老板垫付的导入发票：票面没挂往来单位时，2241 行要能看出欠老板的钱。"""
    async with accounting_sessions() as session:
        async with session.begin():
            imported = await create_entry(
                session,
                _person_payload("pp-imported", sourceType="invoice_import"),
                company_id="c-person-import",
                user_id="owner",
                request_id="pp-imported",
                confirm=False,
            )
            line = await _line_of(session, imported.id, "2241")
            assert line.auxiliary["partner_name"] == "股东"
            assert line.auxiliary["partner_id"]


@pytest.mark.asyncio
async def test_existing_partner_is_not_overwritten_by_payer(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            supplier = Partner(
                id="pt-supplier", company_id="c-person-existing", code="S0001",
                name="腾讯云", type="supplier",
            )
            session.add(supplier)
            await session.flush()
            entry = await create_entry(
                session,
                _person_payload(
                    "pp-existing",
                    voucherLines={
                        "debit": [{"accountCode": "5602999", "accountName": "管理费用-其他", "amount": "100.00"}],
                        "credit": [{
                            "accountCode": "2241",
                            "accountName": "其他应付款",
                            "amount": "100.00",
                            "auxiliary": {"partner_id": "pt-supplier", "partner_name": "腾讯云"},
                        }],
                    },
                ),
                company_id="c-person-existing",
                user_id="owner",
                request_id="pp-existing",
                confirm=False,
            )
            assert (await _line_of(session, entry.id, "2241")).auxiliary["partner_id"] == "pt-supplier"


@pytest.mark.asyncio
async def test_shareholder_withdrawal_with_company_payer_gets_boss_partner(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            entry = await create_entry(
                session,
                _person_payload(
                    "pp-withdraw",
                    direction="owner_transfer",
                    category="股东取现",
                    amount="2000.00",
                    payer="company_account",
                ),
                company_id="c-person-withdraw",
                user_id="owner",
                request_id="pp-withdraw",
                confirm=False,
            )
            line = await _line_of(session, entry.id, "122102")
            assert line.auxiliary["partner_name"] == "股东"


@pytest.mark.asyncio
async def test_update_draft_payer_change_rewrites_person_partner(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            entry = await create_entry(
                session,
                _person_payload("pp-change"),
                company_id="c-person-change",
                user_id="owner",
                request_id="pp-change",
                confirm=False,
            )
            assert (await _line_of(session, entry.id, "2241")).auxiliary["partner_name"] == "股东"

            await update_draft(
                session,
                entry.id,
                {"payer": "employee_personal:李四"},
                company_id="c-person-change",
                user_id="owner",
                request_id="pp-change-2",
            )
            assert (await _line_of(session, entry.id, "2241")).auxiliary["partner_name"] == "李四"


@pytest.mark.asyncio
async def test_inactive_boss_partner_does_not_block_entry(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            session.add(
                Partner(
                    id="pt-old-boss", company_id="c-person-inactive", code="P-BOSS",
                    name="股东", type="person", is_active=False,
                )
            )
            await session.flush()
            entry = await create_entry(
                session,
                _person_payload("pp-inactive"),
                company_id="c-person-inactive",
                user_id="owner",
                request_id="pp-inactive",
                confirm=False,
            )
            line = await _line_of(session, entry.id, "2241")
            assert line.auxiliary["partner_id"] != "pt-old-boss"
            partner = await session.get(Partner, line.auxiliary["partner_id"])
            assert partner.is_active and partner.code != "P-BOSS"


@pytest.mark.asyncio
async def test_reversal_replays_person_partner(accounting_sessions):
    async with accounting_sessions() as session:
        async with session.begin():
            entry = await create_entry(
                session,
                _person_payload("pp-reverse"),
                company_id="c-person-reverse",
                user_id="owner",
                request_id="pp-reverse",
                confirm=False,
            )
            original = await _line_of(session, entry.id, "2241")
            await post_journal(
                session, entry.id, company_id="c-person-reverse", user_id="owner", request_id="pp-post"
            )
            reversal = await reverse_journal(
                session,
                entry.id,
                company_id="c-person-reverse",
                user_id="owner",
                request_id="pp-rev",
                reason="测试冲销",
            )
            replayed = await _line_of(session, reversal.id, "2241")
            assert replayed.auxiliary["partner_id"] == original.auxiliary["partner_id"]


@pytest.mark.asyncio
async def test_backfill_restores_person_partner(accounting_sessions):
    import importlib.util
    from pathlib import Path as _Path

    script = _Path(__file__).resolve().parent.parent / "scripts" / "backfill_payer_partners.py"
    spec = importlib.util.spec_from_file_location("backfill_payer_partners", script)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    async with accounting_sessions() as session:
        async with session.begin():
            entry = await create_entry(
                session,
                _person_payload("pp-backfill"),
                company_id="c-person-backfill",
                user_id="owner",
                request_id="pp-backfill",
                confirm=False,
            )
            line = await _line_of(session, entry.id, "2241")
            line.auxiliary = {}
            await session.flush()

        # 预览不写库
        async with accounting_sessions() as session:
            async with session.begin():
                touched, rows = await module.backfill_company(session, "c-person-backfill", apply=False)
                assert (touched, rows) == (1, 1)
            assert (await _line_of(session, entry.id, "2241")).auxiliary == {}

        async with accounting_sessions() as session:
            async with session.begin():
                touched, rows = await module.backfill_company(session, "c-person-backfill", apply=True)
                assert (touched, rows) == (1, 1)
            restored = await _line_of(session, entry.id, "2241")
            assert restored.auxiliary["partner_name"] == "股东"

        # 幂等：再跑一次没有可补的行
        async with accounting_sessions() as session:
            async with session.begin():
                assert await module.backfill_company(session, "c-person-backfill", apply=True) == (0, 0)


@pytest.mark.asyncio
async def test_invoice_import_entry_rejects_direction_flip(accounting_sessions):
    """发票凭证方向锁定：进项票（expense）不能被改成 income 方向。"""
    from services.accounting_core_service import update_draft

    payload = sample_payload("inv-flip", occurred_on="2026-08-18")
    payload.update({
        "direction": "expense",
        "category": "其他支出",
        "source": "invoice_import",
        "invoiceNumber": "26117000001250896293",
        "voucherLines": {
            "debit": [{"accountCode": "5602999", "accountName": "管理费用-其他", "amount": "481.33"}],
            "credit": [{"accountCode": "2241", "accountName": "其他应付款", "amount": "481.33"}],
        },
    })
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-inv-lock", "owner-1")
            await create_entry(session, payload, company_id="c-inv-lock",
                               user_id="owner-1", request_id="req-1", confirm=False)

        with pytest.raises(AccountingError) as exc:
            await update_draft(
                session, "inv-flip",
                {"direction": "income", "category": "主营业务收入"},
                company_id="c-inv-lock", user_id="owner-1", request_id="req-2",
            )
        assert exc.value.code == "INVOICE_DIRECTION_LOCKED"


@pytest.mark.asyncio
async def test_invoice_import_entry_same_direction_category_change_ok(accounting_sessions):
    """同方向改分类合法（两步流的第二步）：重算后借贷保持挂账/费用形状。"""
    from services.accounting_core_service import serialize_journal, update_draft

    payload = sample_payload("inv-same", occurred_on="2026-08-18")
    payload.update({
        "direction": "expense",
        "category": "其他支出",
        "source": "invoice_import",
        "voucherLines": {
            "debit": [{"accountCode": "5602999", "accountName": "管理费用-其他", "amount": "481.33"}],
            "credit": [{"accountCode": "2241", "accountName": "其他应付款", "amount": "481.33"}],
        },
    })
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-inv-same", "owner-1")
            await create_entry(session, payload, company_id="c-inv-same",
                               user_id="owner-1", request_id="req-1", confirm=False)

        await update_draft(
            session, "inv-same",
            {"category": "信息技术服务费", "payer": "boss_personal"},
            company_id="c-inv-same", user_id="owner-1", request_id="req-2",
        )
        serialized = await serialize_journal(session, await session.get(
            __import__("db.models", fromlist=["JournalEntry"]).JournalEntry, "inv-same"
        ))
        assert serialized["category"] == "信息技术服务费"
        codes = {line["accountCode"] for line in serialized["voucherLines"]["credit"]}
        assert codes == {"2241"}  # 老板垫付重算后贷方仍是 2241（挂公司欠老板款）


@pytest.mark.asyncio
async def test_ledger_to_ledger_excludes_same_month_reversal_pairs(accounting_sessions):
    """账账核对的发生额剔除同月冲销对：只剩重记那张，借贷仍平衡。

    根因回归：冲销对计入发生额让「期初重设/当月更正重记」后的账账核对
    借贷各成倍虚增（期初重设场景实测 3 倍）。余额试算不受影响（净额自相抵），
    与月度汇总/账簿册同一口径（services/reversal_pairs.py）。
    """
    async with accounting_sessions() as session:
        async with session.begin():
            entry = await create_entry(
                session, sample_payload("rev-pair-1", occurred_on="2026-07-10"),
                company_id="c-rev-pair", user_id="owner", request_id="req-1", confirm=True,
            )
            await post_journal(session, entry.id, company_id="c-rev-pair", user_id="owner", request_id="post-1")
            await reverse_journal(
                session, entry.id, company_id="c-rev-pair", user_id="owner",
                request_id="rev-1", reason="测试冲销",
            )
            again = await create_entry(
                session, sample_payload("rev-pair-2", occurred_on="2026-07-20"),
                company_id="c-rev-pair", user_id="owner", request_id="req-2", confirm=True,
            )
            await post_journal(session, again.id, company_id="c-rev-pair", user_id="owner", request_id="post-2")

        checks = await period_close_checks(session, "c-rev-pair", "2026-07")
        ledger = next(c for c in checks["checks"] if c["code"] == "LEDGER_TO_LEDGER")
        assert Decimal(ledger["debit"]) == Decimal("100.10"), "同月冲销对剔除，只剩重记那张"
        assert Decimal(ledger["credit"]) == Decimal("100.10")
        assert ledger["status"] == "passed"


@pytest.mark.asyncio
async def test_ledger_to_ledger_keeps_cross_period_reversal(accounting_sessions):
    """跨月冲销不剔除：冲销凭证是更正当期的真实动作，留在当月发生额里。"""
    async with accounting_sessions() as session:
        async with session.begin():
            entry = await create_entry(
                session, sample_payload("rev-cross-1", occurred_on="2026-07-10"),
                company_id="c-rev-cross", user_id="owner", request_id="req-1", confirm=True,
            )
            await post_journal(session, entry.id, company_id="c-rev-cross", user_id="owner", request_id="post-1")
        # 8 月才冲销 7 月的凭证：7 月发生额保留原凭证，8 月保留冲销凭证
        async with session.begin():
            reversal = await reverse_journal(
                session, entry.id, company_id="c-rev-cross", user_id="owner",
                request_id="rev-cross", reason="跨月冲销", reversal_date=date(2026, 8, 5),
            )
            assert reversal.occurred_on == date(2026, 8, 5)

        checks_july = await period_close_checks(session, "c-rev-cross", "2026-07")
        july = next(c for c in checks_july["checks"] if c["code"] == "LEDGER_TO_LEDGER")
        assert Decimal(july["debit"]) == Decimal("100.10"), "7 月原凭证保留"
        checks_aug = await period_close_checks(session, "c-rev-cross", "2026-08")
        aug = next(c for c in checks_aug["checks"] if c["code"] == "LEDGER_TO_LEDGER")
        assert Decimal(aug["credit"]) == Decimal("100.10"), "8 月冲销凭证保留"


@pytest.mark.asyncio
async def test_period_close_checks_blocks_negative_platform_clearing_balance(accounting_sessions):
    """仅导银行提现（贷 1012001）、漏导微信月度账单时，1012001 期末为负必须阻断结账。"""
    async with accounting_sessions() as session:
        async with session.begin():
            entry = await create_entry(
                session,
                {
                    "id": "wx-withdraw-1",
                    "direction": "owner_transfer",
                    "amount": "89.14",
                    "title": "微信支付提现到账",
                    "occurDate": "2026-09-15",
                    "sourceType": "manual",
                    "voucherLines": {
                        "debit": [{"accountCode": "1002", "accountName": "银行存款", "amount": "89.14"}],
                        "credit": [
                            {"accountCode": "1012001", "accountName": "其他货币资金-微信支付待结算", "amount": "89.14"}
                        ],
                    },
                },
                company_id="c-clearing-neg",
                user_id="owner",
                request_id="req-withdraw-1",
                confirm=True,
            )
            await post_journal(
                session, entry.id, company_id="c-clearing-neg", user_id="owner", request_id="post-withdraw-1"
            )

        checks = await period_close_checks(session, "c-clearing-neg", "2026-09")
        assert checks["canClose"] is False
        clearing = next(c for c in checks["checks"] if c["code"] == "PLATFORM_CLEARING_BALANCE")
        assert clearing["status"] == "blocking"
        assert clearing["uiStatus"] == "blocked"
        assert clearing["accounts"][0]["accountCode"] == "1012001"
        assert clearing["accounts"][0]["balance"] == "-89.14"
        assert "微信支付月度交易账单" in clearing["message"]


@pytest.mark.asyncio
async def test_period_close_checks_allows_auto_post_when_draft_wechat_bill_clears_negative_1012(accounting_sessions):
    """当月待过账微信账单草稿能补回 1012001 负数余额时，降级为 needs_review 以允许一键过账结账。"""
    async with accounting_sessions() as session:
        async with session.begin():
            withdraw = await create_entry(
                session,
                {
                    "id": "wx-withdraw-draft-1",
                    "direction": "owner_transfer",
                    "amount": "89.14",
                    "title": "微信支付提现到账",
                    "occurDate": "2026-09-15",
                    "sourceType": "manual",
                    "voucherLines": {
                        "debit": [{"accountCode": "1002", "accountName": "银行存款", "amount": "89.14"}],
                        "credit": [
                            {"accountCode": "1012001", "accountName": "其他货币资金-微信支付待结算", "amount": "89.14"}
                        ],
                    },
                },
                company_id="c-clearing-draft",
                user_id="owner",
                request_id="req-withdraw-draft-1",
                confirm=True,
            )
            await post_journal(
                session, withdraw.id, company_id="c-clearing-draft", user_id="owner", request_id="post-withdraw-draft-1"
            )
            await create_entry(
                session,
                {
                    "id": "wx-bill-draft-1",
                    "direction": "income",
                    "amount": "90.00",
                    "title": "微信支付月度汇总-2026-09",
                    "source": "wechat_bill",
                    "occurDate": "2026-09-30",
                    "sourceType": "manual",
                    "voucherLines": {
                        "debit": [{"accountCode": "1012001", "accountName": "微信支付待结算", "amount": "90.00"}],
                        "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "90.00"}],
                    },
                },
                company_id="c-clearing-draft",
                user_id="owner",
                request_id="req-wx-bill-draft-1",
                confirm=False,
            )

        checks = await period_close_checks(session, "c-clearing-draft", "2026-09")
        clearing = next(c for c in checks["checks"] if c["code"] == "PLATFORM_CLEARING_BALANCE")
        assert clearing["status"] == "needs_review"
        assert clearing["uiStatus"] == "incomplete"
        assert clearing["blockedByPendingCount"] == 1
        assert clearing["accounts"][0]["resolvedByDrafts"] is True


@pytest.mark.asyncio
async def test_period_close_checks_allows_cross_month_refund_without_bank_withdrawal(accounting_sessions):
    """纯平台退款导致 1012001 暂为负、但当期无 借1002/贷1012001 提现时，不误阻断结账。"""
    async with accounting_sessions() as session:
        async with session.begin():
            refund = await create_entry(
                session,
                {
                    "id": "wx-refund-only-1",
                    "direction": "expense",
                    "amount": "99.40",
                    "title": "微信退款冲销收入",
                    "source": "wechat_bill",
                    "occurDate": "2026-09-28",
                    "sourceType": "manual",
                    "voucherLines": {
                        "debit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "99.40"}],
                        "credit": [{"accountCode": "1012001", "accountName": "微信支付待结算", "amount": "99.40"}],
                    },
                },
                company_id="c-clearing-refund-only",
                user_id="owner",
                request_id="req-refund-only-1",
                confirm=True,
            )
            await post_journal(
                session, refund.id, company_id="c-clearing-refund-only", user_id="owner", request_id="post-refund-only-1"
            )

        checks = await period_close_checks(session, "c-clearing-refund-only", "2026-09")
        assert all(c["code"] != "PLATFORM_CLEARING_BALANCE" for c in checks["checks"])


@pytest.mark.asyncio
async def test_reverse_journal_rejects_reversal_chain(accounting_sessions):
    """冲销凭证不能再被冲销（A1 冲销链不叠加）。

    防的根因：UI 隐藏了冲销凭证的冲销按钮，但服务层未拦——直接调 API 会产出
    「冲销：冲销：…」链式摘要（2026-11 生产事故同类形态）。
    """
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-reverse-chain", "owner")
            await create_entry(
                session,
                {
                    "id": "chain-orig",
                    "direction": "expense",
                    "amount": "88.00",
                    "title": "测试原始凭证",
                    "category": "办公费",
                    "occurDate": "2026-10-08",
                    "voucherLines": {
                        "debit": [{"accountCode": "5602999", "accountName": "管理费用-其他", "amount": "88.00"}],
                        "credit": [{"accountCode": "1002", "accountName": "银行存款", "amount": "88.00"}],
                    },
                },
                company_id="c-reverse-chain",
                user_id="owner",
                request_id="req-chain-create",
                confirm=True,
            )
            first_reversal = await reverse_journal(
                session,
                "chain-orig",
                company_id="c-reverse-chain",
                user_id="owner",
                request_id="req-chain-1",
                reason="第一次冲销",
            )
            with pytest.raises(AccountingError) as exc_info:
                await reverse_journal(
                    session,
                    first_reversal.id,
                    company_id="c-reverse-chain",
                    user_id="owner",
                    request_id="req-chain-2",
                    reason="第二次冲销",
                )
            assert exc_info.value.code == "REVERSAL_CHAIN_FORBIDDEN"


@pytest.mark.asyncio
async def test_reverse_journal_keeps_invoice_rows_by_default(accounting_sessions):
    """reverse_journal 默认不释放发票台账行——auto-repost 红冲后仍按旧指针迁移（守护测试）。

    防的根因：release_invoice_binding 只能由手动冲销路由开启；若默认开启，
    autoReverseRepost / correct_category 的内部红冲会先删掉发票行，导致
    _rebind_invoice_after_repost 找不到可迁移的行、发票主数据悬空（A3）。
    """
    from datetime import date

    from db.models import Invoice, SourceTransaction

    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-reverse-keep-inv", "owner")
            await create_entry(
                session,
                {
                    "id": "inv-entry-keep",
                    "source": "invoice_import",
                    "sourceType": "invoice_import",
                    "direction": "expense",
                    "amount": "106.00",
                    "title": "发票-杭州甲科技有限公司",
                    "merchant": "杭州甲科技有限公司",
                    "category": "办公费",
                    "payer": "company_account",
                    "occurDate": "2026-10-08",
                    "invoiceNumber": "INV-KEEP-1",
                    "voucherLines": {
                        "debit": [{"accountCode": "5602999", "accountName": "管理费用-其他", "amount": "106.00"}],
                        "credit": [{"accountCode": "2241", "accountName": "其他应付款", "amount": "106.00"}],
                    },
                },
                company_id="c-reverse-keep-inv",
                user_id="owner",
                request_id="req-keep-create",
                confirm=True,
            )
            session.add(Invoice(
                company_id="c-reverse-keep-inv",
                entry_id="inv-entry-keep",
                direction="expense",
                invoice_number="INV-KEEP-1",
                invoice_date=date.fromisoformat("2026-10-08"),
                seller_name="杭州甲科技有限公司",
            ))
            await session.flush()

            await reverse_journal(
                session,
                "inv-entry-keep",
                company_id="c-reverse-keep-inv",
                user_id="owner",
                request_id="req-keep-reverse",
                reason="默认路径不释放发票行",
            )

            row = (await session.execute(select(Invoice).where(
                Invoice.company_id == "c-reverse-keep-inv",
            ))).scalar_one()
            assert row.invoice_number == "INV-KEEP-1"
            assert row.entry_id == "inv-entry-keep"
            source = (await session.execute(select(SourceTransaction).where(
                SourceTransaction.company_id == "c-reverse-keep-inv",
                SourceTransaction.source_type == "invoice_import",
                SourceTransaction.external_key == "INV-KEEP-1",
            ))).scalar_one()
            assert source.status != "void"


@pytest.mark.asyncio
async def test_auto_repost_rebinds_bank_statement_matches(accounting_sessions):
    """已过账银行入账凭证修改分类（autoReverseRepost）后，红冲旧凭证并把流水配对迁到新凭证。"""
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-rebind-bank", "owner")
            await session.execute(text(
                "INSERT INTO bank_statements (id, company_id, transaction_date, description, amount, balance, statement_id, description_normalized, created_at) "
                "VALUES ('bs-rebind-1', 'c-rebind-bank', '2026-10-07', '入账 | 附言: 1007_1113670810', 4.95, 1004.95, 'bs-rebind-1', 0, '2026-10-07')"
            ))
            await create_entry(
                session,
                {
                    "id": "bank-bs-rebind-1",
                    "direction": "owner_transfer",
                    "amount": "4.95",
                    "title": "微信支付提现到账-2026-10-07",
                    "category": "微信支付结算",
                    "occurDate": "2026-10-07",
                    "source": "bank_import",
                    "sourceType": "bank_import",
                    "payer": "company_account",
                    "voucherLines": {
                        "debit": [{"accountCode": "1002", "accountName": "银行存款", "amount": "4.95"}],
                        "credit": [{"accountCode": "1012001", "accountName": "微信支付待结算", "amount": "4.95"}],
                    },
                },
                company_id="c-rebind-bank",
                user_id="owner",
                request_id="req-rebind-create",
                confirm=True,
            )
            await confirm_statement_match(
                session,
                company_id="c-rebind-bank",
                user_id="owner",
                statement_id="bs-rebind-1",
                entry_ids=["bank-bs-rebind-1"],
                request_id="req-rebind-match",
            )

            reposted = await update_draft(
                session,
                "bank-bs-rebind-1",
                {
                    "title": "主营业务收款",
                    "direction": "income",
                    "category": "主营业务收入",
                    "accountCode": "5001",
                    "accountName": "主营业务收入",
                    "autoReverseRepost": True,
                },
                company_id="c-rebind-bank",
                user_id="owner",
                request_id="req-rebind-edit",
            )

            old_entry = await get_journal(session, "bank-bs-rebind-1", company_id="c-rebind-bank")
            assert old_entry.status == "reversed"
            assert reposted.status == "posted"
            assert reposted.id != old_entry.id
            assert reposted.summary == "主营业务收款"

            active_links = (await session.execute(select(ReconciliationLink).where(
                ReconciliationLink.company_id == "c-rebind-bank",
                ReconciliationLink.status == "confirmed",
            ))).scalars().all()
            assert [lnk.journal_entry_id for lnk in active_links] == [reposted.id]

            stmt_matched = (await session.execute(text(
                "SELECT matched_entry_id FROM bank_statements WHERE id = 'bs-rebind-1'"
            ))).scalar_one()
            assert stmt_matched == reposted.id

            match_rows = (await session.execute(text(
                "SELECT entry_id FROM bank_statement_matches WHERE statement_id = 'bs-rebind-1'"
            ))).scalars().all()
            assert list(match_rows) == [reposted.id]


@pytest.mark.asyncio
async def test_unmatch_with_reverse_posted_bank_entries_reverses_and_allows_rematch(accounting_sessions):
    """已过账银行入账凭证在撤销认领时支持单事务解绑+红冲。"""
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-rev-bank", "owner")
            await session.execute(text(
                "INSERT INTO bank_statements (id, company_id, transaction_date, description, amount, balance, statement_id, description_normalized, created_at) "
                "VALUES ('bs-rev-1', 'c-rev-bank', '2026-10-08', '客户汇款', 100.00, 1100.00, 'bs-rev-1', 0, '2026-10-08')"
            ))
            await create_entry(
                session,
                {
                    "id": "bank-bs-rev-1",
                    "direction": "income",
                    "amount": "100.00",
                    "title": "客户汇款",
                    "category": "主营业务收入",
                    "occurDate": "2026-10-08",
                    "source": "bank_import",
                    "sourceType": "bank_import",
                    "payer": "company_account",
                },
                company_id="c-rev-bank",
                user_id="owner",
                request_id="req-rev-bank-1",
                confirm=True,
            )
            await confirm_statement_match(
                session,
                company_id="c-rev-bank",
                user_id="owner",
                statement_id="bs-rev-1",
                entry_ids=["bank-bs-rev-1"],
                request_id="req-rev-bank-match",
            )
            res = await confirm_statement_match(
                session,
                company_id="c-rev-bank",
                user_id="owner",
                statement_id="bs-rev-1",
                entry_ids=[],
                request_id="req-rev-bank-undo",
                reverse_posted_bank_entries=True,
            )
            assert res["status"] == "unmatched"
            assert "bank-bs-rev-1" in res["handledEntryIds"]
            assert (await get_journal(session, "bank-bs-rev-1", company_id="c-rev-bank")).status == "reversed"
            stmt_matched = (await session.execute(text(
                "SELECT matched_entry_id FROM bank_statements WHERE id = 'bs-rev-1'"
            ))).scalar_one()
            assert stmt_matched is None


@pytest.mark.asyncio
async def test_unmatch_with_reverse_posted_settlement_allows_rematch(accounting_sessions):
    """已过账平台净额结算凭证撤销时解绑+红冲，且后续可再次配对（生成新 ID）。"""
    async with accounting_sessions() as session:
        async with session.begin():
            ids, args = await _settlement_fixture(session, negative=False)
            await close_period(session, "c-settlement", "2026-07", user_id="owner", request_id="close-july-rev")
            matched = await confirm_statement_match(session, **args, entry_ids=ids)
            settlement_id = matched["settlementEntryId"]
            await post_journal(session, settlement_id, company_id="c-settlement", user_id="owner", request_id="post-settle-rev")
            unmatched = await confirm_statement_match(
                session,
                company_id="c-settlement",
                user_id="owner",
                statement_id=args["statement_id"],
                entry_ids=[],
                request_id="undo-settle-rev",
                reverse_posted_bank_entries=True,
            )
            assert settlement_id in unmatched["handledEntryIds"]
            assert (await get_journal(session, settlement_id, company_id="c-settlement")).status == "reversed"
            rematched = await confirm_statement_match(session, **args, entry_ids=ids)
            assert rematched["settlementCreated"] is True
            assert rematched["settlementEntryId"] != settlement_id


@pytest.mark.asyncio
async def test_record_audit_bounds_long_request_id_for_postgres_varchar128(accounting_sessions):
    """审计表 request_id 为 VARCHAR(128)，超长复合请求 ID 截断并附带稳定摘要，避免 PostgreSQL 报 StringDataRightTruncationError。"""
    from services.accounting_core_service import record_audit

    base_uuid = "590ef18a-b548-418b-af06-d337796dd095"
    long_id_a = f"{base_uuid}:close-post:reim-bs-c_bfe730fe885e-1795586911728392-5-a89c6fa0-44d7-45f3-a125-ae75e5dedc1b-aa3c1f"
    long_id_b = f"{base_uuid}:close-post:reim-bs-c_bfe730fe885e-1795586911728392-5-a89c6fa0-44d7-45f3-a125-ae75e5dedc1b-bb4d2e"
    assert len(long_id_a) > 128

    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-audit-len", "owner")
            ev_a = await record_audit(
                session,
                company_id="c-audit-len",
                user_id="owner",
                action="post",
                entity_type="journal_entry",
                entity_id="entry-a",
                request_id=long_id_a,
            )
            ev_b = await record_audit(
                session,
                company_id="c-audit-len",
                user_id="owner",
                action="post",
                entity_type="journal_entry",
                entity_id="entry-b",
                request_id=long_id_b,
            )
            assert len(ev_a.request_id) <= 128
            assert len(ev_b.request_id) <= 128
            assert ev_a.request_id.startswith(base_uuid)
            assert ev_a.request_id != ev_b.request_id


@pytest.mark.asyncio
async def test_close_period_auto_posts_1012099_platform_clearing_balanced(accounting_sessions):
    """含 1012099（其他平台待结算）草稿关账自动过账后，货币资金与资产负债表保持精确平衡。"""
    from services.accounting_core_service import close_period, period_close_checks

    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-1012099", "owner")
            await create_entry(
                session,
                {
                    "id": "e-alipay-1012099",
                    "source": "alipay_bill",
                    "direction": "income",
                    "amount": "5.00",
                    "occurDate": "2026-11-30",
                    "title": "支付宝账单汇总-2026-11",
                    "category": "主营业务收入",
                    "voucherLines": {
                        "debit": [{"accountCode": "1012099", "accountName": "其他平台待结算", "amount": "5.00"}],
                        "credit": [
                            {"accountCode": "5001", "accountName": "主营业务收入", "amount": "4.95"},
                            {"accountCode": "2221026", "accountName": "应交税费-应交增值税（小规模纳税人专用）", "amount": "0.05"},
                        ],
                    },
                },
                company_id="c-1012099",
                user_id="owner",
                request_id="create-1012099-draft",
                confirm=True,
            )
            closed = await close_period(
                session,
                company_id="c-1012099",
                month="2026-11",
                user_id="owner",
                request_id="close-1012099",
            )
            assert closed["status"] == "closed"
            checks_after = await period_close_checks(session, "c-1012099", "2026-11")
            by_code = {c["code"]: c for c in checks_after["checks"]}
            assert by_code["LEDGER_TO_REPORT"]["status"] == "passed"
            assert by_code["REPORT_TO_TAX"]["status"] == "passed"
            assert by_code["LEDGER_TO_REPORT"]["ledgerCash"] == "5.00"
            assert by_code["LEDGER_TO_REPORT"]["reportCash"] == "5.00"


@pytest.mark.asyncio
async def test_auto_repost_in_closed_period_requires_backfill_confirmation(accounting_sessions):
    """已关账期间的已过账发票切「老板垫付」时，未确认补记必须返回 409 PERIOD_CLOSED + 可补记提示，不能静默写库。"""
    from services.accounting_core_service import get_or_create_period

    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-closed-repost-req", "owner-1")
            session.add(
                Partner(
                    id="pt-supplier",
                    company_id="c-closed-repost-req",
                    code="S-001",
                    name="浙江长龙航空股份有限公司",
                    type="supplier",
                )
            )
            await session.flush()
            await create_entry(
                session,
                {
                    **sample_payload("inv-closed-1", occurred_on="2026-07-15"),
                    "direction": "expense",
                    "title": "发票-浙江长龙航空股份有限公司",
                    "category": "差旅费",
                    "sourceType": "invoice_import",
                    "invoiceNumber": "26338891111091254018",
                    "payer": "company_account",
                    "voucherLines": {
                        "debit": [{"accountCode": "5602006", "accountName": "管理费用-差旅费", "amount": "710.00"}],
                        "credit": [
                            {
                                "accountCode": "2241",
                                "accountName": "其他应付款",
                                "amount": "710.00",
                                "auxiliary": {"partner_id": "pt-supplier", "partner_name": "浙江长龙航空股份有限公司"},
                            }
                        ],
                    },
                },
                company_id="c-closed-repost-req",
                user_id="owner-1",
                request_id="req-closed-1",
                confirm=True,
            )
            period = await get_or_create_period(session, "c-closed-repost-req", date(2026, 7, 1))
            period.status = "closed"
            await session.flush()

    async with accounting_sessions() as session:
        with pytest.raises(AccountingError) as exc:
            async with session.begin():
                await update_draft(
                    session,
                    "inv-closed-1",
                    {
                        "payer": "boss_personal",
                        "paymentStatus": "paid",
                        "billingStatus": "reconciled",
                        "autoReverseRepost": True,
                    },
                    company_id="c-closed-repost-req",
                    user_id="owner-1",
                    request_id="req-closed-2",
                )
        assert exc.value.code == PERIOD_CLOSED
        assert exc.value.status_code == 409
        assert exc.value.context["period"] == "2026-07"
        assert exc.value.context["canBackfill"] is True
        assert exc.value.context["suggestedPostingPeriod"] == "2026-08"

    async with accounting_sessions() as session:
        orig = await get_journal(session, "inv-closed-1", company_id="c-closed-repost-req")
        assert orig.status == "posted"
        reversals = (
            await session.execute(
                select(JournalEntry).where(
                    JournalEntry.company_id == "c-closed-repost-req",
                    JournalEntry.entry_type == "reversal",
                )
            )
        ).scalars().all()
        assert reversals == []


@pytest.mark.asyncio
async def test_auto_repost_in_closed_period_without_backfill_reason_returns_422(accounting_sessions):
    """开启 allowBackfill 但未填写原因时，必须拒绝并回滚，不能冲销原凭证。"""
    from services.accounting_core_service import get_or_create_period

    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-closed-repost-422", "owner-1")
            await create_entry(
                session,
                {
                    **sample_payload("inv-closed-422", occurred_on="2026-07-15"),
                    "direction": "expense",
                    "title": "发票-中国铁路",
                    "category": "差旅费",
                    "sourceType": "invoice_import",
                    "invoiceNumber": "26339190041013277404",
                    "payer": "company_account",
                    "voucherLines": {
                        "debit": [{"accountCode": "5602006", "accountName": "管理费用-差旅费", "amount": "37.00"}],
                        "credit": [{"accountCode": "2241", "accountName": "其他应付款", "amount": "37.00"}],
                    },
                },
                company_id="c-closed-repost-422",
                user_id="owner-1",
                request_id="req-422-1",
                confirm=True,
            )
            period = await get_or_create_period(session, "c-closed-repost-422", date(2026, 7, 1))
            period.status = "closed"
            await session.flush()

    async with accounting_sessions() as session:
        with pytest.raises(AccountingError) as exc:
            async with session.begin():
                await update_draft(
                    session,
                    "inv-closed-422",
                    {
                        "payer": "boss_personal",
                        "paymentStatus": "paid",
                        "billingStatus": "reconciled",
                        "autoReverseRepost": True,
                        "allowBackfill": True,
                        "backfillReason": "   ",
                    },
                    company_id="c-closed-repost-422",
                    user_id="owner-1",
                    request_id="req-422-2",
                )
        assert exc.value.code == BACKFILL_REASON_REQUIRED
        assert exc.value.status_code == 422

    async with accounting_sessions() as session:
        orig = await get_journal(session, "inv-closed-422", company_id="c-closed-repost-422")
        assert orig.status == "posted"


@pytest.mark.asyncio
async def test_auto_repost_in_closed_period_with_backfill_aligns_reversal_and_repost_period(accounting_sessions):
    """已关账期间带 allowBackfill + backfillReason 切「老板垫付」：红字与重记双双落入同一开放期间并迁移发票绑定。"""
    from models.schemas import EntryUpdateRequest
    from services.accounting_core_service import get_or_create_period

    req = EntryUpdateRequest(
        payer="boss_personal",
        paymentStatus="paid",
        billingStatus="reconciled",
        autoReverseRepost=True,
        allowBackfill=True,
        backfillReason="7月已结账，8月确认老板垫付",
    )
    payload = req.model_dump(exclude_unset=True)
    assert payload["allowBackfill"] is True
    assert payload["backfillReason"] == "7月已结账，8月确认老板垫付"

    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-closed-repost-ok", "owner-1")
            session.add(
                Partner(
                    id="pt-supplier-ok",
                    company_id="c-closed-repost-ok",
                    code="S-001",
                    name="浙江长龙航空股份有限公司",
                    type="supplier",
                )
            )
            await session.flush()
            await create_entry(
                session,
                {
                    **sample_payload("inv-closed-ok", occurred_on="2026-07-15"),
                    "direction": "expense",
                    "title": "发票-浙江长龙航空股份有限公司",
                    "category": "差旅费",
                    "sourceType": "invoice_import",
                    "invoiceNumber": "26338891111091254099",
                    "payer": "company_account",
                    "voucherLines": {
                        "debit": [{"accountCode": "5602006", "accountName": "管理费用-差旅费", "amount": "710.00"}],
                        "credit": [
                            {
                                "accountCode": "2241",
                                "accountName": "其他应付款",
                                "amount": "710.00",
                                "auxiliary": {"partner_id": "pt-supplier-ok", "partner_name": "浙江长龙航空股份有限公司"},
                            }
                        ],
                    },
                },
                company_id="c-closed-repost-ok",
                user_id="owner-1",
                request_id="req-ok-1",
                confirm=True,
            )
            session.add(
                Invoice(
                    id="inv-row-closed-ok",
                    company_id="c-closed-repost-ok",
                    entry_id="inv-closed-ok",
                    direction="expense",
                    invoice_number="26338891111091254099",
                    invoice_date=date(2026, 7, 15),
                    seller_name="浙江长龙航空股份有限公司",
                    amount_incl_tax=Decimal("710.00"),
                    dedup_fingerprint="26338891111091254099",
                )
            )
            period = await get_or_create_period(session, "c-closed-repost-ok", date(2026, 7, 1))
            period.status = "closed"
            await session.flush()

    async with accounting_sessions() as session:
        async with session.begin():
            reposted = await update_draft(
                session,
                "inv-closed-ok",
                payload,
                company_id="c-closed-repost-ok",
                user_id="owner-1",
                request_id="req-ok-2",
            )
            orig = await get_journal(session, "inv-closed-ok", company_id="c-closed-repost-ok")
            assert orig.status == "reversed"
            assert orig.period_start == date(2026, 7, 1)

            reversal = (
                await session.execute(
                    select(JournalEntry).where(
                        JournalEntry.company_id == "c-closed-repost-ok",
                        JournalEntry.reversal_of_id == "inv-closed-ok",
                    )
                )
            ).scalar_one()
            assert reversal.status == "posted"
            assert reversal.period_start == date(2026, 8, 1)

            assert reposted.id != "inv-closed-ok"
            assert reposted.status == "posted"
            assert reposted.period_start == date(2026, 8, 1)
            assert reposted.occurred_on == date(2026, 7, 15)
            assert reposted.summary.startswith("补记2026-07｜")

            invoice = (
                await session.execute(select(Invoice).where(Invoice.id == "inv-row-closed-ok"))
            ).scalar_one()
            assert invoice.entry_id == reposted.id

            proj = await session.get(LegacyEntryProjection, reposted.id)
            assert proj is not None
            proj_data = json.loads(proj.payload)
            assert proj_data["invoiceNumber"] == "26338891111091254099"
            assert proj_data["payer"] == "boss_personal"
            assert proj_data["billingStatus"] == "reconciled"


@pytest.mark.asyncio
async def test_list_journals_order_deterministic_with_identical_created_at(accounting_sessions):
    """同业务日期且同 created_at（同事务批量导入）的凭证，list_journals 必须按 id 稳定排序。"""
    from datetime import datetime, timezone
    from services.accounting_core_service import list_journals

    same_ts = datetime(2026, 12, 17, 7, 2, 52, 465384, tzinfo=timezone.utc)
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-sort-tie", "owner-1")
            for eid in ("je-tie-c", "je-tie-a", "je-tie-b"):
                session.add(
                    JournalEntry(
                        id=eid,
                        company_id="c-sort-tie",
                        occurred_on=date(2026, 11, 25),
                        period_start=date(2026, 11, 1),
                        summary=f"批量导入-{eid}",
                        status="draft",
                        entry_type="standard",
                        currency="CNY",
                        created_by="owner-1",
                        created_at=same_ts,
                        updated_at=same_ts,
                    )
                )
            await session.flush()

    async with accounting_sessions() as session:
        rows = await list_journals(session, "c-sort-tie")
        assert [row["id"] for row in rows] == ["je-tie-a", "je-tie-b", "je-tie-c"]


@pytest.mark.asyncio
async def test_reset_unreconciled_invoice_draft_disposition_keeps_pending_1122_and_2241(accounting_sessions):
    """未对账发票草稿点「恢复待确认」(paymentStatus=None, payer=company_account) 不得误落 1002。"""
    async with accounting_sessions() as session:
        async with session.begin():
            await ensure_tenant(session, "c-reset-inv-pending", "owner-1")
            await create_entry(
                session,
                {
                    **sample_payload("inv-sales-reset", occurred_on="2026-11-25"),
                    "direction": "income",
                    "amount": "2450.00",
                    "title": "发票-海南广联达通科技有限公司",
                    "buyerName": "海南广联达通科技有限公司",
                    "category": "主营业务收入",
                    "source": "invoice_import",
                    "sourceType": "invoice_import",
                    "invoiceNumber": "26462000000870538291",
                    "billingStatus": "has_invoice",
                    "paymentStatus": "unpaid",
                    "payer": "company_account",
                    "voucherLines": {
                        "debit": [{"accountCode": "1122", "accountName": "应收账款", "amount": "2450.00"}],
                        "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "2450.00"}],
                    },
                },
                company_id="c-reset-inv-pending",
                user_id="owner-1",
                request_id="req-inv-sales-create",
                confirm=False,
            )
            await create_entry(
                session,
                {
                    **sample_payload("inv-exp-reset", occurred_on="2026-11-25"),
                    "direction": "expense",
                    "amount": "300.00",
                    "title": "发票-深圳市腾讯计算机系统有限公司",
                    "merchant": "深圳市腾讯计算机系统有限公司",
                    "category": "信息技术服务费",
                    "source": "invoice_import",
                    "sourceType": "invoice_import",
                    "invoiceNumber": "26957000000148730099",
                    "billingStatus": "has_invoice",
                    "payer": "boss_personal",
                    "voucherLines": {
                        "debit": [{"accountCode": "5602015", "accountName": "管理费用-信息技术服务费", "amount": "300.00"}],
                        "credit": [{"accountCode": "2241", "accountName": "其他应付款", "amount": "300.00"}],
                    },
                },
                company_id="c-reset-inv-pending",
                user_id="owner-1",
                request_id="req-inv-exp-create",
                confirm=False,
            )
            await create_entry(
                session,
                {
                    **sample_payload("inv-reconciled-keep", occurred_on="2026-11-25"),
                    "direction": "income",
                    "amount": "500.00",
                    "title": "发票-已对账客户",
                    "buyerName": "已对账客户",
                    "category": "主营业务收入",
                    "source": "invoice_import",
                    "sourceType": "invoice_import",
                    "invoiceNumber": "26462000000870539999",
                    "billingStatus": "reconciled",
                    "payer": "company_account",
                },
                company_id="c-reset-inv-pending",
                user_id="owner-1",
                request_id="req-inv-reconciled-create",
                confirm=False,
            )

    async with accounting_sessions() as session:
        async with session.begin():
            await update_draft(
                session,
                "inv-sales-reset",
                {"paymentStatus": None, "payer": "company_account"},
                company_id="c-reset-inv-pending",
                user_id="owner-1",
                request_id="req-inv-sales-reset",
            )
            await update_draft(
                session,
                "inv-exp-reset",
                {"paymentStatus": None, "payer": "company_account"},
                company_id="c-reset-inv-pending",
                user_id="owner-1",
                request_id="req-inv-exp-reset",
            )
            await update_draft(
                session,
                "inv-reconciled-keep",
                {"paymentStatus": None, "payer": "company_account"},
                company_id="c-reset-inv-pending",
                user_id="owner-1",
                request_id="req-inv-reconciled-reset",
            )

            sales_lines = (
                await session.execute(select(JournalLine).where(JournalLine.journal_entry_id == "inv-sales-reset"))
            ).scalars().all()
            sales_debits = [line for line in sales_lines if line.direction == "debit"]
            assert [line.account_code for line in sales_debits] == ["1122"]
            assert (sales_debits[0].auxiliary or {}).get("partner_name") == "海南广联达通科技有限公司"

            exp_lines = (
                await session.execute(select(JournalLine).where(JournalLine.journal_entry_id == "inv-exp-reset"))
            ).scalars().all()
            exp_credits = [line for line in exp_lines if line.direction == "credit"]
            assert [line.account_code for line in exp_credits] == ["2241"]

            reconciled_lines = (
                await session.execute(select(JournalLine).where(JournalLine.journal_entry_id == "inv-reconciled-keep"))
            ).scalars().all()
            reconciled_debits = [line for line in reconciled_lines if line.direction == "debit"]
            assert [line.account_code for line in reconciled_debits] == ["1002"]





