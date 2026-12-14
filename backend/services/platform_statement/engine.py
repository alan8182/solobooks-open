# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""通用对账单解析引擎：文件 + 声明式 Profile → 规范行。

只做「文件 → 规范行」，不写库、不生成凭证；导入管线接入走后续阶段。
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Sequence

from core.money import MoneyError, ZERO, money
from services.platform_statement.profiles import (
    build_column_index,
    get_profile,
    locate_sheet,
    match_profile,
    normalize_text,
)
from services.platform_statement.reader import SheetData, StatementReadError, read_tabular
from services.platform_statement.types import (
    COUNTED_KINDS,
    KIND_REFUND,
    KIND_SALE,
    KIND_UNKNOWN,
    KIND_VOID,
    StatementParseResult,
    StatementRow,
    StatementTotals,
)

# 引擎使用的规范字段（Profile 的 columns 只允许这些键）
CANONICAL_FIELDS = (
    "occurred_at",
    "settled_at",
    "settlement_batch",
    "order_no",
    "merchant_order_no",
    "trade_no",
    "refund_no",
    "gross_amount",
    "fee_amount",
    "net_amount",
    "channel",
    "status",
    "store",
    "merchant_account",
    "description",
)

REQUIRED_FIELDS = ("occurred_at", "gross_amount")
FEE_TOLERANCE = Decimal("0.01")
DEFAULT_FOOTER_KEYWORDS = (
    "合计",
    "总计",
    "小计",
    "汇总",
    "统计",
    "笔数",
    "总笔数",
    "合计金额",
    "total",
    "subtotal",
    "summary",
)


class StatementParseError(ValueError):
    """无法识别或解析对账单。"""


class _RowError(ValueError):
    """单行数据有问题，收集到 errors 后继续解析。"""


def detect_statement_profile(
    content: bytes,
    filename: str,
    *,
    extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
) -> str:
    """返回能识别该文件的模板 key；识别不了抛 ``StatementParseError``。"""
    sheets = read_tabular(content, filename)
    matched = match_profile(sheets, filename, extra_profiles=extra_profiles)
    if matched is None:
        raise StatementParseError(
            "无法识别该对账单格式，可点击「AI 自动适配此平台」生成解析模板"
        )
    return matched[0]


