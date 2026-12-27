# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""垫付报销流水 → 冲减本人 2241 其他应付款余额。

回归 2026-11：杨云飞建账前已入账的其他应付款 ¥35,096.72，建账后支付报销
¥104.30 时 AI 建议「员工报销」落 122103 其他应收款，把应付款付成了应收款。
现在只要有该人 2241 贷方余额且足以覆盖付款，就把建议纠正为
「员工垫付报销」→ 借 2241 / 贷 1002，并在卡片上展示可冲减余额。
"""
import sqlite3
from datetime import date
from decimal import Decimal

import pytest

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
        company.payload = {**(company.payload or {}), "taxId": "91330100MA2TEST001"}


async def _post_personal_payable(company_id: str, person: str, amount: str) -> None:
    """直接落一条已过账的「借 1002 / 贷 2241-某人」期初垫付凭证。"""
    from sqlalchemy import select

    from db.models import ChartAccount, JournalEntry, JournalLine
    from db.session import session_scope

    async with session_scope() as session:
        async def _account(code: str) -> ChartAccount:
            return (
                await session.execute(
                    select(ChartAccount).where(
                        ChartAccount.company_id == company_id,
                        ChartAccount.code == code,
                    )
                )
            ).scalar_one()

        bank = await _account("1002")
        payable = await _account("2241")
        entry = JournalEntry(
            id=f"opening-payable-{company_id}",
            company_id=company_id,
            voucher_no="VOU-OPEN-0001",
            occurred_on=date(2026, 9, 15),
            period_start=date(2026, 9, 1),
            summary=f"{person}垫付（建账前）",
            status="posted",
            entry_type="opening",
            created_by="owner-1",
            metadata_json={},
        )
        session.add(entry)
        await session.flush()
        session.add(JournalLine(
            journal_entry_id=entry.id,
            company_id=company_id,
            line_no=1,
            account_id=bank.id,
            account_code="1002",
            account_name="银行存款",
            direction="debit",
            amount=Decimal(amount),
            auxiliary={},
        ))
        session.add(JournalLine(
            journal_entry_id=entry.id,
            company_id=company_id,
            line_no=2,
            account_id=payable.id,
            account_code="2241",
            account_name="其他应付款",
            direction="credit",
            amount=Decimal(amount),
            auxiliary={"partner_id": "p-yang", "partner_name": person},
        ))


async def _raise_payable_suggestion(company_id: str, person: str, amount: str, category: str = "员工报销"):
    from services.bank_service import (
        _enrich_advance_payable_suggestions,
        _person_payable_balances,
    )

    balances = await _person_payable_balances(company_id)
    suggestions = [{
        "statementId": "stmt-reimburse-1",
        "statement": {
            "date": "2026-11-20",
            "description": f"移动支付 | 报销 (对方: {person})",
            "amount": Decimal(amount),
            "balance": "18303.83",
        },
        "type": "new",
        "suggestedEntry": {
            "direction": "expense",
            "category": category,
            "accountCode": "122103",
            "accountName": "其他应收款-员工往来",
            "title": "报销顺丰快递费",
        },
        "confidence": 0.9,
        "reason": "摘要含报销",
    }]
    await _enrich_advance_payable_suggestions(company_id, suggestions)
    return balances, suggestions[0]


@pytest.mark.asyncio
async def test_advance_payable_offsets_existing_payable():
    """有本人 2241 余额且金额可覆盖：改为冲减应付，并带出可冲减证据。"""
    company_id = "c-adv-payable-hit"
    await _setup_company(company_id)
    await _post_personal_payable(company_id, "杨云飞", "35096.72")

    balances, sug = await _raise_payable_suggestion(company_id, "杨云飞", "-104.30")

    assert balances["杨云飞"]["available"] == Decimal("35096.72")
    entry = sug["suggestedEntry"]
    assert entry["direction"] == "owner_transfer"
    assert entry["category"] == "员工垫付报销"
    assert entry["accountCode"] == "2241"
    assert sug["advancePayable"] == {
        "counterparty": "杨云飞",
        "accountCode": "2241",
        "accountName": "其他应付款",
        "available": "35096.72",
        "kind": "opening",
        "sources": [{
            "entryId": "opening-payable-c-adv-payable-hit",
            "voucherRef": "VOU-OPEN-0001",
            "date": "2026-09-15",
            "entryType": "opening",
            "amount": Decimal("35096.72"),
            "label": "建账时带入",
        }],
        "original": {
            "direction": "expense",
            "category": "员工报销",
            "accountCode": "122103",
            "accountName": "其他应收款-员工往来",
            "title": "报销顺丰快递费",
        },
    }
    assert "35096.72" in sug["reason"]
    assert sug["rule"] == "advance_payable"
    # 改的是资产→负债科目，必须逐笔确认，不能混进批量或沉淀为自动规则。
    assert sug["requiresReview"] is True

    # 已经是股东垫付分类时保留标签（同一 2241），不要改叫员工垫付
    _balances2, sug2 = await _raise_payable_suggestion(
        company_id, "杨云飞", "-104.30", category="股东垫付报销"
    )
    assert sug2["suggestedEntry"]["category"] == "股东垫付报销"
    assert sug2["suggestedEntry"]["direction"] == "owner_transfer"


@pytest.mark.asyncio
async def test_advance_payable_requires_enough_balance():
    """付款金额超过可冲余额：不自动改分类，仍交给用户确认。"""
    company_id = "c-adv-payable-short"
    await _setup_company(company_id)
    await _post_personal_payable(company_id, "杨云飞", "50.00")

    _balances, sug = await _raise_payable_suggestion(company_id, "杨云飞", "-104.30")

    assert sug["suggestedEntry"]["category"] == "员工报销"
    assert sug["suggestedEntry"].get("direction") == "expense"
    assert "advancePayable" not in sug


@pytest.mark.asyncio
async def test_advance_payable_requires_existing_person_balance():
    """账上没有这个人的应付：不能凭「报销」二字把费用直接冲成负债。"""
    company_id = "c-adv-payable-miss"
    await _setup_company(company_id)
    await _post_personal_payable(company_id, "杨云飞", "1000.00")

    _balances, sug = await _raise_payable_suggestion(company_id, "王源源", "-104.30")

    assert sug["suggestedEntry"]["category"] == "员工报销"
    assert "advancePayable" not in sug


@pytest.mark.asyncio
async def test_advance_payable_consumes_balance_once_per_payload():
    """同一批里同一人两笔：合计不得超过余额，第二笔按剩余额度判断。"""
    from services.bank_service import _enrich_advance_payable_suggestions

    company_id = "c-adv-payable-multi"
    await _setup_company(company_id)
    await _post_personal_payable(company_id, "杨云飞", "100.00")

    def _sug(stmt_id: str, amount: str) -> dict:
        return {
            "statementId": stmt_id,
            "statement": {
                "date": "2026-11-20",
                "description": "报销 (对方: 杨云飞)",
                "amount": Decimal(amount),
            },
            "type": "new",
            "suggestedEntry": {"direction": "expense", "category": "员工报销"},
            "confidence": 0.9,
        }

    suggestions = [_sug("s1", "-60.00"), _sug("s2", "-60.00")]
    await _enrich_advance_payable_suggestions(company_id, suggestions)

    assert suggestions[0]["suggestedEntry"]["category"] == "员工垫付报销"
    # 第一笔冲 60 后只剩 40，第二笔 60 超了，不能继续改分类
    assert suggestions[1]["suggestedEntry"]["category"] == "员工报销"
    assert "advancePayable" not in suggestions[1]


@pytest.mark.asyncio
async def test_boss_counterparty_payment_suggests_boss_reimbursement():
    """付款对手方是业主（老板）且名下有余额：摘要没有报销字样也建议还垫付款。

    生产原型（2026-10 杨云飞 ¥434）：期初挂「其他应付款-杨云飞」，公户还钱时
    AI 按记忆规则建议「业务招待费」——费用已在建账前入过账，照建议确认会把
    同一笔费用记两遍。老板身份（employees.is_owner）+ 名下 2241 余额是实据，
    建议层据此把建议改写为「股东垫付报销」冲减应付，且逐笔确认不自动入账。
    """
    from services import salary_service
    from services.database import get_conn
    from services.bank_service import _enrich_advance_payable_suggestions

    company_id = "c-adv-payable-boss"
    await _setup_company(company_id)
    await _post_personal_payable(company_id, "杨云飞", "434.00")
    await salary_service._ensure_schema()
    conn = await get_conn()
    try:
        await conn.execute(
            "INSERT INTO employees (id, company_id, name, department, is_owner, is_active, created_at, updated_at) "
            "VALUES ('emp-boss-1', ?, '杨云飞', '', 1, 1, '2026-09-01', '2026-09-01')",
            (company_id,),
        )
        await conn.commit()
    finally:
        await conn.close()

    # 与生产同形：摘要只有「吃饭」，分类是记忆规则的「业务招待费」，无报销关键词
    suggestions = [{
        "statementId": "stmt-boss-repay-1",
        "statement": {
            "date": "2026-10-12",
            "description": "移动支付 | 和于晓雯吃饭的一次 (对方: 杨云飞)",
            "amount": Decimal("-434.00"),
            "balance": "9566.00",
        },
        "type": "new",
        "suggestedEntry": {
            "direction": "expense",
            "category": "业务招待费",
            "accountCode": "5602002",
            "accountName": "管理费用-业务招待费",
            "title": "杨云飞 · 业务招待费",
        },
        "confidence": 0.98,
        "rule": "company_memory_rule",
    }]
    await _enrich_advance_payable_suggestions(company_id, suggestions)

    entry = suggestions[0]["suggestedEntry"]
    assert entry["direction"] == "owner_transfer"
    # 对手方是业主 → 股东垫付报销（不是员工垫付报销），绝不落损益
    assert entry["category"] == "股东垫付报销"
    assert entry["accountCode"] == "2241"
    assert entry["counterparty"] == "杨云飞"
    assert suggestions[0]["rule"] == "advance_payable"
    assert suggestions[0]["requiresReview"] is True
    assert "业主" in suggestions[0]["reason"]
    assert "434.00" in suggestions[0]["reason"]


@pytest.mark.asyncio
async def test_boss_counterparty_without_boss_archive_keeps_original_suggestion():
    """没有员工档案（识别不到谁是老板）时保持沉默：不把对手方硬认成老板。"""
    from services import salary_service
    from services.bank_service import _enrich_advance_payable_suggestions

    company_id = "c-adv-payable-no-boss"
    await _setup_company(company_id)
    await _post_personal_payable(company_id, "杨云飞", "434.00")
    await salary_service._ensure_schema()  # 建表但不插 is_owner 行

    suggestions = [{
        "statementId": "stmt-boss-repay-2",
        "statement": {
            "date": "2026-10-12",
            "description": "移动支付 | 和于晓雯吃饭的一次 (对方: 杨云飞)",
            "amount": Decimal("-434.00"),
            "balance": "9566.00",
        },
        "type": "new",
        "suggestedEntry": {
            "direction": "expense",
            "category": "业务招待费",
            "accountCode": "5602002",
            "accountName": "管理费用-业务招待费",
            "title": "杨云飞 · 业务招待费",
        },
        "confidence": 0.98,
    }]
    await _enrich_advance_payable_suggestions(company_id, suggestions)

    entry = suggestions[0]["suggestedEntry"]
    assert entry["category"] == "业务招待费"
    assert entry["direction"] == "expense"
    assert "advancePayable" not in suggestions[0]


def test_match_payable_person_handles_embedded_name():
    """摘要没有「对方:」前缀时，按姓名包含匹配；同为子串且等长则放弃。"""
    from services.bank_service import _match_payable_person

    balances = {
        "杨云飞": {"name": "杨云飞", "available": Decimal("100.00")},
        "王源源": {"name": "王源源", "available": Decimal("100.00")},
    }
    assert _match_payable_person("快捷支付 杨云飞 报销顺丰快递费", balances) == "杨云飞"
    assert _match_payable_person("向李四付款", balances) == ""
    # 摘要明确写了对方是公司，即使包含个人姓名也不能冲减个人应付
    assert _match_payable_person("货款 (对方: 杭州杨云飞科技有限公司)", balances) == ""


async def _prepare_invoice_and_reimbursement_statement(
    company_id: str,
    *,
    entry_id: str,
    stmt_desc: str = "汇兑 | 附言: 报销微信开放平台认证费用 (对方: 杨云飞)",
    amount: str = "300.00",
    post_entry: bool = False,
    invoice_date: str = "2026-06-02",
    stmt_date: str = "2026-06-26",
) -> str:
    """准备当月进项发票（默认 company_account）与同金额公户付款流水，返回流水 id。"""
    from sqlalchemy import select

    from db.models import SourceTransaction
    from db.session import session_scope
    from services.accounting_core_service import create_entry, post_journal
    from services.bank_service import _ensure_schema as ensure_bank_schema
    from services.bank_service import import_statements_core

    await _setup_company(company_id)
    await ensure_bank_schema()

    async with session_scope() as session:
        await create_entry(
            session,
            {
                "id": entry_id,
                "source": "invoice_import",
                "sourceType": "invoice_import",
                "direction": "expense",
                "amount": amount,
                "title": "发票-深圳市腾讯计算机系统有限公司",
                "merchant": "深圳市腾讯计算机系统有限公司",
                "category": "信息技术服务费",
                "payer": "company_account",
                "occurDate": invoice_date,
                "billingStatus": "has_invoice",
                "voucherLines": {
                    "debit": [{"accountCode": "5602015", "accountName": "管理费用-信息技术服务费", "amount": amount}],
                    "credit": [{"accountCode": "2241", "accountName": "其他应付款", "amount": amount}],
                },
            },
            company_id=company_id,
            user_id="owner-1",
            request_id=f"req-{entry_id}",
            confirm=False,
        )
        if post_entry:
            await post_journal(
                session, entry_id, company_id=company_id, user_id="owner-1", request_id=f"post-{entry_id}"
            )
        await import_statements_core(
            session,
            company_id=company_id,
            user_id="owner-1",
            rows=[{
                "transaction_date": stmt_date,
                "description": stmt_desc,
                "amount": f"-{amount}",
                "balance": "99281.90",
            }],
            statement_id=f"upload-{company_id}",
            request_id=f"req-stmt-{company_id}",
        )
        bank_tx = (
            await session.execute(
                select(SourceTransaction).where(
                    SourceTransaction.company_id == company_id,
                    SourceTransaction.source_type == "bank",
                )
            )
        ).scalar_one()
        return str(bank_tx.external_key)


@pytest.mark.asyncio
async def test_ai_suggest_flags_invoice_reimbursement_candidate_when_counterparty_mismatch_and_reimburse_desc():
    """当月发票草稿遇上付给个人的报销流水：标记 counterpartyMismatch 与两步垫付报销建议。"""
    from services.bank_service import ai_suggest_matches

    company_id = "c-inv-reim-detect"
    entry_id = "inv-tencent-300"
    stmt_id = await _prepare_invoice_and_reimbursement_statement(company_id, entry_id=entry_id)

    suggestions = await ai_suggest_matches(company_id, month="2026-06", user_id="owner-1")
    hit = next(s for s in suggestions if s["statementId"] == stmt_id)

    assert hit["type"] == "match"
    assert hit["matchedEntryId"] == entry_id
    assert hit.get("counterpartyMismatch") is True
    assert hit.get("requiresReview") is True
    assert hit.get("invoiceReimbursement") == {
        "counterparty": "杨云飞",
        "sellerName": "深圳市腾讯计算机系统有限公司",
        "suggestedPayer": "boss_personal",
        "payerLabel": "老板垫付",
        "entryId": entry_id,
    }
    assert "杨云飞" in hit["reason"]
    assert "两步" in hit["reason"]


@pytest.mark.asyncio
async def test_ai_suggest_flags_invoice_reimbursement_for_posted_entry_with_entry_posted_marker():
    """已过账发票遇个人报销流水：仍给两步垫付建议并带 entryPosted 标记（2026-11 生产智谱票回归）。

    防的根因：建议层曾对 posted 凭证直接跳过，向导只剩「公户核销」单步方案，
    用户顺势确认后垫付叙事永久丢失；posted 建议必须带 entryPosted 让银行页
    隐藏直确认按钮（原地改 payer 会 409），向导引导走去向确认红冲重记。
    """
    from services.bank_service import ai_suggest_matches

    company_id = "c-inv-reim-posted"
    entry_id = "inv-tencent-posted-300"
    stmt_id = await _prepare_invoice_and_reimbursement_statement(
        company_id, entry_id=entry_id, post_entry=True
    )

    suggestions = await ai_suggest_matches(company_id, month="2026-06", user_id="owner-1")
    hit = next(s for s in suggestions if s["statementId"] == stmt_id)

    assert hit["type"] == "match"
    assert hit["matchedEntryId"] == entry_id
    assert hit.get("counterpartyMismatch") is True
    assert hit.get("requiresReview") is True
    assert hit.get("invoiceReimbursement") == {
        "counterparty": "杨云飞",
        "sellerName": "深圳市腾讯计算机系统有限公司",
        "suggestedPayer": "boss_personal",
        "payerLabel": "老板垫付",
        "entryId": entry_id,
        "entryPosted": True,
    }
    assert "红冲重记" in hit["reason"]


@pytest.mark.asyncio
async def test_confirm_match_with_reimbursement_payer_creates_two_step_entries():
    """带 reimbursementPayer 确认配对：原发票草稿转个人垫付，并生成 reim-* 报销凭证；取消配对可完整回滚。"""
    from fastapi import Request

    from db.session import session_scope
    from deps.auth import AuthContext
    from routers.bank import ConfirmSuggestionRequest, confirm_suggestion
    from services.accounting_core_service import get_journal, serialize_journal
    from services.bank_service import get_statements

    company_id = "c-inv-reim-confirm"
    entry_id = "inv-tencent-two-step"
    stmt_id = await _prepare_invoice_and_reimbursement_statement(company_id, entry_id=entry_id)
    ctx = AuthContext(user_id="owner-1", company_id=company_id)
    req_scope = {"type": "http", "headers": []}

    async with session_scope() as session:
        res = await confirm_suggestion(
            ConfirmSuggestionRequest(
                statement_id=stmt_id,
                type="match",
                matched_entry_id=entry_id,
                matched_entry_ids=[entry_id],
                reimbursementPayer="boss_personal",
            ),
            ctx=ctx,
            request=Request(req_scope),
            session=session,
            idempotency_key=None,
        )

    assert res["status"] == "matched"
    reim_id = res["entryId"]
    assert reim_id == f"reim-{stmt_id}-{entry_id}"

    # 1) 原发票草稿保留费用，贷方保持 2241 个人垫付且状态转为 reconciled
    async with session_scope() as session:
        orig_entry = await get_journal(session, entry_id, company_id=company_id)
        orig_payload = await serialize_journal(session, orig_entry)
        assert orig_payload["payer"] == "boss_personal"
        assert orig_payload["billingStatus"] == "reconciled"
        assert orig_payload["paymentDate"] == "2026-06-26"
        assert any(line["accountCode"] == "2241" for line in orig_payload["voucherLines"]["credit"])
        assert not any(line["accountCode"] == "1002" for line in orig_payload["voucherLines"]["credit"])

        # 2) 生成的报销凭证是 2026-06-26 的 借 2241 / 贷 1002
        reim_entry = await get_journal(session, reim_id, company_id=company_id)
        reim_payload = await serialize_journal(session, reim_entry)
        assert reim_payload["direction"] == "owner_transfer"
        assert reim_payload["category"] == "股东垫付报销"
        assert reim_payload["occurDate"] == "2026-06-26"
        assert any(line["accountCode"] == "2241" for line in reim_payload["voucherLines"]["debit"])
        assert any(line["accountCode"] == "1002" for line in reim_payload["voucherLines"]["credit"])

    # 3) 银行流水指向 reim-* 而不是原发票
    stmts = await get_statements(company_id)
    matched_stmt = next(item for item in stmts if item["id"] == stmt_id)
    assert matched_stmt["matched_entry_id"] == reim_id

    # 4) 取消配对完整回滚：删除 reim-* 草稿，原发票恢复未核销
    async with session_scope() as session:
        unmatched = await confirm_suggestion(
            ConfirmSuggestionRequest(
                statement_id=stmt_id,
                type="match",
                matched_entry_id="",
                matched_entry_ids=[],
            ),
            ctx=ctx,
            request=Request(req_scope),
            session=session,
            idempotency_key=None,
        )
    assert unmatched["status"] == "unmatched"
    async with session_scope() as session:
        orig_after = await serialize_journal(session, await get_journal(session, entry_id, company_id=company_id))
        assert orig_after.get("billingStatus") != "reconciled"


@pytest.mark.asyncio
async def test_confirm_match_with_reimbursement_payer_rejects_posted_entry():
    """已过账原发票不允许通过 reimbursementPayer 原地转为个人垫付（严守 A1 不可变）。"""
    from fastapi import HTTPException, Request

    from db.session import session_scope
    from deps.auth import AuthContext
    from routers.bank import ConfirmSuggestionRequest, confirm_suggestion

    company_id = "c-inv-reim-posted"
    entry_id = "inv-tencent-posted"
    stmt_id = await _prepare_invoice_and_reimbursement_statement(
        company_id, entry_id=entry_id, post_entry=True
    )
    ctx = AuthContext(user_id="owner-1", company_id=company_id)

    with pytest.raises(HTTPException) as exc:
        async with session_scope() as session:
            await confirm_suggestion(
                ConfirmSuggestionRequest(
                    statement_id=stmt_id,
                    type="match",
                    matched_entry_id=entry_id,
                    matched_entry_ids=[entry_id],
                    reimbursementPayer="boss_personal",
                ),
                ctx=ctx,
                request=Request({"type": "http", "headers": []}),
                session=session,
                idempotency_key=None,
            )
    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_confirm_match_allows_invoice_dated_after_statement_within_same_period():
    """同一记账期间内先付款、次日收票（流水 11-09 / 发票 11-10）必须允许配对。

    回归 2026-12 生产：跨期护栏按自然日比较，把同月「先付款后收票」误判为
    跨期，结账向导「关联疑似流水」必弹 CROSS_PERIOD_MATCH。月度银行余额与
    损益按记账期间核对，同月内日期先后不影响，只有跨月才应拒绝。
    """
    from fastapi import Request

    from db.session import session_scope
    from deps.auth import AuthContext
    from routers.bank import ConfirmSuggestionRequest, confirm_suggestion

    company_id = "c-inv-same-period-after"
    entry_id = "inv-same-period-200"
    stmt_id = await _prepare_invoice_and_reimbursement_statement(
        company_id,
        entry_id=entry_id,
        amount="200.00",
        invoice_date="2026-11-10",
        stmt_date="2026-11-09",
    )
    ctx = AuthContext(user_id="owner-1", company_id=company_id)

    async with session_scope() as session:
        res = await confirm_suggestion(
            ConfirmSuggestionRequest(
                statement_id=stmt_id,
                type="match",
                matched_entry_id=entry_id,
                matched_entry_ids=[entry_id],
            ),
            ctx=ctx,
            request=Request({"type": "http", "headers": []}),
            session=session,
            idempotency_key=None,
        )

    assert res["status"] == "matched"
    assert entry_id in res["entryIds"]


@pytest.mark.asyncio
async def test_confirm_match_rejects_invoice_in_later_period_than_statement():
    """跨月先付款后收票仍拒绝：11-30 流水不得配 12-02 发票凭证。"""
    from fastapi import Request

    from core.errors import AccountingError
    from db.session import session_scope
    from deps.auth import AuthContext
    from routers.bank import ConfirmSuggestionRequest, confirm_suggestion

    company_id = "c-inv-later-period-after"
    entry_id = "inv-later-period-200"
    stmt_id = await _prepare_invoice_and_reimbursement_statement(
        company_id,
        entry_id=entry_id,
        amount="200.00",
        invoice_date="2026-12-02",
        stmt_date="2026-11-30",
    )
    ctx = AuthContext(user_id="owner-1", company_id=company_id)

    with pytest.raises(AccountingError) as exc:
        async with session_scope() as session:
            await confirm_suggestion(
                ConfirmSuggestionRequest(
                    statement_id=stmt_id,
                    type="match",
                    matched_entry_id=entry_id,
                    matched_entry_ids=[entry_id],
                ),
                ctx=ctx,
                request=Request({"type": "http", "headers": []}),
                session=session,
                idempotency_key=None,
            )
    assert exc.value.code == "CROSS_PERIOD_MATCH"


@pytest.mark.asyncio
async def test_ai_suggest_flags_fallback_category_invoice_for_review():
    """公户直付发票仍落兜底科目时标记 fallbackCategory 与 requiresReview；具体科目直付不拦截。"""
    from sqlalchemy import select

    from db.models import SourceTransaction
    from db.session import session_scope
    from services.accounting_core_service import create_entry
    from services.bank_service import _ensure_schema as ensure_bank_schema
    from services.bank_service import ai_suggest_matches, import_statements_core

    company_id = "c-inv-fallback-cat"
    await _setup_company(company_id)
    await ensure_bank_schema()

    async with session_scope() as session:
        await create_entry(
            session,
            {
                "id": "inv-fallback-200",
                "source": "invoice_import",
                "sourceType": "invoice_import",
                "direction": "expense",
                "amount": "200.00",
                "title": "发票-北京测试软件有限公司",
                "merchant": "北京测试软件有限公司",
                "category": "其他支出",
                "categorySource": "fallback",
                "payer": "company_account",
                "occurDate": "2026-06-05",
                "billingStatus": "has_invoice",
                "voucherLines": {
                    "debit": [{"accountCode": "5602999", "accountName": "管理费用-其他", "amount": "200.00"}],
                    "credit": [{"accountCode": "2241", "accountName": "其他应付款", "amount": "200.00"}],
                },
            },
            company_id=company_id,
            user_id="owner-1",
            request_id="req-inv-fallback-200",
            confirm=False,
        )
        await create_entry(
            session,
            {
                "id": "inv-rule-350",
                "source": "invoice_import",
                "sourceType": "invoice_import",
                "direction": "expense",
                "amount": "350.00",
                "title": "发票-杭州深度求索人工智能基础技术研究有限公司",
                "merchant": "杭州深度求索人工智能基础技术研究有限公司",
                "category": "信息技术服务费",
                "categorySource": "rule",
                "categoryReason": "品名关键词「技术服务」命中信息技术服务费规则",
                "item_name": "*信息技术服务*软件测试服务",
                "payer": "company_account",
                "occurDate": "2026-06-06",
                "billingStatus": "has_invoice",
                "voucherLines": {
                    "debit": [{"accountCode": "5602015", "accountName": "管理费用-信息技术服务费", "amount": "350.00"}],
                    "credit": [{"accountCode": "2241", "accountName": "其他应付款", "amount": "350.00"}],
                },
            },
            company_id=company_id,
            user_id="owner-1",
            request_id="req-inv-rule-350",
            confirm=False,
        )
        await import_statements_core(
            session,
            company_id=company_id,
            user_id="owner-1",
            rows=[
                {
                    "transaction_date": "2026-06-05",
                    "description": "汇兑 | 附言: 服务费 (对方: 北京测试软件有限公司)",
                    "amount": "-200.00",
                    "balance": "99000.00",
                },
                {
                    "transaction_date": "2026-06-06",
                    "description": "汇兑 | 附言: deepseek调用服务费 (对方: 杭州深度求索人工智能基础技术研究有限公司)",
                    "amount": "-350.00",
                    "balance": "98650.00",
                },
            ],
            statement_id=f"upload-{company_id}",
            request_id=f"req-stmt-{company_id}",
        )
        bank_rows = (
            await session.execute(
                select(SourceTransaction).where(
                    SourceTransaction.company_id == company_id,
                    SourceTransaction.source_type == "bank",
                )
            )
        ).scalars().all()
        stmt_by_amt = {abs(Decimal(str(row.amount))): str(row.external_key) for row in bank_rows}

    suggestions = await ai_suggest_matches(company_id, month="2026-06", user_id="owner-1")
    fallback_hit = next(s for s in suggestions if s["statementId"] == stmt_by_amt[Decimal("200.00")])
    concrete_hit = next(s for s in suggestions if s["statementId"] == stmt_by_amt[Decimal("350.00")])

    assert fallback_hit["type"] == "match"
    assert fallback_hit["matchedEntryId"] == "inv-fallback-200"
    assert fallback_hit.get("fallbackCategory") is True
    assert fallback_hit.get("requiresReview") is True

    assert concrete_hit["type"] == "match"
    assert concrete_hit["matchedEntryId"] == "inv-rule-350"
    assert concrete_hit.get("fallbackCategory") is not True
    assert concrete_hit.get("requiresReview") is not True
    assert concrete_hit["matchedEntry"].get("item_name") == "*信息技术服务*软件测试服务"
    assert concrete_hit["matchedEntry"].get("categoryReason") == "品名关键词「技术服务」命中信息技术服务费规则"


@pytest.mark.asyncio
async def test_ai_suggest_enriches_customer_receivable_inflow_instead_of_duplicate_revenue(monkeypatch):
    """客户账上已有期初 1122 欠款与待核销销项发票时，部分收款流水应推荐「收回客户欠款」贷 1122，避免重复记收入。"""
    from datetime import date
    from types import SimpleNamespace
    from sqlalchemy import select
    from db.models import JournalEntry, JournalLine, Partner, SourceTransaction
    from db.session import session_scope
    from routers.bank import ConfirmSuggestionRequest, confirm_suggestion
    from services import llm
    from services.accounting_core_service import create_entry
    from services.bank_service import _ensure_schema as ensure_bank_schema
    from services.bank_service import ai_suggest_matches, import_statements_core

    company_id = "c-customer-receivable-inflow"
    await _setup_company(company_id)
    await ensure_bank_schema()

    customer_name = "海南止观山芝健康产业有限公司"
    async with session_scope() as session:
        partner = Partner(
            id="pt-zg-1",
            company_id=company_id,
            code="C-ZG",
            name=customer_name,
            type="customer",
            is_active=True,
        )
        session.add(partner)
        opening = JournalEntry(
            id="opening-zg-2026-10",
            company_id=company_id,
            entry_type="opening",
            status="posted",
            occurred_on=date(2026, 10, 1),
            period_start=date(2026, 10, 1),
            summary="期初余额",
            created_by="owner-1",
            metadata_json={"source": "opening_balance"},
        )
        session.add(opening)
        await session.flush()
        session.add_all([
            JournalLine(
                id="op-zg-l1",
                company_id=company_id,
                journal_entry_id=opening.id,
                line_no=1,
                direction="debit",
                account_id=f"acct-{company_id}-1122",
                account_code="1122",
                account_name="应收账款",
                amount=Decimal("2200.00"),
                auxiliary={"partner_id": partner.id, "partner_name": customer_name},
            ),
            JournalLine(
                id="op-zg-l2",
                company_id=company_id,
                journal_entry_id=opening.id,
                line_no=2,
                direction="credit",
                account_id=f"acct-{company_id}-1002",
                account_code="1002",
                account_name="银行存款",
                amount=Decimal("2200.00"),
                auxiliary={},
            ),
        ])
        await create_entry(
            session,
            {
                "id": "inv-zg-1260",
                "source": "invoice_import",
                "sourceType": "invoice_import",
                "direction": "income",
                "amount": "1260.00",
                "title": f"发票-{customer_name}",
                "buyerName": customer_name,
                "category": "主营业务收入",
                "occurDate": "2026-11-25",
                "voucherLines": {
                    "debit": [{"accountCode": "1122", "accountName": "应收账款", "amount": "1260.00"}],
                    "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "1260.00"}],
                },
            },
            company_id=company_id,
            user_id="owner-1",
            request_id="req-inv-zg-1260",
            confirm=False,
        )
        await import_statements_core(
            session,
            company_id=company_id,
            user_id="owner-1",
            rows=[
                {
                    "transaction_date": "2026-11-06",
                    "description": f"转账收入 | 附言: 商标版权登记费 (对方: {customer_name})",
                    "amount": "780.00",
                    "balance": "8529.84",
                }
            ],
            statement_id=f"upload-{company_id}",
            request_id=f"req-stmt-{company_id}",
        )
        stmt_id = str((
            await session.execute(
                select(SourceTransaction.external_key).where(
                    SourceTransaction.company_id == company_id,
                    SourceTransaction.source_type == "bank",
                )
            )
        ).scalar_one())

    monkeypatch.setattr(
        llm,
        "safe_chat_text_json",
        lambda *args, **kwargs: {
            "direction": "income",
            "category": "主营业务收入",
            "accountCode": "5001",
            "accountName": "主营业务收入",
            "title": "商标版权登记收入",
            "confidence": 0.9,
            "reason": "商标服务收入",
        },
    )

    suggestions = await ai_suggest_matches(company_id, month="2026-11", user_id="owner-1")
    assert len(suggestions) == 1
    hit = suggestions[0]
    assert hit["statementId"] == stmt_id
    assert hit["type"] == "new"
    assert hit["rule"] == "customer_receivable"
    assert hit["requiresReview"] is True
    assert hit["suggestedEntry"]["category"] == "收回客户欠款"
    assert hit["suggestedEntry"]["accountCode"] == "1122"
    assert hit["suggestedEntry"]["counterparty"] == customer_name
    assert hit["receivableSettlement"]["postedBalance"] == "2200.00"
    assert hit["receivableSettlement"]["draftInvoiceTotal"] == "1260.00"
    assert hit["receivableSettlement"]["original"]["category"] == "主营业务收入"

    # 确认按「收回客户欠款」入账：应生成 借 1002 / 贷 1122 且挂上该客户辅助核算
    ctx = SimpleNamespace(company_id=company_id, user_id="owner-1", role="owner")
    async with session_scope() as session:
        resp = await confirm_suggestion(
            ConfirmSuggestionRequest(
                statement_id=stmt_id,
                type="new",
                new_entry={
                    "title": hit["suggestedEntry"]["title"],
                    "category": hit["suggestedEntry"]["category"],
                    "direction": "income",
                    "amount": 780.00,
                    "occurDate": "2026-11-06",
                    "counterparty": hit["suggestedEntry"]["counterparty"],
                },
            ),
            ctx=ctx,
            request=None,
            session=session,
            idempotency_key="req-confirm-zg-780",
        )
    created_entry_id = resp["entryId"]
    async with session_scope() as session:
        lines = (
            await session.execute(
                select(JournalLine).where(JournalLine.journal_entry_id == created_entry_id)
            )
        ).scalars().all()
        debit = next(l for l in lines if l.direction == "debit")
        credit = next(l for l in lines if l.direction == "credit")
        assert debit.account_code == "1002"
        assert credit.account_code == "1122"
        assert (credit.auxiliary or {}).get("partner_name") == customer_name


@pytest.mark.asyncio
async def test_ai_suggest_skips_cross_company_match_when_invoice_has_advance_offset(monkeypatch):
    """发票已有同客商足额 2203 预收挂账时，无关客商的同金额流水不得因纯金额巧合抢占配对。"""
    from datetime import date
    from db.models import JournalEntry, JournalLine, Partner
    from db.session import session_scope
    from services import llm
    from services.accounting_core_service import create_entry
    from services.bank_service import _ensure_schema as ensure_bank_schema
    from services.bank_service import ai_suggest_matches, import_statements_core

    company_id = "c-skip-cross-advance"
    await _setup_company(company_id)
    await ensure_bank_schema()

    async with session_scope() as session:
        partner_zdx = Partner(
            id="pt-zdx-1",
            company_id=company_id,
            code="C-ZDX",
            name="海南瞻达犀投资有限公司",
            type="customer",
            is_active=True,
        )
        session.add(partner_zdx)
        opening = JournalEntry(
            id="opening-zdx-2026-10",
            company_id=company_id,
            entry_type="opening",
            status="posted",
            occurred_on=date(2026, 10, 1),
            period_start=date(2026, 10, 1),
            summary="期初余额",
            created_by="owner-1",
            metadata_json={"source": "opening_balance"},
        )
        session.add(opening)
        await session.flush()
        session.add_all([
            JournalLine(
                id="op-zdx-l1",
                company_id=company_id,
                journal_entry_id=opening.id,
                line_no=1,
                direction="credit",
                account_id=f"acct-{company_id}-2203",
                account_code="2203",
                account_name="预收账款",
                amount=Decimal("2000.00"),
                auxiliary={"partner_id": partner_zdx.id, "partner_name": partner_zdx.name},
            ),
            JournalLine(
                id="op-zdx-l2",
                company_id=company_id,
                journal_entry_id=opening.id,
                line_no=2,
                direction="debit",
                account_id=f"acct-{company_id}-1002",
                account_code="1002",
                account_name="银行存款",
                amount=Decimal("2000.00"),
                auxiliary={},
            ),
        ])
        await create_entry(
            session,
            {
                "id": "inv-zdx-2000",
                "source": "invoice_import",
                "sourceType": "invoice_import",
                "direction": "income",
                "amount": "2000.00",
                "title": f"发票-{partner_zdx.name}",
                "buyerName": partner_zdx.name,
                "category": "主营业务收入",
                "occurDate": "2026-11-25",
                "voucherLines": {
                    "debit": [{"accountCode": "1122", "accountName": "应收账款", "amount": "2000.00"}],
                    "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "2000.00"}],
                },
            },
            company_id=company_id,
            user_id="owner-1",
            request_id="req-inv-zdx-2000",
            confirm=False,
        )
        await import_statements_core(
            session,
            company_id=company_id,
            user_id="owner-1",
            rows=[
                {
                    "transaction_date": "2026-11-06",
                    "description": "小额普通 | 附言: 货款 (对方: 海南广联达通科技有限公司)",
                    "amount": "2000.00",
                    "balance": "7749.84",
                }
            ],
            statement_id=f"upload-{company_id}",
            request_id=f"req-stmt-{company_id}",
        )

    monkeypatch.setattr(
        llm,
        "safe_chat_text_json",
        lambda *args, **kwargs: {
            "direction": "income",
            "category": "主营业务收入",
            "accountCode": "5001",
            "accountName": "主营业务收入",
            "title": "货款收入",
            "confidence": 0.9,
            "reason": "收款分类",
        },
    )

    suggestions = await ai_suggest_matches(company_id, month="2026-11", user_id="owner-1")
    assert len(suggestions) == 1
    assert suggestions[0]["type"] == "new"
    assert suggestions[0].get("matchedEntryId") != "inv-zdx-2000"


@pytest.mark.asyncio
async def test_partner_offset_balance_resolves_partner_id_without_partner_name():
    """结转分录 auxiliary 仅写 partner_id 而无 partner_name 时，也要能回查客商名识别足额挂账。"""
    from datetime import date
    from db.models import JournalEntry, JournalLine, Partner
    from db.session import session_scope
    from services.bank_service import _entries_with_partner_offset_balance

    company_id = "c-offset-partner-id-only"
    await _setup_company(company_id)

    async with session_scope() as session:
        partner = Partner(
            id="pt-only-id-1",
            company_id=company_id,
            code="C-ONLY-ID",
            name="海南瞻达犀投资有限公司",
            type="customer",
            is_active=True,
        )
        session.add(partner)
        je = JournalEntry(
            id="reclass-zdx-only-id",
            company_id=company_id,
            entry_type="standard",
            status="posted",
            occurred_on=date(2026, 11, 30),
            period_start=date(2026, 11, 1),
            summary="客商合并结转",
            created_by="owner-1",
            metadata_json={"sourceType": "reclassification"},
        )
        session.add(je)
        await session.flush()
        session.add_all([
            JournalLine(
                id="reclass-zdx-l1",
                company_id=company_id,
                journal_entry_id=je.id,
                line_no=1,
                direction="credit",
                account_id=f"acct-{company_id}-2203",
                account_code="2203",
                account_name="预收账款",
                amount=Decimal("2000.00"),
                auxiliary={"partner_id": partner.id},
            ),
            JournalLine(
                id="reclass-zdx-l2",
                company_id=company_id,
                journal_entry_id=je.id,
                line_no=2,
                direction="debit",
                account_id=f"acct-{company_id}-1002",
                account_code="1002",
                account_name="银行存款",
                amount=Decimal("2000.00"),
                auxiliary={},
            ),
        ])

    covered = await _entries_with_partner_offset_balance(
        company_id,
        [
            {
                "id": "inv-zdx-only-id",
                "source": "invoice_import",
                "direction": "income",
                "amount": Decimal("2000.00"),
                "buyer_name": "海南瞻达犀投资有限公司",
                "title": "发票-海南瞻达犀投资有限公司",
            }
        ],
    )
    assert "inv-zdx-only-id" in covered


@pytest.mark.asyncio
async def test_difference_match_enriches_customer_receivable_with_prepaid_offset(monkeypatch):
    """LLM 返回差额匹配(confidence>=0.5 且金额差>=0.01)时，不得阻断分类与 1122 应收增强。"""
    from db.models import JournalEntry, JournalLine, Partner
    from db.session import session_scope
    from services import llm
    from services.accounting_core_service import create_entry
    from services.bank_service import _ensure_schema as ensure_bank_schema
    from services.bank_service import ai_suggest_matches, import_statements_core

    company_id = "c-diff-receivable-offset"
    await _setup_company(company_id)
    await ensure_bank_schema()

    async with session_scope() as session:
        partner = Partner(
            id="pt-gldt-test",
            company_id=company_id,
            code="C-GLDT",
            name="海南广联达通科技有限公司",
            type="customer",
            is_active=True,
        )
        session.add(partner)
        opening = JournalEntry(
            id="opening-gldt-2026-10",
            company_id=company_id,
            entry_type="opening",
            status="posted",
            occurred_on=date(2026, 10, 1),
            period_start=date(2026, 10, 1),
            summary="2026 年 10 月期初余额",
            created_by="owner-1",
            metadata_json={"source": "opening_balance"},
        )
        session.add(opening)
        await session.flush()
        session.add_all([
            JournalLine(
                id="op-gldt-l1",
                company_id=company_id,
                journal_entry_id=opening.id,
                line_no=1,
                direction="credit",
                account_id=f"acct-{company_id}-1122",
                account_code="1122",
                account_name="应收账款",
                amount=Decimal("450.00"),
                auxiliary={"type": "partner", "partner_id": partner.id, "partner_name": partner.name},
            ),
            JournalLine(
                id="op-gldt-l2",
                company_id=company_id,
                journal_entry_id=opening.id,
                line_no=2,
                direction="debit",
                account_id=f"acct-{company_id}-1002",
                account_code="1002",
                account_name="银行存款",
                amount=Decimal("450.00"),
                auxiliary={},
            ),
        ])
        await create_entry(
            session,
            {
                "id": "inv-gldt-2450",
                "source": "invoice_import",
                "sourceType": "invoice_import",
                "direction": "income",
                "amount": "2450.00",
                "title": f"发票-{partner.name}",
                "buyerName": partner.name,
                "category": "主营业务收入",
                "occurDate": "2026-11-25",
                "voucherLines": {
                    "debit": [{"accountCode": "1122", "accountName": "应收账款", "amount": "2450.00"}],
                    "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "2450.00"}],
                },
            },
            company_id=company_id,
            user_id="owner-1",
            request_id="req-inv-gldt-2450",
            confirm=False,
        )
        await import_statements_core(
            session,
            company_id=company_id,
            user_id="owner-1",
            rows=[
                {
                    "transaction_date": "2026-11-06",
                    "description": "小额普通 | 附言: beps.121.001.01 (对方: 海南广联达通科技有限公司)",
                    "amount": "2000.00",
                    "balance": "7749.84",
                }
            ],
            statement_id=f"upload-{company_id}",
            request_id=f"req-stmt-{company_id}",
        )

    def _fake_llm(system_prompt, user_msg, **kwargs):
        if "最可能匹配哪条账目记录" in system_prompt:
            return {
                "matchedEntryId": "inv-gldt-2450",
                "confidence": 0.55,
                "reason": "对方户名一致，但流水 2000.00 低于发票 2450.00",
            }
        return {
            "direction": "income",
            "category": "主营业务收入",
            "accountCode": "5001",
            "accountName": "主营业务收入",
            "title": "客户收款",
            "confidence": 0.4,
            "requiresConfirmation": True,
            "reason": "普通收款",
        }

    monkeypatch.setattr(llm, "safe_chat_text_json", _fake_llm)

    suggestions = await ai_suggest_matches(company_id, month="2026-11", user_id="owner-1")
    assert len(suggestions) == 1
    sug = suggestions[0]
    assert sug["type"] == "difference"
    assert sug["matchedEntryId"] == "inv-gldt-2450"
    assert Decimal(str(sug["amountDifference"])) == Decimal("450.00")
    assert sug["suggestedEntry"]["category"] == "收回客户欠款"
    assert sug["suggestedEntry"]["accountCode"] == "1122"
    assert sug["receivableSettlement"]["totalReceivable"] == "2000.00"
    assert sug["confidence"] >= 0.85
    assert sug["requiresReview"] is True
    assert "抵扣前期预收 ¥450.00 后净应收 ¥2000.00" in sug["reason"]


@pytest.mark.asyncio
async def test_rule_tier3_difference_match_populates_suggested_entry(monkeypatch):
    """规则 Tier 3 差额匹配时应补全 suggestedEntry 与 requiresReview，不能返回无分类空壳。"""
    from db.session import session_scope
    from services import llm
    from services.accounting_core_service import create_entry
    from services.bank_service import _ensure_schema as ensure_bank_schema
    from services.bank_service import ai_suggest_matches, import_statements_core

    company_id = "c-rule-tier3-diff"
    await _setup_company(company_id)
    await ensure_bank_schema()

    async with session_scope() as session:
        await create_entry(
            session,
            {
                "id": "exp-cloud-1000",
                "source": "invoice_import",
                "sourceType": "invoice_import",
                "direction": "expense",
                "amount": "1000.00",
                "title": "腾讯云服务器续费",
                "merchant": "腾讯云计算（北京）有限责任公司",
                "category": "信息技术服务费",
                "occurDate": "2026-11-05",
                "voucherLines": {
                    "debit": [{"accountCode": "5602016", "accountName": "管理费用-信息技术服务费", "amount": "1000.00"}],
                    "credit": [{"accountCode": "1002", "accountName": "银行存款", "amount": "1000.00"}],
                },
            },
            company_id=company_id,
            user_id="owner-1",
            request_id="req-exp-cloud-1000",
            confirm=False,
        )
        await import_statements_core(
            session,
            company_id=company_id,
            user_id="owner-1",
            rows=[
                {
                    "transaction_date": "2026-11-10",
                    "description": "转账支出 | 附言: 腾讯云服务器 (对方: 腾讯云计算（北京）有限责任公司)",
                    "amount": "-980.00",
                    "balance": "4020.00",
                }
            ],
            statement_id=f"upload-{company_id}",
            request_id=f"req-stmt-{company_id}",
        )

    monkeypatch.setattr(
        llm,
        "safe_chat_text_json",
        lambda *args, **kwargs: {
            "direction": "expense",
            "category": "信息技术服务费",
            "accountCode": "5602016",
            "accountName": "管理费用-信息技术服务费",
            "title": "腾讯云服务器费",
            "confidence": 0.85,
            "requiresConfirmation": False,
            "reason": "云服务费支出",
        },
    )

    suggestions = await ai_suggest_matches(company_id, month="2026-11", user_id="owner-1")
    assert len(suggestions) == 1
    sug = suggestions[0]
    assert sug["type"] == "difference"
    assert sug["matchedEntryId"] == "exp-cloud-1000"
    assert Decimal(str(sug["amountDifference"])) == Decimal("20.00")
    assert sug["suggestedEntry"]["category"] == "信息技术服务费"
    assert sug["requiresReview"] is True


@pytest.mark.asyncio
async def test_advance_payable_ignores_future_month_advances():
    """历史月份报销流水不得捞出未来月份的垫付凭证：11 月流水只计入 <= 11-30 的垫付余额。"""
    from sqlalchemy import select
    from db.models import ChartAccount, JournalEntry, JournalLine
    from db.session import session_scope
    from services.bank_service import _enrich_advance_payable_suggestions

    company_id = "c-adv-payable-cutoff"
    await _setup_company(company_id)

    async with session_scope() as session:
        expense = (
            await session.execute(
                select(ChartAccount).where(
                    ChartAccount.company_id == company_id,
                    ChartAccount.code == "5602003",
                )
            )
        ).scalar_one()
        payable = (
            await session.execute(
                select(ChartAccount).where(
                    ChartAccount.company_id == company_id,
                    ChartAccount.code == "2241",
                )
            )
        ).scalar_one()

        for eid, vno, occ, period, amt in (
            ("adv-nov-480", "VOU-202611-0001", date(2026, 11, 18), date(2026, 11, 1), Decimal("480.00")),
            ("adv-dec-680", "VOU-202612-0001", date(2026, 12, 19), date(2026, 12, 1), Decimal("680.00")),
        ):
            je = JournalEntry(
                id=eid,
                company_id=company_id,
                voucher_no=vno,
                occurred_on=occ,
                period_start=period,
                summary=f"陈默垫付 {amt}",
                status="posted",
                entry_type="standard",
                created_by="owner-1",
                metadata_json={},
            )
            session.add(je)
            await session.flush()
            session.add_all([
                JournalLine(
                    journal_entry_id=je.id,
                    company_id=company_id,
                    line_no=1,
                    account_id=expense.id,
                    account_code="5602003",
                    account_name="管理费用-办公费",
                    direction="debit",
                    amount=amt,
                    auxiliary={},
                ),
                JournalLine(
                    journal_entry_id=je.id,
                    company_id=company_id,
                    line_no=2,
                    account_id=payable.id,
                    account_code="2241",
                    account_name="其他应付款",
                    direction="credit",
                    amount=amt,
                    auxiliary={"partner_id": "p-chenmo", "partner_name": "陈默"},
                ),
            ])

    suggestions = [{
        "statementId": "stmt-nov-reim",
        "statement": {
            "date": "2026-11-29",
            "description": "跨行转账-陈默（差旅及办公采购报销）",
            "amount": Decimal("-480.00"),
        },
        "type": "new",
        "suggestedEntry": {
            "direction": "expense",
            "category": "员工报销",
            "accountCode": "122103",
            "accountName": "其他应收款-员工往来",
            "title": "报销",
        },
        "confidence": 0.9,
    }]
    await _enrich_advance_payable_suggestions(company_id, suggestions)

    adv = suggestions[0]["advancePayable"]
    assert adv["available"] == "480.00"
    assert [s["voucherRef"] for s in adv["sources"]] == ["VOU-202611-0001"]

