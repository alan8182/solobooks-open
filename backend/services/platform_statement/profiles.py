# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""声明式对账单模板（Profile）的加载、校验、匹配与表头定位。

Profile 是 JSON 文件，内置模板放在 ``builtin_profiles/`` 下随代码发布；
租户自定义模板存库（``platform_bill_profiles``），与内置模板共用同一份结构。

匹配规则（按优先级）：

1. 文件扩展名在 ``match.extensions`` 内（未配置则不限制）；
2. 某个工作表中能在前 ``header_scan_rows`` 行内找到包含全部
   ``required_headers``、且满足 ``any_of`` 任一组的表头行；
3. 若文件名命中 ``keywords``，在同分候选里优先。

表头比较统一做 NFKC 规范化，忽略全半角、大小写与所有空白。
"""
from __future__ import annotations

import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from services.platform_statement.reader import SheetData, file_extension

PROFILE_DIR = Path(__file__).resolve().parent / "builtin_profiles"

# 与系统专用适配器或路由保留字冲突的 key 禁止作为自定义模板 key
RESERVED_PROFILE_KEYS = frozenset({"wechat", "alipay", "all", "platform", "bank", "other"})
PROFILE_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,47}$")
ALLOWED_COLUMN_FIELDS = frozenset({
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
})
ALLOWED_STATUS_KINDS = frozenset({"sale", "refund", "void"})


class ProfileError(ValueError):
    pass


def normalize_text(value: Any) -> str:
    """表头/状态词比较口径：NFKC + 去空白 + 小写。"""
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value))
    return "".join(text.split()).lower()


def validate_profile_dict(data: Any, *, allow_reserved: bool = False) -> Dict[str, Any]:
    """校验并规范化声明式 Profile JSON，供内置加载、AI 生成与租户落库共用。"""
    if not isinstance(data, dict):
        raise ProfileError("模板必须是一个 JSON 对象")

    key = str(data.get("key") or "").strip().lower()
    if not PROFILE_KEY_RE.fullmatch(key):
        raise ProfileError("模板 key 必须为 2~48 位小写字母、数字或下划线，且以字母开头")
    if not allow_reserved and key in RESERVED_PROFILE_KEYS:
        raise ProfileError(f"模板 key「{key}」为系统保留标识，请换一个名称")

    label = str(data.get("label") or "").strip()
    if not label or len(label) > 40:
        raise ProfileError("模板名称（label）不能为空且不能超过 40 个字符")

    raw_columns = data.get("columns")
    if not isinstance(raw_columns, dict) or not raw_columns:
        raise ProfileError("模板缺少 columns 字段映射")
    columns: Dict[str, List[str]] = {}
    for field, aliases in raw_columns.items():
        if field not in ALLOWED_COLUMN_FIELDS:
            continue
        if isinstance(aliases, str):
            alias_list = [aliases.strip()] if aliases.strip() else []
        elif isinstance(aliases, list):
            alias_list = [str(item).strip() for item in aliases if str(item).strip()]
        else:
            alias_list = []
        if alias_list:
            columns[field] = alias_list
    for req_field in ("occurred_at", "gross_amount"):
        if req_field not in columns:
            raise ProfileError(f"模板 columns 缺少必需字段：{req_field}")

    raw_match = data.get("match") if isinstance(data.get("match"), dict) else {}
    raw_sheet = raw_match.get("sheet") if isinstance(raw_match.get("sheet"), dict) else {}
    required_headers = [
        str(item).strip()
        for item in (raw_sheet.get("required_headers") or [])
        if str(item).strip()
    ]
    if not required_headers:
        required_headers = [columns["occurred_at"][0], columns["gross_amount"][0]]
    any_of: List[List[str]] = []
    for group in raw_sheet.get("any_of") or []:
        if isinstance(group, list):
            cleaned = [str(item).strip() for item in group if str(item).strip()]
            if cleaned:
                any_of.append(cleaned)
    extensions = [
        str(ext).strip().lower().lstrip(".")
        for ext in (raw_match.get("extensions") or ["xlsx", "csv", "tsv"])
        if str(ext).strip()
    ]
    keywords = [
        str(kw).strip()
        for kw in (raw_match.get("keywords") or [label, key])
        if str(kw).strip()
    ]
    header_scan_rows = int(raw_sheet.get("header_scan_rows") or 20)
    header_scan_rows = max(1, min(header_scan_rows, 100))

    raw_transforms = data.get("transforms") if isinstance(data.get("transforms"), dict) else {}
    raw_status_map = (
        raw_transforms.get("status_map")
        if isinstance(raw_transforms.get("status_map"), dict)
        else {}
    )
    status_map: Dict[str, str] = {}
    for raw_status, kind in raw_status_map.items():
        s_key = str(raw_status).strip()
        s_val = str(kind).strip().lower()
        if s_key and s_val in ALLOWED_STATUS_KINDS:
            status_map[s_key] = s_val
    date_formats = [
        str(item).strip()
        for item in (
            raw_transforms.get("date_formats")
            or ["%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d", "%Y年%m月%d日"]
        )
        if str(item).strip()
    ]
    amount_strip = [
        str(item)
        for item in (raw_transforms.get("amount_strip") or ["¥", "￥", ",", "，"])
        if str(item)
    ]
    refund_keywords = [
        str(item).strip()
        for item in (raw_transforms.get("refund_keywords") or ["退款"])
        if str(item).strip()
    ]
    footer_keywords = [
        str(item).strip()
        for item in (raw_transforms.get("footer_keywords") or [])
        if str(item).strip()
    ]
    transforms: Dict[str, Any] = {
        "date_formats": date_formats,
        "amount_strip": amount_strip,
        "status_map": status_map,
        "refund_keywords": refund_keywords,
        "negative_is_refund": bool(raw_transforms.get("negative_is_refund", True)),
        "default_zero_fee": bool(raw_transforms.get("default_zero_fee", False)),
    }
    if footer_keywords:
        transforms["footer_keywords"] = footer_keywords

    raw_dedup = data.get("dedup") if isinstance(data.get("dedup"), dict) else {}
    dedup_fields = [
        str(item).strip()
        for item in (raw_dedup.get("fields") or ["order_no"])
        if str(item).strip() in ALLOWED_COLUMN_FIELDS
    ] or ["order_no"]

    raw_accounting = data.get("accounting") if isinstance(data.get("accounting"), dict) else {}
    accounting = {
        "clearing_code": str(raw_accounting.get("clearing_code") or "1012099").strip() or "1012099",
        "clearing_name": str(raw_accounting.get("clearing_name") or "其他平台待结算").strip() or "其他平台待结算",
        "source": str(raw_accounting.get("source") or f"{key}_bill").strip() or f"{key}_bill",
        "settlement_source": str(
            raw_accounting.get("settlement_source") or f"{key}_settlement"
        ).strip() or f"{key}_settlement",
        "supports_partner_detail": bool(raw_accounting.get("supports_partner_detail", True)),
    }

    raw_recon = data.get("reconciliation") if isinstance(data.get("reconciliation"), dict) else {}
    bank_keywords = [
        str(item).strip()
        for item in (raw_recon.get("bank_keywords") or [label])
        if str(item).strip()
    ]

    raw_period = data.get("period") if isinstance(data.get("period"), dict) else {}
    sheet_title_regex = str(raw_period.get("sheet_title_regex") or "").strip()
    if sheet_title_regex:
        try:
            re.compile(sheet_title_regex)
        except re.error as exc:
            raise ProfileError(f"period.sheet_title_regex 正则语法有误：{exc}") from exc

    version = int(data.get("version") or 1)
    result: Dict[str, Any] = {
        "key": key,
        "label": label,
        "version": max(1, version),
        "match": {
            "extensions": extensions,
            "keywords": keywords,
            "sheet": {
                "required_headers": required_headers,
                "any_of": any_of,
                "header_scan_rows": header_scan_rows,
            },
        },
        "columns": columns,
        "transforms": transforms,
        "dedup": {"fields": dedup_fields},
        "accounting": accounting,
        "reconciliation": {"bank_keywords": bank_keywords},
        "currency": str(data.get("currency") or "CNY").strip() or "CNY",
    }
    if sheet_title_regex:
        result["period"] = {"sheet_title_regex": sheet_title_regex}
    return result


@lru_cache(maxsize=1)
def load_builtin_profiles() -> Dict[str, Dict[str, Any]]:
    profiles: Dict[str, Dict[str, Any]] = {}
    for path in sorted(PROFILE_DIR.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ProfileError(f"内置模板 {path.name} 解析失败") from exc
        key = str(data.get("key") or "").strip()
        if not key or not isinstance(data.get("columns"), dict):
            raise ProfileError(f"内置模板 {path.name} 缺少 key 或 columns")
        if key in profiles:
            raise ProfileError(f"内置模板 key 重复：{key}")
        profiles[key] = data
    return profiles


def merge_profiles(
    extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Dict[str, Any]]:
    """合并内置模板与租户自定义模板（同 key 以租户模板优先）。"""
    merged = dict(load_builtin_profiles())
    if extra_profiles:
        merged.update(extra_profiles)
    return merged


def get_profile(
    key: str,
    *,
    extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    all_profiles = merge_profiles(extra_profiles)
    profile = all_profiles.get(key)
    if profile is None:
        available = "、".join(sorted(all_profiles)) or "无"
        raise ProfileError(f"未知的对账单模板：{key}（可用：{available}）")
    return profile


def find_header_row(
    rows: Sequence[Sequence[Any]],
    required: Sequence[str],
    any_of: Sequence[Sequence[str]],
    scan_rows: int,
) -> Optional[int]:
    """在工作表前 ``scan_rows`` 行内定位表头行，返回 0-based 行号。"""
    required_set = {normalize_text(item) for item in required}
    groups = [{normalize_text(alias) for alias in group} for group in any_of if group]
    for index, row in enumerate(rows[:scan_rows]):
        cells = {normalize_text(cell) for cell in row if normalize_text(cell)}
        if not required_set.issubset(cells):
            continue
        if all(cells & group for group in groups):
            return index
    return None


def locate_sheet(
    profile: Dict[str, Any],
    sheets: Sequence[SheetData],
) -> Optional[Tuple[int, int]]:
    """按 Profile 的匹配规则找到（工作表序号, 表头行号）；找不到返回 None。"""
    match = profile.get("match") or {}
    sheet_rule = match.get("sheet") or {}
    required = [str(item) for item in sheet_rule.get("required_headers") or []]
    any_of = [[str(alias) for alias in group] for group in sheet_rule.get("any_of") or []]
    scan_rows = int(sheet_rule.get("header_scan_rows") or 20)
    for sheet_index, sheet in enumerate(sheets):
        header_index = find_header_row(sheet.rows, required, any_of, scan_rows)
        if header_index is not None:
            return sheet_index, header_index
    return None


def _extension_allowed(profile: Dict[str, Any], filename: str) -> bool:
    extensions = (profile.get("match") or {}).get("extensions")
    if not extensions:
        return True
    allowed = {str(item).lower().lstrip(".") for item in extensions}
    return file_extension(filename) in allowed


def match_profile(
    sheets: Sequence[SheetData],
    filename: str,
    *,
    extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Optional[Tuple[str, int, int]]:
    """自动识别模板，返回（模板 key, 工作表序号, 表头行号）。"""
    all_profiles = merge_profiles(extra_profiles)
    filename_hit_keys = [
        key
        for key, profile in all_profiles.items()
        if any(
            normalize_text(keyword) in normalize_text(filename)
            for keyword in (profile.get("match") or {}).get("keywords") or []
        )
    ]

    candidates: List[Tuple[int, int, str, int, int]] = []
    for key, profile in all_profiles.items():
        if not _extension_allowed(profile, filename):
            continue
        located = locate_sheet(profile, sheets)
        if located is None:
            continue
        # 已晋升为全局标准模板的旧租户私有副本降权：保留给老凭证反查，但新上传文件优先命中标准模板
        promoted_penalty = 1 if profile.get("_promoted_legacy") else 0
        # 文件名命中关键词的候选排前面
        priority = 0 if key in filename_hit_keys else 1
        candidates.append((promoted_penalty, priority, key, located[0], located[1]))

    if not candidates:
        return None
    candidates.sort()
    _, _, key, sheet_index, header_index = candidates[0]
    return key, sheet_index, header_index


def column_aliases(profile: Dict[str, Any], field: str) -> List[str]:
    aliases = profile.get("columns", {}).get(field)
    if not aliases:
        return []
    if isinstance(aliases, str):
        return [aliases]
    return [str(item) for item in aliases]


def build_column_index(
    header_row: Sequence[Any],
    profile: Dict[str, Any],
    fields: Iterable[str],
) -> Dict[str, int]:
    """按别名把规范字段映射到表头列下标；取最左匹配。"""
    header_lookup: Dict[str, int] = {}
    for index, cell in enumerate(header_row):
        key = normalize_text(cell)
        if key and key not in header_lookup:
            header_lookup[key] = index

    index: Dict[str, int] = {}
    for field in fields:
        for alias in column_aliases(profile, field):
            position = header_lookup.get(normalize_text(alias))
            if position is not None:
                index[field] = position
                break
    return index
