# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""征期日历：建档前期间不物化/存量自动豁免 + 手动豁免闭环。"""
from __future__ import annotations

import pytest


async def _ensure_schema() -> None:
    from db.base import Base
    import db.models  # noqa: F401
    from db.session import get_engine

    engine = get_engine()
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)


async def _create_company(
    company_id: str,
    created_at: str,
    payload: dict | None = None,
) -> None:
    from db.models import Company
    from db.session import session_scope

    async with session_scope() as session:
        session.add(
            Company(
                company_id=company_id,
                owner_user_id="u-1",
                payload=payload or {},
                created_at=created_at,
                updated_at=created_at,
            )
        )


@pytest.mark.asyncio
async def test_refresh_skips_pre_onboarding_periods():
    """建档（2026-07-08）前已截止的期间不再物化：Q1 与 1-5 月个税不出现。"""
    await _ensure_schema()
    await _create_company("c-filing-a", "2026-07-08T00:00:00+00:00")

    from services import filing_deadline_service as svc

    await svc.refresh_deadlines("c-filing-a", year=2026)
    by_key = {(r["taxKind"], r["period"]): r for r in await svc.list_deadlines("c-filing-a")}

    assert ("vat", "2026-Q1") not in by_key
    assert ("iit_withholding", "2026-01") not in by_key
    # 个税 2026-05 征期 2026-06-15 早于建档日，同样不物化
    assert ("iit_withholding", "2026-05") not in by_key
    # 建档后的期间正常物化为待申报
    assert by_key[("vat", "2026-Q2")]["status"] == "pending"


@pytest.mark.asyncio
async def test_existing_pre_onboarding_stock_auto_waived():
    """历史版本已物化的建档前 pending 存量，refresh 时自动豁免；已办结的不受影响。"""
    await _ensure_schema()
    await _create_company("c-filing-b", "2026-07-08T00:00:00+00:00")

    from datetime import date

    from db.models import FilingDeadline, new_id
    from db.session import session_scope

    async with session_scope() as session:
        session.add(
            FilingDeadline(
                id=new_id(), company_id="c-filing-b", tax_kind="vat",
                period="2026-Q1", due_date=date(2026, 4, 20), status="pending",
            )
        )
        session.add(
            FilingDeadline(
                id=new_id(), company_id="c-filing-b", tax_kind="iit_withholding",
                period="2026-03", due_date=date(2026, 4, 15), status="filed",
            )
        )

    from services import filing_deadline_service as svc

    result = await svc.refresh_deadlines("c-filing-b", year=2026)
    by_key = {(r["taxKind"], r["period"]): r for r in await svc.list_deadlines("c-filing-b")}

    assert result["autoWaived"] == 1
    assert by_key[("vat", "2026-Q1")]["status"] == "waived"
    assert by_key[("iit_withholding", "2026-03")]["status"] == "filed"
    # 被豁免的那条不再注入催办待办
    assert svc.deadline_todos([by_key[("vat", "2026-Q1")]]) == []


@pytest.mark.asyncio
async def test_waive_deadline_only_from_pending():
    """手动豁免：pending 可豁免；已豁免/已办结的不能再豁免。"""
    await _ensure_schema()
    await _create_company("c-filing-c", "2026-01-01T00:00:00+00:00")

    from services import filing_deadline_service as svc

    await svc.refresh_deadlines("c-filing-c", year=2026)
    target = next(
        r for r in await svc.list_deadlines("c-filing-c")
        if r["taxKind"] == "vat" and r["period"] == "2026-Q1"
    )

    waived = await svc.waive_deadline("c-filing-c", "u-1", target["id"], reason="pre_period")
    assert waived["status"] == "waived"

    with pytest.raises(ValueError):
        await svc.waive_deadline("c-filing-c", "u-1", target["id"])


