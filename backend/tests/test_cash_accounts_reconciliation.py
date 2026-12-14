# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""多银行账户 + 企业支付宝（1012002）分户余额核对回归测试（Phase 1 + Phase 2）。"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
import json
import pytest
from sqlalchemy import select

from core.money import ZERO, money
from db.base import Base
from db.models import JournalEntry, JournalLine
from db.session import get_engine, session_scope
from services.accounting_core_service import (
    create_entry,
    ensure_tenant,
    issue_step_up_token,
    post_journal,
)
from services.alipay_bill_service import (
    parse_alipay_bill,
    upsert_platform_balance_snapshot,
)
from services.bank_account_service import create_bank_account
from services.bank_service import (
    confirm_suggestion_flow,
    ensure_bank_schema,
    get_difference_report,
    import_statements_core,
)
from services.cash_account_summary_service import get_cash_accounts_summary
from services.cash_forecast_service import calculate_cash_forecast
from services.database import get_conn
from services.ledger_book_service import build_ledger_book
from services.opening_balance_service import save_opening_balances


async def _ensure_schema(company_id: str, user_id: str = "u-cash-1") -> None:
    import db.models  # noqa: F401

    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await ensure_bank_schema()
    async with session_scope() as session:
        await ensure_tenant(session, company_id, user_id)


