# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""受控手工调账 / 科目重分类凭证 + Copilot propose_manual_voucher 闭环测试。"""
from __future__ import annotations

from datetime import date

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from agent import actions as agent_actions
from agent.tools import ToolContext, _propose_manual_voucher
from core.errors import AccountingError, PERIOD_CLOSED, UNBALANCED_ENTRY
from db.base import Base
import db.models  # noqa: F401
from db.models import AccountingPeriod, ChartAccount, Partner
from db.session import get_engine, session_scope
from services.accounting_core_service import (
    ensure_tenant,
    get_journal,
    issue_step_up_token,
    serialize_journal,
)
from services.auxiliary_ledger_service import query_auxiliary_balances
from services.ledger_book_service import build_ledger_book
from services.manual_voucher_service import create_manual_voucher
from services.opening_balance_service import save_opening_balances


async def _ensure_schema() -> None:
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


@pytest.mark.asyncio
async def test_manual_adjustment_reclassifies_opening_ar_to_alipay_pending():
    """复现期初误挂 1122-支付宝账户 3724.74：经当期调账凭证调至 1012002，原期初不变且往来归零。"""
    await _ensure_schema()
    cid = "c-manual-adj-opening"
    uid = "owner-1"

    async with session_scope() as session:
        await ensure_tenant(session, cid, uid)
        token = await issue_step_up_token(
            session, company_id=cid, user_id=uid, action="adjust_opening_balance"
        )
        await save_opening_balances(
            cid,
            2026,
            [
                {
                    "account_code": "1122",
                    "account_name": "应收账款",
                    "partner_name": "支付宝账户",
                    "debit_balance": "3724.74",
                    "credit_balance": "0.00",
                },
                {
                    "account_code": "3001",
                    "account_name": "实收资本",
                    "debit_balance": "0.00",
                    "credit_balance": "3724.74",
                },
            ],
            user_id=uid,
            step_up_token=token,
            start_period="2026-10",
            request_id="req-open-manual-adj",
            session=session,
        )

    bal_before = await query_auxiliary_balances(cid, "partner", "2026-10", include_zero=True)
    alipay_row = next(r for r in bal_before["items"] if r["itemName"] == "支付宝账户")
    assert alipay_row["closing"] == "3724.74"

    async with session_scope() as session:
        entry = await create_manual_voucher(
            session,
            title="重分类期初支付宝应收至待结算",
            occur_date="2026-12-10",
            reason="原期初导入误挂 1122 应收账款，调至 1012002 支付宝待结算",
            lines=[
                {"direction": "debit", "accountCode": "1012002", "amount": "3724.74"},
                {
                    "direction": "credit",
                    "accountCode": "1122",
                    "amount": "3724.74",
                    "auxiliary": {"partner_id": alipay_row["itemId"]},
                },
            ],
            company_id=cid,
            user_id=uid,
            request_id="req-manual-adj-1",
            source="agent_manual_adjustment",
        )
        payload = await serialize_journal(session, entry)
        opening_entry = await get_journal(session, f"opening-{cid}-2026", company_id=cid)

    assert entry.status == "posted"
    assert entry.entry_type == "standard"
    assert opening_entry.status == "posted"
    assert payload["direction"] == "owner_transfer"
    assert payload["category"] == "科目调账"
    assert payload["voucherLines"]["debit"][0]["accountCode"] == "1012002"
    assert payload["voucherLines"]["debit"][0]["amount"] == "3724.74"
    assert payload["voucherLines"]["credit"][0]["accountCode"] == "1122"
    assert payload["voucherLines"]["credit"][0]["auxiliary"]["partner_name"] == "支付宝账户"

    bal_after = await query_auxiliary_balances(cid, "partner", "2026-12", include_zero=True)
    alipay_after = next(r for r in bal_after["items"] if r["itemName"] == "支付宝账户")
    assert alipay_after["closing"] == "0.00"

    book_1012002 = await build_ledger_book(cid, month="2026-12", account_code="1012002")
    assert book_1012002["details"][0]["closingAbs"] == "3724.74"
    assert book_1012002["details"][0]["closingDirection"] == "debit"


