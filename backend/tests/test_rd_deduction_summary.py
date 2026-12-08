# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""2021版研发支出辅助账汇总表、两项限额、资本化阶段路由与口径回归测试。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from core.errors import AccountingError
from db.base import Base
from db.models import Company
from services.accounting_core_service import (
    _entry_lines,
    close_period,
    create_entry,
    preview_voucher_lines,
    reverse_journal,
)
from services.intangible_asset_service import create_asset, submit_asset
from services.rd_deduction_service import build_deduction_summary, compute_deduction_summary
from services.rd_service import (
    correct_unallocated_entry,
    create_project,
    rd_reconciliation_summary,
    unallocated_rd_lines,
    update_project,
)


@pytest.fixture
async def deduction_sessions():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


def _project_row(
    code: str,
    *,
    expenditure_type: str = "费用化",
    completion: str = "未结束",
    personnel: str = "0",
    direct_input: str = "0",
    other_related: str = "0",
    outsourced_domestic: str = "0",
    outsourced_overseas: str = "0",
) -> dict:
    return {
        "projectId": f"id-{code}-{expenditure_type}",
        "projectCode": code,
        "projectName": f"项目{code}",
        "completion": completion,
        "expenditureType": expenditure_type,
        "personnel": personnel,
        "directInput": direct_input,
        "otherRelated": other_related,
        "outsourcedDomestic": outsourced_domestic,
        "outsourcedOverseas": outsourced_overseas,
    }


def test_other_related_capped_at_one_ninth_of_first_five():
    result = compute_deduction_summary([
        _project_row("RD-01", personnel="9000.00", other_related="2000.00"),
    ])
    assert result["total"]["firstFiveSubtotal"] == "9000.00"
    assert result["total"]["otherRelated"] == "2000.00"
    assert result["total"]["otherRelatedAdjusted"] == "1000.00"
    assert result["total"]["allowedTotal"] == "10000.00"
    assert result["limits"]["otherRelated"]["isLimited"] is True
    assert result["rows"][0]["otherRelatedAdjusted"] is None


def test_domestic_outsourced_allowed_at_80_percent():
    result = compute_deduction_summary([
        _project_row("RD-01", outsourced_domestic="1000.00"),
    ])
    assert result["rows"][0]["outsourcedDomesticAllowed"] == "800.00"
    assert result["total"]["outsourcedDomesticAllowed"] == "800.00"
    assert result["total"]["allowedTotal"] == "800.00"


def test_overseas_limited_by_two_thirds_and_80_percent():
    result = compute_deduction_summary([
        _project_row("RD-01", personnel="900.00", outsourced_overseas="10000.00"),
    ])
    assert result["total"]["outsourcedOverseasAdjusted"] == "600.00"
    assert result["total"]["allowedTotal"] == "1500.00"
    assert result["limits"]["overseas"]["base80"] == "8000.00"
    assert result["limits"]["overseas"]["cap"] == "600.00"
    assert result["limits"]["overseas"]["isLimited"] is True
    assert result["rows"][0]["outsourcedOverseasAdjusted"] is None


def test_capitalized_rows_share_limits_proportionally_and_subtotals_balance():
    result = compute_deduction_summary([
        _project_row("RD-EXP", expenditure_type="费用化", personnel="6000.00", other_related="1000.00"),
        _project_row("RD-CAP-1", expenditure_type="资本化", completion="已结束", personnel="2000.00", other_related="1000.00", outsourced_overseas="3000.00"),
        _project_row("RD-CAP-2", expenditure_type="资本化", completion="已结束", direct_input="1000.00", other_related="1000.00", outsourced_overseas="6000.00"),
    ])
    # 前五项合计 = 9000 → 7.2 限额 = 1000（实际 3000 → 触及限额，每个项目各占 1/3 → 333.33）
    assert result["total"]["otherRelatedAdjusted"] == "1000.00"
    cap_rows = [r for r in result["rows"] if r["expenditureType"] == "资本化"]
    exp_rows = [r for r in result["rows"] if r["expenditureType"] == "费用化"]
    assert exp_rows[0]["otherRelatedAdjusted"] is None
    assert exp_rows[0]["outsourcedOverseasAdjusted"] is None
    assert cap_rows[0]["otherRelatedAdjusted"] == "333.33"
    assert cap_rows[1]["otherRelatedAdjusted"] == "333.33"

    # 资本化小计 + 费用化小计 必须每一列都精确等于 金额合计
    for key in (
        "personnel", "directInput", "depreciation", "amortization", "design",
        "firstFiveSubtotal", "otherRelated", "otherRelatedAdjusted",
        "outsourcedDomestic", "outsourcedDomesticAllowed",
        "outsourcedOverseas", "outsourcedOverseasAdjusted", "allowedTotal",
    ):
        assert (
            Decimal(result["capitalizedSubtotal"][key]) + Decimal(result["expensedSubtotal"][key])
            == Decimal(result["total"][key])
        ), f"column {key} subtotal mismatch"


