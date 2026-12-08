# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""研发辅助账、加计扣除汇总表、总账勾稽共享取数口径（单一事实来源）。"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.money import ZERO, money
from db.models import IntangibleAsset, JournalEntry, JournalLine, RdJournalLineDetail, RdProject

TYPE_COL_KEYS = [
    "personnel",
    "direct_input",
    "depreciation",
    "amortization",
    "design",
    "other",
    "outsourced_domestic",
    "outsourced_overseas",
]

# design/testing 在官方样式合并为「新产品设计费等」一列
_COL_KEY_BY_EXPENSE_TYPE = {
    "personnel": "personnel",
    "direct_input": "direct_input",
    "depreciation_amortization": None,  # 行级按贷方科目拆 depreciation / amortization
    "design": "design",
    "testing": "design",
    "other": "other",
    "outsourced": None,  # 行级按 is_overseas 拆 outsourced_domestic / outsourced_overseas
}
_DEPRECIATION_ACCOUNT = "1602"
_AMORTIZATION_ACCOUNT = "1702"


def is_capitalization_transfer_entry(entry_id: str | None, reversal_of_id: str | None = None) -> bool:
    return str(entry_id or "").startswith("intangible-cap-") or str(reversal_of_id or "").startswith(
        "intangible-cap-"
    )


async def load_live_rd_rows(
    session: AsyncSession,
    company_id: str,
    start_date: date | None,
    end_date: date,
    project_id: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, list[tuple[str, Decimal]]]]:
    """活动凭证的研发明细行（posted 且非冲销、借方带 rdDetail），附凭证贷方科目信息。

    credit_map: entry_id -> [(贷方科目码, 金额)]，用于折旧/摊销拆列。
    """
    query = (
        select(RdJournalLineDetail, RdProject, JournalLine, JournalEntry)
        .join(RdProject, RdProject.id == RdJournalLineDetail.project_id)
        .join(JournalLine, JournalLine.id == RdJournalLineDetail.journal_line_id)
        .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
        .where(
            RdJournalLineDetail.company_id == company_id,
            JournalEntry.status == "posted",
            JournalEntry.entry_type != "reversal",
            JournalLine.direction == "debit",
            JournalEntry.occurred_on <= end_date,
        )
        .order_by(JournalEntry.occurred_on, JournalEntry.voucher_no, JournalLine.line_no)
    )
    if start_date is not None:
        query = query.where(JournalEntry.occurred_on >= start_date)
    if project_id:
        query = query.where(RdJournalLineDetail.project_id == project_id)
    rows = (await session.execute(query)).all()

    entry_ids = {entry.id for _, _, _, entry in rows}
    credit_map: dict[str, list[tuple[str, Decimal]]] = defaultdict(list)
    if entry_ids:
        credit_rows = (
            await session.execute(
                select(JournalLine.journal_entry_id, JournalLine.account_code, JournalLine.amount).where(
                    JournalLine.journal_entry_id.in_(entry_ids),
                    JournalLine.direction == "credit",
                )
            )
        ).all()
        for entry_id, account_code, amount in credit_rows:
            credit_map[entry_id].append((account_code, amount))

    items: list[dict[str, Any]] = []
    for detail, project, line, entry in rows:
        acct_code = str(line.account_code or "")
        items.append(
            {
                "entryId": entry.id,
                "date": entry.occurred_on,
                "voucherNo": entry.voucher_no or "",
                "summary": entry.summary or "",
                "projectId": project.id,
                "projectCode": project.code,
                "projectName": project.name,
                "expenseType": detail.expense_type,
                "isOverseas": bool(detail.is_overseas),
                "rdAmount": money(detail.rd_amount),
                "originalAmount": money(detail.original_amount),
                "lineAmount": money(line.amount),
                "accountCode": acct_code,
                "accountName": line.account_name,
                "stage": "capitalized" if acct_code.startswith("4301002") else "expensed",
            }
        )
    return items, credit_map


def official_col_key(item: dict[str, Any], credit_map: dict[str, list[tuple[str, Decimal]]]) -> str:
    """研发明细行 → 官方分项列键（8 个分项列之一）。"""
    col_key = _COL_KEY_BY_EXPENSE_TYPE[item["expenseType"]]
    if col_key:
        return col_key
    if item["expenseType"] == "outsourced":
        return "outsourced_overseas" if item["isOverseas"] else "outsourced_domestic"
    # 折旧与摊销：按凭证贷方科目拆（两引擎凭证贷方唯一；混合凭证按金额配对，兜底折旧）
    credits = credit_map.get(item["entryId"], [])
    dep_amounts = [amount for code, amount in credits if code == _DEPRECIATION_ACCOUNT]
    amort_amounts = [amount for code, amount in credits if code == _AMORTIZATION_ACCOUNT]
    if not amort_amounts:
        return "depreciation"
    if not dep_amounts:
        return "amortization"
    if any(money(amount) == item["rdAmount"] for amount in amort_amounts):
        return "amortization"
    return "depreciation"


