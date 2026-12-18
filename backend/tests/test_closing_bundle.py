# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""月度结账疑难会诊（inspect_reconciliation_exceptions）与修复包（propose_closing_bundle）回归测试。"""
import json
import sqlite3
from datetime import date
from decimal import Decimal

import pytest
from fastapi import HTTPException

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
        company.payload = {
            **(company.payload or {}),
            "taxId": "91330100MA2BUNDLE1",
            "startDate": "2026-10-01",
            "taxpayerType": "小规模纳税人",
        }


_RUNNING_BALANCES: dict[str, Decimal] = {}


async def _insert_bank_statement(
    company_id: str,
    stmt_id: str,
    tx_date: str,
    description: str,
    amount: str,
) -> None:
    from db.models import SourceTransaction
    from db.session import session_scope
    from services.bank_service import _ensure_schema as ensure_bank_schema
    from services.database import get_conn

    amt = Decimal(amount)
    prev_bal = _RUNNING_BALANCES.get(company_id, Decimal("10000.00"))
    next_bal = prev_bal + amt
    _RUNNING_BALANCES[company_id] = next_bal

    await ensure_bank_schema()
    async with session_scope() as session:
        session.add(
            SourceTransaction(
                id=f"src-{stmt_id}",
                company_id=company_id,
                source_type="bank",
                external_key=stmt_id,
                occurred_on=date.fromisoformat(tx_date),
                description=description,
                amount=abs(amt),
                currency="CNY",
                raw_payload={"id": stmt_id, "amount": str(amt)},
                status="confirmed",
                created_by="owner-1",
            )
        )
    conn = await get_conn()
    try:
        await conn.execute(
            "INSERT INTO bank_statements (id, company_id, transaction_date, description, amount, balance, statement_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                stmt_id,
                company_id,
                tx_date,
                description,
                amount,
                float(next_bal),
                stmt_id,
                f"{tx_date}T00:00:00+00:00",
            ),
        )
        await conn.commit()
    finally:
        await conn.close()


def _mock_bank_llm(monkeypatch) -> None:
    """屏蔽外部 LLM，确保银行对账分类稳定、快速、离线可执行。"""
    import services.llm as llm_mod

    def fake_safe_chat_text_json(prompt, user_msg, fallback=None, **kwargs):
        return fallback

    monkeypatch.setattr(llm_mod, "safe_chat_text_json", fake_safe_chat_text_json)


