#!/usr/bin/env python
# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""修复收单平台手续费发票被误当作费用凭证入账（海口中旗红，存量 2 张）。

背景：合利宝/汇来米在净额结算前已坐扣手续费，发票只是税前列支凭证。旧导入
逻辑为 22.02/2.04 生成了费用凭证；22.02 又被结账向导整月批量过账。新导入逻辑
已按销方自动归档（commit 6ae03ba0），本脚本只修这两张存量。

修复动作（默认 dry-run，只打印；--apply 才落库）：
  - 已过账的 22.02：reverse_journal 红字冲销（原凭证转 reversed，生成平衡的
    reversal 凭证），再把原凭证标记 is_archive_only=true（只写归档投影字段）。
  - 草稿的 2.04：只把草稿标记 is_archive_only=true，不删除。delete_draft 会
    连带删除发票台账行，不能用于「保留发票、仅归档」的场景。
  - 不改 invoices.entry_id：归档底稿指向 reversed 原凭证是既定口径
    （repair_invoice_pointer_after_reversal.py 明确跳过 archive-only 底稿）。

幂等：已归档/已冲销的目标会被跳过；中途失败后可重跑补齐剩余步骤。
回滚：执行前必须另做 pg_dump 快照；冲销凭证不可原地撤销，回滚=恢复快照。

用法：
    cd backend && venv/bin/python scripts/repair_platform_fee_invoices.py          # dry-run
    cd backend && venv/bin/python scripts/repair_platform_fee_invoices.py --apply  # 执行
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

try:
    BACKEND_DIR = Path(__file__).resolve().parents[1]
except NameError:  # 通过 `python -` 从 stdin 运行时没有 __file__
    BACKEND_DIR = Path.cwd()
sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import select

from db.models import (
    AccountingPeriod,
    Company,
    Invoice,
    JournalEntry,
    JournalLine,
    LegacyEntryProjection,
    ReconciliationLink,
)
from db.session import session_scope
from services.accounting_core_service import (
    _update_posted_projection_fields,
    reverse_journal,
    update_draft,
)

COMPANY_ID = "c_a9bdeec6a498"
TARGETS = [
    {
        "invoice_id": "inv-aed99c66d97b4926",
        "entry_id": "62e3bbc3-9e67-47e4-ba71-0e1196d24139",
        "amount": Decimal("22.02"),
        "fee_period": "202609",
    },
    {
        "invoice_id": "inv-658ee2e3694e4c73",
        "entry_id": "67b1a2c8-a980-402b-b663-1388f17a844c",
        "amount": Decimal("2.04"),
        "fee_period": "202610",
    },
]
REVERSE_REASON = "收单平台手续费已在净额结算中坐扣，冲销误过账的发票费用凭证，发票转归档底稿"
ARCHIVE_REASON = "收单平台手续费发票仅作为税前列支凭证归档，不再重复入账"


def _payload(raw: object) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw or "{}")
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}


def _archive_flag(entry: JournalEntry, projected: dict | None) -> bool:
    """API 与结账批量过账以 legacy 投影为准；投影有该键时不能用 metadata 兜底。"""
    proj = projected or {}
    if "is_archive_only" in proj or "isArchiveOnly" in proj:
        return bool(proj.get("is_archive_only") or proj.get("isArchiveOnly"))
    meta = entry.metadata_json or {}
    return bool(meta.get("is_archive_only") or meta.get("isArchiveOnly"))


async def _projected_payload(session, entry_id: str) -> dict:
    projection = await session.get(LegacyEntryProjection, entry_id)
    return _payload(projection.payload) if projection else {}


