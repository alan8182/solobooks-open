# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""发票读投影回填与红冲指针修复回归测试。"""
from __future__ import annotations

import asyncio
import json
from datetime import date
from decimal import Decimal

from sqlalchemy import delete, select

from db.models import AuditEvent, Invoice, JournalEntry, LegacyEntryProjection
from db.session import get_engine, session_scope
from scripts.diagnose_invoice_reconciliation import _missing_projection_invoice_numbers
from scripts.repair_invoice_pointer_after_reversal import repair, repair_target
from scripts.repair_invoice_projection_numbers import repair_projections
from services.accounting_core_service import ensure_tenant
from services.entry_service import _ensure_schema


def test_diagnose_and_repair_invoice_projection_numbers_idempotent():
    """两张正常发票绑定同一活凭证时，诊断检出 2 条缺号，dry-run 不改库，apply 合并回填并写审计，再跑幂等归 0。"""
    company_id = "c-proj-repair-test"
    entry_id = "e-zhipu-live"

    async def scenario():
        await _ensure_schema()
        async with session_scope() as session:
            await ensure_tenant(session, company_id, "u1")
            await session.execute(delete(AuditEvent).where(AuditEvent.company_id == company_id))
            await session.execute(delete(Invoice).where(Invoice.company_id == company_id))
            await session.execute(
                delete(LegacyEntryProjection).where(LegacyEntryProjection.company_id == company_id)
            )
            await session.execute(delete(JournalEntry).where(JournalEntry.company_id == company_id))

            session.add(
                JournalEntry(
                    id=entry_id,
                    company_id=company_id,
                    occurred_on=date(2026, 11, 5),
                    period_start=date(2026, 11, 1),
                    summary="发票-浙江智谱新篇科技有限公司",
                    status="posted",
                    entry_type="standard",
                    created_by="u1",
                    metadata_json={"amount": "693.84", "payer": "boss_personal"},
                )
            )
            session.add(
                LegacyEntryProjection(
                    id=entry_id,
                    user_id="u1",
                    company_id=company_id,
                    payload=json.dumps(
                        {
                            "id": entry_id,
                            "title": "发票-浙江智谱新篇科技有限公司",
                            "amount": "693.84",
                            "billingStatus": "reconciled",
                            "source": "manual",
                        },
                        ensure_ascii=False,
                    ),
                    created_at="2026-11-05T00:00:00Z",
                    updated_at="2026-11-05T00:00:00Z",
                )
            )
            await session.flush()
            session.add_all([
                Invoice(
                    id="inv-zhipu-1",
                    company_id=company_id,
                    entry_id=entry_id,
                    direction="expense",
                    invoice_number="263320000001001",
                    dedup_fingerprint="263320000001001",
                    invoice_type="数电普票",
                    invoice_status="normal",
                    invoice_date=date(2026, 11, 5),
                    seller_name="浙江智谱新篇科技有限公司",
                    amount_incl_tax=Decimal("400.00"),
                ),
                Invoice(
                    id="inv-zhipu-2",
                    company_id=company_id,
                    entry_id=entry_id,
                    direction="expense",
                    invoice_number="263320000001002",
                    dedup_fingerprint="263320000001002",
                    invoice_type="数电普票",
                    invoice_status="normal",
                    invoice_date=date(2026, 11, 6),
                    seller_name="浙江智谱新篇科技有限公司",
                    amount_incl_tax=Decimal("293.84"),
                ),
                Invoice(
                    id="inv-zhipu-red",
                    company_id=company_id,
                    entry_id=entry_id,
                    direction="expense",
                    invoice_number="263320000001999",
                    dedup_fingerprint="263320000001999",
                    invoice_type="数电普票",
                    invoice_status="red",
                    invoice_date=date(2026, 11, 7),
                    seller_name="浙江智谱新篇科技有限公司",
                    amount_incl_tax=Decimal("-100.00"),
                ),
            ])

        engine = get_engine()
        async with engine.connect() as conn:
            conflicts_before = await _missing_projection_invoice_numbers(conn, company_id)
        assert [c["invoice_number"] for c in conflicts_before] == [
            "263320000001001",
            "263320000001002",
        ]

        # dry-run 返回待修凭证数但不落库
        dry_count = await repair_projections(company_id, apply=False)
        assert dry_count == 1
        async with session_scope() as session:
            proj = await session.get(LegacyEntryProjection, entry_id)
            assert proj is not None
            payload_after_dry = json.loads(proj.payload)
            assert "invoiceNumber" not in payload_after_dry

        # apply 合并回填并写审计，保留既有 billingStatus
        applied_count = await repair_projections(company_id, apply=True)
        assert applied_count == 1
        async with session_scope() as session:
            proj = await session.get(LegacyEntryProjection, entry_id)
            assert proj is not None
            payload_after_apply = json.loads(proj.payload)
            assert payload_after_apply["invoiceNumber"] == "263320000001001,263320000001002"
            assert payload_after_apply["invoiceType"] == "数电普票"
            assert payload_after_apply["billingStatus"] == "reconciled"

            audits = (
                await session.execute(
                    select(AuditEvent).where(
                        AuditEvent.company_id == company_id,
                        AuditEvent.action == "backfill_invoice_projection",
                        AuditEvent.entity_id == entry_id,
                    )
                )
            ).scalars().all()
            assert len(audits) == 1
            assert audits[0].before == {"invoiceNumber": None, "invoiceType": None}
            assert audits[0].after == {
                "invoiceNumber": "263320000001001,263320000001002",
                "invoiceType": "数电普票",
            }

        # 诊断归 0，且再次 apply 幂等返回 0
        async with engine.connect() as conn:
            conflicts_after = await _missing_projection_invoice_numbers(conn, company_id)
        assert conflicts_after == []
        assert await repair_projections(company_id, apply=True) == 0

    asyncio.run(scenario())


