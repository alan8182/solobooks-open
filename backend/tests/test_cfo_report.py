# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""月度 CFO 深度经营诊断与 PDF 简报闭环测试。"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from decimal import Decimal
from uuid import uuid4


def _wait_ai_upgrades(client) -> None:
    """等待后台 CFO 报告 AI 升级任务全部完成（TestClient 的 portal 事件循环）。"""
    from services import cfo_report_service

    async def _drain() -> None:
        while cfo_report_service._AI_UPGRADE_TASKS:
            tasks = list(cfo_report_service._AI_UPGRADE_TASKS.values())
            await asyncio.gather(*tasks, return_exceptions=True)

    portal = getattr(client, "portal", None)
    if portal is not None:
        portal.call(_drain)
        return
    deadline = time.time() + 5
    while cfo_report_service._AI_UPGRADE_TASKS and time.time() < deadline:
        time.sleep(0.02)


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
            "headline": f"第{calls['count']}次诊断：本月盈利 ¥6,000，注意补齐 ¥1,000 无票支出",
            "executiveSummary": "本月营业收入 10,000 元，费用 4,000 元，净利润 6,000 元，固定资产采购未虚增费用。",
            "profitAnalysis": "房租为主要固定开支，整体利润率健康。",
            "cashFlowInsight": "购置设备导致现金流出大于账面费用。",
            "workingCapitalAndAdvances": "老板垫付 ¥1,000 可免税报销。",
            "taxAndCompliance": "季度销售额远低于 30 万免税线，注意补齐 ¥1,000 办公费发票。",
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
        }

    from services import cfo_report_service
    monkeypatch.setattr(cfo_report_service, "chat_text_json", _fake_llm)

    cache_before = client.get(f"/api/report/ai-diagnosis?month={month}", headers=headers)
    assert cache_before.status_code == 200
    assert cache_before.json() == {"exists": False, "report": None}
    assert calls["count"] == 0

    # 3. 首次 POST 立即返回确定性简报（不等 LLM），后台任务随后升级为 AI 报告
    gen_resp = client.post("/api/report/ai-diagnosis", json={"month": month}, headers=headers)
    assert gen_resp.status_code == 200, gen_resp.text
    report = gen_resp.json()
    assert report["cached"] is False
    assert report["isStale"] is False
    assert report["source"] == "deterministic_fallback"
    assert report["aiPending"] is True
    assert report["facts"]["profitStructure"]["assetPurchaseAmount"] == 5000.0
    assert report["facts"]["profitStructure"]["totalExpense"] < 5000.0
    assert report["facts"]["workingCapital"]["bossAdvancesThisMonthAmount"] == 1000.0
    cash_fact = report["facts"]["cashFlow"]
    assert cash_fact["cashInflow"] is not None
    assert cash_fact["cashOutflow"] is not None
    assert round(cash_fact["cashInflow"] - cash_fact["cashOutflow"], 2) == round(cash_fact["netCashIncrease"], 2)
    boss = report["bossView"]
    assert len(boss["cashOverview"]["cards"]) == 4
    assert boss["cashOverview"]["inflow"] == cash_fact["cashInflow"]
    assert boss["cashOverview"]["outflow"] == cash_fact["cashOutflow"]
    assert boss["status"]["periodStatus"] == report["facts"]["periodStatus"]
    # 兼容旧字段
    assert report["diagnosis"]
    assert len(report["keyMetrics"]) == 4
    assert len(report["urgentActions"]) >= 1

    _wait_ai_upgrades(client)
    assert calls["count"] == 1

    # 4. 后台升级完成：轻量轮询 GET 命中 AI 报告，再次 POST 仍命中缓存不重调 LLM
    ai_poll = client.get(f"/api/report/ai-diagnosis?month={month}&light=true", headers=headers)
    assert ai_poll.status_code == 200
    ai_report = ai_poll.json()["report"]
    assert ai_report["source"] == "llm"
    assert ai_report["aiPending"] is False
    # 评级与 KPI 由确定性骨架决定，不随 LLM 文案漂移
    assert ai_report["healthRating"] == cfo_report_service._build_fallback_report(ai_report["facts"])["healthRating"]
    assert "第1次诊断" in ai_report["headline"]

    cache_after = client.get(f"/api/report/ai-diagnosis?month={month}", headers=headers)
    assert cache_after.status_code == 200
    cached_payload = cache_after.json()
    assert cached_payload["exists"] is True
    assert cached_payload["report"]["cached"] is True
    assert cached_payload["report"]["isStale"] is False
    assert cached_payload["report"]["source"] == "llm"

    gen_again = client.post("/api/report/ai-diagnosis", json={"month": month}, headers=headers)
    assert gen_again.status_code == 200
    assert gen_again.json()["cached"] is True
    assert gen_again.json()["source"] == "llm"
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

    # 6. forceRefresh=True 立即返回确定性简报并后台重生成 → LLM 调用变为 2，isStale 恢复 False
    regen_resp = client.post(
        "/api/report/ai-diagnosis",
        json={"month": month, "forceRefresh": True},
        headers=headers,
    )
    assert regen_resp.status_code == 200
    assert regen_resp.json()["isStale"] is False
    assert regen_resp.json()["aiPending"] is True
    _wait_ai_upgrades(client)
    assert calls["count"] == 2
    regen_poll = client.get(f"/api/report/ai-diagnosis?month={month}&light=true", headers=headers)
    assert "第2次诊断" in regen_poll.json()["report"]["headline"]

    # 7. 独立 CFO 经营简报 PDF 导出（不消耗 LLM，返回合法 PDF）
    pdf_resp = client.post("/api/report/cfo-pdf", json={"month": month}, headers=headers)
    assert pdf_resp.status_code == 200, pdf_resp.text
    assert pdf_resp.headers["content-type"].startswith("application/pdf")
    assert pdf_resp.content.startswith(b"%PDF-")
    assert len(pdf_resp.content) > 1500
    assert calls["count"] == 2


