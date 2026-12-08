# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""年终奖独立单据、双口径个税计提/发放/缴税凭证与银行流水核销服务。"""
from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional

from core.money import ZERO, money, money_text
from db.session import database_url
from services.company_entity_service import get_company_entity_type, pays_corporate_income_tax
from services.database import get_conn
from services.entry_service import save_entry
from services.llm import _uid
from services.salary_iit_service import (
    OWNER_BUSINESS_INCOME_IIT_NOTICE,
    detect_annual_bonus_blind_spot,
    has_used_separate_annual_bonus,
)
from services.salary_service import (
    ACCT_ADMIN_SALARY,
    ACCT_BANK,
    ACCT_IIT_PAYABLE,
    ACCT_PAYROLL_SALARY,
    ACCT_RD_PERSONNEL,
    ACTIVE_VOUCHER_STATUSES,
    _assert_salary_month_in_book_range,
    _csv_rows,
    _employed_in_month,
    _ensure_db_ready as _ensure_salary_db_ready,
    _entry_statuses,
    _find_entry_by_source,
    _fingerprint,
    _line,
    _now_iso,
    _split_pool,
)

SOURCE_AB_ACCRUAL = "annual_bonus_accrual"
SOURCE_AB_PAY = "annual_bonus_pay"
SOURCE_AB_TAX = "annual_bonus_iit"

VALID_TAX_MODES = ("separate", "combined")
BONUS_PAY_KEYWORDS = ("年终奖", "奖金", "工资", "薪资", "薪酬", "代发")
BONUS_TAX_KEYWORDS = ("个税", "个人所得税", "税款", "税务", "扣税")


def _validate_month(month: str) -> str:
    value = str(month or "").strip()
    if len(value) != 7 or value[4] != "-":
        raise ValueError("月份格式应为 YYYY-MM")
    year_part, month_part = value.split("-")
    if not (year_part.isdigit() and month_part.isdigit()):
        raise ValueError("月份格式应为 YYYY-MM")
    mon = int(month_part)
    if mon < 1 or mon > 12:
        raise ValueError("月份应在 01 至 12 之间")
    return value


def _validate_year(fiscal_year: int) -> int:
    year = int(fiscal_year)
    if year < 2000 or year > 2100:
        raise ValueError("年度超出有效范围（2000–2100）")
    return year


def _generation(sheet: Dict[str, Any], column: str) -> int:
    try:
        return max(int(sheet.get(column) or 0), 0)
    except (TypeError, ValueError):
        return 0


async def _bump_generation(conn, sheet: Dict[str, Any], column: str) -> None:
    allowed = {"accrual_generation", "payment_generation", "tax_generation"}
    if column not in allowed:
        raise ValueError("invalid annual bonus generation column")
    next_value = _generation(sheet, column) + 1
    await conn.execute(
        f"UPDATE annual_bonus_sheets SET {column} = ? WHERE id = ?",
        (next_value, sheet["id"]),
    )
    sheet[column] = next_value


async def _ensure_schema() -> None:
    await _ensure_salary_db_ready()
    # PostgreSQL 生产/本地库一律走 Alembic 迁移；仅在 SQLite 测试库补建表，
    # 避免应用角色 solobooks_app 在 public schema 下触碰 DDL。
    if database_url().startswith("postgresql"):
        return
    conn = await get_conn()
    try:
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS annual_bonus_sheets ("
            "  id TEXT PRIMARY KEY,"
            "  company_id TEXT NOT NULL,"
            "  fiscal_year INTEGER NOT NULL,"
            "  batch_no INTEGER NOT NULL DEFAULT 1,"
            "  title TEXT NOT NULL DEFAULT '',"
            "  accrual_month TEXT NOT NULL,"
            "  status TEXT NOT NULL DEFAULT 'draft',"
            "  accrual_voucher_id TEXT,"
            "  payment_voucher_id TEXT,"
            "  tax_paid_voucher_id TEXT,"
            "  tax_settlement_mode TEXT NOT NULL DEFAULT 'separate',"
            "  tax_combined_note TEXT NOT NULL DEFAULT '',"
            "  accrual_generation INTEGER NOT NULL DEFAULT 0,"
            "  payment_generation INTEGER NOT NULL DEFAULT 0,"
            "  tax_generation INTEGER NOT NULL DEFAULT 0,"
            "  created_at TEXT NOT NULL,"
            "  updated_at TEXT NOT NULL,"
            "  UNIQUE(company_id, fiscal_year, batch_no)"
            ")"
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_annual_bonus_sheets_company_year "
            "ON annual_bonus_sheets(company_id, fiscal_year)"
        )
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS annual_bonus_records ("
            "  id TEXT PRIMARY KEY,"
            "  sheet_id TEXT NOT NULL,"
            "  employee_id TEXT NOT NULL,"
            "  employee_name TEXT NOT NULL,"
            "  bonus_amount NUMERIC(20,2) NOT NULL DEFAULT 0.0,"
            "  tax_mode TEXT NOT NULL DEFAULT 'separate',"
            "  personal_tax NUMERIC(20,2) NOT NULL DEFAULT 0.0,"
            "  tax_overridden INTEGER NOT NULL DEFAULT 0,"
            "  net_amount NUMERIC(20,2) NOT NULL DEFAULT 0.0,"
            "  created_at TEXT NOT NULL,"
            "  updated_at TEXT NOT NULL,"
            "  UNIQUE(sheet_id, employee_id)"
            ")"
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_annual_bonus_records_sheet "
            "ON annual_bonus_records(sheet_id)"
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS ix_annual_bonus_records_employee "
            "ON annual_bonus_records(employee_id)"
        )
        await conn.commit()
    finally:
        await conn.close()


async def _sync_sheet_lifecycle(conn, sheet: Dict[str, Any]) -> Dict[str, Any]:
    """按凭证真实状态同步年终奖单据状态，删除草稿/红冲后自动退回可操作态并推进 generation。"""
    company_id = str(sheet["company_id"])
    id_columns = {
        "accrual": "accrual_voucher_id",
        "payment": "payment_voucher_id",
        "tax": "tax_paid_voucher_id",
    }
    generation_columns = {
        "accrual": "accrual_generation",
        "payment": "payment_generation",
        "tax": "tax_generation",
    }
    statuses = await _entry_statuses(
        company_id, [sheet.get(column) for column in id_columns.values()]
    )
    status_of = {
        key: statuses.get(str(sheet.get(column))) if sheet.get(column) else None
        for key, column in id_columns.items()
    }

    updates: dict[str, Any] = {}
    for key, column in id_columns.items():
        if sheet.get(column) and status_of[key] not in ACTIVE_VOUCHER_STATUSES:
            await _bump_generation(conn, sheet, generation_columns[key])
            updates[column] = None
            sheet[column] = None
            status_of[key] = None

    accrual_status = status_of["accrual"]
    payment_status = status_of["payment"]
    if accrual_status == "posted":
        next_status = "paid" if payment_status == "posted" else "accrued"
    elif accrual_status == "pending_review":
        next_status = "pending_review"
    else:
        next_status = "draft"

    if next_status != str(sheet.get("status") or "draft"):
        updates["status"] = next_status
        sheet["status"] = next_status
    if next_status == "draft" and sheet.get("tax_settlement_mode") == "combined_with_salary":
        updates["tax_settlement_mode"] = "separate"
        updates["tax_combined_note"] = ""
        sheet["tax_settlement_mode"] = "separate"
        sheet["tax_combined_note"] = ""

    if updates:
        updates["updated_at"] = _now_iso()
        set_clause = ", ".join(f"{column} = ?" for column in updates)
        await conn.execute(
            f"UPDATE annual_bonus_sheets SET {set_clause} WHERE id = ?",
            [*updates.values(), sheet["id"]],
        )
        await conn.commit()

    sheet["voucherStatuses"] = {
        lookup_id: status_of[key]
        for key, lookup_id in (
            (key, str(sheet.get(column)) if sheet.get(column) else None)
            for key, column in id_columns.items()
        )
        if lookup_id and status_of[key]
    }
    return sheet


