# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""把「老板私账对账单」Excel 导入指定公司的私账台账。

用法（默认 dry-run，只打印计划，不写库）::

    .venv313/bin/python scripts/import_private_expenses.py \
        --file ~/Downloads/老板私账对账单_全部_2026-12-01.xlsx \
        --company 芥子星辰

    # 确认无误后执行
    .venv313/bin/python scripts/import_private_expenses.py ... --apply

幂等键：company_id + occur_date + title + amount + direction。
重复执行会跳过已存在的记录，不会产生重复私账。
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Tuple

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import config  # noqa: E402,F401  - 触发 backend/.env 加载
import openpyxl  # noqa: E402

from services.database import get_conn  # noqa: E402
from services.private_expense_service import create_expense  # noqa: E402

SHEET = "私账收支明细"
EXPENSE_TYPE = "老板垫付"
INCOME_TYPE = "私户代收"
DEPOSIT_CATEGORY = "押金保证金"

# Excel 表头 → 内部字段
COL_DATE = "发生日期"
COL_TYPE = "收支类型"
COL_TITLE = "事由"
COL_OWNER = "归属人"
COL_ACCOUNT = "收付渠道/账户"
COL_AMOUNT = "金额"
COL_CATEGORY = "收支分类"
COL_INVOICE = "发票与冲销状态"
COL_ENTRY = "关联公账凭证/说明"
COL_MEMO = "备注"


def _date_text(value: Any) -> str:
    if isinstance(value, (datetime, date)):
        return value.strftime("%Y-%m-%d")
    return str(value or "").strip()[:10]


def _amount(value: Any) -> Decimal:
    if value is None or str(value).strip() == "":
        raise ValueError("金额为空")
    return abs(Decimal(str(value))).quantize(Decimal("0.01"))


def _invoice_status(value: Any) -> str:
    text = str(value or "").strip()
    if "无票" in text or text in ("", "无发票"):
        return "no_invoice"
    if "代开" in text or "替代" in text:
        return "substitute"
    if "有票" in text or "已开" in text:
        return "has_invoice"
    return "no_invoice"


def _platform(title: str, account: str) -> str:
    hay = f"{title} {account}"
    if "小红书" in hay:
        return "小红书"
    low = title.lower()
    if any(k in low for k in ("claude", "gpt", "openai", "cursor", "midjourney", "gemini")):
        return "海外订阅"
    return ""


def _build_payload(row: Dict[str, Any]) -> Dict[str, Any]:
    biz_type = str(row.get(COL_TYPE) or "").strip()
    category = str(row.get(COL_CATEGORY) or "").strip()
    title = str(row.get(COL_TITLE) or "").strip()
    account = str(row.get(COL_ACCOUNT) or "").strip()
    memo = str(row.get(COL_MEMO) or "").strip()
    invoice_status = _invoice_status(row.get(COL_INVOICE))

    if biz_type == EXPENSE_TYPE:
        record_type = "deposit" if category == DEPOSIT_CATEGORY else "expense"
    elif biz_type == INCOME_TYPE:
        record_type = "deposit" if category == DEPOSIT_CATEGORY else "income"
    else:
        raise ValueError(f"未知收支类型：{biz_type}")

    direction = "income" if record_type == "income" else "expense"

    if record_type == "deposit":
        is_available = False
        tax_expectation = "not_applicable"
    elif record_type == "income":
        is_available = "保证金" not in account and "待结算" not in account
        tax_expectation = "not_applicable"
    else:
        is_available = True
        if category == "AI/软件订阅" or "无法开发票" in memo:
            tax_expectation = "permanent_no_invoice"
        else:
            tax_expectation = "pending_invoice"

    return {
        "title": title,
        "amount": _amount(row.get(COL_AMOUNT)),
        "direction": direction,
        "record_type": record_type,
        "platform": _platform(title, account),
        "category": category,
        "occur_date": _date_text(row.get(COL_DATE)),
        "payer": "",
        "owner_name": str(row.get(COL_OWNER) or "本人").strip() or "本人",
        "private_account": account,
        "is_available": is_available,
        "memo": memo,
        "invoice_status": invoice_status,
        "tax_deduct_expectation": tax_expectation,
        "settlement_status": "open",
        "linked_entry_id": "",
        "linked_voucher_no": "",
        "settled_at": "",
        "settled_note": "",
    }


