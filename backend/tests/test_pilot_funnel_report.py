# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""试点漏斗只读脚本的取数测试。

锁住三件事：

1. 漏斗时间点来自真实业务表（导入/过账/关账），不是人工填的；
2. 月结阻断原因从 period_close_runs.checks 正确归因；
3. 演示账套默认排除、渠道归因按手机号归一化匹配。
"""

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

import db.models  # noqa: F401
from db.base import Base
from db.models import (
    AccountingPeriod,
    AuthUser,
    ChartAccount,
    Company,
    Invoice,
    JournalEntry,
    JournalLine,
    LlmUsage,
    PeriodCloseRun,
    SourceTransaction,
)
from scripts.pilot_funnel_report import (
    collect_inspect,
    collect_report,
    load_attribution,
    load_exclude_phones,
    render_inspect_markdown,
    render_markdown,
)

USER_ID = "u-pilot-1"
COMPANY_ID = "c-pilot-1"
DEMO_COMPANY_ID = "c-pilot-demo"


@pytest.fixture
async def session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=True)
    async with factory() as db:
        yield db
    await engine.dispose()


async def _seed(session) -> None:
    session.add(
        AuthUser(
            user_id=USER_ID,
            phone="+86 138 0000 0001",
            nickname="老王",
            created_at="2026-11-01T00:00:00+00:00",
            last_login_at="2026-11-10T00:00:00+00:00",
        )
    )
    session.add(
        Company(
            company_id=COMPANY_ID,
            owner_user_id=USER_ID,
            payload={
                "name": "老王工作室",
                "startDate": "2026-11-01",
                "taxId": "91330100MA2TEST01X",
                "type": "个人独资企业",
                "taxpayerType": "small_scale",
            },
            created_at="2026-11-01T00:00:00+00:00",
        )
    )
    session.add(
        SourceTransaction(
            id="st-1",
            company_id=COMPANY_ID,
            source_type="bank",
            occurred_on=date(2026, 11, 2),
            description="客户回款",
            amount=Decimal("1000.00"),
            created_by=USER_ID,
            created_at=datetime(2026, 11, 2, 0, 0, tzinfo=timezone.utc),
        )
    )
    session.add(
        JournalEntry(
            id="je-1",
            company_id=COMPANY_ID,
            occurred_on=date(2026, 11, 2),
            period_start=date(2026, 11, 1),
            summary="客户回款",
            status="posted",
            entry_type="standard",
            currency="CNY",
            created_by=USER_ID,
            posted_at=datetime(2026, 11, 3, 0, 0, tzinfo=timezone.utc),
        )
    )
    session.add(
        AccountingPeriod(
            id="ap-1",
            company_id=COMPANY_ID,
            period_start=date(2026, 11, 1),
            status="closed",
            closed_by=USER_ID,
            closed_at=datetime(2026, 11, 5, 0, 0, tzinfo=timezone.utc),
        )
    )
    session.add(
        PeriodCloseRun(
            id="pcr-1",
            company_id=COMPANY_ID,
            period_start=date(2026, 11, 1),
            status="blocked",
            checks=[
                {"code": "BOOK_TO_ACTUAL", "name": "账实核对", "status": "blocking"},
                {"code": "LEDGER_TO_LEDGER", "name": "账账核对", "status": "passed"},
            ],
            snapshot={},
            snapshot_hash="hash-1",
            requested_by=USER_ID,
            created_at=datetime(2026, 11, 4, 0, 0, tzinfo=timezone.utc),
        )
    )
    session.add(
        LlmUsage(
            user_id=USER_ID,
            company_id=COMPANY_ID,
            scene="copilot",
            model="test-model",
            total_tokens=120,
            status="ok",
        )
    )
    # 演示账套：即使有活动也必须被默认排除
    session.add(
        Company(
            company_id=DEMO_COMPANY_ID,
            owner_user_id=USER_ID,
            payload={"name": "演示账套", "isDemo": True},
            created_at="2026-11-02T00:00:00+00:00",
        )
    )
    await session.commit()


@pytest.mark.asyncio
async def test_funnel_reads_business_tables_and_blocked_checks(session):
    await _seed(session)

    report = await collect_report(
        session,
        attribution={
            "13800000001": {"channel": "OPC-A", "cohort": "2026-11", "batch": "B1"}
        },
    )

    assert report["households"] == 1  # 演示账套被排除
    assert report["imported"] == 1
    assert report["posted"] == 1
    assert report["closed"] == 1

    row = report["rows"][0]
    assert row["company_id"] == COMPANY_ID
    assert row["channel"] == "OPC-A"
    assert row["cohort"] == "2026-11"
    assert row["batch"] == "B1"
    assert row["first_import_at"] == "2026-11-02"
    assert row["first_posted_at"] == "2026-11-03"
    assert row["first_closed_at"] == "2026-11-05"
    assert row["close_attempts"] == 1
    assert row["close_blocked"] == 1
    assert "账实核对×1" in row["blocked_codes"]
    assert row["ai_calls"] == 1
    assert row["ai_tokens"] == 120
    assert "税种" in row["readiness_pending"]
    assert int(row["readiness"].split("/")[1]) >= 4

    # 注册基线 2026-11-01：导入 +1 天、过账 +2 天、关账 +4 天
    assert report["median_days"] == {"import": 1.0, "post": 2.0, "close": 4.0}
    assert report["blocked_top"] == [
        {"name": "账实核对", "count": 1, "companies": 1}
    ]
    assert ("税种", 1) in report["readiness_pending_top"]


@pytest.mark.asyncio
async def test_since_filter_excludes_older_households(session):
    await _seed(session)

    report = await collect_report(session, since="2026-11-02")

    assert report["households"] == 0
    assert report["rows"] == []


def test_load_attribution_normalizes_phone_and_headers(tmp_path):
    path = tmp_path / "channels.csv"
    path.write_text(
        "phone,channel,cohort,batch\n+86 138-0000-0001,OPC-A,2026-11,B1\n",
        encoding="utf-8-sig",
    )

    mapping = load_attribution(path)

    assert mapping["13800000001"] == {
        "channel": "OPC-A",
        "cohort": "2026-11",
        "batch": "B1",
    }


@pytest.mark.asyncio
async def test_exclude_phones_counts_orphan_users_and_masking(session, tmp_path):
    await _seed(session)
    # 外部用户 + 2 张草稿 + 1 张发票
    session.add(
        Invoice(
            id="inv-1",
            company_id=COMPANY_ID,
            direction="expense",
            invoice_number="0001",
            dedup_fingerprint="0001",
        )
    )
    session.add(
        JournalEntry(
            id="je-draft-1",
            company_id=COMPANY_ID,
            occurred_on=date(2026, 11, 6),
            period_start=date(2026, 11, 1),
            summary="草稿1",
            status="draft",
            entry_type="standard",
            currency="CNY",
            created_by=USER_ID,
        )
    )
    # 内部测试户（应被 exclude_phones 剔除）
    session.add(
        AuthUser(
            user_id="u-internal",
            phone="13900000099",
            nickname="内部测试",
            created_at="2026-11-02T00:00:00+00:00",
            last_login_at="2026-11-02T00:00:00+00:00",
        )
    )
    session.add(
        Company(
            company_id="c-internal",
            owner_user_id="u-internal",
            payload={"name": "内部测试公司", "taxpayerType": "小规模纳税人"},
            created_at="2026-11-02T00:00:00+00:00",
        )
    )
    # 已注册但未建账套外部用户
    session.add(
        AuthUser(
            user_id="u-orphan",
            phone="13712345678",
            nickname="潜在老板",
            created_at="2026-11-08T00:00:00+00:00",
            last_login_at="2026-11-08T00:00:00+00:00",
        )
    )
    await session.commit()

    excl_file = tmp_path / "internal.txt"
    excl_file.write_text("13900000099 # 内部\n", encoding="utf-8")
    excludes = load_exclude_phones(file_path=excl_file)

    report = await collect_report(session, exclude_phones=excludes)

    assert report["households"] == 1
    assert report["excluded_households"] == 1
    row = report["rows"][0]
    assert row["company_name"] == "老王工作室"
    assert row["tx_count"] == 1
    assert row["invoice_count"] == 1
    assert row["posted_entries"] == 1
    assert row["draft_entries"] == 1
    assert len(report["orphan_users"]) == 1
    assert report["orphan_users"][0]["nickname"] == "潜在老板"

    md = render_markdown(report, mask_phone=True)
    assert "138****0001" in md
    assert "137****5678" in md
    assert "13800000001" not in md
    assert "13900000099" not in md
    assert "潜在老板" in md


@pytest.mark.asyncio
async def test_inspect_detects_pre_opening_drafts_and_audit_signals(session):
    uid = "u-inspect"
    cid = "c-inspect"
    session.add(
        AuthUser(
            user_id=uid,
            phone="13611112222",
            nickname="张老板",
            created_at="2026-10-01T00:00:00+00:00",
            last_login_at="2026-12-08T00:00:00+00:00",
        )
    )
    session.add(
        Company(
            company_id=cid,
            owner_user_id=uid,
            payload={
                "companyName": "测试深度体检科技公司",
                "taxpayerType": "小规模纳税人",
                "onboardingType": "migration",
                "startDate": "2026-01-01",
            },
            created_at="2026-10-01T00:00:00+00:00",
        )
    )
    accounts = [
        ("acc-1001", "1001", "库存现金"),
        ("acc-1002", "1002", "银行存款"),
        ("acc-122102", "122102", "其他应收款-股东"),
        ("acc-222100105", "222100105", "应交增值税-销项税额"),
        ("acc-3001", "3001", "实收资本"),
        ("acc-5001", "5001", "主营业务收入"),
        ("acc-5602002", "5602002", "管理费用-业务招待费"),
    ]
    for acc_id, code, name in accounts:
        session.add(
            ChartAccount(
                id=acc_id,
                company_id=cid,
                code=code,
                name=name,
                created_at="2026-10-01T00:00:00+00:00",
                updated_at="2026-10-01T00:00:00+00:00",
            )
        )

    # 1-9 月损益累计（收入 200,000，业务招待费 10,000 -> 超 5‰ 上限 1,000）
    session.add(
        JournalEntry(
            id="je-ytd",
            company_id=cid,
            occurred_on=date(2026, 9, 30),
            period_start=date(2026, 9, 1),
            summary="2026 年 1-9 月损益累计发生额",
            status="posted",
            entry_type="opening",
            currency="CNY",
            created_by=uid,
            posted_at=datetime(2026, 10, 1, 0, 0, tzinfo=timezone.utc),
        )
    )
    ytd_lines = [
        ("jl-y1", 1, "acc-5001", "5001", "主营业务收入", "debit", Decimal("200000.00")),
        ("jl-y2", 2, "acc-5001", "5001", "主营业务收入", "credit", Decimal("200000.00")),
        ("jl-y3", 3, "acc-5602002", "5602002", "管理费用-业务招待费", "debit", Decimal("10000.00")),
        ("jl-y4", 4, "acc-5602002", "5602002", "管理费用-业务招待费", "credit", Decimal("10000.00")),
    ]
    for jid, lno, acc_id, code, name, direction, amt in ytd_lines:
        session.add(
            JournalLine(
                id=jid,
                journal_entry_id="je-ytd",
                company_id=cid,
                line_no=lno,
                account_id=acc_id,
                account_code=code,
                account_name=name,
                direction=direction,
                amount=amt,
            )
        )

    # 10 月期初余额（股东往来 200,000、库存现金 150,000、银行 10,000、实收资本 100,000、销项税 5,000）
    session.add(
        JournalEntry(
            id="je-open",
            company_id=cid,
            occurred_on=date(2026, 10, 1),
            period_start=date(2026, 10, 1),
            summary="2026 年 10 月期初余额",
            status="posted",
            entry_type="opening",
            currency="CNY",
            created_by=uid,
            posted_at=datetime(2026, 10, 1, 0, 0, tzinfo=timezone.utc),
        )
    )
    open_lines = [
        ("jl-o1", 1, "acc-1001", "1001", "库存现金", "debit", Decimal("150000.00")),
        ("jl-o2", 2, "acc-1002", "1002", "银行存款", "debit", Decimal("10000.00")),
        ("jl-o3", 3, "acc-122102", "122102", "其他应收款-股东", "debit", Decimal("200000.00")),
        ("jl-o4", 4, "acc-222100105", "222100105", "应交增值税-销项税额", "debit", Decimal("5000.00")),
        ("jl-o5", 5, "acc-3001", "3001", "实收资本", "credit", Decimal("365000.00")),
    ]
    for jid, lno, acc_id, code, name, direction, amt in open_lines:
        session.add(
            JournalLine(
                id=jid,
                journal_entry_id="je-open",
                company_id=cid,
                line_no=lno,
                account_id=acc_id,
                account_code=code,
                account_name=name,
                direction=direction,
                amount=amt,
            )
        )

    # 早于期初日期的草稿 + 期初后实收资本草稿
    session.add(
        JournalEntry(
            id="je-pre-1",
            company_id=cid,
            occurred_on=date(2026, 8, 15),
            period_start=date(2026, 8, 1),
            summary="8月老发票草稿",
            status="draft",
            entry_type="standard",
            currency="CNY",
            created_by=uid,
        )
    )
    session.add(
        JournalLine(
            id="jl-p1",
            journal_entry_id="je-pre-1",
            company_id=cid,
            line_no=1,
            account_id="acc-5602002",
            account_code="5602002",
            account_name="管理费用-业务招待费",
            direction="debit",
            amount=Decimal("500.00"),
        )
    )
    session.add(
        JournalLine(
            id="jl-p2",
            journal_entry_id="je-pre-1",
            company_id=cid,
            line_no=2,
            account_id="acc-1002",
            account_code="1002",
            account_name="银行存款",
            direction="credit",
            amount=Decimal("500.00"),
        )
    )
    session.add(
        JournalEntry(
            id="je-cap",
            company_id=cid,
            occurred_on=date(2026, 10, 10),
            period_start=date(2026, 10, 1),
            summary="股东增资款",
            status="draft",
            entry_type="standard",
            currency="CNY",
            created_by=uid,
        )
    )
    session.add(
        JournalLine(
            id="jl-c1",
            journal_entry_id="je-cap",
            company_id=cid,
            line_no=1,
            account_id="acc-1002",
            account_code="1002",
            account_name="银行存款",
            direction="debit",
            amount=Decimal("50000.00"),
        )
    )
    session.add(
        JournalLine(
            id="jl-c2",
            journal_entry_id="je-cap",
            company_id=cid,
            line_no=2,
            account_id="acc-3001",
            account_code="3001",
            account_name="实收资本",
            direction="credit",
            amount=Decimal("50000.00"),
        )
    )
    await session.commit()

    items = await collect_inspect(session, "深度体检科技")
    assert len(items) == 1
    codes = {sig["code"] for sig in items[0]["signals"]}
    assert {
        "PRE_OPENING_DRAFTS",
        "HIGH_SHAREHOLDER_RECEIVABLE",
        "HIGH_CASH_BALANCE",
        "ENTERTAINMENT_OVER_LIMIT",
        "PAID_IN_CAPITAL_STAMP_DUTY",
        "SMALL_SCALE_GENERAL_VAT_ACCOUNT",
    }.issubset(codes)

    md = render_inspect_markdown(items, mask_phone=True)
    assert "136****2222" in md
    assert "13611112222" not in md
    assert "PRE_OPENING_DRAFTS" in md