async def _load_rd_allocations_map(company_id: str, month: str) -> dict[str, list[dict[str, Any]]]:
    from db.session import session_scope
    from services.rd_allocation_service import get_salary_allocations_in_session

    try:
        async with session_scope() as session:
            allocations = await get_salary_allocations_in_session(session, company_id, month)
    except Exception:
        return {}
    by_emp: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in allocations:
        by_emp[str(item["employeeId"])].append(item)
    return by_emp


async def _enrich_annual_bonus_sheet(
    conn,
    sheet: Dict[str, Any],
    *,
    include_rd: bool = True,
) -> Dict[str, Any]:
    company_id = str(sheet["company_id"])
    records = list(sheet.get("records") or [])
    statuses = sheet.get("voucherStatuses") or await _entry_statuses(
        company_id,
        [
            sheet.get("accrual_voucher_id"),
            sheet.get("payment_voucher_id"),
            sheet.get("tax_paid_voucher_id"),
        ],
    )
    accrual_id = str(sheet.get("accrual_voucher_id") or "")
    payment_id = str(sheet.get("payment_voucher_id") or "")
    tax_id = str(sheet.get("tax_paid_voucher_id") or "")
    accrual_status = statuses.get(accrual_id) if accrual_id else None
    payment_status = statuses.get(payment_id) if payment_id else None
    tax_status = statuses.get(tax_id) if tax_id else None

    cursor_emp = await conn.execute(
        "SELECT id, department, is_owner FROM employees WHERE company_id = ?",
        (company_id,),
    )
    emp_rows = await cursor_emp.fetchall()
    dept_by_emp = {str(r["id"]): str(r["department"] or "") for r in emp_rows}
    owner_by_emp = {str(r["id"]): bool(r["is_owner"]) for r in emp_rows}
    is_non_ltd = not pays_corporate_income_tax(await get_company_entity_type(company_id))

    rd_by_emp: dict[str, list[dict[str, Any]]] = {}
    if include_rd and sheet.get("accrual_month"):
        rd_by_emp = await _load_rd_allocations_map(company_id, str(sheet["accrual_month"]))

    total_bonus = ZERO
    total_tax = ZERO
    total_net = ZERO
    positive_count = 0
    serialized_records: list[Dict[str, Any]] = []

    for rec in records:
        bonus = money(rec.get("bonus_amount") or ZERO, allow_negative=False)
        tax = money(rec.get("personal_tax") or ZERO, allow_negative=False)
        net = money(rec.get("net_amount") or ZERO, allow_negative=False)
        tax_mode = str(rec.get("tax_mode") or "separate")
        if bonus > ZERO:
            positive_count += 1
        total_bonus = money(total_bonus + bonus)
        total_tax = money(total_tax + tax)
        total_net = money(total_net + net)

        emp_id = str(rec["employee_id"])
        emp_allocs = rd_by_emp.get(emp_id, [])
        rd_rate_sum = sum((Decimal(str(a["allocationRate"])) for a in emp_allocs), Decimal("0"))
        owner_exempt = is_non_ltd and owner_by_emp.get(emp_id, False)
        blind_spot = (
            detect_annual_bonus_blind_spot(bonus)
            if (not owner_exempt) and tax_mode == "separate" and bonus > ZERO
            else None
        )
        serialized_records.append({
            "id": str(rec["id"]),
            "sheet_id": str(rec["sheet_id"]),
            "employee_id": emp_id,
            "employee_name": str(rec["employee_name"]),
            "department": dept_by_emp.get(emp_id, ""),
            "bonus_amount": money_text(bonus),
            "tax_mode": tax_mode,
            "personal_tax": money_text(tax),
            "tax_overridden": int(rec.get("tax_overridden") or 0),
            "net_amount": money_text(net),
            "blindSpot": blind_spot,
            "ownerIitExempt": owner_exempt,
            "ownerIitNotice": OWNER_BUSINESS_INCOME_IIT_NOTICE if owner_exempt else "",
            "rdProjectCount": len(emp_allocs),
            "rdAllocationRate": str(rd_rate_sum) if emp_allocs else "0",
            "created_at": rec.get("created_at"),
            "updated_at": rec.get("updated_at"),
        })

    if total_net <= ZERO:
        pay_state = "posted" if payment_status == "posted" else "not_required"
    else:
        pay_state = payment_status or "unpaid"

    settlement_mode = str(sheet.get("tax_settlement_mode") or "separate")
    if settlement_mode == "combined_with_salary":
        tax_state = "settled_combined"
    elif total_tax <= ZERO:
        tax_state = "posted" if tax_status == "posted" else "not_required"
    else:
        tax_state = tax_status or "unpaid"

    out = dict(sheet)
    out.pop("voucherStatuses", None)
    out["fiscal_year"] = int(sheet["fiscal_year"])
    out["batch_no"] = int(sheet["batch_no"])
    out["records"] = serialized_records
    out["totalBonus"] = money_text(total_bonus)
    out["totalTax"] = money_text(total_tax)
    out["totalNet"] = money_text(total_net)
    out["positiveCount"] = positive_count
    out["accrualVoucherStatus"] = accrual_status
    out["paymentVoucherStatus"] = payment_status
    out["taxVoucherStatus"] = tax_status
    out["paymentStatus"] = pay_state
    out["taxPaymentStatus"] = tax_state
    out["taxDue"] = money_text(total_tax)
    out["netPayable"] = money_text(total_net)
    return out


async def _load_sheet_records(conn, sheet_id: str) -> list[Dict[str, Any]]:
    cursor = await conn.execute(
        "SELECT * FROM annual_bonus_records WHERE sheet_id = ? ORDER BY created_at ASC, employee_name ASC",
        (sheet_id,),
    )
    return [dict(r) for r in await cursor.fetchall()]


async def _sync_missing_draft_employees(conn, sheet: Dict[str, Any]) -> list[Dict[str, Any]]:
    """草稿态自动补入新入职且尚未出现在该年终奖批次里的在职员工，不改既有行金额。"""
    records = await _load_sheet_records(conn, str(sheet["id"]))
    if str(sheet.get("status") or "draft") != "draft":
        return records

    company_id = str(sheet["company_id"])
    accrual_month = str(sheet["accrual_month"])
    fiscal_year = int(sheet["fiscal_year"])
    existing_ids = {str(r["employee_id"]) for r in records}

    cursor_emp = await conn.execute(
        "SELECT * FROM employees WHERE company_id = ? AND is_active = 1 ORDER BY created_at ASC",
        (company_id,),
    )
    missing = [
        dict(emp)
        for emp in await cursor_emp.fetchall()
        if str(emp["id"]) not in existing_ids and _employed_in_month(dict(emp), accrual_month)
    ]
    if not missing:
        return records

    used_separate = await has_used_separate_annual_bonus(
        conn,
        company_id,
        [str(e["id"]) for e in missing],
        fiscal_year,
        exclude_sheet_id=str(sheet["id"]),
    )
    now = _now_iso()
    for emp in missing:
        emp_id = str(emp["id"])
        rec_id = f"abrec-{_uid()}"
        mode = "combined" if emp_id in used_separate else "separate"
        await conn.execute(
            "INSERT INTO annual_bonus_records "
            "(id, sheet_id, employee_id, employee_name, bonus_amount, tax_mode, personal_tax, tax_overridden, net_amount, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)",
            (rec_id, sheet["id"], emp_id, emp["name"], ZERO, mode, ZERO, ZERO, now, now),
        )
    await conn.commit()
    return await _load_sheet_records(conn, str(sheet["id"]))


