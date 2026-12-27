# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""待办生成规则测试：冲销排除、被冲销原条目排除、小额豁免。"""
from __future__ import annotations

from services.todo_service import TODO_CATEGORIES, _derive_entry_todos


def _entry(**overrides) -> dict:
    base = {
        "id": "e1",
        "title": "测试条目",
        "direction": "expense",
        "amount": "320",
        "category": "办公费",
        "payer": "company_account",
        "source": "manual",
        "entryType": "standard",
        "billingStatus": "no_document",
    }
    base.update(overrides)
    return base


def _rule_ids(todos: list[dict]) -> set[str]:
    return {t["meta"]["ruleId"] for t in todos}


def test_reversal_entries_generate_no_todos():
    todos = _derive_entry_todos([
        _entry(id="rev-1", entryType="reversal", title="冲销：购买办公用品", amount="-320", reversalOf="e1"),
    ])
    assert todos == []


def test_reversed_original_entries_generate_no_todos():
    """原条目已有红字冲销对，票据/开票待办应随之消失。"""
    todos = _derive_entry_todos([
        _entry(id="e1", amount="320"),
        _entry(id="rev-1", entryType="reversal", title="冲销：购买办公用品", amount="-320", reversalOf="e1"),
    ])
    assert todos == []


def test_small_amounts_are_exempt_from_document_and_invoice_todos():
    todos = _derive_entry_todos([
        _entry(id="fee", direction="expense", amount="0.05", category="银行及金融手续费", billingStatus="no_document"),
        _entry(id="income", direction="income", amount="5", category="主营业务收入", billingStatus="reconciled"),
    ])
    rules = _rule_ids(todos)
    assert "missing_document" not in rules
    assert "income_invoice" not in rules


def test_large_expense_still_requires_document():
    todos = _derive_entry_todos([_entry(id="big", amount="320", billingStatus="no_document")])
    assert "missing_document" in _rule_ids(todos)


def test_large_income_still_requires_invoice_confirmation():
    todos = _derive_entry_todos([
        _entry(id="big-income", direction="income", amount="85", category="主营业务收入", billingStatus="reconciled"),
    ])
    assert "income_invoice" in _rule_ids(todos)


def test_no_invoice_income_is_closed_from_invoice_todo():
    """明确"不开票"的收入视为开票状态已确认，不再重复提醒。"""
    todos = _derive_entry_todos([
        _entry(id="no-inv", direction="income", amount="85", category="主营业务收入", billingStatus="no_invoice"),
    ])
    assert "income_invoice" not in _rule_ids(todos)


def test_owner_transfer_nature_not_exempt_by_small_amount():
    """小额豁免只管票据/开票，股东垫付性质确认仍然提醒。"""
    todos = _derive_entry_todos([
        _entry(id="boss", direction="expense", amount="5", payer="boss_personal", billingStatus="has_invoice"),
    ])
    assert "owner_transfer_nature" in _rule_ids(todos)


def test_boss_personal_invoice_import_skips_payment_and_nature_todos():
    """发票导入 + 股东垫付：垫付去向已确认，不再催付款——核销由公户打款给垫付人时完成，
    性质确认也不再重复催问（source=invoice_import 本就豁免）。"""
    todos = _derive_entry_todos([
        _entry(id="boss-inv", direction="expense", amount="481.33",
               source="invoice_import", payer="boss_personal", billingStatus="has_invoice"),
    ])
    rules = _rule_ids(todos)
    assert "invoice_unpaid" not in rules
    assert "owner_transfer_nature" not in rules


def test_reconciled_boss_personal_is_closed_from_nature_todo():
    """垫付已配对报销（reconciled）后性质自明，不再问报销/借款/资本投入。"""
    todos = _derive_entry_todos([
        _entry(id="boss-paid", direction="expense", amount="5",
               payer="boss_personal", billingStatus="reconciled"),
    ])
    assert "owner_transfer_nature" not in _rule_ids(todos)


def test_owner_loan_reclassification_closes_nature_todo():
    """「记为往来」改分类后必须真的消卡（规则要看 category，不能只看 payer）。"""
    todos = _derive_entry_todos([
        _entry(id="boss-loan", direction="expense", amount="300",
               payer="boss_personal", category="其他应收款", billingStatus="has_invoice"),
    ])
    assert "owner_transfer_nature" not in _rule_ids(todos)


def test_invoice_unpaid_not_affected_by_small_threshold():
    """发票待付款确认与票据豁免无关（发票本身是真实欠款线索）。"""
    todos = _derive_entry_todos([
        _entry(id="inv", direction="expense", amount="0.87", source="invoice_import"),
    ])
    assert "invoice_unpaid" in _rule_ids(todos)


def test_reconciled_invoice_import_is_closed_from_unpaid_todo():
    """垫付报销只把「报销垫付款」新条目挂进匹配表，原发票条目仅回写
    billingStatus=reconciled——已报销的发票不能再催办。"""
    todos = _derive_entry_todos([
        _entry(id="inv", direction="expense", amount="300", source="invoice_import",
               billingStatus="reconciled"),
    ])
    assert "invoice_unpaid" not in _rule_ids(todos)


def test_unreconciled_invoice_import_still_prompts():
    """有发票但未确认付款/报销的条目仍要提醒（对照上一条防过度豁免）。"""
    todos = _derive_entry_todos([
        _entry(id="inv", direction="expense", amount="481.33", source="invoice_import",
               billingStatus="has_invoice"),
    ])
    assert "invoice_unpaid" in _rule_ids(todos)


