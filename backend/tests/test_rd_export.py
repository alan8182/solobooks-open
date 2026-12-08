# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""研发官方 14 列辅助账 / 17 列汇总表 / 审计底稿导出回归。

针对根因的回归点：
- 官方辅助账只列「活动凭证」：被冲销原凭证与冲销凭证不得重复出现（唯一活凭证）；
- 委托境内/境外按 is_overseas 拆列，折旧/摊销按凭证贷方科目（1602/1702）拆列；
- 「合计」列由分项两位小数重算，不允许 float 累加尾巴；
- 汇总表包含 17 列、税号/属期/4个汇总行及 2021 年第 28 号公告限额计算；
- 跨年资本化项目分设「-资本化」sheet，并在跨年年度显示「期初余额」行；
- 审计底稿必须把未归集行与资本化（4301002）亮出来，不得静默吞掉口径差异。

HTTP 用例（client fixture 跑在共享测试库上）只做**本项目内**断言；
需要精确全量数字的用例走独立内存库（export_sessions），避免跨用例污染。
"""
from __future__ import annotations

import io
from datetime import date
from uuid import uuid4

import pytest
from openpyxl import load_workbook
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from db.base import Base
from db.models import Company, RdJournalLineDetail
from services.accounting_core_service import create_entry
from services.intangible_asset_service import create_asset, submit_asset
from services.rd_export_service import build_audit_papers_workbook, build_official_auxiliary_workbook
from services.rd_service import create_evidence_document, create_project

# HTTP 用例共享库上「本文件自己的项目」可以精确断言（项目维度隔离）；
# 全量汇总数字只在内存库用例里断言。


def _active_project(client, auth_headers_fixture, *, start="2026-01-01", end="2027-12-31"):
    response = client.post(
        "/api/rd/projects",
        headers=auth_headers_fixture,
        json={
            "code": f"RD-{uuid4().hex[:8]}",
            "name": "官方辅助账导出测试项目",
            "startDate": start,
            "endDate": end,
            "status": "active",
            "initiationDocumentStatus": "complete",
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def _confirm_rd(client, auth_headers_fixture, *, project_id, expense_type, amount, date_text, overseas=False):
    response = client.post(
        "/api/record/confirm",
        headers={**auth_headers_fixture, "Idempotency-Key": f"rd-export-{uuid4()}"},
        json={
            "direction": "expense",
            "amount": amount,
            "title": "官方辅助账导出测试支出",
            "category": "研发支出-费用化支出",
            "occurDate": date_text,
            "payer": "company_account",
            "rdProjectId": project_id,
            "rdExpenseType": expense_type,
            "rdOriginalAmount": amount,
            "rdAllocationMethod": "direct",
            "rdIsOverseas": overseas,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["entry"]


def _workbook_from_response(response):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    return load_workbook(io.BytesIO(response.content), data_only=False)


def _detail_rows(sheet):
    return [
        [cell.value for cell in row[:14]]
        for row in sheet.iter_rows(min_row=7)
        if row[0].value not in (None, "合计金额") and not str(row[0].value or "").startswith("会计主管")
        and row[5].value is not None
    ]


def test_official_auxiliary_export_splits_columns_and_excludes_reversals(client, auth_headers):
    project_a = _active_project(client, auth_headers)
    project_b = _active_project(client, auth_headers)

    personnel_entry = _confirm_rd(
        client, auth_headers,
        project_id=project_a["id"], expense_type="personnel", amount="1000.00", date_text="2026-06-15",
    )
    _confirm_rd(
        client, auth_headers,
        project_id=project_a["id"], expense_type="outsourced", amount="800.00", date_text="2026-06-16",
    )
    _confirm_rd(
        client, auth_headers,
        project_id=project_b["id"], expense_type="outsourced", amount="600.00", date_text="2026-06-17",
        overseas=True,
    )

    # 折旧：固定资产 60% 研发使用 → 430100103 借 60.00，贷方 1602 累计折旧
    asset = client.post(
        "/api/asset/assets",
        headers=auth_headers,
        json={
            "name": f"导出测试设备-{uuid4().hex[:5]}",
            "originalValue": "1200.00",
            "acquisitionDate": "2026-05-01",
            "availableForUseDate": "2026-05-01",
            "category": "electronics",
            "usefulLifeMonths": 12,
            "residualValue": "0",
            "depreciationMethod": "straight_line",
            "rdProjectId": project_a["id"],
            "rdUseRate": "0.60",
            "rdAllocationBasis": "设备使用日志：研发使用时长占60%",
        },
    )
    assert asset.status_code == 200, asset.text
    client.post(f"/api/asset/assets/{asset.json()['id']}/submit", headers=auth_headers)
    depreciation_run = client.post(
        "/api/asset/depreciation/run", headers=auth_headers, json={"period": "2026-06"}
    )
    assert depreciation_run.status_code == 200, depreciation_run.text

    # 摊销：无形资产 50% 研发使用 → 430100103 借 25.00，贷方 1702 累计摊销
    # （软件类摊销年限须 24-120 个月：1200 ÷ 24 = 50/月，× 50% = 25.00）
    intangible = client.post(
        "/api/intangible/assets",
        headers=auth_headers,
        json={
            "name": f"导出测试软件-{uuid4().hex[:5]}",
            "category": "software",
            "acquisitionDate": "2026-05-01",
            "availableForUseDate": "2026-05-01",
            "originalValue": "1200.00",
            "usefulLifeMonths": 24,
            "rdProjectId": project_b["id"],
            "rdUseRate": "0.50",
            "rdAllocationBasis": "研发使用记录：占50%",
        },
    )
    assert intangible.status_code == 200, intangible.text
    client.post(f"/api/intangible/assets/{intangible.json()['id']}/submit", headers=auth_headers)
    amortization_run = client.post(
        "/api/intangible/amortization/run", headers=auth_headers, json={"period": "2026-06"}
    )
    assert amortization_run.status_code == 200, amortization_run.text

    # 冲销人员人工凭证：官方辅助账必须把它与冲销凭证一起排除
    reversed_entry = client.post(
        f"/api/record/entries/{personnel_entry['id']}/reverse",
        headers={**auth_headers, "Idempotency-Key": f"rd-reverse-{uuid4()}"},
        json={"reason": "导出回归：冲销后不得重复列示"},
    )
    assert reversed_entry.status_code == 200, reversed_entry.text

    response = client.get(
        "/api/rd/export/auxiliary?startDate=2026-01-01&endDate=2026-12-31",
        headers=auth_headers,
    )
    wb = _workbook_from_response(response)

    code_a, code_b = project_a["code"], project_b["code"]
    # 共享测试库上可能有其他用例的项目，只要求本用例的两个项目 sheet + 固定 sheet 存在
    assert {"汇总表（2026）", "填写说明", f"{code_a}（2026年）", f"{code_b}（2026年）"} <= set(wb.sheetnames)

    sheet_a = wb[f"{code_a}（2026年）"]
    assert sheet_a.cell(4, 1).value == "凭证信息"
    assert sheet_a.cell(4, 5).value == "会计凭证记载金额"
    assert sheet_a.cell(4, 6).value == "税法规定的归集金额"
    assert [sheet_a.cell(5, col).value for col in range(1, 5)] == ["日期", "种类", "号数", "摘要"]
    assert [sheet_a.cell(5, col).value for col in range(7, 13)] == [
        "人员人工费用", "直接投入费用", "折旧费用", "无形资产摊销", "新产品设计费等", "其他相关费用",
    ]
    assert [sheet_a.cell(6, 13).value, sheet_a.cell(6, 14).value] == [
        "委托境内机构或个人进行研发活动所发生的费用",
        "委托境外机构进行研发活动所发生的费用",
    ]

    rows_a = _detail_rows(sheet_a)
    domestic_row = next(row for row in rows_a if row[12] is not None)
    assert domestic_row[1] == "记"
    assert domestic_row[12] == 800.0 and domestic_row[4] == 800.0 and domestic_row[5] == 800.0
    depreciation_row = next(row for row in rows_a if row[8] is not None)
    assert depreciation_row[8] == 60.0 and depreciation_row[5] == 60.0
    assert all(row[6] is None for row in rows_a), "被冲销的人员人工行不得出现"

    total_row = next(
        row for row in sheet_a.iter_rows(min_row=1) if row[0].value == "合计金额"
    )
    total_cells = [cell.value for cell in total_row[:14]]
    assert total_cells[4] == 860.0 and total_cells[5] == 860.0  # 800 + 60，两位小数无 float 尾巴
    assert total_cells[12] == 800.0 and total_cells[8] == 60.0

    sheet_b = wb[f"{code_b}（2026年）"]
    rows_b = _detail_rows(sheet_b)
    overseas_row = next(row for row in rows_b if row[13] is not None)
    assert overseas_row[13] == 600.0
    amortization_row = next(row for row in rows_b if row[9] is not None)
    assert amortization_row[9] == 25.0  # 600 × 50% ÷ 12

    summary_sheet = wb["汇总表（2026）"]
    assert summary_sheet.cell(1, 1).value == "2021版研发支出辅助账汇总表"
    assert [cell.value for cell in summary_sheet[5][5:17]] == [
        "1", "2", "3", "4", "5", "6", "7.1", "7.2", "8.1", "8.2", "8.3", "8.4",
    ]
    summary_codes = [row[0].value for row in summary_sheet.iter_rows(min_row=6) if row[0].value]
    assert code_a in summary_codes and code_b in summary_codes
    assert "资本化金额小计" in summary_codes
    assert "费用化金额小计" in summary_codes
    assert "    其中：其他事项" in summary_codes
    assert "金额合计" in summary_codes


@pytest.fixture
async def export_sessions():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        poolclass=StaticPool,
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


def _rd_debit_line(project_id: str, expense_type: str, account_code: str, account_name: str, amount: str, *, overseas=False) -> dict:
    return {
        "accountCode": account_code, "accountName": account_name, "amount": amount,
        "rdDetail": {
            "projectId": project_id, "expenseType": expense_type,
            "originalAmount": amount, "allocationMethod": "direct",
            "isOverseas": overseas,
        },
    }


def _rd_entry_payload(entry_id: str, occur_date: str, debit_line: dict, amount: str, *, credit_code="1002", credit_name="银行存款") -> dict:
    return {
        "id": entry_id,
        "direction": "expense",
        "amount": amount,
        "occurDate": occur_date,
        "sourceType": "manual",
        "voucherLines": {
            "debit": [debit_line],
            "credit": [{"accountCode": credit_code, "accountName": credit_name, "amount": amount}],
        },
    }


@pytest.mark.asyncio
async def test_audit_papers_export_structure_and_evidence(export_sessions):
    """独立内存库：审定表/检查表结构与证据列（凭证级 + 项目级兜底）。"""
    company_id = "c-rd-paper-structure"
    user_id = "owner-rd-paper"
    async with export_sessions() as session:
        async with session.begin():
            project = await create_project(
                session, company_id, user_id,
                {
                    "code": "RD-PAPER-A",
                    "name": "底稿结构测试项目",
                    "startDate": date(2026, 1, 1),
                    "endDate": date(2027, 12, 31),
                    "status": "active",
                    "initiationDocumentStatus": "complete",
                },
                request_id="create-rd-paper-a",
            )
            entry = await create_entry(
                session,
                _rd_entry_payload(
                    "paper-a-entry", "2026-07-01",
                    _rd_debit_line(project["id"], "direct_input", "430100102", "研发支出-费用化支出-直接投入", "1200.00"),
                    "1200.00",
                ),
                company_id=company_id, user_id=user_id, request_id="paper-a-entry", confirm=True,
            )
            await create_evidence_document(
                session, company_id, user_id,
                {
                    "projectId": project["id"], "entryId": entry.id,
                    "documentType": "invoice", "referenceNo": "INV-AUDIT-001", "status": "available",
                },
                request_id="paper-evidence-entry",
            )
            await create_evidence_document(
                session, company_id, user_id,
                {
                    "projectId": project["id"],
                    "documentType": "material_issue", "referenceNo": "出库单-AUDIT-001", "status": "available",
                },
                request_id="paper-evidence-project",
            )

    async with export_sessions() as session:
        workbook, filename = await build_audit_papers_workbook(
            session,
            company_id=company_id,
            user_id=user_id,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            company_name="底稿测试公司",
        )
    assert "待归集凭证检查表" not in workbook.sheetnames, "全部归集后不得出现待归集表"
    assert "人员人工审定表" not in workbook.sheetnames, "无数据的类别不得出空表"

    summary = workbook["研发费用汇总审定表"]
    year_row = next(row for row in summary.iter_rows(min_row=6) if row[0].value == "2026年")
    assert [year_row[0].value, year_row[1].value, year_row[2].value, year_row[3].value, year_row[4].value] == [
        "2026年", 1200.0, 1200.0, 0.0, 0,
    ]

    check_sheet = workbook["2026检查表-直接投入"]
    check_row = [cell.value for cell in check_sheet[9][:10]]
    assert check_row[0] == "2026-07-01"
    assert check_row[3] == 1200.0  # 账面金额
    assert check_row[5] == "INV-AUDIT-001"  # 附件：凭证级证据优先
    assert check_row[6] == 1200.0  # 确认金额
    assert check_row[7] == 1200.0  # 项目确认金额列
    assert check_row[8] == 0.0  # 验证列
    assert project["name"] in str(check_row[9])

    conclusion_cells = [
        cell.value for row in check_sheet.iter_rows() for cell in row
        if isinstance(cell.value, str) and cell.value.startswith("审计结论")
    ]
    assert any("1200.00 元" in text for text in conclusion_cells)
    assert filename.startswith("研发费用审计底稿_")


@pytest.mark.asyncio
async def test_audit_papers_surface_unallocated_and_capitalized(export_sessions):
    """未归集 4301 行与资本化 4301002 必须在审计底稿里可见（差异不掩盖）。"""
    company_id = "c-rd-paper-coverage"
    user_id = "owner-rd-paper"
    async with export_sessions() as session:
        async with session.begin():
            project = await create_project(
                session, company_id, user_id,
                {
                    "code": "RD-PAPER-B",
                    "name": "底稿口径测试项目",
                    "startDate": date(2026, 1, 1),
                    "endDate": date(2027, 12, 31),
                    "status": "active",
                    "initiationDocumentStatus": "complete",
                },
                request_id="create-rd-paper-b",
            )
            await create_entry(
                session,
                _rd_entry_payload(
                    "paper-allocated", "2026-07-01",
                    _rd_debit_line(project["id"], "personnel", "430100101", "研发支出-费用化支出-人员人工", "1000.00"),
                    "1000.00",
                ),
                company_id=company_id, user_id=user_id, request_id="paper-allocated", confirm=True,
            )
            await create_entry(
                session,
                _rd_entry_payload(
                    "paper-unallocated", "2026-07-02",
                    {"accountCode": "4301", "accountName": "研发支出", "amount": "300.00"},
                    "300.00", credit_code="2241", credit_name="其他应付款",
                ),
                company_id=company_id, user_id=user_id, request_id="paper-unallocated", confirm=True,
            )
            await create_entry(
                session,
                _rd_entry_payload(
                    "paper-capitalized", "2026-07-03",
                    {"accountCode": "4301002", "accountName": "研发支出-资本化支出", "amount": "500.00"},
                    "500.00",
                ),
                company_id=company_id, user_id=user_id, request_id="paper-capitalized", confirm=True,
            )

    async with export_sessions() as session:
        workbook, _filename = await build_audit_papers_workbook(
            session,
            company_id=company_id,
            user_id=user_id,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            company_name="底稿测试公司",
        )
    assert "待归集凭证检查表" in workbook.sheetnames
    assert "人员人工审定表" in workbook.sheetnames
    unallocated_sheet = workbook["待归集凭证检查表"]
    unallocated_rows = [
        [cell.value for cell in row[:7]] for row in unallocated_sheet.iter_rows(min_row=6)
        if row[3].value is not None  # 只取明细行（合计行 col4 为空，结论行整行只有 A 列）
    ]
    assert len(unallocated_rows) == 2
    assert {(row[3], row[5]) for row in unallocated_rows} == {("4301", 300.0), ("4301002", 500.0)}

    summary_sheet = workbook["研发费用汇总审定表"]
    summary_values = [cell.value for row in summary_sheet.iter_rows() for cell in row if cell.value is not None]
    assert any("4301002" in str(value) and "500" in str(value) for value in summary_values), \
        "资本化净额必须在汇总审定表亮出"
    assert any("未纳入研发费用归集" in str(value) for value in summary_values)

    year_row = next(
        row for row in summary_sheet.iter_rows(min_row=6) if row[0].value == "2026年"
    )
    # 账面（4301 净额）= 1000 + 300 + 500；归集 = 1000；差异 = 未归集 300 + 资本化未归集 500
    assert float(year_row[1].value) == 1800.0
    assert float(year_row[2].value) == 1000.0
    assert float(year_row[3].value) == 800.0
    assert year_row[4].value == 2

    # 勾稽汇总同样要把资本化边界亮出来（4301002 有未归集净额 → note 非空）
    from services.rd_service import rd_reconciliation_summary

    async with export_sessions() as session:
        reconciliation = await rd_reconciliation_summary(
            session, company_id, user_id,
            start_date=date(2026, 1, 1), end_date=date(2026, 12, 31),
            policy_version="cn-rd-subsidy-generic-2026-v1",
        )
    assert reconciliation["capitalizedExpenseAmount"] == "500.00"
    assert reconciliation["capitalizedUnallocatedAmount"] == "500.00"
    assert "500.00" in reconciliation["capitalizedExpenseNote"]
    assert "未纳入研发费用归集" in reconciliation["capitalizedExpenseNote"]


@pytest.mark.asyncio
async def test_rd_detail_is_overseas_roundtrip(export_sessions):
    """is_overseas 落库：outsourced 境外保存 True，非委外强制归一 False。"""
    company_id = "c-rd-overseas"
    user_id = "owner-rd-overseas"
    async with export_sessions() as session:
        async with session.begin():
            project = await create_project(
                session, company_id, user_id,
                {
                    "code": "RD-OS-01",
                    "name": "境外标志测试项目",
                    "startDate": date(2026, 1, 1),
                    "endDate": date(2027, 12, 31),
                    "status": "active",
                },
                request_id="create-rd-os-project",
            )
            await create_entry(
                session,
                _rd_entry_payload(
                    "overseas-yes", "2026-07-01",
                    _rd_debit_line(project["id"], "outsourced", "430100106", "研发支出-费用化支出-委外研发费", "800.00", overseas=True),
                    "800.00",
                ),
                company_id=company_id, user_id=user_id, request_id="overseas-yes", confirm=True,
            )
            await create_entry(
                session,
                _rd_entry_payload(
                    "overseas-normalized", "2026-07-02",
                    _rd_debit_line(project["id"], "direct_input", "430100102", "研发支出-费用化支出-直接投入", "500.00", overseas=True),
                    "500.00",
                ),
                company_id=company_id, user_id=user_id, request_id="overseas-normalized", confirm=True,
            )

    async with export_sessions() as session:
        details = (await session.execute(
            select(RdJournalLineDetail).order_by(RdJournalLineDetail.journal_line_id)
        )).scalars().all()
    flags = {detail.expense_type: bool(detail.is_overseas) for detail in details}
    assert flags == {"outsourced": True, "direct_input": False}, "非委外类别的境外标志必须被强制归一为 False"


@pytest.mark.asyncio
async def test_official_export_summary_and_capitalized_opening_balance(export_sessions):
    """独立内存库：验证汇总表纳税人识别号/限额/4个汇总行，以及跨年资本化表期初余额行。"""
    company_id = "c-rd-export-cap"
    user_id = "owner-rd-export-cap"
    async with export_sessions() as session:
        async with session.begin():
            project = await create_project(
                session, company_id, user_id,
                {
                    "code": "RD-CAP-EXP",
                    "name": "跨年资本化导出测试",
                    "startDate": date(2025, 1, 1),
                    "endDate": date(2026, 12, 31),
                    "capitalizationStartDate": date(2025, 6, 1),
                    "status": "active",
                    "initiationDocumentStatus": "complete",
                },
                request_id="create-cap-exp-prj",
            )
            comp = await session.get(Company, company_id)
            comp.payload = {"name": "汇总导出测试公司", "taxId": "91330100MA20269999"}
            await session.flush()

            await create_entry(
                session,
                {
                    "id": "cap-exp-2025",
                    "direction": "expense",
                    "amount": "900.00",
                    "title": "2025资本化",
                    "category": "研发支出-费用化支出",
                    "occurDate": "2025-10-15",
                    "payer": "company_account",
                    "rdProjectId": project["id"],
                    "rdExpenseType": "personnel",
                },
                company_id=company_id, user_id=user_id, request_id="cap-exp-2025", confirm=True,
            )
            await create_entry(
                session,
                {
                    "id": "cap-exp-2026",
                    "direction": "expense",
                    "amount": "200.00",
                    "title": "2026资本化其他费用",
                    "category": "研发支出-费用化支出",
                    "occurDate": "2026-03-10",
                    "payer": "company_account",
                    "rdProjectId": project["id"],
                    "rdExpenseType": "other",
                },
                company_id=company_id, user_id=user_id, request_id="cap-exp-2026", confirm=True,
            )
            asset = await create_asset(
                session,
                {
                    "name": "自研软件",
                    "category": "software",
                    "acquisitionType": "self_developed",
                    "acquisitionDate": "2026-06-20",
                    "availableForUseDate": "2026-06-20",
                    "originalValue": "1100.00",
                    "usefulLifeMonths": 36,
                    "rdProjectId": project["id"],
                    "rdUseRate": "1.0",
                    "rdAllocationBasis": "资本化形成自研无形资产",
                },
                company_id=company_id, user_id=user_id, request_id="create-cap-exp-ia",
            )
            await submit_asset(session, asset.id, company_id=company_id, user_id=user_id, request_id="submit-cap-exp-ia")

    async with export_sessions() as session:
        wb, _ = await build_official_auxiliary_workbook(
            session,
            company_id=company_id,
            user_id=user_id,
            start_date=date(2026, 1, 1),
            end_date=date(2026, 12, 31),
            project_id=None,
            company_name="汇总导出测试公司",
        )

    assert "汇总表（2026）" in wb.sheetnames
    cap_sheet_name = "RD-CAP-EXP-资本化（2026年）"
    assert cap_sheet_name in wb.sheetnames

    summary_ws = wb["汇总表（2026）"]
    assert "91330100MA20269999" in str(summary_ws.cell(2, 1).value)
    total_row = next(r for r in summary_ws.iter_rows(min_row=6) if r[0].value == "金额合计")
    assert total_row[4].value == 1000.0  # 前五项 900 + 其他限额 100
    assert total_row[12].value == 100.0  # 第 7.2 列 = min(200, 900/9) = 100

    cap_ws = wb[cap_sheet_name]
    opening_row = next(r for r in cap_ws.iter_rows(min_row=7) if r[0].value == "期初余额")
    assert opening_row[5].value == 900.0 and opening_row[6].value == 900.0
    cap_total_row = next(r for r in cap_ws.iter_rows(min_row=7) if r[0].value == "合计金额")
    assert cap_total_row[5].value == 1100.0