async def gl_rd_net(
    session: AsyncSession,
    company_id: str,
    start_date: date,
    end_date: date,
    *,
    account_prefix: str = "4301",
    by_year: bool = False,
) -> Decimal | dict[int, Decimal]:
    """总账 4301 系列借方净额（排除期末损益结转与无形资产资本化结转凭证）。"""
    closing_ids = set(
        (
            await session.execute(
                select(JournalEntry.id).where(
                    JournalEntry.company_id == company_id,
                    JournalEntry.entry_type == "closing",
                )
            )
        ).scalars().all()
    )
    rows = (
        await session.execute(
            select(
                JournalEntry.id,
                JournalEntry.entry_type,
                JournalEntry.reversal_of_id,
                JournalEntry.occurred_on,
                JournalLine.direction,
                JournalLine.amount,
            )
            .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
            .where(
                JournalEntry.company_id == company_id,
                JournalEntry.status.in_(("posted", "reversed")),
                JournalEntry.occurred_on >= start_date,
                JournalEntry.occurred_on <= end_date,
                JournalLine.company_id == company_id,
                JournalLine.account_code.startswith(account_prefix),
            )
        )
    ).all()

    net_by_year: dict[int, Decimal] = defaultdict(lambda: ZERO)
    total = ZERO
    for entry_id, entry_type, reversal_of_id, occurred_on, direction, amount in rows:
        if entry_type == "closing" or (reversal_of_id and reversal_of_id in closing_ids):
            continue
        if is_capitalization_transfer_entry(entry_id, reversal_of_id):
            continue
        delta = money(amount) if direction == "debit" else -money(amount)
        if by_year:
            net_by_year[occurred_on.year] += delta
        else:
            total += delta
    return {year: money(val) for year, val in net_by_year.items()} if by_year else money(total)


async def transferred_to_intangible(
    session: AsyncSession,
    company_id: str,
    start_date: date,
    end_date: date,
) -> Decimal:
    """属期内自 4301002 结转至无形资产的净额（含冲销）。"""
    rows = (
        await session.execute(
            select(
                JournalEntry.id,
                JournalEntry.reversal_of_id,
                JournalLine.direction,
                JournalLine.amount,
            )
            .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
            .where(
                JournalEntry.company_id == company_id,
                JournalEntry.status.in_(("posted", "reversed")),
                JournalEntry.occurred_on >= start_date,
                JournalEntry.occurred_on <= end_date,
                JournalLine.company_id == company_id,
                JournalLine.account_code.startswith("4301002"),
            )
        )
    ).all()
    total = ZERO
    for entry_id, reversal_of_id, direction, amount in rows:
        if not is_capitalization_transfer_entry(entry_id, reversal_of_id):
            continue
        delta = money(amount) if direction == "credit" else -money(amount)
        total += delta
    return money(total)


async def capitalized_ended_projects(
    session: AsyncSession,
    company_id: str,
    start_date: date,
    end_date: date,
) -> dict[str, date]:
    """在属期内形成自研无形资产（取得凭证已过账）的项目 → 最早取得日期。"""
    rows = (
        await session.execute(
            select(IntangibleAsset.rd_project_id, IntangibleAsset.acquisition_date)
            .join(JournalEntry, JournalEntry.id == IntangibleAsset.source_entry_id)
            .where(
                IntangibleAsset.company_id == company_id,
                IntangibleAsset.acquisition_type == "self_developed",
                IntangibleAsset.rd_project_id.is_not(None),
                IntangibleAsset.deleted_at.is_(None),
                JournalEntry.company_id == company_id,
                JournalEntry.status == "posted",
                IntangibleAsset.acquisition_date >= start_date,
                IntangibleAsset.acquisition_date <= end_date,
            )
        )
    ).all()
    ended: dict[str, date] = {}
    for project_id, acq_date in rows:
        if not project_id:
            continue
        prev = ended.get(project_id)
        if prev is None or acq_date < prev:
            ended[project_id] = acq_date
    return ended


def project_completion(
    project: RdProject,
    stage: str,
    period_end: date,
    ended_map: dict[str, date],
) -> str:
    """按 2021 版填写说明判定项目在指定阶段与属期末的完成情况。"""
    if stage == "capitalized":
        return "已结束" if project.id in ended_map else "未结束"
    if project.capitalization_start_date is not None and project.capitalization_start_date <= period_end:
        return "已结束"
    if project.status in {"completed", "archived"} and (
        project.end_date is None or project.end_date <= period_end
    ):
        return "已结束"
    return "未结束"