@pytest.mark.asyncio
async def test_manual_adjustment_supports_multiline_and_rejects_invalid():
    """支持 1 借 2 贷与同科目不同往来重分类；拒绝不平、容器科目、停用科目、3103 与完全自抵消。"""
    await _ensure_schema()
    cid = "c-manual-adj-guards"
    uid = "owner-1"

    async with session_scope() as session:
        await ensure_tenant(session, cid, uid)
        p_a = Partner(id="pt-adj-a", company_id=cid, code="CA01", name="客商甲", type="customer", is_active=True)
        p_b = Partner(id="pt-adj-b", company_id=cid, code="CB01", name="客商乙", type="customer", is_active=True)
        session.add_all([p_a, p_b])
        await session.flush()

        # 1) 1 借 2 贷多行调账凭证通过
        multi = await create_manual_voucher(
            session,
            title="拆分应收至两家平台待结算",
            occur_date="2026-10-15",
            reason="按实际通道拆分",
            lines=[
                {"direction": "debit", "accountCode": "1012002", "amount": "60.00"},
                {"direction": "debit", "accountCode": "1012001", "amount": "40.00"},
                {
                    "direction": "credit",
                    "accountCode": "1122",
                    "amount": "100.00",
                    "auxiliary": {"partner_id": p_a.id},
                },
            ],
            company_id=cid,
            user_id=uid,
            request_id="req-multi-1",
        )
        assert multi.status == "posted"

        # 2) 同科目不同往来单位重分类允许通过
        partner_reclass = await create_manual_voucher(
            session,
            title="往来单位重分类",
            occur_date="2026-10-16",
            reason="错挂客商甲调整为客商乙",
            lines=[
                {"direction": "debit", "accountCode": "1122", "amount": "50.00", "auxiliary": {"partner_id": p_b.id}},
                {"direction": "credit", "accountCode": "1122", "amount": "50.00", "auxiliary": {"partner_id": p_a.id}},
            ],
            company_id=cid,
            user_id=uid,
            request_id="req-partner-reclass",
        )
        assert partner_reclass.status == "posted"

        # 3) 借贷不平 -> 422
        with pytest.raises(AccountingError) as exc_unbalanced:
            await create_manual_voucher(
                session,
                title="不平凭证",
                occur_date="2026-10-16",
                reason="测试",
                lines=[
                    {"direction": "debit", "accountCode": "1012002", "amount": "100.00"},
                    {"direction": "credit", "accountCode": "1122", "amount": "90.00"},
                ],
                company_id=cid,
                user_id=uid,
                request_id="req-unbalanced",
            )
        assert exc_unbalanced.value.code == UNBALANCED_ENTRY

        # 4) 容器科目 1221 -> 422
        with pytest.raises(AccountingError) as exc_container:
            await create_manual_voucher(
                session,
                title="容器科目",
                occur_date="2026-10-16",
                reason="测试",
                lines=[
                    {"direction": "debit", "accountCode": "1221", "amount": "100.00"},
                    {"direction": "credit", "accountCode": "1122", "amount": "100.00"},
                ],
                company_id=cid,
                user_id=uid,
                request_id="req-container",
            )
        assert exc_container.value.code == "INVALID_ACCOUNT"

        # 5) 停用科目 -> 422
        acct_1012001 = (
            await session.execute(
                select(ChartAccount).where(ChartAccount.company_id == cid, ChartAccount.code == "1012001")
            )
        ).scalar_one()
        acct_1012001.is_active = False
        await session.flush()
        with pytest.raises(AccountingError) as exc_inactive:
            await create_manual_voucher(
                session,
                title="停用科目",
                occur_date="2026-10-16",
                reason="测试",
                lines=[
                    {"direction": "debit", "accountCode": "1012001", "amount": "100.00"},
                    {"direction": "credit", "accountCode": "1122", "amount": "100.00"},
                ],
                company_id=cid,
                user_id=uid,
                request_id="req-inactive",
            )
        assert exc_inactive.value.code == "INVALID_ACCOUNT"

        # 6) 禁止 3103 本年利润 -> 422
        with pytest.raises(AccountingError) as exc_3103:
            await create_manual_voucher(
                session,
                title="禁选科目",
                occur_date="2026-10-16",
                reason="测试",
                lines=[
                    {"direction": "debit", "accountCode": "3103", "amount": "100.00"},
                    {"direction": "credit", "accountCode": "1122", "amount": "100.00"},
                ],
                company_id=cid,
                user_id=uid,
                request_id="req-3103",
            )
        assert exc_3103.value.code == "MANUAL_VOUCHER_ACCOUNT_FORBIDDEN"

        # 7) 同科目同辅助完全自抵消 -> 422
        with pytest.raises(AccountingError) as exc_self_offset:
            await create_manual_voucher(
                session,
                title="完全自抵消",
                occur_date="2026-10-16",
                reason="测试",
                lines=[
                    {"direction": "debit", "accountCode": "1122", "amount": "50.00", "auxiliary": {"partner_id": p_a.id}},
                    {"direction": "credit", "accountCode": "1122", "amount": "50.00", "auxiliary": {"partner_id": p_a.id}},
                ],
                company_id=cid,
                user_id=uid,
                request_id="req-self-offset",
            )
        assert exc_self_offset.value.code == "SELF_OFFSET_VOUCHER"