@pytest.mark.asyncio
async def test_unsynced_individual_business_skips_iit_withholding_when_zero_headcount(monkeypatch):
    """未同步认定表时：个体户无雇员（raw==0）不物化个税扣缴；有雇员或查询失败时保守保留；有限公司始终保留。"""
    await _ensure_schema()
    from db.models import Company
    from db.session import session_scope
    from services import filing_deadline_service as svc
    from services import headcount_service

    async with session_scope() as session:
        session.add_all(
            [
                Company(
                    company_id="c-ib-zero",
                    owner_user_id="u-1",
                    payload={"type": "个体工商户"},
                    created_at="2026-01-01T00:00:00+00:00",
                    updated_at="2026-01-01T00:00:00+00:00",
                ),
                Company(
                    company_id="c-ltd-zero",
                    owner_user_id="u-1",
                    payload={"type": "有限责任公司"},
                    created_at="2026-01-01T00:00:00+00:00",
                    updated_at="2026-01-01T00:00:00+00:00",
                ),
            ]
        )

    # 1. 个体户名册为 0 → 不物化 iit_withholding
    schedule_ib_zero = await svc.expected_schedule("c-ib-zero", year=2026)
    assert not any(kind == "iit_withholding" for kind, _ in schedule_ib_zero["items"])

    # 2. 有限公司即使名册为 0 → 仍物化 iit_withholding
    schedule_ltd_zero = await svc.expected_schedule("c-ltd-zero", year=2026)
    assert ("iit_withholding", "2026-01") in schedule_ltd_zero["items"]

    # 3. 个体户有雇员（raw == 1）→ 正常物化 iit_withholding
    async def fake_headcount_one(company_id: str, entity_type: str | None = None):
        return headcount_service.Headcount(
            raw=1, count=1, entity_type="individual_business", is_corporate=False
        )

    monkeypatch.setattr(headcount_service, "get_headcount", fake_headcount_one)
    schedule_ib_one = await svc.expected_schedule("c-ib-zero", year=2026)
    assert ("iit_withholding", "2026-01") in schedule_ib_one["items"]

    # 4. 名册查询异常 → 保守保留 iit_withholding
    async def fake_headcount_fail(company_id: str, entity_type: str | None = None):
        raise RuntimeError("headcount unavailable")

    monkeypatch.setattr(headcount_service, "get_headcount", fake_headcount_fail)
    schedule_ib_fallback = await svc.expected_schedule("c-ib-zero", year=2026)
    assert ("iit_withholding", "2026-01") in schedule_ib_fallback["items"]


def test_deadline_todos_annual_settlement_uses_60_day_window():
    """年度汇算清缴（B 表/企税汇算）提前 60 天进入待办，常规季报仍按 window_days 过滤。"""
    from services import filing_deadline_service as svc

    deadlines = [
        {
            "id": "d-iit-annual-45",
            "taxKind": "business_income_iit_annual",
            "taxName": "经营所得个税汇算清缴（B 表）",
            "guide": "B表指引",
            "period": "2026",
            "dueDate": "2027-03-31",
            "daysLeft": 45,
            "status": "pending",
        },
        {
            "id": "d-cit-annual-55",
            "taxKind": "cit_annual",
            "taxName": "企业所得税汇算清缴",
            "guide": "企税汇算指引",
            "period": "2026-Q4",
            "dueDate": "2027-05-31",
            "daysLeft": 55,
            "status": "pending",
        },
        {
            "id": "d-iit-annual-65",
            "taxKind": "business_income_iit_annual",
            "taxName": "经营所得个税汇算清缴（B 表）",
            "guide": "B表指引",
            "period": "2026",
            "dueDate": "2027-03-31",
            "daysLeft": 65,
            "status": "pending",
        },
        {
            "id": "d-vat-45",
            "taxKind": "vat",
            "taxName": "增值税及附加税费",
            "guide": "增值税指引",
            "period": "2027-Q1",
            "dueDate": "2027-04-15",
            "daysLeft": 45,
            "status": "pending",
        },
    ]

    todos = svc.deadline_todos(deadlines, window_days=30, annual_window_days=60)
    ids = {t["meta"]["deadlineId"] for t in todos}
    assert ids == {"d-iit-annual-45", "d-cit-annual-55"}


def test_tax_kind_guides_reflect_updated_wording():
    """个税扣缴与印花税指引使用中性、准确的表述。"""
    from services import filing_deadline_service as svc

    assert "无雇工的个体户如未认定此项可不申报" in svc.TAX_KINDS["iit_withholding"]["guide"]
    assert "每月必须申报" not in svc.TAX_KINDS["iit_withholding"]["guide"]
    assert "个体户/小微企业减半征收" in svc.TAX_KINDS["stamp_duty"]["guide"]


@pytest.mark.asyncio
async def test_refresh_skips_period_ended_before_book_start_even_if_due_after():
    """10/1 启用：Q3 属期 9/30 已结束，截止日虽顺延到 10/22，也不该生成假逾期待办。"""
    await _ensure_schema()
    await _create_company(
        "c-filing-period-end",
        created_at="2026-12-04T00:00:00+00:00",
        payload={"type": "有限责任公司", "startDate": "2026-10-01"},
    )

    from services import filing_deadline_service as svc

    await svc.refresh_deadlines("c-filing-period-end", year=2026)
    by_key = {(r["taxKind"], r["period"]): r for r in await svc.list_deadlines("c-filing-period-end")}

    assert ("vat", "2026-Q3") not in by_key
    assert ("iit_withholding", "2026-09") not in by_key
    # 启用后的属期与跨年事项仍要保留：不能把整年/整季一起误杀
    assert by_key[("vat", "2026-Q4")]["status"] == "pending"
    assert by_key[("annual_report", "2026")]["status"] == "pending"
    assert by_key[("cit_annual", "2026-Q4")]["status"] == "pending"