async def list_annual_bonus_sheets(
    company_id: str,
    fiscal_year: Optional[int] = None,
) -> list[Dict[str, Any]]:
    await _ensure_schema()
    conn = await get_conn()
    try:
        if fiscal_year is not None:
            year = _validate_year(fiscal_year)
            cursor = await conn.execute(
                "SELECT * FROM annual_bonus_sheets WHERE company_id = ? AND fiscal_year = ? "
                "ORDER BY batch_no ASC",
                (company_id, year),
            )
        else:
            cursor = await conn.execute(
                "SELECT * FROM annual_bonus_sheets WHERE company_id = ? "
                "ORDER BY fiscal_year DESC, batch_no ASC",
                (company_id,),
            )
        rows = [dict(r) for r in await cursor.fetchall()]
        result: list[Dict[str, Any]] = []
        for sheet in rows:
            sheet = await _sync_sheet_lifecycle(conn, sheet)
            sheet["records"] = await _load_sheet_records(conn, str(sheet["id"]))
            result.append(await _enrich_annual_bonus_sheet(conn, sheet, include_rd=False))
        return result
    finally:
        await conn.close()


async def create_annual_bonus_sheet(
    company_id: str,
    fiscal_year: int,
    *,
    accrual_month: Optional[str] = None,
    title: Optional[str] = None,
) -> Dict[str, Any]:
    await _ensure_schema()
    year = _validate_year(fiscal_year)
    target_month = _validate_month(accrual_month or f"{year:04d}-12")
    if not target_month.startswith(f"{year:04d}-"):
        raise ValueError(f"计提归属月份（{target_month}）必须属于 {year} 年度")

    conn = await get_conn()
    try:
        await _assert_salary_month_in_book_range(conn, company_id, target_month)
        cursor_max = await conn.execute(
            "SELECT COALESCE(MAX(batch_no), 0) AS max_batch "
            "FROM annual_bonus_sheets WHERE company_id = ? AND fiscal_year = ?",
            (company_id, year),
        )
        max_row = await cursor_max.fetchone()
        batch_no = int((max_row["max_batch"] if max_row else 0) or 0) + 1
        clean_title = (title or "").strip() or (
            f"{year}年度年终奖" if batch_no == 1 else f"{year}年度年终奖（第{batch_no}批）"
        )
        sheet_id = f"abs-{_uid()}"
        now = _now_iso()

        await conn.execute(
            "INSERT INTO annual_bonus_sheets "
            "(id, company_id, fiscal_year, batch_no, title, accrual_month, status, "
            " tax_settlement_mode, tax_combined_note, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 'draft', 'separate', '', ?, ?)",
            (sheet_id, company_id, year, batch_no, clean_title, target_month, now, now),
        )

        cursor_emp = await conn.execute(
            "SELECT * FROM employees WHERE company_id = ? AND is_active = 1 ORDER BY created_at ASC",
            (company_id,),
        )
        employees = [
            dict(emp)
            for emp in await cursor_emp.fetchall()
            if _employed_in_month(dict(emp), target_month)
        ]
        used_separate = await has_used_separate_annual_bonus(
            conn, company_id, [str(e["id"]) for e in employees], year
        )
        records: list[Dict[str, Any]] = []
        for emp in employees:
            emp_id = str(emp["id"])
            rec_id = f"abrec-{_uid()}"
            mode = "combined" if emp_id in used_separate else "separate"
            await conn.execute(
                "INSERT INTO annual_bonus_records "
                "(id, sheet_id, employee_id, employee_name, bonus_amount, tax_mode, personal_tax, tax_overridden, net_amount, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)",
                (rec_id, sheet_id, emp_id, emp["name"], ZERO, mode, ZERO, ZERO, now, now),
            )
            records.append({
                "id": rec_id,
                "sheet_id": sheet_id,
                "employee_id": emp_id,
                "employee_name": emp["name"],
                "bonus_amount": ZERO,
                "tax_mode": mode,
                "personal_tax": ZERO,
                "tax_overridden": 0,
                "net_amount": ZERO,
                "created_at": now,
                "updated_at": now,
            })
        await conn.commit()

        sheet = {
            "id": sheet_id,
            "company_id": company_id,
            "fiscal_year": year,
            "batch_no": batch_no,
            "title": clean_title,
            "accrual_month": target_month,
            "status": "draft",
            "accrual_voucher_id": None,
            "payment_voucher_id": None,
            "tax_paid_voucher_id": None,
            "tax_settlement_mode": "separate",
            "tax_combined_note": "",
            "accrual_generation": 0,
            "payment_generation": 0,
            "tax_generation": 0,
            "created_at": now,
            "updated_at": now,
            "records": records,
        }
        return await _enrich_annual_bonus_sheet(conn, sheet)
    finally:
        await conn.close()


async def get_annual_bonus_sheet(company_id: str, sheet_id: str) -> Dict[str, Any]:
    await _ensure_schema()
    is_non_ltd = not pays_corporate_income_tax(await get_company_entity_type(company_id))
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT * FROM annual_bonus_sheets WHERE company_id = ? AND id = ?",
            (company_id, sheet_id),
        )
        row = await cursor.fetchone()
        if not row:
            raise ValueError("年终奖批次不存在")
        sheet = await _sync_sheet_lifecycle(conn, dict(row))
        sheet["records"] = await _sync_missing_draft_employees(conn, sheet)
        return await _enrich_annual_bonus_sheet(conn, sheet)
    finally:
        await conn.close()