@pytest.mark.asyncio
async def test_rd_line_routes_to_capitalized_account_by_project_stage(deduction_sessions):
    company_id, user_id = "c-stage-route", "owner-stage-route"
    async with deduction_sessions() as session:
        async with session.begin():
            project = await create_project(
                session, company_id, user_id,
                {
                    "code": "RD-STAGE-01",
                    "name": "阶段路由测试项目",
                    "startDate": date(2026, 1, 1),
                    "endDate": date(2026, 12, 31),
                    "capitalizationStartDate": date(2026, 7, 1),
                    "status": "active",
                },
                request_id="create-stage-prj",
            )
            exp_entry = await create_entry(
                session,
                {
                    "id": "stage-exp-1",
                    "direction": "expense",
                    "amount": "500.00",
                    "title": "研发阶段测试",
                    "category": "研发支出-费用化支出",
                    "occurDate": "2026-06-30",
                    "payer": "company_account",
                    "rdProjectId": project["id"],
                    "rdExpenseType": "direct_input",
                },
                company_id=company_id, user_id=user_id, request_id="stage-exp-1", confirm=True,
            )
            cap_entry = await create_entry(
                session,
                {
                    "id": "stage-cap-1",
                    "direction": "expense",
                    "amount": "800.00",
                    "title": "开发阶段测试",
                    "category": "研发支出-费用化支出",
                    "occurDate": "2026-07-01",
                    "payer": "company_account",
                    "rdProjectId": project["id"],
                    "rdExpenseType": "direct_input",
                },
                company_id=company_id, user_id=user_id, request_id="stage-cap-1", confirm=True,
            )
            # 预览与落账走同一段阶段路由
            draft_cap = await create_entry(
                session,
                {
                    "id": "stage-preview-draft",
                    "direction": "expense",
                    "amount": "300.00",
                    "title": "预览阶段验证",
                    "category": "信息技术服务费",
                    "occurDate": "2026-08-01",
                    "payer": "company_account",
                },
                company_id=company_id, user_id=user_id, request_id="stage-preview-draft", confirm=False,
            )
            preview = await preview_voucher_lines(
                session, draft_cap.id, company_id=company_id,
                category="研发支出-费用化支出",
                rd_detail={"rdProjectId": project["id"], "rdExpenseType": "direct_input"},
            )

            exp_lines = await _entry_lines(session, exp_entry.id)
            cap_lines = await _entry_lines(session, cap_entry.id)

    assert exp_lines[0].account_code == "430100102"
    assert cap_lines[0].account_code == "4301002"
    assert preview["debit"][0]["accountCode"] == "4301002"