def test_cfo_report_returns_immediately_while_llm_is_still_running(client, monkeypatch):
    """回归：结账完成页不再同步等待 LLM，慢模型阻塞时 POST 也必须先返回确定性简报，
    后台完成后轻量轮询 GET 再无缝替换为 AI 深度解读。"""
    from services import cfo_report_service

    company_id = f"cfo-fast-{uuid4().hex[:8]}"
    headers = _headers(company_id)
    month = "2025-01"
    started = threading.Event()
    release = threading.Event()

    def _blocking_llm(*args, **kwargs):
        started.set()
        assert release.wait(timeout=5), "测试未释放 LLM 阻塞"
        return {
            "headline": "后台 AI 深度解读已就绪",
            "executiveSummary": "后台 AI 已完成五维经营分析。",
            "profitAnalysis": "暂无经营收支，成本结构保持稳定。",
            "cashFlowInsight": "暂无现金流入流出，现金水位平稳。",
            "workingCapitalAndAdvances": "暂无往来余额与未报销垫付。",
            "taxAndCompliance": "暂无待处理税务风险事项。",
            "actionPlan": [
                {
                    "priority": "P1",
                    "title": "保持每月按期结账",
                    "detail": "按月完成核对与结账，持续跟踪经营变化。",
                    "impact": "保持账务与申报合规",
                    "route": "/closing-wizard",
                    "routeLabel": "去结账",
                }
            ],
        }

    monkeypatch.setattr(cfo_report_service, "chat_text_json", _blocking_llm)

    try:
        t0 = time.perf_counter()
        resp = client.post("/api/report/ai-diagnosis", json={"month": month}, headers=headers)
        elapsed = time.perf_counter() - t0
        assert resp.status_code == 200, resp.text
        assert elapsed < 2.0, f"POST 被后台 LLM 阻塞了 {elapsed:.2f}s"
        body = resp.json()
        assert body["source"] == "deterministic_fallback"
        assert body["aiPending"] is True
        assert started.wait(timeout=2), "后台 AI 升级任务未启动"

        pending = client.get(
            f"/api/report/ai-diagnosis?month={month}&light=true",
            headers=headers,
        ).json()["report"]
        assert pending["source"] == "deterministic_fallback"
        assert pending["aiPending"] is True
    finally:
        release.set()

    _wait_ai_upgrades(client)
    final_report = client.get(
        f"/api/report/ai-diagnosis?month={month}&light=true",
        headers=headers,
    ).json()["report"]
    assert final_report["source"] == "llm"
    assert final_report["aiPending"] is False
    assert final_report["headline"] == "后台 AI 深度解读已就绪"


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


