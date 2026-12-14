# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""通用对账单模板接入导入管线的回归测试。

重点防止：
- 预览行字段/汇总键与前端不兼容；
- 凭证没有走 1012099 其他平台待结算、借贷不平、增值税未分离；
- 收入凭证与手续费凭证共用来源键导致 DUPLICATE_SOURCE；
- 同一账单重复导入不幂等；
- 汇总模式与逐笔明细重复计收入。
"""
from __future__ import annotations

import io
from decimal import Decimal

import openpyxl
import pytest

from services.platform_statement import bill_adapter
from services.vat_service import VAT_PAYABLE_ACCOUNT, VatConfig

HUI_HEADERS = [
    "商户号",
    "商户名称",
    "交易时间",
    "入账日期",
    "订单号",
    "商户订单号",
    "支付源订单号",
    "交易金额",
    "实收/实退金额",
    "手续费",
    "结算金额",
    "交易类型",
    "交易状态",
    "门店名称",
    "描述",
]


def _row(**values):
    # 「实收/实退金额」不是合法 Python 标识符，单独映射
    values["实收/实退金额"] = values.pop("实收实退", values.get("实收/实退金额", ""))
    return [values.get(header, "") for header in HUI_HEADERS]


def _workbook_bytes(rows) -> bytes:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "20261001-20261031交易明细"
    sheet.append(HUI_HEADERS)
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _sale_row(order_no="H-001", amount="680.00", fee="2.04", net="677.96", status="收款成功"):
    return _row(
        商户号="8888000100502517",
        商户名称="测试公司",
        交易时间="2026-10-27 09:31:55",
        入账日期="2026-10-27",
        订单号=order_no,
        商户订单号=f"HF-{order_no}",
        支付源订单号=f"TRADE-{order_no}",
        交易金额=amount,
        实收实退=amount,
        手续费=fee,
        结算金额=net,
        交易类型="微信",
        交易状态=status,
        门店名称="测试门店",
        描述="汇来米测试收款",
    )


def _amounts_by_code(lines) -> dict[str, Decimal]:
    amounts: dict[str, Decimal] = {}
    for line in lines or []:
        code = str(line.get("accountCode") or "")
        amounts[code] = amounts.get(code, Decimal("0")) + Decimal(str(line.get("amount") or 0))
    return amounts


def _patch(monkeypatch, *, existing=(), summary_months=(), summary_periods=(), detail_in_period=False):
    async def fake_existing(company_id, source, *, legacy_fields=()):
        return set(existing)

    async def fake_summary_months(company_id, source):
        return set(summary_months)

    async def fake_summary_periods(company_id, source):
        return list(summary_periods)

    async def fake_detail_in_period(company_id, source, start, end):
        return detail_in_period

    async def fake_vat_config(company_id):
        return VatConfig()

    saved: list = []

    async def fake_save(entries, *, user_id, company_id, **kwargs):
        saved.extend(entries)
        return entries

    monkeypatch.setattr(bill_adapter, "load_existing_source_keys", fake_existing)
    monkeypatch.setattr(bill_adapter, "_load_summary_months", fake_summary_months)
    monkeypatch.setattr(bill_adapter, "_load_summary_periods", fake_summary_periods)
    monkeypatch.setattr(bill_adapter, "_has_detail_in_period", fake_detail_in_period)
    monkeypatch.setattr(bill_adapter, "get_vat_config_by_id", fake_vat_config)
    monkeypatch.setattr(bill_adapter, "save_entries_bulk", fake_save)
    return saved


def _assert_balanced(entry):
    debits = sum(Decimal(str(line["amount"])) for line in entry["voucherLines"]["debit"])
    credits = sum(Decimal(str(line["amount"])) for line in entry["voucherLines"]["credit"])
    assert debits == credits, entry


@pytest.mark.asyncio
async def test_parse_returns_wechat_compatible_preview_and_summary():
    data = _workbook_bytes([_sale_row()])

    result = await bill_adapter.parse_statement_bill(
        "huilaimi", data, filename="汇来米对账单.xlsx"
    )

    assert result["platform"] == "huilaimi"
    assert result["total"] == 1
    row = result["valid"][0]
    assert row["status"] == "SUCCESS"
    assert row["order_no"] == "H-001"
    assert row["order_amount"] == 680.0
    assert row["fee"] == 2.04
    assert row["settled_amount"] == 677.96
    assert row["platform_transaction_key"] == "success:H-001"
    assert row["is_duplicate"] is False
    assert row["date"] == "2026-10-27"

    summary = result["summary"]
    assert summary["totalCount"] == 1
    assert summary["订单总金额"] == 680.0
    assert summary["退款总金额"] == 0.0
    assert summary["手续费总金额"] == 2.04
    # 期间取账单导出区间（工作表名），不是最后一笔交易日期
    assert summary["periodStart"] == "2026-10-01"
    assert summary["periodEnd"] == "2026-10-31"


@pytest.mark.asyncio
async def test_detect_platform_recognizes_huilaimi_xlsx():
    from services.platform_bill_registry import detect_platform

    data = _workbook_bytes([_sale_row()])

    assert detect_platform(data, "对账单.xlsx") == "huilaimi"
    assert detect_platform(data, "") == "huilaimi"


@pytest.mark.asyncio
async def test_detail_import_posts_balanced_vouchers_with_vat_and_distinct_keys(monkeypatch):
    saved = _patch(monkeypatch)
    rows = [
        {
            "status": "SUCCESS", "date": "2026-10-27", "product_name": "汇来米收款",
            "order_amount": 680.00, "fee": 2.04, "settled_amount": 677.96,
            "order_no": "H-001", "platform_transaction_key": "success:H-001",
        },
        {
            "status": "REFUND", "date": "2026-10-28", "product_name": "汇来米退款",
            "refund_amount": 50.00, "fee": 0.15, "settled_amount": -49.85,
            "order_no": "H-002", "platform_transaction_key": "refund:H-002:R-001",
        },
    ]

    result = await bill_adapter.import_statement_bill("huilaimi", "c1", "u1", rows)

    assert result["imported"] == 2, result
    assert result["failed"] == 0, result
    assert len(saved) == 4

    sale_income = next(e for e in saved if e["dedupFingerprint"] == "success:H-001")
    debits = _amounts_by_code(sale_income["voucherLines"]["debit"])
    credits = _amounts_by_code(sale_income["voucherLines"]["credit"])
    assert debits["1012099"] == Decimal("680.00")
    assert credits["5001"] == Decimal("673.27")
    assert credits[VAT_PAYABLE_ACCOUNT] == Decimal("6.73")
    assert sale_income["source"] == "huilaimi_bill"
    assert sale_income["platform"] == "huilaimi"

    sale_fee = next(e for e in saved if e["dedupFingerprint"] == "success:H-001:fee")
    assert _amounts_by_code(sale_fee["voucherLines"]["debit"])["5603002"] == Decimal("2.04")
    assert _amounts_by_code(sale_fee["voucherLines"]["credit"])["1012099"] == Decimal("2.04")

    refund_income = next(e for e in saved if e["dedupFingerprint"] == "refund:H-002:R-001")
    refund_debits = _amounts_by_code(refund_income["voucherLines"]["debit"])
    refund_credits = _amounts_by_code(refund_income["voucherLines"]["credit"])
    assert refund_debits["5001"] == Decimal("49.50")
    assert refund_debits[VAT_PAYABLE_ACCOUNT] == Decimal("0.50")
    assert refund_credits["1012099"] == Decimal("50.00")
    assert refund_income["amount"] == Decimal("-50.00")

    refund_fee = next(e for e in saved if e["dedupFingerprint"] == "refund:H-002:R-001:fee")
    assert _amounts_by_code(refund_fee["voucherLines"]["debit"])["1012099"] == Decimal("0.15")
    assert _amounts_by_code(refund_fee["voucherLines"]["credit"])["5603002"] == Decimal("0.15")

    for entry in saved:
        _assert_balanced(entry)


@pytest.mark.asyncio
async def test_detail_import_attaches_partner_to_income_and_refund_only(monkeypatch):
    """客户归属只进收入/退款凭证（名称以主数据为准），手续费凭证不携带客户。"""
    saved = _patch(monkeypatch)

    async def fake_active_partners(company_id, partner_ids):
        return {"pt-a": {"name": "杭州甲客户", "type": "customer"}} if "pt-a" in partner_ids else {}

    monkeypatch.setattr(bill_adapter, "resolve_active_partners", fake_active_partners)

    result = await bill_adapter.import_statement_bill("huilaimi", "c1", "u1", [
        {
            "status": "SUCCESS", "date": "2026-10-27", "product_name": "汇来米收款",
            "order_amount": 680.00, "fee": 2.04, "settled_amount": 677.96,
            "order_no": "H-101", "merchant_order_no": "SHOP-101",
            "platform_transaction_key": "success:H-101",
            "partnerId": "pt-a", "partnerName": "客户端伪造名称",
        },
        {
            "status": "REFUND", "date": "2026-10-28", "product_name": "汇来米退款",
            "refund_amount": 50.00, "fee": 0.15, "settled_amount": -49.85,
            "order_no": "H-101", "merchant_order_no": "SHOP-101",
            "platform_transaction_key": "refund:H-101",
        },
    ])

    assert result["imported"] == 2, result
    sale_income = next(e for e in saved if e["dedupFingerprint"] == "success:H-101")
    assert sale_income["partnerId"] == "pt-a"
    assert sale_income["partnerName"] == "杭州甲客户"
    assert sale_income["platform_merchant_order_no"] == "SHOP-101"

    sale_fee = next(e for e in saved if e["dedupFingerprint"] == "success:H-101:fee")
    assert "partnerId" not in sale_fee
    assert "partnerName" not in sale_fee

    # 退款未选客户时继承同订单号销售行的客户
    refund_income = next(e for e in saved if e["dedupFingerprint"] == "refund:H-101")
    assert refund_income["partnerId"] == "pt-a"
    assert refund_income["partnerName"] == "杭州甲客户"
    refund_fee = next(e for e in saved if e["dedupFingerprint"] == "refund:H-101:fee")
    assert "partnerId" not in refund_fee


@pytest.mark.asyncio
async def test_detail_import_rejects_invalid_partner_per_row(monkeypatch):
    """客户不存在/已停用只让该行失败，其余行继续导入。"""
    saved = _patch(monkeypatch)

    async def fake_active_partners(company_id, partner_ids):
        return {"pt-a": {"name": "杭州甲客户", "type": "customer"}}

    monkeypatch.setattr(bill_adapter, "resolve_active_partners", fake_active_partners)

    result = await bill_adapter.import_statement_bill("huilaimi", "c1", "u1", [
        {
            "status": "SUCCESS", "date": "2026-10-27", "product_name": "有效客户",
            "order_amount": 100.00, "fee": 0, "settled_amount": 100.00,
            "order_no": "H-201", "platform_transaction_key": "success:H-201",
            "partnerId": "pt-a",
        },
        {
            "status": "SUCCESS", "date": "2026-10-27", "product_name": "停用客户",
            "order_amount": 200.00, "fee": 0, "settled_amount": 200.00,
            "order_no": "H-202", "platform_transaction_key": "success:H-202",
            "partnerId": "pt-stopped",
        },
    ])

    assert result["imported"] == 1, result
    assert result["failed"] == 1, result
    errors = [item for item in result["results"] if item.get("status") == "failed"]
    assert "客户不存在或已停用" in errors[0]["error"]
    assert [e["dedupFingerprint"] for e in saved] == ["success:H-201"]


@pytest.mark.asyncio
async def test_detail_import_skips_duplicates_and_summary_imported_months(monkeypatch):
    _patch(
        monkeypatch,
        existing={"success:H-001"},
        summary_months={"2026-09"},
    )

    result = await bill_adapter.import_statement_bill("huilaimi", "c1", "u1", [
        {
            "status": "SUCCESS", "date": "2026-10-27", "product_name": "已导入",
            "order_amount": 10, "fee": 0, "order_no": "H-001",
            "platform_transaction_key": "success:H-001",
        },
        {
            "status": "SUCCESS", "date": "2026-09-15", "product_name": "汇总月明细",
            "order_amount": 20, "fee": 0, "order_no": "H-003",
            "platform_transaction_key": "success:H-003",
        },
    ])

    assert result["imported"] == 0
    assert result["ignored_duplicates"] == 1
    assert result["failed"] == 1
    assert "已按账单汇总入账" in result["results"][0]["error"]


@pytest.mark.asyncio
async def test_summary_import_builds_one_balanced_voucher(monkeypatch):
    saved = _patch(monkeypatch)

    result = await bill_adapter.import_statement_summary("huilaimi", "c1", "u1", {
        "totalCount": 1,
        "订单总金额": 680.00,
        "退款总金额": 0.00,
        "手续费总金额": 2.04,
        "periodStart": "2026-10-01",
        "periodEnd": "2026-10-31",
    }, occur_date="2026-10-27")

    assert result["imported"] == 1, result
    entry = saved[0]
    _assert_balanced(entry)
    debits = _amounts_by_code(entry["voucherLines"]["debit"])
    credits = _amounts_by_code(entry["voucherLines"]["credit"])
    assert debits["1012099"] == Decimal("677.96")
    assert debits["5603002"] == Decimal("2.04")
    assert credits["5001"] == Decimal("673.27")
    assert credits[VAT_PAYABLE_ACCOUNT] == Decimal("6.73")
    assert entry["dedupFingerprint"] == "monthly_summary:2026-10-01:2026-10-31"
    assert entry["platform_status"] == "SUMMARY"
    assert entry["is_monthly_summary"] is True


@pytest.mark.asyncio
async def test_summary_import_blocks_when_detail_exists_in_period(monkeypatch):
    _patch(monkeypatch, detail_in_period=True)

    result = await bill_adapter.import_statement_summary("huilaimi", "c1", "u1", {
        "订单总金额": 680.00,
        "退款总金额": 0.00,
        "手续费总金额": 2.04,
        "periodStart": "2026-10-01",
        "periodEnd": "2026-10-31",
    }, occur_date="2026-10-27")

    assert result["imported"] == 0
    assert result["failed"] == 1
    assert "已有逐笔明细入账" in result["results"][0]["error"]


@pytest.mark.asyncio
async def test_detail_import_is_idempotent_end_to_end():
    """走真实 create_entry 链路：收入/手续费来源键不碰撞，重复导入全过滤。"""
    from db.base import Base
    import db.models  # noqa: F401
    from db.session import get_engine

    engine = get_engine()
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    company_id = "c-huilaimi-statement"
    rows = [
        {
            "status": "SUCCESS", "date": "2026-10-27", "product_name": "汇来米收款",
            "order_amount": 680.00, "fee": 2.04, "settled_amount": 677.96,
            "order_no": "HLM-E2E-1", "platform_transaction_key": "success:HLM-E2E-1",
        },
        {
            "status": "REFUND", "date": "2026-10-28", "product_name": "汇来米退款",
            "refund_amount": 50.00, "fee": 0.15, "settled_amount": -49.85,
            "order_no": "HLM-E2E-2", "platform_transaction_key": "refund:HLM-E2E-2:R-1",
        },
    ]

    first = await bill_adapter.import_statement_bill("huilaimi", company_id, "owner-1", rows)
    assert first["imported"] == 2, first
    assert first["failed"] == 0, first

    second = await bill_adapter.import_statement_bill("huilaimi", company_id, "owner-1", rows)
    assert second["imported"] == 0, second
    assert second["ignored_duplicates"] == 2, second

    records = await bill_adapter.list_statement_bill_records("huilaimi", company_id, "2026-10")
    assert records["summary"]["total"] == 2
    assert records["summary"]["totalOrderAmount"] == pytest.approx(630.0)
    assert records["summary"]["totalFee"] == pytest.approx(1.89)
    assert records["summary"]["totalSettled"] == pytest.approx(628.11)