def test_repair_invoice_pointer_after_reversal_backfills_projection():
    """repair() 与 repair_target() 迁移发票指针时均同步回填目标凭证投影的 invoiceNumber。"""
    company_id = "c-pointer-backfill-test"

    async def scenario():
        await _ensure_schema()
        async with session_scope() as session:
            await ensure_tenant(session, company_id, "u1")
            await session.execute(delete(AuditEvent).where(AuditEvent.company_id == company_id))
            await session.execute(delete(Invoice).where(Invoice.company_id == company_id))
            await session.execute(
                delete(LegacyEntryProjection).where(LegacyEntryProjection.company_id == company_id)
            )
            await session.execute(delete(JournalEntry).where(JournalEntry.company_id == company_id))

            session.add_all([
                JournalEntry(
                    id="e-dead-1",
                    company_id=company_id,
                    occurred_on=date(2026, 11, 5),
                    period_start=date(2026, 11, 1),
                    summary="发票-浙江智谱新篇科技有限公司",
                    status="reversed",
                    entry_type="standard",
                    created_by="u1",
                ),
                JournalEntry(
                    id="e-live-1",
                    company_id=company_id,
                    occurred_on=date(2026, 11, 5),
                    period_start=date(2026, 11, 1),
                    summary="浙江智谱新篇科技有限公司-重记",
                    status="posted",
                    entry_type="standard",
                    created_by="u1",
                    metadata_json={
                        "amount": "693.84",
                        "merchant": "浙江智谱新篇科技有限公司",
                        "payer": "boss_personal",
                    },
                ),
                JournalEntry(
                    id="e-dead-2",
                    company_id=company_id,
                    occurred_on=date(2026, 11, 8),
                    period_start=date(2026, 11, 1),
                    summary="发票-指定迁移供应商",
                    status="reversed",
                    entry_type="standard",
                    created_by="u1",
                ),
                JournalEntry(
                    id="e-live-2",
                    company_id=company_id,
                    occurred_on=date(2026, 11, 8),
                    period_start=date(2026, 11, 1),
                    summary="指定迁移目标凭证",
                    status="posted",
                    entry_type="standard",
                    created_by="u1",
                    metadata_json={"amount": "199.00", "payer": "company_account"},
                ),
            ])
            session.add_all([
                LegacyEntryProjection(
                    id="e-live-1",
                    user_id="u1",
                    company_id=company_id,
                    payload=json.dumps(
                        {"id": "e-live-1", "amount": "693.84", "billingStatus": "reconciled"},
                        ensure_ascii=False,
                    ),
                    created_at="2026-11-05T00:00:00Z",
                    updated_at="2026-11-05T00:00:00Z",
                ),
                LegacyEntryProjection(
                    id="e-live-2",
                    user_id="u1",
                    company_id=company_id,
                    payload=json.dumps(
                        {"id": "e-live-2", "amount": "199.00", "billingStatus": "reconciled"},
                        ensure_ascii=False,
                    ),
                    created_at="2026-11-08T00:00:00Z",
                    updated_at="2026-11-08T00:00:00Z",
                ),
            ])
            await session.flush()
            session.add_all([
                Invoice(
                    id="inv-auto",
                    company_id=company_id,
                    entry_id="e-dead-1",
                    direction="expense",
                    invoice_number="2633200000069384",
                    dedup_fingerprint="2633200000069384",
                    invoice_type="数电普票",
                    invoice_status="normal",
                    invoice_date=date(2026, 11, 5),
                    seller_name="浙江智谱新篇科技有限公司",
                    amount_incl_tax=Decimal("693.84"),
                ),
                Invoice(
                    id="inv-manual",
                    company_id=company_id,
                    entry_id="e-dead-2",
                    direction="expense",
                    invoice_number="2633200000019900",
                    dedup_fingerprint="2633200000019900",
                    invoice_type="数电专票",
                    invoice_status="normal",
                    invoice_date=date(2026, 11, 8),
                    seller_name="指定迁移供应商",
                    amount_incl_tax=Decimal("199.00"),
                ),
            ])

        # 先验证 repair_target 显式指定迁移 e-dead-2 -> e-live-2
        rc = await repair_target(company_id, "inv-manual", "e-live-2", apply=True)
        assert rc == 0

        # 再验证 repair 自动识别唯一替代 e-live-1 并迁移 inv-auto
        changed = await repair(company_id, apply=True)
        assert changed == 1

        async with session_scope() as session:
            inv_auto = await session.get(Invoice, "inv-auto")
            inv_manual = await session.get(Invoice, "inv-manual")
            assert inv_auto is not None and inv_auto.entry_id == "e-live-1"
            assert inv_manual is not None and inv_manual.entry_id == "e-live-2"

            proj_1 = json.loads((await session.get(LegacyEntryProjection, "e-live-1")).payload)
            proj_2 = json.loads((await session.get(LegacyEntryProjection, "e-live-2")).payload)
            assert proj_1["invoiceNumber"] == "2633200000069384"
            assert proj_1["invoiceType"] == "数电普票"
            assert proj_2["invoiceNumber"] == "2633200000019900"
            assert proj_2["invoiceType"] == "数电专票"

            audits = (
                await session.execute(
                    select(AuditEvent).where(
                        AuditEvent.company_id == company_id,
                        AuditEvent.action == "repair_invoice_pointer",
                    )
                )
            ).scalars().all()
            assert len(audits) == 2
            assert all("projection" in (a.after or {}) for a in audits)

    asyncio.run(scenario())
