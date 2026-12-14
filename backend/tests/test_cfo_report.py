# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""月度 CFO 深度经营诊断与 PDF 简报闭环测试。"""
from __future__ import annotations

import json
from decimal import Decimal
from uuid import uuid4


def _headers(company_id: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer test-token-cfo-{company_id}",
        "X-Company-Id": company_id,
    }


def _create_posted_entry(client, headers: dict[str, str], payload: dict) -> dict:
    """走记账确认接口创建凭证；CFO 事实包只统计已过账凭证。"""
    resp = client.post("/api/record/confirm", json=payload, headers=headers)
    assert resp.status_code == 200, resp.text
    entry = resp.json()
    assert entry["voucherStatus"] == "posted", entry
    return entry


def test_cfo_report_full_closed_loop_cache_stale_and_pdf(client, monkeypatch):
    """验证 5 维事实包权威口径（排除固定资产）、缓存命中、改账后过期检测与 PDF 导出。"""
    company_id = f"cfo-loop-{uuid4().hex[:8]}"
    headers = _headers(company_id)
    month = "2026-08"

    # 1. 录入 2026-08 已过账业务：收入 10,000 + 房租（固定开支）3,000 + 办公费 1,000 + 购买设备 5,000（资产不进费用）
    _create_posted_entry(client, headers, {
        "direction": "income",
        "amount": 10000,
        "category": "主营业务收入",
        "title": "客户服务费收入",
        "occurDate": "2026-08-05",
        "payer": "company_account",
        "billingStatus": "issued",
    })
    _create_posted_entry(client, headers, {
        "direction": "expense",
        "amount": 3000,
        "category": "房租物业",
        "title": "8月办公室房租",
        "occurDate": "2026-08-08",
        "payer": "company_account",
        "billingStatus": "has_invoice",
    })
    _create_posted_entry(client, headers, {
        "direction": "expense",
        "amount": 1000,
        "category": "办公费",
        "title": "办公耗材采购",
        "occurDate": "2026-08-12",
        "payer": "boss_personal",
        "billingStatus": "no_document",
    })
    _create_posted_entry(client, headers, {
        "direction": "expense",
        "amount": 5000,
        "category": "固定资产",
        "title": "购入办公电脑",
        "occurDate": "2026-08-15",
        "payer": "company_account",
        "billingStatus": "has_invoice",
    })

    # 2. 生成前 GET 缓存接口返回 exists=False，绝不调用 LLM
    calls = {"count": 0}

    def _fake_llm(*args, **kwargs):
        calls["count"] += 1
        return {
            "healthRating": "attention",
            "healthLabel": "需重点关注",
            "headline": f"第{calls['count']}次诊断：本月盈利 ¥6,000，注意补齐 ¥1,000 无票支出",
            "executiveSummary": "本月营业收入 10,000 元，费用 4,000 元，净利润 6,000 元，固定资产采购未虚增费用。",
            "diagnosis": "本月营业收入 10,000 元，费用 4,000 元，净利润 6,000 元。",
            "keyMetrics": [
                {"label": "本月净利率", "value": "60.0%", "trend": "up", "comment": "盈利表现良好"},
                {"label": "现金安全垫", "value": "充裕", "trend": "stable", "comment": "现金流稳健"},
                {"label": "季度免税进度", "value": "3.3%", "trend": "stable", "comment": "免税额度充裕"},
                {"label": "税务调增风险", "value": "¥1,000", "trend": "warning", "comment": "有超500元无票支出"},
            ],
            "profitAnalysis": {
                "summary": "房租为主要固定开支，整体利润率健康。",
                "highlights": ["固定开支 ¥3,000", "资产采购 ¥5,000 已正确排除出当期费用"],
            },
            "cashFlowInsight": {
                "summary": "购置设备导致现金流出大于账面费用。",
                "highlights": ["设备采购流出 ¥5,000"],
            },
            "workingCapitalAndAdvances": {
                "summary": "老板垫付 ¥1,000 可免税报销。",
                "highlights": ["老板垫付 1 笔合计 ¥1,000"],
            },
            "taxAndCompliance": {
                "summary": "季度销售额远低于 30 万免税线，注意补齐 ¥1,000 办公费发票。",
                "highlights": ["超 500 元无票支出 ¥1,000"],
            },
            "actionPlan": [
                {
                    "priority": "P1",
                    "title": "补齐办公耗材发票",
                    "detail": "尽快向供应商索要 ¥1,000 发票避免汇算调增",
                    "impact": "规避纳税调增",
                    "route": "/todo",
                    "routeLabel": "去处理",
                }
            ],
            "urgentActions": ["补齐 ¥1,000 办公耗材发票"],
        }

    from services import cfo_report_service
    monkeypatch.setattr(cfo_report_service, "chat_text_json", _fake_llm)

    cache_before = client.get(f"/api/report/ai-diagnosis?month={month}", headers=headers)
    assert cache_before.status_code == 200
    assert cache_before.json() == {"exists": False, "report": None}
    assert calls["count"] == 0

    # 3. 首次 POST 生成报告：调用 LLM 1 次，且 facts 中资产采购 5,000 不计入总费用
    gen_resp = client.post("/api/report/ai-diagnosis", json={"month": month}, headers=headers)
    assert gen_resp.status_code == 200, gen_resp.text
    report = gen_resp.json()
    assert calls["count"] == 1
    assert report["cached"] is False
    assert report["isStale"] is False
    assert report["healthRating"] == "attention"
    assert report["facts"]["profitStructure"]["assetPurchaseAmount"] == 5000.0
    assert report["facts"]["profitStructure"]["totalExpense"] < 5000.0
    assert report["facts"]["workingCapital"]["bossAdvancesThisMonthAmount"] == 1000.0
    # 兼容旧字段
    assert report["diagnosis"]
    assert len(report["keyMetrics"]) == 4
    assert len(report["urgentActions"]) >= 1

    # 4. 再次 GET 缓存接口与 POST（未传 forceRefresh）：命中缓存，LLM 调用次数仍为 1
    cache_after = client.get(f"/api/report/ai-diagnosis?month={month}", headers=headers)
    assert cache_after.status_code == 200
    cached_payload = cache_after.json()
    assert cached_payload["exists"] is True
    assert cached_payload["report"]["cached"] is True
    assert cached_payload["report"]["isStale"] is False

    gen_again = client.post("/api/report/ai-diagnosis", json={"month": month}, headers=headers)
    assert gen_again.status_code == 200
    assert gen_again.json()["cached"] is True
    assert calls["count"] == 1

    # 5. 新增一笔已过账凭证（模拟反结账补录）→ GET 缓存自动标旧 isStale=True
    _create_posted_entry(client, headers, {
        "direction": "expense",
        "amount": 600,
        "category": "差旅费",
        "title": "高铁差旅补录",
        "occurDate": "2026-08-20",
        "payer": "company_account",
        "billingStatus": "has_invoice",
    })
    cache_stale = client.get(f"/api/report/ai-diagnosis?month={month}", headers=headers)
    assert cache_stale.status_code == 200
    assert cache_stale.json()["report"]["isStale"] is True

    # 6. forceRefresh=True 重新生成 → LLM 调用变为 2，isStale 恢复 False
    regen_resp = client.post(
        "/api/report/ai-diagnosis",
        json={"month": month, "forceRefresh": True},
        headers=headers,
    )
    assert regen_resp.status_code == 200
    assert regen_resp.json()["isStale"] is False
    assert calls["count"] == 2
    assert "第2次诊断" in regen_resp.json()["headline"]

    # 7. 独立 CFO 经营简报 PDF 导出（不消耗 LLM，返回合法 PDF）
    pdf_resp = client.post("/api/report/cfo-pdf", json={"month": month}, headers=headers)
    assert pdf_resp.status_code == 200, pdf_resp.text
    assert pdf_resp.headers["content-type"].startswith("application/pdf")
    assert pdf_resp.content.startswith(b"%PDF-")
    assert len(pdf_resp.content) > 1500
    assert calls["count"] == 2


def test_cfo_facts_are_json_safe():
    """现金预测等子服务可能返回 Decimal；事实包必须能进 LLM prompt 与 JSONB。"""
    from services.cfo_report_service import _json_safe

    facts = {
        "runwayMonths": Decimal("28.9"),
        "nested": [{"amount": Decimal("1.20")}],
    }
    assert _json_safe(facts) == {
        "runwayMonths": 28.9,
        "nested": [{"amount": 1.2}],
    }
    json.dumps(_json_safe(facts))
