# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""修复发票台账悬空指针：entry_id 指向已冲销凭证的行迁移到替代活凭证（或置空）。

用法::

    cd backend && ./.venv313/bin/python scripts/repair_invoice_pointer_after_reversal.py --company c_xxx          # 只读预演
    cd backend && ./.venv313/bin/python scripts/repair_invoice_pointer_after_reversal.py --company c_xxx --apply  # 实际执行

背景（2026-11 智谱票事故）：手动红冲发票凭证后，invoices.entry_id 仍指向已冲销
凭证（旧版 reverse_journal 无善后）。修复规则：
- 找到同发票号的**唯一**已过账替代凭证（排除已冲销/冲销件）→ 迁移指针；
- 找不到替代 → 置空指针（台账回到未入账，可重新导入回绑）；
- 命中多个替代 → 不动，打印候选人工判断（ archive-only 底稿跳过）。
幂等：迁移后再次运行找不到悬空行，输出 0 条。回滚依据 = 审计事件 before 值。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND_DIR))

try:
    from dotenv import load_dotenv

    load_dotenv(BACKEND_DIR / ".env")
except ImportError:  # python-dotenv 缺失时沿用进程环境变量
    pass

from sqlalchemy import select  # noqa: E402

from db.models import AuditEvent, Invoice, JournalEntry  # noqa: E402
from db.session import session_scope  # noqa: E402
from scripts.repair_invoice_projection_numbers import apply_projection_invoice_backfill  # noqa: E402


def _payload(raw: object) -> dict:
    try:
        return json.loads(raw) if isinstance(raw, str) else dict(raw or {})
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}


def _is_archive_only(entry: JournalEntry) -> bool:
    meta = entry.metadata_json or {}
    return bool(meta.get("is_archive_only") or meta.get("isArchiveOnly"))


async def repair(company_id: str, apply: bool) -> int:
    async with session_scope() as session:
        dangling = (
            await session.execute(
                select(Invoice, JournalEntry)
                .join(JournalEntry, JournalEntry.id == Invoice.entry_id)
                .where(
                    Invoice.company_id == company_id,
                    JournalEntry.status == "reversed",
                )
            )
        ).all()
        if not dangling:
            print(f"[{company_id}] 无悬空发票指针，无需修复")
            return 0

        changed = 0
        pending = 0
        for invoice, dead_entry in dangling:
            if _is_archive_only(dead_entry):
                print(f"- 跳过（仅归档底稿，属正常状态）：{invoice.invoice_number} -> {dead_entry.id}")
                continue
            live_entries = (
                await session.execute(
                    select(JournalEntry).where(
                        JournalEntry.company_id == company_id,
                        JournalEntry.status == "posted",
                        JournalEntry.entry_type != "reversal",
                    )
                )
            ).scalars().all()
            invoice_number = str(invoice.invoice_number or "").strip()
            seller_name = str(invoice.seller_name or "").strip()
            invoice_amount = str(invoice.amount_incl_tax or "").strip()
            candidates = []
            for entry in live_entries:
                if entry.id == dead_entry.id:
                    continue
                if _is_archive_only(entry):
                    continue
                haystack = json.dumps(_payload(entry.metadata_json), ensure_ascii=False)
                if invoice_number and invoice_number in haystack:
                    candidates.append(entry)
                    continue
                # 手工重记的凭证可能没带发票号：按 销方名称 + 含税金额 兜底匹配
                if (
                    seller_name
                    and seller_name in haystack
                    and invoice_amount
                    and str(_payload(entry.metadata_json).get("amount") or "").strip() == invoice_amount
                ):
                    candidates.append(entry)
            print(
                f"- 发票 {invoice.id}（{invoice.invoice_number or invoice.seller_name}）"
                f" 悬空 -> {dead_entry.id}（reversed）；替代候选 {len(candidates)} 张"
            )
            for cand in candidates:
                print(f"    候选: {cand.id} {cand.status} {cand.occurred_on} {_payload(cand.metadata_json).get('payer')}")
            proj_before: dict = {}
            proj_after: dict = {}
            if len(candidates) == 0:
                if not apply:
                    print("    [dry-run] 将置空指针（回到未入账，可重新导入回绑）")
                    pending += 1
                    continue
                invoice.entry_id = None
                after: object = None
            elif len(candidates) == 1:
                target = candidates[0]
                if not apply:
                    print(f"    [dry-run] 将迁移指针 -> {target.id}（并同步回填发票号到目标凭证投影）")
                    pending += 1
                    continue
                invoice.entry_id = target.id
                after = target.id
                if invoice_number:
                    proj_before, proj_after = await apply_projection_invoice_backfill(
                        session, target.id, invoice_number, invoice.invoice_type or ""
                    )
            else:
                print("    [跳过] 多张替代候选，请人工确认后用 --invoice-id/--target-entry 指定")
                continue
            changed += 1
            pending += 1
            print(f"    已迁移：{dead_entry.id} -> {after}")
            audit_before: dict = {"entryId": dead_entry.id}
            audit_after: dict = {"entryId": after}
            if proj_after:
                audit_before["projection"] = proj_before
                audit_after["projection"] = proj_after
            session.add(
                AuditEvent(
                    id=f"audit-{uuid.uuid4()}",
                    company_id=company_id,
                    user_id="repair_script",
                    action="repair_invoice_pointer",
                    entity_type="invoice",
                    entity_id=invoice.id,
                    before=audit_before,
                    after=audit_after,
                    reason="红冲后发票指针悬空修复（repair_invoice_pointer_after_reversal）",
                    request_id=f"repair-{datetime.now(timezone.utc).isoformat()}",
                )
            )
        if apply:
            await session.flush()
            print(f"\n[{company_id}] 已修复 {changed} 条")
        else:
            print(f"\n[{company_id}] dry-run 完成，将修复 {pending} 条（加 --apply 执行）")
        return changed