@pytest.mark.asyncio
async def test_inspect_reconciliation_exceptions_assembles_partner_pool_and_payroll_context(monkeypatch):
    """一次性拼装差额/客商歧义/预收池/漏计提薪酬会诊档案，并支持 statement_ids 定向与 limit 上限。"""
    from agent.tools import ToolContext, execute_tool
    from db.models import JournalEntry, JournalLine, Partner
    from db.session import session_scope
    from services.accounting_core_service import create_entry
    from services.salary_service import create_employee

    _mock_bank_llm(monkeypatch)
    cid = "c-bundle-inspect"
    await _setup_company(cid)

    await create_employee(cid, "张三", "销售部", 5000, 0, hire_date="2026-10-01")

    async with session_scope() as session:
        from db.models import AccountingPeriod

        session.add(
            AccountingPeriod(
                company_id=cid,
                period_start=date(2026, 11, 1),
                status="closed",
            )
        )
        p_old = Partner(
            id="pt-ins-old",
            company_id=cid,
            code="C0001",
            name="海南广联达通科技股份有限公司",
            type="customer",
            is_active=False,
        )
        p_new = Partner(
            id="pt-ins-new",
            company_id=cid,
            code="C0002",
            name="海南广联达通科技有限公司",
            type="customer",
            is_active=True,
        )
        p_pool = Partner(
            id="pt-ins-hlb",
            company_id=cid,
            code="C0003",
            name="广州合利宝",
            type="customer",
            is_active=True,
        )
        session.add_all([p_old, p_new, p_pool])

        # 广州合利宝 2203 公共预收池余额 15200.00
        pool_je = JournalEntry(
            id="je-ins-pool",
            company_id=cid,
            entry_type="opening",
            status="posted",
            occurred_on=date(2026, 10, 1),
            period_start=date(2026, 10, 1),
            summary="期初预收-广州合利宝",
            created_by="owner-1",
            metadata_json={"source": "opening_balance"},
        )
        session.add(pool_je)
        await session.flush()
        session.add_all(
            [
                JournalLine(
                    id="jl-ins-p1",
                    journal_entry_id=pool_je.id,
                    company_id=cid,
                    line_no=1,
                    direction="debit",
                    account_id=f"acct-{cid}-1002",
                    account_code="1002",
                    account_name="银行存款",
                    amount=Decimal("15200.00"),
                ),
                JournalLine(
                    id="jl-ins-p2",
                    journal_entry_id=pool_je.id,
                    company_id=cid,
                    line_no=2,
                    direction="credit",
                    account_id=f"acct-{cid}-2203",
                    account_code="2203",
                    account_name="预收账款",
                    amount=Decimal("15200.00"),
                    auxiliary={"partner_id": p_pool.id, "partner_name": p_pool.name},
                ),
            ]
        )

        # 海南广联达通 11 月草稿销项发票 21200.00
        await create_entry(
            session,
            {
                "id": "inv-ins-gldt",
                "direction": "income",
                "amount": "21200.00",
                "title": "销项发票-广联达通",
                "category": "主营业务收入",
                "occurDate": "2026-12-10",
                "source": "invoice_import",
                "buyerName": "海南广联达通科技有限公司",
                "voucherLines": {
                    "debit": [
                        {
                            "accountCode": "1122",
                            "accountName": "应收账款",
                            "amount": "21200.00",
                            "auxiliary": {"partner_id": p_new.id, "partner_name": p_new.name},
                        }
                    ],
                    "credit": [
                        {"accountCode": "5001", "accountName": "主营业务收入", "amount": "21200.00"},
                    ],
                },
            },
            company_id=cid,
            user_id="owner-1",
            request_id="req-ins-inv",
            confirm=False,
        )

        # 期初相近名客商 1122 贷方余额 3800.00
        fuzzy_je = JournalEntry(
            id="je-ins-fuzzy",
            company_id=cid,
            entry_type="opening",
            status="posted",
            occurred_on=date(2026, 10, 1),
            period_start=date(2026, 10, 1),
            summary="期初相近名余额",
            created_by="owner-1",
            metadata_json={"source": "opening_balance"},
        )
        session.add(fuzzy_je)
        await session.flush()
        session.add_all(
            [
                JournalLine(
                    id="jl-ins-f1",
                    journal_entry_id=fuzzy_je.id,
                    company_id=cid,
                    line_no=1,
                    direction="debit",
                    account_id=f"acct-{cid}-1002",
                    account_code="1002",
                    account_name="银行存款",
                    amount=Decimal("3800.00"),
                ),
                JournalLine(
                    id="jl-ins-f2",
                    journal_entry_id=fuzzy_je.id,
                    company_id=cid,
                    line_no=2,
                    direction="credit",
                    account_id=f"acct-{cid}-1122",
                    account_code="1122",
                    account_name="应收账款",
                    amount=Decimal("3800.00"),
                    auxiliary={"partner_id": p_old.id, "partner_name": p_old.name},
                ),
            ]
        )

    # 三笔流水：1 笔常规办公费（非疑难）+ 1 笔差额/客商应收收款 + 1 笔在职员工漏计提提成付款
    await _insert_bank_statement(cid, "bs-ins-auto", "2026-12-05", "办公用品采购 (对方: 晨光文具)", "-88.00")
    await _insert_bank_statement(cid, "bs-ins-rec", "2026-12-15", "转入-货款 (对方: 海南广联达通科技有限公司)", "20000.00")
    await _insert_bank_statement(cid, "bs-ins-sal", "2026-12-16", "转账支出 | 附言: 销售提成 (对方: 张三)", "-3500.00")

    ctx = ToolContext(user_id="owner-1", company_id=cid)
    res = await execute_tool(
        "inspect_reconciliation_exceptions",
        {"month": "2026-12", "limit": 99},
        ctx,
    )

    assert res["month"] == "2026-12"
    assert res["snapshotHash"]
    assert res["findingId"]
    assert res["summary"]["totalUnmatched"] == 3
    assert res["summary"]["autoReadyCount"] == 1
    assert res["summary"]["exceptionCount"] == 2
    assert res["summary"]["truncated"] is False

    by_id = {item["statementId"]: item for item in res["exceptions"]}
    assert set(by_id.keys()) == {"bs-ins-rec", "bs-ins-sal"}

    rec_exc = by_id["bs-ins-rec"]
    assert set(rec_exc["exceptionTypes"]) & {"difference_match", "partner_ambiguity"}
    assert "cross_partner_prepayment_pool" in rec_exc["exceptionTypes"]
    assert rec_exc["partnerContext"]["resolvedPartner"]["name"] == "海南广联达通科技有限公司"
    assert rec_exc["partnerContext"]["draftBalance"]["debit"] == "21200.00"
    assert any(p["name"] == "海南广联达通科技股份有限公司" for p in rec_exc["partnerContext"]["similarPartners"])
    assert any(p["name"] == "广州合利宝" and p["availableCredit"] == "15200.00" for p in rec_exc["partnerContext"]["publicPrepaymentPools"])
    assert rec_exc["questionsToClarify"]

    sal_exc = by_id["bs-ins-sal"]
    assert "missing_payroll_accrual" in sal_exc["exceptionTypes"]
    assert sal_exc["payrollContext"]["matchedEmployee"]["name"] == "张三"
    assert sal_exc["payrollContext"]["matchedEmployee"]["department"] == "销售部"
    assert "payroll_supplement_and_pay" in sal_exc["payrollContext"]["availableActions"]

    # Step 2 现场传 statement_ids 定向拉起（可显式包含任意未平流水）
    scoped = await execute_tool(
        "inspect_reconciliation_exceptions",
        {"month": "2026-12", "statement_ids": ["bs-ins-auto"]},
        ctx,
    )
    assert [item["statementId"] for item in scoped["exceptions"]] == ["bs-ins-auto"]


