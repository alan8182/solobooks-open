#!/usr/bin/env python
# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""只读诊断：收单平台手续费发票被误当作费用凭证入账（海口中旗红）。

背景（2026-12-11）：
- 合利宝/汇来米等收单平台在净额结算前已坐扣手续费，发票只是税前列支凭证，
  不应再生成一张费用凭证（否则手续费双计、2241 挂账悬空）。
- 新导入逻辑已按销方自动归档（commit 6ae03ba0），但存量两张仍按旧逻辑
  生成了凭证：22.02 已被结账向导整月批量过账，2.04 仍是草稿。

本脚本只做 SELECT，不写库、不改状态、不调用任何写服务。输出证据与修复计划，
供人工确认后再执行修复脚本。

用法：
    cd backend && venv/bin/python scripts/diagnose_platform_fee_invoices.py
    cd backend && venv/bin/python scripts/diagnose_platform_fee_invoices.py --json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

try:
    BACKEND_DIR = Path(__file__).resolve().parents[1]
except NameError:  # 通过 `python -` 从 stdin 运行时没有 __file__
    BACKEND_DIR = Path.cwd()
sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import select, text

from db.models import (
    AccountingPeriod,
    AuditEvent,
    Company,
    Invoice,
    JournalEntry,
    JournalLine,
    LegacyEntryProjection,
    ReconciliationLink,
)
from db.session import session_scope
from services.invoice_service import is_platform_fee_invoice

COMPANY_ID = "c_a9bdeec6a498"
TARGETS = [
    {
        "invoice_id": "inv-aed99c66d97b4926",
        "entry_id": "62e3bbc3-9e67-47e4-ba71-0e1196d24139",
        "amount": Decimal("22.02"),
        "fee_period": "202609",
        "expected_action": "reverse_and_archive",
    },
    {
        "invoice_id": "inv-658ee2e3694e4c73",
        "entry_id": "67b1a2c8-a980-402b-b663-1388f17a844c",
        "amount": Decimal("2.04"),
        "fee_period": "202610",
        "expected_action": "archive_draft",
    },
]


def _payload(raw: object) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw or "{}")
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}


def _archive_flag(entry: JournalEntry, projected: dict | None) -> bool:
    meta = entry.metadata_json or {}
    if meta.get("is_archive_only") or meta.get("isArchiveOnly"):
        return True
    proj = projected or {}
    return bool(proj.get("is_archive_only") or proj.get("isArchiveOnly"))


def _line_signature(lines: list[JournalLine]) -> tuple[Decimal, Decimal]:
    debit = sum((line.amount for line in lines if line.direction == "debit"), Decimal("0"))
    credit = sum((line.amount for line in lines if line.direction == "credit"), Decimal("0"))
    return debit, credit


async def _settlement_evidence(session, amount: Decimal) -> list[dict]:
    """找「净到账 + 发票金额 = 整数毛额」且费率≈千三的银行流水，作为坐扣证据。"""
    rows = (
        await session.execute(
            text(
                "SELECT id, transaction_date, description, amount, matched_entry_id "
                "FROM bank_statements WHERE company_id = :cid AND amount > 0"
            ),
            {"cid": COMPANY_ID},
        )
    ).mappings().all()
    evidence: list[dict] = []
    for row in rows:
        net = Decimal(str(row["amount"]))
        gross = (net + amount).quantize(Decimal("0.01"))
        if gross <= 0 or gross != gross.quantize(Decimal("0.01")):
            continue
        ratio = amount / gross
        if Decimal("0.002") <= ratio <= Decimal("0.004") and gross == gross.quantize(Decimal("1")):
            evidence.append(
                {
                    "bank_statement_id": row["id"],
                    "transaction_date": row["transaction_date"],
                    "description": row["description"],
                    "net": str(net),
                    "gross": str(gross),
                    "fee": str(amount),
                    "fee_ratio": f"{ratio:.4%}",
                    "matched_entry_id": row["matched_entry_id"],
                }
            )
    return evidence