async def repair_target(company_id: str, invoice_id: str, target_entry: str, apply: bool) -> int:
    """多候选场景：显式指定发票与目标凭证。"""
    async with session_scope() as session:
        invoice = await session.get(Invoice, invoice_id)
        entry = await session.get(JournalEntry, target_entry)
        if invoice is None or invoice.company_id != company_id:
            print(f"发票 {invoice_id} 不存在于 {company_id}")
            return 1
        if entry is None or entry.company_id != company_id or entry.status != "posted":
            print(f"目标凭证 {target_entry} 不存在或非 posted")
            return 1
        before = invoice.entry_id
        print(f"- 发票 {invoice.invoice_number}: {before} -> {target_entry} [{'dry-run' if not apply else '已迁移'}]")
        if not apply:
            return 0
        invoice.entry_id = target_entry
        proj_before: dict = {}
        proj_after: dict = {}
        if str(invoice.invoice_number or "").strip():
            proj_before, proj_after = await apply_projection_invoice_backfill(
                session,
                target_entry,
                str(invoice.invoice_number or "").strip(),
                invoice.invoice_type or "",
            )
        await session.flush()
        audit_before: dict = {"entryId": before}
        audit_after: dict = {"entryId": target_entry}
        if proj_after:
            audit_before["projection"] = proj_before
            audit_after["projection"] = proj_after
        session.add(
            AuditEvent(
                id=f"audit-{uuid.uuid4()}",
                company_id=company_id,
                user_id="repair_script",
                action="repair_invoice_pointer",
                entity_type="invoice",
                entity_id=invoice.id,
                before=audit_before,
                after=audit_after,
                reason="红冲后发票指针悬空修复（显式指定目标）",
                request_id=f"repair-{datetime.now(timezone.utc).isoformat()}",
            )
        )
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--company", required=True)
    parser.add_argument("--invoice-id", help="显式指定发票行 id（配合 --target-entry）")
    parser.add_argument("--target-entry", help="显式指定迁移目标凭证 id")
    parser.add_argument("--apply", action="store_true", help="实际执行（缺省只读预演）")
    args = parser.parse_args()

    if args.invoice_id or args.target_entry:
        if not (args.invoice_id and args.target_entry):
            parser.error("--invoice-id 与 --target-entry 必须同时提供")
        return 0 if asyncio.run(repair_target(args.company, args.invoice_id, args.target_entry, args.apply)) == 0 else 1
    asyncio.run(repair(args.company, args.apply))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
