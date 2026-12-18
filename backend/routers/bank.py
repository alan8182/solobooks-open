# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""银行对账路由"""
import asyncio
import logging
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional
import json
import csv
import io
import re
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from db.session import get_db_session
from deps.auth import AuthContext, require_auth, require_posting_role, require_write_role
from services.setup_readiness_service import (
    assert_migration_opening_ready,
    require_migration_opening_ready,
)
from pydantic import BaseModel, Field
from services.bank_service import (
    confirm_suggestion_flow,
    import_statements, import_statements_json, get_statements, auto_match,
    get_difference_report, get_statement_ids, ai_suggest_matches,
    classify_single_statement, _direction_matches_statement,
    preview_bank_manual_classify,
    build_group_reconciliation_check, ensure_bank_schema, get_reconciliation_health,
    _bank_effect_from_voucher, repair_matched_statement_effect,
    import_statements_core, delete_statements,
    get_wechat_settlement_candidates, identify_statement_fast_rule, safe_money,
    is_salary_payment_description, is_payroll_liability_description,
    find_duplicate_bank_entries, save_company_category_rule,
    list_company_category_rules, update_company_category_rule,
    delete_company_category_rule,
)
import services.salary_service as salary_service
from services.category_service import is_ambiguity_category
from services.bank_llm_prompts import BANK_COLUMN_MAPPING_PROMPT
from services.llm import safe_chat_text_json
from services.audit_service import log_action
from core.money import ZERO, money
from services.bank_account_service import (
    create_bank_account,
    deactivate_bank_account,
    get_bank_account_latest_balance,
    list_bank_accounts,
    sync_bank_accounts_from_opening,
    update_bank_account,
)
from services.alipay_bill_service import upsert_platform_balance_snapshot
from services.cash_account_summary_service import get_cash_accounts_summary
from services.accounting_core_service import (
    get_idempotent_response,
    save_idempotent_response,
    sync_bank_reconciliation,
    assert_bank_reconciliable,
)

router = APIRouter(prefix="/api/bank", tags=["bank"], dependencies=[Depends(require_auth)])
logger = logging.getLogger(__name__)



class BankAccountCreateRequest(BaseModel):
    name: str
    bank_name: str = ""
    account_no: str = ""
    account_type: str = "general"
    opening_balance: float = 0.0
    is_default: bool = False
    note: str = ""


class BankAccountUpdateRequest(BaseModel):
    name: Optional[str] = None
    bank_name: Optional[str] = None
    account_no: Optional[str] = None
    account_type: Optional[str] = None
    opening_balance: Optional[float] = None
    is_default: Optional[bool] = None
    note: Optional[str] = None


class BankAccountSyncOpeningRequest(BaseModel):
    accounts: List[Dict[str, Any]] = Field(default_factory=list)