def _read_rows(path: Path) -> List[Dict[str, Any]]:
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    if SHEET not in wb.sheetnames:
        raise SystemExit(f"找不到工作表「{SHEET}」，实际：{wb.sheetnames}")
    rows = list(wb[SHEET].iter_rows(values_only=True))
    header = [str(v or "").strip() for v in rows[0]]
    result: List[Dict[str, Any]] = []
    for raw in rows[1:]:
        if not any(v not in (None, "") for v in raw):
            continue
        result.append({h: v for h, v in zip(header, raw) if h})
    return result


async def _resolve_company(company: str) -> Tuple[str, str]:
    """按公司名或 id 找 company_id 与 owner_user_id。"""
    conn = await get_conn()
    try:
        cur = await conn.execute(
            "SELECT company_id, owner_user_id, payload->>'name' AS name "
            "FROM auth_companies "
            "WHERE company_id = ? OR payload->>'name' LIKE ? "
            "ORDER BY created_at",
            (company, f"%{company}%"),
        )
        rows = await cur.fetchall()
    finally:
        await conn.close()
    if not rows:
        raise SystemExit(f"找不到公司：{company}")
    if len(rows) > 1:
        names = "\n".join(f"  {r['company_id']}  {r['name']}" for r in rows)
        raise SystemExit(f"公司名匹配到多条，请用 company_id 指定：\n{names}")
    return str(rows[0]["company_id"]), str(rows[0]["owner_user_id"])


async def _existing_keys(company_id: str) -> set[Tuple[str, str, str, str]]:
    conn = await get_conn()
    try:
        cur = await conn.execute(
            "SELECT occur_date, title, amount, direction FROM private_expenses WHERE company_id = ?",
            (company_id,),
        )
        rows = await cur.fetchall()
    finally:
        await conn.close()
    return {
        (
            str(r["occur_date"] or ""),
            str(r["title"] or ""),
            format(Decimal(str(r["amount"])).quantize(Decimal("0.01")), "f"),
            str(r["direction"] or ""),
        )
        for r in rows
    }


def _key(payload: Dict[str, Any]) -> Tuple[str, str, str, str]:
    return (
        payload["occur_date"],
        payload["title"],
        format(payload["amount"], "f"),
        payload["direction"],
    )


async def main() -> None:
    parser = argparse.ArgumentParser(description="导入老板私账对账单 Excel")
    parser.add_argument("--file", required=True, help="xlsx 路径")
    parser.add_argument("--company", required=True, help="公司名或 company_id")
    parser.add_argument("--apply", action="store_true", help="真正写库；缺省只做 dry-run")
    args = parser.parse_args()

    path = Path(args.file).expanduser()
    if not path.exists():
        raise SystemExit(f"文件不存在：{path}")

    company_id, user_id = await _resolve_company(args.company)
    rows = _read_rows(path)
    payloads = [_build_payload(r) for r in rows]
    existing = await _existing_keys(company_id)

    print(f"公司：{args.company}  ({company_id})")
    print(f"文件：{path}")
    print(f"Excel 明细：{len(payloads)} 笔；库内已有：{len(existing)} 笔")
    print("-" * 100)

    to_insert: List[Dict[str, Any]] = []
    for p in payloads:
        status = "跳过(已存在)" if _key(p) in existing else "待导入"
        print(
            f"[{status}] {p['occur_date']}  {p['direction']:7s} {p['record_type']:17s} "
            f"{p['amount']:>10}  {p['title']}  ({p['owner_name']} / {p['private_account']})"
        )
        if status == "待导入":
            to_insert.append(p)

    print("-" * 100)
    expense = sum((p["amount"] for p in to_insert if p["record_type"] == "expense"), Decimal("0"))
    income = sum((p["amount"] for p in to_insert if p["record_type"] == "income"), Decimal("0"))
    deposit = sum((p["amount"] for p in to_insert if p["record_type"] == "deposit"), Decimal("0"))
    print(
        f"待导入 {len(to_insert)} 笔：支出 {expense} / 收入 {income} / 押金 {deposit}"
    )

    if not args.apply:
        print("\n[dry-run] 未写库。确认无误后加 --apply 执行。")
        return

    inserted = 0
    for p in to_insert:
        await create_expense(company_id, user_id, p)
        inserted += 1
    print(f"\n[apply] 已导入 {inserted} 笔，跳过 {len(payloads) - inserted} 笔。")


if __name__ == "__main__":
    asyncio.run(main())