@pytest.mark.asyncio
async def test_propose_closing_bundle_fail_fast_rejects_duplicate_statement_invalid_partner_and_bad_direction(monkeypatch):
    """创建期 fail-fast：拒重复 statementId、跨租户/不存在 partnerId、方向冲突分类、非花名册员工、无效凭证。"""
    from agent.tools import ToolContext, execute_tool
    from core.errors import AccountingError
    from db.models import Partner
    from db.session import session_scope

    _mock_bank_llm(monkeypatch)
    cid = "c-bundle-failfast"
    other_cid = "c-bundle-other-tenant"
    await _setup_company(cid)
    await _setup_company(other_cid)

    async with session_scope() as session:
        session.add(
            Partner(
                id="pt-other-tenant",
                company_id=other_cid,
                code="C9999",
                name="其他租户客商",
                type="customer",
                is_active=True,
            )
        )

    await _insert_bank_statement(cid, "bs-ff-in", "2026-12-10", "货款收款 (对方: 甲公司)", "1000.00")
    await _insert_bank_statement(cid, "bs-ff-out", "2026-12-11", "转账支出 (对方: 非员工)", "-500.00")

    ctx = ToolContext(user_id="owner-1", company_id=cid)
    snap = await execute_tool("run_close_checks", {"month": "2026-12"}, ctx)
    finding_id = next(
        f["findingId"]
        for f in snap["findings"]
        if f["checkCode"] == "BOOK_TO_ACTUAL" and f.get("allowedRepairs")
    )
    snap_hash = snap["snapshotHash"]

    # 1. 重复 statementId
    with pytest.raises(ValueError, match="重复出现"):
        await execute_tool(
            "propose_closing_bundle",
            {
                "month": "2026-12",
                "snapshotHash": snap_hash,
                "findingId": finding_id,
                "operations": [
                    {"op": "classify_statement_with_partner", "statementId": "bs-ff-in", "category": "收回客户欠款", "reason": "r1"},
                    {"op": "classify_statement_with_partner", "statementId": "bs-ff-in", "category": "收回客户欠款", "reason": "r2"},
                ],
            },
            ctx,
        )

    # 2. 跨租户 partnerId 拦断
    with pytest.raises(AccountingError):
        await execute_tool(
            "propose_closing_bundle",
            {
                "month": "2026-12",
                "snapshotHash": snap_hash,
                "findingId": finding_id,
                "operations": [
                    {
                        "op": "classify_statement_with_partner",
                        "statementId": "bs-ff-in",
                        "category": "收回客户欠款",
                        "partnerId": "pt-other-tenant",
                        "reason": "跨租户测试",
                    }
                ],
            },
            ctx,
        )

    # 3. 收入流水选支出分类
    with pytest.raises(ValueError, match="不匹配"):
        await execute_tool(
            "propose_closing_bundle",
            {
                "month": "2026-12",
                "snapshotHash": snap_hash,
                "findingId": finding_id,
                "operations": [
                    {
                        "op": "classify_statement_with_partner",
                        "statementId": "bs-ff-in",
                        "category": "办公费",
                        "reason": "方向错误",
                    }
                ],
            },
            ctx,
        )

    # 4. 不在花名册的员工补提
    with pytest.raises(ValueError, match="花名册"):
        await execute_tool(
            "propose_closing_bundle",
            {
                "month": "2026-12",
                "snapshotHash": snap_hash,
                "findingId": finding_id,
                "operations": [
                    {
                        "op": "payroll_supplement_and_pay",
                        "statementId": "bs-ff-out",
                        "employeeName": "不存在的人",
                        "reason": "测试拦截",
                    }
                ],
            },
            ctx,
        )

    # 5. match_statement 引用不存在凭证
    with pytest.raises(ValueError, match="不存在"):
        await execute_tool(
            "propose_closing_bundle",
            {
                "month": "2026-12",
                "snapshotHash": snap_hash,
                "findingId": finding_id,
                "operations": [
                    {
                        "op": "match_statement",
                        "statementId": "bs-ff-in",
                        "entryIds": ["ent-nonexistent"],
                        "reason": "测试拦截",
                    }
                ],
            },
            ctx,
        )