def test_linked_intangible_asset_card_closes_amortization_todo():
    """来源凭证已建立无形资产卡片后，摊销待办必须消失。"""
    todos = _derive_entry_todos(
        [_entry(id="e-intangible", direction="expense", amount="120000", category="无形资产", billingStatus="has_invoice")],
        linked_intangible_entry_ids={"e-intangible"},
    )
    assert "intangible_asset_amortization" not in _rule_ids(todos)


def test_intangible_todo_has_its_own_category():
    todos = _derive_entry_todos([
        _entry(id="e-intangible", direction="expense", amount="120000", category="无形资产", billingStatus="has_invoice"),
    ])
    by_rule = {t["meta"]["ruleId"]: t for t in todos}
    assert by_rule["intangible_asset_amortization"]["category"] == "intangible"


def test_linked_fixed_asset_card_closes_depreciation_todo():
    """来源凭证已建立资产卡片后，固定资产待办必须消失。"""
    todos = _derive_entry_todos(
        [_entry(id="e-asset", direction="expense", amount="16800", category="固定资产", billingStatus="has_invoice")],
        linked_asset_entry_ids={"e-asset"},
    )
    assert "fixed_asset_depreciation" not in _rule_ids(todos)


def test_derived_todos_carry_category():
    """派生待办携带事项分类，前端按此分组展示。"""
    todos = _derive_entry_todos([
        _entry(id="e-doc", direction="expense", amount="32", billingStatus="no_document", voucherStatus="posted"),
        _entry(id="e-inv", direction="expense", amount="0.87", source="invoice_import", voucherStatus="draft"),
        _entry(id="e-income", direction="income", amount="85", category="主营业务收入", billingStatus="reconciled"),
        _entry(id="e-asset", direction="expense", amount="4999", category="固定资产", billingStatus="has_invoice"),
        _entry(id="e-boss", direction="expense", amount="5", payer="boss_personal", billingStatus="has_invoice"),
    ])
    by_rule = {t["meta"]["ruleId"]: t for t in todos}
    assert {rule: t["category"] for rule, t in by_rule.items()} == {
        "missing_document": "receipt",
        "invoice_unpaid": "reimburse",
        "income_invoice": "billing",
        "fixed_asset_depreciation": "risk",
        "owner_transfer_nature": "reimburse",
    }
    # 凭证状态透传给前端，用于控制编辑类按钮（已过账只能查看）
    assert by_rule["missing_document"]["meta"]["entryStatus"] == "posted"
    assert by_rule["invoice_unpaid"]["meta"]["entryStatus"] == "draft"
    assert by_rule["income_invoice"]["meta"]["entryStatus"] == ""


def test_list_todos_output_carries_key_alias():
    """输出必须带 key 字段（前端唯一标识），与 todoKey 同值——
    缺了它前端 acting/updating/dismiss 全部串台（undefined 命中所有卡片）。"""
    import asyncio

    from services import todo_service

    async def scenario():
        async def fake_entries(user_id, company_id, *, lite=False):
            return [_entry(id="e1", direction="expense", amount="32", billingStatus="no_document")]

        orig = todo_service.list_entries
        todo_service.list_entries = fake_entries
        try:
            return await todo_service.list_todos("u1", "c1")
        finally:
            todo_service.list_entries = orig

    todos = asyncio.run(scenario())
    assert todos, "应至少派生出一条待办"
    for t in todos:
        assert t["key"] == t["todoKey"]


def test_todo_categories_cover_all_known_rules():
    """规则全集都必须有归属分类（未匹配银行流水归结账向导处理，不再派生待办）。"""
    known_rules = {
        "opening_balance_required",
        "tax_registration_unsynced",
        "missing_document", "invoice_unpaid", "income_invoice", "fixed_asset_depreciation",
        "intangible_asset_amortization", "entertainment_limit", "ad_limit",
        "owner_transfer_nature", "filing_deadline", "personal_proxy_withholding",
        "intangible_review", "intangible_expiry",
    }
    assert set(TODO_CATEGORIES) == known_rules
    assert TODO_CATEGORIES["tax_registration_unsynced"] == "setup"
    assert set(TODO_CATEGORIES.values()) == {
        "setup", "filing", "receipt", "reimburse", "billing", "risk", "intangible",
    }


def test_non_operating_inflows_silently_exempt_from_invoice_confirmation():
    """微信提现、银行结息等非经营流入静默豁免待开票确认，并被收入自动留痕清单。"""
    from services.todo_service import derive_silent_resolved_items

    entries = [
        _entry(id="w1", direction="income", amount="58.47", title="微信支付提现到账-2026-06-18",
               category="微信支付结算", accountCode="1012001"),
        _entry(id="i1", direction="income", amount="12.30", title="银行结息-2026-06-21",
               category="利息收入", accountCode="5603005"),
        _entry(id="sales", direction="income", amount="8800.00", title="软件开发技术服务费",
               category="主营业务收入", accountCode="5001"),
    ]
    todos = _derive_entry_todos(entries)
    rules = {t["meta"]["ruleId"] for t in todos}
    # 微信提现和银行结息不产生待办
    assert "income_invoice" in rules
    assert len([t for t in todos if t["meta"]["ruleId"] == "income_invoice"]) == 1
    assert todos[0]["meta"]["entryId"] == "sales"

    # 留痕清单包含 2 项
    silent_items = derive_silent_resolved_items(entries)
    assert len(silent_items) == 2
    assert {item["entryId"] for item in silent_items} == {"w1", "i1"}


