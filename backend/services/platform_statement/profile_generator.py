# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""AI 一次生成声明式对账单 Profile + 实时试跑预览。

核心原则：
- AI 只在「首次遇到新平台」时调用一次，且只发送脱敏/截断后的表头与少量样本行；
- 生成的 JSON 必须经过 ``validate_profile_dict`` 严格校验，并用完整文件走确定性引擎试跑；
- 日常账单解析完全不调 LLM，由保存后的确定性 Profile 执行。
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Dict, List, Optional

from services.llm import chat_text_json
from services.platform_statement.engine import (
    StatementParseError,
    parse_statement,
)
from services.platform_statement.profiles import (
    ProfileError,
    validate_profile_dict,
)
from services.platform_statement.reader import (
    SUPPORTED_EXTENSIONS,
    file_extension,
    read_tabular,
)

_MAX_SAMPLE_SHEETS = 2
_MAX_SAMPLE_ROWS = 20
_MAX_SAMPLE_COLS = 18
_MAX_CELL_LEN = 48

_PROFILE_GEN_SYSTEM_PROMPT = """你是一名中国企业财税与对账单数据工程专家。
用户会上传一份第三方收单/聚合支付/电商平台导出的对账单前几行样本（JSON 格式）。
请只输出一个符合 SoloBooks 声明式对账单引擎 Schema 的 JSON 对象（不要解释、不要 Markdown 代码块）。

目标 Schema：
{
  "key": "小写英文平台标识，2~32位，仅限 a-z0-9_，如 lakala / shouqianba / fuyou / meituan",
  "label": "平台中文名称，如 拉卡拉 / 收钱吧 / 富友支付",
  "version": 1,
  "match": {
    "extensions": ["xlsx", "csv", "tsv"],
    "keywords": ["平台中文名", "英文名或文件名关键词"],
    "sheet": {
      "required_headers": ["能唯一标识该表头行的 3~4 个核心列名，必须与样本表头完全一致"],
      "any_of": [["可选：补充区分列，如手续费/结算金额"]],
      "header_scan_rows": 20
    }
  },
  "columns": {
    "occurred_at": ["交易时间列名"],
    "settled_at": ["结算/入账日期列名（可选）"],
    "order_no": ["平台订单号/流水号列名"],
    "merchant_order_no": ["商户订单号列名（可选）"],
    "trade_no": ["渠道交易号列名（可选）"],
    "refund_no": ["退款单号列名（可选）"],
    "gross_amount": ["交易金额/订单金额列名"],
    "fee_amount": ["手续费列名（如账单有）"],
    "net_amount": ["结算金额/实收净额列名（如账单有）"],
    "channel": ["支付方式/渠道列名（可选）"],
    "status": ["交易状态列名（可选）"],
    "store": ["门店名称列名（可选）"],
    "description": ["商品描述/备注列名（可选）"]
  },
  "transforms": {
    "date_formats": ["%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d"],
    "amount_strip": ["¥", "￥", ",", "，"],
    "status_map": {
      "样本中表示收款成功的状态原文": "sale",
      "样本中表示退款的状态原文": "refund",
      "样本中表示失败/关闭的状态原文": "void"
    },
    "refund_keywords": ["退款"],
    "negative_is_refund": true,
    "default_zero_fee": false
  },
  "dedup": {
    "fields": ["order_no"]
  },
  "accounting": {
    "clearing_code": "1012099",
    "clearing_name": "其他平台待结算",
    "supports_partner_detail": true
  },
  "reconciliation": {
    "bank_keywords": ["银行流水摘要里可能出现的该平台名称或清算主体关键词"]
  },
  "currency": "CNY"
}

严格要求：
1. columns 中的列名必须逐字取自样本里的真实表头；occurred_at、gross_amount 必填。
2. 如果样本既没有手续费列也没有结算净额列，请把 transforms.default_zero_fee 设为 true；否则为 false。
3. dedup.fields 必须是 columns 里已映射的字段（优先 order_no，没有则用 trade_no 或 merchant_order_no）。
4. key 不能是 wechat / alipay / all / platform / bank / other。
5. 只返回合法 JSON 对象。"""


def _guessed_filename(content: bytes, filename: str) -> str:
    if file_extension(filename or "") in SUPPORTED_EXTENSIONS:
        return filename
    return "statement.xlsx" if content[:2] == b"PK" else "statement.csv"