@pytest.mark.asyncio
async def test_manual_adjustment_respects_closed_period_and_backfill():
    """已关账期间默认拦截；显式 allow_backfill + backfill_reason 才补记到开放期间。"""
    await _ensure_schema()
    cid = "c-manual-adj-closed"
    uid = "owner-1"

    async with session_scope() as session:
        await ensure_tenant(session, cid, uid)
        session.add(AccountingPeriod(company_id=cid, period_start=date(2026, 9, 1), status="closed"))
        session.add(AccountingPeriod(company_id=cid, period_start=date(2026, 10, 1), status="open"))
        await session.flush()

        with pytest.raises(AccountingError) as exc_closed:
            await create_manual_voucher(
                session,
                title="关账月份调账",
                occur_date="2026-09-25",
                reason="9 月错挂科目调整",
                lines=[
                    {"direction": "debit", "accountCode": "1012002", "amount": "200.00"},
                    {"direction": "credit", "accountCode": "1122", "amount": "200.00"},
                ],
                company_id=cid,
                user_id=uid,
                request_id="req-closed-1",
            )
        assert exc_closed.value.code == PERIOD_CLOSED

        backfilled = await create_manual_voucher(
            session,
            title="关账月份调账",
            occur_date="2026-09-25",
            reason="9 月错挂科目调整",
            lines=[
                {"direction": "debit", "accountCode": "1012002", "amount": "200.00"},
                {"direction": "credit", "accountCode": "1122", "amount": "200.00"},
            ],
            company_id=cid,
            user_id=uid,
            request_id="req-closed-backfill",
            allow_backfill=True,
            backfill_reason="9 月已关账，当期发现并补记到 10 月",
        )
        assert backfilled.status == "posted"
        assert backfilled.period_start == date(2026, 10, 1)
        assert backfilled.occurred_on == date(2026, 9, 25)
        assert backfilled.summary.startswith("补记2026-09｜")


@pytest.mark.asyncio
async def test_manual_adjustment_does_not_attach_owner_partner_on_2241():
    """借/贷 2241 未指定往来时，不得因为走通用管道而被误挂老板个人档案。"""
    await _ensure_schema()
    cid = "c-manual-adj-2241"
    uid = "owner-1"

    async with session_scope() as session:
        await ensure_tenant(session, cid, uid)
        entry = await create_manual_voucher(
            session,
            title="清理其他应付款重分类",
            occur_date="2026-10-18",
            reason="暂收款重分类",
            lines=[
                {"direction": "debit", "accountCode": "2241", "amount": "300.00"},
                {"direction": "credit", "accountCode": "2202", "amount": "300.00"},
            ],
            company_id=cid,
            user_id=uid,
            request_id="req-2241-no-owner",
        )
        payload = await serialize_journal(session, entry)

    assert not payload["voucherLines"]["debit"][0].get("auxiliary")


@pytest.mark.asyncio
async def test_copilot_propose_manual_voucher_prevalidate_and_approve():
    """Copilot 工具先做服务端预检（错科目直接拒绝），合法分录带 partner_name 解析出权威 ID 并审批入账。"""
    await _ensure_schema()
    cid = "c-copilot-manual-adj"
    uid = "owner-1"

    async with session_scope() as session:
        await ensure_tenant(session, cid, uid)
        session.add(
            Partner(
                id="pt-alipay-copilot",
                company_id=cid,
                code="P-ALI",
                name="支付宝账户",
                type="customer",
                is_active=True,
            )
        )
        await session.flush()

    ctx = ToolContext(user_id=uid, company_id=cid)

    # 1) 预检拦截：容器科目 1221 直接报错，不产生脏动作卡
    with pytest.raises(AccountingError) as exc_bad:
        await _propose_manual_voucher(
            ctx,
            title="错误测试",
            occur_date="2026-12-10",
            reason="测试拦截",
            lines=[
                {"direction": "debit", "account_code": "1221", "amount": 100},
                {"direction": "credit", "account_code": "1122", "amount": 100},
            ],
        )
    assert exc_bad.value.code == "INVALID_ACCOUNT"

    # 2) 合法起草：按 partner_name 解析出权威 partner_id 与 accountName
    proposed = await _propose_manual_voucher(
        ctx,
        title="期初支付宝应收转入待结算",
        occur_date="2026-12-10",
        reason="原期初导入科目记错，调至 1012002",
        lines=[
            {"direction": "debit", "account_code": "1012002", "amount": 3724.74},
            {
                "direction": "credit",
                "account_code": "1122",
                "amount": 3724.74,
                "partner_name": "支付宝账户",
            },
        ],
        note="资产内部一进一出，不影响利润和增值税。",
    )
    assert proposed["status"] == "pending"
    assert proposed["amount"] == "3724.74"
    assert proposed["lines"][1]["auxiliary"]["partner_id"] == "pt-alipay-copilot"
    assert proposed["lines"][1]["auxiliary"]["partner_name"] == "支付宝账户"

    # 3) 拒绝携带 edits 修改分录
    with pytest.raises(HTTPException) as exc_edit:
        await agent_actions.approve_action(
            proposed["actionId"],
            user_id=uid,
            company_id=cid,
            edits={"0": {"amount": 1}},
        )
    assert exc_edit.value.status_code == 422

    # 4) 正常审批入账 + 幂等重放
    approved = await agent_actions.approve_action(
        proposed["actionId"], user_id=uid, company_id=cid
    )
    assert approved["status"] == "approved"
    assert approved["result"]["voucherStatus"] == "posted"
    assert approved["result"]["voucherRef"]

    replayed = await agent_actions.approve_action(
        proposed["actionId"], user_id=uid, company_id=cid
    )
    assert replayed["status"] == "approved"
    assert replayed["result"]["entryId"] == approved["result"]["entryId"]
