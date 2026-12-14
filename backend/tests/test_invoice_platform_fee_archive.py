# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""平台手续费发票归档识别。

收单平台在净额结算前直接坐扣手续费；这类发票只能作为原始凭证归档，
不能再生成费用凭证，否则会与净额到账重复、虚增银行支出。
"""

from services.invoice_service import is_platform_fee_invoice


def test_helipay_invoice_is_archived_even_when_item_is_it_service():
    """合利宝手续费发票品名是「信息系统服务」，必须按销方识别为平台手续费。"""
    assert is_platform_fee_invoice(
        "广州合利宝支付科技有限公司",
        "*生产生活服务*信息系统服务",
        "发票-广州合利宝支付科技有限公司",
    )


def test_huilaimi_and_wechat_platform_fees_are_recognized():
    assert is_platform_fee_invoice("汇来米", "*生产生活服务*信息系统服务", "")
    assert is_platform_fee_invoice("财付通支付科技有限公司", "服务费", "")


def test_normal_tech_service_purchase_is_not_archived():
    """普通 SaaS/技术服务采购不能被当成平台手续费归档。"""
    assert not is_platform_fee_invoice(
        "DeepSeek",
        "*信息技术服务*技术服务费",
        "发票-DeepSeek",
    )