def test_cfo_report_bounds_llm_timeout_and_falls_back(client, monkeypatch):
    """后台 AI 升级同样限制单次 45s、关闭 SDK 自动重试、手动 1 次；
    失败时保留已返回的确定性事实简报，不向前端抛错。"""
    from services import cfo_report_service

    company_id = f"cfo-timeout-{uuid4().hex[:8]}"
    headers = _headers(company_id)
    month = "2023-02"
    captured: dict = {}

    def _slow_llm(*args, **kwargs):
        captured.update(kwargs)
        raise TimeoutError("simulated provider timeout")

    monkeypatch.setattr(cfo_report_service, "chat_text_json", _slow_llm)

    resp = client.post("/api/report/ai-diagnosis", json={"month": month}, headers=headers)
    assert resp.status_code == 200, resp.text
    report = resp.json()
    assert report["source"] == "deterministic_fallback"
    assert report["aiPending"] is True
    _wait_ai_upgrades(client)
    assert captured["timeout"] == cfo_report_service._CFO_LLM_TIMEOUT_S == 45
    assert captured["max_tokens"] == cfo_report_service._CFO_LLM_MAX_TOKENS == 1600
    assert captured["max_retries"] == 1
    assert captured["sdk_max_retries"] == 0
    assert captured["retry_on_parse"] is True
    # 后台失败后保持确定性简报且不再显示生成中
    after = client.get(
        f"/api/report/ai-diagnosis?month={month}&light=true",
        headers=headers,
    ).json()["report"]
    assert after["source"] == "deterministic_fallback"
    assert after["aiPending"] is False


def test_cfo_report_anchors_forecast_fixes_bridge_labels_and_invoice_exemptions(client, monkeypatch):
    """验证期末锚定60天预测、利现桥非空标签、工资免票合规率、季度免税不泄漏未来月与金额格式统一。

    注：AUTH_DEV_FALLBACK 下 test-token 一律落到共享 c1 账套，故选用其他用例未占用的
    2024-10，避免同月存量凭证污染需票分母与季度免税进度断言。
    """
    company_id = f"cfo-quality-{uuid4().hex[:8]}"
    headers = _headers(company_id)
    month = "2024-10"

    # 10 月业务：收入 8,000（应收未回款）、人力成本 5,000（免票）、办公费 1,000（无票、老板垫付）
    _create_posted_entry(client, headers, {
        "direction": "income",
        "amount": 8000,
        "category": "主营业务收入",
        "title": "10月咨询费",
        "occurDate": "2024-10-10",
        "payer": "company_account",
        "billingStatus": "unpaid",
    })
    _create_posted_entry(client, headers, {
        "direction": "expense",
        "amount": 5000,
        "category": "人力成本",
        "title": "10月员工工资",
        "occurDate": "2024-10-15",
        "payer": "company_account",
        "billingStatus": "no_document",
    })
    _create_posted_entry(client, headers, {
        "direction": "expense",
        "amount": 1000,
        "category": "办公费",
        "title": "无票采购耗材",
        "occurDate": "2024-10-20",
        "payer": "boss_personal",
        "billingStatus": "no_document",
    })
    # 11 月未来收入 20,000：绝不能泄漏进 2024-10 的季度免税进度
    _create_posted_entry(client, headers, {
        "direction": "income",
        "amount": 20000,
        "category": "主营业务收入",
        "title": "11月未来收入",
        "occurDate": "2024-11-05",
        "payer": "company_account",
        "billingStatus": "issued",
    })

    # 模拟 LLM 返回空对象，验证自动走确定性兜底并真实标记 source=deterministic_fallback
    from services import cfo_report_service
    monkeypatch.setattr(cfo_report_service, "chat_text_json", lambda *a, **kw: {})

    resp = client.post("/api/report/ai-diagnosis", json={"month": month}, headers=headers)
    assert resp.status_code == 200, resp.text
    report = resp.json()
    _wait_ai_upgrades(client)

    assert report["source"] == "deterministic_fallback"
    facts = report["facts"]

    # 1. 现金流预测锚定在 2024-10-31 往后 60 天（不穿越到今天）
    assert facts["cashFlow"]["forecast"]["asOf"] == "2024-10-31"

    # 2. 利现桥步骤均带非空 label 且首项与当期真实净利润一致（价税分离后 7,920.79 - 6,000 = 1,920.79）
    steps = facts["attribution"]["bridgeSteps"]
    assert len(steps) >= 2
    assert all(str(s.get("label") or "").strip() for s in steps)
    assert steps[0]["amount"] == facts["profitStructure"]["netProfit"]
    assert steps[0]["amount"] > 0

    # 3. 10 月工资属于免票合规项，不计入需票分母（需票仅 1 笔办公费）
    tc = facts["taxAndCompliance"]
    assert tc["invoiceExemptCount"] >= 1
    assert tc["invoiceRequiredCount"] == 1
    assert tc["invoiceCompliancePct"] == 0.0

    # 4. 2024-10 简报的 Q4 免税进度不含 11 月的 20,000 未来收入（仅含 10 月不含税销售额 < 8,000）
    if tc["vat"].get("taxpayerType") == "small_scale":
        assert 0 < tc["vat"]["quarterSales"] <= 8000.0

    # 5. 文案中绝不出现 "¥-" 或 "¥+" 畸形符号，且无逾期时绝不硬塞“催收逾期款项”
    serialized = json.dumps(report, ensure_ascii=False)
    assert "¥-" not in serialized
    assert "¥+" not in serialized
    assert "催收逾期款项" not in serialized

    # 6. KPI 不再用“现金安全垫”与老板垫付撞词
    metric_labels = [m["label"] for m in report["keyMetrics"]]
    assert "现金跑道" in metric_labels
    assert "现金安全垫" not in metric_labels


