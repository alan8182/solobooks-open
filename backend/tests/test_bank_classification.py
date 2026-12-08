# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""银行流水 AI 分类兜底：方向归一化与解析重试的单元测试。"""

import pytest

from services.bank_service import (
    _ensure_classification_direction,
    _normalize_statement_direction,
)
from services import llm


def _stmt(amount: float, description: str = "转入-技术服务预付款") -> dict:
    return {"amount": amount, "description": description}


def test_normalizes_chinese_and_english_directions():
    assert _normalize_statement_direction("收入") == "income"
    assert _normalize_statement_direction(" 支出 ") == "expense"
    assert _normalize_statement_direction("OWNER-TRANSFER") == "owner_transfer"
    assert _normalize_statement_direction("进账") == "income"
    assert _normalize_statement_direction("unknown") is None
    assert _normalize_statement_direction(None) is None


def test_missing_direction_keeps_model_category_and_infers_from_sign():
    result = _ensure_classification_direction(_stmt(2400), {
        "category": "其他业务收入",
        "accountCode": "5051",
        "accountName": "其他业务收入",
        "title": "技术服务预付款",
        "confidence": 0.9,
        "reason": "预收服务款",
    })

    assert result["direction"] == "income"
    assert result["category"] == "其他业务收入"
    assert result["title"] == "技术服务预付款"
    assert result["confidence"] == 0.8           # 方向靠推断，置信度封顶
    assert "推断" in result["reason"]


def test_contradicting_direction_still_falls_back():
    """方向与流水相反时分类不可信，维持整条兜底。"""
    result = _ensure_classification_direction(_stmt(0.74), {
        "direction": "expense",
        "category": "办公费",
        "accountCode": "5602004",
        "accountName": "管理费用-办公费",
        "confidence": 0.95,
        "reason": "wrong direction",
    })

    assert result["direction"] == "income"
    assert result["category"] == "其他业务收入"
    assert result["accountCode"] == "5051"
    assert result["confidence"] < 0.95


def test_missing_category_falls_back():
    result = _ensure_classification_direction(_stmt(-200), {
        "direction": "expense",
        "title": "办公室租金",
        "confidence": 0.9,
        "reason": "租金",
    })

    assert result["category"] == "其他支出"
    assert "未给出分类" in result["reason"]


def test_string_confidence_is_coerced():
    result = _ensure_classification_direction(_stmt(-200), {
        "direction": "expense",
        "category": "租金支出",
        "accountCode": "5602013",
        "accountName": "管理费用-租赁费",
        "title": "办公室租金",
        "confidence": "0.9",
    })

    assert result["confidence"] == 0.9
    assert isinstance(result["confidence"], float)


def test_chat_text_json_retries_once_on_parse_failure(monkeypatch):
    calls = []

    def fake_chat(system_prompt, user_message, **kwargs):
        calls.append(user_message)
        return "这不是 JSON" if len(calls) == 1 else '{"category": "其他业务收入"}'

    monkeypatch.setattr(llm, "chat_text", fake_chat)

    result = llm.chat_text_json("system", "原始问题", retry_on_parse=True)

    assert result == {"category": "其他业务收入"}
    assert len(calls) == 2
    assert "只输出一个 JSON" in calls[1]


def test_chat_text_json_without_retry_raises(monkeypatch):
    monkeypatch.setattr(llm, "chat_text", lambda *a, **k: "这不是 JSON")

    with pytest.raises(ValueError):
        llm.chat_text_json("system", "原始问题")


def test_non_ltd_income_tax_redirects_from_5801_to_owner_draw():
    """个体户/个人独资企业不得将缴税记入 5801 所得税费用，须转为业主往来/提款（122102）；有限公司不变。"""
    from services.account_mapper import get_voucher_hint, normalize_entry_income_tax_payload
    from services.bank_service import _normalize_statement_classification

    raw_cls = {
        "direction": "expense",
        "category": "所得税费用",
        "accountCode": "5801",
        "accountName": "所得税费用",
        "title": "缴纳所得税",
    }

    for et in ("individual_business", "sole_proprietorship"):
        norm = _normalize_statement_classification(raw_cls, entity_type=et)
        assert norm["category"] == "经营所得个税缴纳"
        assert norm["direction"] == "owner_transfer"
        assert norm["accountCode"] == "122102"

        entry_payload = normalize_entry_income_tax_payload(
            {"direction": "expense", "category": "所得税费用", "amount": "1500.00"},
            et,
        )
        assert entry_payload["category"] == "经营所得个税缴纳"
        assert entry_payload["direction"] == "owner_transfer"
        hint = get_voucher_hint(entry_payload["direction"], entry_payload["category"], "1500.00")
        assert hint["debit"][0]["accountCode"] == "122102"
        assert hint["credit"][0]["accountCode"] == "1002"

    # 有限公司零回归：依然走 5801 / 2221006
    ltd_norm = _normalize_statement_classification(raw_cls, entity_type="ltd")
    assert ltd_norm["category"] == "所得税费用"
    assert ltd_norm["accountCode"] == "5801"
    ltd_payload = normalize_entry_income_tax_payload(
        {"direction": "expense", "category": "所得税费用", "amount": "1500.00"},
        "ltd",
    )
    assert ltd_payload["category"] == "所得税费用"
    ltd_hint = get_voucher_hint(ltd_payload["direction"], ltd_payload["category"], "1500.00")
    assert ltd_hint["debit"][0]["accountCode"] == "5801"
    assert ltd_hint["credit"][0]["accountCode"] == "2221006"
