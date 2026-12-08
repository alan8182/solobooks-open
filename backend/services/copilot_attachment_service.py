# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""Copilot 对话临时图片：归一化、临时落盘、TTL 清理与 agent 解析。

设计约束（见 docs 与 AGENTS.md A2）：
- 只保存视觉模型可读的归一化副本（长边 1600 的 JPEG），原图不落盘；
- 临时数据，过期后删除，不进入 ``attachments`` 会计原件台账；
- 图片被记账动作引用并通过审批后，由审批路径复制一份到 ``attachments``，
  聊天临时行仍按 TTL 清理，两者语义不混。
"""
from __future__ import annotations

import base64
import hashlib
import io
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from db.models import CopilotAttachment
from db.session import session_scope

logger = logging.getLogger(__name__)

try:  # HEIC/HEIF 需要 pillow-heif；缺失时仍可处理 JPG/PNG/WebP
    from pillow_heif import register_heif_opener

    register_heif_opener()
    HEIF_AVAILABLE = True
except ImportError:  # pragma: no cover - 生产 requirements 已包含
    HEIF_AVAILABLE = False

_DEFAULT_ATTACHMENTS_ROOT = Path(__file__).resolve().parent.parent / "data" / "attachments"
_ATTACHMENTS_ROOT = Path(
    os.environ.get("SOLOBOOKS_ATTACHMENTS_DIR", "").strip() or _DEFAULT_ATTACHMENTS_ROOT
)
COPILOT_IMAGES_DIR = Path(
    os.environ.get("SOLOBOOKS_COPILOT_IMAGES_DIR", "").strip()
    or (_ATTACHMENTS_ROOT / "_copilot_tmp")
)

MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGES_PER_MESSAGE = 4
MAX_AGENT_IMAGES = MAX_IMAGES_PER_MESSAGE * 2
IMAGE_TTL_HOURS = 96
MAX_TEMP_BYTES_PER_COMPANY = 200 * 1024 * 1024
MAX_EDGE = 1600
JPEG_QUALITY = 85

_ALLOWED_EXTS = {"png", "jpg", "jpeg", "webp", "heic", "heif", "bmp"}
_ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP", "HEIF", "BMP"}
_SUPPORTED_HINT = "JPG/PNG/WebP/HEIC/HEIF/BMP"


class CopilotImageError(Exception):
    """面向用户的临时图片错误（status_code 由路由映射为 HTTP）。"""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    """SQLite 会丢 tzinfo；统一按 UTC 解释，避免与 aware now 比较时报错。"""
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _ext_of(file_name: str) -> str:
    return os.path.splitext(str(file_name or ""))[1].lower().lstrip(".")


def _safe_name(file_name: str) -> str:
    base = os.path.basename(str(file_name or "image")).strip() or "image"
    return base[:255]


def _company_dir(company_id: str) -> Path:
    return COPILOT_IMAGES_DIR / company_id[:12]


def _row_path(row: CopilotAttachment) -> Path:
    return _company_dir(row.company_id) / os.path.basename(row.stored_name)


def _write_file(company_id: str, stored_name: str, payload: bytes) -> Path:
    directory = _company_dir(company_id)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / os.path.basename(stored_name)
    tmp = target.with_name(f"{target.name}.{uuid4().hex[:8]}.tmp")
    try:
        tmp.write_bytes(payload)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return target


def _unlink_quiet(row: CopilotAttachment) -> None:
    try:
        _row_path(row).unlink(missing_ok=True)
    except OSError:  # pragma: no cover - 清理失败不影响主流程
        pass


def _normalize_image(payload: bytes, file_name: str) -> tuple[bytes, int, int]:
    """把任意支持的图片转成白底 JPEG 副本，并限制长边。"""
    ext = _ext_of(file_name)
    if ext and ext not in _ALLOWED_EXTS:
        raise CopilotImageError(f"仅支持 {_SUPPORTED_HINT} 图片", 415)
    if ext in ("heic", "heif") and not HEIF_AVAILABLE:
        raise CopilotImageError("服务端暂未开启 HEIC 支持，请转换为 JPG/PNG 后重试", 415)

    Image.MAX_IMAGE_PIXELS = 50_000_000
    try:
        with Image.open(io.BytesIO(payload)) as source:
            fmt = str(source.format or "").upper()
            if fmt not in _ALLOWED_FORMATS:
                raise CopilotImageError(f"不支持的图片格式：{fmt or '未知'}", 415)
            source.load()
            image = ImageOps.exif_transpose(source)
            if max(image.size) > MAX_EDGE:
                image.thumbnail((MAX_EDGE, MAX_EDGE), Image.LANCZOS)
            if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
                rgba = image.convert("RGBA")
                canvas = Image.new("RGB", rgba.size, (255, 255, 255))
                canvas.paste(rgba, mask=rgba.split()[-1])
                image = canvas
            else:
                image = image.convert("RGB")
            out = io.BytesIO()
            image.save(out, format="JPEG", quality=JPEG_QUALITY, optimize=True, progressive=True)
            return out.getvalue(), image.width, image.height
    except CopilotImageError:
        raise
    except Image.DecompressionBombError as exc:
        raise CopilotImageError("图片尺寸过大，请压缩后重试", 413) from exc
    except UnidentifiedImageError as exc:
        if ext in ("heic", "heif"):
            raise CopilotImageError("HEIC 图片解析失败，请转换为 JPG/PNG 后重试", 415) from exc
        raise CopilotImageError(f"无法识别该图片，请使用 {_SUPPORTED_HINT}", 415) from exc
    except Exception as exc:  # noqa: BLE001 - 面向用户的兜底
        logger.warning("copilot image normalize failed name=%s: %s", file_name, exc)
        raise CopilotImageError("图片处理失败，请换一张图片重试", 422) from exc


def _serialize(row: CopilotAttachment) -> dict:
    return {
        "id": row.id,
        "name": row.file_name,
        "width": row.width,
        "height": row.height,
        "sizeBytes": row.size_bytes,
        "expiresAt": (_aware(row.expires_at) or _now()).isoformat(),
    }


def _new_row(
    company_id: str,
    user_id: str,
    file_name: str,
    original: bytes,
    normalized: bytes,
    width: int,
    height: int,
    expires_at: datetime,
) -> CopilotAttachment:
    image_id = uuid4().hex
    return CopilotAttachment(
        id=image_id,
        company_id=company_id,
        user_id=user_id,
        file_name=_safe_name(file_name),
        file_ext="jpg",
        mime_type="image/jpeg",
        size_bytes=len(normalized),
        original_size_bytes=len(original),
        content_sha256=_sha256(original),
        stored_name=f"{image_id}.jpg",
        width=width,
        height=height,
        expires_at=expires_at,
    )


async def save_copilot_image(
    company_id: str,
    user_id: str,
    file_name: str,
    payload: bytes,
) -> dict:
    """上传一张聊天图片，返回临时附件元信息（同文件幂等重用）。"""
    if not payload:
        raise CopilotImageError("图片为空", 400)
    if len(payload) > MAX_IMAGE_BYTES:
        raise CopilotImageError(
            f"单张图片不能超过 {MAX_IMAGE_BYTES // (1024 * 1024)}MB，请压缩后重试",
            413,
        )

    digest = _sha256(payload)
    now = _now()
    normalized, width, height = _normalize_image(payload, file_name)

    async with session_scope() as session:
        existing = (
            await session.execute(
                select(CopilotAttachment).where(
                    CopilotAttachment.company_id == company_id,
                    CopilotAttachment.content_sha256 == digest,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            if (_aware(existing.expires_at) or now) > now and _row_path(existing).exists():
                return _serialize(existing)
            # 过期或文件被清理：续期并重写副本，保持同一 id 可幂等重用
            _write_file(company_id, existing.stored_name, normalized)
            existing.file_name = _safe_name(file_name)
            existing.size_bytes = len(normalized)
            existing.original_size_bytes = len(payload)
            existing.width = width
            existing.height = height
            existing.expires_at = now + timedelta(hours=IMAGE_TTL_HOURS)
            return _serialize(existing)

    row = _new_row(
        company_id,
        user_id,
        file_name,
        payload,
        normalized,
        width,
        height,
        now + timedelta(hours=IMAGE_TTL_HOURS),
    )
    path = _write_file(company_id, row.stored_name, normalized)
    try:
        async with session_scope() as session:
            session.add(row)
            await session.flush()
    except IntegrityError:
        # 并发上传同一文件：唯一键兜底，返回先落库的那张
        path.unlink(missing_ok=True)
        async with session_scope() as session:
            existing = (
                await session.execute(
                    select(CopilotAttachment).where(
                        CopilotAttachment.company_id == company_id,
                        CopilotAttachment.content_sha256 == digest,
                    )
                )
            ).scalar_one_or_none()
            if existing is None:
                raise
            return _serialize(existing)

    # 临时空间有上限：先清过期，再按最旧淘汰（失败不影响本次上传）
    try:
        await cleanup_expired_copilot_images(limit=200)
        await _enforce_company_quota(company_id)
    except Exception:  # pragma: no cover - 清理失败不影响主流程
        logger.exception("copilot image cleanup failed company=%s", company_id)
    return _serialize(row)


async def load_copilot_images(company_id: str, image_ids: list[str]) -> list[dict]:
    """按 id 读取临时图片字节；顺序与入参一致，重复 id 去重。"""
    seen: set[str] = set()
    ids = [str(i) for i in image_ids if i and not (str(i) in seen or seen.add(str(i)))]
    if len(ids) > MAX_AGENT_IMAGES:
        raise CopilotImageError(f"单次对话最多携带 {MAX_AGENT_IMAGES} 张图片", 422)
    if not ids:
        return []

    async with session_scope() as session:
        rows = (
            await session.execute(
                select(CopilotAttachment).where(
                    CopilotAttachment.company_id == company_id,
                    CopilotAttachment.id.in_(ids),
                )
            )
        ).scalars().all()
    by_id = {row.id: row for row in rows}
    now = _now()
    result: list[dict] = []
    for image_id in ids:
        row = by_id.get(image_id)
        if row is None or (_aware(row.expires_at) or now) <= now:
            raise CopilotImageError("图片已过期或不存在，请重新上传", 410)
        try:
            data = _row_path(row).read_bytes()
        except FileNotFoundError as exc:
            raise CopilotImageError("图片文件已失效，请重新上传", 410) from exc
        result.append(
            {
                "id": row.id,
                "name": row.file_name,
                "mimeType": row.mime_type,
                "data": data,
            }
        )
    return result


def copilot_image_data_url(image: dict) -> str:
    return f"data:{image['mimeType']};base64,{base64.b64encode(image['data']).decode('ascii')}"


async def read_copilot_image(company_id: str, image_id: str) -> tuple[bytes, str, str]:
    """预览用：返回 (bytes, mime_type, file_name)。"""
    images = await load_copilot_images(company_id, [image_id])
    image = images[0]
    return image["data"], image["mimeType"], image["name"]


async def delete_copilot_images(company_id: str, image_ids: list[str]) -> int:
    seen: set[str] = set()
    ids = [str(i) for i in image_ids if i and not (str(i) in seen or seen.add(str(i)))]
    if not ids:
        return 0
    async with session_scope() as session:
        rows = (
            await session.execute(
                select(CopilotAttachment).where(
                    CopilotAttachment.company_id == company_id,
                    CopilotAttachment.id.in_(ids),
                )
            )
        ).scalars().all()
        for row in rows:
            await session.delete(row)
    for row in rows:
        _unlink_quiet(row)
    return len(rows)


async def cleanup_expired_copilot_images(limit: int = 200) -> int:
    now = _now()
    async with session_scope() as session:
        rows = (
            await session.execute(
                select(CopilotAttachment)
                .where(CopilotAttachment.expires_at < now)
                .order_by(CopilotAttachment.expires_at.asc())
                .limit(limit)
            )
        ).scalars().all()
        for row in rows:
            await session.delete(row)
    for row in rows:
        _unlink_quiet(row)
    return len(rows)


async def _enforce_company_quota(company_id: str) -> None:
    async with session_scope() as session:
        rows = (
            await session.execute(
                select(CopilotAttachment)
                .where(CopilotAttachment.company_id == company_id)
                .order_by(CopilotAttachment.created_at.asc())
            )
        ).scalars().all()
        total = sum(int(row.size_bytes or 0) for row in rows)
        victims: list[CopilotAttachment] = []
        for row in rows:
            if total <= MAX_TEMP_BYTES_PER_COMPANY:
                break
            total -= int(row.size_bytes or 0)
            victims.append(row)
        for row in victims:
            await session.delete(row)
    for row in victims:
        _unlink_quiet(row)
