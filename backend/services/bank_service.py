# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""Bank reconciliation service (async SQLite)."""
from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import logging
import re
from collections import Counter, defaultdict, deque
from datetime import date
from collections import Counter, defaultdict, deque
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from typing import Any, Dict, List, Mapping, Optional
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import bindparam, delete as sa_delete, inspect as sa_inspect, or_, select, text, update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession

from services.database import get_conn
from services.account_mapper import (
    get_voucher_hint,
    lookup as lookup_account,
    normalize_income_tax_category,
)
from services.company_entity_service import get_company_entity_type, pays_corporate_income_tax
from services.category_service import is_ambiguity_category
from services.audit_service import log_action
from core.errors import (
    AccountingError,
    BANK_STATEMENT_HAS_VOUCHER,
    BANK_STATEMENT_MATCHED,
    BANK_STATEMENT_PERIOD_CLOSED,
)
from core.money import ZERO, money, money_text
from services.invoice_tracking import inferred_document_status
from services.json_utils import json_dumps
from services.platform_bill_common import (
    ALIPAY_CLEARING_CODE,
    LEGACY_PLATFORM_CLEARING_CODE,
    OTHER_PLATFORM_CLEARING_CODE,
    PLATFORM_CLEARING_CODES,
    WECHAT_CLEARING_CODE,
)

logger = logging.getLogger(__name__)

RECONCILIATION_AMOUNT_TOLERANCE = Decimal("0.01")

_NULL_LIKE_DESCRIPTION_VALUES = {"", "null", "undefined", "none", "nil", "-"}

_GENERIC_BANK_MEMO_RE = re.compile(
    r"汇兑|转账|转出|入账|付款|支付|代扣|代付|附言|备注|用途|往来款|往来",
    re.I,
)
_EXPLICIT_IT_SERVICE_RE = re.compile(
    r"(?:(?<![a-z0-9])api(?![a-z0-9])|接口调用|接口服务|调用费|token|saas|云服务|软件订阅|"
    r"信息技术服务|平台技术服务|模型api|大模型服务)",
    re.I,
)
_PREPAYMENT_RE = re.compile(r"预付|预缴|定金|保证金|押金")
_PROCUREMENT_RE = re.compile(r"货款|材料款|采购款|商品尾款|采购订单|采购合同|应付账款")
_BANK_FEE_RE = re.compile(
    r"手续费|转账费|汇划费|汇费|账户管理费|小额账户管理费|账户维护费|对公年费|网银年费|"
    r"短信(?:收|服务|通知)?费|短信通|动账短信|(?<![a-z0-9])smsp(?![a-z0-9])|"
    r"企业银行各项费用|网上企业银行服务费|网银服务费|对公中间业务|电子回单费|回单箱|"
    r"工本费|密码器|U盾",
    re.I,
)
_NON_BANK_ENTITY_RE = re.compile(
    r"有限公司|有限责任公司|股份有限公司|合伙企业|事务所|工作室|经营部|商店|物业|集团"
)
_BANK_INSTITUTION_RE = re.compile(
    r"银行|农商行|农信社|信用社|银联|清算|财付通|支付宝|网联"
)
_COUNTERPARTY_IT_INDUSTRY_RE = re.compile(
    r"人工智能|信息技术|软件开发|软件服务|软件科技|云计算|数据服务|数据科技|网络科技|互联网科技",
    re.I,
)
_REFUND_RE = re.compile(r"退款|退回|冲正|撤销", re.I)
_PENALTY_EXPENSE_RE = re.compile(
    r"罚款|罚金|滞纳金|行政处罚|(?:税务|税局|个税|申报|逾期)[^，。；\n]{0,12}罚"
)
_RULE_PURPOSE_TRAILING_NUMBER_RE = re.compile(r"(?<!\d)\d{4,}(?!\d)")

_RULE_SCHEMA_COLUMNS = {
    "id": "TEXT",
    "counterparty_key": "TEXT NOT NULL DEFAULT ''",
    "purpose_key": "TEXT NOT NULL DEFAULT ''",
    "account_code": "TEXT",
    "confidence": "REAL NOT NULL DEFAULT 0.98",
    "source_statement_id": "TEXT",
    "created_by": "TEXT",
    "enabled": "INTEGER NOT NULL DEFAULT 1",
    "rule_version": "INTEGER NOT NULL DEFAULT 1",
    "hit_count": "INTEGER NOT NULL DEFAULT 0",
    "last_hit_at": "TEXT",
    "last_hit_statement_id": "TEXT",
    "override_count": "INTEGER NOT NULL DEFAULT 0",
    "amount_min": "NUMERIC(20,2)",
    "amount_max": "NUMERIC(20,2)",
    "amount_hit_count": "INTEGER NOT NULL DEFAULT 0",
    "created_at": "TEXT",
}

_RULE_DIRECTIONAL_REVIEW_CATEGORIES = {
    "研发支出-费用化支出",
    "工资发放",
    "社保公积金",
    "个税代缴",
    "微信支付结算",
    "支付宝结算",
    "其他平台结算",
    "平台提现结算",
    "往来退款",
}

SALARY_PAYMENT_KEYWORDS = (
    "代发工资", "工资代发", "代发薪资", "代发薪", "薪资", "薪酬",
    "工资", "薪金", "奖金", "年终奖", "代发",
)
PAYROLL_LIABILITY_KEYWORDS = (
    "社保", "社会保险", "公积金", "住房公积金", "社保公积金",
)
# 财税库行/金库通用扣款通道：摘要「税费社保」只是通道名，不代表险种。
# 社保费自 2020 年起由税务代收，税款、社保、个税、罚款、滞纳金在流水上同形。
_TAX_CHANNEL_RE = re.compile(r"税费|税款|财税库行|税库|金库|国库|税务")
# 只有出现明确险种/公积金表述，才足以把流水判给工资模块核销
_EXPLICIT_PAYROLL_LIABILITY_RE = re.compile(
    r"社会保险|社保费|社保缴纳|社保公积金|公积金|医疗保险|养老保险|失业保险|工伤保险|生育保险|社保中心"
)
# 只认明确的个税字样：「税款」「税务」属于通用通道词，留给税费模糊组让用户拍板
PAYROLL_TAX_KEYWORDS = (
    "个人所得税", "个税",
)


def is_salary_payment_description(description: str) -> bool:
    text = str(description or "")
    return any(keyword in text for keyword in SALARY_PAYMENT_KEYWORDS)


EMPLOYEE_COMPENSATION_KEYWORDS = (
    "提成", "绩效", "业绩奖", "全勤奖", "补贴", "津贴", "补助", "加班费",
)
_EMPLOYEE_NON_PAYROLL_RE = re.compile(
    r"报销|垫付|借款|还款|押金|保证金|退款|分红|股利|退回|货款|采购"
)


def _format_employee_tag(emp: Mapping[str, Any]) -> str:
    emp_name = str(emp.get("name") or "").strip()
    dept = str(emp.get("department") or "").strip()
    return f"{emp_name}（{dept}）" if dept else emp_name


def _match_active_employee(
    description: str, roster: Mapping[str, Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    """按流水对手方精确匹配在职员工花名册，不做全文子串猜测。"""
    if not roster:
        return None
    counterparty = extract_statement_counterparty(str(description or ""))
    key = _person_name_key(counterparty)
    if not key:
        return None
    return roster.get(key)


def is_employee_compensation_description(
    description: str, roster: Mapping[str, Dict[str, Any]]
) -> bool:
    """对手方在员工花名册且摘要属提成/绩效/补贴等薪酬性质（非报销/借款）时归入工资发放。"""
    if _match_active_employee(description, roster) is None:
        return False
    text_val = re.sub(r"[(（]对方\s*[:：].*?[)）]\s*$", "", str(description or ""), flags=re.I)
    text_val = re.sub(r"对方户名\s*[:：]\s*[^\s|｜,，;；)）]+", "", text_val)
    if _EMPLOYEE_NON_PAYROLL_RE.search(text_val):
        return False
    return any(keyword in text_val for keyword in EMPLOYEE_COMPENSATION_KEYWORDS)


def is_ambiguous_tax_channel_description(description: str) -> bool:
    """摘要是否只是财税库行通用通道（如「税费社保」），无法区分税款/社保/罚款。"""
    text = str(description or "")
    return bool(_TAX_CHANNEL_RE.search(text)) and not _EXPLICIT_PAYROLL_LIABILITY_RE.search(text)


def is_payroll_liability_description(description: str) -> bool:
    text = str(description or "")
    if not any(keyword in text for keyword in PAYROLL_LIABILITY_KEYWORDS):
        return False
    # 2026-10 真实误判：「税费社保 (对方: 金库杭州市余杭区支库)」-200 实为个税
    # 逾期申报罚款，只因摘要含「社保」二字就被短路成 221102 社保公积金，
    # 还提示「需工资模块核销」。通道词必须有明确险种/公积金表述才归工资模块。
    if is_ambiguous_tax_channel_description(text):
        return False
    return True


def is_payroll_tax_description(description: str) -> bool:
    """摘要是否明确指向代扣个税（「税款」「税单号」这类通用通道词不算）。"""
    text = str(description or "")
    return any(keyword in text for keyword in PAYROLL_TAX_KEYWORDS)


def _clean_description_value(value: Any) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return "" if text.lower() in _NULL_LIKE_DESCRIPTION_VALUES else text


def _description_semantic_key(value: str) -> str:
    value = re.sub(r"^\s*(?:附言|备注|用途)\s*[:：]\s*", "", value, flags=re.I)
    return re.sub(r"[\W_]+", "", value, flags=re.UNICODE).lower()


def normalize_statement_description(description: str) -> str:
    """Normalize imported descriptions and remove repeated summary/comment text."""
    text = _clean_description_value(description)
    if not text:
        return "-"

    counterparty = ""
    match = re.search(r"\s*\(对方\s*[:：]\s*(.*?)\)\s*$", text)
    if match:
        name = _clean_description_value(match.group(1))
        counterparty = f"(对方: {name})" if name else ""
        text = text[:match.start()].strip()

    output: List[str] = []
    seen: set[str] = set()
    for raw_segment in re.split(r"[|｜]", text):
        segment = _clean_description_value(raw_segment)
        if not segment:
            continue
        comment = re.match(r"^\s*(?:附言|备注|用途)\s*[:：]\s*(.*)$", segment, flags=re.I)
        body = _clean_description_value(comment.group(1) if comment else segment)
        key = _description_semantic_key(body)
        if not key or key in seen:
            continue
        seen.add(key)
        output.append(f"附言: {body}" if comment else body)

    normalized = " | ".join(output)
    return " ".join(part for part in (normalized, counterparty) if part) or "-"


_NON_RULE_CATEGORIES = {
    "研发支出-费用化支出",
    "工资发放",
    "社保公积金",
    "个税代缴",
    "微信支付结算",
    "支付宝结算",
    "其他平台结算",
    "平台提现结算",
    # 退款对冲是上下文相关的（跟具体哪笔付款配对），沉淀成对手方规则
    # 会把以后真正的收入也吞掉
    "往来退款",
    # 一次性税务罚款与滞纳金属于偶发非经营支出，禁止沉淀为「金库 XX 支库」等对手方常驻规则
    "罚款支出",
    "税收滞纳金",
}


def extract_statement_counterparty(description: str) -> str:
    """Extract counterparty name from statement description like '... (对方: xxx)'.

    银行导出既有半角也有全角括号，个别行把户名写在「对方户名：X」里；三种都要认，
    否则同名单位会被拆成多张往来档案。
    """
    text = str(description or "").strip()
    match = re.search(r"[(（]对方\s*[:：]\s*(.+?)[)）]\s*$", text)
    if match:
        return match.group(1).strip()
    match = re.search(r"对方户名\s*[:：]\s*([^\s|｜,，;；)）]+)", text)
    if match:
        return match.group(1).strip()
    # 招行等导出把户名放进业务摘要末尾括号：「转入-项目尾款(杭州白鹭文化传媒有限公司)」。
    # 末尾括号里还可能是「(个人客户)」「(5元)」这类说明，只有明显是单位/姓名才取。
    match = re.search(r"[（(]\s*([^()（）]{2,40}?)\s*[)）]\s*$", text)
    if match:
        from services.auxiliary_service import counterparty_is_confident

        candidate = match.group(1).strip()
        if counterparty_is_confident(candidate):
            return candidate
    return ""


def extract_statement_rule_pattern(description: str) -> str:
    """Extract counterparty or cleaned summary key for company category rules."""
    norm = normalize_statement_description(description)
    if not norm or norm == "-":
        return ""
    match = re.search(r"\(对方:\s*(.+?)\)\s*$", norm)
    if match:
        return match.group(1).strip()
    cleaned = re.sub(r"\b\d{4,}\b", "", norm).strip(" |-:")
    return cleaned if len(cleaned) >= 2 else ""


def normalize_category_rule_key(value: Any) -> str:
    """Normalize a tenant rule key without depending on punctuation or ASCII case."""
    return _description_semantic_key(str(value or ""))[:160]


def extract_statement_counterparty_key(description: str) -> str:
    return normalize_category_rule_key(extract_statement_counterparty(description))


def extract_statement_purpose_key(description: str) -> str:
    """Extract reusable business purpose while discarding bank boilerplate.

    Counterparty identity and business purpose are deliberately stored as two
    dimensions. A supplier can sell cloud service one month and rent an office
    the next; collapsing those into one counterparty-only rule silently applies
    the previous accounting decision to unrelated transactions.
    """
    text = re.sub(r"\(对方\s*[:：].*?\)\s*$", "", str(description or ""), flags=re.I)
    if _REFUND_RE.search(text):
        return "退款"
    if _EXPLICIT_IT_SERVICE_RE.search(text):
        return "信息技术服务"
    if _PREPAYMENT_RE.search(text):
        return "预付往来"
    if _PROCUREMENT_RE.search(text):
        return "采购"
    if _BANK_FEE_RE.search(text):
        return "银行手续费"
    if is_payroll_liability_description(text):
        return "社保公积金"
    if is_payroll_tax_description(text):
        return "个税代缴"
    if is_salary_payment_description(text):
        return "工资"

    cleaned = _GENERIC_BANK_MEMO_RE.sub("", text)
    cleaned = _RULE_PURPOSE_TRAILING_NUMBER_RE.sub("", cleaned)
    key = normalize_category_rule_key(cleaned)
    return key if len(key) >= 2 else ""


def _category_rule_match_pattern(counterparty_key: str, purpose_key: str) -> str:
    if counterparty_key and purpose_key:
        return f"{counterparty_key}::purpose={purpose_key}"
    if counterparty_key:
        return counterparty_key
    return f"purpose={purpose_key}"


def _category_rule_account_code(category: str) -> Optional[str]:
    info = lookup_account(category)
    return str(info.get("accountCode") or "") if info else None


def _category_rule_direction_allowed(category: str, direction: str) -> bool:
    info = lookup_account(category)
    if not info:
        return False
    account_type = str(info.get("accountType") or "")
    if direction == "income":
        # Bank inflows can settle a liability (other payables, shareholder
        # advance) as well as book revenue. Only reject expense/cost accounts,
        # with interest income as the explicit expense-account exception.
        return (
            account_type not in {"损益-费用", "损益-成本"}
            or account_type == "损益-收入"
            or category == "利息收入"
        )
    if direction == "expense":
        return account_type != "损益-收入"
    return True


def _serialize_category_rule(row: Any) -> Dict[str, Any]:
    item = dict(row)
    purpose = str(item.get("purpose_key") or "")
    try:
        stored_confidence = float(item.get("confidence") or 0.98)
    except (TypeError, ValueError):
        stored_confidence = 0.98
    # Rules without a reusable purpose remain useful hints, but must never be
    # auto-selected: the same counterparty may carry different businesses.
    effective_confidence = stored_confidence if purpose else min(stored_confidence, 0.78)
    item.update({
        "id": str(item.get("id") or ""),
        "counterpartyKey": str(item.get("counterparty_key") or ""),
        "purposeKey": purpose,
        "matchPattern": str(item.get("match_pattern") or ""),
        "category": str(item.get("category") or ""),
        "accountCode": str(item.get("account_code") or _category_rule_account_code(
            str(item.get("category") or "")
        ) or ""),
        "confidence": effective_confidence,
        "storedConfidence": stored_confidence,
        "enabled": bool(item.get("enabled", 1)),
        "ruleVersion": int(item.get("rule_version") or 1),
        "hitCount": int(item.get("hit_count") or 0),
        "overrideCount": int(item.get("override_count") or 0),
        "amountHitCount": int(item.get("amount_hit_count") or 0),
        "sourceStatementId": item.get("source_statement_id") or "",
        "createdBy": item.get("created_by") or "",
        "lastHitAt": item.get("last_hit_at"),
        "lastHitStatementId": item.get("last_hit_statement_id") or "",
        "amountMin": item.get("amount_min"),
        "amountMax": item.get("amount_max"),
        "createdAt": item.get("created_at") or item.get("updated_at"),
        "updatedAt": item.get("updated_at"),
    })
    return item


async def list_company_category_rules(
    company_id: str,
    *,
    query: str = "",
    direction: str = "",
    enabled: Optional[bool] = None,
    limit: int = 100,
    offset: int = 0,
) -> Dict[str, Any]:
    await _ensure_schema()
    clauses = ["company_id = ?"]
    params: list[Any] = [company_id]
    if direction in {"income", "expense"}:
        clauses.append("direction = ?")
        params.append(direction)
    if enabled is not None:
        clauses.append("enabled = ?")
        params.append(1 if enabled else 0)
    keyword = str(query or "").strip()
    if keyword:
        clauses.append(
            "(counterparty_key LIKE ? OR purpose_key LIKE ? OR category LIKE ? OR account_code LIKE ?)"
        )
        like = f"%{normalize_category_rule_key(keyword)}%"
        params.extend([like, like, f"%{keyword}%", f"%{keyword}%"])

    conn = await get_conn()
    try:
        where = " AND ".join(clauses)
        count_row = await (
            await conn.execute(
                f"SELECT COUNT(*) AS total FROM bank_category_rules WHERE {where}",
                tuple(params),
            )
        ).fetchone()
        cursor = await conn.execute(
            "SELECT * FROM bank_category_rules "
            f"WHERE {where} ORDER BY enabled DESC, updated_at DESC, category ASC "
            "LIMIT ? OFFSET ?",
            tuple([*params, max(1, min(limit, 500)), max(0, offset)]),
        )
        rows = [_serialize_category_rule(row) for row in await cursor.fetchall()]
    finally:
        await conn.close()
    return {"items": rows, "total": int(count_row["total"] if count_row else 0)}


async def update_company_category_rule(
    company_id: str,
    rule_id: str,
    updates: Dict[str, Any],
    *,
    user_id: str = "",
) -> Optional[Dict[str, Any]]:
    await _ensure_schema()
    conn = await get_conn()
    try:
        row = await (
            await conn.execute(
                "SELECT * FROM bank_category_rules WHERE company_id = ? AND id = ?",
                (company_id, rule_id),
            )
        ).fetchone()
        if not row:
            return None
        current = _serialize_category_rule(row)
        fields: list[str] = []
        params: list[Any] = []
        category = str(updates.get("category") or current["category"]).strip()
        if not lookup_account(category):
            raise HTTPException(status_code=422, detail="分类不存在")
        if not _category_rule_direction_allowed(category, str(current.get("direction") or "")):
            raise HTTPException(status_code=422, detail="该分类与规则收支方向不一致")
        if "category" in updates:
            fields.extend(["category = ?", "account_code = ?"])
            params.extend([category, _category_rule_account_code(category)])

        if "purposeKey" in updates:
            purpose = normalize_category_rule_key(updates.get("purposeKey"))
            counterparty = str(current.get("counterpartyKey") or "")
            if not counterparty and not purpose:
                raise HTTPException(status_code=422, detail="对方和业务用途不能同时为空")
            fields.extend(["purpose_key = ?", "match_pattern = ?"])
            params.extend([purpose, _category_rule_match_pattern(counterparty, purpose)])

        if "enabled" in updates and updates.get("enabled") is not None:
            fields.append("enabled = ?")
            params.append(1 if updates.get("enabled") else 0)
        if "confidence" in updates and updates.get("confidence") is not None:
            fields.append("confidence = ?")
            params.append(max(0.5, min(float(updates["confidence"]), 1.0)))
        if not fields:
            return current

        fields.extend(["rule_version = rule_version + 1", "updated_at = ?"])
        params.extend([_now_iso(), rule_id, company_id])
        await conn.execute(
            f"UPDATE bank_category_rules SET {', '.join(fields)} "
            "WHERE id = ? AND company_id = ?",
            tuple(params),
        )
        await conn.commit()
        updated = await (
            await conn.execute(
                "SELECT * FROM bank_category_rules WHERE company_id = ? AND id = ?",
                (company_id, rule_id),
            )
        ).fetchone()
    except HTTPException:
        raise
    except Exception as exc:
        await conn.rollback()
        if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
            raise HTTPException(status_code=409, detail="已有相同对方与业务用途的规则") from exc
        raise
    finally:
        await conn.close()
    result = _serialize_category_rule(updated) if updated else None
    if result:
        await log_action(
            company_id,
            user_id,
            "update",
            "bank_category_rule",
            rule_id,
            {"category": result["category"], "enabled": result["enabled"]},
        )
    return result


async def delete_company_category_rule(
    company_id: str, rule_id: str, *, user_id: str = ""
) -> bool:
    await _ensure_schema()
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "DELETE FROM bank_category_rules WHERE company_id = ? AND id = ?",
            (company_id, rule_id),
        )
        await conn.commit()
    finally:
        await conn.close()
    deleted = bool(cursor.rowcount)
    if deleted:
        await log_action(
            company_id,
            user_id,
            "delete",
            "bank_category_rule",
            rule_id,
        )
    return deleted


async def save_company_category_rule(
    company_id: str,
    description: str,
    stmt_amount: Any,
    category: str,
    *,
    source_statement_id: str = "",
    user_id: str = "",
) -> Optional[str]:
    """Persist a company-level statement classification rule when user opts in."""
    cat = str(category or "").strip()
    if not cat or cat in _NON_RULE_CATEGORIES or is_ambiguity_category(cat):
        return None
    counterparty = extract_statement_counterparty_key(description)
    purpose = extract_statement_purpose_key(description)
    if not counterparty and not purpose:
        return None
    direction = "income" if safe_money(stmt_amount) >= ZERO else "expense"
    if not _category_rule_direction_allowed(cat, direction):
        return None
    pattern = _category_rule_match_pattern(counterparty, purpose)
    now = _now_iso()
    confidence = 0.98 if purpose else 0.78
    amount = abs(safe_money(stmt_amount))
    await _ensure_schema()
    conn = await get_conn()
    try:
        await conn.execute(
            "INSERT INTO bank_category_rules "
            "(id, company_id, direction, match_pattern, counterparty_key, purpose_key, "
            "category, account_code, confidence, source_statement_id, created_by, enabled, "
            "rule_version, hit_count, last_hit_at, last_hit_statement_id, override_count, "
            "amount_min, amount_max, amount_hit_count, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 1, 0, NULL, NULL, 0, ?, ?, 1, ?, ?) "
            "ON CONFLICT (company_id, direction, match_pattern) DO UPDATE SET "
            "counterparty_key = excluded.counterparty_key, purpose_key = excluded.purpose_key, "
            "category = excluded.category, account_code = excluded.account_code, "
            "confidence = excluded.confidence, source_statement_id = excluded.source_statement_id, "
            "created_by = COALESCE(bank_category_rules.created_by, excluded.created_by), "
            "enabled = 1, rule_version = bank_category_rules.rule_version + 1, "
            "override_count = bank_category_rules.override_count + "
            "CASE WHEN bank_category_rules.category != excluded.category THEN 1 ELSE 0 END, "
            "amount_min = CASE WHEN bank_category_rules.amount_min IS NULL "
            "OR excluded.amount_min < bank_category_rules.amount_min "
            "THEN excluded.amount_min ELSE bank_category_rules.amount_min END, "
            "amount_max = CASE WHEN bank_category_rules.amount_max IS NULL "
            "OR excluded.amount_max > bank_category_rules.amount_max "
            "THEN excluded.amount_max ELSE bank_category_rules.amount_max END, "
            "amount_hit_count = bank_category_rules.amount_hit_count + 1, "
            "updated_at = excluded.updated_at",
            (
                f"bcr-{uuid4().hex}",
                company_id,
                direction,
                pattern,
                counterparty,
                purpose,
                cat,
                _category_rule_account_code(cat),
                confidence,
                source_statement_id or None,
                user_id or None,
                amount,
                amount,
                now,
                now,
            ),
        )
        await conn.commit()
    finally:
        await conn.close()
    await log_action(
        company_id,
        user_id,
        "upsert",
        "bank_category_rule",
        pattern,
        {"category": cat, "counterparty": counterparty, "purpose": purpose},
    )
    return extract_statement_rule_pattern(description) or purpose


def _statement_baseline_sort_key(item: Dict[str, Any]) -> tuple[str, int, int, str]:
    """与 _STATEMENT_ORDER 对齐的基准排序键：日期升序 + 文件行序升序 + id。"""
    raw_idx = item.get("source_row_index")
    return (
        str(item.get("transaction_date") or ""),
        1 if raw_idx is None else 0,
        raw_idx if raw_idx is not None else 0,
        str(item.get("id") or ""),
    )


def _balance_chain_start(group: List[Dict[str, Any]]) -> Optional[Decimal]:
    """若同时间戳一组流水构成唯一开链（单起点单终点），返回链起点余额。"""
    out_deg: Counter[Decimal] = Counter()
    in_deg: Counter[Decimal] = Counter()
    for item in group:
        amt = safe_money(item.get("amount"))
        bal = safe_money(item.get("balance"))
        out_deg[bal - amt] += 1
        in_deg[bal] += 1
    nodes = set(out_deg) | set(in_deg)
    starts = [n for n in nodes if out_deg[n] - in_deg[n] == 1]
    ends = [n for n in nodes if in_deg[n] - out_deg[n] == 1]
    if len(starts) == 1 and len(ends) == 1 and all(
        out_deg[n] == in_deg[n] for n in nodes if n != starts[0] and n != ends[0]
    ):
        return starts[0]
    return None


def _order_same_timestamp_group(
    group: List[Dict[str, Any]],
    prev_end: Optional[Decimal],
    next_start: Optional[Decimal],
) -> List[Dict[str, Any]]:
    """按余额链（prev_bal = balance - amount -> balance）还原同时间戳多笔的真实先后。

    兼容三种网银导出：同秒正序（中行 .xls）、同秒倒序（中行 .csv）以及乱序；
    无法唯一连成单链时保持原基准顺序不动。
    """
    if len(group) <= 1:
        return group

    edges: List[tuple[Decimal, Decimal]] = []
    out_deg: Counter[Decimal] = Counter()
    in_deg: Counter[Decimal] = Counter()
    for item in group:
        amt = safe_money(item.get("amount"))
        bal = safe_money(item.get("balance"))
        prev_bal = bal - amt
        edges.append((prev_bal, bal))
        out_deg[prev_bal] += 1
        in_deg[bal] += 1

    nodes = set(out_deg) | set(in_deg)
    deg_diff = {n: out_deg[n] - in_deg[n] for n in nodes}
    if any(d not in (-1, 0, 1) for d in deg_diff.values()):
        return group

    starts = [n for n, d in deg_diff.items() if d == 1]
    ends = [n for n, d in deg_diff.items() if d == -1]
    is_open_trail = len(starts) == 1 and len(ends) == 1
    is_closed_circuit = not starts and not ends
    if not (is_open_trail or is_closed_circuit):
        return group

    edge_by_id = {id(item): edge for item, edge in zip(group, edges)}

    def _matches(seq: List[Dict[str, Any]]) -> bool:
        seq_edges = [edge_by_id[id(item)] for item in seq]
        for idx in range(len(seq_edges) - 1):
            if seq_edges[idx][1] != seq_edges[idx + 1][0]:
                return False
        if is_closed_circuit:
            if prev_end is not None and out_deg[prev_end] > 0:
                if seq_edges[0][0] != prev_end:
                    return False
            elif next_start is not None and in_deg[next_start] > 0:
                if seq_edges[-1][1] != next_start:
                    return False
        return True

    if _matches(group):
        return group
    rev = list(reversed(group))
    if _matches(rev):
        return rev

    if is_open_trail:
        start = starts[0]
    elif prev_end is not None and out_deg[prev_end] > 0:
        start = prev_end
    elif next_start is not None and out_deg[next_start] > 0:
        start = next_start
    else:
        start = edges[0][0]

    adj: Dict[Decimal, deque[tuple[int, Decimal]]] = defaultdict(deque)
    for idx, (u, v) in enumerate(edges):
        adj[u].append((idx, v))

    node_stack: List[Decimal] = [start]
    edge_stack: List[int] = []
    trail: List[int] = []
    while node_stack:
        u = node_stack[-1]
        if adj[u]:
            edge_idx, v = adj[u].popleft()
            node_stack.append(v)
            edge_stack.append(edge_idx)
        else:
            node_stack.pop()
            if edge_stack:
                trail.append(edge_stack.pop())
    trail.reverse()

    if len(trail) != len(group):
        return group
    return [group[idx] for idx in trail]


def _order_statements_chronologically(statements: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """先按时间与行序做基准排序，再用余额链修正同时间戳组内的先后。"""
    baseline = sorted(statements, key=_statement_baseline_sort_key)
    if len(baseline) <= 1:
        return baseline

    groups: List[List[Dict[str, Any]]] = []
    for item in baseline:
        ts = str(item.get("transaction_date") or "")
        if groups and str(groups[-1][0].get("transaction_date") or "") == ts:
            groups[-1].append(item)
        else:
            groups.append([item])

    ordered: List[Dict[str, Any]] = []
    for idx, group in enumerate(groups):
        if len(group) == 1:
            ordered.extend(group)
            continue
        prev_end = safe_money(ordered[-1].get("balance")) if ordered else None
        next_start: Optional[Decimal] = None
        if idx + 1 < len(groups):
            next_group = groups[idx + 1]
            if len(next_group) == 1:
                next_start = safe_money(next_group[0].get("balance")) - safe_money(next_group[0].get("amount"))
            else:
                next_start = _balance_chain_start(next_group)
        ordered.extend(_order_same_timestamp_group(group, prev_end, next_start))
    return ordered


def _normalize_import_row_indices(rows: List[Dict[str, Any]]) -> Dict[int, Optional[int]]:
    """为同时间戳且余额链能确定顺序的待导入行生成升序 source_row_index 覆盖。"""
    entries: List[Dict[str, Any]] = []
    for pos, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        txn_date_text = str(row.get("transaction_date") or row.get("date") or "").strip()
        try:
            date.fromisoformat(txn_date_text[:10])
        except ValueError:
            continue
        raw_amount = row.get("amount") if row.get("amount") is not None else row.get("金额")
        raw_balance = row.get("balance") if row.get("balance") is not None else row.get("余额")
        raw_row_index = row.get("source_row_index")
        try:
            source_row_index = int(raw_row_index) if raw_row_index not in (None, "") else None
        except (TypeError, ValueError):
            source_row_index = None
        entries.append({
            "_pos": pos,
            "id": f"{pos:09d}",
            "transaction_date": txn_date_text,
            "amount": safe_money(raw_amount),
            "balance": safe_money(raw_balance),
            "source_row_index": source_row_index,
        })
    if len(entries) <= 1:
        return {}

    baseline = sorted(entries, key=_statement_baseline_sort_key)
    ordered = _order_statements_chronologically(entries)
    overrides: Dict[int, Optional[int]] = {}
    i = 0
    n = len(ordered)
    while i < n:
        ts = ordered[i]["transaction_date"]
        j = i + 1
        while j < n and ordered[j]["transaction_date"] == ts:
            j += 1
        if j - i > 1:
            base_group = baseline[i:j]
            ord_group = ordered[i:j]
            if [e["_pos"] for e in ord_group] != [e["_pos"] for e in base_group]:
                orig_indices = [e["source_row_index"] for e in base_group]
                if all(isinstance(idx, int) for idx in orig_indices):
                    new_indices = sorted(orig_indices)
                else:
                    new_indices = list(range(len(ord_group)))
                for entry, new_idx in zip(ord_group, new_indices):
                    overrides[entry["_pos"]] = new_idx
        i = j
    return overrides


def build_balance_reconciliation(
    statements: List[Dict[str, Any]],
    book_bank_balance: Any,
) -> Dict[str, Any]:
    """Reconcile statement continuity and the book's 1002 ending balance."""
    # 同一份导出在同一秒内按行号升序排列即真实时序（见 _STATEMENT_ORDER）；
    # 对同秒倒序/乱序的网银导出（如中行 .csv），再按余额链还原真实先后。
    ordered = _order_statements_chronologically(statements)
    if not ordered:
        return {
            "has_data": False,
            "opening_balance": ZERO,
            "income_total": ZERO,
            "expense_total": ZERO,
            "calculated_closing_balance": ZERO,
            "bank_closing_balance": ZERO,
            "flow_difference": ZERO,
            "book_bank_balance": money(book_bank_balance),
            "book_difference": money(book_bank_balance),
            "flow_balanced": False,
        }

    first = ordered[0]
    amounts = [safe_money(item.get("amount")) for item in ordered]
    opening_balance = safe_money(first.get("balance")) - amounts[0]
    income_total = sum((amount for amount in amounts if amount > ZERO), ZERO)
    expense_total = abs(sum((amount for amount in amounts if amount < ZERO), ZERO))
    calculated_closing = opening_balance + income_total - expense_total
    bank_closing = safe_money(ordered[-1].get("balance"))
    flow_difference = bank_closing - calculated_closing
    book_difference = bank_closing - book_bank_balance
    return {
        "has_data": True,
        "opening_balance": money(opening_balance),
        "income_total": money(income_total),
        "expense_total": money(expense_total),
        "calculated_closing_balance": money(calculated_closing),
        "bank_closing_balance": money(bank_closing),
        "flow_difference": money(flow_difference),
        "book_bank_balance": money(book_bank_balance),
        "book_difference": money(book_difference),
        "flow_balanced": abs(flow_difference) <= RECONCILIATION_AMOUNT_TOLERANCE,
    }


def _normalize_company_name_for_match(name: Any) -> str:
    raw = str(name or "").strip()
    if not raw:
        return ""
    raw = raw.replace("（", "(").replace("）", ")")
    return re.sub(r"[\s\u3000]+", "", raw)


def build_multi_account_balance_reconciliation(
    month_statements: List[Dict[str, Any]],
    book_bank_balance: Any,
    *,
    accounts: List[Dict[str, Any]] | None = None,
    prior_latest_by_account: Dict[str, Dict[str, Any]] | None = None,
    book_balance_by_account: Dict[str, Decimal] | None = None,
    unassigned_book_balance: Decimal = ZERO,
) -> Dict[str, Any]:
    """按对公账户分别校验余额连续性，并汇总各账户期末余额与总账 1002 核对。

    - 单账户公司（启用账户 <= 1 且流水未跨多个账户）结果与 build_balance_reconciliation
      完全兼容，仅附加 accounts 列表与 is_multi_account=False；
    - 多账户公司：
      1) 每张卡独立跑 build_balance_reconciliation 校验连续性；
      2) 当月 0 流水的沉睡户取 prior_latest_by_account（截至上月末最后一笔余额），
         若建账后从未导过流水则回落到 bank_accounts.openingBalance，避免总余额漏算；
      3) 若账户存在上期余额或非零期初余额，额外核对当月首笔反推期初是否衔接（opening_continuity_ok）。
    """
    acct_list = list(accounts or [])
    prior_map = dict(prior_latest_by_account or {})
    active_accts = [a for a in acct_list if a.get("isActive", True)]
    default_acct = next((a for a in active_accts if a.get("isDefault")), None) or (
        active_accts[0] if active_accts else None
    )
    default_id = str(default_acct["id"]) if default_acct else ""

    stmt_groups: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for stmt in month_statements:
        aid = str(stmt.get("bank_account_id") or "").strip() or default_id or "__default__"
        stmt_groups[aid].append(stmt)

    is_multi = len(active_accts) >= 2 or len(stmt_groups) >= 2
    if not is_multi:
        base = build_balance_reconciliation(month_statements, book_bank_balance)
        single_item = None
        if default_acct:
            acct_book_bal = (
                money(book_balance_by_account.get(default_id, ZERO))
                if book_balance_by_account is not None
                else money(book_bank_balance)
            )
            if month_statements:
                single_opening = base["opening_balance"]
                single_calculated = base["calculated_closing_balance"]
                single_closing = base["bank_closing_balance"]
                single_flow_balanced = base["flow_balanced"]
                single_source = "month_statement"
            elif prior_map.get(default_id) is not None:
                closing = safe_money(prior_map[default_id].get("balance"))
                single_opening = money(closing)
                single_calculated = money(closing)
                single_closing = money(closing)
                single_flow_balanced = True
                single_source = "prior_statement"
            else:
                single_opening = ZERO
                single_calculated = ZERO
                single_closing = ZERO
                single_flow_balanced = True
                single_source = "none"
            single_item = {
                "account_id": default_id,
                "account_name": str(default_acct.get("name") or "默认对公账户"),
                "bank_name": str(default_acct.get("bankName") or ""),
                "account_no_last4": str(default_acct.get("accountNoLast4") or ""),
                "statement_count": len(month_statements),
                "has_data": base["has_data"],
                "opening_balance": single_opening,
                "income_total": base["income_total"],
                "expense_total": base["expense_total"],
                "calculated_closing_balance": single_calculated,
                "bank_closing_balance": single_closing,
                "book_bank_balance": acct_book_bal,
                "book_difference": money(single_closing - acct_book_bal),
                "flow_difference": base["flow_difference"],
                "flow_balanced": single_flow_balanced,
                "balance_source": single_source,
                "opening_continuity_ok": True,
                "expected_opening_balance": None,
                "opening_difference": ZERO,
            }
        base["is_multi_account"] = False
        base["accounts"] = [single_item] if single_item else []
        base["unassigned_book_balance"] = money(unassigned_book_balance)
        return base

    acct_by_id = {str(a["id"]): a for a in acct_list}
    ordered_ids: List[str] = [str(a["id"]) for a in active_accts]
    for aid in stmt_groups:
        if aid not in ordered_ids:
            ordered_ids.append(aid)

    has_any_month_stmt = bool(month_statements)
    per_account: List[Dict[str, Any]] = []
    total_opening = ZERO
    total_income = ZERO
    total_expense = ZERO
    total_calculated = ZERO
    total_bank_closing = ZERO
    total_flow_diff = ZERO
    all_flow_balanced = True

    for aid in ordered_ids:
        meta = acct_by_id.get(aid) or {}
        acct_stmts = stmt_groups.get(aid, [])
        acct_opening_cfg = safe_money(meta.get("openingBalance"))
        prior_stmt = prior_map.get(aid)

        if acct_stmts:
            sub = build_balance_reconciliation(acct_stmts, ZERO)
            expected_open: Optional[Decimal] = None
            if prior_stmt is not None:
                expected_open = safe_money(prior_stmt.get("balance"))
            elif acct_opening_cfg != ZERO:
                expected_open = acct_opening_cfg
            open_diff = (sub["opening_balance"] - expected_open) if expected_open is not None else ZERO
            open_ok = True if expected_open is None else abs(open_diff) <= RECONCILIATION_AMOUNT_TOLERANCE
            item = {
                "account_id": aid,
                "account_name": str(meta.get("name") or "未命名账户"),
                "bank_name": str(meta.get("bankName") or ""),
                "account_no_last4": str(meta.get("accountNoLast4") or ""),
                "statement_count": len(acct_stmts),
                "has_data": True,
                "opening_balance": sub["opening_balance"],
                "income_total": sub["income_total"],
                "expense_total": sub["expense_total"],
                "calculated_closing_balance": sub["calculated_closing_balance"],
                "bank_closing_balance": sub["bank_closing_balance"],
                "flow_difference": sub["flow_difference"],
                "flow_balanced": sub["flow_balanced"],
                "balance_source": "month_statement",
                "opening_continuity_ok": open_ok,
                "expected_opening_balance": money(expected_open) if expected_open is not None else None,
                "opening_difference": money(open_diff),
            }
        else:
            if prior_stmt is not None:
                closing = safe_money(prior_stmt.get("balance"))
                source = "prior_statement"
            else:
                closing = acct_opening_cfg
                source = "opening_balance"
            item = {
                "account_id": aid,
                "account_name": str(meta.get("name") or "未命名账户"),
                "bank_name": str(meta.get("bankName") or ""),
                "account_no_last4": str(meta.get("accountNoLast4") or ""),
                "statement_count": 0,
                "has_data": False,
                "opening_balance": money(closing),
                "income_total": ZERO,
                "expense_total": ZERO,
                "calculated_closing_balance": money(closing),
                "bank_closing_balance": money(closing),
                "flow_difference": ZERO,
                "flow_balanced": True,
                "balance_source": source,
                "opening_continuity_ok": True,
                "expected_opening_balance": money(closing),
                "opening_difference": ZERO,
            }

        if book_balance_by_account is not None:
            acct_book = money(book_balance_by_account.get(aid, ZERO))
            item["book_bank_balance"] = acct_book
            item["book_difference"] = money(item["bank_closing_balance"] - acct_book)

        per_account.append(item)
        total_opening += item["opening_balance"]
        total_income += item["income_total"]
        total_expense += item["expense_total"]
        total_calculated += item["calculated_closing_balance"]
        total_bank_closing += item["bank_closing_balance"]
        total_flow_diff += item["flow_difference"]
        if not item["flow_balanced"]:
            all_flow_balanced = False

    book_bal = money(book_bank_balance)
    unassigned_bal = money(unassigned_book_balance)
    if not has_any_month_stmt:
        return {
            "has_data": False,
            "is_multi_account": True,
            "accounts": per_account,
            "opening_balance": money(total_opening),
            "income_total": ZERO,
            "expense_total": ZERO,
            "calculated_closing_balance": money(total_calculated),
            "bank_closing_balance": money(total_bank_closing),
            "flow_difference": ZERO,
            "book_bank_balance": book_bal,
            "book_difference": money(total_bank_closing - book_bal),
            "unassigned_book_balance": unassigned_bal,
            "flow_balanced": False,
        }

    return {
        "has_data": True,
        "is_multi_account": True,
        "accounts": per_account,
        "opening_balance": money(total_opening),
        "income_total": money(total_income),
        "expense_total": money(total_expense),
        "calculated_closing_balance": money(total_calculated),
        "bank_closing_balance": money(total_bank_closing),
        "flow_difference": money(total_flow_diff),
        "book_bank_balance": book_bal,
        "book_difference": money(total_bank_closing - book_bal),
        "unassigned_book_balance": unassigned_bal,
        "flow_balanced": all_flow_balanced,
    }


def identify_statement_fast_rule(
    stmt: Dict[str, Any],
    *,
    extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """Fast rule classifier for routine bank statement records (100% confidence).

    Identifies:
    1. 微信/财付通提现 -> 微信支付结算 (1012001)
    2. 支付宝提现 -> 支付宝结算 (1012002)
    3. 银行存款结息 -> 利息收入 (5603005)
    4. 企业实名打款验证微额 (<= 1.00 RMB) -> 营业外收入 (5301)
    5. 银行自身手续费/网银费/短信费 -> 银行及金融手续费 (5603002)
    """
    desc = str(stmt.get("description") or "").strip()
    amount = safe_money(stmt.get("amount"))
    date_str = str(stmt.get("transaction_date") or "")[:10]

    # 「退款/退回」是自有资金退回，绝不能进平台结算或营业外收入——
    # 应冲减前期付款挂的往来（见 _detect_refund_pairs），交给记忆规则/LLM。
    is_refund = bool(re.search(r"退款|退回|退还", desc))
    # 微额打款验证走第 4 条 micro_auth，不能被平台关键词截胡
    is_verification = bool(re.search(r"验证|认证|核验|测试", desc))

    # 1. 微信/财付通提现到账（收入方向，平台划转）。
    #    描述形如「财付通」「财付通支付科技有限公司 | 附言: 提现」等，
    #    平台名命中即视为划转；退款/验证两类已显式排除。
    if (
        re.search(r"财付通|微信|WeChat|Tenpay", desc, re.I)
        and amount > ZERO
        and not is_refund
        and not is_verification
    ):
        return {
            "type": "new",
            "category": "微信支付结算",
            "title": f"微信支付提现到账-{date_str}" if date_str else "微信支付提现到账",
            "confidence": 1.0,
            "rule": "wechat_withdrawal",
            "reason": "检测到财付通/微信支付提现到账，自动计入平台划转（借:银行存款 贷:微信支付待结算）",
        }

    # 2. 支付宝提现到账（收入方向，平台划转）
    if (
        re.search(r"支付宝|蚂蚁金服|Alipay", desc, re.I)
        and amount > ZERO
        and not is_refund
        and not is_verification
    ):
        return {
            "type": "new",
            "category": "支付宝结算",
            "title": f"支付宝提现到账-{date_str}" if date_str else "支付宝提现到账",
            "confidence": 1.0,
            "rule": "alipay_withdrawal",
            "reason": "检测到支付宝提现到账，自动计入平台划转（借:银行存款 贷:支付宝待结算）",
        }

    # 2b. 其他通用收单/聚合平台结算到账（由 Profile 的 reconciliation.bank_keywords 驱动，
    #     默认挂 1012099 其他平台待结算）。退款/验证两类沿用上面的排除口径；真正记账前
    #     仍会先找该平台账单原收入/手续费合并核销。
    if amount > ZERO and not is_refund and not is_verification:
        from services.platform_bill_registry import get_platform_bank_rules

        for bank_rule in get_platform_bank_rules(extra_profiles=extra_profiles):
            if bank_rule["key"] in ("wechat", "alipay"):
                continue
            keywords = bank_rule.get("bankKeywords") or []
            if not keywords:
                continue
            pattern = "|".join(re.escape(k) for k in keywords)
            if re.search(pattern, desc, re.I):
                label = bank_rule["label"]
                title_prefix = bank_rule["titlePrefix"]
                clearing_name = bank_rule["clearingName"]
                return {
                    "type": "new",
                    "category": bank_rule["category"],
                    "title": f"{title_prefix}-{date_str}" if date_str else title_prefix,
                    "confidence": 1.0,
                    "rule": bank_rule["rule"],
                    "reason": f"检测到{label}结算到账，自动计入平台划转（借:银行存款 贷:{clearing_name}）",
                }

    # 3. 银行利息/结息
    if any(k in desc for k in ["结息", "利息", "存款利息"]) and amount > ZERO:
        return {
            "type": "new",
            "category": "利息收入",
            "title": f"银行结息-{date_str}" if date_str else "银行结息",
            "confidence": 1.0,
            "rule": "bank_interest",
            "reason": "检测到银行存款利息，自动计入财务费用-利息收入",
        }

    # 4. 微额收款兜底（<= 1.00 元）：验证/测试类打款，无对价不构成经营收入。
    #    ponytail: 金额极小本身就是强信号——银行摘要常不写「验证」二字；退款已排除，
    #    微信/支付宝/利息在第 1-3 条先拦截，故不再要求关键词。
    if amount > ZERO and amount <= Decimal("1.00") and not is_refund:
        return {
            "type": "new",
            "category": "营业外收入",
            "title": f"微额验证款-{date_str}" if date_str else "微额验证款",
            "confidence": 1.0,
            "rule": "micro_auth",
            "reason": "金额极小（≤1.00 元）且非退款，判定为验证/测试类小额打款，计入营业外收入",
        }

    # 5. 银行自身手续费/网银费/短信费（仅支出方向；排除退款、预付、采购、罚款与非银行第三方公司）
    if (
        amount < ZERO
        and not is_refund
        and not _PREPAYMENT_RE.search(desc)
        and not _PROCUREMENT_RE.search(desc)
        and not _PENALTY_EXPENSE_RE.search(desc)
    ):
        fee_match = _BANK_FEE_RE.search(desc)
        if fee_match:
            counterparty = extract_statement_counterparty(desc)
            is_non_bank_vendor = bool(
                counterparty
                and _NON_BANK_ENTITY_RE.search(counterparty)
                and not _BANK_INSTITUTION_RE.search(counterparty)
            )
            if not is_non_bank_vendor:
                return {
                    "type": "new",
                    "category": "银行及金融手续费",
                    "accountCode": "5603002",
                    "accountName": "财务费用-手续费",
                    "title": f"银行手续费-{date_str}" if date_str else "银行手续费",
                    "confidence": 0.98,
                    "rule": "bank_fee",
                    "reason": f"银行摘要命中「{fee_match.group(0)}」，自动计入财务费用-手续费（5603002）",
                }

    return None


def identify_internal_transfer_rule(
    stmt: Dict[str, Any],
    *,
    company_name: str = "",
    own_accounts: List[Dict[str, Any]] | None = None,
) -> Optional[Dict[str, Any]]:
    """识别本公司自有对公银行账户间同名互转，走 1012003 银行互转在途过渡科目。

    触发条件（排除退款/验证/利息/税费/工资）：
    1. 流水提取出的对手方户名与本公司名称一致（长度 >= 4）；或
    2. 流水描述包含本公司另一启用银行账户的完整/长账号（>= 6 位）。
    """
    desc = str(stmt.get("description") or "").strip()
    amount = safe_money(stmt.get("amount"))
    if not desc or amount == ZERO:
        return None
    if re.search(r"退款|退回|退还|验证|认证|结息|利息|手续费|工资|社保|公积金|税务|税款", desc):
        return None

    date_str = str(stmt.get("transaction_date") or "")[:10]
    stmt_acct_id = str(stmt.get("bank_account_id") or "").strip()
    norm_company = _normalize_company_name_for_match(company_name)
    counterparty = _normalize_company_name_for_match(extract_statement_counterparty(desc))

    matched_other_account: Optional[Dict[str, Any]] = None
    active_accounts = [a for a in (own_accounts or []) if a.get("isActive", True)]
    compact_desc = re.sub(r"[\s\-_]+", "", desc).upper()
    for acct in active_accounts:
        if stmt_acct_id and str(acct.get("id") or "") == stmt_acct_id:
            continue
        acct_no = re.sub(r"[\s\-_]+", "", str(acct.get("accountNo") or "")).upper()
        if len(acct_no) >= 6 and acct_no in compact_desc:
            matched_other_account = acct
            break

    matched_company_name = False
    if len(norm_company) >= 4:
        if counterparty:
            matched_company_name = counterparty == norm_company or norm_company in counterparty
        else:
            lead = _normalize_company_name_for_match(desc.split("|", 1)[0])
            matched_company_name = lead == norm_company or norm_company in lead
    if not matched_company_name and matched_other_account is None:
        return None

    other_label = (
        f"「{matched_other_account['name']}」"
        if matched_other_account and matched_other_account.get("name")
        else "本公司另一对公账户"
    )
    if amount < ZERO:
        return {
            "type": "new",
            "category": "自有账户互转",
            "accountCode": "1012003",
            "accountName": "银行互转在途",
            "title": f"自有账户转出-{date_str}" if date_str else "自有账户转出",
            "confidence": 0.98,
            "rule": "own_account_transfer",
            "reason": (
                f"对手方命中{other_label}，判定为对公账户间资金互转"
                "（借:银行互转在途 1012003 / 贷:银行存款 1002）；转入卡入账后在途自动归零"
            ),
        }
    return {
        "type": "new",
        "category": "自有账户互转",
        "accountCode": "1012003",
        "accountName": "银行互转在途",
        "title": f"自有账户转入-{date_str}" if date_str else "自有账户转入",
        "confidence": 0.98,
        "rule": "own_account_transfer",
        "reason": (
            f"对手方命中{other_label}，判定为对公账户间资金互转"
            "（借:银行存款 1002 / 贷:银行互转在途 1012003）；与转出卡核销后在途自动归零"
        ),
    }


async def _load_company_name_and_accounts(company_id: str) -> tuple[str, List[Dict[str, Any]]]:
    """读取本公司名称与启用银行账户列表（用于互转识别与按户核对，异常不阻断主流程）。"""
    from services.bank_account_service import list_bank_accounts

    company_name = ""
    try:
        conn = await get_conn()
        try:
            cursor = await conn.execute(
                "SELECT payload FROM auth_companies WHERE company_id = ?",
                (company_id,),
            )
            row = await cursor.fetchone()
            if row:
                raw_payload = row["payload"]
                parsed = json.loads(raw_payload) if isinstance(raw_payload, str) else raw_payload
                if isinstance(parsed, dict):
                    company_name = str(parsed.get("name") or parsed.get("companyName") or "").strip()
        finally:
            await conn.close()
    except Exception:
        company_name = ""

    try:
        accounts = await list_bank_accounts(company_id, include_inactive=True)
    except Exception:
        accounts = []
    return company_name, accounts


async def _load_prior_latest_statements_by_account(
    company_id: str,
    month: str,
    *,
    default_account_id: str = "",
) -> Dict[str, Dict[str, Any]]:
    """查询各账户截至 month 之前（严格 < month）的最后一笔流水，用于沉睡户余额与期初衔接核对。"""
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT * FROM bank_statements WHERE company_id = ? "
            f"AND substr(transaction_date, 1, 7) < ? ORDER BY {_STATEMENT_ORDER}",
            (company_id, month),
        )
        prior_rows = [dict(r) for r in await cursor.fetchall()]
    finally:
        await conn.close()

    by_acct: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in prior_rows:
        aid = str(row.get("bank_account_id") or "").strip() or default_account_id or "__default__"
        by_acct[aid].append(row)

    latest: Dict[str, Dict[str, Any]] = {}
    for aid, items in by_acct.items():
        ordered = _order_statements_chronologically(items)
        if ordered:
            latest[aid] = ordered[-1]
    return latest


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def find_duplicate_bank_entries(
    session: AsyncSession,
    company_id: str,
    statement_date: date,
    signed_amount: Decimal,
) -> list[Dict[str, Any]]:
    """找与这笔流水等额同向、流水当日及之前 3 天内、且尚未对账的银行存款凭证。

    命中即说明账上已经记过这笔钱：应当配对而不是新建凭证，否则 1002 会重复计入。
    晚于流水日的凭证不算重复（那是"先付款、后收票/后补记"，应走往来暂付模型，
    配上去会让流水所在期间的银行核对永远关不上）。
    """
    from sqlalchemy import select, text

    from db.models import JournalEntry, JournalLine, ReconciliationLink

    if safe_money(signed_amount) == ZERO:
        return []
    line_direction = "debit" if safe_money(signed_amount) > ZERO else "credit"
    rows = (await session.execute(
        select(JournalEntry.id, JournalEntry.summary, JournalEntry.occurred_on)
        .join(JournalLine, JournalLine.journal_entry_id == JournalEntry.id)
        .where(
            JournalEntry.company_id == company_id,
            # reversed 不算重复：红冲后重新入账正是用户想要的路径
            JournalEntry.status.in_(("draft", "pending_review", "posted")),
            JournalEntry.entry_type == "standard",
            JournalEntry.occurred_on >= statement_date - timedelta(days=3),
            JournalEntry.occurred_on <= statement_date,
            JournalLine.company_id == company_id,
            JournalLine.account_code == "1002",
            JournalLine.direction == line_direction,
            JournalLine.amount == abs(safe_money(signed_amount)),
        )
        .limit(10)
    )).all()
    if not rows:
        return []

    ids = [row[0] for row in rows]
    linked_ids = set((await session.execute(
        select(ReconciliationLink.journal_entry_id).where(
            ReconciliationLink.company_id == company_id,
            ReconciliationLink.status == "confirmed",
            ReconciliationLink.journal_entry_id.in_(ids),
        )
    )).scalars().all())
    legacy_matched_ids = set((await session.execute(
        text(
            "SELECT matched_entry_id FROM bank_statements "
            "WHERE company_id = :company AND matched_entry_id IS NOT NULL"
        ),
        {"company": company_id},
    )).scalars().all())

    return [
        {"id": row[0], "title": row[1], "date": str(row[2])}
        for row in rows
        if row[0] not in linked_ids and row[0] not in legacy_matched_ids
    ]


def _direction_matches_statement(stmt_amount: Any, direction: str) -> bool:
    """Return whether an entry direction can reconcile to a statement sign."""
    stmt_amount = safe_money(stmt_amount)
    if stmt_amount > ZERO:
        return direction in ("income", "owner_transfer")
    if stmt_amount < ZERO:
        return direction in ("expense", "owner_transfer")
    return True


def _entry_not_after_statement(entry_occur_date: Any, stmt_date: Any) -> bool:
    """候选凭证所属月不得晚于流水所属月（按记账期间口径，不按自然日）。

    月份晚于流水才是跨期配对（如 5 月付款、6 月收发票）：应走往来暂付模型
    （当期挂 122199、收票时冲销），而不是把 5 月流水跨期配到 6 月凭证——
    那会让两个月的银行核对都关不上。同一期间内的先付款后开票（如 11-09
    付款、11-10 收票）月度银行余额与损益完全等价，应当允许配对；按自然日
    比较会把这种正常业务误判为跨期。空日期无法判定时放行。
    """
    entry_month = str(entry_occur_date or "")[:7]
    stmt_month = str(stmt_date or "")[:7]
    if not entry_month or not stmt_month:
        return True
    return entry_month <= stmt_month


async def _load_reversed_entry_ids(company_id: str) -> set:
    """已红冲/作废凭证 id 集合。

    红冲不回写 legacy 投影 payload（无 status 键），候选构建只看投影会继续
    把被冲销凭证当配对候选 → 确认配对必报"已作废或冲销的凭证不能用于新对账"。
    以核心 journal_entries 的状态为准；legacy 夹具库无此表时返回空集。
    """
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT id FROM journal_entries WHERE company_id = ? AND status = 'reversed'",
            (company_id,),
        )
        rows = await cursor.fetchall()
        return {str(row["id"]) for row in rows}
    except Exception:
        # legacy 夹具库可能没有 journal_entries 表（纯投影测试环境）
        return set()
    finally:
        await conn.close()


def _fallback_classification_for_statement(stmt: Dict[str, Any], confidence: float = 0.3) -> Dict[str, Any]:
    stmt_amount = safe_money(stmt.get("amount"))
    if stmt_amount < ZERO and is_ambiguous_tax_channel_description(str(stmt.get("description") or "")):
        # 通道词兜底也给出税费模糊组，别退化成「其他支出」让用户无从选起
        return _tax_channel_classification(stmt)
    is_income = stmt_amount > ZERO
    return {
        "direction": "income" if is_income else "expense",
        "category": "其他业务收入" if is_income else "其他支出",
        "accountCode": "5051" if is_income else "5602999",
        "accountName": "其他业务收入" if is_income else "管理费用-其他",
        "title": stmt.get("description", ""),
        "confidence": confidence,
        "reason": "无法自动分类，已按流水收支方向生成草稿",
    }


def _statement_business_purpose_text(description: Any) -> str:
    """Remove counterparty and generic bank wording, leaving actual business evidence."""
    text = re.sub(r"\(对方\s*[:：].*?\)\s*$", "", str(description or ""), flags=re.I)
    text = _GENERIC_BANK_MEMO_RE.sub("", text)
    return re.sub(r"[\W_]+", "", text, flags=re.UNICODE)


def _needs_business_purpose_confirmation(stmt: Dict[str, Any]) -> bool:
    """A bank transfer with only a company name and generic memo needs user input."""
    return len(_statement_business_purpose_text(stmt.get("description"))) < 2


def _business_purpose_confirmation_classification(
    stmt: Dict[str, Any], reason: str = ""
) -> Dict[str, Any]:
    result = _fallback_classification_for_statement(stmt, confidence=0.45)
    date_str = str(stmt.get("transaction_date") or "")[:10]
    result["title"] = f"待确认业务用途-{date_str}" if date_str else "待确认业务用途"
    result["reason"] = reason or (
        "银行摘要只有交易对方和汇兑/往来款等默认备注，无法确定真实业务用途；"
        "请选择实际分类后再入账"
    )
    result["requiresConfirmation"] = True
    return result


def _counterparty_it_industry_evidence(stmt: Dict[str, Any]) -> str:
    """Extract a generic IT-industry cue from the counterparty name only."""
    match = re.search(r"\(对方\s*[:：]\s*(.*?)\)\s*$", str(stmt.get("description") or ""))
    if not match:
        return ""
    industry = _COUNTERPARTY_IT_INDUSTRY_RE.search(match.group(1))
    return industry.group(0) if industry else ""


def _industry_inferred_it_classification(
    stmt: Dict[str, Any], industry: str, model_category: str = ""
) -> Dict[str, Any]:
    date_str = str(stmt.get("transaction_date") or "")[:10]
    source = f"；模型初判为「{model_category}」" if model_category else ""
    return {
        "direction": "expense",
        "category": "信息技术服务费",
        "accountCode": "5602015",
        "accountName": "管理费用-信息技术服务费",
        "title": f"信息技术服务费-{date_str}" if date_str else "信息技术服务费",
        "confidence": 0.72,
        "requiresConfirmation": True,
        "reason": (
            f"交易对手名称包含「{industry}」行业词，银行摘要缺少更具体业务说明{source}；"
            "按低置信度信息技术服务费建议，入账前请核对合同或发票"
        ),
    }


def identify_explicit_it_service_rule(
    stmt: Dict[str, Any], business_context: str = ""
) -> Optional[Dict[str, Any]]:
    """Use explicit API/software/service wording without maintaining vendor allowlists."""
    amount = safe_money(stmt.get("amount"))
    description = " ".join(
        part for part in (
            str(stmt.get("description") or "").strip(),
            business_context.strip(),
        ) if part
    )
    if amount >= ZERO or _PREPAYMENT_RE.search(description):
        return None
    match = _EXPLICIT_IT_SERVICE_RE.search(description)
    if not match:
        return None
    date_str = str(stmt.get("transaction_date") or "")[:10]
    return {
        "type": "new",
        "category": "信息技术服务费",
        "title": f"信息技术服务费-{date_str}" if date_str else "信息技术服务费",
        "confidence": 0.94,
        "rule": "explicit_it_service_rule",
        "reason": f"银行摘要明确包含「{match.group(0)}」，按信息技术服务费入账",
    }


def guard_statement_classification(
    stmt: Dict[str, Any],
    classification: Dict[str, Any],
    business_context: str = "",
) -> Dict[str, Any]:
    """Reject classifications that require evidence absent from the bank statement."""
    if business_context.strip():
        return classification
    category = str(classification.get("category") or "").strip()
    description = str(stmt.get("description") or "")
    # 财税库行通道词不能仅凭「社保」二字判社保：模型偶发归社保时改回税费模糊组
    # （只对支出方向生效，收入侧「税务退费」等不能翻成支出）
    if (
        category == "社保公积金"
        and safe_money(stmt.get("amount")) < ZERO
        and is_ambiguous_tax_channel_description(description)
    ):
        return _tax_channel_classification(stmt)
    needs_confirmation = _needs_business_purpose_confirmation(stmt)
    industry = _counterparty_it_industry_evidence(stmt) if needs_confirmation else ""
    if category == "供应商付款" and not _PROCUREMENT_RE.search(description):
        if industry:
            return _industry_inferred_it_classification(stmt, industry, category)
        return _business_purpose_confirmation_classification(
            stmt,
            "摘要没有货款、采购款或应付账款等采购证据，不能仅凭公司名称记入应付账款；"
            "请确认这是采购挂账、服务费用还是其他往来",
        )
    if category == "银行及金融手续费" and not _BANK_FEE_RE.search(description):
        return _business_purpose_confirmation_classification(
            stmt,
            "摘要只有普通服务费，没有银行手续费、转账费或账户管理费证据；"
            "请先确认实际服务内容",
        )
    if industry and category in {"往来款", "其他支出", "信息技术服务费"}:
        return _industry_inferred_it_classification(stmt, industry, category)
    return classification


_DIRECTION_SYNONYMS = {
    "income": "income", "收入": "income", "进账": "income", "收款": "income",
    "转入": "income", "inflow": "income", "credit": "income",
    "expense": "expense", "支出": "expense", "付款": "expense", "转出": "expense",
    "outflow": "expense", "debit": "expense",
    "owner_transfer": "owner_transfer", "ownertransfer": "owner_transfer",
    "股东投入": "owner_transfer", "股东垫付": "owner_transfer", "往来": "owner_transfer",
}


def _normalize_statement_direction(value: Any) -> Optional[str]:
    """把模型返回的方向（中英文/同义词/大小写）归一为 income|expense|owner_transfer。"""
    if value is None:
        return None
    key = str(value).strip().lower().replace("-", "_").replace(" ", "")
    if key in _DIRECTION_SYNONYMS:
        return _DIRECTION_SYNONYMS[key]
    # "owner transfer" 去空格后是 ownertransfer，已在映射表里；其余未知值返回 None
    return None


def _classification_confidence(classification: Dict[str, Any], default: float = 0.5) -> float:
    try:
        value = float(classification.get("confidence"))
    except (TypeError, ValueError):
        return default
    return min(max(value, 0.0), 1.0)


_ALLOWED_SUGGESTED_SUB_PARENTS = frozenset({
    "5001", "5051", "5301", "5401", "5402", "5601", "5602", "5603", "5711",
})


def _sanitize_suggested_sub_account(classification: Dict[str, Any]) -> Dict[str, Any]:
    """校验 LLM 返回的 suggestedSubAccount；合法且有效时保底提升置信度避免被当成无信息兜底。"""
    cleaned = dict(classification or {})
    raw = cleaned.get("suggestedSubAccount")
    if isinstance(raw, dict):
        parent = str(raw.get("parentCode") or "").strip()
        name = str(raw.get("name") or "").strip()[:60]
        if parent in _ALLOWED_SUGGESTED_SUB_PARENTS and len(name) >= 2:
            cleaned["suggestedSubAccount"] = {"parentCode": parent, "name": name}
            if _classification_confidence(cleaned, 0.5) < 0.5:
                cleaned["confidence"] = 0.78
            return cleaned
        cleaned["suggestedSubAccount"] = None
    elif "suggestedSubAccount" in cleaned:
        cleaned["suggestedSubAccount"] = None
    return cleaned


def _ensure_classification_direction(stmt: Dict[str, Any], classification: Dict[str, Any]) -> Dict[str, Any]:
    """校正模型分类的收支方向。

    - 方向缺失/无法识别：方向由流水正负决定，保留模型的分类，置信度封顶 0.8。
    - 方向自相矛盾：整条退回兜底（分类很可能也判错，不能沿用）。
    """
    stmt_amount = safe_money(stmt.get("amount"))
    cleaned = dict(classification or {})
    category = str(cleaned.get("category") or "").strip()
    if not category:
        fallback = _fallback_classification_for_statement(stmt)
        original_reason = str(cleaned.get("reason") or "").strip()
        fallback["reason"] = f"{original_reason}；模型未给出分类" if original_reason else "模型未给出分类，已按流水收支方向生成草稿"
        return fallback

    direction = _normalize_statement_direction(cleaned.get("direction"))
    if direction is None:
        direction = "income" if stmt_amount > ZERO else "expense"
        cleaned["direction"] = direction
        cleaned["confidence"] = min(_classification_confidence(cleaned, 0.8), 0.8)
        reason = str(cleaned.get("reason") or "").strip()
        cleaned["reason"] = f"{reason}（方向按流水收支推断）" if reason else "方向按流水收支推断"
        cleaned.setdefault("title", stmt.get("description", ""))
        return _sanitize_suggested_sub_account(cleaned)

    if _direction_matches_statement(stmt_amount, direction):
        cleaned["direction"] = direction
        cleaned["confidence"] = _classification_confidence(cleaned)
        if not str(cleaned.get("title") or "").strip():
            cleaned["title"] = stmt.get("description", "")
        return _sanitize_suggested_sub_account(cleaned)

    fallback = _fallback_classification_for_statement(stmt)
    original_reason = str(cleaned.get("reason") or "").strip()
    if original_reason:
        fallback["reason"] = f"{original_reason}; 已按流水收支方向校正"
    return fallback


def _bank_effect_from_voucher(voucher: Dict[str, Any]) -> Decimal:
    """Return the net 1002 bank impact: debit positive, credit negative."""
    bank_effect = ZERO
    for line in voucher.get("debit", []) or []:
        if line.get("accountCode") == "1002":
            bank_effect += safe_money(line.get("amount"))
    for line in voucher.get("credit", []) or []:
        if line.get("accountCode") == "1002":
            bank_effect -= safe_money(line.get("amount"))
    return money(bank_effect)


def _account_effect_from_voucher(voucher: Dict[str, Any], account_code: str) -> Decimal:
    """Return one account's signed debit-positive, credit-negative effect."""
    effect = ZERO
    for line in voucher.get("debit", []) or []:
        if line.get("accountCode") == account_code:
            effect += safe_money(line.get("amount"))
    for line in voucher.get("credit", []) or []:
        if line.get("accountCode") == account_code:
            effect -= safe_money(line.get("amount"))
    return money(effect)

def _entry_bank_effect_from_payload(payload: Dict[str, Any]) -> Decimal:
    """Return the signed bank impact represented by an entry payload."""
    voucher = payload.get("voucherLines") or {}
    if voucher:
        return _bank_effect_from_voucher(voucher)

    amount = safe_money(payload.get("amount"))
    direction = str(payload.get("direction") or "").strip()
    category = str(payload.get("category") or "").strip()

    if direction == "income":
        return abs(amount)
    if direction == "expense":
        return -abs(amount)
    if direction == "owner_transfer":
        if amount < 0 or category in ("股东取现", "老板取现"):
            return -abs(amount)
        return abs(amount)
    return amount


def _platform_clearing_effect(voucher: Dict[str, Any]) -> Decimal:
    """凭证对平台待结算科目的净影响（借正贷负）。

    微信、支付宝的资金路径相同：先挂各自待结算科目，提现再转银行存款。
    单条凭证只应命中一个平台科目；求和是为了兼容拆分到同一科目的多行。
    """
    return money(sum((
        _account_effect_from_voucher(voucher, code) for code in PLATFORM_CLEARING_CODES
    ), ZERO))


PLATFORM_CLEARING_INFO: Dict[str, Dict[str, str]] = {
    WECHAT_CLEARING_CODE: {
        "platform": "wechat", "clearingCode": WECHAT_CLEARING_CODE,
        "label": "微信支付", "clearingName": "微信支付待结算",
        "category": "微信支付结算", "reconciliationType": "wechat_settlement",
        "titlePrefix": "微信支付净额结算",
    },
    ALIPAY_CLEARING_CODE: {
        "platform": "alipay", "clearingCode": ALIPAY_CLEARING_CODE,
        "label": "支付宝", "clearingName": "支付宝待结算",
        "category": "支付宝结算", "reconciliationType": "alipay_settlement",
        "titlePrefix": "支付宝净额结算",
    },
    OTHER_PLATFORM_CLEARING_CODE: {
        "platform": "other_platform", "clearingCode": OTHER_PLATFORM_CLEARING_CODE,
        "label": "其他平台", "clearingName": "其他平台待结算",
        "category": "其他平台结算", "reconciliationType": "platform_settlement",
        "titlePrefix": "其他平台净额结算",
    },
    LEGACY_PLATFORM_CLEARING_CODE: {
        "platform": "platform", "clearingCode": LEGACY_PLATFORM_CLEARING_CODE,
        "label": "平台", "clearingName": "其他货币资金",
        "category": "平台提现结算", "reconciliationType": "platform_settlement",
        "titlePrefix": "平台净额结算",
    },
}


def _clearing_info_from_rule(rule: Dict[str, Any], clearing_code: str = "") -> Dict[str, str]:
    code = clearing_code or str(rule.get("clearingCode") or OTHER_PLATFORM_CLEARING_CODE)
    return {
        "platform": str(rule["key"]),
        "clearingCode": code,
        "label": str(rule["label"]),
        "clearingName": str(rule["clearingName"]),
        "category": str(rule["category"]),
        "reconciliationType": str(rule["settlementSource"]),
        "titlePrefix": str(rule["settlementTitlePrefix"]),
    }


def _platform_clearing_code(voucher: Dict[str, Any]) -> str:
    for code in PLATFORM_CLEARING_CODES:
        if _account_effect_from_voucher(voucher, code) != ZERO:
            return code
    return ""


def platform_clearing_codes_for_payloads(payloads: List[Dict[str, Any]]) -> set[str]:
    """一组待核销凭证实际命中的平台清算科目集合（空集 = 无平台待结算影响）。"""
    codes = {_platform_clearing_code(payload.get("voucherLines") or {}) for payload in payloads}
    codes.discard("")
    return codes


def platform_clearing_code_for_payloads(payloads: List[Dict[str, Any]]) -> str:
    """单一平台清算科目；混合平台返回空串由调用方拒绝。"""
    codes = platform_clearing_codes_for_payloads(payloads)
    return next(iter(codes)) if len(codes) == 1 else ""


def platform_clearing_info(
    statement: Dict[str, Any],
    payloads: List[Dict[str, Any]],
    *,
    extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, str]:
    """清算科目优先取凭证事实与具体平台元数据；共用 1012099 时按凭证平台/流水摘要区分，不再硬编码汇来米。"""
    from services.platform_bill_registry import get_platform_bank_rules, get_platform_by_source

    code = platform_clearing_code_for_payloads(payloads)
    rules_by_key = {item["key"]: item for item in get_platform_bank_rules(extra_profiles=extra_profiles)}

    # 1. 优先从待核销凭证识别唯一具体平台（解决 1012099 多平台共用时的标题与来源识别）
    platform_keys: set[str] = set()
    for payload in payloads:
        pkey = str(payload.get("platform") or "").strip()
        if pkey in rules_by_key:
            platform_keys.add(pkey)
            continue
        meta = get_platform_by_source(str(payload.get("source") or ""), extra_profiles=extra_profiles)
        if meta and meta["key"] in rules_by_key:
            platform_keys.add(meta["key"])
    if len(platform_keys) == 1:
        only_key = next(iter(platform_keys))
        return _clearing_info_from_rule(rules_by_key[only_key], clearing_code=code)

    # 2. 凭证未标明具体平台时，按流水摘要匹配各平台银行关键词
    description = str(statement.get("description") or "")
    for rule in rules_by_key.values():
        keywords = rule.get("bankKeywords") or []
        if not keywords:
            continue
        pattern = "|".join(re.escape(k) for k in keywords)
        if re.search(pattern, description, re.I):
            return _clearing_info_from_rule(rule, clearing_code=code)

    # 3. 兜底：按科目默认映射（历史 1012 / 1012001 / 1012002 / 1012099）
    if code in PLATFORM_CLEARING_INFO:
        return PLATFORM_CLEARING_INFO[code]
    return PLATFORM_CLEARING_INFO[WECHAT_CLEARING_CODE]


def _entry_group_reconciliation_effect(payload: Dict[str, Any]) -> Decimal:
    """Return the cash/settlement effect used when grouping entries to one statement.

    Platform merchant transactions accrue through their clearing account
    (1012001 微信 / 1012002 支付宝 / 1012 历史) before the net receipt reaches
    the bank, so a gross receipt plus its fee must be reconciled from the
    clearing-account net effect.
    """
    voucher = payload.get("voucherLines") or {}
    if not voucher:
        return _entry_bank_effect_from_payload(payload)
    bank_effect = _bank_effect_from_voucher(voucher)
    if bank_effect != ZERO:
        return bank_effect
    settlement_effect = _platform_clearing_effect(voucher)
    if settlement_effect != ZERO:
        return settlement_effect
    return bank_effect


def _entry_direction_for_bank_effect(payload: Dict[str, Any], bank_effect: Decimal) -> str:
    direction = str(payload.get("direction") or "").strip()
    if direction == "owner_transfer":
        return "owner_transfer"
    if bank_effect > 0:
        return "income"
    if bank_effect < 0:
        return "expense"
    return direction


def _amount_difference(statement_amount: Any, entry_bank_effect: Any) -> Decimal:
    return money(safe_money(statement_amount) - safe_money(entry_bank_effect))


def build_reconciliation_check(statement_amount: Any, payload: Dict[str, Any]) -> Dict[str, Any]:
    statement_amount = safe_money(statement_amount)
    entry_bank_effect = _entry_bank_effect_from_payload(payload)
    direction = _entry_direction_for_bank_effect(payload, entry_bank_effect)
    difference = _amount_difference(statement_amount, entry_bank_effect)
    sign_matches = (
        abs(statement_amount) <= RECONCILIATION_AMOUNT_TOLERANCE
        or abs(entry_bank_effect) <= RECONCILIATION_AMOUNT_TOLERANCE
        or (statement_amount > 0 and entry_bank_effect > 0)
        or (statement_amount < 0 and entry_bank_effect < 0)
    )
    return {
        "statementAmount": money(statement_amount),
        "entryBankEffect": money(entry_bank_effect),
        "difference": difference,
        "amountMatches": abs(difference) <= RECONCILIATION_AMOUNT_TOLERANCE,
        "directionMatches": sign_matches and _direction_matches_statement(statement_amount, direction),
        "direction": direction,
    }


def build_group_reconciliation_check(
    statement_amount: Any,
    payloads: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Validate one bank statement against the aggregate bank effect of many entries.

    组内只要有任何凭证真正动了银行存款（1002），整组就按银行影响对账：平台结算链
    （收入计提/手续费挂 1012001 待结算，结算凭证借 1002 贷 1012001）里，挂账凭证的
    清算户影响已被结算凭证吸收，再按清算净额计入会双重计数——2026-11 生产案例：
    [结算凭证 58.47 + 收入计提 59.00 + 手续费 -0.53] 被算成 116.94，结账向导
    「高风险对账问题」据此误锁关账。清算户净额只在该组没有任何 1002 影响
    （银行到账直接对到计提/手续费凭证）时才作为对账口径（毛收入 - 手续费 = 到账净额）。
    """
    statement_amount = safe_money(statement_amount)
    bank_effect = money(sum((
        _entry_bank_effect_from_payload(payload)
        for payload in payloads
    ), ZERO))
    if bank_effect != ZERO:
        entry_bank_effect = bank_effect
        per_entry_effect = _entry_bank_effect_from_payload
    else:
        entry_bank_effect = money(sum((
            _entry_group_reconciliation_effect(payload)
            for payload in payloads
        ), ZERO))
        per_entry_effect = _entry_group_reconciliation_effect
    difference = _amount_difference(statement_amount, entry_bank_effect)
    direction_matches = (
        abs(statement_amount) <= RECONCILIATION_AMOUNT_TOLERANCE
        or abs(entry_bank_effect) <= RECONCILIATION_AMOUNT_TOLERANCE
        or (statement_amount > 0 and entry_bank_effect > 0)
        or (statement_amount < 0 and entry_bank_effect < 0)
    )
    return {
        "statementAmount": money(statement_amount),
        "entryBankEffect": entry_bank_effect,
        "difference": difference,
        "amountMatches": abs(difference) <= RECONCILIATION_AMOUNT_TOLERANCE,
        "directionMatches": direction_matches,
        "entryEffects": [
            {
                "entryId": str(payload.get("id") or ""),
                "title": str(payload.get("title") or ""),
                "bankEffect": money(per_entry_effect(payload)),
            }
            for payload in payloads
        ],
    }


def diagnose_matched_statement_effect(
    statement: Dict[str, Any],
    payloads: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Explain why a confirmed match does not reproduce the bank's 1002 effect."""
    statement_amount = safe_money(statement.get("amount"))
    bank_effect = money(sum((
        _bank_effect_from_voucher(payload.get("voucherLines") or {})
        for payload in payloads
    ), ZERO))
    difference = money(statement_amount - bank_effect)
    if abs(difference) <= RECONCILIATION_AMOUNT_TOLERANCE:
        return None

    settlement_effect = money(sum((
        _platform_clearing_effect(payload.get("voucherLines") or {})
        for payload in payloads
    ), ZERO))
    clearing_info = platform_clearing_info(statement, payloads)
    entry_ids = [str(payload.get("id") or "") for payload in payloads if payload.get("id")]
    titles = [str(payload.get("title") or "") for payload in payloads if payload.get("title")]

    issue_type = "bank_effect_mismatch"
    reason = "已匹配账目的银行存款影响与流水金额不一致"
    repairable = False
    repair_label = "查看账目"
    repair_description = "请核对匹配账目的凭证科目和金额"

    if (
        abs(bank_effect) <= RECONCILIATION_AMOUNT_TOLERANCE
        and abs(settlement_effect - statement_amount) <= RECONCILIATION_AMOUNT_TOLERANCE
    ):
        issue_type = "missing_settlement_voucher"
        reason = f"缺少{clearing_info['label']}待结算转入银行存款的结算凭证"
        repairable = True
        repair_label = "生成结算凭证"
        repair_description = (
            f"生成银行存款与{clearing_info['clearingName']}之间的 {abs(statement_amount):.2f} 元结算凭证"
        )
    elif abs(bank_effect + statement_amount) <= RECONCILIATION_AMOUNT_TOLERANCE:
        auto_entry = len(payloads) == 1 and (
            str(payloads[0].get("source") or "") == "bank_import"
            or str(payloads[0].get("id") or "").startswith("bank-")
        )
        issue_type = "reversed_bank_direction"
        reason = "银行存款方向与流水方向相反"
        repairable = auto_entry
        repair_label = "修正凭证方向" if auto_entry else "查看账目"
        repair_description = "交换该自动生成凭证的借贷方向，使银行存款方向与流水一致"

    return {
        "statementId": str(statement.get("id") or ""),
        "date": str(statement.get("transaction_date") or "")[:10],
        "description": str(statement.get("description") or ""),
        "statementAmount": statement_amount,
        "bankEffect": bank_effect,
        "settlementEffect": settlement_effect,
        "difference": difference,
        "type": issue_type,
        "reason": reason,
        "repairable": repairable,
        "repairLabel": repair_label,
        "repairDescription": repair_description,
        "entryIds": entry_ids,
        "entryTitles": titles,
    }

_schema_ready = False

# 流水排序的唯一定义：同秒多笔只靠日期分不出先后，靠导入时保存的文件行序
# （同一份银行导出在同一秒内按行号升序排列即真实时序）；没有行序的历史行
# 退回 id。从 "ORDER BY transaction_date" 改成这个片段的地方必须一起改，
# 否则列表顺序与余额核对顺序会各说各话。
_STATEMENT_ORDER = (
    "transaction_date ASC, source_row_index IS NULL, source_row_index ASC, id ASC"
)


def normalize_bank_reference(value: Any) -> str:
    """银行流水号归一化；返回空串表示"该行没有可用的引用号"。

    引用号是银行给的交易身份，可以直接判重；但只有能精确表示的才收：
    JSON 数字超过 2^53 已在浏览器端丢精度（中国银行「记录标识号」25 位就是
    这种，读出来是 259755500999999978999999978 的垃圾值），宁可当作没有。
    """
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, float):
        # 超出 2^53 的浮点已经丢精度，int() 出来的是看似完整的假号码
        if not value.is_integer() or abs(value) > 2**53 - 1:
            return ""
        value = int(value)
    text_value = str(value).strip().replace(" ", "").replace("\u3000", "")
    if not text_value:
        return ""
    # 科学计数法：精度已不可逆（Excel 存大数的典型形态）
    if re.search(r"[eE][+-]?\d", text_value):
        return ""
    if re.fullmatch(r"\d+\.0+", text_value):
        text_value = text_value.split(".", 1)[0]
    if re.fullmatch(r"0+", text_value):
        # 全零是「客户业务编号」这类占位列，不是身份
        return ""
    if len(text_value) > 64:
        return ""
    return text_value


async def _ensure_schema() -> None:
    """进程级一次性 schema 守卫。

    建表/补列/历史描述归一化都是幂等迁移动作：首次调用执行，之后整个进程
    短路（此前每个银行接口都重复跑 DDL 判定 + 全表扫 description_normalized=0；
    新写入行在导入时已带 normalized 描述，补记只针对存量数据）。
    PostgreSQL 下这些 DDL 经 database._translate_postgres 翻译为 no-op，
    正式 schema 依赖 Alembic 迁移先行（b7e3d1c8a4f2 补引用号与行序）。
    """
    global _schema_ready
    if _schema_ready:
        return
    conn = await get_conn()
    try:
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS bank_statements ("
            "  id TEXT PRIMARY KEY,"
            "  company_id TEXT NOT NULL,"
            "  transaction_date TEXT NOT NULL,"
            "  description TEXT NOT NULL,"
            "  amount NUMERIC(20,2) NOT NULL,"
            "  balance NUMERIC(20,2) NOT NULL DEFAULT 0,"
            "  statement_id TEXT NOT NULL,"
            "  matched_entry_id TEXT,"
            "  description_normalized INTEGER NOT NULL DEFAULT 0,"
            "  created_at TEXT NOT NULL,"
            "  transaction_reference TEXT,"
            "  source_row_index INTEGER,"
            "  bank_account_id TEXT,"
            "  ai_classify_cache TEXT"
            ")"
        )
        columns = await (await conn.execute("PRAGMA table_info(bank_statements)")).fetchall()
        column_names = {row["name"] for row in columns}
        if "description_normalized" not in column_names:
            await conn.execute(
                "ALTER TABLE bank_statements "
                "ADD COLUMN description_normalized INTEGER NOT NULL DEFAULT 0"
            )
        if "transaction_reference" not in column_names:
            await conn.execute(
                "ALTER TABLE bank_statements ADD COLUMN transaction_reference TEXT"
            )
        if "source_row_index" not in column_names:
            await conn.execute(
                "ALTER TABLE bank_statements ADD COLUMN source_row_index INTEGER"
            )
        if "bank_account_id" not in column_names:
            await conn.execute(
                "ALTER TABLE bank_statements ADD COLUMN bank_account_id TEXT"
            )
        if "ai_classify_cache" not in column_names:
            await conn.execute(
                "ALTER TABLE bank_statements ADD COLUMN ai_classify_cache TEXT"
            )
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS bank_accounts ("
            "  id TEXT PRIMARY KEY,"
            "  company_id TEXT NOT NULL,"
            "  name TEXT NOT NULL,"
            "  bank_name TEXT NOT NULL DEFAULT '',"
            "  account_no TEXT NOT NULL DEFAULT '',"
            "  account_type TEXT NOT NULL DEFAULT 'general',"
            "  opening_balance NUMERIC(20,2) NOT NULL DEFAULT 0.00,"
            "  is_default INTEGER NOT NULL DEFAULT 0,"
            "  is_active INTEGER NOT NULL DEFAULT 1,"
            "  note TEXT NOT NULL DEFAULT '',"
            "  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,"
            "  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP"
            ")"
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_bank_company_account "
            "ON bank_statements(company_id, bank_account_id)"
        )
        cursor = await conn.execute(
            "SELECT id, description FROM bank_statements WHERE description_normalized = 0"
        )
        for row in await cursor.fetchall():
            await conn.execute(
                "UPDATE bank_statements SET description = ?, description_normalized = 1 WHERE id = ?",
                (normalize_statement_description(row["description"]), row["id"]),
            )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_bank_company ON bank_statements(company_id)"
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_bank_statement ON bank_statements(statement_id)"
        )
        # 引用号只做查找加速，不做唯一约束：流水表没有账户列，同公司多账户
        # 理论上可撞号；且唯一冲突会掀掉整批导入事务（导入只按行捕获业务异常）。
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_bank_reference "
            "ON bank_statements(company_id, transaction_reference)"
        )
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS bank_statement_matches ("
            "  statement_id TEXT NOT NULL,"
            "  company_id TEXT NOT NULL,"
            "  entry_id TEXT NOT NULL,"
            "  previous_billing_status TEXT,"
            "  previous_payment_date TEXT,"
            "  created_at TEXT NOT NULL,"
            "  PRIMARY KEY (statement_id, entry_id)"
            ")"
        )
        match_columns = await (await conn.execute("PRAGMA table_info(bank_statement_matches)")).fetchall()
        added_payment_date_column = False
        if "previous_payment_date" not in {row["name"] for row in match_columns}:
            await conn.execute(
                "ALTER TABLE bank_statement_matches ADD COLUMN previous_payment_date TEXT"
            )
            added_payment_date_column = True
        await conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_bank_match_entry "
            "ON bank_statement_matches(company_id, entry_id)"
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_bank_match_statement "
            "ON bank_statement_matches(company_id, statement_id)"
        )
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS bank_category_rules ("
            "  id TEXT,"
            "  company_id TEXT NOT NULL,"
            "  direction TEXT NOT NULL,"
            "  match_pattern TEXT NOT NULL,"
            "  counterparty_key TEXT NOT NULL DEFAULT '',"
            "  purpose_key TEXT NOT NULL DEFAULT '',"
            "  category TEXT NOT NULL,"
            "  account_code TEXT,"
            "  confidence REAL NOT NULL DEFAULT 0.98,"
            "  source_statement_id TEXT,"
            "  created_by TEXT,"
            "  enabled INTEGER NOT NULL DEFAULT 1,"
            "  rule_version INTEGER NOT NULL DEFAULT 1,"
            "  hit_count INTEGER NOT NULL DEFAULT 0,"
            "  last_hit_at TEXT,"
            "  last_hit_statement_id TEXT,"
            "  override_count INTEGER NOT NULL DEFAULT 0,"
            "  amount_min NUMERIC(20,2),"
            "  amount_max NUMERIC(20,2),"
            "  amount_hit_count INTEGER NOT NULL DEFAULT 0,"
            "  created_at TEXT,"
            "  updated_at TEXT NOT NULL,"
            "  PRIMARY KEY (company_id, direction, match_pattern)"
            ")"
        )
        rule_columns = {
            row["name"]
            for row in await (await conn.execute("PRAGMA table_info(bank_category_rules)")).fetchall()
        }
        for column, definition in _RULE_SCHEMA_COLUMNS.items():
            if column not in rule_columns:
                await conn.execute(
                    f"ALTER TABLE bank_category_rules ADD COLUMN {column} {definition}"
                )
        await conn.execute(
            "UPDATE bank_category_rules SET "
            "id = 'legacy-' || company_id || '-' || direction || '-' || match_pattern "
            "WHERE id IS NULL OR id = ''"
        )
        await conn.execute(
            "UPDATE bank_category_rules SET "
            "counterparty_key = match_pattern "
            "WHERE counterparty_key IS NULL OR counterparty_key = ''"
        )
        await conn.execute(
            "UPDATE bank_category_rules SET purpose_key = '' "
            "WHERE purpose_key IS NULL"
        )
        await conn.execute(
            "UPDATE bank_category_rules SET created_at = updated_at "
            "WHERE created_at IS NULL OR created_at = ''"
        )
        await conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_bank_category_rule_id "
            "ON bank_category_rules(id)"
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_bank_category_rule_lookup "
            "ON bank_category_rules(company_id, direction, enabled, counterparty_key, purpose_key)"
        )
        # Backfill legacy one-to-one links. The unique entry index intentionally
        # keeps corrupt duplicate legacy links visible to the health checker.
        await conn.execute(
            "INSERT OR IGNORE INTO bank_statement_matches "
            "(statement_id, company_id, entry_id, previous_billing_status, previous_payment_date, created_at) "
            "SELECT id, company_id, matched_entry_id, NULL, NULL, created_at "
            "FROM bank_statements "
            "WHERE matched_entry_id IS NOT NULL AND matched_entry_id != ''"
        )
        # Existing confirmed matches also receive the bank transaction date.
        if added_payment_date_column:
            entries_table = await (
                await conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'entries'"
                )
            ).fetchone()
            if entries_table:
                cursor = await conn.execute(
                    "SELECT m.entry_id, s.transaction_date, e.payload "
                    "FROM bank_statement_matches m "
                    "JOIN bank_statements s ON s.id = m.statement_id AND s.company_id = m.company_id "
                    "JOIN entries e ON e.id = m.entry_id AND e.company_id = m.company_id"
                )
                for row in await cursor.fetchall():
                    try:
                        payload = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
                    except (json.JSONDecodeError, TypeError):
                        continue
                    if not isinstance(payload, dict) or payload.get("paymentDate"):
                        continue
                    payload["paymentDate"] = str(row["transaction_date"] or "")[:10]
                    await conn.execute(
                        "UPDATE entries SET payload = ? WHERE id = ?",
                        (json_dumps(payload, ensure_ascii=False), row["entry_id"]),
                    )
        await conn.commit()
        _schema_ready = True
    finally:
        await conn.close()


async def ensure_bank_schema() -> None:
    """Public schema guard for reconciliation mutations."""
    await _ensure_schema()


async def _load_company_category_rules(company_id: str) -> List[Dict[str, Any]]:
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT * FROM bank_category_rules WHERE company_id = ?",
            (company_id,),
        )
        return [_serialize_category_rule(row) for row in await cursor.fetchall()]
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取 bank_category_rules 失败，本次跳过企业记忆规则: %s", exc)
        return []
    finally:
        await conn.close()


async def _load_closed_bank_months(company_id: str) -> set[str]:
    """Best-effort read of closed periods for rule-only suggestion guards."""
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT period_start, status FROM accounting_periods WHERE company_id = ?",
            (company_id,),
        )
        return {
            str(row["period_start"])[:7]
            for row in await cursor.fetchall()
            if str(row["status"] or "") == "closed"
        }
    except Exception:
        # Legacy fixture databases may not contain accounting_periods. The
        # authoritative posting path still enforces the same rule on confirm.
        return set()
    finally:
        await conn.close()


def match_company_category_rule(
    statement: Dict[str, Any],
    rules: List[Dict[str, Any]],
    *,
    closed_months: Optional[set[str]] = None,
) -> Optional[Dict[str, Any]]:
    """Return the most specific enabled tenant rule for one statement."""
    amount = safe_money(statement.get("amount"))
    direction = "income" if amount >= ZERO else "expense"
    counterparty = extract_statement_counterparty_key(str(statement.get("description") or ""))
    purpose = extract_statement_purpose_key(str(statement.get("description") or ""))
    month = str(statement.get("transaction_date") or "")[:7]

    candidates: list[tuple[int, str, Dict[str, Any]]] = []
    for rule in rules:
        if not rule.get("enabled") or str(rule.get("direction") or "") != direction:
            continue
        rule_counterparty = str(rule.get("counterpartyKey") or "")
        rule_purpose = str(rule.get("purposeKey") or "")
        if rule_counterparty:
            if not counterparty or rule_counterparty != counterparty:
                continue
            if rule_purpose and rule_purpose != purpose:
                continue
            specificity = 300 if rule_purpose else 120
        else:
            if not purpose or rule_purpose != purpose:
                continue
            specificity = 220
        candidates.append((
            specificity,
            str(rule.get("updatedAt") or rule.get("createdAt") or ""),
            {**rule, "matchKind": "exact" if rule_purpose else "counterparty_only"},
        ))

    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    matched = dict(candidates[0][2])
    reasons: list[str] = []
    category = str(matched.get("category") or "")
    if not matched.get("purposeKey"):
        reasons.append("规则只记住了交易对方，本次业务用途仍需确认")
    if _REFUND_RE.search(str(statement.get("description") or "")) and matched.get("purposeKey") != "退款":
        reasons.append("退款/退回业务不能套用普通付款规则")
    if month and month in (closed_months or set()):
        reasons.append(f"{month} 已关账，需先确认补记期间")
    if category in _RULE_DIRECTIONAL_REVIEW_CATEGORIES or is_ambiguity_category(category):
        reasons.append("该分类需要结合账外事实逐笔确认")
    try:
        amount_max = safe_money(matched.get("amountMax"))
    except Exception:
        amount_max = ZERO
    abs_amount = abs(amount)
    if amount_max > ZERO and abs_amount > amount_max * Decimal("5"):
        reasons.append(
            f"本次金额 {abs_amount:.2f} 明显高于历史规则范围 {amount_max:.2f}"
        )
    matched["requiresReview"] = bool(reasons)
    matched["reviewReasons"] = reasons
    if reasons:
        matched["confidence"] = min(float(matched.get("confidence") or 0.5), 0.78)
    return matched


async def _record_company_category_rule_hits(
    company_id: str, hits: List[tuple[Dict[str, Any], str]]
) -> None:
    if not hits:
        return
    now = _now_iso()
    conn = await get_conn()
    try:
        for rule, statement_id in hits:
            rule_id = str(rule.get("id") or "")
            if not rule_id or rule.get("lastHitStatementId") == statement_id:
                continue
            await conn.execute(
                "UPDATE bank_category_rules SET hit_count = hit_count + 1, "
                "amount_hit_count = amount_hit_count + 1, last_hit_at = ?, "
                "last_hit_statement_id = ? WHERE company_id = ? AND id = ?",
                (now, statement_id, company_id, rule_id),
            )
        await conn.commit()
    finally:
        await conn.close()


async def get_matched_entry_ids(company_id: str) -> set[str]:
    """Return every entry linked to a statement, including legacy primary links."""
    await _ensure_schema()
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT entry_id FROM bank_statement_matches WHERE company_id = ?",
            (company_id,),
        )
        matched = {str(row["entry_id"]) for row in await cursor.fetchall() if row["entry_id"]}
        cursor = await conn.execute(
            "SELECT matched_entry_id FROM bank_statements "
            "WHERE company_id = ? AND matched_entry_id IS NOT NULL AND matched_entry_id != ''",
            (company_id,),
        )
        matched.update(str(row["matched_entry_id"]) for row in await cursor.fetchall() if row["matched_entry_id"])
        return matched
    finally:
        await conn.close()


def safe_money(val: Any) -> Decimal:
    if val is None or val == "":
        return ZERO
    try:
        cleaned = str(val).replace(",", "").strip()
        return money(cleaned)
    except (ValueError, TypeError):
        return ZERO


async def import_statements(company_id: str, csv_content: str, statement_id: str = "") -> dict:
    """Import bank statements from CSV content.

    Expected CSV columns: date, description, amount, balance
    """
    await _ensure_schema()
    now = _now_iso()
    imported = 0
    skipped = 0
    errors = 0

    reader = csv.DictReader(io.StringIO(csv_content))
    conn = await get_conn()
    try:
        for row in reader:
            try:
                txn_date = row.get("date", "").strip()
                desc = normalize_statement_description(row.get("description", ""))
                amount = safe_money(row.get("amount"))
                balance = safe_money(row.get("balance"))
                reference = normalize_bank_reference(row.get("transaction_reference"))

                # 判重同 core：有号只认号；复合键只对"入参无号或库中无号"的行生效。
                # 余额必须进键：交易后余额是逐笔连续值，同日同摘要同金额的多笔手续费
                # （一秒内连发 3 笔 -4.50）余额互异，属不同交易；漏掉余额会把它们
                # 折叠成一笔，静默少记。日期截到日，避免带时分秒与纯日期互不相等。
                cursor = await conn.execute(
                    "SELECT 1 FROM bank_statements WHERE company_id = ? AND ("
                    "  (? <> '' AND transaction_reference = ?)"
                    "  OR (substr(transaction_date, 1, 10) = ? AND description = ? "
                    "      AND amount = ? AND balance = ? AND (? = '' OR transaction_reference IS NULL))"
                    ") LIMIT 1",
                    (company_id, reference, reference, txn_date[:10], desc, amount, balance, reference)
                )
                if await cursor.fetchone():
                    skipped += 1
                    continue

                # uuid4：微秒时间戳+循环下标在同公司并发导入时可撞主键
                sid = f"bs-{company_id}-{uuid4().hex}"

                await conn.execute(
                    "INSERT INTO bank_statements "
                    "(id, company_id, transaction_date, description, amount, balance, statement_id, "
                    "description_normalized, created_at, transaction_reference, source_row_index) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)",
                    (
                        sid, company_id, txn_date, desc, amount, balance, statement_id or sid, now,
                        reference or None, None,
                    ),
                )
                imported += 1
            except (ValueError, KeyError):
                errors += 1

        if imported > 0:
            await conn.commit()
    finally:
        await conn.close()

    return {"imported": imported, "skipped": skipped, "errors": errors, "statement_id": statement_id}


async def import_statements_json(company_id: str, rows: List[Dict[str, Any]], statement_id: str = "") -> dict:
    """Import bank statements from parsed JSON rows (frontend Excel parsing).

    Expected fields: transaction_date, description, amount, balance

    返回值里的 ``errors`` / ``firstError`` 是排查用的：过去这里把单行异常静默
    计数，调用方只看到 ``imported=0``，整批流水凭空消失却没有任何提示。
    """
    await _ensure_schema()
    now = _now_iso()
    imported = 0
    skipped = 0
    errors = 0
    first_error = ""

    normalized_row_indices = _normalize_import_row_indices(rows)
    conn = await get_conn()
    try:
        for pos, row in enumerate(rows):
            try:
                txn_date = str(row.get("transaction_date") or row.get("date") or "").strip()
                desc = normalize_statement_description(
                    str(row.get("description") or row.get("desc") or row.get("摘要") or "")
                )
                amount = safe_money(row.get("amount") or row.get("金额"))
                balance = safe_money(row.get("balance") or row.get("余额"))
                reference = normalize_bank_reference(row.get("transaction_reference"))
                raw_row_index = row.get("source_row_index")
                try:
                    source_row_index = int(raw_row_index) if raw_row_index not in (None, "") else None
                except (TypeError, ValueError):
                    source_row_index = None
                source_row_index = normalized_row_indices.get(pos, source_row_index)

                # 判重同 core：有号只认号，复合键只对"入参无号或库中无号"的行生效。
                # 理由同 CSV 路径：余额互异即不同交易，不看余额会把同日同额的多笔
                # 手续费折叠成一条。
                cursor = await conn.execute(
                    "SELECT 1 FROM bank_statements WHERE company_id = ? AND ("
                    "  (? <> '' AND transaction_reference = ?)"
                    "  OR (substr(transaction_date, 1, 10) = ? AND description = ? "
                    "      AND amount = ? AND balance = ? AND (? = '' OR transaction_reference IS NULL))"
                    ") LIMIT 1",
                    (company_id, reference, reference, txn_date[:10], desc, amount, balance, reference)
                )
                if await cursor.fetchone():
                    skipped += 1
                    continue

                # uuid4：微秒时间戳+循环下标在同公司并发导入时可撞主键
                sid = f"bs-{company_id}-{uuid4().hex}"

                await conn.execute(
                    "INSERT INTO bank_statements "
                    "(id, company_id, transaction_date, description, amount, balance, statement_id, "
                    "description_normalized, created_at, transaction_reference, source_row_index) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)",
                    (
                        sid, company_id, txn_date, desc, amount, balance, statement_id or sid, now,
                        reference or None, source_row_index,
                    ),
                )
                imported += 1
            except (ValueError, KeyError, TypeError) as exc:
                errors += 1
                first_error = first_error or f"{type(exc).__name__}: {exc}"

        if imported > 0:
            await conn.commit()
    finally:
        await conn.close()

    if errors:
        logger.warning(
            "银行流水导入有 %s 行失败（company=%s, imported=%s, skipped=%s, first=%s）",
            errors, company_id, imported, skipped, first_error,
        )

    return {
        "imported": imported,
        "skipped": skipped,
        "errors": errors,
        "firstError": first_error,
        "statement_id": statement_id,
    }


async def import_statements_core(
    session: AsyncSession,
    *,
    company_id: str,
    user_id: str,
    rows: List[Dict[str, Any]],
    statement_id: str = "",
    bank_account_id: str = "",
    request_id: str,
    force_duplicates: bool = False,
) -> dict:
    """Atomically persist bank rows, source facts and audit data in PostgreSQL.

    The legacy import helpers above remain for SQLite migration fixtures. All HTTP
    imports use this function so a failed source/audit write rolls back the bank row.

    去重键是「账户 + 日期 + 摘要 + 金额 + 余额」。同日同额同摘要但交易后余额互异的行
    （一秒内连发的多笔手续费就是这种）是不同交易，旧键不看余额会把它们折叠成一笔。
    真正的重复不再静默吞掉：默认返回 skippedDetails 供用户确认，
    带 ``force_duplicates=True`` 才强制导入。
    """
    from services.accounting_core_service import book_start_date, ensure_tenant, record_audit
    from services.bank_account_service import ensure_default_bank_account, resolve_bank_account_id
    from services.opening_balance_service import get_opening_cutoff_date

    company, _ = await ensure_tenant(session, company_id, user_id)
    opening_date = await get_opening_cutoff_date(session, company_id)
    start_date = book_start_date(company)
    has_account_col = True
    try:
        async with session.begin_nested():
            await session.execute(text("SELECT bank_account_id FROM bank_statements LIMIT 0"))
    except Exception:
        has_account_col = False

    resolved_account_id = ""
    is_default_account = True
    if has_account_col or bank_account_id:
        try:
            resolved_account_id = await resolve_bank_account_id(
                company_id, bank_account_id or None, session=session
            )
            default_acct = await ensure_default_bank_account(company_id, session=session)
            is_default_account = resolved_account_id == str(default_acct["id"])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    imported = 0
    skipped = 0
    skipped_pre_opening = 0
    skipped_before_start = 0
    errors = 0
    skipped_details: list[dict[str, Any]] = []
    skipped_pre_opening_details: list[dict[str, Any]] = []
    skipped_before_start_details: list[dict[str, Any]] = []
    batch_id = statement_id.strip() or f"bank-batch-{company_id}-{int(datetime.now(timezone.utc).timestamp() * 1000000)}"
    now = _now_iso()

    normalized_row_indices = _normalize_import_row_indices(rows)
    for pos, row in enumerate(rows):
        try:
            # 保留完整时间：同日多笔流水的先后（时分秒）决定余额连续性与排序，
            # 截成纯日期会让同日流水顺序错乱，期初/期末余额反推全错
            txn_date_text = str(row.get("transaction_date") or row.get("date") or "").strip()
            txn_date = date.fromisoformat(txn_date_text[:10])
            desc = normalize_statement_description(
                str(row.get("description") or row.get("desc") or row.get("摘要") or "")
            )
            signed_amount = safe_money(row.get("amount") if row.get("amount") is not None else row.get("金额"))
            balance = safe_money(row.get("balance") if row.get("balance") is not None else row.get("余额"))
            reference = normalize_bank_reference(row.get("transaction_reference"))
            raw_row_index = row.get("source_row_index")
            try:
                source_row_index = int(raw_row_index) if raw_row_index not in (None, "") else None
            except (TypeError, ValueError):
                source_row_index = None
            source_row_index = normalized_row_indices.get(pos, source_row_index)
            # 硬防线：早于已过账资产负债期初生效日的银行流水已体现在期初 1002 余额中，
            # 直接补记 1002 会破坏银行账实相符，一律跳过并向用户给出明细说明。
            if opening_date is not None and txn_date < opening_date:
                skipped_pre_opening += 1
                skipped_pre_opening_details.append({
                    "transactionDate": txn_date_text,
                    "description": desc,
                    "amount": money_text(signed_amount),
                    "balance": money_text(balance),
                    "sourceRowIndex": source_row_index,
                    "reason": f"早于期初余额日期（{opening_date.isoformat()}），已体现在期初银行存款余额中，已跳过以防重复入账",
                })
                continue
            if start_date is not None and txn_date < start_date:
                skipped_before_start += 1
                skipped_before_start_details.append({
                    "transactionDate": txn_date_text,
                    "description": desc,
                    "amount": money_text(signed_amount),
                    "balance": money_text(balance),
                    "sourceRowIndex": source_row_index,
                    "reason": (
                        f"早于建账启用日期（{start_date.isoformat()}），已跳过；"
                        "如需导入请先到「我的 → 主体管理」前移启用日期"
                    ),
                })
                continue
            duplicate = None
            if not force_duplicates:
                # 判重三支（限定在同一银行账户内；默认账户兼容历史 bank_account_id IS NULL 行）：
                # 1) 入参有号 → 只认同号；
                # 2) 复合键回落 → 仅当入参无号，或库中那一行本来就没号；
                # 3) 库中行有号、入参无号 → 仍按复合键，避免无号源重复导入。
                if has_account_col:
                    acct_scope_sql = (
                        "(bank_account_id = :bank_account_id OR bank_account_id IS NULL OR bank_account_id = '') AND "
                        if is_default_account
                        else "bank_account_id = :bank_account_id AND "
                    )
                else:
                    acct_scope_sql = ""
                dup_params: dict[str, Any] = {
                    "company_id": company_id,
                    "reference": reference,
                    "transaction_date": txn_date_text[:10],
                    "description": desc,
                    "amount": money_text(signed_amount),
                    "balance": money_text(balance),
                }
                if has_account_col:
                    dup_params["bank_account_id"] = resolved_account_id
                duplicate = await session.execute(
                    text(
                        f"SELECT id, transaction_reference, description, amount "
                        f"FROM bank_statements WHERE company_id = :company_id AND {acct_scope_sql}("
                        "  (:reference <> '' AND transaction_reference = :reference)"
                        "  OR (substr(transaction_date, 1, 10) = :transaction_date "
                        "      AND description = :description AND amount = :amount "
                        "      AND balance = :balance "
                        "      AND (:reference = '' OR transaction_reference IS NULL))"
                        ") LIMIT 1"
                    ),
                    dup_params,
                )
            matched = duplicate.first() if duplicate is not None else None
            if matched is not None:
                matched_reference = str(matched[1] or "")
                matched_by_reference = bool(reference) and matched_reference == reference
                if matched_by_reference and (
                    money_text(money(matched[3])) != money_text(signed_amount)
                    or normalize_statement_description(str(matched[2] or "")) != desc
                ):
                    # 同号却不同内容：多半是银行重导时改了摘要，或者上游把号映射错了，
                    # 必须让人看见，不能只说"重复"。
                    reason = f"同交易流水号（{reference}）已存在但金额/摘要不一致，请核对银行流水号"
                elif matched_by_reference:
                    reason = f"同交易流水号（{reference}）的流水已存在"
                else:
                    reason = "同日期+同摘要+同金额+同余额的流水已存在；如确属两笔真实交易，请使用强制导入"
                skipped += 1
                skipped_details.append({
                    "transactionDate": txn_date_text,
                    "description": desc,
                    "amount": money_text(signed_amount),
                    "balance": money_text(balance),
                    "transactionReference": reference,
                    "sourceRowIndex": source_row_index,
                    "reason": reason,
                })
                continue

            sid = f"bs-{company_id}-{int(datetime.now(timezone.utc).timestamp() * 1000000)}-{imported}"
            if has_account_col:
                await session.execute(
                    text(
                        "INSERT INTO bank_statements "
                        "(id, company_id, transaction_date, description, amount, balance, statement_id, "
                        "description_normalized, created_at, transaction_reference, source_row_index, bank_account_id) VALUES "
                        "(:id, :company_id, :transaction_date, :description, :amount, :balance, "
                        ":statement_id, 1, :created_at, :transaction_reference, :source_row_index, :bank_account_id)"
                    ),
                    {
                        "id": sid,
                        "company_id": company_id,
                        "transaction_date": txn_date_text,
                        "description": desc,
                        "amount": money_text(signed_amount),
                        "balance": money_text(balance),
                        "statement_id": batch_id,
                        "created_at": now,
                        # 无号必须存 NULL：'' 会让「库中无号」的回落到失效
                        "transaction_reference": reference or None,
                        "source_row_index": source_row_index,
                        "bank_account_id": resolved_account_id,
                    },
                )
            else:
                await session.execute(
                    text(
                        "INSERT INTO bank_statements "
                        "(id, company_id, transaction_date, description, amount, balance, statement_id, "
                        "description_normalized, created_at, transaction_reference, source_row_index) VALUES "
                        "(:id, :company_id, :transaction_date, :description, :amount, :balance, "
                        ":statement_id, 1, :created_at, :transaction_reference, :source_row_index)"
                    ),
                    {
                        "id": sid,
                        "company_id": company_id,
                        "transaction_date": txn_date_text,
                        "description": desc,
                        "amount": money_text(signed_amount),
                        "balance": money_text(balance),
                        "statement_id": batch_id,
                        "created_at": now,
                        "transaction_reference": reference or None,
                        "source_row_index": source_row_index,
                    },
                )
            from db.models import SourceTransaction

            session.add(
                SourceTransaction(
                    id=f"source-{sid}",
                    company_id=company_id,
                    source_type="bank",
                    external_key=sid,
                    occurred_on=txn_date,
                    description=desc or "银行流水",
                    amount=abs(signed_amount),
                    currency="CNY",
                    original_amount=abs(signed_amount),
                    exchange_rate=None,
                    raw_payload={
                        "bankStatementId": sid,
                        "bankAccountId": resolved_account_id,
                        "statementBatchId": batch_id,
                        "signedAmount": money_text(signed_amount),
                        "balance": money_text(balance),
                        "transactionReference": reference,
                        "sourceRowIndex": source_row_index,
                        "original": json.loads(json_dumps(row)),
                    },
                    status="candidate",
                    created_by=user_id,
                )
            )
            imported += 1
        except (ValueError, TypeError, KeyError):
            errors += 1

    await session.flush()
    if imported:
        await record_audit(
            session,
            company_id=company_id,
            user_id=user_id,
            action="import_bank_statements",
            entity_type="bank_statement_batch",
            entity_id=batch_id,
            request_id=request_id,
            after={
                "imported": imported,
                "skipped": skipped,
                "skippedPreOpening": skipped_pre_opening,
                "skippedBeforeStartDate": skipped_before_start,
                "errors": errors,
                "bankAccountId": resolved_account_id,
            },
        )
    return {
        "imported": imported,
        "skipped": skipped,
        "skippedDetails": skipped_details,
        "skippedPreOpening": skipped_pre_opening,
        "skippedPreOpeningDetails": skipped_pre_opening_details,
        "openingDate": opening_date.isoformat() if opening_date else None,
        "skippedBeforeStartDate": skipped_before_start,
        "skippedBeforeStartDateDetails": skipped_before_start_details,
        "bookStartDate": start_date.isoformat() if start_date else None,
        "errors": errors,
        "bankAccountId": resolved_account_id,
        "statement_id": batch_id,
    }


def _parse_statement_period_start(raw_date: Any) -> Optional[date]:
    text_val = str(raw_date or "").strip()[:10]
    if len(text_val) != 10:
        return None
    try:
        parsed = date.fromisoformat(text_val)
        return date(parsed.year, parsed.month, 1)
    except ValueError:
        return None


async def delete_statements(company_id: str, ids: List[str], user_id: str = "") -> int:
    """Delete bank statements after validating accounting period, matches, and voucher links.

    Validations (fail fast with structured AccountingError so the UI can explain why and how to fix):
    1. Closed accounting period (A1): reject deletion and guide user to reverse closing if unfiled.
    2. Matched to an active journal entry (A3): reject deletion and guide user to unmatch first.
    3. Directly linked by an active JournalEntry.source_transaction_id: reject deletion until draft
       is deleted or posted voucher is reversed.

    Cleanup (foreign-key safe for PostgreSQL & SQLite):
    - Delete void/reversed ReconciliationLink rows referencing the SourceTransaction first.
    - Delete bank_statement_matches rows and clear attachments.bank_statement_id.
    - Delete SourceTransaction (or void it if still referenced by a reversed JournalEntry).
    - Delete bank_statements rows.
    """
    unique_ids = list(dict.fromkeys(str(item).strip() for item in ids if str(item or "").strip()))
    if not unique_ids:
        return 0
    await _ensure_schema()

    from db.models import (
        AccountingPeriod,
        Attachment,
        JournalEntry,
        ReconciliationLink,
        SourceTransaction,
    )
    from db.session import session_scope

    active_statuses = ("draft", "pending_review", "posted")
    async with session_scope() as session:
        stmt_rows: list[dict[str, Any]] = []
        for start in range(0, len(unique_ids), 500):
            chunk = unique_ids[start:start + 500]
            res = await session.execute(
                text(
                    "SELECT id, transaction_date, description, amount, matched_entry_id "
                    "FROM bank_statements WHERE company_id = :company_id AND id IN :ids"
                ).bindparams(bindparam("ids", expanding=True)),
                {"company_id": company_id, "ids": chunk},
            )
            stmt_rows.extend(dict(r) for r in res.mappings().all())

        if not stmt_rows:
            return 0

        existing = [str(r["id"]) for r in stmt_rows]
        stmt_by_id = {str(r["id"]): r for r in stmt_rows}

        # 1. 已关账期间不允许直接删除银行流水（A1）
        period_starts = sorted({
            p for r in stmt_rows
            if (p := _parse_statement_period_start(r.get("transaction_date"))) is not None
        })
        if period_starts:
            closed_periods = (
                await session.execute(
                    select(AccountingPeriod).where(
                        AccountingPeriod.company_id == company_id,
                        AccountingPeriod.period_start.in_(period_starts),
                        AccountingPeriod.status == "closed",
                    )
                )
            ).scalars().all()
            if closed_periods:
                closed_set = {p.period_start for p in closed_periods}
                closed_stmts = [
                    {
                        "id": str(r["id"]),
                        "date": str(r.get("transaction_date") or "")[:10],
                        "description": str(r.get("description") or ""),
                    }
                    for r in stmt_rows
                    if _parse_statement_period_start(r.get("transaction_date")) in closed_set
                ]
                sorted_periods = sorted(p.isoformat()[:7] for p in closed_set)
                period_text = "、".join(sorted_periods[:3]) + (
                    f" 等 {len(sorted_periods)} 个" if len(sorted_periods) > 3 else ""
                )
                raise AccountingError(
                    BANK_STATEMENT_PERIOD_CLOSED,
                    f"无法删除：{period_text} 期间已结账锁定（涉及 {len(closed_stmts)} 条流水），请先前往「月末结账」反结账后再删除",
                    409,
                    context={
                        "period": sorted_periods[0],
                        "periods": sorted_periods,
                        "count": len(closed_stmts),
                        "statements": closed_stmts[:3],
                    },
                )

        # 2. 查询权威来源事实（兼容历史 'bank_statement' 类型）
        sources: list[SourceTransaction] = []
        for start in range(0, len(existing), 500):
            chunk = existing[start:start + 500]
            rows = (
                await session.execute(
                    select(SourceTransaction).where(
                        SourceTransaction.company_id == company_id,
                        SourceTransaction.source_type.in_(("bank", "bank_statement")),
                        SourceTransaction.external_key.in_(chunk),
                    )
                )
            ).scalars().all()
            sources.extend(rows)

        source_ids = [s.id for s in sources]
        source_to_stmt = {s.id: str(s.external_key or "") for s in sources}

        # 3. 校验当前是否已匹配活凭证（A3）：先查权威对账链，再查兼容匹配表与指针
        candidate_pairs: list[tuple[str, str]] = []
        seen_pairs: set[tuple[str, str]] = set()

        def _add_pair(sid: str, eid: str) -> None:
            pair = (sid, eid)
            if sid and eid and pair not in seen_pairs:
                seen_pairs.add(pair)
                candidate_pairs.append(pair)

        for start in range(0, len(source_ids), 500):
            chunk = source_ids[start:start + 500]
            confirmed_links = (
                await session.execute(
                    select(ReconciliationLink).where(
                        ReconciliationLink.company_id == company_id,
                        ReconciliationLink.source_transaction_id.in_(chunk),
                        ReconciliationLink.status == "confirmed",
                    )
                )
            ).scalars().all()
            for link in confirmed_links:
                _add_pair(source_to_stmt.get(link.source_transaction_id, ""), link.journal_entry_id)

        for start in range(0, len(existing), 500):
            chunk = existing[start:start + 500]
            match_res = await session.execute(
                text(
                    "SELECT statement_id, entry_id FROM bank_statement_matches "
                    "WHERE company_id = :company_id AND statement_id IN :sids"
                ).bindparams(bindparam("sids", expanding=True)),
                {"company_id": company_id, "sids": chunk},
            )
            for row in match_res.mappings().all():
                _add_pair(str(row["statement_id"]), str(row["entry_id"] or "").strip())

        for r in stmt_rows:
            legacy_eid = str(r.get("matched_entry_id") or "").strip()
            if legacy_eid:
                _add_pair(str(r["id"]), legacy_eid)

        candidate_entry_ids = sorted({eid for _, eid in candidate_pairs})
        active_entry_map: dict[str, JournalEntry] = {}
        for start in range(0, len(candidate_entry_ids), 500):
            chunk = candidate_entry_ids[start:start + 500]
            entries = (
                await session.execute(
                    select(JournalEntry).where(
                        JournalEntry.company_id == company_id,
                        JournalEntry.id.in_(chunk),
                        JournalEntry.status.in_(active_statuses),
                    )
                )
            ).scalars().all()
            for je in entries:
                active_entry_map[je.id] = je

        matched_pairs = [(sid, eid) for sid, eid in candidate_pairs if eid in active_entry_map]
        if matched_pairs:
            matched_stmt_ids = list(dict.fromkeys(sid for sid, _ in matched_pairs))
            matched_stmts = [
                {
                    "id": sid,
                    "date": str(stmt_by_id[sid].get("transaction_date") or "")[:10],
                    "description": str(stmt_by_id[sid].get("description") or ""),
                }
                for sid in matched_stmt_ids
                if sid in stmt_by_id
            ]
            first_entry = active_entry_map[matched_pairs[0][1]]
            voucher_nos = list(
                dict.fromkeys(
                    active_entry_map[eid].voucher_no or active_entry_map[eid].id
                    for _, eid in matched_pairs
                )
            )
            voucher_hint = "、".join(voucher_nos[:3]) + (
                f" 等 {len(voucher_nos)} 张" if len(voucher_nos) > 3 else ""
            )
            raise AccountingError(
                BANK_STATEMENT_MATCHED,
                f"无法删除：有 {len(matched_stmts)} 条银行流水已匹配凭证（{voucher_hint}），请先在银行对账页点击「取消匹配」后再删除",
                409,
                context={
                    "count": len(matched_stmts),
                    "entryId": first_entry.id,
                    "voucherNo": first_entry.voucher_no or "",
                    "voucherNos": voucher_nos[:3],
                    "statements": matched_stmts[:3],
                },
            )

        # 4. 校验是否被凭证直接以 source_transaction_id 引用
        source_ids_with_je: set[str] = set()
        if source_ids:
            linked_entries: list[JournalEntry] = []
            for start in range(0, len(source_ids), 500):
                chunk = source_ids[start:start + 500]
                rows = (
                    await session.execute(
                        select(JournalEntry).where(
                            JournalEntry.company_id == company_id,
                            JournalEntry.source_transaction_id.in_(chunk),
                        )
                    )
                ).scalars().all()
                linked_entries.extend(rows)

            active_direct_entries = [je for je in linked_entries if je.status in active_statuses]
            if active_direct_entries:
                voucher_nos = list(
                    dict.fromkeys(je.voucher_no or je.id for je in active_direct_entries)
                )
                voucher_hint = "、".join(voucher_nos[:3]) + (
                    f" 等 {len(voucher_nos)} 张" if len(voucher_nos) > 3 else ""
                )
                raise AccountingError(
                    BANK_STATEMENT_HAS_VOUCHER,
                    f"无法删除：该银行流水已直接生成凭证（{voucher_hint}），请先删除草稿或冲销已过账凭证后再删除流水",
                    409,
                    context={
                        "count": len(active_direct_entries),
                        "entryId": active_direct_entries[0].id,
                        "voucherNo": active_direct_entries[0].voucher_no or "",
                        "status": active_direct_entries[0].status,
                    },
                )
            source_ids_with_je = {
                je.source_transaction_id
                for je in linked_entries
                if je.source_transaction_id
            }

        # 5. 按外键依赖顺序执行原子清理（先子表后父表，避免 PG 外键冲突）
        for start in range(0, len(source_ids), 500):
            chunk = source_ids[start:start + 500]
            await session.execute(
                sa_delete(ReconciliationLink).where(
                    ReconciliationLink.company_id == company_id,
                    ReconciliationLink.source_transaction_id.in_(chunk),
                )
            )

        has_attachments = await session.run_sync(
            lambda sync_session: sa_inspect(sync_session.connection()).has_table("attachments")
        )
        for start in range(0, len(existing), 500):
            chunk = existing[start:start + 500]
            await session.execute(
                text(
                    "DELETE FROM bank_statement_matches "
                    "WHERE company_id = :company_id AND statement_id IN :sids"
                ).bindparams(bindparam("sids", expanding=True)),
                {"company_id": company_id, "sids": chunk},
            )
            if has_attachments:
                await session.execute(
                    sa_update(Attachment)
                    .where(
                        Attachment.company_id == company_id,
                        Attachment.bank_statement_id.in_(chunk),
                    )
                    .values(bank_statement_id=None)
                )

        deletable_source_ids = [sid for sid in source_ids if sid not in source_ids_with_je]
        voidable_source_ids = [sid for sid in source_ids if sid in source_ids_with_je]
        for start in range(0, len(deletable_source_ids), 500):
            chunk = deletable_source_ids[start:start + 500]
            await session.execute(
                sa_delete(SourceTransaction).where(
                    SourceTransaction.company_id == company_id,
                    SourceTransaction.id.in_(chunk),
                )
            )
        for start in range(0, len(voidable_source_ids), 500):
            chunk = voidable_source_ids[start:start + 500]
            await session.execute(
                sa_update(SourceTransaction)
                .where(
                    SourceTransaction.company_id == company_id,
                    SourceTransaction.id.in_(chunk),
                )
                .values(status="void")
            )

        for start in range(0, len(existing), 500):
            chunk = existing[start:start + 500]
            await session.execute(
                text(
                    "DELETE FROM bank_statements WHERE company_id = :company_id AND id IN :sids"
                ).bindparams(bindparam("sids", expanding=True)),
                {"company_id": company_id, "sids": chunk},
            )

    if user_id:
        await log_action(
            company_id, user_id, "delete", "bank_statement_batch",
            entity_id=existing[0] if len(existing) == 1 else None,
            details={"ids": existing, "deleted": len(existing)},
        )
    return len(existing)


async def get_statements(
    company_id: str,
    statement_id: Optional[str] = None,
    bank_account_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """List bank statements with match status and bank account metadata."""
    await _ensure_schema()
    _, accounts = await _load_company_name_and_accounts(company_id)
    acct_by_id = {str(a["id"]): a for a in accounts}
    default_acct = next((a for a in accounts if a.get("isActive") and a.get("isDefault")), None) or (
        next((a for a in accounts if a.get("isActive")), None)
    )
    default_id = str(default_acct["id"]) if default_acct else ""

    conn = await get_conn()
    try:
        where_parts = ["company_id = ?"]
        params: list[Any] = [company_id]
        if statement_id:
            where_parts.append("statement_id = ?")
            params.append(statement_id)
        if bank_account_id:
            if default_id and bank_account_id == default_id:
                where_parts.append("(bank_account_id = ? OR bank_account_id IS NULL OR bank_account_id = '')")
                params.append(bank_account_id)
            else:
                where_parts.append("bank_account_id = ?")
                params.append(bank_account_id)
        cursor = await conn.execute(
            f"SELECT * FROM bank_statements WHERE {' AND '.join(where_parts)} ORDER BY {_STATEMENT_ORDER}",
            tuple(params),
        )
        rows = _order_statements_chronologically([dict(r) for r in await cursor.fetchall()])
        cursor = await conn.execute(
            "SELECT statement_id, entry_id FROM bank_statement_matches "
            "WHERE company_id = ? ORDER BY created_at ASC, statement_id ASC, entry_id ASC",
            (company_id,),
        )
        match_map: Dict[str, List[str]] = {}
        for match_row in await cursor.fetchall():
            match_map.setdefault(str(match_row["statement_id"]), []).append(str(match_row["entry_id"]))

        for row in rows:
            row.pop("ai_classify_cache", None)
            ids = list(match_map.get(str(row["id"]), []))
            legacy_id = str(row.get("matched_entry_id") or "").strip()
            if legacy_id:
                # The primary match is part of the API contract and must stay
                # first even when the link rows share the same timestamp.
                ids = [legacy_id, *(entry_id for entry_id in ids if entry_id != legacy_id)]
            row["matched_entry_ids"] = ids
            row["counterparty"] = extract_statement_counterparty(row.get("description", ""))
            resolved_aid = str(row.get("bank_account_id") or "").strip() or default_id
            acct_meta = acct_by_id.get(resolved_aid)
            row["bank_account_id"] = resolved_aid or None
            row["bank_account_name"] = str(acct_meta["name"]) if acct_meta else ""
            row["bank_account_last4"] = str(acct_meta.get("accountNoLast4") or "") if acct_meta else ""
        return rows
    finally:
        await conn.close()


def _has_text_similarity(desc: str, title: str) -> bool:
    """如果金额不完全相等，检测摘要和标题的相似度，防止将不相关的流水匹配在一起"""
    if not desc or not title:
        return False
    import re
    clean_desc = re.sub(r"[^\w\u4e00-\u9fa5]", "", desc)
    clean_title = re.sub(r"[^\w\u4e00-\u9fa5]", "", title)
    
    # 提取其中的汉字
    desc_han = set(re.findall(r"[\u4e00-\u9fa5]", clean_desc))
    title_han = set(re.findall(r"[\u4e00-\u9fa5]", clean_title))
    
    # 求汉字交集
    intersect = desc_han.intersection(title_han)
    # 如果汉字重合大于等于 2 个，或者其中一个完全包含另一个，则认为具有文本相关性
    if len(intersect) >= 2 or clean_desc in clean_title or clean_title in clean_desc:
        return True
        
    # 如果包含共同的订单号（排除单位数）
    desc_nums = set(re.findall(r"\d{3,}", clean_desc))
    title_nums = set(re.findall(r"\d{3,}", clean_title))
    if desc_nums.intersection(title_nums):
        return True
        
    return False


_COUNTERPARTY_PATTERN = re.compile(r"[(（]对方[:：]\s*([^)）]+)[)）]")
_BANK_BRANCH_NOISE_RE = re.compile(
    r"[\u4e00-\u9fa5]{2,14}银行(?:股份有限公司)?(?:[\u4e00-\u9fa5]{0,16}(?:支行|分行|营业部|分理处))?"
)
_CORP_LEGAL_SUFFIX_RE = re.compile(
    r"(?:有限责任公司|股份有限公司|有限合伙企业|有限合伙|有限公司|股份公司|集团公司|分公司|公司|企业|集团)"
)


def statement_counterparty(description: str) -> str:
    """流水描述里的结构化对手方：「… (对方: xxx)」中的 xxx；无则空串。"""
    match = _COUNTERPARTY_PATTERN.search(description or "")
    return match.group(1).strip() if match else ""


def _affinity_clean(text: str) -> str:
    return re.sub(r"[^\w\u4e00-\u9fa5]", "", text or "")


def _affinity_core(text: str, *, strip_bank_branch: bool = False) -> str:
    raw = str(text or "")
    if strip_bank_branch:
        raw = _BANK_BRANCH_NOISE_RE.sub("", raw)
    return _CORP_LEGAL_SUFFIX_RE.sub("", _affinity_clean(raw))


def _han_set(text: str) -> set:
    return set(re.findall(r"[\u4e00-\u9fa5]", text or ""))


def entry_seller_name(entry: Dict) -> str:
    """发票/其他凭证类候选的收款方名：发票取「发票-」后缀，其他凭证取 merchant。"""
    title = str(entry.get("title") or "")
    if "发票-" in title:
        return title.rsplit("发票-", 1)[1].strip()
    if str(entry.get("source") or "") == "receipt_import":
        return str(entry.get("merchant") or "").strip()
    return ""


def _entry_invoice_counterparty(entry: Dict) -> str:
    """销项发票（收款）核对购方，进项发票（支出）核对销方。"""
    if str(entry.get("direction") or "expense") == "income":
        return str(entry.get("buyer_name") or entry.get("buyerName") or "").strip()
    return entry_seller_name(entry)


def seller_affinity(stmt_desc: str, entry: Dict) -> bool:
    """发票对手方（进项取销方、销项取购方）与流水是否相关——金额+日期之外的第三道证据。

    任一满足即相关：
    - 流水「对方」与发票对手方互相包含（≥2 字，同时按去掉公司/股份后缀的核心商号比对）
    - 去掉对方段与银行/支行名称、公司后缀后的描述与发票核心商号有足够汉字交集：
      报销场景（描述含「报销/垫付」）放宽到 ≥2，非报销场景保持 ≥3，
      避免「中国银行股份有限公司」与「某某有限公司」因共有「有限公司」击穿守门
    - 清洗后核心商号整段互相包含（≥6 字）

    只有金额和日期接近、对手方毫无关系的配对（社保金库 vs 科技公司
    发票）不构成相关，调用方应降置信或改为人工核实，而不是当建议推。
    非发票类候选（或缺失购方名的销项发票）无从判断对手方，返回 True 走原有规则。
    """
    seller = _affinity_clean(_entry_invoice_counterparty(entry))
    if not seller:
        return True
    seller_core = _affinity_core(seller)
    desc = str(stmt_desc or "")
    counterparty = _affinity_clean(statement_counterparty(desc))
    if len(counterparty) >= 2 and (
        counterparty == seller or counterparty in seller or seller in counterparty
    ):
        return True
    counterparty_core = _affinity_core(counterparty)
    if len(counterparty_core) >= 2 and len(seller_core) >= 2 and (
        counterparty_core == seller_core
        or counterparty_core in seller_core
        or seller_core in counterparty_core
    ):
        return True
    if not seller_core:
        return False
    desc_raw_body = _COUNTERPARTY_PATTERN.sub("", desc)
    desc_body = _affinity_clean(desc_raw_body)
    desc_core = _affinity_core(desc_raw_body, strip_bank_branch=True)
    is_reimbursement = "报销" in desc_body or "垫付" in desc_body
    threshold = 2 if is_reimbursement else 3
    if len(_han_set(desc_core) & _han_set(seller_core)) >= threshold:
        return True
    if len(desc_core) >= 6 and (desc_core in seller_core or seller_core in desc_core):
        return True
    return False


def _build_match_candidates(
    rows: List[Any],
    already_matched_ids,
    *,
    allow_advancement: bool,
    reversed_ids: frozenset | set = frozenset(),
) -> List[Dict]:
    """把 entries 行装配成对账候选（auto_match 与 ai_suggest 共用，防口径漂移）。

    allow_advancement：股东/员工个人垫付凭证银行效果为零，也允许作为报销流水
    的配对候选（ai_suggest 需要该能力；auto_match 规则匹配不需要）。
    待核销发票（贷2241/借1122）挂账分录不含银行科目，配对金额取票面金额。
    reversed_ids：已红冲凭证不参与配对（核心状态，投影 payload 无 status 键）。
    """
    entries: List[Dict] = []
    for row in rows:
        try:
            payload = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
            entry_id = payload.get("id", row["id"])
            if entry_id in already_matched_ids or entry_id in reversed_ids:
                continue
            if payload.get("is_archive_only") or payload.get("isArchiveOnly"):
                # 仅归档不记账的底稿凭证（如"先付款后收票"时发票自动归档）不是可核销
                # 凭证：voucherLines 带 1002 行但余额核对按同口径排除它，配上去银行
                # 账永远关不上。候选层不推荐，确认层（bank_settlement_service）再硬拒。
                continue
            source_type = str(payload.get("sourceType") or payload.get("source") or "").strip()
            category = str(payload.get("category") or "").strip()
            if (
                source_type in {"reclassification", "manual_adjustment", "agent_manual_adjustment"}
                or category in {"往来客商合并结转", "科目重分类", "科目调账"}
            ):
                continue

            voucher = payload.get("voucherLines") or {}
            bank_effect = _bank_effect_from_voucher(voucher) if voucher else ZERO
            payer = payload.get("payer") or ""
            is_advancement = (
                payer == "boss_personal"
                or payer == "employee_personal"
                or payer.startswith("employee_personal:")
                or payer == "shareholder_personal"
                or payer.startswith("shareholder_personal:")
            )
            is_invoice_pending = bool(voucher) and (
                any(str(line.get("accountCode")) == "2241" for line in (voucher.get("credit") or []))
                or any(str(line.get("accountCode")) == "1122" for line in (voucher.get("debit") or []))
            )

            if (
                voucher
                and abs(bank_effect) < RECONCILIATION_AMOUNT_TOLERANCE
                and not (allow_advancement and is_advancement)
                and not is_invoice_pending
            ):
                continue
            if (
                is_advancement
                and abs(bank_effect) < RECONCILIATION_AMOUNT_TOLERANCE
                and str(payload.get("billingStatus") or "") == "reconciled"
            ):
                continue

            orig_amount = (
                safe_money(payload.get("amount"))
                if (allow_advancement and is_advancement)
                else (bank_effect if voucher else safe_money(payload.get("amount")))
            )
            if is_invoice_pending and abs(bank_effect) < RECONCILIATION_AMOUNT_TOLERANCE:
                # 待核销发票的挂账分录不含银行科目，配对金额取票面金额
                orig_amount = safe_money(payload.get("amount"))
            direction = "income" if bank_effect > 0 else "expense" if bank_effect < 0 else payload.get("direction", "expense")

            # 方向修正（负数冲减时对冲方向）
            if not voucher and orig_amount < 0:
                if direction == "income":
                    direction = "expense"
                elif direction == "expense":
                    direction = "income"

            entries.append({
                "id": entry_id,
                "title": payload.get("title", ""),
                "amount": abs(orig_amount),
                "direction": direction,
                "category": payload.get("category", ""),
                "categorySource": str(payload.get("categorySource") or ""),
                "categoryReason": str(payload.get("categoryReason") or ""),
                "item_name": str(payload.get("item_name") or ""),
                "occurDate": str(payload.get("occurDate", ""))[:10],
                "source": payload.get("source", ""),
                "merchant": payload.get("merchant", ""),
                "buyer_name": str(payload.get("buyer_name") or payload.get("buyerName") or ""),
                "payer": str(payer or ""),
                "isAdvancement": bool(is_advancement and abs(bank_effect) < RECONCILIATION_AMOUNT_TOLERANCE),
                "isPendingInvoice": bool(is_invoice_pending and abs(bank_effect) < RECONCILIATION_AMOUNT_TOLERANCE),
            })
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
    return entries


async def auto_match(company_id: str) -> dict:
    """Return rule-based match suggestions without changing reconciliation state."""
    await _ensure_schema()

    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT * FROM bank_statements WHERE company_id = ? "
            "AND (matched_entry_id IS NULL OR matched_entry_id = '') "
            "ORDER BY transaction_date ASC",
            (company_id,),
        )
        statements = [dict(r) for r in await cursor.fetchall()]
    finally:
        await conn.close()

    already_matched_ids = await get_matched_entry_ids(company_id)

    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT id, payload FROM entries WHERE company_id = ? ORDER BY created_at ASC",
            (company_id,),
        )
        rows = await cursor.fetchall()
    finally:
        await conn.close()


    reversed_ids = await _load_reversed_entry_ids(company_id)
    entries = _build_match_candidates(rows, already_matched_ids, allow_advancement=False, reversed_ids=reversed_ids)
    offset_covered_entry_ids = await _entries_with_partner_offset_balance(company_id, entries)

    suggestions = []
    used_entry_ids = set(already_matched_ids)
    for stmt in statements:
        available_entries = [
            e for e in entries
            if e.get("id") not in used_entry_ids
            and _direction_matches_statement(stmt["amount"], e.get("direction", "expense"))
            and _entry_not_after_statement(e.get("occurDate"), stmt.get("transaction_date"))
        ]
        rule_match = _try_rule_match(
            stmt, available_entries, offset_covered_entry_ids=offset_covered_entry_ids
        )
        if not rule_match:
            continue

        if rule_match.get("type") == "match":
            used_entry_ids.add(rule_match["entry_id"])
        suggestions.append({
            "statementId": stmt["id"],
            "statement": {
                "date": stmt["transaction_date"],
                "description": stmt["description"],
                "amount": stmt["amount"],
                "balance": stmt["balance"],
            },
            "type": rule_match.get("type", "match"),
            "matchedEntryId": rule_match["entry_id"],
            "matchedEntry": rule_match["entry"],
            "confidence": rule_match["confidence"],
            "reason": rule_match["reason"],
            "amountDifference": rule_match.get("amount_difference", 0),
        })

    return {
        "total": len(statements),
        "suggested": len(suggestions),
        "matched": 0,
        "unmatched": len(statements) - len(suggestions),
        "suggestions": suggestions,
    }

async def get_difference_report(company_id: str, month: str) -> dict:
    """Generate difference report: bank has but books don't, and vice versa."""
    await _ensure_schema()

    # Unmatched bank statements
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT * FROM bank_statements WHERE company_id = ? AND (matched_entry_id IS NULL OR matched_entry_id = '') "
            f"AND substr(transaction_date, 1, 7) = ? ORDER BY {_STATEMENT_ORDER}",
            (company_id, month),
        )
        bank_only = [dict(r) for r in await cursor.fetchall()]
        cursor = await conn.execute(
            "SELECT * FROM bank_statements WHERE company_id = ? "
            f"AND substr(transaction_date, 1, 7) = ? ORDER BY {_STATEMENT_ORDER}",
            (company_id, month),
        )
        month_statements = [dict(r) for r in await cursor.fetchall()]
        cursor = await conn.execute(
            "SELECT m.statement_id, m.entry_id FROM bank_statement_matches m "
            "JOIN bank_statements s ON s.id = m.statement_id AND s.company_id = m.company_id "
            "WHERE m.company_id = ? AND substr(s.transaction_date, 1, 7) = ? "
            "ORDER BY m.created_at ASC, m.statement_id ASC, m.entry_id ASC",
            (company_id, month),
        )
        month_match_rows = [dict(r) for r in await cursor.fetchall()]
    finally:
        await conn.close()

    # Entries with 1002 that have no match
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT payload FROM entries WHERE company_id = ? ORDER BY created_at ASC",
            (company_id,),
        )
        rows = await cursor.fetchall()
    finally:
        await conn.close()

    matched_entry_ids = await get_matched_entry_ids(company_id)
    book_only = []
    book_bank_balance = ZERO
    entries_by_id: Dict[str, Dict[str, Any]] = {}
    parsed_entries: List[Dict[str, Any]] = []
    for row in rows:
        try:
            payload = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        parsed_entries.append(payload)

    # 红冲凭证与原凭证成对抵消，不能再作为“账本无流水”催办。与待办、
    # 经营报表及结账向导保持同一口径：红字凭证本身和已被红冲的原凭证都退出
    # 待匹配范围。
    reversed_entry_ids = {
        str(payload.get("reversalOf") or "")
        for payload in parsed_entries
        if str(payload.get("entryType") or "") == "reversal" or payload.get("isReversal")
    } - {""}

    for payload in parsed_entries:
        payload_id = str(payload.get("id") or "")
        if payload_id:
            entries_by_id[payload_id] = payload

        voucher_status = str(payload.get("voucherStatus") or "")
        entry_type = str(payload.get("entryType") or "")
        if voucher_status in {"draft", "pending_review", "void"}:
            continue
        if entry_type == "reversal" or payload.get("isReversal") or voucher_status == "reversed":
            continue
        if payload_id and payload_id in reversed_entry_ids:
            continue

        voucher = payload.get("voucherLines", {})
        if not voucher:
            direction = payload.get("direction", "expense")
            category = payload.get("category", "其他支出")
            amount = safe_money(payload.get("amount"))
            payer = payload.get("payer", "company_account")
            voucher = get_voucher_hint(direction, category, amount, payer)

        occur_date = payload.get("occurDate", "")
        bank_date = str(occur_date if payload.get("voucherStatus") else payload.get("paymentDate") or occur_date)
        if bank_date and bank_date[:7] <= month:
            book_bank_balance += _account_effect_from_voucher(voucher, "1002")
        if not occur_date.startswith(month):
            continue
        if entry_type == "opening" or str(payload.get("sourceType") or "") in {
            "opening_balance",
            "opening_balance_ytd",
        }:
            continue

        has_bank = any(
            l.get("accountCode") == "1002"
            for entry_type in ("debit", "credit")
            for l in voucher.get(entry_type, [])
        )
        if has_bank:
            if str(payload.get("id") or "") not in matched_entry_ids:
                book_only.append({
                    "date": occur_date,
                    "title": payload.get("title", ""),
                    "amount": money(_account_effect_from_voucher(voucher, "1002")),
                })

    match_ids_by_statement: Dict[str, List[str]] = {}
    for match_row in month_match_rows:
        match_ids_by_statement.setdefault(str(match_row["statement_id"]), []).append(
            str(match_row["entry_id"])
        )
    matched_effect_issues = []
    for statement in month_statements:
        statement_id = str(statement.get("id") or "")
        entry_ids = match_ids_by_statement.get(statement_id, [])
        legacy_id = str(statement.get("matched_entry_id") or "").strip()
        if legacy_id and legacy_id not in entry_ids:
            entry_ids.insert(0, legacy_id)
        payloads = [entries_by_id[entry_id] for entry_id in entry_ids if entry_id in entries_by_id]
        if not payloads:
            continue
        unposted = [p for p in payloads if p.get("voucherStatus") in {"draft", "pending_review"}]
        if unposted:
            posted_effect = money(sum((_entry_bank_effect_from_payload(p) for p in payloads
                if p.get("voucherStatus") not in {"draft", "pending_review"}), ZERO))
            matched_effect_issues.append({
                "type": "unposted_match", "statementId": statement_id,
                "description": statement.get("description"), "date": statement.get("transaction_date"),
                "statementAmount": safe_money(statement.get("amount")),
                "entryIds": [p.get("id") for p in unposted], "repairable": False,
                "entryTitles": [p.get("title") for p in unposted],
                "bankEffect": posted_effect,
                "difference": money(safe_money(statement.get("amount")) - posted_effect),
                "reason": "关联凭证尚未过账，请到凭证页确认或提交复核",
                "message": "关联凭证尚未过账，请到凭证页确认或提交复核",
                "repairDescription": "关联凭证尚未过账，请到凭证页确认或提交复核",
            })
            continue
        issue = diagnose_matched_statement_effect(statement, payloads)
        if issue:
            matched_effect_issues.append(issue)

    _, bank_accounts = await _load_company_name_and_accounts(company_id)
    default_acct = next((a for a in bank_accounts if a.get("isActive") and a.get("isDefault")), None) or (
        next((a for a in bank_accounts if a.get("isActive")), None)
    )
    prior_latest = await _load_prior_latest_statements_by_account(
        company_id,
        month,
        default_account_id=str(default_acct["id"]) if default_acct else "",
    )
    book_balance_by_account: Dict[str, Decimal] | None = None
    unassigned_book_balance = ZERO
    try:
        from db.session import session_scope
        from services.cash_account_summary_service import compute_bank_book_balances_by_account

        async with session_scope() as aux_session:
            bank_book_info = await compute_bank_book_balances_by_account(
                aux_session, company_id, month
            )
        if bank_book_info["hasLines"]:
            book_balance_by_account = bank_book_info["byAccount"]
            unassigned_book_balance = bank_book_info["unassigned"]
            book_bank_balance = bank_book_info["total"]
    except Exception as exc:
        logger.debug("跳过分账户账面余额汇总（兼容无权威表测试夹具）: %s", exc)
    balance_reconciliation = build_multi_account_balance_reconciliation(
        month_statements,
        book_bank_balance,
        accounts=bank_accounts,
        prior_latest_by_account=prior_latest,
        book_balance_by_account=book_balance_by_account,
        unassigned_book_balance=unassigned_book_balance,
    )
    balance_reconciliation["fully_reconciled"] = (
        balance_reconciliation["has_data"]
        and balance_reconciliation["flow_balanced"]
        and abs(balance_reconciliation["book_difference"]) <= RECONCILIATION_AMOUNT_TOLERANCE
        and not bank_only
        and not book_only
        and not matched_effect_issues
    )

    return {
        "month": month,
        "bank_only": [
            {"date": s["transaction_date"], "description": s["description"], "amount": s["amount"]}
            for s in bank_only
        ],
        "book_only": book_only,
        "bank_only_count": len(bank_only),
        "book_only_count": len(book_only),
        "matched_effect_issues": matched_effect_issues,
        "matched_effect_issue_count": len(matched_effect_issues),
        "balance_reconciliation": balance_reconciliation,
    }


async def repair_matched_statement_effect(
    company_id: str,
    user_id: str,
    statement_id: str,
) -> Dict[str, Any]:
    """Legacy projection fixture repair; HTTP repairs use bank_settlement_service.

    Kept for isolated legacy compatibility tests only. Never call this helper
    from a production financial write: it has no authoritative journal session.
    """
    await _ensure_schema()
    conn = await get_conn()
    repair_entry_id = ""
    repair_type = ""
    try:
        cursor = await conn.execute(
            "SELECT * FROM bank_statements WHERE id = ? AND company_id = ?",
            (statement_id, company_id),
        )
        statement_row = await cursor.fetchone()
        if not statement_row:
            raise ValueError("银行流水不存在")
        statement = dict(statement_row)

        cursor = await conn.execute(
            "SELECT m.entry_id, e.payload FROM bank_statement_matches m "
            "JOIN entries e ON e.id = m.entry_id AND e.company_id = m.company_id "
            "WHERE m.statement_id = ? AND m.company_id = ? "
            "ORDER BY m.created_at ASC, m.statement_id ASC, m.entry_id ASC",
            (statement_id, company_id),
        )
        payloads = []
        for row in await cursor.fetchall():
            try:
                payload = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(payload, dict):
                payloads.append(payload)

        issue = diagnose_matched_statement_effect(statement, payloads)
        if not issue:
            return {"status": "already_repaired", "statementId": statement_id}
        if not issue["repairable"]:
            raise ValueError("该差异无法安全自动修复，请人工核对凭证")

        now = _now_iso()
        statement_amount = safe_money(statement["amount"])
        transaction_date = str(statement["transaction_date"] or "")[:10]
        repair_type = str(issue["type"])

        if repair_type == "missing_settlement_voucher":
            from services.platform_statement.profile_store import load_company_profile_map

            repair_entry_id = f"bank-settlement-{statement_id}"
            amount = abs(statement_amount)
            extra_profiles = await load_company_profile_map(company_id)
            clearing_info = platform_clearing_info(statement, payloads, extra_profiles=extra_profiles)
            clearing_code = clearing_info["clearingCode"]
            if statement_amount > 0:
                voucher_lines = {
                    "debit": [{"accountCode": "1002", "accountName": "银行存款", "amount": amount}],
                    "credit": [{"accountCode": clearing_code, "accountName": clearing_info["clearingName"], "amount": amount}],
                }
                direction = "income"
            else:
                voucher_lines = {
                    "debit": [{"accountCode": clearing_code, "accountName": clearing_info["clearingName"], "amount": amount}],
                    "credit": [{"accountCode": "1002", "accountName": "银行存款", "amount": amount}],
                }
                direction = "expense"
            payload = {
                "id": repair_entry_id,
                "companyId": company_id,
                "company_id": company_id,
                "userId": user_id,
                "user_id": user_id,
                "title": f"{clearing_info['label']}结算到账-{transaction_date}",
                "amount": amount,
                "direction": direction,
                "category": clearing_info["category"],
                "occurDate": transaction_date,
                "paymentDate": transaction_date,
                "billingStatus": "reconciled",
                "source": "bank_reconciliation_repair",
                "reconciliationType": clearing_info["reconciliationType"],
                "linkedStatementId": statement_id,
                "voucherLines": voucher_lines,
                "created_at": now,
                "updated_at": now,
            }
            await conn.execute(
                "INSERT INTO entries (id, user_id, company_id, payload, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET payload = excluded.payload, updated_at = excluded.updated_at",
                (repair_entry_id, user_id, company_id, json_dumps(payload, ensure_ascii=False), now, now),
            )
            await conn.execute(
                "INSERT OR IGNORE INTO bank_statement_matches "
                "(statement_id, company_id, entry_id, previous_billing_status, previous_payment_date, created_at) "
                "VALUES (?, ?, ?, NULL, NULL, ?)",
                (statement_id, company_id, repair_entry_id, now),
            )
        elif repair_type == "reversed_bank_direction":
            if len(payloads) != 1:
                raise ValueError("该差异涉及多笔账目，无法安全自动修正方向")
            payload = payloads[0]
            repair_entry_id = str(payload.get("id") or "")
            voucher = payload.get("voucherLines") or {}
            corrected_voucher = {
                "debit": list(voucher.get("credit") or []),
                "credit": list(voucher.get("debit") or []),
            }
            payload = {
                **payload,
                "direction": "income" if statement_amount > 0 else "expense",
                "paymentDate": transaction_date,
                "voucherLines": corrected_voucher,
                "reconciliationRepair": {
                    "type": repair_type,
                    "statementId": statement_id,
                    "repairedAt": now,
                },
                "updated_at": now,
            }
            await conn.execute(
                "UPDATE entries SET payload = ?, updated_at = ? WHERE id = ? AND company_id = ?",
                (json_dumps(payload, ensure_ascii=False), now, repair_entry_id, company_id),
            )
        else:
            raise ValueError("暂不支持自动修复该差异")

        await conn.commit()
    finally:
        await conn.close()

    await log_action(
        company_id,
        user_id,
        "repair",
        "bank_reconciliation",
        statement_id,
        {"type": repair_type, "entryId": repair_entry_id},
    )
    return {
        "status": "repaired",
        "statementId": statement_id,
        "repairType": repair_type,
        "entryId": repair_entry_id,
    }


async def get_reconciliation_health(company_id: str, month: str) -> dict:
    """Return read-only reconciliation integrity issues for a month."""
    target_month = str(month or "").strip()
    all_statements = [
        statement
        for statement in await get_statements(company_id)
        if statement.get("matched_entry_ids")
    ]

    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT id, payload FROM entries WHERE company_id = ?",
            (company_id,),
        )
        entry_rows = await cursor.fetchall()
    finally:
        await conn.close()

    entries_by_id: Dict[str, Dict[str, Any]] = {}
    for row in entry_rows:
        try:
            payload = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        row_id = str(row["id"] or "")
        payload_id = str(payload.get("id") or row_id)
        entries_by_id[row_id] = payload
        entries_by_id[payload_id] = payload

    def in_month(statement: Dict[str, Any]) -> bool:
        if not target_month:
            return True
        return str(statement.get("transaction_date") or "")[:7] == target_month

    def statement_item(statement: Dict[str, Any], matched_entry_ids: List[str]) -> Dict[str, Any]:
        return {
            "statementId": statement.get("id"),
            "matchedEntryId": matched_entry_ids[0] if matched_entry_ids else "",
            "matchedEntryIds": matched_entry_ids,
            "date": statement.get("transaction_date"),
            "description": statement.get("description"),
            "statementAmount": safe_money(statement.get("amount")),
        }

    broken_links: List[Dict[str, Any]] = []
    amount_mismatches: List[Dict[str, Any]] = []
    direction_mismatches: List[Dict[str, Any]] = []
    duplicate_entry_matches: List[Dict[str, Any]] = []
    pending_confirmations: List[Dict[str, Any]] = []
    statements_by_entry: Dict[str, List[Dict[str, Any]]] = {}

    for statement in all_statements:
        matched_entry_ids = [
            str(entry_id).strip()
            for entry_id in statement.get("matched_entry_ids", [])
            if str(entry_id).strip()
        ]
        if not matched_entry_ids:
            continue
        for entry_id in matched_entry_ids:
            statements_by_entry.setdefault(entry_id, []).append(statement)
        if not in_month(statement):
            continue

        missing_entry_ids = [entry_id for entry_id in matched_entry_ids if entry_id not in entries_by_id]
        if missing_entry_ids:
            broken_links.append({
                **statement_item(statement, matched_entry_ids),
                "missingEntryIds": missing_entry_ids,
            })
            continue

        entries = [entries_by_id[entry_id] for entry_id in matched_entry_ids]
        stmt_amount = safe_money(statement.get("amount"))
        check = build_group_reconciliation_check(stmt_amount, entries)
        item = {
            **statement_item(statement, matched_entry_ids),
            "entryTitle": " + ".join(str(entry.get("title") or "") for entry in entries),
            "entryTitles": [str(entry.get("title") or "") for entry in entries],
            "entryBankEffect": check["entryBankEffect"],
            "difference": check["difference"],
        }
        if not check["directionMatches"]:
            direction_mismatches.append(item)
        if abs(abs(stmt_amount) - abs(check["entryBankEffect"])) > RECONCILIATION_AMOUNT_TOLERANCE:
            amount_mismatches.append(item)
        if any(entry.get("billingStatus") != "reconciled" or
               entry.get("voucherStatus") in {"draft", "pending_review"} for entry in entries):
            item["unpostedEntryIds"] = [entry.get("id") for entry in entries
                if entry.get("voucherStatus") in {"draft", "pending_review"}]
            pending_confirmations.append(item)

    for entry_id, statements in statements_by_entry.items():
        if len(statements) <= 1 or not any(in_month(s) for s in statements):
            continue
        duplicate_entry_matches.append({
            "matchedEntryId": entry_id,
            "statementIds": [s.get("id") for s in statements],
            "dates": [s.get("transaction_date") for s in statements],
            "descriptions": [s.get("description") for s in statements],
        })

    high_risk_count = (
        len(broken_links)
        + len(amount_mismatches)
        + len(direction_mismatches)
        + len(duplicate_entry_matches)
    )
    warning_count = len(pending_confirmations)

    return {
        "month": target_month,
        "broken_links": broken_links,
        "amount_mismatches": amount_mismatches,
        "direction_mismatches": direction_mismatches,
        "duplicate_entry_matches": duplicate_entry_matches,
        "pending_confirmations": pending_confirmations,
        "summary": {
            "highRiskCount": high_risk_count,
            "warningCount": warning_count,
        },
    }

async def get_statement_ids(company_id: str) -> List[str]:
    """Get distinct statement IDs for selection."""
    await _ensure_schema()
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT DISTINCT statement_id FROM bank_statements WHERE company_id = ? ORDER BY statement_id DESC",
            (company_id,),
        )
        rows = await cursor.fetchall()
        return [r["statement_id"] for r in rows]
    finally:
        await conn.close()


def _platform_candidate_rules(
    *, extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[tuple[str, re.Pattern[str], str, str]]:
    """银行摘要 → 平台账单来源与订单号字段（动态读取已注册平台元数据）。"""
    from services.platform_bill_registry import get_platform_bank_rules

    rules: List[tuple[str, re.Pattern[str], str, str]] = []
    for item in get_platform_bank_rules(extra_profiles=extra_profiles):
        keywords = item.get("bankKeywords") or []
        if not keywords:
            continue
        pattern = re.compile("|".join(re.escape(k) for k in keywords), re.I)
        rules.append((str(item["key"]), pattern, str(item["source"]), str(item["orderField"])))
    return rules


def _platform_withdrawal_meta(
    *, extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, tuple[str, str]]:
    """提现/结算快捷规则名 → (平台键, 用户可读平台名)，动态读取已注册平台。"""
    from services.platform_bill_registry import get_platform_bank_rules

    result: Dict[str, tuple[str, str]] = {}
    for item in get_platform_bank_rules(extra_profiles=extra_profiles):
        label = "微信" if item["key"] == "wechat" else str(item["label"])
        result[str(item["rule"])] = (str(item["key"]), label)
    return result


async def get_platform_settlement_candidates(
    company_id: str, statement: Dict[str, Any], platform: str = "",
) -> List[List[Dict[str, Any]]]:
    """Read complete order/day groups; a candidate is never an automatic match."""
    from services.platform_statement.profile_store import load_company_profile_map

    description = str(statement.get("description") or "")
    extra_profiles = await load_company_profile_map(company_id)
    candidate_rules = _platform_candidate_rules(extra_profiles=extra_profiles)
    rule = next((item for item in candidate_rules if item[0] == platform), None)
    if rule is None:
        rule = next((item for item in candidate_rules if item[1].search(description)), None)
    # 显式传入平台时也要核对摘要：调用方（快捷规则）已判定，但兼容入口不能
    # 把“其他客户收款”配到微信/支付宝账单上。
    if rule is None or not rule[1].search(description):
        return []
    _, _, source, order_field = rule
    try:
        statement_date = date.fromisoformat(str(statement.get("transaction_date") or "")[:10])
    except ValueError:
        return []
    matched_ids = await get_matched_entry_ids(company_id)
    conn = await get_conn()
    try:
        rows = await (await conn.execute(
            "SELECT id, payload FROM entries WHERE company_id = ? "
            "AND json_extract(payload, '$.source') = ? "
            "AND json_extract(payload, '$.occurDate') >= ? "
            "AND json_extract(payload, '$.occurDate') < ? ORDER BY id",
            (company_id, source, (statement_date - timedelta(days=5)).isoformat(),
             (statement_date + timedelta(days=1)).isoformat()),
        )).fetchall()
    finally:
        await conn.close()

    orders: Dict[tuple[str, str], List[Dict[str, Any]]] = {}
    unavailable: set[tuple[str, str]] = set()
    for row in rows:
        try:
            payload = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
        except (ValueError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        payload = {**payload, "id": str(row["id"])}
        key = (str(payload.get("occurDate") or "")[:10], str(payload.get(order_field) or ""))
        orders.setdefault(key, []).append(payload)
        if (payload["id"] in matched_ids or payload.get("billingStatus") == "reconciled"
                or payload.get("is_archive_only") or payload.get("isArchiveOnly")):
            unavailable.add(key)

    days: Dict[str, List[Dict[str, Any]]] = {}
    groups = []
    for key, entries in orders.items():
        if key in unavailable:
            continue
        # A same-day complete refund must not become part of a bank receipt.
        if sum((_entry_group_reconciliation_effect(entry) for entry in entries), ZERO) == ZERO:
            continue
        groups.append(entries)
        days.setdefault(key[0], []).extend(entries)
    groups.extend(days.values())
    candidates = []
    seen = set()
    for entries in groups:
        ids = frozenset(entry["id"] for entry in entries)
        if ids in seen:
            continue
        check = build_group_reconciliation_check(statement.get("amount"), entries)
        if check["amountMatches"] and check["directionMatches"]:
            seen.add(ids)
            candidates.append(entries)
    return candidates


async def get_wechat_settlement_candidates(
    company_id: str, statement: Dict[str, Any],
) -> List[List[Dict[str, Any]]]:
    """兼容旧调用：只查微信账单候选。新代码用 get_platform_settlement_candidates。"""
    return await get_platform_settlement_candidates(company_id, statement, "wechat")


_REFUND_KW_PATTERN = re.compile(r"退款|退回|退还")


def _statement_counterparty(desc: Any) -> str:
    match = re.search(r"\(对方[:：]\s*(.+?)\)", str(desc or ""))
    return match.group(1).strip() if match else ""


def _detect_refund_pairs(statements: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """识别「一付一退」对：同对手方、等额、反向、30 天内、任一侧含退款字样。

    返回 {statement_id: {"other": 对侧流水, "is_refund": 本侧是否退款侧}}。
    认证/注册类验证款先付后退：两侧都应挂往来对冲（付款 122199 暂付、
    收款冲减 122199），而不是退款进平台结算、付款挂往来永远悬空。
    """
    candidates = []
    for stmt in statements:
        counterparty = _statement_counterparty(stmt.get("description"))
        amount = safe_money(stmt.get("amount"))
        date_str = str(stmt.get("transaction_date") or "")[:10]
        if not counterparty or amount == ZERO:
            continue
        candidates.append((stmt, counterparty, amount, date_str))

    pairs: Dict[str, Dict[str, Any]] = {}
    consumed: set[str] = set()
    for index, (stmt_a, cp_a, amt_a, date_a) in enumerate(candidates):
        if stmt_a["id"] in consumed:
            continue
        for stmt_b, cp_b, amt_b, date_b in candidates[index + 1:]:
            if stmt_b["id"] in consumed or cp_a != cp_b or amt_a != -amt_b:
                continue
            if not (_REFUND_KW_PATTERN.search(str(stmt_a.get("description") or ""))
                    or _REFUND_KW_PATTERN.search(str(stmt_b.get("description") or ""))):
                continue
            try:
                gap_days = abs((date.fromisoformat(date_a) - date.fromisoformat(date_b)).days)
            except ValueError:
                continue
            if gap_days > 30:
                continue
            a_is_refund = bool(_REFUND_KW_PATTERN.search(str(stmt_a.get("description") or "")))
            pairs[stmt_a["id"]] = {"other": stmt_b, "is_refund": a_is_refund}
            pairs[stmt_b["id"]] = {"other": stmt_a, "is_refund": not a_is_refund}
            consumed.update({stmt_a["id"], stmt_b["id"]})
            break
    return pairs


def _refund_pair_suggestion(stmt: Dict[str, Any], pair: Dict[str, Any]) -> Dict[str, Any]:
    is_refund = pair["is_refund"]
    other = pair["other"]
    amount = abs(safe_money(stmt.get("amount")))
    date_str = str(stmt.get("transaction_date") or "")[:10]
    other_date = str(other.get("transaction_date") or "")[:10]
    other_amount = abs(safe_money(other.get("amount")))
    if is_refund:
        category = "往来退款"
        direction = "income"
        title = f"往来退款对冲-{date_str}" if date_str else "往来退款对冲"
        reason = (
            f"与本笔对应的 {other_date} 付款 ¥{other_amount} 构成一付一退，"
            "收款冲减其他应收款-待收款项，不进平台结算或损益"
        )
    else:
        category = "往来款"
        direction = "expense"
        title = f"往来暂付款-{date_str}" if date_str else "往来暂付款"
        reason = (
            f"与本笔对应的 {other_date} 退款 ¥{other_amount} 构成一付一退，"
            "付款暂挂其他应收款-待收款项，与退款对冲"
        )
    return {
        "statementId": stmt["id"],
        "pairedStatementId": other["id"],
        "statement": {
            "date": stmt["transaction_date"],
            "description": stmt["description"],
            "amount": stmt["amount"],
            "balance": stmt["balance"],
        },
        "type": "new",
        "confidence": 0.9,
        "rule": "refund_pair",
        "reason": reason,
        "suggestedEntry": {
            "title": title,
            "category": category,
            "accountCode": "122199",
            "accountName": "其他应收款-待收款项",
            "amount": amount,
            "direction": direction,
            "occurDate": date_str,
            "confidence": 0.9,
            "reason": reason,
        },
    }


_AI_CACHE_VERSION = 1


def _hash_ai_cache_key(payload: Any) -> str:
    raw = json_dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _parse_stmt_ai_cache(raw: Any) -> Dict[str, Any]:
    if not raw:
        return {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return {}
    if not isinstance(raw, dict) or raw.get("v") != _AI_CACHE_VERSION:
        return {}
    return dict(raw)


def _ai_classify_cache_key(
    stmt: Dict[str, Any], industry_block: str, employee_block: str = ""
) -> str:
    return _hash_ai_cache_key([
        _AI_CACHE_VERSION,
        str(stmt.get("transaction_date") or ""),
        str(stmt.get("description") or ""),
        str(safe_money(stmt.get("amount"))),
        str(safe_money(stmt.get("balance"))),
        industry_block,
        employee_block,
    ])


def _ai_match_cache_key(stmt: Dict[str, Any], candidates: List[Dict[str, Any]]) -> str:
    cand_sig = [
        [
            str(c.get("id") or ""),
            str(c.get("title") or ""),
            str(safe_money(c.get("amount"))),
            str(c.get("occurDate") or ""),
            str(c.get("direction") or ""),
            str(c.get("category") or ""),
        ]
        for c in candidates
    ]
    return _hash_ai_cache_key([
        _AI_CACHE_VERSION,
        str(stmt.get("transaction_date") or ""),
        str(stmt.get("description") or ""),
        str(safe_money(stmt.get("amount"))),
        cand_sig,
    ])


def _ai_sub_account_cache_key(
    stmt_payload: Dict[str, Any], entry_titles: str, industry_block: str
) -> str:
    return _hash_ai_cache_key([
        _AI_CACHE_VERSION,
        str(stmt_payload.get("date") or ""),
        str(stmt_payload.get("description") or ""),
        str(safe_money(stmt_payload.get("amount"))),
        entry_titles,
        industry_block,
    ])


async def _persist_stmt_ai_caches(company_id: str, updates: Dict[str, Dict[str, Any]]) -> None:
    """持久化流水级 LLM 推理缓存，避免同月反复操作时重跑大模型。"""
    if not updates:
        return
    # ponytail: 缓存写回仅用于加速与稳定展示，失败打日志不阻塞对账建议返回；单行按 id 批量提交
    conn = await get_conn()
    try:
        for sid, payload in updates.items():
            await conn.execute(
                "UPDATE bank_statements SET ai_classify_cache = ? WHERE company_id = ? AND id = ?",
                (json_dumps(payload, ensure_ascii=False), company_id, sid),
            )
        await conn.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning("写入银行流水 AI 缓存失败 company=%s: %s", company_id, exc)
    finally:
        await conn.close()


def _attach_difference_match(sug: Dict[str, Any], near_match: Dict[str, Any]) -> Dict[str, Any]:
    """在新建凭证建议上附加差额候选单据线索，保留人工复核语义而不直接 1:1 核销。"""
    diff_reason = str(near_match.get("reason") or "").strip()
    sug["type"] = "difference"
    sug["matchedEntryId"] = near_match["entry_id"]
    sug["matchedEntry"] = near_match["entry"]
    sug["amountDifference"] = near_match.get("amount_difference", ZERO)
    if diff_reason:
        sug["differenceReason"] = diff_reason
        sug["reason"] = diff_reason
    sug["requiresReview"] = True
    return sug


async def ai_suggest_matches(
    company_id: str,
    limit: int = 20,
    month: str | None = None,
    *,
    user_id: str = "",
    force_refresh: bool = False,
) -> List[Dict[str, Any]]:
    """AI-powered matching suggestions for unmatched bank statements.

    Improvements:
    - First tries rule-based matching with direction-aware tiered logic
    - Filters already-matched entries from AI candidates
    - Falls back to AI classification for genuinely unrecorded transactions
    """
    from services.bank_ai_prompts import BANK_MATCH_PROMPT, BANK_CLASSIFY_PROMPT
    from services.llm import safe_chat_text_json

    await _ensure_schema()

    # Get unmatched statements
    conn = await get_conn()
    try:
        sql = "SELECT * FROM bank_statements WHERE company_id = ? AND (matched_entry_id IS NULL OR matched_entry_id = '') "
        params: list[Any] = [company_id]
        if month:
            start = date.fromisoformat(f"{month}-01")
            end = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
            sql += "AND transaction_date >= ? AND transaction_date < ? "
            params.extend([start.isoformat(), end.isoformat()])
            sql += f"ORDER BY {_STATEMENT_ORDER} LIMIT ?"
            effective_limit = max(limit, 200)
        else:
            sql += "ORDER BY transaction_date DESC, id ASC LIMIT ?"
            effective_limit = limit
        params.append(effective_limit)
        cursor = await conn.execute(sql, tuple(params))
        statements = [dict(r) for r in await cursor.fetchall()]
        if month and len(statements) > 1:
            statements = _order_statements_chronologically(statements)
    finally:
        await conn.close()

    if not statements:
        return []

    # Get IDs of entries already matched by auto_match (to avoid duplicate suggestions)
    already_matched_ids = await get_matched_entry_ids(company_id)

    # Get recent entries, excluding already-matched ones
    conn = await get_conn()
    try:
        try:
            cursor = await conn.execute(
                "SELECT id, payload FROM entries WHERE company_id = ? ORDER BY created_at DESC, id ASC LIMIT 200",
                (company_id,),
            )
            rows = await cursor.fetchall()
        except Exception as exc:  # noqa: BLE001
            # entries 投影表缺失只降级为无候选，不能让 ai-suggest 整体 500
            logger.warning("读取 entries 失败，AI 对账候选为空 company=%s: %s", company_id, exc)
            rows = []
    finally:
        await conn.close()

    company_rules = await _load_company_category_rules(company_id)
    company_name, own_accounts = await _load_company_name_and_accounts(company_id)
    industry_block = await _company_industry_prompt_block(company_id)
    active_employees = await _load_active_employee_roster(company_id)
    closed_months = await _load_closed_bank_months(company_id)
    reversed_ids = await _load_reversed_entry_ids(company_id)
    entries = _build_match_candidates(rows, already_matched_ids, allow_advancement=True, reversed_ids=reversed_ids)
    # 确定性排序（先按 id 升序、再按业务日期降序），防止改单据更新 updated_at 后同分候选互换
    entries.sort(key=lambda e: str(e.get("id") or ""))
    entries.sort(key=lambda e: str(e.get("occurDate") or ""), reverse=True)
    offset_covered_entry_ids = await _entries_with_partner_offset_balance(company_id, entries)

    stmt_cache_map: Dict[str, Dict[str, Any]] = {
        str(s["id"]): ({} if force_refresh else _parse_stmt_ai_cache(s.get("ai_classify_cache")))
        for s in statements
    }
    dirty_cache_ids: set[str] = set()
    llm_sem = asyncio.Semaphore(6)

    suggestions = []
    used_suggested_entry_ids = set(already_matched_ids)
    recorded_rule_hits: list[tuple[Dict[str, Any], str]] = []
    rule_diff_hints: Dict[str, Dict[str, Any]] = {}

    # B. 一付一退对冲：退款与原付款互相挂钩，双双挂往来不进损益/平台结算
    refund_pairs = _detect_refund_pairs(statements)

    need_ai_statements = []
    for stmt in statements:
        pair = refund_pairs.get(stmt["id"])
        if pair:
            suggestions.append(_refund_pair_suggestion(stmt, pair))
            continue

        # 与已入账凭证配对（优先于一切新建建议：账上记过的钱要核销而不是重记）
        available_entries = [
            e for e in entries
            if e.get("id") not in used_suggested_entry_ids
            and _direction_matches_statement(stmt["amount"], e.get("direction", "expense"))
            and _entry_not_after_statement(e.get("occurDate"), stmt.get("transaction_date"))
        ]
        rule_match = _try_rule_match(
            stmt, available_entries, offset_covered_entry_ids=offset_covered_entry_ids
        )
        multi_match = None if (rule_match and rule_match.get("type") == "match") else _try_multi_invoice_match(stmt, available_entries)
        if multi_match:
            ids = multi_match["entry_ids"]
            matched_group = multi_match["entries"]
            used_suggested_entry_ids.update(ids)
            suggestions.append({
                "statementId": stmt["id"],
                "statement": {
                    "date": stmt["transaction_date"],
                    "description": stmt["description"],
                    "amount": stmt["amount"],
                    "balance": stmt["balance"],
                },
                "type": "match",
                "matchedEntryId": ids[0],
                "matchedEntryIds": ids,
                "matchedEntry": matched_group[0],
                "matchedEntries": matched_group,
                "confidence": multi_match["confidence"],
                "rule": multi_match["rule"],
                "reason": multi_match["reason"],
                "amountDifference": multi_match.get("amount_difference", 0),
            })
            continue
        if rule_match:
            if rule_match.get("type") == "difference":
                # 差额候选不能阻断后续分类与 1122/2241 往来增强：暂存线索后继续走分类流
                rule_diff_hints[str(stmt["id"])] = rule_match
            else:
                if rule_match.get("type") == "match":
                    used_suggested_entry_ids.add(rule_match["entry_id"])
                mismatch = bool(rule_match.get("counterparty_mismatch"))
                sug_item: Dict[str, Any] = {
                    "statementId": stmt["id"],
                    "statement": {
                        "date": stmt["transaction_date"],
                        "description": stmt["description"],
                        "amount": stmt["amount"],
                        "balance": stmt["balance"],
                    },
                    "type": rule_match.get("type", "match"),
                    "matchedEntryId": rule_match["entry_id"],
                    "matchedEntry": rule_match["entry"],
                    "confidence": rule_match["confidence"],
                    "reason": rule_match["reason"],
                    "amountDifference": rule_match.get("amount_difference", 0),
                }
                if mismatch:
                    sug_item["counterpartyMismatch"] = True
                    sug_item["requiresReview"] = True
                suggestions.append(sug_item)
                continue

        # C. 企业记忆规则（用户确认过的规则压过系统关键词启发式——否则
        #    「记住此规则」在快规则命中的流水上永远不生效）
        stmt_dir = "income" if safe_money(stmt["amount"]) > ZERO else "expense"
        remembered_rule = match_company_category_rule(
            stmt, company_rules, closed_months=closed_months
        )
        if remembered_rule:
            remembered_category = str(remembered_rule.get("category") or "")
            counterparty = str(remembered_rule.get("counterpartyKey") or "")
            purpose = str(remembered_rule.get("purposeKey") or "")
            rule_label = counterparty or purpose
            if counterparty and purpose:
                rule_label = f"{counterparty} / {purpose}"
            date_str = str(stmt.get("transaction_date") or "")[:10]
            confidence = float(remembered_rule.get("confidence") or 0.5)
            requires_review = bool(remembered_rule.get("requiresReview"))
            review_reasons = list(remembered_rule.get("reviewReasons") or [])
            match_kind = str(remembered_rule.get("matchKind") or "")
            if match_kind == "exact":
                reason = f"命中企业规则：{rule_label}，建议归入{remembered_category}"
            else:
                reason = f"企业规则只记住了交易对方「{rule_label}」，本次仍需确认业务用途"
            if review_reasons:
                reason = f"{reason}；{'；'.join(review_reasons)}"
            account_info = lookup_account(remembered_category) or {}
            account_name = str(account_info.get("accountName") or "")
            account_code = str(
                remembered_rule.get("accountCode")
                or account_info.get("accountCode")
                or ""
            )
            recorded_rule_hits.append((remembered_rule, str(stmt["id"])))
            suggestions.append({
                "statementId": stmt["id"],
                "statement": {
                    "date": stmt["transaction_date"],
                    "description": stmt["description"],
                    "amount": stmt["amount"],
                    "balance": stmt["balance"],
                },
                "type": "new",
                "confidence": confidence,
                "rule": "company_memory_rule",
                "ruleId": remembered_rule.get("id"),
                "rulePattern": rule_label,
                "ruleMatch": match_kind,
                "requiresReview": requires_review,
                "reviewReasons": review_reasons,
                "reason": reason,
                "suggestedEntry": {
                    "title": f"{remembered_category}-{rule_label[:16]}",
                    "category": remembered_category,
                    "accountCode": account_code,
                    "accountName": account_name,
                    "amount": abs(safe_money(stmt["amount"])),
                    "direction": stmt_dir,
                    "occurDate": date_str,
                    "confidence": confidence,
                    "requiresConfirmation": requires_review,
                    "reason": reason,
                },
            })
            continue

        # A. 系统关键词快规则（自有账户同名互转 + 明确 IT/平台/利息/微额验证）
        from services.platform_statement.profile_store import load_company_profile_map

        _tenant_profiles = await load_company_profile_map(company_id)
        fast_rule = (
            identify_internal_transfer_rule(stmt, company_name=company_name, own_accounts=own_accounts)
            or identify_explicit_it_service_rule(stmt)
            or identify_statement_fast_rule(stmt, extra_profiles=_tenant_profiles)
        )
        withdrawal_meta = _platform_withdrawal_meta(extra_profiles=_tenant_profiles)
        if fast_rule and fast_rule["rule"] not in withdrawal_meta:
            suggested_entry_payload: Dict[str, Any] = {
                "title": fast_rule["title"],
                "category": fast_rule["category"],
                "amount": abs(safe_money(stmt["amount"])),
                "direction": "income" if safe_money(stmt["amount"]) > ZERO else "expense",
                "occurDate": stmt["transaction_date"][:10] if stmt.get("transaction_date") else "",
                "confidence": fast_rule["confidence"],
                "reason": fast_rule["reason"],
            }
            if fast_rule.get("accountCode"):
                suggested_entry_payload["accountCode"] = fast_rule["accountCode"]
            if fast_rule.get("accountName"):
                suggested_entry_payload["accountName"] = fast_rule["accountName"]
            suggestions.append({
                "statementId": stmt["id"],
                "statement": {
                    "date": stmt["transaction_date"],
                    "description": stmt["description"],
                    "amount": stmt["amount"],
                    "balance": stmt["balance"],
                },
                "type": "new",
                "confidence": fast_rule["confidence"],
                "rule": fast_rule["rule"],
                "reason": fast_rule["reason"],
                "suggestedEntry": suggested_entry_payload,
            })
            continue

        if fast_rule and fast_rule["rule"] in withdrawal_meta:
            platform, platform_label = withdrawal_meta[fast_rule["rule"]]
            matched_group = None
            try:
                settlement_candidates = await get_platform_settlement_candidates(company_id, stmt, platform)
                available_groups = [group for group in settlement_candidates
                                    if len(group) <= 500
                                    and not any(entry["id"] in used_suggested_entry_ids for entry in group)]
                if len(available_groups) == 1:
                    matched_group = available_groups[0]
            except Exception:
                logger.exception("get_platform_settlement_candidates failed for %s", stmt.get("id"))

            if matched_group:
                ids = [entry["id"] for entry in matched_group]
                used_suggested_entry_ids.update(ids)
                suggestions.append({
                    "statementId": stmt["id"],
                    "statement": {"date": stmt["transaction_date"], "description": stmt["description"],
                                  "amount": stmt["amount"], "balance": stmt["balance"]},
                    "type": "match", "matchedEntryId": ids[0], "matchedEntryIds": ids,
                    "matchedEntry": matched_group[0], "matchedEntries": matched_group,
                    "confidence": 0.95,
                    "rule": f"{platform}_detail_match",
                    "reason": f"{platform_label}原账目净额与到账金额一致，可一键合并对账",
                })
            else:
                # 汇总记账模式或无订单明细时：直接走资金划转（借:1002 贷:1012001）
                suggestions.append({
                    "statementId": stmt["id"],
                    "statement": {
                        "date": stmt["transaction_date"],
                        "description": stmt["description"],
                        "amount": stmt["amount"],
                        "balance": stmt["balance"],
                    },
                    "type": "new",
                    "confidence": fast_rule["confidence"],
                    "rule": fast_rule["rule"],
                    "reason": fast_rule["reason"],
                    "suggestedEntry": {
                        "title": fast_rule["title"],
                        "category": fast_rule["category"],
                        "amount": abs(safe_money(stmt["amount"])),
                        "direction": "income" if safe_money(stmt["amount"]) > ZERO else "expense",
                        "occurDate": stmt["transaction_date"][:10] if stmt.get("transaction_date") else "",
                        "confidence": fast_rule["confidence"],
                        "reason": fast_rule["reason"],
                    },
                })
            continue

        stmt_amount_val = safe_money(stmt["amount"])
        stmt_desc = str(stmt.get("description") or "")
        if stmt_amount_val < ZERO and is_payroll_liability_description(stmt_desc):
            suggestions.append(_build_payroll_classification_suggestion(stmt, "liability"))
            continue
        if stmt_amount_val < ZERO and is_payroll_tax_description(stmt_desc):
            suggestions.append(_build_payroll_classification_suggestion(stmt, "tax"))
            continue
        if stmt_amount_val < ZERO and (
            is_salary_payment_description(stmt_desc)
            or is_employee_compensation_description(stmt_desc, active_employees)
        ):
            matched_emp = _match_active_employee(stmt_desc, active_employees)
            suggestions.append(
                _build_payroll_classification_suggestion(stmt, "salary", matched_employee=matched_emp)
            )
            continue
        # 财税库行通道（「税费社保」）归税费缴纳模糊组：不猜社保/个税/罚款。
        # 放在工资/个税关键词之后：摘要若明确写了「工资」「个人所得税」仍先走工资模块。
        # 金额与已计提工资表精确一致时，_enrich_payroll_settlement_suggestions
        # 会在后面把它纠正为工资模块核销，自动化不丢。
        if stmt_amount_val < ZERO and is_ambiguous_tax_channel_description(str(stmt.get("description") or "")):
            suggestions.append(_build_tax_channel_suggestion(stmt))
            continue

        need_ai_statements.append(stmt)

    if need_ai_statements:
        async def _ai_suggest_single(stmt: dict, cand_entries: list) -> dict:
            sid = str(stmt["id"])
            near_match: Optional[Dict[str, Any]] = rule_diff_hints.get(sid)
            try:
                cache = stmt_cache_map.setdefault(sid, {})
                stmt_amount = abs(safe_money(stmt["amount"]))
                # ponytail: 金额阈值必须用 Decimal，混合 float 会 TypeError → 整条建议退化成兜底
                amount_gap = stmt_amount * Decimal("0.5") + Decimal("10")
                candidates = [
                    e for e in cand_entries
                    if _direction_matches_statement(stmt["amount"], e.get("direction", "expense"))
                    and abs(abs(safe_money(e["amount"])) - stmt_amount) < amount_gap
                    and _entry_not_after_statement(e.get("occurDate"), stmt.get("transaction_date"))
                    and not (
                        str(e.get("id") or "") in offset_covered_entry_ids
                        and e.get("source") in ("invoice_import", "receipt_import")
                        and not seller_affinity(str(stmt.get("description", "")), e)
                    )
                ][:10]  # Max 10 candidates for token efficiency

                if not near_match and candidates:
                    m_key = _ai_match_cache_key(stmt, candidates)
                    if cache.get("matchKey") == m_key and isinstance(cache.get("match"), dict):
                        match_result = cache["match"]
                    else:
                        user_msg = f"银行流水：\n- 日期：{stmt['transaction_date']}\n- 摘要：{stmt['description']}\n- 金额：{stmt['amount']}\n\n候选账目记录：\n{json_dumps(candidates, ensure_ascii=False, indent=2)}"
                        match_fallback = {"matchedEntryId": None, "confidence": 0, "reason": "无法判断"}
                        async with llm_sem:
                            # Parallel thread executor for synchronous chat
                            match_result = await asyncio.to_thread(
                                safe_chat_text_json,
                                BANK_MATCH_PROMPT, user_msg,
                                fallback=match_fallback,
                                max_retries=1,
                                temperature=0,
                                scene="bank_statement",
                                user_id=user_id,
                                company_id=company_id,
                            )
                        if match_result is not match_fallback and isinstance(match_result, dict):
                            cache["v"] = _AI_CACHE_VERSION
                            cache["matchKey"] = m_key
                            cache["match"] = dict(match_result)
                            dirty_cache_ids.add(sid)

                    if match_result.get("matchedEntryId") and match_result.get("confidence", 0) >= 0.5:
                        matched_entry = next((e for e in candidates if e["id"] == match_result["matchedEntryId"]), None)
                        if matched_entry:
                            amount_diff = abs(abs(safe_money(matched_entry.get("amount"))) - abs(safe_money(stmt["amount"])))
                            if amount_diff < RECONCILIATION_AMOUNT_TOLERANCE:
                                return {
                                    "statementId": stmt["id"],
                                    "statement": {
                                        "date": stmt["transaction_date"],
                                        "description": stmt["description"],
                                        "amount": stmt["amount"],
                                        "balance": stmt["balance"],
                                    },
                                    "type": "match",
                                    "matchedEntryId": matched_entry["id"],
                                    "matchedEntry": matched_entry,
                                    "confidence": match_result["confidence"],
                                    "reason": match_result["reason"],
                                    "amountDifference": money(amount_diff),
                                }
                            near_match = {
                                "entry_id": matched_entry["id"],
                                "entry": matched_entry,
                                "amount_difference": money(amount_diff),
                                "reason": match_result.get("reason", ""),
                            }

                employee_block = _employee_roster_prompt_block(stmt, active_employees)
                c_key = _ai_classify_cache_key(stmt, industry_block, employee_block)
                if cache.get("classifyKey") == c_key and isinstance(cache.get("classify"), dict):
                    raw_classify = dict(cache["classify"])
                else:
                    classify_msg = f"银行流水：\n- 日期：{stmt['transaction_date']}\n- 摘要：{stmt['description']}\n- 金额：{stmt['amount']}\n- 余额：{stmt['balance']}"
                    if industry_block:
                        classify_msg += industry_block
                    if employee_block:
                        classify_msg += employee_block
                    classify_fallback = _fallback_classification_for_statement(stmt)
                    async with llm_sem:
                        classify_result = await asyncio.to_thread(
                            safe_chat_text_json,
                            BANK_CLASSIFY_PROMPT, classify_msg,
                            fallback=classify_fallback,
                            max_retries=1,
                            retry_on_parse=True,
                            temperature=0,
                            scene="bank_statement",
                            user_id=user_id,
                            company_id=company_id,
                        )
                    if (
                        classify_result is not classify_fallback
                        and isinstance(classify_result, dict)
                        and str(classify_result.get("category") or "").strip()
                    ):
                        cache["v"] = _AI_CACHE_VERSION
                        cache["classifyKey"] = c_key
                        cache["classify"] = dict(classify_result)
                        dirty_cache_ids.add(sid)
                    raw_classify = dict(classify_result) if isinstance(classify_result, dict) else dict(classify_fallback)
                classify_result = _ensure_classification_direction(stmt, raw_classify)
                classify_result = guard_statement_classification(stmt, classify_result)

                sug: Dict[str, Any] = {
                    "statementId": stmt["id"],
                    "statement": {
                        "date": stmt["transaction_date"],
                        "description": stmt["description"],
                        "amount": stmt["amount"],
                        "balance": stmt["balance"],
                    },
                    "type": "new",
                    "suggestedEntry": classify_result,
                    "confidence": classify_result.get("confidence", 0.5),
                    "reason": classify_result.get("reason", ""),
                }
                if near_match and sid not in rule_diff_hints:
                    _attach_difference_match(sug, near_match)
                return sug
            except AccountingError:
                raise  # 配额超限必须对上层可见（402），不能伪装成单条兜底建议
            except Exception:
                logger.exception("ai_suggest_single 兜底：statement=%s", stmt.get("id"))
                fb = _fallback_classification_for_statement(stmt, confidence=0.2)
                fb_sug: Dict[str, Any] = {
                    "statementId": stmt["id"],
                    "statement": {
                        "date": stmt["transaction_date"],
                        "description": stmt["description"],
                        "amount": stmt["amount"],
                        "balance": stmt["balance"],
                    },
                    "type": "new",
                    "suggestedEntry": fb,
                    "confidence": fb.get("confidence", 0.2),
                    "reason": fb.get("reason", ""),
                }
                if near_match and sid not in rule_diff_hints:
                    _attach_difference_match(fb_sug, near_match)
                return fb_sug

        # Concurrently gather suggestions
        tasks = [
            _ai_suggest_single(stmt, entries)
            for stmt in need_ai_statements
        ]
        ai_results = await asyncio.gather(*tasks)

        # Merge suggestions with conflict de-duplication
        for res in ai_results:
            if res.get("type") == "match":
                eid = res["matchedEntryId"]
                if eid in used_suggested_entry_ids:
                    # Fallback to new classification if candidate is already taken
                    stmt = {
                        "transaction_date": res["statement"]["date"],
                        "description": res["statement"]["description"],
                        "amount": res["statement"]["amount"],
                        "balance": res["statement"]["balance"],
                        "id": res["statementId"]
                    }
                    fb = _fallback_classification_for_statement(stmt)
                    suggestions.append({
                        "statementId": res["statementId"],
                        "statement": res["statement"],
                        "type": "new",
                        "suggestedEntry": fb,
                        "confidence": 0.3,
                        "reason": "配对推荐已被其他优先流水占用，已自动分类为新凭证",
                    })
                else:
                    used_suggested_entry_ids.add(eid)
                    suggestions.append(res)
            else:
                suggestions.append(res)

    if rule_diff_hints:
        for sug in suggestions:
            hint = rule_diff_hints.get(str(sug.get("statementId") or ""))
            if hint and sug.get("type") == "new":
                _attach_difference_match(sug, hint)

    await _enrich_payroll_settlement_suggestions(company_id, suggestions)
    await _enrich_advance_payable_suggestions(company_id, suggestions)
    await _enrich_customer_receivable_suggestions(
        company_id, suggestions, matched_entry_ids=set(already_matched_ids)
    )
    await _enrich_invoice_reimbursement_suggestions(company_id, suggestions)
    _mark_fallback_category_matches(suggestions)
    await _enrich_fallback_match_sub_accounts(
        company_id,
        user_id,
        suggestions,
        industry_block=industry_block,
        stmt_cache_map=stmt_cache_map,
        dirty_cache_ids=dirty_cache_ids,
        llm_sem=llm_sem,
    )
    if dirty_cache_ids:
        await _persist_stmt_ai_caches(
            company_id,
            {sid: stmt_cache_map[sid] for sid in dirty_cache_ids if sid in stmt_cache_map},
        )
    await _record_company_category_rule_hits(company_id, recorded_rule_hits)
    return suggestions


def _try_rule_match(
    stmt: Dict,
    entries: List[Dict],
    *,
    offset_covered_entry_ids: Optional[set[str]] = None,
) -> Optional[Dict]:
    """Try to match a bank statement against accounting entries using tiered rules.

    Tiers:
    - Tier 1 (score 0-5): Exact amount + date diff ≤ 5 days   → confidence 0.95-1.00
    - Tier 2 (score 100-130): Exact amount + date diff ≤ 30 days → confidence 0.75-0.90
    - Tier 3 (score 200+): Amount diff ≤5% + date diff ≤ 10 days  → confidence 0.65

    Direction-aware: positive statement only matches income; negative matches expense/owner_transfer.
    """
    stmt_amount = safe_money(stmt["amount"])
    stmt_abs = abs(stmt_amount)
    has_date = bool(stmt.get("transaction_date", "").strip())
    stmt_date = None
    if has_date:
        try:
            stmt_date = datetime.strptime(stmt["transaction_date"][:10], "%Y-%m-%d")
        except (ValueError, IndexError):
            pass

    best = None
    best_score = 9999

    for entry in entries:
        # Direction guard
        entry_dir = entry.get("direction", "expense")
        if not _direction_matches_statement(stmt_amount, entry_dir):
            continue

        entry_amount = abs(safe_money(entry.get("amount")))
        amount_diff = abs(stmt_abs - entry_amount)

        # 发票销方 ↔ 流水对手方守门：金额+日期吻合但销方与「对方」毫无关系时
        # （社保金库扣款 vs 科技公司发票），金额巧合不构成配对证据——
        # 降置信并在理由里写明，让人工核实而不是当成高置信建议推。
        if entry.get("source") in ("invoice_import", "receipt_import"):
            affine = seller_affinity(str(stmt.get("description", "")), entry)
            if (
                not affine
                and offset_covered_entry_ids
                and str(entry.get("id") or "") in offset_covered_entry_ids
            ):
                continue
            if entry.get("source") == "receipt_import":
                affinity_note = "" if affine else "；流水对方与凭证收款方不一致，请人工核实"
            else:
                party_label = "购方" if entry_dir == "income" else "销方"
                affinity_note = "" if affine else f"；流水对方与发票{party_label}不一致，请人工核实"
        else:
            affine = True
            affinity_note = ""

        if stmt_date is not None:
            try:
                entry_date = datetime.strptime(str(entry.get("occurDate", ""))[:10], "%Y-%m-%d")
            except (ValueError, IndexError, TypeError):
                continue

            date_diff = abs((stmt_date - entry_date).days)

            affinity_penalty = 0 if affine else 500

            # Tier 1: exact amount + within 5 days
            if amount_diff < RECONCILIATION_AMOUNT_TOLERANCE and date_diff <= 5:
                score = date_diff + affinity_penalty
                if score < best_score:
                    best_score = score
                    confidence = max(0.95, 1.0 - date_diff * 0.01)
                    if not affine:
                        confidence = min(confidence, 0.60)
                    best = {
                        "entry_id": entry["id"],
                        "entry": entry,
                        "type": "match",
                        "amount_difference": ZERO,
                        "confidence": confidence,
                        "counterparty_mismatch": not affine,
                        "reason": f"金额完全匹配，日期相差{date_diff}天（高置信）{affinity_note}",
                    }

            # Tier 2: exact amount + within 30 days
            elif amount_diff < RECONCILIATION_AMOUNT_TOLERANCE and date_diff <= 30:
                score = 100 + date_diff + affinity_penalty
                if score < best_score:
                    best_score = score
                    confidence = max(0.75, 0.90 - date_diff * 0.005)
                    if not affine:
                        confidence = min(confidence, 0.60)
                    best = {
                        "entry_id": entry["id"],
                        "entry": entry,
                        "type": "match",
                        "amount_difference": ZERO,
                        "confidence": confidence,
                        "counterparty_mismatch": not affine,
                        "reason": f"金额完全匹配，日期相差{date_diff}天（发票与付款日期差，中置信）{affinity_note}",
                    }

            # Tier 3: close amount within 5% + within 10 days
            # 仅限 100 元以上大额，且通过文本关键词比对，防止乱匹配
            elif stmt_abs >= Decimal("100.00") and amount_diff <= max(stmt_abs * Decimal("0.05"), Decimal("5.00")) and date_diff <= 10:
                if _has_text_similarity(stmt.get("description", ""), entry.get("title", "")):
                    score = 200 + date_diff * 10 + amount_diff + affinity_penalty
                    if score < best_score:
                        best_score = score
                        best = {
                            "entry_id": entry["id"],
                            "entry": entry,
                            "type": "difference",
                            "amount_difference": money(amount_diff),
                            "confidence": 0.65,
                            "counterparty_mismatch": not affine,
                            "reason": f"金额接近（差额{amount_diff:.2f}元），日期相差{date_diff}天（低置信，建议人工核实）{affinity_note}",
                        }
        else:
            # ponytail: 无日期时仅按金额精确匹配，置信度降为 0.8
            if amount_diff < RECONCILIATION_AMOUNT_TOLERANCE:
                score = 500
                if score < best_score:
                    best_score = score
                    confidence = 0.80
                    if not affine:
                        confidence = min(confidence, 0.60)
                    best = {
                        "entry_id": entry["id"],
                        "entry": entry,
                        "type": "match",
                        "amount_difference": ZERO,
                        "confidence": confidence,
                        "counterparty_mismatch": not affine,
                        "reason": f"金额完全匹配（流水无日期，建议人工核实）{affinity_note}",
                    }

    return best


def _try_multi_invoice_match(stmt: Dict, entries: List[Dict]) -> Optional[Dict]:
    """为大额/汇总付款流水寻找唯一的 1:N 同池子集和报销匹配（精确到分，±1 分容差）。

    设计守门：
    - 仅作用于付款流出且金额 >= 1 元；
    - 严格分池（按单一垫付人 `adv:{payer}` 或待付款发票 `pending_invoice`），绝不混池；
    - 仅纳入流水日及之前 60 天内、单笔金额小于流水的候选，每池最多前 20 笔；
    - 子集大小 2..8；全池恰好仅存 1 组唯一解才推「合并配对」，存在多解或无解均放弃。
    """
    stmt_amount = safe_money(stmt.get("amount"))
    if stmt_amount >= ZERO:
        return None
    stmt_abs = abs(stmt_amount)
    if stmt_abs < Decimal("1.00"):
        return None

    stmt_date = None
    raw_stmt_date = str(stmt.get("transaction_date") or "").strip()[:10]
    if raw_stmt_date:
        try:
            stmt_date = datetime.strptime(raw_stmt_date, "%Y-%m-%d")
        except (ValueError, IndexError):
            stmt_date = None

    pools: Dict[str, List[tuple[int, int, Dict]]] = {}
    for entry in entries:
        if entry.get("direction", "expense") != "expense":
            continue
        amt = abs(safe_money(entry.get("amount")))
        if amt <= ZERO or amt >= stmt_abs:
            continue
        amt_cents = int((amt * 100).to_integral_value())
        if amt_cents <= 0:
            continue

        day_diff = 0
        if stmt_date is not None:
            raw_entry_date = str(entry.get("occurDate") or "").strip()[:10]
            try:
                entry_date = datetime.strptime(raw_entry_date, "%Y-%m-%d")
            except (ValueError, IndexError, TypeError):
                continue
            day_diff = (stmt_date - entry_date).days
            if day_diff < 0 or day_diff > 60:
                continue

        if entry.get("isAdvancement"):
            payer_key = str(entry.get("payer") or "").strip() or "personal"
            pool_key = f"adv:{payer_key}"
        elif entry.get("isPendingInvoice") or entry.get("source") in ("invoice_import", "receipt_import"):
            pool_key = "pending_invoice"
        else:
            continue
        pools.setdefault(pool_key, []).append((day_diff, amt_cents, entry))

    target_cents = int((stmt_abs * 100).to_integral_value())
    tol_cents = 1
    solutions: List[tuple[str, List[Dict]]] = []

    for pool_key, raw_items in pools.items():
        if len(raw_items) < 2:
            continue
        raw_items.sort(key=lambda item: (item[0], -item[1], str(item[2].get("id") or "")))
        capped = [(amt_c, entry) for _, amt_c, entry in raw_items[:20]]
        # 按金额降序搜索，配合后缀和剪枝快速收敛
        capped.sort(key=lambda item: (-item[0], str(item[1].get("id") or "")))
        n = len(capped)
        suffix_sum = [0] * (n + 1)
        for i in range(n - 1, -1, -1):
            suffix_sum[i] = suffix_sum[i + 1] + capped[i][0]
        if suffix_sum[0] < target_cents - tol_cents:
            continue

        chosen: List[Dict] = []

        def dfs(idx: int, cur_sum: int) -> bool:
            if len(chosen) >= 2 and abs(cur_sum - target_cents) <= tol_cents:
                solutions.append((pool_key, list(chosen)))
                return len(solutions) > 1
            if idx >= n or len(chosen) >= 8:
                return False
            if cur_sum > target_cents + tol_cents:
                return False
            if cur_sum + suffix_sum[idx] < target_cents - tol_cents:
                return False

            amt_c, entry = capped[idx]
            if cur_sum + amt_c <= target_cents + tol_cents:
                chosen.append(entry)
                if dfs(idx + 1, cur_sum + amt_c):
                    chosen.pop()
                    return True
                chosen.pop()
            if dfs(idx + 1, cur_sum):
                return True
            return False

        if dfs(0, 0) or len(solutions) > 1:
            return None

    if len(solutions) != 1:
        return None

    pool_key, matched_items = solutions[0]
    matched_items = sorted(
        matched_items,
        key=lambda e: (str(e.get("occurDate") or ""), str(e.get("id") or "")),
    )
    total_amt = money(sum((abs(safe_money(item.get("amount"))) for item in matched_items), ZERO))
    diff = abs(stmt_abs - total_amt)
    if pool_key == "adv:boss_personal":
        pool_label = "老板垫付"
    elif pool_key.startswith("adv:employee_personal:"):
        pool_label = f"员工({pool_key.split(':', 2)[2]})垫付"
    elif pool_key.startswith("adv:"):
        pool_label = "个人垫付"
    else:
        pool_label = "待付款发票"

    return {
        "entries": matched_items,
        "entry_ids": [item["id"] for item in matched_items],
        "type": "match",
        "rule": "reimbursement_multi_match",
        "amount_difference": ZERO if diff == ZERO else money(diff),
        "confidence": 0.90,
        "reason": f"合并报销匹配 {len(matched_items)} 笔{pool_label}，合计 ¥{total_amt:.2f} 与流水一致",
    }


def _normalize_statement_classification(
    classification: Dict[str, Any],
    *,
    entity_type: str = "ltd",
) -> Dict[str, Any]:
    """统一分类别名，按科目映射补齐缺失科目代码/名称及薪酬标记。"""
    result = dict(classification)
    category = str(result.get("category") or "").strip()
    alias_reset = category == "税费支出"
    if alias_reset:
        category = "税费缴纳"
        result["category"] = category
    normalized_tax_cat = normalize_income_tax_category(category, entity_type)
    tax_cat_reset = normalized_tax_cat != category
    if tax_cat_reset:
        category = normalized_tax_cat
        result["category"] = category
        result["direction"] = "owner_transfer"
    info = lookup_account(category) if category else None
    if info:
        if alias_reset or tax_cat_reset or not str(result.get("accountCode") or "").strip():
            result["accountCode"] = info["accountCode"]
        if alias_reset or tax_cat_reset or not str(result.get("accountName") or "").strip():
            result["accountName"] = info["accountName"]
    if category == "社保公积金":
        result["requiresSalarySettlement"] = True
        result["requiresPayrollLiability"] = True
    elif category == "个税代缴":
        result["requiresSalarySettlement"] = True
    elif category == "工资发放":
        result["requiresSalarySettlement"] = True
    return _sanitize_suggested_sub_account(result)


def _context_fallback_classification(stmt: Dict[str, Any], context: str) -> Dict[str, Any]:
    """有用户补充说明但 LLM 不可用时，按说明关键词生成兜底草稿。"""
    stmt_amount = safe_money(stmt.get("amount"))
    if stmt_amount < ZERO and context:
        if "滞纳金" in context:
            return {
                "direction": "expense",
                "category": "税收滞纳金",
                "accountCode": "5711010",
                "accountName": "营业外支出-税收滞纳金",
                "title": "税收滞纳金",
                "confidence": 0.95,
                "reason": "用户补充说明表明该支出为税收滞纳金，计入营业外支出-税收滞纳金（企业所得税不得税前扣除）",
            }
        if _PENALTY_EXPENSE_RE.search(context):
            return {
                "direction": "expense",
                "category": "罚款支出",
                "accountCode": "5711011",
                "accountName": "营业外支出-罚款支出",
                "title": "税务/行政罚款支出",
                "confidence": 0.95,
                "reason": "用户补充说明表明该支出为罚款/行政处罚，计入营业外支出-罚款支出（企业所得税不得税前扣除）",
            }
        if "研发" in context:
            return {
                "direction": "expense",
                "category": "研发支出-费用化支出",
                "accountCode": "4301",
                "accountName": "研发支出-费用化支出",
                "title": "研发相关支出",
                "confidence": 0.9,
                "reason": "用户补充说明表明该支出用于研发，应优先按研发支出处理",
            }
        explicit_it_rule = identify_explicit_it_service_rule(stmt, context)
        if explicit_it_rule:
            return {
                "direction": "expense",
                "category": explicit_it_rule["category"],
                "accountCode": "5602015",
                "accountName": "管理费用-信息技术服务费",
                "title": explicit_it_rule["title"],
                "confidence": 0.95,
                "reason": f"用户补充说明明确包含信息技术服务用途：{context}",
            }
    return _fallback_classification_for_statement(stmt)


async def classify_single_statement(
    company_id: str, statement_id: str, business_context: str = "", *, user_id: str = ""
) -> Optional[Dict[str, Any]]:
    """Classify a single bank statement using LLM on-demand."""
    from services.bank_ai_prompts import BANK_CLASSIFY_PROMPT
    from services.llm import safe_chat_text_json

    await _ensure_schema()
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT * FROM bank_statements WHERE company_id = ? AND id = ?",
            (company_id, statement_id),
        )
        stmt = await cursor.fetchone()
        if not stmt:
            return None
        stmt = dict(stmt)
    finally:
        await conn.close()

    stmt_amount = safe_money(stmt["amount"])
    context = (business_context or "").strip()
    entity_type = await get_company_entity_type(company_id)
    active_employees = await _load_active_employee_roster(company_id)

    if not context:
        if stmt_amount < ZERO and is_payroll_liability_description(stmt["description"]):
            return {
                "direction": "expense",
                "category": "社保公积金",
                "accountCode": "221102",
                "accountName": "应付职工薪酬-单位社保",
                "title": "社保公积金缴纳",
                "confidence": 0.95,
                "requiresSalarySettlement": True,
                "requiresPayrollLiability": True,
                "reason": "识别为社保/公积金缴纳：已计提时应在工资模块按流水核销应付职工薪酬，不能直接记费用",
            }
        if stmt_amount < ZERO and is_payroll_tax_description(stmt["description"]):
            return {
                "direction": "expense",
                "category": "个税代缴",
                "accountCode": "2221012",
                "accountName": "应交税费-应交个人所得税",
                "title": "个税缴纳",
                "confidence": 0.95,
                "requiresSalarySettlement": True,
                "reason": "识别为个税代缴：应在工资模块按流水核销应交个人所得税，不能记所得税费用",
            }
        if stmt_amount < ZERO and (
            is_salary_payment_description(stmt["description"])
            or is_employee_compensation_description(stmt["description"], active_employees)
        ):
            matched_emp = _match_active_employee(stmt["description"], active_employees)
            if matched_emp and not is_salary_payment_description(stmt["description"]):
                reason = (
                    f"已识别对方「{_format_employee_tag(matched_emp)}」为员工花名册在职员工，"
                    "附言属提成/绩效等薪酬性质：应归入工资发放，在对应月份工资表计提后核销应付职工薪酬（221101），"
                    "不得直接记入人力成本或费用"
                )
            else:
                reason = "识别为工资发放：工资费用应在所属月计提，此处只核销应付职工薪酬，请到工资模块按流水确认发放"
            return _normalize_statement_classification(
                {
                    "direction": "expense",
                    "category": "工资发放",
                    "accountCode": "221101",
                    "accountName": "应付职工薪酬-工资",
                    "title": "工资发放",
                    "confidence": 0.95,
                    "requiresSalarySettlement": True,
                    "reason": reason,
                },
                entity_type=entity_type,
            )
        if stmt_amount < ZERO and is_ambiguous_tax_channel_description(stmt["description"]):
            # 无业务说明时也只给税费模糊组，交用户在候选里拍板；补充说明后走 LLM
            return _normalize_statement_classification(_tax_channel_classification(stmt), entity_type=entity_type)
        from services.platform_statement.profile_store import load_company_profile_map

        company_name, own_accounts = await _load_company_name_and_accounts(company_id)
        _tenant_profiles = await load_company_profile_map(company_id)
        fast_rule = (
            identify_internal_transfer_rule(stmt, company_name=company_name, own_accounts=own_accounts)
            or identify_explicit_it_service_rule(stmt)
            or identify_statement_fast_rule(stmt, extra_profiles=_tenant_profiles)
        )
        if fast_rule:
            payload_rule: Dict[str, Any] = {
                "direction": "income" if stmt_amount > ZERO else "expense",
                "category": fast_rule["category"],
                "title": fast_rule["title"],
                "confidence": fast_rule["confidence"],
                "reason": fast_rule["reason"],
            }
            if fast_rule.get("accountCode"):
                payload_rule["accountCode"] = fast_rule["accountCode"]
            if fast_rule.get("accountName"):
                payload_rule["accountName"] = fast_rule["accountName"]
            return _normalize_statement_classification(payload_rule, entity_type=entity_type)

    industry_block = await _company_industry_prompt_block(company_id)
    classify_msg = f"""银行流水：
- 日期：{stmt['transaction_date']}
- 摘要：{stmt['description']}
- 金额：{stmt['amount']}
- 余额：{stmt['balance']}"""
    if industry_block:
        classify_msg += industry_block
    employee_block = _employee_roster_prompt_block(stmt, active_employees)
    if employee_block:
        classify_msg += employee_block
    if not pays_corporate_income_tax(entity_type):
        classify_msg += "\n- 主体提示：本主体为个体工商户/个人独资企业，不缴纳企业所得税；如为业主缴纳经营所得个人所得税，请归入「经营所得个税缴纳」（122102，owner_transfer），不得归入「所得税费用」（5801）。"
    if context:
        classify_msg += f"""
- 用户补充说明：{context}

请优先根据用户补充说明判断业务用途；当补充说明与摘要、发票项目或银行流水描述冲突时，以用户补充说明为准。"""

    classify_result = await asyncio.to_thread(
        safe_chat_text_json,
        BANK_CLASSIFY_PROMPT, classify_msg,
        fallback=_context_fallback_classification(stmt, context),
        max_retries=1,
        retry_on_parse=True,
        temperature=0,
        scene="bank_statement",
        user_id=user_id,
        company_id=company_id,
    )
    classify_result = _ensure_classification_direction(stmt, classify_result)
    return _normalize_statement_classification(
        guard_statement_classification(stmt, classify_result, context),
        entity_type=entity_type,
    )


async def apply_statement_match(
    company_id: str,
    user_id: str,
    statement_id: str,
    entry_ids: List[str],
    *,
    session: AsyncSession,
    request_id: str = "",
) -> dict:
    """Agent 对账建议的"简单匹配"应用器（仅覆盖常规正向匹配）。

    与 HTTP 确认共用权威事务，同时创建结算草稿和原始业务关联。
    垫付报销合并等特殊场景在此拒绝，指引用户走银行流水页手动确认（单一权威路径）。
    """

    from services.bank_settlement_service import confirm_statement_match
    if not entry_ids:
        raise ValueError("至少需要一笔要匹配的账目记录")
    return await confirm_statement_match(session, company_id=company_id, user_id=user_id,
        statement_id=statement_id, entry_ids=entry_ids, request_id=request_id or _now_iso())


_SALARY_PAYMENT_CATEGORIES = {"工资", "工资支出", "工资发放", "职工薪酬", "薪资", "薪酬"}
_SALARY_PAYMENT_CODES = {"5602001", "221101"}
_PAYROLL_LIABILITY_CATEGORIES = {"社保公积金", "社保", "公积金", "住房公积金"}
_PAYROLL_LIABILITY_CODES = {"221102", "221104", "221105", "5602016", "5602017"}
_PAYROLL_TAX_CATEGORIES = {"个税代缴", "个人所得税"}
_PAYROLL_TAX_CODES = {"2221012"}


def _has_explicit_non_payroll_override(entry_data: Dict[str, Any], keyword_checker) -> bool:
    """用户补充了明确非工资/社保的业务说明时，允许按用户选择的非工资科目确认。"""
    remark = str(entry_data.get("remark") or "").strip()
    return "业务说明：" in remark and not keyword_checker(remark)


def _looks_like_salary_payment(entry_data: Dict[str, Any], description: str) -> bool:
    """工资流水不得在银行页直接记费用，否则与工资计提重复。"""
    category = str(entry_data.get("category") or "").strip()
    account_code = str(entry_data.get("accountCode") or "").strip()
    if category in _SALARY_PAYMENT_CATEGORIES or account_code in _SALARY_PAYMENT_CODES:
        return True
    if is_salary_payment_description(description):
        if category and _has_explicit_non_payroll_override(entry_data, is_salary_payment_description):
            return False
        return True
    return False


def _looks_like_payroll_liability(entry_data: Dict[str, Any], description: str) -> bool:
    """社保/公积金流水必须走工资模块核销，不能直接记费用导致重复列支。"""
    category = str(entry_data.get("category") or "").strip()
    account_code = str(entry_data.get("accountCode") or "").strip()
    if category in _PAYROLL_LIABILITY_CATEGORIES or account_code in _PAYROLL_LIABILITY_CODES:
        return True
    if is_payroll_liability_description(description):
        # 银行摘要常写为「税费社保」，实际可能缴税或税务罚款，用户改选其他科目或填写业务说明时放行
        if category and ("税" in description or _has_explicit_non_payroll_override(entry_data, is_payroll_liability_description)):
            return False
        return True
    return False


def _looks_like_payroll_tax(entry_data: Dict[str, Any]) -> bool:
    """个税代缴必须走工资模块核销 2221012，不能记所得税费用/税费缴纳。"""
    category = str(entry_data.get("category") or "").strip()
    account_code = str(entry_data.get("accountCode") or "").strip()
    return category in _PAYROLL_TAX_CATEGORIES or account_code in _PAYROLL_TAX_CODES


_OPENING_PAYROLL_ACCOUNT_NAMES: Dict[str, str] = {
    "221101": "应付职工薪酬-工资",
    "221102": "应付职工薪酬-单位社保",
    "221104": "应付职工薪酬-代扣社保公积金",
    "221105": "应付职工薪酬-住房公积金",
    "2221012": "应交税费-应交个人所得税",
}


def _extract_explicit_payroll_month(description: str) -> str:
    """仅当银行摘要显式写出年月（如「26年9月工资」「2026-09」）时返回 YYYY-MM，否则返回空串。"""
    text_val = str(description or "")
    m_cn = re.search(r"(?:20)?(\d{2})\s*年\s*(\d{1,2})\s*月", text_val)
    if m_cn:
        year = 2000 + int(m_cn.group(1))
        month = int(m_cn.group(2))
        if 1 <= month <= 12:
            return f"{year:04d}-{month:02d}"
    m_iso = re.search(r"(20\d{2})[-/.年](\d{1,2})", text_val)
    if m_iso:
        year = int(m_iso.group(1))
        month = int(m_iso.group(2))
        if 1 <= month <= 12:
            return f"{year:04d}-{month:02d}"
    return ""


def _extract_payroll_month_hint(description: str, stmt_date_str: str) -> str:
    """从银行摘要提取工资归属月（如「26年9月工资」→ 2026-09），缺失时回落到流水上月。"""
    explicit = _extract_explicit_payroll_month(description)
    if explicit:
        return explicit
    try:
        dt = date.fromisoformat(str(stmt_date_str or "")[:10])
    except ValueError:
        return ""
    if dt.day <= 24:
        prev_year = dt.year - 1 if dt.month == 1 else dt.year
        prev_month = 12 if dt.month == 1 else dt.month - 1
        return f"{prev_year:04d}-{prev_month:02d}"
    return f"{dt.year:04d}-{dt.month:02d}"


def _tax_channel_classification(stmt: Dict[str, Any]) -> Dict[str, Any]:
    """财税库行通道扣款：只给『税费缴纳』并交用户拍板，不猜社保/个税/罚款。

    税费缴纳在 ``category_service.AMBIGUITY_GROUPS`` 里，前端会展开
    社保公积金 / 个税代缴 / 罚款支出 / 税收滞纳金 / 所得税费用 候选。
    """
    info = lookup_account("税费缴纳") or {}
    date_str = str(stmt.get("transaction_date") or "")[:10]
    return {
        "direction": "expense",
        "category": "税费缴纳",
        "accountCode": str(info.get("accountCode") or "2221026"),
        "accountName": str(info.get("accountName") or "应交增值税（小规模纳税人专用）"),
        "title": f"税费缴纳-{date_str}" if date_str else "税费缴纳",
        "confidence": 0.5,
        "requiresConfirmation": True,
        "requiresReview": True,
        "reason": (
            "摘要走财税库行通用扣款通道（税费/社保/罚款在流水上同形），"
            "无法区分正常税款、社保、个税或税务罚款；"
            "请点选实际分类（税务罚款选罚款支出，逾期缴税加收的滞纳金选税收滞纳金）"
        ),
    }


def _build_tax_channel_suggestion(stmt: Dict[str, Any]) -> Dict[str, Any]:
    classification = _tax_channel_classification(stmt)
    return {
        "statementId": stmt["id"],
        "statement": {
            "date": stmt["transaction_date"],
            "description": stmt["description"],
            "amount": stmt["amount"],
            "balance": stmt["balance"],
        },
        "type": "new",
        "confidence": classification["confidence"],
        "reason": classification["reason"],
        "suggestedEntry": classification,
    }


def _build_payroll_classification_suggestion(
    stmt: Dict[str, Any],
    kind: str,
    *,
    matched_employee: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """为工资发放或社保公积金扣款流水生成标准分类建议。"""
    abs_amount = abs(safe_money(stmt.get("amount")))
    desc = str(stmt.get("description") or "")
    date_str = str(stmt.get("transaction_date") or "")[:10]
    if kind == "tax":
        reason = "识别为个税代缴：个税属于代扣员工税款，应在工资模块按流水核销应交个人所得税，不能记所得税费用或税费缴纳"
        return {
            "statementId": stmt["id"],
            "statement": {
                "date": stmt["transaction_date"],
                "description": stmt["description"],
                "amount": stmt["amount"],
                "balance": stmt["balance"],
            },
            "type": "new",
            "confidence": 0.95,
            "reason": reason,
            "suggestedEntry": {
                "direction": "expense",
                "category": "个税代缴",
                "accountCode": "2221012",
                "accountName": _OPENING_PAYROLL_ACCOUNT_NAMES["2221012"],
                "title": "个税缴纳",
                "amount": abs_amount,
                "occurDate": date_str,
                "confidence": 0.95,
                "requiresSalarySettlement": True,
                "reason": reason,
            },
        }
    if kind == "liability":
        is_hf = "公积金" in desc and "社保" not in desc
        account_code = "221105" if is_hf else "221102"
        account_name = _OPENING_PAYROLL_ACCOUNT_NAMES[account_code]
        reason = "识别为社保/公积金缴纳：已计提时应在工资模块按流水核销应付职工薪酬，不能直接记费用"
        return {
            "statementId": stmt["id"],
            "statement": {
                "date": stmt["transaction_date"],
                "description": stmt["description"],
                "amount": stmt["amount"],
                "balance": stmt["balance"],
            },
            "type": "new",
            "confidence": 0.95,
            "reason": reason,
            "suggestedEntry": {
                "direction": "expense",
                "category": "社保公积金",
                "accountCode": account_code,
                "accountName": account_name,
                "title": "社保公积金缴纳",
                "amount": abs_amount,
                "occurDate": date_str,
                "confidence": 0.95,
                "requiresSalarySettlement": True,
                "requiresPayrollLiability": True,
                "reason": reason,
            },
        }
    if matched_employee and not is_salary_payment_description(desc):
        reason = (
            f"已识别对方「{_format_employee_tag(matched_employee)}」为员工花名册在职员工，"
            "附言属提成/绩效等薪酬性质：应归入工资发放，在对应月份工资表计提后核销应付职工薪酬（221101），"
            "不得直接记入人力成本或费用"
        )
    else:
        reason = "识别为工资发放：工资费用应在所属月计提，此处只核销应付职工薪酬，请到工资模块按流水确认发放"
    suggestion: Dict[str, Any] = {
        "statementId": stmt["id"],
        "statement": {
            "date": stmt["transaction_date"],
            "description": stmt["description"],
            "amount": stmt["amount"],
            "balance": stmt["balance"],
        },
        "type": "new",
        "confidence": 0.95,
        "reason": reason,
        "suggestedEntry": {
            "direction": "expense",
            "category": "工资发放",
            "accountCode": "221101",
            "accountName": _OPENING_PAYROLL_ACCOUNT_NAMES["221101"],
            "title": "工资发放",
            "amount": abs_amount,
            "occurDate": date_str,
            "confidence": 0.95,
            "requiresSalarySettlement": True,
            "reason": reason,
        },
    }
    if matched_employee:
        suggestion["matchedEmployee"] = {
            "name": str(matched_employee.get("name") or "").strip(),
            "department": str(matched_employee.get("department") or "").strip(),
            "isOwner": bool(matched_employee.get("is_owner")),
        }
    return suggestion


def _public_opening_payroll_ctx(ctx: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if ctx is None:
        return None
    return {k: v for k, v in ctx.items() if k != "debitAllocations"}


_PAYROLL_MODULE_SOURCE_TYPES = (
    "salary_accrual",
    "salary_pay",
    "salary_social",
    "salary_housing_fund",
    "salary_iit",
    "annual_bonus_accrual",
    "annual_bonus_pay",
    "annual_bonus_iit",
    "salary_supplement_accrual",
    "salary_supplement_pay",
)


async def _evaluate_opening_payroll_settlement(
    session: AsyncSession,
    company_id: str,
    stmt: Dict[str, Any],
    kind: str,
) -> Dict[str, Any]:
    """评估开账首月发放前期工资/社保公积金/个税时，对应应付科目期初贷方可用余额。"""
    from sqlalchemy import func, select
    from db.models import Company, JournalEntry, JournalLine, SourceTransaction
    from services.accounting_core_service import book_start_date
    from services.opening_balance_service import get_opening_balances

    desc = str(stmt.get("description") or "")
    abs_amount = abs(money(stmt.get("amount") or ZERO))
    if kind == "salary":
        target_codes: tuple[str, ...] = ("221101",)
    elif kind == "tax":
        target_codes = ("2221012",)
    elif "公积金" in desc:
        target_codes = ("221105", "221104", "221101", "221102")
    else:
        target_codes = ("221102", "221104", "221101", "221105")
    primary_code = target_codes[0]
    primary_name = _OPENING_PAYROLL_ACCOUNT_NAMES[primary_code]

    try:
        stmt_date = date.fromisoformat(str(stmt.get("transaction_date") or "")[:10])
    except ValueError:
        return {
            "eligible": False,
            "canSettle": False,
            "reason": "invalid_date",
            "bookStartDate": "",
            "accountCode": primary_code,
            "accountName": primary_name,
            "availableOpeningCredit": "0.00",
            "primaryAvailableCredit": "0.00",
            "remainingOpeningCredit": "0.00",
            "requiredAmount": money_text(abs_amount),
            "allocations": [],
            "debitAllocations": [],
        }

    company = await session.get(Company, company_id)
    start_date = book_start_date(company) if company is not None else None
    if start_date is None or stmt_date < start_date:
        return {
            "eligible": False,
            "canSettle": False,
            "reason": "not_after_book_start",
            "bookStartDate": start_date.isoformat() if start_date else "",
            "accountCode": primary_code,
            "accountName": primary_name,
            "availableOpeningCredit": "0.00",
            "primaryAvailableCredit": "0.00",
            "remainingOpeningCredit": "0.00",
            "requiredAmount": money_text(abs_amount),
            "allocations": [],
            "debitAllocations": [],
        }

    opening_items = await get_opening_balances(company_id, stmt_date.year, session=session)
    names_by_code = dict(_OPENING_PAYROLL_ACCOUNT_NAMES)
    opening_by_code: Dict[str, Decimal] = {code: ZERO for code in target_codes}
    for item in opening_items:
        code = str(item.get("account_code") or "")
        if code in opening_by_code:
            net_credit = max(
                money(item.get("credit_balance") or ZERO) - money(item.get("debit_balance") or ZERO),
                ZERO,
            )
            opening_by_code[code] = net_credit
            if item.get("account_name"):
                names_by_code[code] = str(item["account_name"])
    primary_name = names_by_code.get(primary_code, primary_name)

    settled_rows = (
        await session.execute(
            select(JournalLine.account_code, func.coalesce(func.sum(JournalLine.amount), 0))
            .join(JournalEntry, JournalLine.journal_entry_id == JournalEntry.id)
            .outerjoin(SourceTransaction, JournalEntry.source_transaction_id == SourceTransaction.id)
            .where(
                JournalEntry.company_id == company_id,
                JournalEntry.status.in_(("draft", "pending_review", "posted")),
                JournalEntry.entry_type == "standard",
                JournalEntry.occurred_on >= date(stmt_date.year, 1, 1),
                JournalEntry.occurred_on <= date(stmt_date.year, 12, 31),
                or_(
                    SourceTransaction.source_type.is_(None),
                    ~SourceTransaction.source_type.in_(_PAYROLL_MODULE_SOURCE_TYPES),
                ),
                JournalLine.company_id == company_id,
                JournalLine.direction == "debit",
                JournalLine.account_code.in_(target_codes),
            )
            .group_by(JournalLine.account_code)
        )
    ).all()
    settled_by_code: Dict[str, Decimal] = {
        str(code): money(total or ZERO) for code, total in settled_rows
    }

    available_by_code: Dict[str, Decimal] = {}
    available_total = ZERO
    for code in target_codes:
        avail = max(opening_by_code[code] - settled_by_code.get(code, ZERO), ZERO)
        available_by_code[code] = avail
        available_total = money(available_total + avail)

    # 社保/公积金只有在自身主科目（221102 / 221105）或代扣过渡科目（221104）确有期初挂账时，
    # 才允许按瀑布顺序连带冲销 221101 个人代扣部分；若 221105/221104 期初均为 0（如当月扣缴的
    # 杭州公积金），绝不能跨科目去吃掉 221101 应付工资的期初额度。
    has_primary_liability = (
        kind != "liability"
        or available_by_code.get(primary_code, ZERO) > ZERO
        or available_by_code.get("221104", ZERO) > ZERO
    )
    if not has_primary_liability:
        available_total = ZERO

    # 只有开账首月发放上月应付，或后续月份流水摘要显式注明建账前归属月（如「补发26年9月工资」）时，
    # 才允许冲销 2211/2221012 期初贷方余额；避免次月及以后常规工资/提成流水被期初残留余额抢单。
    is_opening_month = stmt_date.year == start_date.year and stmt_date.month == start_date.month
    start_period = f"{start_date.year:04d}-{start_date.month:02d}"
    explicit_month = _extract_explicit_payroll_month(desc)
    is_explicit_pre_opening = bool(explicit_month and explicit_month < start_period)
    eligible = has_primary_liability and (
        is_opening_month or (is_explicit_pre_opening and available_total > ZERO)
    )
    can_allocate = has_primary_liability and abs_amount > ZERO and available_total >= abs_amount
    can_settle = eligible and can_allocate

    debit_allocations: list[Dict[str, Any]] = []
    if can_allocate:
        remaining = abs_amount
        for code in target_codes:
            if remaining <= ZERO:
                break
            avail = available_by_code[code]
            take = min(avail, remaining)
            if take > ZERO:
                debit_allocations.append({
                    "accountCode": code,
                    "accountName": names_by_code.get(code, _OPENING_PAYROLL_ACCOUNT_NAMES[code]),
                    "amount": money(take),
                })
                remaining = money(remaining - take)

    if debit_allocations:
        primary_code = debit_allocations[0]["accountCode"]
        primary_name = debit_allocations[0]["accountName"]

    allocations = [
        {
            "accountCode": item["accountCode"],
            "accountName": item["accountName"],
            "amount": money_text(item["amount"]),
        }
        for item in debit_allocations
    ]
    primary_available = available_by_code.get(primary_code, ZERO)
    if can_allocate and len(debit_allocations) == 1:
        remaining_after = max(primary_available - debit_allocations[0]["amount"], ZERO)
    elif can_allocate:
        remaining_after = max(available_total - abs_amount, ZERO)
    else:
        remaining_after = available_total

    reason = ""
    if not can_settle:
        if not has_primary_liability:
            reason = "no_primary_opening_liability"
        elif eligible:
            reason = "opening_balance_insufficient"
        else:
            reason = "outside_opening_period"
    can_settle_historical = bool(
        not can_settle and reason == "outside_opening_period" and can_allocate
    )

    return {
        "eligible": eligible,
        "canSettle": can_settle,
        "canSettleHistorical": can_settle_historical,
        "reason": reason,
        "bookStartDate": start_date.isoformat(),
        "accountCode": primary_code,
        "accountName": primary_name,
        "availableOpeningCredit": money_text(available_total),
        "primaryAvailableCredit": money_text(primary_available),
        "remainingOpeningCredit": money_text(remaining_after),
        "requiredAmount": money_text(abs_amount),
        "allocations": allocations,
        "debitAllocations": debit_allocations,
    }


def _payroll_kind_label(kind: str) -> str:
    if kind == "tax":
        return "个税"
    if kind == "salary":
        return "工资"
    return "社保公积金"


_TAX_AMBIGUITY_CATEGORIES = {"税费缴纳", "罚款支出", "税收滞纳金", "所得税费用"}
_REGULAR_TAX_PAYABLE_CODES = (
    "2221026",  # 应交增值税（小规模纳税人专用）
    "2221008",  # 应交城市维护建设税
    "2221013",  # 教育费附加
    "2221014",  # 地方教育费附加
    "2221006",  # 应交所得税
    "2221017",  # 印花税
)


async def _opening_regular_tax_credit(
    session: AsyncSession,
    company_id: str,
    fiscal_year: int,
) -> Decimal:
    """汇总一般税费期初净贷方余额，供实时缴税流水交叉排除（避免把真实税款误判为社保/个税）。"""
    from services.opening_balance_service import get_opening_balances

    opening_items = await get_opening_balances(company_id, fiscal_year, session=session)
    total = ZERO
    for item in opening_items:
        code = str(item.get("account_code") or "")
        if code in _REGULAR_TAX_PAYABLE_CODES:
            net_credit = max(
                money(item.get("credit_balance") or ZERO) - money(item.get("debit_balance") or ZERO),
                ZERO,
            )
            total = money(total + net_credit)
    return total


def _build_opening_payroll_settlement(
    kind: str,
    opening_ctx: Optional[Dict[str, Any]],
    stmt_meta: Dict[str, Any],
) -> tuple[Dict[str, Any], str, bool]:
    """构造工资/社保/个税在无匹配工资表时的期初冲销或工资模块引导上下文。"""
    if opening_ctx and opening_ctx.get("canSettle"):
        pub = _public_opening_payroll_ctx(opening_ctx) or {}
        settlement = {
            "mode": "opening_balance",
            "kind": kind,
            **pub,
        }
        allocs = opening_ctx.get("allocations") or []
        if len(allocs) > 1:
            parts = " + ".join(
                f"「{a['accountCode']} {a['accountName']}」¥{a['amount']}"
                for a in allocs
            )
            reason = (
                f"建账启用日（{opening_ctx['bookStartDate']}）前遗留应付，"
                f"将合并冲销期初贷方余额：{parts}，不重复计入本月费用"
            )
        elif opening_ctx.get("remainingOpeningCredit") != "0.00":
            avail_str = opening_ctx.get("primaryAvailableCredit") or opening_ctx["availableOpeningCredit"]
            rem_str = opening_ctx["remainingOpeningCredit"]
            suffix = (
                f"（当前可用 ¥{avail_str}，冲销后剩余 ¥{rem_str} 可用于后续冲抵未单独拆分的个人代扣社保/公积金）"
                if kind == "salary"
                else f"（当前可用 ¥{avail_str}，冲销后剩余 ¥{rem_str}）"
            )
            reason = (
                f"建账启用日（{opening_ctx['bookStartDate']}）前遗留应付，"
                f"将冲销「{opening_ctx['accountCode']} {opening_ctx['accountName']}」期初贷方余额 "
                f"¥{opening_ctx['requiredAmount']}{suffix}，不重复计入本月费用"
            )
        else:
            reason = (
                f"建账启用日（{opening_ctx['bookStartDate']}）前遗留应付，"
                f"将直接冲销「{opening_ctx['accountCode']} {opening_ctx['accountName']}」期初贷方余额 "
                f"¥{opening_ctx['requiredAmount']}（冲销后该科目期初余额清零），不重复计入本月费用"
            )
        return settlement, reason, False

    if opening_ctx and opening_ctx.get("eligible"):
        pub = _public_opening_payroll_ctx(opening_ctx) or {}
        settlement = {
            "mode": "opening_balance_missing",
            "kind": kind,
            **pub,
        }
        reason = (
            f"开账首月发放前期{_payroll_kind_label(kind)}需冲销"
            f"「{opening_ctx['accountCode']} {opening_ctx['accountName']}」期初贷方余额，"
            f"当前可用 ¥{opening_ctx['availableOpeningCredit']}（需 ¥{opening_ctx['requiredAmount']}），请先到「期初设置」补录"
        )
        return settlement, reason, True

    suggested_month = _extract_payroll_month_hint(
        str(stmt_meta.get("description") or ""),
        str(stmt_meta.get("date") or ""),
    )
    settlement = {
        "mode": "salary_module_required",
        "kind": kind,
        "suggestedMonth": suggested_month,
    }
    target_label = _payroll_kind_label(kind)
    reason = (
        f"未找到金额完全匹配的已计提{target_label}记录，请前往工资模块核对或计提后再核销（若非{target_label}支出请点「改分类」）"
    )
    return settlement, reason, True


async def _enrich_payroll_settlement_suggestions(
    company_id: str,
    suggestions: List[Dict[str, Any]],
) -> None:
    """为工资/社保/个税类流水建议补充原地核销或期初冲销上下文，消除「点了必报 409」的死按钮。"""
    payroll_items: list[tuple[Dict[str, Any], str]] = []
    tax_ambiguity_items: list[Dict[str, Any]] = []
    for sug in suggestions:
        if sug.get("type") not in ("new", "difference"):
            continue
        stmt_meta = sug.get("statement") or {}
        if safe_money(stmt_meta.get("amount")) >= ZERO:
            continue
        entry_meta = sug.get("suggestedEntry") or {}
        desc = str(stmt_meta.get("description") or "")
        cat = str(entry_meta.get("category") or "").strip()
        if _looks_like_payroll_tax(entry_meta):
            payroll_items.append((sug, "tax"))
        elif _looks_like_payroll_liability(entry_meta, desc):
            payroll_items.append((sug, "liability"))
        elif _looks_like_salary_payment(entry_meta, desc):
            payroll_items.append((sug, "salary"))
        elif cat in _TAX_AMBIGUITY_CATEGORIES:
            # 税务通道/税费多义组扣款（社保费自 2020 年起由税务代收，摘要与增值税缴款同形）：
            # 1) 金额命中已计提工资表应缴额时直接纠偏为工资模块核销；
            # 2) 未命中时预评估期初应付余额附在 payrollLiabilitySettlement / payrollTaxSettlement，
            #    不改默认分类，供用户在前端点选「社保公积金 / 个税代缴」后一键冲销期初或引导补录。
            tax_ambiguity_items.append(sug)

    if not payroll_items and not tax_ambiguity_items:
        return

    import services.salary_service as salary_service

    salary_res = await salary_service.list_salary_payment_suggestions(company_id)
    liability_res = await salary_service.list_payroll_liability_payment_suggestions(company_id)
    salary_by_stmt: Dict[str, Dict[str, Any]] = {}
    for item in (salary_res.get("suggestions") or []):
        sids = [str(x) for x in (item.get("statementIds") or []) if x]
        primary_sid = str((item.get("statement") or {}).get("id") or "")
        if primary_sid and primary_sid not in sids:
            sids.append(primary_sid)
        for sid in sids:
            salary_by_stmt[sid] = item
    liability_by_stmt = {
        str((item.get("statement") or {}).get("id") or ""): item
        for item in (liability_res.get("suggestions") or [])
    }

    need_opening_eval: list[tuple[Dict[str, Any], str]] = []
    for sug, kind in payroll_items:
        stmt_id = str(sug.get("statementId") or "")
        stmt_meta = sug.get("statement") or {}
        entry_meta = sug.setdefault("suggestedEntry", {})
        hit = salary_by_stmt.get(stmt_id) if kind == "salary" else liability_by_stmt.get(stmt_id)
        if hit and kind in ("tax", "liability"):
            hit_kind = str(hit.get("kind") or "")
            if (kind == "tax") != (hit_kind == "tax"):
                hit = None
        if hit:
            if kind == "salary":
                emp_name = str(hit.get("employeeName") or "").strip()
                rec_id = hit.get("recordId")
                stmt_ids = [str(x) for x in (hit.get("statementIds") or []) if x]
                is_combo = len(stmt_ids) > 1
                settlement = {
                    "mode": "salary_sheet",
                    "kind": "salary",
                    "month": hit.get("month") or "",
                    "label": (
                        f"工资发放（{emp_name}，合并 {len(stmt_ids)} 笔）"
                        if emp_name and is_combo
                        else (f"工资发放（{emp_name}）" if emp_name else "工资发放")
                    ),
                    "amount": hit.get("netSalary") or "",
                    **(
                        {"recordId": str(rec_id), "employeeName": emp_name, "scope": "employee"}
                        if rec_id
                        else {"scope": "sheet"}
                    ),
                    **({"statementIds": stmt_ids} if is_combo else {}),
                }
                if is_combo and hit.get("reason"):
                    reason = str(hit["reason"])
                elif emp_name:
                    reason = (
                        f"已匹配 {settlement['month']} 工资表「{emp_name}」实发金额 ¥{settlement['amount']}，点击即可核销并生成发放凭证"
                    )
                else:
                    reason = (
                        f"已匹配 {settlement['month']} 工资表实发金额 ¥{settlement['amount']}，点击即可核销并生成发放凭证"
                    )
            else:
                settlement = {
                    "mode": "salary_sheet",
                    "kind": hit.get("kind") or ("tax" if kind == "tax" else "social_security"),
                    "month": hit.get("month") or "",
                    "label": hit.get("label") or _payroll_kind_label(kind),
                    "amount": hit.get("amount") or "",
                }
                reason = f"已匹配 {settlement['month']} {settlement['label']}应付金额 ¥{settlement['amount']}，点击即可核销并生成付款凭证"
            sug["payrollSettlement"] = settlement
            sug["requiresReview"] = False
            matched_emp = sug.get("matchedEmployee")
            if matched_emp and not is_salary_payment_description(str(stmt_meta.get("description") or "")):
                reason = f"已识别对方「{_format_employee_tag(matched_emp)}」为花名册在职员工，本笔提成/薪酬归入工资发放；{reason}"
            sug["reason"] = reason
            entry_meta["reason"] = reason
            entry_meta["requiresSalarySettlement"] = True
        else:
            need_opening_eval.append((sug, kind))

    # 税务通道流水：金额命中已计提应缴额时，把候选从「税类多选」纠正为工资模块核销。
    # 顺序在工资类流水之后，互不重叠（_TAX_AMBIGUITY_CATEGORIES 不在 payroll 集合里）。
    pending_tax_items: list[Dict[str, Any]] = []
    for sug in tax_ambiguity_items:
        stmt_id = str(sug.get("statementId") or "")
        entry_meta = sug.setdefault("suggestedEntry", {})
        cat = str(entry_meta.get("category") or "").strip()
        hit = liability_by_stmt.get(stmt_id) if cat == "税费缴纳" else None
        if not hit:
            pending_tax_items.append(sug)
            continue
        hit_kind = str(hit.get("kind") or "")
        if hit_kind == "housing_fund":
            category, code = "社保公积金", "221105"
        elif hit_kind == "tax":
            category, code = "个税代缴", "2221012"
        else:
            category, code = "社保公积金", "221102"
        settlement = {
            "mode": "salary_sheet",
            "kind": hit_kind or "social_security",
            "month": hit.get("month") or "",
            "label": hit.get("label") or _payroll_kind_label("tax" if hit_kind == "tax" else "liability"),
            "amount": hit.get("amount") or "",
        }
        reason = (
            f"摘要走税务通道无法区分险种，但金额与 {settlement['month']} "
            f"{settlement['label']}应缴额 ¥{settlement['amount']} 精确一致，点击即可按工资表核销"
        )
        sug["payrollSettlement"] = settlement
        sug["requiresReview"] = False
        sug["reason"] = reason
        entry_meta.update({
            "category": category,
            "accountCode": code,
            "accountName": _OPENING_PAYROLL_ACCOUNT_NAMES[code],
            "requiresSalarySettlement": True,
            "reason": reason,
        })

    if not need_opening_eval and not pending_tax_items:
        return

    opening_results: Dict[str, Optional[Dict[str, Any]]] = {}
    tax_opening_results: Dict[str, tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], Decimal]] = {}
    regular_tax_by_year: Dict[int, Decimal] = {}
    try:
        from db.session import session_scope

        async with session_scope() as session:
            for sug, kind in need_opening_eval:
                stmt_id = str(sug.get("statementId") or "")
                stmt_meta = sug.get("statement") or {}
                stmt_proxy = {
                    "transaction_date": stmt_meta.get("date") or "",
                    "description": stmt_meta.get("description") or "",
                    "amount": stmt_meta.get("amount") or 0,
                }
                opening_results[stmt_id] = await _evaluate_opening_payroll_settlement(
                    session, company_id, stmt_proxy, kind
                )
            for sug in pending_tax_items:
                stmt_id = str(sug.get("statementId") or "")
                stmt_meta = sug.get("statement") or {}
                stmt_date_str = str(stmt_meta.get("date") or "")
                stmt_proxy = {
                    "transaction_date": stmt_date_str,
                    "description": stmt_meta.get("description") or "",
                    "amount": stmt_meta.get("amount") or 0,
                }
                try:
                    fiscal_year = date.fromisoformat(stmt_date_str[:10]).year
                except ValueError:
                    fiscal_year = date.today().year
                if fiscal_year not in regular_tax_by_year:
                    regular_tax_by_year[fiscal_year] = await _opening_regular_tax_credit(
                        session, company_id, fiscal_year
                    )
                liab_ctx = await _evaluate_opening_payroll_settlement(
                    session, company_id, stmt_proxy, "liability"
                )
                tax_ctx = await _evaluate_opening_payroll_settlement(
                    session, company_id, stmt_proxy, "tax"
                )
                tax_opening_results[stmt_id] = (liab_ctx, tax_ctx, regular_tax_by_year[fiscal_year])
    except Exception:
        logger.warning("评估期初应付工资可用余额失败，回落到工资表引导 company=%s", company_id, exc_info=True)

    diag_inputs: list[Dict[str, Any]] = []
    built_opening: list[tuple[Dict[str, Any], str, Optional[Dict[str, Any]], Dict[str, Any], str, bool]] = []
    for sug, kind in need_opening_eval:
        stmt_id = str(sug.get("statementId") or "")
        stmt_meta = sug.get("statement") or {}
        opening_ctx = opening_results.get(stmt_id)
        settlement, reason, requires_review = _build_opening_payroll_settlement(
            kind, opening_ctx, stmt_meta
        )
        if settlement.get("mode") == "salary_module_required":
            if opening_ctx and opening_ctx.get("canSettleHistorical"):
                settlement["historicalOpening"] = {
                    "canSettle": True,
                    "accountCode": opening_ctx["accountCode"],
                    "accountName": opening_ctx["accountName"],
                    "availableCredit": opening_ctx["availableOpeningCredit"],
                    "bookStartDate": opening_ctx["bookStartDate"],
                }
            if kind == "salary":
                stmt_date_str = str(stmt_meta.get("date") or "")
                stmt_month = stmt_date_str[:7]
                target_month = str(settlement.get("suggestedMonth") or stmt_month)
                matched_emp = sug.get("matchedEmployee")
                emp_name = (
                    str(matched_emp.get("name") or "").strip()
                    if isinstance(matched_emp, dict)
                    else extract_statement_counterparty(str(stmt_meta.get("description") or ""))
                )
                diag_inputs.append({
                    "statementId": stmt_id,
                    "targetMonth": target_month,
                    "statementMonth": stmt_month or target_month,
                    "employeeName": emp_name,
                    "amount": stmt_meta.get("amount") or 0,
                })
        built_opening.append((sug, kind, opening_ctx, settlement, reason, requires_review))

    diag_map: Dict[str, Dict[str, Any]] = {}
    if diag_inputs:
        try:
            diag_map = await salary_service.diagnose_unmatched_salary_statements(company_id, diag_inputs)
        except Exception:
            logger.warning("批量诊断未匹配工资流水失败 company=%s", company_id, exc_info=True)

    for sug, kind, opening_ctx, settlement, reason, requires_review in built_opening:
        stmt_id = str(sug.get("statementId") or "")
        stmt_meta = sug.get("statement") or {}
        entry_meta = sug.setdefault("suggestedEntry", {})
        diag = diag_map.get(stmt_id)
        if diag:
            settlement["diagnosis"] = diag
            if diag.get("recommendedMonth"):
                settlement["suggestedMonth"] = diag["recommendedMonth"]
            reason = str(diag.get("summary") or reason)
            hist = settlement.get("historicalOpening")
            if isinstance(hist, dict) and hist.get("canSettle"):
                reason = (
                    f"{reason}（若本笔确属建账前遗留应付，期初「{hist['accountCode']}」尚余 ¥{hist['availableCredit']} 可冲销）"
                )
        elif isinstance(settlement.get("historicalOpening"), dict) and settlement["historicalOpening"].get("canSettle"):
            hist = settlement["historicalOpening"]
            reason = (
                f"{reason}；若本笔确属建账前遗留应付，期初「{hist['accountCode']}」尚余 ¥{hist['availableCredit']} 可冲销"
            )
        sug["payrollSettlement"] = settlement
        sug["requiresReview"] = requires_review
        matched_emp = sug.get("matchedEmployee")
        if matched_emp and not is_salary_payment_description(str(stmt_meta.get("description") or "")):
            reason = f"已识别对方「{_format_employee_tag(matched_emp)}」为花名册在职员工，本笔提成/薪酬归入工资发放；{reason}"
        sug["reason"] = reason
        entry_meta["reason"] = reason
        entry_meta["requiresSalarySettlement"] = True
        if opening_ctx and (opening_ctx.get("canSettle") or opening_ctx.get("eligible")):
            entry_meta["accountCode"] = opening_ctx["accountCode"]
            entry_meta["accountName"] = opening_ctx["accountName"]

    for sug in pending_tax_items:
        stmt_id = str(sug.get("statementId") or "")
        stmt_meta = sug.get("statement") or {}
        entry_meta = sug.setdefault("suggestedEntry", {})
        liab_ctx, tax_ctx, regular_tax_credit = tax_opening_results.get(stmt_id, (None, None, ZERO))
        liab_settlement, liab_reason, _ = _build_opening_payroll_settlement(
            "liability", liab_ctx, stmt_meta
        )
        tax_settlement, tax_reason, _ = _build_opening_payroll_settlement(
            "tax", tax_ctx, stmt_meta
        )
        sug["payrollLiabilitySettlement"] = {**liab_settlement, "reason": liab_reason}
        sug["payrollTaxSettlement"] = {**tax_settlement, "reason": tax_reason}

        if str(entry_meta.get("category") or "").strip() != "税费缴纳":
            continue
        abs_amount = abs(money(stmt_meta.get("amount") or ZERO))
        has_social_opening = bool(
            liab_ctx
            and liab_ctx.get("canSettle")
            and any(a.get("accountCode") == "221102" for a in (liab_ctx.get("allocations") or []))
        )
        has_iit_opening = bool(tax_ctx and tax_ctx.get("canSettle"))
        if has_social_opening and not has_iit_opening and regular_tax_credit < abs_amount:
            reason = (
                f"账面应交税费期初余额 ¥{money_text(regular_tax_credit)} 不足以覆盖本笔 ¥{money_text(abs_amount)}，"
                f"而期初「221102 应付职工薪酬-单位社保」挂账充足，已自动识别为建账前社保结清（{liab_reason}）"
            )
            sug["payrollSettlement"] = liab_settlement
            sug["requiresReview"] = False
            sug["reason"] = reason
            entry_meta.update({
                "category": "社保公积金",
                "accountCode": liab_ctx["accountCode"],
                "accountName": liab_ctx["accountName"],
                "requiresSalarySettlement": True,
                "reason": reason,
            })
        elif (
            has_iit_opening
            and not has_social_opening
            and (
                regular_tax_credit < abs_amount
                or (
                    money(tax_ctx.get("availableOpeningCredit") or ZERO) == abs_amount
                    and regular_tax_credit != abs_amount
                )
            )
        ):
            reason = (
                f"账面应交税费期初余额 ¥{money_text(regular_tax_credit)} 与本笔 ¥{money_text(abs_amount)} 不匹配，"
                f"而期初「2221012 应交个人所得税」余额充足，已自动识别为建账前个税结清（{tax_reason}）"
            )
            sug["payrollSettlement"] = tax_settlement
            sug["requiresReview"] = False
            sug["reason"] = reason
            entry_meta.update({
                "category": "个税代缴",
                "accountCode": tax_ctx["accountCode"],
                "accountName": tax_ctx["accountName"],
                "requiresSalarySettlement": True,
                "reason": reason,
            })


def _person_name_key(value: Any) -> str:
    """往来人姓名归一：只去空白，不改字序——同名不同字的两个人不能合并。"""
    return re.sub(r"\s+", "", str(value or ""))


def _statement_period_cutoff(stmt_meta: Mapping[str, Any]) -> Optional[str]:
    """返回流水所属月份的月末日期（YYYY-MM-DD），用于截断未来月份的垫付余额。

    同月内允许先付款后补录垫付凭证，但跨到未来月份的垫付（如 11 月流水遇上 12 月垫付）
    不应混入当月可冲减余额。
    """
    import calendar as _calendar

    raw = str(stmt_meta.get("date") or stmt_meta.get("transaction_date") or "").strip()[:10]
    if len(raw) < 7:
        return None
    try:
        year, month = int(raw[:4]), int(raw[5:7])
        last_day = _calendar.monthrange(year, month)[1]
        return f"{year:04d}-{month:02d}-{last_day:02d}"
    except (ValueError, TypeError):
        return None


async def _person_payable_balances(
    company_id: str,
    *,
    as_of_date: Optional[str] = None,
) -> Dict[str, Dict[str, Any]]:
    """按往来人汇总 2241 其他应付款的可用贷方余额与来源。

    ``journal_entries`` 同时取 posted 与 reversed：被冲销原凭证的明细仍在，冲销凭证
    已经以反方向入账，两者相加才是当前真实余额。期初已入账的 2241 也天然包含在内，
    这正是「建账前已入账、建账后才付款」场景需要的证据。

    传入 ``as_of_date``（YYYY-MM-DD）时，只统计该日期及之前发生的凭证，避免补做历史
    月份对账时把未来月份的垫付算进当月欠款。

    老板不需要看明细账，但需要知道「这笔欠款是哪来的」：sources 给出构成余额的
    凭证（期初显示「建账时带入」），kind=opening 表示余额仍是未动过的建账带入数。
    """
    raw: Dict[str, Dict[str, Any]] = {}
    cutoff_date: Optional[date] = None
    if as_of_date:
        try:
            cutoff_date = date.fromisoformat(str(as_of_date).strip()[:10])
        except ValueError:
            cutoff_date = None
    try:
        from db.session import session_scope

        date_clause = "AND e.occurred_on <= :as_of_date " if cutoff_date is not None else ""
        params: Dict[str, Any] = {"company_id": company_id}
        if cutoff_date is not None:
            params["as_of_date"] = cutoff_date
        async with session_scope() as session:
            result = await session.execute(
                text(
                    "SELECT l.direction AS direction, l.amount AS amount, l.auxiliary AS auxiliary, "
                    "e.id AS entry_id, e.entry_type AS entry_type, e.voucher_no AS voucher_no, "
                    "e.occurred_on AS occurred_on, e.summary AS summary "
                    "FROM journal_lines l "
                    "JOIN journal_entries e ON e.id = l.journal_entry_id "
                    "WHERE e.company_id = :company_id "
                    "AND e.status IN ('posted', 'reversed') "
                    f"{date_clause}"
                    "AND l.account_code LIKE '2241%'"
                ),
                params,
            )
            rows = result.fetchall()
    except Exception:
        logger.warning("汇总个人其他应付款余额失败 company=%s", company_id, exc_info=True)
        return {}

    for row in rows:
        auxiliary = row.auxiliary
        if isinstance(auxiliary, str):
            try:
                auxiliary = json.loads(auxiliary) if auxiliary else {}
            except (TypeError, ValueError):
                auxiliary = {}
        if not isinstance(auxiliary, dict):
            continue
        name = str(auxiliary.get("partner_name") or auxiliary.get("employee_name") or "").strip()
        key = _person_name_key(name)
        if not key:
            continue
        amount = money(row.amount or ZERO)
        is_credit = str(row.direction or "").lower() == "credit"
        entry = raw.setdefault(key, {
            "name": name,
            "credit": ZERO,
            "debit": ZERO,
            "opening_credit": ZERO,
            "sources": {},
        })
        if is_credit:
            entry["credit"] = money(entry["credit"] + amount)
            if str(row.entry_type or "") == "opening":
                entry["opening_credit"] = money(entry["opening_credit"] + amount)
            source = entry["sources"].setdefault(
                str(row.entry_id),
                {
                    "entryId": str(row.entry_id),
                    "voucherRef": str(row.voucher_no or row.entry_id or ""),
                    "date": row.occurred_on.isoformat() if hasattr(row.occurred_on, "isoformat") else str(row.occurred_on or ""),
                    "entryType": str(row.entry_type or ""),
                    "amount": ZERO,
                },
            )
            source["amount"] = money(source["amount"] + amount)
        else:
            entry["debit"] = money(entry["debit"] + amount)

    balances: Dict[str, Dict[str, Any]] = {}
    for key, entry in raw.items():
        available = money(entry["credit"] - entry["debit"])
        opening_kind = (
            entry["opening_credit"] > ZERO
            and entry["debit"] == ZERO
            and money(entry["credit"]) == money(entry["opening_credit"])
        )
        positive_sources = [s for s in entry["sources"].values() if s["amount"] > ZERO]
        positive_sources.sort(key=lambda s: s["date"], reverse=True)
        if opening_kind:
            positive_sources.sort(key=lambda s: s["entryType"] != "opening")
        sources = [
            {**source, "label": "建账时带入" if source["entryType"] == "opening" else "账上垫付"}
            for source in positive_sources[:3]
        ]
        balances[key] = {
            "name": entry["name"],
            "available": available,
            "kind": "opening" if opening_kind else "booked",
            "sources": sources,
        }
    return balances


_ADVANCE_PAYABLE_CATEGORIES = {
    "员工报销",
    "员工垫付报销",
    "股东垫付报销",
    "其他应收款",
    "其他应付款",
    "往来款",
}
_ADVANCE_PAYABLE_DESC_RE = re.compile(r"报销|垫付")


def _match_payable_person(description: str, balances: Dict[str, Dict[str, Any]]) -> str:
    """从摘要里认出已有垫付余额的人：优先「对方:」字段，其次按姓名包含匹配。"""
    counterparty = _person_name_key(extract_statement_counterparty(description))
    if counterparty:
        # 摘要明确写了对方：只认精确同名，绝不再拿姓名去猜——「杭州杨云飞科技」
        # 不能因为包含「杨云飞」就冲减到个人应付。
        return counterparty if counterparty in balances else ""
    text_key = _person_name_key(description)
    hits = [key for key in balances if len(key) >= 2 and key in text_key]
    if not hits:
        return ""
    # 姓名互为子串时取最长（「杨云飞」优先于「云飞」）；仍并列则放弃，宁可不出建议。
    hits.sort(key=len, reverse=True)
    if len(hits) > 1 and len(hits[0]) == len(hits[1]):
        return ""
    return hits[0]


async def _boss_person_name(company_id: str) -> str:
    """经营者（老板）姓名：股东档案 is_controller → 员工档案 is_owner fallback。

    与 auxiliary_service._boss_display_name 的「股东」兜底不同：建议层拿不到
    真实姓名必须保持沉默——没有实据不能把付款对手方硬认成老板。
    """
    try:
        from db.session import session_scope
        from services.auxiliary_service import get_boss_person_name as get_employee_boss_name
        from services.shareholder_service import get_boss_person_name as get_shareholder_boss_name

        async with session_scope() as session:
            name = await get_shareholder_boss_name(session, company_id)
        if not name:
            async with session_scope() as session:
                name = await get_employee_boss_name(session, company_id)
    except Exception:
        logger.warning("解析老板姓名失败 company=%s", company_id, exc_info=True)
        return ""
    return str(name or "").strip()


async def _enrich_advance_payable_suggestions(
    company_id: str,
    suggestions: List[Dict[str, Any]],
) -> None:
    """垫付报销流水：账上已有本人 2241 余额时，把建议从「记其他应收款」纠正为冲减应付。

    只在有实据时改：摘要能认出往来人、该人 2241 贷方余额为正且足以覆盖本笔付款、金额
    不超过余额。没有余额证据的报销仍走原建议，交给用户确认——不能凭「报销」二字就把
    一笔新费用直接冲成负债。

    触发门有两条：①摘要含报销/垫付关键词或建议分类已是往来类；②付款对手方是
    业主（老板，员工档案 is_owner=1）——「公户还老板垫付款」的摘要往往只写
    「吃饭/转账」，没有实据（老板身份 + 名下 2241 余额）时不触发。
    """
    candidates: list[tuple[Dict[str, Any], str]] = []
    boss_key = ""
    boss_resolved = False
    for sug in suggestions:
        if sug.get("type") not in ("new", "difference") or sug.get("payrollSettlement"):
            continue
        stmt_meta = sug.get("statement") or {}
        amount = safe_money(stmt_meta.get("amount"))
        if amount >= ZERO:
            continue
        desc = str(stmt_meta.get("description") or "")
        category = str((sug.get("suggestedEntry") or {}).get("category") or "").strip()
        if category not in _ADVANCE_PAYABLE_CATEGORIES and not _ADVANCE_PAYABLE_DESC_RE.search(desc):
            # 关键词门没过才需要老板身份救一把：对手方精确等于老板姓名（且名下
            # 有余额，下方统一校验）时也视为还垫付款候选。老板姓名按需解析一次。
            if not boss_resolved:
                boss_key = _person_name_key(await _boss_person_name(company_id))
                boss_resolved = True
            counterparty_key = _person_name_key(extract_statement_counterparty(desc))
            if not (boss_key and counterparty_key and counterparty_key == boss_key):
                continue
        candidates.append((sug, desc))

    if not candidates:
        return

    balances_by_cutoff: Dict[Optional[str], Dict[str, Dict[str, Any]]] = {}
    if not boss_resolved:
        boss_key = _person_name_key(await _boss_person_name(company_id))
        boss_resolved = True

    for sug, desc in candidates:
        cutoff = _statement_period_cutoff(sug.get("statement") or {})
        if cutoff not in balances_by_cutoff:
            balances_by_cutoff[cutoff] = await _person_payable_balances(
                company_id, as_of_date=cutoff
            )
        balances = balances_by_cutoff[cutoff]
        if not balances:
            continue
        person_key = _match_payable_person(desc, balances)
        if not person_key:
            continue
        hit = balances[person_key]
        available = money(hit["available"])
        amount = abs(safe_money((sug.get("statement") or {}).get("amount")))
        # 余额只够覆盖部分付款时不自动改分类：多出的部分会被记成负债借方，需要用户决定。
        if amount <= ZERO or amount > available:
            continue

        person = str(hit["name"] or "").strip()
        is_boss = bool(boss_key) and _person_name_key(person) == boss_key
        entry_meta = sug.setdefault("suggestedEntry", {})
        # 「不是还旧账，是这次新支出」要按 AI 原建议落费用：先留底再改分类。
        original = {
            "direction": entry_meta.get("direction"),
            "category": entry_meta.get("category"),
            "accountCode": entry_meta.get("accountCode"),
            "accountName": entry_meta.get("accountName"),
            "title": entry_meta.get("title"),
        }
        # 已是股东/员工垫付分类就保留原标签（同一 2241 科目，别把股东改叫员工）；
        # 其他分类按往来人身份纠正：对手方是业主（老板）→ 股东垫付报销，
        # 否则统一为员工垫付报销。
        category = str(entry_meta.get("category") or "").strip()
        if category not in ("员工垫付报销", "股东垫付报销"):
            category = "股东垫付报销" if is_boss else "员工垫付报销"
        entry_meta.update({
            "direction": "owner_transfer",
            "category": category,
            "accountCode": "2241",
            "accountName": "其他应付款",
            "counterparty": person,
        })
        identity = "业主（老板）" if is_boss else "往来人"
        reason = (
            f"「{person}」是{identity}，其他应付款已有垫付余额 ¥{money_text(available)}，"
            f"本笔付款建议按「{category}」冲减「2241 其他应付款-{person}」而非重复计入费用"
        )
        entry_meta["reason"] = reason
        sug["advancePayable"] = {
            "counterparty": person,
            "accountCode": "2241",
            "accountName": "其他应付款",
            "available": money_text(available),
            "kind": hit.get("kind") or "booked",
            "sources": hit.get("sources") or [],
            "original": original,
        }
        sug["reason"] = reason
        sug["rule"] = "advance_payable"
        # 改的是入账科目（资产→负债），必须逐笔确认，且不能沉淀成自动规则。
        sug["confidence"] = max(float(sug.get("confidence") or 0), 0.85)
        sug["requiresReview"] = True
        hit["available"] = money(available - amount)


def _extract_entry_counterparty_name(entry: Dict[str, Any]) -> str:
    direction = str(entry.get("direction") or "expense")
    if direction == "income":
        raw = str(entry.get("buyer_name") or entry.get("buyerName") or entry.get("merchant") or "").strip()
    else:
        raw = str(entry.get("merchant") or entry.get("sellerName") or "").strip()
    if raw:
        return raw
    title = str(entry.get("title") or "").strip()
    if title.startswith("发票-"):
        return title[3:].strip()
    return ""


async def _entries_with_partner_offset_balance(
    company_id: str,
    entries: List[Dict[str, Any]],
) -> set[str]:
    """找出已有同客商足额预收/预付（或期初负往来）挂账的发票 entry_id，防止无关客商纯金额巧合抢占。"""
    invoice_entries = [
        e for e in entries
        if str(e.get("source") or "") == "invoice_import" and str(e.get("id") or "")
    ]
    if not invoice_entries:
        return set()
    try:
        from db.session import session_scope
        from services.account_mapper import ADVANCE_OFFSET_ACCOUNT_CODES, PREPAID_OFFSET_ACCOUNT_CODES
        from services.invoice_prior_payment_service import _norm_partner_name, _partner_core_name

        async with session_scope() as session:
            result = await session.execute(
                text(
                    "SELECT l.account_code AS account_code, l.direction AS direction, "
                    "l.amount AS amount, l.auxiliary AS auxiliary "
                    "FROM journal_lines l "
                    "JOIN journal_entries e ON e.id = l.journal_entry_id "
                    "WHERE e.company_id = :company_id "
                    "AND e.status IN ('posted', 'reversed') "
                    "AND ("
                    "l.account_code LIKE '2203%' OR l.account_code LIKE '1122%' "
                    "OR l.account_code LIKE '2241%' OR l.account_code LIKE '1123%' "
                    "OR l.account_code LIKE '122199%' OR l.account_code LIKE '2202%'"
                    ")"
                ),
                {"company_id": company_id},
            )
            rows = result.fetchall()
            partner_rows = (
                await session.execute(
                    text("SELECT id, name FROM partners WHERE company_id = :company_id"),
                    {"company_id": company_id},
                )
            ).fetchall()
            partner_name_by_id = {
                str(r.id): str(r.name or "").strip()
                for r in partner_rows
                if str(r.id or "").strip() and str(r.name or "").strip()
            }
    except Exception:
        # ponytail: legacy SQLite 测试夹具无权威分录表时安全降级为空集合
        return set()

    if not rows:
        return set()

    exact_buckets: Dict[str, Dict[str, Dict[str, Decimal]]] = {}
    core_buckets: Dict[str, Dict[str, Dict[str, Decimal]]] = {}

    def _add_delta(bucket_map: Dict[str, Dict[str, Dict[str, Decimal]]], key: str, code: str, credit_delta: Decimal) -> None:
        if not key:
            return
        acct_map = bucket_map.setdefault(key, {})
        pair = acct_map.setdefault(code, {"credit": ZERO, "debit": ZERO})
        if credit_delta >= ZERO:
            pair["credit"] = money(pair["credit"] + credit_delta)
        else:
            pair["debit"] = money(pair["debit"] + (-credit_delta))

    for row in rows:
        aux = row.auxiliary
        if isinstance(aux, str):
            try:
                aux = json.loads(aux) if aux else {}
            except (TypeError, ValueError):
                aux = {}
        if not isinstance(aux, dict):
            continue
        pname = str(aux.get("partner_name") or partner_name_by_id.get(str(aux.get("partner_id") or "")) or "").strip()
        if not pname:
            continue
        code = str(row.account_code or "")
        amt = money(row.amount or ZERO)
        signed = amt if str(row.direction or "").lower() == "credit" else -amt
        _add_delta(exact_buckets, _norm_partner_name(pname), code, signed)
        core = _partner_core_name(pname)
        if len(core) >= 4:
            _add_delta(core_buckets, core, code, signed)

    covered: set[str] = set()
    for entry in invoice_entries:
        cp_name = _extract_entry_counterparty_name(entry)
        if not cp_name:
            continue
        norm_cp = _norm_partner_name(cp_name)
        core_cp = _partner_core_name(cp_name)
        acct_map = exact_buckets.get(norm_cp) or (core_buckets.get(core_cp) if len(core_cp) >= 4 else None)
        if not acct_map:
            continue
        need_amt = abs(safe_money(entry.get("amount")))
        if need_amt <= ZERO:
            continue
        is_income = str(entry.get("direction") or "expense") == "income"
        prefixes = ADVANCE_OFFSET_ACCOUNT_CODES if is_income else PREPAID_OFFSET_ACCOUNT_CODES
        for code, sums in acct_map.items():
            if not code.startswith(prefixes):
                continue
            net = money(sums["credit"] - sums["debit"]) if is_income else money(sums["debit"] - sums["credit"])
            if net >= need_amt - RECONCILIATION_AMOUNT_TOLERANCE:
                covered.add(str(entry["id"]))
                break
    return covered


_RECEIVABLE_SKIP_RULES = {
    "refund_pair",
    "micro_auth",
    "internal_transfer",
    "wechat_withdrawal",
    "alipay_withdrawal",
    "huilaimi_withdrawal",
    "platform_withdrawal",
    "interest_income",
}
_RECEIVABLE_SKIP_CATEGORIES = {
    "自有账户互转",
    "利息收入",
    "微信支付结算",
    "支付宝结算",
    "其他平台结算",
    "平台提现结算",
    "股东投入",
    "资本公积",
    "股东垫付",
    "往来退款",
    "收回客户欠款",
}


async def _customer_receivable_balances(
    company_id: str,
    *,
    matched_entry_ids: set[str] | None = None,
) -> tuple[Dict[str, Dict[str, Any]], Dict[str, List[Dict[str, Any]]]]:
    """按客商汇总 1122 应收账款余额（已过账期初/前期欠款 + 未核销销项发票草稿）。"""
    exact_map: Dict[str, Dict[str, Any]] = {}
    core_map: Dict[str, List[Dict[str, Any]]] = {}
    try:
        from db.session import session_scope
        from services.invoice_prior_payment_service import _norm_partner_name, _partner_core_name

        async with session_scope() as session:
            result = await session.execute(
                text(
                    "SELECT l.direction AS direction, l.amount AS amount, l.auxiliary AS auxiliary, "
                    "e.id AS entry_id, e.status AS status, e.entry_type AS entry_type, e.metadata AS metadata "
                    "FROM journal_lines l "
                    "JOIN journal_entries e ON e.id = l.journal_entry_id "
                    "WHERE e.company_id = :company_id "
                    "AND e.status IN ('posted', 'reversed', 'draft', 'pending_review') "
                    "AND l.account_code LIKE '1122%'"
                ),
                {"company_id": company_id},
            )
            rows = result.fetchall()
    except Exception:
        # ponytail: legacy SQLite 测试夹具无权威分录表时安全降级为空字典
        return {}, {}

    matched_set = matched_entry_ids or set()
    by_partner: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        aux = row.auxiliary
        if isinstance(aux, str):
            try:
                aux = json.loads(aux) if aux else {}
            except (TypeError, ValueError):
                aux = {}
        if not isinstance(aux, dict):
            aux = {}
        meta = row.metadata
        if isinstance(meta, str):
            try:
                meta = json.loads(meta) if meta else {}
            except (TypeError, ValueError):
                meta = {}
        if not isinstance(meta, dict):
            meta = {}
        pname = str(
            aux.get("partner_name")
            or meta.get("buyerName")
            or meta.get("buyer_name")
            or meta.get("counterparty")
            or ""
        ).strip()
        pid = str(aux.get("partner_id") or "").strip()
        norm_name = _norm_partner_name(pname)
        if not norm_name:
            continue
        amt = money(row.amount or ZERO)
        status = str(row.status or "")
        direction = str(row.direction or "").lower()
        bucket = by_partner.setdefault(
            norm_name,
            {
                "partnerId": pid,
                "partnerName": pname,
                "postedDebit": ZERO,
                "postedCredit": ZERO,
                "draftInvoiceTotal": ZERO,
                "hasOpening": False,
            },
        )
        if pid and not bucket["partnerId"]:
            bucket["partnerId"] = pid

        if status in ("posted", "reversed"):
            if direction == "debit":
                bucket["postedDebit"] = money(bucket["postedDebit"] + amt)
                if str(row.entry_type or "") == "opening":
                    bucket["hasOpening"] = True
            else:
                bucket["postedCredit"] = money(bucket["postedCredit"] + amt)
        elif direction == "debit" and str(row.entry_id) not in matched_set:
            if (
                str(meta.get("source") or "") == "invoice_import"
                and str(meta.get("direction") or "") == "income"
                and not (meta.get("is_archive_only") or meta.get("isArchiveOnly"))
                and str(meta.get("billingStatus") or "") != "reconciled"
                and str(meta.get("payer") or "company_account") in ("", "company_account")
            ):
                bucket["draftInvoiceTotal"] = money(bucket["draftInvoiceTotal"] + amt)

    for norm_name, b in by_partner.items():
        posted_bal = money(b["postedDebit"] - b["postedCredit"])
        draft_total = b["draftInvoiceTotal"]
        total = money(posted_bal + draft_total)
        item = {
            "partnerId": b["partnerId"],
            "partnerName": b["partnerName"],
            "postedBalance": posted_bal,
            "draftInvoiceTotal": draft_total,
            "totalReceivable": total,
            "hasOpening": b["hasOpening"],
        }
        exact_map[norm_name] = item
        core = _partner_core_name(b["partnerName"])
        if len(core) >= 4:
            core_map.setdefault(core, []).append(item)

    return exact_map, core_map


async def _enrich_customer_receivable_suggestions(
    company_id: str,
    suggestions: List[Dict[str, Any]],
    *,
    matched_entry_ids: set[str] | None = None,
) -> None:
    """收款流水（未精确配对发票）：若客户在 1122 有应收欠款，提示按「收回客户欠款」入账，防止重复记收入。"""
    candidates: list[tuple[Dict[str, Any], str]] = []
    for sug in suggestions:
        if sug.get("type") not in ("new", "difference") or sug.get("payrollSettlement") or sug.get("advancePayable"):
            continue
        rule = str(sug.get("rule") or "")
        if rule in _RECEIVABLE_SKIP_RULES or rule.endswith("_withdrawal"):
            continue
        category = str((sug.get("suggestedEntry") or {}).get("category") or "").strip()
        if category in _RECEIVABLE_SKIP_CATEGORIES:
            continue
        stmt_meta = sug.get("statement") or {}
        if safe_money(stmt_meta.get("amount")) <= ZERO:
            continue
        cp = extract_statement_counterparty(str(stmt_meta.get("description") or ""))
        if len(cp.strip()) < 2:
            continue
        candidates.append((sug, cp.strip()))

    if not candidates:
        return

    exact_map, core_map = await _customer_receivable_balances(
        company_id, matched_entry_ids=matched_entry_ids
    )
    if not exact_map and not core_map:
        return

    from services.invoice_prior_payment_service import _norm_partner_name, _partner_core_name

    for sug, cp in candidates:
        norm_cp = _norm_partner_name(cp)
        core_cp = _partner_core_name(cp)
        hit = exact_map.get(norm_cp)
        is_fuzzy = False
        if hit and hit["totalReceivable"] > ZERO:
            if len(core_cp) >= 4 and len(core_map.get(core_cp, [])) > 1:
                net_posted = money(sum((x["postedBalance"] for x in core_map[core_cp]), ZERO))
                net_draft = money(sum((x["draftInvoiceTotal"] for x in core_map[core_cp]), ZERO))
                if money(net_posted + net_draft) <= ZERO:
                    continue
        else:
            core_hits = core_map.get(core_cp, []) if len(core_cp) >= 4 else []
            if not core_hits:
                continue
            net_posted = money(sum((x["postedBalance"] for x in core_hits), ZERO))
            net_draft = money(sum((x["draftInvoiceTotal"] for x in core_hits), ZERO))
            net_total = money(net_posted + net_draft)
            if net_total <= ZERO:
                continue
            positive_ref = max(core_hits, key=lambda x: x["totalReceivable"])
            hit = {
                "partnerId": positive_ref["partnerId"],
                "partnerName": positive_ref["partnerName"],
                "postedBalance": net_posted,
                "draftInvoiceTotal": net_draft,
                "totalReceivable": net_total,
                "hasOpening": any(x["hasOpening"] for x in core_hits),
            }
            is_fuzzy = True

        if not hit or hit["totalReceivable"] <= ZERO:
            continue

        entry_meta = sug.setdefault("suggestedEntry", {})
        original = {
            "direction": entry_meta.get("direction"),
            "category": entry_meta.get("category"),
            "accountCode": entry_meta.get("accountCode"),
            "accountName": entry_meta.get("accountName"),
            "title": entry_meta.get("title"),
        }
        partner_name = hit["partnerName"]
        posted_bal = hit["postedBalance"]
        draft_total = hit["draftInvoiceTotal"]
        total_rec = hit["totalReceivable"]
        parts: list[str] = []
        if posted_bal < ZERO and draft_total > ZERO:
            detail_text = (
                f"待核销销项发票 ¥{money_text(draft_total)}"
                f"（抵扣前期预收 ¥{money_text(-posted_bal)} 后净应收 ¥{money_text(total_rec)}）"
            )
        else:
            if posted_bal > ZERO:
                parts.append(
                    f"{'期初/前期' if hit['hasOpening'] else '账上'}应收欠款 ¥{money_text(posted_bal)}"
                )
            if draft_total > ZERO:
                parts.append(f"待核销销项发票 ¥{money_text(draft_total)}")
            detail_text = "、".join(parts) if parts else f"应收余额 ¥{money_text(total_rec)}"
        reason = (
            f"客户「{partner_name}」账上尚有{detail_text}，"
            "本笔收款疑似收回欠款/部分回款，建议按「收回客户欠款」贷记 1122 应收账款，避免重复记收入"
        )
        entry_meta.update({
            "direction": "income",
            "category": "收回客户欠款",
            "accountCode": "1122",
            "accountName": "应收账款",
            "counterparty": partner_name,
            "reason": reason,
        })
        sug["receivableSettlement"] = {
            "counterparty": partner_name,
            "partnerId": hit["partnerId"],
            "accountCode": "1122",
            "accountName": "应收账款",
            "postedBalance": money_text(posted_bal),
            "draftInvoiceTotal": money_text(draft_total),
            "totalReceivable": money_text(total_rec),
            "hasOpening": hit["hasOpening"],
            "fuzzyPartnerMatch": is_fuzzy,
            "original": original,
        }
        sug["reason"] = reason
        sug["rule"] = "customer_receivable"
        sug["confidence"] = max(float(sug.get("confidence") or 0), 0.85)
        sug["requiresReview"] = True


async def _enrich_invoice_reimbursement_suggestions(
    company_id: str,
    suggestions: List[Dict[str, Any]],
) -> None:
    """当月发票（默认 company_account）遇上付给个人的报销/垫付流水时，引导两步入账。

    防止「收票挂账 + 公户报销个人」被规则匹配压成 1 笔直付凭证：
    1) 仅处理单笔 match、付款流出（amount < 0）、来源为 invoice_import 支出且
       payer 为空或 company_account 的建议；draft 与 posted 均给出（posted 带
       ``entryPosted`` 标记），仅已冲销凭证跳过；
    2) 结合流水对方与销方不一致、摘要含报销/垫付或对方命中在职员工，标出
       ``invoiceReimbursement`` 与 ``counterpartyMismatch``，并强制 ``requiresReview=True``。
    """
    from services.auxiliary_service import counterparty_partner_type

    candidates: list[tuple[Dict[str, Any], str, Dict[str, Any], Dict[str, Any]]] = []
    for sug in suggestions:
        if sug.get("type") != "match":
            continue
        raw_ids = sug.get("matchedEntryIds") or [sug.get("matchedEntryId")]
        ids = [str(item).strip() for item in raw_ids if str(item or "").strip()]
        if len(ids) != 1:
            continue
        stmt_meta = sug.get("statement") or {}
        if safe_money(stmt_meta.get("amount")) >= ZERO:
            continue
        entry = sug.get("matchedEntry") or {}
        if str(entry.get("source") or "") not in ("invoice_import", "receipt_import"):
            continue
        if str(entry.get("direction") or "expense") != "expense":
            continue
        payer = str(entry.get("payer") or "").strip()
        if payer not in ("", "company_account"):
            continue
        candidates.append((sug, ids[0], stmt_meta, entry))

    if not candidates:
        return

    entry_ids = list({eid for _, eid, _, _ in candidates})
    journal_statuses: dict[str, str] = {}
    emp_map: dict[str, bool] = {}

    try:
        from sqlalchemy import select
        from db.models import Employee, JournalEntry
        from db.session import session_scope

        async with session_scope() as session:
            j_rows = (
                await session.execute(
                    select(JournalEntry.id, JournalEntry.status).where(
                        JournalEntry.company_id == company_id,
                        JournalEntry.id.in_(entry_ids),
                    )
                )
            ).all()
            journal_statuses = {str(row[0]): str(row[1] or "") for row in j_rows}

            e_rows = (
                await session.execute(
                    select(Employee.name, Employee.is_owner).where(
                        Employee.company_id == company_id,
                        Employee.is_active == 1,
                    )
                )
            ).all()
            for emp_name, is_owner in e_rows:
                clean_name = str(emp_name or "").strip()
                if clean_name:
                    emp_map[clean_name] = bool(is_owner)
    except Exception:
        # SQLite legacy test fixtures may not have journal_entries/employees initialized.
        pass

    for sug, entry_id, stmt_meta, entry in candidates:
        desc = str(stmt_meta.get("description") or "")
        counterparty = extract_statement_counterparty(desc)
        seller_raw = str(entry.get("merchant") or entry_seller_name(entry) or "").strip()
        seller_clean = _affinity_clean(seller_raw)
        cp_clean = _affinity_clean(counterparty)

        if len(cp_clean) >= 2 and seller_clean:
            cp_differs_from_seller = (
                cp_clean != seller_clean
                and cp_clean not in seller_clean
                and seller_clean not in cp_clean
            )
        else:
            cp_differs_from_seller = bool(sug.get("counterpartyMismatch")) or not seller_affinity(desc, entry)

        if not cp_differs_from_seller:
            continue

        sug["counterpartyMismatch"] = True
        sug["requiresReview"] = True

        status = journal_statuses.get(entry_id, "")
        # 已冲销凭证是死凭证，不能再引导改垫付；draft 与 posted 都给两步建议——
        # posted 走的是去向确认（autoReverseRepost 红冲重记），不再是原地改 payer
        # 的确认路径，因此必须带 entryPosted 标记让前端分流。
        if status == "reversed":
            continue
        entry_posted = status == "posted"

        has_reim_kw = bool(_ADVANCE_PAYABLE_DESC_RE.search(desc))
        is_known_emp = bool(counterparty and counterparty in emp_map)
        is_person_cp = bool(counterparty and counterparty_partner_type(counterparty) == "person")

        if not (is_known_emp or (has_reim_kw and (not counterparty or is_person_cp))):
            continue

        if is_known_emp and not emp_map[counterparty]:
            suggested_payer = f"employee_personal:{counterparty}"
            payer_label = f"员工垫付（{counterparty}）"
        else:
            suggested_payer = "boss_personal"
            payer_label = "老板垫付"

        seller_label = seller_raw or str(entry.get("title") or "")
        reimbursement_payload = {
            "counterparty": counterparty,
            "sellerName": seller_label,
            "suggestedPayer": suggested_payer,
            "payerLabel": payer_label,
            "entryId": entry_id,
        }
        # 仅 posted 凭证带该标记：银行页据此隐藏「按垫付报销入账（两步）」直确认按钮
        # （原地改 payer 会被确认层 409），向导侧则照常引导去待确认单据改垫付去向。
        if entry_posted:
            reimbursement_payload["entryPosted"] = True
        sug["invoiceReimbursement"] = reimbursement_payload

        if entry_posted:
            sug["reason"] = (
                f"付款对象为「{counterparty or '个人'}」（报销/垫付），发票销方为「{seller_label}」，"
                f"该发票凭证已过账，建议到结账向导改按「{payer_label}」确认垫付去向（自动红冲重记）后两步入账"
            )
        else:
            sug["reason"] = (
                f"付款对象为「{counterparty or '个人'}」（报销/垫付），发票销方为「{seller_label}」，"
                f"建议按「{payer_label}」分两步入账（保留垫付发票并生成报销还款凭证）"
            )


_FALLBACK_INVOICE_CATEGORIES = ("", "其他支出", "管理费用-其他")


def _is_fallback_invoice_entry(entry: Dict[str, Any]) -> bool:
    """判断配对候选是否仍处于发票导入兜底科目，需由用户确认具体用途后再核销。"""
    if not isinstance(entry, dict):
        return False
    if str(entry.get("source") or "") not in ("invoice_import", "receipt_import"):
        return False
    if str(entry.get("direction") or "expense") != "expense":
        return False
    if str(entry.get("categorySource") or "").strip() == "fallback":
        return True
    return str(entry.get("category") or "").strip() in _FALLBACK_INVOICE_CATEGORIES


def _mark_fallback_category_matches(suggestions: List[Dict[str, Any]]) -> None:
    """拦截归入兜底科目的已配对发票，避免在结账对账中被静默批量核销。"""
    for sug in suggestions:
        if sug.get("type") != "match":
            continue
        matched_entries = sug.get("matchedEntries")
        if not isinstance(matched_entries, list) or not matched_entries:
            single = sug.get("matchedEntry")
            matched_entries = [single] if isinstance(single, dict) else []
        if any(_is_fallback_invoice_entry(entry) for entry in matched_entries):
            sug["fallbackCategory"] = True
            sug["requiresReview"] = True


async def _company_industry_prompt_block(company_id: str) -> str:
    """读取公司行业与成本归类口诀片段，用于注入银行流水分类提示词。"""
    if not str(company_id or "").strip():
        return ""
    try:
        from services.industry_template_service import get_company_classification_guide

        guide = await get_company_classification_guide(company_id)
    except Exception:
        return ""
    industry_name = str((guide or {}).get("industryName") or "").strip()
    industry_prompt = str((guide or {}).get("classificationPrompt") or "").strip()
    lines: list[str] = []
    if industry_name:
        lines.append(f"- 本公司所属行业：{industry_name}")
    if industry_prompt:
        lines.append(f"- 本行业成本归类口诀：{industry_prompt}")
    return ("\n" + "\n".join(lines)) if lines else ""


async def _load_active_employee_roster(company_id: str) -> Dict[str, Dict[str, Any]]:
    """读取本公司在职员工花名册（按归一化姓名索引），用于流水身份核验与薪酬识别。"""
    if not str(company_id or "").strip():
        return {}
    roster: Dict[str, Dict[str, Any]] = {}
    try:
        from db.models import Employee
        from db.session import session_scope

        async with session_scope() as session:
            rows = (
                await session.execute(
                    select(Employee.name, Employee.department, Employee.is_owner).where(
                        Employee.company_id == company_id,
                        Employee.is_active == 1,
                    )
                )
            ).all()
            for emp_name, dept, is_owner in rows:
                clean_name = str(emp_name or "").strip()
                key = _person_name_key(clean_name)
                if key:
                    roster[key] = {
                        "name": clean_name,
                        "department": str(dept or "").strip(),
                        "is_owner": bool(is_owner),
                    }
    except Exception:
        # SQLite legacy test fixtures may not have employees initialized.
        return {}
    return roster


def _employee_roster_prompt_block(
    stmt: Dict[str, Any], roster: Mapping[str, Dict[str, Any]]
) -> str:
    """将交易对方是否命中员工花名册作为事实上下文注入银行流水分类提示词。"""
    if not roster:
        return ""
    counterparty = extract_statement_counterparty(str(stmt.get("description") or ""))
    if not counterparty:
        return ""
    matched = roster.get(_person_name_key(counterparty))
    if matched:
        role_parts: list[str] = []
        if matched.get("is_owner"):
            role_parts.append("业主/老板")
        if matched.get("department"):
            role_parts.append(str(matched["department"]))
        role_suffix = f"（{' / '.join(role_parts)}）" if role_parts else ""
        if safe_money(stmt.get("amount")) < ZERO:
            return (
                f"\n- 对方身份核验：交易对方「{matched['name']}」为本公司员工花名册在职员工{role_suffix}；"
                "向在职员工发放的工资、提成、绩效、奖金、补贴/津贴等劳动报酬必须归入「工资发放」（221101），"
                "不得归入主营业务成本-人力或劳务费；若是费用报销或还垫付款则按报销/往来规则处理。"
            )
        return f"\n- 对方身份核验：交易对方「{matched['name']}」为本公司员工花名册在职员工{role_suffix}。"

    from services.auxiliary_service import counterparty_partner_type

    if counterparty_partner_type(counterparty) == "person":
        return (
            f"\n- 对方身份核验：交易对方「{counterparty}」不在本公司当前在职员工花名册中"
            f"（当前在职 {len(roster)} 人），如涉及提成/劳务报酬按外部人力成本或劳务费处理，"
            "并提醒取得劳务发票及代扣劳务报酬个税。"
        )
    return ""


def _describe_matched_entry_for_llm(entry: Dict[str, Any]) -> str:
    title = str(entry.get("title") or entry.get("remark") or "").strip()
    merchant = str(entry.get("merchant") or entry.get("payeeName") or entry.get("sellerName") or "").strip()
    item_name = str(entry.get("itemName") or entry.get("item_name") or "").strip()
    extras = [p for p in (merchant, item_name) if p and p not in title]
    if title and extras:
        return f"{title}（{' / '.join(extras)}）"
    return title or " / ".join(extras)


async def _enrich_fallback_match_sub_accounts(
    company_id: str,
    user_id: Optional[str],
    suggestions: List[Dict[str, Any]],
    *,
    industry_block: Optional[str] = None,
    stmt_cache_map: Optional[Dict[str, Dict[str, Any]]] = None,
    dirty_cache_ids: Optional[set[str]] = None,
    llm_sem: Optional[asyncio.Semaphore] = None,
) -> None:
    """为匹配到兜底科目发票的流水补充 suggestedSubAccount，使前端可直接展示「建议新建科目」。"""
    from services.bank_ai_prompts import BANK_CLASSIFY_PROMPT
    from services.llm import safe_chat_text_json

    targets = [
        sug for sug in suggestions
        if sug.get("type") == "match"
        and sug.get("fallbackCategory") is True
        and not sug.get("suggestedSubAccount")
    ]
    if not targets:
        return

    resolved_industry = (
        industry_block
        if industry_block is not None
        else await _company_industry_prompt_block(company_id)
    )

    async def _classify_one(sug: Dict[str, Any]) -> None:
        sid = str(sug.get("statementId") or "")
        stmt = sug.get("statement") or {}
        matched_entries = sug.get("matchedEntries")
        if not isinstance(matched_entries, list) or not matched_entries:
            single = sug.get("matchedEntry")
            matched_entries = [single] if isinstance(single, dict) else []
        entry_titles = "、".join(
            desc for e in matched_entries
            if (desc := _describe_matched_entry_for_llm(e))
        )
        sub_key = _ai_sub_account_cache_key(stmt, entry_titles, resolved_industry)
        cache = stmt_cache_map.setdefault(sid, {}) if (stmt_cache_map is not None and sid) else None
        if cache is not None and cache.get("subAccountKey") == sub_key and "subAccount" in cache:
            cached_sub = cache.get("subAccount")
            if isinstance(cached_sub, dict) and cached_sub:
                sug["suggestedSubAccount"] = dict(cached_sub)
            return

        classify_msg = (
            f"银行流水：\n- 日期：{stmt.get('date', '')}\n"
            f"- 摘要：{stmt.get('description', '')}\n"
            f"- 金额：{stmt.get('amount', '')}"
        )
        if entry_titles:
            classify_msg += f"\n- 匹配单据：{entry_titles}"
        if resolved_industry:
            classify_msg += resolved_industry
        sub_fallback: Dict[str, Any] = {}
        try:
            if llm_sem is not None:
                async with llm_sem:
                    raw = await asyncio.to_thread(
                        safe_chat_text_json,
                        BANK_CLASSIFY_PROMPT,
                        classify_msg,
                        fallback=sub_fallback,
                        max_retries=1,
                        retry_on_parse=True,
                        temperature=0,
                        scene="bank_statement",
                        user_id=user_id,
                        company_id=company_id,
                    )
            else:
                raw = await asyncio.to_thread(
                    safe_chat_text_json,
                    BANK_CLASSIFY_PROMPT,
                    classify_msg,
                    fallback=sub_fallback,
                    max_retries=1,
                    retry_on_parse=True,
                    temperature=0,
                    scene="bank_statement",
                    user_id=user_id,
                    company_id=company_id,
                )
            cleaned = _sanitize_suggested_sub_account(raw if isinstance(raw, dict) else {})
            sub_val = cleaned.get("suggestedSubAccount")
            if sub_val:
                sug["suggestedSubAccount"] = sub_val
            if cache is not None and raw is not sub_fallback and isinstance(raw, dict):
                cache["v"] = _AI_CACHE_VERSION
                cache["subAccountKey"] = sub_key
                cache["subAccount"] = dict(sub_val) if isinstance(sub_val, dict) else None
                if dirty_cache_ids is not None:
                    dirty_cache_ids.add(sid)
        except Exception:
            # ponytail: 仅增强提示，失败不阻塞对账主流程
            pass

    await asyncio.gather(*(_classify_one(sug) for sug in targets))


async def _handle_payroll_guard_in_confirm(
    *,
    kind: str,
    req: Any,
    session: Optional[AsyncSession],
    company_id: str,
    user_id: str,
    stmt: Any,
    entry_data: Dict[str, Any],
    salary_service: Any,
    respond: Any,
    sync_core: Any,
) -> Dict[str, Any]:
    """处理银行确认入口命中工资/社保流水：满足开账期初条件且显式请求时冲销期初负债，否则返回 409 指引。"""
    from services.accounting_core_service import assert_bank_reconciliable
    from services.entry_service import save_entry

    if kind == "tax":
        res = await salary_service.list_payroll_liability_payment_suggestions(company_id)
        code = "PAYROLL_TAX_REQUIRES_PAYROLL"
        default_msg = "识别为个税代缴，不能在银行页直接记费用。请到工资模块按流水确认缴纳，系统会生成应交个人所得税（2221012）核销凭证。"
        default_title = "个税缴纳（冲销期初）"
        category = "个税代缴"
    elif kind == "liability":
        res = await salary_service.list_payroll_liability_payment_suggestions(company_id)
        code = "PAYROLL_LIABILITY_REQUIRES_PAYROLL"
        default_msg = "识别为社保/公积金缴纳，不能在银行页直接记费用。请到工资模块按流水确认缴纳，系统会生成应付职工薪酬核销凭证。"
        default_title = "社保公积金缴纳（冲销期初）"
        category = "社保公积金"
    else:
        res = await salary_service.list_salary_payment_suggestions(company_id)
        code = "SALARY_REQUIRES_PAYROLL"
        default_msg = "识别为工资发放，不能在银行页直接记费用。请到工资模块先计提，再按流水确认发放，系统会生成应付职工薪酬核销凭证。"
        default_title = "工资发放（冲销期初）"
        category = "工资发放"

    matched_sheet_ids: set[str] = set()
    for item in (res.get("suggestions") or []):
        if kind == "tax" and str(item.get("kind") or "") != "tax":
            continue
        for sid in (item.get("statementIds") or []):
            if sid:
                matched_sheet_ids.add(str(sid))
        primary_sid = str((item.get("statement") or {}).get("id") or "")
        if primary_sid:
            matched_sheet_ids.add(primary_sid)
    matched_sheet_hit = str(req.statement_id) in matched_sheet_ids

    opening_ctx: Optional[Dict[str, Any]] = None
    if isinstance(session, AsyncSession):
        opening_ctx = await _evaluate_opening_payroll_settlement(
            session, company_id, dict(stmt), kind
        )

    allow_opening = bool(opening_ctx and opening_ctx.get("canSettle"))
    allow_historical_opening = bool(
        getattr(req, "confirmHistoricalOpeningPayroll", False)
        and opening_ctx
        and opening_ctx.get("canSettleHistorical")
    )
    if (
        bool(getattr(req, "settleOpeningPayroll", False))
        and not matched_sheet_hit
        and (allow_opening or allow_historical_opening)
    ):
        stmt_date = str(stmt["transaction_date"][:10])
        abs_amount = abs(money(stmt["amount"] or ZERO))
        entry_id = f"bank-{req.statement_id}"
        debit_allocations = opening_ctx["debitAllocations"]
        first_alloc = debit_allocations[0]
        alloc_summary = " + ".join(
            f"{a['accountCode']} ¥{money_text(a['amount'])}" for a in debit_allocations
        )
        if allow_historical_opening and not allow_opening:
            remark = (
                f"跨期冲销期初应付余额（{alloc_summary}，用户人工确认归属开账日 {opening_ctx['bookStartDate']} 前遗留）"
                if len(debit_allocations) > 1
                else f"跨期冲销期初应付余额（用户人工确认归属开账日 {opening_ctx['bookStartDate']} 前遗留）"
            )
        else:
            remark = (
                f"冲销期初应付余额（{alloc_summary}，开账日 {opening_ctx['bookStartDate']} 前遗留）"
                if len(debit_allocations) > 1
                else f"冲销期初应付余额（开账日 {opening_ctx['bookStartDate']} 前遗留）"
            )
        settled_entry = {
            **entry_data,
            "id": entry_id,
            "source": "opening_payroll_settlement",
            "sourceType": "opening_payroll_settlement",
            "direction": "expense",
            "category": category,
            "accountCode": first_alloc["accountCode"],
            "accountName": first_alloc["accountName"],
            "payer": "company_account",
            "billingStatus": "reconciled",
            "occurDate": stmt_date,
            "paymentDate": stmt_date,
            "amount": abs_amount,
            "title": str(entry_data.get("title") or "").strip() or default_title,
            "remark": remark,
            **({"bankAccountId": str(dict(stmt).get("bank_account_id") or "").strip()} if dict(stmt).get("bank_account_id") else {}),
            "voucherLines": {
                "debit": debit_allocations,
                "credit": [{"accountCode": "1002", "accountName": "银行存款", "amount": abs_amount}],
            },
        }
        await save_entry(
            settled_entry,
            user_id=user_id,
            company_id=company_id,
            trusted_voucher=True,
            allow_backfill=bool(req.allowBackfill),
            backfill_reason=req.backfillReason,
        )
        await assert_bank_reconciliable(session, company_id=company_id, entry_ids=[entry_id])

        conn = await get_conn()
        try:
            await conn.execute(
                "INSERT OR IGNORE INTO bank_statement_matches "
                "(statement_id, company_id, entry_id, previous_billing_status, previous_payment_date, created_at) "
                "VALUES (?, ?, ?, NULL, NULL, ?)",
                (req.statement_id, company_id, entry_id, datetime.now(timezone.utc).isoformat()),
            )
            await conn.execute(
                "UPDATE bank_statements SET matched_entry_id = ? WHERE id = ? AND company_id = ?",
                (entry_id, req.statement_id, company_id),
            )
            await conn.commit()
        finally:
            await conn.close()

        await log_action(
            company_id,
            user_id,
            "create",
            "entry",
            entry_id,
            {
                "source": "opening_payroll_settlement",
                "title": settled_entry["title"],
                "accountCode": first_alloc["accountCode"],
                "accountCodes": [a["accountCode"] for a in debit_allocations],
            },
        )
        await sync_core(stmt, [entry_id])
        return await respond({
            "status": "created",
            "entryId": entry_id,
            "settledOpeningPayroll": True,
        })

    message = default_msg
    if opening_ctx and opening_ctx.get("eligible") and not opening_ctx.get("canSettle"):
        kind_label = _payroll_kind_label(kind)
        message = (
            f"开账首月发放前期{kind_label}需冲销「{opening_ctx['accountCode']} {opening_ctx['accountName']}」期初贷方余额，"
            f"当前可用 ¥{opening_ctx['availableOpeningCredit']}（需 ¥{opening_ctx['requiredAmount']}）。"
            f"请先到「我的 → 期初设置」补录贷方期初余额。"
        )
    detail: Dict[str, Any] = {
        "code": code,
        "message": message,
        "suggestions": res.get("suggestions", []),
    }
    if opening_ctx is not None:
        detail["openingPayroll"] = _public_opening_payroll_ctx(opening_ctx)
    raise HTTPException(status_code=409, detail=detail)


async def _load_reim_payload_fallback(
    conn: Any, company_id: str, entry_id: str,
) -> Optional[Dict[str, Any]]:
    """读取 entries 表的 payload；若隔离测例中 save_entry 写入了 session_scope，则回退读取。"""
    cursor = await conn.execute(
        "SELECT payload FROM entries WHERE id = ? AND company_id = ?",
        (entry_id, company_id),
    )
    row = await cursor.fetchone()
    if row is not None:
        raw = row["payload"]
        parsed = json.loads(raw) if isinstance(raw, str) else raw
        return parsed if isinstance(parsed, dict) else None
    if not entry_id.startswith("reim-"):
        return None
    from db.models import JournalEntry
    from db.session import session_scope
    from services.accounting_core_service import serialize_journal

    async with session_scope() as session:
        journal = await session.get(JournalEntry, entry_id)
        if not journal or journal.company_id != company_id:
            return None
        return await serialize_journal(session, journal)


async def _delete_reim_entry_fallback(
    conn: Any, company_id: str, user_id: str, entry_id: str,
) -> None:
    """删除未过账的 reim-* 衍生条目（同步清理投影与 session_scope 草稿）。"""
    await conn.execute(
        "DELETE FROM entries WHERE id = ? AND company_id = ?",
        (entry_id, company_id),
    )
    from sqlalchemy import delete as sa_delete
    from db.models import JournalEntry, JournalLine, ReconciliationLink
    from db.session import session_scope
    from services.accounting_core_service import delete_draft

    async with session_scope() as session:
        journal = await session.get(JournalEntry, entry_id)
        if journal and journal.company_id == company_id and journal.status in {"draft", "pending_review"}:
            await session.execute(sa_delete(ReconciliationLink).where(
                ReconciliationLink.company_id == company_id,
                ReconciliationLink.journal_entry_id == entry_id,
            ))
            await delete_draft(
                session, entry_id, company_id=company_id, user_id=user_id, request_id=f"unmatch-{entry_id}",
            )
            await session.execute(sa_delete(JournalLine).where(JournalLine.journal_entry_id == entry_id))


async def _mark_entry_reconciled(
    conn: Any,
    *,
    company_id: str,
    entry_id: str,
    payload: Mapping[str, Any],
    payment_date: str | None = None,
) -> None:
    """标记银行已对账，同时保留原开票/单据结论，避免 reconciled 覆盖 has_receipt/has_invoice。"""
    params: list[Any] = []
    json_args = ["'$.billingStatus'", "'reconciled'"]
    doc_status = inferred_document_status(dict(payload))
    if doc_status:
        json_args.extend(["'$.invoiceTrackingStatus'", "?"])
        params.append(doc_status)
    if payment_date:
        json_args.extend(["'$.paymentDate'", "?"])
        params.append(payment_date)
    await conn.execute(
        f"UPDATE entries SET payload = json_set(payload, {', '.join(json_args)}) "
        "WHERE company_id = ? AND id = ?",
        (*params, company_id, entry_id),
    )


async def _restore_entry_status_sqlite(
    conn: Any,
    *,
    company_id: str,
    entry_id: str,
    payload: Any,
    previous_status: Optional[str],
    previous_payment_date: Optional[str],
) -> None:
    """回滚单笔条目的 billingStatus 与 paymentDate（保留 Postgres 方言兼容性）。"""
    current_status = payload.get("billingStatus") if isinstance(payload, dict) else None
    if previous_status is None and current_status != "reconciled":
        previous_status = current_status
    if previous_status is None and isinstance(payload, dict):
        if payload.get("source") == "receipt_import":
            previous_status = (
                "no_invoice"
                if str(payload.get("documentKind") or "") == "informal_receipt"
                else "has_receipt"
            )
        elif payload.get("source") == "invoice_import" or payload.get("invoiceNumber"):
            previous_status = "has_invoice"
    if previous_status:
        await conn.execute(
            "UPDATE entries SET payload = json_set(payload, '$.billingStatus', ?) "
            "WHERE id = ? AND company_id = ?",
            (previous_status, entry_id, company_id),
        )
    else:
        await conn.execute(
            "UPDATE entries SET payload = json_remove(payload, '$.billingStatus') "
            "WHERE id = ? AND company_id = ?",
            (entry_id, company_id),
        )
    if previous_payment_date:
        await conn.execute(
            "UPDATE entries SET payload = json_set(payload, '$.paymentDate', ?) "
            "WHERE id = ? AND company_id = ?",
            (previous_payment_date, entry_id, company_id),
        )
    else:
        await conn.execute(
            "UPDATE entries SET payload = json_remove(payload, '$.paymentDate') "
            "WHERE id = ? AND company_id = ?",
            (entry_id, company_id),
        )


async def confirm_suggestion_flow(
    *,
    req: Any,
    session: Optional[AsyncSession],
    company_id: str,
    user_id: str,
    request: Any = None,
    respond,
    sync_core,
) -> Dict[str, Any]:
    """确认 AI 建议的业务体（自 routers/bank.py 下沉）。

    生产路径（session 为 AsyncSession）走 bank_settlement_service 的权威事务；
    单测/legacy 夹具（session 非会话）走本函数内的 legacy 裸 SQL 路径。原样保留
    HTTPException 错误契约：前端按 detail.code 分流（EXISTING_WECHAT_ENTRIES /
    PAYROLL_LIABILITY_REQUIRES_PAYROLL / SALARY_REQUIRES_PAYROLL / EXISTING_ENTRY_MATCH）。

    注意：assert_bank_reconciliable 只在 AsyncSession 分支调用（单测路径跳过），
    测试捕获不了它的缺失——7bb56c5 下沉时漏了导入，真实 HTTP 路径每笔确认都在
    save_entry/对账回写之间炸 NameError，造成"已入账但流水未关联"的幽灵待配对。
    is_ambiguity_category（category_service）同理：只在勾选"记住此规则"分支调用，
    漏导入会让首次确认 500、第二次点击因已匹配而"看起来正常"。
    """
    from services.accounting_core_service import assert_bank_reconciliable
    from services.category_service import is_ambiguity_category
    from services.entry_service import save_entry

    from services.accounting_core_service import assert_bank_reconciliable

    if req.type == "match":
        await ensure_bank_schema()
        requested_raw = req.matched_entry_ids if req.matched_entry_ids else [req.matched_entry_id]
        requested_ids: List[str] = []
        for raw_id in requested_raw:
            entry_id = str(raw_id or "").strip()
            if entry_id and entry_id not in requested_ids:
                requested_ids.append(entry_id)
        if len([entry_id for entry_id in requested_ids
                if entry_id != f"bank-settlement-{req.statement_id}"]) > 500:
            raise HTTPException(status_code=400, detail="一次最多合并 500 笔账目记录")

        reim_payer = str(getattr(req, "reimbursementPayer", None) or "").strip()
        if reim_payer:
            valid_reim_payer = (
                reim_payer in {"boss_personal", "employee_personal", "shareholder_personal"}
                or (
                    reim_payer.startswith("employee_personal:")
                    and bool(reim_payer.split(":", 1)[1].strip())
                )
                or (
                    reim_payer.startswith("shareholder_personal:")
                    and bool(reim_payer.split(":", 1)[1].strip())
                )
            )
            if not valid_reim_payer:
                raise HTTPException(status_code=400, detail="无效的个人垫付人类型")
            if not requested_ids:
                raise HTTPException(status_code=400, detail="请先选择要按垫付报销核销的单据")

        if isinstance(session, AsyncSession):
            from sqlalchemy import select, text

            from db.models import JournalEntry, LegacyEntryProjection
            from db.session import session_scope
            from services.accounting_core_service import update_draft
            from services.bank_settlement_service import confirm_statement_match
            # 批量两次查询替代逐条 get_journal+serialize_journal（500 笔上限时原为
            # 千级串行查询）。判定所需的 payer 可能来自投影回填（与 serialize_journal
            # 同优先级：metadata 打底、投影覆盖），voucherLines 仅存于 metadata。
            personal = False
            payloads: Dict[str, Dict[str, Any]] = {}
            entry_statuses: Dict[str, str] = {}
            for row in (await session.execute(
                select(JournalEntry.id, JournalEntry.metadata_json, JournalEntry.status).where(
                    JournalEntry.company_id == company_id,
                    JournalEntry.id.in_(requested_ids),
                )
            )).all():
                payloads[row[0]] = dict(row[1] or {})
                entry_statuses[row[0]] = str(row[2] or "")
            for row in (await session.execute(
                select(LegacyEntryProjection.id, LegacyEntryProjection.payload).where(
                    LegacyEntryProjection.company_id == company_id,
                    LegacyEntryProjection.id.in_(requested_ids),
                )
            )).all():
                try:
                    legacy = json.loads(row[1]) if isinstance(row[1], str) else (row[1] or {})
                except (json.JSONDecodeError, TypeError):
                    legacy = {}
                if isinstance(legacy, dict) and legacy.get("payer") is not None and row[0] in payloads:
                    payloads[row[0]]["payer"] = legacy["payer"]

            if reim_payer:
                missing_core = [eid for eid in requested_ids if eid not in payloads]
                if missing_core:
                    raise HTTPException(status_code=404, detail={"message": "账目记录不存在", "entryIds": missing_core})
                stmt_row = (await session.execute(
                    text("SELECT amount FROM bank_statements WHERE id = :sid AND company_id = :cid"),
                    {"sid": req.statement_id, "cid": company_id},
                )).fetchone()
                if not stmt_row:
                    raise HTTPException(status_code=404, detail="流水不存在")
                stmt_amt = money(stmt_row[0] or ZERO)
                if stmt_amt >= ZERO:
                    raise HTTPException(status_code=400, detail="垫付报销流水必须为付款流出")
                total_adv = money(sum((abs(money(payloads[eid].get("amount") or ZERO)) for eid in requested_ids), ZERO))
                if abs(abs(stmt_amt) - total_adv) > money("0.05"):
                    raise HTTPException(status_code=400, detail="金额不一致，请核对垫付合计金额与打款金额")

                req_id = (request.headers.get("X-Request-ID") if request else None) or str(uuid4())
                need_convert = [
                    eid for eid in requested_ids
                    if str(payloads[eid].get("payer") or "").strip() != reim_payer
                ]
                for eid in need_convert:
                    if entry_statuses.get(eid) not in {"draft", "pending_review"}:
                        raise HTTPException(
                            status_code=409,
                            detail="原凭证已过账，不能原地改为个人垫付，请先红冲重记或单独处理",
                        )
                if need_convert:
                    async with session_scope() as convert_session:
                        for eid in need_convert:
                            await update_draft(
                                convert_session,
                                eid,
                                {"payer": reim_payer},
                                company_id=company_id,
                                user_id=user_id,
                                request_id=req_id,
                            )
                    for eid in need_convert:
                        payloads[eid]["payer"] = reim_payer
                        payloads[eid].pop("voucherLines", None)

            for payload in payloads.values():
                payer = str(payload.get("payer") or "")
                if (
                    payer in {"boss_personal", "employee_personal", "shareholder_personal"}
                    or payer.startswith("employee_personal:")
                    or payer.startswith("shareholder_personal:")
                ) and \
                        _bank_effect_from_voucher(payload.get("voucherLines") or {}) == ZERO:
                    personal = True
            if not personal:
                return await respond(await confirm_statement_match(session,
                    company_id=company_id, user_id=user_id, statement_id=req.statement_id,
                    entry_ids=requested_ids,
                    request_id=(request.headers.get("X-Request-ID") if request else None) or str(uuid4()),
                    auto_post=bool(req.auto_post),
                    allow_backfill=bool(req.allowBackfill),
                    backfill_reason=req.backfillReason,
                    reverse_posted_bank_entries=bool(getattr(req, "reversePostedBankEntries", False))))

        conn = await get_conn()
        try:
            cursor = await conn.execute(
                "SELECT * FROM bank_statements WHERE id = ? AND company_id = ?",
                (req.statement_id, company_id),
            )
            stmt = await cursor.fetchone()
            if not stmt:
                raise HTTPException(status_code=404, detail="流水不存在")

            cursor = await conn.execute(
                "SELECT entry_id, previous_billing_status, previous_payment_date FROM bank_statement_matches "
                "WHERE statement_id = ? AND company_id = ? ORDER BY created_at ASC, entry_id ASC",
                (req.statement_id, company_id),
            )
            existing_rows = [dict(row) for row in await cursor.fetchall()]
            existing_ids = [str(row["entry_id"]) for row in existing_rows]
            legacy_id = str(stmt["matched_entry_id"] or "").strip()
            if legacy_id and legacy_id not in existing_ids:
                existing_ids.insert(0, legacy_id)

            if not requested_ids:
                previous_statuses = {
                    str(row["entry_id"]): row.get("previous_billing_status")
                    for row in existing_rows
                }
                previous_payment_dates = {
                    str(row["entry_id"]): row.get("previous_payment_date")
                    for row in existing_rows
                }
                await conn.execute(
                    "DELETE FROM bank_statement_matches WHERE statement_id = ? AND company_id = ?",
                    (req.statement_id, company_id),
                )
                await conn.execute(
                    "UPDATE bank_statements SET matched_entry_id = NULL WHERE id = ? AND company_id = ?",
                    (req.statement_id, company_id),
                )

                for entry_id in existing_ids:
                    cursor = await conn.execute(
                        "SELECT 1 FROM bank_statement_matches "
                        "WHERE company_id = ? AND entry_id = ? AND statement_id != ? LIMIT 1",
                        (company_id, entry_id, req.statement_id),
                    )
                    still_matched = await cursor.fetchone()
                    if not still_matched:
                        cursor = await conn.execute(
                            "SELECT 1 FROM bank_statements "
                            "WHERE company_id = ? AND matched_entry_id = ? AND id != ? LIMIT 1",
                            (company_id, entry_id, req.statement_id),
                        )
                        still_matched = await cursor.fetchone()
                    if still_matched:
                        continue

                    payload = await _load_reim_payload_fallback(conn, company_id, entry_id)
                    if payload is None:
                        continue
                    if (
                        isinstance(payload, dict)
                        and payload.get("source") == "bank_reconciliation_repair"
                        and payload.get("linkedStatementId") == req.statement_id
                    ):
                        await conn.execute(
                            "DELETE FROM entries WHERE id = ? AND company_id = ?",
                            (entry_id, company_id),
                        )
                        continue
                    is_reim = entry_id.startswith(f"reim-{req.statement_id}-") or bool(
                        isinstance(payload, dict) and payload.get("reimbursedEntryIds")
                    )
                    if is_reim:
                        raw_orig_ids = payload.get("reimbursedEntryIds") if isinstance(payload, dict) else None
                        if isinstance(raw_orig_ids, list) and raw_orig_ids:
                            orig_ids = [str(item).strip() for item in raw_orig_ids if str(item).strip()]
                        elif entry_id.startswith(f"reim-{req.statement_id}-") and not entry_id.endswith("-batch"):
                            orig_ids = [entry_id.removeprefix(f"reim-{req.statement_id}-")]
                        else:
                            orig_ids = []
                        saved_states = payload.get("reimbursedEntryStates") if isinstance(payload, dict) else {}
                        await _delete_reim_entry_fallback(conn, company_id, user_id, entry_id)
                        for orig_id in orig_ids:
                            cursor = await conn.execute(
                                "SELECT 1 FROM bank_statement_matches "
                                "WHERE company_id = ? AND entry_id = ? AND statement_id != ? LIMIT 1",
                                (company_id, orig_id, req.statement_id),
                            )
                            orig_matched = await cursor.fetchone()
                            if not orig_matched:
                                cursor = await conn.execute(
                                    "SELECT 1 FROM bank_statements "
                                    "WHERE company_id = ? AND matched_entry_id = ? AND id != ? LIMIT 1",
                                    (company_id, orig_id, req.statement_id),
                                )
                                orig_matched = await cursor.fetchone()
                            if orig_matched:
                                continue
                            cursor = await conn.execute(
                                "SELECT payload FROM entries WHERE id = ? AND company_id = ?",
                                (orig_id, company_id),
                            )
                            orig_row = await cursor.fetchone()
                            if not orig_row:
                                continue
                            orig_payload = json.loads(orig_row["payload"]) if isinstance(orig_row["payload"], str) else orig_row["payload"]
                            prev_state = saved_states.get(orig_id) if isinstance(saved_states, dict) else None
                            prev_st = prev_state.get("billingStatus") if isinstance(prev_state, dict) else None
                            prev_pd = prev_state.get("paymentDate") if isinstance(prev_state, dict) else None
                            await _restore_entry_status_sqlite(
                                conn,
                                company_id=company_id,
                                entry_id=orig_id,
                                payload=orig_payload,
                                previous_status=prev_st,
                                previous_payment_date=prev_pd,
                            )
                        continue
                    await _restore_entry_status_sqlite(
                        conn,
                        company_id=company_id,
                        entry_id=entry_id,
                        payload=payload,
                        previous_status=previous_statuses.get(entry_id),
                        previous_payment_date=previous_payment_dates.get(entry_id),
                    )
                await conn.commit()
                await sync_core(stmt, [])
                return await respond({"status": "unmatched", "entryId": None, "entryIds": existing_ids})

            idempotent_reim_id: Optional[str] = None
            if existing_ids and set(existing_ids) != set(requested_ids):
                # 同一批个人垫付幂等重试：已生成的 reim-{stmt_id}-batch / reim-{stmt_id}-{entry_id}
                # 记录着本次的原始垫付 ID 集合时，允许幂等重入而不是抛 409。
                if len(existing_ids) == 1 and existing_ids[0].startswith(f"reim-{req.statement_id}-"):
                    reim_payload = await _load_reim_payload_fallback(conn, company_id, existing_ids[0])
                    recorded_ids = (
                        reim_payload.get("reimbursedEntryIds")
                        if isinstance(reim_payload, dict)
                        else None
                    )
                    expected_single = (
                        len(requested_ids) == 1
                        and existing_ids[0] == f"reim-{req.statement_id}-{requested_ids[0]}"
                    )
                    if expected_single or (
                        isinstance(recorded_ids, list) and set(map(str, recorded_ids)) == set(requested_ids)
                    ):
                        idempotent_reim_id = existing_ids[0]
                if not idempotent_reim_id:
                    raise HTTPException(status_code=409, detail="该流水已匹配其他账目记录")

            placeholders = ",".join("?" for _ in requested_ids)
            if idempotent_reim_id:
                cursor = await conn.execute(
                    f"SELECT id, payload FROM entries WHERE company_id = ? AND id IN ({placeholders})",
                    (company_id, *requested_ids),
                )
                for row in await cursor.fetchall():
                    row_payload = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
                    if isinstance(row_payload, dict):
                        await _mark_entry_reconciled(
                            conn,
                            company_id=company_id,
                            entry_id=str(row["id"]),
                            payload=row_payload,
                        )
                await conn.commit()
                await sync_core(stmt, [idempotent_reim_id])
                res_idem: Dict[str, Any] = {"status": "already_matched", "entryId": idempotent_reim_id}
                if len(requested_ids) > 1:
                    res_idem["reimbursedEntryIds"] = list(requested_ids)
                return await respond(res_idem)

            placeholders = ",".join("?" for _ in requested_ids)
            cursor = await conn.execute(
                f"SELECT id, payload FROM entries WHERE company_id = ? AND id IN ({placeholders})",
                (company_id, *requested_ids),
            )
            entry_rows = await cursor.fetchall()
            payloads_by_id: Dict[str, Dict[str, Any]] = {}
            for entry_row in entry_rows:
                payload = json.loads(entry_row["payload"]) if isinstance(entry_row["payload"], str) else entry_row["payload"]
                if isinstance(payload, dict):
                    payloads_by_id[str(entry_row["id"])] = payload
            missing_ids = [entry_id for entry_id in requested_ids if entry_id not in payloads_by_id]
            if missing_ids:
                raise HTTPException(status_code=404, detail={"message": "账目记录不存在", "entryIds": missing_ids})
            payloads = [payloads_by_id[entry_id] for entry_id in requested_ids]

            cursor = await conn.execute(
                f"SELECT entry_id FROM bank_statement_matches "
                f"WHERE company_id = ? AND statement_id != ? AND entry_id IN ({placeholders}) LIMIT 1",
                (company_id, req.statement_id, *requested_ids),
            )
            conflict = await cursor.fetchone()
            if not conflict:
                cursor = await conn.execute(
                    f"SELECT matched_entry_id AS entry_id FROM bank_statements "
                    f"WHERE company_id = ? AND id != ? AND matched_entry_id IN ({placeholders}) LIMIT 1",
                    (company_id, req.statement_id, *requested_ids),
                )
                conflict = await cursor.fetchone()
            if conflict:
                raise HTTPException(status_code=409, detail="其中一笔账目已匹配其他银行流水")

            stmt_amount = money(stmt["amount"] or ZERO)
            if reim_payer:
                if stmt_amount >= ZERO:
                    raise HTTPException(status_code=400, detail="垫付报销流水必须为付款流出")
                if any(p.get("billingStatus") == "reconciled" for p in payloads):
                    raise HTTPException(status_code=409, detail="其中一笔垫付账目已报销核销")
                total_reim_amount = money(sum((abs(money(p.get("amount") or ZERO)) for p in payloads), ZERO))
                if abs(abs(stmt_amount) - total_reim_amount) > money("0.05"):
                    raise HTTPException(status_code=400, detail="金额不一致，请核对垫付合计金额与打款金额")
                for entry_id, payload in zip(requested_ids, payloads):
                    if str(payload.get("payer") or "").strip() == reim_payer:
                        continue
                    v_status = str(payload.get("voucherStatus") or payload.get("status") or "").strip()
                    if v_status and v_status not in ("draft", "pending_review"):
                        raise HTTPException(
                            status_code=409,
                            detail="原凭证已过账，不能原地改为个人垫付，请先红冲重记或单独处理",
                        )
                    payload["payer"] = reim_payer
                    await conn.execute(
                        "UPDATE entries SET payload = json_set(payload, '$.payer', ?) WHERE company_id = ? AND id = ?",
                        (reim_payer, company_id, entry_id),
                    )

            advancement_items = []
            for entry_id, payload in zip(requested_ids, payloads):
                payer = str(payload.get("payer") or "")
                voucher = payload.get("voucherLines") or {}
                bank_effect = _bank_effect_from_voucher(voucher) if voucher else ZERO
                is_personal_payer = (
                    payer in ("boss_personal", "employee_personal", "shareholder_personal")
                    or payer.startswith("employee_personal:")
                    or payer.startswith("shareholder_personal:")
                )
                if is_personal_payer and abs(bank_effect) < money("0.01"):
                    advancement_items.append((entry_id, payload, payer))
            if advancement_items and len(advancement_items) != len(payloads):
                raise HTTPException(status_code=400, detail="个人垫付报销暂不支持与非垫付条目合并对账")

            if advancement_items:
                distinct_payers = {p for _, _, p in advancement_items}
                if len(distinct_payers) > 1:
                    raise HTTPException(status_code=400, detail="多笔垫付合并报销仅支持同一垫付人，请按垫付人分别核销")
                if any(p.get("billingStatus") == "reconciled" for _, p, _ in advancement_items):
                    raise HTTPException(status_code=409, detail="其中一笔垫付账目已报销核销")
                if stmt_amount >= 0:
                    raise HTTPException(status_code=400, detail="垫付报销流水必须为付款流出")
                total_adv_amount = money(sum((abs(money(p.get("amount") or ZERO)) for _, p, _ in advancement_items), ZERO))
                if abs(abs(stmt_amount) - total_adv_amount) > money("0.05"):
                    raise HTTPException(status_code=400, detail="金额不一致，请核对垫付合计金额与打款金额")

                payer = next(iter(distinct_payers))
                is_batch = len(advancement_items) > 1
                reim_entry_id = (
                    f"reim-{req.statement_id}-batch"
                    if is_batch
                    else f"reim-{req.statement_id}-{requested_ids[0]}"
                )
                occupied_reim = False
                if isinstance(session, AsyncSession):
                    occupied_reim = await session.get(JournalEntry, reim_entry_id) is not None
                else:
                    try:
                        cur_reim = await conn.execute(
                            "SELECT 1 FROM journal_entries WHERE id = ? AND company_id = ?",
                            (reim_entry_id, company_id),
                        )
                        occupied_reim = await cur_reim.fetchone() is not None
                    except Exception:
                        occupied_reim = False
                if occupied_reim:
                    reim_entry_id = f"{reim_entry_id}-{uuid4().hex[:6]}"
                first_title = advancement_items[0][1].get("title", "")
                reim_title = (
                    f"合并报销垫付款-{first_title}等{len(advancement_items)}笔"
                    if is_batch
                    else f"报销垫付款-{first_title}"
                )
                # 老板/其他股东 → 股东垫付报销；员工 → 员工垫付报销（同一 2241 科目族）
                reim_category = (
                    "股东垫付报销"
                    if payer == "boss_personal" or payer == "shareholder_personal" or payer.startswith("shareholder_personal:")
                    else "员工垫付报销"
                )
                reimbursed_states = {
                    eid: {
                        "billingStatus": p.get("billingStatus"),
                        "paymentDate": p.get("paymentDate"),
                    }
                    for eid, p, _ in advancement_items
                }
                reim_data = {
                    "id": reim_entry_id,
                    "title": reim_title,
                    "amount": abs(stmt_amount),
                    "direction": "owner_transfer",
                    "category": reim_category,
                    "payer": payer,
                    "billingStatus": "reconciled",
                    "occurDate": str(stmt["transaction_date"][:10]),
                    "paymentDate": str(stmt["transaction_date"][:10]),
                    "source": "bank_import",
                    "reimbursedEntryIds": list(requested_ids),
                    "reimbursedEntryStates": reimbursed_states,
                    **({"bankAccountId": str(dict(stmt).get("bank_account_id") or "").strip()} if dict(stmt).get("bank_account_id") else {}),
                }
                await save_entry(reim_data, user_id=user_id, company_id=company_id)
                if isinstance(session, AsyncSession):
                    await assert_bank_reconciliable(session, company_id=company_id, entry_ids=[reim_entry_id])
                now = datetime.now(timezone.utc).isoformat()
                await conn.execute(
                    "INSERT OR IGNORE INTO bank_statement_matches "
                    "(statement_id, company_id, entry_id, previous_billing_status, previous_payment_date, created_at) "
                    "VALUES (?, ?, ?, NULL, NULL, ?)",
                    (req.statement_id, company_id, reim_entry_id, now),
                )
                await conn.execute(
                    "UPDATE bank_statements SET matched_entry_id = ? WHERE id = ? AND company_id = ?",
                    (reim_entry_id, req.statement_id, company_id),
                )
                reim_payment_date = str(stmt["transaction_date"][:10])
                for entry_id, payload in zip(requested_ids, payloads):
                    await _mark_entry_reconciled(
                        conn,
                        company_id=company_id,
                        entry_id=entry_id,
                        payload=payload,
                        payment_date=reim_payment_date,
                    )
                await conn.commit()
                await sync_core(stmt, [reim_entry_id])
                res_body: Dict[str, Any] = {"status": "matched", "entryId": reim_entry_id}
                if is_batch:
                    res_body["reimbursedEntryIds"] = list(requested_ids)
                return await respond(res_body)

            check = build_group_reconciliation_check(stmt_amount, payloads)
            if not check["directionMatches"]:
                raise HTTPException(status_code=400, detail={
                    "message": "所选账目合计方向与银行流水方向不一致",
                    **check,
                })
            if not check["amountMatches"]:
                raise HTTPException(status_code=400, detail={
                    "message": "所选账目合计与银行流水金额不一致",
                    **check,
                })

            if existing_ids and set(existing_ids) == set(requested_ids):
                if isinstance(session, AsyncSession):
                    await assert_bank_reconciliable(session, company_id=company_id, entry_ids=requested_ids)
                for entry_id, payload in zip(requested_ids, payloads):
                    await _mark_entry_reconciled(
                        conn,
                        company_id=company_id,
                        entry_id=entry_id,
                        payload=payload,
                    )
                await conn.commit()
                await sync_core(stmt, requested_ids)
                result: Dict[str, Any] = {"status": "already_matched", "entryId": requested_ids[0]}
                if len(requested_ids) > 1:
                    result["entryIds"] = requested_ids
                return await respond(result)

            if isinstance(session, AsyncSession):
                await assert_bank_reconciliable(session, company_id=company_id, entry_ids=requested_ids)
            now = datetime.now(timezone.utc).isoformat()
            for entry_id, payload in zip(requested_ids, payloads):
                await conn.execute(
                    "INSERT INTO bank_statement_matches "
                    "(statement_id, company_id, entry_id, previous_billing_status, previous_payment_date, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        req.statement_id,
                        company_id,
                        entry_id,
                        payload.get("billingStatus"),
                        payload.get("paymentDate"),
                        now,
                    ),
                )
            await conn.execute(
                "UPDATE bank_statements SET matched_entry_id = ? WHERE id = ? AND company_id = ?",
                (requested_ids[0], req.statement_id, company_id),
            )
            match_payment_date = str(stmt["transaction_date"][:10])
            for entry_id, payload in zip(requested_ids, payloads):
                await _mark_entry_reconciled(
                    conn,
                    company_id=company_id,
                    entry_id=entry_id,
                    payload=payload,
                    payment_date=match_payment_date,
                )
            await conn.commit()
        finally:
            await conn.close()

        result = {"status": "matched", "entryId": requested_ids[0]}
        await sync_core(stmt, requested_ids)
        if len(requested_ids) > 1:
            result["entryIds"] = requested_ids
        return await respond(result)

    elif req.type == "new" and req.new_entry:
        entry_data = req.new_entry.copy()
        entry_data.pop("voucherLines", None)
        entry_data.pop("voucherHint", None)
        if entry_data.get("category") == "研发支出-费用化支出" and not (
            entry_data.get("rdProjectId") and entry_data.get("rdExpenseType")
        ):
            raise HTTPException(status_code=422, detail="研发费用必须选择研发项目和费用类别")
        conn = await get_conn()
        try:
            cursor = await conn.execute(
                "SELECT * FROM bank_statements WHERE id = ? AND company_id = ?",
                (req.statement_id, company_id),
            )
            stmt = await cursor.fetchone()
            if not stmt:
                raise HTTPException(status_code=404, detail="流水不存在")

            existing_match = str(stmt["matched_entry_id"] or "").strip()
            if existing_match:
                if isinstance(session, AsyncSession):
                    await assert_bank_reconciliable(session, company_id=company_id, entry_ids=[existing_match])
                cursor = await conn.execute(
                    "SELECT payload FROM entries WHERE id = ? AND company_id = ?",
                    (existing_match, company_id),
                )
                existing_row = await cursor.fetchone()
                if existing_row is not None:
                    existing_payload = (
                        json.loads(existing_row["payload"])
                        if isinstance(existing_row["payload"], str)
                        else existing_row["payload"]
                    )
                    if isinstance(existing_payload, dict):
                        await _mark_entry_reconciled(
                            conn,
                            company_id=company_id,
                            entry_id=existing_match,
                            payload=existing_payload,
                        )
                await conn.commit()
                await sync_core(stmt, [existing_match])
                return await respond({"status": "already_matched", "entryId": existing_match})
        finally:
            await conn.close()

        # salary_service 需在两个工资/社保分支之前导入（pyflakes 曾抓到漏导入：
        # 社保缴纳流水走第一分支时 NameError 500）
        import services.salary_service as salary_service

        if money(stmt["amount"] or ZERO) < ZERO and _looks_like_payroll_tax(entry_data):
            return await _handle_payroll_guard_in_confirm(
                kind="tax",
                req=req,
                session=session,
                company_id=company_id,
                user_id=user_id,
                stmt=stmt,
                entry_data=entry_data,
                salary_service=salary_service,
                respond=respond,
                sync_core=sync_core,
            )

        if money(stmt["amount"] or ZERO) < ZERO and _looks_like_payroll_liability(entry_data, str(stmt["description"] or "")):
            return await _handle_payroll_guard_in_confirm(
                kind="liability",
                req=req,
                session=session,
                company_id=company_id,
                user_id=user_id,
                stmt=stmt,
                entry_data=entry_data,
                salary_service=salary_service,
                respond=respond,
                sync_core=sync_core,
            )

        if money(stmt["amount"] or ZERO) < ZERO and _looks_like_salary_payment(entry_data, str(stmt["description"] or "")):
            return await _handle_payroll_guard_in_confirm(
                kind="salary",
                req=req,
                session=session,
                company_id=company_id,
                user_id=user_id,
                stmt=stmt,
                entry_data=entry_data,
                salary_service=salary_service,
                respond=respond,
                sync_core=sync_core,
            )

        if entry_data.get("category") not in ("微信支付结算", "支付宝结算", "其他平台结算", "平台提现结算"):
            settlement_candidates = await get_platform_settlement_candidates(company_id, dict(stmt))
            if settlement_candidates:
                raise HTTPException(status_code=409, detail={
                    "code": "EXISTING_WECHAT_ENTRIES",
                    "message": "该平台结算已有收入及手续费账目，请合并核销原账目，不能再次记为收入或支出",
                    "candidateEntryGroups": [[entry["id"] for entry in group] for group in settlement_candidates],
                })

        # 防重复记账：账上已有等额同向、尚未对账的银行凭证时，应直接配对而不是再记一笔
        if isinstance(session, AsyncSession) and not req.skipDuplicateCheck:
            try:
                stmt_day = date.fromisoformat(str(stmt["transaction_date"])[:10])
            except (TypeError, ValueError):
                stmt_day = None
            if stmt_day is not None:
                duplicates = await find_duplicate_bank_entries(
                    session, company_id, stmt_day, money(stmt["amount"] or ZERO)
                )
                if duplicates:
                    raise HTTPException(status_code=409, detail={
                        "code": "EXISTING_ENTRY_MATCH",
                        "message": "账上已有一笔金额相同的凭证，直接配对即可，避免重复记账",
                        "candidateEntryIds": [item["id"] for item in duplicates],
                        "entries": duplicates,
                    })

        stmt_amount = money(stmt["amount"] or ZERO)
        direction = str(entry_data.get("direction") or "")
        if entry_data.get("category") in ("微信支付结算", "支付宝结算", "其他平台结算", "平台提现结算") and not direction:
            direction = "income" if stmt_amount > ZERO else "expense"
            entry_data["direction"] = direction
        if entry_data.get("direction") == "expense" and entry_data.get("category") in (
            "股东垫付报销", "员工垫付报销"
        ):
            # 银行付款是结算分类唯一合法场景：还垫付款是往来核销不进损益。快捷归类
            # （历史遗留流水选「还老板垫付款」）按 expense 提交，若不改写会被
            # get_voucher_hint 的防互抵保护改成「其他支出」，把还款记成管理费用。
            # 改写为 owner_transfer 后走 outflow 白名单 → 借 2241 / 贷 1002。
            direction = "owner_transfer"
            entry_data["direction"] = direction
        if not _direction_matches_statement(stmt_amount, direction):
            if stmt_amount > 0:
                raise HTTPException(status_code=400, detail="收款流水只能记为收入或股东投入/往来")
            if stmt_amount < 0:
                raise HTTPException(status_code=400, detail="付款流水只能记为支出或资本/往来")

        # 交易对手是银行流水里最可靠的身份信息：往来科目（应收/应付/其他应收付/
        # 实收资本）要靠它挂到具体单位，否则账龄表和股东实缴只能看到一个总数。
        counterparty = extract_statement_counterparty(str(stmt["description"] or ""))
        if counterparty and not str(entry_data.get("counterparty") or "").strip():
            entry_data["counterparty"] = counterparty
        if "partnerId" in entry_data:
            clean_partner_id = str(entry_data.get("partnerId") or "").strip()
            if clean_partner_id:
                entry_data["partnerId"] = clean_partner_id
            else:
                entry_data.pop("partnerId", None)

        entry_id = f"bank-{req.statement_id}"
        occupied_row = None
        conn = await get_conn()
        try:
            try:
                cursor = await conn.execute(
                    "SELECT status FROM journal_entries WHERE id = ? AND company_id = ?",
                    (entry_id, company_id),
                )
                occupied_row = await cursor.fetchone()
            except Exception:
                # 单测/legacy 夹具可能没有权威 journal 表：按未占用处理，交由后续路径校验
                occupied_row = None
        finally:
            await conn.close()
        if occupied_row is not None and str(occupied_row["status"] or "") not in {"draft", "pending_review"}:
            # 确定性 id 已被已过账/已冲销凭证占用：save_entry 对已存在凭证只返回不报错，
            # 复用会把冲销凭证重新挂回流水并谎报「created」（2026-11-23 事故）。
            # 重新认可入账必须落一笔新凭证。
            entry_id = f"bank-{req.statement_id}-{uuid4().hex[:8]}"
        entry_data["id"] = entry_id
        entry_data["source"] = "bank_import"
        entry_data["payer"] = entry_data.get("payer", "company_account")
        entry_data["billingStatus"] = "reconciled"
        entry_data["paymentDate"] = str(stmt["transaction_date"][:10])
        stmt_ba_id = str(dict(stmt).get("bank_account_id") or "").strip()
        if stmt_ba_id and not entry_data.get("bankAccountId"):
            entry_data["bankAccountId"] = stmt_ba_id
        if "amount" in entry_data:
            raw_amount = money(entry_data["amount"])
            if entry_data.get("direction") in ("income", "expense"):
                entry_data["amount"] = abs(raw_amount)
            else:
                # owner_transfer 的资金流向以银行流水符号为唯一真相，不信任客户端：
                # 前端各入口（手动改分类/认可入账/银行页）都传 Math.abs，付款流水
                # 若按正数入账会被当成「股东借给公司」记成 借银行/贷2241，银行余额
                # 与老板债权双双虚增（2026-11 生产 杨云飞 434 案例）。合并报销核销
                # 凭证（5744-5748）不受此影响：其分类在 outflow 白名单里与符号无关。
                entry_data["amount"] = stmt_amount

        await save_entry(
            entry_data, user_id=user_id, company_id=company_id,
            allow_backfill=bool(req.allowBackfill), backfill_reason=req.backfillReason,
        )
        if isinstance(session, AsyncSession):
            await assert_bank_reconciliable(session, company_id=company_id, entry_ids=[entry_id])

        # Link statement to new entry
        conn = await get_conn()
        try:
            await conn.execute(
                "INSERT OR IGNORE INTO bank_statement_matches "
                "(statement_id, company_id, entry_id, previous_billing_status, previous_payment_date, created_at) "
                "VALUES (?, ?, ?, NULL, NULL, ?)",
                (req.statement_id, company_id, entry_id, datetime.now(timezone.utc).isoformat()),
            )
            await conn.execute(
                "UPDATE bank_statements SET matched_entry_id = ? WHERE id = ? AND company_id = ?",
                (entry_id, req.statement_id, company_id),
            )
            await conn.commit()
        finally:
            await conn.close()

        await log_action(company_id, user_id, "create", "entry", entry_id,
                         {"source": "bank_ai_suggest", "title": entry_data.get("title", "")})
        await sync_core(stmt, [entry_id])
        saved_rule_pattern = None
        rule_warning = ""
        # 模糊分类组的正确科目取决于账外事实（认缴进度、缴款性质），同一附言
        # 未必每次同科目；沉淀自动规则会把本月的判断错误套用到未来流水。
        if req.rememberRule and not is_ambiguity_category(str(entry_data.get("category") or "")):
            try:
                saved_rule_pattern = await save_company_category_rule(
                    company_id,
                    str(stmt["description"] or ""),
                    stmt["amount"],
                    str(entry_data.get("category") or ""),
                    source_statement_id=req.statement_id,
                    user_id=user_id,
                )
            except Exception:
                # 流水已成功入账和匹配；规则只是后续效率优化，不能在此时
                # 返回 500 让用户误以为第一次确认失败并重复操作。
                logger.exception(
                    "保存银行分类规则失败，已保留成功入账 statement=%s company=%s",
                    req.statement_id,
                    company_id,
                )
                rule_warning = "流水已入账，但分类规则保存失败，可在流水规则中重试"
        response_data: Dict[str, Any] = {"status": "created", "entryId": entry_id}
        if saved_rule_pattern:
            response_data["savedRulePattern"] = saved_rule_pattern
        if rule_warning:
            response_data["ruleWarning"] = rule_warning
        return await respond(response_data)

    return await respond({"status": "error", "message": "无效的请求"})


_PERSON_ADVANCE_CATEGORIES = frozenset(
    {"股东垫付报销", "员工垫付报销", "老板垫付报销", "还老板垫付款", "还员工垫付款"}
)


def _fmt_cny(val: Decimal) -> str:
    return f"¥{money(val):,.2f}"


def _format_signed_balance_label(signed: Decimal, normal_side: str) -> str:
    if abs(signed) <= money("0.005"):
        return "¥0.00"
    if signed > ZERO:
        side = "借余" if normal_side == "debit" else "贷余"
    else:
        side = "贷余" if normal_side == "debit" else "借余"
    return f"{side} {_fmt_cny(abs(signed))}"


async def preview_bank_manual_classify(
    session: AsyncSession,
    *,
    company_id: str,
    statement_id: str,
    direction: str,
    category: str,
    account_code: str = "",
    account_name: str = "",
    partner_id: str | None = None,
    period: str | None = None,
) -> Dict[str, Any]:
    """银行流水「修改分类与记账明细」弹窗的只读预览：解析往来客商、科目余额与借贷分录。"""
    from core.chart_policy import auxiliary_kinds_for_account
    from db.models import BankAccount, ChartAccount, JournalEntry, JournalLine, Partner
    from services.accounting_core_service import (
        _normalize_voucher_lines,
        _resolve_custom_account_override,
        _resolve_explicit_offset_partner,
    )
    from services.invoice_prior_payment_service import _norm_partner_name, _partner_core_name

    stmt_row = (
        await session.execute(
            text(
                "SELECT id, transaction_date, description, amount, bank_account_id "
                "FROM bank_statements WHERE id = :sid AND company_id = :cid"
            ),
            {"sid": statement_id, "cid": company_id},
        )
    ).mappings().fetchone()
    if not stmt_row:
        raise HTTPException(status_code=404, detail="流水不存在")

    stmt_amount = money(stmt_row["amount"] or ZERO)
    resolved_direction = str(direction or "").strip() or ("income" if stmt_amount >= ZERO else "expense")
    resolved_category = str(category or "").strip()
    if resolved_direction == "expense" and resolved_category in ("股东垫付报销", "员工垫付报销"):
        resolved_direction = "owner_transfer"

    resolved_acct = await _resolve_custom_account_override(
        session,
        company_id,
        direction=resolved_direction,
        category=resolved_category,
        account_code=account_code or None,
        account_name=account_name or None,
    )
    effective_code = resolved_acct[0] if resolved_acct else (str(account_code or "").strip() or None)
    effective_name = resolved_acct[1] if resolved_acct else (str(account_name or "").strip() or None)

    entry_meta: Dict[str, Any] = {
        "direction": resolved_direction,
        "category": resolved_category,
        "payer": "company_account",
        "source": "bank_import",
        "amount": (
            money_text(abs(stmt_amount))
            if resolved_direction in ("income", "expense")
            else money_text(stmt_amount)
        ),
        "occurDate": str(stmt_row["transaction_date"] or "")[:10],
    }
    if effective_code:
        entry_meta["accountCode"] = effective_code
    if effective_name:
        entry_meta["accountName"] = effective_name
    stmt_ba_id = str(stmt_row.get("bank_account_id") or "").strip()
    if stmt_ba_id:
        entry_meta["bankAccountId"] = stmt_ba_id

    lines = _normalize_voucher_lines(entry_meta)
    line_codes = list({str(line["accountCode"]) for line in lines})
    chart_rows = (
        (
            await session.execute(
                select(ChartAccount).where(
                    ChartAccount.company_id == company_id,
                    ChartAccount.code.in_(line_codes),
                )
            )
        )
        .scalars()
        .all()
        if line_codes
        else []
    )
    chart_names = {str(row.code): str(row.name) for row in chart_rows}

    bank_account_name = ""
    if stmt_ba_id:
        ba_row = (
            await session.execute(
                select(BankAccount).where(
                    BankAccount.company_id == company_id,
                    BankAccount.id == stmt_ba_id,
                )
            )
        ).scalar_one_or_none()
        if ba_row:
            bank_account_name = str(ba_row.name or "")

    target_line = next(
        (
            line
            for line in lines
            if "partner" in auxiliary_kinds_for_account(str(line["accountCode"]))
            and not str(line["accountCode"]).startswith("1002")
        ),
        None,
    )

    def _serialize_preview_lines(partner_label: str = "") -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for line in lines:
            code = str(line["accountCode"])
            name = chart_names.get(code) or str(line.get("accountName") or code)
            p_name = ""
            if target_line is not None and line is target_line and partner_label:
                p_name = partner_label
            elif code.startswith("1002") and bank_account_name:
                p_name = bank_account_name
            out.append(
                {
                    "direction": str(line["direction"]),
                    "accountCode": code,
                    "accountName": name,
                    "amount": money_text(line["amount"]),
                    "partnerName": p_name,
                }
            )
        return out

    if target_line is None or resolved_category in _PERSON_ADVANCE_CATEGORIES:
        return {
            "showPartnerPreview": False,
            "voucherLines": _serialize_preview_lines(),
        }

    target_code = str(target_line["accountCode"])
    target_name = chart_names.get(target_code) or str(target_line.get("accountName") or target_code)
    stmt_counterparty = extract_statement_counterparty(str(stmt_row["description"] or ""))

    resolved_pid = ""
    resolved_pname = ""
    is_new_partner = False
    resolution_source = "none"
    clean_partner_id = str(partner_id or "").strip()

    if clean_partner_id:
        resolved_pid, resolved_pname = await _resolve_explicit_offset_partner(
            session, company_id, clean_partner_id
        )
        resolution_source = "explicit"
    elif stmt_counterparty:
        norm_cp = _norm_partner_name(stmt_counterparty)
        partners = (
            (
                await session.execute(
                    select(Partner).where(Partner.company_id == company_id)
                )
            )
            .scalars()
            .all()
        )
        matched_partner = next(
            (p for p in partners if p.is_active and _norm_partner_name(str(p.name or "")) == norm_cp),
            None,
        ) or next(
            (p for p in partners if _norm_partner_name(str(p.name or "")) == norm_cp),
            None,
        )
        if matched_partner is not None:
            resolved_pid = str(matched_partner.id)
            resolved_pname = str(matched_partner.name)
            resolution_source = "statement_exact"
        else:
            resolved_pname = stmt_counterparty
            is_new_partner = True
            resolution_source = "statement_new"

    as_of_period_start: date | None = None
    clean_period = str(period or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}", clean_period):
        try:
            as_of_period_start = date(int(clean_period[:4]), int(clean_period[5:7]), 1)
        except ValueError:
            as_of_period_start = None

    normal_side = "debit" if target_code.startswith(("1122", "1123", "1221")) else "credit"
    line_amt = money(target_line["amount"])
    line_direction = str(target_line["direction"])
    line_delta = line_amt if line_direction == normal_side else -line_amt

    posted_signed = ZERO
    draft_signed = ZERO
    future_posted_signed = ZERO
    draft_entry_ids: set[str] = set()
    fuzzy_buckets: Dict[str, Dict[str, Any]] = {}

    target_norm = _norm_partner_name(resolved_pname)
    target_core = _partner_core_name(resolved_pname or stmt_counterparty)

    if resolved_pname or len(target_core) >= 4:
        journal_rows = (
            await session.execute(
                select(
                    JournalLine.direction,
                    JournalLine.amount,
                    JournalLine.auxiliary,
                    JournalEntry.id,
                    JournalEntry.status,
                    JournalEntry.period_start,
                    JournalEntry.metadata_json,
                )
                .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
                .where(
                    JournalEntry.company_id == company_id,
                    JournalEntry.status.in_(("posted", "reversed", "draft", "pending_review")),
                    JournalEntry.id != f"bank-{statement_id}",
                    JournalLine.company_id == company_id,
                    JournalLine.account_code == target_code,
                )
            )
        ).all()

        for j_dir, j_amt, j_aux, j_eid, j_status, j_period_start, j_meta in journal_rows:
            aux = j_aux if isinstance(j_aux, dict) else {}
            aux_pid = str(aux.get("partner_id") or "").strip()
            aux_pname = str(aux.get("partner_name") or "").strip()
            is_posted = str(j_status) in ("posted", "reversed")
            if not aux_pid and not aux_pname and not is_posted and isinstance(j_meta, dict):
                # 历史未修前的草稿可能丢失 auxiliary：只读按票面/流水对手方补全识别
                fallback_keys = (
                    ("buyerName", "buyer_name", "counterparty")
                    if target_code.startswith(("1122", "2203"))
                    else ("sellerName", "seller_name", "merchant", "counterparty")
                )
                aux_pname = next(
                    (str(j_meta.get(k) or "").strip() for k in fallback_keys if str(j_meta.get(k) or "").strip()),
                    "",
                )
            amt = money(j_amt or ZERO)
            signed_delta = amt if str(j_dir) == normal_side else -amt
            in_as_of = as_of_period_start is None or j_period_start <= as_of_period_start

            is_target_line = False
            if resolved_pid and aux_pid:
                is_target_line = aux_pid == resolved_pid
            elif resolved_pname and not aux_pid and aux_pname:
                is_target_line = _norm_partner_name(aux_pname) == target_norm

            if is_target_line:
                if in_as_of:
                    if is_posted:
                        posted_signed = money(posted_signed + signed_delta)
                    else:
                        draft_signed = money(draft_signed + signed_delta)
                        draft_entry_ids.add(str(j_eid))
                elif is_posted:
                    future_posted_signed = money(future_posted_signed + signed_delta)
            elif (
                in_as_of
                and aux_pname
                and len(target_core) >= 4
                and _partner_core_name(aux_pname) == target_core
            ):
                fkey = aux_pid or _norm_partner_name(aux_pname)
                fb = fuzzy_buckets.get(fkey)
                if fb is None:
                    fb = {
                        "partnerId": aux_pid,
                        "partnerName": aux_pname,
                        "signed": ZERO,
                    }
                    fuzzy_buckets[fkey] = fb
                fb["signed"] = money(fb["signed"] + signed_delta)

    current_signed = money(posted_signed + draft_signed)
    after_signed = money(current_signed + line_delta)

    fuzzy_matches = []
    merged_fuzzy_names: list[str] = []
    for fb in fuzzy_buckets.values():
        bal = fb["signed"]
        if abs(bal) <= money("0.005"):
            continue
        # 若该相近客商在本期前的余额正好与后续期间结转到当前客商的金额相等（同向于 future_posted_signed），
        # 说明已在后续期间合并结转到当前客商，不重复展示两条相近/跨期提示
        if (
            abs(future_posted_signed) > money("0.005")
            and abs(money(bal - future_posted_signed)) <= money("0.005")
        ):
            merged_fuzzy_names.append(str(fb["partnerName"]))
            continue
        side = (
            ("借余" if normal_side == "debit" else "贷余")
            if bal > ZERO
            else ("贷余" if normal_side == "debit" else "借余")
        )
        fuzzy_matches.append(
            {
                "partnerId": fb["partnerId"],
                "partnerName": fb["partnerName"],
                "signedBalance": money_text(bal),
                "balanceSide": side,
                "balanceAbs": money_text(abs(bal)),
            }
        )

    warning = ""
    if line_delta < ZERO and after_signed < ZERO:
        reverse_amt = _fmt_cny(abs(after_signed))
        if target_code.startswith("1122"):
            warning = (
                f"该客商在「{target_name}（{target_code}）」当前余额不足，"
                f"本笔入账后将形成贷方余额 {reverse_amt}（相当于预收/多收款）"
            )
        elif target_code.startswith("2202"):
            warning = (
                f"该客商在「{target_name}（{target_code}）」当前余额不足，"
                f"本笔入账后将形成借方余额 {reverse_amt}（相当于预付/多付款）"
            )
        else:
            warning = (
                f"该客商在「{target_name}（{target_code}）」当前余额不足，"
                f"本笔入账后将形成反向余额 {reverse_amt}"
            )

    future_note = ""
    if abs(future_posted_signed) > money("0.005"):
        future_side = _format_signed_balance_label(future_posted_signed, normal_side)
        final_bal = money(after_signed + future_posted_signed)
        final_label = "已清零 ¥0.00" if abs(final_bal) <= money("0.005") else _format_signed_balance_label(final_bal, normal_side)
        if merged_fuzzy_names:
            future_note = f"后续期间已从「{merged_fuzzy_names[0]}」合并结转 {future_side}，跨期后余额{final_label if final_label.startswith('已') else '为 ' + final_label}"
        else:
            future_note = f"后续期间另有已过账变动（{future_side}），合并后余额{final_label if final_label.startswith('已') else '为 ' + final_label}"

    override_note = ""
    if (
        resolution_source == "explicit"
        and stmt_counterparty
        and _norm_partner_name(stmt_counterparty) != target_norm
    ):
        override_note = f"流水对方为「{stmt_counterparty}」，已指定挂账至「{resolved_pname}」"

    return {
        "showPartnerPreview": True,
        "allowPartnerOverride": True,
        "accountCode": target_code,
        "accountName": target_name,
        "normalSide": normal_side,
        "statementCounterparty": stmt_counterparty,
        "resolutionSource": resolution_source,
        "resolvedPartner": (
            {"id": resolved_pid or None, "name": resolved_pname, "isNew": is_new_partner}
            if resolved_pname
            else None
        ),
        "postedSigned": money_text(posted_signed),
        "draftSigned": money_text(draft_signed),
        "draftCount": len(draft_entry_ids),
        "currentSigned": money_text(current_signed),
        "lineDirection": line_direction,
        "lineAmount": money_text(line_amt),
        "lineDelta": money_text(line_delta),
        "afterSigned": money_text(after_signed),
        "futurePostedSigned": money_text(future_posted_signed),
        "futureNote": future_note,
        "overrideNote": override_note,
        "warning": warning,
        "fuzzyMatches": fuzzy_matches,
        "voucherLines": _serialize_preview_lines(resolved_pname),
    }
