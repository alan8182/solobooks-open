# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""支付宝商家账单解析与导入服务。

支付宝「业务明细」CSV 的口径与微信账单差异较大，解析时全部在这里收口：

- **GBK 编码**、CRLF、列值末尾可能带制表符；
- 文件首尾是 ``#`` 开头的说明/合计行，中间才是 CSV；
- 退款行与原交易**共用支付宝交易号**，靠「退款批次号/请求号」区分，
  且退款行的创建时间是原交易时间，业务日期必须取「完成时间」；
- 「商家实收」已包含平台补贴，「支付宝红包/集分宝/支付宝优惠/券核销」
  是平台补贴，按用户口径**不计入主营业务收入**，贷记营业外收入；
- 「服务费」是负数，入账时转成正数费用；「分润」暂不支持，非零时拦住。
"""
from __future__ import annotations

import asyncio
import csv
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Set
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.money import ZERO, money, money_text
from db.models import PlatformAccountSnapshot, PlatformBillReviewItem
from db.session import session_scope
from services.account_mapper import (
    CATEGORY_TO_ACCOUNT,
    COUNTERPARTY_ACCOUNTS,
    EXPENSE_FALLBACK_ACCOUNT,
    INCOME_FALLBACK_ACCOUNT,
    _normalize_category_alias,
    is_custom_account_override,
    normalize_income_tax_category,
    render_prompt_category_table,
)
from services.accounting_core_service import ensure_tenant
from services.company_entity_service import get_company_entity_type, pays_corporate_income_tax
from services.database import get_conn
from services.entry_service import save_entries_bulk
from services.llm import safe_chat_text_json
from services.platform_bill_common import (
    ALIPAY_CLEARING_CODE,
    load_existing_source_keys,
    parse_money as _money,
    split_revenue_vat as _split_revenue_vat,
)
from services.vat_service import (
    VAT_PAYABLE_ACCOUNT,
    VAT_PAYABLE_ACCOUNT_NAME,
    get_vat_config_by_id,
    is_vat_sales_entry,
)

logger = logging.getLogger(__name__)

ALIPAY_SOURCE = "alipay_bill"
ALIPAY_PLATFORM = "alipay"
ALIPAY_CLEARING_NAME = "支付宝待结算"
ALIPAY_MERCHANT = "支付宝"

REVENUE_CODE = "5001"
REVENUE_NAME = "主营业务收入"
FEE_CODE = "5603002"
FEE_NAME = "财务费用-手续费"
SUBSIDY_CODE = "5301"
SUBSIDY_NAME = "营业外收入"

# 平台补贴列：这些钱由支付宝/活动方承担，商家实收里能看到，但不是销售收入。
_SUBSIDY_COLUMNS = (
    "支付宝红包（元）",
    "集分宝（元）",
    "支付宝优惠（元）",
    "券核销金额（元）",
)

_COL = {
    "trade_no": "支付宝交易号",
    "merchant_order_no": "商户订单号",
    "business_type": "业务类型",
    "product": "商品名称",
    "created_at": "创建时间",
    "completed_at": "完成时间",
    "counterparty": "对方账户",
    "order_amount": "订单金额（元）",
    "received": "商家实收（元）",
    "merchant_discount": "商家优惠（元）",
    "merchant_red": "商家红包消费金额（元）",
    "card_amount": "卡消费金额（元）",
    "refund_ref": "退款批次号/请求号",
    "service_fee": "服务费（元）",
    "profit_share": "分润（元）",
    "remark": "备注",
}

_BUSINESS_TYPES = {"交易": "SUCCESS", "退款": "REFUND"}

_FUND_COL = {
    "account_log_no": "账务流水号",
    "trade_no": "业务流水号",
    "merchant_order_no": "商户订单号",
    "product": "商品名称",
    "occurred_at": "发生时间",
    "counterparty": "对方账号",
    "income": "收入金额（+元）",
    "expense": "支出金额（-元）",
    "balance": "账户余额（元）",
    "channel": "交易渠道",
    "business_type": "业务类型",
    "remark": "备注",
}

_FUND_REFUND_TYPES = frozenset({"交易退款", "退款"})
_FUND_FEE_TYPES = frozenset({"收费", "服务费", "软件服务费", "退费", "退服务费"})

_FUND_REVIEW_CLASSIFY_PROMPT = """你是一位中国小微企业记账助手。下面有一条来自支付宝「资金账单（账务明细）」的待确认资金动账记录。
注意：资金侧科目固定为「1012002 支付宝待结算」，你只需判断另一侧应当记入什么分类/科目，或建议跳过不入账。

## 业务说明优先原则
- 如果输入中包含“用户补充说明”，必须优先按补充说明判断真实业务用途。
- 当补充说明与原始备注、对方账号或业务类型冲突时，以补充说明为准。

## 分类映射表（必须严格遵循）
__CATEGORY_TABLE__

## 支付宝资金账单判断规则
1. **服务费返还 / 技术服务费返还 / 扣款用途为软件服务费**：
   - 如资金流入且说明为淘宝/天猫/阿里云返还「基础软件服务费」「软件服务费」「技术服务费」，应冲减财务费用手续费：
     `action = "record"`, `entryMode = "expense_offset"`, `direction = "expense"`, `category = "银行及金融手续费"`, `accountCode = "5603002"`, `accountName = "财务费用-手续费"`（不计主营收入，不计增值税）。
   - 如资金流出且为平台扣收软件服务费/技术服务费：`action = "record"`, `entryMode = "normal"`, `direction = "expense"`, `category = "银行及金融手续费"`（或 `信息技术服务费` 按用户说明）。
2. **对公银行账户向支付宝充值 / 内部划转**：
   - 若明显是从本企业对公银行账户往支付宝充值，因对公银行流水端通常也会处理资金划转，建议 `action = "skip"`（跳过，避免与对公银行流水重复记账），并在 reason 中提醒核对银行流水。若用户补充说明明确要求在此端补记银行划转，可按 `1002 银行存款` 入账。
3. **老板/股东往来**：
   - 股东个人转入备用金/垫付资金：`direction = "owner_transfer"`, `category = "股东垫付"`, `accountCode = "2241"`, `accountName = "其他应付款"`（不计收入、不计税）。
   - 归还老板垫付款/股东取现：按对应 `owner_transfer` 分类，不计费用。
4. **保证金 / 押金 / 往来退款**：
   - 退回前期押金、保证金、平台验证款：`entryMode = "normal"`, `direction = "income"`, `category = "往来退款"`, `accountCode = "122199"`, `accountName = "其他应收款-待收款项"`（冲减待收款项，不计收入）。
   - 支付押金/保证金：`direction = "expense"`, `category = "往来款"`, `accountCode = "122199"`, `accountName = "其他应收款-待收款项"`。
5. **营业外收入 / 政府补助**：
   - 赔款、违约金等与销售无关收入：`category = "营业外收入"`；政府财政补贴/稳岗返还：`category = "政府补助"`。
6. **销售收入**：
   - 仅当明确为客户购买商品/服务并通过转账付款时，才使用 `主营业务收入` / `其他业务收入`（系统会按纳税人征收率自动价税分离）。
7. **信息不足原则**：
   - 仅见「转账」「代扣款」且无明确用途与补充说明时，严禁乱猜客户销售收入或具体采购科目，设 `confidence <= 0.45`，提示用户补充说明。

## 输出格式（只输出JSON）
{
  "action": "record" 或 "skip",
  "entryMode": "normal" 或 "expense_offset",
  "direction": "income|expense|owner_transfer",
  "category": "用户分类名称",
  "accountCode": "科目代码",
  "accountName": "科目名称",
  "title": "建议的记账标题（简洁易读）",
  "confidence": 0.0-1.0,
  "reason": "一句话说明判断依据或需要用户补充的信息"
}""".replace("__CATEGORY_TABLE__", render_prompt_category_table("bank"))


def _decode_text(content: bytes) -> str:
    """支付宝默认 GBK；仍优先尝试 UTF-8，避免未来改成 UTF-8 后乱码。"""
    for encoding in ("utf-8-sig", "gb18030", "gbk"):
        try:
            text = content.decode(encoding)
        except UnicodeDecodeError:
            continue
        if "�" not in text:
            return text
    return content.decode("gb18030", errors="replace")


def _read_cells(line: str) -> List[str]:
    try:
        return [cell.strip() for cell in next(csv.reader([line]))]
    except csv.Error:
        return [cell.strip() for cell in line.split(",")]


def _parse_cn_date(value: str) -> date | None:
    match = re.search(r"(\d{4})年(\d{1,2})月(\d{1,2})日", value or "")
    if not match:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def _parse_header_meta(lines: List[str]) -> Dict[str, Any]:
    meta: Dict[str, Any] = {"merchant_account": "", "period_start": None, "period_end": None}
    for line in lines:
        if not line.startswith("#"):
            continue
        match = re.search(r"#账号[：:]\s*\[([^\]]+)\]", line)
        if match:
            meta["merchant_account"] = match.group(1).strip()
        match = re.search(r"#起始日期[：:]\s*\[([^\]]+)\]", line)
        if match:
            meta["period_start"] = _parse_cn_date(match.group(1))
        # 终止日期与起始日期在同一行，前面没有 # 前缀
        match = re.search(r"终止日期[：:]\s*\[([^\]]+)\]", line)
        if match:
            meta["period_end"] = _parse_cn_date(match.group(1))
    return meta


def _parse_footer(lines: List[str]) -> Dict[str, Any]:
    """解析 ``#交易合计`` / ``#退款合计``，只用来勾稽，不替代明细汇总。"""
    footer: Dict[str, Any] = {}
    for line in lines:
        match = re.search(
            r"#交易合计[：:]\s*(\d+)\s*笔[，,]\s*商家实收共\s*(-?[\d.]+)\s*元",
            line,
        )
        if match:
            footer["transaction_count"] = int(match.group(1))
            footer["transaction_received"] = _money(match.group(2))
        match = re.search(
            r"#退款合计[：:]\s*(\d+)\s*笔[，,]\s*商家实收退款共\s*(-?[\d.]+)\s*元",
            line,
        )
        if match:
            footer["refund_count"] = int(match.group(1))
            footer["refund_received"] = _money(match.group(2))
    return footer


def _transaction_key(status: str, item: Dict[str, Any]) -> str:
    trade_no = str(item.get("trade_no") or "").strip()
    merchant_order_no = str(item.get("merchant_order_no") or "").strip()
    identity = trade_no or merchant_order_no
    if status == "REFUND":
        refund_ref = str(item.get("refund_ref") or "").strip()
        if refund_ref:
            return f"refund:{identity}:{refund_ref}"
        return f"refund:{identity}:{item.get('occurred_on')}:{item.get('received_amount')}"
    return f"success:{identity}"


async def _load_existing_alipay_keys(company_id: str) -> set[str]:
    return await load_existing_source_keys(
        company_id,
        ALIPAY_SOURCE,
        legacy_fields=("alipay_transaction_key",),
    )


async def _load_existing_alipay_summary_periods(company_id: str) -> List[tuple[str, str]]:
    """已导入的支付宝汇总凭证期间，用于拦截重叠账单，防止同一段时间重复入账。"""
    if not company_id:
        return []
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT payload FROM entries "
            "WHERE company_id = ? "
            "AND json_extract(payload, '$.source') = ? "
            # JSON 布尔的两库表示不同：SQLite json_extract 取出整数 1，PG 取出文本
            # 'true'。`= 1` 在 PG 上永远不命中，重叠拦截静默失效（2026-11-20 实测）。
            # 本服务对该键只写 true、从不写 false/0，用 IS NOT NULL 判存在才可移植。
            "AND (json_extract(payload, '$.is_monthly_summary') IS NOT NULL "
            "OR json_extract(payload, '$.isMonthlySummary') IS NOT NULL)",
            (company_id, ALIPAY_SOURCE),
        )
        rows = await cursor.fetchall()
    except Exception:
        # 静默吞掉方言错误正是这次事故的放大器：查询坏了 → 返回空 → 拦截失效。
        # 必须留痕，否则 PG 上坏掉的 SQL 只会表现为「能重复导入」。
        logger.exception("load_alipay_summary_periods_failed company=%s", company_id)
        return []
    finally:
        await conn.close()

    periods: List[tuple[str, str]] = []
    for row in rows:
        payload = row["payload"]
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
        if not isinstance(payload, dict):
            continue
        start = str(payload.get("billPeriodStart") or "")[:10]
        end = str(payload.get("billPeriodEnd") or "")[:10]
        if start and end:
            periods.append((start, end))
    return periods