async def _preflight(session, *, company_id: str = COMPANY_ID, targets: list[dict] | None = None) -> list[dict]:
    plans: list[dict] = []
    for target in targets or TARGETS:
        invoice = await session.get(Invoice, target["invoice_id"])
        entry = await session.get(JournalEntry, target["entry_id"])
        assert invoice is not None, f"找不到发票 {target['invoice_id']}"
        assert entry is not None, f"找不到凭证 {target['entry_id']}"
        assert invoice.company_id == company_id, f"{invoice.id} 不属于 {company_id}"
        assert entry.company_id == company_id, f"{entry.id} 不属于 {company_id}"
        assert invoice.entry_id == entry.id, f"{invoice.id} 关联凭证 {invoice.entry_id} 与目标不符"
        assert invoice.source == "invoice_import", f"{invoice.id} 来源不是发票导入"
        assert invoice.direction == "expense", f"{invoice.id} 方向不是支出"
        assert entry.status in {"posted", "draft", "reversed"}, f"{entry.id} 状态 {entry.status} 不在预期范围"
        assert entry.entry_type != "reversal", f"{entry.id} 是冲销凭证，不能再冲销"

        period = (
            await session.execute(
                select(AccountingPeriod).where(
                    AccountingPeriod.company_id == company_id,
                    AccountingPeriod.period_start == entry.period_start,
                )
            )
        ).scalar_one_or_none()
        assert period is not None, f"{entry.id} 无期间记录"

        lines = (
            await session.execute(
                select(JournalLine).where(JournalLine.journal_entry_id == entry.id).order_by(JournalLine.line_no)
            )
        ).scalars().all()
        debit = sum((line.amount for line in lines if line.direction == "debit"), Decimal("0"))
        credit = sum((line.amount for line in lines if line.direction == "credit"), Decimal("0"))
        assert debit == credit == target["amount"], f"{entry.id} 借贷 {debit}/{credit} 与发票金额 {target['amount']} 不符"

        projected = await _projected_payload(session, entry.id)
        archive = _archive_flag(entry, projected)
        needs_reverse = entry.status == "posted"
        needs_archive = not archive
        skipped = not needs_reverse and not needs_archive

        # 已修复的目标不会再写库；此时期间即使已关账也不应阻断幂等重跑。
        if not skipped:
            assert period.status in {"open", "reopened"}, f"{entry.period_start} 期间状态 {period.status}，不可写"
            links = (
                await session.execute(
                    select(ReconciliationLink.id).where(
                        ReconciliationLink.company_id == company_id,
                        ReconciliationLink.journal_entry_id == entry.id,
                        ReconciliationLink.status == "confirmed",
                    )
                )
            ).first()
            assert links is None, f"{entry.id} 仍被银行对账占用，需先取消对账"

        plans.append(
            {
                **target,
                "entry_status": entry.status,
                "period_status": period.status,
                "archive": archive,
                "needs_reverse": needs_reverse,
                "needs_archive": needs_archive,
                "skipped": skipped,
            }
        )
    return plans


async def _apply(plans: list[dict]) -> None:
    company = None
    async with session_scope() as session:
        company = await session.get(Company, COMPANY_ID)
    assert company is not None, f"找不到公司 {COMPANY_ID}"
    operator = company.owner_user_id

    for plan in plans:
        if plan["skipped"]:
            print(f"[skip] {plan['invoice_id']} 已归档且无待冲销凭证")
            continue
        async with session_scope() as session:
            entry = await session.get(JournalEntry, plan["entry_id"])
            projected = await _projected_payload(session, plan["entry_id"])
            archive = _archive_flag(entry, projected)
            if plan["needs_reverse"] and entry.status == "posted":
                reversal = await reverse_journal(
                    session,
                    plan["entry_id"],
                    company_id=COMPANY_ID,
                    user_id=operator,
                    request_id=f"repair-platform-fee-rev-{uuid4().hex[:12]}",
                    reason=REVERSE_REASON,
                )
                print(
                    f"[reverse] {plan['entry_id']} ({plan['amount']}) -> "
                    f"{reversal.id} {reversal.voucher_no or ''} status={reversal.status}"
                )
            if plan["needs_archive"] and not archive:
                await update_draft(
                    session,
                    plan["entry_id"],
                    {"is_archive_only": True, "isArchiveOnly": True},
                    company_id=COMPANY_ID,
                    user_id=operator,
                    request_id=f"repair-platform-fee-archive-{uuid4().hex[:12]}",
                )
                if entry.status == "draft":
                    # update_draft 的 _sync_projection 会被旧投影里的 false 反灌，
                    # 草稿的归档标志必须再直接写一次投影（API/批量过账以投影为准）。
                    await _update_posted_projection_fields(
                        session,
                        entry,
                        {"is_archive_only": True, "isArchiveOnly": True},
                        user_id=operator,
                        request_id=f"repair-platform-fee-projection-{uuid4().hex[:12]}",
                    )
                print(f"[archive] {plan['entry_id']} -> is_archive_only=true")