def test_receivable_collection_does_not_generate_invoice_confirmation_todo():
    """收回客户欠款不产生开票确认卡，避免把应收账款回款误当新增收入要求开票。"""
    todos = _derive_entry_todos([
        _entry(id="collect", direction="income", amount="780.00", category="收回客户欠款",
               title="收取客户商标版权登记及数字存证代理费",
               counterparty="海南止观山芝健康产业有限公司",
               source="bank_import", billingStatus="reconciled", occurDate="2026-11-06"),
    ])
    assert "income_invoice" not in _rule_ids(todos)


def test_income_invoice_todo_title_prefers_counterparty_and_keeps_identity_meta():
    todos = _derive_entry_todos([
        _entry(id="income-cp", direction="income", amount="1200.00", category="主营业务收入",
               title="商标注册代理服务收款", counterparty="海南止观山芝健康产业有限公司",
               source="bank_import", billingStatus="reconciled", occurDate="2026-11-20"),
    ])
    todo = next(t for t in todos if t["meta"]["ruleId"] == "income_invoice")
    assert todo["title"] == "海南止观山芝健康产业有限公司 - 开票状态确认"
    assert todo["meta"]["counterparty"] == "海南止观山芝健康产业有限公司"
    assert todo["meta"]["occurDate"] == "2026-11-20"
    assert todo["meta"]["businessSummary"] == "商标注册代理服务收款"


def test_platform_income_invoice_todo_title_does_not_use_merchant_self_name():
    """平台账单 title 可能填的是商户自身名称，缺客户时应显示平台收款摘要与订单尾号。"""
    todos = _derive_entry_todos([
        _entry(id="income-huilaimi", direction="income", amount="680.00", category="主营业务收入",
               title="海口中旗红知识产权代理有限公司", merchant="汇来米", remark="汇来米收款",
               source="huilaimi_bill", platform="huilaimi",
               platform_order_no="ORDER-123456",
               billingStatus="reconciled", occurDate="2026-10-27"),
    ])
    todo = next(t for t in todos if t["meta"]["ruleId"] == "income_invoice")
    assert todo["title"] == "汇来米收款 - 开票状态确认"
    assert todo["meta"]["platformOrderTail"] == "123456"
    assert "海口中旗红" not in todo["title"]
    assert "businessSummary" not in todo["meta"]


def test_same_amount_invoice_and_expense_merge_into_single_paired_todo():
    """研发相关支出与同金额发票（500元）自动撮合为单张发票卡片，并带有一键核销建议。"""
    entries = [
        _entry(id="e-exp", direction="expense", amount="500.00", title="研发相关支出",
               remark="支付的 deepseek api 调用费用，用于研发", occurDate="2026-05-31",
               source="bank_import", billingStatus="no_document"),
        _entry(id="e-inv", direction="expense", amount="500.00",
               title="发票-杭州深度求索人工智能基础技术研究有限公司",
               merchant="杭州深度求索人工智能基础技术研究有限公司",
               occurDate="2026-06-02", source="invoice_import", billingStatus="has_invoice"),
    ]
    todos = _derive_entry_todos(entries)
    # 不再产生两个割裂的待办，只保留一个待报销/付款卡片
    rules = [t["meta"]["ruleId"] for t in todos]
    assert rules == ["invoice_unpaid"]
    inv_todo = todos[0]
    meta = inv_todo["meta"]
    assert meta["candidateExpenseId"] == "e-exp"
    assert meta["candidateExpenseTitle"] == "研发相关支出"
    assert meta["aiSuggestion"]["action"] == "link_invoice_expense"
    assert "研发相关支出" in meta["aiSuggestion"]["label"]
    assert "deepseek" in meta["aiSuggestion"]["reason"].lower() or "深度求索" in meta["aiSuggestion"]["reason"]


def test_invoice_unpaid_todo_carries_invoice_identity():
    """待报销卡片必须带开票日期/票号/品名——同供应商同金额多张时靠这些字段区分。"""
    entries = [
        _entry(
            id="e-inv", direction="expense", amount="500.00",
            title="发票-杭州深度求索人工智能基础技术研究有限公司",
            occurDate="2026-07-01", source="invoice_import", billingStatus="has_invoice",
            invoiceNumber="26332000000123456789", invoice_date="2026-06-02",
            item_name="信息技术服务*API 调用服务",
        ),
    ]
    todos = _derive_entry_todos(entries)
    assert [t["meta"]["ruleId"] for t in todos] == ["invoice_unpaid"]
    meta = todos[0]["meta"]
    assert meta["invoiceNumber"] == "26332000000123456789"
    # 票面开票日期优先于记账业务日期（补记不改原始单据日期）
    assert meta["invoiceDate"] == "2026-06-02"
    assert meta["invoiceDateLabel"] == "开票日期"
    assert meta["itemName"] == "信息技术服务*API 调用服务"
    # AI 建议要引用具体票据，而不是泛泛猜支付渠道
    assert "2026-06-02" in meta["aiSuggestion"]["reason"]


