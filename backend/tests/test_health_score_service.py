# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""Standalone unit tests for Deterministic Health Score Engine.
Can be run directly with python3 without pytest/external fixtures.
"""

import sys
from decimal import Decimal
from pathlib import Path

# Ensure backend root is on sys.path
backend_dir = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(backend_dir))

from services.health_score_service import calculate_health_score


def test_clean_healthy_entries():
    entries = [
        {"id": "e1", "direction": "income", "amount": 20000, "category": "技术服务费", "billingStatus": "has_invoice"},
        {"id": "e2", "direction": "expense", "amount": 3000, "category": "办公费", "billingStatus": "has_invoice"},
        {"id": "e3", "direction": "expense", "amount": 2000, "category": "研发费", "billingStatus": "has_receipt"},
    ]
    checks = {"canClose": True, "checks": {"trial_balance": True, "numbering_gap": False, "profit_transfer": True}}
    result = calculate_health_score(entries, target_month="2026-06", checks=checks)

    assert result["totalScore"] >= 90, f"Expected >= 90, got {result['totalScore']}"
    assert result["level"] == "优秀"
    assert result["levelCode"] == "excellent"
    assert len(result["penalties"]) == 0
    assert result["dimensions"]["发票合规度"] == 100
    assert result["dimensions"]["账务完整性"] == 100


def test_unbilled_expenses_penalty():
    entries = [
        {"id": "e1", "direction": "income", "amount": 10000, "category": "技术服务费", "billingStatus": "has_invoice"},
        {"id": "e2", "direction": "expense", "amount": 4500, "category": "咨询费", "billingStatus": "none"}, # 大额无票
        {"id": "e3", "direction": "expense", "amount": 200, "category": "餐饮费", "billingStatus": "none"},
    ]
    result = calculate_health_score(entries, target_month="2026-06")

    # 应该有无票扣分
    assert result["totalScore"] < 90
    invoice_penalties = [p for p in result["penalties"] if p["dimensionCode"] == "invoice"]
    assert len(invoice_penalties) >= 1
    # 包含了大额无票提示
    assert any("超千元" in p["title"] for p in invoice_penalties)


def test_tax_risk_tags():
    entries = [
        {"id": "e1", "direction": "income", "amount": 10000, "category": "技术服务费", "billingStatus": "has_invoice"},
        {
            "id": "e2",
            "direction": "expense",
            "amount": 5000,
            "category": "其他往来",
            "billingStatus": "has_receipt",
            "riskTags": ["股东借款", "大额个人往来"],
        },
    ]
    result = calculate_health_score(entries, target_month="2026-06")
    tax_penalties = [p for p in result["penalties"] if p["dimensionCode"] == "tax"]
    assert len(tax_penalties) >= 1
    assert "敏感涉税交易" in tax_penalties[0]["title"]
    assert result["taxRiskLevel"] in ("中", "高")


def test_close_checks_failure():
    entries = [
        {"id": "e1", "direction": "income", "amount": 10000, "category": "服务费", "billingStatus": "has_invoice"}
    ]
    checks = {
        "canClose": False,
        "checks": {
            "trial_balance": False,
            "numbering_gap": True,
            "profit_transfer": False,
        }
    }
    result = calculate_health_score(entries, target_month="2026-06", checks=checks)
    integrity_penalties = [p for p in result["penalties"] if p["dimensionCode"] == "integrity"]
    assert len(integrity_penalties) >= 2
    assert result["totalScore"] < 85


def test_empty_and_boundaries():
    # 空账套
    res_empty = calculate_health_score([], target_month="2026-06")
    assert 0 <= res_empty["totalScore"] <= 100
    assert "dimensionDetails" in res_empty
    assert len(res_empty["dimensionDetails"]) == 5

    # 极端亏损
    entries_loss = [
        {"id": f"loss-{i}", "direction": "expense", "amount": 10000, "billingStatus": "none", "riskTags": ["罚款"]}
        for i in range(10)
    ]
    res_loss = calculate_health_score(entries_loss, target_month="2026-06")
    assert 0 <= res_loss["totalScore"] <= 100
    assert res_loss["levelCode"] in ("fair", "poor")


def test_reconciled_invoice_number_and_salary_depreciation_exemptions():
    """已对账但携带 invoiceNumber 的支出应计为有票；工资折旧与利息费用不触发无票扣分。"""
    entries = [
        {"id": "inc-1", "direction": "income", "amount": 20000, "category": "主营业务收入", "billingStatus": "reconciled", "invoiceNumber": "265100000001"},
        {"id": "exp-rent", "direction": "expense", "amount": 2000, "category": "房租物业", "billingStatus": "reconciled", "invoiceNumber": "265100000002"},
        # 银行手续费（5603002）自 9a477a4e 起不再豁免无票（增值税应税服务），改用仍豁免的利息费用
        {"id": "exp-fee", "direction": "expense", "amount": 20, "category": "利息费用", "billingStatus": "reconciled"},
        {"id": "sal-accrual", "direction": "expense", "amount": 8350, "category": "人力成本", "title": "计提工资", "sourceType": "salary_accrual", "billingStatus": "no_invoice"},
        {"id": "sal-pay", "direction": "expense", "amount": 5375, "category": "人力成本", "sourceType": "salary_pay", "billingStatus": "reconciled"},
        {"id": "sal-ss", "direction": "expense", "amount": 1775, "category": "人力成本", "sourceType": "salary_social", "billingStatus": "reconciled"},
        {"id": "sal-hf", "direction": "expense", "amount": 1200, "category": "人力成本", "sourceType": "salary_housing_fund", "billingStatus": "reconciled"},
        {"id": "asset-dep", "direction": "expense", "amount": 443.33, "category": "固定资产折旧", "sourceType": "fixed_asset_depreciation", "billingStatus": "none"},
    ]
    result = calculate_health_score(
        entries,
        target_month="2026-06",
        checks={"canClose": True, "checks": {"trial_balance": True, "period_status": True}},
        todos=[],
    )
    metrics = {m["label"]: m["value"] for m in result["keyMetrics"]}
    assert metrics["发票合规率"] == "100%"
    # 工资发放/社保/公积金清偿不重复计入当期费用（净收支 20000 - (2000 + 20 + 8350 + 443.33) = +9186.67）
    assert metrics["当月净收支"] == "+¥9,186.67"
    assert result["dimensions"]["发票合规度"] == 100
    assert result["penalties"] == []
    assert result["totalScore"] >= 85


def test_period_close_checks_list_shape_does_not_crash():
    """period_close_checks 返回列表结构的 checks 且 canClose=False 时不得抛 AttributeError。"""
    entries = [
        {"id": "inc-1", "direction": "income", "amount": 20000, "category": "主营业务收入", "billingStatus": "has_invoice"},
        {"id": "exp-1", "direction": "expense", "amount": 2000, "category": "房租物业", "billingStatus": "has_invoice"},
    ]
    checks = {
        "canClose": False,
        "checks": [
            {"code": "VOUCHER_TO_SOURCE", "status": "blocking"},
            {"code": "LEDGER_TO_LEDGER", "status": "passed"},
            {"code": "BOOK_TO_ACTUAL", "status": "blocking"},
            {"code": "PERIOD_ORDER", "status": "blocking"},
        ],
    }
    result = calculate_health_score(entries, target_month="2026-11", checks=checks, todos=[])
    assert 0 <= result["totalScore"] <= 100
    assert result["dimensions"]["账务完整性"] == 60
    assert len([p for p in result["penalties"] if p["dimensionCode"] == "integrity"]) == 2


def test_health_score_non_ltd_uses_business_iit_wording():
    entries = [
        {"id": "inc-1", "direction": "income", "amount": 20000, "category": "主营业务收入", "billingStatus": "has_invoice"},
        {"id": "exp-1", "direction": "expense", "amount": 2500, "category": "办公费", "billingStatus": "missing"},
    ]
    ind_res = calculate_health_score(entries, target_month="2026-11", entity_type="individual_business")
    ltd_res = calculate_health_score(entries, target_month="2026-11", entity_type="ltd")
    ind_texts = " ".join(p["description"] for p in ind_res["penalties"])
    ltd_texts = " ".join(p["description"] for p in ltd_res["penalties"])
    assert "经营所得年度汇算清缴（B 表）" in ind_texts
    assert "企业所得税汇算清缴" not in ind_texts
    assert "企业所得税汇算清缴" in ltd_texts


def test_balance_scan_integration_detects_stock_risks_and_dual_perspectives():
    """传入实时余额表与客商明细时，应检出 R-01/R-10/R-11/R-15 存量隐患并输出税局/银行双视角。"""
    entries = [
        {"id": "inc-1", "direction": "income", "amount": 50000, "category": "主营业务收入", "billingStatus": "has_invoice"},
        {"id": "exp-1", "direction": "expense", "amount": 10000, "category": "办公费", "billingStatus": "has_invoice"},
    ]
    balance_rows = [
        {"account_code": "1002", "account_name": "银行存款", "debit_balance": "80000.00", "credit_balance": "0.00"},
        {"account_code": "1221", "account_name": "其他应收款", "debit_balance": "60000.00", "credit_balance": "0.00"},
        {"account_code": "1405", "account_name": "库存商品", "debit_balance": "0.00", "credit_balance": "12000.00"},
        {"account_code": "2202", "account_name": "应付账款", "debit_balance": "5000.00", "credit_balance": "0.00"},
        {"account_code": "3001", "account_name": "实收资本", "debit_balance": "0.00", "credit_balance": "100000.00"},
        {"account_code": "3104", "account_name": "未分配利润", "debit_balance": "0.00", "credit_balance": "33000.00"},
        {"account_code": "5001", "account_name": "主营业务收入", "debit_balance": "0.00", "credit_balance": "0.00", "ytd_debit": "0.00", "ytd_credit": "200000.00"},
        {"account_code": "5602002", "account_name": "管理费用-业务招待费", "debit_balance": "0.00", "credit_balance": "0.00", "ytd_debit": "5000.00", "ytd_credit": "0.00"},
    ]
    partner_rows = [
        {"account_code": "2202", "account_name": "应付账款", "partner_name": "某供应商", "debit_balance": "5000.00", "credit_balance": "0.00"},
    ]

    result = calculate_health_score(
        entries,
        target_month="2026-06",
        checks={"canClose": True, "checks": {"trial_balance": True}},
        balance_rows=balance_rows,
        partner_rows=partner_rows,
        company_profile={"companyType": "LTD", "vatType": "SMALL_SCALE", "accountingStandard": "SMALL_ENTERPRISE"},
    )

    codes = {p["code"] for p in result["penalties"]}
    assert "R-01" in codes
    assert "R-10" in codes
    assert "R-11" in codes
    assert "R-15" in codes
    assert all(p["source"] == "balance" for p in result["penalties"] if p["code"].startswith("R-"))

    # 双视角文案与路由校验
    r01 = next(p for p in result["penalties"] if p["code"] == "R-01")
    assert r01["bossTitle"]
    assert "1221" in r01["accountingTitle"]
    assert r01["targetRoute"] == "/reports/advance-balances"
    assert r01["targetRouteAccounting"] == "/reports/sub-ledger"
    assert r01["amount"] == "¥60,000.00"

    # 税局视角 & 银行视角 & 已通过项
    assert result["taxBureauView"]["riskLevel"] == "high"
    assert result["bankFunderView"]["creditLevel"] in ("low", "medium")
    assert result["balanceScanSummary"]["scannedAccounts"] == len(balance_rows)
    assert result["balanceScanSummary"]["triggeredCount"] >= 4
    assert len(result["passedChecks"]) >= 1
    assert result["engineVersion"] == "UNIFIED-HEALTH-V2"


def test_balance_scan_deduplicates_r04_when_monthly_trial_balance_already_failed():
    """当月结账检查已扣减试算不平（M-TB）时，余额表扫描不得重复扣减 R-04。"""
    entries = [
        {"id": "inc-1", "direction": "income", "amount": 10000, "category": "主营业务收入", "billingStatus": "has_invoice"},
    ]
    unbalanced_rows = [
        {"account_code": "1002", "account_name": "银行存款", "debit_balance": "10000.00", "credit_balance": "0.00"},
        {"account_code": "3001", "account_name": "实收资本", "debit_balance": "0.00", "credit_balance": "9000.00"},
    ]
    checks = {"canClose": False, "checks": {"trial_balance": False}}
    result = calculate_health_score(
        entries,
        target_month="2026-06",
        checks=checks,
        balance_rows=unbalanced_rows,
    )
    codes = [p["code"] for p in result["penalties"]]
    assert "M-TB" in codes
    assert "R-04" not in codes


def test_monthly_routes_use_plural_reports_prefix():
    """修复原 /report/cash-flow、/report/aging-list、/report/income-statement 死链。"""
    loss_entries = [
        {"id": "inc-1", "direction": "income", "amount": 1000, "category": "主营业务收入", "billingStatus": "has_invoice"},
        {"id": "exp-1", "direction": "expense", "amount": 5000, "category": "办公费", "billingStatus": "has_invoice"},
    ]
    res1 = calculate_health_score(loss_entries, target_month="2026-06")
    for p in res1["penalties"]:
        assert not str(p.get("targetRoute") or "").startswith("/report/"), f"Dead route found: {p['targetRoute']}"

    zero_inc_entries = [
        {"id": "exp-1", "direction": "expense", "amount": 8000, "category": "办公费", "billingStatus": "has_invoice"},
    ]
    res2 = calculate_health_score(zero_inc_entries, target_month="2026-06")
    for p in res2["penalties"]:
        assert not str(p.get("targetRoute") or "").startswith("/report/"), f"Dead route found: {p['targetRoute']}"


if __name__ == "__main__":
    test_clean_healthy_entries()
    test_unbilled_expenses_penalty()
    test_tax_risk_tags()
    test_close_checks_failure()
    test_empty_and_boundaries()
    test_reconciled_invoice_number_and_salary_depreciation_exemptions()
    test_period_close_checks_list_shape_does_not_crash()
    test_balance_scan_integration_detects_stock_risks_and_dual_perspectives()
    test_balance_scan_deduplicates_r04_when_monthly_trial_balance_already_failed()
    test_monthly_routes_use_plural_reports_prefix()
    print("ALL HEALTH SCORE ENGINE UNIT TESTS PASSED!")
