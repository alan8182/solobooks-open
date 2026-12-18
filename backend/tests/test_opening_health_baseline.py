# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""Tests for Opening Health Baseline adapter and opening balance integration."""
from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from db.base import Base
import db.models  # noqa: F401
from db.models import Company, JournalEntry
from services.accounting_core_service import ensure_tenant, issue_step_up_token
from services.opening_balance_service import (
    get_opening_details,
    reset_opening_balances,
    save_opening_balances,
)
from services.opening_health_baseline_service import build_opening_health_baseline


@pytest.fixture
async def baseline_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sm = async_sessionmaker(engine, expire_on_commit=False, autoflush=True)
    async with sm() as session:
        async with session.begin():
            await ensure_tenant(session, "c_base", "owner_u1")
        yield session
    await engine.dispose()


def test_clean_new_company_skips_baseline():
    """仅含银行存款 1002 + 实收资本 3001 且无 YTD 的纯净新公司，自动跳过基线排查。"""
    res = build_opening_health_baseline(
        items=[
            {"account_code": "1002", "account_name": "银行存款", "debit_balance": "100000.00", "credit_balance": "0.00"},
            {"account_code": "3001", "account_name": "实收资本", "debit_balance": "0.00", "credit_balance": "100000.00"},
        ],
        ytd_items=None,
        company_payload={"type": "有限责任公司", "taxpayerType": "small_scale"},
        start_period="2026-01",
        fiscal_year=2026,
    )
    assert res["status"] == "skipped"
    assert res["skipReason"] == "new_company_minimal"
    assert res["healthLevel"] == "CLEAN_START"
    assert res["totalScore"] is None
    assert res["items"] == []


def test_duplicate_account_codes_aggregated_without_error():
    """多客商 / 多银行账户拆分的同科目多行期初，聚合后不触发 _normalize_rows 重复报错，且能准确命中 R-01。"""
    res = build_opening_health_baseline(
        items=[
            {"account_code": "1002", "account_name": "银行存款", "debit_balance": "30000.00", "credit_balance": "0.00", "bank_account_name": "招行基本户"},
            {"account_code": "1002", "account_name": "银行存款", "debit_balance": "20000.00", "credit_balance": "0.00", "bank_account_name": "工行一般户"},
            {"account_code": "1221", "account_name": "其他应收款", "debit_balance": "40000.00", "credit_balance": "0.00", "partner_name": "张三"},
            {"account_code": "1221", "account_name": "其他应收款", "debit_balance": "30000.00", "credit_balance": "0.00", "partner_name": "李四"},
            {"account_code": "3001", "account_name": "实收资本", "debit_balance": "0.00", "credit_balance": "120000.00"},
        ],
        ytd_items=None,
        company_payload={"type": "有限责任公司", "taxpayerType": "small_scale"},
        start_period="2026-01",
        fiscal_year=2026,
    )
    assert res["status"] == "ready"
    codes = [it["code"] for it in res["items"]]
    assert "R-01" in codes
    assert "R-04" not in codes  # R-04 试算平衡已裁剪
    r01 = next(it for it in res["items"] if it["code"] == "R-01")
    assert r01["tier"] == "focus"
    assert "70,000.00" in r01["amount"]
    assert "20%" in r01["bossDesc"]


def test_individual_company_r01_avoids_20_percent_dividend_tax_claim():
    """个体工商户命中 R-01 时不应出现 20% 视同分红个税敞口，且 R-09 实收资本不适用。"""
    res = build_opening_health_baseline(
        items=[
            {"account_code": "1002", "account_name": "银行存款", "debit_balance": "20000.00", "credit_balance": "0.00"},
            {"account_code": "1221", "account_name": "其他应收款", "debit_balance": "60000.00", "credit_balance": "0.00"},
            {"account_code": "2202", "account_name": "应付账款", "debit_balance": "0.00", "credit_balance": "80000.00"},
        ],
        ytd_items=None,
        company_payload={"type": "个体工商户", "taxpayerType": "small_scale"},
        start_period="2026-01",
        fiscal_year=2026,
    )
    assert res["status"] == "ready"
    assert res["companyProfile"]["companyType"] == "INDIVIDUAL"
    codes = [it["code"] for it in res["items"]]
    assert "R-01" in codes
    assert "R-09" not in codes
    r01 = next(it for it in res["items"] if it["code"] == "R-01")
    assert r01["estimatedExposure"] == ""
    assert "无需缴纳 20% 分红个税" in r01["bossDesc"]


