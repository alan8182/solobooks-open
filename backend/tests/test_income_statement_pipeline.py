# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""报表中心利润表平行管道（/api/report/income-statement）的口径单元测试。

与申报报表（tax_filing_export_service）是两条取数路径，口径必须同源：
1. 期初凭证与其冲销凭证都不进利润表——期初重设后冲销凭证不得反向冲一遍；
2. 已冲销的旧代 YTD 不计数，只认「已过账」的新代；
3. YTD 过渡凭证按方向毛额读取——原账本每月结转损益时损益科目本年累计借贷
   等额（净额为 0），signed-net 会把启用前月份读成全 0；
4. 标准凭证保持 signed-net（红字退款冲减收入）。
"""
from __future__ import annotations

from routers.report import _income_statement_entry_values


def _ytd_entry(status: str = "posted") -> dict:
    return {
        "id": "opening-c1-2026-g2-ytd",
        "entryType": "opening",
        "voucherStatus": status,
        "occurDate": "2026-09-30",
        "voucherLines": {
            "debit": [
                {"accountCode": "5602004", "accountName": "管理费用-办公费", "amount": 300},
                {"accountCode": "5001001", "accountName": "主营业务收入-咨询服务", "amount": 500},
            ],
            "credit": [
                {"accountCode": "5001001", "accountName": "主营业务收入-咨询服务", "amount": 500},
                {"accountCode": "5602004", "accountName": "管理费用-办公费", "amount": 300},
            ],
        },
    }


def test_ytd_opening_reads_directional_gross():
    """YTD 对称毛额：收入取贷方、费用取借方，净额口径会把它们读成 0。"""
    values = _income_statement_entry_values(_ytd_entry())
    assert values["operating_revenue"] == 500
    assert values["admin_expenses"] == 300


def test_reversed_ytd_opening_not_counted():
    values = _income_statement_entry_values(_ytd_entry(status="reversed"))
    assert values["operating_revenue"] == 0
    assert values["admin_expenses"] == 0


def test_reversal_of_opening_not_counted():
    """冲销期初凭证的冲销凭证与期初同进同出。"""
    entry = {
        "id": "rev-opening",
        "entryType": "reversal",
        "voucherStatus": "posted",
        "reversalOf": "opening-c1-2026",
        "occurDate": "2026-10-01",
        "voucherLines": {
            "debit": [{"accountCode": "3001", "accountName": "实收资本", "amount": 1000}],
            "credit": [{"accountCode": "1002", "accountName": "银行存款", "amount": 1000}],
        },
    }
    values = _income_statement_entry_values(entry)
    assert all(value == 0 for value in values.values())


def test_standard_entries_keep_signed_net():
    """方向毛额只作用于 YTD：标准凭证的红字退款仍按 signed-net 冲减收入。"""
    entry = {
        "id": "std-refund",
        "voucherStatus": "posted",
        "occurDate": "2026-10-11",
        "voucherLines": {
            "debit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": 100}],
            "credit": [{"accountCode": "1002", "accountName": "银行存款", "amount": 100}],
        },
    }
    values = _income_statement_entry_values(entry)
    assert values["operating_revenue"] == -100


def test_ytd_opening_contra_expense_interest_income_reduces_finance_expense():
    """月结对称或单边贷方的 5603005 利息收入在 YTD 方向毛额中均应扣减财务费用，而非当费用加计。"""
    from decimal import Decimal

    symmetric_ytd = {
        "id": "opening-c1-2026-ytd",
        "entryType": "opening",
        "voucherStatus": "posted",
        "occurDate": "2026-09-30",
        "voucherLines": {
            "debit": [
                {"accountCode": "5603002", "accountName": "手续费", "amount": 299},
                {"accountCode": "5603005", "accountName": "财务费用-利息收入", "amount": "13.78"},
            ],
            "credit": [
                {"accountCode": "5603002", "accountName": "手续费", "amount": 299},
                {"accountCode": "5603005", "accountName": "财务费用-利息收入", "amount": "13.78"},
            ],
        },
    }
    values = _income_statement_entry_values(symmetric_ytd)
    assert values["finance_expenses"] == Decimal("285.22")
    assert values["interest_expense"] == Decimal("-13.78")

    unclosed_ytd = {
        "id": "opening-c1-2026-g2-ytd",
        "entryType": "opening",
        "voucherStatus": "posted",
        "occurDate": "2026-09-30",
        "voucherLines": {
            "debit": [
                {"accountCode": "5603002", "accountName": "手续费", "amount": 299},
            ],
            "credit": [
                {"accountCode": "5603005", "accountName": "财务费用-利息收入", "amount": "13.78"},
                {"accountCode": "3103", "accountName": "本年利润", "amount": "285.22"},
            ],
        },
    }
    unclosed_values = _income_statement_entry_values(unclosed_ytd)
    assert unclosed_values["finance_expenses"] == Decimal("285.22")
    assert unclosed_values["interest_expense"] == Decimal("-13.78")


def test_boss_breakdown_groups_by_business_category_and_reconciles():
    """老板视图拆解应按真实业务分类拆开费用，并与净利润和环比严格勾稽。"""
    from decimal import Decimal
    from routers.report import (
        _build_boss_income_breakdown,
        _empty_income_statement_values,
        _finalize_income_statement_values,
        _income_statement_columns,
        _income_statement_period_keys,
    )

    entries = [
        # 上月（2026-11）：收入 10000，办公费 2000
        {
            "id": "e-nov-inc",
            "period": "2026-11",
            "occurDate": "2026-11-10",
            "category": "技术服务费",
            "voucherLines": {
                "debit": [{"accountCode": "1002", "accountName": "银行存款", "amount": 10000}],
                "credit": [{"accountCode": "5001001", "accountName": "主营业务收入-技术服务", "amount": 10000}],
            },
        },
        {
            "id": "e-nov-exp",
            "period": "2026-11",
            "occurDate": "2026-11-15",
            "category": "办公费",
            "voucherLines": {
                "debit": [{"accountCode": "5602004", "accountName": "管理费用-办公费", "amount": 2000}],
                "credit": [{"accountCode": "1002", "accountName": "银行存款", "amount": 2000}],
            },
        },
        # 本月（2026-12）：收入 15000，直接成本 3000，云服务（无子科目）1200，办公费 800，税金 100
        {
            "id": "e-dec-inc",
            "period": "2026-12",
            "occurDate": "2026-12-05",
            "category": "技术服务费",
            "voucherLines": {
                "debit": [{"accountCode": "1002", "accountName": "银行存款", "amount": 15000}],
                "credit": [{"accountCode": "5001001", "accountName": "主营业务收入-技术服务", "amount": 15000}],
            },
        },
        {
            "id": "e-dec-cost",
            "period": "2026-12",
            "occurDate": "2026-12-08",
            "category": "外包交付成本",
            "voucherLines": {
                "debit": [{"accountCode": "5401", "accountName": "主营业务成本", "amount": 3000}],
                "credit": [{"accountCode": "1002", "accountName": "银行存款", "amount": 3000}],
            },
        },
        {
            "id": "e-dec-cloud",
            "period": "2026-12",
            "occurDate": "2026-12-10",
            "category": "云服务与软件",
            "voucherLines": {
                "debit": [{"accountCode": "5602", "accountName": "管理费用", "amount": 1200}],
                "credit": [{"accountCode": "1002", "accountName": "银行存款", "amount": 1200}],
            },
        },
        {
            "id": "e-dec-office",
            "period": "2026-12",
            "occurDate": "2026-12-12",
            "category": "办公费",
            "voucherLines": {
                "debit": [{"accountCode": "5602004", "accountName": "管理费用-办公费", "amount": 800}],
                "credit": [{"accountCode": "1002", "accountName": "银行存款", "amount": 800}],
            },
        },
        {
            "id": "e-dec-tax",
            "period": "2026-12",
            "occurDate": "2026-12-18",
            "category": "税金及附加",
            "voucherLines": {
                "debit": [{"accountCode": "5403", "accountName": "税金及附加", "amount": 100}],
                "credit": [{"accountCode": "2221", "accountName": "应交税费", "amount": 100}],
            },
        },
    ]

    columns = _income_statement_columns("summary")
    period_values = {col["key"]: _empty_income_statement_values() for col in columns}
    for e in entries:
        pkeys = _income_statement_period_keys(e["period"], "2026-12", "summary")
        ev = _income_statement_entry_values(e)
        for pk in pkeys:
            for k, v in ev.items():
                period_values[pk][k] += v
    for k in period_values:
        period_values[k] = _finalize_income_statement_values(period_values[k])

    boss = _build_boss_income_breakdown(entries, "2026-12", "summary", "posting", columns, period_values)
    assert boss["compareMonth"] == "2026-11"
    s = boss["summary"]
    assert s["revenue"] == Decimal("15000.00")
    assert s["directCost"] == Decimal("3000.00")
    assert s["grossProfit"] == Decimal("12000.00")
    assert s["grossMarginPercent"] == Decimal("80.00")
    assert s["operatingExpense"] == Decimal("2000.00")
    assert s["taxExpense"] == Decimal("100.00")
    assert s["netProfit"] == Decimal("9900.00")
    assert s["netMarginPercent"] == Decimal("66.00")
    assert s["hasDirectCost"] is True
    assert s["prevRevenue"] == Decimal("10000.00")
    assert s["revenueChangePercent"] == Decimal("50.00")
    assert s["ytdRevenue"] == Decimal("25000.00")

    op_items = {item["name"]: item for item in boss["groups"]["operatingExpense"]}
    assert set(op_items.keys()) == {"云服务与软件", "办公费"}
    assert op_items["云服务与软件"]["currentAmount"] == Decimal("1200.00")
    assert op_items["云服务与软件"]["sharePercent"] == Decimal("60.00")
    assert op_items["办公费"]["prevAmount"] == Decimal("2000.00")
    assert op_items["办公费"]["changePercent"] == Decimal("-60.00")
    assert op_items["办公费"]["accountCode"] == "5602004"

    # 四大分组精确勾稽净利润
    inc_sum = sum((i["currentAmount"] for i in boss["groups"]["income"]), Decimal("0"))
    cost_sum = sum((i["currentAmount"] for i in boss["groups"]["directCost"]), Decimal("0"))
    exp_sum = sum((i["currentAmount"] for i in boss["groups"]["operatingExpense"]), Decimal("0"))
    tax_sum = sum((i["currentAmount"] for i in boss["groups"]["taxAndOther"]), Decimal("0"))
    assert inc_sum - cost_sum - exp_sum - tax_sum == s["netProfit"]


def test_vat_summary_is_period_scoped_and_excludes_closing_transfers():
    """vatSummary 不应跨期间串月，也不应被期末损益结转冲成 0。"""
    from decimal import Decimal
    from routers.report import _build_income_statement_vat_summary

    entries = [
        # 2026-11 有收入和计提增值税 + 结转凭证
        {
            "id": "nov-sale",
            "period": "2026-11",
            "occurDate": "2026-11-10",
            "voucherLines": {
                "debit": [{"accountCode": "1002", "accountName": "银行存款", "amount": "1010.00"}],
                "credit": [
                    {"accountCode": "5001", "accountName": "主营业务收入", "amount": "1000.00"},
                    {"accountCode": "2221026", "accountName": "应交税费-简易计税", "amount": "10.00"},
                ],
            },
        },
        {
            "id": "nov-closing",
            "period": "2026-11",
            "occurDate": "2026-11-30",
            "isClosingTransfer": True,
            "voucherLines": {
                "debit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "1000.00"}],
                "credit": [{"accountCode": "3103", "accountName": "本年利润", "amount": "1000.00"}],
            },
        },
    ]

    # 看 2026-12 月报时：11 月的增值税不应串到 12 月
    dec_summary = _build_income_statement_vat_summary(entries, "2026-12", "summary", "posting", Decimal("1000"))
    assert dec_summary["netSales"] == Decimal("0.00")
    assert dec_summary["vatAccrued"] == Decimal("0.00")

    # 看 2026-11 月报时：结转凭证被排除，不含税收入保持 1000，已计提增值税为 10
    nov_summary = _build_income_statement_vat_summary(entries, "2026-11", "summary", "posting", Decimal("1000"))
    assert nov_summary["netSales"] == Decimal("1000.00")
    assert nov_summary["vatAccrued"] == Decimal("10.00")

