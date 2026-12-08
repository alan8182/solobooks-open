# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from db.session import get_db_session
from deps.auth import AuthContext, require_auth
from models.schemas import RdProjectCreate, RdProjectResponse, RdProjectUpdate
from services.account_service import get_user_profile
from services.accounting_core_service import get_idempotent_response, save_idempotent_response
from services.rd_deduction_service import build_deduction_summary
from services.rd_export_service import build_audit_papers_workbook, build_official_auxiliary_workbook
from services.rd_service import (
    RD_EXPENSE_TYPES,
    RD_EVIDENCE_TYPES,
    RD_POLICY_VERSION,
    correct_unallocated_entry,
    create_evidence_document,
    create_project,
    list_projects,
    list_evidence_documents,
    rd_ledger,
    rd_reconciliation_summary,
    unallocated_rd_lines,
    update_project,
)


router = APIRouter(prefix="/api/rd", tags=["rd"], dependencies=[Depends(require_auth)])


class RdCorrectionAllocation(BaseModel):
    projectId: str
    expenseType: Literal["personnel", "direct_input", "depreciation_amortization", "design", "testing", "outsourced", "other"]
    amount: Decimal
    allocationMethod: Literal["direct", "timesheet", "usage", "area", "quantity", "other"] = "direct"
    allocationBasis: str | None = None
    notes: str | None = None
    # 委托研发境内/境外拆分（申报口径）；仅 expenseType=outsourced 时有意义，落库时强制归一
    isOverseas: bool = False


class RdCorrectionRequest(BaseModel):
    correctionDate: date
    reason: str = Field(min_length=2, max_length=500)
    allocations: list[RdCorrectionAllocation] = Field(min_length=1)


class RdEvidenceCreateRequest(BaseModel):
    projectId: str
    entryId: str | None = None
    documentType: Literal["initiation", "invoice", "receipt", "contract", "timesheet", "material_issue", "usage_log", "acceptance", "other"]
    referenceNo: str | None = None
    fileUrl: str | None = None
    status: Literal["available", "pending_review", "missing"] = "available"
    notes: str | None = None


@router.get("/expense-types")
async def expense_types():
    return {"items": RD_EXPENSE_TYPES}


@router.get("/policy-versions")
async def policy_versions():
    return {"items": [{
        "value": RD_POLICY_VERSION,
        "label": "通用研发补助资料准备规则（2026版）",
        "scope": "资料完整性预审，不替代地区专项政策",
    }]}


@router.get("/evidence-types")
async def evidence_types():
    return {"items": RD_EVIDENCE_TYPES}


