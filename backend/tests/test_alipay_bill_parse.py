# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""支付宝业务明细解析：GBK、# 头尾、退款符号与完成时间、平台补贴口径。"""
from __future__ import annotations

import asyncio
from decimal import Decimal

from services.alipay_bill_service import parse_alipay_bill

_HEADER = (
    "支付宝交易号,商户订单号,业务类型,商品名称,创建时间,完成时间,门店编号,门店名称,"
    "操作员,终端号,对方账户,订单金额（元）,商家实收（元）,支付宝红包（元）,集分宝（元）,"
    "支付宝优惠（元）,商家优惠（元）,券核销金额（元）,券名称,商家红包消费金额（元）,"
    "卡消费金额（元）,退款批次号/请求号,服务费（元）,分润（元）,备注"
)

def _row(*cells: str) -> str:
    return ",".join(cells)


_CSV = "\r\n".join([
    "#支付宝业务明细查询",
    "#账号：[20889808679602250156]",
    "#起始日期：[2026年11月19日 00:00:00]   终止日期：[2026年11月20日 00:00:00]",
    "#-----------------------------------------业务明细列表----------------------------------------",
    _HEADER,
    _row(
        "2026111922001455691459783864\t", "SB261119161644A46ACA\t", "交易\t",
        "AI 点数充值 50000 点", "2026-11-19 16:16:50", "2026-11-19 16:17:01",
        "\t", "\t", "\t", "\t", "**飞(151******61)\t",
        "5.00", "5.00", "0.00", "0.00", "0.58", "0.00", "0.00",
        "收银台立减-MAP防流失-消金-高投入", "0.00\t", "0.00", "\t", "-0.03", "0.00", "",
    ),
    _row(
        "2026111922001455691459783864\t", "SB261119161644A46ACA\t", "退款\t",
        "AI 点数充值 50000 点", "2026-11-19 16:16:50", "2026-11-19 16:18:25",
        "\t", "\t", "\t", "\t", "**飞(151******61)\t",
        "-5.00", "-5.00", "0.00", "0.00", "-0.58", "0.00", "0.00",
        "收银台立减-MAP防流失-消金-高投入", "0.00\t", "0.00", "SB261119161644A46ACAR1\t",
        "0.00", "0.00", "",
    ),
    _row(
        "2026111922001455691459860507\t", "SB261119193636C36662\t", "交易\t",
        "AI 点数充值 50000 点", "2026-11-19 19:36:44", "2026-11-19 19:37:04",
        "\t", "\t", "\t", "\t", "**飞(151******61)\t",
        "5.00", "5.00", "0.00", "0.00", "0.00", "0.00", "0.00",
        "", "0.00\t", "0.00", "\t", "-0.03", "0.00", "",
    ),
    "#-----------------------------------------业务明细列表结束------------------------------------",
    "#交易合计：2笔，商家实收共10.00元，商家优惠共0.00元",
    "#退款合计：1笔，商家实收退款共-5.00元，商家优惠退款共0.00元",
    "#导出时间：[2026年11月20日 04:35:50]",
])


def _parse(content: str = _CSV):
    return asyncio.run(parse_alipay_bill(content.encode("gbk")))


def _by_key(result):
    return {row["dedupFingerprint"]: row for row in result["valid"]}


def test_parse_refund_uses_completed_time_and_signed_amounts():
    result = _parse()
    rows = _by_key(result)

    sale = rows["success:2026111922001455691459783864"]
    refund = rows["refund:2026111922001455691459783864:SB261119161644A46ACAR1"]

    assert sale["date"] == "2026-11-19"
    assert refund["date"] == "2026-11-19"  # 完成时间 16:18:25，不是原交易创建时间
    assert sale["received_amount"] == Decimal("5.00")
    assert refund["received_amount"] == Decimal("-5.00")
    assert refund["refund_amount"] == Decimal("5.00")
    assert refund["platform_subsidy"] == Decimal("-0.58")
    assert refund["revenue_amount"] == Decimal("-4.42")
    assert refund["fee"] == Decimal("0.00")
    assert refund["settled_amount"] == Decimal("-5.00")


def test_parse_excludes_platform_subsidy_from_revenue():
    result = _parse()
    rows = _by_key(result)
    sale = rows["success:2026111922001455691459783864"]

    assert sale["platform_subsidy"] == Decimal("0.58")
    assert sale["revenue_amount"] == Decimal("4.42")  # 5.00 - 0.58
    assert sale["fee"] == Decimal("0.03")
    assert sale["settled_amount"] == Decimal("4.97")  # 5.00 - 0.03

    summary = result["summary"]
    assert summary["periodStart"] == "2026-11-19"
    assert summary["periodEnd"] == "2026-11-19"
    assert summary["receivedAmount"] == Decimal("5.00")
    assert summary["subsidyAmount"] == Decimal("0.00")  # 0.58 与退款 -0.58 抵消
    assert summary["feeAmount"] == Decimal("0.06")
    assert summary["revenueAmount"] == Decimal("5.00")
    assert summary["netSettledAmount"] == Decimal("4.94")
    # 结账向导汇总卡口径：订单总额只算收款行，退款总额取绝对值
    assert summary["订单总金额"] == Decimal("10.00")
    assert summary["退款总金额"] == Decimal("5.00")
    assert summary["手续费总金额"] == Decimal("0.06")