@router.get("/accounts")
async def get_bank_accounts(
    include_inactive: bool = False,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    """获取本公司对公银行账户档案列表（单账户零打扰，活跃账户>=2时前端开启多户模式）。"""
    items = await list_bank_accounts(
        ctx.company_id,
        include_inactive=include_inactive,
        session=session,
    )
    active_items = [item for item in items if item.get("isActive")]
    default_item = next((item for item in active_items if item.get("isDefault")), None) or (
        active_items[0] if active_items else None
    )
    return {
        "items": items,
        "defaultAccountId": default_item["id"] if default_item else None,
        "isMultiAccount": len(active_items) >= 2,
    }


@router.post("/accounts")
async def create_bank_account_endpoint(
    req: BankAccountCreateRequest,
    ctx: AuthContext = Depends(require_posting_role),
    session: AsyncSession = Depends(get_db_session),
):
    """新增对公银行账户（基本户/一般户）。"""
    try:
        item = await create_bank_account(
            ctx.company_id,
            name=req.name,
            bank_name=req.bank_name,
            account_no=req.account_no,
            account_type=req.account_type,
            opening_balance=req.opening_balance,
            is_default=req.is_default,
            note=req.note,
            session=session,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"item": item}


@router.put("/accounts/{account_id}")
async def update_bank_account_endpoint(
    account_id: str,
    req: BankAccountUpdateRequest,
    ctx: AuthContext = Depends(require_posting_role),
    session: AsyncSession = Depends(get_db_session),
):
    """编辑对公银行账户档案（名称、账号、期初余额、默认账户等）。"""
    try:
        item = await update_bank_account(
            ctx.company_id,
            account_id,
            name=req.name,
            bank_name=req.bank_name,
            account_no=req.account_no,
            account_type=req.account_type,
            opening_balance=req.opening_balance,
            is_default=req.is_default,
            note=req.note,
            session=session,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"item": item}


@router.post("/accounts/{account_id}/deactivate")
async def deactivate_bank_account_endpoint(
    account_id: str,
    ctx: AuthContext = Depends(require_posting_role),
    session: AsyncSession = Depends(get_db_session),
):
    """停用已销户对公账户（余额必须为 0 元）。"""
    await ensure_bank_schema()
    latest_balance = await get_bank_account_latest_balance(
        ctx.company_id, account_id, session=session
    )
    try:
        item = await deactivate_bank_account(
            ctx.company_id,
            account_id,
            latest_balance=latest_balance,
            session=session,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"item": item}


@router.post("/accounts/sync-opening")
async def sync_bank_accounts_opening_endpoint(
    req: BankAccountSyncOpeningRequest,
    ctx: AuthContext = Depends(require_posting_role),
    session: AsyncSession = Depends(get_db_session),
):
    """从期初余额表一键同步多对公银行账户档案及期初余额。"""
    try:
        items = await sync_bank_accounts_from_opening(
            ctx.company_id,
            req.accounts,
            session=session,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"items": items, "isMultiAccount": len(items) >= 2}


class PlatformBalanceSnapshotRequest(BaseModel):
    platform: str
    month: str
    closingBalance: Decimal
    asOfDate: str = ""
    note: str = ""


@router.get("/cash-accounts-summary")
async def cash_accounts_summary(
    month: Optional[str] = Query(default=None),
    ctx: AuthContext = Depends(require_auth),
):
    """全口径资金账户汇总（多银行账户 + 企业支付宝 + 微信商户号 + 库存现金）。"""
    try:
        return await get_cash_accounts_summary(ctx.company_id, month=month)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.put("/platform-balance-snapshot")
async def save_platform_balance_snapshot_endpoint(
    req: PlatformBalanceSnapshotRequest,
    ctx: AuthContext = Depends(require_write_role),
):
    """手工录入或校准企业支付宝 / 微信商户号月末实有余额快照。"""
    try:
        item = await upsert_platform_balance_snapshot(
            ctx.company_id,
            platform=req.platform,
            period_month=req.month,
            closing_balance=req.closingBalance,
            as_of_date=req.asOfDate,
            source="manual",
            note=req.note,
            updated_by=ctx.user_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await log_action(
        ctx.company_id,
        ctx.user_id,
        "upsert",
        "platform_balance_snapshot",
        item["id"],
        {
            "platform": item["platform"],
            "month": item["month"],
            "closingBalance": item["closingBalanceText"],
        },
    )
    return {"ok": True, "item": item}


class ImportRequest(BaseModel):
    csv_content: str
    statement_id: str = ""
    bank_account_id: str = ""
    force_duplicates: bool = False


@router.post("/import")
async def import_bank(
    req: ImportRequest,
    request: Request,
    ctx: AuthContext = Depends(require_write_role),
    session: AsyncSession = Depends(get_db_session),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    """导入银行流水 CSV"""
    payload = req.model_dump()
    cached = await get_idempotent_response(
        session, company_id=ctx.company_id, key=idempotency_key,
        operation="import_bank_csv", payload=payload,
    )
    if cached is not None:
        return cached
    await assert_migration_opening_ready(session, ctx.company_id)
    await ensure_bank_schema()
    result = await import_statements_core(
        session,
        company_id=ctx.company_id,
        user_id=ctx.user_id,
        rows=list(csv.DictReader(io.StringIO(req.csv_content))),
        statement_id=req.statement_id,
        bank_account_id=req.bank_account_id,
        request_id=request.headers.get("X-Request-ID") or str(uuid4()),
        force_duplicates=req.force_duplicates,
    )
    await save_idempotent_response(
        session, company_id=ctx.company_id, key=idempotency_key,
        operation="import_bank_csv", payload=payload, status=200, response=result,
    )
    return result


@router.get("/statements")
async def list_statements(
    statement_id: str = "",
    bank_account_id: str = "",
    ctx: AuthContext = Depends(require_auth),
):
    """查看银行流水"""
    sid = statement_id or None
    aid = bank_account_id or None
    items = await get_statements(ctx.company_id, sid, bank_account_id=aid)
    return {"items": items}


@router.post("/match")
async def match_statements(ctx: AuthContext = Depends(require_posting_role)):
    """自动匹配银行流水与账务记录"""
    result = await auto_match(ctx.company_id)
    return result


@router.get("/difference")
async def difference_report(month: str = Query(...), ctx: AuthContext = Depends(require_auth)):
    """差异报告：银行有账上没有 / 账上有银行没有"""
    result = await get_difference_report(ctx.company_id, month)
    return result


class RepairEffectRequest(BaseModel):
    statement_id: str
    auto_post: bool = False


@router.post("/repair-effect")
async def repair_effect(req: RepairEffectRequest, ctx: AuthContext = Depends(require_posting_role),
                        session: AsyncSession = Depends(get_db_session)):
    """修复已匹配流水与 1002 银行存款影响不一致的确定性问题。"""
    try:
        if isinstance(session, AsyncSession):
            from services.bank_settlement_service import confirm_statement_match
            await ensure_bank_schema()
            result = await confirm_statement_match(session, company_id=ctx.company_id,
                user_id=ctx.user_id, statement_id=req.statement_id, entry_ids=None,
                request_id=str(uuid4()), auto_post=bool(req.auto_post))
            return {**result, "status": "repaired" if result["settlementCreated"] else "already_repaired"}
        return await repair_matched_statement_effect(
            ctx.company_id,
            ctx.user_id,
            req.statement_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/reconciliations/resync/{statement_id}")
async def resync_statement_reconciliation(
    statement_id: str,
    ctx: AuthContext = Depends(require_posting_role),
    session: AsyncSession = Depends(get_db_session),
):
    """重建流水 ↔ 凭证的核心对账链接（幂等自愈）。

    个别入账路径只回写 matched_entry_id 指针、漏掉 sync_bank_reconciliation，
    造成"第二步已认领、第三步银行核对却说未配对"的分裂。此处以指针与
    bank_statement_matches 为准重建核心链接；流水本就无指针时返回
    resynced=False（真未配对，应到第二步走确认配对/认可入账）。
    """
    from sqlalchemy import select

    from db.models import JournalEntry
    from services.accounting_core_service import sync_bank_reconciliation

    await ensure_bank_schema()
    rows = (await session.execute(
        text(
            "SELECT id, transaction_date, description, amount FROM bank_statements "
            "WHERE company_id = :company AND id = :statement"
        ),
        {"company": ctx.company_id, "statement": statement_id},
    )).mappings().first()
    if not rows:
        raise HTTPException(status_code=404, detail="流水不存在")

    match_ids = [str(r[0]) for r in (await session.execute(
        text("SELECT entry_id FROM bank_statement_matches WHERE company_id = :company AND statement_id = :statement"),
        {"company": ctx.company_id, "statement": statement_id},
    )).all()]
    # 仅保留真实存在的凭证（防悬空引用）
    entry_ids: list[str] = []
    for entry_id in dict.fromkeys(match_ids):
        exists = (await session.execute(
            select(JournalEntry.id).where(
                JournalEntry.company_id == ctx.company_id,
                JournalEntry.id == entry_id,
            )
        )).scalar_one_or_none()
        if exists:
            entry_ids.append(entry_id)
    if not entry_ids:
        return {"resynced": False, "reason": "no_matched_entries"}

    await sync_bank_reconciliation(
        session,
        company_id=ctx.company_id,
        user_id=ctx.user_id,
        statement_id=statement_id,
        entry_ids=entry_ids,
        transaction_date=rows["transaction_date"],
        description=str(rows["description"] or ""),
        signed_amount=rows["amount"],
        request_id=str(uuid4()),
    )
    return {"resynced": True, "entryIds": entry_ids}


@router.get("/statement-ids")
async def list_statement_ids(ctx: AuthContext = Depends(require_auth)):
    """获取所有流水批次 ID"""
    ids = await get_statement_ids(ctx.company_id)
    return {"ids": ids}


class ImportJsonRequest(BaseModel):
    rows: List[Dict[str, Any]]
    statement_id: str = ""
    bank_account_id: str = ""
    # 同日+同摘要+同金额可能是真实两笔交易，默认拦截并返回明细，确认后才强制导入
    force_duplicates: bool = False


@router.post("/import-json")
async def import_bank_json(
    req: ImportJsonRequest,
    request: Request,
    ctx: AuthContext = Depends(require_write_role),
    session: AsyncSession = Depends(get_db_session),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    """导入银行流水 JSON（前端 Excel 解析后传入）"""
    payload = req.model_dump()
    cached = await get_idempotent_response(
        session, company_id=ctx.company_id, key=idempotency_key,
        operation="import_bank_json", payload=payload,
    )
    if cached is not None:
        return cached
    await assert_migration_opening_ready(session, ctx.company_id)
    await ensure_bank_schema()
    result = await import_statements_core(
        session,
        company_id=ctx.company_id,
        user_id=ctx.user_id,
        rows=req.rows,
        statement_id=req.statement_id,
        bank_account_id=req.bank_account_id,
        request_id=request.headers.get("X-Request-ID") or str(uuid4()),
        force_duplicates=req.force_duplicates,
    )
    await save_idempotent_response(
        session, company_id=ctx.company_id, key=idempotency_key,
        operation="import_bank_json", payload=payload, status=200, response=result,
    )
    return result


class ParseColumnsRequest(BaseModel):
    columns: List[str]


@router.post("/parse-columns")
async def parse_bank_columns(req: ParseColumnsRequest, ctx: AuthContext = Depends(require_write_role)):
    """LLM 列映射：将 Excel 列名映射到系统字段"""
    await require_migration_opening_ready(ctx.company_id)
    prompt = BANK_COLUMN_MAPPING_PROMPT.format(columns=", ".join(req.columns))
    fallback = [{"column": c, "mapping": None} for c in req.columns]
    result = await asyncio.to_thread(
        safe_chat_text_json,
        "你是一个银行流水数据导入助手。请返回JSON。",
        prompt,
        fallback=fallback,
        max_retries=1,
        scene="bank_statement",
        user_id=ctx.user_id,
        company_id=ctx.company_id,
    )
    return {"mappings": result}


class AiSuggestRequest(BaseModel):
    month: Optional[str] = None  # 账期 YYYY-MM；不传则按最近的未匹配流水兜底
    forceRefresh: bool = False


@router.post("/ai-suggest")
async def ai_suggest(payload: AiSuggestRequest, ctx: AuthContext = Depends(require_write_role)):
    """AI 智能识别未匹配银行流水"""
    month = (payload.month or "").strip() or None
    if month:
        if not re.fullmatch(r"\d{4}-\d{2}", month):
            raise HTTPException(status_code=422, detail="month 格式应为 YYYY-MM")
        try:
            date.fromisoformat(f"{month}-01")
        except ValueError:
            raise HTTPException(status_code=422, detail="month 不是有效账期")
    # 必须带账期：不传时服务层只取全库最近 20 条未匹配流水，历史账期会全部落空
    suggestions = await ai_suggest_matches(
        ctx.company_id,
        month=month,
        user_id=ctx.user_id,
        force_refresh=bool(payload.forceRefresh),
    )
    return {"suggestions": suggestions, "total": len(suggestions)}




@router.get("/reconciliation-health")
async def reconciliation_health(month: str = Query(...), ctx: AuthContext = Depends(require_auth)):
    """只读对账健康检查，用于月结前阻断高风险对账问题。"""
    return await get_reconciliation_health(ctx.company_id, month)

class ConfirmSuggestionRequest(BaseModel):
    statement_id: str
    type: str  # "match" or "new"
    matched_entry_id: str = ""
    matched_entry_ids: List[str] = Field(default_factory=list)
    new_entry: Dict[str, Any] = {}
    auto_post: bool = False
    # 流水所属期间已关账时，用户在前端确认「补记到 X 月」后才带上
    allowBackfill: bool = False
    backfillReason: Optional[str] = None
    # 用户确认"确实是两笔独立付款"时跳过防重复检查
    skipDuplicateCheck: bool = False
    # 记住此规则：后续同对方户名/摘要特征自动归入当前科目
    rememberRule: bool = False
    # 账套启用前遗留期初应付工资/社保公积金的显式冲销确认
    settleOpeningPayroll: bool = False
    # 跨月人工显式确认归属建账前遗留应付时允许冲销期初余额（默认 False，防自动抢单）
    confirmHistoricalOpeningPayroll: bool = False
    # 当月发票草稿按个人垫付报销两步核销时由前端显式传入（boss_personal / employee_personal[:姓名]）
    reimbursementPayer: Optional[str] = None
    # 撤销已过账的对账认领时，在同一事务内解绑并红字冲销对应入账/结算/报销凭证
    reversePostedBankEntries: bool = False


class BatchConfirmRulesRequest(BaseModel):
    statement_ids: Optional[List[str]] = None
    month: Optional[str] = None
    allowBackfill: bool = False
    backfillReason: Optional[str] = None
    rememberRule: bool = False


class CategoryRuleUpdateRequest(BaseModel):
    category: Optional[str] = None
    purposeKey: Optional[str] = Field(default=None, max_length=160)
    enabled: Optional[bool] = None
    confidence: Optional[float] = Field(default=None, ge=0.5, le=1.0)


@router.get("/category-rules")
async def list_category_rules(
    q: str = "",
    direction: str = "",
    enabled: Optional[bool] = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    ctx: AuthContext = Depends(require_auth),
):
    """当前账套的银行流水分类规则。"""
    return await list_company_category_rules(
        ctx.company_id,
        query=q,
        direction=direction,
        enabled=enabled,
        limit=limit,
        offset=offset,
    )


@router.patch("/category-rules/{rule_id}")
async def patch_category_rule(
    rule_id: str,
    req: CategoryRuleUpdateRequest,
    ctx: AuthContext = Depends(require_posting_role),
):
    result = await update_company_category_rule(
        ctx.company_id,
        rule_id,
        req.model_dump(exclude_unset=True),
        user_id=ctx.user_id,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="分类规则不存在")
    return result


@router.delete("/category-rules/{rule_id}")
async def remove_category_rule(
    rule_id: str,
    ctx: AuthContext = Depends(require_posting_role),
):
    if not await delete_company_category_rule(
        ctx.company_id, rule_id, user_id=ctx.user_id
    ):
        raise HTTPException(status_code=404, detail="分类规则不存在")
    return {"status": "deleted"}


@router.post("/batch-confirm-rules")
async def batch_confirm_rules(
    req: BatchConfirmRulesRequest,
    ctx: AuthContext = Depends(require_posting_role),
    request: Request = None,
    session: AsyncSession = Depends(get_db_session),
):
    """批量确认高置信度规则流水（平台提现、结息、实名认证等）"""
    from services.database import get_conn
    from services.entry_service import save_entry

    await ensure_bank_schema()
    conn = await get_conn()
    try:
        sql = (
            "SELECT * FROM bank_statements WHERE company_id = ? "
            "AND (matched_entry_id IS NULL OR matched_entry_id = '') "
        )
        params: list[Any] = [ctx.company_id]
        if req.statement_ids:
            placeholders = ",".join("?" for _ in req.statement_ids)
            sql += f"AND id IN ({placeholders}) "
            params.extend(req.statement_ids)
        elif req.month:
            start = date.fromisoformat(f"{req.month}-01")
            end = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
            sql += "AND transaction_date >= ? AND transaction_date < ? "
            params.extend([start.isoformat(), end.isoformat()])
        sql += "ORDER BY transaction_date ASC"

        cursor = await conn.execute(sql, tuple(params))
        statements = [dict(r) for r in await cursor.fetchall()]
    finally:
        await conn.close()

    if not statements:
        return {"status": "ok", "confirmedCount": 0, "confirmedIds": []}

    confirmed_ids = []
    saved_rule_count = 0
    rule_warnings: list[str] = []
    now = datetime.now(timezone.utc).isoformat()

    for stmt in statements:
        fast_rule = identify_statement_fast_rule(stmt)
        if not fast_rule or fast_rule.get("confidence", 0) < 0.95:
            continue

        stmt_id = stmt["id"]
        stmt_amount = safe_money(stmt["amount"])
        entry_id = f"bank-{stmt_id}"
        # save_entry 对已存在凭证是「只返回、不报错」：若该 id 已被之前过账又冲销的
        # 凭证占用，继续往下会把冲销凭证重新挂成已核销（2026-11-23 事故）。
        # 批量确认只能复用草稿/待审，其余一律跳过，交给用户手动确认。
        existing_status = None
        probe = await get_conn()
        try:
            try:
                cursor = await probe.execute(
                    "SELECT status FROM journal_entries WHERE id = ? AND company_id = ?",
                    (entry_id, ctx.company_id),
                )
                occupied = await cursor.fetchone()
                existing_status = str(occupied["status"] or "") if occupied else None
            except Exception:
                # 单测/legacy 夹具可能没有权威 journal 表：按未占用处理
                existing_status = None
        finally:
            await probe.close()
        if existing_status is not None and existing_status not in {"draft", "pending_review"}:
            continue
        entry_data = {
            "id": entry_id,
            "title": fast_rule["title"],
            "category": fast_rule["category"],
            "amount": abs(stmt_amount),
            "direction": "income" if stmt_amount > ZERO else "expense",
            "occurDate": str(stmt["transaction_date"] or "")[:10],
            "paymentDate": str(stmt["transaction_date"] or "")[:10],
            "billingStatus": "reconciled",
            "source": "bank_statement_rule",
            "reconciliationType": fast_rule.get("rule", "rule_auto"),
            "linkedStatementId": stmt_id,
            "payer": "company_account",
            **({"bankAccountId": str(stmt.get("bank_account_id")).strip()} if stmt.get("bank_account_id") else {}),
        }

        try:
            res = await save_entry(
                entry_data,
                user_id=ctx.user_id,
                company_id=ctx.company_id,
                confirm=True,
                allow_backfill=req.allowBackfill,
                backfill_reason=req.backfillReason,
            )
            saved_id = res.get("id", entry_id)

            conn = await get_conn()
            try:
                await conn.execute(
                    "UPDATE bank_statements SET matched_entry_id = ? WHERE id = ? AND company_id = ?",
                    (saved_id, stmt_id, ctx.company_id),
                )
                await conn.execute(
                    "INSERT OR IGNORE INTO bank_statement_matches "
                    "(statement_id, company_id, entry_id, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    (stmt_id, ctx.company_id, saved_id, now),
                )
                await conn.commit()
            finally:
                await conn.close()

            if isinstance(session, AsyncSession):
                req_id = (request.headers.get("X-Request-ID") if request else None) or str(uuid4())
                await sync_bank_reconciliation(
                    session,
                    company_id=ctx.company_id,
                    user_id=ctx.user_id,
                    statement_id=stmt_id,
                    entry_ids=[saved_id],
                    transaction_date=stmt["transaction_date"],
                    description=str(stmt["description"] or ""),
                    signed_amount=stmt["amount"],
                    request_id=req_id,
                )
            if req.rememberRule:
                try:
                    saved = await save_company_category_rule(
                        ctx.company_id,
                        str(stmt["description"] or ""),
                        stmt["amount"],
                        str(fast_rule["category"]),
                        source_statement_id=stmt_id,
                        user_id=ctx.user_id,
                    )
                    if saved:
                        saved_rule_count += 1
                except Exception:
                    logger.exception(
                        "batch_confirm_rules 保存分类规则失败 company=%s statement=%s",
                        ctx.company_id,
                        stmt_id,
                    )
                    rule_warnings.append(stmt_id)
            confirmed_ids.append(stmt_id)
        except Exception:
            logger.exception("batch_confirm_rules failed for statement %s", stmt_id)
            continue

    return {
        "status": "ok",
        "confirmedCount": len(confirmed_ids),
        "confirmedIds": confirmed_ids,
        "savedRuleCount": saved_rule_count,
        "ruleWarningStatementIds": rule_warnings,
    }


@router.post("/confirm-suggestion")
async def confirm_suggestion(
    req: ConfirmSuggestionRequest,
    ctx: AuthContext = Depends(require_write_role),
    request: Request = None,
    session: AsyncSession = Depends(get_db_session),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    """确认 AI 建议：匹配已有记录或新建记录"""
    if ctx.role not in {"owner", "accountant"} and (
        req.auto_post or req.reversePostedBankEntries or req.type == "match"
    ):
        raise HTTPException(status_code=403, detail="当前角色无权执行过账或银行对账匹配操作")
    from services.database import get_conn
    from services.entry_service import save_entry

    request_payload = req.model_dump()
    operation = f"confirm_bank_suggestion:{req.statement_id}"
    if isinstance(session, AsyncSession):
        cached = await get_idempotent_response(
            session, company_id=ctx.company_id, key=idempotency_key,
            operation=operation, payload=request_payload,
        )
        if cached is not None:
            return cached

    async def respond(response: Dict[str, Any]) -> Dict[str, Any]:
        if isinstance(session, AsyncSession):
            await save_idempotent_response(
                session, company_id=ctx.company_id, key=idempotency_key,
                operation=operation, payload=request_payload, status=200, response=response,
            )
        return response

    async def sync_core(statement: Any, entry_ids: List[str]) -> None:
        # Direct unit calls retain their isolated legacy fixture. HTTP requests
        # always receive the authoritative SQLAlchemy session.
        if not isinstance(session, AsyncSession):
            return
        await sync_bank_reconciliation(
            session,
            company_id=ctx.company_id,
            user_id=ctx.user_id,
            statement_id=req.statement_id,
            entry_ids=entry_ids,
            transaction_date=statement["transaction_date"],
            description=str(statement["description"] or ""),
            signed_amount=statement["amount"],
            request_id=(request.headers.get("X-Request-ID") if request else None) or str(uuid4()),
        )

    return await confirm_suggestion_flow(
        req=req, session=session, company_id=ctx.company_id, user_id=ctx.user_id,
        request=request, respond=respond, sync_core=sync_core,
    )


class ClassifyStatementRequest(BaseModel):
    statement_id: str
    business_context: str = ""


@router.post("/classify-statement")
async def classify_statement(req: ClassifyStatementRequest, ctx: AuthContext = Depends(require_write_role)):
    """实时对单笔银行流水进行 AI 分类建议"""
    res = await classify_single_statement(ctx.company_id, req.statement_id, req.business_context, user_id=ctx.user_id)
    if not res:
        raise HTTPException(status_code=404, detail="流水不存在")
    return {"suggestedEntry": res}


class ManualClassifyPreviewRequest(BaseModel):
    statement_id: str
    direction: str
    category: str
    account_code: str = ""
    account_name: str = ""
    partner_id: Optional[str] = None
    period: Optional[str] = None


@router.post("/manual-classify-preview")
async def manual_classify_preview(
    req: ManualClassifyPreviewRequest,
    ctx: AuthContext = Depends(require_auth),
    session: AsyncSession = Depends(get_db_session),
):
    """「修改分类与记账明细」弹窗只读预览：往来客商、余额变化与借贷分录。"""
    return await preview_bank_manual_classify(
        session,
        company_id=ctx.company_id,
        statement_id=req.statement_id,
        direction=req.direction,
        category=req.category,
        account_code=req.account_code,
        account_name=req.account_name,
        partner_id=req.partner_id,
        period=req.period,
    )


@router.delete("/statements/{id}")
async def delete_statement(id: str, ctx: AuthContext = Depends(require_write_role)):
    """删除单笔银行流水"""
    await ensure_bank_schema()
    deleted = await delete_statements(ctx.company_id, [id], user_id=ctx.user_id)
    if deleted == 0:
        raise HTTPException(status_code=404, detail="流水不存在")
    return {"status": "success", "message": "流水删除成功"}


class BatchDeleteRequest(BaseModel):
    ids: List[str] = Field(..., min_length=1, max_length=1000)


@router.post("/statements/batch-delete")
async def batch_delete_statements(req: BatchDeleteRequest, ctx: AuthContext = Depends(require_write_role)):
    """批量删除银行流水，并同步解除匹配关系、清理来源事实"""
    await ensure_bank_schema()
    deleted = await delete_statements(ctx.company_id, req.ids, user_id=ctx.user_id)
    return {"status": "success", "deleted": deleted, "message": f"已删除 {deleted} 条银行流水"}
