# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""客户来源追踪（首次 UTM 静默采集 + 引导页自报来源）端到端测试。"""
from __future__ import annotations

import asyncio


def test_first_touch_utm_persisted_and_never_overwritten(client):
    from services import account_service

    phone = "13900019901"
    user1, _, is_new1 = asyncio.run(
        account_service.get_or_create_user_by_phone(
            phone,
            utm_source="github_readme",
            utm_medium="referral",
            utm_campaign="oss_launch",
        )
    )
    assert is_new1 is True
    assert user1["utm_source"] == "github_readme"
    assert user1["utm_medium"] == "referral"
    assert user1["utm_campaign"] == "oss_launch"
    assert user1["acquisition_source"] == ""

    # 再次登录即使带了不同的 utm_source，也不得覆盖首次来源
    user2, _, is_new2 = asyncio.run(
        account_service.get_or_create_user_by_phone(
            phone,
            utm_source="wechat_mp",
            utm_medium="article",
            utm_campaign="later",
        )
    )
    assert is_new2 is False
    assert user2["user_id"] == user1["user_id"]
    assert user2["utm_source"] == "github_readme"
    assert user2["utm_medium"] == "referral"
    assert user2["utm_campaign"] == "oss_launch"


def test_phone_login_captures_utm_notifies_wecom_and_profile_updates_acquisition_source(
    client, monkeypatch
):
    from routers import auth as auth_router
    from services import wecom_webhook_service

    async def fake_check_verify_code(phone: str, code: str, biz_id: str | None = None):
        return True

    monkeypatch.setattr(auth_router, "check_verify_code", fake_check_verify_code)
    captured_notifications: list[dict] = []

    async def fake_notify_new_signup(**kwargs):
        captured_notifications.append(kwargs)

    monkeypatch.setattr(wecom_webhook_service, "notify_new_signup", fake_notify_new_signup)

    phone = "13900019902"
    login_resp = client.post(
        "/api/auth/phone/login",
        json={
            "phone": phone,
            "code": "123456",
            "biz_id": "biz-utm",
            "utm_source": "github_release",
            "utm_medium": "oss",
            "utm_campaign": "v1",
        },
    )
    assert login_resp.status_code == 200, login_resp.text
    token = login_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    assert len(captured_notifications) == 1
    assert captured_notifications[0]["source"] == "手机验证码登录"
    assert captured_notifications[0]["utm_source"] == "github_release"
    assert captured_notifications[0]["utm_medium"] == "oss"
    assert captured_notifications[0]["utm_campaign"] == "v1"

    me_before = client.get("/api/auth/me", headers=headers)
    assert me_before.status_code == 200, me_before.text
    assert me_before.json()["utm_source"] == "github_release"
    assert me_before.json()["acquisition_source"] == ""

    # 引导页可跳过单选提交自报来源
    prof_resp = client.post(
        "/api/auth/profile",
        headers=headers,
        json={"acquisition_source": "github"},
    )
    assert prof_resp.status_code == 200, prof_resp.text
    assert prof_resp.json()["acquisition_source"] == "github"

    me_after = client.get("/api/auth/me", headers=headers)
    assert me_after.status_code == 200, me_after.text
    assert me_after.json()["utm_source"] == "github_release"
    assert me_after.json()["acquisition_source"] == "github"


def test_onboarding_events_endpoint_records_funnel_clicks_and_rejects_unknown(client):
    login_resp = client.post(
        "/api/auth/phone/login",
        json={"phone": "13800000000", "code": "123456", "biz_id": "dev"},
    )
    assert login_resp.status_code == 200, login_resp.text
    headers = {"Authorization": f"Bearer {login_resp.json()['access_token']}"}

    for ev in (
        "welcome_demo_click",
        "welcome_create_click",
        "welcome_wechat_click",
        "welcome_dismiss",
        "demo_bar_wechat_click",
    ):
        resp = client.post(
            "/api/setup/events",
            headers=headers,
            json={"event": ev, "source": "welcome_modal"},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"ok": True}

    bad = client.post(
        "/api/setup/events",
        headers=headers,
        json={"event": "unknown_event", "source": "test"},
    )
    assert bad.status_code == 422