def test_salary_and_depreciation_route_to_capitalized_in_development_stage(client, auth_headers):
    project_res = client.post(
        "/api/rd/projects",
        headers=auth_headers,
        json={
            "code": f"RD-CAP-{uuid4().hex[:6]}",
            "name": "工资折旧资本化项目",
            "startDate": "2026-01-01",
            "endDate": "2028-12-31",
            "capitalizationStartDate": "2026-06-01",
            "status": "active",
            "initiationDocumentStatus": "complete",
        },
    )
    assert project_res.status_code == 200, project_res.text
    project = project_res.json()

    # 先建研发部员工，再创建 2028 年草稿工资表（建表时才会把该员工带入工资记录）
    emp_res = client.post(
        "/api/salary/employees",
        headers=auth_headers,
        json={
            "name": f"资本化研发员-{uuid4().hex[:5]}",
            "department": "研发部",
            "base_salary": "5000.00",
            "social_security_base": "4000.00",
        },
    )
    assert emp_res.status_code == 200, emp_res.text
    emp_id = emp_res.json()["id"]
    depts_resp = client.get("/api/salary/departments", headers=auth_headers)
    rd_depts = {
        d["name"] for d in (depts_resp.json().get("departments") or []) if d.get("isRd")
    } or {"研发部"}
    sheet_records = []
    month = None
    for m_num in range(1, 13):
        candidate = f"2028-{m_num:02d}"
        s_resp = client.get(f"/api/salary/sheets/{candidate}", headers=auth_headers)
        if s_resp.status_code == 200 and s_resp.json().get("status") == "draft" and any(
            rec.get("employee_id") == emp_id for rec in s_resp.json().get("records", [])
        ):
            month = candidate
            sheet_records = s_resp.json().get("records", [])
            break
    assert month is not None, "2028 年无可用草稿工资表"
    emp_raw = client.get("/api/salary/employees", headers=auth_headers).json()
    emp_list = emp_raw if isinstance(emp_raw, list) else emp_raw.get("employees", [])
    rd_emp_ids = {e["id"] for e in emp_list if str(e.get("department") or "").strip() in rd_depts} | {emp_id}
    allocations_payload = [
        {
            "employeeId": rec["employee_id"],
            "projectId": project["id"],
            "allocationRate": "1.0",
            "allocationBasis": "开发阶段工时单100%",
        }
        for rec in sheet_records
        if rec["employee_id"] in rd_emp_ids
    ]
    alloc_res = client.put(
        f"/api/salary/sheets/{month}/rd-allocations",
        headers=auth_headers,
        json={"allocations": allocations_payload},
    )
    assert alloc_res.status_code == 200, alloc_res.text
    accrued = client.post(f"/api/salary/sheets/{month}/accrue", headers=auth_headers)
    assert accrued.status_code == 200, accrued.text
    # 用完归档该临时员工，避免影响共享测试库后续工资用例
    client.delete(f"/api/salary/employees/{emp_id}", headers=auth_headers)
    entries = client.get("/api/record/entries", headers=auth_headers).json()["entries"]
    salary_voucher = next(e for e in entries if e["id"] == accrued.json()["accrual_voucher_id"])
    assert any(
        line["accountCode"] == "4301002" and (line.get("rdDetail") or {}).get("projectId") == project["id"]
        for line in salary_voucher["voucherLines"]["debit"]
    )

    # 固定资产折旧（2028-06 >= 2026-06-01）也应落 4301002（放在 2028 年不污染 2026-Q2）
    asset = client.post(
        "/api/asset/assets",
        headers=auth_headers,
        json={
            "name": f"资本化设备-{uuid4().hex[:5]}",
            "originalValue": "1200.00",
            "acquisitionDate": "2028-05-01",
            "availableForUseDate": "2028-05-01",
            "category": "electronics",
            "usefulLifeMonths": 12,
            "residualValue": "0",
            "depreciationMethod": "straight_line",
            "rdProjectId": project["id"],
            "rdUseRate": "1.0",
            "rdAllocationBasis": "开发阶段专用设备",
        },
    )
    assert asset.status_code == 200, asset.text
    asset_id = asset.json()["id"]
    client.post(f"/api/asset/assets/{asset_id}/submit", headers=auth_headers)
    dep_res = client.post("/api/asset/depreciation/run", headers=auth_headers, json={"period": "2028-06"})
    assert dep_res.status_code == 200, dep_res.text
    dep_entry_id = next(item["journalEntryId"] for item in dep_res.json()["items"] if item["assetId"] == asset_id)
    entries = client.get("/api/record/entries", headers=auth_headers).json()["entries"]
    dep_voucher = next(e for e in entries if e["id"] == dep_entry_id)
    assert dep_voucher["voucherLines"]["debit"][0]["accountCode"] == "4301002"
    assert dep_voucher["voucherLines"]["debit"][0]["rdDetail"]["projectId"] == project["id"]