def _minimal_facts() -> dict:
    return {
        "month": "2024-01",
        "companyName": "测试公司",
        "periodStatus": "closed",
        "entryCount": 1,
        "profitStructure": {
            "revenue": 10000.0,
            "totalExpense": 4000.0,
            "netProfit": 6000.0,
            "netMarginPct": 60.0,
            "ytdRevenue": 10000.0,
            "ytdNetProfit": 6000.0,
            "prevMonth": "2023-12",
            "prevRevenue": 8000.0,
            "prevNetProfit": 4000.0,
            "momRevenueChangePct": 25.0,
            "momProfitDelta": 2000.0,
            "avg3mRevenue": 9000.0,
            "avg3mNetProfit": 5000.0,
            "fixedCost": 2500.0,
            "variableCost": 1500.0,
            "fixedCostRatioPct": 62.5,
            "breakevenRevenue": 4500.0,
            "assetPurchaseAmount": 0.0,
            "topExpenseCategories": [],
        },
        "attribution": {"plainSummary": "利现桥摘要"},
        "cashFlow": {
            "endingCash": 30000.0,
            "operatingCashNet": 5500.0,
            "netCashIncrease": 5500.0,
            "profitVsOperatingCashGap": -500.0,
            "forecast": {
                "asOf": "2024-01-31",
                "minBalance60d": 25000.0,
                "isDeficitProjected": False,
            },
        },
        "workingCapital": {
            "ar": {"total": 0.0, "overdueTotal": 0.0, "topCustomers": []},
            "ap": {"total": 0.0},
            "bossAdvancesThisMonthCount": 0,
            "bossAdvancesThisMonthAmount": 0.0,
            "unreimbursedAdvancesTotal": 0.0,
            "safeTaxFreeReimbursementHeadroom": 0.0,
            "reimbursementConstrainedByCash": False,
            "advanceTopItems": [],
        },
        "taxAndCompliance": {
            "vat": {"taxpayerType": "general", "usedPct": 0, "remainingQuota": 0, "quarterSales": 0.0},
            "incomeTax": {},
            "citAdjustments": {"totalIncrease": 0.0, "topItems": []},
            "invoiceCompliancePct": 100.0,
            "expenseCount": 1,
            "invoiceRequiredCount": 0,
            "invoiceExemptCount": 1,
            "withInvoiceCount": 0,
            "missingInvoiceItems": [],
            "overdueFilings": [],
            "upcomingFilings": [],
            "otherTodoCount": 0,
            "pendingTodoCount": 0,
            "riskEntries": [],
        },
    }


