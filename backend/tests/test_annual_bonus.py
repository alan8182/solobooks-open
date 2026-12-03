# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""年终奖独立单据、双口径个税比优、研发分摊、银行核销与级联红冲回归测试。"""
from __future__ import annotations

import sqlite3
from decimal import Decimal

import pytest

sqlite3.register_adapter(Decimal, lambda value: format(value, "f"))


async def _setup_company(company_id: str) -> None:
    from sqlalchemy import select
    from db.base import Base
    import db.models  # noqa: F401
    from db.models import Company
    from db.session import get_engine, session_scope
    from services.accounting_core_service import ensure_tenant

    engine = get_engine()
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    async with session_scope() as session:
        await ensure_tenant(session, company_id, "owner-1")
        company = (
            await session.execute(select(Company).where(Company.company_id == company_id))
        ).scalar_one()
        company.payload = {
            **(company.payload or {}),
            "taxId": "91330100MA2ABTEST1",
            "startDate": "2027-01-01",
        }


async def _account_net_balance(company_id: str, account_code: str) -> Decimal:
    from sqlalchemy import select
    from db.models import JournalEntry, JournalLine
    from db.session import session_scope

    async with session_scope() as session:
        rows = (
            await session.execute(
                select(JournalLine.direction, JournalLine.amount)
                .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
                .where(
                    JournalEntry.company_id == company_id,
                    JournalEntry.status.in_(("posted", "reversed")),
                    JournalLine.account_code == account_code,
                )
            )
        ).all()
    total = Decimal("0.00")
    for direction, amount in rows:
        val = Decimal(str(amount or 0))
        total += val if direction == "debit" else -val
    return total


def test_annual_bonus_separate_tax_brackets_and_all_blind_spots():
    """验证 7 级年终奖单独计税临界点与全部 6 个跳档盲区预警。"""
    from services.salary_iit_service import (
        annual_bonus_separate_tax,
        detect_annual_bonus_blind_spot,
    )

    tax_36k, rate_36k, quick_36k = annual_bonus_separate_tax("36000.00")
    assert tax_36k == Decimal("1080.00")
    assert rate_36k == Decimal("0.03")
    assert quick_36k == Decimal("0.00")
    assert detect_annual_bonus_blind_spot("36000.00") is None

    # 多发 1 分钱跳进 10% 档
    tax_over, rate_over, quick_over = annual_bonus_separate_tax("36000.01")
    assert rate_over == Decimal("0.10")
    assert quick_over == Decimal("210.00")
    assert tax_over == Decimal("3390.00")
    spot_1 = detect_annual_bonus_blind_spot("36000.01")
    assert spot_1 is not None
    assert spot_1["safeTarget"] == "36000.00"
    assert Decimal(spot_1["extraNetGain"]) > Decimal("0")

    # 其余 5 个盲区均能准确识别，边界外不误报
    for amount, expected_target in (
        ("150000.00", "144000.00"),
        ("310000.00", "300000.00"),
        ("430000.00", "420000.00"),
        ("680000.00", "660000.00"),
        ("1000000.00", "960000.00"),
    ):
        spot = detect_annual_bonus_blind_spot(amount)
        assert spot is not None, f"未识别盲区 {amount}"
        assert spot["safeTarget"] == expected_target

    assert detect_annual_bonus_blind_spot("40000.00") is None
    assert detect_annual_bonus_blind_spot("144000.00") is None
    assert detect_annual_bonus_blind_spot("170000.00") is None

    # 最高档 45%
    tax_top, rate_top, quick_top = annual_bonus_separate_tax("1200000.00")
    assert rate_top == Decimal("0.45")
    assert quick_top == Decimal("15160.00")
    assert tax_top == Decimal("524840.00")