@pytest.mark.asyncio
async def test_capitalization_start_change_blocked_when_lines_conflict(deduction_sessions):
    company_id, user_id = "c-cap-conflict", "owner-cap-conflict"
    async with deduction_sessions() as session:
        async with session.begin():
            project = await create_project(
                session, company_id, user_id,
                {
                    "code": "RD-CONF-01",
                    "name": "冲突校验项目",
                    "startDate": date(2026, 1, 1),
                    "endDate": date(2026, 12, 31),
                    "status": "active",
                },
                request_id="create-conf-prj",
            )
            entry = await create_entry(
                session,
                {
                    "id": "conf-entry-1",
                    "direction": "expense",
                    "amount": "400.00",
                    "title": "已有费用化分录",
                    "category": "研发支出-费用化支出",
                    "occurDate": "2026-06-15",
                    "payer": "company_account",
                    "rdProjectId": project["id"],
                    "rdExpenseType": "direct_input",
                },
                company_id=company_id, user_id=user_id, request_id="conf-entry-1", confirm=True,
            )
            with pytest.raises(AccountingError) as exc:
                await update_project(
                    session, company_id, user_id, project["id"],
                    {"capitalizationStartDate": date(2026, 6, 1)},
                    request_id="update-conf-fail",
                )
            assert exc.value.code == "RD_STAGE_CHANGE_CONFLICT"
            assert exc.value.status_code == 409
            assert entry.voucher_no in exc.value.context["voucherNos"]


