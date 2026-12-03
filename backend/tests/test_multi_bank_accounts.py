# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""多对公银行账户 MVP 回归测试：
- 账户 CRUD、默认户切换、余额非零禁止停用
- 期中建账从旧代账余额表同步多账户（幂等、复用空壳默认户）
- 按账户作用域导入判重（不同账户同流水号不撞车）
- 自有账户同名互转快规则与 1012003 凭证生成
- 按户余额连续性校验、沉睡户兜底与跨月在途互转结账全闭环
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from core.money import ZERO, money
from db.base import Base
from services.account_mapper import get_voucher_hint
from services.accounting_core_service import (
    create_entry,
    ensure_tenant,
    issue_step_up_token,
    post_journal,
    sync_bank_reconciliation,
)
from services.bank_account_service import (
    create_bank_account,
    deactivate_bank_account,
    ensure_default_bank_account,
    list_bank_accounts,
    match_bank_account_by_number,
    sync_bank_accounts_from_opening,
    update_bank_account,
)
from services.bank_service import (
    build_multi_account_balance_reconciliation,
    identify_internal_transfer_rule,
    import_statements_core,
)
from services.closing_validation_service import bank_close_validation
from services.opening_balance_service import save_opening_balances


async def _make_session(tmp_path):
    db_file = tmp_path / "multi_bank.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(
            text(
                "CREATE TABLE IF NOT EXISTS bank_statements ("
                "  id TEXT PRIMARY KEY,"
                "  company_id TEXT NOT NULL,"
                "  transaction_date TEXT NOT NULL,"
                "  description TEXT NOT NULL,"
                "  amount NUMERIC(20,2) NOT NULL,"
                "  balance NUMERIC(20,2) NOT NULL DEFAULT 0,"
                "  statement_id TEXT NOT NULL,"
                "  matched_entry_id TEXT,"
                "  description_normalized INTEGER NOT NULL DEFAULT 0,"
                "  created_at TEXT NOT NULL,"
                "  transaction_reference TEXT,"
                "  source_row_index INTEGER,"
                "  bank_account_id TEXT"
                ")"
            )
        )
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    return engine, factory