@pytest.mark.asyncio
async def test_dual_mode_comparison_and_once_per_year_rule():
    """验证低薪员工推荐并入综合所得、高薪推荐单独计税、二批提示年度单独计税已用完。"""
    cid = "c-ab-compare"
    await _setup_company(cid)

    from services.annual_bonus_service import (
        accrue_annual_bonus_sheet,
        create_annual_bonus_sheet,
        update_annual_bonus_sheet,
    )
    from services.salary_iit_service import preview_annual_bonus_tax
    from services.salary_service import (
        accrue_salary_sheet,
        create_employee,
        get_or_create_salary_sheet,
        update_salary_records,
    )
    from services.rd_allocation_service import replace_salary_allocations

    low_emp = await create_employee(cid, "低薪员工", "行政部", 3000, 0, hire_date="2027-01-01")
    high_emp = await create_employee(cid, "高薪员工", "行政部", 12000, 0, hire_date="2027-01-01")

    # 2027-01 起算月有 1 期已计提工资，全年基本减除 60000 未用完，20000 年终奖并入综合所得应为 0 税，推荐 combined
    sheet_01 = await get_or_create_salary_sheet(cid, "2027-01")
    await replace_salary_allocations(cid, "owner-1", "2027-01", [])
    await update_salary_records(cid, "2027-01", [
        {**r, "personal_social_security": "0.00", "company_social_security": "0.00", "personal_tax": "0.00"}
        for r in sheet_01["records"]
    ])
    await accrue_salary_sheet(cid, "owner-1", "2027-01")

    low_preview = await preview_annual_bonus_tax(
        cid, low_emp["id"], 2027, "2027-12", "20000.00"
    )
    assert low_preview["separate"]["tax"] == "600.00"
    assert low_preview["combined"]["tax"] == "0.00"
    assert low_preview["recommendedMode"] == "combined"
    assert low_preview["taxSaving"] == "600.00"
    assert low_preview["separateAlreadyUsed"] is False

    # 高薪员工若已有足够累计收入，验证 separate vs combined 比优能算清
    # 第 1 批给高薪员工使用 separate 并计提
    b1 = await create_annual_bonus_sheet(cid, 2027, accrual_month="2027-12")
    rec_high = next(r for r in b1["records"] if r["employee_id"] == high_emp["id"])
    await update_annual_bonus_sheet(
        cid,
        b1["id"],
        records=[{
            "id": rec_high["id"],
            "bonus_amount": "36000.00",
            "tax_mode": "separate",
            "personal_tax": "1080.00",
            "tax_overridden": False,
        }],
    )
    await accrue_annual_bonus_sheet(cid, "owner-1", b1["id"])

    # 第 2 批再预览同一高薪员工，应标记 separateAlreadyUsed=True 并推荐 combined
    b2 = await create_annual_bonus_sheet(cid, 2027, accrual_month="2027-12", title="第二批激励")
    rec_high_b2 = next(r for r in b2["records"] if r["employee_id"] == high_emp["id"])
    assert rec_high_b2["tax_mode"] == "combined"

    second_preview = await preview_annual_bonus_tax(
        cid, high_emp["id"], 2027, "2027-12", "10000.00", exclude_sheet_id=b2["id"]
    )
    assert second_preview["separateAlreadyUsed"] is True
    assert second_preview["recommendedMode"] == "combined"