async def _has_alipay_detail_in_period(company_id: str, start: str, end: str) -> bool:
    """期间内是否已有逐笔明细凭证（用于阻止「先明细、后汇总」重复入账）。"""
    if not company_id or not start or not end:
        return False
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT 1 FROM entries "
            "WHERE company_id = ? "
            "AND json_extract(payload, '$.source') = ? "
            "AND json_extract(payload, '$.occurDate') >= ? "
            "AND json_extract(payload, '$.occurDate') <= ? "
            # 不能把 json_extract 的结果与整数字面量一起塞进 COALESCE：
            # PG 翻译后是 COALESCE(text, integer)，类型不匹配直接报错
            # （2026-11-20 用户实测 500）。
            # 该键只写 true，逐笔明细不写该键，IS NULL 即「非汇总」。
            "AND json_extract(payload, '$.is_monthly_summary') IS NULL "
            # 资金账单待确认动账（非销售转账/往来/返费）允许与同月销售汇总凭证共存。
            "AND json_extract(payload, '$.is_fund_review') IS NULL "
            "LIMIT 1",
            (company_id, ALIPAY_SOURCE, start, end),
        )
        return await cursor.fetchone() is not None
    finally:
        await conn.close()


def _overlapping_period(
    start: str, end: str, periods: List[tuple[str, str]],
) -> tuple[str, str] | None:
    for period_start, period_end in periods:
        if start <= period_end and period_start <= end:
            return period_start, period_end
    return None


async def _load_existing_alipay_order_history(
    company_id: str,
    order_nos: Set[str],
) -> Dict[str, List[Dict[str, Any]]]:
    """读取已落库的支付宝订单条目，供跨批次退款核销判断使用。"""
    clean_order_nos = {str(order_no).strip() for order_no in order_nos if str(order_no).strip()}
    if not company_id or not clean_order_nos:
        return {}

    rows = []
    conn = await get_conn()
    try:
        ordered = sorted(clean_order_nos)
        for start in range(0, len(ordered), 400):
            batch = ordered[start:start + 400]
            placeholders = ",".join("?" for _ in batch)
            cursor = await conn.execute(
                f"SELECT id, payload FROM entries WHERE company_id = ? "
                f"AND json_extract(payload, '$.source') = ? "
                f"AND json_extract(payload, '$.platform_order_no') IN ({placeholders})",
                (company_id, ALIPAY_SOURCE, *batch),
            )
            rows.extend(await cursor.fetchall())
    finally:
        await conn.close()

    from services.bank_service import get_matched_entry_ids

    matched_entry_ids = await get_matched_entry_ids(company_id)
    history: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        try:
            payload = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        order_no = str(payload.get("platform_order_no") or "").strip()
        if not order_no:
            continue
        entry_id = str(row["id"] or "").strip()
        history.setdefault(order_no, []).append({
            "id": entry_id,
            "payload": payload,
            "bank_matched": entry_id in matched_entry_ids,
        })
    return history


def _historical_order_totals(
    history: Dict[str, List[Dict[str, Any]]],
) -> Dict[str, Dict[str, Decimal]]:
    totals_by_order: Dict[str, Dict[str, Decimal]] = {}
    for order_no, items in history.items():
        seen_keys: set[str] = set()
        totals = totals_by_order.setdefault(order_no, {"success": ZERO, "refund": ZERO})
        for item in items:
            payload = item.get("payload") or {}
            if str(payload.get("direction") or "").strip() != "income":
                continue
            key = str(payload.get("dedupFingerprint") or "").strip()
            fallback = f"legacy:{item.get('id') or ''}"
            dedupe_key = key or fallback
            if dedupe_key in seen_keys:
                continue
            seen_keys.add(dedupe_key)
            amount = _money(payload.get("amount"))
            if key.startswith("refund:") or amount < ZERO:
                totals["refund"] += abs(amount)
            else:
                totals["success"] += amount
    return totals_by_order


def _parse_fund_footer(lines: List[str]) -> Dict[str, Any]:
    """解析资金账单尾部 ``#收入合计`` / ``#支出合计`` 金额，供全表勾稽。"""
    footer: Dict[str, Any] = {}
    for line in lines:
        match = re.search(
            r"#收入合计[：:]\s*(\d+)\s*笔[，,]\s*共\s*(-?[\d.]+)\s*元",
            line,
        )
        if match:
            footer["income_total"] = _money(match.group(2))
        match = re.search(
            r"#支出合计[：:]\s*(\d+)\s*笔[，,]\s*共\s*(-?[\d.]+)\s*元",
            line,
        )
        if match:
            footer["expense_total"] = _money(match.group(2))
    return footer


def _build_period_range(
    meta: Dict[str, Any],
    valid: List[Dict[str, Any]],
    extra_items: List[Dict[str, Any]] | None = None,
) -> tuple[date | None, date | None]:
    period_start = meta.get("period_start")
    period_end = meta.get("period_end")
    if period_end and period_start and period_end > period_start:
        # 文件头的「终止日期」是开区间（如 11-19 00:00:00 表示到 11-18 为止）
        period_end = period_end - timedelta(days=1)

    date_sources = valid if valid else (extra_items or [])
    row_dates = [date.fromisoformat(row["occurred_on"]) for row in date_sources if row.get("occurred_on")]
    if row_dates:
        # 文件头缺失或开区间换算偏一天时，用明细日期兜底，保证期间覆盖全部行
        min_date, max_date = min(row_dates), max(row_dates)
        period_start = min(period_start, min_date) if period_start else min_date
        period_end = max(period_end, max_date) if period_end else max_date
    return period_start, period_end


def _build_summary(
    *,
    bill_type: str,
    meta: Dict[str, Any],
    period_start: date | None,
    period_end: date | None,
    valid: List[Dict[str, Any]],
    success_rows: List[Dict[str, Any]],
    refund_rows: List[Dict[str, Any]],
    gross_sales: Decimal,
    refund_received: Decimal,
    received_net: Decimal,
    subsidy_total: Decimal,
    fee_total: Decimal,
    revenue_total: Decimal,
    net_total: Decimal,
    closing_balance: Decimal | None = None,
    closing_balance_date: str = "",
    monthly_balances: List[Dict[str, str]] | None = None,
) -> Dict[str, Any]:
    summary: Dict[str, Any] = {
        "platform": ALIPAY_PLATFORM,
        "billType": bill_type,
        "periodStart": period_start.isoformat() if period_start else "",
        "periodEnd": period_end.isoformat() if period_end else "",
        "merchantAccount": meta.get("merchant_account") or "",
        "totalCount": len(valid),
        "transactionCount": len(success_rows),
        "refundCount": len(refund_rows),
        "receivedAmount": received_net,
        "refundReceivedAmount": refund_received,
        "subsidyAmount": subsidy_total,
        "feeAmount": fee_total,
        "revenueAmount": revenue_total,
        "netSettledAmount": net_total,
        # 结账向导现有汇总卡直接读这几个键（与微信账单同形）
        "总交易单数": len(valid),
        "订单总金额": gross_sales,
        "退款总金额": abs(refund_received),
        "手续费总金额": fee_total,
        "平台补贴合计": subsidy_total,
        "商家实收合计": received_net,
        "净结算合计": net_total,
    }
    if closing_balance is not None:
        summary["closingBalance"] = money_text(closing_balance)
        summary["closingBalanceDate"] = closing_balance_date
    if monthly_balances:
        summary["monthlyBalances"] = monthly_balances
    return summary


def _parse_alipay_trade_bill(
    lines: List[str],
    header_index: int,
    existing_keys: set[str],
) -> Dict[str, Any]:
    """解析支付宝商家「业务明细（交易账单）」CSV。"""
    header = _read_cells(lines[header_index])
    col_index = {name: idx for idx, name in enumerate(header)}
    required = (
        _COL["trade_no"], _COL["business_type"], _COL["product"],
        _COL["completed_at"], _COL["received"], _COL["service_fee"],
    )
    missing = [name for name in required if name not in col_index]
    if missing:
        raise ValueError(f"支付宝业务明细缺少必需列：{'、'.join(missing)}")

    meta = _parse_header_meta(lines[:header_index])
    footer = _parse_footer(lines[header_index + 1:])

    def cell(cells: List[str], name: str) -> str:
        index = col_index.get(name)
        if index is None or index >= len(cells):
            return ""
        return str(cells[index] or "").strip()

    valid: List[Dict[str, Any]] = []
    errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []

    for offset, line in enumerate(lines[header_index + 1:]):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        row_no = header_index + offset + 2  # 1-based 文件行号，方便用户定位
        cells = _read_cells(line)
        if len(cells) != len(header):
            errors.append({"row": row_no, "reason": f"列数不一致：表头 {len(header)} 列，本行 {len(cells)} 列"})
            continue
        business_type = cell(cells, _COL["business_type"])
        status = _BUSINESS_TYPES.get(business_type)
        if status is None:
            errors.append({"row": row_no, "reason": f"暂不支持的业务类型：{business_type or '空'}"})
            continue

        try:
            product = cell(cells, _COL["product"])
            trade_no = cell(cells, _COL["trade_no"])
            merchant_order_no = cell(cells, _COL["merchant_order_no"])
            created_at = cell(cells, _COL["created_at"])
            completed_at = cell(cells, _COL["completed_at"])
            refund_ref = cell(cells, _COL["refund_ref"])
            remark = cell(cells, _COL["remark"])

            received = _money(cell(cells, _COL["received"]))
            subsidy = sum(
                (_money(cell(cells, column)) for column in _SUBSIDY_COLUMNS),
                ZERO,
            )
            service_fee = _money(cell(cells, _COL["service_fee"]))
            profit_share = _money(cell(cells, _COL["profit_share"]))
            merchant_red = _money(cell(cells, _COL["merchant_red"]))
            card_amount = _money(cell(cells, _COL["card_amount"]))

            if profit_share != ZERO:
                errors.append({"row": row_no, "reason": f"本期存在分润 {profit_share} 元，暂不支持自动记账，请人工处理"})
                continue
            if merchant_red != ZERO or card_amount != ZERO:
                errors.append({
                    "row": row_no,
                    "reason": f"存在商家红包 {merchant_red} 元或卡消费 {card_amount} 元，暂不支持自动记账，请人工处理",
                })
                continue

            if not trade_no and not merchant_order_no:
                errors.append({"row": row_no, "reason": "缺少支付宝交易号与商户订单号，无法去重"})
                continue

            occurred_on = (completed_at or created_at)[:10]
            if not occurred_on:
                errors.append({"row": row_no, "reason": "缺少创建/完成时间，无法确定记账日期"})
                continue

            revenue = _money(received - subsidy)
            fee = _money(-service_fee)
            item: Dict[str, Any] = {
                "platform": ALIPAY_PLATFORM,
                "status": status,
                "transaction_time": created_at,
                "settlement_time": completed_at,
                "date": occurred_on,
                "occurred_on": occurred_on,
                "product_name": product or "支付宝交易",
                "order_amount": received,
                "received_amount": received,
                "refund_amount": abs(received) if status == "REFUND" else ZERO,
                "platform_subsidy": subsidy,
                "revenue_amount": revenue,
                "fee": fee,
                "settled_amount": _money(received - fee),
                "net_settled_amount": _money(received - fee),
                "order_no": trade_no or merchant_order_no,
                "trade_no": trade_no,
                "merchant_order_no": merchant_order_no,
                "refund_ref": refund_ref,
                "remark": remark,
                "raw": {
                    "business_type": business_type,
                    "order_amount": str(_money(cell(cells, _COL["order_amount"]))),
                    "merchant_discount": str(_money(cell(cells, _COL["merchant_discount"]))),
                },
            }
            item["dedupFingerprint"] = _transaction_key(status, item)
            item["alipay_transaction_key"] = item["dedupFingerprint"]
            item["platform_order_no"] = item["order_no"]
            item["is_duplicate"] = item["dedupFingerprint"] in existing_keys
            valid.append(item)
        except (ValueError, TypeError) as exc:
            errors.append({"row": row_no, "reason": str(exc)})

    success_rows = [row for row in valid if row["status"] == "SUCCESS"]
    refund_rows = [row for row in valid if row["status"] == "REFUND"]
    gross_sales = sum((_money(row["received_amount"]) for row in success_rows), ZERO)
    refund_received = sum((_money(row["received_amount"]) for row in refund_rows), ZERO)
    received_net = _money(gross_sales + refund_received)
    subsidy_total = sum((_money(row["platform_subsidy"]) for row in valid), ZERO)
    fee_total = sum((_money(row["fee"]) for row in valid), ZERO)
    revenue_total = _money(received_net - subsidy_total)
    net_total = _money(received_net - fee_total)

    period_start, period_end = _build_period_range(meta, valid)
    summary = _build_summary(
        bill_type="trade",
        meta=meta,
        period_start=period_start,
        period_end=period_end,
        valid=valid,
        success_rows=success_rows,
        refund_rows=refund_rows,
        gross_sales=gross_sales,
        refund_received=refund_received,
        received_net=received_net,
        subsidy_total=subsidy_total,
        fee_total=fee_total,
        revenue_total=revenue_total,
        net_total=net_total,
    )

    if "transaction_count" in footer and footer["transaction_count"] != len(success_rows):
        warnings.append({
            "reason": f"文件尾部交易合计 {footer['transaction_count']} 笔，明细解析 {len(success_rows)} 笔",
        })
    if "transaction_received" in footer and footer["transaction_received"] != gross_sales:
        warnings.append({
            "reason": f"文件尾部商家实收合计 {footer['transaction_received']}，明细汇总 {gross_sales}",
        })
    if "refund_count" in footer and footer["refund_count"] != len(refund_rows):
        warnings.append({
            "reason": f"文件尾部退款合计 {footer['refund_count']} 笔，明细解析 {len(refund_rows)} 笔",
        })
    if "refund_received" in footer and footer["refund_received"] != refund_received:
        warnings.append({
            "reason": f"文件尾部退款实收合计 {footer['refund_received']}，明细汇总 {refund_received}",
        })

    return {
        "platform": ALIPAY_PLATFORM,
        "valid": valid,
        "review_items": [],
        "errors": errors,
        "warnings": warnings,
        "summary": summary,
        "total": len(valid),
    }


