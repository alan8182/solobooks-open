# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""员工花名册批量导入回归测试。

覆盖：
1. 姓名+部门判重、身份证号优先判重、文件内重复；
2. 逐行错误（缺姓名/部门、坏日期、负数、坏身份证/银行卡）；
3. 重复导入幂等、部门自动登记、已离职返聘提示；
4. 列表接口不暴露 PII、编辑详情返回完整值。
"""
import pytest


async def _setup_company(company_id: str) -> None:
    from db.base import Base
    import db.models  # noqa: F401
    from db.session import get_engine, session_scope
    from services.accounting_core_service import ensure_tenant

    engine = get_engine()
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with session_scope() as session:
        await ensure_tenant(session, company_id, "owner-1")


def _base_row(**over):
    row = {
        "row": 2,
        "name": "李四",
        "department": "研发部",
        "hire_date": "2026-11-01",
        "base_salary": 8000,
        "social_security_base": 8000,
        "housing_fund_base": None,
        "special_additional_deduction": 0,
        "is_owner": False,
        "id_card_no": None,
        "bank_account_no": None,
    }
    row.update(over)
    return row


@pytest.mark.asyncio
async def test_import_employees_skips_duplicate_by_name_and_department():
    cid = "c-emp-import-name"
    await _setup_company(cid)
    from services.salary_service import create_employee, import_employees, list_employees, parse_employee_import

    await create_employee(cid, "张三", "研发部", 10000, 10000)
    rows = [
        _base_row(row=2, name="李四"),
        _base_row(row=3, name="张三", department="研发部"),
    ]

    preview = await parse_employee_import(cid, rows)
    assert preview["valid_count"] == 1
    assert preview["duplicate_count"] == 1
    assert "同姓名+部门" in preview["rows"][1]["reasons"][0]

    result = await import_employees(cid, rows)
    assert result["imported"] == 1
    assert sorted(e["name"] for e in await list_employees(cid)) == ["张三", "李四"]


@pytest.mark.asyncio
async def test_import_employees_prefers_id_card_and_flags_file_duplicate():
    cid = "c-emp-import-idcard"
    await _setup_company(cid)
    from services.salary_service import create_employee, import_employees, list_employees, parse_employee_import

    id_card = "330102199001011234"
    await create_employee(cid, "王五", "行政部", 6000, 6000, id_card_no=id_card)
    rows = [
        _base_row(row=2, name="赵六", department="市场部", id_card_no=id_card),
        _base_row(row=3, name="孙七", department="市场部", id_card_no="330102199202022345"),
        _base_row(row=4, name="周八", department="市场部", id_card_no="330102199202022345"),
    ]

    preview = await parse_employee_import(cid, rows)
    assert preview["valid_count"] == 1
    assert preview["duplicate_count"] == 2
    assert "身份证号已存在" in preview["rows"][0]["reasons"][0]
    assert "文件内身份证号重复" in preview["rows"][2]["reasons"][0]

    result = await import_employees(cid, rows)
    assert result["imported"] == 1
    assert len(await list_employees(cid)) == 2


@pytest.mark.asyncio
async def test_import_rejects_invalid_rows_with_row_reasons():
    cid = "c-emp-import-invalid"
    await _setup_company(cid)
    from services.salary_service import import_employees, parse_employee_import

    rows = [
        _base_row(row=2, name=""),
        _base_row(row=3, department=""),
        _base_row(row=4, hire_date="2026-13-40"),
        _base_row(row=5, base_salary=-1),
        _base_row(row=6, id_card_no="123"),
        _base_row(row=7, bank_account_no="12ab"),
    ]

    preview = await parse_employee_import(cid, rows)
    assert preview["valid_count"] == 0
    assert preview["error_count"] == 6
    reasons = ["".join(r["reasons"]) for r in preview["rows"]]
    assert "姓名不能为空" in reasons[0]
    assert "部门不能为空" in reasons[1]
    assert "入职日期" in reasons[2]
    assert "金额不能为负数" in reasons[3]
    assert "身份证号" in reasons[4]
    assert "银行卡号" in reasons[5]

    result = await import_employees(cid, rows)
    assert result["imported"] == 0
    assert result["error_count"] == 6


@pytest.mark.asyncio
async def test_import_is_idempotent_on_repeat():
    cid = "c-emp-import-idempotent"
    await _setup_company(cid)
    from services.salary_service import import_employees

    rows = [_base_row(row=2, name="吴九", department="销售部", id_card_no="330102199303033456")]

    first = await import_employees(cid, rows)
    second = await import_employees(cid, rows)
    assert first["imported"] == 1
    assert second["imported"] == 0
    assert second["duplicate_count"] == 1


@pytest.mark.asyncio
async def test_import_registers_new_departments_and_rd_flag():
    cid = "c-emp-import-dept"
    await _setup_company(cid)
    from services.salary_service import import_employees, load_departments
    from services.database import get_conn

    rows = [_base_row(row=2, name="郑十", department="技术部")]
    result = await import_employees(cid, rows)
    assert result["imported"] == 1
    assert "技术部" in result["new_departments"]

    conn = await get_conn()
    try:
        departments = await load_departments(conn, cid)
    finally:
        await conn.close()
    registered = {d["name"]: d for d in departments}
    assert "技术部" in registered
    # 未在 config.RD_DEPARTMENTS 显式配置的部门不猜成研发口径
    assert registered["技术部"]["isRd"] is False
    assert registered["研发部"]["isRd"] is True


@pytest.mark.asyncio
async def test_import_archived_match_creates_new_with_warning():
    cid = "c-emp-import-archived"
    await _setup_company(cid)
    from services.salary_service import (
        archive_employee, create_employee, import_employees, list_employees, parse_employee_import,
    )

    old = await create_employee(cid, "钱一", "行政部", 6000, 6000)
    await archive_employee(cid, old["id"])

    rows = [_base_row(row=2, name="钱一", department="行政部")]
    preview = await parse_employee_import(cid, rows)
    assert preview["valid_count"] == 1
    assert preview["archived_matches"] == 1
    assert "已离职" in preview["rows"][0]["warnings"][0]

    result = await import_employees(cid, rows)
    assert result["imported"] == 1
    assert [e["name"] for e in await list_employees(cid)] == ["钱一"]


@pytest.mark.asyncio
async def test_single_entry_rejects_duplicate_id_card_with_friendly_error():
    cid = "c-emp-import-unique"
    await _setup_company(cid)
    from services.salary_service import create_employee, update_employee

    await create_employee(cid, "陈一", "行政部", 6000, 6000, id_card_no="330102199505055678")
    with pytest.raises(ValueError, match="身份证号已存在"):
        await create_employee(cid, "陈二", "行政部", 6000, 6000, id_card_no="330102199505055678")

    other = await create_employee(cid, "陈三", "行政部", 6000, 6000, id_card_no="330102199606066789")
    with pytest.raises(ValueError, match="身份证号已存在"):
        await update_employee(cid, other["id"], {"id_card_no": "330102199505055678"})


@pytest.mark.asyncio
async def test_list_hides_pii_and_detail_returns_full():
    cid = "c-emp-import-pii"
    await _setup_company(cid)
    from services.salary_service import create_employee, get_employee, list_employees

    created = await create_employee(
        cid, "冯二", "行政部", 6000, 6000,
        id_card_no="330102199404044567", bank_account_no="6222 0212 3456 7890",
    )
    assert "id_card_no" not in created
    assert "bank_account_no" not in created

    listed = await list_employees(cid)
    assert "id_card_no" not in listed[0]
    assert "bank_account_no" not in listed[0]

    detail = await get_employee(cid, created["id"])
    assert detail["id_card_no"] == "330102199404044567"
    assert detail["bank_account_no"] == "6222021234567890"