def parse_statement(
    content: bytes,
    *,
    filename: str,
    profile: Optional[str] = None,
    template: Optional[Dict[str, Any]] = None,
    extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
    include_raw: bool = True,
) -> StatementParseResult:
    """解析对账单，返回规范行、错误与汇总。支持直接传入内存 template 做 Dry-Run。"""
    sheets = read_tabular(content, filename)

    if template is not None:
        located = locate_sheet(template, sheets)
        if located is None:
            raise StatementParseError(
                f"文件结构与模板「{template.get('label') or template.get('key') or '自定义'}」不匹配："
                "找不到包含必需表头的工作表"
            )
        sheet_index, header_index = located
    elif profile:
        template = get_profile(profile, extra_profiles=extra_profiles)
        located = locate_sheet(template, sheets)
        if located is None:
            raise StatementParseError(
                f"文件结构与模板「{template.get('label') or profile}」不匹配："
                "找不到包含必需表头的工作表"
            )
        sheet_index, header_index = located
    else:
        matched = match_profile(sheets, filename, extra_profiles=extra_profiles)
        if matched is None:
            raise StatementParseError(
                "无法识别该对账单格式，可点击「AI 自动适配此平台」生成解析模板"
            )
        matched_key, sheet_index, header_index = matched
        template = get_profile(matched_key, extra_profiles=extra_profiles)

    sheet = sheets[sheet_index]
    header_row = sheet.rows[header_index]
    column_index = build_column_index(header_row, template, CANONICAL_FIELDS)
    missing = [field for field in REQUIRED_FIELDS if field not in column_index]
    if missing:
        raise StatementParseError(
            f"模板缺少必需列：{'、'.join(missing)}；实际表头：{_header_preview(header_row)}"
        )

    header_names = {
        index: _text(cell)
        for index, cell in enumerate(header_row)
        if _text(cell)
    }
    transforms = template.get("transforms") or {}
    status_map = {
        normalize_text(raw): str(kind)
        for raw, kind in (transforms.get("status_map") or {}).items()
    }
    refund_keywords = [str(item) for item in transforms.get("refund_keywords") or []]
    negative_is_refund = bool(transforms.get("negative_is_refund", True))
    default_zero_fee = bool(transforms.get("default_zero_fee", False))
    date_formats = [str(item) for item in transforms.get("date_formats") or []]
    amount_strip = [str(item) for item in transforms.get("amount_strip") or []]
    raw_footer_keywords = transforms.get("skip_footer_keywords")
    if raw_footer_keywords is None:
        footer_keywords = list(DEFAULT_FOOTER_KEYWORDS)
    else:
        footer_keywords = [str(item) for item in raw_footer_keywords if str(item).strip()]
    dedup_fields = [
        str(item)
        for item in (template.get("dedup") or {}).get("fields") or ["order_no"]
    ]

    result = StatementParseResult(
        profile_key=str(template.get("key") or ""),
        profile_label=str(template.get("label") or ""),
        filename=filename,
        sheet_title=sheet.title,
        header_row=header_index + 1,
    )
    totals = StatementTotals()
    unknown_statuses: set[str] = set()

    for row_offset, raw_row in enumerate(sheet.rows[header_index + 1 :], start=header_index + 2):
        if _row_is_blank(raw_row):
            continue
        if _row_is_repeated_header(raw_row, header_row):
            continue
        if footer_keywords and _row_is_footer_or_summary(raw_row, footer_keywords):
            continue
        try:
            row = _build_row(
                raw_row=raw_row,
                row_number=row_offset,
                column_index=column_index,
                status_map=status_map,
                refund_keywords=refund_keywords,
                negative_is_refund=negative_is_refund,
                default_zero_fee=default_zero_fee,
                date_formats=date_formats,
                amount_strip=amount_strip,
                dedup_fields=dedup_fields,
                header_names=header_names,
                include_raw=include_raw,
                warnings=result.warnings,
            )
        except _RowError as exc:
            result.errors.append({"row": row_offset, "reason": str(exc)})
            continue

        if row.kind == KIND_UNKNOWN:
            unknown_statuses.add(row.status_raw)
            result.warnings.append(
                f"第 {row_offset} 行状态「{row.status_raw}」未在模板中定义，未计入汇总"
            )
        result.rows.append(row)

        totals.row_count += 1
        if row.kind == KIND_SALE:
            totals.sale_count += 1
        elif row.kind == KIND_REFUND:
            totals.refund_count += 1
        elif row.kind == KIND_VOID:
            totals.void_count += 1
        elif row.kind == KIND_UNKNOWN:
            totals.unknown_count += 1

        if row.kind in COUNTED_KINDS:
            totals.gross_amount = money(totals.gross_amount + row.gross_amount)
            totals.fee_amount = money(totals.fee_amount + row.fee_amount)
            totals.net_amount = money(totals.net_amount + row.net_amount)
            if row.kind == KIND_SALE:
                totals.sales_amount = money(totals.sales_amount + row.gross_amount)
            else:
                totals.refund_amount = money(totals.refund_amount + row.refund_amount)

    result.totals = totals
    result.unknown_statuses = sorted(unknown_statuses)
    dates = sorted(row.occurred_date for row in result.rows if row.occurred_date)
    if dates:
        result.date_from = dates[0]
        result.date_to = dates[-1]
    return result