def test_invoice_todo_falls_back_to_occur_date_for_receipt_import():
    """收据导入没有票面日期时，身份行退回业务发生日期，不能留空。"""
    entries = [
        _entry(
            id="e-receipt", direction="expense", amount="500.00",
            title="发票-某供应商", occurDate="2026-06-05",
            source="receipt_import", billingStatus="has_invoice",
        ),
    ]
    todos = _derive_entry_todos(entries)
    assert [t["meta"]["ruleId"] for t in todos] == ["invoice_unpaid"]
    meta = todos[0]["meta"]
    assert meta["invoiceDate"] == "2026-06-05"
    assert meta["invoiceDateLabel"] == "发生日期"
    assert "invoiceNumber" not in meta


def _payable_shape_pair(*, invoice_overrides: dict) -> list[dict]:
    """跨期"发票先到、付款后确认"的典型凭证对：5 月公户付款 + 6 月同额供应商发票。"""
    payment = _entry(
        id="e-pay", direction="expense", amount="500.00",
        title="支付杭州深度求索人工智能基础技术研究有限公司往来款",
        occurDate="2026-05-31", source="bank_import", billingStatus="no_document",
    )
    invoice = _entry(
        id="e-inv", direction="expense", amount="500.00",
        title="发票-杭州深度求索人工智能基础技术研究有限公司",
        merchant="杭州深度求索人工智能基础技术研究有限公司",
        occurDate="2026-06-02", source="invoice_import", billingStatus="has_invoice",
    )
    invoice.update(invoice_overrides)
    return [payment, invoice]


def test_posted_archive_only_invoice_still_matches_missing_doc_expense():
    """已过账的 archive-only 发票（平台手续费误归档后确认/跨期确认）仍进撮合池，
    否则付款侧「待补票据」无人认领——发票列表有票、待办却永远报缺（2026-10-31 实测）。"""
    entries = _payable_shape_pair(invoice_overrides={"isArchiveOnly": True, "voucherStatus": "posted"})
    todos = _derive_entry_todos(entries)
    rules = [t["meta"]["ruleId"] for t in todos]
    assert rules == ["invoice_unpaid"]
    assert todos[0]["meta"]["candidateExpenseId"] == "e-pay"
    assert todos[0]["meta"]["aiSuggestion"]["action"] == "link_invoice_expense"


def test_draft_archive_only_invoice_stays_out_of_matching_pool():
    """draft 底稿（纯证据未记账）不进撮合池：付款侧待补票据保留，发票侧不催付款。"""
    entries = _payable_shape_pair(invoice_overrides={"isArchiveOnly": True, "voucherStatus": "draft"})
    todos = _derive_entry_todos(entries)
    rules = [t["meta"]["ruleId"] for t in todos]
    assert rules == ["missing_document"]


def test_list_todos_excludes_unmatched_bank_statements():
    """未匹配银行流水收敛在月度结账向导集中认领，list_todos 不再派生流水待办。"""
    import asyncio

    from services import todo_service
    from services.bank_service import get_matched_entry_ids
    from services.database import get_conn

    company_id = "c-no-stmt-todo"

    async def scenario():
        await get_matched_entry_ids(company_id)
        conn = await get_conn()
        try:
            await conn.execute("DELETE FROM bank_statements WHERE company_id = ?", (company_id,))
            await conn.execute(
                "INSERT INTO bank_statements "
                "(id, company_id, transaction_date, description, amount, balance, statement_id, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("stmt-unmatched-1", company_id, "2026-06-18", "入账 | 附言: 微信收款", "58.47", "1058.47", "batch-1", "2026-06-18T00:00:00Z"),
            )
            await conn.commit()
        finally:
            await conn.close()

        async def fake_entries(user_id, cid, *, lite=False):
            return []

        orig = todo_service.list_entries
        todo_service.list_entries = fake_entries
        try:
            return await todo_service.list_todos("u1", company_id)
        finally:
            todo_service.list_entries = orig

    todos = asyncio.run(scenario())
    assert all(t.get("type") != "bank" for t in todos)
    assert all((t.get("meta") or {}).get("ruleId") != "unmatched_statement" for t in todos)
    assert all(not str(t.get("todoKey") or "").startswith("stmt:") for t in todos)


