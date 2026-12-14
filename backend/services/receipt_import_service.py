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
from services.invoice_service import get_real_company_name
from services.llm import chat_vision_json
from services.ocr import OTHER_RECEIPT_VL_PROMPT
from services.tax_rules import is_tax_deductible

logger = logging.getLogger(__name__)

ALLOWED_RECEIPT_EXTS = {"pdf", "png", "jpg", "jpeg", "webp", "heic", "heif"}
MAX_PREVIEW_FILES = 20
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


def _render_to_data_url(ext: str, payload: bytes) -> tuple[str, str]:
    """将 PDF 首页或图片（含 HEIC）归一化为 VLM 可读的 base64 data URL，同时返回 PDF 文本层（若有）。"""
    pdf_text = ""
    if ext == "pdf":
        import fitz  # PyMuPDF

        doc = fitz.open(stream=payload, filetype="pdf")
        try:
            if doc.page_count == 0:
                raise ValueError("PDF 文件无有效页面")
            page = doc[0]
            pdf_text = str(page.get_text() or "")
            rect = page.rect
            max_side = max(rect.width, rect.height, 1.0)
            scale = min(2.0, 2000.0 / max_side)
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
            png_bytes = pix.tobytes("png")
        finally:
            doc.close()
        b64 = base64.b64encode(png_bytes).decode("ascii")
        return f"data:image/png;base64,{b64}", pdf_text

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
    return f"data:image/jpeg;base64,{b64}", ""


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
    """批量上传其他入账凭证（图片/PDF）进行识别预览，严禁单张增值税发票通过。"""
    if not files:
        raise AccountingError("EMPTY_FILES", "请至少选择一份凭证文件（图片或 PDF）", 400)
    if len(files) > MAX_PREVIEW_FILES:
        raise AccountingError("TOO_MANY_FILES", f"单次最多上传 {MAX_PREVIEW_FILES} 份凭证文件", 400)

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

    # 预计算 SHA-256 查已归档附件
    shas: list[str] = []
    for f in files:
        payload = f.get("payload") or b""
        if payload:
            shas.append(_sha256(payload))
    existing_attachments = await _existing_by_sha(company_id, shas)

    sem = asyncio.Semaphore(4)

    async def _process_one(idx: int, source: dict[str, Any]) -> dict[str, Any]:
        file_name = os.path.basename(str(source.get("file_name") or "")) or f"文件{idx + 1}"
        payload: bytes = source.get("payload") or b""
        ext = _ext_of(file_name)

        if ext not in ALLOWED_RECEIPT_EXTS:
            return {
                "index": idx,
                "fileName": file_name,
                "rejected": True,
                "rejectCode": "UNSUPPORTED_FILE_TYPE",
                "rejectReason": f"暂不支持 .{ext or '未知'} 格式，请上传 PDF 或 PNG/JPG/WEBP/HEIC 图片",
            }
        if not payload:
            return {
                "index": idx,
                "fileName": file_name,
                "rejected": True,
                "rejectCode": "EMPTY_FILE",
                "rejectReason": "文件内容为空，请重新选择",
            }
        if len(payload) > MAX_ATTACHMENT_BYTES:
            return {
                "index": idx,
                "fileName": file_name,
                "rejected": True,
                "rejectCode": "FILE_TOO_LARGE",
                "rejectReason": f"文件大小超过 {MAX_ATTACHMENT_BYTES // (1024 * 1024)}MB 上限",
            }

        try:
            data_url, pdf_text = await asyncio.to_thread(_render_to_data_url, ext, payload)
        except Exception as exc:  # noqa: BLE001
            logger.warning("其他凭证渲染失败 file=%s: %s", file_name, exc)
            return {
                "index": idx,
                "fileName": file_name,
                "rejected": True,
                "rejectCode": "RENDER_FAILED",
                "rejectReason": f"无法解析该文件（{exc}），请确认文件未损坏或未加密",
            }

        # 第一道硬拦截：PDF 文本层已明确属于中国内地增值税发票，直接拦截不耗 VLM
        if _detect_vat_invoice_from_text(pdf_text):
            return {
                "index": idx,
                "fileName": file_name,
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
        digest = _sha256(payload)
        if digest in existing_attachments:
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
            },
        )

        return {
            "index": idx,
            "fileName": file_name,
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
            "warnings": warnings,
        }

    items = await asyncio.gather(*(_process_one(idx, f) for idx, f in enumerate(files)))
    rejected_count = sum(1 for item in items if item.get("rejected"))
    vat_rejected_count = sum(1 for item in items if item.get("rejectCode") == VAT_INVOICE_REJECT_CODE)
    return {
        "items": list(items),
        "total": len(items),
        "validCount": len(items) - rejected_count,
        "rejectedCount": rejected_count,
        "vatRejectedCount": vat_rejected_count,
    }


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

    created_entries: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    warnings: list[str] = []
    backfilled_count = 0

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

        raw_category = str(item.get("category") or "").strip()
        if raw_category and raw_category in CATEGORY_TO_ACCOUNT:
            category = raw_category
        else:
            category = "其他支出"
        is_fallback_category = (not raw_category) or category in ("其他支出", "管理费用-其他")
        category_source = "fallback" if is_fallback_category else "manual"
        category_reason = (
            "其他入账凭证导入，待第二步确认分类"
            if is_fallback_category
            else "其他入账凭证导入时已指定分类"
        )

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
            saved = await save_entry(
                entry_data,
                user_id=user_id,
                company_id=company_id,
                trusted_voucher=True,
            )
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
                        period=posting_date[:7],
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
        "warnings": warnings,
        "entries": created_entries,
        "errors": errors,
    }