def test_cfo_invoice_compliance_counts_reconciled_fiscal_receipts_as_documented():
    """财政非税票据已对账后仍算合规凭证；工资计提免票，仅真正无票支出进入待补清单。"""
    from services.cfo_report_service import _build_fallback_report, _build_invoice_compliance

    pnl_entries = [
        {
            "title": "[补记前期未入账] 商标局-受理商标注册费",
            "category": "服务外包成本",
            "amount": 2700.0,
            "direction": "expense",
            "source": "receipt_import",
            "documentKind": "fiscal_receipt",
            "billingStatus": "reconciled",
        },
        {
            "title": "[补记前期未入账] 商标局-受理商标注册费",
            "category": "服务外包成本",
            "amount": 1080.0,
            "direction": "expense",
            "source": "receipt_import",
            "documentKind": "fiscal_receipt",
            "billingStatus": "reconciled",
        },
        {
            "title": "海口市秀英区财税服务行业协会-会费",
            "category": "管理费用-协会会费",
            "amount": 500.0,
            "direction": "expense",
            "source": "receipt_import",
            "documentKind": "fiscal_receipt",
            "billingStatus": "reconciled",
        },
        {
            "title": "发票-湖北赛欧企业咨询有限公司",
            "category": "咨询费",
            "amount": 1200.0,
            "direction": "expense",
            "billingStatus": "has_invoice",
            "invoiceNumber": "26422000003838085026",
        },
        {
            "title": "2026-10月计提员工工资及社保",
            "category": "人力成本",
            "amount": 3800.0,
            "direction": "expense",
            "sourceType": "salary_accrual",
        },
    ]
    compliance = _build_invoice_compliance(pnl_entries)
    assert compliance["invoiceRequiredCount"] == 4
    assert compliance["invoiceExemptCount"] == 1
    assert compliance["withInvoiceCount"] == 4
    assert compliance["invoiceCompliancePct"] == 100.0
    assert compliance["missingInvoiceItems"] == []

    with_missing = _build_invoice_compliance(pnl_entries + [{
        "title": "无票采购耗材",
        "category": "办公费",
        "amount": 800.0,
        "direction": "expense",
        "billingStatus": "no_document",
    }])
    assert with_missing["invoiceRequiredCount"] == 5
    assert with_missing["withInvoiceCount"] == 4
    assert [item["title"] for item in with_missing["missingInvoiceItems"]] == ["无票采购耗材"]

    facts = _minimal_facts()
    facts["taxAndCompliance"].update(compliance)
    report = _build_fallback_report(facts)
    assert "待补发票" not in json.dumps(report["taxAndCompliance"], ensure_ascii=False)


