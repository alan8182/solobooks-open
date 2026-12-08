# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""三方平台账单导入路由（微信 / 支付宝，后续平台复用同一入口）。"""
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel

from deps.auth import AuthContext, require_auth, require_write_role
from services.audit_service import log_action
from services.setup_readiness_service import require_migration_opening_ready
from services.alipay_bill_service import (
    confirm_alipay_review_items,
    list_alipay_review_items,
    stage_alipay_review_items,
    suggest_alipay_review_items,
    update_alipay_review_item_status,
)
from services.platform_bill_registry import (
    PLATFORM_LABELS,
    detect_platform,
    import_platform_bill,
    list_platform_bill_records,
    parse_platform_bill,
)
from services.vat_service import UnsupportedTaxpayerType

router = APIRouter(
    prefix="/api/platform-bill",
    tags=["platform-bill"],
    dependencies=[Depends(require_auth)],
)


class ImportRequest(BaseModel):
    platform: str
    rows: Optional[List[Dict[str, Any]]] = None
    reviewItems: Optional[List[Dict[str, Any]]] = None
    importMode: Optional[str] = "summary"  # summary（按账单期间汇总）或 detail（逐笔明细）
    summary: Optional[Dict[str, Any]] = None
    occurDate: Optional[str] = None
    allowBackfill: bool = False
    backfillReason: Optional[str] = None


class SuggestReviewRequest(BaseModel):
    platform: str = "alipay"
    items: List[Dict[str, Any]]


class ConfirmReviewRequest(BaseModel):
    platform: str = "alipay"
    items: List[Dict[str, Any]]
    allowBackfill: bool = False
    backfillReason: Optional[str] = None


class UpdateReviewItemRequest(BaseModel):
    status: str
    userNote: Optional[str] = None


@router.post("/parse")
async def parse_bill(file: UploadFile = File(...), ctx: AuthContext = Depends(require_write_role)):
    """上传平台账单 CSV，自动识别微信/支付宝并返回解析预览（不入账）。"""
    await require_migration_opening_ready(ctx.company_id)
    content = await file.read()
    platform = detect_platform(content)
    if not platform:
        raise HTTPException(
            status_code=422,
            detail="无法识别账单平台，请上传微信支付或支付宝商家后台导出的 CSV 文件",
        )
    try:
        return await parse_platform_bill(platform, content, company_id=ctx.company_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/import")
async def import_bill(req: ImportRequest, ctx: AuthContext = Depends(require_write_role)):
    """将预览通过的行导入为记账条目（汇总或逐笔），并暂存资金账单待确认动账到第二步。"""
    await require_migration_opening_ready(ctx.company_id)
    if req.platform not in PLATFORM_LABELS:
        raise HTTPException(status_code=422, detail=f"暂不支持的平台：{req.platform}")

    review_items = req.reviewItems or []
    summary_has_rows = bool(req.summary) and int(req.summary.get("totalCount") or 0) > 0
    has_sales = (req.importMode == "summary" and bool(req.summary) and (summary_has_rows or not review_items)) or (
        req.importMode != "summary" and bool(req.rows)
    )

    if has_sales or not review_items:
        try:
            result = await import_platform_bill(
                req.platform,
                ctx.company_id,
                ctx.user_id,
                import_mode=req.importMode or "summary",
                rows=req.rows or [],
                summary=req.summary,
                occur_date=req.occurDate or "",
                allow_backfill=bool(req.allowBackfill),
                backfill_reason=req.backfillReason,
            )
        except UnsupportedTaxpayerType as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    else:
        result = {"imported": 0, "failed": 0, "ignored_duplicates": 0, "results": []}

    staged_review = 0
    ignored_review_duplicates = 0
    if review_items and req.platform == "alipay":
        stage_res = await stage_alipay_review_items(
            ctx.company_id,
            review_items,
            user_id=ctx.user_id,
        )
        staged_review = stage_res["staged"]
        ignored_review_duplicates = stage_res["ignored_duplicates"]

    result["staged_review"] = staged_review
    result["ignored_review_duplicates"] = ignored_review_duplicates

    await log_action(
        ctx.company_id, ctx.user_id, "import", f"{req.platform}_bill", None,
        {
            "imported": result["imported"],
            "failed": result["failed"],
            "ignored_duplicates": result.get("ignored_duplicates", 0),
            "staged_review": staged_review,
            "mode": req.importMode,
        },
    )
    return result


@router.get("/review-items")
async def get_bill_review_items(
    month: str = Query(...),
    include_resolved: bool = Query(False),
    ctx: AuthContext = Depends(require_auth),
):
    """查询当月暂存的支付宝待确认资金动账（供第二步工作台展示）。"""
    try:
        return await list_alipay_review_items(ctx.company_id, month, include_resolved=include_resolved)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch("/review-items/{item_id}")
async def patch_bill_review_item(
    item_id: str,
    req: UpdateReviewItemRequest,
    ctx: AuthContext = Depends(require_write_role),
):
    """更新待确认资金动账状态（pending / skipped）与用户补充说明。"""
    try:
        return await update_alipay_review_item_status(
            ctx.company_id,
            item_id,
            status=req.status,
            user_note=req.userNote,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/suggest-review")
async def suggest_bill_review(req: SuggestReviewRequest, ctx: AuthContext = Depends(require_write_role)):
    """按用户触发，为资金账单待确认动账生成 AI 分类建议与借贷预览。"""
    await require_migration_opening_ready(ctx.company_id)
    if req.platform != "alipay":
        raise HTTPException(status_code=422, detail=f"暂不支持该平台的待确认项识别：{req.platform}")
    try:
        return await suggest_alipay_review_items(ctx.company_id, ctx.user_id, req.items)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/confirm-review")
async def confirm_bill_review(req: ConfirmReviewRequest, ctx: AuthContext = Depends(require_write_role)):
    """确认入账资金账单待确认动账（资金侧固定 1012002 支付宝待结算）。"""
    await require_migration_opening_ready(ctx.company_id)
    if req.platform != "alipay":
        raise HTTPException(status_code=422, detail=f"暂不支持该平台的待确认项确认：{req.platform}")
    try:
        result = await confirm_alipay_review_items(
            ctx.company_id,
            ctx.user_id,
            req.items,
            allow_backfill=bool(req.allowBackfill),
            backfill_reason=req.backfillReason,
        )
    except (UnsupportedTaxpayerType, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await log_action(
        ctx.company_id, ctx.user_id, "confirm_review", f"{req.platform}_bill", None,
        {
            "imported": result["imported"],
            "failed": result["failed"],
            "ignored_duplicates": result.get("ignored_duplicates", 0),
        },
    )
    return result


@router.get("/records")
async def list_records(
    month: str = Query(...),
    platform: str = Query(""),
    ctx: AuthContext = Depends(require_auth),
):
    """查看当月已导入的平台账单记录；不传 platform 时合并微信与支付宝。"""
    try:
        return await list_platform_bill_records(ctx.company_id, month, platform)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
