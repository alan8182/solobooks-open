# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""ActionQueue：agent 写操作一律落成"待确认动作"，人确认后才走现有写路径。

approve 路径复用 record/confirm 的确定性管线（compute_vat → get_voucher_hint →
create_entry(confirm=True)），保证 agent 发起的账与手工记账走完全相同的校验与过账逻辑。
"""
from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from sqlalchemy import select

from agent.prompts import ACTION_EXPIRE_HOURS
from core.errors import AccountingError, CLOSING_SNAPSHOT_STALE
from db.models import AgentAction, new_id
from db.session import session_scope
from services.account_mapper import get_voucher_hint, normalize_payer
from services.audit_service import log_action
from services.tax_rules import compute_vat, get_risk_tags, is_tax_deductible
from services.vat_service import get_vat_config_from_session, is_vat_sales_entry, split_income_vat

logger = logging.getLogger(__name__)

# propose_voucher 允许进入确定性管线的业务字段白名单（与 ConfirmRequest 对齐）
# 统一社会信用代码/纳税人识别号：与前端新增主体表单保持同一允许长度。
_TAX_ID_RE = re.compile(r"^(?:[0-9A-Z]{15}|[0-9A-Z]{17}|[0-9A-Z]{18}|[0-9A-Z]{20})$")

_VOUCHER_PAYLOAD_KEYS = (
    "direction", "amount", "title", "category", "accountCode", "accountName",
    "billingStatus", "invoiceType", "invoiceNumber", "buyerTaxId", "sellerTaxId",
    "merchant", "occurDate", "paymentDate", "sourceType", "dedupFingerprint", "payer",
    "linkedStatementId",
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def serialize_action(row: AgentAction) -> Dict[str, Any]:
    evidence = row.evidence or {}
    created_at = row.created_at
    if created_at is not None and created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    expires_at = (
        (created_at + timedelta(hours=ACTION_EXPIRE_HOURS)).isoformat()
        if created_at is not None
        else None
    )
    return {
        "id": row.id,
        "actionType": row.action_type,
        "title": row.title,
        "payload": row.payload,
        "evidence": row.evidence,
        "result": row.result,
        "status": row.status,
        "conversationId": row.conversation_id,
        "createdAt": row.created_at.isoformat() if row.created_at else None,
        "expiresAt": expires_at,
        "actionVersion": int(evidence.get("actionVersion") or 1),
        "closingBinding": evidence.get("closingBinding"),
        "resolvedAt": row.resolved_at.isoformat() if row.resolved_at else None,
    }


def _is_closing_repair(action_type: str, evidence: Dict[str, Any] | None) -> bool:
    evidence = evidence or {}
    if action_type in {"propose_match", "propose_accrual", "propose_closing_bundle"}:
        return True
    # Bank-statement voucher drafts remain usable as ordinary daily bookkeeping.
    # Only actions explicitly created by the old closing flow or bound to a
    # closing snapshot are subject to the closing authorization.
    return bool(evidence.get("closingBinding")) or evidence.get("created_via") == "agent_close"


def _batch_items(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    """批量动作的草稿列表；单笔动作统一包装成单元素列表处理。"""
    items = payload.get("items")
    if isinstance(items, list) and items:
        return [it for it in items if isinstance(it, dict)]
    return [payload]


async def create_action(
    *,
    company_id: str,
    user_id: str,
    action_type: str,
    title: str,
    payload: Dict[str, Any],
    evidence: Optional[Dict[str, Any]] = None,
    conversation_id: Optional[str] = None,
) -> Dict[str, Any]:
    if action_type not in (
        "propose_voucher",
        "propose_vouchers",
        "propose_manual_voucher",
        "propose_match",
        "propose_accrual",
        "propose_closing_bundle",
        "propose_company_setup",
    ):
        raise ValueError(f"unsupported action_type: {action_type}")
    if action_type in ("propose_vouchers", "propose_closing_bundle") and not _batch_items(payload):
        raise ValueError(f"{action_type} payload items is empty")
    if action_type == "propose_manual_voucher":
        lines = payload.get("lines")
        if not isinstance(lines, list) or len(lines) < 2:
            raise ValueError("propose_manual_voucher 需要至少一借一贷两行分录 lines")
        if not str(payload.get("title") or "").strip():
            raise ValueError("propose_manual_voucher 需要摘要 title")
    if action_type == "propose_match" and not (payload.get("statementId") and payload.get("entryIds")):
        raise ValueError("propose_match 需要 statementId 与 entryIds")
    if action_type == "propose_accrual" and payload.get("kind") not in (
        "depreciation",
        "amortization",
        "salary",
        "asset_closure",
    ):
        raise ValueError("propose_accrual.kind 必须是 depreciation、amortization 或 salary")
    if action_type == "propose_company_setup" and not str(payload.get("name") or "").strip():
        raise ValueError("propose_company_setup 需要公司名称 name")
    evidence = dict(evidence or {})
    closing_binding = evidence.get("closingBinding")
    if closing_binding:
        from services.closing_workflow_service import action_payload_hash

        binding_for_hash = {
            key: closing_binding.get(key)
            for key in ("month", "findingId", "baseSnapshotHash", "periodVersion")
        }
        evidence["requestHash"] = action_payload_hash(
            action_type,
            {"payload": payload, "closingBinding": binding_for_hash},
        )
        evidence["actionVersion"] = int(evidence.get("actionVersion") or 1)
    async with session_scope() as session:
        if closing_binding:
            pending_rows = (
                await session.execute(
                    select(AgentAction)
                    .where(
                        AgentAction.company_id == company_id,
                        AgentAction.action_type == action_type,
                        AgentAction.status == "pending",
                    )
                    .order_by(AgentAction.created_at.desc())
                )
            ).scalars().all()
            for pending in pending_rows:
                pending_evidence = pending.evidence or {}
                if pending_evidence.get("requestHash") == evidence["requestHash"]:
                    logger.info(
                        "closing_action_deduplicated company_id=%s action_id=%s "
                        "action_type=%s surface=%s",
                        company_id,
                        pending.id,
                        action_type,
                        closing_binding.get("surface") or "unknown",
                    )
                    return serialize_action(pending)
        row = AgentAction(
            id=new_id(),
            company_id=company_id,
            user_id=user_id,
            conversation_id=conversation_id,
            action_type=action_type,
            title=(title or "")[:255],
            payload=payload,
            evidence=evidence,
            status="pending",
        )
        session.add(row)
        await session.flush()
        if closing_binding:
            logger.info(
                "closing_action_created company_id=%s action_id=%s action_type=%s "
                "surface=%s month=%s snapshot_hash=%s",
                company_id,
                row.id,
                action_type,
                closing_binding.get("surface") or "unknown",
                closing_binding.get("month"),
                closing_binding.get("baseSnapshotHash"),
            )
        return serialize_action(row)


async def list_actions(
    company_id: str, status: Optional[str] = None, limit: int = 50
) -> list[Dict[str, Any]]:
    async with session_scope() as session:
        stmt = select(AgentAction).where(AgentAction.company_id == company_id)
        if status:
            stmt = stmt.where(AgentAction.status == status)
        stmt = stmt.order_by(AgentAction.created_at.desc()).limit(limit)
        rows = (await session.execute(stmt)).scalars().all()
        return [serialize_action(r) for r in rows]


async def _expire_stale(row: AgentAction) -> bool:
    if row.status == "pending" and row.created_at:
        created = row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=timezone.utc)
        if datetime.now(timezone.utc) - created > timedelta(hours=ACTION_EXPIRE_HOURS):
            row.status = "expired"
            row.resolved_at = _now()
            return True
    return False


async def get_action(action_id: str, *, company_id: str) -> Dict[str, Any]:
    async with session_scope() as session:
        row = (
            await session.execute(
                select(AgentAction).where(
                    AgentAction.id == action_id, AgentAction.company_id == company_id
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="动作不存在")
        await _expire_stale(row)
        return serialize_action(row)


async def approve_action(
    action_id: str,
    *,
    user_id: str,
    company_id: str,
    exclude_indexes: Optional[List[int]] = None,
    edits: Optional[Dict[str, Dict[str, Any]]] = None,
    allow_backfill: bool = False,
    backfill_reason: Optional[str] = None,
    step_up_token: Optional[str] = None,
) -> Dict[str, Any]:
    """人工确认动作。

    - exclude_indexes：批量清单中用户取消勾选的行（不入账，记录为 excluded）；
    - edits：用户在卡片上修正的字段（按行索引），修正后的分类会作为更高权重
      的信号写回公司画像（agent 越用越准的来源）。
    - allow_backfill / backfill_reason：单据所属期间已关账时，用户在前端确认
      「补记到哪个期间」后才会带上；不带则维持 PERIOD_CLOSED，绝不静默换期。
    """
    exclude_set = {int(i) for i in (exclude_indexes or [])}
    edit_map = {int(k): dict(v) for k, v in (edits or {}).items()}
    profile_updates: List[Dict[str, str]] = []
    stale_error: AccountingError | None = None
    stale_action_snapshot: Dict[str, Any] | None = None
    result: Dict[str, Any] = {}
    archive_plan: Optional[Dict[str, Any]] = None
    bundle_indexed_results: Dict[int, Dict[str, Any]] = {}
    bundle_deferred_payroll: List[tuple[int, Dict[str, Any]]] = []
    bundle_total_count = 0
    action_snapshot: Dict[str, Any] = {}

    # 先在独立的短事务里校验角色/确保租户存在，提交释放 SQLite 写锁；
    # 否则后续 propose_company_setup 调用 create_company()（独立 aiosqlite 连接）会自死锁。
    async with session_scope() as perm_session:
        pre_row = (
            await perm_session.execute(
                select(AgentAction).where(
                    AgentAction.id == action_id, AgentAction.company_id == company_id
                )
            )
        ).scalar_one_or_none()
        if pre_row is not None and pre_row.status == "pending":
            from services.accounting_core_service import POSTING_ROLES, WRITE_ROLES, require_role

            needed_roles = (
                POSTING_ROLES
                if pre_row.action_type in ("propose_match", "propose_accrual", "propose_closing_bundle")
                else WRITE_ROLES
            )
            await require_role(perm_session, company_id, user_id, needed_roles)

    async with session_scope() as session:
        row = (
            await session.execute(
                select(AgentAction).where(
                    AgentAction.id == action_id, AgentAction.company_id == company_id
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="动作不存在")
        if await _expire_stale(row):
            raise HTTPException(status_code=409, detail="动作已过期，请让 AI 重新发起")
        if row.status != "pending":
            if row.status == "approved":
                return {
                    "id": action_id,
                    "status": "approved",
                    "result": row.result or {},
                }
            raise HTTPException(status_code=409, detail=f"动作已处理（{row.status}）")

        evidence = row.evidence or {}
        if _is_closing_repair(row.action_type, evidence):
            from services.closing_workflow_service import validate_closing_action_binding
            from services.accounting_core_service import get_or_create_period

            try:
                binding = evidence.get("closingBinding") or {}
                month = str(binding.get("month") or (row.payload or {}).get("month") or "")
                if month:
                    # Hold the same period lock across validation and execution.
                    # A prepared action cannot race a concurrent bookkeeping write.
                    await get_or_create_period(session, company_id, month, lock=True)
                await validate_closing_action_binding(
                    session,
                    company_id,
                    row.action_type,
                    row.payload or {},
                    binding,
                    user_id=user_id,
                )
            except AccountingError as exc:
                if exc.code != CLOSING_SNAPSHOT_STALE:
                    raise
                stale_error = exc
                stale_action_snapshot = {
                    "action_type": row.action_type,
                    "title": row.title,
                    "payload": row.payload,
                    "evidence": evidence,
                    "code": exc.code,
                    "context": exc.context,
                }
                row.status = "expired"
                row.resolved_at = _now()
                row.result = {
                    "code": exc.code,
                    "message": exc.message,
                    "latestSnapshot": (exc.context or {}).get("latestSnapshot"),
                }

        if stale_error is not None:
            pass
        elif row.action_type in ("propose_match", "propose_accrual") and edit_map:
            raise HTTPException(
                status_code=422,
                detail="结账修复动作只能按系统快照执行，不能修改金额、日期或科目字段",
            )
        elif row.action_type == "propose_closing_bundle" and edit_map:
            raise HTTPException(
                status_code=422,
                detail="结账修复包不支持直接修改金额、日期或分录，请取消勾选对应行或让 AI 重新起草",
            )
        elif row.action_type == "propose_closing_bundle":
            bundle_items = _batch_items(row.payload or {})
            bundle_total_count = len(bundle_items)
            bundle_indexed_results, bundle_deferred_payroll = await _approve_closing_bundle_phase1(
                session,
                row,
                bundle_items,
                user_id=user_id,
                company_id=company_id,
                exclude_set=exclude_set,
                allow_backfill=allow_backfill,
                backfill_reason=backfill_reason,
            )
            result = _build_closing_bundle_result(bundle_indexed_results, bundle_total_count)
        elif row.action_type == "propose_manual_voucher" and edit_map:
            raise HTTPException(
                status_code=422,
                detail="调账凭证确认卡不支持直接改行；如需调整请放弃后重新起草或在「记账凭证 → 科目重分类」录入",
            )
        elif row.action_type == "propose_manual_voucher":
            from services.manual_voucher_service import create_manual_voucher

            payload = row.payload or {}
            entry = await create_manual_voucher(
                session,
                title=str(payload.get("title") or row.title or "").strip(),
                occur_date=str(payload.get("occurDate") or "").strip() or None,
                reason=str(payload.get("reason") or (row.evidence or {}).get("note") or "").strip(),
                lines=payload.get("lines") or [],
                company_id=company_id,
                user_id=user_id,
                request_id=f"agent-action-{row.id}",
                confirm=True,
                allow_backfill=allow_backfill,
                backfill_reason=backfill_reason,
                source="agent_manual_adjustment",
            )
            result = {
                "entryId": entry.id,
                "voucherStatus": entry.status,
                "voucherRef": entry.voucher_no,
                "title": entry.summary,
                "amount": str(payload.get("amount") or ""),
                "occurDate": entry.occurred_on.isoformat(),
                "lines": list(payload.get("lines") or []),
            }
        elif row.action_type in ("propose_voucher", "propose_vouchers"):
            result = await _approve_voucher_items(
                session,
                row,
                _batch_items(row.payload),
                user_id=user_id,
                company_id=company_id,
                exclude_set=exclude_set,
                edit_map=edit_map,
                on_profile_update=profile_updates.append,
                allow_backfill=allow_backfill,
                backfill_reason=backfill_reason,
            )
        elif row.action_type == "propose_match":
            from services.bank_service import apply_statement_match

            payload = row.payload or {}
            try:
                match_result = await apply_statement_match(
                    company_id,
                    user_id,
                    str(payload.get("statementId")),
                    list(payload.get("entryIds") or []),
                    session=session,
                    request_id=f"agent-action-{row.id}",
                )
                result = {"match": match_result}
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        elif row.action_type == "propose_accrual":
            payload = row.payload or {}
            kind = str(payload.get("kind"))
            month = str(payload.get("month") or "")
            if not month:
                raise HTTPException(status_code=422, detail="缺少计提月份")
            if kind == "asset_closure":
                from services.asset_closure_service import execute_asset_closure

                result = {
                    "assetClosure": await execute_asset_closure(
                        session,
                        payload,
                        company_id=company_id,
                        user_id=user_id,
                        request_id=f"agent-action-{row.id}",
                    )
                }
            elif kind == "amortization":
                from services.amortization_engine import run_amortization

                summary = await run_amortization(
                    session,
                    month,
                    company_id=company_id,
                    user_id=user_id,
                    request_id=f"agent-action-{row.id}",
                )
                from services.accounting_core_service import _json_safe

                result = {"accrual": {"kind": kind, "month": month, "summary": _json_safe(summary)}}
            else:
                if kind == "depreciation":
                    from services.depreciation_engine import run_depreciation

                    summary = await run_depreciation(
                        session,
                        month,
                        company_id=company_id,
                        user_id=user_id,
                        request_id=f"agent-action-{row.id}",
                    )
                else:
                    from services.salary_service import accrue_salary_sheet

                    summary = await accrue_salary_sheet(company_id, user_id, month)
                from services.accounting_core_service import _json_safe

                result = {"accrual": {"kind": kind, "month": month, "summary": _json_safe(summary)}}
        elif row.action_type == "propose_company_setup":
            from services.account_service import (
                create_company,
                get_company,
                set_user_current_company,
                update_company,
            )
            from services.accounting_core_service import ensure_tenant
            from services.token_service import create_access_token

            merged = {**(row.payload or {}), **dict(edit_map.get(0) or {})}
            name = str(merged.get("name") or "").strip()
            if not name:
                raise HTTPException(status_code=422, detail="请填写公司名称")
            tax_id = str(merged.get("taxId") or "").strip().upper()
            # 与「新增主体」表单同口径：税号是申报与报表报送的必填项，建账时就要填全。
            if not tax_id:
                raise HTTPException(status_code=422, detail="请填写统一社会信用代码（纳税人识别号）")
            if not _TAX_ID_RE.fullmatch(tax_id):
                raise HTTPException(
                    status_code=422,
                    detail="统一社会信用代码格式不正确（15/17/18/20 位字母数字）",
                )
            onboarding_type = str(merged.get("onboardingType") or "new").strip()
            if onboarding_type not in ("new", "migration"):
                onboarding_type = "new"
            tax_collection_method = str(merged.get("taxCollectionMethod") or "").strip()
            company_fields = {
                "type": str(merged.get("type") or "有限责任公司").strip(),
                "taxpayerType": str(merged.get("taxpayerType") or "小规模纳税人").strip(),
                "startDate": str(merged.get("startDate") or "").strip(),
                "incorporationDate": str(merged.get("incorporationDate") or "").strip(),
                "taxId": tax_id,
                "industry": str(merged.get("industry") or "").strip(),
                "vatFilingCycle": str(merged.get("vatFilingCycle") or "quarter").strip(),
                "onboardingType": onboarding_type,
                **(
                    {"taxCollectionMethod": tax_collection_method}
                    if tax_collection_method in ("audit", "approved")
                    else {}
                ),
            }
            current_co = await get_company(company_id) or {}
            if current_co.get("isDemo"):
                created_co = await create_company(user_id, name, company_fields)
                new_cid = created_co["company_id"]
                await set_user_current_company(user_id, new_cid)
                await ensure_tenant(session, new_cid, user_id)
                # 同一会话中若已起草期初余额等后续待确认动作，一并迁移到新正式账套
                await session.execute(
                    AgentAction.__table__.update()
                    .where(
                        AgentAction.user_id == user_id,
                        AgentAction.company_id == company_id,
                        AgentAction.status == "pending",
                        AgentAction.id != row.id,
                    )
                    .values(company_id=new_cid)
                )
                token = create_access_token({"sub": user_id, "company_id": new_cid})
                result = {
                    "company": created_co,
                    "companyId": new_cid,
                    "accessToken": token,
                    "switchedFromDemo": True,
                    "onboardingType": onboarding_type,
                }
            else:
                try:
                    updated_co = await update_company(
                        user_id, company_id, {"name": name, **company_fields}
                    )
                except ValueError as exc:
                    raise HTTPException(status_code=422, detail=str(exc)) from exc
                await ensure_tenant(session, company_id, user_id)
                result = {
                    "company": updated_co,
                    "companyId": company_id,
                    "switchedFromDemo": False,
                    "onboardingType": onboarding_type,
                }
            row.payload = {**merged, "name": name, **company_fields}
        else:  # pragma: no cover — create_action 已限制类型
            raise HTTPException(status_code=422, detail=f"不支持的动作类型：{row.action_type}")

        if stale_error is None and row.action_type in ("propose_voucher", "propose_vouchers"):
            archive_plan = _plan_source_image_archive(row, result)

        if stale_error is None:
            row.status = "approved"
            row.resolved_at = _now()
            row.resolved_by = user_id
            row.result = result
            action_snapshot = {
                "action_type": row.action_type,
                "title": row.title,
                "payload": row.payload,
                "evidence": row.evidence,
                "exclude_indexes": sorted(exclude_set),
                "edits": {str(k): v for k, v in edit_map.items()},
            }

    # 事务已提交，现在安全地回写公司画像（agent 越用越准的来源；失败不阻塞确认结果）
    if stale_error is not None:
        await log_action(
            company_id,
            user_id,
            "agent_action_expire_stale",
            "agent_action",
            action_id,
            stale_action_snapshot,
        )
        raise stale_error

    if bundle_deferred_payroll:
        # Phase 1 事务已提交并释放 SQLite 写锁；现在顺序执行依赖独立 get_conn() 的工资操作。
        await _execute_closing_bundle_phase2_payroll(
            action_id=action_id,
            company_id=company_id,
            user_id=user_id,
            deferred_ops=bundle_deferred_payroll,
            indexed_results=bundle_indexed_results,
            allow_backfill=allow_backfill,
        )
        result = _build_closing_bundle_result(bundle_indexed_results, bundle_total_count)
        async with session_scope() as finalize_session:
            action_row = (
                await finalize_session.execute(
                    select(AgentAction).where(
                        AgentAction.id == action_id, AgentAction.company_id == company_id
                    )
                )
            ).scalar_one_or_none()
            if action_row is not None:
                action_row.result = result
        action_snapshot["result"] = result

    for update in profile_updates:
        try:
            from agent.memory import record_category_correction

            await record_category_correction(
                company_id, update["merchant"], update["proposed"], update["final"]
            )
        except Exception:
            logger.exception("profile write-back failed for %s", update["merchant"])

    if archive_plan is not None:
        await _archive_source_images(
            archive_plan,
            company_id=company_id,
            user_id=user_id,
            action_id=action_id,
            result=result,
        )

    await log_action(
        company_id, user_id, "agent_action_approve", "agent_action", action_id, action_snapshot
    )
    return {"id": action_id, "status": "approved", "result": result}


async def reject_action(
    action_id: str, *, user_id: str, company_id: str, reason: Optional[str] = None
) -> Dict[str, Any]:
    async with session_scope() as session:
        row = (
            await session.execute(
                select(AgentAction).where(
                    AgentAction.id == action_id, AgentAction.company_id == company_id
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="动作不存在")
        if row.status != "pending":
            raise HTTPException(status_code=409, detail=f"动作已处理（{row.status}）")

        from services.accounting_core_service import POSTING_ROLES, WRITE_ROLES, require_role

        needed_roles = (
            POSTING_ROLES
            if row.action_type in ("propose_match", "propose_accrual", "propose_closing_bundle")
            else WRITE_ROLES
        )
        await require_role(session, company_id, user_id, needed_roles)
        row.status = "rejected"
        row.resolved_at = _now()
        row.resolved_by = user_id
        row.result = {"reason": reason or ""}
        action_snapshot = {"action_type": row.action_type, "title": row.title, "reason": reason or ""}

    await log_action(
        company_id, user_id, "agent_action_reject", "agent_action", action_id, action_snapshot
    )
    return {"id": action_id, "status": "rejected"}


async def _approve_voucher_items(
    session,
    row: AgentAction,
    items: List[Dict[str, Any]],
    *,
    user_id: str,
    company_id: str,
    exclude_set: set,
    edit_map: Dict[int, Dict[str, Any]],
    on_profile_update,
    allow_backfill: bool = False,
    backfill_reason: Optional[str] = None,
) -> Dict[str, Any]:
    """凭证类动作（单笔/批量）的逐行确定性入账；返回 result.items。"""
    booked_results: List[Dict[str, Any]] = []
    for index, raw in enumerate(items):
        statement_id = str(raw.get("statementId") or "").strip()
        if not statement_id:
            continue
        invalid_edit_keys = sorted(
            set(edit_map.get(index) or {})
            - {"category", "partner_id", "department_id", "project_id", "employee_id"}
        )
        if invalid_edit_keys:
            raise HTTPException(
                status_code=422,
                detail=(
                    "银行流水凭证只能修改分类或辅助核算，金额、日期、摘要、方向和对方面由"
                    f"原始流水决定；不允许修改：{', '.join(invalid_edit_keys)}"
                ),
            )

    statement_category_directions: Optional[Dict[str, str]] = None
    if any(
        isinstance(raw, dict)
        and raw.get("sourceType") == "bank_statement"
        and str(raw.get("statementId") or "").strip()
        for raw in items
    ):
        from services.category_service import list_categories

        statement_category_directions = {
            str(row.get("name") or ""): str(row.get("direction") or "")
            for row in await list_categories(company_id)
        }

    for index, raw in enumerate(items):
        if index in exclude_set:
            booked_results.append({"index": index, "status": "excluded"})
            continue
        edited = dict(edit_map.get(index) or {})
        statement_id = str(raw.get("statementId") or "").strip()
        try:
            async with session.begin_nested():
                if raw.get("sourceType") == "bank_statement" and not statement_id:
                    raise HTTPException(status_code=422, detail="银行流水凭证缺少 statementId")
                merged = {**raw, **{k: v for k, v in edited.items() if v not in (None, "")}}
                if statement_id and statement_category_directions is not None:
                    final_category = str(merged.get("category") or "").strip()
                    category_direction = statement_category_directions.get(final_category)
                    expected_direction = str(raw.get("direction") or "").strip()
                    if category_direction is None:
                        raise HTTPException(
                            status_code=422,
                            detail=f"分类 {final_category!r} 不在当前账套的有效分类中",
                        )
                    if category_direction != expected_direction:
                        raise HTTPException(
                            status_code=422,
                            detail=(
                                f"分类 {final_category!r} 的收支方向与银行流水不一致；"
                                "请选择同一方向的有效分类"
                            ),
                        )
                booking = await _book_voucher_payload(
                    session,
                    merged,
                    user_id=user_id,
                    company_id=company_id,
                    request_id=f"agent-action-{row.id}-{index}",
                    allow_backfill=allow_backfill,
                    backfill_reason=backfill_reason,
                )
                if statement_id:
                    # 凭证与流水匹配必须同生共死：匹配失败时 savepoint 会回滚，
                    # 不会留下已过账但流水仍未匹配的半成品。
                    from services.bank_settlement_service import confirm_statement_match

                    bank_match = await confirm_statement_match(
                        session,
                        company_id=company_id,
                        user_id=user_id,
                        statement_id=statement_id,
                        entry_ids=[str(booking["entryId"])],
                        request_id=f"agent-action-{row.id}-{index}-bank-match",
                        allow_backfill=allow_backfill,
                        backfill_reason=backfill_reason,
                    )
                    booking["bankMatch"] = bank_match
                booking.update({"index": index, "status": "booked"})
                if raw.get("sourceImageIndex") is not None:
                    booking["sourceImageIndex"] = raw.get("sourceImageIndex")
            booked_results.append(booking)
            # 画像回写延迟到事务提交之后（见 approve_action 末尾），避免事务内嵌套写库
            merchant = str(merged.get("merchant") or merged.get("title") or "").strip()
            final_category = str(merged.get("category") or "").strip()
            proposed_category = str(raw.get("category") or "").strip()
            if merchant and final_category:
                on_profile_update(
                    {"merchant": merchant, "proposed": proposed_category, "final": final_category}
                )
        except HTTPException as exc:
            booked_results.append({"index": index, "status": "failed", "error": exc.detail})
        except AccountingError as exc:
            # 带上错误码与上下文：前端据此提示「该期间已关账，是否补记到 X 月」
            booked_results.append({
                "index": index,
                "status": "failed",
                "error": exc.message,
                "code": exc.code,
                "context": exc.context,
            })
        except Exception as exc:  # 单行失败不拖垮整批
            logger.exception("batch item %s booking failed", index)
            booked_results.append({"index": index, "status": "failed", "error": str(exc)})
    return {"items": booked_results}


def _plan_source_image_archive(row: AgentAction, result: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """把动作 evidence 里的来源图片与已入账条目配对，供事务提交后归档。

    单笔记账用 evidence.sourceImageIndex；批量记账按行读 sourceImageIndex。
    没有图片或没有成功入账的行时返回 None。
    """
    evidence = row.evidence or {}
    source_images = [str(item) for item in (evidence.get("sourceImages") or []) if item]
    if not source_images:
        return None
    default_index = evidence.get("sourceImageIndex")
    candidates: List[Dict[str, Any]] = []
    for item in result.get("items") or []:
        if item.get("status") != "booked" or not item.get("entryId"):
            continue
        index = item.get("sourceImageIndex")
        if index is None:
            index = default_index
        if index is None and len(source_images) == 1:
            index = 0
        candidates.append({"entryId": str(item["entryId"]), "sourceImageIndex": index})
    if not candidates:
        return None
    return {"sourceImages": source_images, "items": candidates}


async def _archive_source_images(
    plan: Dict[str, Any],
    *,
    company_id: str,
    user_id: str,
    action_id: str,
    result: Dict[str, Any],
) -> None:
    """审批通过后把来源图片复制进凭证附件；失败只提示，不回滚已入账凭证。"""
    from services.attachment_storage_service import upload_voucher_attachments
    from services.copilot_attachment_service import CopilotImageError, load_copilot_images

    source_images = plan.get("sourceImages") or []
    try:
        images = await load_copilot_images(company_id, source_images)
    except CopilotImageError as exc:
        logger.warning("source images unavailable action=%s: %s", action_id, exc)
        result.setdefault("imageArchiveWarnings", []).append(exc.message)
        return
    except Exception:  # noqa: BLE001 - 凭证已提交，读取图片失败不能反向报错
        logger.exception("source images load failed action=%s", action_id)
        result.setdefault("imageArchiveWarnings", []).append("来源图片读取失败，请稍后手动上传原件")
        return
    if not images:
        return
    by_id = {image["id"]: image for image in images}
    archived: List[Dict[str, Any]] = []
    for item in plan.get("items") or []:
        index = item.get("sourceImageIndex")
        try:
            index = int(index) if index is not None else None
        except (TypeError, ValueError):
            index = None
        if index is None or index < 0 or index >= len(source_images):
            continue
        image = by_id.get(source_images[index])
        if image is None:
            continue
        file_name = os.path.splitext(os.path.basename(image.get("name") or "image"))[0] or "image"
        try:
            outcomes = await upload_voucher_attachments(
                company_id,
                user_id,
                item["entryId"],
                "other",
                [{"file_name": f"{file_name}.jpg", "payload": image["data"]}],
            )
            archived.append(
                {
                    "entryId": item["entryId"],
                    "imageId": source_images[index],
                    "outcome": (outcomes[0] or {}).get("outcome") if outcomes else "",
                }
            )
        except Exception:  # noqa: BLE001 - 归档失败不能回滚已确认的账
            logger.exception("archive copilot image failed action=%s entry=%s", action_id, item["entryId"])
            result.setdefault("imageArchiveWarnings", []).append("来源图片归档失败，请稍后手动上传原件")
    if archived:
        try:
            await log_action(
                company_id,
                user_id,
                "agent_action_archive_source_images",
                "agent_action",
                action_id,
                {"archived": archived},
            )
        except Exception:  # pragma: no cover - 审计失败不影响主流程
            logger.exception("log source image archive failed action=%s", action_id)


async def _book_voucher_payload(
    session,
    raw: Dict[str, Any],
    *,
    user_id: str,
    company_id: str,
    request_id: str,
    allow_backfill: bool = False,
    backfill_reason: Optional[str] = None,
) -> Dict[str, Any]:
    """确定性管线入账：与 POST /api/record/confirm 完全同构。"""
    from services.accounting_core_service import create_entry, ensure_tenant
    from db.models import new_id

    payload = {k: raw[k] for k in _VOUCHER_PAYLOAD_KEYS if raw.get(k) not in (None, "")}
    direction = payload.get("direction") or ""
    if direction not in ("income", "expense", "owner_transfer"):
        raise HTTPException(status_code=422, detail="草稿缺少有效的收支方向")
    category = payload.get("category") or "其他支出"
    # 用户在确认卡里改过的付款方也走这里归一，保证落库的 payer 是标准三值
    payer = normalize_payer(payload.get("payer"))

    vat = compute_vat(payload.get("amount"), category, direction)
    if direction == "income" and is_vat_sales_entry(category):
        try:
            vat_config = await get_vat_config_from_session(session, company_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        net_amount, tax_amount = split_income_vat(payload.get("amount"), vat_config.rate)
        vat = {
            "vatRate": vat_config.rate,
            "vatAmount": tax_amount,
            "amountExcludingTax": net_amount,
            "vatExempt": False,
        }
        voucher = get_voucher_hint(direction, category, payload.get("amount"), payer=payer, vat_rate=vat_config.rate)
    else:
        voucher = get_voucher_hint(direction, category, payload.get("amount"), payer=payer)
    from services.auxiliary_service import attach_auxiliary_to_voucher

    auxiliary_ids = {
        "partner_id": raw.get("partner_id") or raw.get("partnerId"),
        "department_id": raw.get("department_id") or raw.get("departmentId"),
        "project_id": raw.get("project_id") or raw.get("projectId"),
        "employee_id": raw.get("employee_id") or raw.get("employeeId"),
    }
    voucher = attach_auxiliary_to_voucher(voucher, auxiliary_ids)

    payload.update(
        {
            "id": new_id(),
            "payer": payer,
            "vatRate": vat.get("vatRate"),
            "vatAmount": vat.get("vatAmount"),
            "vatSeparated": bool(direction == "income" and is_vat_sales_entry(category)),
            "amountExcludingTax": vat.get("amountExcludingTax"),
            "taxDeductible": is_tax_deductible(
                category,
                direction,
                billing_status=payload.get("billingStatus"),
                has_invoice_number=bool(str(payload.get("invoiceNumber") or "").strip()),
            ),
            "riskTags": get_risk_tags(category, direction),
            "voucherLines": voucher,
            "source": "agent",
        }
    )
    if allow_backfill:
        payload["allowBackfill"] = True
        payload["backfillReason"] = backfill_reason or ""

    await ensure_tenant(session, company_id, user_id)
    entry = await create_entry(
        session,
        payload,
        company_id=company_id,
        user_id=user_id,
        request_id=request_id,
        confirm=True,
    )
    return {
        "entryId": entry.id,
        "voucherStatus": entry.status,
        "voucherRef": entry.voucher_no,
        "category": payload.get("category"),
        "title": payload.get("title"),
    }


def _bundle_error_item(index: int, item: Dict[str, Any], exc: Exception) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "index": index,
        "op": item.get("op"),
        "statementId": item.get("statementId"),
        "status": "failed",
    }
    if isinstance(exc, HTTPException):
        out["error"] = exc.detail
    elif isinstance(exc, AccountingError):
        out["error"] = exc.message
        out["code"] = exc.code
        out["context"] = exc.context
    else:
        out["error"] = str(exc)
    return out


def _build_closing_bundle_result(
    indexed_results: Dict[int, Dict[str, Any]],
    total_count: int,
) -> Dict[str, Any]:
    ordered = [indexed_results[i] for i in range(total_count) if i in indexed_results]
    return {
        "items": ordered,
        "appliedCount": sum(1 for item in ordered if item.get("status") == "applied"),
        "excludedCount": sum(1 for item in ordered if item.get("status") == "excluded"),
        "failedCount": sum(1 for item in ordered if item.get("status") == "failed"),
    }


async def _approve_closing_bundle_phase1(
    session,
    row: AgentAction,
    items: List[Dict[str, Any]],
    *,
    user_id: str,
    company_id: str,
    exclude_set: set,
    allow_backfill: bool = False,
    backfill_reason: Optional[str] = None,
) -> tuple[Dict[int, Dict[str, Any]], List[tuple[int, Dict[str, Any]]]]:
    """阶段一（持账期写锁事务内）：执行 match_statement 与 classify_statement_with_partner。"""
    from services.accounting_core_service import create_entry, ensure_tenant
    from services.bank_settlement_service import confirm_statement_match

    indexed_results: Dict[int, Dict[str, Any]] = {}
    deferred_payroll: List[tuple[int, Dict[str, Any]]] = []

    for index, item in enumerate(items):
        op = str(item.get("op") or "")
        sid = str(item.get("statementId") or "")
        if index in exclude_set:
            indexed_results[index] = {
                "index": index,
                "op": op,
                "statementId": sid,
                "status": "excluded",
            }
            continue

        if op in ("payroll_supplement_and_pay", "payroll_settle_record"):
            deferred_payroll.append((index, item))
            indexed_results[index] = {
                "index": index,
                "op": op,
                "statementId": sid,
                "status": "pending_payroll",
            }
            continue

        try:
            async with session.begin_nested():
                if op == "match_statement":
                    match_res = await confirm_statement_match(
                        session,
                        company_id=company_id,
                        user_id=user_id,
                        statement_id=sid,
                        entry_ids=list(item.get("entryIds") or []),
                        request_id=f"agent-action-{row.id}-{index}",
                        allow_backfill=allow_backfill,
                        backfill_reason=backfill_reason,
                    )
                    indexed_results[index] = {
                        "index": index,
                        "op": op,
                        "statementId": sid,
                        "status": "applied",
                        "match": match_res,
                    }
                elif op == "classify_statement_with_partner":
                    direction = str(item.get("direction") or "")
                    if direction not in ("income", "expense", "owner_transfer"):
                        raise HTTPException(status_code=422, detail=f"无效的收支方向：{direction!r}")
                    category = str(item.get("category") or "").strip()
                    amount_val = item.get("amount")
                    vat = compute_vat(amount_val, category, direction)
                    if direction == "income" and is_vat_sales_entry(category):
                        try:
                            vat_config = await get_vat_config_from_session(session, company_id)
                        except ValueError as exc:
                            raise HTTPException(status_code=422, detail=str(exc)) from exc
                        net_amount, tax_amount = split_income_vat(amount_val, vat_config.rate)
                        vat = {
                            "vatRate": vat_config.rate,
                            "vatAmount": tax_amount,
                            "amountExcludingTax": net_amount,
                            "vatExempt": False,
                        }
                    voucher_payload: Dict[str, Any] = {
                        "id": new_id(),
                        "direction": direction,
                        "amount": amount_val,
                        "title": str(item.get("title") or ""),
                        "category": category,
                        "payer": "company_account",
                        "occurDate": str(item.get("date") or ""),
                        "paymentDate": str(item.get("date") or ""),
                        "source": "bank_import",
                        "sourceType": "bank_statement",
                        "linkedStatementId": sid,
                        "billingStatus": "reconciled",
                        "vatRate": vat.get("vatRate"),
                        "vatAmount": vat.get("vatAmount"),
                        "vatSeparated": bool(direction == "income" and is_vat_sales_entry(category)),
                        "amountExcludingTax": vat.get("amountExcludingTax"),
                        "taxDeductible": is_tax_deductible(
                            category, direction, billing_status="reconciled", has_invoice_number=False
                        ),
                        "riskTags": get_risk_tags(category, direction),
                    }
                    if item.get("accountCode"):
                        voucher_payload["accountCode"] = str(item["accountCode"])
                    if item.get("counterparty"):
                        voucher_payload["counterparty"] = str(item["counterparty"])
                    if item.get("bankAccountId"):
                        voucher_payload["bankAccountId"] = str(item["bankAccountId"])
                    effective_pid = item.get("partnerId") or item.get("offsetPartnerId")
                    if effective_pid:
                        voucher_payload["partnerId"] = str(effective_pid)
                    if item.get("offsetPartnerId"):
                        voucher_payload["offsetPartnerId"] = str(item["offsetPartnerId"])
                    if allow_backfill:
                        voucher_payload["allowBackfill"] = True
                        voucher_payload["backfillReason"] = backfill_reason or ""

                    await ensure_tenant(session, company_id, user_id)
                    entry = await create_entry(
                        session,
                        voucher_payload,
                        company_id=company_id,
                        user_id=user_id,
                        request_id=f"agent-action-{row.id}-{index}",
                        confirm=True,
                    )
                    bank_match = await confirm_statement_match(
                        session,
                        company_id=company_id,
                        user_id=user_id,
                        statement_id=sid,
                        entry_ids=[entry.id],
                        request_id=f"agent-action-{row.id}-{index}-bank-match",
                        allow_backfill=allow_backfill,
                        backfill_reason=backfill_reason,
                    )
                    indexed_results[index] = {
                        "index": index,
                        "op": op,
                        "statementId": sid,
                        "status": "applied",
                        "entryId": entry.id,
                        "voucherStatus": entry.status,
                        "voucherRef": entry.voucher_no,
                        "category": category,
                        "bankMatch": bank_match,
                    }
                else:
                    raise HTTPException(status_code=422, detail=f"不支持的修复包操作类型：{op!r}")
        except (HTTPException, AccountingError, Exception) as exc:
            if not isinstance(exc, (HTTPException, AccountingError)):
                logger.exception("closing bundle phase1 item %s (%s) failed", index, op)
            indexed_results[index] = _bundle_error_item(index, item, exc)

    return indexed_results, deferred_payroll


async def _execute_closing_bundle_phase2_payroll(
    *,
    action_id: str,
    company_id: str,
    user_id: str,
    deferred_ops: List[tuple[int, Dict[str, Any]]],
    indexed_results: Dict[int, Dict[str, Any]],
    allow_backfill: bool = False,
) -> None:
    """阶段二（写锁释放后）：顺序执行依赖独立 get_conn() 的工资补提/核销操作。"""
    import services.salary_service as salary_service

    for index, item in deferred_ops:
        op = str(item.get("op") or "")
        sid = str(item.get("statementId") or "")
        try:
            if op == "payroll_supplement_and_pay":
                res = await salary_service.supplement_salary_from_statement(
                    company_id,
                    user_id,
                    sid,
                    request_id=f"agent-action-{action_id}-{index}",
                    employee_name=item.get("employeeName"),
                    reason=item.get("reason"),
                    allow_backfill=allow_backfill,
                )
            elif op == "payroll_settle_record":
                stmt_ids = list(item.get("statementIds") or ([sid] if sid else []))
                res = await salary_service.apply_salary_payment_from_statement(
                    company_id,
                    user_id,
                    str(item.get("salaryMonth") or ""),
                    sid,
                    request_id=f"agent-action-{action_id}-{index}",
                    record_id=str(item.get("recordId") or ""),
                    statement_ids=stmt_ids,
                )
            else:
                raise ValueError(f"不支持的工资阶段操作：{op!r}")

            if res.get("linked") is False:
                indexed_results[index] = {
                    "index": index,
                    "op": op,
                    "statementId": sid,
                    "status": "failed",
                    "error": str(res.get("linkError") or "工资发放核销流水失败"),
                    "salary": res,
                }
            else:
                indexed_results[index] = {
                    "index": index,
                    "op": op,
                    "statementId": sid,
                    "status": "applied",
                    "salary": res,
                }
        except (HTTPException, AccountingError, Exception) as exc:
            if not isinstance(exc, (HTTPException, AccountingError)):
                logger.exception("closing bundle phase2 item %s (%s) failed", index, op)
            indexed_results[index] = _bundle_error_item(index, item, exc)