def _parse_alipay_fund_bill(
    lines: List[str],
    header_index: int,
    existing_keys: set[str],
) -> Dict[str, Any]:
    """白名单兼容解析支付宝「账务明细（资金账单）」CSV。

    销售收款（在线支付）、销售退款（交易退款/退款）与平台收费/退费直接入 ``valid``；
    自动跳过提现与零金额账户开户；其余单边非零资金动账（转账/充值/返费/保证金等）
    一律进入 ``review_items``，交用户在前端触发 AI 建议、补充说明后确认入账。
    """
    header = _read_cells(lines[header_index])
    col_index = {name: idx for idx, name in enumerate(header)}
    required = (
        _FUND_COL["account_log_no"],
        _FUND_COL["occurred_at"],
        _FUND_COL["income"],
        _FUND_COL["expense"],
        _FUND_COL["business_type"],
    )
    missing = [name for name in required if name not in col_index]
    if missing:
        raise ValueError(f"支付宝账务明细缺少必需列：{'、'.join(missing)}")

    meta = _parse_header_meta(lines[:header_index])
    footer = _parse_fund_footer(lines[header_index + 1:])

    def cell(cells: List[str], name: str) -> str:
        index = col_index.get(name)
        if index is None or index >= len(cells):
            return ""
        return str(cells[index] or "").strip()

    valid: List[Dict[str, Any]] = []
    review_items: List[Dict[str, Any]] = []
    errors: List[Dict[str, Any]] = []
    warnings: List[Dict[str, Any]] = []

    raw_income_total = ZERO
    raw_expense_total = ZERO
    skipped_withdrawal_count = 0
    skipped_withdrawal_amount = ZERO

    success_by_trade_no: Dict[str, Dict[str, Any]] = {}
    success_merchant_orders: Dict[str, str] = {}
    fee_candidates: List[Dict[str, Any]] = []
    has_balance_col = _FUND_COL["balance"] in col_index
    balance_rows: List[Dict[str, Any]] = []

    def _append_review_item(
        *,
        row_no: int,
        account_log_no: str,
        trade_no: str,
        merchant_order_no: str,
        occurred_on: str,
        occurred_at: str,
        business_type: str,
        product: str,
        counterparty: str,
        remark: str,
        channel: str,
        income: Decimal,
        expense: Decimal,
    ) -> None:
        if income != ZERO and expense != ZERO:
            errors.append({
                "row": row_no,
                "reason": f"{business_type or '动账'}同时存在收入 {income} 与支出 {expense}，请人工处理",
            })
            return
        if income == ZERO and expense == ZERO:
            errors.append({
                "row": row_no,
                "reason": f"业务类型「{business_type or '空'}」收入与支出均为 0，无法入账",
            })
            return
        signed_amount = _money(income if income != ZERO else -abs(expense))
        review_key = f"fund_review:{account_log_no or trade_no or merchant_order_no}"
        review_items.append({
            "row": row_no,
            "platform": ALIPAY_PLATFORM,
            "account_log_no": account_log_no,
            "trade_no": trade_no,
            "merchant_order_no": merchant_order_no,
            "occurred_on": occurred_on,
            "occurred_at": occurred_at,
            "business_type": business_type,
            "product_name": product or remark or business_type or "支付宝资金动账",
            "counterparty": counterparty,
            "remark": remark,
            "channel": channel,
            "income_amount": income,
            "expense_amount": abs(expense) if expense != ZERO else ZERO,
            "signed_amount": signed_amount,
            "amount": abs(signed_amount),
            "flow_direction": "inflow" if signed_amount > ZERO else "outflow",
            "dedupFingerprint": review_key,
            "is_duplicate": review_key in existing_keys,
        })

    for offset, line in enumerate(lines[header_index + 1:]):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        row_no = header_index + offset + 2
        cells = _read_cells(line)
        if len(cells) != len(header):
            errors.append({"row": row_no, "reason": f"列数不一致：表头 {len(header)} 列，本行 {len(cells)} 列"})
            continue

        business_type = cell(cells, _FUND_COL["business_type"])
        account_log_no = cell(cells, _FUND_COL["account_log_no"])
        trade_no = cell(cells, _FUND_COL["trade_no"])
        merchant_order_no = cell(cells, _FUND_COL["merchant_order_no"])
        product = cell(cells, _FUND_COL["product"])
        occurred_at = cell(cells, _FUND_COL["occurred_at"])
        counterparty = cell(cells, _FUND_COL["counterparty"])
        channel = cell(cells, _FUND_COL["channel"])
        remark = cell(cells, _FUND_COL["remark"])

        income = _money(cell(cells, _FUND_COL["income"]))
        expense = _money(cell(cells, _FUND_COL["expense"]))
        raw_income_total = _money(raw_income_total + income)
        raw_expense_total = _money(raw_expense_total + expense)

        occurred_on_probe = occurred_at[:10]
        if has_balance_col and re.fullmatch(r"\d{4}-\d{2}-\d{2}", occurred_on_probe):
            raw_bal = cell(cells, _FUND_COL["balance"])
            if raw_bal != "":
                balance_rows.append({
                    "occurred_at": occurred_at,
                    "occurred_on": occurred_on_probe,
                    "row_no": row_no,
                    "income": income,
                    "expense": abs(expense) if expense != ZERO else ZERO,
                    "balance": _money(raw_bal),
                })

        if business_type == "账户开户" and income == ZERO and expense == ZERO:
            continue

        if business_type == "提现":
            skipped_withdrawal_count += 1
            skipped_withdrawal_amount = _money(
                skipped_withdrawal_amount + abs(expense if expense != ZERO else income)
            )
            continue

        occurred_on = occurred_at[:10]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", occurred_on):
            errors.append({"row": row_no, "reason": f"缺少或无法识别发生时间：{occurred_at or '空'}"})
            continue

        order_no = trade_no or merchant_order_no or account_log_no
        if not order_no:
            errors.append({"row": row_no, "reason": "缺少账务流水号与业务流水号，无法去重"})
            continue

        if business_type == "在线支付":
            if income > ZERO and expense == ZERO:
                item: Dict[str, Any] = {
                    "platform": ALIPAY_PLATFORM,
                    "status": "SUCCESS",
                    "transaction_time": occurred_at,
                    "settlement_time": occurred_at,
                    "date": occurred_on,
                    "occurred_on": occurred_on,
                    "product_name": product or "支付宝收款",
                    "order_amount": income,
                    "received_amount": income,
                    "refund_amount": ZERO,
                    "platform_subsidy": ZERO,
                    "revenue_amount": income,
                    "fee": ZERO,
                    "settled_amount": income,
                    "net_settled_amount": income,
                    "order_no": order_no,
                    "trade_no": trade_no,
                    "merchant_order_no": merchant_order_no,
                    "refund_ref": "",
                    "remark": remark,
                    "raw": {"business_type": business_type, "account_log_no": account_log_no},
                }
                valid.append(item)
                if trade_no and trade_no not in success_by_trade_no:
                    success_by_trade_no[trade_no] = item
                if trade_no and merchant_order_no and trade_no not in success_merchant_orders:
                    success_merchant_orders[trade_no] = merchant_order_no
            else:
                _append_review_item(
                    row_no=row_no,
                    account_log_no=account_log_no,
                    trade_no=trade_no,
                    merchant_order_no=merchant_order_no,
                    occurred_on=occurred_on,
                    occurred_at=occurred_at,
                    business_type=business_type,
                    product=product,
                    counterparty=counterparty,
                    remark=remark,
                    channel=channel,
                    income=income,
                    expense=expense,
                )
            continue

        if business_type in _FUND_REFUND_TYPES:
            if expense != ZERO and income == ZERO:
                refund_abs = abs(expense)
                received = _money(-refund_abs)
                valid.append({
                    "platform": ALIPAY_PLATFORM,
                    "status": "REFUND",
                    "transaction_time": occurred_at,
                    "settlement_time": occurred_at,
                    "date": occurred_on,
                    "occurred_on": occurred_on,
                    "product_name": product or "支付宝退款",
                    "order_amount": received,
                    "received_amount": received,
                    "refund_amount": refund_abs,
                    "platform_subsidy": ZERO,
                    "revenue_amount": received,
                    "fee": ZERO,
                    "settled_amount": received,
                    "net_settled_amount": received,
                    "order_no": order_no,
                    "trade_no": trade_no,
                    "merchant_order_no": merchant_order_no,
                    "refund_ref": "",
                    "remark": remark,
                    "raw": {"business_type": business_type, "account_log_no": account_log_no},
                })
            else:
                _append_review_item(
                    row_no=row_no,
                    account_log_no=account_log_no,
                    trade_no=trade_no,
                    merchant_order_no=merchant_order_no,
                    occurred_on=occurred_on,
                    occurred_at=occurred_at,
                    business_type=business_type,
                    product=product,
                    counterparty=counterparty,
                    remark=remark,
                    channel=channel,
                    income=income,
                    expense=expense,
                )
            continue

        if business_type in _FUND_FEE_TYPES:
            if income == ZERO and expense == ZERO:
                continue
            if income != ZERO and expense != ZERO:
                errors.append({
                    "row": row_no,
                    "reason": f"{business_type}同时存在收入 {income} 与支出 {expense}，请人工处理",
                })
                continue
            fee_value = _money(abs(expense)) if expense != ZERO else _money(-income)
            fee_candidates.append({
                "account_log_no": account_log_no,
                "trade_no": trade_no,
                "merchant_order_no": merchant_order_no,
                "order_no": order_no,
                "product": product,
                "occurred_at": occurred_at,
                "occurred_on": occurred_on,
                "remark": remark,
                "business_type": business_type,
                "fee": fee_value,
            })
            continue

        _append_review_item(
            row_no=row_no,
            account_log_no=account_log_no,
            trade_no=trade_no,
            merchant_order_no=merchant_order_no,
            occurred_on=occurred_on,
            occurred_at=occurred_at,
            business_type=business_type,
            product=product,
            counterparty=counterparty,
            remark=remark,
            channel=channel,
            income=income,
            expense=expense,
        )

    # 手续费归并：同批次存在对应收款单的正数收费并回原单；跨月孤立收费或退费保留独立行。
    for cand in fee_candidates:
        fee_value = cand["fee"]
        trade_no = cand["trade_no"]
        target = success_by_trade_no.get(trade_no) if trade_no and fee_value > ZERO else None
        if target is not None:
            target["fee"] = _money(target["fee"] + fee_value)
            target["settled_amount"] = _money(target["received_amount"] - target["fee"])
            target["net_settled_amount"] = target["settled_amount"]
            continue

        account_log_no = cand["account_log_no"]
        fee_key = f"fee:{trade_no or account_log_no}:{account_log_no}"
        valid.append({
            "platform": ALIPAY_PLATFORM,
            "status": "FEE",
            "transaction_time": cand["occurred_at"],
            "settlement_time": cand["occurred_at"],
            "date": cand["occurred_on"],
            "occurred_on": cand["occurred_on"],
            "product_name": cand["product"] or cand["remark"] or "支付宝服务费",
            "order_amount": ZERO,
            "received_amount": ZERO,
            "refund_amount": ZERO,
            "platform_subsidy": ZERO,
            "revenue_amount": ZERO,
            "fee": fee_value,
            "settled_amount": _money(-fee_value),
            "net_settled_amount": _money(-fee_value),
            "order_no": cand["order_no"],
            "trade_no": trade_no,
            "merchant_order_no": cand["merchant_order_no"],
            "refund_ref": "",
            "remark": cand["remark"],
            "dedupFingerprint": fee_key,
            "raw": {"business_type": cand["business_type"], "account_log_no": account_log_no},
        })

    seen_refund_keys: set[str] = set()
    for item in valid:
        status = item["status"]
        if status == "REFUND":
            trade_no = item["trade_no"]
            merchant_order_no = item["merchant_order_no"]
            account_log_no = str(item["raw"].get("account_log_no") or "")
            orig_merchant_no = success_merchant_orders.get(trade_no, "")
            if merchant_order_no and (not orig_merchant_no or merchant_order_no != orig_merchant_no):
                item["refund_ref"] = merchant_order_no
            else:
                item["refund_ref"] = account_log_no
            key = _transaction_key("REFUND", item)
            if key in seen_refund_keys and account_log_no:
                item["refund_ref"] = account_log_no
                key = _transaction_key("REFUND", item)
            seen_refund_keys.add(key)
        elif status == "FEE":
            key = str(item.get("dedupFingerprint") or "")
        else:
            key = _transaction_key(status, item)

        item["dedupFingerprint"] = key
        item["alipay_transaction_key"] = key
        item["platform_order_no"] = item["order_no"]
        if status == "FEE":
            item["is_duplicate"] = key in existing_keys or f"{key}:fee" in existing_keys
        else:
            item["is_duplicate"] = key in existing_keys

    success_rows = [row for row in valid if row["status"] == "SUCCESS"]
    refund_rows = [row for row in valid if row["status"] == "REFUND"]
    gross_sales = sum((_money(row["received_amount"]) for row in success_rows), ZERO)
    refund_received = sum((_money(row["received_amount"]) for row in refund_rows), ZERO)
    received_net = _money(gross_sales + refund_received)
    fee_total = sum((_money(row["fee"]) for row in valid), ZERO)
    net_total = _money(received_net - fee_total)

    period_start, period_end = _build_period_range(meta, valid, review_items)
    monthly_balances = _extract_monthly_closing_balances(balance_rows)
    closing_balance: Decimal | None = None
    closing_balance_date = ""
    if monthly_balances:
        last_mb = monthly_balances[-1]
        closing_balance = _money(last_mb["closingBalance"])
        closing_balance_date = last_mb["asOfDate"]
    summary = _build_summary(
        bill_type="fund",
        meta=meta,
        period_start=period_start,
        period_end=period_end,
        valid=valid,
        success_rows=success_rows,
        refund_rows=refund_rows,
        gross_sales=gross_sales,
        refund_received=refund_received,
        received_net=received_net,
        subsidy_total=ZERO,
        fee_total=fee_total,
        revenue_total=received_net,
        net_total=net_total,
        closing_balance=closing_balance,
        closing_balance_date=closing_balance_date,
        monthly_balances=monthly_balances,
    )

    if valid or skipped_withdrawal_count > 0 or review_items:
        warnings.append({
            "reason": (
                "当前为支付宝「资金账单（账务明细）」，不含平台补贴拆分（如有平台红包/优惠将并入主营业务收入）；"
                "若商户后台有「交易账单（业务明细.csv）」建议优先上传"
            ),
        })
    if review_items:
        warnings.append({
            "reason": (
                f"另有 {len(review_items)} 笔待确认资金动账（转账/充值/非销售收支等），"
                "请在下方点击「AI 识别建议」后确认入账或跳过"
            ),
        })
    if skipped_withdrawal_count > 0:
        warnings.append({
            "reason": (
                f"已自动跳过 {skipped_withdrawal_count} 笔支付宝提现（合计 {skipped_withdrawal_amount} 元），"
                "提现到账请在对公银行流水里核销"
            ),
        })
    if "income_total" in footer and footer["income_total"] != raw_income_total:
        warnings.append({
            "reason": f"文件尾部收入合计 {footer['income_total']}，明细汇总 {raw_income_total}",
        })
    if "expense_total" in footer and footer["expense_total"] != raw_expense_total:
        warnings.append({
            "reason": f"文件尾部支出合计 {footer['expense_total']}，明细汇总 {raw_expense_total}",
        })

    return {
        "platform": ALIPAY_PLATFORM,
        "valid": valid,
        "review_items": review_items,
        "errors": errors,
        "warnings": warnings,
        "summary": summary,
        "total": len(valid),
    }