@router.get("/evidence")
async def evidence_documents(
    project_id: str | None = Query(default=None, alias="projectId"),
    entry_id: str | None = Query(default=None, alias="entryId"),
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    return {"items": await list_evidence_documents(
        session, ctx.company_id, ctx.user_id, project_id=project_id, entry_id=entry_id,
    )}


@router.post("/evidence")
async def add_evidence_document(
    body: RdEvidenceCreateRequest,
    request: Request,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    return await create_evidence_document(
        session, ctx.company_id, ctx.user_id, body.model_dump(),
        request_id=request.headers.get("X-Request-ID") or str(uuid4()),
    )


@router.get("/projects", response_model=list[RdProjectResponse])
async def projects(
    include_archived: bool = Query(default=False),
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    return await list_projects(session, ctx.company_id, ctx.user_id, include_archived=include_archived)


@router.post("/projects", response_model=RdProjectResponse)
async def add_project(
    body: RdProjectCreate,
    request: Request,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    return await create_project(
        session,
        ctx.company_id,
        ctx.user_id,
        body.model_dump(),
        request_id=request.headers.get("X-Request-ID") or str(uuid4()),
    )


@router.patch("/projects/{project_id}", response_model=RdProjectResponse)
async def edit_project(
    project_id: str,
    body: RdProjectUpdate,
    request: Request,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    return await update_project(
        session,
        ctx.company_id,
        ctx.user_id,
        project_id,
        body.model_dump(exclude_unset=True),
        request_id=request.headers.get("X-Request-ID") or str(uuid4()),
    )


@router.get("/ledger")
async def ledger(
    start_date: date = Query(alias="startDate"),
    end_date: date = Query(alias="endDate"),
    project_id: str | None = Query(default=None, alias="projectId"),
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    return await rd_ledger(
        session,
        ctx.company_id,
        ctx.user_id,
        start_date=start_date,
        end_date=end_date,
        project_id=project_id,
    )


@router.get("/unallocated")
async def unallocated(
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    return await unallocated_rd_lines(session, ctx.company_id, ctx.user_id)


@router.post("/unallocated/{entry_id}/correct")
async def correct_unallocated(
    entry_id: str,
    body: RdCorrectionRequest,
    request: Request,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    payload = body.model_dump()
    operation = f"correct_rd_allocation:{entry_id}"
    cached = await get_idempotent_response(
        session, company_id=ctx.company_id, key=idempotency_key, operation=operation, payload=payload
    )
    if cached is not None:
        return cached
    response = await correct_unallocated_entry(
        session,
        ctx.company_id,
        ctx.user_id,
        entry_id,
        [item.model_dump() for item in body.allocations],
        correction_date=body.correctionDate,
        reason=body.reason,
        request_id=request.headers.get("X-Request-ID") or str(uuid4()),
    )
    await save_idempotent_response(
        session, company_id=ctx.company_id, key=idempotency_key, operation=operation,
        payload=payload, status=200, response=response,
    )
    return response


async def _rd_tax_deduction_meta(company_id: str) -> dict[str, Any]:
    from services.company_entity_service import get_company_entity_type, pays_corporate_income_tax

    entity_type = await get_company_entity_type(company_id)
    applicable = pays_corporate_income_tax(entity_type)
    return {
        "taxDeductionApplicable": applicable,
        "taxDeductionNotice": (
            ""
            if applicable
            else "当前主体为个体工商户/个人独资企业，不缴纳企业所得税，不适用研发费用税前加计扣除优惠；本模块仍可用于内部研发项目成本归集。"
        ),
    }


@router.get("/reconciliation-summary")
async def reconciliation_summary(
    start_date: date = Query(alias="startDate"),
    end_date: date = Query(alias="endDate"),
    policy_version: str = Query(default=RD_POLICY_VERSION, alias="policyVersion"),
    region: str | None = Query(default=None),
    program_batch: str | None = Query(default=None, alias="programBatch"),
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    summary = await rd_reconciliation_summary(
        session, ctx.company_id, ctx.user_id,
        start_date=start_date, end_date=end_date, policy_version=policy_version,
        region=region, program_batch=program_batch,
    )
    meta = await _rd_tax_deduction_meta(ctx.company_id)
    return {**summary, **meta}


@router.get("/deduction-summary")
async def deduction_summary(
    start_date: date = Query(alias="startDate"),
    end_date: date = Query(alias="endDate"),
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    """2021 版研发支出辅助账汇总表（含 10% 其他相关费用合并限额、80% 境内及 2/3 境外委外限额）。只读。"""
    summary = await build_deduction_summary(
        session,
        ctx.company_id,
        ctx.user_id,
        start_date=start_date,
        end_date=end_date,
    )
    meta = await _rd_tax_deduction_meta(ctx.company_id)
    return {**summary, **meta}


async def _company_display_name(user_id: str) -> str:
    profile = await get_user_profile(user_id)
    return str(((profile or {}).get("current_company") or {}).get("name") or "")


def _xlsx_response(workbook, filename: str):
    from io import BytesIO

    from fastapi.responses import StreamingResponse
    from urllib.parse import quote

    buffer = BytesIO()
    workbook.save(buffer)
    buffer.seek(0)
    quoted = quote(filename)
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quoted}"},
    )


@router.get("/export/auxiliary")
async def export_auxiliary_ledger(
    start_date: date = Query(alias="startDate"),
    end_date: date = Query(alias="endDate"),
    project_id: str | None = Query(default=None, alias="projectId"),
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    """官方 12 列研发支出辅助账（一项目×年度一 sheet）。只读，不落盘。"""
    company_name = await _company_display_name(ctx.user_id)
    try:
        workbook, filename = await build_official_auxiliary_workbook(
            session,
            company_id=ctx.company_id,
            user_id=ctx.user_id,
            start_date=start_date,
            end_date=end_date,
            project_id=project_id,
            company_name=company_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return _xlsx_response(workbook, filename)


@router.get("/export/audit-papers")
async def export_audit_papers(
    start_date: date = Query(alias="startDate"),
    end_date: date = Query(alias="endDate"),
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    """研发费用审计底稿（汇总审定表 + 按类别审定表/检查表）。只读，不落盘。"""
    company_name = await _company_display_name(ctx.user_id)
    workbook, filename = await build_audit_papers_workbook(
        session,
        company_id=ctx.company_id,
        user_id=ctx.user_id,
        start_date=start_date,
        end_date=end_date,
        company_name=company_name,
    )
    return _xlsx_response(workbook, filename)