@pytest.mark.asyncio
async def test_multi_bank_auxiliary_posting_and_per_account_reconciliation():
    """两张银行卡确认入账后 1002 自动挂各自 bank_account_id，漏记卡 B 时差额精准定位到卡 B。"""
    cid = "test-comp-mb-aux-recon"
    uid = "u-mb-1"
    await _ensure_schema(cid, uid)

    acct_a = await create_bank_account(
        cid,
        name="招商银行基本户",
        bank_name="招商银行",
        account_no="755900001111",
        account_type="basic",
        opening_balance=Decimal("0.00"),
    )
    acct_b = await create_bank_account(
        cid,
        name="工商银行一般户",
        bank_name="工商银行",
        account_no="120200002222",
        account_type="general",
        opening_balance=Decimal("0.00"),
    )

    async with session_scope() as session:
        await import_statements_core(
            session,
            company_id=cid,
            user_id=uid,
            rows=[
                {
                    "date": "2026-10-05",
                    "description": "客户A货款",
                    "amount": Decimal("10000.00"),
                    "balance": Decimal("10000.00"),
                },
                {
                    "date": "2026-10-10",
                    "description": "云服务采购",
                    "amount": Decimal("-2000.00"),
                    "balance": Decimal("8000.00"),
                },
            ],
            statement_id="stmt-a",
            bank_account_id=acct_a["id"],
            request_id="req-imp-a",
        )
        await import_statements_core(
            session,
            company_id=cid,
            user_id=uid,
            rows=[
                {
                    "date": "2026-10-08",
                    "description": "客户B服务费",
                    "amount": Decimal("5000.00"),
                    "balance": Decimal("5000.00"),
                },
                {
                    "date": "2026-10-12",
                    "description": "办公用品",
                    "amount": Decimal("-500.00"),
                    "balance": Decimal("4500.00"),
                },
            ],
            statement_id="stmt-b",
            bank_account_id=acct_b["id"],
            request_id="req-imp-b",
        )

    conn = await get_conn()
    try:
        cur_a = await conn.execute(
            "SELECT * FROM bank_statements WHERE company_id = ? AND bank_account_id = ? ORDER BY transaction_date ASC",
            (cid, acct_a["id"]),
        )
        stmts_a = [dict(r) for r in await cur_a.fetchall()]
        cur_b = await conn.execute(
            "SELECT * FROM bank_statements WHERE company_id = ? AND bank_account_id = ? ORDER BY transaction_date ASC",
            (cid, acct_b["id"]),
        )
        stmts_b = [dict(r) for r in await cur_b.fetchall()]
    finally:
        await conn.close()

    from routers.bank import ConfirmSuggestionRequest

    async def _confirm_new(statement_id: str, category: str, direction: str, title: str, amount: Decimal, occur_date: str):
        req = ConfirmSuggestionRequest(
            statement_id=statement_id,
            type="new",
            new_entry={
                "title": title,
                "category": category,
                "direction": direction,
                "amount": float(amount),
                "occurDate": occur_date,
            },
            auto_post=True,
            rememberRule=False,
            skipDuplicateCheck=True,
        )

        async def _respond(payload):
            return payload

        async def _sync_core(statement, entry_ids):
            return None

        async with session_scope() as session:
            res = await confirm_suggestion_flow(
                req=req,
                session=session,
                company_id=cid,
                user_id=uid,
                request=None,
                respond=_respond,
                sync_core=_sync_core,
            )
            entry_id = res.get("entryId")
            if entry_id:
                j_row = await session.get(JournalEntry, entry_id)
                if j_row is not None and j_row.status in {"draft", "pending_review"}:
                    await post_journal(
                        session,
                        entry_id,
                        company_id=cid,
                        user_id=uid,
                        request_id=f"post-{entry_id}",
                    )
        return res

    # 卡 A 两笔全部确认入账；卡 B 只确认第一笔（故意漏记 -500）
    await _confirm_new(stmts_a[0]["id"], "主营业务收入", "income", "客户A货款", Decimal("10000.00"), "2026-10-05")
    await _confirm_new(stmts_a[1]["id"], "信息技术服务费", "expense", "云服务采购", Decimal("2000.00"), "2026-10-10")
    await _confirm_new(stmts_b[0]["id"], "主营业务收入", "income", "客户B服务费", Decimal("5000.00"), "2026-10-08")

    # 验证 1002 分录行确实挂上了各自 bank_account_id
    async with session_scope() as session:
        rows = (
            await session.execute(
                select(JournalLine).where(
                    JournalLine.company_id == cid,
                    JournalLine.account_code == "1002",
                )
            )
        ).scalars().all()
        assert len(rows) == 3
        by_ba = {(r.auxiliary or {}).get("bank_account_id") for r in rows}
        assert by_ba == {acct_a["id"], acct_b["id"]}

    diff = await get_difference_report(cid, "2026-10")
    recon = diff["balance_reconciliation"]
    assert recon["is_multi_account"] is True
    by_acct = {item["account_id"]: item for item in recon["accounts"]}

    # 卡 A 账银一致（8000 vs 8000）；卡 B 漏记 -500，差额精准定位在卡 B（4500 vs 5000 -> -500）
    assert by_acct[acct_a["id"]]["bank_closing_balance"] == Decimal("8000.00")
    assert by_acct[acct_a["id"]]["book_bank_balance"] == Decimal("8000.00")
    assert by_acct[acct_a["id"]]["book_difference"] == ZERO

    assert by_acct[acct_b["id"]]["bank_closing_balance"] == Decimal("4500.00")
    assert by_acct[acct_b["id"]]["book_bank_balance"] == Decimal("5000.00")
    assert by_acct[acct_b["id"]]["book_difference"] == Decimal("-500.00")


