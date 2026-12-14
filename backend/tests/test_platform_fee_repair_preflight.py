# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""平台手续费发票修复脚本的预检幂等性。

已冲销且已归档的目标不应再因「期间已关账」阻断整批修复；否则 22.02 修好后，
2.04 的归档会被已关闭的历史期间连带卡住。
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import delete, select

from db.models import (
    AccountingPeriod,
    ChartAccount,
    Invoice,
    JournalEntry,
    JournalLine,
    LegacyEntryProjection,
)
from db.session import session_scope
from scripts.repair_platform_fee_invoices import _preflight
from services.accounting_core_service import ensure_tenant
from services.entry_service import _ensure_schema


@pytest.mark.asyncio
async def test_preflight_skips_repaired_target_in_closed_period():
    company_id = "c-platform-fee-preflight"
    closed_entry_id = "e-fee-closed"
    open_entry_id = "e-fee-open"
    targets = [
        {"invoice_id": "inv-fee-closed", "entry_id": closed_entry_id, "amount": Decimal("22.02"), "fee_period": "202609"},
        {"invoice_id": "inv-fee-open", "entry_id": open_entry_id, "amount": Decimal("2.04"), "fee_period": "202610"},
    ]

    await _ensure_schema()
    async with session_scope() as session:
        await ensure_tenant(session, company_id, "u-fee-preflight")
        await session.execute(delete(JournalLine).where(JournalLine.company_id == company_id))
        await session.execute(delete(LegacyEntryProjection).where(LegacyEntryProjection.company_id == company_id))
        await session.execute(delete(Invoice).where(Invoice.company_id == company_id))
        await session.execute(delete(JournalEntry).where(JournalEntry.company_id == company_id))
        await session.execute(delete(AccountingPeriod).where(AccountingPeriod.company_id == company_id))

        accounts = {
            row.code: row.id
            for row in (
                await session.execute(
                    select(ChartAccount).where(
                        ChartAccount.company_id == company_id,
                        ChartAccount.code.in_(["5602015", "2241"]),
                    )
                )
            ).scalars()
        }
        assert accounts.keys() >= {"5602015", "2241"}

        session.add(
            AccountingPeriod(
                id="p-fee-2026-10",
                company_id=company_id,
                period_start=date(2026, 10, 1),
                status="closed",
            )
        )
        session.add(
            AccountingPeriod(
                id="p-fee-2026-11",
                company_id=company_id,
                period_start=date(2026, 11, 1),
                status="open",
            )
        )
        session.add(
            JournalEntry(
                id=closed_entry_id,
                company_id=company_id,
                occurred_on=date(2026, 10, 5),
                period_start=date(2026, 10, 1),
                summary="发票-广州合利宝支付科技有限公司",
                status="reversed",
                entry_type="standard",
                created_by="u-fee-preflight",
                metadata_json={},
            )
        )
        session.add(
            JournalEntry(
                id=open_entry_id,
                company_id=company_id,
                occurred_on=date(2026, 11, 5),
                period_start=date(2026, 11, 1),
                summary="发票-广州合利宝支付科技有限公司",
                status="draft",
                entry_type="standard",
                created_by="u-fee-preflight",
                metadata_json={},
            )
        )
        for entry_id, amount in ((closed_entry_id, Decimal("22.02")), (open_entry_id, Decimal("2.04"))):
            session.add_all(
                [
                    JournalLine(
                        id=f"line-debit-{entry_id}",
                        journal_entry_id=entry_id,
                        company_id=company_id,
                        line_no=1,
                        account_id=accounts["5602015"],
                        account_code="5602015",
                        account_name="管理费用-信息技术服务费",
                        direction="debit",
                        amount=amount,
                        auxiliary={},
                    ),
                    JournalLine(
                        id=f"line-credit-{entry_id}",
                        journal_entry_id=entry_id,
                        company_id=company_id,
                        line_no=2,
                        account_id=accounts["2241"],
                        account_code="2241",
                        account_name="其他应付款",
                        direction="credit",
                        amount=amount,
                        auxiliary={},
                    ),
                ]
            )
        session.add(
            Invoice(
                id="inv-fee-closed",
                company_id=company_id,
                entry_id=closed_entry_id,
                direction="expense",
                source="invoice_import",
                dedup_fingerprint="fee-closed",
            )
        )
        session.add(
            Invoice(
                id="inv-fee-open",
                company_id=company_id,
                entry_id=open_entry_id,
                direction="expense",
                source="invoice_import",
                dedup_fingerprint="fee-open",
            )
        )
        session.add(
            LegacyEntryProjection(
                id=closed_entry_id,
                user_id="u-fee-preflight",
                company_id=company_id,
                payload='{"is_archive_only": true}',
                created_at="2026-10-05T00:00:00Z",
                updated_at="2026-10-05T00:00:00Z",
            )
        )
        await session.flush()

        # 已冲销 + 已归档：即使所在期间已关账，也应判定为已修复并跳过，而不是阻断整批。
        plans = await _preflight(session, company_id=company_id, targets=targets)

    assert plans[0]["skipped"] is True
    assert plans[0]["period_status"] == "closed"
    assert plans[1]["skipped"] is False
    assert plans[1]["needs_archive"] is True
    assert plans[1]["period_status"] == "open"