def test_parse_does_not_trust_file_name_or_extension():
    # 文件名与内容无关，解析只看表头；这里顺便验证 CRLF + 末尾制表符已被清理
    result = _parse()
    assert result["total"] == 3
    assert result["errors"] == []
    assert result["warnings"] == []
    assert result["summary"]["merchantAccount"] == "20889808679602250156"


def test_parse_rejects_unknown_business_type():
    content = _CSV.replace("交易\t,AI 点数充值 50000 点", "转账\t,AI 点数充值 50000 点", 1)
    result = _parse(content)
    assert result["total"] == 2
    assert any("暂不支持的业务类型" in item["reason"] for item in result["errors"])


def test_parse_rejects_profit_share():
    content = _CSV.replace("-0.03,0.00,", "-0.03,1.00,", 1)
    result = _parse(content)
    assert any("分润" in item["reason"] for item in result["errors"])


_FUND_NOVEMBER_CSV = "\r\n".join([
    "#支付宝账务明细查询",
    "#账号：[20889808679602250156]",
    "#起始日期：[2026年11月01日 00:00:00]   终止日期：[2026年12月01日 00:00:00]",
    "#-----------------------------------------账务明细列表----------------------------------------",
    "账务流水号,业务流水号,商户订单号,商品名称,发生时间,对方账号,收入金额（+元）,支出金额（-元）,账户余额（元）,交易渠道,业务类型,备注",
    "349850050878221\t,\t,\t,\t,2026-11-10 21:33:38,****y\t,0.00,0.00,0.00,支付宝,账户开户,\t",
    "1570833788121855691\t,2026111822001455691454489098\t,SB261118185354265DC8\t,云端标准版（年付）\t,2026-11-18 18:54:18,**飞(151******61)\t,598.00,0.00,598.00,支付宝,在线支付,\t",
    "1570831941463556690\t,2026111822001455691454489098\t,SB261118185354265DC8\t,云端标准版（年付）\t,2026-11-18 18:54:19,支付宝支付科技有限公司(systemrevenue@alipay.com)\t,0.00,-3.59,594.41,支付宝,收费,服务费[2026111822001455691454489098]",
    "1570834125184855691\t,2026111922001455691459783864\t,SB261119161644A46ACA\t,AI 点数充值 50000 点\t,2026-11-19 16:17:01,**飞(151******61)\t,5.00,0.00,599.41,支付宝,在线支付,\t",
    "1570833116235250690\t,2026111922001455691459783864\t,SB261119161644A46ACA\t,AI 点数充值 50000 点\t,2026-11-19 16:17:03,支付宝支付科技有限公司(systemrevenue@alipay.com)\t,0.00,-0.03,599.38,支付宝,收费,支付宝服务费[2026111922001455691459783864]",
    "1570833946139155690\t,2026111922001455691459783864\t,SB261119161644A46ACAR1\t,AI 点数充值 50000 点\t,2026-11-19 16:18:25,**飞(151******61)\t,0.00,-5.00,594.38,支付宝,交易退款,测试退款。",
    "1570834145048255691\t,2026111922001455691459860507\t,SB261119193636C36662\t,AI 点数充值 50000 点\t,2026-11-19 19:37:04,**飞(151******61)\t,5.00,0.00,599.38,支付宝,在线支付,\t",
    "1570834959044945690\t,2026111922001455691459860507\t,SB261119193636C36662\t,AI 点数充值 50000 点\t,2026-11-19 19:37:05,支付宝支付科技有限公司(systemrevenue@alipay.com)\t,0.00,-0.03,599.35,支付宝,收费,服务费[2026111922001455691459860507]",
    "1570834330553055690\t,2026111822001455691454489098\t,SB261118185354265DC8R1\t,云端标准版（年付）\t,2026-11-20 12:36:46,**飞(151******61)\t,0.00,-598.00,1.35,支付宝,交易退款,退款",
    "#-----------------------------------------账务明细列表结束------------------------------------",
    "#支出合计：5笔，共-606.65元",
    "#收入合计：4笔，共608.00元",
    "#导出时间：[2026年12月01日 06:25:47]",
])


def test_parse_fund_statement_real_november_sample():
    result = _parse(_FUND_NOVEMBER_CSV)
    assert result["total"] == 5
    assert result["errors"] == []
    # 不因「账户开户」0 元被计入尾部收入笔数而误报尾部勾稽错误
    assert not any("文件尾部" in w["reason"] for w in result["warnings"])
    assert any("资金账单" in w["reason"] for w in result["warnings"])

    summary = result["summary"]
    assert summary["billType"] == "fund"
    assert summary["merchantAccount"] == "20889808679602250156"
    assert summary["periodStart"] == "2026-11-01"
    assert summary["periodEnd"] == "2026-11-30"
    assert summary["订单总金额"] == Decimal("608.00")
    assert summary["退款总金额"] == Decimal("603.00")
    assert summary["手续费总金额"] == Decimal("3.65")
    assert summary["净结算合计"] == Decimal("1.35")

    rows = _by_key(result)
    assert "success:2026111822001455691454489098" in rows
    assert rows["success:2026111822001455691454489098"]["fee"] == Decimal("3.59")
    assert rows["success:2026111822001455691454489098"]["settled_amount"] == Decimal("594.41")
    assert "refund:2026111922001455691459783864:SB261119161644A46ACAR1" in rows
    assert "refund:2026111822001455691454489098:SB261118185354265DC8R1" in rows


