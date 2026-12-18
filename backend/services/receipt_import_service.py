# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""其他入账凭证（图片/PDF）识别与导入服务。

覆盖非增值税发票类的合规与非正式入账凭证：
- 财政非税票据（fiscal_receipt）：财政部/省财政厅监制，如商标注册费、专利费、政务收费 → 可税前扣除
- 完税证明（tax_payment_cert）：税收完税证明 / 电子缴税凭证 → 可税前扣除
- 境外账单（foreign_invoice）：海外 SaaS/云服务/航司酒店 Invoice/Receipt → 可税前扣除
- 普通收据/支付截图（informal_receipt）：无票收据、白条、支付截图 → 标记 no_invoice，所得税汇算自动调增

硬边界：
1. 若用户在此处顺手上传单张中国内地增值税发票（专票/普票/数电票），在预览与确认两道关卡均硬拦截，
   明确提示「增值税发票不支持单张上传，请使用上方「导入发票」批量导入税局 Excel」。
2. 绝不写入 `invoices` 台账表，绝不写入 `invoiceNumber`，使用 `source = "receipt_import"` +
   `receiptCode` / `receiptNumber` / `checkCode` 彻底隔离。
3. 导入生成待付款费用草稿（借费用科目 / 贷 2241 其他应付款-待付款，isPendingInvoice=True），
   原件字节通过 `Attachment.journal_entry_id` 直接绑定到凭证，天然融入结账第二步银行核销与个人垫付报销。
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import os
import re
import time
import zipfile
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

from core.errors import AccountingError
from core.money import ZERO, money, money_text
from services.account_mapper import CATEGORY_TO_ACCOUNT, get_voucher_hint
from services.attachment_storage_service import (
    ATTACHMENTS_DIR,
    MAX_ATTACHMENT_BYTES,
    _existing_by_sha,
    _ext_of,
    _sha256,
    attach_bytes_to_entry,
)
from services.entry_service import list_entries, save_entry
from services.invoice_service import (
    _category_fits_direction,
    classify_invoice,
    get_real_company_name,
)
from services.llm import chat_vision_json
from services.ocr import OTHER_RECEIPT_VL_PROMPT
from services.tax_rules import is_tax_deductible

logger = logging.getLogger(__name__)

ALLOWED_RECEIPT_EXTS = {"pdf", "zip", "png", "jpg", "jpeg", "webp", "heic", "heif"}
ALLOWED_INNER_EXTS = ALLOWED_RECEIPT_EXTS - {"zip"}
MAX_PREVIEW_FILES = 20
MAX_PDF_PAGES = 50
MAX_PREVIEW_UNITS = 50
MAX_ZIP_BYTES = 50 * 1024 * 1024
MAX_ZIP_UNPACKED_BYTES = 120 * 1024 * 1024
_STAGING_TTL_SECONDS = 24 * 3600

VAT_INVOICE_REJECT_CODE = "VAT_INVOICE_NOT_ALLOWED"
VAT_INVOICE_REJECT_REASON = (
    "检测到增值税发票，此处仅用于上传非税票据、境外账单、收据等其他入账凭证；"
    "增值税发票不支持单张上传，请使用上方「导入发票」批量导入税局 Excel。"
)

DOCUMENT_KIND_META: dict[str, dict[str, Any]] = {
    "fiscal_receipt": {
        "label": "财政非税票据",
        "billingStatus": "has_receipt",
        "attachmentType": "fiscal_receipt",
        "citDeductible": True,
    },
    "tax_payment_cert": {
        "label": "完税证明",
        "billingStatus": "has_receipt",
        "attachmentType": "tax_payment_cert",
        "citDeductible": True,
    },
    "foreign_invoice": {
        "label": "境外账单",
        "billingStatus": "has_receipt",
        "attachmentType": "foreign_invoice",
        "citDeductible": True,
    },
    "informal_receipt": {
        "label": "普通收据/支付截图",
        "billingStatus": "no_invoice",
        "attachmentType": "other_receipt",
        "citDeductible": False,
    },
}

_VAT_TEXT_RE = re.compile(
    r"增值税专用发票|增值税普通发票|增值税电子普通发票|增值税电子专用发票|"
    r"电子发票\s*[（(]\s*(?:普通发票|增值税专用发票)\s*[）)]|全国统一发票监制章"
)
_FISCAL_TEXT_RE = re.compile(r"非税收入统一票据|财政票据监制章|财政部监制")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _staging_dir(company_id: str) -> Path:
    directory = ATTACHMENTS_DIR / "_receipt_staging" / company_id[:12]
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _cleanup_stale_staging(directory: Path) -> None:
    """顺手清理 24 小时前的过期暂存文件，避免磁盘堆积。"""
    now = time.time()
    try:
        for path in directory.iterdir():
            if path.is_file() and (now - path.stat().st_mtime) > _STAGING_TTL_SECONDS:
                path.unlink(missing_ok=True)
    except OSError:
        pass


