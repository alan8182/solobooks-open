# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""主动提醒引擎与路由回归测试。"""
from __future__ import annotations

import asyncio
from datetime import date, timedelta

from services import notification_service


class _DummyResponse:
    def __init__(self, payload: dict | None = None):
        self._payload = payload or {"errcode": 0, "errmsg": "ok"}
        self.content = b'{"errcode":0}'

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


def test_preferences_crud_and_ssrf_whitelist(client, auth_headers):
    # 1. 默认偏好（未落库时返回合理默认值）
    r0 = client.get("/api/notifications/preferences", headers=auth_headers)
    assert r0.status_code == 200
    d0 = r0.json()
    assert d0["enabled"] is True
    assert d0["tax_remind_days"] == "7,3,1"
    assert d0["wx_subscribe_credits"] == 0

    # 2. SSRF / 非法 Webhook 必须拦截
    for bad_url in (
        "http://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=123",
        "https://127.0.0.1:8001/internal",
        "https://evil.example.com/webhook",
        "https://qyapi.weixin.qq.com/",
    ):
        bad = client.put(
            "/api/notifications/preferences",
            headers=auth_headers,
            json={"webhook_url": bad_url},
        )
        assert bad.status_code == 400, f"应当拒绝非法地址 {bad_url}"

    # 3. 非法邮箱拦截
    bad_email = client.put(
        "/api/notifications/preferences",
        headers=auth_headers,
        json={"email": "not-an-email"},
    )
    assert bad_email.status_code == 400

    # 4. 合法保存企微群机器人 + 自定义天数归一化
    good = client.put(
        "/api/notifications/preferences",
        headers=auth_headers,
        json={
            "enabled": True,
            "tax_remind_days": "1, 7, 1, 99, 0",
            "remind_pending_actions": True,
            "remind_high_todos": False,
            "webhook_url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=demo-key",
            "email": "boss@solobooks.cn",
        },
    )
    assert good.status_code == 200
    saved = good.json()
    assert saved["webhook_type"] == "wecom"
    assert saved["tax_remind_days"] == "7,1,0"
    assert saved["remind_high_todos"] is False
    assert saved["email"] == "boss@solobooks.cn"


def test_wechat_subscribe_credits_accumulate(client, auth_headers):
    r1 = client.post(
        "/api/notifications/wechat-subscribe",
        headers=auth_headers,
        json={"accepted_count": 2},
    )
    assert r1.status_code == 200
    assert r1.json()["wx_subscribe_credits"] == 2

    r2 = client.post(
        "/api/notifications/wechat-subscribe",
        headers=auth_headers,
        json={"accepted_count": 3},
    )
    assert r2.status_code == 200
    assert r2.json()["wx_subscribe_credits"] == 5


def test_send_test_notification_and_logs(client, auth_headers, monkeypatch):
    posted: list[tuple[str, dict]] = []

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json=None, params=None):
            posted.append((url, json or {}))
            return _DummyResponse()

    monkeypatch.setattr(notification_service.httpx, "AsyncClient", _FakeAsyncClient)

    # 先保存飞书机器人
    feishu_url = "https://open.feishu.cn/open-apis/bot/v2/hook/abc-123"
    put_res = client.put(
        "/api/notifications/preferences",
        headers=auth_headers,
        json={"enabled": True, "webhook_url": feishu_url},
    )
    assert put_res.status_code == 200
    assert put_res.json()["webhook_type"] == "feishu"

    res = client.post("/api/notifications/test", headers=auth_headers)
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    assert len(posted) == 1
    assert posted[0][0] == feishu_url
    assert posted[0][1]["msg_type"] == "text"

    logs = client.get("/api/notifications/logs?limit=10", headers=auth_headers)
    assert logs.status_code == 200
    items = logs.json()["items"]
    assert len(items) >= 1
    assert items[0]["channel"] == "feishu"
    assert items[0]["event_type"] == "test"
    assert items[0]["status"] == "sent"


