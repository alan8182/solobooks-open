# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""Copilot 对话图片：临时存储、TTL、协议解析与路由回归测试。"""
from __future__ import annotations

import io
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from PIL import Image, ImageDraw, ImageFont

import db.models  # noqa: F401 - 确保 Base.metadata 包含 CopilotAttachment
from db.base import Base
from db.models import CopilotAttachment
from db.session import get_engine, session_scope
from services import copilot_attachment_service as image_service
from services.copilot_attachment_service import CopilotImageError


async def _ensure_schema() -> None:
    engine = get_engine()
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)


@pytest.fixture(autouse=True)
def _isolated_copilot_image_dir(monkeypatch, tmp_path):
    target = tmp_path / "copilot_images"
    target.mkdir()
    monkeypatch.setattr(image_service, "COPILOT_IMAGES_DIR", target)


def _png_bytes(text: str = "123.45", size: tuple[int, int] = (320, 120)) -> bytes:
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    try:
        font = ImageFont.load_default(size=48)
    except AttributeError:  # pragma: no cover - 老版本 Pillow
        font = None
    draw.text((20, 30), text, fill="black", font=font)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.mark.asyncio
async def test_copilot_image_normalizes_to_jpeg_and_caps_edge():
    await _ensure_schema()
    company = f"c-copilot-{uuid.uuid4().hex[:8]}"
    meta = await image_service.save_copilot_image(
        company, "u1", "photo.png", _png_bytes(size=(2400, 1200))
    )
    assert meta["id"]
    assert meta["width"] <= image_service.MAX_EDGE
    assert meta["height"] <= image_service.MAX_EDGE

    images = await image_service.load_copilot_images(company, [meta["id"]])
    data = images[0]["data"]
    assert data[:2] == b"\xff\xd8"  # JPEG SOI
    with Image.open(io.BytesIO(data)) as image:
        assert max(image.size) <= image_service.MAX_EDGE
    assert image_service._row_path(  # noqa: SLF001 - 测试内部落盘路径
        CopilotAttachment(
            company_id=company,
            stored_name=f"{meta['id']}.jpg",
        )
    ).exists()


@pytest.mark.asyncio
async def test_copilot_image_same_file_reuses_attachment_id():
    await _ensure_schema()
    company = f"c-copilot-{uuid.uuid4().hex[:8]}"
    payload = _png_bytes("same-file")
    first = await image_service.save_copilot_image(company, "u1", "a.png", payload)
    second = await image_service.save_copilot_image(company, "u1", "b.png", payload)
    assert first["id"] == second["id"]
    async with session_scope() as session:
        rows = (
            await session.execute(
                CopilotAttachment.__table__.select().where(CopilotAttachment.company_id == company)
            )
        ).all()
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_copilot_image_is_scoped_by_company_and_ttl():
    await _ensure_schema()
    company = f"c-copilot-{uuid.uuid4().hex[:8]}"
    other = f"c-copilot-{uuid.uuid4().hex[:8]}"
    meta = await image_service.save_copilot_image(company, "u1", "a.png", _png_bytes("scope"))
    with pytest.raises(CopilotImageError) as exc:
        await image_service.load_copilot_images(other, [meta["id"]])
    assert exc.value.status_code == 410

    async with session_scope() as session:
        row = await session.get(CopilotAttachment, meta["id"])
        assert row is not None
        row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    with pytest.raises(CopilotImageError):
        await image_service.load_copilot_images(company, [meta["id"]])
    await image_service.cleanup_expired_copilot_images()
    async with session_scope() as session:
        assert await session.get(CopilotAttachment, meta["id"]) is None


@pytest.mark.asyncio
async def test_copilot_image_rejects_large_and_unsupported_payload():
    await _ensure_schema()
    company = f"c-copilot-{uuid.uuid4().hex[:8]}"
    with pytest.raises(CopilotImageError) as too_large:
        await image_service.save_copilot_image(
            company, "u1", "big.png", b"x" * (image_service.MAX_IMAGE_BYTES + 1)
        )
    assert too_large.value.status_code == 413
    with pytest.raises(CopilotImageError) as unsupported:
        await image_service.save_copilot_image(company, "u1", "note.txt", b"not an image")
    assert unsupported.value.status_code == 415


@pytest.mark.asyncio
async def test_copilot_image_accepts_heic():
    pillow_heif = pytest.importorskip("pillow_heif")
    await _ensure_schema()
    company = f"c-copilot-{uuid.uuid4().hex[:8]}"
    buffer = io.BytesIO()
    Image.new("RGB", (320, 120), "white").save(buffer, format="HEIF")
    meta = await image_service.save_copilot_image(company, "u1", "photo.heic", buffer.getvalue())
    images = await image_service.load_copilot_images(company, [meta["id"]])
    assert images[0]["data"][:2] == b"\xff\xd8"


