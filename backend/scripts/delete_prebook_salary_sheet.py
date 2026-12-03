#!/usr/bin/env python
# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""删除账套启用月之前误建的工资表（一次性数据修复，默认 dry-run）。

背景：工资服务此前没有校验账套启用日期（startDate），2026-10-01 启用的账套
仍能建出 2026-09 工资表。业务在银行页/结账里不可见，属于记账范围外数据。
限制已在 salary_service 中补齐（建表/修改/计提/发放均拒绝启用前月份），
本脚本只清掉限制生效前已经建出来的存量草稿。

安全边界（任一不满足即中止，不做任何写入）：
  - 工资表必须落在启用日期所在月之前；
  - 状态必须是 draft，且五个凭证字段全为空；
  - 不能有任何 journal_entries 引用该工资表 id；
  - 该月不能有研发工资分摊（rd_salary_allocations）。

动作（--apply 才落库，幂等）：
  1. 删除该工资表的 salary_records；
  2. 删除 salary_sheets 行；
  3. 前后打印完整证据。

用法::

    cd backend && venv/bin/python scripts/delete_prebook_salary_sheet.py
    cd backend && venv/bin/python scripts/delete_prebook_salary_sheet.py --apply
    cd backend && venv/bin/python scripts/delete_prebook_salary_sheet.py \
        --company c_xxx --month 2026-09 --apply
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

try:
    from dotenv import load_dotenv

    load_dotenv(BACKEND_DIR / ".env")
except ImportError:  # python-dotenv 缺失时沿用进程环境变量
    pass

from sqlalchemy import text  # noqa: E402

from db.session import get_engine  # noqa: E402

DEFAULT_COMPANY = "c_c8299547df92"
DEFAULT_MONTH = "2026-09"
VOUCHER_FIELDS = (
    "accrual_voucher_id",
    "payment_voucher_id",
    "ss_paid_voucher_id",
    "hf_paid_voucher_id",
    "tax_paid_voucher_id",
)


def _payload(raw: object) -> dict:
    try:
        return json.loads(raw) if isinstance(raw, str) else dict(raw or {})
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}


async def _load_state(conn, company_id: str, month: str) -> dict:
    company_row = (
        await conn.execute(
            text("SELECT payload FROM auth_companies WHERE company_id = :cid"),
            {"cid": company_id},
        )
    ).fetchone()
    if company_row is None:
        raise SystemExit(f"账套 {company_id} 不存在")
    start_date = str(_payload(company_row[0]).get("startDate") or "").strip()

    sheet_rows = (
        await conn.execute(
            text("SELECT * FROM salary_sheets WHERE company_id = :cid AND month = :month"),
            {"cid": company_id, "month": month},
        )
    ).mappings().all()
    sheets = []
    for row in sheet_rows:
        sheet = dict(row)
        record_rows = (
            await conn.execute(
                text(
                    "SELECT id, employee_name, base_salary, net_salary "
                    "FROM salary_records WHERE sheet_id = :sid ORDER BY id"
                ),
                {"sid": sheet["id"]},
            )
        ).mappings().all()
        sheet["records"] = [dict(r) for r in record_rows]
        sheets.append(sheet)

    journal_refs = (
        await conn.execute(
            text(
                "SELECT id, status, period_start FROM journal_entries "
                "WHERE company_id = :cid AND metadata::text LIKE :pat"
            ),
            {"cid": company_id, "pat": f"%{sheet_rows[0]['id'] if sheet_rows else '__none__'}%"},
        )
    ).mappings().all()

    rd_alloc_rows = (
        await conn.execute(
            text(
                "SELECT id, employee_id, project_id, allocation_rate "
                "FROM rd_salary_allocations WHERE company_id = :cid AND month = :month"
            ),
            {"cid": company_id, "month": month},
        )
    ).mappings().all()

    return {
        "companyId": company_id,
        "month": month,
        "bookStartDate": start_date,
        "sheets": sheets,
        "journalReferences": [dict(r) for r in journal_refs],
        "rdAllocations": [dict(r) for r in rd_alloc_rows],
    }


def _check(state: dict) -> None:
    start = state["bookStartDate"][:7]
    if not start:
        raise SystemExit("账套没有启用日期 startDate，脚本拒绝猜测范围")
    if state["month"] >= start:
        raise SystemExit(
            f"{state['month']} 不早于启用月 {start}，不属于本脚本的处理范围"
        )
    if not state["sheets"]:
        return  # 幂等：已经清理过
    if len(state["sheets"]) != 1:
        raise SystemExit(f"意外命中 {len(state['sheets'])} 张工资表，拒绝批量处理")
    sheet = state["sheets"][0]
    if str(sheet.get("status")) != "draft":
        raise SystemExit(f"工资表状态为 {sheet.get('status')}，不是草稿，拒绝删除")
    dirty = [field for field in VOUCHER_FIELDS if sheet.get(field)]
    if dirty:
        raise SystemExit(f"工资表已挂凭证 {dirty}，拒绝删除")
    if state["journalReferences"]:
        raise SystemExit("已有凭证引用该工资表，拒绝删除")
    if state["rdAllocations"]:
        raise SystemExit("该月存在研发工资分摊，先人工确认后再清理")


async def _apply(conn, state: dict) -> None:
    sheet = state["sheets"][0]
    await conn.execute(
        text("DELETE FROM salary_records WHERE sheet_id = :sid"), {"sid": sheet["id"]}
    )
    await conn.execute(
        text("DELETE FROM salary_sheets WHERE id = :sid"), {"sid": sheet["id"]}
    )


async def main() -> int:
    parser = argparse.ArgumentParser(description="删除启用月之前误建的工资表（默认 dry-run）")
    parser.add_argument("--company", default=DEFAULT_COMPANY)
    parser.add_argument("--month", default=DEFAULT_MONTH)
    parser.add_argument("--apply", action="store_true", help="真正落库；缺省只打印计划")
    args = parser.parse_args()

    engine = get_engine()
    async with engine.begin() as conn:
        before = await _load_state(conn, args.company, args.month)
        _check(before)
        print("== 改前 ==")
        print(json.dumps(before, ensure_ascii=False, indent=2, default=str))
        if not before["sheets"]:
            print("工资表不存在，无需处理（幂等）")
            return 0
        if not args.apply:
            print("\n[dry-run] 未写入。确认无误后加 --apply 执行。")
            return 0
        await _apply(conn, before)

    async with engine.begin() as conn:
        after = await _load_state(conn, args.company, args.month)
        print("\n== 改后 ==")
        print(json.dumps(after, ensure_ascii=False, indent=2, default=str))
        if after["sheets"]:
            raise SystemExit("删除后仍能读到工资表，请检查")
    print("\n已删除：启用月之前的草稿工资表及其工资记录。")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
