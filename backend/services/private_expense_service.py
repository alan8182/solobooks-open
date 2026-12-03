# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""老板私账服务 —— 体外收支、非对公平台过渡台账与公账转入闭环。"""
from __future__ import annotations

import logging
import random
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from core.errors import AccountingError, NOT_FOUND
from core.money import ZERO, money, money_text
from services.audit_service import log_action
from services.database import get_conn

_PAGE_SIZE_DEFAULT = 20
_DEPOSIT_CATEGORY = "押金保证金"
logger = logging.getLogger(__name__)

RECORD_TYPES = ("expense", "income", "platform_deduction", "deposit")
SETTLEMENT_STATUSES = ("open", "transferred", "returned", "archived_offbook")
TAX_EXPECTATIONS = ("pending_invoice", "permanent_no_invoice", "invoiced", "not_applicable")

# 私账分类 → 公账标准一级分类映射（转入公账时作智能默认值）
_PRIVATE_TO_LEDGER_EXPENSE_CATEGORY: Dict[str, str] = {
    "AI/软件订阅": "信息技术服务费",
    "打印复印": "办公费",
    "办公用品": "办公费",
    "快递物流": "快递物流费",
    "交通差旅": "差旅费",
    "业务招待": "业务招待费",
    "通讯网络": "通讯费",
    "资料/培训": "培训费",
    "设计/技术服务": "信息技术服务费",
    "小额采购": "办公费",
    "平台服务费": "手续费",
    "押金保证金": "押金保证金",
    "其他经营支出": "其他支出",
}