@pytest.mark.asyncio
async def test_correction_rejects_moving_capitalized_line_to_expensed_project(deduction_sessions):
    company_id, user_id = "c-cap-correct", "owner-cap-correct"
    async with deduction_sessions() as session:
        async with session.begin():
            exp_project = await create_project(
                session, company_id, user_id,
                {"code": "RD-EXP-ONLY", "name": "纯费用化项目", "startDate": date(2026, 1, 1), "status": "active"},
                request_id="create-exp-only",
            )
            cap_entry = await create_entry(
                session,
                {
                    "id": "cap-unalloc-1",
                    "direction": "expense",
                    "amount": "600.00",
                    "title": "未归集资本化支出",
                    "occurDate": "2026-08-01",
                    "voucherAuthority": "legacy_import",
                    "voucherLines": {
                        "debit": [{"accountCode": "4301002", "accountName": "研发支出-资本化支出", "amount": "600.00"}],
                        "credit": [{"accountCode": "1002", "accountName": "银行存款", "amount": "600.00"}],
                    },
                },
                company_id=company_id, user_id=user_id, request_id="cap-unalloc-1", confirm=True,
            )
            with pytest.raises(AccountingError) as exc:
                await correct_unallocated_entry(
                    session, company_id, user_id, cap_entry.id,
                    [{"projectId": exp_project["id"], "expenseType": "direct_input", "amount": "600.00", "allocationMethod": "direct"}],
                    correction_date=date(2026, 8, 2),
                    reason="试图转成费用化",
                    request_id="try-wrong-stage",
                )
            assert exc.value.code == "RD_STAGE_MISMATCH"
            assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_capitalized_project_enters_summary_only_in_intangible_year(deduction_sessions):
    company_id, user_id = "c-cap-summary", "owner-cap-summary"
    async with deduction_sessions() as session:
        async with session.begin():
            project = await create_project(
                session, company_id, user_id,
                {
                    "code": "RD-IA-01",
                    "name": "跨年资本化形成无形资产",
                    "startDate": date(2025, 1, 1),
                    "endDate": date(2026, 12, 31),
                    "capitalizationStartDate": date(2025, 6, 1),
                    "status": "active",
                },
                request_id="create-ia-prj",
            )
            comp = await session.get(Company, company_id)
            comp.payload = {"name": "研发测试有限公司", "taxId": "91330100MA20260001"}
            await session.flush()

            await create_entry(
                session,
                {
                    "id": "cap-2025-1",
                    "direction": "expense",
                    "amount": "1000.00",
                    "title": "2025年资本化投入",
                    "category": "研发支出-费用化支出",
                    "occurDate": "2025-10-01",
                    "payer": "company_account",
                    "rdProjectId": project["id"],
                    "rdExpenseType": "personnel",
                },
                company_id=company_id, user_id=user_id, request_id="cap-2025-1", confirm=True,
            )
            await create_entry(
                session,
                {
                    "id": "cap-2026-1",
                    "direction": "expense",
                    "amount": "2000.00",
                    "title": "2026年资本化投入",
                    "category": "研发支出-费用化支出",
                    "occurDate": "2026-03-01",
                    "payer": "company_account",
                    "rdProjectId": project["id"],
                    "rdExpenseType": "direct_input",
                },
                company_id=company_id, user_id=user_id, request_id="cap-2026-1", confirm=True,
            )

            # 形成无形资产前：2025 与 2026 均不进汇总表，且提示 CAPITALIZED_NOT_ENDED
            s_2025 = await build_deduction_summary(session, company_id, user_id, date(2025, 1, 1), date(2025, 12, 31))
            assert s_2025["rows"] == []
            assert any(w["code"] == "CAPITALIZED_NOT_ENDED" for w in s_2025["warnings"])

            # 2026-06 形成自研无形资产（原值 3000.00）并提交过账
            asset = await create_asset(
                session,
                {
                    "name": "智能算法软件著作权",
                    "category": "software",
                    "acquisitionType": "self_developed",
                    "acquisitionDate": "2026-06-15",
                    "availableForUseDate": "2026-06-15",
                    "originalValue": "3000.00",
                    "usefulLifeMonths": 36,
                    "rdProjectId": project["id"],
                    "rdUseRate": "1.0",
                    "rdAllocationBasis": "资本化形成自研无形资产",
                },
                company_id=company_id, user_id=user_id, request_id="create-self-ia",
            )
            await submit_asset(session, asset.id, company_id=company_id, user_id=user_id, request_id="submit-self-ia")

            # 形成无形资产后：2026 年汇总表出现资本化已结束行，金额为 2025+2026 累计数 3000.00
            s_2026 = await build_deduction_summary(session, company_id, user_id, date(2026, 1, 1), date(2026, 12, 31))
            assert s_2026["taxId"] == "91330100MA20260001"
            assert len(s_2026["rows"]) == 1
            cap_row = s_2026["rows"][0]
            assert cap_row["expenditureType"] == "资本化"
            assert cap_row["completion"] == "已结束"
            assert cap_row["personnel"] == "1000.00"
            assert cap_row["directInput"] == "2000.00"
            assert cap_row["allowedTotal"] == "3000.00"