async def parse_alipay_bill(content: bytes, company_id: str = "") -> Dict[str, Any]:
    """解析支付宝商家账单 CSV（交易账单「业务明细」或资金账单「账务明细」），返回预览数据（不入账）。"""
    text = _decode_text(content)
    lines = text.splitlines()

    trade_header_index = None
    fund_header_index = None
    for index, line in enumerate(lines):
        cleaned = line.lstrip("﻿").strip()
        if cleaned.startswith(f"{_COL['trade_no']},"):
            trade_header_index = index
            break
        if cleaned.startswith(f"{_FUND_COL['account_log_no']},"):
            fund_header_index = index
            break

    if trade_header_index is None and fund_header_index is None:
        raise ValueError("未找到支付宝账单表头，请确认导出的是「业务明细」或「账务明细」CSV")

    existing_keys = await _load_existing_alipay_keys(company_id)
    if trade_header_index is not None:
        return _parse_alipay_trade_bill(lines, trade_header_index, existing_keys)
    assert fund_header_index is not None
    return _parse_alipay_fund_bill(lines, fund_header_index, existing_keys)


def _add_line(
    debit: List[Dict[str, Any]],
    credit: List[Dict[str, Any]],
    code: str,
    name: str,
    amount: Any,
    natural_side: str,
) -> None:
    value = _money(amount)
    if value == ZERO:
        return
    if natural_side == "debit":
        target = debit if value > ZERO else credit
    else:
        target = credit if value > ZERO else debit
    target.append({"accountCode": code, "accountName": name, "amount": abs(value)})


def _voucher(debit: List[Dict[str, Any]], credit: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"debit": debit, "credit": credit}


def _lines_total(lines: List[Dict[str, Any]]) -> Decimal:
    return sum((_money(line.get("amount")) for line in lines), ZERO)


async def import_alipay_bill_summary(
    company_id: str,
    user_id: str,
    summary: Dict[str, Any],
    *,
    occur_date: str = "",
    allow_backfill: bool = False,
    backfill_reason: str | None = None,
) -> Dict[str, Any]:
    """按账单期间生成一张汇总凭证。

    借：1012002 支付宝待结算  （商家实收 - 服务费）
    借：5603002 财务费用-手续费（服务费）
    贷：5001 主营业务收入      （商家实收 - 平台补贴，价税分离）
    贷：2221026 应交增值税
    贷：5301 营业外收入        （平台补贴）
    """
    vat_config = await get_vat_config_by_id(company_id)
    accrue_vat = is_vat_sales_entry(REVENUE_NAME, REVENUE_CODE)

    period_start = str(summary.get("periodStart") or "")[:10]
    period_end = str(summary.get("periodEnd") or occur_date or "")[:10]
    if not period_end:
        period_end = datetime.now().strftime("%Y-%m-%d")
    month_str = period_end[:7]
    transaction_key = (
        f"monthly_summary:{period_start}:{period_end}"
        if period_start else f"monthly_summary:{month_str}"
    )

    existing = await _load_existing_alipay_keys(company_id)
    if transaction_key in existing:
        return {
            "imported": 0,
            "failed": 0,
            "ignored_duplicates": 1,
            "results": [{
                "status": "duplicate",
                "title": f"支付宝账单汇总-{period_start or month_str}~{period_end}",
                "error": "该账单期间的汇总凭证已存在",
            }],
        }

    if period_start:
        for existing_start, existing_end in await _load_existing_alipay_summary_periods(company_id):
            if period_start <= existing_end and existing_start <= period_end:
                return {
                    "imported": 0,
                    "failed": 1,
                    "ignored_duplicates": 0,
                    "results": [{
                        "status": "failed",
                        "title": f"支付宝账单汇总-{period_start}~{period_end}",
                        "error": (
                            f"与已导入账单期间 {existing_start}~{existing_end} 重叠，"
                            "为避免重复记账已中止；如为更正，请先红冲原汇总凭证"
                        ),
                    }],
                }

    if period_start and await _has_alipay_detail_in_period(company_id, period_start, period_end):
        # 汇总凭证与逐笔凭证是同一批账单的两种记法，同时存在会重复计收入。
        return {
            "imported": 0,
            "failed": 1,
            "ignored_duplicates": 0,
            "results": [{
                "status": "failed",
                "title": f"支付宝账单汇总-{period_start}~{period_end}",
                "error": (
                    f"账单期间 {period_start}~{period_end} 已有逐笔明细入账，"
                    "不能再按汇总导入；如为更正，请先冲销原明细凭证"
                ),
            }],
        }

    received = _money(summary.get("receivedAmount") or 0)
    subsidy = _money(summary.get("subsidyAmount") or 0)
    fee = _money(summary.get("feeAmount") or 0)
    revenue = _money(received - subsidy)
    net_clearing = _money(received - fee)
    total_count = int(_money(summary.get("totalCount") or 0))

    if received == ZERO and subsidy == ZERO and fee == ZERO:
        return {
            "imported": 0,
            "failed": 0,
            "ignored_duplicates": 0,
            "results": [{
                "status": "duplicate",
                "title": f"支付宝账单汇总-{period_start or month_str}~{period_end}",
                "error": "本期账单无发生额，无需入账",
            }],
        }

    revenue_net, revenue_tax = revenue, ZERO
    if accrue_vat and revenue != ZERO:
        revenue_net, revenue_tax = _split_revenue_vat(revenue, vat_config.rate)

    debit: List[Dict[str, Any]] = []
    credit: List[Dict[str, Any]] = []
    _add_line(debit, credit, ALIPAY_CLEARING_CODE, ALIPAY_CLEARING_NAME, net_clearing, "debit")
    _add_line(debit, credit, FEE_CODE, FEE_NAME, fee, "debit")
    _add_line(debit, credit, REVENUE_CODE, REVENUE_NAME, revenue_net, "credit")
    if accrue_vat:
        _add_line(debit, credit, VAT_PAYABLE_ACCOUNT, VAT_PAYABLE_ACCOUNT_NAME, revenue_tax, "credit")
    _add_line(debit, credit, SUBSIDY_CODE, SUBSIDY_NAME, subsidy, "credit")

    if _lines_total(debit) != _lines_total(credit):
        return {
            "imported": 0,
            "failed": 1,
            "ignored_duplicates": 0,
            "results": [{
                "status": "failed",
                "title": f"支付宝账单汇总-{period_start or month_str}~{period_end}",
                "error": "汇总凭证借贷不平，已中止入账",
            }],
        }

    amount = received if received != ZERO else fee
    is_fee_only_summary = received == ZERO
    title = f"支付宝账单汇总-{period_start}~{period_end}" if period_start else f"支付宝账单汇总-{month_str}"
    summary_entry: Dict[str, Any] = {
        "title": title,
        "amount": amount,
        "direction": "expense" if is_fee_only_summary else ("income" if amount >= ZERO else "expense"),
        "category": "银行及金融手续费" if is_fee_only_summary else REVENUE_NAME,
        "occurDate": period_end,
        "merchant": ALIPAY_MERCHANT,
        "source": ALIPAY_SOURCE,
        "platform": ALIPAY_PLATFORM,
        "dedupFingerprint": transaction_key,
        "is_monthly_summary": True,
        "billPeriodStart": period_start,
        "billPeriodEnd": period_end,
        "receivedAmount": received,
        "platformSubsidy": subsidy,
        "feeAmount": fee,
        "netSettledAmount": net_clearing,
        "remark": (
            f"支付宝账单汇总（{period_start or month_str}~{period_end}，共 {total_count} 笔，"
            f"商家实收 {received}，平台补贴 {subsidy}，服务费 {fee}）"
        ),
        "voucherLines": _voucher(debit, credit),
    }
    if accrue_vat and revenue != ZERO:
        summary_entry.update({
            "vatRate": vat_config.rate,
            "vatAmount": revenue_tax,
            "vatSeparated": True,
            "amountExcludingTax": revenue_net,
        })

    try:
        await save_entries_bulk(
            [summary_entry],
            user_id=user_id,
            company_id=company_id,
            trusted_voucher=True,
            allow_backfill=allow_backfill,
            backfill_reason=backfill_reason,
        )
        return {
            "imported": 1,
            "failed": 0,
            "ignored_duplicates": 0,
            "results": [{"status": "success", "title": title, "amount": amount}],
        }
    except Exception as exc:
        return {
            "imported": 0,
            "failed": 1,
            "ignored_duplicates": 0,
            "results": [{"status": "failed", "title": title, "error": str(exc)}],
        }