def test_cfo_report_keeps_deterministic_numbers_when_llm_returns_wrong_numeric_fields(client, monkeypatch):
    """LLM 只负责定性内容：即使返回错误 KPI/highlights/评级，也必须被确定性骨架覆盖。"""
    from services import cfo_report_service

    company_id = f"cfo-skeleton-{uuid4().hex[:8]}"
    headers = _headers(company_id)
    month = "2025-02"

    llm_payload = {
        "healthRating": "warning",
        "healthLabel": "存在风险预警",
        "headline": "LLM 定性标题",
        "executiveSummary": "LLM 定性总览",
        "diagnosis": "LLM 旧诊断字段",
        "profitAnalysis": {
            "summary": "LLM 盈利定性判断",
            "highlights": ["LLM 错误盈利要点 ¥999,999"],
        },
        "cashFlowInsight": {
            "summary": "LLM 现金定性判断",
            "highlights": ["LLM 错误现金要点 ¥888,888"],
        },
        "workingCapitalAndAdvances": {
            "summary": "LLM 往来定性判断",
            "highlights": ["LLM 错误往来要点 ¥777,777"],
        },
        "taxAndCompliance": {
            "summary": "LLM 税务定性判断",
            "highlights": ["LLM 错误税务要点 ¥666,666"],
        },
        "keyMetrics": [
            {"label": "本月净利率", "value": "999.9%", "trend": "down", "comment": "LLM 错误指标"},
        ],
        "actionPlan": [
            {
                "priority": "P0",
                "title": "LLM 行动建议",
                "detail": "按事实包补齐票据",
                "impact": "避免纳税调增",
                "route": "/todo",
                "routeLabel": "去处理",
            }
        ],
        "urgentActions": ["LLM 错误紧急动作"],
        "disclaimer": "LLM 错误免责声明",
    }
    monkeypatch.setattr(cfo_report_service, "chat_text_json", lambda *a, **kw: llm_payload)

    resp = client.post("/api/report/ai-diagnosis", json={"month": month}, headers=headers)
    assert resp.status_code == 200, resp.text
    _wait_ai_upgrades(client)
    report = client.get(
        f"/api/report/ai-diagnosis?month={month}&light=true",
        headers=headers,
    ).json()["report"]

    expected = cfo_report_service._build_fallback_report(report["facts"])
    assert report["source"] == "llm"
    assert report["healthRating"] == expected["healthRating"]
    assert report["healthLabel"] == expected["healthLabel"]
    assert report["keyMetrics"] == expected["keyMetrics"]

    assert report["headline"] == "LLM 定性标题"
    assert report["executiveSummary"] == "LLM 定性总览"
    assert report["diagnosis"] == "LLM 定性总览"
    for key, llm_summary in {
        "profitAnalysis": "LLM 盈利定性判断",
        "cashFlowInsight": "LLM 现金定性判断",
        "workingCapitalAndAdvances": "LLM 往来定性判断",
        "taxAndCompliance": "LLM 税务定性判断",
    }.items():
        assert report[key]["summary"] == llm_summary
        assert report[key]["highlights"] == expected[key]["highlights"]

    assert report["actionPlan"][0]["title"] == "LLM 行动建议"
    assert report["urgentActions"] == ["LLM 行动建议"]
    assert report["disclaimer"] == expected["disclaimer"]


def test_cfo_report_normalizes_legacy_cached_llm_shape():
    """旧缓存完整 JSON（section 为对象、带 highlights/keyMetrics/评级）读取时兼容归一。"""
    from services.cfo_report_service import _build_fallback_report, _normalize_report

    facts = _minimal_facts()
    expected = _build_fallback_report(facts)
    legacy_raw = {
        "healthRating": "warning",
        "healthLabel": "存在风险预警",
        "headline": "旧缓存标题",
        "executiveSummary": "旧缓存总览",
        "diagnosis": "旧缓存诊断",
        "profitAnalysis": {"summary": "旧缓存盈利总结", "highlights": ["旧缓存错误要点"]},
        "cashFlowInsight": {"summary": "旧缓存现金总结", "highlights": []},
        "workingCapitalAndAdvances": {"summary": "旧缓存往来总结", "highlights": []},
        "taxAndCompliance": {"summary": "旧缓存税务总结", "highlights": []},
        "keyMetrics": [
            {"label": "本月净利率", "value": "999%", "trend": "up", "comment": "旧缓存错误指标"},
        ],
        "actionPlan": [
            {
                "priority": "P1",
                "title": "旧缓存行动",
                "detail": "旧缓存说明",
                "impact": "旧缓存影响",
                "route": "/reports",
                "routeLabel": "看报表",
            }
        ],
        "urgentActions": ["旧缓存紧急动作"],
        "disclaimer": "旧缓存免责声明",
    }

    normalized = _normalize_report(legacy_raw, facts)

    assert normalized["healthRating"] == expected["healthRating"]
    assert normalized["healthLabel"] == expected["healthLabel"]
    assert normalized["keyMetrics"] == expected["keyMetrics"]
    assert normalized["headline"] == "旧缓存标题"
    assert normalized["executiveSummary"] == "旧缓存总览"
    assert normalized["diagnosis"] == "旧缓存总览"
    assert normalized["profitAnalysis"]["summary"] == "旧缓存盈利总结"
    assert normalized["profitAnalysis"]["highlights"] == expected["profitAnalysis"]["highlights"]
    assert normalized["actionPlan"][0]["title"] == "旧缓存行动"
    assert normalized["urgentActions"] == ["旧缓存行动"]
    assert normalized["disclaimer"] == expected["disclaimer"]