@pytest.mark.asyncio
async def test_intangible_self_developed_rejects_exceeding_project_capitalized_balance(deduction_sessions):
    company_id, user_id = "c-ia-over", "owner-ia-over"
    async with deduction_sessions() as session:
        async with session.begin():
            project = await create_project(
                session, company_id, user_id,
                {
                    "code": "RD-IA-OVER",
                    "name": "超额结转测试项目",
                    "startDate": date(2026, 1, 1),
                    "capitalizationStartDate": date(2026, 1, 1),
                    "status": "active",
                },
                request_id="create-ia-over-prj",
            )
            # 先造一笔未归集的全局 4301002，验证项目级校验不会放过超出本项目余额的结转
            await create_entry(
                session,
                {
                    "id": "other-cap-pool",
                    "direction": "expense",
                    "amount": "5000.00",
                    "title": "其他项目资本化",
                    "occurDate": "2026-02-01",
                    "voucherAuthority": "legacy_import",
                    "voucherLines": {
                        "debit": [{"accountCode": "4301002", "accountName": "研发支出-资本化支出", "amount": "5000.00"}],
                        "credit": [{"accountCode": "1002", "accountName": "银行存款", "amount": "5000.00"}],
                    },
                },
                company_id=company_id, user_id=user_id, request_id="other-cap-pool", confirm=True,
            )
            await create_entry(
                session,
                {
                    "id": "prj-cap-1",
                    "direction": "expense",
                    "amount": "1000.00",
                    "title": "本项目资本化",
                    "category": "研发支出-费用化支出",
                    "occurDate": "2026-03-01",
                    "payer": "company_account",
                    "rdProjectId": project["id"],
                    "rdExpenseType": "direct_input",
                },
                company_id=company_id, user_id=user_id, request_id="prj-cap-1", confirm=True,
            )
            asset = await create_asset(
                session,
                {
                    "name": "超额软件资产",
                    "category": "software",
                    "acquisitionType": "self_developed",
                    "acquisitionDate": "2026-04-01",
                    "availableForUseDate": "2026-04-01",
                    "originalValue": "1500.00",
                    "usefulLifeMonths": 36,
                    "rdProjectId": project["id"],
                    "rdUseRate": "1.0",
                    "rdAllocationBasis": "资本化形成自研无形资产",
                },
                company_id=company_id, user_id=user_id, request_id="create-over-asset",
            )
            with pytest.raises(AccountingError) as exc:
                await submit_asset(
                    session, asset.id, company_id=company_id, user_id=user_id, request_id="submit-over-asset"
                )
            assert exc.value.code == "RD_PROJECT_CAPITALIZATION_INSUFFICIENT"
            assert exc.value.status_code == 422


@pytest.mark.asyncio
async def test_reconciliation_excludes_closing_and_capitalization_transfer(deduction_sessions):
    company_id, user_id = "c-recon-clean", "owner-recon-clean"
    async with deduction_sessions() as session:
        async with session.begin():
            project = await create_project(
                session, company_id, user_id,
                {
                    "code": "RD-RECON-01",
                    "name": "结转与转资产勾稽测试",
                    "startDate": date(2026, 1, 1),
                    "capitalizationStartDate": date(2026, 7, 1),
                    "status": "active",
                },
                request_id="create-recon-prj",
            )
            await create_entry(
                session,
                {
                    "id": "recon-exp-1",
                    "direction": "expense",
                    "amount": "1000.00",
                    "title": "6月费用化",
                    "category": "研发支出-费用化支出",
                    "occurDate": "2026-06-15",
                    "payer": "company_account",
                    "rdProjectId": project["id"],
                    "rdExpenseType": "direct_input",
                },
                company_id=company_id, user_id=user_id, request_id="recon-exp-1", confirm=True,
            )
            await create_entry(
                session,
                {
                    "id": "closing-pnl-test-2026-06",
                    "direction": "owner_transfer",
                    "amount": "1000.00",
                    "title": "2026年6月期末损益结转",
                    "category": "期末损益结转",
                    "occurDate": "2026-06-30",
                    "entryType": "closing",
                    "voucherAuthority": "system",
                    "voucherLines": {
                        "debit": [{"accountCode": "3103", "accountName": "本年利润", "amount": "1000.00"}],
                        "credit": [{"accountCode": "430100102", "accountName": "研发支出-费用化支出-直接投入", "amount": "1000.00"}],
                    },
                },
                company_id=company_id, user_id=user_id, request_id="close-2026-06", confirm=True,
            )

            await create_entry(
                session,
                {
                    "id": "recon-cap-1",
                    "direction": "expense",
                    "amount": "2000.00",
                    "title": "8月资本化",
                    "category": "研发支出-费用化支出",
                    "occurDate": "2026-08-15",
                    "payer": "company_account",
                    "rdProjectId": project["id"],
                    "rdExpenseType": "personnel",
                },
                company_id=company_id, user_id=user_id, request_id="recon-cap-1", confirm=True,
            )
            asset = await create_asset(
                session,
                {
                    "name": "研发软件结转",
                    "category": "software",
                    "acquisitionType": "self_developed",
                    "acquisitionDate": "2026-08-20",
                    "availableForUseDate": "2026-08-20",
                    "originalValue": "2000.00",
                    "usefulLifeMonths": 36,
                    "rdProjectId": project["id"],
                    "rdUseRate": "1.0",
                    "rdAllocationBasis": "资本化形成自研无形资产",
                },
                company_id=company_id, user_id=user_id, request_id="create-recon-ia",
            )
            await submit_asset(session, asset.id, company_id=company_id, user_id=user_id, request_id="submit-recon-ia")

            summary = await rd_reconciliation_summary(
                session, company_id, user_id, start_date=date(2026, 1, 1), end_date=date(2026, 12, 31)
            )
            assert summary["isReconciled"] is True
            assert summary["ledgerTotal"] == "3000.00"
            assert summary["generalLedgerTotal"] == "3000.00"
            assert summary["capitalizedAllocatedAmount"] == "2000.00"
            assert summary["capitalizedUnallocatedAmount"] == "0.00"
            assert summary["transferredToIntangibleAmount"] == "2000.00"