def _build_row(
    *,
    raw_row: Sequence[Any],
    row_number: int,
    column_index: Dict[str, int],
    status_map: Dict[str, str],
    refund_keywords: List[str],
    negative_is_refund: bool,
    default_zero_fee: bool,
    date_formats: List[str],
    amount_strip: List[str],
    dedup_fields: List[str],
    header_names: Dict[int, str],
    include_raw: bool,
    warnings: List[str],
) -> StatementRow:
    def cell(field: str) -> Any:
        index = column_index.get(field)
        if index is None or index >= len(raw_row):
            return None
        return raw_row[index]

    occurred_at = _parse_datetime(cell("occurred_at"), date_formats)
    if not occurred_at:
        raise _RowError("交易时间无法解析")

    gross_raw = _parse_amount(cell("gross_amount"), amount_strip)
    if gross_raw is None:
        raise _RowError("交易金额为空或无法解析")

    status_raw = _text(cell("status")).strip()
    kind = _classify_kind(
        status_raw=status_raw,
        gross=gross_raw,
        status_map=status_map,
        refund_keywords=refund_keywords,
        negative_is_refund=negative_is_refund,
        row_number=row_number,
        warnings=warnings,
    )

    gross = gross_raw
    refund_amount = ZERO
    if kind == KIND_REFUND:
        gross = money(-abs(gross_raw))
        refund_amount = money(abs(gross_raw))

    fee_raw = _parse_amount(cell("fee_amount"), amount_strip)
    net_raw = _parse_amount(cell("net_amount"), amount_strip)
    if kind == KIND_REFUND:
        if fee_raw is not None:
            fee_raw = money(-abs(fee_raw))
        if net_raw is not None:
            # 个别平台退款行的结算金额仍以正数展示，统一转为负数
            net_raw = money(-abs(net_raw))

    if fee_raw is None and net_raw is not None:
        fee = money(gross - net_raw)
        net = net_raw
        fee_source = "derived"
    elif fee_raw is not None and net_raw is None:
        fee = fee_raw
        net = money(gross - fee)
        fee_source = "provided"
    elif fee_raw is not None and net_raw is not None:
        fee = fee_raw
        net = net_raw
        fee_source = "provided"
        if abs(money(gross - fee) - net) > FEE_TOLERANCE:
            warnings.append(
                f"第 {row_number} 行手续费与结算金额不一致："
                f"gross({gross}) - fee({fee}) ≠ net({net})，按账单原值保留"
            )
    elif default_zero_fee:
        fee = ZERO
        net = gross
        fee_source = "default_zero"
    else:
        raise _RowError("手续费与结算金额同时缺失，无法确定结算净额")

    dedup_key = _dedup_key(raw_row, column_index, dedup_fields, kind, row_number)

    raw: Dict[str, str] = {}
    if include_raw:
        for index, value in enumerate(raw_row):
            name = header_names.get(index)
            if name and _text(value):
                raw[name] = _text(value)

    return StatementRow(
        kind=kind,
        occurred_at=occurred_at,
        occurred_date=occurred_at[:10],
        settled_at=_parse_datetime(cell("settled_at"), date_formats, required=False),
        settlement_batch=_clean_id(cell("settlement_batch")),
        order_no=_clean_id(cell("order_no")),
        merchant_order_no=_clean_id(cell("merchant_order_no")),
        trade_no=_clean_id(cell("trade_no")),
        refund_no=_clean_id(cell("refund_no")),
        gross_amount=gross,
        refund_amount=refund_amount,
        fee_amount=fee,
        net_amount=net,
        fee_source=fee_source,
        channel=_text(cell("channel")).strip(),
        status_raw=status_raw,
        store=_text(cell("store")).strip(),
        merchant_account=_text(cell("merchant_account")).strip(),
        description=_text(cell("description")).strip(),
        dedup_key=dedup_key,
        raw=raw,
    )


def _classify_kind(
    *,
    status_raw: str,
    gross: Decimal,
    status_map: Dict[str, str],
    refund_keywords: List[str],
    negative_is_refund: bool,
    row_number: int,
    warnings: List[str],
) -> str:
    kind = status_map.get(normalize_text(status_raw))
    if kind is None:
        if status_raw and any(keyword in status_raw for keyword in refund_keywords):
            kind = KIND_REFUND
        elif status_raw:
            kind = KIND_UNKNOWN
        else:
            kind = KIND_REFUND if gross < ZERO else KIND_SALE
            warnings.append(f"第 {row_number} 行缺少交易状态，按金额符号推断为 {kind}")

    if kind == KIND_SALE and negative_is_refund and gross < ZERO:
        warnings.append(
            f"第 {row_number} 行状态「{status_raw}」与负数金额矛盾，按退款处理"
        )
        kind = KIND_REFUND
    return kind


def _clean_id(value: Any) -> str:
    """清理 Excel 导出单号常见的防科学计数法前缀（\t、'、`）。"""
    return _text(value).strip().lstrip("`'\t").strip()


