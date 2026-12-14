# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class AccountingError(Exception):
    code: str
    message: str
    status_code: int = 422
    context: dict[str, Any] | None = None

    def __str__(self) -> str:
        return self.message

    def detail(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "err_sig": f"ERR_JZXK_{self.code}",
            "trace_domain": "jzxc.solobooks.accounting",
        }
        if self.context:
            payload["context"] = self.context
        return payload


@dataclass
class QuotaExceededError(AccountingError):
    """AI 用量超出当前套餐额度（402 Payment Required）。

    注意：message 刻意避开 "quota"/"401"/"403"/"exhausted" 关键词——
    services/llm.py 的重试与熔断逻辑按这些关键词识别「供应商侧」配额故障，
    用户侧额度超限不应触发平台级 LLM 熔断，也不能被 safe_* 兜底吞掉
    （safe_chat_text_json 对 AccountingError 显式 re-raise）。
    """

    code: str = "QUOTA_EXCEEDED"
    message: str = "AI 用量已达到当前套餐上限"
    status_code: int = 402


@dataclass
class CompanyLimitExceededError(AccountingError):
    """名下账套数量超出当前套餐上限（403 Forbidden）。"""

    code: str = "COMPANY_LIMIT_EXCEEDED"
    message: str = "当前套餐最多支持 3 个账套；未来将面向代账机构开放更多账套方案"
    status_code: int = 403


PERIOD_CLOSED = "PERIOD_CLOSED"
CLOSING_SNAPSHOT_STALE = "CLOSING_SNAPSHOT_STALE"
PERIOD_BEFORE_BOOK_START = "PERIOD_BEFORE_BOOK_START"
PERIOD_BEFORE_OPENING = "PERIOD_BEFORE_OPENING"
ENTRY_POSTED_IMMUTABLE = "ENTRY_POSTED_IMMUTABLE"
ENTRY_BEFORE_START_DATE = "ENTRY_BEFORE_START_DATE"
ENTRY_BEFORE_OPENING_CUTOFF = "ENTRY_BEFORE_OPENING_CUTOFF"
START_DATE_CONFLICT = "START_DATE_CONFLICT"
INVALID_START_MONTH = "INVALID_START_MONTH"
INCORPORATION_AFTER_START_MONTH = "INCORPORATION_AFTER_START_MONTH"
OPENING_BALANCE_REQUIRED = "OPENING_BALANCE_REQUIRED"
ONBOARDING_TYPE_LOCKED = "ONBOARDING_TYPE_LOCKED"
UNBALANCED_ENTRY = "UNBALANCED_ENTRY"
DUPLICATE_SOURCE = "DUPLICATE_SOURCE"
REVIEW_REQUIRED = "REVIEW_REQUIRED"
STEP_UP_REQUIRED = "STEP_UP_REQUIRED"
FORBIDDEN = "FORBIDDEN"
NOT_FOUND = "NOT_FOUND"
# 跨期补记：单据所属期间已关账时的四种结局
BACKFILL_CROSS_YEAR = "BACKFILL_CROSS_YEAR"
BACKFILL_NO_OPEN_PERIOD = "BACKFILL_NO_OPEN_PERIOD"
BACKFILL_REASON_REQUIRED = "BACKFILL_REASON_REQUIRED"
BACKFILL_TARGET_INVALID = "BACKFILL_TARGET_INVALID"

# 通用归集（管理口径）
ALLOCATION_TOTAL_MISMATCH = "ALLOCATION_TOTAL_MISMATCH"
ALLOCATION_BASIS_REQUIRED = "ALLOCATION_BASIS_REQUIRED"
INVALID_ALLOCATION_MEMBER = "INVALID_ALLOCATION_MEMBER"
INVALID_ALLOCATION = "INVALID_ALLOCATION"
ALLOCATION_RATE_OVERFLOW = "ALLOCATION_RATE_OVERFLOW"
ALLOCATION_ON_REVERSED = "ALLOCATION_ON_REVERSED"
INVALID_DIMENSION = "INVALID_DIMENSION"
INVALID_DIMENSION_MEMBER = "INVALID_DIMENSION_MEMBER"
DUPLICATE_DIMENSION = "DUPLICATE_DIMENSION"
DUPLICATE_DIMENSION_MEMBER = "DUPLICATE_DIMENSION_MEMBER"

# --- 报表项映射规则（P2） ---
INVALID_REPORT_LINE_RULE = "INVALID_REPORT_LINE_RULE"
REPORT_LINE_PATTERN_PREFIX_TOO_SHORT = "REPORT_LINE_PATTERN_PREFIX_TOO_SHORT"
REPORT_LINE_DUAL_TRACK_DIFF = "REPORT_LINE_DUAL_TRACK_DIFF"
REPORT_LINE_SWITCH_NOT_READY = "REPORT_LINE_SWITCH_NOT_READY"

# --- 银行流水删除保护 ---
BANK_STATEMENT_MATCHED = "BANK_STATEMENT_MATCHED"
BANK_STATEMENT_HAS_VOUCHER = "BANK_STATEMENT_HAS_VOUCHER"
BANK_STATEMENT_PERIOD_CLOSED = "BANK_STATEMENT_PERIOD_CLOSED"