@pytest.mark.asyncio
async def test_unallocated_excludes_credit_and_closing_lines(deduction_sessions):
    company_id, user_id = "c-unalloc-filter", "owner-unalloc-filter"
    async with deduction_sessions() as session:
        async with session.begin():
            project = await create_project(
                session, company_id, user_id,
                {"code": "RD-UN-01", "name": "待归集过滤测试", "startDate": date(2026, 1, 1), "status": "active"},
                request_id="create-un-prj",
            )
            await create_entry(
                session,
                {
                    "id": "unalloc-exp-ok",
                    "direction": "expense",
                    "amount": "500.00",
                    "title": "正常已归集",
                    "category": "研发支出-费用化支出",
                    "occurDate": "2026-06-10",
                    "payer": "company_account",
                    "rdProjectId": project["id"],
                    "rdExpenseType": "direct_input",
                },
                company_id=company_id, user_id=user_id, request_id="unalloc-exp-ok", confirm=True,
            )
            await create_entry(
                session,
                {
                    "id": "closing-pnl-unalloc-06",
                    "direction": "owner_transfer",
                    "amount": "500.00",
                    "title": "2026年6月期末损益结转",
                    "category": "期末损益结转",
                    "occurDate": "2026-06-30",
                    "entryType": "closing",
                    "voucherAuthority": "system",
                    "voucherLines": {
                        "debit": [{"accountCode": "3103", "accountName": "本年利润", "amount": "500.00"}],
                        "credit": [{"accountCode": "430100102", "accountName": "研发支出-费用化支出-直接投入", "amount": "500.00"}],
                    },
                },
                company_id=company_id, user_id=user_id, request_id="close-un-06", confirm=True,
            )
            await create_entry(
                session,
                {
                    "id": "unalloc-credit-4301",
                    "direction": "income",
                    "amount": "100.00",
                    "title": "4301 贷方退款",
                    "occurDate": "2026-07-01",
                    "voucherAuthority": "legacy_import",
                    "voucherLines": {
                        "debit": [{"accountCode": "1002", "accountName": "银行存款", "amount": "100.00"}],
                        "credit": [{"accountCode": "4301", "accountName": "研发支出", "amount": "100.00"}],
                    },
                },
                company_id=company_id, user_id=user_id, request_id="unalloc-credit", confirm=True,
            )
            unalloc = await unallocated_rd_lines(session, company_id, user_id)
            assert unalloc["count"] == 0


@pytest.mark.asyncio
async def test_deduction_summary_rejects_cross_year_period(deduction_sessions):
    company_id, user_id = "c-cross-year", "owner-cross-year"
    async with deduction_sessions() as session:
        async with session.begin():
            await create_project(
                session, company_id, user_id,
                {"code": "RD-CY", "name": "跨年拒批测试", "startDate": date(2025, 1, 1), "status": "active"},
                request_id="create-cy-prj",
            )
        with pytest.raises(AccountingError) as exc:
            await build_deduction_summary(session, company_id, user_id, date(2025, 1, 1), date(2026, 12, 31))
        assert exc.value.code == "RD_DEDUCTION_PERIOD_CROSS_YEAR"
        assert exc.value.status_code == 422