async def update_annual_bonus_sheet(
    company_id: str,
    sheet_id: str,
    *,
    title: Optional[str] = None,
    accrual_month: Optional[str] = None,
    records: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    await _ensure_schema()
    is_non_ltd = not pays_corporate_income_tax(await get_company_entity_type(company_id))
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT * FROM annual_bonus_sheets WHERE company_id = ? AND id = ?",
            (company_id, sheet_id),
        )
        row = await cursor.fetchone()
        if not row:
            raise ValueError("年终奖批次不存在")
        sheet = await _sync_sheet_lifecycle(conn, dict(row))
        if sheet["status"] != "draft":
            raise ValueError("仅草稿状态的年终奖批次可修改，请先撤销确认或冲销后重试")

        now = _now_iso()
        sheet_updates: dict[str, Any] = {}
        if title is not None:
            clean_title = title.strip()
            if not clean_title:
                raise ValueError("批次名称不能为空")
            sheet_updates["title"] = clean_title
            sheet["title"] = clean_title
        if accrual_month is not None:
            next_month = _validate_month(accrual_month)
            year_str = f"{int(sheet['fiscal_year']):04d}"
            if not next_month.startswith(f"{year_str}-"):
                raise ValueError(f"计提归属月份（{next_month}）必须属于 {year_str} 年度")
            await _assert_salary_month_in_book_range(conn, company_id, next_month)
            sheet_updates["accrual_month"] = next_month
            sheet["accrual_month"] = next_month
        if sheet_updates:
            sheet_updates["updated_at"] = now
            set_clause = ", ".join(f"{col} = ?" for col in sheet_updates)
            await conn.execute(
                f"UPDATE annual_bonus_sheets SET {set_clause} WHERE id = ?",
                [*sheet_updates.values(), sheet_id],
            )

        if records is not None:
            rec_emp_map: dict[str, str] = {}
            owner_emp_ids: set[str] = set()
            if is_non_ltd:
                cursor_re = await conn.execute(
                    "SELECT id, employee_id FROM annual_bonus_records WHERE sheet_id = ?",
                    (sheet_id,),
                )
                rec_emp_map = {str(r["id"]): str(r["employee_id"]) for r in await cursor_re.fetchall()}
                cursor_owners = await conn.execute(
                    "SELECT id FROM employees WHERE company_id = ? AND is_owner = 1",
                    (company_id,),
                )
                owner_emp_ids = {str(r["id"]) for r in await cursor_owners.fetchall()}
            for item in records:
                rec_id = str(item.get("id") or "")
                if not rec_id:
                    continue
                bonus = money(item.get("bonus_amount") or ZERO, allow_negative=False)
                tax = money(item.get("personal_tax") or ZERO, allow_negative=False)
                if is_non_ltd and rec_emp_map.get(rec_id, "") in owner_emp_ids and tax > ZERO:
                    raise ValueError(
                        "个体工商户/个人独资企业业主年终奖不适用综合所得代扣个税，请将业主个税保持为 0（并入经营所得年度汇算）"
                    )
                tax_mode = str(item.get("tax_mode") or "separate")
                if tax_mode not in VALID_TAX_MODES:
                    raise ValueError("计税方式必须是 separate（单独计税）或 combined（并入综合所得）")
                if tax > bonus:
                    raise ValueError("代扣个税不能大于税前年终奖金额")
                overridden = 1 if (bonus > ZERO and bool(item.get("tax_overridden"))) else 0
                if bonus == ZERO:
                    tax = ZERO
                net = money(bonus - tax)
                await conn.execute(
                    "UPDATE annual_bonus_records "
                    "SET bonus_amount = ?, tax_mode = ?, personal_tax = ?, tax_overridden = ?, net_amount = ?, updated_at = ? "
                    "WHERE id = ? AND sheet_id = ?",
                    (bonus, tax_mode, tax, overridden, net, now, rec_id, sheet_id),
                )

        await conn.commit()
        sheet["records"] = await _load_sheet_records(conn, sheet_id)
        return await _enrich_annual_bonus_sheet(conn, sheet)
    finally:
        await conn.close()


async def delete_draft_annual_bonus_sheet(company_id: str, sheet_id: str) -> bool:
    await _ensure_schema()
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT * FROM annual_bonus_sheets WHERE company_id = ? AND id = ?",
            (company_id, sheet_id),
        )
        row = await cursor.fetchone()
        if not row:
            raise ValueError("年终奖批次不存在")
        sheet = await _sync_sheet_lifecycle(conn, dict(row))
        if sheet["status"] != "draft" or any(
            sheet.get(col) for col in ("accrual_voucher_id", "payment_voucher_id", "tax_paid_voucher_id")
        ):
            raise ValueError("已计提或存在有效凭证的年终奖批次不可删除，请先撤销或红字冲销")
        await conn.execute("DELETE FROM annual_bonus_records WHERE sheet_id = ?", (sheet_id,))
        await conn.execute("DELETE FROM annual_bonus_sheets WHERE id = ? AND company_id = ?", (sheet_id, company_id))
        await conn.commit()
        return True
    finally:
        await conn.close()


async def accrue_annual_bonus_sheet(
    company_id: str,
    user_id: str,
    sheet_id: str,
) -> Dict[str, Any]:
    """确认年终奖并生成计提凭证（沿用计提月已配置的研发工时分摊到 430100101 / 5602001）。"""
    await _ensure_schema()
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT * FROM annual_bonus_sheets WHERE company_id = ? AND id = ?",
            (company_id, sheet_id),
        )
        row = await cursor.fetchone()
        if not row:
            raise ValueError("年终奖批次不存在")
        sheet = await _sync_sheet_lifecycle(conn, dict(row))
        accrual_month = str(sheet["accrual_month"])
        await _assert_salary_month_in_book_range(conn, company_id, accrual_month)
        if sheet["status"] != "draft":
            raise ValueError("该年终奖批次已确认计提或待复核，请勿重复操作")

        records = await _load_sheet_records(conn, sheet_id)
        positive_records = [
            r for r in records if money(r["bonus_amount"], allow_negative=False) > ZERO
        ]
        if not positive_records:
            raise ValueError("年终奖发放总额为 0，请先至少为一名员工填写年终奖金额")

        from services.rd_allocation_service import get_salary_allocations

        rd_allocations = await get_salary_allocations(company_id, user_id, accrual_month)
        allocations_by_emp: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for alloc in rd_allocations:
            allocations_by_emp[str(alloc["employeeId"])].append(alloc)

        rd_debit_lines: list[dict[str, Any]] = []
        admin_bonus = ZERO
        net_total = ZERO
        tax_total = ZERO

        for r in positive_records:
            bonus = money(r["bonus_amount"], allow_negative=False)
            tax = money(r["personal_tax"], allow_negative=False)
            net = money(r["net_amount"], allow_negative=False)
            if net != money(bonus - tax):
                raise ValueError(f"员工“{r['employee_name']}”实发年终奖与税前/个税不一致，请重新保存后重试")

            emp_allocs = allocations_by_emp.get(str(r["employee_id"]), [])
            total_rate = sum((Decimal(str(a["allocationRate"])) for a in emp_allocs), Decimal("0"))
            if emp_allocs and total_rate > Decimal("1"):
                raise ValueError(f"员工“{r['employee_name']}”在 {accrual_month} 的研发工时比例合计超过 100%")

            if emp_allocs and total_rate > Decimal("0"):
                rates = [Decimal(str(a["allocationRate"])) for a in emp_allocs]
                shares = _split_pool(money(bonus * total_rate), rates)
                allocated = money(sum(shares, ZERO))
                for idx, alloc in enumerate(emp_allocs):
                    amount = shares[idx]
                    if amount <= ZERO:
                        continue
                    rd_debit_lines.append({
                        "accountCode": ACCT_RD_PERSONNEL[0],
                        "accountName": ACCT_RD_PERSONNEL[1],
                        "amount": amount,
                        "rdDetail": {
                            "projectId": alloc["projectId"],
                            "expenseType": "personnel",
                            "originalAmount": bonus,
                            "allocationMethod": "timesheet",
                            "allocationBasis": alloc["allocationBasis"],
                            "notes": f"{sheet['title']} · {r['employee_name']}年终奖",
                        },
                    })
                admin_bonus = money(admin_bonus + bonus - allocated)
            else:
                admin_bonus = money(admin_bonus + bonus)

            net_total = money(net_total + net)
            tax_total = money(tax_total + tax)

        debit_lines = list(rd_debit_lines)
        if admin_bonus > ZERO:
            debit_lines.append(_line(ACCT_ADMIN_SALARY, admin_bonus))

        credit_lines: list[dict[str, Any]] = []
        if net_total > ZERO:
            credit_lines.append(_line(ACCT_PAYROLL_SALARY, net_total))
        if tax_total > ZERO:
            credit_lines.append(_line(ACCT_IIT_PAYABLE, tax_total))

        debit_sum = money(sum((money(line["amount"]) for line in debit_lines), ZERO))
        credit_sum = money(sum((money(line["amount"]) for line in credit_lines), ZERO))
        if debit_sum != credit_sum or debit_sum <= ZERO:
            raise ValueError(
                f"年终奖计提凭证借贷不平衡：借 {money_text(debit_sum)} / 贷 {money_text(credit_sum)}"
            )

        year, mon = map(int, accrual_month.split("-"))
        last_day = calendar.monthrange(year, mon)[1]
        occur_date = f"{accrual_month}-{last_day:02d}"
        fp = _fingerprint("annual-bonus-accrual", sheet_id, _generation(sheet, "accrual_generation"))

        voucher_payload = {
            "direction": "expense",
            "amount": debit_sum,
            "title": f"计提{sheet['title']}",
            "category": "人力成本",
            "accountCode": "5602",
            "accountName": "管理费用",
            "occurDate": occur_date,
            "sourceType": SOURCE_AB_ACCRUAL,
            "dedupFingerprint": fp,
            "payer": "company_account",
            "voucherLines": {
                "debit": debit_lines,
                "credit": credit_lines,
            },
            "voucherStatus": "confirmed",
        }

        try:
            posted_entry = await save_entry(
                voucher_payload,
                user_id=user_id,
                company_id=company_id,
                confirm=True,
                trusted_voucher=True,
            )
        except Exception as exc:
            from core.errors import AccountingError

            if not (isinstance(exc, AccountingError) and getattr(exc, "code", "") == "DUPLICATE_SOURCE"):
                raise
            recovered = await _find_entry_by_source(company_id, SOURCE_AB_ACCRUAL, fp)
            if not recovered:
                raise
            posted_entry = {"id": recovered["id"], "voucherStatus": recovered["status"]}

        if posted_entry["voucherStatus"] not in ACTIVE_VOUCHER_STATUSES:
            raise ValueError("年终奖计提凭证未进入已过账/待复核状态，请重试")

        now = _now_iso()
        next_status = "accrued" if posted_entry["voucherStatus"] == "posted" else "pending_review"
        await conn.execute(
            "UPDATE annual_bonus_sheets SET status = ?, accrual_voucher_id = ?, updated_at = ? WHERE id = ?",
            (next_status, posted_entry["id"], now, sheet_id),
        )
        await conn.commit()

        from services.audit_service import log_action

        await log_action(
            company_id,
            user_id,
            "annual_bonus_accrued",
            "annual_bonus_sheet",
            sheet_id,
            {"title": sheet["title"], "accrualMonth": accrual_month, "amount": money_text(debit_sum)},
        )

        sheet["status"] = next_status
        sheet["accrual_voucher_id"] = posted_entry["id"]
        sheet["records"] = records
        sheet.pop("voucherStatuses", None)
        return await _enrich_annual_bonus_sheet(conn, sheet)
    finally:
        await conn.close()


