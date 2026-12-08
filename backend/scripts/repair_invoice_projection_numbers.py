# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""按权威 invoices 表回填凭证读投影（entries.payload）缺失的发票号与票种。

用法::

    cd backend && venv/bin/python scripts/repair_invoice_projection_numbers.py                  # 只读 dry-run（全账套）
    cd backend && venv/bin/python scripts/repair_invoice_projection_numbers.py --company c_xxx  # 只读 dry-run（单账套）
    cd backend && venv/bin/python scripts/repair_invoice_projection_numbers.py --apply          # 实际落库

背景（2026-12 智谱 ¥693.84 票据误报补票排查）：
- 历史红冲指针修复或手工重记后，权威表 ``invoices.entry_id`` 已指向活凭证，
  但目标凭证的读投影 ``entries.payload`` 缺少 ``invoiceNumber`` / ``invoiceType``。
- 本脚本只更新兼容读投影表 ``entries`` 并追加 ``audit_events``，绝不修改
  ``journal_entries`` / ``journal_lines`` 等不可变账务表。

幂等性：已包含全部有效发票号的凭证不产生 diff，重复执行返回 0 条变更。
回滚方式：按 ``audit_events`` 中 ``action = 'backfill_invoice_projection'`` 的 ``before`` 值
还原 ``entries.payload``（或从执行前数据库备份恢复）。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from datetime import datetime, timezone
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

from db.models import AuditEvent, Invoice, JournalEntry, LegacyEntryProjection  # noqa: E402
from db.session import session_scope  # noqa: E402


def _parse_payload(raw: object) -> dict[str, Any]:
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
        return parsed if isinstance(parsed, dict) else {}
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}


def compute_projection_invoice_patch(
    payload: dict[str, Any],
    invoice_numbers: list[str],
    invoice_types: list[str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """计算凭证读投影需要回填的 invoiceNumber / invoiceType 增量，不改动其他业务字段。"""
    new_payload = dict(payload)
    before: dict[str, Any] = {}
    after: dict[str, Any] = {}

    existing_raw = new_payload.get("invoiceNumber")
    existing_nums = [
        part.strip()
        for part in str(existing_raw or "").split(",")
        if part.strip()
    ]
    merged_nums = list(existing_nums)
    for num in invoice_numbers:
        cleaned = str(num or "").strip()
        if cleaned and cleaned not in merged_nums:
            merged_nums.append(cleaned)

    if merged_nums != existing_nums:
        before["invoiceNumber"] = existing_raw
        merged_text = ",".join(merged_nums)
        new_payload["invoiceNumber"] = merged_text
        after["invoiceNumber"] = merged_text

    current_type = str(new_payload.get("invoiceType") or "").strip()
    if not current_type and invoice_types:
        first_type = next((str(t or "").strip() for t in invoice_types if str(t or "").strip()), "")
        if first_type:
            before["invoiceType"] = new_payload.get("invoiceType")
            new_payload["invoiceType"] = first_type
            after["invoiceType"] = first_type

    return new_payload, before, after


async def apply_projection_invoice_backfill(
    session,
    entry_id: str,
    invoice_number: str,
    invoice_type: str = "",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """将单张发票的号码/票种回填到目标凭证的 LegacyEntryProjection。"""
    projection = await session.get(LegacyEntryProjection, entry_id)
    if projection is None:
        return {}, {}
    payload = _parse_payload(projection.payload)
    new_payload, before, after = compute_projection_invoice_patch(
        payload,
        [invoice_number],
        [invoice_type] if invoice_type else None,
    )
    if not after:
        return {}, {}
    projection.payload = json.dumps(new_payload, ensure_ascii=False, separators=(",", ":"))
    projection.updated_at = datetime.now(timezone.utc).isoformat()
    return before, after


async def repair_projections(company_id: str | None = None, apply: bool = False) -> int:
    """扫描并修复绑定有效发票但投影缺少发票号的活凭证。"""
    async with session_scope() as session:
        stmt = (
            select(
                Invoice.company_id,
                Invoice.entry_id,
                Invoice.invoice_number,
                Invoice.invoice_type,
                JournalEntry.summary,
            )
            .join(JournalEntry, JournalEntry.id == Invoice.entry_id)
            .where(
                Invoice.entry_id.isnot(None),
                Invoice.invoice_status == "normal",
                Invoice.invoice_number != "",
                JournalEntry.status != "reversed",
                JournalEntry.entry_type != "reversal",
            )
            .order_by(Invoice.company_id, Invoice.entry_id, Invoice.invoice_date, Invoice.id)
        )
        if company_id:
            stmt = stmt.where(Invoice.company_id == company_id)

        rows = (await session.execute(stmt)).all()
        if not rows:
            scope_label = company_id or "全部账套"
            print(f"[{scope_label}] 未发现需要回填发票号的凭证投影")
            return 0

        grouped: dict[tuple[str, str], dict[str, Any]] = {}
        for row_cid, entry_id, inv_no, inv_type, summary in rows:
            if not entry_id:
                continue
            key = (str(row_cid), str(entry_id))
            bucket = grouped.setdefault(
                key,
                {"summary": str(summary or ""), "numbers": [], "types": []},
            )
            if inv_no:
                bucket["numbers"].append(str(inv_no))
            if inv_type:
                bucket["types"].append(str(inv_type))

        entry_ids = [eid for _, eid in grouped]
        proj_rows = (
            await session.execute(
                select(LegacyEntryProjection).where(LegacyEntryProjection.id.in_(entry_ids))
            )
        ).scalars().all()
        projections = {p.id: p for p in proj_rows}

        affected = 0
        now_iso = datetime.now(timezone.utc).isoformat()
        for (row_cid, entry_id), info in grouped.items():
            projection = projections.get(entry_id)
            if projection is None:
                continue
            payload = _parse_payload(projection.payload)
            new_payload, before, after = compute_projection_invoice_patch(
                payload, info["numbers"], info["types"]
            )
            if not after:
                continue
            affected += 1
            mode_tag = "已修复" if apply else "dry-run"
            print(
                f"[{mode_tag}] 账套={row_cid} 凭证={entry_id}（{info['summary']}） "
                f"{json.dumps(before, ensure_ascii=False)} -> {json.dumps(after, ensure_ascii=False)}"
            )
            if apply:
                projection.payload = json.dumps(new_payload, ensure_ascii=False, separators=(",", ":"))
                projection.updated_at = now_iso
                session.add(
                    AuditEvent(
                        id=f"audit-{uuid.uuid4()}",
                        company_id=row_cid,
                        user_id="repair_script",
                        action="backfill_invoice_projection",
                        entity_type="entry",
                        entity_id=entry_id,
                        before=before,
                        after=after,
                        reason="按权威 invoices 表回填凭证投影缺失的发票号/票种",
                        request_id=f"repair-inv-proj-{uuid.uuid4().hex[:12]}",
                    )
                )

        scope_label = company_id or "全部账套"
        if apply:
            await session.flush()
            print(f"\n[{scope_label}] 已回填 {affected} 张凭证投影")
        else:
            print(f"\n[{scope_label}] dry-run 完成，待回填 {affected} 张凭证投影（加 --apply 执行）")
        return affected


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--company", default=None, help="只处理指定账套（默认全部）")
    parser.add_argument("--apply", action="store_true", help="实际执行（缺省只读 dry-run）")
    args = parser.parse_args()
    asyncio.run(repair_projections(args.company, args.apply))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