def test_cfo_boss_view_maps_facts_to_boss_one_pager():
    """老板一页纸视图必须使用权威事实包数字，并正确映射五模块。"""
    from services.cfo_boss_view_service import build_cfo_boss_view

    facts = _minimal_facts()
    facts["periodStatus"] = "closed"
    facts["profitStructure"].update({
        "revenue": 135200.0,
        "totalExpense": 89000.0,
        "netProfit": 46200.0,
        "netMarginPct": 34.1,
        "ytdRevenue": 680000.0,
        "ytdNetProfit": 680000.0,
        "topExpenseCategories": [
            {"category": "团队薪酬与外包", "amount": 48000.0, "sharePct": 53.9},
            {"category": "推广与获客费用", "amount": 21000.0, "sharePct": 23.6},
            {"category": "房租、软件与云服务", "amount": 12500.0, "sharePct": 14.0},
            {"category": "第四项不应出现在 Top3", "amount": 1000.0, "sharePct": 1.1},
        ],
    })
    facts["cashFlow"].update({
        "endingCash": 218600.0,
        "netCashIncrease": 53500.0,
        "cashInflow": 142800.0,
        "cashOutflow": 89300.0,
        "forecast": {"runwayMonths": 2.4, "isDeficitProjected": False},
    })
    facts["workingCapital"].update({
        "ar": {
            "total": 64000.0,
            "overdueTotal": 38000.0,
            "topOverdue": [{"name": "A 客户", "overdueAmount": 38000.0}],
            "topCustomers": [
                {"name": "A 客户", "amount": 38000.0},
                {"name": "B 客户", "amount": 26000.0},
            ],
        },
        "bossAdvancesThisMonthCount": 6,
        "bossAdvancesThisMonthAmount": 18450.0,
        "unreimbursedAdvancesTotal": 18450.0,
        "safeTaxFreeReimbursementHeadroom": 18450.0,
        "reimbursementConstrainedByCash": False,
        "otherReceivableTotal": 0.0,
    })
    facts["taxAndCompliance"].update({
        "vat": {
            "applicable": True,
            "taxpayerType": "small_scale",
            "quarter": "2026-Q4",
            "quarterSales": 268000.0,
            "quarterThreshold": 300000.0,
            "usedPct": 89.3,
            "remainingQuota": 32000.0,
            "isBelowThreshold": True,
        },
        "incomeTax": {
            "entityType": "ltd",
            "taxKind": "企业所得税（小微 5% 优惠测算）",
            "ytdTaxableEstimate": 680000.0,
            "ytdTaxEstimate": 34000.0,
        },
        "overdueFilings": [],
        "upcomingFilings": [],
    })
    report = {
        "headline": "本月净赚 ¥46,200，期末现金 ¥218,600",
        "executiveSummary": "本月经营稳健，重点盯回款与开票节奏。",
        "healthRating": "healthy",
        "healthLabel": "经营稳健",
        "cashFlowInsight": {"summary": "客户预付定金让卡里现金暂时多于账面利润。"},
        "actionPlan": [
            {
                "priority": "P1",
                "title": "月底前控制开票节奏",
                "detail": "剩余免税额度 ¥32,000，月底前先确认开票安排",
                "impact": "避免超线多交增值税",
                "route": "/tax-filing",
                "routeLabel": "去报税",
            },
            {
                "priority": "P1",
                "title": "跟进 A 客户 ¥38,000 回款",
                "detail": "已逾期 31 天以上，本周电话确认回款日期",
                "impact": "补充可用现金",
                "route": "/ledger",
                "routeLabel": "查账本",
            },
            {
                "priority": "P2",
                "title": "第三条只进深度诊断",
                "detail": "不出现在一页纸提醒",
                "impact": "保持页面简洁",
                "route": "/reports",
                "routeLabel": "看报表",
            },
        ],
    }

    boss = build_cfo_boss_view(report, facts)

    assert boss["status"]["closed"] is True
    assert boss["status"]["label"] == "账期已关账 · 暂无逾期申报"
    assert boss["status"]["tone"] == "good"

    cards = {c["key"]: c for c in boss["cashOverview"]["cards"]}
    assert cards["inflow"]["value"] == 142800.0
    assert cards["inflow"]["valueText"] == "¥142,800"
    assert cards["outflow"]["value"] == 89300.0
    assert cards["netProfit"]["sub"] == "净利率 34.1%"
    assert cards["netProfit"]["tone"] == "good"
    assert cards["endingCash"]["sub"] == "约可覆盖 2.4 个月固定开支"
    assert "¥53,500" in boss["cashOverview"]["deltaText"]
    assert "¥7,300" in boss["cashOverview"]["deltaText"]
    assert boss["cashOverview"]["explanation"] == "客户预付定金让卡里现金暂时多于账面利润。"

    ar = boss["watchItems"]["receivables"]
    assert ar["totalText"] == "¥64,000"
    assert [i["name"] for i in ar["items"]] == ["A 客户", "B 客户"]
    assert ar["items"][0]["badge"] == "已逾期 31 天以上"
    assert ar["items"][0]["tone"] == "danger"
    assert ar["items"][1]["badge"] == "待回款"

    adv = boss["watchItems"]["advances"]
    assert adv["monthCount"] == 6
    assert "本月垫付 6 笔" in adv["detailText"]
    assert adv["estimatedTaxSaving"] == 922.5
    assert "小微 5%" in adv["taxSavingNote"]
    assert "¥922.50" in adv["benefitText"]
    assert adv["tone"] == "good"

    tax_rows = {row["key"]: row for row in boss["taxSafety"]}
    assert tax_rows["vat"]["progressPct"] == 89
    assert tax_rows["vat"]["tone"] == "warn"
    assert "¥32,000" in tax_rows["vat"]["tip"]
    assert tax_rows["incomeTaxTier"]["progressPct"] == 23
    assert tax_rows["incomeTaxTier"]["tone"] == "good"
    assert "按年累计应纳税所得额估算" in tax_rows["incomeTaxTier"]["caption"]
    assert tax_rows["publicPrivate"]["tone"] == "good"
    assert "¥0" in tax_rows["publicPrivate"]["valueText"]

    assert [i["category"] for i in boss["topSpending"]["items"]] == [
        "团队薪酬与外包",
        "推广与获客费用",
        "房租、软件与云服务",
    ]
    assert len(boss["reminders"]) == 2
    assert boss["reminders"][0]["title"] == "月底前控制开票节奏"