@pytest.mark.asyncio
async def test_opening_balance_auto_splits_1002_by_bank_accounts():
    """期中建账传入多银行卡余额时，1002 期初分录自动拆分为各自带 bank_account_id 的多行。"""
    cid = "test-comp-open-split-1002"
    uid = "u-open-1"
    await _ensure_schema(cid, uid)

    ba1 = await create_bank_account(
        cid, name="招行基本户", account_type="basic", opening_balance=Decimal("60000.00")
    )
    ba2 = await create_bank_account(
        cid, name="工行一般户", account_type="general", opening_balance=Decimal("40000.00")
    )

    async with session_scope() as session:
        token = await issue_step_up_token(session, company_id=cid, user_id=uid, action="adjust_opening_balance")
        entry = await save_opening_balances(
            cid,
            2026,
            [
                {"account_code": "1002", "account_name": "银行存款", "debit_balance": "100000.00", "credit_balance": "0.00"},
                {"account_code": "3001", "account_name": "实收资本", "debit_balance": "0.00", "credit_balance": "100000.00"},
            ],
            user_id=uid,
            step_up_token=token,
            request_id="req-open-split-1",
            session=session,
        )
        lines = (
            await session.execute(
                select(JournalLine).where(
                    JournalLine.journal_entry_id == entry["id"],
                    JournalLine.account_code == "1002",
                )
            )
        ).scalars().all()
        assert len(lines) == 2
        amounts_by_ba = {
            (line.auxiliary or {}).get("bank_account_id"): money(line.amount)
            for line in lines
        }
        assert amounts_by_ba == {
            ba1["id"]: Decimal("60000.00"),
            ba2["id"]: Decimal("40000.00"),
        }


@pytest.mark.asyncio
async def test_legacy_unassigned_1002_entries_stay_immutable_and_tie_out():
    """存量无 bank_account_id 的已过账凭证不可修改，汇总时守恒进入 unassignedBankBookBalance。"""
    cid = "test-comp-legacy-unassigned"
    uid = "u-legacy-1"
    await _ensure_schema(cid, uid)

    ba1 = await create_bank_account(cid, name="招行基本户", account_type="basic")
    ba2 = await create_bank_account(cid, name="建行一般户", account_type="general")

    # 显式插入一条“历史未标卡”期初 1002 凭证 + 一条归属 ba1 的流水与凭证
    async with session_scope() as session:
        token = await issue_step_up_token(session, company_id=cid, user_id=uid, action="adjust_opening_balance")
        await save_opening_balances(
            cid,
            2026,
            [
                {"account_code": "1002", "account_name": "银行存款", "debit_balance": "12000.00", "credit_balance": "0.00"},
                {"account_code": "3001", "account_name": "实收资本", "debit_balance": "0.00", "credit_balance": "12000.00"},
            ],
            user_id=uid,
            step_up_token=token,
            request_id="req-legacy-open",
            session=session,
        )
        await create_entry(
            session,
            {
                "id": "e-ba1-in",
                "occurDate": "2026-10-15",
                "title": "招行收款",
                "amount": "3000.00",
                "direction": "income",
                "category": "主营业务收入",
                "sourceType": "manual",
                "bankAccountId": ba1["id"],
                "voucherLines": {
                    "debit": [{"accountCode": "1002", "accountName": "银行存款", "amount": "3000.00"}],
                    "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "3000.00"}],
                },
            },
            company_id=cid,
            user_id=uid,
            request_id="req-legacy-e1",
            confirm=True,
        )

    summary = await get_cash_accounts_summary(cid, "2026-10")
    assert summary["unassignedBankBookBalance"] == 12000.0
    by_id = {item["id"]: item for item in summary["accounts"]}
    assert by_id[ba1["id"]]["bookBalance"] == 3000.0
    assert by_id[ba2["id"]]["bookBalance"] == 0.0
    # 数学守恒：各账户账面 + 未指定 + 在途 + 其他 == 货币资金总计
    total_rebuilt = (
        sum(item["bookBalance"] for item in summary["accounts"])
        + summary["unassignedBankBookBalance"]
        + summary["inTransitBalance"]
        + summary["otherClearingBalance"]
    )
    assert total_rebuilt == summary["totalBookBalance"] == 15000.0


