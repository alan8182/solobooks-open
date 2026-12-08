# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""平台账单统一入口：自动识别支付宝、逐笔导入与已导入记录聚合。"""
from __future__ import annotations

from decimal import Decimal

_HEADER = (
    "支付宝交易号,商户订单号,业务类型,商品名称,创建时间,完成时间,门店编号,门店名称,"
    "操作员,终端号,对方账户,订单金额（元）,商家实收（元）,支付宝红包（元）,集分宝（元）,"
    "支付宝优惠（元）,商家优惠（元）,券核销金额（元）,券名称,商家红包消费金额（元）,"
    "卡消费金额（元）,退款批次号/请求号,服务费（元）,分润（元）,备注"
)


def _row(*cells: str) -> str:
    return ",".join(cells)


def _alipay_csv(trade_no: str, refund_ref: str) -> str:
    return "\r\n".join([
        "#支付宝业务明细查询",
        "#账号：[20889808679602250156]",
        "#起始日期：[2026年11月19日 00:00:00]   终止日期：[2026年11月20日 00:00:00]",
        _HEADER,
        _row(
            trade_no, "SB261119161644A46ACA", "交易",
            "AI 点数充值 50000 点", "2026-11-19 16:16:50", "2026-11-19 16:17:01",
            "", "", "", "", "**飞(151******61)", "5.00", "5.00", "0.00", "0.00", "0.58",
            "0.00", "0.00", "活动", "0.00", "0.00", "", "-0.03", "0.00", "",
        ),
        _row(
            trade_no, "SB261119161644A46ACA", "退款",
            "AI 点数充值 50000 点", "2026-11-19 16:16:50", "2026-11-19 16:18:25",
            "", "", "", "", "**飞(151******61)", "-5.00", "-5.00", "0.00", "0.00", "-0.58",
            "0.00", "0.00", "活动", "0.00", "0.00", refund_ref, "0.00", "0.00", "",
        ),
        "#交易合计：1笔，商家实收共5.00元，商家优惠共0.00元",
        "#退款合计：1笔，商家实收退款共-5.00元，商家优惠退款共0.00元",
    ])


_ALIPAY_CSV = _alipay_csv("2026111922001455691459783864", "SB261119161644A46ACAR1")

_WECHAT_CSV = "\n".join([
    "交易时间,微信订单号,商户订单号,交易状态,商品名称,订单金额,应结订单金额,退款金额,费率,手续费",
    "`2026-09-06 10:00:00,`4200003125202609060001,`m-0001,`SUCCESS,`积分充值,`5.00,`5.00,`0.00,`0.90%,`0.05",
    "总交易单数,1,应结订单总金额,5.00,退款总金额,0.00,手续费总金额,0.05",
])


def _import_alipay(client, auth_headers, content: str = _ALIPAY_CSV):
    res = client.post(
        "/api/platform-bill/parse",
        files={"file": ("支付宝11月19日业务明细.csv", content.encode("gbk"), "text/csv")},
        headers=auth_headers,
    )
    assert res.status_code == 200, res.text
    parsed = res.json()
    assert parsed["platform"] == "alipay"
    assert len(parsed["valid"]) == 2
    return parsed


def test_parse_detects_alipay_from_gbk_content(client, auth_headers):
    parsed = _import_alipay(client, auth_headers)
    assert parsed["summary"]["periodStart"] == "2026-11-19"
    # 这份夹具只有一收一退：实收净额 0，服务费 0.03，净结算 -0.03
    assert Decimal(str(parsed["summary"]["净结算合计"])) == Decimal("-0.03")


def test_parse_detects_wechat_from_utf8_content(client, auth_headers):
    res = client.post(
        "/api/platform-bill/parse",
        files={"file": ("微信账单.csv", _WECHAT_CSV.encode("utf-8-sig"), "text/csv")},
        headers=auth_headers,
    )
    assert res.status_code == 200, res.text
    assert res.json()["platform"] == "wechat"