@pytest.mark.asyncio
async def test_bank_account_crud_and_deactivate_requires_zero_balance(tmp_path):
    engine, factory = await _make_session(tmp_path)
    try:
        async with factory() as session:
            await ensure_tenant(session, "c-mb-crud", "u-1")
            a1 = await create_bank_account(
                "c-mb-crud",
                name="招商银行基本户",
                bank_name="招商银行",
                account_no="7559 0000 5719",
                account_type="basic",
                opening_balance=Decimal("50000.00"),
                session=session,
            )
            assert a1["isDefault"] is True
            assert a1["accountNo"] == "755900005719"
            assert a1["accountNoLast4"] == "5719"

            a2 = await create_bank_account(
                "c-mb-crud",
                name="工商银行一般户",
                bank_name="工商银行",
                account_no="1202-0000-8831",
                account_type="general",
                opening_balance=Decimal("30000.00"),
                session=session,
            )
            assert a2["isDefault"] is False

            # 重名启用账户被拦截
            with pytest.raises(ValueError, match="同名启用账户"):
                await create_bank_account("c-mb-crud", name="工商银行一般户", session=session)

            # 切换默认账户
            updated = await update_bank_account(
                "c-mb-crud", a2["id"], is_default=True, session=session
            )
            assert updated["isDefault"] is True
            items = await list_bank_accounts("c-mb-crud", session=session)
            assert [i["id"] for i in items if i["isDefault"]] == [a2["id"]]

            # 非零余额禁止停用（防 1002 汇总缺口）
            with pytest.raises(ValueError, match="余额为"):
                await deactivate_bank_account(
                    "c-mb-crud", a2["id"], latest_balance=Decimal("100.00"), session=session
                )

            # 余额归零后可停用，且默认权自动回退到另一活跃账户
            deactivated = await deactivate_bank_account(
                "c-mb-crud", a2["id"], latest_balance=ZERO, session=session
            )
            assert deactivated["isActive"] is False
            assert deactivated["isDefault"] is False
            active_items = await list_bank_accounts("c-mb-crud", session=session)
            assert len(active_items) == 1
            assert active_items[0]["id"] == a1["id"]
            assert active_items[0]["isDefault"] is True
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_sync_bank_accounts_from_opening_reuses_placeholder_and_idempotent(tmp_path):
    engine, factory = await _make_session(tmp_path)
    try:
        async with factory() as session:
            await ensure_tenant(session, "c-mb-open", "u-1")
            # 模拟系统已有空壳「默认对公账户」且无流水
            placeholder = await ensure_default_bank_account("c-mb-open", session=session)
            assert placeholder["name"] == "默认对公账户"

            synced = await sync_bank_accounts_from_opening(
                "c-mb-open",
                [
                    {
                        "name": "招商银行5719",
                        "bankName": "招商银行",
                        "accountNo": "5719",
                        "accountType": "basic",
                        "openingBalance": "50000.00",
                    },
                    {
                        "name": "工商银行8831",
                        "bankName": "工商银行",
                        "accountNo": "8831",
                        "accountType": "general",
                        "openingBalance": "30000.00",
                    },
                ],
                session=session,
            )
            assert len(synced) == 2
            assert {a["name"] for a in synced} == {"招商银行5719", "工商银行8831"}
            # 空壳默认账户被复用，不残留多余僵尸户
            assert synced[0]["id"] == placeholder["id"]
            assert sum(money(a["openingBalance"]) for a in synced) == Decimal("80000.00")

            # 幂等重跑更新期初余额，不产生重复账户
            resynced = await sync_bank_accounts_from_opening(
                "c-mb-open",
                [
                    {"name": "招商银行5719", "bankName": "招商银行", "accountNo": "5719", "openingBalance": "52000.00"},
                    {"name": "工商银行8831", "bankName": "工商银行", "accountNo": "8831", "openingBalance": "28000.00"},
                ],
                session=session,
            )
            assert len(resynced) == 2
            by_name = {a["name"]: money(a["openingBalance"]) for a in resynced}
            assert by_name == {"招商银行5719": Decimal("52000.00"), "工商银行8831": Decimal("28000.00")}

            # 己方账号匹配器验证
            matched = match_bank_account_by_number(resynced, "755900005719", "招商银行杭州分行")
            assert matched is not None and matched["name"] == "招商银行5719"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_multi_account_import_isolates_dedup_and_reference(tmp_path):
    engine, factory = await _make_session(tmp_path)
    try:
        async with factory() as session:
            await ensure_tenant(session, "c-mb-imp", "u-1")
            a1 = await create_bank_account("c-mb-imp", name="招行基本户", account_type="basic", session=session)
            a2 = await create_bank_account("c-mb-imp", name="工行一般户", account_type="general", session=session)

            row = {
                "transaction_date": "2026-07-05 10:00:00",
                "description": "银行手续费",
                "amount": "-10.00",
                "balance": "990.00",
                "transaction_reference": "REF-SAME-001",
            }
            r1 = await import_statements_core(
                session,
                company_id="c-mb-imp",
                user_id="u-1",
                rows=[row],
                bank_account_id=a1["id"],
                request_id="req-1",
            )
            assert r1["imported"] == 1
            assert r1["bankAccountId"] == a1["id"]

            # 同一账户重导：按引用号去重拦截
            r1_dup = await import_statements_core(
                session,
                company_id="c-mb-imp",
                user_id="u-1",
                rows=[row],
                bank_account_id=a1["id"],
                request_id="req-2",
            )
            assert r1_dup["imported"] == 0
            assert r1_dup["skipped"] == 1

            # 另一账户导入同号同额流水：互不撞车，正常入库
            r2 = await import_statements_core(
                session,
                company_id="c-mb-imp",
                user_id="u-1",
                rows=[row],
                bank_account_id=a2["id"],
                request_id="req-3",
            )
            assert r2["imported"] == 1
            assert r2["bankAccountId"] == a2["id"]
    finally:
        await engine.dispose()