def test_non_invoice_expenses_silently_exempt_from_missing_document_todo():
    """税费、罚款/滞纳金、银行利息/汇兑、社保与工资模块凭证不生成「补充票据」待办；
    银行手续费属于增值税应税服务，需凭银行开具的发票扣除，≥10 元时必须提醒补票。"""
    from services.todo_service import derive_silent_resolved_items

    entries = [
        _entry(
            id="exp-tax",
            title="税费缴纳（金库杭州市余杭区支库）",
            category="税费缴纳",
            accountCode="2221026",
            amount="200.00",
            billingStatus="reconciled",
        ),
        _entry(
            id="exp-fine",
            title="未及时申报个税罚款",
            category="罚款支出",
            accountCode="5711011",
            amount="200.00",
            billingStatus="reconciled",
        ),
        _entry(
            id="exp-late",
            title="逾期缴税滞纳金",
            category="税收滞纳金",
            accountCode="5711010",
            amount="120.00",
            billingStatus="reconciled",
        ),
        _entry(
            id="exp-bank-fee",
            title="对公账户管理费",
            category="银行手续费",
            accountCode="5603002",
            amount="80.00",
            billingStatus="reconciled",
        ),
        _entry(
            id="exp-bank-interest",
            title="银行贷款利息",
            category="利息费用",
            accountCode="5603001",
            amount="500.00",
            billingStatus="reconciled",
        ),
        _entry(
            id="exp-ss",
            title="缴纳社保公积金",
            category="社保公积金",
            accountCode="221102",
            amount="1200.00",
            billingStatus="reconciled",
        ),
        _entry(
            id="exp-office",
            title="购买办公耗材",
            category="办公费",
            accountCode="5602001",
            amount="320.00",
            billingStatus="no_document",
        ),
        _entry(
            id="exp-salary-accrual",
            title="2026-10月计提员工工资及社保",
            category="人力成本",
            accountCode="5602",
            sourceType="salary_accrual",
            amount="19025.88",
            billingStatus="no_document",
        ),
        # 同样记「人力成本」，但手工录入的临时劳务费不是工资模块凭证，
        # 仍需要合同/发票，不能被来源豁免顺带放过。
        _entry(
            id="exp-labor-manual",
            title="临时劳务费",
            category="人力成本",
            accountCode="5401001",
            sourceType="manual",
            amount="2000.00",
            billingStatus="no_document",
        ),
    ]

    todos = _derive_entry_todos(entries)
    missing_doc_ids = {
        t["meta"]["entryId"] for t in todos if t["meta"]["ruleId"] == "missing_document"
    }
    # 银行手续费（5603002）不再静默豁免：25/80 元这类金额必须提醒补开银行发票。
    assert missing_doc_ids == {"exp-bank-fee", "exp-office", "exp-labor-manual"}

    silent_items = derive_silent_resolved_items(entries)
    by_id = {item["entryId"]: item for item in silent_items}
    assert set(by_id) == {
        "exp-tax", "exp-fine", "exp-late", "exp-bank-interest", "exp-ss", "exp-salary-accrual",
    }
    assert all(item["categoryLabel"] == "自动免补票核验" for item in silent_items)
    assert "回单" in by_id["exp-tax"]["reason"]
    assert "罚款" in by_id["exp-fine"]["reason"]
    assert "工资模块" in by_id["exp-salary-accrual"]["reason"]
    assert "利息" in by_id["exp-bank-interest"]["reason"]


def test_deterministic_todos_skip_llm_advice():
    """个税扣缴等法定申报、期初建账、固定资产折旧与无形资产类待办不调 LLM 生成建议。"""
    import asyncio
    from unittest.mock import patch

    from services import todo_service

    assert not todo_service._is_llm_advice_eligible(
        {"category": "filing", "meta": {"ruleId": "filing_deadline"}}
    )
    assert not todo_service._is_llm_advice_eligible(
        {"category": "setup", "meta": {"ruleId": "opening_balance_required"}}
    )
    assert not todo_service._is_llm_advice_eligible(
        {"category": "intangible", "meta": {"ruleId": "intangible_expiry"}}
    )
    assert not todo_service._is_llm_advice_eligible(
        {"category": "risk", "meta": {"ruleId": "fixed_asset_depreciation"}}
    )
    assert todo_service._is_llm_advice_eligible(
        {"category": "receipt", "meta": {"ruleId": "missing_document"}}
    )
    assert todo_service._is_llm_advice_eligible(
        {"category": "reimburse", "meta": {"ruleId": "invoice_unpaid"}}
    )

    filing_only = [
        {
            "todoKey": "filing:dl-iit-2026-11",
            "type": "filing",
            "category": "filing",
            "title": "个税扣缴（2026-11）",
            "desc": "每月必须申报；没有员工或没发工资时，也要做零申报。",
            "done": False,
            "dismissed": False,
            "meta": {"ruleId": "filing_deadline"},
        }
    ]

    async def fake_list_todos(_uid: str, _cid: str):
        return filing_only

    orig_list = todo_service.list_todos
    todo_service.list_todos = fake_list_todos
    try:
        with patch("services.llm.safe_chat_text_json") as mock_llm:
            result = asyncio.run(todo_service.advise_todos_with_llm("u1", "c1"))
            mock_llm.assert_not_called()
            assert "aiSuggestion" not in (result[0].get("meta") or {})
    finally:
        todo_service.list_todos = orig_list


def test_todo_ai_advice_requests_token_budget_and_parse_retry():
    """生产 2026-12-14：10 条待办的中文 JSON 按默认 2048 max_tokens 被截断成非法 JSON、
    deepseek-flash 偶发空回复且 max_retries=1 不重试，导致 AI 建议全部静默降级。"""
    import asyncio
    from unittest.mock import patch

    from services import todo_service

    todos = [{
        "todoKey": "entry:inv-1:invoice_unpaid",
        "category": "reimburse",
        "title": "发票未付款",
        "amount": "100.00",
        "desc": "已收到发票尚未付款",
        "done": False,
        "dismissed": False,
        "meta": {"ruleId": "invoice_unpaid"},
    }]

    async def fake_list_todos(_uid: str, _cid: str):
        return todos

    captured = {}

    def fake_safe_chat(system_prompt, user_message, fallback, **kwargs):
        captured.update(kwargs)
        return {
            "entry:inv-1:invoice_unpaid": {
                "action": "match_bank_flow",
                "label": "匹配流水",
                "reason": "这笔发票已付款，和银行流水对上即可。",
            }
        }

    orig_list = todo_service.list_todos
    todo_service.list_todos = fake_list_todos
    try:
        with patch("services.llm.safe_chat_text_json", side_effect=fake_safe_chat):
            result = asyncio.run(todo_service.advise_todos_with_llm("u1", "c1"))
    finally:
        todo_service.list_todos = orig_list

    assert captured["max_tokens"] >= 4096
    assert captured["max_retries"] >= 2
    assert captured["retry_on_parse"] is True
    advice = result[0]["meta"]["aiSuggestion"]
    assert advice["source"] == "llm"
    assert advice["label"] == "匹配流水"


