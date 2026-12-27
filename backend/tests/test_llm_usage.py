# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""管理后台 M1：llm_usage 埋点与用量统计接口。

测试直接写 SQLite 播种（确定性时间戳），每个用例结束自清理，
避免共享库上的统计互相污染。
"""
from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from services.token_service import create_access_token

from tests.conftest import TEST_CORE_DB


def _seed_usage(rows: list[tuple]) -> None:
    """rows: (user_id, company_id, scene, model, prompt, completion, created_at)

    先清空整表再播种：本文件的断言是平台级精确总数，任何其他用例留下的
    llm_usage 行（fire-and-forget 埋点跨文件落地）都会污染统计。
    """
    conn = sqlite3.connect(TEST_CORE_DB)
    try:
        conn.execute("DELETE FROM llm_usage")
        conn.executemany(
            """
            INSERT INTO llm_usage (
                user_id, company_id, scene, model, prompt_tokens,
                completion_tokens, total_tokens, duration_ms, status, error_type, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 800, 'ok', NULL, ?)
            """,
            [(u, c, s, m, p, q, p + q, ts) for (u, c, s, m, p, q, ts) in rows],
        )
        conn.commit()
    finally:
        conn.close()


def _cleanup_usage(user_ids: tuple[str, ...]) -> None:
    conn = sqlite3.connect(TEST_CORE_DB)
    try:
        marks = ",".join("?" * len(user_ids))
        conn.execute(f"DELETE FROM llm_usage WHERE user_id IN ({marks})", user_ids)
        conn.commit()
    finally:
        conn.close()


def _ensure_users() -> None:
    """本文件可独立运行：确保 u-admin/u-normal 存在（test_admin.py 播种过则幂等跳过）。"""
    conn = sqlite3.connect(TEST_CORE_DB)
    try:
        conn.executemany(
            "INSERT OR IGNORE INTO auth_users ("
            " user_id, openid, phone, phone_verified_at, wechat_openid_bound_at,"
            " current_company_id, nickname, avatar, is_platform_admin, is_disabled,"
            " created_at, last_login_at, updated_at"
            ") VALUES (?, '', '', '', '', 'c1', ?, '', ?, 0, '2026-01-01', '2026-01-01', '')",
            [("u-admin", "管理员", 1), ("u-normal", "普通用户", 0)],
        )
        conn.commit()
    finally:
        conn.close()


def _headers(user_id: str, company_id: str = "c1") -> dict:
    token = create_access_token({"sub": user_id, "company_id": company_id})
    return {"Authorization": f"Bearer {token}"}


async def test_stream_usage_recorded(client, monkeypatch):
    """mock 供应商流式响应：断言 stream_options 已携带、用量成功落库，随后自清理。"""
    from sqlalchemy import select

    from db.models import LlmUsage
    from db.session import session_scope
    from services.llm import chat_tools_stream_async

    await _ensure_schema()

    class _Delta:
        content = "你好"
        reasoning_content = None
        tool_calls = None

    class _Choice:
        delta = _Delta()

    class _Chunk:
        def __init__(self, choices=None, usage=None):
            self.choices = choices if choices is not None else []
            self.usage = usage

    class _Usage:
        prompt_tokens = 100
        completion_tokens = 50
        total_tokens = 150

    store: dict = {}

    class _Completions:
        async def create(self, **payload):
            store["payload"] = payload

            async def _gen():
                yield _Chunk(choices=[_Choice()])
                yield _Chunk(usage=_Usage())

            return _gen()

    class _FakeClient:
        def __init__(self):
            self.chat = type("_Chat", (), {})()
            self.chat.completions = _Completions()

    monkeypatch.setattr("services.llm._oai_async", lambda: _FakeClient())

    events = [
        event
        async for event in chat_tools_stream_async(
            "sys",
            [{"role": "user", "content": "hi"}],
            model="test-stream-model",
            scene="agent_chat",
            user_id="u-stream",
            company_id="c-stream",
        )
    ]
    assert [e["type"] for e in events][-1] == "final"
    assert store["payload"]["stream_options"] == {"include_usage": True}

    row = None
    for _ in range(40):  # fire-and-forget 写入轮询
        async with session_scope() as session:
            row = (
                await session.execute(
                    select(LlmUsage).where(LlmUsage.user_id == "u-stream")
                )
            ).scalar_one_or_none()
        if row:
            break
        await asyncio.sleep(0.05)

    assert row is not None, "埋点未写入 llm_usage"
    assert row.prompt_tokens == 100 and row.completion_tokens == 50 and row.total_tokens == 150
    assert row.model == "test-stream-model" and row.status == "ok"

    _cleanup_usage(("u-stream",))


async def _ensure_schema() -> None:
    from db.base import Base
    import db.models  # noqa: F401
    from db.session import get_engine

    async with get_engine().begin() as connection:
        await connection.run_sync(Base.metadata.create_all)


# ---------------------------------------------------------------------------
# LLM 失败可观测性与重试退避（2026-11-18 DeepSeek 空回复事件防再犯）
# ---------------------------------------------------------------------------

def test_retry_backoff_is_exponential_and_capped(monkeypatch):
    """退避从线性 1s/2s 改为指数 1s/2s/4s…（上限 8s），供应商瞬断多一档恢复窗口。"""
    from services import llm

    sleeps: list[float] = []
    monkeypatch.setattr(llm.time, "sleep", lambda s: sleeps.append(s))

    attempts = {"n": 0}

    def flaky():
        attempts["n"] += 1
        if attempts["n"] < 4:
            raise RuntimeError("transient")
        return "ok"

    assert llm._retry(flaky, max_retries=4, delay=1.0) == "ok"
    assert sleeps == [1.0, 2.0, 4.0]

    # 上限 8s：退避封顶，避免批量场景下重试串联拖死调用
    sleeps.clear()
    attempts["n"] = 0

    def always_fail():
        raise RuntimeError("down")

    monkeypatch.setattr(llm.time, "sleep", lambda s: sleeps.append(s))
    with pytest.raises(RuntimeError):
        llm._retry(always_fail, max_retries=4, delay=10.0)
    assert sleeps == [8.0, 8.0, 8.0]


def test_chat_text_retries_empty_content_with_retry_budget(monkeypatch):
    """空回复在 max_retries>1 时必须走 _retry 重试成功，而不是直接让 AI 建议降级。"""
    from types import SimpleNamespace

    from services import llm

    calls = {"n": 0}

    class _FakeCompletions:
        def create(self, **kwargs):
            calls["n"] += 1
            content = None if calls["n"] == 1 else '{"ok": true}'
            return SimpleNamespace(
                choices=[SimpleNamespace(
                    message=SimpleNamespace(content=content),
                    finish_reason="stop",
                )]
            )

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()))
    monkeypatch.setattr(llm, "_oai", lambda: fake_client)
    monkeypatch.setattr(llm, "time", SimpleNamespace(monotonic=llm.time.monotonic, sleep=lambda s: None))
    monkeypatch.setattr(llm, "_record_usage", lambda **kwargs: None)

    assert llm.chat_text("系统提示", "用户消息", max_retries=2) == '{"ok": true}'
    assert calls["n"] == 2


def test_chat_text_logs_truncation_when_finish_reason_length(monkeypatch, caplog):
    """输出被 max_tokens 截断时留下明确告警，避免只看到含糊的 JSON 解析失败。"""
    import logging
    from types import SimpleNamespace

    from services import llm

    class _FakeCompletions:
        def create(self, **kwargs):
            return SimpleNamespace(
                choices=[SimpleNamespace(
                    message=SimpleNamespace(content='{"entry:a": {"action": "mat'),
                    finish_reason="length",
                )]
            )

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()))
    monkeypatch.setattr(llm, "_oai", lambda: fake_client)
    monkeypatch.setattr(llm, "_record_usage", lambda **kwargs: None)

    with caplog.at_level(logging.WARNING, logger="services.llm"):
        llm.chat_text("系统提示", "用户消息", max_tokens=4096, scene="todo_advice")

    assert any("max_tokens=4096" in r.getMessage() and "截断" in r.getMessage() for r in caplog.records)


def test_chat_text_applies_per_call_timeout_and_sdk_retry_budget(monkeypatch):
    """同步长请求可显式收紧单次超时并关闭 SDK 自动重试，避免多层重试叠加拖过网关。"""
    from types import SimpleNamespace

    from services import llm

    seen: dict = {}

    class _FakeCompletions:
        def create(self, **kwargs):
            return SimpleNamespace(
                choices=[SimpleNamespace(
                    message=SimpleNamespace(content='{"ok": true}'),
                    finish_reason="stop",
                )]
            )

    class _FakeClient:
        def __init__(self):
            self.chat = SimpleNamespace(completions=_FakeCompletions())

        def with_options(self, **kwargs):
            seen["options"] = kwargs
            return self

    monkeypatch.setattr(llm, "_oai", lambda: _FakeClient())
    monkeypatch.setattr(llm, "_record_usage", lambda **kwargs: None)

    assert llm.chat_text(
        "系统提示",
        "用户消息",
        timeout=60,
        sdk_max_retries=0,
        max_retries=1,
        scene="report",
    ) == '{"ok": true}'
    assert seen["options"] == {"timeout": 60, "max_retries": 0}


def test_chat_text_failure_logs_warning_with_message(monkeypatch, caplog):
    """失败留可见日志（含异常消息与 scene）：llm_usage 只存异常类型，
    容器日志是排查供应商故障的唯一现场（2026-11-18 事件的盲点）。"""
    import logging
    from types import SimpleNamespace

    from services import llm

    class _FakeCompletions:
        def create(self, **kwargs):
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=None))]
            )

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()))
    monkeypatch.setattr(llm, "_oai", lambda: fake_client)
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)

    with caplog.at_level(logging.WARNING, logger="services.llm"):
        with pytest.raises(RuntimeError, match="empty content"):
            llm.chat_text("系统提示", "用户消息", scene="bank_statement", user_id="u-log-test")

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert any(
        "LLM 调用失败" in r.getMessage() and "bank_statement" in r.getMessage()
        for r in warnings
    )
