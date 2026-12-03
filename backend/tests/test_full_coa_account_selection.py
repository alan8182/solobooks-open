# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""结账第二步全部会计科目搜索与入账/预览回归测试。

验证从常见分类外选入全部末级会计科目（如 5601006 销售费用-差旅费、5111 投资收益、
2001 短期借款）时，voucher-preview、draft update、已过账自动红冲重记与 save_entry
（银行确认入账路径）都按所选科目落账，且禁选/反方向/同科目自冲均被 422 拦下。
"""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from core.errors import AccountingError
from db.base import Base
from db.models import JournalEntry, JournalLine
import db.models  # noqa: F401
from services import entry_service
from services.accounting_core_service import (
    create_entry,
    preview_voucher_lines,
    update_draft,
)


@pytest.fixture
async def coa_sessions():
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


@pytest.mark.asyncio
async def test_voucher_preview_honors_explicit_coa_account_code(coa_sessions):
    async with coa_sessions() as session:
        async with session.begin():
            await create_entry(
                session,
                {
                    "id": "coa-preview-1",
                    "direction": "expense",
                    "amount": "320.00",
                    "title": "销售出差高铁票",
                    "category": "差旅费",
                    "occurDate": "2026-08-18",
                    "sourceType": "manual",
                },
                company_id="c-coa",
                user_id="owner",
                request_id="req-create",
                confirm=False,
            )

        preview = await preview_voucher_lines(
            session,
            "coa-preview-1",
            company_id="c-coa",
            category="销售费用-差旅费",
            account_code="5601006",
            account_name="销售费用-差旅费",
        )
        assert preview["debit"] == [
            {
                "accountCode": "5601006",
                "accountName": "销售费用-差旅费",
                "amount": "320.00",
            }
        ]
        assert preview["credit"][0]["accountCode"] == "1002"


@pytest.mark.asyncio
async def test_update_draft_explicit_coa_account_and_clears_stale_on_category_change(coa_sessions):
    async with coa_sessions() as session:
        async with session.begin():
            await create_entry(
                session,
                {
                    "id": "coa-draft-1",
                    "direction": "expense",
                    "amount": "200.00",
                    "title": "销售出差打车",
                    "category": "差旅费",
                    "occurDate": "2026-08-18",
                    "sourceType": "manual",
                },
                company_id="c-coa",
                user_id="owner",
                request_id="req-create",
                confirm=False,
            )

    async with coa_sessions() as session:
        async with session.begin():
            await update_draft(
                session,
                "coa-draft-1",
                {
                    "category": "销售费用-差旅费",
                    "accountCode": "5601006",
                    "accountName": "销售费用-差旅费",
                },
                company_id="c-coa",
                user_id="owner",
                request_id="req-upd-coa",
            )
        lines = await _lines(session, "coa-draft-1")
        assert [(l.direction, l.account_code, l.account_name) for l in lines] == [
            ("debit", "5601006", "销售费用-差旅费"),
            ("credit", "1002", "银行存款"),
        ]

    # 切回常见分类且不带 accountCode 时，旧的 5601006 必须被清掉，按办公费落 5602004
    async with coa_sessions() as session:
        async with session.begin():
            await update_draft(
                session,
                "coa-draft-1",
                {"category": "办公费"},
                company_id="c-coa",
                user_id="owner",
                request_id="req-upd-std",
            )
        lines_after = await _lines(session, "coa-draft-1")
        assert [(l.direction, l.account_code) for l in lines_after] == [
            ("debit", "5602004"),
            ("credit", "1002"),
        ]


@pytest.mark.asyncio
async def test_posted_auto_reverse_repost_honors_explicit_coa_and_skips_unchanged(coa_sessions):
    async with coa_sessions() as session:
        async with session.begin():
            posted = await create_entry(
                session,
                {
                    "id": "coa-posted-1",
                    "direction": "expense",
                    "amount": "500.00",
                    "title": "市场参展费",
                    "category": "差旅费",
                    "occurDate": "2026-08-18",
                    "sourceType": "manual",
                },
                company_id="c-coa",
                user_id="owner",
                request_id="req-create",
                confirm=True,
            )
            assert posted.status == "posted"

    async with coa_sessions() as session:
        async with session.begin():
            reposted = await update_draft(
                session,
                "coa-posted-1",
                {
                    "category": "销售费用-差旅费",
                    "accountCode": "5601006",
                    "accountName": "销售费用-差旅费",
                    "autoReverseRepost": True,
                },
                company_id="c-coa",
                user_id="owner",
                request_id="req-repost",
            )
        assert reposted.id != "coa-posted-1"
        assert reposted.status == "posted"
        reposted_lines = await _lines(session, reposted.id)
        assert reposted_lines[0].account_code == "5601006"
        assert reposted_lines[0].account_name == "销售费用-差旅费"

    # 再次以相同分类与科目保存，不应重复红冲
    async with coa_sessions() as session:
        async with session.begin():
            unchanged = await update_draft(
                session,
                reposted.id,
                {
                    "category": "销售费用-差旅费",
                    "accountCode": "5601006",
                    "accountName": "销售费用-差旅费",
                    "autoReverseRepost": True,
                },
                company_id="c-coa",
                user_id="owner",
                request_id="req-noop",
            )
        assert unchanged.id == reposted.id
        reversals = (
            await session.execute(
                select(JournalEntry).where(
                    JournalEntry.company_id == "c-coa",
                    JournalEntry.entry_type == "reversal",
                )
            )
        ).scalars().all()
        assert len(reversals) == 1


@pytest.mark.asyncio
async def test_bank_confirm_new_honors_explicit_coa_account_for_expense_and_income(coa_sessions, monkeypatch):
    @asynccontextmanager
    async def _mem_scope():
        async with coa_sessions() as s:
            async with s.begin():
                yield s

    monkeypatch.setattr(entry_service, "session_scope", _mem_scope)

    exp_saved = await entry_service.save_entry(
        {
            "id": "bank-coa-exp",
            "direction": "expense",
            "amount": 180,
            "title": "销售差旅报销",
            "category": "销售费用-差旅费",
            "accountCode": "5601006",
            "accountName": "销售费用-差旅费",
            "payer": "company_account",
            "occurDate": "2026-08-18",
        },
        user_id="owner",
        company_id="c-coa",
    )
    assert exp_saved["voucherLines"]["debit"][0]["accountCode"] == "5601006"
    assert exp_saved["voucherLines"]["credit"][0]["accountCode"] == "1002"

    inc_saved = await entry_service.save_entry(
        {
            "id": "bank-coa-inc",
            "direction": "income",
            "amount": 10000,
            "title": "银行短期借款到账",
            "category": "短期借款",
            "accountCode": "2001",
            "accountName": "短期借款",
            "payer": "company_account",
            "occurDate": "2026-08-18",
        },
        user_id="owner",
        company_id="c-coa",
    )
    assert inc_saved["voucherLines"]["debit"][0]["accountCode"] == "1002"
    assert inc_saved["voucherLines"]["credit"][0]["accountCode"] == "2001"


@pytest.mark.asyncio
async def test_explicit_coa_account_guards(coa_sessions):
    async with coa_sessions() as session:
        async with session.begin():
            await create_entry(
                session,
                {
                    "id": "coa-guard-exp",
                    "direction": "expense",
                    "amount": "100.00",
                    "title": "测试费用",
                    "category": "办公费",
                    "occurDate": "2026-08-18",
                    "sourceType": "manual",
                },
                company_id="c-coa",
                user_id="owner",
                request_id="req-g1",
                confirm=False,
            )
            await create_entry(
                session,
                {
                    "id": "coa-guard-inc",
                    "direction": "income",
                    "amount": "100.00",
                    "title": "测试收入",
                    "category": "主营业务收入",
                    "occurDate": "2026-08-18",
                    "sourceType": "manual",
                },
                company_id="c-coa",
                user_id="owner",
                request_id="req-g2",
                confirm=False,
            )

        # 禁选科目（1002 银行存款 / 3103 本年利润 / 430100101 研发明细 / 1221 容器）
        for forbidden_code in ("1002", "3103", "430100101", "1221"):
            with pytest.raises(AccountingError) as exc:
                await preview_voucher_lines(
                    session,
                    "coa-guard-exp",
                    company_id="c-coa",
                    category="自定义科目",
                    account_code=forbidden_code,
                )
            assert exc.value.code == "ACCOUNT_NOT_SELECTABLE"

        # 方向不匹配（付款选 5001 主营业务收入 / 收款选 5601006 差旅费）
        with pytest.raises(AccountingError) as exc_exp:
            await preview_voucher_lines(
                session,
                "coa-guard-exp",
                company_id="c-coa",
                category="主营业务收入",
                account_code="5001",
            )
        assert exc_exp.value.code == "INVALID_ACCOUNT_DIRECTION"

        with pytest.raises(AccountingError) as exc_inc:
            await preview_voucher_lines(
                session,
                "coa-guard-inc",
                company_id="c-coa",
                category="销售费用-差旅费",
                account_code="5601006",
            )
        assert exc_inc.value.code == "INVALID_ACCOUNT_DIRECTION"

        # 借贷同科目自冲（收款选 1122 应收账款 + 未收款挂账 -> 借1122/贷1122）
        with pytest.raises(AccountingError) as exc_self:
            await preview_voucher_lines(
                session,
                "coa-guard-inc",
                company_id="c-coa",
                category="应收账款",
                account_code="1122",
                payment_status="unpaid",
            )
        assert exc_self.value.code == "SAME_ACCOUNT_SELF_OFFSET"