def test_internal_transfer_fast_rule_and_1012003_voucher_hint():
    own_accounts = [
        {"id": "ba-1", "name": "招行基本户", "accountNo": "755900005719", "isActive": True},
        {"id": "ba-2", "name": "工行一般户", "accountNo": "120200008831", "isActive": True},
    ]
    out_stmt = {
        "transaction_date": "2026-07-31",
        "description": "杭州示例科技有限公司 | 附言: 内部调拨",
        "amount": "-20000.00",
        "bank_account_id": "ba-1",
    }
    rule_out = identify_internal_transfer_rule(
        out_stmt, company_name="杭州示例科技有限公司", own_accounts=own_accounts
    )
    assert rule_out is not None
    assert rule_out["rule"] == "own_account_transfer"
    assert rule_out["category"] == "自有账户互转"
    assert rule_out["accountCode"] == "1012003"

    # 凭证方向核对：转出 = 借 1012003 / 贷 1002
    v_out = get_voucher_hint("expense", "自有账户互转", Decimal("20000.00"))
    assert v_out["debit"][0]["accountCode"] == "1012003"
    assert v_out["credit"][0]["accountCode"] == "1002"

    # 转入按另一账户账号命中：借 1002 / 贷 1012003
    in_stmt = {
        "transaction_date": "2026-08-01",
        "description": "来账 755900005719 资金归集",
        "amount": "20000.00",
        "bank_account_id": "ba-2",
    }
    rule_in = identify_internal_transfer_rule(
        in_stmt, company_name="杭州示例科技有限公司", own_accounts=own_accounts
    )
    assert rule_in is not None and rule_in["rule"] == "own_account_transfer"
    v_in = get_voucher_hint("income", "自有账户互转", Decimal("20000.00"))
    assert v_in["debit"][0]["accountCode"] == "1002"
    assert v_in["credit"][0]["accountCode"] == "1012003"

    # 退款/结息不误中互转
    refund_stmt = {
        "transaction_date": "2026-07-31",
        "description": "杭州示例科技有限公司 | 附言: 退款",
        "amount": "500.00",
        "bank_account_id": "ba-1",
    }
    assert identify_internal_transfer_rule(
        refund_stmt, company_name="杭州示例科技有限公司", own_accounts=own_accounts
    ) is None


def test_multi_account_reconciliation_dormant_account_and_broken_chain():
    accounts = [
        {"id": "ba-1", "name": "招行5719", "bankName": "招商银行", "accountNoLast4": "5719", "openingBalance": 50000.0, "isDefault": True, "isActive": True},
        {"id": "ba-2", "name": "工行8831", "bankName": "工商银行", "accountNoLast4": "8831", "openingBalance": 30000.0, "isDefault": False, "isActive": True},
    ]
    # 7 月只有招行有流水，工行 0 流水（沉睡户回落期初 30000）
    july_stmts = [
        {"id": "s1", "bank_account_id": "ba-1", "transaction_date": "2026-07-10", "amount": "10000.00", "balance": "60000.00", "source_row_index": 0},
        {"id": "s2", "bank_account_id": "ba-1", "transaction_date": "2026-07-20", "amount": "-3000.00", "balance": "57000.00", "source_row_index": 1},
    ]
    rec = build_multi_account_balance_reconciliation(
        july_stmts, Decimal("87000.00"), accounts=accounts
    )
    assert rec["is_multi_account"] is True
    assert rec["flow_balanced"] is True
    assert rec["bank_closing_balance"] == Decimal("87000.00")
    assert rec["book_difference"] == ZERO
    by_id = {a["account_id"]: a for a in rec["accounts"]}
    assert by_id["ba-1"]["bank_closing_balance"] == Decimal("57000.00")
    assert by_id["ba-2"]["bank_closing_balance"] == Decimal("30000.00")
    assert by_id["ba-2"]["balance_source"] == "opening_balance"

    # 若招行断链（漏导一笔），精准识别 ba-1 断链
    broken_stmts = [
        {"id": "s1", "bank_account_id": "ba-1", "transaction_date": "2026-07-10", "amount": "10000.00", "balance": "60000.00", "source_row_index": 0},
        {"id": "s2", "bank_account_id": "ba-1", "transaction_date": "2026-07-20", "amount": "-3000.00", "balance": "56500.00", "source_row_index": 1},
    ]
    broken_rec = build_multi_account_balance_reconciliation(
        broken_stmts, Decimal("87000.00"), accounts=accounts
    )
    assert broken_rec["flow_balanced"] is False
    broken_map = {a["account_id"]: a for a in broken_rec["accounts"]}
    assert broken_map["ba-1"]["flow_balanced"] is False
    assert broken_map["ba-2"]["flow_balanced"] is True