_PRIVATE_TO_LEDGER_INCOME_CATEGORY: Dict[str, str] = {
    "私下收款": "主营业务收入",
    "客户回款": "主营业务收入",
    "平台提现": "主营业务收入",
    "现金收入": "主营业务收入",
    "微信/支付宝收款": "主营业务收入",
    "项目尾款": "主营业务收入",
    "代收款项": "主营业务收入",
    "其他经营收入": "其他业务收入",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _infer_record_type(raw_type: Any, direction: str, category: str, title: str = "") -> str:
    candidate = str(raw_type or "").strip()
    if candidate in RECORD_TYPES:
        return candidate
    if category == _DEPOSIT_CATEGORY:
        return "deposit"
    if direction == "income":
        return "income"
    if category == "平台服务费" or any(kw in title for kw in ("退货", "退款", "佣金")):
        return "platform_deduction"
    return "expense"


def _derive_direction(record_type: str, fallback: str = "expense") -> str:
    if record_type == "income":
        return "income"
    if record_type in ("expense", "platform_deduction", "deposit"):
        return "expense"
    return "income" if fallback == "income" else "expense"


def _infer_platform(raw_platform: Any, title: str, private_account: str) -> str:
    explicit = str(raw_platform or "").strip()
    if explicit:
        return explicit
    hay = f"{title} {private_account}"
    if "视频号" in hay:
        return "视频号小店"
    if "小红书" in hay:
        return "小红书"
    if "微信小店" in hay:
        return "微信小店"
    low = title.lower()
    if any(k in low for k in ("claude", "gpt", "openai", "cursor", "midjourney")):
        return "海外订阅"
    return ""


def _infer_tax_expectation(
    raw_value: Any,
    record_type: str,
    invoice_status: str,
    title: str = "",
) -> str:
    explicit = str(raw_value or "").strip()
    if explicit in TAX_EXPECTATIONS:
        return explicit
    if invoice_status == "has_invoice":
        return "invoiced"
    if record_type in ("deposit", "income"):
        return "not_applicable"
    low = title.lower()
    if any(k in low for k in ("claude", "gpt", "openai", "cursor", "midjourney")):
        return "permanent_no_invoice"
    return "pending_invoice"


def _normalize_settlement_status(raw_status: Any, linked_entry_id: str) -> str:
    candidate = str(raw_status or "").strip()
    if candidate in SETTLEMENT_STATUSES:
        return candidate
    if linked_entry_id:
        return "transferred"
    return "open"


def _serialize_row(row: Any) -> Dict[str, Any]:
    data = dict(row)
    title = str(data.get("title") or "")
    category = str(data.get("category") or "")
    direction = str(data.get("direction") or "expense")
    record_type = _infer_record_type(data.get("record_type"), direction, category, title)
    linked_entry_id = str(data.get("linked_entry_id") or data.get("substitute_entry_id") or "").strip()
    settlement_status = _normalize_settlement_status(data.get("settlement_status"), linked_entry_id)
    invoice_status = str(data.get("invoice_status") or "no_invoice")
    tax_expectation = _infer_tax_expectation(
        data.get("tax_deduct_expectation"), record_type, invoice_status, title
    )
    platform = str(data.get("platform") or "").strip()
    return {
        **data,
        "amount": money_text(data["amount"]),
        "direction": _derive_direction(record_type, direction),
        "record_type": record_type,
        "platform": platform,
        "tax_deduct_expectation": tax_expectation,
        "settlement_status": settlement_status,
        "linked_entry_id": linked_entry_id,
        "linked_voucher_no": str(data.get("linked_voucher_no") or "").strip(),
        "settled_at": str(data.get("settled_at") or "").strip(),
        "settled_note": str(data.get("settled_note") or "").strip(),
        "is_available": bool(1 if data.get("is_available") is None else data.get("is_available")),
    }


async def _ensure_schema() -> None:
    """保证表与列存在（主要用于 SQLite 测试环境；生产由 Alembic 迁移管理）。"""
    conn = await get_conn()
    try:
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS private_expenses ("
            "  id TEXT PRIMARY KEY,"
            "  company_id TEXT NOT NULL,"
            "  user_id TEXT NOT NULL,"
            "  title TEXT NOT NULL,"
            "  amount NUMERIC(20,2) NOT NULL,"
            "  direction TEXT DEFAULT 'expense',"
            "  category TEXT DEFAULT '',"
            "  occur_date TEXT DEFAULT '',"
            "  payer TEXT DEFAULT '',"
            "  owner_name TEXT DEFAULT '本人',"
            "  private_account TEXT DEFAULT '',"
            "  is_available INTEGER DEFAULT 1,"
            "  memo TEXT DEFAULT '',"
            "  invoice_status TEXT DEFAULT 'no_invoice',"
            "  substitute_entry_id TEXT DEFAULT '',"
            "  substitute_memo TEXT DEFAULT '',"
            "  record_type TEXT NOT NULL DEFAULT 'expense',"
            "  platform TEXT NOT NULL DEFAULT '',"
            "  tax_deduct_expectation TEXT NOT NULL DEFAULT 'pending_invoice',"
            "  settlement_status TEXT NOT NULL DEFAULT 'open',"
            "  linked_entry_id TEXT NOT NULL DEFAULT '',"
            "  linked_voucher_no TEXT NOT NULL DEFAULT '',"
            "  settled_at TEXT NOT NULL DEFAULT '',"
            "  settled_note TEXT NOT NULL DEFAULT '',"
            "  created_at TEXT NOT NULL,"
            "  updated_at TEXT NOT NULL"
            ")"
        )
        # 兼容 SQLite 旧测试库（PostgreSQL 下由 Alembic 迁移管理，跳过 PRAGMA）
        try:
            cursor = await conn.execute("PRAGMA table_info(private_expenses)")
            columns = {row["name"] for row in await cursor.fetchall()}
        except Exception:  # noqa: BLE001 - PostgreSQL 无 PRAGMA
            columns = set()

        if columns:
            additions: Tuple[Tuple[str, str], ...] = (
                ("direction", "TEXT DEFAULT 'expense'"),
                ("invoice_status", "TEXT DEFAULT 'no_invoice'"),
                ("substitute_entry_id", "TEXT DEFAULT ''"),
                ("substitute_memo", "TEXT DEFAULT ''"),
                ("owner_name", "TEXT DEFAULT '本人'"),
                ("private_account", "TEXT DEFAULT ''"),
                ("is_available", "INTEGER DEFAULT 1"),
                ("record_type", "TEXT NOT NULL DEFAULT 'expense'"),
                ("platform", "TEXT NOT NULL DEFAULT ''"),
                ("tax_deduct_expectation", "TEXT NOT NULL DEFAULT 'pending_invoice'"),
                ("settlement_status", "TEXT NOT NULL DEFAULT 'open'"),
                ("linked_entry_id", "TEXT NOT NULL DEFAULT ''"),
                ("linked_voucher_no", "TEXT NOT NULL DEFAULT ''"),
                ("settled_at", "TEXT NOT NULL DEFAULT ''"),
                ("settled_note", "TEXT NOT NULL DEFAULT ''"),
            )
            for col_name, col_def in additions:
                if col_name not in columns:
                    await conn.execute(f"ALTER TABLE private_expenses ADD COLUMN {col_name} {col_def}")

            await conn.execute(
                "UPDATE private_expenses SET owner_name = '本人' WHERE owner_name IS NULL OR owner_name = ''"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pe_company ON private_expenses(company_id)"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pe_company_date ON private_expenses(company_id, occur_date DESC)"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS ix_pe_company_status ON private_expenses(company_id, settlement_status)"
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS ix_pe_company_linked ON private_expenses(company_id, linked_entry_id)"
            )
        await conn.commit()
    finally:
        await conn.close()


async def _ensure_demo_samples(company_id: str) -> None:
    try:
        from services.demo_book_service import ensure_demo_private_expenses

        await ensure_demo_private_expenses(company_id)
    except Exception:  # noqa: BLE001 - 演示样本补齐失败不影响真实私账
        logger.warning("演示账套：小私账补齐失败（company=%s）", company_id, exc_info=True)


def _build_filter_clause(
    company_id: str,
    *,
    owner_name: str = "",
    direction: str = "",
    record_type: str = "",
    platform: str = "",
    settlement_status: str = "",
    invoice_status: str = "",
    start_date: str = "",
    end_date: str = "",
) -> Tuple[str, List[Any]]:
    where = "company_id = ?"
    params: List[Any] = [company_id]
    if owner_name:
        where += " AND owner_name = ?"
        params.append(owner_name)
    if direction:
        where += " AND direction = ?"
        params.append(direction)
    if record_type:
        where += " AND record_type = ?"
        params.append(record_type)
    if platform:
        where += " AND platform = ?"
        params.append(platform)
    if settlement_status:
        where += " AND settlement_status = ?"
        params.append(settlement_status)
    if invoice_status:
        where += " AND invoice_status = ?"
        params.append(invoice_status)
    if start_date:
        where += " AND occur_date >= ?"
        params.append(start_date)
    if end_date:
        where += " AND occur_date <= ?"
        params.append(end_date)
    return where, params


async def list_expenses(
    company_id: str,
    page: int = 1,
    page_size: int = _PAGE_SIZE_DEFAULT,
    owner_name: str = "",
    direction: str = "",
    record_type: str = "",
    platform: str = "",
    settlement_status: str = "",
    invoice_status: str = "",
    start_date: str = "",
    end_date: str = "",
) -> Dict[str, Any]:
    """分页查询私账记录，按日期倒序。"""
    await _ensure_schema()
    await _ensure_demo_samples(company_id)
    offset = (page - 1) * page_size
    where, params = _build_filter_clause(
        company_id,
        owner_name=owner_name,
        direction=direction,
        record_type=record_type,
        platform=platform,
        settlement_status=settlement_status,
        invoice_status=invoice_status,
        start_date=start_date,
        end_date=end_date,
    )
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            f"SELECT * FROM private_expenses WHERE {where} ORDER BY occur_date DESC, created_at DESC LIMIT ? OFFSET ?",
            (*params, page_size, offset),
        )
        rows = await cursor.fetchall()
        items = [_serialize_row(r) for r in rows]

        cursor2 = await conn.execute(
            f"SELECT COUNT(*) AS cnt FROM private_expenses WHERE {where}",
            tuple(params),
        )
        total_row = await cursor2.fetchone()
        total = total_row["cnt"] if total_row else 0
    finally:
        await conn.close()

    return {"items": items, "total": total, "page": page, "page_size": page_size}