@pytest.mark.asyncio
async def test_propose_closing_bundle_approve_executes_mixed_ops_under_single_snapshot_without_stale(monkeypatch):
    """混合修复包（match_statement + classify_statement_with_partner 显式改挂客商 + payroll_supplement_and_pay）
    在同一 snapshotHash 下一次确认执行：无 CLOSING_SNAPSHOT_STALE、无 SQLite 写锁死锁、幂等重入。"""
    from sqlalchemy import select
    from agent import actions as agent_actions
    from agent.tools import ToolContext, execute_tool
    from db.models import JournalEntry, JournalLine, Partner
    from db.session import session_scope
    from services.accounting_core_service import create_entry
    from services.database import get_conn
    from services.salary_service import create_employee

    _mock_bank_llm(monkeypatch)
    cid = "c-bundle-mixed"
    await _setup_company(cid)
    await create_employee(cid, "张三", "销售部", 5000, 0, hire_date="2026-10-01")

    async with session_scope() as session:
        target_partner = Partner(
            id="pt-mix-target",
            company_id=cid,
            code="C0010",
            name="真实客户甲有限公司",
            type="customer",
            is_active=True,
        )
        session.add(target_partner)
        # 一张待匹配发票凭证（1200.00）
        await create_entry(
            session,
            {
                "id": "ent-mix-match",
                "direction": "income",
                "amount": "1200.00",
                "title": "销项发票-乙客户",
                "category": "主营业务收入",
                "occurDate": "2026-12-03",
                "payer": "receivable",
                "source": "invoice_import",
                "buyerName": "乙客户",
                "voucherLines": {
                    "debit": [{"accountCode": "1122", "accountName": "应收账款", "amount": "1200.00"}],
                    "credit": [
                        {"accountCode": "5001", "accountName": "主营业务收入", "amount": "1200.00"},
                    ],
                },
            },
            company_id=cid,
            user_id="owner-1",
            request_id="req-mix-inv",
            confirm=False,
        )
        # 为真实客户甲准备期初应收 5000.00，避免反向余额
        open_je = JournalEntry(
            id="je-mix-open-ar",
            company_id=cid,
            entry_type="opening",
            status="posted",
            occurred_on=date(2026, 10, 1),
            period_start=date(2026, 10, 1),
            summary="期初应收-真实客户甲",
            created_by="owner-1",
            metadata_json={"source": "opening_balance"},
        )
        session.add(open_je)
        await session.flush()
        session.add_all(
            [
                JournalLine(
                    id="jl-mix-ar1",
                    journal_entry_id=open_je.id,
                    company_id=cid,
                    line_no=1,
                    direction="debit",
                    account_id=f"acct-{cid}-1122",
                    account_code="1122",
                    account_name="应收账款",
                    amount=Decimal("5000.00"),
                    auxiliary={"partner_id": target_partner.id, "partner_name": target_partner.name},
                ),
                JournalLine(
                    id="jl-mix-ar2",
                    journal_entry_id=open_je.id,
                    company_id=cid,
                    line_no=2,
                    direction="credit",
                    account_id=f"acct-{cid}-3001",
                    account_code="3001",
                    account_name="实收资本",
                    amount=Decimal("5000.00"),
                ),
            ]
        )

    await _insert_bank_statement(cid, "bs-mix-1", "2026-12-05", "货款收款 (对方: 乙客户)", "1200.00")
    await _insert_bank_statement(cid, "bs-mix-2", "2026-12-12", "代付货款 (对方: 第三方代付人)", "3000.00")
    await _insert_bank_statement(cid, "bs-mix-3", "2026-12-18", "转账支出 | 附言: 提成 (对方: 张三)", "-2500.00")

    ctx = ToolContext(user_id="owner-1", company_id=cid)
    inspect_res = await execute_tool("inspect_reconciliation_exceptions", {"month": "2026-12"}, ctx)
    bundle = await execute_tool(
        "propose_closing_bundle",
        {
            "month": "2026-12",
            "snapshotHash": inspect_res["snapshotHash"],
            "findingId": inspect_res["findingId"],
            "note": "老板确认后一次打包处理 3 笔疑难项",
            "operations": [
                {
                    "op": "match_statement",
                    "statementId": "bs-mix-1",
                    "entryIds": ["ent-mix-match"],
                    "reason": "匹配 12-03 乙客户销项发票",
                },
                {
                    "op": "classify_statement_with_partner",
                    "statementId": "bs-mix-2",
                    "category": "收回客户欠款",
                    "partnerId": "pt-mix-target",
                    "reason": "第三方代付，按确认改挂真实客户甲有限公司",
                },
                {
                    "op": "payroll_supplement_and_pay",
                    "statementId": "bs-mix-3",
                    "employeeName": "张三",
                    "reason": "本月漏计提销售提成，当月补提并发放",
                },
            ],
        },
        ctx,
    )

    assert bundle["actionType"] == "propose_closing_bundle"
    assert bundle["count"] == 3
    assert len(bundle["items"][1]["previewLines"]) >= 2

    approved = await agent_actions.approve_action(bundle["actionId"], user_id="owner-1", company_id=cid)
    assert approved["status"] == "approved"
    res = approved["result"]
    assert res["appliedCount"] == 3
    assert res["excludedCount"] == 0
    assert res["failedCount"] == 0

    # 验证 classify_statement_with_partner 在 JournalLine 上绑定了显式 partnerId
    classify_entry_id = res["items"][1]["entryId"]
    async with session_scope() as session:
        lines = (
            await session.execute(
                select(JournalLine).where(JournalLine.journal_entry_id == classify_entry_id)
            )
        ).scalars().all()
        partner_line = next(line for line in lines if line.account_code == "1122")
        assert partner_line.auxiliary["partner_id"] == "pt-mix-target"
        assert partner_line.auxiliary["partner_name"] == "真实客户甲有限公司"

    # 验证 3 笔流水全部完成关联（含 Phase 2 工资补提发放）
    conn = await get_conn()
    try:
        rows = await (
            await conn.execute(
                "SELECT id, matched_entry_id FROM bank_statements WHERE company_id = ? ORDER BY id",
                (cid,),
            )
        ).fetchall()
        matched_map = {r["id"]: r["matched_entry_id"] for r in rows}
    finally:
        await conn.close()
    assert matched_map["bs-mix-1"] == "ent-mix-match"
    assert matched_map["bs-mix-2"] == classify_entry_id
    assert matched_map["bs-mix-3"]

    # 幂等重入不重复入账
    again = await agent_actions.approve_action(bundle["actionId"], user_id="owner-1", company_id=cid)
    assert again["status"] == "approved"
    assert again["result"]["appliedCount"] == 3