def test_scheduled_scan_deduplicates_same_day(client, auth_headers, monkeypatch):
    posted: list[str] = []

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json=None, params=None):
            posted.append(url)
            return _DummyResponse()

    monkeypatch.setattr(notification_service.httpx, "AsyncClient", _FakeAsyncClient)

    # 构造 1 条 3 天后到期的未申报征期 + 无待办，验证同日两次扫描幂等去重
    today = date(2026, 12, 6)

    async def _fake_deadlines(company_id: str, *, upcoming_days: int = 45):
        return [
            {
                "id": "dl_vat_q4",
                "taxKind": "vat",
                "taxName": "增值税及附加",
                "period": "2026-Q4",
                "dueDate": (today + timedelta(days=3)).isoformat(),
                "daysLeft": 3,
                "status": "pending",
            }
        ]

    async def _fake_actions(company_id: str, status: str = "pending", limit: int = 20):
        return []

    async def _fake_todos(user_id: str, company_id: str):
        return {"todos": [], "autoResolved": [], "autoResolvedCount": 0}

    monkeypatch.setattr(notification_service.filing_deadline_service, "list_deadlines", _fake_deadlines)
    monkeypatch.setattr(notification_service.agent_actions, "list_actions", _fake_actions)
    monkeypatch.setattr(notification_service.todo_service, "list_todos_bundle", _fake_todos)

    wecom_url = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=scan-demo"
    r = client.put(
        "/api/notifications/preferences",
        headers=auth_headers,
        json={"enabled": True, "tax_remind_days": "7,3,1", "webhook_url": wecom_url},
    )
    assert r.status_code == 200

    first = asyncio.run(notification_service.run_scheduled_scan(today_date=today))
    assert first["sent"] == 1
    assert first["skipped"] == 0
    assert len(posted) == 1

    second = asyncio.run(notification_service.run_scheduled_scan(today_date=today))
    assert second["sent"] == 0
    assert second["skipped"] == 1
    assert len(posted) == 1


def test_test_notification_copy_and_deep_link(client, auth_headers, monkeypatch):
    posted: list[tuple[str, dict]] = []

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json=None, params=None):
            posted.append((url, json or {}))
            return _DummyResponse()

    monkeypatch.setattr(notification_service.httpx, "AsyncClient", _FakeAsyncClient)
    monkeypatch.setattr(notification_service.config, "smtp_enabled", lambda: False)

    # 清空通道后，未配 SMTP 时提示不应再引导配邮箱
    clear_res = client.put(
        "/api/notifications/preferences",
        headers=auth_headers,
        json={"enabled": True, "webhook_url": "", "email": ""},
    )
    assert clear_res.status_code == 200

    empty_res = client.post("/api/notifications/test", headers=auth_headers)
    assert empty_res.status_code == 200
    assert empty_res.json()["ok"] is False
    assert "邮箱" not in empty_res.json()["message"]

    # 配置钉钉机器人发送测试：使用「你」并带 /mine/notifications 直达链接
    ding_url = "https://oapi.dingtalk.com/robot/send?access_token=demo"
    put_res = client.put(
        "/api/notifications/preferences",
        headers=auth_headers,
        json={"enabled": True, "webhook_url": ding_url},
    )
    assert put_res.status_code == 200

    res = client.post("/api/notifications/test", headers=auth_headers)
    assert res.status_code == 200
    assert res.json()["ok"] is True
    assert len(posted) == 1
    md_text = posted[0][1]["markdown"]["text"]
    assert "按你的设置自动推送" in md_text
    assert f"{notification_service.config.APP_PUBLIC_URL}/mine/notifications" in md_text


