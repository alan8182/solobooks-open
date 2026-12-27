# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""企业微信群机器人推送：门禁、文案组装与三类事件挂点的回归。

防的对象：
- 本地 backend/.env 配了真实 webhook 时测试静默外发（conftest 硬置空 + 这里只经
  monkeypatch 注入假 URL）；
- 推送失败/errcode 非 0 影响注册、下单、支付回调主流程；
- 老用户登录/MCP 工具误触发「新用户注册」推送；
- 网关重推同一支付通知导致重复推送（CAS 幂等）。
"""
from __future__ import annotations

import httpx
import pytest

import config
from services import wecom_webhook_service
from tests.test_billing_orders import (  # noqa: F401 — alipay_keys 夹具需在本模块可见
    _create_order,
    _post_notify,
    _signed_notify_body,
    alipay_keys,
)

_WEBHOOK_URL = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=test-key"


class _FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code

    def json(self) -> dict:
        return self._payload


class _FakeAsyncClient:
    """仿 test_wechat_pay_client 的假 httpx 客户端：记录外发 (url, json)。"""

    sent: list[tuple[str, dict]] = []
    error: Exception | None = None
    payload: dict = {"errcode": 0, "errmsg": "ok"}

    def __init__(self, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, json=None):
        if _FakeAsyncClient.error is not None:
            raise _FakeAsyncClient.error
        _FakeAsyncClient.sent.append((url, json))
        return _FakeResponse(_FakeAsyncClient.payload)


@pytest.fixture
def wecom_http(monkeypatch):
    """注入假 webhook URL 与假 httpx 客户端，返回记录器。"""
    _FakeAsyncClient.sent = []
    _FakeAsyncClient.error = None
    _FakeAsyncClient.payload = {"errcode": 0, "errmsg": "ok"}
    monkeypatch.setattr(config, "WECOM_WEBHOOK_URL", _WEBHOOK_URL)
    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    return _FakeAsyncClient


# ---------------------------------------------------------------------------
# 门禁与外发行为
# ---------------------------------------------------------------------------


async def test_disabled_webhook_skips_http(monkeypatch):
    """未配置 WECOM_WEBHOOK_URL 时推送整体静默，连 HTTP 客户端都不创建。"""
    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    _FakeAsyncClient.sent = []

    await wecom_webhook_service.notify_new_signup(user_id="u_1", source="小程序登录")
    await wecom_webhook_service.notify_order_paid(
        order_no="SB1", amount="598.00", subject="", plan_code="standard",
        order_type="plan", channel="alipay", user_label="u_1",
    )

    assert _FakeAsyncClient.sent == []


async def test_signup_payload_masks_phone_and_includes_source(wecom_http):
    await wecom_webhook_service.notify_new_signup(
        user_id="u_1",
        phone="13812345678",
        nickname="张三",
        company={"company_id": "c_1", "name": "张三的演示账套"},
        source="手机验证码登录",
    )
    assert len(wecom_http.sent) == 1
    url, body = wecom_http.sent[0]
    assert url == _WEBHOOK_URL
    assert body["msgtype"] == "markdown"
    content = body["markdown"]["content"]
    # 手机号必须打码，绝不外发全号
    assert "138****5678" in content
    assert "13812345678" not in content
    assert "注册方式：手机验证码登录" in content
    assert "获客来源：自然访问" in content
    assert "账套：张三的演示账套" in content
    assert "user_id：u_1" in content


async def test_wecom_notifications_include_attribution_source(wecom_http, monkeypatch):
    # 1. 新用户注册：含完整 UTM 三元组
    await wecom_webhook_service.notify_new_signup(
        user_id="u_utm",
        phone="13812345678",
        nickname="李四",
        company={"company_id": "c_utm", "name": "李四的演示账套"},
        source="手机验证码登录",
        utm_source="wechat_mp",
        utm_medium="article",
        utm_campaign="24-tax-compliance",
    )
    signup_content = wecom_http.sent[-1][1]["markdown"]["content"]
    assert "注册方式：手机验证码登录" in signup_content
    assert "获客来源：wechat_mp / article / 24-tax-compliance" in signup_content

    # 2. 新订单（待支付）：自动查库携带 UTM + 自报来源中文映射
    async def fake_profile(_user_id: str):
        return (
            "138****5678",
            wecom_webhook_service.format_attribution_label(
                utm_source="wechat_mp",
                utm_campaign="24-tax-compliance",
                acquisition_source="wechat_mp",
            ),
        )

    monkeypatch.setattr(wecom_webhook_service, "_lookup_user_profile", fake_profile)
    await wecom_webhook_service.notify_order_created(
        user_id="u_utm",
        order_no="SB20260009",
        subject="云端标准版（年付）",
        amount="598.00",
        channel="wechat",
    )
    created_content = wecom_http.sent[-1][1]["markdown"]["content"]
    assert "获客来源：wechat_mp / 24-tax-compliance（自报：公众号（梭罗账本））" in created_content

    # 3. 收款到账：透传来源，缺省回退「自然访问」
    await wecom_webhook_service.notify_order_paid(
        order_no="SB20260009",
        amount="598.00",
        subject="云端标准版（年付）",
        plan_code="standard",
        order_type="plan",
        channel="wechat",
        user_label="138****5678",
        attribution="自报：GitHub",
    )
    paid_content = wecom_http.sent[-1][1]["markdown"]["content"]
    assert "获客来源：自报：GitHub" in paid_content

    await wecom_webhook_service.notify_order_paid(
        order_no="SB20260010",
        amount="598.00",
        subject="云端标准版（年付）",
        plan_code="standard",
        order_type="plan",
        channel="alipay",
        user_label="139****0000",
    )
    paid_fallback = wecom_http.sent[-1][1]["markdown"]["content"]
    assert "获客来源：自然访问" in paid_fallback


async def test_order_paid_payload_formats_amount_and_falls_back_to_plan_name(wecom_http):
    await wecom_webhook_service.notify_order_paid(
        order_no="SB20260001",
        amount="598",
        subject="",  # subject 缺失时回退套餐目录名
        plan_code="standard",
        order_type="plan",
        channel="alipay",
        user_label="138****5678",
    )
    assert len(wecom_http.sent) == 1
    content = wecom_http.sent[0][1]["markdown"]["content"]
    assert "¥598.00" in content
    assert "云端标准版" in content
    assert "渠道：支付宝" in content
    assert "订单号：SB20260001" in content


async def test_http_failure_never_raises(wecom_http):
    """网络失败只记日志，绝不向调用方抛错（注册/下单/支付主流程不可被拖垮）。"""
    wecom_http.error = httpx.ConnectError("boom")
    await wecom_webhook_service.notify_new_signup(user_id="u_1", source="小程序登录")
    await wecom_webhook_service.notify_order_paid(
        order_no="SB1", amount="598.00", subject="s", plan_code="standard",
        order_type="plan", channel="alipay", user_label="u_1",
    )


async def test_nonzero_errcode_never_raises(wecom_http):
    """errcode 非 0：请求已发出，但只记 warning 不向调用方抛错。"""
    wecom_http.payload = {"errcode": 93000, "errmsg": "invalid webhook url"}
    await wecom_webhook_service.notify_order_paid(
        order_no="SB1", amount="598.00", subject="s", plan_code="standard",
        order_type="plan", channel="alipay", user_label="u_1",
    )
    assert len(wecom_http.sent) == 1


# ---------------------------------------------------------------------------
# 注册挂点回归：仅新用户触发
# ---------------------------------------------------------------------------


async def test_prepare_signup_company_notifies_only_for_new_user(monkeypatch):
    import routers.auth as auth_router

    calls: list[dict] = []

    async def fake_notify(**kwargs):
        calls.append(kwargs)

    async def fake_create_demo(user_id):
        return {"companyId": "c_demo"}

    async def fake_get_company(company_id):
        return {"company_id": "c_demo", "name": "演示账套"}

    async def fake_set_current(user_id, company_id):
        return None

    async def fake_create_company(user_id, name):
        return {"company_id": "c_new", "name": name}

    monkeypatch.setattr(wecom_webhook_service, "notify_new_signup", fake_notify)
    monkeypatch.setattr(auth_router.demo_book_service, "create_demo_company", fake_create_demo)
    monkeypatch.setattr(auth_router, "get_company", fake_get_company)
    monkeypatch.setattr(auth_router, "set_user_current_company", fake_set_current)
    monkeypatch.setattr(auth_router, "create_company", fake_create_company)

    user = {"user_id": "u_1", "phone": "13812345678", "nickname": "张三"}
    company = await auth_router._prepare_signup_company(user, None, True, source="小程序登录")
    assert company["company_id"] == "c_demo"
    assert len(calls) == 1
    assert calls[0]["user_id"] == "u_1"
    assert calls[0]["source"] == "小程序登录"
    assert calls[0]["company"]["name"] == "演示账套"

    # 老用户（is_new=False）回退建账套也不推送——防 MCP/老用户误触发
    calls.clear()
    old_user = {"user_id": "u_2", "phone": "", "nickname": ""}
    company2 = await auth_router._prepare_signup_company(old_user, None, False, source="小程序登录")
    assert company2["company_id"] == "c_new"
    assert calls == []


# ---------------------------------------------------------------------------
# 支付链路集成回归：下单推「待支付」，回调推「收款」，重推不重复
# ---------------------------------------------------------------------------


def test_alipay_order_and_notify_trigger_wecom_exactly_once(
    client, auth_headers, alipay_keys, monkeypatch
):
    from services import billing_service

    events: list[tuple[str, dict]] = []

    async def fake_created(**kwargs):
        events.append(("created", kwargs))

    async def fake_paid(**kwargs):
        events.append(("paid", kwargs))

    monkeypatch.setattr(wecom_webhook_service, "notify_order_created", fake_created)
    monkeypatch.setattr(wecom_webhook_service, "notify_order_paid", fake_paid)

    order = _create_order(client, auth_headers)
    assert [name for name, _ in events] == ["created"]
    created_kwargs = events[0][1]
    assert created_kwargs["order_no"] == order["orderNo"]
    assert created_kwargs["amount"] == order["amount"]
    assert created_kwargs["channel"] == "alipay"

    resp = _post_notify(client, _signed_notify_body(order["orderNo"], order["amount"]))
    assert resp.status_code == 200
    assert "success" in resp.text
    assert [name for name, _ in events] == ["created", "paid"]
    paid_kwargs = events[1][1]
    assert paid_kwargs["order_no"] == order["orderNo"]
    assert paid_kwargs["subject"] == "云端标准版（年付）"

    # 网关重推同一通知：CAS 幂等，不产生第二条推送
    resp2 = _post_notify(client, _signed_notify_body(order["orderNo"], order["amount"]))
    assert resp2.status_code == 200
    assert [name for name, _ in events] == ["created", "paid"]