async def _verify(plans: list[dict]) -> int:
    failures = 0
    async with session_scope() as session:
        for plan in plans:
            invoice = await session.get(Invoice, plan["invoice_id"])
            entry = await session.get(JournalEntry, plan["entry_id"])
            projected = await _projected_payload(session, plan["entry_id"])
            archive = _archive_flag(entry, projected)
            meta_archive = bool(
                (entry.metadata_json or {}).get("is_archive_only")
                or (entry.metadata_json or {}).get("isArchiveOnly")
            )
            proj_archive = bool(
                projected.get("is_archive_only") or projected.get("isArchiveOnly")
            ) if projected else archive
            reversals = (
                await session.execute(
                    select(JournalEntry).where(
                        JournalEntry.company_id == COMPANY_ID,
                        JournalEntry.reversal_of_id == entry.id,
                    )
                )
            ).scalars().all()
            print(f"\n[verify] {plan['invoice_id']} ({plan['amount']})")
            print(f"  凭证状态：{entry.status}  归档标志：{archive}")
            if plan["needs_reverse"] or entry.status == "reversed":
                ok = entry.status == "reversed" and len(reversals) == 1
                print(f"  冲销件：{[r.id for r in reversals]}  {'✓' if ok else '✗'}")
                failures += 0 if ok else 1
                if reversals:
                    rev_lines = (
                        await session.execute(
                            select(JournalLine).where(JournalLine.journal_entry_id == reversals[0].id)
                        )
                    ).scalars().all()
                    debit = sum((line.amount for line in rev_lines if line.direction == "debit"), Decimal("0"))
                    credit = sum((line.amount for line in rev_lines if line.direction == "credit"), Decimal("0"))
                    print(f"  冲销分录：借 {debit} / 贷 {credit}  {'✓' if debit == credit else '✗'}")
                    failures += 0 if debit == credit else 1
            ok_archive = proj_archive and (entry.status != "draft" or meta_archive)
            print(
                f"  归档：{'✓' if ok_archive else '✗'} "
                f"（投影={proj_archive} metadata={meta_archive}）"
            )
            failures += 0 if ok_archive else 1
            ok_pointer = invoice is not None and invoice.entry_id == entry.id
            print(f"  发票指针：{invoice.entry_id if invoice else None}  {'✓' if ok_pointer else '✗'}")
            failures += 0 if ok_pointer else 1
    return failures


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="执行修复（默认 dry-run）")
    args = parser.parse_args()

    async with session_scope() as session:
        plans = await _preflight(session)

    print("修复计划：")
    for plan in plans:
        action = "已修复" if plan["skipped"] else (
            "冲销 + 归档" if plan["needs_reverse"] and plan["needs_archive"]
            else "仅归档" if plan["needs_archive"] else "仅冲销"
        )
        print(
            f"  - {plan['invoice_id']} {plan['amount']} remark={plan['fee_period']} "
            f"entry={plan['entry_id']} status={plan['entry_status']} period={plan['period_status']} -> {action}"
        )

    if not args.apply:
        print("\n[dry-run] 未修改任何数据。执行前请先做 pg_dump 快照，确认后加 --apply。")
        return

    print("\n[apply] 开始执行修复……")
    await _apply(plans)
    failures = await _verify(plans)
    if failures:
        print(f"\n[verify] 有 {failures} 项未通过，请人工检查。")
        sys.exit(1)
    print("\n[done] 修复完成；建议到结账向导核对两张发票显示「仅归档」，10/11 月凭证与报表无重复费用。")


if __name__ == "__main__":
    asyncio.run(main())