async def get_expense(company_id: str, expense_id: str) -> Optional[Dict[str, Any]]:
    """获取单条私账记录。"""
    await _ensure_schema()
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT * FROM private_expenses WHERE company_id = ? AND id = ?",
            (company_id, expense_id),
        )
        row = await cursor.fetchone()
        return _serialize_row(row) if row else None
    finally:
        await conn.close()


async def create_expense(
    company_id: str, user_id: str, data: Dict[str, Any]
) -> Dict[str, Any]:
    """创建私账记录。"""
    await _ensure_schema()
    now = _now_iso()
    eid = f"pe-{company_id}-{int(datetime.now(timezone.utc).timestamp() * 1000)}-{random.randint(1000, 9999)}"
    title = str(data.get("title", "")).strip()
    amount = money(data.get("amount") or ZERO, allow_negative=False)
    category = str(data.get("category", "")).strip()
    raw_direction = str(data.get("direction") or "expense").strip()
    if raw_direction not in ("income", "expense"):
        raw_direction = "expense"
    record_type = _infer_record_type(data.get("record_type"), raw_direction, category, title)
    direction = _derive_direction(record_type, raw_direction)
    if record_type == "deposit" and not category:
        category = _DEPOSIT_CATEGORY

    occur_date = str(data.get("occur_date") or data.get("occurDate") or "")[:10]
    payer = str(data.get("payer", "")).strip()
    owner_name = str(data.get("owner_name") or "本人").strip() or "本人"
    private_account = str(data.get("private_account") or "").strip()
    platform = _infer_platform(data.get("platform"), title, private_account)
    is_available = 1 if bool(data.get("is_available", True)) else 0
    memo = str(data.get("memo", "")).strip()
    invoice_status = str(data.get("invoice_status") or data.get("invoiceStatus") or "no_invoice").strip()
    substitute_entry_id = str(data.get("substitute_entry_id") or data.get("substituteEntryId") or "").strip()
    substitute_memo = str(data.get("substitute_memo") or data.get("substituteMemo") or "").strip()
    linked_entry_id = str(data.get("linked_entry_id") or substitute_entry_id or "").strip()
    linked_voucher_no = str(data.get("linked_voucher_no") or "").strip()
    if linked_entry_id and not substitute_entry_id:
        substitute_entry_id = linked_entry_id
    tax_deduct_expectation = _infer_tax_expectation(
        data.get("tax_deduct_expectation"), record_type, invoice_status, title
    )
    settlement_status = _normalize_settlement_status(data.get("settlement_status"), linked_entry_id)
    settled_at = str(data.get("settled_at") or "").strip()
    settled_note = str(data.get("settled_note") or "").strip()

    conn = await get_conn()
    try:
        await conn.execute(
            "INSERT INTO private_expenses "
            "(id, company_id, user_id, title, amount, direction, category, occur_date, payer, owner_name, "
            "private_account, is_available, memo, invoice_status, substitute_entry_id, substitute_memo, "
            "record_type, platform, tax_deduct_expectation, settlement_status, linked_entry_id, "
            "linked_voucher_no, settled_at, settled_note, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                eid, company_id, user_id, title, amount, direction, category, occur_date, payer, owner_name,
                private_account, is_available, memo, invoice_status, substitute_entry_id, substitute_memo,
                record_type, platform, tax_deduct_expectation, settlement_status, linked_entry_id,
                linked_voucher_no, settled_at, settled_note, now, now,
            ),
        )
        await conn.commit()
    finally:
        await conn.close()

    await log_action(
        company_id, user_id, "create", "private_expense", eid,
        {"title": title, "amount": amount, "direction": direction, "record_type": record_type},
    )
    return {
        "id": eid,
        "title": title,
        "amount": money_text(amount),
        "direction": direction,
        "record_type": record_type,
        "platform": platform,
        "category": category,
        "occur_date": occur_date,
        "payer": payer,
        "owner_name": owner_name,
        "private_account": private_account,
        "is_available": bool(is_available),
        "memo": memo,
        "invoice_status": invoice_status,
        "tax_deduct_expectation": tax_deduct_expectation,
        "settlement_status": settlement_status,
        "linked_entry_id": linked_entry_id,
        "linked_voucher_no": linked_voucher_no,
        "settled_at": settled_at,
        "settled_note": settled_note,
        "substitute_entry_id": substitute_entry_id,
        "substitute_memo": substitute_memo,
        "company_id": company_id,
        "user_id": user_id,
        "created_at": now,
        "updated_at": now,
    }