def test_personal_proxy_withholding_invoice_detection_and_tiers():
    """自然人代开进项发票按 2026-11-01 政策节点及 800/1000 元三档精准生成扣缴待办且不调 LLM。"""
    from datetime import date
    from decimal import Decimal

    from services import todo_service

    assert not todo_service._is_llm_advice_eligible(
        {"category": "filing", "meta": {"ruleId": "personal_proxy_withholding"}}
    )

    assert todo_service._estimate_labor_iit(Decimal("300")) == Decimal("0.00")
    assert todo_service._estimate_labor_iit(Decimal("2000")) == Decimal("240.00")
    assert todo_service._estimate_labor_iit(Decimal("5000")) == Decimal("800.00")

    invoices = [
        # 1) 身份证号 + 个人姓名，2026-11-05，¥300（<=800 免征增值税+个税参考0，零/免税申报）
        {
            "id": "inv-1",
            "direction": "expense",
            "invoiceStatus": "normal",
            "invoiceNumber": "26330001",
            "invoiceDate": date(2026, 11, 5),
            "sellerName": "王翼",
            "sellerTaxId": "330106199001011234",
            "amountInclTax": Decimal("300.00"),
            "remark": "",
        },
        # 2) XML withholdingNotice=True，2026-11-05，¥900（800-1000：个税20，增值税免征）
        {
            "id": "inv-2",
            "direction": "expense",
            "invoiceStatus": "normal",
            "invoiceNumber": "26330002",
            "invoiceDate": date(2026, 11, 5),
            "sellerName": "李四",
            "sellerTaxId": "",
            "amountInclTax": Decimal("900.00"),
            "remark": "",
        },
        # 3) 备注含「代开」，2026-11-05，¥2020（不含税2000：个税244，增值税20）
        {
            "id": "inv-3",
            "direction": "expense",
            "invoiceStatus": "normal",
            "invoiceNumber": "26330003",
            "invoiceDate": date(2026, 11, 5),
            "sellerName": "张伟",
            "sellerTaxId": "",
            "amountExclTax": Decimal("2000.00"),
            "amountInclTax": Decimal("2020.00"),
            "remark": "税务机关代开",
        },
        # 4) 2026-10-31（新政前）：仅提示劳务报酬个税
        {
            "id": "inv-4",
            "direction": "expense",
            "invoiceStatus": "normal",
            "invoiceNumber": "26330004",
            "invoiceDate": date(2026, 10, 31),
            "sellerName": "王翼",
            "sellerTaxId": "330106199001011234",
            "amountInclTax": Decimal("300.00"),
            "remark": "依法代扣代缴个人所得税",
        },
        # 5) 普通企业进项发票：不触发
        {
            "id": "inv-corp",
            "direction": "expense",
            "invoiceStatus": "normal",
            "invoiceNumber": "26330099",
            "invoiceDate": date(2026, 11, 5),
            "sellerName": "深圳市腾讯计算机系统有限公司",
            "sellerTaxId": "91440300708461136T",
            "amountInclTax": Decimal("300.00"),
            "remark": "",
        },
    ]

    todos = todo_service._build_personal_proxy_withholding_todos(invoices, {"inv-2"})
    assert [t["meta"]["invoiceNumber"] for t in todos] == [
        "26330001", "26330002", "26330003", "26330004"
    ]

    t1, t2, t3, t4 = todos
    assert t1["meta"]["dueDate"] == "2026-12-15"
    assert t1["meta"]["vatWithholdingApplicable"] is True
    assert t1["meta"]["vatOverThreshold"] is False
    assert t1["meta"]["estimatedIit"] == "0.00"
    assert t1["meta"]["estimatedVat"] == "0.00"
    assert "零/免税申报" in t1["desc"]

    assert t2["meta"]["vatOverThreshold"] is False
    assert t2["meta"]["estimatedIit"] == "20.00"
    assert t2["meta"]["estimatedVat"] == "0.00"
    assert "未达 1,000 元" in t2["desc"]

    assert t3["meta"]["vatOverThreshold"] is True
    assert t3["meta"]["estimatedIit"] == "244.00"
    assert t3["meta"]["estimatedVat"] == "20.00"
    assert "已达 1,000 元" in t3["desc"]
    assert "七类服务" in t3["desc"]

    assert t4["meta"]["dueDate"] == "2026-11-15"
    assert t4["meta"]["vatWithholdingApplicable"] is False
    assert "劳务报酬所得" in t4["desc"]