def _dedup_key(
    raw_row: Sequence[Any],
    column_index: Dict[str, int],
    dedup_fields: List[str],
    kind: str,
    row_number: int,
) -> str:
    parts: List[str] = []
    for field in dedup_fields:
        index = column_index.get(field)
        value = _clean_id(raw_row[index]) if index is not None and index < len(raw_row) else ""
        parts.append(value)
    base = "|".join(parts)
    if not base.strip("|"):
        raise _RowError("缺少去重键字段（订单号），无法防重")
    return f"refund:{base}" if kind == KIND_REFUND else base


def _parse_datetime(value: Any, formats: List[str], *, required: bool = True) -> str:
    if value is None:
        if required:
            return ""
        return ""
    if isinstance(value, datetime):
        has_time = value.hour or value.minute or value.second
        return value.strftime("%Y-%m-%d %H:%M:%S" if has_time else "%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")

    text = unicodedata.normalize("NFKC", _text(value)).strip()
    if not text:
        return ""
    for fmt in formats:
        try:
            parsed = datetime.strptime(text, fmt)
            has_time = "%H" in fmt or " " in text
            return parsed.strftime("%Y-%m-%d %H:%M:%S" if has_time else "%Y-%m-%d")
        except ValueError:
            continue
    if re.fullmatch(r"\d{8}", text):
        try:
            return datetime.strptime(text, "%Y%m%d").strftime("%Y-%m-%d")
        except ValueError:
            pass
    try:
        parsed = datetime.fromisoformat(text)
        has_time = parsed.hour or parsed.minute or parsed.second
        return parsed.strftime("%Y-%m-%d %H:%M:%S" if has_time else "%Y-%m-%d")
    except ValueError:
        return "" if not required else ""


def _parse_amount(value: Any, amount_strip: List[str]) -> Optional[Decimal]:
    if value is None:
        return None
    if isinstance(value, bool):
        raise _RowError("金额列是布尔值")
    if isinstance(value, (int, float, Decimal)):
        try:
            return money(value)
        except MoneyError as exc:
            raise _RowError(f"金额无法解析：{value!r}") from exc

    text = unicodedata.normalize("NFKC", _text(value)).strip()
    if not text:
        return None
    negative = text.startswith("(") and text.endswith(")")
    if negative:
        text = text[1:-1]
    for char in amount_strip:
        text = text.replace(char, "")
    text = "".join(text.split())
    if not text:
        return None
    try:
        parsed = money(text)
    except (MoneyError, InvalidOperation) as exc:
        raise _RowError(f"金额无法解析：{value!r}") from exc
    return money(-parsed) if negative else parsed


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        has_time = value.hour or value.minute or value.second
        return value.strftime("%Y-%m-%d %H:%M:%S" if has_time else "%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 1e15:
            return str(int(value))
        return repr(value)
    return str(value).strip()


def _row_is_blank(row: Sequence[Any]) -> bool:
    return all(not _text(cell).strip() for cell in row)


def _row_is_repeated_header(row: Sequence[Any], header_row: Sequence[Any]) -> bool:
    if len(row) < len(header_row):
        return False
    cells = [normalize_text(_text(cell)) for cell in row[: len(header_row)]]
    expected = [normalize_text(_text(cell)) for cell in header_row]
    return cells == expected


def _row_is_footer_or_summary(row: Sequence[Any], footer_keywords: Sequence[str]) -> bool:
    """跳过表格尾部的合计/汇总/小计/统计说明行，避免产生无意义解析报错。"""
    non_empty = [normalize_text(_text(cell)) for cell in row if _text(cell).strip()]
    if not non_empty:
        return True
    first = non_empty[0]
    for kw in footer_keywords:
        norm_kw = normalize_text(kw)
        if not norm_kw:
            continue
        if first == norm_kw or first.startswith(f"{norm_kw}:") or first.startswith(f"{norm_kw}："): 
            return True
        if first.startswith(norm_kw) and len(first) <= len(norm_kw) + 4:
            return True
    return False


def _header_preview(header_row: Sequence[Any], limit: int = 12) -> str:
    names = [_text(cell) for cell in header_row if _text(cell)]
    preview = "、".join(names[:limit])
    return f"{preview}…" if len(names) > limit else preview