async def update_expense(
    company_id: str, expense_id: str, user_id: str, data: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """更新私账记录。"""
    existing = await get_expense(company_id, expense_id)
    if not existing:
        return None

    now = _now_iso()
    title = str(data.get("title", existing["title"])).strip()
    amount = money(data.get("amount", existing["amount"]), allow_negative=False)
    category = str(data.get("category", existing.get("category", ""))).strip()
    raw_direction = str(data.get("direction") or existing.get("direction", "expense")).strip()
    if raw_direction not in ("income", "expense"):
        raw_direction = "expense"
    if "record_type" in data and data["record_type"]:
        record_type = _infer_record_type(data["record_type"], raw_direction, category, title)
    elif "direction" in data and data["direction"] != existing.get("direction"):
        record_type = _infer_record_type(None, raw_direction, category, title)
    else:
        record_type = existing.get("record_type") or _infer_record_type(None, raw_direction, category, title)
    direction = _derive_direction(record_type, raw_direction)

    occur_date = str(data.get("occur_date") or data.get("occurDate") or existing.get("occur_date", ""))[:10]
    payer = str(data.get("payer", existing.get("payer", ""))).strip()
    owner_name = str(data.get("owner_name", existing.get("owner_name", "本人"))).strip() or "本人"
    private_account = str(data.get("private_account", existing.get("private_account", ""))).strip()
    platform = (
        str(data["platform"]).strip()
        if "platform" in data and data["platform"] is not None
        else str(existing.get("platform") or "")
    )
    is_available = 1 if bool(data.get("is_available", existing.get("is_available", True))) else 0
    memo = str(data.get("memo", existing.get("memo", ""))).strip()
    invoice_status = str(data.get("invoice_status") or data.get("invoiceStatus") or existing.get("invoice_status", "no_invoice")).strip()
    substitute_entry_id = str(data.get("substitute_entry_id") if "substitute_entry_id" in data else existing.get("substitute_entry_id", "")).strip()
    substitute_memo = str(data.get("substitute_memo") if "substitute_memo" in data else existing.get("substitute_memo", "")).strip()
    linked_entry_id = str(
        data.get("linked_entry_id")
        if "linked_entry_id" in data
        else (substitute_entry_id or existing.get("linked_entry_id", ""))
    ).strip()
    if linked_entry_id and not substitute_entry_id:
        substitute_entry_id = linked_entry_id
    linked_voucher_no = str(data.get("linked_voucher_no", existing.get("linked_voucher_no", ""))).strip()
    tax_deduct_expectation = _infer_tax_expectation(
        data.get("tax_deduct_expectation", existing.get("tax_deduct_expectation")),
        record_type,
        invoice_status,
        title,
    )
    settlement_status = _normalize_settlement_status(
        data.get("settlement_status", existing.get("settlement_status")),
        linked_entry_id,
    )
    settled_at = str(data.get("settled_at", existing.get("settled_at", ""))).strip()
    settled_note = str(data.get("settled_note", existing.get("settled_note", ""))).strip()

    conn = await get_conn()
    try:
        await conn.execute(
            "UPDATE private_expenses SET title=?, amount=?, direction=?, category=?, occur_date=?, payer=?, "
            "owner_name=?, private_account=?, is_available=?, memo=?, invoice_status=?, substitute_entry_id=?, "
            "substitute_memo=?, record_type=?, platform=?, tax_deduct_expectation=?, settlement_status=?, "
            "linked_entry_id=?, linked_voucher_no=?, settled_at=?, settled_note=?, updated_at=? "
            "WHERE company_id=? AND id=?",
            (
                title, amount, direction, category, occur_date, payer,
                owner_name, private_account, is_available, memo, invoice_status, substitute_entry_id,
                substitute_memo, record_type, platform, tax_deduct_expectation, settlement_status,
                linked_entry_id, linked_voucher_no, settled_at, settled_note, now, company_id, expense_id,
            ),
        )
        await conn.commit()
    finally:
        await conn.close()

    await log_action(
        company_id, user_id, "update", "private_expense", expense_id,
        {"title": title, "amount": amount, "direction": direction, "record_type": record_type},
    )
    return {
        **existing,
        "title": title,
        "amount": money_text(amount),
        "direction": direction,
        "record_type": record_type,
        "platform": platform,
        "category": category,
        "occur_date": occur_date,
        "payer": payer,
        "owner_name": owner_name,
        "private_account": private_account,
        "is_available": bool(is_available),
        "memo": memo,
        "invoice_status": invoice_status,
        "tax_deduct_expectation": tax_deduct_expectation,
        "settlement_status": settlement_status,
        "linked_entry_id": linked_entry_id,
        "linked_voucher_no": linked_voucher_no,
        "settled_at": settled_at,
        "settled_note": settled_note,
        "substitute_entry_id": substitute_entry_id,
        "substitute_memo": substitute_memo,
        "updated_at": now,
    }


async def delete_expense(company_id: str, expense_id: str, user_id: str) -> bool:
    """删除私账记录。"""
    existing = await get_expense(company_id, expense_id)
    if not existing:
        return False

    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "DELETE FROM private_expenses WHERE company_id = ? AND id = ?",
            (company_id, expense_id),
        )
        await conn.commit()
        deleted = cursor.rowcount > 0
    finally:
        await conn.close()

    if deleted:
        await log_action(
            company_id, user_id, "delete", "private_expense", expense_id,
            {"title": existing.get("title")},
        )
    return deleted


