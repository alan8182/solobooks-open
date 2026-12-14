# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""三方平台账单导入路由（微信 / 支付宝 / 通用配置平台 + 租户自定义模板）。"""
import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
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
    upsert_platform_balance_snapshot,
)
from services.platform_bill_registry import (
    detect_platform_async,
    get_platform_meta_async,
    import_platform_bill,
    list_platform_bill_records,
    list_platform_metas_async,
    parse_platform_bill,
)
from services.platform_statement.profile_generator import (
    dry_run_profile,
    generate_profile_with_ai,
)
from services.platform_statement.profile_store import (
    delete_company_profile,
    list_company_profiles,
    load_global_profile_map,
    upsert_company_profile,
)
from services.platform_statement.profiles import load_builtin_profiles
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


class SaveProfileRequest(BaseModel):
    profile: Dict[str, Any]


@router.get("/platforms")
async def get_supported_platforms(ctx: AuthContext = Depends(require_auth)):
    """返回当前公司支持的全部三方平台元数据（内置 + 租户自定义）。"""
    return {"items": await list_platform_metas_async(ctx.company_id)}


@router.get("/profiles")
async def get_platform_profiles(ctx: AuthContext = Depends(require_auth)):
    """列出内置/官方全网模板与当前公司的自定义平台解析模板。"""
    merged_official = {**load_builtin_profiles(), **(await load_global_profile_map())}
    builtin = [
        {
            "profileKey": str(p.get("key") or ""),
            "label": str(p.get("label") or ""),
            "origin": "builtin",
            "profile": p,
        }
        for p in merged_official.values()
    ]
    custom = await list_company_profiles(ctx.company_id, include_builtin=False)
    return {"builtin": builtin, "custom": custom}


@router.post("/profiles/generate")
async def generate_platform_profile(
    file: UploadFile = File(...),
    hint_label: str = Form(""),
    bank_keywords: str = Form(""),
    ctx: AuthContext = Depends(require_write_role),
):
    """上传未识别的平台账单，由 AI 一次性生成解析模板并立即干跑预览。"""
    content = await file.read()
    filename = file.filename or ""
    if not content:
        raise HTTPException(status_code=422, detail="请上传非空账单文件")
    keywords = [k.strip() for k in bank_keywords.replace("，", ",").replace("\n", ",").split(",") if k.strip()]
    try:
        return await generate_profile_with_ai(
            content,
            filename,
            hint_label=hint_label,
            hint_bank_keywords=keywords or None,
            user_id=ctx.user_id,
            company_id=ctx.company_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/profiles/test")
async def test_platform_profile(
    file: UploadFile = File(...),
    profile_json: str = Form(...),
    ctx: AuthContext = Depends(require_write_role),
):
    """不调 AI，使用用户微调后的模板 JSON 对当前文件重新干跑预览。"""
    content = await file.read()
    filename = file.filename or ""
    if not content:
        raise HTTPException(status_code=422, detail="请上传非空账单文件")
    try:
        raw_profile = json.loads(profile_json)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"模板 JSON 格式错误：{exc}") from exc
    if not isinstance(raw_profile, dict):
        raise HTTPException(status_code=422, detail="模板 JSON 必须为对象")
    try:
        return dry_run_profile(content, filename, raw_profile)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/profiles")
async def save_platform_profile(
    req: SaveProfileRequest,
    ctx: AuthContext = Depends(require_write_role),
):
    """保存（新建或更新）当前公司的自定义平台解析模板。"""
    try:
        saved = await upsert_company_profile(
            ctx.company_id,
            ctx.user_id,
            req.profile,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await log_action(
        ctx.company_id,
        ctx.user_id,
        "upsert",
        "platform_bill_profile",
        saved["profileKey"],
        {"label": saved["label"]},
    )
    return saved


@router.delete("/profiles/{profile_key}")
async def remove_platform_profile(
    profile_key: str,
    ctx: AuthContext = Depends(require_write_role),
):
    """删除当前公司的自定义平台解析模板。"""
    deleted = await delete_company_profile(ctx.company_id, profile_key)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"未找到自定义模板：{profile_key}")
    await log_action(
        ctx.company_id,
        ctx.user_id,
        "delete",
        "platform_bill_profile",
        profile_key,
        {},
    )
    return {"deleted": True, "profileKey": profile_key}


@router.post("/parse")
async def parse_bill(file: UploadFile = File(...), ctx: AuthContext = Depends(require_write_role)):
    """上传平台账单（CSV / Excel），自动识别已注册平台并返回解析预览（不入账）。"""
    await require_migration_opening_ready(ctx.company_id)
    content = await file.read()
    filename = file.filename or ""
    platform = await detect_platform_async(content, filename, company_id=ctx.company_id)
    if not platform:
        metas = await list_platform_metas_async(ctx.company_id)
        labels = [str(meta.get("label") or meta.get("key")) for meta in metas]
        supported = "、".join(labels) if labels else "已配置平台"
        raise HTTPException(
            status_code=422,
            detail=f"无法识别账单平台，请上传 {supported} 商家后台导出的账单文件（CSV / Excel），或使用「AI 自动适配此平台」生成解析模板",
        )
    try:
        return await parse_platform_bill(
            platform, content, company_id=ctx.company_id, filename=filename
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/import")
async def import_bill(req: ImportRequest, ctx: AuthContext = Depends(require_write_role)):
    """将预览通过的行导入为记账条目（汇总或逐笔），并暂存资金账单待确认动账到第二步。"""
    await require_migration_opening_ready(ctx.company_id)
    if await get_platform_meta_async(req.platform, company_id=ctx.company_id) is None:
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

    saved_snapshots: List[Dict[str, Any]] = []
    if req.platform == "alipay" and isinstance(req.summary, dict):
        account_label = str(req.summary.get("merchantAccount") or "").strip()
        monthly_balances = req.summary.get("monthlyBalances")
        if isinstance(monthly_balances, list) and monthly_balances:
            for mb in monthly_balances:
                if not isinstance(mb, dict):
                    continue
                month_val = str(mb.get("month") or "").strip()
                bal_val = mb.get("closingBalance")
                if month_val and bal_val is not None:
                    snap = await upsert_platform_balance_snapshot(
                        ctx.company_id,
                        platform="alipay",
                        period_month=month_val,
                        closing_balance=bal_val,
                        as_of_date=str(mb.get("asOfDate") or "").strip(),
                        source="fund_bill",
                        account_label=account_label,
                        updated_by=ctx.user_id,
                    )
                    saved_snapshots.append(snap)
        elif req.summary.get("closingBalance") is not None:
            as_of = str(req.summary.get("closingBalanceDate") or req.summary.get("periodEnd") or "").strip()
            month_val = as_of[:7] if len(as_of) >= 7 else ""
            if month_val:
                snap = await upsert_platform_balance_snapshot(
                    ctx.company_id,
                    platform="alipay",
                    period_month=month_val,
                    closing_balance=req.summary.get("closingBalance"),
                    as_of_date=as_of[:10],
                    source="fund_bill",
                    account_label=account_label,
                    updated_by=ctx.user_id,
                )
                saved_snapshots.append(snap)
    if saved_snapshots:
        result["savedSnapshots"] = saved_snapshots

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