@pytest.mark.asyncio
async def test_annual_bonus_lifecycle_rd_reuse_bank_match_and_unaccrue():
    """验证年终奖全闭环：手工覆盖个税、沿用12月研发分摊、跨年银行核销、级联红冲与关账拦截。"""
    cid = "c-ab-lifecycle"
    await _setup_company(cid)

    from sqlalchemy import select
    from db.models import JournalEntry, JournalLine
    from db.session import session_scope
    from services.accounting_core_service import close_period
    from services.annual_bonus_service import (
        accrue_annual_bonus_sheet,
        apply_annual_bonus_payment_from_statement,
        create_annual_bonus_sheet,
        export_annual_bonus_sheet_csv,
        export_annual_bonus_slip_csv,
        get_annual_bonus_sheet,
        list_annual_bonus_payment_suggestions,
        unaccrue_annual_bonus_sheet,
        update_annual_bonus_sheet,
    )
    from services.bank_service import _ensure_schema as _ensure_bank_schema
    from services.database import get_conn
    from datetime import date
    from services.rd_allocation_service import replace_salary_allocations
    from services.rd_service import create_project
    from services.salary_service import create_employee

    rd_emp = await create_employee(cid, "研发张", "研发部", 10000, 0, is_owner=True, hire_date="2027-01-01")
    admin_emp = await create_employee(cid, "行政李", "行政部", 6000, 0, hire_date="2027-01-01")

    async with session_scope() as session:
        project = await create_project(
            session,
            cid,
            "owner-1",
            {"code": "RD-AB-1", "name": "核心算法研发", "startDate": date(2027, 1, 1), "status": "active"},
            request_id="req-create-rd-ab",
        )
    await replace_salary_allocations(
        cid,
        "owner-1",
        "2027-12",
        [{
            "employeeId": rd_emp["id"],
            "projectId": project["id"],
            "allocationRate": "0.6",
            "allocationBasis": "研发工时占60%",
        }],
    )

    sheet = await create_annual_bonus_sheet(cid, 2027, accrual_month="2027-12")
    rec_rd = next(r for r in sheet["records"] if r["employee_id"] == rd_emp["id"])
    rec_admin = next(r for r in sheet["records"] if r["employee_id"] == admin_emp["id"])

    # 研发张 10000 手工微调个税为 250；行政李 20000 按单独计税 600
    updated = await update_annual_bonus_sheet(
        cid,
        sheet["id"],
        records=[
            {
                "id": rec_rd["id"],
                "bonus_amount": "10000.00",
                "tax_mode": "separate",
                "personal_tax": "250.00",
                "tax_overridden": True,
            },
            {
                "id": rec_admin["id"],
                "bonus_amount": "20000.00",
                "tax_mode": "separate",
                "personal_tax": "600.00",
                "tax_overridden": False,
            },
        ],
    )
    assert updated["totalBonus"] == "30000.00"
    assert updated["totalTax"] == "850.00"
    assert updated["totalNet"] == "29150.00"

    # 计提：10000*0.6=6000 进 430100101；(10000*0.4 + 20000)=24000 进 5602001；贷 221101=29150, 2221012=850
    accrued = await accrue_annual_bonus_sheet(cid, "owner-1", sheet["id"])
    assert accrued["status"] == "accrued"
    assert accrued["accrual_voucher_id"]
    async with session_scope() as session:
        acc_entry = (
            await session.execute(select(JournalEntry).where(JournalEntry.id == accrued["accrual_voucher_id"]))
        ).scalar_one()
        assert acc_entry.occurred_on.isoformat() == "2027-12-31"
        lines = (
            await session.execute(select(JournalLine).where(JournalLine.journal_entry_id == acc_entry.id))
        ).scalars().all()
        by_code = {line.account_code: (line.direction, line.amount) for line in lines}
        assert by_code["430100101"] == ("debit", Decimal("6000.00"))
        assert by_code["5602001"] == ("debit", Decimal("24000.00"))
        assert by_code["221101"] == ("credit", Decimal("29150.00"))
        assert by_code["2221012"] == ("credit", Decimal("850.00"))

    # 业主工资汇总含已计提年终奖
    from services.salary_service import sum_owner_salary_cost

    owner_cost = await sum_owner_salary_cost(cid, 2027)
    assert owner_cost == Decimal("10000.00")

    # 造两条次年 1 月银行付款流水（一笔年终奖实发 29150，一笔个税 850）
    await _ensure_bank_schema()
    conn = await get_conn()
    try:
        await conn.execute(
            "INSERT INTO bank_statements (id, company_id, transaction_date, description, amount, balance, statement_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, 0, ?, ?)",
            ("stmt-ab-pay", cid, "2028-01-20", "网银代发2027年终奖", "-29150.00", "stmt-ab-pay", "2028-01-20T10:00:00Z"),
        )
        await conn.execute(
            "INSERT INTO bank_statements (id, company_id, transaction_date, description, amount, balance, statement_id, created_at) "
            "VALUES (?, ?, ?, ?, ?, 0, ?, ?)",
            ("stmt-ab-tax", cid, "2028-01-22", "扣缴年终奖个人所得税", "-850.00", "stmt-ab-tax", "2028-01-22T10:00:00Z"),
        )
        await conn.commit()
    finally:
        await conn.close()

    suggestions = await list_annual_bonus_payment_suggestions(cid)
    assert suggestions["total"] == 2
    kinds = {item["kind"]: item for item in suggestions["suggestions"]}
    assert kinds["pay"]["confidence"] == "high"
    assert kinds["tax"]["confidence"] == "high"

    # 确认核销发放与缴税
    paid_res = await apply_annual_bonus_payment_from_statement(
        cid, "owner-1", sheet["id"], "pay", "stmt-ab-pay", "req-ab-pay"
    )
    assert paid_res["linked"] is True
    assert paid_res["status"] == "paid"

    tax_res = await apply_annual_bonus_payment_from_statement(
        cid, "owner-1", sheet["id"], "tax", "stmt-ab-tax", "req-ab-tax"
    )
    assert tax_res["linked"] is True
    assert tax_res["taxPaymentStatus"] == "posted"

    assert await _account_net_balance(cid, "221101") == Decimal("0.00")
    assert await _account_net_balance(cid, "2221012") == Decimal("0.00")

    # CSV 导出可用
    sheet_csv, sheet_fname = await export_annual_bonus_sheet_csv(cid, sheet["id"])
    assert "研发张" in sheet_csv and "29150.00" in sheet_csv
    assert "2027" in sheet_fname
    slip_csv, slip_fname = await export_annual_bonus_slip_csv(cid, sheet["id"], rec_rd["id"])
    assert "研发张" in slip_csv and "9750.00" in slip_csv
    assert "研发张" in slip_fname

    # 存在下游凭证时不勾选 include_payments 禁止直接撤销
    with pytest.raises(ValueError, match="年终奖发放"):
        await unaccrue_annual_bonus_sheet(cid, "owner-1", sheet["id"], reason="测试阻断")

    # 级联红冲 + 解除银行对账 + 归零科目余额
    unaccrued = await unaccrue_annual_bonus_sheet(
        cid, "owner-1", sheet["id"], reason="金额调整重算", include_payments=True
    )
    assert unaccrued["status"] == "draft"
    assert unaccrued["unmatchedStatementCount"] == 2
    assert len(unaccrued["reversedVoucherIds"]) == 3
    assert await _account_net_balance(cid, "430100101") == Decimal("0.00")
    assert await _account_net_balance(cid, "5602001") == Decimal("0.00")

    # 重计提不撞 DUPLICATE_SOURCE
    re_accrued = await accrue_annual_bonus_sheet(cid, "owner-1", sheet["id"])
    assert re_accrued["status"] == "accrued"
    assert int(re_accrued["accrual_generation"]) == 1
    assert (await get_annual_bonus_sheet(cid, sheet["id"]))["accrual_voucher_id"] == re_accrued["accrual_voucher_id"]

    # 关账 2027-12 前先补齐 12 月常规工资计提，关账后严禁跨期红冲
    from services.salary_service import accrue_salary_sheet, get_or_create_salary_sheet

    await get_or_create_salary_sheet(cid, "2027-12")
    await accrue_salary_sheet(cid, "owner-1", "2027-12")
    async with session_scope() as session:
        await close_period(session, cid, "2027-12", user_id="owner-1", request_id="req-close-2027-12")
    from core.errors import AccountingError

    with pytest.raises(AccountingError) as close_exc:
        await unaccrue_annual_bonus_sheet(
            cid, "owner-1", sheet["id"], reason="关账后测试", include_payments=True
        )
    assert close_exc.value.code == "PERIOD_CLOSED"