def _extract_file_sample(content: bytes, filename: str) -> Dict[str, Any]:
    """抽取轻量表头与样本行供 LLM 分析，避免发送大文件。"""
    sheets = read_tabular(content, _guessed_filename(content, filename))
    sampled_sheets: List[Dict[str, Any]] = []
    for sheet in sheets[:_MAX_SAMPLE_SHEETS]:
        rows_preview: List[List[str]] = []
        for raw_row in sheet.rows[:_MAX_SAMPLE_ROWS]:
            cells = [
                str(cell).strip()[:_MAX_CELL_LEN] if cell is not None else ""
                for cell in raw_row[:_MAX_SAMPLE_COLS]
            ]
            if any(cells):
                rows_preview.append(cells)
        sampled_sheets.append({
            "title": sheet.title,
            "totalRows": len(sheet.rows),
            "sampleRows": rows_preview,
        })
    return {
        "filename": filename or "statement",
        "sheets": sampled_sheets,
    }


def _slugify_key(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_]+", "_", str(raw or "").strip().lower()).strip("_")
    if cleaned and not cleaned[0].isalpha():
        cleaned = f"p_{cleaned}"
    return cleaned[:48]


def dry_run_profile(
    content: bytes,
    filename: str,
    profile_data: Dict[str, Any],
    *,
    sample_limit: int = 10,
) -> Dict[str, Any]:
    """校验 Profile JSON 并在完整上传文件上试跑解析，返回结构化预览。"""
    validated = validate_profile_dict(profile_data)
    guessed = _guessed_filename(content, filename)
    parse_error = ""
    preview: Dict[str, Any]
    try:
        result = parse_statement(
            content,
            filename=guessed,
            template=validated,
            include_raw=False,
        )
        preview = {
            "ok": True,
            "sheetTitle": result.sheet_title,
            "headerRow": result.header_row,
            "dateFrom": result.date_from,
            "dateTo": result.date_to,
            "totals": result.totals.to_dict(),
            "totalRows": len(result.rows),
            "sampleRows": [row.to_dict(include_raw=False) for row in result.rows[:sample_limit]],
            "warnings": result.warnings[:20],
            "errors": result.errors[:20],
            "unknownStatuses": result.unknown_statuses,
        }
    except StatementParseError as exc:
        parse_error = str(exc)
        preview = {
            "ok": False,
            "error": parse_error,
            "sheetTitle": "",
            "headerRow": 0,
            "dateFrom": "",
            "dateTo": "",
            "totals": {},
            "totalRows": 0,
            "sampleRows": [],
            "warnings": [],
            "errors": [],
            "unknownStatuses": [],
        }
    return {
        "profile": validated,
        "preview": preview,
    }


async def generate_profile_with_ai(
    content: bytes,
    filename: str,
    *,
    company_id: str = "",
    user_id: str = "",
    hint_label: str = "",
    hint_key: str = "",
    hint_bank_keywords: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """调用 LLM 为陌生平台账单一次性生成声明式 Profile 草稿并立即试跑。"""
    sample = _extract_file_sample(content, filename)
    hints: Dict[str, Any] = {}
    if hint_label.strip():
        hints["label"] = hint_label.strip()
    if hint_key.strip():
        hints["key"] = _slugify_key(hint_key)
    if hint_bank_keywords:
        cleaned_kw = [str(k).strip() for k in hint_bank_keywords if str(k).strip()]
        if cleaned_kw:
            hints["bank_keywords"] = cleaned_kw

    user_message = json.dumps(
        {"hints": hints, "sample": sample},
        ensure_ascii=False,
        indent=2,
    )

    raw_draft = await asyncio.to_thread(
        chat_text_json,
        _PROFILE_GEN_SYSTEM_PROMPT,
        user_message,
        retry_on_parse=True,
        temperature=0.1,
        max_tokens=2048,
        scene="platform_profile_generate",
        user_id=user_id,
        company_id=company_id,
    )
    if not isinstance(raw_draft, dict):
        raise ProfileError("AI 返回的模板格式异常，请重试或手动调整 JSON")

    # 用户显式填写的提示字段优先级高于 AI 猜测
    if hint_label.strip():
        raw_draft["label"] = hint_label.strip()
    if hint_key.strip():
        raw_draft["key"] = _slugify_key(hint_key)
    if hint_bank_keywords:
        cleaned_kw = [str(k).strip() for k in hint_bank_keywords if str(k).strip()]
        if cleaned_kw:
            recon = dict(raw_draft.get("reconciliation") or {})
            recon["bank_keywords"] = cleaned_kw
            raw_draft["reconciliation"] = recon

    return dry_run_profile(content, filename, raw_draft)