@pytest.mark.asyncio
async def test_propose_closing_bundle_approve_with_payroll_settle_record_combo(monkeypatch):
    """修复包内 payroll_settle_record 支持同员工多笔银行流水合并核销工资表。"""
    from agent import actions as agent_actions
    from agent.tools import ToolContext, execute_tool
    from services.database import get_conn
    from services.rd_allocation_service import replace_salary_allocations
    from services.salary_service import (
        accrue_salary_sheet,
        create_employee,
        get_or_create_salary_sheet,
        update_salary_records,
    )

    _mock_bank_llm(monkeypatch)
    cid = "c-bundle-sal-combo"
    await _setup_company(cid)

    emp = await create_employee(cid, "李四", "技术部", 3000, 0, hire_date="2026-10-01")
    sheet = await get_or_create_salary_sheet(cid, "2026-12")
    rec_id = sheet["records"][0]["id"]
    await update_salary_records(
        cid,
        "2026-12",
        [
            {
                "id": rec_id,
                "employee_id": emp["id"],
                "employee_name": "李四",
                "base_salary": 3000,
                "bonus": 2000,
                "allowance": 0,
                "deduction": 0,
                "personal_social_security": 0,
                "personal_tax": 0,
                "company_social_security": 0,
            }
        ],
    )
    await replace_salary_allocations(cid, "owner-1", "2026-12", [])
    await accrue_salary_sheet(cid, "owner-1", "2026-12")

    await _insert_bank_statement(cid, "bs-sal-c1", "2026-12-20", "转账支出 | 附言: 工资 (对方: 李四)", "-3000.00")
    await _insert_bank_statement(cid, "bs-sal-c2", "2026-12-21", "转账支出 | 附言: 提成 (对方: 李四)", "-2000.00")

    ctx = ToolContext(user_id="owner-1", company_id=cid)
    snap = await execute_tool("run_close_checks", {"month": "2026-12"}, ctx)
    finding_id = next(
        f["findingId"]
        for f in snap["findings"]
        if f["checkCode"] == "BOOK_TO_ACTUAL" and f.get("allowedRepairs")
    )

    bundle = await execute_tool(
        "propose_closing_bundle",
        {
            "month": "2026-12",
            "snapshotHash": snap["snapshotHash"],
            "findingId": finding_id,
            "operations": [
                {
                    "op": "payroll_settle_record",
                    "statementIds": ["bs-sal-c1", "bs-sal-c2"],
                    "salaryMonth": "2026-12",
                    "recordId": rec_id,
                    "reason": "李四底薪+提成分两笔转账合并核销 12 月工资表",
                }
            ],
        },
        ctx,
    )
    approved = await agent_actions.approve_action(bundle["actionId"], user_id="owner-1", company_id=cid)
    assert approved["result"]["appliedCount"] == 1
    assert approved["result"]["failedCount"] == 0

    conn = await get_conn()
    try:
        rows = await (
            await conn.execute(
                "SELECT id, matched_entry_id FROM bank_statements WHERE company_id = ? ORDER BY id",
                (cid,),
            )
        ).fetchall()
        matched_map = {r["id"]: r["matched_entry_id"] for r in rows}
    finally:
        await conn.close()
    assert matched_map["bs-sal-c1"]
    assert matched_map["bs-sal-c2"]


