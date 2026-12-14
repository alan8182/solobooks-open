# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks license v2.0.

"""新建主体的「开始记账月份」归一与校验。

根因：账务期间按整月，但新建接口会收到 ``YYYY-MM``（移动端）或月中日期
（Agent 历史建议、OCR 成立日期）。不归一会让 ``book_start_date()`` 解析失败，
等于账套没有启用约束；成立月晚于开始月则应直接拦下，同月必须放行。
"""
from __future__ import annotations

import uuid

import pytest

from core.errors import AccountingError


async def _ensure_schema() -> None:
    from db.base import Base
    import db.models  # noqa: F401
    from db.session import get_engine

    engine = get_engine()
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)


async def _cleanup(company_id: str) -> None:
    from sqlalchemy import delete

    from db.models import Company
    from db.session import session_scope

    async with session_scope() as session:
        await session.execute(delete(Company).where(Company.company_id == company_id))


async def _create(extra: dict, name: str = "起账月份测试主体") -> dict:
    from services.account_service import create_company

    owner = f"u-start-month-{uuid.uuid4().hex[:8]}"
    return await create_company(owner, name, extra)


async def test_create_company_normalizes_legacy_yyyy_mm_payload():
    await _ensure_schema()
    company = await _create({"startDate": "2026-12"})
    try:
        assert company["startDate"] == "2026-12-01"
    finally:
        await _cleanup(company["company_id"])


async def test_create_company_normalizes_mid_month_date_to_month_first():
    await _ensure_schema()
    company = await _create({"startDate": "2026-12-15"})
    try:
        assert company["startDate"] == "2026-12-01"
    finally:
        await _cleanup(company["company_id"])


async def test_create_company_allows_same_month_incorporation_day():
    await _ensure_schema()
    company = await _create(
        {"startDate": "2026-03-01", "incorporationDate": "2026-03-15"},
    )
    try:
        assert company["startDate"] == "2026-03-01"
        assert company["incorporationDate"] == "2026-03-15"
    finally:
        await _cleanup(company["company_id"])


async def test_create_company_rejects_start_before_incorporation_month():
    await _ensure_schema()
    with pytest.raises(AccountingError) as exc:
        await _create({"startDate": "2026-02-01", "incorporationDate": "2026-03-15"})

    assert exc.value.code == "INCORPORATION_AFTER_START_MONTH"
    assert exc.value.status_code == 422
    assert exc.value.context == {
        "startMonth": "2026-02",
        "incorporationMonth": "2026-03",
    }


async def test_create_company_allows_old_incorporation_with_later_start():
    await _ensure_schema()
    company = await _create(
        {"startDate": "2026-12", "incorporationDate": "2019-05-20"},
    )
    try:
        assert company["startDate"] == "2026-12-01"
        assert company["incorporationDate"] == "2019-05-20"
    finally:
        await _cleanup(company["company_id"])


@pytest.mark.parametrize("raw", ["2026-13", "2026/12", "not-a-date"])
async def test_create_company_rejects_invalid_start_month_format(raw: str):
    await _ensure_schema()
    with pytest.raises(AccountingError) as exc:
        await _create({"startDate": raw})

    assert exc.value.code == "INVALID_START_MONTH"
    assert exc.value.status_code == 422


async def test_create_company_allows_missing_start_date_for_legacy_callers():
    await _ensure_schema()
    company = await _create({})
    try:
        assert "startDate" not in company
    finally:
        await _cleanup(company["company_id"])


async def test_create_company_does_not_rewrite_incorporation_date():
    await _ensure_schema()
    company = await _create(
        {"startDate": "2026-12-15", "incorporationDate": "2019-05-20"},
    )
    try:
        assert company["startDate"] == "2026-12-01"
        assert company["incorporationDate"] == "2019-05-20"
    finally:
        await _cleanup(company["company_id"])


async def test_create_company_skips_order_check_when_incorporation_date_is_malformed():
    await _ensure_schema()
    company = await _create(
        {"startDate": "2026-12", "incorporationDate": "2019/05/20"},
    )
    try:
        assert company["startDate"] == "2026-12-01"
        assert company["incorporationDate"] == "2019/05/20"
    finally:
        await _cleanup(company["company_id"])


async def test_update_company_keeps_legacy_start_date_unchanged():
    """本轮只收口新建路径；编辑存量账套不能被顺手截断成月首。"""
    await _ensure_schema()
    from services.account_service import update_company

    company = await _create({"startDate": "2026-12-01"})
    try:
        owner = company["owner_user_id"]
        updated = await update_company(
            owner,
            company["company_id"],
            {"startDate": "2026-12-15"},
        )
        assert updated["startDate"] == "2026-12-15"
    finally:
        await _cleanup(company["company_id"])
