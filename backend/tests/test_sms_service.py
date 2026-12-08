# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""短信校验错误映射。

阿里云 CheckSmsVerifyCode 把「验证码不正确 / 已过期 / 被新码覆盖」统一
返回 isv.ValidateFail（Message=验证失败）。它必须转成用户能直接理解的
「验证码不正确」，不能把服务端错误原样丢到登录页。
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from services import sms_service


class _FakeResponse:
    def __init__(self, status_code: int, body: dict):
        self.status_code = status_code
        self._body = body

    def json(self) -> dict:
        return self._body


class _FakeAsyncClient:
    def __init__(self, response: _FakeResponse):
        self._response = response

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args) -> bool:
        return False

    async def get(self, *args, **kwargs) -> _FakeResponse:
        return self._response


def _patch_aliyun(monkeypatch, status_code: int, body: dict) -> None:
    monkeypatch.setattr(sms_service, "_ensure_sms_config", lambda: None)
    monkeypatch.setattr(
        sms_service.httpx,
        "AsyncClient",
        lambda *args, **kwargs: _FakeAsyncClient(_FakeResponse(status_code, body)),
    )


async def test_validate_fail_maps_to_code_incorrect(monkeypatch):
    """HTTP 400 + isv.ValidateFail → 验证码不正确。"""
    _patch_aliyun(monkeypatch, 400, {"Code": "isv.ValidateFail", "Message": "验证失败"})

    with pytest.raises(HTTPException) as exc_info:
        await sms_service.check_verify_code("13800000000", "000000")

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "验证码不正确"


async def test_validate_fail_in_200_body_maps_too(monkeypatch):
    """有些网关把错误码放在 200 响应体里，同样不能透出「验证失败」。"""
    _patch_aliyun(monkeypatch, 200, {"Code": "isv.ValidateFail", "Message": "验证失败"})

    with pytest.raises(HTTPException) as exc_info:
        await sms_service.check_verify_code("13800000000", "000000")

    assert exc_info.value.detail == "验证码不正确"


async def test_verify_result_not_pass_maps_to_code_incorrect(monkeypatch):
    """Code=OK 但 VerifyResult != PASS 时，也必须给用户明确结论。"""
    _patch_aliyun(monkeypatch, 200, {"Code": "OK", "Success": True, "Model": {"VerifyResult": "FAIL"}})

    with pytest.raises(HTTPException) as exc_info:
        await sms_service.check_verify_code("13800000000", "000000")

    assert exc_info.value.detail == "验证码不正确"


async def test_other_aliyun_errors_keep_original_detail(monkeypatch):
    """流控、签名等非验证码错误仍保留原始原因，不能被误报成验证码不正确。"""
    _patch_aliyun(
        monkeypatch,
        400,
        {"Code": "isv.BUSINESS_LIMIT_CONTROL", "Message": "触发分钟级流控"},
    )

    with pytest.raises(HTTPException) as exc_info:
        await sms_service.check_verify_code("13800000000", "000000")

    assert exc_info.value.detail == "短信服务请求失败: 触发分钟级流控"


async def test_send_action_does_not_map_validate_fail(monkeypatch):
    """映射只针对 CheckSmsVerifyCode，发送链路的错误保持原样。"""
    _patch_aliyun(monkeypatch, 400, {"Code": "isv.ValidateFail", "Message": "验证失败"})

    with pytest.raises(HTTPException) as exc_info:
        await sms_service.send_verify_code("13800000009")

    assert exc_info.value.detail == "短信服务请求失败: 验证失败"
