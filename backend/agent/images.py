# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""把 Copilot 消息里的临时图片 id 解析成 OpenAI 协议的 content parts。

只对最近两条用户消息携带原生图片（最多 8 张），更早的图片用一行占位提示，
避免每一轮都把整段历史图片重复发给模型。图片 id 必须属于当前账套，且未过期。
"""
from __future__ import annotations

from typing import Any

from services.copilot_attachment_service import (
    MAX_AGENT_IMAGES,
    MAX_IMAGES_PER_MESSAGE,
    CopilotImageError,
    copilot_image_data_url,
    load_copilot_images,
)


def _image_ids(message: dict[str, Any]) -> list[str]:
    raw = message.get("images")
    if not isinstance(raw, list):
        return []
    seen: set[str] = set()
    ids: list[str] = []
    for item in raw:
        value = str(item or "").strip()
        if value and value not in seen:
            seen.add(value)
            ids.append(value)
    return ids


async def prepare_agent_messages(
    messages: list[dict[str, Any]],
    company_id: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    """返回 (可直接传给 LLM 的消息, 本轮用户消息引用的图片 id)。"""
    user_image_indexes: list[int] = []
    for index, message in enumerate(messages):
        if message.get("role") != "user":
            continue
        ids = _image_ids(message)
        if len(ids) > MAX_IMAGES_PER_MESSAGE:
            raise CopilotImageError(
                f"单条消息最多 {MAX_IMAGES_PER_MESSAGE} 张图片，请减少后再发送",
                422,
            )
        if ids:
            user_image_indexes.append(index)

    source_images = _image_ids(messages[user_image_indexes[-1]]) if user_image_indexes else []

    # 只给最近两条带图用户消息传原图；预算从新到旧分配，当前消息必然入选。
    resolved: dict[int, list[dict]] = {}
    remaining = MAX_AGENT_IMAGES
    for index in reversed(user_image_indexes[-2:]):
        ids = _image_ids(messages[index])
        if not ids or len(ids) > remaining:
            continue
        resolved[index] = await load_copilot_images(company_id, ids)
        remaining -= len(ids)

    prepared: list[dict[str, Any]] = []
    for index, message in enumerate(messages):
        role = str(message.get("role") or "")
        if role not in ("user", "assistant"):
            continue
        text = str(message.get("content") or "")
        images = resolved.get(index)
        if images:
            parts: list[dict[str, Any]] = []
            if text.strip():
                parts.append({"type": "text", "text": text})
            for image in images:
                parts.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": copilot_image_data_url(image)},
                    }
                )
            prepared.append({"role": role, "content": parts})
            continue
        if role == "user" and _image_ids(message):
            marker = "[此前上传的图片未随本次上下文发送]"
            text = f"{text}\n\n{marker}" if text.strip() else marker
        if text.strip():
            prepared.append({"role": role, "content": text})
    return prepared, source_images