async def unaccrue_annual_bonus_sheet(
    company_id: str,
    user_id: str,
    sheet_id: str,
    *,
    reason: str = "年终奖数据核对有误，冲销重算",
    request_id: str = "",
    include_payments: bool = False,
) -> Dict[str, Any]:
    """撤销年终奖确认 / 级联红字冲销并退回草稿，遵循已过账不可变与期间约束。"""
    await _ensure_schema()
    clean_reason = (reason or "").strip()

    downstream_slots = (
        ("tax_paid_voucher_id", "tax", "年终奖个税缴纳"),
        ("payment_voucher_id", "payment", "年终奖发放"),
    )
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT * FROM annual_bonus_sheets WHERE company_id = ? AND id = ?",
            (company_id, sheet_id),
        )
        row = await cursor.fetchone()
        if not row:
            raise ValueError("年终奖批次不存在")
        sheet = await _sync_sheet_lifecycle(conn, dict(row))
        voucher_statuses = sheet.get("voucherStatuses") or {}
        active_downstream: list[tuple[str, str, str]] = [
            (kind, str(sheet[col]), label)
            for col, kind, label in downstream_slots
            if sheet.get(col) and voucher_statuses.get(str(sheet[col])) in ACTIVE_VOUCHER_STATUSES
        ]
        if active_downstream and not include_payments:
            labels = "、".join(label for _, _, label in reversed(active_downstream))
            raise ValueError(
                f"该批次已存在有效的「{labels}」凭证，请先冲销对应付款凭证或选择连带冲销后再撤销"
            )

        accrual_id = str(sheet.get("accrual_voucher_id") or "")
        if sheet["status"] == "draft" and not accrual_id and not active_downstream:
            sheet["records"] = await _load_sheet_records(conn, sheet_id)
            sheet.pop("voucherStatuses", None)
            enriched = await _enrich_annual_bonus_sheet(conn, sheet)
            enriched["reversalVoucherId"] = None
            enriched["reversedVoucherIds"] = []
            enriched["unmatchedStatementCount"] = 0
            enriched["alreadyDraft"] = True
            return enriched

        if not accrual_id and not active_downstream:
            raise ValueError("未找到年终奖计提凭证，无法撤销")
        if not clean_reason:
            raise ValueError("请填写撤销原因")

        targets: list[tuple[str, str]] = [(kind, vid) for kind, vid, _ in active_downstream]
        if accrual_id:
            targets.append(("accrual", accrual_id))
    finally:
        await conn.close()

    payment_ids = [vid for kind, vid in targets if kind != "accrual"]
    if payment_ids:
        from services.bank_service import _ensure_schema as _ensure_bank_schema

        await _ensure_bank_schema()

    from sqlalchemy import bindparam, text
    from db.session import session_scope
    from services.accounting_core_service import delete_draft, get_journal, reverse_journal
    from services.bank_settlement_service import confirm_statement_match

    req_id = request_id or f"ab-unaccrue-{_uid()}"
    accrual_reversal_id: Optional[str] = None
    reversed_voucher_ids: list[str] = []
    matched_statement_ids: list[str] = []

    async with session_scope() as session:
        if payment_ids:
            target_id_set = {vid for _, vid in targets}
            m_rows = (
                await session.execute(
                    text(
                        "SELECT DISTINCT statement_id FROM bank_statement_matches "
                        "WHERE company_id = :cid AND entry_id IN :eids"
                    ).bindparams(bindparam("eids", expanding=True)),
                    {"cid": company_id, "eids": payment_ids},
                )
            ).fetchall()
            s_rows = (
                await session.execute(
                    text(
                        "SELECT DISTINCT id FROM bank_statements "
                        "WHERE company_id = :cid AND matched_entry_id IN :eids"
                    ).bindparams(bindparam("eids", expanding=True)),
                    {"cid": company_id, "eids": payment_ids},
                )
            ).fetchall()
            matched_statement_ids = list(
                dict.fromkeys([str(r[0]) for r in m_rows if r[0]] + [str(r[0]) for r in s_rows if r[0]])
            )
            for sid in matched_statement_ids:
                other_rows = (
                    await session.execute(
                        text(
                            "SELECT entry_id FROM bank_statement_matches "
                            "WHERE company_id = :cid AND statement_id = :sid"
                        ),
                        {"cid": company_id, "sid": sid},
                    )
                ).fetchall()
                stmt_row = (
                    await session.execute(
                        text(
                            "SELECT matched_entry_id FROM bank_statements "
                            "WHERE company_id = :cid AND id = :sid"
                        ),
                        {"cid": company_id, "sid": sid},
                    )
                ).first()
                associated_ids = {str(r[0]) for r in other_rows if r[0]}
                if stmt_row and stmt_row[0]:
                    associated_ids.add(str(stmt_row[0]))
                foreign_ids = associated_ids - target_id_set - {f"bank-settlement-{sid}"}
                if foreign_ids:
                    raise ValueError(
                        "该年终奖付款凭证与其他账目合并关联在同一笔银行流水上，请先到银行对账页解除关联后再撤销"
                    )
                await confirm_statement_match(
                    session,
                    company_id=company_id,
                    user_id=user_id,
                    statement_id=sid,
                    entry_ids=[],
                    request_id=f"{req_id}-unmatch-{sid}",
                )

        for kind, vid in targets:
            entry = await get_journal(session, vid, company_id=company_id, lock=True)
            if entry.entry_type == "reversal":
                raise ValueError("不允许对冲销凭证再次冲销")
            if entry.status == "posted":
                reversal = await reverse_journal(
                    session,
                    vid,
                    company_id=company_id,
                    user_id=user_id,
                    request_id=f"{req_id}-{kind}",
                    reason=clean_reason,
                    reversal_date=entry.occurred_on,
                )
                reversed_voucher_ids.append(reversal.id)
                if kind == "accrual":
                    accrual_reversal_id = reversal.id
            elif entry.status in {"draft", "pending_review"}:
                await delete_draft(
                    session,
                    vid,
                    company_id=company_id,
                    user_id=user_id,
                    request_id=f"{req_id}-{kind}",
                )

    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT * FROM annual_bonus_sheets WHERE company_id = ? AND id = ?",
            (company_id, sheet_id),
        )
        row = await cursor.fetchone()
        if not row:
            raise ValueError("年终奖批次不存在")
        sheet = await _sync_sheet_lifecycle(conn, dict(row))
        sheet["records"] = await _load_sheet_records(conn, sheet_id)
        sheet.pop("voucherStatuses", None)
        enriched = await _enrich_annual_bonus_sheet(conn, sheet)
        enriched["reversalVoucherId"] = accrual_reversal_id
        enriched["reversedVoucherIds"] = reversed_voucher_ids
        enriched["unmatchedStatementCount"] = len(matched_statement_ids)
        enriched["alreadyDraft"] = False
        return enriched
    finally:
        await conn.close()


