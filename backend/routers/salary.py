# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""FastAPI router for Employee Salary & Social Security management."""
from __future__ import annotations

from typing import Any, Dict, List, Optional
from decimal import Decimal
from urllib.parse import quote
import base64
from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile
from pydantic import BaseModel, Field

from deps.auth import AuthContext, require_auth, require_posting_role
import services.salary_service as service
from services.audit_service import log_action
from services.zhipu_ocr import resolve_receipt_image_mime, validate_receipt_image_bytes

router = APIRouter(prefix="/api/salary", tags=["salary"], dependencies=[Depends(require_auth)])

# --- Pydantic Schemas ---

class EmployeeCreate(BaseModel):
    name: str = Field(..., min_length=1)
    department: str = Field(..., min_length=1)
    base_salary: Decimal = Field(default=Decimal("0"), ge=0)
    social_security_base: Decimal = Field(default=Decimal("0"), ge=0)
    housing_fund_base: Optional[Decimal] = Field(default=None, ge=0)
    # 业主/投资者标记：经营所得 B 表"业主工资不得扣除"调增的自动识别来源
    is_owner: bool = False
    # 入职日期（YYYY-MM-DD）：为空表示不限制，工资表只从入职当月起计入该员工
    hire_date: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    # 月度专项附加扣除合计（子女教育/房贷/赡养老人等），个税累计预扣试算用
    special_additional_deduction: Decimal = Field(default=Decimal("0"), ge=0)
    # 选填 PII：列表接口不回显，仅编辑详情返回
    id_card_no: Optional[str] = None
    bank_account_no: Optional[str] = None

class EmployeeUpdate(BaseModel):
    name: Optional[str] = None
    department: Optional[str] = None
    base_salary: Optional[Decimal] = Field(default=None, ge=0)
    social_security_base: Optional[Decimal] = Field(default=None, ge=0)
    housing_fund_base: Optional[Decimal] = Field(default=None, ge=0)
    is_active: Optional[int] = None
    is_owner: Optional[bool] = None
    hire_date: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    special_additional_deduction: Optional[Decimal] = Field(default=None, ge=0)
    id_card_no: Optional[str] = None
    bank_account_no: Optional[str] = None

class EmployeeImportRow(BaseModel):
    """批量导入行：金额/日期用宽松类型，逐行校验并把错误按行返回，避免整批 422。"""
    row: int = 0
    name: str = ""
    department: str = ""
    hire_date: Any = None
    base_salary: Any = None
    social_security_base: Any = None
    housing_fund_base: Any = None
    special_additional_deduction: Any = None
    is_owner: Any = None
    id_card_no: Any = None
    bank_account_no: Any = None

class EmployeeImportRequest(BaseModel):
    rows: List[EmployeeImportRow]

class RecordUpdateItem(BaseModel):
    id: str
    base_salary: Decimal
    bonus: Decimal
    allowance: Decimal
    deduction: Decimal
    personal_social_security: Decimal
    personal_tax: Decimal
    company_social_security: Decimal
    personal_social_insurance: Optional[Decimal] = Field(default=None, ge=0)
    personal_housing_fund: Optional[Decimal] = Field(default=None, ge=0)
    company_social_insurance: Optional[Decimal] = Field(default=None, ge=0)
    company_housing_fund: Optional[Decimal] = Field(default=None, ge=0)
    # 补助/扣款说明：可打印工资表与工资条的备注列
    remark: Optional[str] = Field(default=None, max_length=200)

class SheetRecordsUpdate(BaseModel):
    records: List[RecordUpdateItem]

class RdSalaryAllocationItem(BaseModel):
    employeeId: str
    projectId: str
    allocationRate: Decimal = Field(gt=0, le=1)
    allocationBasis: str = Field(..., min_length=1)

class RdSalaryAllocationsUpdate(BaseModel):
    allocations: List[RdSalaryAllocationItem]

# --- Router Endpoints ---

@router.get("/employees")
async def get_employees(ctx: AuthContext = Depends(require_auth)):
    """List all active employees for the company."""
    return await service.list_employees(ctx.company_id)