@pytest.mark.asyncio
async def test_alipay_fund_bill_persists_balance_snapshot_and_reconciles():
    """支付宝资金账单解析提取账户余额并持久化快照，支持账面 1012002 vs 实有余额核对与手工校准。"""
    cid = "test-comp-alipay-recon"
    uid = "u-ali-1"
    await _ensure_schema(cid, uid)
    await create_bank_account(cid, name="默认基本户", account_type="basic")

    fund_csv = "\r\n".join([
        "#支付宝账务明细查询",
        "#账号：[2088123456789012]",
        "#起始日期：[2026年11月01日 00:00:00]   终止日期：[2026年12月01日 00:00:00]",
        "账务流水号,业务流水号,商户订单号,商品名称,发生时间,对方账号,收入金额（+元）,支出金额（-元）,账户余额（元）,交易渠道,业务类型,备注",
        "LOG1,TRD1,ORD1,咨询服务,2026-11-10 10:00:00,buyer@test.com,1000.00,0.00,1000.00,支付宝,在线支付,",
        "LOG2,TRD1,ORD1,软件服务费,2026-11-10 10:00:01,alipay,0.00,-6.00,994.00,支付宝,收费,服务费",
        "LOG3,TRD3,,提现到银行,2026-11-28 18:00:00,6214****,0.00,-400.00,594.00,支付宝,提现,提现",
    ]).encode("gbk")

    parsed = await parse_alipay_bill(fund_csv, company_id=cid)
    assert parsed["summary"]["closingBalance"] == "594.00"
    assert parsed["summary"]["closingBalanceDate"] == "2026-11-28"
    assert parsed["summary"]["monthlyBalances"] == [
        {"month": "2026-11", "asOfDate": "2026-11-28", "closingBalance": "594.00"}
    ]

    await upsert_platform_balance_snapshot(
        cid,
        platform="alipay",
        period_month="2026-11",
        closing_balance=parsed["summary"]["closingBalance"],
        as_of_date=parsed["summary"]["closingBalanceDate"],
        source="fund_bill",
        account_label=parsed["summary"]["merchantAccount"],
        updated_by=uid,
    )

    # 账面仅入账 994.00（尚未入账 400 提现），账实差额 = 594 - 994 = -400
    async with session_scope() as session:
        await create_entry(
            session,
            {
                "id": "e-ali-1",
                "occurDate": "2026-11-10",
                "title": "支付宝收款净额",
                "amount": "994.00",
                "direction": "income",
                "category": "主营业务收入",
                "sourceType": "alipay_bill",
                "voucherLines": {
                    "debit": [{"accountCode": "1012002", "accountName": "支付宝待结算", "amount": "994.00"}],
                    "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "994.00"}],
                },
            },
            company_id=cid,
            user_id=uid,
            request_id="req-ali-1",
            confirm=True,
        )

    summary = await get_cash_accounts_summary(cid, "2026-11")
    ali = next(item for item in summary["accounts"] if item["kind"] == "alipay")
    assert ali["accountCode"] == "1012002"
    assert ali["bookBalance"] == 994.0
    assert ali["actualBalance"] == 594.0
    assert ali["difference"] == -400.0
    assert ali["reconciled"] is False

    # 手工校准幂等覆盖同月快照（如用户补充 400 提现后双方均 594）
    await upsert_platform_balance_snapshot(
        cid,
        platform="alipay",
        period_month="2026-11",
        closing_balance="994.00",
        as_of_date="2026-11-30",
        source="manual",
        updated_by=uid,
    )
    summary2 = await get_cash_accounts_summary(cid, "2026-11")
    ali2 = next(item for item in summary2["accounts"] if item["kind"] == "alipay")
    assert ali2["actualBalance"] == 994.0
    assert ali2["difference"] == 0.0
    assert ali2["reconciled"] is True