def test_rules_trigger_and_tiering_and_r14_midyear_without_ytd():
    """验证高危/提示分层（R-06/R-07/R-10/R-12 -> focus，R-02 5万 -> notice，R-14 年中无 YTD -> notice）。"""
    res = build_opening_health_baseline(
        items=[
            {"account_code": "1001", "account_name": "库存现金", "debit_balance": "65000.00", "credit_balance": "0.00"},
            {"account_code": "1601", "account_name": "固定资产", "debit_balance": "50000.00", "credit_balance": "0.00"},
            {"account_code": "1405", "account_name": "库存商品", "debit_balance": "0.00", "credit_balance": "12000.00"},
            {"account_code": "2241", "account_name": "其他应付款", "debit_balance": "0.00", "credit_balance": "50000.00"},
            {"account_code": "222100105", "account_name": "销项税额", "debit_balance": "3000.00", "credit_balance": "0.00"},
            {"account_code": "3001", "account_name": "实收资本", "debit_balance": "0.00", "credit_balance": "56000.00"},
        ],
        ytd_items=None,
        company_payload={"type": "一人有限责任公司", "taxpayerType": "small_scale"},
        start_period="2026-06",
        fiscal_year=2026,
    )
    assert res["status"] == "ready"
    by_code = {it["code"]: it for it in res["items"]}
    assert by_code["R-06"]["tier"] == "focus"
    assert by_code["R-07"]["tier"] == "focus"
    assert by_code["R-10"]["tier"] == "focus"
    assert by_code["R-12"]["tier"] == "focus"
    assert by_code["R-02"]["tier"] == "notice"  # 3w~10w 为温和提示
    assert by_code["R-14"]["tier"] == "notice"  # 年中启用未录 YTD
    assert by_code["R-14"]["deduction"] == 0
    assert res["counts"]["focus"] >= 4
    assert res["counts"]["notice"] >= 2
    assert res["totalScore"] is not None
    assert 0 <= res["totalScore"] <= 100


def test_midyear_ytd_triggers_r11_and_r13_without_r14():
    """年中建账带 YTD 损益：招待费超 5‰ 命中 R-11，小规模营收 >= 400 万命中 R-13，且不触发 R-14。"""
    res = build_opening_health_baseline(
        items=[
            {"account_code": "1002", "account_name": "银行存款", "debit_balance": "500000.00", "credit_balance": "0.00"},
            {"account_code": "1122", "account_name": "应收账款", "debit_balance": "100000.00", "credit_balance": "0.00"},
            {"account_code": "3001", "account_name": "实收资本", "debit_balance": "0.00", "credit_balance": "600000.00"},
        ],
        ytd_items=[
            {"account_code": "5001", "account_name": "主营业务收入", "debit_balance": "0.00", "credit_balance": "4200000.00"},
            {"account_code": "5602002", "account_name": "业务招待费", "debit_balance": "35000.00", "credit_balance": "0.00"},
        ],
        company_payload={"type": "有限责任公司", "taxpayerType": "small_scale"},
        start_period="2026-07",
        fiscal_year=2026,
    )
    codes = [it["code"] for it in res["items"]]
    assert "R-11" in codes
    assert "R-13" in codes
    assert "R-14" not in codes