@router.post("/employees")
async def add_employee(
    req: EmployeeCreate,
    month: Optional[str] = None,
    recalculate: bool = False,
    ctx: AuthContext = Depends(require_posting_role),
):
    """Create a new employee; optionally sync the new row into that month's draft sheet."""
    try:
        created = await service.create_employee(
            company_id=ctx.company_id,
            name=req.name,
            department=req.department,
            base_salary=req.base_salary,
            social_security_base=req.social_security_base,
            is_owner=req.is_owner,
            hire_date=req.hire_date,
            special_additional_deduction=req.special_additional_deduction,
            housing_fund_base=req.housing_fund_base,
            id_card_no=req.id_card_no,
            bank_account_no=req.bank_account_no,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if req.is_owner:
        await _ensure_shareholder_for_owner(ctx, req.name)
    if recalculate and month:
        await service.sync_draft_sheet_roster(
            ctx.company_id,
            month,
            employee_ids=[str(created["id"])],
            ignore_non_draft=True,
        )
    return created


@router.get("/employees/{employee_id}")
async def get_employee(employee_id: str, ctx: AuthContext = Depends(require_posting_role)):
    """编辑弹窗专用详情：返回完整身份证号/银行卡号，仅记账角色可见。"""
    employee = await service.get_employee(ctx.company_id, employee_id)
    if not employee:
        raise HTTPException(status_code=404, detail="Employee not found")
    return employee


@router.post("/employees/import/parse")
async def parse_employee_import(req: EmployeeImportRequest, ctx: AuthContext = Depends(require_posting_role)):
    """批量导入预览：只读校验，返回逐行 新增/重复/错误 状态。"""
    try:
        return await service.parse_employee_import(
            ctx.company_id, [row.model_dump() for row in req.rows]
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/employees/import")
async def import_employees(req: EmployeeImportRequest, ctx: AuthContext = Depends(require_posting_role)):
    """确认批量导入：只新增，重复行跳过并在结果中说明。"""
    try:
        result = await service.import_employees(
            ctx.company_id, [row.model_dump() for row in req.rows]
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    for item in result.get("created", []):
        if item.get("is_owner"):
            await _ensure_shareholder_for_owner(ctx, str(item.get("name") or ""))
    await log_action(
        ctx.company_id, ctx.user_id, "import", "employee", None,
        {
            "imported": result.get("imported", 0),
            "duplicate": result.get("duplicate_count", 0),
            "errors": result.get("error_count", 0),
        },
    )
    return result


async def _ensure_shareholder_for_owner(ctx: AuthContext, name: str) -> None:
    """员工勾了「是否是老板」→ 股东页缺失时补同名档案（反向便捷联动）。

    两域仍分设：税务标记与垫付往来识别各管一摊，这里只保证股东页能看到人。
    联动失败不阻断工资保存（股东页仍可手工/导入补录）。
    """
    try:
        from services.shareholder_service import ensure_shareholder_from_owner

        await ensure_shareholder_from_owner(ctx.company_id, name, user_id=ctx.user_id)
    except Exception:  # noqa: BLE001
        import logging

        logging.getLogger(__name__).warning(
            "员工业主标记联动股东档案失败 company=%s name=%s", ctx.company_id, name, exc_info=True
        )

@router.put("/employees/{employee_id}")
async def update_employee(
    employee_id: str,
    req: EmployeeUpdate,
    month: Optional[str] = None,
    recalculate: bool = False,
    ctx: AuthContext = Depends(require_posting_role),
):
    """Update employee details; optionally sync that employee into the month's draft sheet."""
    try:
        updated = await service.update_employee(
            company_id=ctx.company_id,
            employee_id=employee_id,
            updates=req.model_dump(exclude_unset=True)
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not updated:
        raise HTTPException(status_code=404, detail="Employee not found")
    if updated.get("is_owner"):
        await _ensure_shareholder_for_owner(ctx, str(updated.get("name") or req.name or ""))
    if recalculate and month:
        await service.sync_draft_sheet_roster(
            ctx.company_id,
            month,
            employee_ids=[employee_id],
            ignore_non_draft=True,
        )
    return updated

@router.delete("/employees/{employee_id}")
async def delete_employee(
    employee_id: str,
    month: Optional[str] = None,
    ctx: AuthContext = Depends(require_posting_role),
):
    """Archive employee; when month is given, remove the row from that draft sheet."""
    archived = await service.archive_employee(ctx.company_id, employee_id)
    if not archived:
        raise HTTPException(status_code=404, detail="Employee not found")
    sheet_sync = "no_month"
    if month:
        sheet_sync = await service.remove_employee_from_draft_sheet(
            ctx.company_id, month, employee_id
        )
    return {"success": True, "sheetSync": sheet_sync}

@router.get("/sheets/{month}")
async def get_sheet(month: str, ctx: AuthContext = Depends(require_auth)):
    """Get or auto-create the salary sheet for a month."""
    if not len(month) == 7 or month[4] != "-":
        raise HTTPException(status_code=400, detail="Invalid month format, use YYYY-MM")
    try:
        return await service.get_or_create_salary_sheet(ctx.company_id, month)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/sheets/{month}/sync-previous")
async def sync_sheet_from_previous(month: str, ctx: AuthContext = Depends(require_posting_role)):
    """将草稿状态工资表重新同步为上月固定工资、社保公积金与最新花名册/个税。"""
    if not len(month) == 7 or month[4] != "-":
        raise HTTPException(status_code=400, detail="Invalid month format, use YYYY-MM")
    try:
        return await service.sync_draft_sheet_from_previous(
            ctx.company_id, month, user_id=ctx.user_id
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/sheets/{month}/roster-diff")
async def get_roster_diff(month: str, ctx: AuthContext = Depends(require_auth)):
    """只读预览：草稿工资表按最新花名册刷新会改动哪些人。"""
    if not len(month) == 7 or month[4] != "-":
        raise HTTPException(status_code=400, detail="Invalid month format, use YYYY-MM")
    try:
        return await service.preview_roster_sync(ctx.company_id, month)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/sheets/{month}/sync-roster")
async def sync_sheet_roster(month: str, ctx: AuthContext = Depends(require_posting_role)):
    """按最新花名册刷新草稿工资表（只动草稿，已计提/已发放月份不受影响）。"""
    if not len(month) == 7 or month[4] != "-":
        raise HTTPException(status_code=400, detail="Invalid month format, use YYYY-MM")
    try:
        return await service.sync_draft_sheet_roster(ctx.company_id, month)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class PayrollRatesUpdate(BaseModel):
    """账套级社保公积金比例（0~1 的小数，如 8% 填 0.08）。"""

    socialPersonal: Optional[Decimal] = Field(default=None, ge=0, le=1)
    socialCompany: Optional[Decimal] = Field(default=None, ge=0, le=1)
    housingPersonal: Optional[Decimal] = Field(default=None, ge=0, le=1)
    housingCompany: Optional[Decimal] = Field(default=None, ge=0, le=1)


class DepartmentItem(BaseModel):
    """部门字典项。isRd 决定该部门工资走研发支出还是管理费用。"""

    name: str = Field(..., min_length=1, max_length=32)
    isRd: bool = False


class DepartmentsUpdate(BaseModel):
    departments: List[DepartmentItem]


@router.get("/departments")
async def get_departments(ctx: AuthContext = Depends(require_auth)):
    """账套部门字典 + 各部门在职人数。名册里在用的部门一定出现在选项里。"""
    return await service.get_departments(ctx.company_id)


@router.put("/departments")
async def put_departments(
    req: DepartmentsUpdate,
    ctx: AuthContext = Depends(require_posting_role),
):
    """保存部门字典；仍有在职员工的部门不允许移除。"""
    try:
        return await service.save_departments(
            ctx.company_id, [item.model_dump() for item in req.departments]
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/rates")
async def get_rates(ctx: AuthContext = Depends(require_auth)):
    """读取本账套的社保公积金比例（未自定义时返回杭州口径默认值）。"""
    return await service.get_payroll_rates(ctx.company_id)


class TaxPreviewRequest(BaseModel):
    """个税试算入参：本期应发与代扣由前端带入（草稿可能尚未保存）。"""

    month: str = Field(..., pattern=r"^\d{4}-\d{2}$")
    employeeId: str = Field(..., min_length=1)
    gross: Decimal = Field(default=Decimal("0"), ge=0)
    withheld: Decimal = Field(default=Decimal("0"), ge=0)
    specialAdditional: Optional[Decimal] = Field(default=None, ge=0)
    otherDeduction: Decimal = Field(default=Decimal("0"), ge=0)


@router.post("/tax/preview")
async def preview_tax(req: TaxPreviewRequest, ctx: AuthContext = Depends(require_auth)):
    """按累计预扣法试算本期应扣个税（结果仅供参考，以扣缴端申报数为准）。"""
    from services.salary_iit_service import preview_individual_income_tax

    try:
        return await preview_individual_income_tax(
            ctx.company_id,
            req.employeeId,
            req.month,
            gross=req.gross,
            withheld=req.withheld,
            special_additional=req.specialAdditional,
            other_deduction=req.otherDeduction,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class TaxPreviewBatchItem(BaseModel):
    employeeId: str = Field(..., min_length=1)
    gross: Decimal = Field(default=Decimal("0"), ge=0)
    withheld: Decimal = Field(default=Decimal("0"), ge=0)
    specialAdditional: Optional[Decimal] = Field(default=None, ge=0)
    otherDeduction: Decimal = Field(default=Decimal("0"), ge=0)


class TaxPreviewBatchRequest(BaseModel):
    month: str = Field(..., pattern=r"^\d{4}-\d{2}$")
    items: List[TaxPreviewBatchItem]


@router.post("/tax/preview-batch")
async def preview_tax_batch(req: TaxPreviewBatchRequest, ctx: AuthContext = Depends(require_auth)):
    """批量试算整张工资表员工在指定月份应预扣的个税。"""
    from services.salary_iit_service import preview_sheet_individual_income_tax

    try:
        return await preview_sheet_individual_income_tax(
            ctx.company_id,
            req.month,
            [item.model_dump() for item in req.items],
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))



@router.put("/rates")
async def put_rates(
    req: PayrollRatesUpdate,
    month: Optional[str] = None,
    recalculate: bool = False,
    ctx: AuthContext = Depends(require_posting_role),
):
    """保存账套级比例；recalculate=true 时顺带按新比例重算指定月份的草稿工资表。"""
    try:
        result = await service.save_payroll_rates(
            ctx.company_id, req.model_dump(exclude_none=True)
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if recalculate and month:
        try:
            await service.recalculate_draft_withholdings(ctx.company_id, month)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    return result


@router.post("/rates/parse-screenshot")
async def parse_rates_screenshot(
    file: UploadFile = File(...),
    ctx: AuthContext = Depends(require_posting_role),
):
    """上传或粘贴税务局社保核定表/明细截图 → 多模态视觉大模型提取费率。"""
    content = await file.read()
    mime = resolve_receipt_image_mime(file.content_type, file.filename)
    try:
        validate_receipt_image_bytes(content, mime)
    except ValueError as exc:
        message = str(exc)
        raise HTTPException(
            status_code=413 if ("超过" in message or "最大" in message) else 415,
            detail=message,
        ) from exc

    data_url = f"data:{mime};base64,{base64.b64encode(content).decode('ascii')}"
    try:
        return await service.parse_tax_rates_screenshot(
            data_url,
            user_id=ctx.user_id,
            company_id=ctx.company_id,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"截图识别失败：{exc}") from exc


@router.put("/sheets/{month}/records")
async def update_records(month: str, req: SheetRecordsUpdate, ctx: AuthContext = Depends(require_posting_role)):
    """Update all record amounts in the salary sheet."""
    try:
        records_data = [item.dict() for item in req.records]
        return await service.update_salary_records(ctx.company_id, month, records_data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

@router.get("/sheets/{month}/rd-allocations")
async def get_rd_allocations(month: str, ctx: AuthContext = Depends(require_auth)):
    from services.rd_allocation_service import get_salary_allocations
    return {"allocations": await get_salary_allocations(ctx.company_id, ctx.user_id, month)}

@router.put("/sheets/{month}/rd-allocations")
async def put_rd_allocations(
    month: str,
    req: RdSalaryAllocationsUpdate,
    ctx: AuthContext = Depends(require_posting_role),
):
    from services.rd_allocation_service import replace_salary_allocations
    allocations = await replace_salary_allocations(
        ctx.company_id,
        ctx.user_id,
        month,
        [item.model_dump() for item in req.allocations],
    )
    return {"allocations": allocations}

@router.post("/sheets/{month}/accrue")
async def accrue_sheet(month: str, ctx: AuthContext = Depends(require_posting_role)):
    """Accrue salary sheet and generate double-entry voucher."""
    try:
        return await service.accrue_salary_sheet(ctx.company_id, ctx.user_id, month)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class SheetUnaccrueRequest(BaseModel):
    reason: str = Field(default="工资数据核对有误，冲销重算", min_length=1, max_length=200)
    includePayments: bool = False


@router.post("/sheets/{month}/unaccrue")
async def unaccrue_sheet(
    month: str,
    request: Request,
    req: Optional[SheetUnaccrueRequest] = None,
    ctx: AuthContext = Depends(require_posting_role),
):
    """撤销工资表确认：冲销/删除计提凭证并退回草稿；可选连带冲销付款与解绑银行流水。"""
    from uuid import uuid4

    reason = (req.reason if req else "工资数据核对有误，冲销重算").strip()
    if not reason:
        raise HTTPException(status_code=400, detail="请填写撤销原因")
    request_id = request.headers.get("X-Request-Id") or f"salary-unaccrue-{uuid4().hex}"
    try:
        return await service.unaccrue_salary_sheet(
            ctx.company_id,
            ctx.user_id,
            month,
            reason=reason,
            request_id=request_id,
            include_payments=bool(req.includePayments) if req else False,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

class SheetPayRequest(BaseModel):
    """实际发薪日（YYYY-MM-DD），缺省取操作当天；真实发薪多在工资所属期次月。"""
    payDate: Optional[str] = None


class SalaryPaymentApplyRequest(BaseModel):
    month: str = Field(..., pattern=r"^\d{4}-\d{2}$")
    statementId: str = Field(..., min_length=1)
    recordId: Optional[str] = None
    statementIds: Optional[List[str]] = None


class SalarySupplementRequest(BaseModel):
    statementId: str = Field(..., min_length=1)
    employeeName: Optional[str] = None
    reason: Optional[str] = None
    allowBackfill: bool = False


@router.get("/payments/suggestions")
async def payment_suggestions(ctx: AuthContext = Depends(require_auth)):
    """按工资所属月匹配银行付款流水；只返回候选，不自动入账。"""
    return await service.list_salary_payment_suggestions(ctx.company_id)


@router.post("/payments/apply")
async def apply_payment(
    req: SalaryPaymentApplyRequest,
    ctx: AuthContext = Depends(require_posting_role),
):
    """确认流水为工资发放：生成发放凭证并按流水日期核销。"""
    from uuid import uuid4

    try:
        return await service.apply_salary_payment_from_statement(
            ctx.company_id,
            ctx.user_id,
            req.month,
            req.statementId,
            request_id=f"salary-payment-{uuid4().hex}",
            record_id=req.recordId,
            statement_ids=req.statementIds,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/payments/supplement")
async def supplement_payment(
    req: SalarySupplementRequest,
    ctx: AuthContext = Depends(require_posting_role),
):
    """针对前期已关账/已核销完的漏计提薪酬流水，在流水当期成对生成补计提与发放核销凭证。"""
    from uuid import uuid4

    try:
        return await service.supplement_salary_from_statement(
            ctx.company_id,
            ctx.user_id,
            req.statementId,
            request_id=f"salary-supplement-{uuid4().hex}",
            employee_name=req.employeeName,
            reason=req.reason,
            allow_backfill=req.allowBackfill,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/sheets/{month}/pay")
async def pay_sheet(month: str, req: Optional[SheetPayRequest] = None, ctx: AuthContext = Depends(require_posting_role)):
    """Pay salary sheet and generate cash outflow voucher."""
    try:
        return await service.pay_salary_sheet(
            ctx.company_id, ctx.user_id, month,
            pay_date=req.payDate if req else None,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/sheets/{month}/pay-social")
async def pay_social(month: str, req: Optional[SheetPayRequest] = None, ctx: AuthContext = Depends(require_posting_role)):
    """缴纳本月社会保险（单位+个人部分），不含公积金。

    借 221102（单位社保）+ 221104（代扣个人社保），贷 1002。
    """
    try:
        return await service.pay_payroll_liability(
            ctx.company_id, ctx.user_id, month, "social_security",
            pay_date=req.payDate if req else None,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/sheets/{month}/pay-housing-fund")
async def pay_housing_fund(month: str, req: Optional[SheetPayRequest] = None, ctx: AuthContext = Depends(require_posting_role)):
    """缴纳本月住房公积金（单位+个人部分），与社保可分开核销。"""
    try:
        return await service.pay_payroll_liability(
            ctx.company_id, ctx.user_id, month, "housing_fund",
            pay_date=req.payDate if req else None,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/sheets/{month}/pay-tax")
async def pay_tax(month: str, req: Optional[SheetPayRequest] = None, ctx: AuthContext = Depends(require_posting_role)):
    """缴纳本月个税。

    借 2221012（应交个人所得税），贷 1002。个税为 0 时直接返回
    taxPaymentStatus=not_required，无需生成 0 元凭证。
    """
    try:
        return await service.pay_payroll_liability(
            ctx.company_id, ctx.user_id, month, "tax",
            pay_date=req.payDate if req else None,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class PayrollLiabilityApplyRequest(BaseModel):
    month: str = Field(..., pattern=r"^\d{4}-\d{2}$")
    kind: str = Field(..., pattern=r"^(social_security|housing_fund|tax)$")
    statementId: str = Field(..., min_length=1)


@router.get("/liabilities/suggestions")
async def liability_suggestions(ctx: AuthContext = Depends(require_auth)):
    """按工资所属月匹配社保/公积金/个税银行付款流水；只返回候选。"""
    return await service.list_payroll_liability_payment_suggestions(ctx.company_id)


@router.post("/liabilities/apply")
async def apply_liability(
    req: PayrollLiabilityApplyRequest,
    ctx: AuthContext = Depends(require_posting_role),
):
    """确认流水为社保/公积金/个税缴纳：生成缴纳凭证并按流水日期核销。"""
    from uuid import uuid4

    try:
        return await service.apply_payroll_liability_from_statement(
            ctx.company_id,
            ctx.user_id,
            req.month,
            req.kind,
            req.statementId,
            request_id=f"salary-liability-{uuid4().hex}",
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _xlsx_response(body: bytes, filename: str) -> Response:
    return Response(
        content=body,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.get("/sheets/{month}/export")
async def export_sheet(month: str, ctx: AuthContext = Depends(require_auth)):
    """导出整月工资表 XLSX（可打印签字：合计、大写金额、签字栏）。"""
    try:
        body, filename = await service.export_salary_sheet_xlsx(ctx.company_id, month)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return _xlsx_response(body, filename)


@router.get("/sheets/{month}/payslip/{record_id}")
async def export_payslip(month: str, record_id: str, ctx: AuthContext = Depends(require_auth)):
    """导出单人工资条 XLSX，可直接发给员工签字。"""
    try:
        body, filename = await service.export_payslip_xlsx(ctx.company_id, month, record_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return _xlsx_response(body, filename)