async def pay_annual_bonus_sheet(
    company_id: str,
    user_id: str,
    sheet_id: str,
    *,
    pay_date: Optional[str] = None,
) -> Dict[str, Any]:
    """登记年终奖实际发放：借 221101 应付职工薪酬-工资 / 贷 1002 银行存款。"""
    await _ensure_schema()
    pay_occur_date = (pay_date or "").strip() or datetime.now(timezone.utc).date().isoformat()
    try:
        datetime.strptime(pay_occur_date, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("pay_date 格式应为 YYYY-MM-DD") from exc

    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT * FROM annual_bonus_sheets WHERE company_id = ? AND id = ?",
            (company_id, sheet_id),
        )
        row = await cursor.fetchone()
        if not row:
            raise ValueError("年终奖批次不存在")
        sheet = await _sync_sheet_lifecycle(conn, dict(row))
        if sheet["status"] != "accrued":
            raise ValueError("请先确认计提年终奖（且计提凭证需已过账）后再登记发放")
        if sheet.get("payment_voucher_id"):
            raise ValueError("该年终奖批次已发放或发放凭证待复核，请勿重复操作")

        records = await _load_sheet_records(conn, sheet_id)
        net_total = money(sum((money(r["net_amount"]) for r in records), ZERO))
        if net_total <= ZERO:
            raise ValueError("实发年终奖金额为 0，无需生成发放凭证")

        fp = _fingerprint("annual-bonus-pay", sheet_id, _generation(sheet, "payment_generation"))
        voucher_payload = {
            "direction": "expense",
            "amount": net_total,
            "title": f"银行发放{sheet['title']}",
            "category": "人力成本",
            "accountCode": ACCT_PAYROLL_SALARY[0],
            "accountName": ACCT_PAYROLL_SALARY[1],
            "occurDate": pay_occur_date,
            "sourceType": SOURCE_AB_PAY,
            "dedupFingerprint": fp,
            "payer": "company_account",
            "voucherLines": {
                "debit": [_line(ACCT_PAYROLL_SALARY, net_total)],
                "credit": [_line(ACCT_BANK, net_total)],
            },
            "voucherStatus": "confirmed",
        }

        try:
            posted_entry = await save_entry(
                voucher_payload,
                user_id=user_id,
                company_id=company_id,
                confirm=True,
                trusted_voucher=True,
            )
        except Exception as exc:
            from core.errors import AccountingError

            if not (isinstance(exc, AccountingError) and getattr(exc, "code", "") == "DUPLICATE_SOURCE"):
                raise
            recovered = await _find_entry_by_source(company_id, SOURCE_AB_PAY, fp)
            if not recovered:
                raise
            posted_entry = {"id": recovered["id"], "voucherStatus": recovered["status"]}

        if posted_entry["voucherStatus"] not in ACTIVE_VOUCHER_STATUSES:
            raise ValueError("年终奖发放凭证未进入已过账/待复核状态，请重试")

        now = _now_iso()
        next_status = "paid" if posted_entry["voucherStatus"] == "posted" else "accrued"
        await conn.execute(
            "UPDATE annual_bonus_sheets SET status = ?, payment_voucher_id = ?, updated_at = ? WHERE id = ?",
            (next_status, posted_entry["id"], now, sheet_id),
        )
        await conn.commit()

        from services.audit_service import log_action

        await log_action(
            company_id,
            user_id,
            "annual_bonus_paid",
            "annual_bonus_sheet",
            sheet_id,
            {"payDate": pay_occur_date, "amount": money_text(net_total)},
        )

        sheet["status"] = next_status
        sheet["payment_voucher_id"] = posted_entry["id"]
        sheet["records"] = records
        sheet.pop("voucherStatuses", None)
        return await _enrich_annual_bonus_sheet(conn, sheet)
    finally:
        await conn.close()


async def pay_annual_bonus_tax(
    company_id: str,
    user_id: str,
    sheet_id: str,
    *,
    pay_date: Optional[str] = None,
) -> Dict[str, Any]:
    """单独缴纳年终奖代扣个税：借 2221012 应交个人所得税 / 贷 1002 银行存款。"""
    await _ensure_schema()
    pay_occur_date = (pay_date or "").strip() or datetime.now(timezone.utc).date().isoformat()
    try:
        datetime.strptime(pay_occur_date, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("pay_date 格式应为 YYYY-MM-DD") from exc

    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT * FROM annual_bonus_sheets WHERE company_id = ? AND id = ?",
            (company_id, sheet_id),
        )
        row = await cursor.fetchone()
        if not row:
            raise ValueError("年终奖批次不存在")
        sheet = await _sync_sheet_lifecycle(conn, dict(row))
        if sheet["status"] not in ("accrued", "paid"):
            raise ValueError("年终奖计提后才能登记缴纳个税")
        if sheet.get("tax_paid_voucher_id"):
            raise ValueError("该年终奖批次个税已缴纳或待复核，请勿重复操作")
        if sheet.get("tax_settlement_mode") == "combined_with_salary":
            raise ValueError("该批次已标记为随月薪个税合并缴纳，若需单独缴税请先撤销合并标记")

        records = await _load_sheet_records(conn, sheet_id)
        tax_total = money(sum((money(r["personal_tax"]) for r in records), ZERO))
        if tax_total <= ZERO:
            sheet["records"] = records
            return await _enrich_annual_bonus_sheet(conn, sheet)

        fp = _fingerprint("annual-bonus-tax", sheet_id, _generation(sheet, "tax_generation"))
        voucher_payload = {
            "direction": "expense",
            "amount": tax_total,
            "title": f"缴纳{sheet['title']}个人所得税",
            "category": "人力成本",
            "accountCode": ACCT_IIT_PAYABLE[0],
            "accountName": ACCT_IIT_PAYABLE[1],
            "occurDate": pay_occur_date,
            "sourceType": SOURCE_AB_TAX,
            "dedupFingerprint": fp,
            "payer": "company_account",
            "voucherLines": {
                "debit": [_line(ACCT_IIT_PAYABLE, tax_total)],
                "credit": [_line(ACCT_BANK, tax_total)],
            },
            "voucherStatus": "confirmed",
        }

        try:
            posted_entry = await save_entry(
                voucher_payload,
                user_id=user_id,
                company_id=company_id,
                confirm=True,
                trusted_voucher=True,
            )
        except Exception as exc:
            from core.errors import AccountingError

            if not (isinstance(exc, AccountingError) and getattr(exc, "code", "") == "DUPLICATE_SOURCE"):
                raise
            recovered = await _find_entry_by_source(company_id, SOURCE_AB_TAX, fp)
            if not recovered:
                raise
            posted_entry = {"id": recovered["id"], "voucherStatus": recovered["status"]}

        if posted_entry["voucherStatus"] not in ACTIVE_VOUCHER_STATUSES:
            raise ValueError("年终奖个税缴纳凭证未进入已过账/待复核状态，请重试")

        now = _now_iso()
        await conn.execute(
            "UPDATE annual_bonus_sheets SET tax_paid_voucher_id = ?, updated_at = ? WHERE id = ?",
            (posted_entry["id"], now, sheet_id),
        )
        await conn.commit()

        from services.audit_service import log_action

        await log_action(
            company_id,
            user_id,
            "annual_bonus_tax_paid",
            "annual_bonus_sheet",
            sheet_id,
            {"payDate": pay_occur_date, "amount": money_text(tax_total)},
        )

        sheet["tax_paid_voucher_id"] = posted_entry["id"]
        sheet["records"] = records
        sheet.pop("voucherStatuses", None)
        return await _enrich_annual_bonus_sheet(conn, sheet)
    finally:
        await conn.close()