def test_tax_deadline_precision_and_overdue_throttle(monkeypatch):
    today = date(2026, 12, 6)

    async def _fake_deadlines(company_id: str, *, upcoming_days: int = 45):
        return [
            {
                "id": "dl_due_3",
                "taxName": "增值税",
                "period": "2026-Q4",
                "dueDate": (today + timedelta(days=3)).isoformat(),
                "daysLeft": 3,
                "status": "pending",
            },
            {
                "id": "dl_due_0",
                "taxName": "个人所得税",
                "period": "2026-11",
                "dueDate": today.isoformat(),
                "daysLeft": 0,
                "status": "pending",
            },
            {
                "id": "dl_overdue_1",
                "taxName": "印花税",
                "period": "2026-11",
                "dueDate": (today - timedelta(days=1)).isoformat(),
                "daysLeft": -1,
                "status": "pending",
            },
            {
                "id": "dl_overdue_10",
                "taxName": "历史旧期",
                "period": "2026-09",
                "dueDate": (today - timedelta(days=10)).isoformat(),
                "daysLeft": -10,
                "status": "pending",
            },
        ]

    async def _fake_actions(company_id: str, status: str = "pending", limit: int = 20):
        return []

    async def _fake_todos(user_id: str, company_id: str):
        return {"todos": [], "autoResolved": [], "autoResolvedCount": 0}

    monkeypatch.setattr(notification_service.filing_deadline_service, "list_deadlines", _fake_deadlines)
    monkeypatch.setattr(notification_service.agent_actions, "list_actions", _fake_actions)
    monkeypatch.setattr(notification_service.todo_service, "list_todos_bundle", _fake_todos)

    # 1. 不包含 0 天时，不强推当天；逾期 10 天不刷屏
    alerts_no_day0 = asyncio.run(
        notification_service.collect_company_alerts(
            "u1",
            "c1",
            {"tax_remind_days": "7,3,1"},
            today_date=today,
        )
    )
    titles = [a["title"] for a in alerts_no_day0]
    assert len(titles) == 2
    assert any("剩余 3 天" in t for t in titles)
    assert any("已逾期 1 天" in t for t in titles)
    assert all("今日截止" not in t for t in titles)
    assert all("历史旧期" not in t for t in titles)
    assert all(a["action_url"].endswith("/tax-filing") for a in alerts_no_day0)

    # 2. 包含 0 天时，当天精准展示「今日截止」
    alerts_with_day0 = asyncio.run(
        notification_service.collect_company_alerts(
            "u1",
            "c1",
            {"tax_remind_days": "7,3,1,0"},
            today_date=today,
        )
    )
    assert any("今日截止" in a["title"] for a in alerts_with_day0)


def test_todo_digest_lists_top3_previews_and_filters_done(monkeypatch):
    today = date(2026, 12, 6)

    async def _fake_deadlines(company_id: str, *, upcoming_days: int = 45):
        return []

    async def _fake_actions(company_id: str, status: str = "pending", limit: int = 20):
        return [
            {"id": "a1", "title": "确认餐饮发票入账"},
            {"id": "a2", "title": "确认设计服务收款凭证"},
        ]

    async def _fake_todos(user_id: str, company_id: str):
        return {
            "todos": [
                {"level": "high", "done": False, "dismissed": False, "title": "本月银行流水未认领"},
                {"level": "high", "done": False, "dismissed": False, "title": "个体户经营所得季报即将截止"},
                {"level": "high", "done": True, "dismissed": False, "title": "已完成的高优待办不应出现"},
                {"level": "high", "done": False, "dismissed": True, "title": "已忽略的高优待办不应出现"},
                {"level": "normal", "done": False, "dismissed": False, "title": "普通待办不计入紧急"},
            ],
            "autoResolved": [],
            "autoResolvedCount": 0,
        }

    monkeypatch.setattr(notification_service.filing_deadline_service, "list_deadlines", _fake_deadlines)
    monkeypatch.setattr(notification_service.agent_actions, "list_actions", _fake_actions)
    monkeypatch.setattr(notification_service.todo_service, "list_todos_bundle", _fake_todos)

    alerts = asyncio.run(
        notification_service.collect_company_alerts(
            "u1",
            "c1",
            {"remind_pending_actions": True, "remind_high_todos": True},
            today_date=today,
        )
    )
    assert len(alerts) == 1
    digest = alerts[0]
    assert digest["title"] == "经营待办提醒：2 项待确认草稿、2 项紧急账务待办"
    joined = "\n".join(digest["lines"])
    assert "· 待确认：确认餐饮发票入账" in joined
    assert "· 待确认：确认设计服务收款凭证" in joined
    assert "· 高优待办：本月银行流水未认领" in joined
    assert "个体户经营所得季报即将截止" not in joined  # 第 4 条收进等共 4 项
    assert "已完成的高优待办" not in joined
    assert "已忽略的高优待办" not in joined
    assert "……等共 4 项" in joined
    assert digest["action_url"].endswith("/todos")
