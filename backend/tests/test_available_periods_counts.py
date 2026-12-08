# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

import db.models  # noqa: F401
from db.base import Base
from db.models import JournalEntry
from services.accounting_core_service import available_periods, ensure_tenant


@pytest.mark.asyncio
async def test_available_periods_returns_live_counts_excluding_reversals(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def _noop_conn():
        class _DummyConn:
            async def execute(self, *args, **kwargs):
                raise RuntimeError("unused")

            async def close(self):
                return None

        return _DummyConn()

    monkeypatch.setattr("services.database.get_conn", _noop_conn)

    async with session_factory() as session:
        await ensure_tenant(session, "co_1", "u_1")
        session.add_all(
            [
                JournalEntry(
                    id="je_posted_1",
                    company_id="co_1",
                    occurred_on=date(2026, 10, 5),
                    period_start=date(2026, 10, 1),
                    summary="10月已过账收入",
                    status="posted",
                    entry_type="standard",
                    created_by="u_1",
                ),
                JournalEntry(
                    id="je_reversed_orig",
                    company_id="co_1",
                    occurred_on=date(2026, 10, 8),
                    period_start=date(2026, 10, 1),
                    summary="被冲销原凭证",
                    status="reversed",
                    entry_type="standard",
                    created_by="u_1",
                ),
                JournalEntry(
                    id="je_reversal",
                    company_id="co_1",
                    occurred_on=date(2026, 10, 9),
                    period_start=date(2026, 10, 1),
                    summary="冲销凭证",
                    status="posted",
                    entry_type="reversal",
                    reversal_of_id="je_reversed_orig",
                    created_by="u_1",
                ),
                JournalEntry(
                    id="je_draft_nov",
                    company_id="co_1",
                    occurred_on=date(2026, 11, 2),
                    period_start=date(2026, 11, 1),
                    summary="11月待过账草稿",
                    status="draft",
                    entry_type="standard",
                    created_by="u_1",
                ),
            ]
        )
        await session.commit()

        res = await available_periods(session, "co_1")
        by_month = {item["month"]: item for item in res["months"]}

        assert by_month["2026-10"]["postedCount"] == 1
        assert by_month["2026-10"]["activeCount"] == 1
        assert by_month["2026-11"]["postedCount"] == 0
        assert by_month["2026-11"]["activeCount"] == 1

    await engine.dispose()