def _business_entry(
    row: Dict[str, Any],
    *,
    vat_config: Any,
    accrue_vat: bool,
    reconciliation_fields: Dict[str, Any],
) -> Dict[str, Any] | None:
    received = _money(row.get("received_amount"))
    subsidy = _money(row.get("platform_subsidy"))
    revenue = _money(row.get("revenue_amount"))
    fee = _money(row.get("fee"))
    status = str(row.get("status") or "")
    product = str(row.get("product_name") or "支付宝交易")
    occurred_on = str(row.get("occurred_on") or row.get("date") or "")[:10]
    key = str(row.get("dedupFingerprint") or "").strip()
    if not key or received == ZERO:
        return None

    revenue_net, revenue_tax = revenue, ZERO
    if accrue_vat and revenue != ZERO:
        revenue_net, revenue_tax = _split_revenue_vat(revenue, vat_config.rate)

    debit: List[Dict[str, Any]] = []
    credit: List[Dict[str, Any]] = []
    _add_line(debit, credit, ALIPAY_CLEARING_CODE, ALIPAY_CLEARING_NAME, received, "debit")
    _add_line(debit, credit, REVENUE_CODE, REVENUE_NAME, revenue_net, "credit")
    if accrue_vat:
        _add_line(debit, credit, VAT_PAYABLE_ACCOUNT, VAT_PAYABLE_ACCOUNT_NAME, revenue_tax, "credit")
    _add_line(debit, credit, SUBSIDY_CODE, SUBSIDY_NAME, subsidy, "credit")

    entry: Dict[str, Any] = {
        "title": product if status == "SUCCESS" else f"退款-{product}",
        "amount": received,
        "direction": "income" if received >= ZERO else "expense",
        "category": REVENUE_NAME,
        "occurDate": occurred_on,
        "merchant": ALIPAY_MERCHANT,
        "source": ALIPAY_SOURCE,
        "platform": ALIPAY_PLATFORM,
        "dedupFingerprint": key,
        "alipay_transaction_key": key,
        "platform_order_no": str(row.get("platform_order_no") or row.get("order_no") or ""),
        "merchant_order_no": str(row.get("merchant_order_no") or ""),
        "refund_ref": str(row.get("refund_ref") or ""),
        "platform_subsidy": subsidy,
        "fee_amount": fee,
        "net_settled_amount": _money(received - fee),
        "remark": "支付宝退款冲销" if status == "REFUND" else f"支付宝收款 {row.get('remark') or ''}".strip(),
        **reconciliation_fields,
        "voucherLines": _voucher(debit, credit),
    }
    if accrue_vat:
        entry.update({
            "vatRate": vat_config.rate,
            "vatAmount": revenue_tax,
            "vatSeparated": True,
            "amountExcludingTax": revenue_net,
        })
    return entry


def _fee_entry(
    row: Dict[str, Any],
    *,
    reconciliation_fields: Dict[str, Any],
) -> Dict[str, Any] | None:
    fee = _money(row.get("fee"))
    if fee == ZERO:
        return None
    key = str(row.get("dedupFingerprint") or "").strip()
    if not key:
        return None
    product = str(row.get("product_name") or "支付宝交易")
    occurred_on = str(row.get("occurred_on") or row.get("date") or "")[:10]
    debit: List[Dict[str, Any]] = []
    credit: List[Dict[str, Any]] = []
    _add_line(debit, credit, FEE_CODE, FEE_NAME, fee, "debit")
    _add_line(debit, credit, ALIPAY_CLEARING_CODE, ALIPAY_CLEARING_NAME, fee, "credit")
    return {
        "title": f"支付宝服务费-{product}" if fee > ZERO else f"支付宝服务费退还-{product}",
        "amount": fee,
        "direction": "expense",
        "category": "银行及金融手续费",
        "occurDate": occurred_on,
        "merchant": ALIPAY_MERCHANT,
        "source": ALIPAY_SOURCE,
        "platform": ALIPAY_PLATFORM,
        "dedupFingerprint": f"{key}:fee",
        "alipay_transaction_key": f"{key}:fee",
        "platform_order_no": str(row.get("platform_order_no") or row.get("order_no") or ""),
        "merchant_order_no": str(row.get("merchant_order_no") or ""),
        "refund_ref": str(row.get("refund_ref") or ""),
        "platform_subsidy": ZERO,
        "fee_amount": fee,
        "net_settled_amount": _money(-fee),
        "remark": "支付宝服务费" if fee > ZERO else "支付宝服务费退还",
        **reconciliation_fields,
        "voucherLines": _voucher(debit, credit),
    }


async def import_alipay_bill(
    company_id: str,
    user_id: str,
    rows: List[Dict[str, Any]],
    *,
    allow_backfill: bool = False,
    backfill_reason: str | None = None,
) -> Dict[str, Any]:
    """逐笔导入支付宝账单；每笔交易拆成收入（含补贴）与服务费两条凭证。"""
    vat_config = await get_vat_config_by_id(company_id)
    accrue_vat = is_vat_sales_entry(REVENUE_NAME, REVENUE_CODE)

    existing = await _load_existing_alipay_keys(company_id)
    detail_dates = sorted(
        value for value in (
            str(row.get("occurred_on") or row.get("date") or "")[:10] for row in rows
        ) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value)
    )
    if detail_dates:
        overlap = _overlapping_period(
            detail_dates[0], detail_dates[-1],
            await _load_existing_alipay_summary_periods(company_id),
        )
        if overlap:
            return {
                "imported": 0,
                "failed": len(rows),
                "ignored_duplicates": 0,
                "results": [{
                    "status": "failed",
                    "title": "支付宝账单明细",
                    "error": (
                        f"账单期间 {overlap[0]}~{overlap[1]} 已按汇总入账，"
                        "不能再逐笔导入；如为更正，请先冲销原汇总凭证"
                    ),
                }],
            }
    requested_order_nos = {
        str(row.get("platform_order_no") or row.get("order_no") or "").strip()
        for row in rows
        if str(row.get("platform_order_no") or row.get("order_no") or "").strip()
    }
    history = await _load_existing_alipay_order_history(company_id, requested_order_nos)
    order_totals = _historical_order_totals(history)

    # 先算本批次可导入行，再与历史合并判断「整单已退」
    seen_keys: set[str] = set()
    for row in rows:
        key = str(row.get("dedupFingerprint") or "").strip()
        order_no = str(row.get("platform_order_no") or row.get("order_no") or "").strip()
        received = _money(row.get("received_amount") if "received_amount" in row else row.get("order_amount"))
        is_existing_dup = key in existing or (received == ZERO and f"{key}:fee" in existing)
        if not key or not order_no or is_existing_dup or key in seen_keys:
            continue
        seen_keys.add(key)
        totals = order_totals.setdefault(order_no, {"success": ZERO, "refund": ZERO})
        if str(row.get("status") or "") == "SUCCESS":
            totals["success"] += received
        elif str(row.get("status") or "") == "REFUND":
            totals["refund"] += abs(received)

    bank_settled_orders = {
        order_no
        for order_no, items in history.items()
        if any(bool(item.get("bank_matched")) for item in items)
    }
    internally_refunded_orders = {
        order_no for order_no, totals in order_totals.items()
        if totals["success"] > ZERO
        and totals["refund"] >= totals["success"] - Decimal("0.01")
        and order_no not in bank_settled_orders
    }
    existing_entry_updates = [
        {
            "id": item.get("id"),
            "billingStatus": "reconciled",
            "reconciliationType": "internal_refund",
        }
        for order_no in internally_refunded_orders
        for item in history.get(order_no, [])
        if item.get("id")
    ]

    imported = 0
    ignored_duplicates = 0
    failed = 0
    results: List[Dict[str, Any]] = []
    seen_transaction_keys: set[str] = set()
    pending_entries: List[Dict[str, Any]] = []
    pending_results: List[Dict[str, Any]] = []

    for row in rows:
        key = str(row.get("dedupFingerprint") or "").strip()
        order_no = str(row.get("platform_order_no") or row.get("order_no") or "").strip()
        received = _money(row.get("received_amount") if "received_amount" in row else row.get("order_amount"))
        if not key:
            failed += 1
            results.append({"status": "failed", "title": row.get("product_name", ""), "error": "缺少去重键"})
            continue
        is_existing_dup = key in existing or (received == ZERO and f"{key}:fee" in existing)
        if is_existing_dup or key in seen_transaction_keys:
            ignored_duplicates += 1
            continue
        seen_transaction_keys.add(key)
        reconciliation_fields = (
            {"billingStatus": "reconciled", "reconciliationType": "internal_refund"}
            if order_no in internally_refunded_orders else {}
        )
        try:
            entry = _business_entry(
                row,
                vat_config=vat_config,
                accrue_vat=accrue_vat,
                reconciliation_fields=reconciliation_fields,
            )
            fee_entry = _fee_entry(row, reconciliation_fields=reconciliation_fields)
            if entry is None and fee_entry is None:
                ignored_duplicates += 1
                continue
            if entry is not None:
                pending_entries.append(entry)
            if fee_entry is not None:
                pending_entries.append(fee_entry)
            pending_results.append({
                "status": "success",
                "title": row.get("product_name", ""),
                "amount": row.get("received_amount", row.get("order_amount", 0)),
            })
        except Exception as exc:
            failed += 1
            results.append({"status": "failed", "title": row.get("product_name", ""), "error": str(exc)})

    if pending_entries or existing_entry_updates:
        try:
            await save_entries_bulk(
                pending_entries,
                user_id=user_id,
                company_id=company_id,
                existing_entry_updates=existing_entry_updates or None,
                trusted_voucher=True,
                allow_backfill=allow_backfill,
                backfill_reason=backfill_reason,
            )
            imported += len(pending_results)
            results.extend(pending_results)
        except Exception as exc:
            failed += len(pending_results)
            results.extend([
                {"status": "failed", "title": item.get("title", ""), "error": str(exc)}
                for item in pending_results
            ])

    return {
        "imported": imported,
        "failed": failed,
        "ignored_duplicates": ignored_duplicates,
        "results": results,
    }