async def diagnose(target: dict) -> dict:
    async with session_scope() as session:
        invoice = await session.get(Invoice, target["invoice_id"])
        entry = await session.get(JournalEntry, target["entry_id"])
        result: dict = {
            "invoice_id": target["invoice_id"],
            "entry_id": target["entry_id"],
            "amount": str(target["amount"]),
            "fee_period": target["fee_period"],
            "checks": [],
            "plan": [],
            "evidence": {},
        }

        def check(name: str, ok: bool, detail: str, level: str = "fail") -> None:
            result["checks"].append({"name": name, "ok": ok, "level": "pass" if ok else level, "detail": detail})

        if invoice is None:
            check("发票存在", False, f"找不到 {target['invoice_id']}")
            return result
        if entry is None:
            check("凭证存在", False, f"找不到 {target['entry_id']}")
            return result

        projected = await session.get(LegacyEntryProjection, entry.id)
        projected_payload = _payload(projected.payload) if projected else {}
        lines = (
            await session.execute(
                select(JournalLine).where(JournalLine.journal_entry_id == entry.id).order_by(JournalLine.line_no)
            )
        ).scalars().all()
        debit, credit = _line_signature(lines)
        period = (
            await session.execute(
                select(AccountingPeriod).where(
                    AccountingPeriod.company_id == COMPANY_ID,
                    AccountingPeriod.period_start == entry.period_start,
                )
            )
        ).scalar_one_or_none()
        links = (
            await session.execute(
                select(ReconciliationLink).where(
                    ReconciliationLink.company_id == COMPANY_ID,
                    ReconciliationLink.journal_entry_id == entry.id,
                    ReconciliationLink.status == "confirmed",
                )
            )
        ).scalars().all()
        reversals = (
            await session.execute(
                select(JournalEntry).where(
                    JournalEntry.company_id == COMPANY_ID,
                    JournalEntry.reversal_of_id == entry.id,
                )
            )
        ).scalars().all()
        audits = (
            await session.execute(
                select(AuditEvent)
                .where(
                    AuditEvent.company_id == COMPANY_ID,
                    AuditEvent.entity_id == entry.id,
                )
                .order_by(AuditEvent.sequence_no)
            )
        ).scalars().all()

        archive_flag = _archive_flag(entry, projected_payload)
        result["evidence"] = {
            "company_id": invoice.company_id,
            "invoice_number": invoice.invoice_number,
            "invoice_date": invoice.invoice_date.isoformat() if invoice.invoice_date else None,
            "seller_name": invoice.seller_name,
            "item_name": invoice.item_name,
            "remark": invoice.remark,
            "direction": invoice.direction,
            "source": invoice.source,
            "invoice_entry_id": invoice.entry_id,
            "rebook_payload": invoice.rebook_payload,
            "entry_status": entry.status,
            "entry_type": entry.entry_type,
            "entry_occurred_on": entry.occurred_on.isoformat(),
            "entry_period_start": entry.period_start.isoformat(),
            "entry_summary": entry.summary,
            "entry_payer": (entry.metadata_json or {}).get("payer"),
            "legacy_archive_flag": bool(
                projected_payload.get("is_archive_only") or projected_payload.get("isArchiveOnly")
            ),
            "metadata_archive_flag": bool(
                (entry.metadata_json or {}).get("is_archive_only")
                or (entry.metadata_json or {}).get("isArchiveOnly")
            ),
            "period_status": period.status if period else None,
            "confirmed_reconciliation_links": len(links),
            "reversal_entry_ids": [rev.id for rev in reversals],
            "audit_actions": [f"{a.created_at.isoformat()} {a.action} {a.request_id}" for a in audits],
            "lines": [
                {
                    "line_no": line.line_no,
                    "account_code": line.account_code,
                    "account_name": line.account_name,
                    "direction": line.direction,
                    "amount": str(line.amount),
                }
                for line in lines
            ],
            "debit_total": str(debit),
            "credit_total": str(credit),
        }

        check("发票属于目标公司", invoice.company_id == COMPANY_ID, invoice.company_id)
        check("销方命中收单平台", is_platform_fee_invoice(invoice.seller_name, invoice.item_name), invoice.seller_name)
        check("方向为支出", invoice.direction == "expense", invoice.direction)
        check("来源为发票导入", invoice.source == "invoice_import", invoice.source)
        check("发票关联当前凭证", invoice.entry_id == entry.id, str(invoice.entry_id))
        check("凭证来源为发票导入", (entry.metadata_json or {}).get("source") == "invoice_import", str((entry.metadata_json or {}).get("source")))
        check("借贷平衡", debit == credit, f"借 {debit} / 贷 {credit}")
        check(
            "期间可写",
            bool(period and period.status in {"open", "reopened"}),
            f"{period.status if period else '无期间记录'}",
        )
        check("未被银行对账占用", not links, f"confirmed links={len(links)}")
        if entry.status == "posted":
            check("凭证非冲销件", entry.entry_type != "reversal", entry.entry_type)
            check("尚无冲销件", not reversals, f"reversals={[r.id for r in reversals]}")
        if entry.status == "draft":
            check("草稿未被过账", True, "draft")
        check(
            "尚未归档",
            not archive_flag,
            f"legacy={bool(projected_payload.get('is_archive_only') or projected_payload.get('isArchiveOnly'))}",
        )
        check("发票未被释放重记", not invoice.rebook_payload, "rebook_payload 为空")

        result["evidence"]["settlement_matches"] = await _settlement_evidence(session, target["amount"])

        if archive_flag and (entry.status == "reversed" or entry.status == "draft"):
            result["plan"] = ["已修复，无需动作"]
        elif entry.status == "posted":
            result["plan"] = [
                "reverse_journal：冲销已过账的费用凭证（原凭证转 reversed，生成平衡的 reversal 凭证）",
                "update_draft：把原凭证标记 is_archive_only=true（仅投影字段，不改借贷）",
                "不删除凭证、不改发票 entry_id（归档底稿指向 reversed 原凭证属正常状态）",
            ]
        elif entry.status == "draft":
            result["plan"] = [
                "update_draft：把草稿标记 is_archive_only=true（不删除，避免连带删除发票台账行）",
                "保留 draft 状态：结账向导批量过账会跳过 archive-only，不会再次入账",
            ]
        else:
            result["plan"] = [f"凭证状态 {entry.status} 不在预期范围，需人工判断"]

        return result


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args()

    results = []
    for target in TARGETS:
        results.append(await diagnose(target))

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2, default=str))
    else:
        async with session_scope() as session:
            company = await session.get(Company, COMPANY_ID)
            payload = _payload(company.payload) if company else {}
            print(f"公司：{payload.get('name') or COMPANY_ID}（{COMPANY_ID}）")
        for result in results:
            ev = result["evidence"]
            print(f"\n=== {ev.get('invoice_number') or result['invoice_id']}  {result['amount']}  remark={result['fee_period']} ===")
            print(f"销方：{ev.get('seller_name')}  品名：{ev.get('item_name')}")
            print(f"凭证：{result['entry_id']}  status={ev.get('entry_status')}  period={ev.get('entry_period_start')}  payer={ev.get('entry_payer')}")
            print("分录：")
            for line in ev.get("lines") or []:
                print(f"  {line['line_no']}. {line['account_code']} {line['account_name']} {line['direction']} {line['amount']}")
            print(f"期间状态：{ev.get('period_status')}  对账链接：{ev.get('confirmed_reconciliation_links')}  已有冲销：{ev.get('reversal_entry_ids')}")
            print("坐扣证据：")
            if ev.get("settlement_matches"):
                for item in ev["settlement_matches"]:
                    print(
                        f"  {item['transaction_date']} 净到账 {item['net']} + 手续费 {item['fee']} = 毛额 {item['gross']}"
                        f"（费率 {item['fee_ratio']}） matched_entry={item['matched_entry_id'] or '未匹配'}"
                    )
            else:
                print("  导入的银行流水中未找到「净到账 + 手续费 = 整数毛额」的匹配（可能该月结算未导入）")
            print("检查：")
            for item in result["checks"]:
                mark = "✓" if item["ok"] else ("✗" if item["level"] == "fail" else "!")
                print(f"  {mark} {item['name']}：{item['detail']}")
            print("建议动作：")
            for step in result["plan"]:
                print(f"  - {step}")

    failed = [c for r in results for c in r["checks"] if not c["ok"] and c["level"] == "fail"]
    print(f"\n诊断完成：{len(results)} 张发票，失败检查 {len(failed)} 项。本脚本只读，未修改任何数据。")
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
