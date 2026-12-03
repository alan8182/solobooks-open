# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""诊断/修复：研发归集明细「委外研发费」的境内/境外标志（is_overseas）。

背景：``rd_journal_line_details`` 新增 ``is_overseas`` 列（方案 B，存量行零改值），
默认 False＝委托境内。真实委托境外研发的存量行需要人工确认后翻 flag——
境外加计另受「境内符合条件研发费用×2/3」限额约束，漏标会导致多算加计。

用法::

    # 只读诊断（默认）：列出全部委外研发行及当前标志
    cd backend && ./venv/Scripts/python.exe scripts/diagnose_rd_outsourced.py
    cd backend && ./venv/Scripts/python.exe scripts/diagnose_rd_outsourced.py --company c_xxx

    # 翻境外标志（默认 dry-run，--execute 才写库）
    cd backend && ./venv/Scripts/python.exe scripts/diagnose_rd_outsourced.py \
        --company c_xxx --set-overseas <journal_line_id1,journal_line_id2> --execute

    # 回滚最近一次 --execute
    cd backend && ./venv/Scripts/python.exe scripts/diagnose_rd_outsourced.py --restore --backup <备份json>

行为：
- 只动显式给定的 journal_line_id，逐条校验：存在、归属主体、expense_type=outsourced
- --execute 前先把改前状态备份到 data/backups/*.json（--restore 可原样恢复）
- 幂等：已是境外标志的行跳过，0 改动
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

try:
    from dotenv import load_dotenv

    load_dotenv(BACKEND_DIR / ".env")
except ImportError:  # python-dotenv 缺失时沿用进程环境变量
    pass

from sqlalchemy import select  # noqa: E402

from core.money import money_text  # noqa: E402
from db.models import JournalEntry, JournalLine, RdJournalLineDetail, RdProject  # noqa: E402
from db.session import session_scope  # noqa: E402

BACKUP_DIR = BACKEND_DIR / "data" / "backups"


async def _load_rows(session: Any, company_id: str | None) -> list[dict[str, Any]]:
    stmt = (
        select(RdJournalLineDetail, RdProject, JournalLine, JournalEntry)
        .join(RdProject, RdProject.id == RdJournalLineDetail.project_id)
        .join(JournalLine, JournalLine.id == RdJournalLineDetail.journal_line_id)
        .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
        .where(
            RdJournalLineDetail.expense_type == "outsourced",
            JournalLine.direction == "debit",
        )
        .order_by(JournalEntry.occurred_on, JournalEntry.voucher_no)
    )
    if company_id:
        stmt = stmt.where(RdJournalLineDetail.company_id == company_id)
    rows = (await session.execute(stmt)).all()
    return [
        {
            "journal_line_id": detail.journal_line_id,
            "company_id": detail.company_id,
            "projectCode": project.code,
            "projectName": project.name,
            "date": str(entry.occurred_on),
            "voucherNo": entry.voucher_no or "",
            "summary": entry.summary or "",
            "rdAmount": money_text(detail.rd_amount),
            "isOverseas": bool(detail.is_overseas),
        }
        for detail, project, line, entry in rows
    ]


def _print_rows(rows: list[dict[str, Any]]) -> None:
    print(f"== 委外研发行（expense_type=outsourced）共 {len(rows)} 条 ==")
    for row in rows:
        flag = "境外" if row["isOverseas"] else "境内"
        print(
            f"  - {row['date']} {row['voucherNo']} | {row['projectCode']} {row['projectName']}"
            f" | {row['rdAmount']} 元 | 当前={flag} | id={row['journal_line_id']}"
        )
        if row["summary"]:
            print(f"      摘要：{row['summary'][:80]}")


async def diagnose(company_id: str | None) -> None:
    async with session_scope() as session:
        rows = await _load_rows(session, company_id)
    _print_rows(rows)
    overseas = [row for row in rows if row["isOverseas"]]
    domestic = [row for row in rows if not row["isOverseas"]]
    print("\n== 结论 ==")
    print(f"  委托境内（is_overseas=False）：{len(domestic)} 条")
    print(f"  委托境外（is_overseas=True）：{len(overseas)} 条")
    if rows and not overseas:
        print("  提示：全部按境内默认落地。真实委托境外研发的行请用 --set-overseas 翻标志；")
        print("        判断依据：往来单位/摘要是否为境外机构、是否涉及对外支付。")


async def set_overseas(company_id: str, journal_line_ids: list[str], execute: bool) -> None:
    async with session_scope() as session:
        details = (await session.execute(
            select(RdJournalLineDetail).where(RdJournalLineDetail.journal_line_id.in_(journal_line_ids))
        )).scalars().all()
        by_id = {detail.journal_line_id: detail for detail in details}
        missing = [id_ for id_ in journal_line_ids if id_ not in by_id]
        if missing:
            raise SystemExit(f"中止：以下 journal_line_id 不存在：{missing}")
        for id_ in journal_line_ids:
            detail = by_id[id_]
            if detail.company_id != company_id:
                raise SystemExit(f"中止：{id_} 归属 {detail.company_id}，与 --company {company_id} 不符")
            if detail.expense_type != "outsourced":
                raise SystemExit(f"中止：{id_} 费用类别为 {detail.expense_type}，只有委外研发行能翻境外标志")

        changes = [by_id[id_] for id_ in journal_line_ids if not by_id[id_].is_overseas]
        skipped = len(journal_line_ids) - len(changes)
        if not changes:
            print("全部目标行已是境外标志，幂等：0 改动。")
            return

        print(f"将改 {len(changes)} 行（跳过已是境外 {skipped} 行）：")
        backup: list[dict[str, Any]] = []
        for detail in changes:
            print(f"  - {detail.journal_line_id}：is_overseas False → True")
            backup.append({"journal_line_id": detail.journal_line_id, "is_overseas": False})

        if not execute:
            print("\ndry-run：未写库。确认无误后加 --execute 执行。")
            return

        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        backup_path = BACKUP_DIR / f"rd_outsourced_flags_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        backup_path.write_text(json.dumps(backup, ensure_ascii=False, indent=2), encoding="utf-8")
        for detail in changes:
            detail.is_overseas = True
        await session.flush()
        print(f"\n完成。改前 → 改后：境外标志行 {len(journal_line_ids) - len(changes)} → {len(journal_line_ids)} 条。")
        print(f"改前状态已备份：{backup_path}（--restore --backup {backup_path.name} 可回滚）")


async def restore(backup_path: Path) -> None:
    payload = json.loads(backup_path.read_text(encoding="utf-8"))
    async with session_scope() as session:
        restored = 0
        for item in payload:
            detail = await session.get(RdJournalLineDetail, item["journal_line_id"])
            if detail is None:
                print(f"  - 跳过（不存在）：{item['journal_line_id']}")
                continue
            if detail.is_overseas == item["is_overseas"]:
                print(f"  - 跳过（已是目标值）：{item['journal_line_id']}")
                continue
            detail.is_overseas = item["is_overseas"]
            restored += 1
        await session.flush()
    print(f"\n回滚完成：恢复 {restored} 行。")


def main() -> None:
    parser = argparse.ArgumentParser(description="研发委外行境内/境外标志诊断与修复")
    parser.add_argument("--company", default=None, help="企业 ID（--set-overseas 时必填）")
    parser.add_argument("--set-overseas", default=None, help="要翻成境外的 journal_line_id，逗号分隔")
    parser.add_argument("--execute", action="store_true", help="实际执行（默认 dry-run）")
    parser.add_argument("--restore", action="store_true", help="从备份 JSON 回滚")
    parser.add_argument("--backup", default=None, help="回滚用的备份 JSON 路径")
    args = parser.parse_args()

    if args.restore:
        if not args.backup:
            raise SystemExit("--restore 需要配合 --backup <json>")
        asyncio.run(restore(Path(args.backup)))
        return
    if args.set_overseas:
        if not args.company:
            raise SystemExit("--set-overseas 必须配合 --company（逐条校验归属主体）")
        ids = [part.strip() for part in args.set_overseas.split(",") if part.strip()]
        asyncio.run(set_overseas(args.company, ids, execute=args.execute))
        return
    asyncio.run(diagnose(args.company))


if __name__ == "__main__":
    main()