async def _resolve_ledger_payer(
    company_id: str,
    owner_name: str,
    explicit_payer: str = "",
) -> str:
    """将私账归属人映射为公账标准 payer（boss_personal / shareholder_personal / employee_personal）。"""
    clean_explicit = str(explicit_payer or "").strip()
    if clean_explicit:
        return clean_explicit
    name = str(owner_name or "").strip()
    if not name or name in ("本人", "老板", "老板本人"):
        return "boss_personal"

    # 优先匹配股东主档（区分老板/其他股东），其次匹配在职员工
    try:
        from services.shareholder_service import list_active_shareholders

        shareholders = await list_active_shareholders(company_id)
        for sh in shareholders:
            if str(sh.get("name") or "").strip() == name:
                return "boss_personal" if sh.get("isController") else f"shareholder_personal:{name}"
    except Exception:  # noqa: BLE001 - 股东模块不可用时降级
        pass

    try:
        from services.salary_service import list_employees

        employees = await list_employees(company_id)
        for emp in employees:
            if str(emp.get("name") or "").strip() == name:
                return "boss_personal" if emp.get("is_owner") else f"employee_personal:{name}"
    except Exception:  # noqa: BLE001 - 员工模块不可用时降级
        pass

    return "boss_personal"


async def transfer_to_ledger(
    company_id: str,
    expense_id: str,
    user_id: str,
    options: Dict[str, Any],
) -> Dict[str, Any]:
    """将一条私账记录一键转为正式公账凭证，并建立双向追踪闭环。"""
    from services.entry_service import save_entry

    existing = await get_expense(company_id, expense_id)
    if not existing:
        raise AccountingError(NOT_FOUND, "私账记录不存在", 404)
    if existing["settlement_status"] == "transferred" and existing.get("linked_entry_id"):
        raise AccountingError(
            "ALREADY_TRANSFERRED",
            "该记录已转入公账，请勿重复生成凭证",
            409,
            {"linkedEntryId": existing["linked_entry_id"]},
        )

    record_type = existing["record_type"]
    amount = money(existing["amount"])
    occur_date = str(options.get("occur_date") or existing.get("occur_date") or date.today().isoformat())[:10]
    title = str(options.get("title") or existing["title"]).strip()
    note = str(options.get("note") or "").strip()
    invoice_number = str(options.get("invoice_number") or "").strip()
    billing_status = str(options.get("billing_status") or "").strip()
    confirm = bool(options.get("confirm", True))

    if record_type == "income":
        ledger_direction = "income"
        ledger_category = (
            str(options.get("category") or "").strip()
            or _PRIVATE_TO_LEDGER_INCOME_CATEGORY.get(existing.get("category", ""), "主营业务收入")
        )
        fund_dest = str(options.get("fund_destination") or "private_account").strip()
        if fund_dest == "company_account":
            ledger_payer = "company_account"
        else:
            ledger_payer = await _resolve_ledger_payer(
                company_id, existing.get("owner_name", "本人"), str(options.get("payer") or "")
            )
        resolved_billing = billing_status if billing_status in ("has_invoice", "no_invoice") else (
            "has_invoice" if invoice_number else "no_invoice"
        )
        entry_payload: Dict[str, Any] = {
            "title": title,
            "amount": money_text(amount),
            "direction": ledger_direction,
            "category": ledger_category,
            "occurDate": occur_date,
            "payer": ledger_payer,
            "billingStatus": resolved_billing,
            "source": "private_expense_transfer",
            "sourceType": "private_expense_transfer",
            "dedupFingerprint": f"pe-transfer-{expense_id}",
            "privateExpenseId": expense_id,
            "memo": note or existing.get("memo") or "",
        }
        if invoice_number:
            entry_payload["invoiceNumber"] = invoice_number
    else:
        ledger_direction = "expense"
        default_cat = (
            "押金保证金"
            if record_type == "deposit"
            else _PRIVATE_TO_LEDGER_EXPENSE_CATEGORY.get(existing.get("category", ""), "其他支出")
        )
        ledger_category = str(options.get("category") or "").strip() or default_cat
        ledger_payer = await _resolve_ledger_payer(
            company_id, existing.get("owner_name", "本人"), str(options.get("payer") or "")
        )
        has_inv = bool(invoice_number) or billing_status == "has_invoice"
        resolved_billing = "has_invoice" if has_inv else "no_invoice"
        mark_tax_adj = bool(options.get("mark_tax_adjustment", False)) and not has_inv
        entry_payload = {
            "title": title,
            "amount": money_text(amount),
            "direction": ledger_direction,
            "category": ledger_category,
            "occurDate": occur_date,
            "payer": ledger_payer,
            "billingStatus": resolved_billing,
            "source": "private_expense_transfer",
            "sourceType": "private_expense_transfer",
            "dedupFingerprint": f"pe-transfer-{expense_id}",
            "privateExpenseId": expense_id,
            "memo": note or existing.get("memo") or "",
        }
        if invoice_number:
            entry_payload["invoiceNumber"] = invoice_number
        if mark_tax_adj:
            entry_payload["taxNonDeductible"] = True
            entry_payload["taxAdjustmentNote"] = "私账永久无票支出入账，企业所得税汇算清缴需做纳税调增"

    created_entry = await save_entry(
        entry_payload,
        user_id=user_id,
        company_id=company_id,
        confirm=confirm,
        allow_backfill=bool(options.get("allow_backfill", False)),
        backfill_reason=str(options.get("backfill_reason") or "").strip() or None,
    )

    now = _now_iso()
    linked_entry_id = str(created_entry["id"])
    linked_voucher_no = str(created_entry.get("voucherRef") or "")
    new_invoice_status = "has_invoice" if entry_payload.get("billingStatus") == "has_invoice" else "substitute"
    new_tax_exp = "invoiced" if new_invoice_status == "has_invoice" else existing["tax_deduct_expectation"]
    settled_note = note or (
        "已补票转入公账"
        if new_invoice_status == "has_invoice"
        else ("无票入公账（汇算清缴纳税调增）" if entry_payload.get("taxNonDeductible") else "已转入公账")
    )

    updated = await update_expense(
        company_id,
        expense_id,
        user_id,
        {
            "settlement_status": "transferred",
            "linked_entry_id": linked_entry_id,
            "linked_voucher_no": linked_voucher_no,
            "substitute_entry_id": linked_entry_id,
            "substitute_memo": settled_note,
            "invoice_status": new_invoice_status,
            "tax_deduct_expectation": new_tax_exp,
            "settled_at": now,
            "settled_note": settled_note,
        },
    )
    await log_action(
        company_id,
        user_id,
        "transfer_to_ledger",
        "private_expense",
        expense_id,
        {"linked_entry_id": linked_entry_id, "linked_voucher_no": linked_voucher_no},
    )
    return {"expense": updated, "entry": created_entry}


