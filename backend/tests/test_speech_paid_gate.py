# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""语音识别权限与试用额度回归测试：付费会员不限次，试用用户每日限额体验。"""
from __future__ import annotations

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from deps.auth import AuthContext, require_auth
from main import app


def _override_ctx(user_id: str = "u-speech-1"):
    return lambda: AuthContext(user_id=user_id, company_id="c-speech-1")


def _fake_usage_scope(used_today: int):
    class _Result:
        def scalar_one(self):
            return used_today

    class _Session:
        async def execute(self, *_args, **_kwargs):
            return _Result()

    @asynccontextmanager
    async def scope():
        yield _Session()

    return scope


def _post_speech(client: TestClient):
    return client.post(
        "/api/record/speech",
        files={"audio": ("speech.wav", b"RIFF\x00\x00\x00\x00WAVEfmt ", "audio/wav")},
    )


def test_record_speech_blocks_trial_user_after_daily_limit(monkeypatch):
    app.dependency_overrides[require_auth] = _override_ctx()
    monkeypatch.setattr("routers.record._TRIAL_DAILY_SPEECH_LIMIT", 10)
    try:
        with (
            TestClient(app) as client,
            patch("routers.record.is_paid_plan_active", new=AsyncMock(return_value=False)),
            patch("db.session.session_scope", new=_fake_usage_scope(10)),
        ):
            resp = _post_speech(client)
        assert resp.status_code == 403
        assert "每日可免费语音记账 10 次" in resp.json()["detail"]
    finally:
        app.dependency_overrides.pop(require_auth, None)


def test_record_speech_allows_trial_user_within_daily_limit(monkeypatch):
    app.dependency_overrides[require_auth] = _override_ctx()
    monkeypatch.setattr("routers.record._TRIAL_DAILY_SPEECH_LIMIT", 10)
    try:
        with (
            TestClient(app) as client,
            patch("routers.record.is_paid_plan_active", new=AsyncMock(return_value=False)),
            patch("db.session.session_scope", new=_fake_usage_scope(9)),
            patch("routers.record.transcribe_uploaded_audio", return_value="本月收入一万元"),
        ):
            resp = _post_speech(client)
        assert resp.status_code == 200
        assert resp.json()["text"] == "本月收入一万元"
    finally:
        app.dependency_overrides.pop(require_auth, None)


def test_record_speech_blocks_trial_user_when_trial_quota_disabled(monkeypatch):
    app.dependency_overrides[require_auth] = _override_ctx()
    monkeypatch.setattr("routers.record._TRIAL_DAILY_SPEECH_LIMIT", 0)
    try:
        with (
            TestClient(app) as client,
            patch("routers.record.is_paid_plan_active", new=AsyncMock(return_value=False)),
        ):
            resp = _post_speech(client)
        assert resp.status_code == 403
        assert "付费会员专属" in resp.json()["detail"]
    finally:
        app.dependency_overrides.pop(require_auth, None)


def test_record_speech_allows_paid_member(monkeypatch):
    app.dependency_overrides[require_auth] = _override_ctx()
    try:
        with (
            TestClient(app) as client,
            patch("routers.record.is_paid_plan_active", new=AsyncMock(return_value=True)),
            patch("routers.record.transcribe_uploaded_audio", return_value="本月收入一万元"),
        ):
            resp = _post_speech(client)
        assert resp.status_code == 200
        assert resp.json()["text"] == "本月收入一万元"
    finally:
        app.dependency_overrides.pop(require_auth, None)