@pytest.mark.asyncio
async def test_multi_bank_ledger_book_splits_bank_journals():
    """多银行账户公司生成电子账簿时，银行存款日记账按卡分册且期末之和等于 1002 余额表。"""
    cid = "test-comp-ledger-split"
    uid = "u-ledger-1"
    await _ensure_schema(cid, uid)

    ba1 = await create_bank_account(cid, name="招行基本户", account_type="basic")
    ba2 = await create_bank_account(cid, name="工行一般户", account_type="general")

    async with session_scope() as session:
        await create_entry(
            session,
            {
                "id": "e-lb-1",
                "occurDate": "2026-10-05",
                "title": "招行收款",
                "amount": "20000.00",
                "direction": "income",
                "category": "实收资本",
                "sourceType": "manual",
                "bankAccountId": ba1["id"],
                "voucherLines": {
                    "debit": [{"accountCode": "1002", "accountName": "银行存款", "amount": "20000.00"}],
                    "credit": [{"accountCode": "3001", "accountName": "实收资本", "amount": "20000.00"}],
                },
            },
            company_id=cid,
            user_id=uid,
            request_id="req-lb-1",
            confirm=True,
        )
        await create_entry(
            session,
            {
                "id": "e-lb-2",
                "occurDate": "2026-10-12",
                "title": "工行收款",
                "amount": "8000.00",
                "direction": "income",
                "category": "主营业务收入",
                "sourceType": "manual",
                "bankAccountId": ba2["id"],
                "voucherLines": {
                    "debit": [{"accountCode": "1002", "accountName": "银行存款", "amount": "8000.00"}],
                    "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "8000.00"}],
                },
            },
            company_id=cid,
            user_id=uid,
            request_id="req-lb-2",
            confirm=True,
        )

    book = await build_ledger_book(cid, month="2026-10", scope="month")
    bank_journals = [j for j in book["journals"] if j["code"] == "1002"]
    assert len(bank_journals) == 2
    by_kind = {j["kind"]: j for j in bank_journals}
    assert by_kind[f"bank:{ba1['id']}"]["closing"] == "20000.00"
    assert by_kind[f"bank:{ba2['id']}"]["closing"] == "8000.00"

    bal_1002 = next(r for r in book["balance"]["items"] if r["accountCode"] == "1002")
    assert bal_1002["closingBalance"] == "28000.00"


@pytest.mark.asyncio
async def test_cash_forecast_includes_alipay_1012002():
    """现金流滚动预测的起始可用资金必须包含企业支付宝（1012002）结余。"""
    cid = "test-comp-cf-alipay"
    uid = "u-cf-1"
    await _ensure_schema(cid, uid)

    async with session_scope() as session:
        await create_entry(
            session,
            {
                "id": "e-cf-bank",
                "occurDate": "2026-10-01",
                "title": "公户入资",
                "amount": "10000.00",
                "direction": "income",
                "category": "实收资本",
                "sourceType": "manual",
                "voucherLines": {
                    "debit": [{"accountCode": "1002", "accountName": "银行存款", "amount": "10000.00"}],
                    "credit": [{"accountCode": "3001", "accountName": "实收资本", "amount": "10000.00"}],
                },
            },
            company_id=cid,
            user_id=uid,
            request_id="req-cf-b1",
            confirm=True,
        )
        await create_entry(
            session,
            {
                "id": "e-cf-alipay",
                "occurDate": "2026-10-05",
                "title": "企业支付宝收款",
                "amount": "5000.00",
                "direction": "income",
                "category": "主营业务收入",
                "sourceType": "alipay_bill",
                "voucherLines": {
                    "debit": [{"accountCode": "1012002", "accountName": "支付宝待结算", "amount": "5000.00"}],
                    "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "5000.00"}],
                },
            },
            company_id=cid,
            user_id=uid,
            request_id="req-cf-a1",
            confirm=True,
        )

    forecast = await calculate_cash_forecast(cid, as_of="2026-10-15")
    assert Decimal(forecast["currentCash"]) == Decimal("15000.00")