async def link_existing_entry(
    company_id: str,
    expense_id: str,
    user_id: str,
    entry_id: str,
    note: str = "",
) -> Dict[str, Any]:
    """将一条私账记录关联到已有的正式公账凭证（支出与收入双向支持）。"""
    from services.entry_service import get_entry

    existing = await get_expense(company_id, expense_id)
    if not existing:
        raise AccountingError(NOT_FOUND, "私账记录不存在", 404)
    clean_entry_id = str(entry_id or "").strip()
    if not clean_entry_id:
        raise AccountingError("INVALID_ENTRY_ID", "请选择要关联的公账凭证", 422)

    entry = await get_entry(clean_entry_id, user_id=user_id, company_id=company_id)
    if entry is None:
        raise AccountingError(NOT_FOUND, "所选公账凭证不存在", 404)
    if str(entry.get("voucherStatus") or "") == "reversed":
        raise AccountingError("ENTRY_REVERSED", "已冲销的凭证不能关联", 409)

    now = _now_iso()
    voucher_no = str(entry.get("voucherRef") or "")
    settled_note = str(note or "").strip() or f"关联公账：{entry.get('title') or clean_entry_id}"
    updated = await update_expense(
        company_id,
        expense_id,
        user_id,
        {
            "settlement_status": "transferred",
            "linked_entry_id": clean_entry_id,
            "linked_voucher_no": voucher_no,
            "substitute_entry_id": clean_entry_id,
            "substitute_memo": settled_note,
            "invoice_status": (
                "has_invoice"
                if entry.get("billingStatus") == "has_invoice" or entry.get("invoiceNumber")
                else "substitute"
            ),
            "settled_at": now,
            "settled_note": settled_note,
        },
    )
    return {"expense": updated, "entry": entry}