@pytest.mark.asyncio
async def test_propose_closing_bundle_exclude_indexes_and_rejects_edits(monkeypatch):
    """确认卡支持 exclude_indexes 跳过取消勾选的行，且禁止传 edits 改金额/分类/分录。"""
    from agent import actions as agent_actions
    from agent.tools import ToolContext, execute_tool
    from services.database import get_conn

    _mock_bank_llm(monkeypatch)
    cid = "c-bundle-exclude"
    await _setup_company(cid)
    await _insert_bank_statement(cid, "bs-exc-1", "2026-12-08", "办公支出 (对方: 文具店)", "-120.00")
    await _insert_bank_statement(cid, "bs-exc-2", "2026-12-09", "服务收入 (对方: 客户A)", "800.00")

    ctx = ToolContext(user_id="owner-1", company_id=cid)
    snap = await execute_tool("run_close_checks", {"month": "2026-12"}, ctx)
    finding_id = next(
        f["findingId"]
        for f in snap["findings"]
        if f["checkCode"] == "BOOK_TO_ACTUAL" and f.get("allowedRepairs")
    )

    bundle = await execute_tool(
        "propose_closing_bundle",
        {
            "month": "2026-12",
            "snapshotHash": snap["snapshotHash"],
            "findingId": finding_id,
            "operations": [
                {
                    "op": "classify_statement_with_partner",
                    "statementId": "bs-exc-1",
                    "category": "办公费",
                    "reason": "办公文具采购",
                },
                {
                    "op": "classify_statement_with_partner",
                    "statementId": "bs-exc-2",
                    "category": "主营业务收入",
                    "reason": "客户服务收款",
                },
            ],
        },
        ctx,
    )

    # 1. edits 必须 422 拒绝
    with pytest.raises(HTTPException) as exc_info:
        await agent_actions.approve_action(
            bundle["actionId"],
            user_id="owner-1",
            company_id=cid,
            edits={"0": {"category": "差旅费"}},
        )
    assert exc_info.value.status_code == 422

    # 2. exclude_indexes=[1]：只执行第 0 行，第 1 行保持未匹配
    approved = await agent_actions.approve_action(
        bundle["actionId"],
        user_id="owner-1",
        company_id=cid,
        exclude_indexes=[1],
    )
    res = approved["result"]
    assert res["appliedCount"] == 1
    assert res["excludedCount"] == 1
    assert res["items"][0]["status"] == "applied"
    assert res["items"][1]["status"] == "excluded"

    conn = await get_conn()
    try:
        rows = await (
            await conn.execute(
                "SELECT id, matched_entry_id FROM bank_statements WHERE company_id = ? ORDER BY id",
                (cid,),
            )
        ).fetchall()
        matched_map = {r["id"]: r["matched_entry_id"] for r in rows}
    finally:
        await conn.close()
    assert matched_map["bs-exc-1"]
    assert not matched_map["bs-exc-2"]