@pytest.mark.asyncio
async def test_opening_balance_without_statements_shows_pending_import_not_diff():
    """期初建账后尚未导入银行流水时，基本户应保持待导流水，不显示流水余额 0、流水断链或期初未匹配。"""
    cid = "test-comp-open-no-stmt"
    uid = "u-open-no-stmt"
    await _ensure_schema(cid, uid)

    ba = await create_bank_account(
        cid,
        name="基本户",
        account_type="basic",
        opening_balance=Decimal("11821.88"),
    )

    async with session_scope() as session:
        token = await issue_step_up_token(
            session, company_id=cid, user_id=uid, action="adjust_opening_balance"
        )
        await save_opening_balances(
            cid,
            2026,
            [
                {"account_code": "1002", "account_name": "银行存款", "debit_balance": "11821.88", "credit_balance": "0.00"},
                {"account_code": "1001", "account_name": "库存现金", "debit_balance": "3500.00", "credit_balance": "0.00"},
                {"account_code": "3001", "account_name": "实收资本", "debit_balance": "0.00", "credit_balance": "15321.88"},
            ],
            user_id=uid,
            step_up_token=token,
            start_period="2026-10",
            request_id="req-open-no-stmt",
            session=session,
        )

    summary = await get_cash_accounts_summary(cid, "2026-10")
    assert summary["unmatchedBankCount"] == 0
    assert summary["hasBankStatements"] is False
    assert summary["totalBookBalance"] == 15321.88

    bank_item = next(item for item in summary["accounts"] if item["id"] == ba["id"])
    assert bank_item["bookBalance"] == 11821.88
    assert bank_item["actualBalance"] is None
    assert bank_item["actualBalanceText"] is None
    assert bank_item["difference"] is None
    assert bank_item["differenceText"] is None
    assert bank_item["flowBalanced"] is True
    assert bank_item["reconciled"] is False
    assert bank_item["hasStatements"] is False
    assert bank_item["actualBalanceSource"] == ""

    diff = await get_difference_report(cid, "2026-10")
    assert diff["book_only_count"] == 0
    recon = diff["balance_reconciliation"]
    assert recon["has_data"] is False
    assert recon["accounts"][0]["flow_balanced"] is True
    assert recon["accounts"][0]["balance_source"] == "none"


@pytest.mark.asyncio
async def test_single_bank_account_carries_forward_prior_statement_balance():
    """单银行账户当月无流水时，应沿用截至上月末的流水期末余额进行账实核对。"""
    cid = "test-comp-single-prior-stmt"
    uid = "u-single-prior"
    await _ensure_schema(cid, uid)

    ba = await create_bank_account(
        cid,
        name="基本户",
        account_type="basic",
        opening_balance=Decimal("0.00"),
    )

    async with session_scope() as session:
        await import_statements_core(
            session,
            company_id=cid,
            user_id=uid,
            rows=[
                {
                    "date": "2026-09-15",
                    "description": "客户回款",
                    "amount": Decimal("5000.00"),
                    "balance": Decimal("5000.00"),
                },
            ],
            statement_id="stmt-sep",
            bank_account_id=ba["id"],
            request_id="req-imp-sep",
        )
        await create_entry(
            session,
            {
                "id": "e-sep-1",
                "occurDate": "2026-09-15",
                "title": "客户回款",
                "amount": "5000.00",
                "direction": "income",
                "category": "主营业务收入",
                "sourceType": "manual",
                "bankAccountId": ba["id"],
                "voucherLines": {
                    "debit": [{"accountCode": "1002", "accountName": "银行存款", "amount": "5000.00"}],
                    "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "5000.00"}],
                },
            },
            company_id=cid,
            user_id=uid,
            request_id="req-e-sep-1",
            confirm=True,
        )

    summary = await get_cash_accounts_summary(cid, "2026-10")
    bank_item = next(item for item in summary["accounts"] if item["id"] == ba["id"])
    assert bank_item["actualBalance"] == 5000.0
    assert bank_item["actualBalanceSource"] == "prior_statement"
    assert bank_item["flowBalanced"] is True
    assert bank_item["hasStatements"] is True
    assert bank_item["difference"] == 0.0