async def mark_annual_bonus_tax_combined(
    company_id: str,
    user_id: str,
    sheet_id: str,
    *,
    note: str = "",
    undo: bool = False,
) -> Dict[str, Any]:
    """标记或撤销「年终奖个税已随同月工资个税合并扣款」，避免留下假未缴待办。"""
    await _ensure_schema()
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT * FROM annual_bonus_sheets WHERE company_id = ? AND id = ?",
            (company_id, sheet_id),
        )
        row = await cursor.fetchone()
        if not row:
            raise ValueError("年终奖批次不存在")
        sheet = await _sync_sheet_lifecycle(conn, dict(row))
        if sheet["status"] not in ("accrued", "paid"):
            raise ValueError("年终奖计提后才可标记个税扣缴方式")
        if sheet.get("tax_paid_voucher_id"):
            raise ValueError("该批次已有独立的个税缴纳凭证，不可切换为合并扣款")

        next_mode = "separate" if undo else "combined_with_salary"
        next_note = "" if undo else ((note or "").strip() or "已随当月工资个税合并申报缴纳")
        now = _now_iso()
        await conn.execute(
            "UPDATE annual_bonus_sheets SET tax_settlement_mode = ?, tax_combined_note = ?, updated_at = ? "
            "WHERE id = ?",
            (next_mode, next_note, now, sheet_id),
        )
        await conn.commit()

        from services.audit_service import log_action

        await log_action(
            company_id,
            user_id,
            "annual_bonus_tax_combined_undo" if undo else "annual_bonus_tax_combined",
            "annual_bonus_sheet",
            sheet_id,
            {"mode": next_mode, "note": next_note},
        )

        sheet["tax_settlement_mode"] = next_mode
        sheet["tax_combined_note"] = next_note
        sheet["records"] = await _load_sheet_records(conn, sheet_id)
        return await _enrich_annual_bonus_sheet(conn, sheet)
    finally:
        await conn.close()


def _annual_bonus_payment_window(accrual_month: str) -> tuple[str, str]:
    """年终奖可在计提当月发，也常延至次年 1–3 月春节前发放：窗口放宽至计提月后 3 个月末。"""
    year, mon = map(int, accrual_month.split("-"))
    start = f"{year:04d}-{mon:02d}-01"
    end_idx = year * 12 + mon + 3
    end_year, end_mon = divmod(end_idx - 1, 12)
    end_mon += 1
    last_day = calendar.monthrange(end_year, end_mon)[1]
    return start, f"{end_year:04d}-{end_mon:02d}-{last_day:02d}"


async def list_annual_bonus_payment_suggestions(company_id: str) -> Dict[str, Any]:
    """识别未核销银行付款流水与已计提年终奖（发放净额 / 单独缴税）的精确金额候选匹配。"""
    await _ensure_schema()
    from services.bank_service import _ensure_schema as _ensure_bank_schema

    await _ensure_bank_schema()
    conn = await get_conn()
    try:
        rows = await (
            await conn.execute(
                "SELECT bsheet.* FROM annual_bonus_sheets bsheet "
                "JOIN journal_entries acc ON acc.id = bsheet.accrual_voucher_id "
                "  AND acc.company_id = bsheet.company_id AND acc.status = 'posted' "
                "WHERE bsheet.company_id = ? "
                "ORDER BY bsheet.fiscal_year DESC, bsheet.batch_no ASC",
                (company_id,),
            )
        ).fetchall()
        suggestions: list[Dict[str, Any]] = []
        used_statement_ids: set[str] = set()

        for row in rows:
            sheet = await _sync_sheet_lifecycle(conn, dict(row))
            records = await _load_sheet_records(conn, str(sheet["id"]))
            net_total = money(sum((money(r["net_amount"]) for r in records), ZERO))
            tax_total = money(sum((money(r["personal_tax"]) for r in records), ZERO))
            accrual_month = str(sheet["accrual_month"])
            start, end = _annual_bonus_payment_window(accrual_month)

            candidates_spec: list[tuple[str, str, Decimal, tuple[str, ...]]] = []
            if not sheet.get("payment_voucher_id") and net_total > ZERO:
                candidates_spec.append(("pay", "年终奖发放", net_total, BONUS_PAY_KEYWORDS))
            if (
                not sheet.get("tax_paid_voucher_id")
                and sheet.get("tax_settlement_mode") != "combined_with_salary"
                and tax_total > ZERO
            ):
                candidates_spec.append(("tax", "年终奖个税", tax_total, BONUS_TAX_KEYWORDS))

            for kind, label, due, keywords in candidates_spec:
                statements = [
                    dict(s)
                    for s in await (
                        await conn.execute(
                            "SELECT id, transaction_date, description, amount "
                            "FROM bank_statements WHERE company_id = ? "
                            "AND (matched_entry_id IS NULL OR matched_entry_id = '') "
                            "AND amount < 0 AND substr(transaction_date, 1, 10) >= ? "
                            "AND substr(transaction_date, 1, 10) <= ? "
                            "AND id NOT IN ("
                            "  SELECT statement_id FROM bank_statement_matches WHERE company_id = ?"
                            ") ORDER BY transaction_date ASC",
                            (company_id, start, end, company_id),
                        )
                    ).fetchall()
                    if str(s["id"]) not in used_statement_ids
                ]
                exact = [s for s in statements if money(abs(money(s["amount"]))) == due]
                if not exact:
                    continue
                kw_matches = [
                    s for s in exact if any(kw in str(s["description"] or "") for kw in keywords)
                ]
                pool = kw_matches or exact
                candidate = pool[0]
                has_kw = candidate in kw_matches
                unique = len(exact) == 1
                confidence = "high" if has_kw and unique else "medium"
                reasons = ["金额精确匹配"]
                reasons.append(f"摘要含{label}关键词" if has_kw else f"摘要未识别到{label}关键词")
                reasons.append(
                    "窗口内同金额流水唯一" if unique else f"窗口内有 {len(exact)} 笔同金额流水，需人工确认"
                )
                used_statement_ids.add(str(candidate["id"]))
                suggestions.append({
                    "sheetId": str(sheet["id"]),
                    "fiscalYear": int(sheet["fiscal_year"]),
                    "batchNo": int(sheet["batch_no"]),
                    "title": str(sheet["title"]),
                    "kind": kind,
                    "label": label,
                    "amount": money_text(due),
                    "payDate": str(candidate["transaction_date"])[:10],
                    "confidence": confidence,
                    "reason": "；".join(reasons),
                    "statement": {
                        "id": str(candidate["id"]),
                        "date": str(candidate["transaction_date"])[:10],
                        "description": str(candidate["description"] or ""),
                        "amount": money_text(money(candidate["amount"])),
                    },
                })
        return {"total": len(suggestions), "suggestions": suggestions}
    finally:
        await conn.close()