@pytest.mark.asyncio
async def test_existing_pre_book_period_stock_auto_waived_by_period_end():
    """历史版本误物化的 Q3 pending 存量，按属期结束日自动豁免并留痕。"""
    await _ensure_schema()
    await _create_company(
        "c-filing-period-end-stock",
        created_at="2026-12-04T00:00:00+00:00",
        payload={"type": "有限责任公司", "startDate": "2026-10-01"},
    )

    from datetime import date

    from db.models import FilingDeadline, new_id
    from db.session import session_scope

    async with session_scope() as session:
        session.add(
            FilingDeadline(
                id=new_id(), company_id="c-filing-period-end-stock", tax_kind="vat",
                period="2026-Q3", due_date=date(2026, 10, 22), status="pending",
            )
        )

    from services import filing_deadline_service as svc

    result = await svc.refresh_deadlines("c-filing-period-end-stock", year=2026)
    by_key = {(r["taxKind"], r["period"]): r for r in await svc.list_deadlines("c-filing-period-end-stock")}

    assert result["autoWaived"] >= 1
    assert by_key[("vat", "2026-Q3")]["status"] == "waived"
    assert by_key[("vat", "2026-Q3")]["filedEvidence"]["reason"] == "pre_onboarding"


@pytest.mark.asyncio
async def test_pre_book_auto_waived_stock_not_restored_by_cycle_reconcile():
    """启用前属期不参与周期校准：已自动豁免的 Q3 不能被 reconcile 恢复成 pending。"""
    await _ensure_schema()
    await _create_company(
        "c-filing-period-end-reconcile",
        created_at="2026-12-04T00:00:00+00:00",
        payload={"type": "有限责任公司", "startDate": "2026-10-01"},
    )

    from datetime import date

    from db.models import FilingDeadline, new_id
    from db.session import session_scope

    async with session_scope() as session:
        session.add(
            FilingDeadline(
                id=new_id(), company_id="c-filing-period-end-reconcile", tax_kind="vat",
                period="2026-Q3", due_date=date(2026, 10, 22), status="waived",
                filed_evidence={"reason": "filing_cycle_changed", "auto": True},
            )
        )

    from services import filing_deadline_service as svc

    await svc.refresh_deadlines("c-filing-period-end-reconcile", year=2026)
    by_key = {(r["taxKind"], r["period"]): r for r in await svc.list_deadlines("c-filing-period-end-reconcile")}

    assert by_key[("vat", "2026-Q3")]["status"] == "waived"


@pytest.mark.asyncio
async def test_registration_diff_uses_same_pre_book_boundary():
    """差异对比与征期物化同口径：10/1 启用时 2026-Q3 不应显示「将新增」。"""
    await _ensure_schema()
    await _create_company(
        "c-filing-period-end-diff",
        created_at="2026-12-04T00:00:00+00:00",
        payload={"type": "有限责任公司", "startDate": "2026-10-01"},
    )

    from services import tax_registration_service as reg_svc

    diff = await reg_svc.diff_against_deadlines("c-filing-period-end-diff", 2026)
    changed = {(item["taxKind"], item["period"]) for item in diff["willCreate"] + diff["willWaive"]}

    assert ("vat", "2026-Q3") not in changed
    assert ("iit_withholding", "2026-09") not in changed


@pytest.mark.asyncio
async def test_obligations_skip_period_ended_before_book_start():
    """结账向导的本期义务与征期同口径：启用前已结束的 Q3 不再算 9 月义务。"""
    await _ensure_schema()
    await _create_company(
        "c-filing-period-end-obligations",
        created_at="2026-12-04T00:00:00+00:00",
        payload={"type": "有限责任公司", "startDate": "2026-10-01"},
    )

    from services import filing_deadline_service as svc

    september = await svc.obligations_for_month("c-filing-period-end-obligations", "2026-09")
    assert all(item["period"] != "2026-Q3" for item in september["obligations"])

    october = await svc.obligations_for_month("c-filing-period-end-obligations", "2026-10")
    assert any(item["period"] == "2026-Q4" for item in october["obligations"])