@pytest.mark.asyncio
async def test_prepare_agent_messages_keeps_recent_images_and_marks_older(monkeypatch):
    from agent import images as agent_images

    async def fake_load(_company_id, ids):
        return [
            {"id": image_id, "name": f"{image_id}.jpg", "mimeType": "image/jpeg", "data": b"jpg"}
            for image_id in ids
        ]

    monkeypatch.setattr(agent_images, "load_copilot_images", fake_load)
    messages = [
        {"role": "user", "content": "第一张", "images": ["a1", "a2", "a3", "a4"]},
        {"role": "assistant", "content": "收到"},
        {"role": "user", "content": "第二张", "images": ["b1", "b2", "b3", "b4"]},
        {"role": "assistant", "content": "收到"},
        {"role": "user", "content": "", "images": ["c1", "c2", "c3", "c4"]},
    ]
    prepared, source_images = await agent_images.prepare_agent_messages(messages, "c1")
    assert source_images == ["c1", "c2", "c3", "c4"]
    assert isinstance(prepared[0]["content"], str)
    assert "未随本次上下文发送" in prepared[0]["content"]
    assert prepared[-1]["content"][0]["type"] == "image_url"
    assert len([part for part in prepared[-1]["content"] if part["type"] == "image_url"]) == 4
    # 倒数第二条带图用户消息仍保留原图
    second_user = prepared[2]
    assert isinstance(second_user["content"], list)
    assert len([part for part in second_user["content"] if part["type"] == "image_url"]) == 4


def test_normalize_history_preserves_image_parts():
    from agent.loop import _normalize_history

    parts = [
        {"type": "text", "text": "记一下"},
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AA=="}},
    ]
    assert _normalize_history([{"role": "user", "content": parts}]) == [
        {"role": "user", "content": parts}
    ]
    assert _normalize_history([{"role": "user", "content": ""}]) == []


def test_agent_chat_route_rejects_images_on_assistant(client, auth_headers):
    response = client.post(
        "/api/agent/chat",
        headers=auth_headers,
        json={
            "messages": [
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": "hello", "images": ["x"]},
                {"role": "user", "content": "again"},
            ]
        },
    )
    assert response.status_code == 422
    assert "只有用户消息" in response.json()["detail"]


def test_agent_chat_route_rejects_more_than_four_images(client, auth_headers):
    response = client.post(
        "/api/agent/chat",
        headers=auth_headers,
        json={
            "messages": [
                {"role": "user", "content": "hi", "images": ["1", "2", "3", "4", "5"]},
            ]
        },
    )
    assert response.status_code == 422
    assert "最多 4 张" in response.json()["detail"]


@pytest.mark.asyncio
async def test_propose_voucher_records_source_image_reference():
    await _ensure_schema()
    from agent import actions as agent_actions
    from agent.tools import ToolContext, _propose_voucher

    company = f"c-copilot-action-{uuid.uuid4().hex[:8]}"
    ctx = ToolContext(
        user_id="owner-1",
        company_id=company,
        source_images=["img-1", "img-2"],
    )
    result = await _propose_voucher(
        ctx,
        direction="expense",
        amount=12.5,
        title="图片记账",
        category="办公费",
        source_image_index=1,
    )
    draft = await agent_actions.get_action(result["actionId"], company_id=company)
    assert draft["evidence"]["sourceImages"] == ["img-1", "img-2"]
    assert draft["evidence"]["sourceImageIndex"] == 1


@pytest.mark.asyncio
async def test_approve_action_archives_source_image_as_voucher_attachment():
    await _ensure_schema()
    from agent import actions as agent_actions
    from services.attachment_storage_service import list_entry_attachments

    company = f"c-copilot-archive-{uuid.uuid4().hex[:8]}"
    user_id = "owner-1"
    meta = await image_service.save_copilot_image(
        company, user_id, "receipt.png", _png_bytes("archive-me")
    )
    action = await agent_actions.create_action(
        company_id=company,
        user_id=user_id,
        action_type="propose_voucher",
        title="图片记账",
        payload={
            "direction": "expense",
            "amount": 88,
            "title": "图片记账",
            "category": "办公费",
            "occurDate": "2026-11-20",
            "payer": "company_account",
        },
        evidence={
            "created_via": "pytest",
            "sourceImages": [meta["id"]],
            "sourceImageIndex": 0,
        },
    )
    decision = await agent_actions.approve_action(
        action["id"], user_id=user_id, company_id=company
    )
    booked = decision["result"]["items"][0]
    assert booked["status"] == "booked"
    attachments = await list_entry_attachments(company, booked["entryId"])
    assert attachments["total"] == 1
    assert attachments["items"][0]["documentType"] == "other"
    assert attachments["items"][0]["fileName"].endswith(".jpg")