@pytest.mark.asyncio
async def test_propose_closing_bundle_expires_on_stale_snapshot(monkeypatch):
    """创建修复包后账务发生变更，再点确认时必须报 CLOSING_SNAPSHOT_STALE (409) 并置为 expired。"""
    from agent import actions as agent_actions
    from agent.tools import ToolContext, execute_tool
    from core.errors import CLOSING_SNAPSHOT_STALE, AccountingError
    from db.session import session_scope
    from services.accounting_core_service import create_entry

    _mock_bank_llm(monkeypatch)
    cid = "c-bundle-stale"
    await _setup_company(cid)
    await _insert_bank_statement(cid, "bs-stale-1", "2026-12-08", "办公支出 (对方: 文具店)", "-120.00")

    ctx = ToolContext(user_id="owner-1", company_id=cid)
    snap = await execute_tool("run_close_checks", {"month": "2026-12"}, ctx)
    finding_id = next(
        f["findingId"]
        for f in snap["findings"]
        if f["checkCode"] == "BOOK_TO_ACTUAL" and f.get("allowedRepairs")
    )

    bundle = await execute_tool(
        "propose_closing_bundle",
        {
            "month": "2026-12",
            "snapshotHash": snap["snapshotHash"],
            "findingId": finding_id,
            "operations": [
                {
                    "op": "classify_statement_with_partner",
                    "statementId": "bs-stale-1",
                    "category": "办公费",
                    "reason": "办公采购",
                }
            ],
        },
        ctx,
    )

    # 期间发生新记账写入导致快照过期
    async with session_scope() as session:
        await create_entry(
            session,
            {
                "id": "ent-stale-mutator",
                "direction": "expense",
                "amount": "50.00",
                "title": "期间新增费用",
                "category": "办公费",
                "occurDate": "2026-12-10",
                "payer": "company_account",
                "source": "manual",
            },
            company_id=cid,
            user_id="owner-1",
            request_id="req-stale-mut",
            confirm=False,
        )

    with pytest.raises(AccountingError) as exc_info:
        await agent_actions.approve_action(bundle["actionId"], user_id="owner-1", company_id=cid)
    assert exc_info.value.code == CLOSING_SNAPSHOT_STALE
    assert exc_info.value.status_code == 409

    action = await agent_actions.get_action(bundle["actionId"], company_id=cid)
    assert action["status"] == "expired"


@pytest.mark.asyncio
async def test_loop_emits_action_and_blocks_viewer_for_closing_bundle(monkeypatch):
    """SSE loop 对 propose_closing_bundle 发出 action 事件，并拦断 viewer 角色。"""
    from agent.loop import VIEWER_BLOCKED_TOOLS, LoopContext, run_agent_stream
    from agent.mcp_server import MCP_READ_TOOLS, MCP_WRITE_TOOLS
    import agent.loop as loop_mod

    assert "propose_closing_bundle" in VIEWER_BLOCKED_TOOLS
    assert "inspect_reconciliation_exceptions" in MCP_READ_TOOLS
    assert "propose_closing_bundle" in MCP_WRITE_TOOLS

    cid = "c-bundle-loop"
    await _setup_company(cid)

    # 1. viewer 角色尝试调用 propose_closing_bundle 必须被拦截
    step_calls = 0

    async def fake_viewer_stream(*args, **kwargs):
        nonlocal step_calls
        step_calls += 1
        if step_calls == 1:
            yield {
                "type": "final",
                "content": "",
                "tool_calls": [
                    {
                        "id": "tc-1",
                        "name": "propose_closing_bundle",
                        "arguments": json.dumps({"month": "2026-12", "snapshotHash": "x", "findingId": "y", "operations": []}),
                    }
                ],
            }
        else:
            yield {"type": "final", "content": "无权限执行写操作。", "tool_calls": []}

    monkeypatch.setattr(loop_mod, "chat_tools_stream_async", fake_viewer_stream)
    viewer_events = [
        ev
        async for ev in run_agent_stream(
            LoopContext(user_id="viewer-1", company_id=cid, role="viewer"),
            [{"role": "user", "content": "帮我打包修复"}],
        )
    ]
    tool_res_ev = next(ev for ev in viewer_events if ev["type"] == "tool_result")
    assert tool_res_ev["ok"] is False
    assert not any(ev["type"] == "action" for ev in viewer_events)

    # 2. owner 角色执行成功时透传 action 事件
    from agent import actions as agent_actions

    action_row = await agent_actions.create_action(
        company_id=cid,
        user_id="owner-1",
        action_type="propose_closing_bundle",
        title="月度结账修复包",
        payload={"month": "2026-12", "items": [{"op": "match_statement", "statementId": "s1"}]},
        evidence={},
    )

    async def fake_execute_tool(name, arguments, ctx):
        return {"actionId": action_row["id"], "status": "pending"}

    owner_step = 0

    async def fake_owner_stream(*args, **kwargs):
        nonlocal owner_step
        owner_step += 1
        if owner_step == 1:
            yield {
                "type": "final",
                "content": "",
                "tool_calls": [
                    {
                        "id": "tc-2",
                        "name": "propose_closing_bundle",
                        "arguments": json.dumps({"month": "2026-12", "snapshotHash": "x", "findingId": "y", "operations": []}),
                    }
                ],
            }
        else:
            yield {"type": "final", "content": "修复包已生成，请确认。", "tool_calls": []}

    monkeypatch.setattr(loop_mod, "execute_tool", fake_execute_tool)
    monkeypatch.setattr(loop_mod, "chat_tools_stream_async", fake_owner_stream)
    owner_events = [
        ev
        async for ev in run_agent_stream(
            LoopContext(user_id="owner-1", company_id=cid, role="owner"),
            [{"role": "user", "content": "按刚刚确认的打包"}],
        )
    ]
    action_ev = next(ev for ev in owner_events if ev["type"] == "action")
    assert action_ev["action"]["id"] == action_row["id"]
    assert action_ev["action"]["actionType"] == "propose_closing_bundle"