def test_detail_import_and_records_group_by_trade_no(client, auth_headers):
    parsed = _import_alipay(client, auth_headers)

    res = client.post("/api/platform-bill/import", json={
        "platform": "alipay",
        "importMode": "detail",
        "rows": parsed["valid"],
    }, headers=auth_headers)
    assert res.status_code == 200, res.text
    assert res.json()["imported"] == 2

    res = client.get(
        "/api/platform-bill/records",
        params={"month": "2026-11", "platform": "alipay"},
        headers=auth_headers,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["summary"]["total"] == 1
    item = body["items"][0]
    assert item["orderNo"] == "2026111922001455691459783864"
    assert item["status"] == "REFUND"
    assert Decimal(str(item["orderAmount"])) == Decimal("0.00")
    assert Decimal(str(item["fee"])) == Decimal("0.03")
    assert Decimal(str(item["settledAmount"])) == Decimal("-0.03")

    # 不传 platform 时合并展示，并带平台标记
    merged = client.get(
        "/api/platform-bill/records",
        params={"month": "2026-11"},
        headers=auth_headers,
    ).json()
    assert merged["items"][0]["platform"] == "alipay"


def test_reimport_same_rows_is_idempotent(client, auth_headers):
    parsed = _import_alipay(
        client, auth_headers,
        _alipay_csv("2026111922001455691459900001", "SB261119161644A46AR99"),
    )
    payload = {"platform": "alipay", "importMode": "detail", "rows": parsed["valid"]}
    first = client.post("/api/platform-bill/import", json=payload, headers=auth_headers).json()
    second = client.post("/api/platform-bill/import", json=payload, headers=auth_headers).json()

    assert first["imported"] == 2
    assert second["imported"] == 0
    assert second["ignored_duplicates"] == 2


def test_unknown_platform_is_rejected(client, auth_headers):
    res = client.post("/api/platform-bill/import", json={
        "platform": "paypal",
        "importMode": "summary",
        "summary": {},
    }, headers=auth_headers)
    assert res.status_code == 422


def test_fund_statement_detail_import_and_cross_format_dedup(client, auth_headers):
    trade_no = "2026111922001455691459900002"
    refund_ref = "SB261119161644A46AR02"
    fund_csv = "\r\n".join([
        "#支付宝账务明细查询",
        "#账号：[20889808679602250156]",
        "#起始日期：[2026年11月01日 00:00:00]   终止日期：[2026年12月01日 00:00:00]",
        "账务流水号,业务流水号,商户订单号,商品名称,发生时间,对方账号,收入金额（+元）,支出金额（-元）,账户余额（元）,交易渠道,业务类型,备注",
        f"1570834125184855692\t,{trade_no}\t,SB261119161644A46ACA\t,AI 点数充值 50000 点\t,2026-11-19 16:17:01,**飞\t,5.00,0.00,599.41,支付宝,在线支付,\t",
        f"1570833116235250692\t,{trade_no}\t,SB261119161644A46ACA\t,AI 点数充值 50000 点\t,2026-11-19 16:17:03,支付宝\t,0.00,-0.03,599.38,支付宝,收费,服务费",
        f"1570833946139155692\t,{trade_no}\t,{refund_ref}\t,AI 点数充值 50000 点\t,2026-11-19 16:18:25,**飞\t,0.00,-5.00,594.38,支付宝,交易退款,测试退款",
        "1570833999999999992\t,2026103122001455691400000002\t,SB261031000000AAAAAB\t,跨月服务费\t,2026-11-01 00:10:00,支付宝\t,0.00,-0.10,594.28,支付宝,收费,补扣服务费",
    ])
    res = client.post(
        "/api/platform-bill/parse",
        files={"file": ("支付宝账务明细.csv", fund_csv.encode("gbk"), "text/csv")},
        headers=auth_headers,
    )
    assert res.status_code == 200, res.text
    parsed = res.json()
    assert parsed["platform"] == "alipay"
    assert len(parsed["valid"]) == 3
    assert Decimal(str(parsed["summary"]["净结算合计"])) == Decimal("-0.13")

    imp = client.post("/api/platform-bill/import", json={
        "platform": "alipay",
        "importMode": "detail",
        "rows": parsed["valid"],
    }, headers=auth_headers)
    assert imp.status_code == 200, imp.text
    assert imp.json()["imported"] == 3

    # 重复导入资金账单（含孤立 FEE 行）必须全部判重跳过
    imp_again = client.post("/api/platform-bill/import", json={
        "platform": "alipay",
        "importMode": "detail",
        "rows": parsed["valid"],
    }, headers=auth_headers)
    assert imp_again.status_code == 200
    assert imp_again.json()["imported"] == 0
    assert imp_again.json()["ignored_duplicates"] == 3

    # 跨格式防重：再传同笔交易的「交易账单（业务明细.csv）」，预览即识别为系统已存在
    trade_parsed = _import_alipay(client, auth_headers, _alipay_csv(trade_no, refund_ref))
    assert all(row["is_duplicate"] is True for row in trade_parsed["valid"])


def test_fund_statement_summary_import_balanced_voucher(client, auth_headers):
    # 使用未入过明细的 10 月账期，避免命中同模块 11 月明细测试的「先明细后汇总」守卫
    fund_csv = "\r\n".join([
        "#支付宝账务明细查询",
        "#账号：[20889808679602250156]",
        "#起始日期：[2026年10月01日 00:00:00]   终止日期：[2026年11月01日 00:00:00]",
        "账务流水号,业务流水号,商户订单号,商品名称,发生时间,对方账号,收入金额（+元）,支出金额（-元）,账户余额（元）,交易渠道,业务类型,备注",
        "349850050878221\t,\t,\t,\t,2026-10-10 21:33:38,****y\t,0.00,0.00,0.00,支付宝,账户开户,\t",
        "1570833788121855691\t,2026101822001455691454489098\t,SB261018185354265DC8\t,云端标准版（年付）\t,2026-10-18 18:54:18,**飞\t,598.00,0.00,598.00,支付宝,在线支付,\t",
        "1570831941463556690\t,2026101822001455691454489098\t,SB261018185354265DC8\t,云端标准版（年付）\t,2026-10-18 18:54:19,支付宝\t,0.00,-3.59,594.41,支付宝,收费,服务费",
        "1570834125184855691\t,2026101922001455691459783864\t,SB261019161644A46ACA\t,AI 点数充值 50000 点\t,2026-10-19 16:17:01,**飞\t,5.00,0.00,599.41,支付宝,在线支付,\t",
        "1570833116235250690\t,2026101922001455691459783864\t,SB261019161644A46ACA\t,AI 点数充值 50000 点\t,2026-10-19 16:17:03,支付宝\t,0.00,-0.03,599.38,支付宝,收费,服务费",
        "1570833946139155690\t,2026101922001455691459783864\t,SB261019161644A46ACAR1\t,AI 点数充值 50000 点\t,2026-10-19 16:18:25,**飞\t,0.00,-5.00,594.38,支付宝,交易退款,测试退款",
        "1570834145048255691\t,2026101922001455691459860507\t,SB261019193636C36662\t,AI 点数充值 50000 点\t,2026-10-19 19:37:04,**飞\t,5.00,0.00,599.38,支付宝,在线支付,\t",
        "1570834959044945690\t,2026101922001455691459860507\t,SB261019193636C36662\t,AI 点数充值 50000 点\t,2026-10-19 19:37:05,支付宝\t,0.00,-0.03,599.35,支付宝,收费,服务费",
        "1570834330553055690\t,2026101822001455691454489098\t,SB261018185354265DC8R1\t,云端标准版（年付）\t,2026-10-20 12:36:46,**飞\t,0.00,-598.00,1.35,支付宝,交易退款,退款",
        "#支出合计：5笔，共-606.65元",
        "#收入合计：4笔，共608.00元",
    ])
    parsed = client.post(
        "/api/platform-bill/parse",
        files={"file": ("支付宝账务明细.csv", fund_csv.encode("gbk"), "text/csv")},
        headers=auth_headers,
    ).json()
    assert Decimal(str(parsed["summary"]["净结算合计"])) == Decimal("1.35")

    imp = client.post("/api/platform-bill/import", json={
        "platform": "alipay",
        "importMode": "summary",
        "summary": parsed["summary"],
    }, headers=auth_headers)
    assert imp.status_code == 200, imp.text
    assert imp.json()["imported"] == 1

    entries = client.get("/api/record/entries", headers=auth_headers).json()["entries"]
    summary_entry = next(
        e for e in entries
        if e.get("is_monthly_summary") and e.get("billPeriodStart") == "2026-10-01"
    )
    debits = {line["accountCode"]: Decimal(str(line["amount"])) for line in summary_entry["voucherLines"]["debit"]}
    credits = {line["accountCode"]: Decimal(str(line["amount"])) for line in summary_entry["voucherLines"]["credit"]}
    assert debits["1012002"] == Decimal("1.35")
    assert debits["5603002"] == Decimal("3.65")
    assert credits["5001"] == Decimal("4.95")
    assert credits["2221026"] == Decimal("0.05")
    assert sum(debits.values()) == sum(credits.values())


def test_fund_statement_review_suggest_and_confirm_flow(client, auth_headers, monkeypatch):
    from services import alipay_bill_service

    captured_messages = []

    def fake_llm(system_prompt, user_message, *, fallback, **kwargs):
        captured_messages.append(user_message)
        if "这是客户转账买货" in user_message:
            return {
                "action": "record",
                "entryMode": "normal",
                "direction": "income",
                "category": "主营业务收入",
                "accountCode": "5001",
                "accountName": "主营业务收入",
                "title": "客户支付宝转账货款",
                "confidence": 0.94,
                "reason": "按用户补充说明确认为客户购买商品转账收入",
            }
        return fallback

    monkeypatch.setattr(alipay_bill_service, "safe_chat_text_json", fake_llm)

    jan_csv = "\r\n".join([
        "#支付宝账务明细查询",
        "#账号：[20889418834957640156]",
        "#起始日期：[2026年01月01日 00:00:00]   终止日期：[2026年02月01日 00:00:00]",
        "账务流水号,业务流水号,商户订单号,商品名称,发生时间,对方账号,收入金额（+元）,支出金额（-元）,账户余额（元）,交易渠道,业务类型,备注",
        "1570773721794980361\t,20260131020070011510360047247881\t,HJCAEB==500000069000002031==6245005692030221\t,\t,2026-01-31 07:33:52,浙江淘宝商业科技有限公司(rjfwf@service.aliyun.com)\t,20.17,0.00,3744.91,支付宝,转账,代扣款（扣款用途：基础软件服务费（返还），付款方：浙江淘宝商业科技有限公司，Email：rjfwf@service.aliyun.com）\t",
        "1570773721794980362\t,20260120020070011510360047247882\t,M20260120\t,\t,2026-01-20 10:00:00,李四\t,101.00,0.00,3724.74,支付宝,转账,货款\t",
    ])
    parse_res = client.post(
        "/api/platform-bill/parse",
        files={"file": ("202601账务明细.csv", jan_csv.encode("gbk"), "text/csv")},
        headers=auth_headers,
    )
    assert parse_res.status_code == 200, parse_res.text
    parsed = parse_res.json()
    assert parsed["total"] == 0
    assert parsed["errors"] == []
    assert len(parsed["review_items"]) == 2

    # 1) Step 1 仅暂存待确认资金动账到第二步，再从持久化列表读取
    stage_res = client.post("/api/platform-bill/import", json={
        "platform": "alipay",
        "importMode": "summary",
        "summary": parsed["summary"],
        "reviewItems": parsed["review_items"],
    }, headers=auth_headers)
    assert stage_res.status_code == 200, stage_res.text
    assert stage_res.json()["imported"] == 0
    assert stage_res.json()["staged_review"] == 2

    # 重复暂存幂等跳过
    stage_again = client.post("/api/platform-bill/import", json={
        "platform": "alipay",
        "importMode": "summary",
        "summary": parsed["summary"],
        "reviewItems": parsed["review_items"],
    }, headers=auth_headers)
    assert stage_again.status_code == 200
    assert stage_again.json()["staged_review"] == 0
    assert stage_again.json()["ignored_review_duplicates"] == 2

    staged_list = client.get(
        "/api/platform-bill/review-items",
        params={"month": "2026-01"},
        headers=auth_headers,
    ).json()["items"]
    assert len(staged_list) == 2
    assert all(item["status"] == "pending" for item in staged_list)

    # 2) Step 2 按钮触发 AI 识别，并将建议与用户补充说明持久化回暂存表
    suggest_res = client.post("/api/platform-bill/suggest-review", json={
        "platform": "alipay",
        "items": [
            staged_list[1],
            {**staged_list[0], "user_note": "这是客户转账买货"},
        ],
    }, headers=auth_headers)
    assert suggest_res.status_code == 200, suggest_res.text
    suggestions = suggest_res.json()["items"]
    assert len(suggestions) == 2
    assert any("这是客户转账买货" in m for m in captured_messages)

    fee_sug = suggestions[0]
    assert fee_sug["entryMode"] == "expense_offset"
    assert fee_sug["accountCode"] == "5603002"
    assert fee_sug["vatSeparated"] is False
    assert fee_sug["voucherPreview"]["debit"] == [{"accountCode": "1012002", "accountName": "支付宝待结算", "amount": 20.17}]
    assert fee_sug["voucherPreview"]["credit"] == [{"accountCode": "5603002", "accountName": "财务费用-手续费", "amount": 20.17}]

    sale_sug = suggestions[1]
    assert sale_sug["category"] == "主营业务收入"
    assert sale_sug["vatSeparated"] is True
    assert Decimal(str(sale_sug["vatAmount"])) == Decimal("1.00")

    # 刷新重新加载 Step 2 仍保留 AI 建议与 userNote
    reloaded = client.get(
        "/api/platform-bill/review-items",
        params={"month": "2026-01"},
        headers=auth_headers,
    ).json()["items"]
    assert reloaded[0]["userNote"] == "这是客户转账买货"
    assert reloaded[0]["suggestion"]["category"] == "主营业务收入"
    assert reloaded[1]["suggestion"]["accountCode"] == "5603002"

    # 验证跳过与恢复状态持久化
    skip_res = client.patch(
        f"/api/platform-bill/review-items/{reloaded[0]['id']}",
        json={"status": "skipped", "userNote": "这是客户转账买货"},
        headers=auth_headers,
    )
    assert skip_res.status_code == 200
    assert skip_res.json()["item"]["status"] == "skipped"
    restore_res = client.patch(
        f"/api/platform-bill/review-items/{reloaded[0]['id']}",
        json={"status": "pending"},
        headers=auth_headers,
    )
    assert restore_res.status_code == 200
    assert restore_res.json()["item"]["status"] == "pending"

    # 3) 确认两条待确认资金项入账（并验证幂等重复跳过，且默认列表不再返回已确认行）
    confirm_payload = {
        "platform": "alipay",
        "items": [
            {
                **reloaded[1],
                "direction": fee_sug["direction"],
                "category": fee_sug["category"],
                "accountCode": fee_sug["accountCode"],
                "accountName": fee_sug["accountName"],
                "entryMode": fee_sug["entryMode"],
                "title": fee_sug["title"],
            },
            {
                **reloaded[0],
                "direction": sale_sug["direction"],
                "category": sale_sug["category"],
                "accountCode": sale_sug["accountCode"],
                "accountName": sale_sug["accountName"],
                "entryMode": sale_sug["entryMode"],
                "title": sale_sug["title"],
                "user_note": "这是客户转账买货",
            },
        ],
    }
    conf1 = client.post("/api/platform-bill/confirm-review", json=confirm_payload, headers=auth_headers)
    assert conf1.status_code == 200, conf1.text
    assert conf1.json()["imported"] == 2

    conf2 = client.post("/api/platform-bill/confirm-review", json=confirm_payload, headers=auth_headers)
    assert conf2.status_code == 200
    assert conf2.json()["imported"] == 0
    assert conf2.json()["ignored_duplicates"] == 2

    remaining = client.get(
        "/api/platform-bill/review-items",
        params={"month": "2026-01"},
        headers=auth_headers,
    ).json()["items"]
    assert remaining == []

    # 4) 验证同月销售汇总凭证不被已确认的 is_fund_review 凭证阻塞（两者可共存）
    sum_imp = client.post("/api/platform-bill/import", json={
        "platform": "alipay",
        "importMode": "summary",
        "summary": {
            "periodStart": "2026-01-01",
            "periodEnd": "2026-01-31",
            "receivedAmount": "100.00",
            "subsidyAmount": "0.00",
            "feeAmount": "0.60",
            "totalCount": 1,
        },
    }, headers=auth_headers)
    assert sum_imp.status_code == 200, sum_imp.text
    assert sum_imp.json()["imported"] == 1

    # 4) 验证 /api/platform-bill/records 能正常展示已确认的资金动账（status=REVIEW）
    records = client.get("/api/platform-bill/records", params={"month": "2026-01", "platform": "alipay"}, headers=auth_headers).json()
    statuses = {item["status"] for item in records["items"]}
    assert {"REVIEW", "SUMMARY"}.issubset(statuses)