def test_summarize_todos_counts_pending_and_high_only():
    """轻量汇总口径：只统计未办结且未忽略条目，且不触发 autoResolved 的二次全量查询。"""
    import asyncio
    from unittest.mock import patch
    from deps.auth import AuthContext
    from routers import todo as todo_router
    from services import todo_service

    sample_todos = [
        {"todoKey": "t1", "done": False, "dismissed": False, "priority": "high"},
        {"todoKey": "t2", "done": False, "dismissed": False, "priority": "medium"},
        {"todoKey": "t3", "done": True, "dismissed": False, "priority": "high"},
        {"todoKey": "t4", "done": False, "dismissed": True, "priority": "high"},
        {"todoKey": "t5", "done": False, "dismissed": False, "priority": "low"},
    ]

    async def fake_list_todos(_uid: str, _cid: str):
        return sample_todos

    with (
        patch.object(todo_service, "list_todos", side_effect=fake_list_todos),
        patch.object(todo_service, "list_entries", side_effect=AssertionError("should not query full entries")),
    ):
        summary = asyncio.run(todo_service.summarize_todos("u1", "c1"))
        assert summary == {"pendingCount": 3, "highCount": 1}

        ctx = AuthContext(user_id="u1", company_id="c1", role="owner")
        route_res = asyncio.run(todo_router.get_todo_summary(ctx))
        assert route_res == {"pendingCount": 3, "highCount": 1}


def test_linked_invoice_entry_skips_missing_document_and_income_invoice_todos():
    """权威 invoices 表已绑定活凭证时，即使投影缺 invoiceNumber 且 billingStatus=reconciled，也不得误报补充票据或待开票。"""
    zhipu_entry = _entry(
        id="e-zhipu",
        title="发票-浙江智谱新篇科技有限公司",
        direction="expense",
        amount="693.84",
        category="信息技术服务费",
        source="manual",
        billingStatus="reconciled",
    )
    income_entry = _entry(
        id="e-sales",
        title="技术服务收款",
        direction="income",
        amount="1200.00",
        category="主营业务收入",
        source="bank_import",
        billingStatus="reconciled",
    )

    # 未绑定权威发票行时正常提示
    assert _rule_ids(_derive_entry_todos([zhipu_entry])) == {"missing_document"}
    assert _rule_ids(_derive_entry_todos([income_entry])) == {"income_invoice"}

    # 绑定权威发票行后不再误报
    todos = _derive_entry_todos(
        [zhipu_entry, income_entry],
        linked_invoice_entry_ids={"e-zhipu", "e-sales"},
    )
    assert todos == []


def test_snake_case_invoice_type_and_invoice_payment_skip_document_todos():
    """兼容蛇形键 invoice_type，且 invoice_payment 发票付款/收款结算凭证不触发补充票据或开票确认。"""
    entries = [
        _entry(
            id="e-snake-exp",
            direction="expense",
            amount="500.00",
            source="manual",
            billingStatus="reconciled",
            invoice_type="数电普票",
        ),
        _entry(
            id="e-snake-inc",
            direction="income",
            amount="800.00",
            category="主营业务收入",
            source="manual",
            billingStatus="reconciled",
            invoice_type="数电专票",
        ),
        _entry(
            id="e-pay-out",
            title="付款-发票-浙江智谱新篇科技有限公司",
            direction="expense",
            amount="693.84",
            category="发票付款",
            source="invoice_payment",
            billingStatus="reconciled",
        ),
        _entry(
            id="e-pay-in",
            title="收款-发票-客户",
            direction="income",
            amount="1200.00",
            category="发票收款",
            source="invoice_payment",
            billingStatus="reconciled",
        ),
    ]
    assert _derive_entry_todos(entries) == []


def test_load_linked_invoice_entry_ids_filters_normal_invoices_only():
    """_load_linked_invoice_entry_ids 仅返回 normal 且已绑定 entry_id 的发票凭证 ID，排除 red/reversed/未入账。"""
    import asyncio
    from datetime import date
    from decimal import Decimal
    from sqlalchemy import delete
    from db.models import Invoice, JournalEntry
    from db.session import session_scope
    from services.accounting_core_service import ensure_tenant
    from services.entry_service import _ensure_schema
    from services.todo_service import _load_linked_invoice_entry_ids

    company_id = "c-linked-inv-test"

    async def scenario():
        await _ensure_schema()
        async with session_scope() as session:
            await ensure_tenant(session, company_id, "u1")
            await session.execute(delete(Invoice).where(Invoice.company_id == company_id))
            await session.execute(delete(JournalEntry).where(JournalEntry.company_id == company_id))
            for eid in ("e-normal", "e-red", "e-reversed"):
                session.add(
                    JournalEntry(
                        id=eid,
                        company_id=company_id,
                        occurred_on=date(2026, 11, 5),
                        period_start=date(2026, 11, 1),
                        summary=f"测试凭证-{eid}",
                        status="posted",
                        entry_type="standard",
                        created_by="u1",
                    )
                )
            await session.flush()
            session.add_all([
                Invoice(
                    id="inv-normal",
                    company_id=company_id,
                    entry_id="e-normal",
                    direction="expense",
                    invoice_number="INV-NORMAL-1",
                    dedup_fingerprint="INV-NORMAL-1",
                    invoice_status="normal",
                    amount_incl_tax=Decimal("693.84"),
                ),
                Invoice(
                    id="inv-red",
                    company_id=company_id,
                    entry_id="e-red",
                    direction="expense",
                    invoice_number="INV-RED-1",
                    dedup_fingerprint="INV-RED-1",
                    invoice_status="red",
                    amount_incl_tax=Decimal("-100.00"),
                ),
                Invoice(
                    id="inv-rev",
                    company_id=company_id,
                    entry_id="e-reversed",
                    direction="expense",
                    invoice_number="INV-REV-1",
                    dedup_fingerprint="INV-REV-1",
                    invoice_status="reversed",
                    amount_incl_tax=Decimal("200.00"),
                ),
                Invoice(
                    id="inv-unbound",
                    company_id=company_id,
                    entry_id=None,
                    direction="expense",
                    invoice_number="INV-UNBOUND-1",
                    dedup_fingerprint="INV-UNBOUND-1",
                    invoice_status="normal",
                    amount_incl_tax=Decimal("300.00"),
                ),
            ])
        return await _load_linked_invoice_entry_ids(company_id)

    linked = asyncio.run(scenario())
    assert linked == {"e-normal"}