@pytest.mark.asyncio
async def test_propose_closing_bundle_migration_check_constraint_allows_insert(tmp_path):
    """验证 Alembic 迁移 f3b9d1e5a7c2 在 SQLite 升级后允许写入 propose_closing_bundle，且降级恢复原约束。"""
    import importlib.util
    from pathlib import Path
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine, text
    from sqlalchemy.exc import IntegrityError

    db_path = tmp_path / "alembic_bundle.db"
    eng = create_engine(f"sqlite:///{db_path}")
    with eng.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE agent_actions ("
                "id VARCHAR(128) PRIMARY KEY, "
                "company_id VARCHAR(128) NOT NULL, "
                "user_id VARCHAR(128) NOT NULL, "
                "conversation_id VARCHAR(128), "
                "action_type VARCHAR(64) NOT NULL, "
                "title VARCHAR(255) NOT NULL DEFAULT '', "
                "payload JSON NOT NULL DEFAULT '{}', "
                "evidence JSON NOT NULL DEFAULT '{}', "
                "result JSON, "
                "status VARCHAR(16) NOT NULL DEFAULT 'pending', "
                "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                "resolved_at DATETIME, "
                "resolved_by VARCHAR(128), "
                "CONSTRAINT ck_agent_action_status CHECK (status IN ('pending','approved','rejected','expired')), "
                "CONSTRAINT ck_agent_action_type CHECK (action_type IN ('propose_voucher','propose_vouchers','propose_manual_voucher','propose_match','propose_accrual','propose_company_setup','propose_opening_balance'))"
                ")"
            )
        )

    mig_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "f3b9d1e5a7c2_agent_closing_bundle_action.py"
    )
    spec = importlib.util.spec_from_file_location("mig_f3b9d1e5a7c2", mig_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    with eng.begin() as conn:
        mctx = MigrationContext.configure(conn)
        with Operations.context(mctx):
            mod.upgrade()

    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO agent_actions (id, company_id, user_id, action_type, title, payload, evidence, status) "
                "VALUES ('act-mig-1', 'c-mig', 'u1', 'propose_closing_bundle', 'test', '{}', '{}', 'pending')"
            )
        )
        cnt = conn.execute(
            text("SELECT COUNT(*) FROM agent_actions WHERE id = 'act-mig-1'")
        ).scalar_one()
        assert cnt == 1
        conn.execute(text("DELETE FROM agent_actions WHERE id = 'act-mig-1'"))

    with eng.begin() as conn:
        mctx = MigrationContext.configure(conn)
        with Operations.context(mctx):
            mod.downgrade()

    with pytest.raises(IntegrityError):
        with eng.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO agent_actions (id, company_id, user_id, action_type, title, payload, evidence, status) "
                    "VALUES ('act-mig-2', 'c-mig', 'u1', 'propose_closing_bundle', 'test', '{}', '{}', 'pending')"
                )
            )
    eng.dispose()