def _stage_file(company_id: str, file_name: str, ext: str, payload: bytes, parsed_meta: dict[str, Any]) -> str:
    directory = _staging_dir(company_id)
    _cleanup_stale_staging(directory)
    token = f"rstg-{uuid4().hex[:24]}"
    data_path = directory / f"{token}.{ext}"
    meta_path = directory / f"{token}.meta.json"
    data_path.write_bytes(payload)
    meta_path.write_text(
        json.dumps(
            {
                "fileName": file_name,
                "ext": ext,
                "sha256": _sha256(payload),
                "parsed": parsed_meta,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return token


def _load_staged_file(company_id: str, token: str) -> tuple[str, str, bytes, dict[str, Any]] | None:
    clean_token = str(token or "").strip()
    if not clean_token or not re.fullmatch(r"rstg-[0-9a-f]{24}", clean_token):
        return None
    directory = _staging_dir(company_id)
    meta_path = directory / f"{clean_token}.meta.json"
    if not meta_path.exists():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        ext = str(meta.get("ext") or "bin")
        data_path = directory / f"{clean_token}.{ext}"
        if not data_path.exists():
            return None
        return (
            str(meta.get("fileName") or f"{clean_token}.{ext}"),
            ext,
            data_path.read_bytes(),
            meta.get("parsed") if isinstance(meta.get("parsed"), dict) else {},
        )
    except Exception:  # noqa: BLE001
        return None


def _remove_staged_file(company_id: str, token: str) -> None:
    clean_token = str(token or "").strip()
    if not clean_token or not re.fullmatch(r"rstg-[0-9a-f]{24}", clean_token):
        return
    directory = _staging_dir(company_id)
    meta_path = directory / f"{clean_token}.meta.json"
    try:
        if meta_path.exists():
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            ext = str(meta.get("ext") or "bin")
            (directory / f"{clean_token}.{ext}").unlink(missing_ok=True)
            meta_path.unlink(missing_ok=True)
    except OSError:
        pass


def _normalize_text(value: str) -> str:
    return re.sub(r"[\s（）()\-_—·.,，。]+", "", str(value or "")).lower()


def _is_similar_company_name(a: str, b: str) -> bool:
    """判断归一化后的公司名是否一致，允许长名称（>=6 字）存在 1 个字符的 OCR 误识容错。"""
    if not a or not b:
        return False
    if a in b or b in a:
        return True
    if min(len(a), len(b)) < 6 or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(1 for ca, cb in zip(a, b) if ca != cb) <= 1
    shorter, longer = (a, b) if len(a) < len(b) else (b, a)
    i = j = diffs = 0
    while i < len(shorter) and j < len(longer):
        if shorter[i] == longer[j]:
            i += 1
            j += 1
        else:
            diffs += 1
            if diffs > 1:
                return False
            j += 1
    return True


def _render_pdf_page_to_data_url(page: Any) -> tuple[str, str]:
    """将单个 PyMuPDF 页面渲染为 VLM 可读 PNG data URL，并返回页面文本层。"""
    import fitz  # PyMuPDF

    pdf_text = str(page.get_text() or "")
    rect = page.rect
    max_side = max(rect.width, rect.height, 1.0)
    scale = min(2.0, 2000.0 / max_side)
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
    png_bytes = pix.tobytes("png")
    b64 = base64.b64encode(png_bytes).decode("ascii")
    return f"data:image/png;base64,{b64}", pdf_text


def _render_image_to_data_url(ext: str, payload: bytes) -> str:
    """将图片（含 HEIC）归一化为 VLM 可读的 base64 JPEG data URL。"""
    from PIL import Image

    if ext in {"heic", "heif"}:
        try:
            import pillow_heif

            pillow_heif.register_heif_opener()
        except Exception:  # noqa: BLE001
            pass

    img = Image.open(io.BytesIO(payload))
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    elif img.mode == "L":
        img = img.convert("RGB")
    max_dim = 2048
    if max(img.size) > max_dim:
        img.thumbnail((max_dim, max_dim))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


def _render_to_data_url(ext: str, payload: bytes) -> tuple[str, str]:
    """将 PDF 首页或图片（含 HEIC）归一化为 VLM 可读的 base64 data URL，同时返回 PDF 文本层（若有）。"""
    if ext == "pdf":
        import fitz  # PyMuPDF

        doc = fitz.open(stream=payload, filetype="pdf")
        try:
            if doc.page_count == 0:
                raise ValueError("PDF 文件无有效页面")
            return _render_pdf_page_to_data_url(doc[0])
        finally:
            doc.close()

    return _render_image_to_data_url(ext, payload), ""


def _decode_zip_name(info: zipfile.ZipInfo) -> str:
    if info.flag_bits & 0x800:
        return info.filename
    try:
        return info.filename.encode("cp437").decode("gbk")
    except Exception:  # noqa: BLE001
        return info.filename


def _rejected_unit(
    file_name: str,
    reject_code: str,
    reject_reason: str,
    *,
    source_file_name: str = "",
    source_archive_name: str = "",
    page_number: int | None = None,
    page_count: int | None = None,
) -> dict[str, Any]:
    return {
        "file_name": file_name,
        "source_file_name": source_file_name or file_name,
        "source_archive_name": source_archive_name,
        "page_number": page_number,
        "page_count": page_count,
        "reject_code": reject_code,
        "reject_reason": reject_reason,
    }


def _split_pdf_page_bytes(doc: Any, page_idx: int) -> bytes:
    """将多页 PDF 的指定页切为确定性单页 PDF 字节，确保各页 SHA-256 独立且重传可判重。"""
    import fitz  # PyMuPDF

    single_doc = fitz.open()
    try:
        single_doc.insert_pdf(doc, from_page=page_idx, to_page=page_idx)
        single_doc.set_metadata({})
        return single_doc.tobytes(garbage=3, deflate=True, no_new_id=True)
    finally:
        single_doc.close()


def _expand_pdf_units(
    file_name: str,
    payload: bytes,
    *,
    source_archive_name: str = "",
) -> list[dict[str, Any]]:
    import fitz  # PyMuPDF

    try:
        doc = fitz.open(stream=payload, filetype="pdf")
    except Exception as exc:  # noqa: BLE001
        logger.warning("其他凭证 PDF 打开失败 file=%s: %s", file_name, exc)
        return [
            _rejected_unit(
                file_name,
                "RENDER_FAILED",
                f"无法解析该文件（{exc}），请确认文件未损坏或未加密",
                source_archive_name=source_archive_name,
            )
        ]

    try:
        total_pages = int(doc.page_count or 0)
        if total_pages == 0:
            return [
                _rejected_unit(
                    file_name,
                    "RENDER_FAILED",
                    "无法解析该文件（PDF 文件无有效页面），请确认文件未损坏或未加密",
                    source_archive_name=source_archive_name,
                )
            ]
        if total_pages > MAX_PDF_PAGES:
            return [
                _rejected_unit(
                    file_name,
                    "TOO_MANY_PAGES",
                    f"单个 PDF 最多支持 {MAX_PDF_PAGES} 页（当前 {total_pages} 页），请拆分后分批上传",
                    source_archive_name=source_archive_name,
                    page_count=total_pages,
                )
            ]
        if total_pages == 1:
            try:
                data_url, pdf_text = _render_pdf_page_to_data_url(doc[0])
            except Exception as exc:  # noqa: BLE001
                logger.warning("其他凭证 PDF 首页渲染失败 file=%s: %s", file_name, exc)
                return [
                    _rejected_unit(
                        file_name,
                        "RENDER_FAILED",
                        f"无法解析该文件（{exc}），请确认文件未损坏或未加密",
                        source_archive_name=source_archive_name,
                    )
                ]
            return [
                {
                    "file_name": file_name,
                    "source_file_name": file_name,
                    "source_archive_name": source_archive_name,
                    "ext": "pdf",
                    "payload": payload,
                    "sha256": _sha256(payload),
                    "data_url": data_url,
                    "pdf_text": pdf_text,
                    "page_number": None,
                    "page_count": 1,
                }
            ]

        stem, _ = os.path.splitext(file_name)
        units: list[dict[str, Any]] = []
        for page_idx in range(total_pages):
            page_no = page_idx + 1
            page_file_name = f"{stem}_p{page_no}.pdf"
            try:
                page_bytes = _split_pdf_page_bytes(doc, page_idx)
                data_url, pdf_text = _render_pdf_page_to_data_url(doc[page_idx])
            except Exception as exc:  # noqa: BLE001
                logger.warning("其他凭证 PDF 分页渲染失败 file=%s page=%s: %s", file_name, page_no, exc)
                units.append(
                    _rejected_unit(
                        page_file_name,
                        "RENDER_FAILED",
                        f"无法解析该页（{exc}），请确认文件未损坏或未加密",
                        source_file_name=file_name,
                        source_archive_name=source_archive_name,
                        page_number=page_no,
                        page_count=total_pages,
                    )
                )
                continue
            units.append(
                {
                    "file_name": page_file_name,
                    "source_file_name": file_name,
                    "source_archive_name": source_archive_name,
                    "ext": "pdf",
                    "payload": page_bytes,
                    "sha256": _sha256(page_bytes),
                    "data_url": data_url,
                    "pdf_text": pdf_text,
                    "page_number": page_no,
                    "page_count": total_pages,
                }
            )
        return units
    finally:
        doc.close()


def _expand_zip_units(zip_name: str, payload: bytes) -> list[dict[str, Any]]:
    if not payload:
        return [_rejected_unit(zip_name, "EMPTY_FILE", "文件内容为空，请重新选择", source_archive_name=zip_name)]
    if len(payload) > MAX_ZIP_BYTES:
        return [
            _rejected_unit(
                zip_name,
                "FILE_TOO_LARGE",
                f"压缩包大小超过 {MAX_ZIP_BYTES // (1024 * 1024)}MB 上限",
                source_archive_name=zip_name,
            )
        ]
    try:
        archive = zipfile.ZipFile(io.BytesIO(payload))
    except zipfile.BadZipFile:
        return [
            _rejected_unit(
                zip_name,
                "RENDER_FAILED",
                "无法解压 ZIP 文件，请确认压缩包未损坏或未加密",
                source_archive_name=zip_name,
            )
        ]

    units: list[dict[str, Any]] = []
    unpacked_total = 0
    with archive:
        member_infos: list[tuple[zipfile.ZipInfo, str]] = []
        for info in archive.infolist():
            if info.is_dir():
                continue
            raw_name = _decode_zip_name(info)
            base_name = os.path.basename(raw_name.replace("\\", "/")).strip()
            if not base_name or raw_name.startswith("__MACOSX/") or base_name.startswith("._"):
                continue
            member_infos.append((info, base_name))

        if len(member_infos) > MAX_PREVIEW_UNITS:
            raise AccountingError(
                "TOO_MANY_FILES",
                f"压缩包内文件数超过 {MAX_PREVIEW_UNITS} 个上限（当前 {len(member_infos)} 个），请拆分后上传",
                400,
            )

        for info, base_name in member_infos:
            ext = _ext_of(base_name)
            if ext not in ALLOWED_INNER_EXTS:
                units.append(
                    _rejected_unit(
                        base_name,
                        "UNSUPPORTED_FILE_TYPE",
                        f"暂不支持 .{ext or '未知'} 格式，压缩包内请放 PDF 或 PNG/JPG/WEBP/HEIC 图片",
                        source_archive_name=zip_name,
                    )
                )
                continue
            unpacked_total += int(info.file_size or 0)
            if unpacked_total > MAX_ZIP_UNPACKED_BYTES:
                raise AccountingError("FILE_TOO_LARGE", "ZIP 解压总大小超过限制，请分批上传", 400)
            data = archive.read(info)
            if not data:
                units.append(
                    _rejected_unit(
                        base_name,
                        "EMPTY_FILE",
                        "文件内容为空，请重新选择",
                        source_archive_name=zip_name,
                    )
                )
                continue
            if len(data) > MAX_ATTACHMENT_BYTES:
                units.append(
                    _rejected_unit(
                        base_name,
                        "FILE_TOO_LARGE",
                        f"文件大小超过 {MAX_ATTACHMENT_BYTES // (1024 * 1024)}MB 上限",
                        source_archive_name=zip_name,
                    )
                )
                continue
            if ext == "pdf":
                units.extend(_expand_pdf_units(base_name, data, source_archive_name=zip_name))
            else:
                units.append(
                    {
                        "file_name": base_name,
                        "source_file_name": base_name,
                        "source_archive_name": zip_name,
                        "ext": ext,
                        "payload": data,
                        "sha256": _sha256(data),
                        "page_number": None,
                        "page_count": None,
                    }
                )

    if not units:
        return [
            _rejected_unit(
                zip_name,
                "EMPTY_FILE",
                "压缩包内未找到可识别的图片或 PDF 文件",
                source_archive_name=zip_name,
            )
        ]
    return units


def _expand_input_files(files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    units: list[dict[str, Any]] = []
    for idx, source in enumerate(files):
        file_name = os.path.basename(str(source.get("file_name") or "")) or f"文件{idx + 1}"
        payload: bytes = source.get("payload") or b""
        ext = _ext_of(file_name)

        if ext not in ALLOWED_RECEIPT_EXTS:
            units.append(
                _rejected_unit(
                    file_name,
                    "UNSUPPORTED_FILE_TYPE",
                    f"暂不支持 .{ext or '未知'} 格式，请上传 PDF、ZIP 或 PNG/JPG/WEBP/HEIC 图片",
                )
            )
            continue
        if ext == "zip":
            units.extend(_expand_zip_units(file_name, payload))
            continue
        if not payload:
            units.append(_rejected_unit(file_name, "EMPTY_FILE", "文件内容为空，请重新选择"))
            continue
        if len(payload) > MAX_ATTACHMENT_BYTES:
            units.append(
                _rejected_unit(
                    file_name,
                    "FILE_TOO_LARGE",
                    f"文件大小超过 {MAX_ATTACHMENT_BYTES // (1024 * 1024)}MB 上限",
                )
            )
            continue
        if ext == "pdf":
            units.extend(_expand_pdf_units(file_name, payload))
        else:
            units.append(
                {
                    "file_name": file_name,
                    "source_file_name": file_name,
                    "source_archive_name": "",
                    "ext": ext,
                    "payload": payload,
                    "sha256": _sha256(payload),
                    "page_number": None,
                    "page_count": None,
                }
            )
    return units


def _detect_vat_invoice_from_text(pdf_text: str) -> bool:
    if not pdf_text:
        return False
    if _FISCAL_TEXT_RE.search(pdf_text):
        return False
    return bool(_VAT_TEXT_RE.search(pdf_text))



def _safe_amount_str(value: Any) -> str:
    try:
        amt = money(str(value or "0").replace(",", "").replace("¥", "").replace("￥", "").strip() or "0")
        return money_text(abs(amt))
    except Exception:  # noqa: BLE001
        return "0.00"


def _normalize_date(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    m = re.search(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})", text)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return text[:10] if _ISO_DATE_RE.match(text[:10]) else ""


def _parse_iso_date(value: str) -> date | None:
    if not value or not _ISO_DATE_RE.match(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


async def _resolve_cutoff_and_backfill(company_id: str) -> dict[str, date | None]:
    """查询账套的期初生效日与启用日期，以及早于该日期时补记入当前开放期的目标日期。"""
    try:
        from db.models import Company
        from db.session import session_scope
        from services.accounting_core_service import book_start_date
        from services.opening_balance_service import (
            get_opening_cutoff_date,
            resolve_prior_backfill_date,
        )

        async with session_scope() as session:
            opening_date = await get_opening_cutoff_date(session, company_id)
            company = await session.get(Company, company_id)
            book_start = book_start_date(company) if company is not None else None
            candidates = [d for d in (opening_date, book_start) if d is not None]
            cutoff_date = max(candidates) if candidates else None
            backfill_date = (
                await resolve_prior_backfill_date(session, company_id, cutoff_date)
                if cutoff_date is not None
                else None
            )
            return {
                "opening_date": opening_date,
                "book_start": book_start,
                "cutoff_date": cutoff_date,
                "backfill_date": backfill_date,
            }
    except Exception:  # noqa: BLE001
        return {
            "opening_date": None,
            "book_start": None,
            "cutoff_date": None,
            "backfill_date": None,
        }


def _cutoff_kind_and_label(
    parsed_d: date,
    opening_date: date | None,
    book_start: date | None,
) -> tuple[str, str]:
    if opening_date is not None and parsed_d < opening_date and (
        book_start is None or opening_date >= book_start
    ):
        return "opening_date", "期初余额生效日期"
    return "start_date", "账套启用日期"


async def preview_receipt_files(
    company_id: str,
    user_id: str,
    files: list[dict[str, Any]],
) -> dict[str, Any]:
    """批量上传其他入账凭证（图片/PDF/ZIP）进行识别预览，多页 PDF 自动逐页拆分，严禁增值税发票通过。"""
    if not files:
        raise AccountingError("EMPTY_FILES", "请至少选择一份凭证文件（图片、PDF 或 ZIP）", 400)
    if len(files) > MAX_PREVIEW_FILES:
        raise AccountingError("TOO_MANY_FILES", f"单次最多上传 {MAX_PREVIEW_FILES} 份凭证文件", 400)

    units = await asyncio.to_thread(_expand_input_files, files)
    if len(units) > MAX_PREVIEW_UNITS:
        raise AccountingError(
            "TOO_MANY_FILES",
            f"单次解析最多支持 {MAX_PREVIEW_UNITS} 页/份凭证（当前共 {len(units)} 份），请拆分或分批上传",
            400,
        )

    company_name = await get_real_company_name(company_id, [])
    cutoff_info = await _resolve_cutoff_and_backfill(company_id)
    cutoff_date = cutoff_info["cutoff_date"]
    opening_date = cutoff_info["opening_date"]
    book_start = cutoff_info["book_start"]
    backfill_date = cutoff_info["backfill_date"]

    existing_entries = await list_entries(user_id, company_id, lite=True)
    receipt_entries = [e for e in existing_entries if str(e.get("source") or "") == "receipt_import"]
    existing_receipt_keys: set[str] = set()
    existing_business_keys: set[str] = set()
    for e in receipt_entries:
        r_no = str(e.get("receiptNumber") or "").strip()
        r_code = str(e.get("receiptCode") or "").strip()
        if r_no:
            existing_receipt_keys.add(f"{r_code}:{r_no}" if r_code else r_no)
        m_norm = _normalize_text(str(e.get("merchant") or ""))
        amt_str = _safe_amount_str(e.get("amount"))
        if m_norm and amt_str != "0.00":
            for raw_d in (e.get("occurDate"), e.get("receiptDate")):
                d_str = str(raw_d or "")[:10]
                if d_str:
                    existing_business_keys.add(f"{d_str}:{m_norm}:{amt_str}")

    # 预计算 SHA-256 查已归档附件（覆盖拆页后的单页 PDF 与 ZIP 解压出的文件）
    shas: list[str] = [str(u["sha256"]) for u in units if u.get("sha256")]
    existing_attachments = await _existing_by_sha(company_id, shas)

    sem = asyncio.Semaphore(4)

    async def _process_one(idx: int, unit: dict[str, Any]) -> dict[str, Any]:
        file_name = str(unit.get("file_name") or f"文件{idx + 1}")
        source_file_name = str(unit.get("source_file_name") or file_name)
        source_archive_name = str(unit.get("source_archive_name") or "")
        page_number = unit.get("page_number")
        page_count = unit.get("page_count")

        if unit.get("reject_code"):
            return {
                "index": idx,
                "fileName": file_name,
                "sourceFileName": source_file_name,
                "sourceArchiveName": source_archive_name,
                "pageNumber": page_number,
                "pageCount": page_count,
                "rejected": True,
                "rejectCode": unit["reject_code"],
                "rejectReason": unit.get("reject_reason") or "文件校验失败",
            }

        payload: bytes = unit.get("payload") or b""
        ext = str(unit.get("ext") or _ext_of(file_name))
        digest = str(unit.get("sha256") or (_sha256(payload) if payload else ""))

        if unit.get("data_url"):
            data_url = str(unit["data_url"])
            pdf_text = str(unit.get("pdf_text") or "")
        else:
            try:
                data_url = await asyncio.to_thread(_render_image_to_data_url, ext, payload)
                pdf_text = ""
            except Exception as exc:  # noqa: BLE001
                logger.warning("其他凭证渲染失败 file=%s: %s", file_name, exc)
                return {
                    "index": idx,
                    "fileName": file_name,
                    "sourceFileName": source_file_name,
                    "sourceArchiveName": source_archive_name,
                    "pageNumber": page_number,
                    "pageCount": page_count,
                    "rejected": True,
                    "rejectCode": "RENDER_FAILED",
                    "rejectReason": f"无法解析该文件（{exc}），请确认文件未损坏或未加密",
                }

        # 第一道硬拦截：PDF 文本层已明确属于中国内地增值税发票，直接拦截不耗 VLM
        if _detect_vat_invoice_from_text(pdf_text):
            return {
                "index": idx,
                "fileName": file_name,
                "sourceFileName": source_file_name,
                "sourceArchiveName": source_archive_name,
                "pageNumber": page_number,
                "pageCount": page_count,
                "documentKind": "vat_invoice",
                "documentKindLabel": "增值税发票",
                "rejected": True,
                "rejectCode": VAT_INVOICE_REJECT_CODE,
                "rejectReason": VAT_INVOICE_REJECT_REASON,
            }

        async with sem:
            try:
                parsed = await asyncio.to_thread(
                    chat_vision_json,
                    OTHER_RECEIPT_VL_PROMPT,
                    data_url,
                    max_tokens=2048,
                    scene="receipt_import",
                    user_id=user_id,
                    company_id=company_id,
                )
            except AccountingError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("其他凭证视觉识别失败 file=%s: %s", file_name, exc)
                return {
                    "index": idx,
                    "fileName": file_name,
                    "sourceFileName": source_file_name,
                    "sourceArchiveName": source_archive_name,
                    "pageNumber": page_number,
                    "pageCount": page_count,
                    "rejected": True,
                    "rejectCode": "OCR_FAILED",
                    "rejectReason": f"AI 识别失败，请稍后重试（{exc}）",
                }

        if not isinstance(parsed, dict):
            parsed = {}

        raw_kind = str(parsed.get("documentKind") or "").strip().lower()
        # 第二道硬拦截：VLM 识别为增值税发票，直接拦截，不落暂存
        if raw_kind == "vat_invoice":
            return {
                "index": idx,
                "fileName": file_name,
                "sourceFileName": source_file_name,
                "sourceArchiveName": source_archive_name,
                "pageNumber": page_number,
                "pageCount": page_count,
                "documentKind": "vat_invoice",
                "documentKindLabel": str(parsed.get("documentKindLabel") or "增值税发票"),
                "rejected": True,
                "rejectCode": VAT_INVOICE_REJECT_CODE,
                "rejectReason": VAT_INVOICE_REJECT_REASON,
            }

        document_kind = raw_kind if raw_kind in DOCUMENT_KIND_META else "informal_receipt"
        kind_meta = DOCUMENT_KIND_META[document_kind]

        receipt_code = str(parsed.get("receiptCode") or "").strip()
        receipt_number = str(parsed.get("receiptNumber") or "").strip()
        check_code = str(parsed.get("checkCode") or "").strip()
        payer_name = str(parsed.get("payerName") or "").strip()
        payee_name = str(parsed.get("payeeName") or "").strip()
        item_name = str(parsed.get("itemName") or "").strip()
        amount_str = _safe_amount_str(parsed.get("amount"))
        currency = str(parsed.get("currency") or "CNY").strip().upper() or "CNY"
        occur_date = _normalize_date(parsed.get("date"))
        title = str(parsed.get("title") or "").strip()
        if not title:
            parts = [p for p in (payee_name, item_name) if p]
            title = "-".join(parts)[:30] if parts else f"{kind_meta['label']}-{file_name}"
        explanation = str(parsed.get("explanation") or "").strip()
        try:
            confidence = float(parsed.get("confidence") or 0.0)
        except (TypeError, ValueError):
            confidence = 0.0

        warnings: list[str] = []
        is_duplicate = False
        duplicate_type = ""

        # 重复检测（文件 SHA-256 + 业务单据号/日期商户金额）
        if digest and digest in existing_attachments:
            is_duplicate = True
            duplicate_type = "file"
            warnings.append("该文件原件已上传归档过，请确认是否重复入账")
        else:
            r_key = f"{receipt_code}:{receipt_number}" if (receipt_code and receipt_number) else receipt_number
            b_key = f"{occur_date}:{_normalize_text(payee_name)}:{amount_str}"
            if (r_key and r_key in existing_receipt_keys) or (
                occur_date and payee_name and amount_str != "0.00" and b_key in existing_business_keys
            ):
                is_duplicate = True
                duplicate_type = "business"
                warnings.append("账套中已存在同号或同日期金额的其他凭证，请核对是否重复")

        if amount_str == "0.00":
            if page_count and page_count > 1:
                warnings.append("未识别到有效金额（若为上一页账单的明细续页或空白页，请取消勾选或移除）")
            else:
                warnings.append("未识别到有效金额，请核对并手动补填金额后再导入")

        # 交款人抬头一致性提醒（非阻断，允许长名称 1 字 OCR 容错）
        if payer_name and company_name:
            p_norm = _normalize_text(payer_name)
            c_norm = _normalize_text(company_name)
            if p_norm and c_norm and not _is_similar_company_name(p_norm, c_norm):
                warnings.append(
                    f"交款人抬头「{payer_name}」与当前账套公司「{company_name}」不一致，请确认是否由代理机构或个人代缴"
                )

        if currency != "CNY":
            warnings.append(f"识别为外币账单（{currency}），请按实际折算人民币金额核对后入账")

        if document_kind == "informal_receipt":
            warnings.append("普通收据/支付截图不构成所得税税前合规扣除凭证，入账后汇算清缴将自动纳税调增")

        is_pre_opening = False
        cutoff_date_str = ""
        backfill_date_str = ""
        cutoff_kind = ""
        parsed_occur_date = _parse_iso_date(occur_date)
        if cutoff_date is not None and parsed_occur_date is not None and parsed_occur_date < cutoff_date:
            is_pre_opening = True
            cutoff_date_str = cutoff_date.isoformat()
            backfill_date_str = (backfill_date or cutoff_date).isoformat()
            cutoff_kind, cutoff_label = _cutoff_kind_and_label(parsed_occur_date, opening_date, book_start)
            warnings.append(
                f"单据日期 {occur_date} 早于{cutoff_label} {cutoff_date_str}，确认导入时将自动补记入当前开放期"
                f"（{backfill_date_str}）并保留原单据日期；如需按原日期入账，可到「我的 → 主体管理」调整启用日期。"
            )

        staging_token = _stage_file(
            company_id,
            file_name,
            ext,
            payload,
            {
                "documentKind": document_kind,
                "receiptCode": receipt_code,
                "receiptNumber": receipt_number,
                "checkCode": check_code,
                "payerName": payer_name,
                "payeeName": payee_name,
                "itemName": item_name,
                "amount": amount_str,
                "currency": currency,
                "date": occur_date,
                "sourceFileName": source_file_name,
                "sourceArchiveName": source_archive_name,
                "pageNumber": page_number,
                "pageCount": page_count,
            },
        )

        return {
            "index": idx,
            "fileName": file_name,
            "sourceFileName": source_file_name,
            "sourceArchiveName": source_archive_name,
            "pageNumber": page_number,
            "pageCount": page_count,
            "stagingToken": staging_token,
            "rejected": False,
            "rejectCode": "",
            "rejectReason": "",
            "documentKind": document_kind,
            "documentKindLabel": kind_meta["label"],
            "billingStatus": kind_meta["billingStatus"],
            "citDeductible": kind_meta["citDeductible"],
            "receiptCode": receipt_code,
            "receiptNumber": receipt_number,
            "checkCode": check_code,
            "payerName": payer_name,
            "payeeName": payee_name,
            "itemName": item_name,
            "amount": amount_str,
            "currency": currency,
            "occurDate": occur_date,
            "category": "其他支出",
            "categorySource": "fallback",
            "title": title,
            "confidence": round(confidence, 2),
            "explanation": explanation,
            "isDuplicate": is_duplicate,
            "duplicateType": duplicate_type,
            "isPreOpening": is_pre_opening,
            "cutoffDate": cutoff_date_str,
            "backfillDate": backfill_date_str,
            "cutoffKind": cutoff_kind,
            "isClosedPeriod": False,
            "closedPeriod": "",
            "backfillTargetPeriod": "",
            "crossQuarter": False,
            "crossYear": False,
            "closedPeriodBlocked": False,
            "closedPeriodBlockReason": "",
            "warnings": warnings,
            "_sha256": digest,
        }

    items = list(await asyncio.gather(*(_process_one(idx, u) for idx, u in enumerate(units))))

    # 同批内（含多页 PDF 与 ZIP 解压后）按固定顺序做批内重复检测
    seen_batch_shas: set[str] = set()
    seen_batch_receipt_keys: set[str] = set()
    seen_batch_business_keys: set[str] = set()
    for item in items:
        item_sha = str(item.pop("_sha256", "") or "")
        if item.get("rejected"):
            continue
        r_code = str(item.get("receiptCode") or "").strip()
        r_no = str(item.get("receiptNumber") or "").strip()
        r_key = f"{r_code}:{r_no}" if (r_code and r_no) else r_no
        occur_d = str(item.get("occurDate") or "").strip()
        payee = str(item.get("payeeName") or "").strip()
        amt_s = str(item.get("amount") or "0.00")
        b_key = (
            f"{occur_d}:{_normalize_text(payee)}:{amt_s}"
            if (occur_d and payee and amt_s != "0.00")
            else ""
        )
        is_batch_dup = (
            (item_sha and item_sha in seen_batch_shas)
            or (r_key and r_key in seen_batch_receipt_keys)
            or (b_key and b_key in seen_batch_business_keys)
        )
        if is_batch_dup and not item.get("isDuplicate"):
            item["isDuplicate"] = True
            item["duplicateType"] = "batch"
            item.setdefault("warnings", []).append(
                "本次上传中存在相同原件或同号/同金额日期的重复凭证，请核对是否重复"
            )
        if item_sha:
            seen_batch_shas.add(item_sha)
        if r_key:
            seen_batch_receipt_keys.add(r_key)
        if b_key:
            seen_batch_business_keys.add(b_key)
    closed_candidates = [
        item
        for item in items
        if not item.get("rejected")
        and not item.get("isPreOpening")
        and _parse_iso_date(str(item.get("occurDate") or "")) is not None
    ]
    if closed_candidates:
        from db.session import session_scope
        from services.period_resolution_service import preview_closed_period_backfill

        month_cache: dict[str, dict[str, Any]] = {}
        async with session_scope() as session:
            for item in closed_candidates:
                occur_date = str(item.get("occurDate") or "")
                month_key = occur_date[:7]
                info = month_cache.get(month_key)
                if info is None:
                    info = await preview_closed_period_backfill(session, company_id, occur_date)
                    month_cache[month_key] = info
                if not info.get("is_closed_period"):
                    continue
                closed_period = str(info.get("closed_period") or month_key)
                target_period = str(info.get("target_period") or "")
                blocked = bool(info.get("blocked"))
                block_reason = str(info.get("block_reason") or "")
                item["isClosedPeriod"] = True
                item["closedPeriod"] = closed_period
                item["backfillTargetPeriod"] = target_period
                item["crossQuarter"] = bool(info.get("cross_quarter"))
                item["crossYear"] = bool(info.get("cross_year"))
                item["closedPeriodBlocked"] = blocked
                item["closedPeriodBlockReason"] = block_reason
                item_warnings = item.setdefault("warnings", [])
                if blocked:
                    if block_reason:
                        item_warnings.append(block_reason)
                else:
                    item_warnings.append(
                        f"单据日期 {occur_date} 所属期间 {closed_period} 已关账，"
                        f"确认导入后将自动补记入当前开放期（{target_period}），保留原单据日期并写入补记台账；"
                        f"若 {closed_period} 尚未报税，也可先反结账后再导入。"
                    )

    rejected_count = sum(1 for item in items if item.get("rejected"))
    vat_rejected_count = sum(1 for item in items if item.get("rejectCode") == VAT_INVOICE_REJECT_CODE)
    return {
        "items": items,
        "total": len(items),
        "validCount": len(items) - rejected_count,
        "rejectedCount": rejected_count,
        "vatRejectedCount": vat_rejected_count,
    }


_FALLBACK_RECEIPT_CATEGORIES = ("其他支出", "管理费用-其他")


async def _resolve_receipt_category(
    *,
    item: dict[str, Any],
    kind_meta: dict[str, Any],
    payer_name: str,
    payee_name: str,
    item_name: str,
    title: str,
    remark: str,
    amt: Decimal,
    company_name: str,
    user_id: str,
    company_id: str,
    classify_cache: dict[tuple[str, str, str, str], dict[str, Any]],
) -> tuple[str, str, str]:
    """解析其他入账凭证的支出分类：显式非兜底分类优先，否则走带行业口诀的 classify_invoice。"""
    raw_category = str(item.get("category") or "").strip()
    raw_source = str(item.get("categorySource") or "").strip()
    if (
        raw_category
        and raw_category in CATEGORY_TO_ACCOUNT
        and _category_fits_direction(raw_category, "expense")
        and raw_category not in _FALLBACK_RECEIPT_CATEGORIES
        and raw_source != "fallback"
    ):
        return raw_category, "manual", "其他入账凭证导入时已指定分类"

    cache_key = (
        payee_name,
        item_name or title,
        str(kind_meta.get("label") or ""),
        remark,
    )
    suggestion = classify_cache.get(cache_key)
    if suggestion is None:
        classify_row = {
            "buyer_name": payer_name,
            "seller_name": payee_name,
            "item_name": item_name or title,
            "amount": money_text(amt),
            "total_amount": money_text(amt),
            "direction": "expense",
            "remark": "；".join(p for p in (str(kind_meta.get("label") or ""), remark) if p),
        }
        try:
            suggestion = await classify_invoice(
                classify_row,
                company_name,
                user_id=user_id,
                company_id=company_id,
            )
        except AccountingError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("其他凭证分类建议失败，回落其他支出: %s", exc)
            suggestion = {}
        classify_cache[cache_key] = suggestion if isinstance(suggestion, dict) else {}

    suggested_cat = str((suggestion or {}).get("category") or "").strip()
    suggested_reason = str((suggestion or {}).get("reason") or "").strip()
    if (
        suggested_cat
        and suggested_cat in CATEGORY_TO_ACCOUNT
        and _category_fits_direction(suggested_cat, "expense")
        and suggested_cat not in _FALLBACK_RECEIPT_CATEGORIES
    ):
        source = "rule" if suggested_reason.startswith("品名") else "llm"
        return suggested_cat, source, suggested_reason or "结合行业与票据信息自动建议"

    return "其他支出", "fallback", "其他入账凭证导入，待第二步确认分类"


async def confirm_receipt_import(
    company_id: str,
    user_id: str,
    items: list[dict[str, Any]],
) -> dict[str, Any]:
    """确认导入其他入账凭证：生成待付款费用草稿（借费用 / 贷 2241）并绑定原始附件。"""
    if not items:
        raise AccountingError("EMPTY_ITEMS", "请至少选择一条凭证进行导入", 400)

    # 确认入口再次硬拦截增值税发票，防止绕过预览直接调用接口
    for item in items:
        if str(item.get("documentKind") or "").strip().lower() == "vat_invoice":
            raise AccountingError(VAT_INVOICE_REJECT_CODE, VAT_INVOICE_REJECT_REASON, 422)

    cutoff_info = await _resolve_cutoff_and_backfill(company_id)
    cutoff_date = cutoff_info["cutoff_date"]
    opening_date = cutoff_info["opening_date"]
    book_start = cutoff_info["book_start"]
    backfill_date = cutoff_info["backfill_date"]

    company_name = await get_real_company_name(company_id, [])
    classify_cache: dict[tuple[str, str, str, str], dict[str, Any]] = {}

    created_entries: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    warnings: list[str] = []
    backfilled_count = 0
    closed_period_backfilled_count = 0
    closed_period_from_months: set[str] = set()
    closed_period_to_months: set[str] = set()

    for idx, item in enumerate(items):
        file_name = str(item.get("fileName") or f"第{idx + 1}条")
        raw_kind = str(item.get("documentKind") or "informal_receipt").strip().lower()
        if raw_kind not in DOCUMENT_KIND_META:
            raw_kind = "informal_receipt"
        kind_meta = DOCUMENT_KIND_META[raw_kind]

        try:
            amt = money(str(item.get("amount") or "0").replace(",", "").strip() or "0")
        except Exception:  # noqa: BLE001
            amt = ZERO
        if amt <= ZERO:
            errors.append({"index": idx, "fileName": file_name, "error": "金额必须大于 0"})
            continue

        orig_occur_date = _normalize_date(item.get("occurDate") or item.get("date"))
        if not orig_occur_date:
            orig_occur_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")

        payee_name = str(item.get("payeeName") or item.get("merchant") or "").strip()
        payer_name = str(item.get("payerName") or "").strip()
        item_name = str(item.get("itemName") or "").strip()
        receipt_code = str(item.get("receiptCode") or "").strip()
        receipt_number = str(item.get("receiptNumber") or "").strip()
        check_code = str(item.get("checkCode") or "").strip()
        currency = str(item.get("currency") or "CNY").strip().upper() or "CNY"
        remark = str(item.get("remark") or "").strip()
        title = str(item.get("title") or "").strip()
        if not title:
            parts = [p for p in (payee_name, item_name) if p]
            title = "-".join(parts)[:30] if parts else f"{kind_meta['label']}"

        category, category_source, category_reason = await _resolve_receipt_category(
            item=item,
            kind_meta=kind_meta,
            payer_name=payer_name,
            payee_name=payee_name,
            item_name=item_name,
            title=title,
            remark=remark,
            amt=amt,
            company_name=company_name,
            user_id=user_id,
            company_id=company_id,
            classify_cache=classify_cache,
        )

        posting_date = orig_occur_date
        is_backfill = False
        parsed_occur_date = _parse_iso_date(orig_occur_date)
        if cutoff_date is not None and parsed_occur_date is not None and parsed_occur_date < cutoff_date:
            is_backfill = True
            posting_date = (backfill_date or cutoff_date).isoformat()
            if not title.startswith("[补记前期未入账]"):
                title = f"[补记前期未入账] {title}"
            backfill_note = f"补记前期未入账（原单据日期 {orig_occur_date}）"
            if backfill_note not in remark:
                remark = f"{remark}；{backfill_note}" if remark else backfill_note

        billing_status = kind_meta["billingStatus"]
        tax_deductible = is_tax_deductible(
            category,
            "expense",
            billing_status=billing_status,
            has_invoice_number=False,
            document_kind=raw_kind,
        )

        # 构造待付款费用分录：借 费用科目 / 贷 2241 其他应付款-待付款
        hint = get_voucher_hint("expense", category, amt, "company_account")
        if hint.get("credit"):
            hint["credit"] = [
                {**line, "accountCode": "2241", "accountName": "其他应付款-待付款"}
                for line in hint["credit"]
            ]

        if receipt_number:
            dedup_fp = f"rcpt:{receipt_code}:{receipt_number}" if receipt_code else f"rcpt:{receipt_number}"
        else:
            dedup_fp = f"rcpt:{orig_occur_date}:{_normalize_text(payee_name)}:{money_text(amt)}:{uuid4().hex[:6]}"

        entry_data: dict[str, Any] = {
            "title": title,
            "amount": money_text(amt),
            "direction": "expense",
            "category": category,
            "categorySource": category_source,
            "categoryReason": category_reason,
            "occurDate": posting_date,
            "receiptDate": orig_occur_date,
            "merchant": payee_name,
            "source": "receipt_import",
            "documentKind": raw_kind,
            "documentKindLabel": kind_meta["label"],
            "receiptCode": receipt_code,
            "receiptNumber": receipt_number,
            "checkCode": check_code,
            "payerName": payer_name,
            "itemName": item_name,
            "currency": currency,
            "billingStatus": billing_status,
            "taxDeductible": tax_deductible,
            "isPendingInvoice": True,
            "payer": "company_account",
            "remark": remark,
            "dedupFingerprint": dedup_fp,
            "voucherLines": hint,
        }
        if is_backfill:
            entry_data["backfillPriorPeriod"] = True

        try:
            save_kwargs: dict[str, Any] = {
                "user_id": user_id,
                "company_id": company_id,
                "trusted_voucher": True,
            }
            if not is_backfill:
                save_kwargs["allow_backfill"] = True
                save_kwargs["backfill_reason"] = f"迟到凭证跨期补记（原单据日期 {orig_occur_date}）"
            saved = await save_entry(entry_data, **save_kwargs)
        except AccountingError as exc:
            errors.append({
                "index": idx,
                "fileName": file_name,
                "error": str(exc),
                "errorCode": exc.code,
            })
            continue
        except Exception as exc:  # noqa: BLE001
            errors.append({"index": idx, "fileName": file_name, "error": str(exc)})
            continue

        if is_backfill and cutoff_date is not None and parsed_occur_date is not None:
            backfilled_count += 1
            _, cutoff_label = _cutoff_kind_and_label(parsed_occur_date, opening_date, book_start)
            warnings.append(
                f"「{file_name}」单据日期 {orig_occur_date} 早于{cutoff_label} {cutoff_date.isoformat()}，"
                f"已自动补记入当前开放期（{posting_date}）并保留原单据日期。"
            )
        elif not is_backfill and saved.get("isBackfill"):
            closed_period_backfilled_count += 1
            from_m = str(saved.get("backfillFromPeriod") or "")
            to_m = str(saved.get("period") or "")
            if from_m:
                closed_period_from_months.add(from_m)
            if to_m:
                closed_period_to_months.add(to_m)
            warnings.append(
                f"「{file_name}」单据日期 {orig_occur_date} 所属期间 {from_m} 已关账，"
                f"已补记入 {to_m} 并保留原单据日期。"
            )

        entry_id = str(saved.get("id") or "")
        attachment_info: dict[str, Any] | None = None
        staging_token = str(item.get("stagingToken") or "").strip()
        if entry_id and staging_token:
            staged = _load_staged_file(company_id, staging_token)
            if staged is not None:
                staged_name, _ext, staged_bytes, parsed_meta = staged
                try:
                    attachment_info = await attach_bytes_to_entry(
                        company_id,
                        user_id,
                        entry_id,
                        kind_meta["attachmentType"],
                        staged_name,
                        staged_bytes,
                        parsed_json={
                            **parsed_meta,
                            "documentKind": raw_kind,
                            "documentKindLabel": kind_meta["label"],
                            "receiptCode": receipt_code,
                            "receiptNumber": receipt_number,
                            "checkCode": check_code,
                            "receiptDate": orig_occur_date,
                        },
                        period=str(saved.get("period") or posting_date[:7])[:7],
                        source="receipt_import",
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("其他凭证原件挂载失败 entry=%s: %s", entry_id, exc)
                finally:
                    _remove_staged_file(company_id, staging_token)

        created_entries.append({
            **saved,
            "attachment": attachment_info,
        })

    return {
        "imported": len(created_entries),
        "total": len(items),
        "backfilledCount": backfilled_count,
        "closedPeriodBackfilledCount": closed_period_backfilled_count,
        "closedPeriodFromMonths": sorted(closed_period_from_months),
        "closedPeriodToMonths": sorted(closed_period_to_months),
        "warnings": warnings,
        "entries": created_entries,
        "errors": errors,
    }


def _parse_month_start(raw: str | None) -> date | None:
    text = str(raw or "").strip()[:7]
    if not text or not re.match(r"^\d{4}-\d{2}$", text):
        return None
    try:
        year, month = (int(part) for part in text.split("-", 1))
        return date(year, month, 1)
    except ValueError:
        return None


async def list_receipt_imports(
    company_id: str,
    *,
    month_from: str | None = None,
    month_to: str | None = None,
    document_kind: str | None = None,
    posting: str | None = None,
    keyword: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    """查询「其他入账凭证」台账（仅读 source=receipt_import 活凭证，与 invoices 隔离）。"""
    from sqlalchemy import select
    from db.models import Attachment, JournalEntry, SourceTransaction
    from db.session import session_scope

    safe_page = max(1, int(page or 1))
    safe_page_size = min(200, max(1, int(page_size or 20)))
    start_period = _parse_month_start(month_from)
    end_period = _parse_month_start(month_to)
    kind_filter = str(document_kind or "").strip().lower()
    posting_filter = str(posting or "").strip().lower()
    kw = str(keyword or "").strip().lower()

    async with session_scope() as session:
        stmt = (
            select(JournalEntry, SourceTransaction.source_type)
            .outerjoin(SourceTransaction, SourceTransaction.id == JournalEntry.source_transaction_id)
            .where(
                JournalEntry.company_id == company_id,
                JournalEntry.entry_type == "standard",
                JournalEntry.status != "reversed",
            )
            .order_by(
                JournalEntry.period_start.desc(),
                JournalEntry.occurred_on.desc(),
                JournalEntry.created_at.desc(),
            )
        )
        if start_period is not None:
            stmt = stmt.where(JournalEntry.period_start >= start_period)
        if end_period is not None:
            stmt = stmt.where(JournalEntry.period_start <= end_period)
        if posting_filter == "pending":
            stmt = stmt.where(JournalEntry.status.in_(("draft", "pending_review")))
        elif posting_filter == "posted":
            stmt = stmt.where(JournalEntry.status == "posted")

        rows = (await session.execute(stmt)).all()

        filtered: list[tuple[dict[str, Any], Decimal, bool]] = []
        for entry, source_type in rows:
            metadata = entry.metadata_json if isinstance(entry.metadata_json, dict) else {}
            if source_type != "receipt_import" and str(metadata.get("source") or "") != "receipt_import":
                continue

            raw_kind = str(metadata.get("documentKind") or "informal_receipt").strip().lower()
            if raw_kind not in DOCUMENT_KIND_META:
                raw_kind = "informal_receipt"
            if kind_filter and raw_kind != kind_filter:
                continue

            kind_meta = DOCUMENT_KIND_META[raw_kind]
            try:
                amt = abs(money(metadata.get("amount") or ZERO))
            except Exception:  # noqa: BLE001
                amt = ZERO
            cit_deductible = bool(kind_meta["citDeductible"])
            merchant = str(metadata.get("merchant") or metadata.get("payeeName") or "").strip()
            payer_name = str(metadata.get("payerName") or "").strip()
            receipt_code = str(metadata.get("receiptCode") or "").strip()
            receipt_number = str(metadata.get("receiptNumber") or "").strip()
            item_name = str(metadata.get("itemName") or "").strip()
            title = str(entry.summary or metadata.get("title") or "").strip()
            remark = str(metadata.get("remark") or "").strip()

            if kw:
                haystack = " ".join(
                    (merchant, payer_name, receipt_number, receipt_code, title, item_name, remark)
                ).lower()
                if kw not in haystack:
                    continue

            row_payload: dict[str, Any] = {
                "id": entry.id,
                "entryId": entry.id,
                "occurDate": entry.occurred_on.isoformat(),
                "receiptDate": str(metadata.get("receiptDate") or entry.occurred_on.isoformat()),
                "period": entry.period_start.strftime("%Y-%m"),
                "isBackfill": bool(metadata.get("isBackfill")),
                "backfillFromPeriod": str(metadata.get("backfillFromPeriod") or ""),
                "documentKind": raw_kind,
                "documentKindLabel": str(metadata.get("documentKindLabel") or kind_meta["label"]),
                "citDeductible": cit_deductible,
                "billingStatus": str(metadata.get("billingStatus") or kind_meta["billingStatus"]),
                "receiptCode": receipt_code,
                "receiptNumber": receipt_number,
                "merchant": merchant,
                "payerName": payer_name,
                "itemName": item_name,
                "title": title,
                "category": str(metadata.get("category") or ""),
                "amount": money_text(amt),
                "currency": str(metadata.get("currency") or "CNY"),
                "voucherStatus": entry.status,
                "voucherRef": entry.voucher_no or "",
                "remark": remark,
                "attachments": [],
            }
            filtered.append((row_payload, amt, cit_deductible))

        total_amount = ZERO
        deductible_count = 0
        deductible_amount = ZERO
        non_deductible_count = 0
        non_deductible_amount = ZERO
        for _, amt, is_deductible in filtered:
            total_amount += amt
            if is_deductible:
                deductible_count += 1
                deductible_amount += amt
            else:
                non_deductible_count += 1
                non_deductible_amount += amt

        total = len(filtered)
        offset = (safe_page - 1) * safe_page_size
        page_items = [row for row, _, _ in filtered[offset : offset + safe_page_size]]

        if page_items:
            page_entry_ids = [item["entryId"] for item in page_items]
            att_rows = (
                await session.execute(
                    select(Attachment)
                    .where(
                        Attachment.company_id == company_id,
                        Attachment.journal_entry_id.in_(page_entry_ids),
                        Attachment.status == "active",
                    )
                    .order_by(Attachment.created_at.asc())
                )
            ).scalars().all()
            att_by_entry: dict[str, list[dict[str, Any]]] = {}
            for att in att_rows:
                eid = str(att.journal_entry_id or "")
                att_by_entry.setdefault(eid, []).append(
                    {
                        "id": att.id,
                        "fileName": att.file_name,
                        "fileExt": att.file_ext,
                        "sizeBytes": int(att.size_bytes or 0),
                        "documentType": att.document_type,
                    }
                )
            for item in page_items:
                item["attachments"] = att_by_entry.get(item["entryId"], [])

    return {
        "items": page_items,
        "total": total,
        "page": safe_page,
        "pageSize": safe_page_size,
        "summary": {
            "totalCount": total,
            "totalAmount": money_text(total_amount),
            "deductibleCount": deductible_count,
            "deductibleAmount": money_text(deductible_amount),
            "nonDeductibleCount": non_deductible_count,
            "nonDeductibleAmount": money_text(non_deductible_amount),
        },
    }