async def settle_expense(
    company_id: str,
    expense_id: str,
    user_id: str,
    status: str,
    settled_at: str = "",
    note: str = "",
) -> Dict[str, Any]:
    """更新私账结清状态（押金退回 returned / 确认仅留体外 archived_offbook / 恢复待处理 open）。"""
    if status not in ("open", "returned", "archived_offbook"):
        raise AccountingError("INVALID_STATUS", "不支持的结清状态", 422)
    existing = await get_expense(company_id, expense_id)
    if not existing:
        raise AccountingError(NOT_FOUND, "私账记录不存在", 404)

    updates: Dict[str, Any] = {
        "settlement_status": status,
        "settled_note": str(note or "").strip(),
    }
    if status == "open":
        updates.update(
            {
                "linked_entry_id": "",
                "linked_voucher_no": "",
                "substitute_entry_id": "",
                "substitute_memo": "",
                "settled_at": "",
            }
        )
    else:
        updates["settled_at"] = str(settled_at or "").strip() or _now_iso()

    updated = await update_expense(company_id, expense_id, user_id, updates)
    return updated  # type: ignore[return-value]


async def get_expense_summary(
    company_id: str,
    owner_name: str = "",
    direction: str = "",
    record_type: str = "",
    platform: str = "",
    settlement_status: str = "",
    invoice_status: str = "",
    start_date: str = "",
    end_date: str = "",
) -> Dict[str, Any]:
    """按筛选条件实时汇总：4 维新看板 + 平台分组 + 兼容旧版归属人统计。"""
    await _ensure_schema()
    await _ensure_demo_samples(company_id)
    where, params = _build_filter_clause(
        company_id,
        owner_name=owner_name,
        direction=direction,
        record_type=record_type,
        platform=platform,
        settlement_status=settlement_status,
        invoice_status=invoice_status,
        start_date=start_date,
        end_date=end_date,
    )
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            f"SELECT * FROM private_expenses WHERE {where}",
            tuple(params),
        )
        raw_rows = await cursor.fetchall()

        # 全量不带 owner/platform 筛选时同时提供可用归属人与平台选项
        opt_cursor = await conn.execute(
            "SELECT DISTINCT COALESCE(NULLIF(owner_name, ''), '本人') AS owner_name, platform "
            "FROM private_expenses WHERE company_id = ?",
            (company_id,),
        )
        opt_rows = await opt_cursor.fetchall()
    finally:
        await conn.close()

    all_owners_set = sorted({str(r["owner_name"] or "本人") for r in opt_rows})
    all_platforms_set = sorted({str(r["platform"] or "").strip() for r in opt_rows if str(r["platform"] or "").strip()})

    items = [_serialize_row(r) for r in raw_rows]

    # 新 4 维看板统计
    open_expense_amount = ZERO
    pending_invoice_expense_amount = ZERO
    permanent_no_invoice_expense_amount = ZERO
    open_income_gross_amount = ZERO
    open_platform_deduction_amount = ZERO
    open_available_income_amount = ZERO
    open_restricted_income_amount = ZERO
    open_deposit_amount = ZERO
    returned_deposit_amount = ZERO
    transferred_count = 0
    transferred_amount = ZERO
    open_count = 0

    owner_buckets: Dict[str, Dict[str, Any]] = {}
    platform_buckets: Dict[str, Dict[str, Any]] = {}

    for item in items:
        amt = money(item["amount"])
        rec_type = item["record_type"]
        st = item["settlement_status"]
        owner = item["owner_name"] or "本人"
        plat = item["platform"] or "未分平台"
        is_avail = bool(item["is_available"])

        ob = owner_buckets.setdefault(
            owner,
            {
                "owner_name": owner,
                "count": 0,
                "income_amount": ZERO,
                "expense_amount": ZERO,
                "deposit_amount": ZERO,
                "available_income_amount": ZERO,
            },
        )
        ob["count"] += 1
        if rec_type == "income":
            ob["income_amount"] += amt
            if is_avail:
                ob["available_income_amount"] += amt
        elif rec_type == "deposit":
            ob["deposit_amount"] += amt
        else:
            ob["expense_amount"] += amt

        pb = platform_buckets.setdefault(
            plat,
            {
                "platform": plat,
                "count": 0,
                "income_amount": ZERO,
                "deduction_amount": ZERO,
                "expense_amount": ZERO,
                "deposit_amount": ZERO,
                "transferred_count": 0,
            },
        )
        pb["count"] += 1
        if st == "transferred":
            transferred_count += 1
            transferred_amount += amt
            pb["transferred_count"] += 1
            continue

        if st == "returned":
            if rec_type == "deposit":
                returned_deposit_amount += amt
            continue

        # open 或 archived_offbook（仍在体外）
        if st == "open":
            open_count += 1
        if rec_type == "expense":
            open_expense_amount += amt
            pb["expense_amount"] += amt
            if item["tax_deduct_expectation"] == "permanent_no_invoice":
                permanent_no_invoice_expense_amount += amt
            else:
                pending_invoice_expense_amount += amt
        elif rec_type == "income":
            open_income_gross_amount += amt
            pb["income_amount"] += amt
            if is_avail:
                open_available_income_amount += amt
            else:
                open_restricted_income_amount += amt
        elif rec_type == "platform_deduction":
            open_platform_deduction_amount += amt
            pb["deduction_amount"] += amt
        elif rec_type == "deposit":
            open_deposit_amount += amt
            pb["deposit_amount"] += amt

    owners_out: List[Dict[str, Any]] = []
    for owner in sorted(owner_buckets.keys()):
        b = owner_buckets[owner]
        offset = min(b["available_income_amount"], b["expense_amount"])
        owners_out.append(
            {
                "owner_name": owner,
                "count": b["count"],
                "income_amount": money_text(b["income_amount"]),
                "expense_amount": money_text(b["expense_amount"]),
                "deposit_amount": money_text(b["deposit_amount"]),
                "available_income_amount": money_text(b["available_income_amount"]),
                "offset_amount": money_text(offset),
                "balance_amount": money_text(b["available_income_amount"] - b["expense_amount"]),
            }
        )

    platforms_out: List[Dict[str, Any]] = []
    for plat in sorted(platform_buckets.keys()):
        p = platform_buckets[plat]
        platforms_out.append(
            {
                "platform": plat,
                "count": p["count"],
                "income_amount": money_text(p["income_amount"]),
                "deduction_amount": money_text(p["deduction_amount"]),
                "net_income_amount": money_text(p["income_amount"] - p["deduction_amount"]),
                "expense_amount": money_text(p["expense_amount"]),
                "deposit_amount": money_text(p["deposit_amount"]),
                "transferred_count": p["transferred_count"],
            }
        )

    open_net_income = open_income_gross_amount - open_platform_deduction_amount
    legacy_expense_total = sum((money(o["expense_amount"]) for o in owners_out), ZERO)
    legacy_income_total = sum((money(o["income_amount"]) for o in owners_out), ZERO)
    legacy_deposit_total = sum((money(o["deposit_amount"]) for o in owners_out), ZERO)
    legacy_avail_income_total = sum((money(o["available_income_amount"]) for o in owners_out), ZERO)
    legacy_offset_total = sum((money(o["offset_amount"]) for o in owners_out), ZERO)
    legacy_balance_total = sum((money(o["balance_amount"]) for o in owners_out), ZERO)

    return {
        "count": len(items),
        "open_count": open_count,
        # 新 4 维看板核心指标
        "open_expense_amount": money_text(open_expense_amount),
        "pending_invoice_expense_amount": money_text(pending_invoice_expense_amount),
        "permanent_no_invoice_expense_amount": money_text(permanent_no_invoice_expense_amount),
        "open_income_gross_amount": money_text(open_income_gross_amount),
        "open_platform_deduction_amount": money_text(open_platform_deduction_amount),
        "open_net_income_amount": money_text(open_net_income),
        "open_available_income_amount": money_text(open_available_income_amount),
        "open_restricted_income_amount": money_text(open_restricted_income_amount),
        "open_deposit_amount": money_text(open_deposit_amount),
        "returned_deposit_amount": money_text(returned_deposit_amount),
        "transferred_count": transferred_count,
        "transferred_amount": money_text(transferred_amount),
        "platforms": platforms_out,
        "available_owners": all_owners_set,
        "available_platforms": all_platforms_set,
        # 向后兼容字段
        "total_amount": money_text(legacy_expense_total),
        "income_amount": money_text(legacy_income_total),
        "expense_amount": money_text(legacy_expense_total),
        "deposit_amount": money_text(legacy_deposit_total),
        "available_income_amount": money_text(legacy_avail_income_total),
        "offset_amount": money_text(legacy_offset_total),
        "balance_amount": money_text(legacy_balance_total),
        "owners": owners_out,
    }