def test_extract_red_offset_invoice_number_and_full_offset_pairing():
    """蓝字发票 + 未收付款的全额红字发票成对抵消，待办不应再催收/催付（跨月与部分红冲除外）。"""
    from services.invoice_service import (
        extract_red_offset_invoice_number,
        find_full_red_invoice_offset_entry_ids,
    )

    # 1) 真实数电红字发票备注：只提取被红冲蓝字票号，不能抓到信息确认单号
    remark1 = "被红冲蓝字数电发票号码：26462000000764570551 红字发票信息确认单编号：46010626101000511677"
    assert extract_red_offset_invoice_number(remark1) == "26462000000764570551"
    assert extract_red_offset_invoice_number("对应正数发票号码: 12345678") == "12345678"
    assert extract_red_offset_invoice_number("普通备注") == ""

    # 2) 2 张蓝字 + 2 张全额红字（与生产真实案例一致）-> 全部退出，0 待办
    entries = [
        _entry(
            id="b1",
            direction="income",
            source="invoice_import",
            occurDate="2026-10-14",
            amount="1800.00",
            invoiceNumber="26462000000764570551",
            buyer_name="三亚临春第壹城市更新开发建设有限公司",
            billingStatus="has_invoice",
        ),
        _entry(
            id="r1",
            direction="income",
            source="invoice_import",
            occurDate="2026-10-20",
            amount="-1800.00",
            invoiceNumber="26462000000773671216",
            remark=remark1,
            buyer_name="三亚临春第壹城市更新开发建设有限公司",
            billingStatus="has_invoice",
        ),
        _entry(
            id="b2",
            direction="income",
            source="invoice_import",
            occurDate="2026-10-20",
            amount="1800.00",
            invoiceNumber="26462000000777254806",
            buyer_name="三亚临春第壹城市更新开发建设有限公司",
            billingStatus="has_invoice",
        ),
        _entry(
            id="r2",
            direction="income",
            source="invoice_import",
            occurDate="2026-10-26",
            amount="-1800.00",
            invoiceNumber="26462000000789959791",
            remark="被红冲蓝字数电发票号码：26462000000777254806 红字发票信息确认单编号：46010626101001216311",
            buyer_name="三亚临春第壹城市更新开发建设有限公司",
            billingStatus="has_invoice",
        ),
    ]
    assert find_full_red_invoice_offset_entry_ids(entries) == {"b1", "r1", "b2", "r2"}
    assert _derive_entry_todos(entries) == []

    # 3) 跨月边界：10 月蓝字、11 月红字 -> 查 10 月不得提前抵消，查 11 月才成对抵消
    cross_month = [
        _entry(
            id="oct-b",
            direction="income",
            source="invoice_import",
            occurDate="2026-10-25",
            amount="2000.00",
            invoiceNumber="26460000000000000001",
            billingStatus="has_invoice",
        ),
        _entry(
            id="nov-r",
            direction="income",
            source="invoice_import",
            occurDate="2026-11-03",
            amount="-2000.00",
            invoiceNumber="26460000000000000002",
            remark="被红冲蓝字数电发票号码：26460000000000000001",
            billingStatus="has_invoice",
        ),
    ]
    assert find_full_red_invoice_offset_entry_ids(cross_month, up_to_month="2026-10") == set()
    assert find_full_red_invoice_offset_entry_ids(cross_month, up_to_month="2026-11") == {"oct-b", "nov-r"}

    # 4) 部分红冲（10000 vs -2000）与已收款（reconciled）均不得误抵消
    protected = [
        _entry(
            id="part-b",
            direction="income",
            source="invoice_import",
            occurDate="2026-10-05",
            amount="10000.00",
            invoiceNumber="INV-PART-1",
            billingStatus="has_invoice",
        ),
        _entry(
            id="part-r",
            direction="income",
            source="invoice_import",
            occurDate="2026-10-12",
            amount="-2000.00",
            invoiceNumber="INV-PART-2",
            remark="被红冲蓝字数电发票号码：INV-PART-1",
            billingStatus="has_invoice",
        ),
        _entry(
            id="rec-b",
            direction="income",
            source="invoice_import",
            occurDate="2026-10-05",
            amount="3000.00",
            invoiceNumber="INV-REC-1",
            billingStatus="reconciled",
        ),
        _entry(
            id="rec-r",
            direction="income",
            source="invoice_import",
            occurDate="2026-10-15",
            amount="-3000.00",
            invoiceNumber="INV-REC-2",
            remark="被红冲蓝字数电发票号码：INV-REC-1",
            billingStatus="has_invoice",
        ),
    ]
    assert find_full_red_invoice_offset_entry_ids(protected) == set()
