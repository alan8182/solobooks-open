# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""通用平台对账单解析引擎的回归测试。

重点防止：
- 导出工具假 dimension（全部标成 A1）导致读不到数据；
- 状态映射/退款符号/手续费推导口径漂移；
- 未知状态或缺失订单号被静默计入；
- 含宏或超大文件被直接解析。
"""
from __future__ import annotations

import io
import re
import zipfile
from decimal import Decimal

import openpyxl
import pytest

from services.platform_statement import (
    KIND_REFUND,
    KIND_SALE,
    KIND_UNKNOWN,
    KIND_VOID,
    StatementParseError,
    StatementReadError,
    parse_statement,
)
from services.platform_statement.profiles import match_profile
from services.platform_statement.reader import read_tabular

HUI_HEADERS = [
    "商户号",
    "商户名称",
    "交易时间",
    "入账日期",
    "订单号",
    "凭证号",
    "支付源订单号",
    "商户订单号",
    "交易金额",
    "实收/实退金额",
    "优惠金额",
    "手续费",
    "手续费费率",
    "结算金额",
    "到账金额",
    "交易类型",
    "交易状态",
    "门店名称",
    "付款时间",
    "描述",
]

SHEET_TITLE = "20261001-20261031交易明细"


def _row(**values):
    return [values.get(header, "") for header in HUI_HEADERS]


def _workbook_bytes(
    rows,
    *,
    headers=HUI_HEADERS,
    title=SHEET_TITLE,
    preamble=(),
    extra_sheets=(),
):
    workbook = openpyxl.Workbook()
    summary = workbook.active
    summary.title = "汇总概览"
    summary.append(["交易统计"])
    for sheet_title, sheet_rows in extra_sheets:
        sheet = workbook.create_sheet(sheet_title)
        for item in sheet_rows:
            sheet.append(item)
    sheet = workbook.create_sheet(title)
    for line in preamble:
        sheet.append(list(line))
    sheet.append(list(headers))
    for row in rows:
        sheet.append(list(row))
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _spoil_dimension(data: bytes) -> bytes:
    """把每个工作表的 dimension 改成 A1:A1，复刻汇来米导出工具的行为。"""
    source = zipfile.ZipFile(io.BytesIO(data))
    output = io.BytesIO()
    replaced = 0
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            blob = source.read(item.filename)
            if item.filename.startswith("xl/worksheets/sheet") and item.filename.endswith(".xml"):
                blob, count = re.subn(
                    rb'<dimension ref="[^"]*"\s*/>',
                    b'<dimension ref="A1:A1"/>',
                    blob,
                )
                replaced += count
            target.writestr(item, blob)
    source.close()
    assert replaced > 0, "测试数据没有写入 dimension，无法验证假 dimension 场景"
    return output.getvalue()


def _sale(order_no="O-001", amount="680.00", fee="2.04", net="677.96", status="收款成功", **extra):
    values = dict(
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
        描述="测试",
    )
    values.update(extra)
    values["实收/实退金额"] = values.pop("实收实退", values.get("实收/实退金额", ""))
    return _row(**values)


def test_huilaimi_parses_sales_refunds_and_voids():
    refund = _sale(
        order_no="O-003",
        amount="-50.00",
        fee="-0.15",
        net="-49.85",
        status="退款成功",
    )
    void = _sale(order_no="O-004", amount="20.00", fee="0.06", net="19.94", status="交易关闭")
    data = _workbook_bytes([_sale(), _sale(order_no="O-002", amount="100.00", fee="0.30", net="99.70"), refund, void])

    result = parse_statement(data, filename="汇来米对账单.xlsx")

    assert result.profile_key == "huilaimi"
    assert result.sheet_title == SHEET_TITLE
    assert result.header_row == 1
    assert [row.kind for row in result.rows] == [KIND_SALE, KIND_SALE, KIND_REFUND, KIND_VOID]
    assert result.totals.sale_count == 2
    assert result.totals.refund_count == 1
    assert result.totals.void_count == 1
    assert result.totals.sales_amount == Decimal("780.00")
    assert result.totals.refund_amount == Decimal("50.00")
    assert result.totals.gross_amount == Decimal("730.00")
    assert result.totals.fee_amount == Decimal("2.19")
    assert result.totals.net_amount == Decimal("727.81")
    assert result.date_from == "2026-10-27"
    assert result.errors == []
    # net = gross - fee 恒等
    assert result.totals.gross_amount - result.totals.fee_amount == result.totals.net_amount

    refund_row = result.rows[2]
    assert refund_row.gross_amount == Decimal("-50.00")
    assert refund_row.refund_amount == Decimal("50.00")
    assert refund_row.dedup_key == "refund:O-003"
    assert result.rows[0].dedup_key == "O-001"
    assert result.rows[0].fee_source == "provided"


def test_auto_detection_skips_summary_sheet_and_header_preamble():
    data = _workbook_bytes(
        [_sale()],
        preamble=[
            ["汇来米商户对账单"],
            ["交易统计（本行是标题，不是表头）"],
        ],
        extra_sheets=[("说明", [["本文件由系统导出"]])],
    )

    result = parse_statement(data, filename="对账单.xlsx")

    assert result.sheet_title == SHEET_TITLE
    assert result.header_row == 3
    assert result.totals.sale_count == 1


def test_negative_amount_with_sale_status_is_treated_as_refund():
    data = _workbook_bytes([_sale(order_no="O-005", amount="-30.00", fee="-0.09", net="-29.91", status="收款成功")])

    result = parse_statement(data, filename="汇来米对账单.xlsx")

    assert result.rows[0].kind == KIND_REFUND
    assert any("矛盾" in warning for warning in result.warnings)
    assert result.totals.refund_amount == Decimal("30.00")


def test_fee_derived_from_gross_minus_net_when_fee_column_missing():
    headers = [
        "交易时间",
        "订单号",
        "交易金额",
        "实收/实退金额",
        "结算金额",
        "交易状态",
    ]
    rows = [["2026-10-27 09:31:55", "O-010", "100.00", "100.00", "99.40", "收款成功"]]
    data = _workbook_bytes(rows, headers=headers)

    result = parse_statement(data, filename="汇来米对账单.xlsx")

    row = result.rows[0]
    assert row.fee_amount == Decimal("0.60")
    assert row.net_amount == Decimal("99.40")
    assert row.fee_source == "derived"
    assert result.totals.net_amount == Decimal("99.40")


def test_unknown_status_is_excluded_from_totals_and_reported():
    data = _workbook_bytes([_sale(order_no="O-020", status="处理中")])

    result = parse_statement(data, filename="汇来米对账单.xlsx")

    assert result.rows[0].kind == KIND_UNKNOWN
    assert result.totals.unknown_count == 1
    assert result.totals.sale_count == 0
    assert result.totals.net_amount == Decimal("0.00")
    assert result.unknown_statuses == ["处理中"]
    assert any("未在模板中定义" in warning for warning in result.warnings)


def test_missing_order_no_is_reported_as_row_error():
    data = _workbook_bytes([_sale(order_no="")])

    result = parse_statement(data, filename="汇来米对账单.xlsx")

    assert result.errors and result.errors[0]["row"] == 2
    assert "去重键" in result.errors[0]["reason"]
    assert result.totals.sale_count == 0


def test_spoofed_dimension_is_still_read():
    data = _spoil_dimension(_workbook_bytes([_sale()]))

    result = parse_statement(data, filename="汇来米对账单.xlsx")

    assert result.totals.sale_count == 1
    assert result.totals.net_amount == Decimal("677.96")


def test_rejects_macro_files():
    with pytest.raises(StatementReadError):
        read_tabular(b"not really an xlsx", "bill.xlsm")

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("xl/vbaProject.bin", b"\x00")
    with pytest.raises(StatementReadError):
        read_tabular(buffer.getvalue(), "bill.xlsx")


def test_gb18030_csv_with_huilaimi_headers_is_supported():
    headers = ["交易时间", "订单号", "交易金额", "手续费", "结算金额", "交易状态"]
    lines = [
        ",".join(headers),
        "2026-10-27 09:31:55,O-030,680.00,2.04,677.96,收款成功",
    ]
    data = "\n".join(lines).encode("gb18030")

    result = parse_statement(data, filename="汇来米对账单.csv")

    assert result.totals.sale_count == 1
    assert result.totals.net_amount == Decimal("677.96")


def test_numeric_cells_and_currency_symbols_are_normalized():
    data = _workbook_bytes(
        [
            _sale(order_no=10001, amount="￥1,234.56", fee="3.70", net="1,230.86"),
        ]
    )

    result = parse_statement(data, filename="汇来米对账单.xlsx")

    row = result.rows[0]
    assert row.order_no == "10001"
    assert row.gross_amount == Decimal("1234.56")
    assert row.net_amount == Decimal("1230.86")
    # 账单列的符号/千分位清洗后仍保持恒等
    assert row.gross_amount - row.fee_amount == row.net_amount


def test_unrecognized_statement_raises_clear_error():
    data = _workbook_bytes(
        [["2026-10-27", "随便的内容"]],
        headers=["列A", "列B"],
    )

    with pytest.raises(StatementParseError):
        parse_statement(data, filename="未知平台.xlsx")

    sheets = read_tabular(data, "未知平台.xlsx")
    assert match_profile(sheets, "未知平台.xlsx") is None