def test_cfo_boss_view_degrades_for_legacy_facts_without_new_fields():
    """旧缓存缺新增事实字段时显示不可用占位，绝不伪造 0，也不阻断 PDF 生成。"""
    from services.cfo_boss_view_service import build_cfo_boss_view
    from services.cfo_report_pdf_service import render_cfo_report_pdf
    from services.cfo_report_service import _build_fallback_report

    facts = _minimal_facts()
    report = _build_fallback_report(facts)
    boss = build_cfo_boss_view(report, facts)

    cash_cards = {c["key"]: c for c in boss["cashOverview"]["cards"]}
    assert cash_cards["inflow"]["value"] is None
    assert cash_cards["inflow"]["valueText"] == "—"
    assert "历史缓存" in cash_cards["inflow"]["sub"]
    assert cash_cards["outflow"]["value"] is None
    assert cash_cards["outflow"]["valueText"] == "—"

    tax_rows = {row["key"]: row for row in boss["taxSafety"]}
    assert tax_rows["incomeTaxTier"]["valueText"] == "—"
    assert tax_rows["incomeTaxTier"]["tone"] == "neutral"
    assert tax_rows["publicPrivate"]["valueText"] == "—"
    assert tax_rows["publicPrivate"]["tone"] == "neutral"
    assert "暂未取得" in tax_rows["publicPrivate"]["tip"]

    pdf = render_cfo_report_pdf(report, company_name="测试公司", month="2024-01")
    assert pdf.startswith(b"%PDF-")


def test_cfo_boss_view_is_attached_transiently_not_persisted():
    """bossView 只附加在响应上，不写回基础报告字典，避免与缓存快照混杂。"""
    from services.cfo_report_service import _attach_meta, _build_fallback_report

    facts = _minimal_facts()
    base_report = _build_fallback_report(facts)
    attached = _attach_meta(
        base_report,
        month="2024-01",
        facts=facts,
        data_fingerprint="fp-test",
        generated_at="2026-01-01T00:00:00+00:00",
        cached=False,
        is_stale=False,
        source="deterministic_fallback",
    )
    assert "bossView" in attached
    assert "bossView" not in base_report
