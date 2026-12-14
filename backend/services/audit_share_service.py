# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""Solo Audit Share 协审链接——老板侧服务：快照构建、脱敏、令牌签发与管理。

职责划分（落地计划 D5 的结构性只读保证）：
- 本模块是**老板侧**：可以读账、可以 import 记账服务，只被 require_auth 路由调用；
- CPA 侧公开访问一律走 ``services/audit_share_public.py``——那里只允许触碰
  audit_shares / share_annotations 两张表，禁止 import 任何记账写路径。
"""
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

import config
from core.money import ZERO, money, money_text
from db.models import (
    AuditShare,
    AuthUser,
    Company,
    JournalEntry,
    JournalLine,
    ShareAnnotation,
    SourceTransaction,
)
from db.session import session_scope
from services.audit_signals_service import detect_audit_signals, summarize_drafts
from services.quota_service import _effective_plan

# ---------------------------------------------------------------------------
# 令牌
# ---------------------------------------------------------------------------

EXPIRY_CHOICES = (7, 30, 90, 0)  # 0 = 永久（不设 expires_at）


def generate_share_token() -> str:
    """明文 token 只出现在 URL 与签发响应各一次。"""
    return "sas_" + secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _as_utc(value: datetime | None) -> datetime | None:
    """SQLite 读回的 naive 时间按 UTC 补时区（对齐 accounting_core_service 的既定做法）。"""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _norm_phone(phone: str | None) -> str:
    digits = re.sub(r"\D+", "", str(phone or ""))
    if len(digits) == 13 and digits.startswith("86"):
        return digits[2:]
    return digits


def require_entitlement(company_id: str, feature: str = "audit_share") -> bool:
    """兼容旧同步调用点；实际商业权益判定请走 check_audit_share_entitlement。"""
    if not config.QUOTA_ENFORCEMENT_ENABLED:
        return True
    return company_id in config.AUDIT_SHARE_WHITELIST_COMPANIES


async def check_audit_share_entitlement(
    session: AsyncSession,
    company_id: str,
    user_id: str,
) -> dict[str, Any]:
    """判定当前账套/用户是否可签发 Solo Audit Share 外部协审链接。

    放行优先级：
    1. 开源/自部署（QUOTA_ENFORCEMENT_ENABLED=False）-> open_source
    2. 平台管理员（is_platform_admin）-> admin
    3. 企业所有者有效套餐为 pro / plus（含过期回退逻辑）-> plan
    4. 种子白名单（company.payload.auditShareWhitelisted 或环境变量白名单）-> whitelist
    5. 其余（trial / standard）-> allowed=False（upgrade_required），仍可使用预览探针标题作为转化钩子。
    """
    company = await session.get(Company, company_id)
    actor = (
        await session.execute(select(AuthUser).where(AuthUser.user_id == user_id))
    ).scalar_one_or_none()
    owner = actor
    if company is not None and company.owner_user_id and company.owner_user_id != user_id:
        owner = (
            await session.execute(select(AuthUser).where(AuthUser.user_id == company.owner_user_id))
        ).scalar_one_or_none() or actor

    effective_plan = _effective_plan(owner).code if owner is not None else "trial"
    whitelisted_companies = set(config.AUDIT_SHARE_WHITELIST_COMPANIES)
    whitelisted_phones = {_norm_phone(p) for p in config.AUDIT_SHARE_WHITELIST_PHONES if _norm_phone(p)}

    whitelisted_by_company = bool((company.payload or {}).get("auditShareWhitelisted")) if company else False
    if company_id in whitelisted_companies:
        whitelisted_by_company = True
    actor_phone = _norm_phone(actor.phone if actor else None)
    owner_phone = _norm_phone(owner.phone if owner else None)
    whitelisted_by_phone = bool(
        (actor_phone and actor_phone in whitelisted_phones)
        or (owner_phone and owner_phone in whitelisted_phones)
    )
    whitelisted = whitelisted_by_company or whitelisted_by_phone

    base = {
        "effectivePlan": effective_plan,
        "requiredPlan": "pro",
        "whitelisted": whitelisted,
    }

    if not config.QUOTA_ENFORCEMENT_ENABLED:
        return {**base, "allowed": True, "reason": "open_source", "message": ""}
    if actor is not None and bool(actor.is_platform_admin):
        return {**base, "allowed": True, "reason": "admin", "message": ""}
    if effective_plan in ("pro", "plus"):
        return {**base, "allowed": True, "reason": "plan", "message": ""}
    if whitelisted:
        return {
            **base,
            "allowed": True,
            "reason": "whitelist",
            "message": "当前企业已入选种子协审白名单，可免费签发外部协审链接。",
        }
    return {
        **base,
        "allowed": False,
        "reason": "upgrade_required",
        "message": "外部协审链接仅对「人机双签版（Pro）」及受邀种子用户开放，可先使用脱敏预览查看风险信号。",
    }


# ---------------------------------------------------------------------------
# 脱敏器（纯函数）：身份脱敏、金额保留
# ---------------------------------------------------------------------------

# 按字段名整体打码：往来单位 / 人名（保留首字）
_NAME_KEYS = {
    "partnername", "partner", "merchant", "counterparty", "employeename",
    "ownername", "personname", "contactname", "username", "nickname",
}

# 自由文本中的敏感号码：手机号 / 银行卡(16~19位) / 身份证(18位)
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_BANKCARD_RE = re.compile(r"(?<!\d)\d{16,19}(?!\d)")
_IDCARD_RE = re.compile(r"(?<!\d)\d{17}[0-9Xx](?!\d)")


def mask_name(value: str) -> str:
    """往来单位与人名：首字 + **。空串与超短串原样返回（金额字符串不走这里）。"""
    if not value:
        return value
    text = str(value).strip()
    if len(text) <= 1:
        return text
    return text[0] + "**"


def mask_content_numbers(text: str) -> str:
    text = _IDCARD_RE.sub(lambda m: m.group(0)[:3] + "***********" + m.group(0)[-4:], text)
    text = _PHONE_RE.sub(lambda m: m.group(0)[:3] + "****" + m.group(0)[-4:], text)
    text = _BANKCARD_RE.sub(lambda m: m.group(0)[:4] + " ******** " + m.group(0)[-4:], text)
    return text


def sanitize_value(value: Any, key: str = "") -> Any:
    """深拷贝式脱敏：dict/list 递归；命中名字段的字符串整体打码，其余字符串只打码号码。"""
    if isinstance(value, dict):
        return {k: sanitize_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [sanitize_value(item, key) for item in value]
    if isinstance(value, str):
        if key.lower() in _NAME_KEYS:
            return mask_name(value)
        return mask_content_numbers(value)
    return value


def sanitize_snapshot(snapshot: dict) -> dict:
    return sanitize_value(snapshot)


def json_safe(value: Any) -> Any:
    """快照落库前的深转换：Decimal→字符串（金额传输约定），date/datetime→ISO。"""
    if isinstance(value, dict):
        return {k: json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


# ---------------------------------------------------------------------------
# 快照构建
# ---------------------------------------------------------------------------

DISCLAIMER = (
    "本页面为账套数据健康度体检视图，仅供软件操作辅导与会计规则参考之用，"
    "不构成法定代理记账或审计意见；最终确认与纳税申报由经营者自主完成。"
)


_QUARTER_RE = re.compile(r"^(\d{4})-[Qq]([1-4])$")
_REVENUE_PREFIXES = ("5001", "5051", "5111", "5301")
_EXPENSE_PREFIXES = ("54", "56", "57", "58")


def resolve_share_period(period_input: str) -> tuple[str, str, list[str], str]:
    """解析协审周期：支持 YYYY-MM（月度）或 YYYY-Qn（季度）。

    返回 (period_label, scope, months, anchor_month)。
    """
    from services.accounting_core_service import period_start_for

    raw = str(period_input or "").strip()
    match = _QUARTER_RE.match(raw)
    if match:
        year = int(match.group(1))
        quarter = int(match.group(2))
        start_month = (quarter - 1) * 3 + 1
        months = [f"{year}-{start_month + offset:02d}" for offset in range(3)]
        return f"{year}-Q{quarter}", "quarter", months, months[-1]
    try:
        month_str = period_start_for(raw).strftime("%Y-%m")
    except Exception as exc:
        raise ValueError("无效的体检周期，应为 YYYY-MM 或 YYYY-Qn") from exc
    return month_str, "month", [month_str], month_str


async def _income_summary(
    session: AsyncSession, company_id: str, month_starts: list[date]
) -> dict[str, Any]:
    """小企业会计准则损益概览：收入(5001/5051/5111/5301) 与 成本费用(54/56/57/58)。

    排除期初与期末结转凭证（避免结转损益把当期收入费用归零）。
    """
    rows = (
        await session.execute(
            select(
                JournalEntry.period_start,
                JournalLine.account_code,
                JournalLine.direction,
                JournalLine.amount,
            )
            .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
            .where(
                JournalEntry.company_id == company_id,
                JournalLine.company_id == company_id,
                JournalEntry.period_start.in_(month_starts),
                JournalEntry.status.in_(("posted", "reversed")),
                JournalEntry.entry_type.not_in(("opening", "closing")),
            )
        )
    ).all()

    by_month: dict[str, list[Decimal]] = {
        ms.strftime("%Y-%m"): [ZERO, ZERO] for ms in month_starts
    }
    total_rev = ZERO
    total_exp = ZERO

    for period_start, code, direction, amount in rows:
        amt = money(amount)
        m_key = period_start.strftime("%Y-%m")
        bucket = by_month.setdefault(m_key, [ZERO, ZERO])
        if code.startswith(_REVENUE_PREFIXES):
            delta = amt if direction == "credit" else -amt
            total_rev += delta
            bucket[0] += delta
        elif code.startswith(_EXPENSE_PREFIXES):
            delta = amt if direction == "debit" else -amt
            total_exp += delta
            bucket[1] += delta

    result: dict[str, Any] = {
        "revenue": money_text(total_rev),
        "expense": money_text(total_exp),
        "profit": money_text(total_rev - total_exp),
    }
    if len(month_starts) > 1:
        result["monthlyBreakdown"] = [
            {
                "month": ms.strftime("%Y-%m"),
                "revenue": money_text(by_month[ms.strftime("%Y-%m")][0]),
                "expense": money_text(by_month[ms.strftime("%Y-%m")][1]),
                "profit": money_text(
                    by_month[ms.strftime("%Y-%m")][0] - by_month[ms.strftime("%Y-%m")][1]
                ),
            }
            for ms in month_starts
        ]
    return result


async def _aggregate_unmatched(company_id: str, months: list[str]) -> dict[str, Any]:
    """单月直取差异报告；季度时汇总 3 个月明细并保留锚点月余额调节状态。"""
    from services.bank_service import get_difference_report

    if len(months) == 1:
        try:
            return await get_difference_report(company_id, months[0])
        except Exception:  # noqa: BLE001
            return {"status": "unavailable", "message": "票流账差异查询失败"}

    reports: list[dict[str, Any]] = []
    for m in months:
        try:
            reports.append(await get_difference_report(company_id, m))
        except Exception:  # noqa: BLE001
            continue
    if not reports:
        return {"status": "unavailable", "message": "票流账差异查询失败"}

    bank_only: list[dict[str, Any]] = []
    book_only: list[dict[str, Any]] = []
    for rep in reports:
        bank_only.extend(rep.get("bank_only") or [])
        book_only.extend(rep.get("book_only") or [])
    return {
        "month": f"{months[0]}~{months[-1]}",
        "bank_only_count": sum(int(rep.get("bank_only_count") or 0) for rep in reports),
        "book_only_count": sum(int(rep.get("book_only_count") or 0) for rep in reports),
        "matched_effect_issue_count": sum(
            int(rep.get("matched_effect_issue_count") or 0) for rep in reports
        ),
        "bank_only": bank_only,
        "book_only": book_only,
        "balance_reconciliation": reports[-1].get("balance_reconciliation"),
    }


async def build_snapshot(session: AsyncSession, company_id: str, user_id: str, month: str) -> dict:
    """组装体检快照：五项检查 + 损益(月/季) + 风险探针 + 草稿分布 + 异常清单 + 票流账差异。

    数据源与 generate_close_report 同源，保证 CPA 看到的与老板结账向导一致。
    """
    from services.accounting_core_service import period_close_checks, period_start_for
    from services.accrual_service import list_pending_accruals
    from services.todo_service import list_todos

    period_label, scope, months, anchor_month = resolve_share_period(month)
    anchor_period_start = period_start_for(anchor_month)
    month_starts = [period_start_for(m) for m in months]
    checks = await period_close_checks(session, company_id, anchor_month)

    anomalies = []
    try:
        todos = await list_todos(user_id, company_id)
    except Exception:  # noqa: BLE001 - 异常清单拿不到不阻断体检快照
        todos = []
    for todo in todos or []:
        meta = todo.get("meta") or {}
        anomalies.append({
            "id": todo.get("id") or todo.get("key") or "",
            "type": todo.get("type"),
            "level": todo.get("level"),
            "title": todo.get("title"),
            "description": todo.get("description") or todo.get("desc"),
            "entryId": meta.get("entryId") or todo.get("entryId"),
            "amount": todo.get("amount"),
        })

    unmatched = await _aggregate_unmatched(company_id, months)

    accruals: dict[str, Any] = {}
    try:
        pending = await list_pending_accruals(session, company_id, period=anchor_period_start)
        accruals["estimateCount"] = len(pending.get("items") or pending.get("entries") or [])
    except Exception:  # noqa: BLE001
        accruals["estimateCount"] = None

    company = await session.get(Company, company_id)
    co_payload = (company.payload or {}) if company else {}
    taxpayer_type = str(
        co_payload.get("taxpayerType") or co_payload.get("taxpayer_type") or ""
    ).strip()
    company_profile = {
        "taxpayerType": taxpayer_type,
        "industry": str(co_payload.get("industry") or "").strip(),
        "onboardingType": str(co_payload.get("onboardingType") or "").strip(),
        "startDate": str(co_payload.get("startDate") or "").strip(),
    }

    all_entries = list(
        (
            await session.execute(
                select(JournalEntry).where(JournalEntry.company_id == company_id)
            )
        )
        .scalars()
        .all()
    )
    entry_ids = [e.id for e in all_entries]
    lines_by_entry: dict[str, list[JournalLine]] = {}
    if entry_ids:
        all_lines = (
            await session.execute(
                select(JournalLine).where(JournalLine.journal_entry_id.in_(entry_ids))
            )
        ).scalars().all()
        for ln in all_lines:
            lines_by_entry.setdefault(ln.journal_entry_id, []).append(ln)
    source_txs = list(
        (
            await session.execute(
                select(SourceTransaction).where(SourceTransaction.company_id == company_id)
            )
        )
        .scalars()
        .all()
    )
    audit_signals = detect_audit_signals(
        taxpayer_type=taxpayer_type,
        entries=all_entries,
        lines_by_entry=lines_by_entry,
        source_transactions=source_txs,
    )
    draft_summary = summarize_drafts(all_entries, lines_by_entry)
    checks_snapshot = checks.get("snapshot") or {}

    return {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "month": period_label,
        "scope": scope,
        "periodLabel": period_label,
        "months": months,
        "companyProfile": company_profile,
        "disclaimer": DISCLAIMER,
        "checks": checks,
        "trialBalance": checks_snapshot.get("accounts") or checks.get("accounts") or [],
        "anomalies": anomalies,
        "auditSignals": audit_signals,
        "draftSummary": draft_summary,
        "unmatched": unmatched,
        "accruals": accruals,
        "incomeSummary": await _income_summary(session, company_id, month_starts),
    }


def snapshot_stats(snapshot: dict) -> dict:
    """生成响应与预览共用的概览统计。"""
    checks = snapshot.get("checks") or {}
    check_rows = checks.get("checks") or []
    blocking = sum(1 for row in check_rows if row.get("status") == "blocking")
    signals = snapshot.get("auditSignals") or []
    draft_summary = snapshot.get("draftSummary") or {}
    return {
        "month": snapshot.get("month"),
        "scope": snapshot.get("scope") or "month",
        "periodLabel": snapshot.get("periodLabel") or snapshot.get("month"),
        "checkCount": len(check_rows),
        "blockingCount": blocking,
        "anomalyCount": len(snapshot.get("anomalies") or []),
        "signalCount": len(signals),
        "highSignalCount": sum(1 for s in signals if s.get("level") == "high"),
        "historicalSignalCount": sum(1 for s in signals if s.get("category") == "historical"),
        "draftCount": int(draft_summary.get("total") or 0),
        "trialBalanceRows": len(snapshot.get("trialBalance") or []),
        "incomeSummary": snapshot.get("incomeSummary") or {},
    }


# ---------------------------------------------------------------------------
# 老板侧：签发 / 列表 / 撤销
# ---------------------------------------------------------------------------

async def _prepare_raw_schemas() -> None:
    """五项检查/差异报告/待办用的裸 SQL 表在全新账套可能还没建。

    必须在 session 事务开启**之前**执行：SQLite 是文件级锁，裸连接层
    busy timeout 30s——事务内再首次建表会白等 30 秒。
    """
    from services.audit_service import _ensure_schema as ensure_audit_schema
    from services.bank_service import _ensure_schema as ensure_bank_schema
    from services.todo_service import _ensure_schema as ensure_todo_schema

    await ensure_bank_schema()
    await ensure_todo_schema()
    await ensure_audit_schema()


async def create_share(
    company_id: str,
    user_id: str,
    month: str,
    *,
    anonymized: bool = True,
    expires_in_days: int = 30,
) -> tuple[dict, str]:
    """生成快照 + 签发链接。返回 (share 概览, 明文 token)。"""
    async with session_scope() as session:
        entitlement = await check_audit_share_entitlement(session, company_id, user_id)
    if not entitlement["allowed"]:
        raise PermissionError(entitlement["message"])
    if expires_in_days not in EXPIRY_CHOICES:
        expires_in_days = 30

    await _prepare_raw_schemas()
    async with session_scope() as session:
        raw_snapshot = await build_snapshot(session, company_id, user_id, month)
        snapshot = json_safe(sanitize_snapshot(raw_snapshot) if anonymized else raw_snapshot)
        token = generate_share_token()
        expires_at = (
            datetime.now(timezone.utc) + timedelta(days=expires_in_days)
            if expires_in_days else None
        )
        share = AuditShare(
            company_id=company_id,
            user_id=user_id,
            month=str(snapshot.get("month") or month)[:7],
            anonymized=anonymized,
            snapshot=snapshot,
            token_hash=hash_token(token),
            expires_at=expires_at,
        )
        session.add(share)
        await session.flush()
        overview = _share_overview(share, annotation_count=0)

    # 留痕必须在事务提交后：SQLite 文件级锁下，事务内开裸连接写 audit_log 会忙等 30s
    from services.audit_service import log_action

    await log_action(company_id, user_id, "audit_share_create", "audit_share", share.id,
                     {"month": share.month, "anonymized": anonymized,
                      "expiresInDays": expires_in_days})
    overview["stats"] = snapshot_stats(snapshot)
    return overview, token


async def preview_snapshot(company_id: str, user_id: str, month: str, *, anonymized: bool = True) -> dict:
    """生成前脱敏预览：统计 + 异常清单与风险探针前 5 条样例（所见即所得）。"""
    await _prepare_raw_schemas()
    async with session_scope() as session:
        entitlement = await check_audit_share_entitlement(session, company_id, user_id)
        raw = await build_snapshot(session, company_id, user_id, month)
    snapshot = json_safe(sanitize_snapshot(raw) if anonymized else raw)
    preview = snapshot_stats(snapshot)
    preview["anonymized"] = anonymized
    preview["sampleAnomalies"] = (snapshot.get("anomalies") or [])[:5]
    sample_signals = (snapshot.get("auditSignals") or [])[:5]
    if not entitlement["allowed"]:
        # 转化钩子：未解锁仅展示信号摘要，隐藏具体处理建议与明细，引导升级 Pro 邀请 CPA 协审
        sample_signals = [
            {
                "code": sig.get("code"),
                "level": sig.get("level"),
                "category": sig.get("category"),
                "title": sig.get("title"),
            }
            for sig in sample_signals
        ]
    preview["sampleSignals"] = sample_signals
    preview["entitlement"] = entitlement
    return preview


def _share_overview(share: AuditShare, *, annotation_count: int) -> dict:
    now = datetime.now(timezone.utc)
    expires = _as_utc(share.expires_at)
    if share.revoked_at is not None:
        state = "revoked"
    elif expires is not None and expires < now:
        state = "expired"
    else:
        state = "active"
    return {
        "id": share.id,
        "month": share.month,
        "scope": "quarter" if "-Q" in (share.month or "") else "month",
        "anonymized": share.anonymized,
        "state": state,
        "expiresAt": expires.isoformat() if expires else None,
        "revokedAt": share.revoked_at.isoformat() if share.revoked_at else None,
        "viewCount": share.view_count,
        "lastViewedAt": share.last_viewed_at.isoformat() if share.last_viewed_at else None,
        "annotationCount": annotation_count,
        "createdAt": share.created_at.isoformat() if share.created_at else None,
    }


async def list_shares(company_id: str, user_id: str) -> list[dict]:
    async with session_scope() as session:
        rows = (
            await session.execute(
                select(AuditShare, func.count(ShareAnnotation.id))
                .outerjoin(ShareAnnotation, ShareAnnotation.share_id == AuditShare.id)
                .where(AuditShare.company_id == company_id)
                .group_by(AuditShare.id)
                .order_by(AuditShare.created_at.desc())
            )
        ).all()
        return [_share_overview(share, annotation_count=count) for share, count in rows]


async def get_share_detail(company_id: str, share_id: str) -> dict | None:
    async with session_scope() as session:
        share = await session.get(AuditShare, share_id)
        if share is None or share.company_id != company_id:
            return None
        annotations = await list_annotations_for_share(session, share_id)
        overview = _share_overview(share, annotation_count=len(annotations))
        overview["annotations"] = annotations
        return overview


async def list_annotations_for_share(session: AsyncSession, share_id: str) -> list[dict]:
    rows = (
        await session.execute(
            select(ShareAnnotation)
            .where(ShareAnnotation.share_id == share_id)
            .order_by(ShareAnnotation.created_at.asc())
        )
    ).scalars().all()
    return [
        {
            "id": row.id,
            "shareId": row.share_id,
            "anchorType": row.anchor_type,
            "anchorId": row.anchor_id,
            "body": row.body,
            "authorName": row.author_name,
            "status": row.status,
            "resolutionNote": row.resolution_note,
            "resolvedBy": row.resolved_by,
            "createdAt": row.created_at.isoformat() if row.created_at else None,
        }
        for row in rows
    ]


async def revoke_share(company_id: str, user_id: str, share_id: str) -> dict | None:
    async with session_scope() as session:
        share = await session.get(AuditShare, share_id)
        if share is None or share.company_id != company_id:
            return None
        if share.revoked_at is None:
            share.revoked_at = datetime.now(timezone.utc)
            await session.flush()
        overview = _share_overview(share, annotation_count=0)

    from services.audit_service import log_action

    await log_action(company_id, user_id, "audit_share_revoke", "audit_share", share_id, {})
    return overview


async def update_annotation_status(
    company_id: str,
    user_id: str,
    share_id: str,
    annotation_id: str,
    status: str,
    resolution_note: str | None = None,
) -> dict | None:
    if status not in ("acknowledged", "resolved", "dismissed", "open"):
        raise ValueError("非法的批注状态")
    async with session_scope() as session:
        annotation = await session.get(ShareAnnotation, annotation_id)
        if annotation is None or annotation.company_id != company_id or annotation.share_id != share_id:
            return None
        annotation.status = status
        annotation.resolution_note = resolution_note
        annotation.resolved_by = user_id
        await session.flush()
        return {
            "id": annotation.id,
            "status": annotation.status,
            "resolutionNote": annotation.resolution_note,
        }