async def apply_annual_bonus_payment_from_statement(
    company_id: str,
    user_id: str,
    sheet_id: str,
    kind: str,
    statement_id: str,
    request_id: str,
) -> Dict[str, Any]:
    """确认银行付款流水对应年终奖发放或个税缴纳：生成凭证并按流水日期核销。"""
    if kind not in ("pay", "tax"):
        raise ValueError("kind 必须是 pay 或 tax")
    await _ensure_schema()
    from services.bank_service import _ensure_schema as _ensure_bank_schema

    await _ensure_bank_schema()
    conn = await get_conn()
    try:
        sheet_row = await (
            await conn.execute(
                "SELECT * FROM annual_bonus_sheets WHERE company_id = ? AND id = ?",
                (company_id, sheet_id),
            )
        ).fetchone()
        if not sheet_row:
            raise ValueError("年终奖批次不存在")
        sheet = await _sync_sheet_lifecycle(conn, dict(sheet_row))
        if sheet["status"] not in ("accrued", "paid"):
            raise ValueError("年终奖计提凭证过账后才可核销流水")
        if kind == "pay" and sheet.get("payment_voucher_id"):
            raise ValueError("该年终奖批次已发放，请勿重复核销")
        if kind == "tax" and (
            sheet.get("tax_paid_voucher_id") or sheet.get("tax_settlement_mode") == "combined_with_salary"
        ):
            raise ValueError("该年终奖批次个税已缴或已标记合并缴纳")

        stmt_row = await (
            await conn.execute(
                "SELECT id, transaction_date, amount, matched_entry_id "
                "FROM bank_statements WHERE company_id = ? AND id = ?",
                (company_id, statement_id),
            )
        ).fetchone()
        if not stmt_row:
            raise ValueError("银行流水不存在")
        stmt = dict(stmt_row)
        if stmt.get("matched_entry_id"):
            raise ValueError("该银行流水已匹配其他账目")
        stmt_amount = money(stmt["amount"])
        if stmt_amount >= ZERO:
            raise ValueError("年终奖发放/缴税只能匹配银行付款流水（金额为负）")

        records = await _load_sheet_records(conn, sheet_id)
        expected = money(
            sum((money(r["net_amount"] if kind == "pay" else r["personal_tax"]) for r in records), ZERO)
        )
        if expected <= ZERO:
            raise ValueError("对应应发/应缴金额为 0，无需核销")
        if money(abs(stmt_amount)) != expected:
            raise ValueError(
                f"流水金额 {money_text(abs(stmt_amount))} 与应付金额 {money_text(expected)} 不一致"
            )
        tx_date = str(stmt["transaction_date"])[:10]
        win_start, win_end = _annual_bonus_payment_window(str(sheet["accrual_month"]))
        if not (win_start <= tx_date <= win_end):
            raise ValueError(f"流水日期 {tx_date} 不在年终奖发放窗口 {win_start} 至 {win_end} 内")
    finally:
        await conn.close()

    updated = (
        await pay_annual_bonus_sheet(company_id, user_id, sheet_id, pay_date=tx_date)
        if kind == "pay"
        else await pay_annual_bonus_tax(company_id, user_id, sheet_id, pay_date=tx_date)
    )
    entry_col = "payment_voucher_id" if kind == "pay" else "tax_paid_voucher_id"
    entry_id = str(updated.get(entry_col) or "")
    result = {**updated, "statementId": statement_id, "linked": False}
    if not entry_id:
        return {**result, "linkError": "未生成有效凭证 ID"}

    from db.session import session_scope
    from services.bank_settlement_service import confirm_statement_match

    try:
        async with session_scope() as session:
            await confirm_statement_match(
                session,
                company_id=company_id,
                user_id=user_id,
                statement_id=statement_id,
                entry_ids=[entry_id],
                request_id=request_id,
            )
    except Exception as exc:
        return {**result, "linkError": str(exc)}
    return {**result, "linked": True}


async def export_annual_bonus_sheet_csv(company_id: str, sheet_id: str) -> tuple[str, str]:
    """导出整批年终奖发放明细表 CSV。"""
    sheet = await get_annual_bonus_sheet(company_id, sheet_id)
    records = sheet.get("records") or []
    header = ["姓名", "部门", "税前年终奖", "计税方式", "代扣个税", "实发到手", "手工调整个税"]
    rows: list[list[Any]] = [
        [f"{sheet['title']}（计提归属 {sheet['accrual_month']}）"],
        [],
        header,
    ]
    for rec in records:
        mode_label = "单独计税" if rec["tax_mode"] == "separate" else "并入综合所得"
        rows.append([
            rec["employee_name"],
            rec.get("department") or "",
            money_text(rec["bonus_amount"]),
            mode_label,
            money_text(rec["personal_tax"]),
            money_text(rec["net_amount"]),
            "是" if rec.get("tax_overridden") else "否",
        ])
    rows.append([
        "合计",
        f"{sheet.get('positiveCount', 0)} 人有奖 / {len(records)} 人",
        sheet["totalBonus"],
        "",
        sheet["totalTax"],
        sheet["totalNet"],
        "",
    ])
    filename = f"年终奖-{sheet['fiscal_year']}-第{sheet['batch_no']}批.csv"
    return _csv_rows(rows), filename


async def export_annual_bonus_slip_csv(
    company_id: str,
    sheet_id: str,
    record_id: str,
) -> tuple[str, str]:
    """导出单人年终奖明细条 CSV。"""
    sheet = await get_annual_bonus_sheet(company_id, sheet_id)
    target = next((r for r in (sheet.get("records") or []) if r["id"] == record_id), None)
    if not target:
        raise ValueError("年终奖明细记录不存在")
    mode_label = "全年一次性奖金单独计税" if target["tax_mode"] == "separate" else "并入当年综合所得"
    rows: list[list[Any]] = [
        [f"{sheet['title']} · 个人明细条"],
        [],
        ["姓名", target["employee_name"]],
        ["部门", target.get("department") or ""],
        ["计提归属月份", sheet["accrual_month"]],
        [],
        ["项目", "金额 / 说明"],
        ["税前年终奖", money_text(target["bonus_amount"])],
        ["计税口径", mode_label],
        ["代扣个税", money_text(target["personal_tax"])],
        ["实发到手", money_text(target["net_amount"])],
    ]
    filename = f"年终奖明细-{sheet['fiscal_year']}-{target['employee_name']}.csv"
    return _csv_rows(rows), filename
