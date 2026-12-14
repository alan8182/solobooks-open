# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""通用平台结算对账单的规范行与解析结果类型。

设计原则：平台差异只存在于声明式 Profile（见 ``services/platform_statement/profiles/``），
这里定义所有平台共用的口径，避免像微信/支付宝那样每个平台各写一套解析服务。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional

from core.money import ZERO

# 规范行类型
KIND_SALE = "sale"
KIND_REFUND = "refund"
KIND_VOID = "void"
KIND_UNKNOWN = "unknown"
COUNTED_KINDS = (KIND_SALE, KIND_REFUND)


def _amount_text(value: Decimal) -> str:
    return format(value, ".2f")


@dataclass
class StatementRow:
    """一条已规范化的对账单明细。

    金额口径（与 ``net = gross - fee`` 恒等）：

    - ``gross_amount``：含税交易额，销售为正、退款为负；
    - ``refund_amount``：退款金额的绝对值，仅退款行非零；
    - ``fee_amount``：手续费对净额的影响，销售为正、退款为负（退款时手续费退回）；
    - ``net_amount``：结算净额，销售为正、退款为负；
    - ``fee_source``：``provided``（账单直接给出）或 ``derived``（按 gross - net 推导）。
    """

    kind: str
    occurred_at: str
    occurred_date: str
    settled_at: str
    settlement_batch: str
    order_no: str
    merchant_order_no: str
    trade_no: str
    refund_no: str
    gross_amount: Decimal
    refund_amount: Decimal
    fee_amount: Decimal
    net_amount: Decimal
    fee_source: str
    channel: str
    status_raw: str
    store: str
    merchant_account: str
    description: str
    dedup_key: str
    raw: Dict[str, str] = field(default_factory=dict)

    def to_dict(self, *, include_raw: bool = False) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "kind": self.kind,
            "occurred_at": self.occurred_at,
            "occurred_date": self.occurred_date,
            "settled_at": self.settled_at,
            "settlement_batch": self.settlement_batch,
            "order_no": self.order_no,
            "merchant_order_no": self.merchant_order_no,
            "trade_no": self.trade_no,
            "refund_no": self.refund_no,
            "gross_amount": _amount_text(self.gross_amount),
            "refund_amount": _amount_text(self.refund_amount),
            "fee_amount": _amount_text(self.fee_amount),
            "net_amount": _amount_text(self.net_amount),
            "fee_source": self.fee_source,
            "channel": self.channel,
            "status_raw": self.status_raw,
            "store": self.store,
            "merchant_account": self.merchant_account,
            "description": self.description,
            "dedup_key": self.dedup_key,
        }
        if include_raw:
            payload["raw"] = dict(self.raw)
        return payload


@dataclass
class StatementTotals:
    """解析结果的汇总口径；只统计 sale/refund，void/unknown 单独计数。"""

    row_count: int = 0
    sale_count: int = 0
    refund_count: int = 0
    void_count: int = 0
    unknown_count: int = 0
    gross_amount: Decimal = ZERO
    sales_amount: Decimal = ZERO
    refund_amount: Decimal = ZERO
    fee_amount: Decimal = ZERO
    net_amount: Decimal = ZERO

    def to_dict(self) -> Dict[str, Any]:
        return {
            "row_count": self.row_count,
            "sale_count": self.sale_count,
            "refund_count": self.refund_count,
            "void_count": self.void_count,
            "unknown_count": self.unknown_count,
            "gross_amount": _amount_text(self.gross_amount),
            "sales_amount": _amount_text(self.sales_amount),
            "refund_amount": _amount_text(self.refund_amount),
            "fee_amount": _amount_text(self.fee_amount),
            "net_amount": _amount_text(self.net_amount),
        }


@dataclass
class StatementParseResult:
    profile_key: str
    profile_label: str
    filename: str
    sheet_title: str
    header_row: int  # 1-based，便于直接对照原始文件
    rows: List[StatementRow] = field(default_factory=list)
    errors: List[Dict[str, Any]] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    totals: StatementTotals = field(default_factory=StatementTotals)
    date_from: str = ""
    date_to: str = ""
    unknown_statuses: List[str] = field(default_factory=list)

    def counted_rows(self) -> Iterable[StatementRow]:
        return (row for row in self.rows if row.kind in COUNTED_KINDS)

    def to_dict(
        self,
        *,
        include_rows: bool = True,
        include_raw: bool = False,
        limit: Optional[int] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "profile_key": self.profile_key,
            "profile_label": self.profile_label,
            "filename": self.filename,
            "sheet_title": self.sheet_title,
            "header_row": self.header_row,
            "totals": self.totals.to_dict(),
            "date_from": self.date_from,
            "date_to": self.date_to,
            "unknown_statuses": list(self.unknown_statuses),
            "errors": list(self.errors),
            "warnings": list(self.warnings),
        }
        if include_rows:
            rows = self.rows if limit is None else self.rows[:limit]
            payload["rows"] = [row.to_dict(include_raw=include_raw) for row in rows]
            payload["rows_truncated"] = limit is not None and len(self.rows) > len(rows)
        return payload
