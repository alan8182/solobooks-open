# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""期初建账前单据防重账闸门回归测试。"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select, text

from db.base import Base
import db.models  # noqa: F401
from db.models import (
    AccountingPeriod,
    AuthUser,
    ChartAccount,
    Company,
    CompanyMember,
    Invoice,
    JournalEntry,
    JournalLine,
    SourceTransaction,
)
from db.session import get_engine, session_scope
from services.accounting_core_service import ensure_tenant
from services.bank_service import ensure_bank_schema, import_statements_core
from services.invoice_service import import_invoices, parse_invoice_rows


async def _ensure_schema() -> None:
    from services.audit_service import _ensure_schema as audit_schema
    from services.salary_service import _ensure_db_ready as salary_ready
    from services.todo_service import _ensure_db_ready as todo_ready

    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await audit_schema()
    await ensure_bank_schema()
    await salary_ready()
    await todo_ready()


async def _seed_company(
    *,
    with_posted_opening: bool = True,
    opening_date: date = date(2026, 10, 1),
    close_opening_month: bool = False,
    start_date: str = "2026-01-01",
) -> tuple[str, str]:
    await _ensure_schema()
    suffix = uuid4().hex[:8]
    user_id = f"u-guard-{suffix}"
    company_id = f"c-guard-{suffix}"
    now = "2026-10-01T00:00:00+00:00"
    async with session_scope() as session:
        session.add(
            AuthUser(
                user_id=user_id,
                nickname="测试老板",
                current_company_id=company_id,
                last_login_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            Company(
                company_id=company_id,
                owner_user_id=user_id,
                payload={
                    "company_id": company_id,
                    "owner_user_id": user_id,
                    "name": f"期初闸门测试公司-{suffix}",
                    "type": "有限责任公司",
                    "taxpayerType": "小规模纳税人",
                    "taxId": "91330100MA2GUARD01",
                    "startDate": start_date,
                    "onboardingType": "migration" if with_posted_opening else "new",
                    "created_at": now,
                    "updated_at": now,
                },
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            CompanyMember(
                company_id=company_id,
                user_id=user_id,
                role="owner",
                status="active",
            )
        )
        await session.flush()
        await ensure_tenant(session, company_id, user_id)

        if with_posted_opening:
            accts = {
                a.code: a
                for a in (
                    await session.execute(
                        select(ChartAccount).where(
                            ChartAccount.company_id == company_id,
                            ChartAccount.code.in_(("1002", "3001", "5001")),
                        )
                    )
                ).scalars().all()
            }
            # 损益累计过渡凭证在 09-30，资产负债期初主凭证在 10-01：cutoff 必须取 10-01
            ytd_id = f"opening-{company_id}-2026-ytd"
            session.add(
                JournalEntry(
                    id=ytd_id,
                    company_id=company_id,
                    occurred_on=date(2026, 9, 30),
                    period_start=date(2026, 9, 1),
                    summary="2026 年 1-9 月损益累计发生额",
                    status="posted",
                    entry_type="opening",
                    currency="CNY",
                    created_by=user_id,
                    posted_by=user_id,
                    posted_at=datetime(2026, 10, 1, 0, 0, tzinfo=timezone.utc),
                )
            )
            session.add_all(
                [
                    JournalLine(
                        id=f"jl-{ytd_id}-1",
                        journal_entry_id=ytd_id,
                        company_id=company_id,
                        line_no=1,
                        account_id=accts["5001"].id,
                        account_code="5001",
                        account_name=accts["5001"].name,
                        direction="debit",
                        amount=Decimal("50000.00"),
                    ),
                    JournalLine(
                        id=f"jl-{ytd_id}-2",
                        journal_entry_id=ytd_id,
                        company_id=company_id,
                        line_no=2,
                        account_id=accts["5001"].id,
                        account_code="5001",
                        account_name=accts["5001"].name,
                        direction="credit",
                        amount=Decimal("50000.00"),
                    ),
                ]
            )
            open_id = f"opening-{company_id}-2026"
            session.add(
                JournalEntry(
                    id=open_id,
                    company_id=company_id,
                    occurred_on=opening_date,
                    period_start=date(opening_date.year, opening_date.month, 1),
                    summary="2026 年 10 月期初余额",
                    status="posted",
                    entry_type="opening",
                    currency="CNY",
                    created_by=user_id,
                    posted_by=user_id,
                    posted_at=datetime(2026, 10, 1, 0, 0, tzinfo=timezone.utc),
                )
            )
            session.add_all(
                [
                    JournalLine(
                        id=f"jl-{open_id}-1",
                        journal_entry_id=open_id,
                        company_id=company_id,
                        line_no=1,
                        account_id=accts["1002"].id,
                        account_code="1002",
                        account_name=accts["1002"].name,
                        direction="debit",
                        amount=Decimal("10000.00"),
                    ),
                    JournalLine(
                        id=f"jl-{open_id}-2",
                        journal_entry_id=open_id,
                        company_id=company_id,
                        line_no=2,
                        account_id=accts["3001"].id,
                        account_code="3001",
                        account_name=accts["3001"].name,
                        direction="credit",
                        amount=Decimal("10000.00"),
                    ),
                ]
            )
            if close_opening_month:
                session.add(
                    AccountingPeriod(
                        id=f"ap-{company_id}-202610",
                        company_id=company_id,
                        period_start=date(opening_date.year, opening_date.month, 1),
                        status="closed",
                        closed_by=user_id,
                        closed_at=datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc),
                    )
                )
    return user_id, company_id


@pytest.mark.asyncio
async def test_invoice_parse_and_import_skips_pre_opening_by_default():
    user_id, company_id = await _seed_company(with_posted_opening=True)
    rows = [
        {
            "invoice_number": "INV-PRE-0815",
            "invoice_date": "2026-08-15",
            "seller_name": "老供应商科技",
            "amount": 500,
            "direction": "expense",
            "category": "办公费",
        },
        {
            "invoice_number": "INV-CUR-1012",
            "invoice_date": "2026-10-12",
            "seller_name": "当期云服务",
            "amount": 800,
            "direction": "expense",
            "category": "信息技术服务费",
        },
    ]

    parsed = await parse_invoice_rows(rows, company_id=company_id)
    assert parsed["opening_date"] == "2026-10-01"
    assert parsed["backfill_date"] == "2026-10-01"
    assert parsed["pre_opening_count"] == 1
    assert "2026-10-01" in parsed["pre_opening_hint"]
    by_num = {r["invoice_number"]: r for r in parsed["valid"]}
    assert by_num["INV-PRE-0815"]["is_pre_opening"] is True
    assert by_num["INV-CUR-1012"]["is_pre_opening"] is False

    # 即使调用方直接打 /import，未带补记标志的期初前发票也会被服务端兜底跳过
    res = await import_invoices(company_id, user_id, rows, classify=False)
    assert res["imported"] == 1
    assert res["skipped_pre_opening"] == 1
    assert res["ignored_duplicates"] == 0

    async with session_scope() as session:
        invs = (
            await session.execute(select(Invoice).where(Invoice.company_id == company_id))
        ).scalars().all()
        assert [inv.invoice_number for inv in invs] == ["INV-CUR-1012"]


@pytest.mark.asyncio
async def test_invoice_import_backfill_prior_period_preserves_invoice_date_and_posts_to_open_period():
    user_id, company_id = await _seed_company(
        with_posted_opening=True,
        opening_date=date(2026, 10, 1),
        close_opening_month=True,  # 2026-10 已关账，应顺延补记到 2026-11-01
    )
    rows = [
        {
            "invoice_number": "INV-LATE-0920",
            "invoice_date": "2026-09-20",
            "seller_name": "上月漏记餐饮",
            "amount": 320,
            "direction": "expense",
            "category": "业务招待费",
            "backfillPriorPeriod": True,
        }
    ]

    parsed = await parse_invoice_rows(rows, company_id=company_id)
    assert parsed["backfill_date"] == "2026-11-01"

    res = await import_invoices(company_id, user_id, rows, classify=False)
    assert res["imported"] == 1
    assert res["skipped_pre_opening"] == 0
    assert res["backfilled_prior_period"] == 1
    assert res["backfill_date"] == "2026-11-01"

    async with session_scope() as session:
        entry = (
            await session.execute(
                select(JournalEntry).where(
                    JournalEntry.company_id == company_id,
                    JournalEntry.entry_type == "standard",
                )
            )
        ).scalar_one()
        assert entry.occurred_on == date(2026, 11, 1)
        assert entry.period_start == date(2026, 11, 1)
        assert entry.summary.startswith("[补记前期未入账]")

        inv = (
            await session.execute(select(Invoice).where(Invoice.company_id == company_id))
        ).scalar_one()
        # A1：单据原始开票日期绝不被篡改
        assert inv.invoice_date == date(2026, 9, 20)
        assert inv.entry_id == entry.id

    # 再次提交相同发票应识别为重复，不再二次补记
    dup_parsed = await parse_invoice_rows(rows, company_id=company_id)
    assert dup_parsed["valid"][0]["is_duplicate"] is True


@pytest.mark.asyncio
async def test_bank_import_hard_skips_pre_opening_rows():
    user_id, company_id = await _seed_company(
        with_posted_opening=True,
        opening_date=date(2026, 10, 1),
    )
    bank_rows = [
        {
            "transaction_date": "2026-09-25",
            "description": "9月历史手续费",
            "amount": "-10.00",
            "balance": "9990.00",
        },
        {
            "transaction_date": "2026-10-05",
            "description": "10月客户回款",
            "amount": "2000.00",
            "balance": "12000.00",
        },
    ]

    async with session_scope() as session:
        res = await import_statements_core(
            session,
            company_id=company_id,
            user_id=user_id,
            rows=bank_rows,
            statement_id="bs-guard-test",
            request_id="req-guard-bank-1",
        )

    assert res["imported"] == 1
    assert res["skipped"] == 0
    assert res["skippedPreOpening"] == 1
    assert res["openingDate"] == "2026-10-01"
    assert len(res["skippedPreOpeningDetails"]) == 1
    assert res["skippedPreOpeningDetails"][0]["transactionDate"] == "2026-09-25"

    async with session_scope() as session:
        bs_rows = (
            await session.execute(
                text(
                    "SELECT transaction_date, description FROM bank_statements WHERE company_id = :cid"
                ),
                {"cid": company_id},
            )
        ).all()
        assert len(bs_rows) == 1
        assert str(bs_rows[0][0]).startswith("2026-10-05")

        st_rows = (
            await session.execute(
                select(SourceTransaction).where(SourceTransaction.company_id == company_id)
            )
        ).scalars().all()
        assert len(st_rows) == 1
        assert st_rows[0].occurred_on == date(2026, 10, 5)


@pytest.mark.asyncio
async def test_company_without_posted_opening_allows_all_dates():
    user_id, company_id = await _seed_company(
        with_posted_opening=False,
        start_date="2025-03-01",
    )
    inv_rows = [
        {
            "invoice_number": "INV-NEW-0317",
            "invoice_date": "2025-03-17",
            "seller_name": "早期咨询",
            "amount": 3600,
            "direction": "expense",
            "category": "咨询费",
        }
    ]
    parsed = await parse_invoice_rows(inv_rows, company_id=company_id)
    assert parsed["opening_date"] is None
    assert parsed["pre_opening_count"] == 0
    assert parsed["valid"][0]["is_pre_opening"] is False

    inv_res = await import_invoices(company_id, user_id, inv_rows, classify=False)
    assert inv_res["imported"] == 1
    assert inv_res["skipped_pre_opening"] == 0

    async with session_scope() as session:
        bank_res = await import_statements_core(
            session,
            company_id=company_id,
            user_id=user_id,
            rows=[
                {
                    "transaction_date": "2025-03-07",
                    "description": "股东实缴出资",
                    "amount": "50000.00",
                    "balance": "50000.00",
                }
            ],
            statement_id="bs-new-test",
            request_id="req-new-bank-1",
        )
    assert bank_res["imported"] == 1
    assert bank_res["skippedPreOpening"] == 0
    assert bank_res["openingDate"] is None
    assert bank_res["skippedBeforeStartDate"] == 0
    assert bank_res["bookStartDate"] == "2025-03-01"


@pytest.mark.asyncio
async def test_bank_import_skips_rows_before_book_start_date_without_opening():
    user_id, company_id = await _seed_company(
        with_posted_opening=False,
        start_date="2026-05-01",
    )
    bank_rows = [
        {
            "transaction_date": "2026-04-28",
            "description": "启用前历史手续费",
            "amount": "-15.00",
            "balance": "9985.00",
            "source_row_index": 0,
        },
        {
            "transaction_date": "2026-05-03",
            "description": "5月客户回款",
            "amount": "3000.00",
            "balance": "12985.00",
            "source_row_index": 1,
        },
    ]

    async with session_scope() as session:
        res = await import_statements_core(
            session,
            company_id=company_id,
            user_id=user_id,
            rows=bank_rows,
            statement_id="bs-start-date-guard",
            request_id="req-start-date-1",
            force_duplicates=True,
        )

    assert res["imported"] == 1
    assert res["skipped"] == 0
    assert res["skippedPreOpening"] == 0
    assert res["openingDate"] is None
    assert res["skippedBeforeStartDate"] == 1
    assert res["bookStartDate"] == "2026-05-01"
    assert len(res["skippedBeforeStartDateDetails"]) == 1
    detail = res["skippedBeforeStartDateDetails"][0]
    assert detail["transactionDate"] == "2026-04-28"
    assert detail["sourceRowIndex"] == 0
    assert "2026-05-01" in detail["reason"]

    async with session_scope() as session:
        bs_rows = (
            await session.execute(
                text(
                    "SELECT transaction_date, description FROM bank_statements WHERE company_id = :cid"
                ),
                {"cid": company_id},
            )
        ).all()
        assert len(bs_rows) == 1
        assert str(bs_rows[0][0]).startswith("2026-05-03")

        st_rows = (
            await session.execute(
                select(SourceTransaction).where(SourceTransaction.company_id == company_id)
            )
        ).scalars().all()
        assert len(st_rows) == 1
        assert st_rows[0].occurred_on == date(2026, 5, 3)


@pytest.mark.asyncio
async def test_bank_import_distinguishes_pre_opening_and_midmonth_start_date():
    user_id, company_id = await _seed_company(
        with_posted_opening=True,
        opening_date=date(2026, 5, 1),
        start_date="2026-05-15",
    )
    bank_rows = [
        {
            "transaction_date": "2026-04-25",
            "description": "4月期初前流水",
            "amount": "-20.00",
            "balance": "9980.00",
            "source_row_index": 0,
        },
        {
            "transaction_date": "2026-05-10",
            "description": "5月上旬启用前流水",
            "amount": "-50.00",
            "balance": "9930.00",
            "source_row_index": 1,
        },
        {
            "transaction_date": "2026-05-15",
            "description": "启用日当天收款",
            "amount": "1500.00",
            "balance": "11430.00",
            "source_row_index": 2,
        },
    ]

    async with session_scope() as session:
        res = await import_statements_core(
            session,
            company_id=company_id,
            user_id=user_id,
            rows=bank_rows,
            statement_id="bs-midmonth-start-guard",
            request_id="req-midmonth-1",
        )

    assert res["imported"] == 1
    assert res["skippedPreOpening"] == 1
    assert res["openingDate"] == "2026-05-01"
    assert [d["transactionDate"] for d in res["skippedPreOpeningDetails"]] == ["2026-04-25"]
    assert res["skippedBeforeStartDate"] == 1
    assert res["bookStartDate"] == "2026-05-15"
    assert [d["transactionDate"] for d in res["skippedBeforeStartDateDetails"]] == ["2026-05-10"]

    async with session_scope() as session:
        bs_rows = (
            await session.execute(
                text(
                    "SELECT transaction_date FROM bank_statements WHERE company_id = :cid"
                ),
                {"cid": company_id},
            )
        ).all()
        assert len(bs_rows) == 1
        assert str(bs_rows[0][0]).startswith("2026-05-15")


@pytest.mark.asyncio
async def test_bank_import_allows_all_dates_when_no_start_date_and_no_opening():
    user_id, company_id = await _seed_company(
        with_posted_opening=False,
        start_date="",
    )
    async with session_scope() as session:
        res = await import_statements_core(
            session,
            company_id=company_id,
            user_id=user_id,
            rows=[
                {
                    "transaction_date": "2024-01-10",
                    "description": "早期未设启用日期流水",
                    "amount": "1000.00",
                    "balance": "1000.00",
                }
            ],
            statement_id="bs-no-start-date",
            request_id="req-no-start-1",
        )

    assert res["imported"] == 1
    assert res["skippedPreOpening"] == 0
    assert res["skippedBeforeStartDate"] == 0
    assert res["bookStartDate"] is None


@pytest.mark.asyncio
async def test_invoice_parse_and_import_skips_before_book_start_date_without_opening():
    user_id, company_id = await _seed_company(
        with_posted_opening=False,
        start_date="2026-10-01",
    )
    rows = [
        {
            "invoice_number": "INV-INCOME-0315",
            "invoice_date": "2026-03-15",
            "seller_name": "测试公司",
            "buyer_name": "老客户A",
            "amount": 10100,
            "tax_amount": 100,
            "direction": "income",
            "category": "主营业务收入",
        },
        {
            "invoice_number": "INV-EXP-0820",
            "invoice_date": "2026-08-20",
            "seller_name": "老供应商B",
            "buyer_name": "测试公司",
            "amount": 600,
            "tax_amount": 0,
            "direction": "expense",
            "category": "办公费",
        },
        {
            "invoice_number": "INV-CUR-1008",
            "invoice_date": "2026-10-08",
            "seller_name": "当期供应商C",
            "buyer_name": "测试公司",
            "amount": 900,
            "tax_amount": 0,
            "direction": "expense",
            "category": "信息技术服务费",
        },
    ]

    parsed = await parse_invoice_rows(rows, company_id=company_id)
    assert parsed["opening_date"] is None
    assert parsed["book_start_date"] == "2026-10-01"
    assert parsed["cutoff_date"] == "2026-10-01"
    assert parsed["cutoff_kind"] == "start_date"
    assert parsed["backfill_date"] == "2026-10-01"
    assert parsed["pre_opening_count"] == 2
    assert "2026-10-01" in parsed["pre_opening_hint"]
    assert parsed["pre_opening_summary"] == {
        "count": 2,
        "months": ["2026-03", "2026-08"],
        "incomeCount": 1,
        "incomeAmount": "10100.00",
        "incomeExclTax": "10000.00",
        "expenseCount": 1,
        "expenseAmount": "600.00",
    }

    by_num = {r["invoice_number"]: r for r in parsed["valid"]}
    assert by_num["INV-INCOME-0315"]["is_pre_opening"] is True
    assert by_num["INV-INCOME-0315"]["pre_opening_reason"] == "before_start_date"
    assert by_num["INV-EXP-0820"]["is_pre_opening"] is True
    assert by_num["INV-EXP-0820"]["pre_opening_reason"] == "before_start_date"
    assert by_num["INV-CUR-1008"]["is_pre_opening"] is False
    assert by_num["INV-CUR-1008"]["pre_opening_reason"] is None

    # 直接调用 import_invoices 时，1-9 月被干净跳过（不会在凭证层报 422），10 月正常入账
    res = await import_invoices(company_id, user_id, rows, classify=False)
    assert res["imported"] == 1
    assert res["skipped_pre_opening"] == 2
    assert res["book_start_date"] == "2026-10-01"
    assert res["cutoff_date"] == "2026-10-01"
    assert res["cutoff_kind"] == "start_date"
    assert res["pre_opening_summary"] == parsed["pre_opening_summary"]

    async with session_scope() as session:
        invs = (
            await session.execute(select(Invoice).where(Invoice.company_id == company_id))
        ).scalars().all()
        assert [inv.invoice_number for inv in invs] == ["INV-CUR-1008"]

    # 显式勾选补记当期后，早于启用日的历史发票可正常补记到 2026-10-01 且保留原开票日期
    backfill_res = await import_invoices(
        company_id,
        user_id,
        [{**rows[1], "backfillPriorPeriod": True}],
        classify=False,
    )
    assert backfill_res["imported"] == 1
    assert backfill_res["skipped_pre_opening"] == 0
    assert backfill_res["backfilled_prior_period"] == 1
    assert backfill_res["pre_opening_summary"]["count"] == 0

    async with session_scope() as session:
        inv = (
            await session.execute(
                select(Invoice).where(
                    Invoice.company_id == company_id,
                    Invoice.invoice_number == "INV-EXP-0820",
                )
            )
        ).scalar_one()
        assert inv.invoice_date == date(2026, 8, 20)
        entry = await session.get(JournalEntry, inv.entry_id)
        assert entry is not None
        assert entry.occurred_on == date(2026, 10, 1)


@pytest.mark.asyncio
async def test_invoice_parse_distinguishes_pre_opening_and_midmonth_start_date():
    user_id, company_id = await _seed_company(
        with_posted_opening=True,
        opening_date=date(2026, 5, 1),
        start_date="2026-05-15",
    )
    async with session_scope() as session:
        session.add(
            AccountingPeriod(
                id=f"ap-{company_id}-202605",
                company_id=company_id,
                period_start=date(2026, 5, 1),
                status="open",
            )
        )
    rows = [
        {
            "invoice_number": "INV-PRE-0425",
            "invoice_date": "2026-04-25",
            "seller_name": "期初前供应商",
            "amount": 200,
            "direction": "expense",
            "category": "办公费",
        },
        {
            "invoice_number": "INV-MID-0510",
            "invoice_date": "2026-05-10",
            "seller_name": "月中启用前供应商",
            "amount": 350,
            "direction": "expense",
            "category": "办公费",
            "backfillPriorPeriod": True,
        },
        {
            "invoice_number": "INV-OK-0520",
            "invoice_date": "2026-05-20",
            "seller_name": "启用后供应商",
            "amount": 500,
            "direction": "expense",
            "category": "办公费",
        },
    ]

    parsed = await parse_invoice_rows(rows, company_id=company_id)
    assert parsed["opening_date"] == "2026-05-01"
    assert parsed["book_start_date"] == "2026-05-15"
    assert parsed["cutoff_date"] == "2026-05-15"
    assert parsed["cutoff_kind"] == "both"
    assert parsed["backfill_date"] == "2026-05-15"

    by_num = {r["invoice_number"]: r for r in parsed["valid"]}
    assert by_num["INV-PRE-0425"]["pre_opening_reason"] == "pre_opening"
    assert by_num["INV-MID-0510"]["pre_opening_reason"] == "before_start_date"
    assert by_num["INV-OK-0520"]["is_pre_opening"] is False

    # INV-MID-0510 勾选补记后，应记入 2026-05-15 而不是 2026-05-01，确保不触发 ENTRY_BEFORE_START_DATE
    res = await import_invoices(company_id, user_id, rows, classify=False)
    assert res["imported"] == 2
    assert res["skipped_pre_opening"] == 1
    assert res["backfilled_prior_period"] == 1
    assert res["pre_opening_summary"]["count"] == 1
    assert res["pre_opening_summary"]["expenseAmount"] == "200.00"