def test_huibaoxin_like_opening_triggers_r12_and_r15_to_r20_with_realistic_score():
    """真实代账交接样本（惠保信口径）：客商级明细应精准命中 R-12 及 R-15~R-20，总分不被稀释。"""
    items = [
        {"account_code": "1001", "account_name": "库存现金", "debit_balance": "50.00", "credit_balance": "0.00"},
        {"account_code": "1002", "account_name": "银行存款", "debit_balance": "12265.09", "credit_balance": "0.00"},
        {"account_code": "1122", "account_name": "应收账款", "partner_name": "梧桐树", "debit_balance": "543.30", "credit_balance": "0.00"},
        {"account_code": "1122", "account_name": "应收账款", "partner_name": "东方大地", "debit_balance": "1614.12", "credit_balance": "0.00"},
        {"account_code": "1123", "account_name": "预付账款", "partner_name": "安徽搜才领智", "debit_balance": "16937.56", "credit_balance": "0.00"},
        {"account_code": "1123", "account_name": "预付账款", "partner_name": "杭州深度求索", "debit_balance": "400.00", "credit_balance": "0.00"},
        {"account_code": "2202", "account_name": "应付账款", "partner_name": "杭州公瑾财务", "debit_balance": "2400.00", "credit_balance": "0.00"},
        {"account_code": "2202", "account_name": "应付账款", "partner_name": "支付宝客户备付金", "debit_balance": "230.00", "credit_balance": "0.00"},
        {"account_code": "2202", "account_name": "应付账款", "partner_name": "河南山南水北人力资源服务有限公司", "debit_balance": "6422.66", "credit_balance": "0.00"},
        {"account_code": "2202", "account_name": "应付账款", "partner_name": "腾讯", "debit_balance": "0.00", "credit_balance": "600.00"},
        {"account_code": "2202", "account_name": "应付账款", "partner_name": "北京九洲科瑞", "debit_balance": "0.00", "credit_balance": "6249.00"},
        {"account_code": "2202", "account_name": "应付账款", "partner_name": "河南山南水北科技有限公司", "debit_balance": "0.00", "credit_balance": "6422.66"},
        {"account_code": "2202", "account_name": "应付账款", "partner_name": "招商银行杭州分行", "debit_balance": "0.00", "credit_balance": "250.00"},
        {"account_code": "2203", "account_name": "预收账款", "partner_name": "财付通", "debit_balance": "0.00", "credit_balance": "30.00"},
        {"account_code": "2211", "account_name": "应付职工薪酬", "debit_balance": "0.00", "credit_balance": "11500.00"},
        {"account_code": "222100105", "account_name": "销项税额", "debit_balance": "922.31", "credit_balance": "0.00"},
        {"account_code": "2241", "account_name": "其他应付款", "partner_name": "", "debit_balance": "1200.00", "credit_balance": "0.00"},
        {"account_code": "2241", "account_name": "其他应付款", "partner_name": "李晴", "debit_balance": "1200.00", "credit_balance": "0.00"},
        {"account_code": "3103", "account_name": "本年利润", "debit_balance": "19220.36", "credit_balance": "0.00"},
        {"account_code": "3104006", "account_name": "未分配利润", "debit_balance": "1748.22", "credit_balance": "0.00"},
    ]
    res = build_opening_health_baseline(
        items=items,
        ytd_items=None,
        company_payload={"type": "有限责任公司", "taxpayerType": "small_scale"},
        start_period="2026-10",
        fiscal_year=2026,
    )
    assert res["status"] == "ready"
    by_code = {it["code"]: it for it in res["items"]}
    for code in ("R-12", "R-15", "R-16", "R-18", "R-19"):
        assert code in by_code and by_code[code]["tier"] == "focus"
    for code in ("R-17", "R-20"):
        assert code in by_code and by_code[code]["tier"] == "notice"
    assert res["totalScore"] is not None
    assert res["totalScore"] < 45
    assert res["healthLevel"] == "HIGH_ATTENTION"


def test_ai_review_anti_hallucination_and_cached_passthrough():
    """AI 语义复核必须过滤不存在的科目编码，且缓存回传不影响确定性分数主权。"""
    from services.opening_health_baseline_service import _sanitize_ai_review

    sanitized = _sanitize_ai_review(
        {
            "summaryBoss": "检测到疑似客商串户与支付渠道错挂。",
            "summaryAccounting": "2202 科目存在借贷等额未对冲。",
            "findings": [
                {
                    "severity": "HIGH",
                    "accountCodes": ["2202"],
                    "amount": "¥6,422.66",
                    "bossTitle": "疑似同一供应商拆挂未对冲",
                    "bossDesc": "河南山南水北两家关联主体借贷等额未对冲。",
                    "bossSuggestion": "启用后做往来对冲凭证清零。",
                    "accountingTitle": "2202 客商简称差异导致串户",
                    "accountingDesc": "应付账款借贷各挂 ¥6,422.66。",
                    "accountingSuggestion": "核实主体关系后录入往来对冲。",
                },
                {
                    "severity": "HIGH",
                    "accountCodes": ["9999"],
                    "bossTitle": "模型编造的不存在科目",
                    "bossDesc": "应被防幻觉过滤器丢弃。",
                },
            ],
        },
        valid_codes={"1002", "2202", "3001"},
    )
    assert sanitized is not None
    assert len(sanitized["findings"]) == 1
    assert sanitized["findings"][0]["accountCodes"] == ["2202"]

    base = build_opening_health_baseline(
        items=[
            {"account_code": "1002", "account_name": "银行存款", "debit_balance": "10000.00", "credit_balance": "0.00"},
            {"account_code": "2202", "account_name": "应付账款", "partner_name": "测试供应商", "debit_balance": "5000.00", "credit_balance": "0.00"},
            {"account_code": "3001", "account_name": "实收资本", "debit_balance": "0.00", "credit_balance": "15000.00"},
        ],
        ytd_items=None,
        company_payload={"type": "有限责任公司", "taxpayerType": "small_scale"},
        start_period="2026-01",
        fiscal_year=2026,
        cached_ai_review=sanitized,
    )
    assert base["aiReview"] is not None
    assert len(base["aiReview"]["findings"]) == 1


