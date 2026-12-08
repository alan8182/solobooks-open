# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""只读诊断：研发资本化支出（4301002）归集状态、自研无形资产对照与项目阶段冲突检查。

用法::

    cd backend && ./venv/Scripts/python.exe scripts/diagnose_rd_capitalized.py
    cd backend && ./venv/Scripts/python.exe scripts/diagnose_rd_capitalized.py --company c_xxx
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

try:
    from dotenv import load_dotenv

    load_dotenv(BACKEND_DIR / ".env")
except ImportError:
    pass

from sqlalchemy import select  # noqa: E402

from core.money import ZERO, money, money_text  # noqa: E402
from db.models import (  # noqa: E402
    IntangibleAsset,
    JournalEntry,
    JournalLine,
    RdJournalLineDetail,
    RdProject,
)
from db.session import session_scope  # noqa: E402


async def diagnose(company_id: str | None) -> None:
    async with session_scope() as session:
        unalloc_stmt = (
            select(JournalEntry, JournalLine)
            .join(JournalLine, JournalLine.journal_entry_id == JournalEntry.id)
            .outerjoin(RdJournalLineDetail, RdJournalLineDetail.journal_line_id == JournalLine.id)
            .where(
                JournalEntry.status.in_(("draft", "pending_review", "posted")),
                JournalEntry.entry_type.in_(("standard", "accrual")),
                JournalLine.direction == "debit",
                JournalLine.account_code.startswith("4301002"),
                RdJournalLineDetail.journal_line_id.is_(None),
            )
            .order_by(JournalEntry.company_id, JournalEntry.occurred_on, JournalEntry.voucher_no)
        )
        if company_id:
            unalloc_stmt = unalloc_stmt.where(JournalEntry.company_id == company_id)
        unalloc_rows = (await session.execute(unalloc_stmt)).all()

        proj_stmt = select(RdProject).order_by(RdProject.company_id, RdProject.code)
        if company_id:
            proj_stmt = proj_stmt.where(RdProject.company_id == company_id)
        projects = (await session.execute(proj_stmt)).scalars().all()

        cap_stmt = (
            select(RdJournalLineDetail.project_id, JournalLine.amount, JournalEntry.occurred_on, JournalLine.account_code, JournalEntry.voucher_no, JournalEntry.id)
            .join(JournalLine, JournalLine.id == RdJournalLineDetail.journal_line_id)
            .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
            .where(
                JournalEntry.status != "reversed",
                JournalEntry.entry_type != "reversal",
                JournalLine.direction == "debit",
            )
        )
        if company_id:
            cap_stmt = cap_stmt.where(RdJournalLineDetail.company_id == company_id)
        detail_rows = (await session.execute(cap_stmt)).all()

        asset_stmt = (
            select(IntangibleAsset)
            .where(
                IntangibleAsset.acquisition_type == "self_developed",
                IntangibleAsset.deleted_at.is_(None),
                IntangibleAsset.status != "draft",
            )
        )
        if company_id:
            asset_stmt = asset_stmt.where(IntangibleAsset.company_id == company_id)
        assets = (await session.execute(asset_stmt)).scalars().all()

    print(f"== 1. 未归集到项目的 4301002 借方行（共 {len(unalloc_rows)} 条）==")
    for entry, line in unalloc_rows:
        print(
            f"  - [{entry.company_id}] {entry.occurred_on} {entry.voucher_no or entry.id} "
            f"| {money_text(line.amount)} 元 | 状态={entry.status} | {entry.summary[:60]}"
        )

    cap_by_project: dict[str, Any] = defaultdict(lambda: ZERO)
    details_by_project: dict[str, list[tuple[Any, str, str]]] = defaultdict(list)
    for project_id, amount, occurred_on, acct_code, voucher_no, entry_id in detail_rows:
        if str(acct_code or "").startswith("4301002"):
            cap_by_project[project_id] += money(amount)
        details_by_project[project_id].append((occurred_on, str(acct_code or ""), str(voucher_no or entry_id)))

    asset_by_project: dict[str, Any] = defaultdict(lambda: ZERO)
    for asset in assets:
        if asset.rd_project_id:
            asset_by_project[asset.rd_project_id] += money(asset.original_value)

    print(f"\n== 2. 各项目资本化累计与自研无形资产对照（共 {len(projects)} 个项目）==")
    conflicts: list[tuple[RdProject, list[str]]] = []
    for project in projects:
        cap_sum = cap_by_project.get(project.id, ZERO)
        asset_sum = asset_by_project.get(project.id, ZERO)
        if cap_sum != ZERO or asset_sum != ZERO or project.capitalization_start_date is not None:
            print(
                f"  - [{project.company_id}] {project.code} {project.name} "
                f"| 资本化起日={project.capitalization_start_date or '未设置'} "
                f"| 累计资本化={money_text(cap_sum)} | 自研无形资产={money_text(asset_sum)}"
            )
        bad_refs: list[str] = []
        for occurred_on, acct_code, ref in details_by_project.get(project.id, []):
            should_cap = bool(
                project.capitalization_start_date is not None
                and occurred_on >= project.capitalization_start_date
            )
            is_cap = acct_code.startswith("4301002")
            if should_cap != is_cap:
                bad_refs.append(ref)
        if bad_refs:
            conflicts.append((project, sorted(set(bad_refs))))

    print(f"\n== 3. 阶段与科目冲突项目（共 {len(conflicts)} 个）==")
    for project, refs in conflicts:
        print(f"  - [{project.company_id}] {project.code} {project.name} | 冲突凭证: {', '.join(refs)}")


def main() -> None:
    parser = argparse.ArgumentParser(description="研发资本化支出只读诊断脚本")
    parser.add_argument("--company", default=None, help="指定企业 ID（默认全部）")
    args = parser.parse_args()
    asyncio.run(diagnose(args.company))


if __name__ == "__main__":
    main()