@pytest.mark.asyncio
async def test_cross_month_internal_transfer_balances_both_months_closing(tmp_path):
    """期中建账双户 + 跨月在途互转（7/31 A 转出，8/1 B 到账）两月结账均精确对平。"""
    engine, factory = await _make_session(tmp_path)
    try:
        async with factory() as session:
            cid = "c-mb-close"
            await ensure_tenant(session, cid, "u-1")
            step_up = await issue_step_up_token(
                session, company_id=cid, user_id="u-1", action="adjust_opening_balance"
            )
            # 1. 期中建账（2026-07）：1002 期初 80000 = 招行 50000 + 工行 30000
            await save_opening_balances(
                cid,
                2026,
                [
                    {"account_code": "1002", "debit_balance": Decimal("80000.00"), "credit_balance": ZERO},
                    {"account_code": "3001", "debit_balance": ZERO, "credit_balance": Decimal("80000.00")},
                ],
                user_id="u-1",
                step_up_token=step_up,
                start_period="2026-07",
                request_id="open-1",
                session=session,
            )
            synced = await sync_bank_accounts_from_opening(
                cid,
                [
                    {"name": "招行5719", "bankName": "招商银行", "accountNo": "5719", "accountType": "basic", "openingBalance": "50000.00"},
                    {"name": "工行8831", "bankName": "工商银行", "accountNo": "8831", "accountType": "general", "openingBalance": "30000.00"},
                ],
                session=session,
            )
            ba_cmb, ba_icbc = synced[0]["id"], synced[1]["id"]

            # 2. 7 月 31 日：招行转出 20000（工行 7 月沉睡未到账）
            await import_statements_core(
                session,
                company_id=cid,
                user_id="u-1",
                rows=[{
                    "transaction_date": "2026-07-31",
                    "description": "自有账户转出至工行",
                    "amount": "-20000.00",
                    "balance": "30000.00",
                }],
                bank_account_id=ba_cmb,
                request_id="imp-jul",
            )
            jul_stmt_id = (await session.execute(
                text("SELECT id FROM bank_statements WHERE company_id = :c AND bank_account_id = :a"),
                {"c": cid, "a": ba_cmb},
            )).scalar_one()
            e_out = await create_entry(
                session,
                {
                    "id": "je-jul-out",
                    "direction": "expense",
                    "category": "自有账户互转",
                    "title": "自有账户转出-2026-07-31",
                    "amount": "20000.00",
                    "occurDate": "2026-07-31",
                    "payer": "company_account",
                },
                company_id=cid,
                user_id="u-1",
                request_id="je-jul-out",
                confirm=True,
            )
            await sync_bank_reconciliation(
                session,
                company_id=cid,
                user_id="u-1",
                statement_id=jul_stmt_id,
                entry_ids=[e_out.id],
                transaction_date="2026-07-31",
                description="自有账户转出至工行",
                signed_amount=Decimal("-20000.00"),
                request_id="rec-jul",
            )

            jul_check = await bank_close_validation(session, cid, date(2026, 7, 1))
            assert jul_check["issueCount"] == 0, jul_check
            assert jul_check["balanceReconciliation"]["bank_closing_balance"] == Decimal("60000.00")
            assert jul_check["balanceReconciliation"]["book_difference"] == ZERO

            # 3. 8 月 1 日：工行到账 20000（招行 8 月 0 流水，应沿用 7 月期末 30000）
            await import_statements_core(
                session,
                company_id=cid,
                user_id="u-1",
                rows=[{
                    "transaction_date": "2026-08-01",
                    "description": "自有账户转入来自招行",
                    "amount": "20000.00",
                    "balance": "50000.00",
                }],
                bank_account_id=ba_icbc,
                request_id="imp-aug",
            )
            aug_stmt_id = (await session.execute(
                text("SELECT id FROM bank_statements WHERE company_id = :c AND bank_account_id = :a"),
                {"c": cid, "a": ba_icbc},
            )).scalar_one()
            e_in = await create_entry(
                session,
                {
                    "id": "je-aug-in",
                    "direction": "income",
                    "category": "自有账户互转",
                    "title": "自有账户转入-2026-08-01",
                    "amount": "20000.00",
                    "occurDate": "2026-08-01",
                    "payer": "company_account",
                },
                company_id=cid,
                user_id="u-1",
                request_id="je-aug-in",
                confirm=True,
            )
            await sync_bank_reconciliation(
                session,
                company_id=cid,
                user_id="u-1",
                statement_id=aug_stmt_id,
                entry_ids=[e_in.id],
                transaction_date="2026-08-01",
                description="自有账户转入来自招行",
                signed_amount=Decimal("20000.00"),
                request_id="rec-aug",
            )

            aug_check = await bank_close_validation(session, cid, date(2026, 8, 1))
            assert aug_check["issueCount"] == 0, aug_check
            assert aug_check["balanceReconciliation"]["bank_closing_balance"] == Decimal("80000.00")
            assert aug_check["balanceReconciliation"]["book_difference"] == ZERO
            by_acct = {a["account_id"]: a for a in aug_check["balanceReconciliation"]["accounts"]}
            assert by_acct[ba_cmb]["balance_source"] == "prior_statement"
            assert by_acct[ba_cmb]["bank_closing_balance"] == Decimal("30000.00")
            assert by_acct[ba_icbc]["bank_closing_balance"] == Decimal("50000.00")
    finally:
        await engine.dispose()