@pytest.mark.asyncio
async def test_opening_save_persists_baseline_and_reset_reimport_versions_it(baseline_session):
    """端到端：保存期初自动写入 metadata_json['healthBaseline']，get_opening_details 可读出，冲销重导后代数递增并重新生成。"""
    session = baseline_session
    company = await session.get(Company, "c_base")
    company.payload = {
        **(company.payload or {}),
        "type": "有限责任公司",
        "taxpayerType": "small_scale",
    }
    await session.flush()

    # 1. 第 1 代期初（含 1001 现金 80,000，触发 R-07）
    token1 = await issue_step_up_token(
        session, company_id="c_base", user_id="owner_u1", action="adjust_opening_balance"
    )
    res1 = await save_opening_balances(
        "c_base",
        2026,
        [
            {"account_code": "1001", "account_name": "库存现金", "debit_balance": "80000.00", "credit_balance": "0.00"},
            {"account_code": "1002", "account_name": "银行存款", "debit_balance": "20000.00", "credit_balance": "0.00"},
            {"account_code": "3001", "account_name": "实收资本", "debit_balance": "0.00", "credit_balance": "100000.00"},
        ],
        user_id="owner_u1",
        step_up_token=token1,
        request_id="req-base-g1",
        start_period="2026-01",
        session=session,
    )
    assert res1["voucherStatus"] == "posted"
    assert res1.get("healthBaseline") is not None
    assert res1["healthBaseline"]["status"] == "ready"
    assert res1["healthBaseline"]["generation"] == 1
    assert any(it["code"] == "R-07" for it in res1["healthBaseline"]["items"])

    details1 = await get_opening_details("c_base", 2026, session=session)
    assert details1["is_locked"] is True
    assert details1["health_baseline"] is not None
    assert details1["health_baseline"]["generation"] == 1
    assert details1["health_baseline"]["totalScore"] == res1["healthBaseline"]["totalScore"]

    # 2. 冲销重置：当前无活凭证，details 返回 health_baseline=None，但旧凭证 metadata 仍归档保留
    reset_token = await issue_step_up_token(
        session, company_id="c_base", user_id="owner_u1", action="adjust_opening_balance"
    )
    await reset_opening_balances(
        "c_base",
        2026,
        user_id="owner_u1",
        step_up_token=reset_token,
        request_id="req-base-reset",
        session=session,
    )
    details_after_reset = await get_opening_details("c_base", 2026, session=session)
    assert details_after_reset["is_locked"] is False
    assert details_after_reset["health_baseline"] is None

    old_entry = (
        await session.execute(select(JournalEntry).where(JournalEntry.id == "opening-c_base-2026"))
    ).scalar_one()
    assert old_entry.status == "reversed"
    assert (old_entry.metadata_json or {}).get("healthBaseline", {}).get("generation") == 1

    # 3. 第 2 代重导（改为纯净 1002 + 3001，基线自动变为 skipped 且 generation=2）
    token2 = await issue_step_up_token(
        session, company_id="c_base", user_id="owner_u1", action="adjust_opening_balance"
    )
    res2 = await save_opening_balances(
        "c_base",
        2026,
        [
            {"account_code": "1002", "account_name": "银行存款", "debit_balance": "100000.00", "credit_balance": "0.00"},
            {"account_code": "3001", "account_name": "实收资本", "debit_balance": "0.00", "credit_balance": "100000.00"},
        ],
        user_id="owner_u1",
        step_up_token=token2,
        request_id="req-base-g2",
        start_period="2026-01",
        session=session,
    )
    assert res2["healthBaseline"]["generation"] == 2
    assert res2["healthBaseline"]["status"] == "skipped"

    details2 = await get_opening_details("c_base", 2026, session=session)
    assert details2["health_baseline"]["generation"] == 2
    assert details2["health_baseline"]["status"] == "skipped"


def test_sanitize_baseline_export_receipt():
    from services.opening_balance_service import _sanitize_baseline_export_receipt

    assert _sanitize_baseline_export_receipt(None) is None
    assert _sanitize_baseline_export_receipt({"format": "docx"}) is None
    fallback = _sanitize_baseline_export_receipt({"format": "pdf", "exportedAt": "", "fingerprint": "abc"})
    assert fallback is not None and fallback["format"] == "pdf" and bool(fallback["exportedAt"])

    sanitized = _sanitize_baseline_export_receipt(
        {
            "format": "PDF",
            "exportedAt": "2026-12-15T10:00:00.000Z",
            "fingerprint": "v1|2026|2026-06|1002",
            "focusCount": 3,
            "extra": "ignored",
        }
    )
    assert sanitized == {
        "format": "pdf",
        "exportedAt": "2026-12-15T10:00:00.000Z",
        "fingerprint": "v1|2026|2026-06|1002",
        "focusCount": 3,
    }