def _build_fund_review_voucher(
    *,
    signed_amount: Decimal,
    category: str,
    direction: str,
    entry_mode: str = "normal",
    account_code: str = "",
    account_name: str = "",
    vat_config: Any,
    entity_type: str = "",
) -> Dict[str, Any]:
    """权威构造资金账单待确认项的借贷分录（固定一侧为 1012002 支付宝待结算）。"""
    amt = _money(signed_amount)
    if amt == ZERO:
        raise ValueError("待确认资金动账金额不能为 0")

    mode = "expense_offset" if str(entry_mode or "").strip() == "expense_offset" else "normal"
    raw_dir = str(direction or "").strip() or ("income" if amt > ZERO else "expense")
    norm_cat = normalize_income_tax_category(
        _normalize_category_alias(raw_dir, category),
        entity_type,
    )

    if is_custom_account_override(raw_dir, norm_cat, account_code):
        acct_code = str(account_code).strip()
        acct_name = (
            str(account_name or "").strip()
            or COUNTERPARTY_ACCOUNTS.get(acct_code, {}).get("accountName")
            or norm_cat
            or acct_code
        )
    else:
        mapped = CATEGORY_TO_ACCOUNT.get(norm_cat)
        if amt > ZERO and mode != "expense_offset" and raw_dir == "income":
            if mapped is None or (
                norm_cat != "利息收入"
                and (
                    mapped.get("accountType") == "损益-费用"
                    or str(mapped.get("accountCode", "")).startswith(("54", "56", "66"))
                )
            ):
                mapped = INCOME_FALLBACK_ACCOUNT
        elif mapped is None:
            mapped = EXPENSE_FALLBACK_ACCOUNT
        acct_code = str(mapped.get("accountCode") or "5602999")
        acct_name = str(mapped.get("accountName") or "管理费用-其他")

    if acct_code == ALIPAY_CLEARING_CODE:
        raise ValueError("对方科目不能与支付宝待结算（1012002）相同")

    abs_amt = abs(amt)
    debit: List[Dict[str, Any]] = []
    credit: List[Dict[str, Any]] = []
    vat_tax = ZERO
    net_amt = abs_amt
    vat_separated = False

    if amt > ZERO:
        debit.append({"accountCode": ALIPAY_CLEARING_CODE, "accountName": ALIPAY_CLEARING_NAME, "amount": abs_amt})
        if mode != "expense_offset" and is_vat_sales_entry(norm_cat, acct_code):
            net_amt, vat_tax = _split_revenue_vat(abs_amt, vat_config.rate)
            vat_separated = True
            credit.append({"accountCode": acct_code, "accountName": acct_name, "amount": net_amt})
            if vat_tax > ZERO:
                credit.append({
                    "accountCode": VAT_PAYABLE_ACCOUNT,
                    "accountName": VAT_PAYABLE_ACCOUNT_NAME,
                    "amount": vat_tax,
                })
        else:
            credit.append({"accountCode": acct_code, "accountName": acct_name, "amount": abs_amt})
    else:
        debit.append({"accountCode": acct_code, "accountName": acct_name, "amount": abs_amt})
        credit.append({"accountCode": ALIPAY_CLEARING_CODE, "accountName": ALIPAY_CLEARING_NAME, "amount": abs_amt})

    if _lines_total(debit) != _lines_total(credit):
        raise ValueError("待确认资金凭证借贷不平")

    return {
        "voucherLines": _voucher(debit, credit),
        "accountCode": acct_code,
        "accountName": acct_name,
        "category": norm_cat,
        "entryMode": mode,
        "vatAmount": vat_tax,
        "netAmount": net_amt,
        "vatSeparated": vat_separated,
    }


def _extract_review_purpose_label(product: str, remark: str, default_label: str) -> str:
    clean_prod = str(product or "").strip()
    if clean_prod:
        return clean_prod
    match = re.search(r"扣款用途[：:]\s*([^，,（）()]+(?:[（(][^）)]+[）)])?)", remark or "")
    if match:
        return match.group(1).strip()
    return default_label


def _fallback_review_suggestion(item: Dict[str, Any], user_note: str) -> Dict[str, Any]:
    """LLM 不可用或触发兜底时的确定性安全草稿。"""
    signed = _money(item.get("signed_amount") or 0)
    business_type = str(item.get("business_type") or "").strip()
    product = str(item.get("product_name") or "").strip()
    counterparty = str(item.get("counterparty") or "").strip()
    remark = str(item.get("remark") or "").strip()
    haystack = f"{business_type} {product} {counterparty} {remark} {user_note}".lower()

    if any(kw in haystack for kw in ("基础软件服务费", "软件服务费", "技术服务费")):
        is_inflow = signed > ZERO
        default_title = "平台软件服务费退还" if is_inflow else "平台软件服务费"
        return {
            "action": "record",
            "entryMode": "expense_offset" if is_inflow else "normal",
            "direction": "expense",
            "category": "银行及金融手续费",
            "accountCode": FEE_CODE,
            "accountName": FEE_NAME,
            "title": _extract_review_purpose_label("", remark, default_title),
            "confidence": 0.92,
            "reason": (
                "识别为平台软件服务费返还，建议冲减财务费用-手续费（不计主营收入与增值税）"
                if is_inflow else "识别为平台软件服务费扣款，建议计入财务费用-手续费"
            ),
        }

    if any(kw in haystack for kw in ("保证金", "押金", "验证款")):
        if signed > ZERO:
            return {
                "action": "record",
                "entryMode": "normal",
                "direction": "income",
                "category": "往来退款",
                "accountCode": "122199",
                "accountName": "其他应收款-待收款项",
                "title": "退回保证金/往来款",
                "confidence": 0.85,
                "reason": "识别为保证金或往来暂付款退回，冲减待收款项，不计收入",
            }
        return {
            "action": "record",
            "entryMode": "normal",
            "direction": "expense",
            "category": "往来款",
            "accountCode": "122199",
            "accountName": "其他应收款-待收款项",
            "title": "支付保证金/押金",
            "confidence": 0.85,
            "reason": "识别为押金/保证金暂付款，挂入其他应收款-待收款项",
        }

    if ("充值" in haystack or business_type == "充值") and not user_note:
        return {
            "action": "skip",
            "entryMode": "normal",
            "direction": "owner_transfer",
            "category": "往来款",
            "accountCode": "1002",
            "accountName": "银行存款",
            "title": "支付宝充值（核对银行流水）",
            "confidence": 0.75,
            "reason": "疑似从对公账户向支付宝充值，建议跳过并在对公银行流水端核对内部划转，避免重复记账",
        }

    if any(kw in haystack for kw in ("老板", "股东", "备用金", "垫付")):
        return {
            "action": "record",
            "entryMode": "normal",
            "direction": "owner_transfer",
            "category": "股东垫付",
            "accountCode": "2241",
            "accountName": "其他应付款",
            "title": "股东往来款",
            "confidence": 0.8,
            "reason": "涉及股东或备用金往来，计入其他应付款-股东，不计损益与增值税",
        }

    if signed > ZERO:
        return {
            "action": "record",
            "entryMode": "normal",
            "direction": "income",
            "category": "其他业务收入",
            "accountCode": "5051",
            "accountName": "其他业务收入",
            "title": product or f"支付宝{business_type or '转入'}",
            "confidence": 0.35,
            "reason": "信息不足，建议补充该笔资金来源说明后重新识别，或手动选择科目",
        }
    return {
        "action": "record",
        "entryMode": "normal",
        "direction": "expense",
        "category": "其他支出",
        "accountCode": "5602999",
        "accountName": "管理费用-其他",
        "title": product or f"支付宝{business_type or '支出'}",
        "confidence": 0.35,
        "reason": "信息不足，建议补充该笔资金用途说明后重新识别，或手动选择科目",
    }


def _normalize_review_suggestion(
    raw: Dict[str, Any],
    *,
    item: Dict[str, Any],
    vat_config: Any,
    entity_type: str,
) -> Dict[str, Any]:
    signed = _money(item.get("signed_amount") or 0)
    action = "skip" if str(raw.get("action") or "").strip().lower() == "skip" else "record"
    entry_mode = "expense_offset" if str(raw.get("entryMode") or "").strip() == "expense_offset" else "normal"
    if signed < ZERO:
        entry_mode = "normal"

    direction = str(raw.get("direction") or "").strip()
    if direction not in ("income", "expense", "owner_transfer"):
        direction = "expense" if entry_mode == "expense_offset" or signed < ZERO else "income"
    if signed < ZERO and direction == "income":
        direction = "expense"

    category = str(raw.get("category") or "").strip() or (
        "银行及金融手续费" if entry_mode == "expense_offset" else ("其他业务收入" if signed > ZERO else "其他支出")
    )
    acct_code = str(raw.get("accountCode") or "").strip()
    acct_name = str(raw.get("accountName") or "").strip()
    if acct_code == ALIPAY_CLEARING_CODE:
        acct_code = ""
        acct_name = ""

    voucher_info = _build_fund_review_voucher(
        signed_amount=signed,
        category=category,
        direction=direction,
        entry_mode=entry_mode,
        account_code=acct_code,
        account_name=acct_name,
        vat_config=vat_config,
        entity_type=entity_type,
    )
    v_lines = voucher_info["voucherLines"]
    preview = {
        "debit": [{**line, "amount": float(line["amount"])} for line in v_lines["debit"]],
        "credit": [{**line, "amount": float(line["amount"])} for line in v_lines["credit"]],
    }
    try:
        conf = max(0.0, min(1.0, float(raw.get("confidence", 0.5))))
    except (TypeError, ValueError):
        conf = 0.5

    return {
        "dedupFingerprint": str(item.get("dedupFingerprint") or ""),
        "action": action,
        "entryMode": voucher_info["entryMode"],
        "direction": direction,
        "category": voucher_info["category"],
        "accountCode": voucher_info["accountCode"],
        "accountName": voucher_info["accountName"],
        "title": str(raw.get("title") or "").strip() or str(item.get("product_name") or "支付宝资金动账"),
        "confidence": conf,
        "reason": str(raw.get("reason") or "").strip() or "已根据账单明细生成建议，请确认后入账",
        "vatAmount": float(voucher_info["vatAmount"]),
        "vatSeparated": bool(voucher_info["vatSeparated"]),
        "voucherPreview": preview,
    }