@pytest.mark.asyncio
async def test_combined_tax_settlement_and_monthly_iit_linkage():
    """验证合并缴税标记/撤销，以及「并入/单独」对后续月份累计预扣个税的影响。"""
    cid = "c-ab-iit-link"
    await _setup_company(cid)

    from services.annual_bonus_service import (
        accrue_annual_bonus_sheet,
        create_annual_bonus_sheet,
        delete_draft_annual_bonus_sheet,
        mark_annual_bonus_tax_combined,
        update_annual_bonus_sheet,
    )
    from services.salary_iit_service import preview_individual_income_tax
    from services.salary_service import create_employee

    emp_sep = await create_employee(cid, "单独甲", "行政部", 6000, 0, hire_date="2027-01-01")
    emp_comb = await create_employee(cid, "并入乙", "行政部", 6000, 0, hire_date="2027-01-01")

    # 2027-01 发放一批年终奖，单独甲选 separate，并入乙选 combined
    b1 = await create_annual_bonus_sheet(cid, 2027, accrual_month="2027-01", title="春节激励")
    rec_sep = next(r for r in b1["records"] if r["employee_id"] == emp_sep["id"])
    rec_comb = next(r for r in b1["records"] if r["employee_id"] == emp_comb["id"])
    await update_annual_bonus_sheet(
        cid,
        b1["id"],
        records=[
            {
                "id": rec_sep["id"],
                "bonus_amount": "30000.00",
                "tax_mode": "separate",
                "personal_tax": "900.00",
                "tax_overridden": False,
            },
            {
                "id": rec_comb["id"],
                "bonus_amount": "12000.00",
                "tax_mode": "combined",
                "personal_tax": "210.00",
                "tax_overridden": False,
            },
        ],
    )
    await accrue_annual_bonus_sheet(cid, "owner-1", b1["id"])

    # 标记并撤销「已随月薪合并缴税」
    combined_marked = await mark_annual_bonus_tax_combined(cid, "owner-1", b1["id"], note="随1月工资申报")
    assert combined_marked["taxPaymentStatus"] == "settled_combined"
    undone = await mark_annual_bonus_tax_combined(cid, "owner-1", b1["id"], undo=True)
    assert undone["taxPaymentStatus"] == "unpaid"

    # 2027-02 月度个税试算：单独甲不计入 2 月 priorGross；并入乙计入 12000 与 210
    iit_sep = await preview_individual_income_tax(
        cid, emp_sep["id"], "2027-02", gross="6000.00", withheld="0.00"
    )
    assert iit_sep["priorGross"] == "0.00"
    assert iit_sep["priorTax"] == "0.00"

    iit_comb = await preview_individual_income_tax(
        cid, emp_comb["id"], "2027-02", gross="6000.00", withheld="0.00"
    )
    assert iit_comb["priorGross"] == "12000.00"
    assert iit_comb["priorTax"] == "210.00"

    # 草稿批支持删除
    draft_b2 = await create_annual_bonus_sheet(cid, 2027, accrual_month="2027-12")
    assert await delete_draft_annual_bonus_sheet(cid, draft_b2["id"]) is True


def test_annual_bonus_router_smoke(client, auth_headers):
    """验证年终奖 FastAPI 路由注册与鉴权正常响应。"""
    res = client.get("/api/salary/annual-bonus/sheets", headers=auth_headers)
    assert res.status_code == 200
    assert "items" in res.json()