def test_parse_fund_statement_skips_withdrawal_and_blocks_non_sales():
    csv_text = "\r\n".join([
        "#支付宝账务明细查询",
        "#账号：[20889418834957640156]",
        "#起始日期：[2026年09月01日 00:00:00]   终止日期：[2026年10月01日 00:00:00]",
        "账务流水号,业务流水号,商户订单号,商品名称,发生时间,对方账号,收入金额（+元）,支出金额（-元）,账户余额（元）,交易渠道,业务类型,备注",
        "1001,202609170001,M001,收钱码收款,2026-09-17 11:59:23,**玉,380.00,0.00,4124.92,支付宝,在线支付,",
        "1002,,W001,提现到银行卡,2026-09-18 10:00:00,对公户,0.00,-200.00,3924.92,支付宝,提现,",
        "1003,,T001,转入备用金,2026-09-19 10:00:00,张三,100.00,0.00,4024.92,支付宝,转账,",
        "1004,,C001,账户充值,2026-09-20 10:00:00,对公户,500.00,0.00,4524.92,支付宝,充值,",
        "1005,202609210002,P002,采购办公用品,2026-09-21 10:00:00,某供应商,0.00,-50.00,4474.92,支付宝,在线支付,",
        "1006,202608319999,M000,跨月服务费,2026-09-01 01:00:00,支付宝,0.00,-1.20,4473.72,支付宝,收费,服务费",
    ])
    result = _parse(csv_text)

    assert result["total"] == 2
    assert result["errors"] == []
    assert any("提现" in w["reason"] and "200.00" in w["reason"] for w in result["warnings"])

    review = result["review_items"]
    assert len(review) == 3
    by_type = {(r["business_type"], r["flow_direction"]): r for r in review}
    assert by_type[("转账", "inflow")]["signed_amount"] == Decimal("100.00")
    assert by_type[("充值", "inflow")]["signed_amount"] == Decimal("500.00")
    assert by_type[("在线支付", "outflow")]["signed_amount"] == Decimal("-50.00")
    assert all(r["dedupFingerprint"].startswith("fund_review:") for r in review)

    fee_rows = [row for row in result["valid"] if row["status"] == "FEE"]
    assert len(fee_rows) == 1
    assert fee_rows[0]["fee"] == Decimal("1.20")
    assert fee_rows[0]["received_amount"] == Decimal("0.00")
    assert result["summary"]["手续费总金额"] == Decimal("1.20")
    assert result["summary"]["订单总金额"] == Decimal("380.00")


def test_parse_fund_statement_supports_taobao_software_service_fee_transfer():
    # 用户 2026-01 真实样本：所有转账（含淘宝基础软件服务费返还）统一进入待确认项，不盲猜自动入账
    real_csv = "\r\n".join([
        "#支付宝账务明细查询",
        "#账号：[20889418834957640156]",
        "#起始日期：[2026年01月01日 00:00:00]   终止日期：[2026年02月01日 00:00:00]",
        "#-----------------------------------------账务明细列表----------------------------------------",
        "账务流水号,业务流水号,商户订单号,商品名称,发生时间,对方账号,收入金额（+元）,支出金额（-元）,账户余额（元）,交易渠道,业务类型,备注",
        "1570773721794980361\t,20260131020070011510360047247881\t,HJCAEB==500000069000002031==6245005692030221\t,\t,2026-01-31 07:33:52,浙江淘宝商业科技有限公司(rjfwf@service.aliyun.com)\t,20.17,0.00,3744.91,支付宝,转账,代扣款（扣款用途：基础软件服务费（返还），付款方：浙江淘宝商业科技有限公司，Email：rjfwf@service.aliyun.com）\t",
        "#-----------------------------------------账务明细列表结束------------------------------------",
        "#支出合计：0笔，共0.00元",
        "#收入合计：1笔，共20.17元",
        "#导出时间：[2026年02月01日 08:33:58]",
    ])
    res = _parse(real_csv)
    assert res["total"] == 0
    assert res["errors"] == []
    assert len(res["review_items"]) == 1
    item = res["review_items"][0]
    assert item["business_type"] == "转账"
    assert item["flow_direction"] == "inflow"
    assert item["signed_amount"] == Decimal("20.17")
    assert item["dedupFingerprint"] == "fund_review:1570773721794980361"
    assert res["summary"]["periodStart"] == "2026-01-01"
    assert res["summary"]["periodEnd"] == "2026-01-31"