async def suggest_alipay_review_items(
    company_id: str,
    user_id: str,
    items: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """按用户点击触发，为支付宝资金账单待确认项生成 AI 分类建议与凭证预览。"""
    if len(items) > 30:
        raise ValueError("单次最多同时识别 30 条待确认资金动账，请分批识别")
    if not items:
        return {"items": []}

    vat_config = await get_vat_config_by_id(company_id)
    entity_type = await get_company_entity_type(company_id) if company_id else ""
    sem = asyncio.Semaphore(5)

    async def _suggest_one(item: Dict[str, Any]) -> Dict[str, Any]:
        user_note = str(item.get("user_note") or item.get("userNote") or "").strip()
        signed = _money(item.get("signed_amount") or 0)
        flow_text = "流入支付宝（收入侧增加）" if signed > ZERO else "从支付宝流出（余额减少）"
        msg = (
            f"支付宝资金账单待确认记录：\n"
            f"- 发生时间：{item.get('occurred_at') or item.get('occurred_on') or ''}\n"
            f"- 业务类型：{item.get('business_type') or ''}\n"
            f"- 资金方向与金额：{flow_text} {abs(signed)} 元（有符号净额 {signed}）\n"
            f"- 对方账号：{item.get('counterparty') or '无'}\n"
            f"- 商品名称：{item.get('product_name') or '无'}\n"
            f"- 原始备注：{item.get('remark') or '无'}"
        )
        if not pays_corporate_income_tax(entity_type):
            msg += "\n- 主体提示：本主体为个体工商户/个人独资企业，不缴纳企业所得税。"
        if user_note:
            msg += f"\n- 用户补充说明：{user_note}\n\n请优先以用户补充说明为准判断业务用途。"

        fallback = _fallback_review_suggestion(item, user_note)
        async with sem:
            raw = await asyncio.to_thread(
                safe_chat_text_json,
                _FUND_REVIEW_CLASSIFY_PROMPT,
                msg,
                fallback=fallback,
                max_retries=1,
                retry_on_parse=True,
                temperature=0,
                scene="platform_bill_review",
                user_id=user_id,
                company_id=company_id,
            )
        return _normalize_review_suggestion(
            raw if isinstance(raw, dict) else fallback,
            item=item,
            vat_config=vat_config,
            entity_type=entity_type,
        )

    suggestions = await asyncio.gather(*(_suggest_one(item) for item in items))
    result_list = list(suggestions)

    if company_id and result_list:
        by_fp = {str(s.get("dedupFingerprint") or ""): s for s in result_list if s.get("dedupFingerprint")}
        note_by_fp = {
            str(item.get("dedupFingerprint") or ""): str(item.get("user_note") or item.get("userNote") or "").strip()
            for item in items
            if item.get("dedupFingerprint")
        }
        async with session_scope() as session:
            rows = (
                await session.execute(
                    select(PlatformBillReviewItem).where(
                        PlatformBillReviewItem.company_id == company_id,
                        PlatformBillReviewItem.dedup_fingerprint.in_(list(by_fp.keys())),
                    )
                )
            ).scalars().all()
            now = datetime.now(timezone.utc)
            for row in rows:
                if row.status == "confirmed":
                    continue
                sug = by_fp.get(row.dedup_fingerprint)
                if sug is not None:
                    row.suggestion_json = json.dumps(sug, ensure_ascii=False)
                if row.dedup_fingerprint in note_by_fp:
                    row.user_note = note_by_fp[row.dedup_fingerprint]
                row.updated_at = now
            await session.flush()

    return {"items": result_list}


def _serialize_review_row(
    row: PlatformBillReviewItem,
    existing_keys: set[str] | None = None,
) -> Dict[str, Any]:
    suggestion = None
    if row.suggestion_json:
        try:
            suggestion = json.loads(row.suggestion_json)
        except (TypeError, ValueError, json.JSONDecodeError):
            suggestion = None
    signed = _money(row.signed_amount)
    status = "confirmed" if (existing_keys and row.dedup_fingerprint in existing_keys) else row.status
    return {
        "id": row.id,
        "row": 0,
        "platform": row.platform,
        "account_log_no": row.account_log_no,
        "trade_no": row.trade_no,
        "merchant_order_no": row.merchant_order_no,
        "occurred_on": row.occurred_on,
        "occurred_at": row.occurred_at,
        "business_type": row.business_type,
        "product_name": row.product_name,
        "counterparty": row.counterparty,
        "remark": row.remark,
        "channel": row.channel,
        "income_amount": float(signed) if signed > ZERO else 0.0,
        "expense_amount": float(abs(signed)) if signed < ZERO else 0.0,
        "signed_amount": float(signed),
        "amount": float(abs(signed)),
        "flow_direction": "inflow" if signed > ZERO else "outflow",
        "dedupFingerprint": row.dedup_fingerprint,
        "is_duplicate": status == "confirmed",
        "status": status,
        "userNote": row.user_note or "",
        "suggestion": suggestion,
        "matchedEntryId": row.matched_entry_id or "",
    }


async def stage_alipay_review_items(
    company_id: str,
    items: List[Dict[str, Any]],
    *,
    user_id: str = "",
) -> Dict[str, int]:
    """将待确认资金动账幂等写入 platform_bill_review_items（供第二步工作台持久化处理）。"""
    if not company_id or not items:
        return {"staged": 0, "ignored_duplicates": 0}

    existing_keys = await _load_existing_alipay_keys(company_id)
    requested_fps = [
        str(item.get("dedupFingerprint") or "").strip()
        for item in items
        if str(item.get("dedupFingerprint") or "").strip()
    ]
    if not requested_fps:
        return {"staged": 0, "ignored_duplicates": len(items)}

    staged = 0
    ignored_duplicates = 0
    seen: set[str] = set()
    now = datetime.now(timezone.utc)

    async with session_scope() as session:
        if user_id:
            await ensure_tenant(session, company_id, user_id)
        existing_rows = (
            await session.execute(
                select(PlatformBillReviewItem.dedup_fingerprint).where(
                    PlatformBillReviewItem.company_id == company_id,
                    PlatformBillReviewItem.dedup_fingerprint.in_(requested_fps),
                )
            )
        ).scalars().all()
        existing_staged = set(existing_rows)

        for item in items:
            fp = str(item.get("dedupFingerprint") or "").strip()
            occurred_on = str(item.get("occurred_on") or item.get("date") or "")[:10]
            signed = _money(item.get("signed_amount") or 0)
            if (
                not fp
                or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", occurred_on)
                or signed == ZERO
                or fp in existing_keys
                or fp in existing_staged
                or fp in seen
            ):
                ignored_duplicates += 1
                continue
            seen.add(fp)
            session.add(
                PlatformBillReviewItem(
                    id=f"pbr-{uuid4().hex[:16]}",
                    company_id=company_id,
                    platform=str(item.get("platform") or ALIPAY_PLATFORM).strip() or ALIPAY_PLATFORM,
                    dedup_fingerprint=fp,
                    occurred_on=occurred_on,
                    occurred_at=str(item.get("occurred_at") or "").strip()[:32],
                    business_type=str(item.get("business_type") or "").strip()[:64],
                    product_name=str(item.get("product_name") or "").strip()[:255],
                    counterparty=str(item.get("counterparty") or "").strip()[:255],
                    remark=str(item.get("remark") or "").strip(),
                    channel=str(item.get("channel") or "").strip()[:64],
                    account_log_no=str(item.get("account_log_no") or "").strip()[:128],
                    trade_no=str(item.get("trade_no") or "").strip()[:128],
                    merchant_order_no=str(item.get("merchant_order_no") or "").strip()[:128],
                    signed_amount=signed,
                    status="pending",
                    user_note=str(item.get("user_note") or item.get("userNote") or "").strip(),
                    created_at=now,
                    updated_at=now,
                )
            )
            staged += 1
        await session.flush()

    return {"staged": staged, "ignored_duplicates": ignored_duplicates}


async def list_alipay_review_items(
    company_id: str,
    month: str,
    *,
    include_resolved: bool = False,
) -> Dict[str, Any]:
    """查询目标月已暂存的三方资金待确认动账。"""
    month = str(month or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}", month):
        raise ValueError("month 格式必须为 YYYY-MM")
    if not company_id:
        return {"month": month, "items": []}

    existing_keys = await _load_existing_alipay_keys(company_id)
    async with session_scope() as session:
        rows = (
            await session.execute(
                select(PlatformBillReviewItem)
                .where(
                    PlatformBillReviewItem.company_id == company_id,
                    PlatformBillReviewItem.occurred_on.like(f"{month}-%"),
                )
                .order_by(
                    PlatformBillReviewItem.occurred_on.asc(),
                    PlatformBillReviewItem.occurred_at.asc(),
                    PlatformBillReviewItem.id.asc(),
                )
            )
        ).scalars().all()
        now = datetime.now(timezone.utc)
        dirty = False
        for row in rows:
            if row.dedup_fingerprint in existing_keys and row.status != "confirmed":
                row.status = "confirmed"
                row.updated_at = now
                dirty = True
        if dirty:
            await session.flush()

        serialized = [
            _serialize_review_row(row, existing_keys)
            for row in rows
            if include_resolved or row.status != "confirmed"
        ]
    return {"month": month, "items": serialized}


async def update_alipay_review_item_status(
    company_id: str,
    item_id: str,
    *,
    status: str,
    user_note: str | None = None,
) -> Dict[str, Any]:
    """切换待确认资金动账的 pending / skipped 状态。"""
    clean_status = str(status or "").strip()
    if clean_status not in ("pending", "skipped"):
        raise ValueError("状态仅支持 pending 或 skipped")

    async with session_scope() as session:
        row = (
            await session.execute(
                select(PlatformBillReviewItem).where(
                    PlatformBillReviewItem.company_id == company_id,
                    PlatformBillReviewItem.id == item_id,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise ValueError("待确认资金动账不存在")
        if row.status == "confirmed":
            raise ValueError("该资金动账已入账，不能改回待确认或跳过")
        row.status = clean_status
        if user_note is not None:
            row.user_note = str(user_note).strip()
        row.updated_at = datetime.now(timezone.utc)
        await session.flush()
        return {"item": _serialize_review_row(row)}


async def confirm_alipay_review_items(
    company_id: str,
    user_id: str,
    items: List[Dict[str, Any]],
    *,
    allow_backfill: bool = False,
    backfill_reason: str | None = None,
) -> Dict[str, Any]:
    """确认入账支付宝资金账单待确认项（固定一侧为 1012002 支付宝待结算）。"""
    if not items:
        return {"imported": 0, "failed": 0, "ignored_duplicates": 0, "results": []}

    vat_config = await get_vat_config_by_id(company_id)
    entity_type = await get_company_entity_type(company_id) if company_id else ""
    existing = await _load_existing_alipay_keys(company_id)

    imported = 0
    ignored_duplicates = 0
    failed = 0
    results: List[Dict[str, Any]] = []
    seen_keys: set[str] = set()
    pending_entries: List[Dict[str, Any]] = []
    pending_results: List[Dict[str, Any]] = []

    for item in items:
        key = str(item.get("dedupFingerprint") or "").strip()
        title = str(item.get("title") or item.get("product_name") or "支付宝资金动账").strip()
        if not key:
            failed += 1
            results.append({"status": "failed", "title": title, "error": "缺少去重键"})
            continue
        if key in existing or key in seen_keys:
            ignored_duplicates += 1
            results.append({"status": "duplicate", "title": title, "error": "该资金动账已入账"})
            continue
        seen_keys.add(key)

        occurred_on = str(item.get("occurred_on") or item.get("date") or "")[:10]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", occurred_on):
            failed += 1
            results.append({"status": "failed", "title": title, "error": "缺少合法发生日期"})
            continue

        signed = _money(item.get("signed_amount") or 0)
        if signed == ZERO:
            failed += 1
            results.append({"status": "failed", "title": title, "error": "动账金额不能为 0"})
            continue

        entry_mode = "expense_offset" if str(item.get("entryMode") or item.get("entry_mode") or "") == "expense_offset" else "normal"
        if signed < ZERO:
            entry_mode = "normal"

        direction = str(item.get("direction") or "").strip()
        if direction not in ("income", "expense", "owner_transfer"):
            direction = "expense" if entry_mode == "expense_offset" or signed < ZERO else "income"
        if signed < ZERO and direction == "income":
            direction = "expense"

        category = str(item.get("category") or "").strip()
        if not category:
            failed += 1
            results.append({"status": "failed", "title": title, "error": "请选择记账分类/科目"})
            continue

        try:
            voucher_info = _build_fund_review_voucher(
                signed_amount=signed,
                category=category,
                direction=direction,
                entry_mode=entry_mode,
                account_code=str(item.get("accountCode") or item.get("account_code") or "").strip(),
                account_name=str(item.get("accountName") or item.get("account_name") or "").strip(),
                vat_config=vat_config,
                entity_type=entity_type,
            )
        except ValueError as exc:
            failed += 1
            results.append({"status": "failed", "title": title, "error": str(exc)})
            continue

        abs_amt = abs(signed)
        if signed > ZERO and entry_mode == "expense_offset":
            entry_direction = "expense"
            entry_amount = _money(-abs_amt)
        else:
            entry_direction = direction
            entry_amount = abs_amt

        raw_remark = str(item.get("remark") or "").strip()
        user_note = str(item.get("user_note") or item.get("userNote") or "").strip()
        remark_parts = [part for part in (raw_remark, f"补充说明：{user_note}" if user_note else "") if part]

        order_no = str(item.get("trade_no") or item.get("merchant_order_no") or item.get("account_log_no") or key).strip()
        entry: Dict[str, Any] = {
            "title": title,
            "amount": entry_amount,
            "direction": entry_direction,
            "category": voucher_info["category"],
            "accountCode": voucher_info["accountCode"],
            "accountName": voucher_info["accountName"],
            "occurDate": occurred_on,
            "merchant": str(item.get("counterparty") or ALIPAY_MERCHANT).strip() or ALIPAY_MERCHANT,
            "source": ALIPAY_SOURCE,
            "platform": ALIPAY_PLATFORM,
            "dedupFingerprint": key,
            "alipay_transaction_key": key,
            "is_fund_review": True,
            "entryMode": entry_mode,
            "platform_order_no": order_no,
            "merchant_order_no": str(item.get("merchant_order_no") or ""),
            "net_settled_amount": signed,
            "remark": "；".join(remark_parts) or f"支付宝资金账单（{item.get('business_type') or '动账'}）",
            "voucherLines": voucher_info["voucherLines"],
        }
        if voucher_info["vatSeparated"]:
            entry.update({
                "vatRate": vat_config.rate,
                "vatAmount": voucher_info["vatAmount"],
                "vatSeparated": True,
                "amountExcludingTax": voucher_info["netAmount"],
            })

        pending_entries.append(entry)
        pending_results.append({
            "status": "success",
            "title": title,
            "amount": signed,
            "dedupFingerprint": key,
        })

    if pending_entries:
        try:
            saved_entries = await save_entries_bulk(
                pending_entries,
                user_id=user_id,
                company_id=company_id,
                trusted_voucher=True,
                allow_backfill=allow_backfill,
                backfill_reason=backfill_reason,
            )
            imported += len(pending_results)
            results.extend(pending_results)

            entry_id_by_fp = {
                str(res.get("dedupFingerprint") or ""): str(saved_row.get("id") or "")
                for res, saved_row in zip(pending_results, saved_entries)
                if res.get("dedupFingerprint")
            }
            note_by_fp = {
                str(item.get("dedupFingerprint") or ""): str(item.get("user_note") or item.get("userNote") or "").strip()
                for item in items
                if item.get("dedupFingerprint")
            }
            if entry_id_by_fp:
                async with session_scope() as session:
                    staged_rows = (
                        await session.execute(
                            select(PlatformBillReviewItem).where(
                                PlatformBillReviewItem.company_id == company_id,
                                PlatformBillReviewItem.dedup_fingerprint.in_(list(entry_id_by_fp.keys())),
                            )
                        )
                    ).scalars().all()
                    now = datetime.now(timezone.utc)
                    for row in staged_rows:
                        row.status = "confirmed"
                        row.matched_entry_id = entry_id_by_fp.get(row.dedup_fingerprint) or row.matched_entry_id
                        if note_by_fp.get(row.dedup_fingerprint):
                            row.user_note = note_by_fp[row.dedup_fingerprint]
                        row.updated_at = now
                    await session.flush()
        except Exception as exc:
            failed += len(pending_results)
            results.extend([
                {"status": "failed", "title": r.get("title", ""), "error": str(exc)}
                for r in pending_results
            ])

    return {
        "imported": imported,
        "failed": failed,
        "ignored_duplicates": ignored_duplicates,
        "results": results,
    }


async def list_alipay_bill_records(company_id: str, month: str) -> Dict[str, Any]:
    """当月已导入支付宝账单的只读记录，按支付宝交易号聚合。"""
    month = str(month or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}", month):
        raise ValueError("month 格式必须为 YYYY-MM")
    empty_summary = {
        "total": 0,
        "totalOrderAmount": 0.0,
        "totalFee": 0.0,
        "totalSettled": 0.0,
        "totalSubsidy": 0.0,
    }
    if not company_id:
        return {"month": month, "platform": ALIPAY_PLATFORM, "items": [], "summary": empty_summary}

    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT payload FROM entries "
            "WHERE company_id = ? "
            "AND json_extract(payload, '$.source') = ? "
            "AND json_extract(payload, '$.occurDate') LIKE ?",
            (company_id, ALIPAY_SOURCE, f"{month}-%"),
        )
        rows = [dict(row) for row in await cursor.fetchall()]
    finally:
        await conn.close()

    orders: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        payload = row.get("payload")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except json.JSONDecodeError:
                continue
        if not isinstance(payload, dict):
            continue
        occur_date = str(payload.get("occurDate") or "")[:10]
        if payload.get("is_monthly_summary") or payload.get("isMonthlySummary"):
            period_start = str(payload.get("billPeriodStart") or "")
            period_end = str(payload.get("billPeriodEnd") or occur_date)
            order_no = f"SUMMARY-{period_start}~{period_end}" if period_start else f"SUMMARY-{occur_date}"
            received = _money(payload.get("receivedAmount"))
            fee = _money(payload.get("feeAmount"))
            orders[order_no] = {
                "orderNo": order_no,
                "platform": ALIPAY_PLATFORM,
                "date": occur_date,
                "title": "支付宝账单汇总",
                "status": "SUMMARY",
                "orderAmount": received,
                "fee": fee,
                "subsidy": _money(payload.get("platformSubsidy")),
                "settledAmount": _money(payload.get("netSettledAmount") or (received - fee)),
            }
            continue

        if payload.get("is_fund_review"):
            key = str(payload.get("dedupFingerprint") or payload.get("platform_order_no") or "").strip()
            if not key:
                continue
            net_amt = _money(
                payload.get("net_settled_amount")
                if payload.get("net_settled_amount") is not None
                else payload.get("amount")
            )
            is_fee_offset = str(payload.get("entryMode") or "") == "expense_offset" or str(payload.get("category") or "") == FEE_NAME
            orders[key] = {
                "orderNo": key,
                "platform": ALIPAY_PLATFORM,
                "date": occur_date,
                "title": str(payload.get("title") or "支付宝资金动账"),
                "status": "REVIEW",
                "orderAmount": ZERO if is_fee_offset else net_amt,
                "fee": _money(-net_amt) if is_fee_offset else ZERO,
                "subsidy": ZERO,
                "settledAmount": net_amt,
            }
            continue

        order_no = str(payload.get("platform_order_no") or payload.get("order_no") or "").strip()
        if not order_no:
            continue
        amount = _money(payload.get("amount"))
        category = str(payload.get("category") or "")
        title = str(payload.get("title") or "")
        bucket = orders.get(order_no)
        if bucket is None:
            bucket = {
                "orderNo": order_no,
                "platform": ALIPAY_PLATFORM,
                "date": occur_date,
                "title": "",
                "status": "SUCCESS",
                "orderAmount": ZERO,
                "fee": ZERO,
                "subsidy": ZERO,
            }
            orders[order_no] = bucket
        if occur_date and (not bucket["date"] or occur_date < bucket["date"]):
            bucket["date"] = occur_date
        if category == FEE_NAME or "服务费" in title or "手续费" in category:
            bucket["fee"] += amount
            if not bucket["title"]:
                bucket["title"] = title.removeprefix("支付宝服务费退还-").removeprefix("支付宝服务费-")
        else:
            bucket["orderAmount"] += amount
            bucket["subsidy"] += _money(payload.get("platform_subsidy"))
            if not bucket["title"]:
                bucket["title"] = title.removeprefix("退款-")
            if amount < ZERO:
                bucket["status"] = "REFUND"

    summary = {
        "total": len(orders),
        "totalOrderAmount": float(sum((item["orderAmount"] for item in orders.values()), ZERO)),
        "totalFee": float(sum((item["fee"] for item in orders.values()), ZERO)),
        "totalSettled": float(sum((item["orderAmount"] - item["fee"] for item in orders.values()), ZERO)),
        "totalSubsidy": float(sum((item["subsidy"] for item in orders.values()), ZERO)),
    }
    items = sorted(orders.values(), key=lambda item: (item["date"], item["orderNo"]))
    for item in items:
        item["settledAmount"] = _money(item["orderAmount"] - item["fee"])
        item["orderAmount"] = float(item["orderAmount"])
        item["fee"] = float(item["fee"])
        item["subsidy"] = float(item["subsidy"])
        item["settledAmount"] = float(item["settledAmount"])
    return {"month": month, "platform": ALIPAY_PLATFORM, "items": items, "summary": summary}


def _order_balance_rows_chronologically(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按时间升序排列资金账单余额行；同秒多行时通过余额链连续性还原末笔真实顺序。"""
    if len(rows) <= 1:
        return list(rows)
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(str(row.get("occurred_at") or ""), []).append(row)

    ordered: List[Dict[str, Any]] = []
    prev_bal: Decimal | None = None
    tol = Decimal("0.01")
    for ts in sorted(groups):
        bucket = sorted(groups[ts], key=lambda item: int(item.get("row_no") or 0))
        if len(bucket) == 1:
            ordered.append(bucket[0])
            prev_bal = money(bucket[0]["balance"])
            continue

        asc = bucket
        desc = list(reversed(bucket))

        def _chain_score(seq: List[Dict[str, Any]]) -> int:
            score = 0
            cur_prev = prev_bal
            for item in seq:
                net = money(item["income"]) - money(item["expense"])
                bal = money(item["balance"])
                if cur_prev is not None and abs((cur_prev + net) - bal) <= tol:
                    score += 1
                cur_prev = bal
            return score

        chosen = asc if _chain_score(asc) >= _chain_score(desc) else desc
        ordered.extend(chosen)
        prev_bal = money(chosen[-1]["balance"])
    return ordered


def _extract_monthly_closing_balances(balance_rows: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """提取每个自然月最后一笔资金动账后的期末账户余额。"""
    if not balance_rows:
        return []
    ordered = _order_balance_rows_chronologically(balance_rows)
    by_month: Dict[str, Dict[str, Any]] = {}
    for row in ordered:
        occurred_on = str(row.get("occurred_on") or "")[:10]
        if len(occurred_on) >= 7:
            by_month[occurred_on[:7]] = row
    return [
        {
            "month": month_key,
            "asOfDate": str(by_month[month_key]["occurred_on"])[:10],
            "closingBalance": money_text(by_month[month_key]["balance"]),
        }
        for month_key in sorted(by_month)
    ]


def _serialize_platform_snapshot(row: PlatformAccountSnapshot) -> Dict[str, Any]:
    return {
        "id": row.id,
        "companyId": row.company_id,
        "platform": row.platform,
        "month": row.period_month,
        "asOfDate": row.as_of_date or "",
        "closingBalance": float(money(row.closing_balance)),
        "closingBalanceText": money_text(row.closing_balance),
        "source": row.source or "manual",
        "accountLabel": row.account_label or "",
        "note": row.note or "",
        "updatedBy": row.updated_by or "",
        "updatedAt": row.updated_at.isoformat() if row.updated_at else "",
    }


async def upsert_platform_balance_snapshot(
    company_id: str,
    *,
    platform: str,
    period_month: str,
    closing_balance: Any,
    as_of_date: str = "",
    source: str = "manual",
    account_label: str = "",
    note: str = "",
    updated_by: str = "",
    session: AsyncSession | None = None,
) -> Dict[str, Any]:
    """保存或更新三方资金账户（企业支付宝 / 微信商户号）月末实有余额快照（幂等）。"""
    clean_platform = str(platform or "").strip().lower()
    if clean_platform not in ("alipay", "wechat"):
        raise ValueError("platform 仅支持 alipay 或 wechat")
    clean_month = str(period_month or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}", clean_month):
        raise ValueError("month 格式必须为 YYYY-MM")
    clean_balance = money(closing_balance)
    clean_source = "fund_bill" if str(source or "").strip().lower() == "fund_bill" else "manual"
    clean_as_of = str(as_of_date or "").strip()[:16]
    clean_label = str(account_label or "").strip()[:128]
    clean_note = str(note or "").strip()
    clean_user = str(updated_by or "").strip()[:128]

    async def _run(s: AsyncSession) -> Dict[str, Any]:
        if clean_user:
            await ensure_tenant(s, company_id, clean_user)
        existing = (
            await s.execute(
                select(PlatformAccountSnapshot).where(
                    PlatformAccountSnapshot.company_id == company_id,
                    PlatformAccountSnapshot.platform == clean_platform,
                    PlatformAccountSnapshot.period_month == clean_month,
                )
            )
        ).scalar_one_or_none()
        now = datetime.now(timezone.utc)
        if existing is not None:
            existing.closing_balance = clean_balance
            if clean_as_of:
                existing.as_of_date = clean_as_of
            existing.source = clean_source
            if clean_label:
                existing.account_label = clean_label
            if note is not None and clean_note != "":
                existing.note = clean_note
            elif clean_source == "manual":
                existing.note = clean_note
            if clean_user:
                existing.updated_by = clean_user
            existing.updated_at = now
            await s.flush()
            return _serialize_platform_snapshot(existing)

        created = PlatformAccountSnapshot(
            id=f"pas-{uuid4().hex[:16]}",
            company_id=company_id,
            platform=clean_platform,
            period_month=clean_month,
            as_of_date=clean_as_of,
            closing_balance=clean_balance,
            source=clean_source,
            account_label=clean_label,
            note=clean_note,
            updated_by=clean_user,
            created_at=now,
            updated_at=now,
        )
        s.add(created)
        await s.flush()
        return _serialize_platform_snapshot(created)

    if session is not None:
        return await _run(session)
    async with session_scope() as scoped:
        return await _run(scoped)


async def list_platform_balance_snapshots(
    company_id: str,
    *,
    up_to_month: str | None = None,
    session: AsyncSession | None = None,
) -> Dict[str, Dict[str, Any]]:
    """获取各三方平台截至目标月的最新期末实有余额快照（当月优先，否则取最近一期）。"""
    clean_month = str(up_to_month or "").strip()

    async def _run(s: AsyncSession) -> Dict[str, Dict[str, Any]]:
        stmt = select(PlatformAccountSnapshot).where(
            PlatformAccountSnapshot.company_id == company_id
        )
        if clean_month and re.fullmatch(r"\d{4}-\d{2}", clean_month):
            stmt = stmt.where(PlatformAccountSnapshot.period_month <= clean_month)
        stmt = stmt.order_by(PlatformAccountSnapshot.period_month.desc())
        rows = (await s.execute(stmt)).scalars().all()
        result: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            if row.platform in result:
                continue
            item = _serialize_platform_snapshot(row)
            item["isPriorMonth"] = bool(clean_month and row.period_month < clean_month)
            result[row.platform] = item
        return result

    if session is not None:
        return await _run(session)
    async with session_scope() as scoped:
        return await _run(scoped)
