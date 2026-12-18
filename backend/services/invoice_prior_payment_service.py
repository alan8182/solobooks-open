# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""发票「前期已付款入账」：把收票月的发票挂到前期已入账的付款凭证上。

「先付款、后收票」的第三条路（前两条：往来暂付 122199 对冲、预存扣款 1123）。
DeepSeek 等服务商充值即开票，付款流水在付款当月已被系统规则入账（常为费用），
收票月的挂账草稿（借 费用 / 贷 2241）在当月公户永远找不到对应扣款，现有四个
确认选项全部导致重复入账或错误挂账。

本服务提供：
- ``find_prior_payment_candidates``：跨期搜索「金额一致 + 日期 ≤ 发票日 + 公户已付」
  的已入账凭证，按对手方文本相似度分级（强=流水对方含销方名 / 中=摘要相似 / 弱=仅金额）。
- ``link_prior_payment``：确认挂接——发票主数据 ``entry_id`` 重定向到前期凭证
  （复用 ``rebind_invoice_entry`` 审计语义），随后删除收票月挂账草稿，
  收票月不再产生重复费用。已过账凭证不在此列（走冲销/重新选择）。

与匹配基建的分工：流水→凭证方向仍禁止跨期（``CROSS_PERIOD_MATCH`` 语义不变）；
本服务是发票→凭证方向，只动主数据与草稿，不触碰已过账凭证（A1）。
"""
from __future__ import annotations

import json
import re
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import or_, select, text
from sqlalchemy.exc import OperationalError, ProgrammingError

from core.chart_policy import is_person_advance_account
from core.errors import AccountingError
from core.money import ZERO, money, money_text
from db.models import ChartAccount, Invoice, JournalEntry, JournalLine, LegacyEntryProjection, Partner
from services.account_mapper import (
    ADVANCE_OFFSET_ACCOUNT_NAMES,
    ADVANCE_OFFSET_ACCOUNT_PREFIXES,
    PREPAID_OFFSET_ACCOUNT_CODES,
    PREPAID_OFFSET_ACCOUNT_NAMES,
    PREPAID_OFFSET_ACCOUNT_PREFIXES,
)

# 银行存款科目：前期付款凭证的标志是「贷 1002 且金额与票面一致」
BANK_ACCOUNT_CODE = "1002"
# 与 bank_service.RECONCILIATION_AMOUNT_TOLERANCE 同口径（金额比较容差 1 分）
AMOUNT_TOLERANCE = Decimal("0.01")
# 可挂接的前期凭证状态：必须是真实入账的付款；reversed 已冲销不可挂
PAYMENT_LINKABLE_STATUSES = ("draft", "pending_review", "posted")
# 这些来源的凭证是发票本体或发票付款，不是「待挂接的付款」
NON_PAYMENT_SOURCES = {"invoice_import", "invoice_payment"}


def _norm_partner_name(value: Any) -> str:
    return str(value or "").strip().replace("（", "(").replace("）", ")").lower()


def _tolerant_equal(a: Decimal, b: Decimal) -> bool:
    return abs(a - b) <= AMOUNT_TOLERANCE


def _text_overlap_strong(a: str, b: str) -> bool:
    """比 bank_service._has_text_similarity 更严的文本相关性。

    那边的「2 个汉字交集即相关」在报销场景太松：发票摘要与付款摘要都带
    「报销」就能命中，会把不相关的付款推成中置信建议。这里要求
    ≥4 个汉字交集，或清洗后 ≥6 字的整段包含。
    """
    import re

    han_a = set(re.findall(r"[\u4e00-\u9fa5]", a or ""))
    han_b = set(re.findall(r"[\u4e00-\u9fa5]", b or ""))
    if len(han_a & han_b) >= 4:
        return True
    clean_a = re.sub(r"[^\w\u4e00-\u9fa5]", "", a or "")
    clean_b = re.sub(r"[^\w\u4e00-\u9fa5]", "", b or "")
    return len(clean_a) >= 6 and (clean_a in clean_b or clean_b in clean_a)


_COMPANY_LEGAL_SUFFIXES = (
    "有限责任公司",
    "股份有限公司",
    "集团有限公司",
    "有限公司",
    "集团",
)
_COMPANY_INDUSTRY_SUFFIXES = (
    "人工智能基础技术研究",
    "基础技术研究",
    "人工智能",
    "信息技术",
    "网络科技",
    "信息科技",
    "科技",
    "信息",
    "技术",
    "网络",
    "电子",
    "商贸",
    "咨询",
    "服务",
    "研究",
)
_CITY_PREFIXES = (
    "北京", "上海", "杭州", "深圳", "广州", "浙江", "江苏", "广东",
    "成都", "苏州", "南京", "武汉", "西安", "重庆", "天津",
)


def _statement_counterparty(statement_desc: str) -> str:
    match = re.search(r"[(（]对方[:：]\s*([^)）]+)[)）]", statement_desc or "")
    return (match.group(1) if match else "").strip()


def _strip_legal_suffix(name: str) -> str:
    cleaned = re.sub(r"[（(][^）)]*[）)]", "", name or "")
    cleaned = re.sub(r"[^\w\u4e00-\u9fa5]", "", cleaned)
    for suffix in _COMPANY_LEGAL_SUFFIXES:
        if cleaned.endswith(suffix):
            cleaned = cleaned[: -len(suffix)]
            break
    return cleaned


def _partner_core_name(value: Any) -> str:
    return _strip_legal_suffix(str(value or "")).lower()


def _company_core_name(name: str) -> str:
    cleaned = _strip_legal_suffix(name)
    changed = True
    while changed and cleaned:
        changed = False
        for suffix in _COMPANY_INDUSTRY_SUFFIXES:
            if cleaned.endswith(suffix) and len(cleaned) - len(suffix) >= 4:
                cleaned = cleaned[: -len(suffix)]
                changed = True
                break
    for prefix in _CITY_PREFIXES:
        if cleaned.startswith(prefix) and len(cleaned) - len(prefix) >= 4:
            cleaned = cleaned[len(prefix) :]
            break
    return cleaned


def _confidence_for(seller_names: list[str], statement_desc: str, entry_summary: str, meta: dict[str, Any]) -> str:
    """强=流水对方/商户含销方名（含银行截断户名及去后缀核心字号）；中=严格文本相关；弱=仅金额一致。"""
    haystacks = " ".join(
        part
        for part in (
            statement_desc,
            entry_summary,
            str(meta.get("merchant") or ""),
            str(meta.get("counterparty") or ""),
        )
        if part
    )
    cp_base = _strip_legal_suffix(_statement_counterparty(statement_desc))
    for seller in seller_names:
        seller = seller.strip()
        if len(seller) >= 4 and seller in haystacks:
            return "counterparty"
        seller_base = _strip_legal_suffix(seller)
        if len(cp_base) >= 4 and len(seller_base) >= 4 and (cp_base in seller_base or seller_base in cp_base):
            return "counterparty"
        core = _company_core_name(seller)
        if len(core) >= 4 and core in haystacks:
            return "counterparty"
    similarity_target = entry_summary or (seller_names[0] if seller_names else "")
    if statement_desc and similarity_target and _text_overlap_strong(statement_desc, similarity_target):
        return "text"
    return "amount_only"


async def _statement_descriptions_by_entry(session, company_id: str, entry_ids: list[str]) -> dict[str, str]:
    """经 bank_statement_matches 取候选凭证关联的流水描述（含「对方: xxx」原文）。"""
    if not entry_ids:
        return {}
    placeholders = ",".join(f":e{i}" for i in range(len(entry_ids)))
    params: dict[str, Any] = {"cid": company_id}
    for index, entry_id in enumerate(entry_ids):
        params[f"e{index}"] = entry_id
    try:
        async with session.begin_nested():
            rows = (
                await session.execute(
                    text(
                        "SELECT bsm.entry_id AS entry_id, bs.description AS description "
                        "FROM bank_statement_matches bsm "
                        "JOIN bank_statements bs ON bs.id = bsm.statement_id "
                        f"WHERE bsm.company_id = :cid AND bsm.entry_id IN ({placeholders})"
                    ),
                    params,
                )
            ).mappings().all()
    except (OperationalError, ProgrammingError):
        return {}
    return {str(row["entry_id"]): str(row["description"] or "") for row in rows}


async def find_prior_payment_candidates(
    session,
    *,
    company_id: str,
    invoice_entry_id: str,
    limit: int = 5,
    lookback_days: int | None = None,
) -> dict[str, Any]:
    """跨期搜索可挂接的前期付款凭证。

    返回 ``{"candidates": [...]}``；发票凭证不存在/不是发票挂账凭证时返回空列表
    （批量接口对普通凭证静默跳过，不让一张非发票单据拖垮整批）。
    """
    invoice_entry = await session.get(JournalEntry, invoice_entry_id)
    if invoice_entry is None or invoice_entry.company_id != company_id:
        return {"candidates": []}
    meta = dict(invoice_entry.metadata_json or {})
    if str(meta.get("source") or "") != "invoice_import":
        return {"candidates": []}
    invoices = (
        await session.execute(
            select(Invoice).where(
                Invoice.company_id == company_id,
                Invoice.entry_id == invoice_entry_id,
            )
        )
    ).scalars().all()
    if not invoices:
        return {"candidates": []}

    amount = money(meta.get("amount") or ZERO)
    if amount <= ZERO:
        amount = sum((inv.amount_incl_tax for inv in invoices), ZERO)
    if amount <= ZERO:
        return {"candidates": []}
    invoice_date = min((inv.invoice_date for inv in invoices if inv.invoice_date), default=invoice_entry.occurred_on)
    seller_names = [str(inv.seller_name or "") for inv in invoices if str(inv.seller_name or "").strip()]

    conditions = [
        JournalEntry.company_id == company_id,
        JournalEntry.status.in_(PAYMENT_LINKABLE_STATUSES),
        JournalEntry.entry_type == "standard",
        JournalEntry.reversal_of_id.is_(None),
        JournalEntry.id != invoice_entry_id,
        JournalEntry.occurred_on <= invoice_date,
        JournalLine.company_id == company_id,
        JournalLine.account_code == BANK_ACCOUNT_CODE,
        JournalLine.direction == "credit",
        JournalLine.amount >= amount - AMOUNT_TOLERANCE,
        JournalLine.amount <= amount + AMOUNT_TOLERANCE,
    ]
    if lookback_days is not None:
        conditions.append(JournalEntry.occurred_on >= invoice_date - timedelta(days=lookback_days))

    rows = (
        await session.execute(
            select(
                JournalEntry.id,
                JournalEntry.summary,
                JournalEntry.occurred_on,
                JournalEntry.status,
                JournalEntry.metadata_json,
            )
            .join(JournalLine, JournalLine.journal_entry_id == JournalEntry.id)
            .where(*conditions)
            .order_by(JournalEntry.occurred_on.desc())
            .limit(max(limit * 4, 20))
        )
    ).all()

    statement_desc_by_entry = await _statement_descriptions_by_entry(
        session, company_id, [str(row.id) for row in rows]
    )

    candidates: list[dict[str, Any]] = []
    for row in rows:
        row_meta = dict(row.metadata_json or {})
        if row_meta.get("is_archive_only") or row_meta.get("isArchiveOnly"):
            continue  # 仅归档底稿不参与任何配对
        if str(row_meta.get("source") or "") in NON_PAYMENT_SOURCES:
            continue  # 别的发票凭证/发票付款凭证不是「待挂接的付款」
        projection = await session.get(LegacyEntryProjection, row.id)
        projection_payload: dict[str, Any] = {}
        if projection is not None:
            try:
                projection_payload = (
                    json.loads(projection.payload)
                    if isinstance(projection.payload, str)
                    else dict(projection.payload or {})
                )
            except (json.JSONDecodeError, TypeError):
                projection_payload = {}
        if projection_payload.get("invoiceNumber"):
            continue  # 已是其他发票的证据凭证，防止二次占用
        statement_desc = statement_desc_by_entry.get(str(row.id), "")
        confidence = _confidence_for(seller_names, statement_desc, str(row.summary or ""), row_meta)
        candidates.append(
            {
                "entryId": str(row.id),
                "summary": str(row.summary or ""),
                "occurredOn": str(row.occurred_on),
                "status": str(row.status),
                "amount": money_text(amount),
                "statementDescription": statement_desc,
                "confidence": confidence,
            }
        )

    # 置信度升序为主序；同级时离发票日更近的付款排前面
    rank = {"counterparty": 0, "text": 1, "amount_only": 2}
    candidates.sort(key=lambda item: str(item["occurredOn"]), reverse=True)
    candidates.sort(key=lambda item: rank.get(str(item["confidence"]), 3))
    return {"candidates": candidates[:limit]}


async def _resolve_invoice_counterparty_partner(
    session,
    *,
    company_id: str,
    invoice_entry: JournalEntry,
    invoices: list[Invoice],
    direction: str,
) -> tuple[str, str] | None:
    """解析发票对应的客商往来档案 (partner_id, partner_name)，只读不建档。"""
    for inv in invoices:
        pid = str(inv.partner_id or "").strip()
        if pid:
            partner = await session.get(Partner, pid)
            fallback_name = inv.buyer_name if direction == "income" else inv.seller_name
            name = str(partner.name) if partner else str(fallback_name or "").strip()
            return pid, name

    entry_lines = (
        await session.execute(
            select(JournalLine).where(
                JournalLine.company_id == company_id,
                JournalLine.journal_entry_id == invoice_entry.id,
            )
        )
    ).scalars().all()
    for line in entry_lines:
        if is_person_advance_account(line.account_code):
            continue
        aux = dict(line.auxiliary or {})
        pid = str(aux.get("partner_id") or "").strip()
        if pid:
            partner = await session.get(Partner, pid)
            name = str(partner.name) if partner else str(aux.get("partner_name") or "").strip()
            return pid, name

    meta = dict(invoice_entry.metadata_json or {})
    if direction == "income":
        candidate_names = [
            str(inv.buyer_name or "").strip() for inv in invoices if str(inv.buyer_name or "").strip()
        ]
        for key in ("buyerName", "buyer_name", "merchant"):
            val = str(meta.get(key) or "").strip()
            if val:
                candidate_names.append(val)
    else:
        candidate_names = [
            str(inv.seller_name or "").strip() for inv in invoices if str(inv.seller_name or "").strip()
        ]
        merchant = str(meta.get("merchant") or "").strip()
        if merchant:
            candidate_names.append(merchant)
    normalized_targets = {_norm_partner_name(name) for name in candidate_names if _norm_partner_name(name)}
    if not normalized_targets:
        return None
    partners = (
        await session.execute(
            select(Partner).where(
                Partner.company_id == company_id,
                Partner.is_active.is_(True),
            )
        )
    ).scalars().all()
    for partner in partners:
        if _norm_partner_name(partner.name) in normalized_targets:
            return str(partner.id), str(partner.name)
    return None


async def _resolve_invoice_supplier_partner(
    session,
    *,
    company_id: str,
    invoice_entry: JournalEntry,
    invoices: list[Invoice],
) -> tuple[str, str] | None:
    """解析进项发票对应的供应商往来档案 (partner_id, partner_name)，只读不建档。"""
    return await _resolve_invoice_counterparty_partner(
        session,
        company_id=company_id,
        invoice_entry=invoice_entry,
        invoices=invoices,
        direction="expense",
    )


async def _resolve_invoice_customer_partner(
    session,
    *,
    company_id: str,
    invoice_entry: JournalEntry,
    invoices: list[Invoice],
) -> tuple[str, str] | None:
    """解析销项发票对应的客户往来档案 (partner_id, partner_name)，只读不建档。"""
    return await _resolve_invoice_counterparty_partner(
        session,
        company_id=company_id,
        invoice_entry=invoice_entry,
        invoices=invoices,
        direction="income",
    )


def _line_matches_partner(line: JournalLine, partner_id: str, partner_name: str) -> bool:
    aux = line.auxiliary or {}
    aux_pid = str(aux.get("partner_id") or "").strip()
    if aux_pid:
        return aux_pid == partner_id
    norm_target = _norm_partner_name(partner_name)
    return bool(norm_target and _norm_partner_name(aux.get("partner_name")) == norm_target)


async def _find_partner_offset_candidates(
    session,
    *,
    company_id: str,
    invoice_entry_id: str,
    expected_direction: str,
    prefixes: tuple[str, ...],
    fallback_names: dict[str, str],
    prefer_code: str,
    misclassified_prefixes: tuple[str, ...],
) -> list[dict[str, Any]]:
    invoice_entry = await session.get(JournalEntry, invoice_entry_id)
    if invoice_entry is None or invoice_entry.company_id != company_id:
        return []
    meta = dict(invoice_entry.metadata_json or {})
    if str(meta.get("direction") or "") != expected_direction:
        return []
    invoices = (
        await session.execute(
            select(Invoice).where(
                Invoice.company_id == company_id,
                Invoice.entry_id == invoice_entry_id,
            )
        )
    ).scalars().all()
    if str(meta.get("source") or "") != "invoice_import" and not invoices:
        return []

    amount = money(meta.get("amount") or ZERO)
    if amount <= ZERO:
        amount = sum((inv.amount_incl_tax for inv in invoices), ZERO)
    if amount <= ZERO:
        return []

    resolved_partner = await _resolve_invoice_counterparty_partner(
        session,
        company_id=company_id,
        invoice_entry=invoice_entry,
        invoices=list(invoices),
        direction=expected_direction,
    )
    if not resolved_partner:
        return []
    partner_id, partner_name = resolved_partner

    from services.accounting_core_service import is_unconfirmed_pending_invoice_draft

    rows = (
        await session.execute(
            select(JournalLine, JournalEntry)
            .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
            .where(
                JournalEntry.company_id == company_id,
                JournalEntry.status.in_(("posted", "reversed", "draft", "pending_review")),
                JournalEntry.period_start <= invoice_entry.period_start,
                JournalEntry.id != invoice_entry_id,
                JournalLine.company_id == company_id,
                or_(*(JournalLine.account_code.like(f"{p}%") for p in prefixes)),
            )
        )
    ).all()

    target_norm = _norm_partner_name(partner_name)
    target_core = _partner_core_name(partner_name)
    # key: (account_code, partner_key, is_fuzzy) -> {"partnerId": str, "partnerName": str, "balance": Decimal}
    net_buckets: dict[tuple[str, str, bool], dict[str, Any]] = {}
    want_side = "debit" if expected_direction == "expense" else "credit"
    for line, je in rows:
        if is_unconfirmed_pending_invoice_draft(je):
            continue
        aux = line.auxiliary or {}
        aux_pid = str(aux.get("partner_id") or "").strip()
        aux_pname = str(aux.get("partner_name") or "").strip()
        if aux_pid == partner_id or (not aux_pid and target_norm and _norm_partner_name(aux_pname) == target_norm):
            is_fuzzy = False
            line_pid = aux_pid or partner_id
            line_pname = aux_pname or partner_name
        elif aux_pname and len(target_core) >= 4 and _partner_core_name(aux_pname) == target_core:
            is_fuzzy = True
            line_pid = aux_pid
            line_pname = aux_pname
        else:
            continue

        code = str(line.account_code)
        bucket_key = (code, line_pid or _norm_partner_name(line_pname), is_fuzzy)
        bucket = net_buckets.get(bucket_key)
        if bucket is None:
            bucket = {
                "accountCode": code,
                "partnerId": line_pid,
                "partnerName": line_pname,
                "isFuzzy": is_fuzzy,
                "balance": ZERO,
            }
            net_buckets[bucket_key] = bucket
        delta = money(line.amount) if line.direction == want_side else -money(line.amount)
        bucket["balance"] = bucket["balance"] + delta

    positive_buckets = [b for b in net_buckets.values() if b["balance"] > ZERO]
    if not positive_buckets:
        return []

    positive_codes = list({b["accountCode"] for b in positive_buckets})
    chart_rows = (
        await session.execute(
            select(ChartAccount).where(
                ChartAccount.company_id == company_id,
                ChartAccount.code.in_(positive_codes),
            )
        )
    ).scalars().all()
    chart_names = {row.code: str(row.name) for row in chart_rows}

    out: list[dict[str, Any]] = []
    for bucket in positive_buckets:
        code = bucket["accountCode"]
        net_bal = bucket["balance"]
        out.append(
            {
                "accountCode": code,
                "accountName": (
                    chart_names.get(code)
                    or fallback_names.get(code)
                    or fallback_names.get(code[:4], code)
                ),
                "partnerId": bucket["partnerId"],
                "partnerName": bucket["partnerName"],
                "availableBalance": money_text(net_bal),
                "coversFullAmount": net_bal >= amount - AMOUNT_TOLERANCE,
                "exactAmountMatch": abs(net_bal - amount) <= AMOUNT_TOLERANCE,
                "isMisclassified": code.startswith(misclassified_prefixes),
                "fuzzyPartnerMatch": bucket["isFuzzy"],
            }
        )

    out.sort(
        key=lambda item: (
            not bool(item["fuzzyPartnerMatch"]),
            bool(item["exactAmountMatch"]),
            bool(item["coversFullAmount"]),
            item["accountCode"] == prefer_code,
            money(item["availableBalance"]),
        ),
        reverse=True,
    )
    return out


async def find_prepaid_offset_candidates(
    session,
    *,
    company_id: str,
    invoice_entry_id: str,
) -> list[dict[str, Any]]:
    """只读检测进项发票供应商在 1123*/122199*/2202*/2203* 上的前期/期初借方挂账余额。"""
    return await _find_partner_offset_candidates(
        session,
        company_id=company_id,
        invoice_entry_id=invoice_entry_id,
        expected_direction="expense",
        prefixes=PREPAID_OFFSET_ACCOUNT_PREFIXES,
        fallback_names=PREPAID_OFFSET_ACCOUNT_NAMES,
        prefer_code="1123",
        misclassified_prefixes=("2202", "2203"),
    )


async def find_advance_offset_candidates(
    session,
    *,
    company_id: str,
    invoice_entry_id: str,
) -> list[dict[str, Any]]:
    """只读检测销项发票客户在 2203*/1122*/2241* 上的前期/期初贷方挂账余额（含负应收 112201）。"""
    return await _find_partner_offset_candidates(
        session,
        company_id=company_id,
        invoice_entry_id=invoice_entry_id,
        expected_direction="income",
        prefixes=ADVANCE_OFFSET_ACCOUNT_PREFIXES,
        fallback_names=ADVANCE_OFFSET_ACCOUNT_NAMES,
        prefer_code="2203",
        misclassified_prefixes=("1122", "2241"),
    )


async def list_company_advance_offset_pool(
    session,
    *,
    company_id: str,
    as_of_period: date | None = None,
) -> list[dict[str, Any]]:
    """汇总账套在 2203*/1122*/2241* 上全部有净贷方余额的客商，供跨客商预收池核销选择。"""
    from services.accounting_core_service import is_unconfirmed_pending_invoice_draft

    conditions = [
        JournalEntry.company_id == company_id,
        JournalEntry.status.in_(("posted", "reversed", "draft", "pending_review")),
        JournalLine.company_id == company_id,
        or_(*(JournalLine.account_code.like(f"{p}%") for p in ADVANCE_OFFSET_ACCOUNT_PREFIXES)),
    ]
    if as_of_period is not None:
        conditions.append(JournalEntry.period_start <= as_of_period)

    rows = (
        await session.execute(
            select(JournalLine, JournalEntry)
            .join(JournalEntry, JournalEntry.id == JournalLine.journal_entry_id)
            .where(*conditions)
        )
    ).all()

    net_buckets: dict[tuple[str, str], dict[str, Any]] = {}
    for line, je in rows:
        if is_unconfirmed_pending_invoice_draft(je):
            continue
        aux = line.auxiliary or {}
        aux_pid = str(aux.get("partner_id") or "").strip()
        aux_pname = str(aux.get("partner_name") or "").strip()
        if not aux_pid or not aux_pname:
            continue
        code = str(line.account_code)
        bucket_key = (code, aux_pid)
        bucket = net_buckets.get(bucket_key)
        if bucket is None:
            bucket = {
                "accountCode": code,
                "partnerId": aux_pid,
                "partnerName": aux_pname,
                "balance": ZERO,
            }
            net_buckets[bucket_key] = bucket
        delta = money(line.amount) if line.direction == "credit" else -money(line.amount)
        bucket["balance"] = bucket["balance"] + delta

    positive_buckets = [b for b in net_buckets.values() if b["balance"] > ZERO]
    if not positive_buckets:
        return []

    positive_codes = list({b["accountCode"] for b in positive_buckets})
    chart_rows = (
        await session.execute(
            select(ChartAccount).where(
                ChartAccount.company_id == company_id,
                ChartAccount.code.in_(positive_codes),
            )
        )
    ).scalars().all()
    chart_names = {row.code: str(row.name) for row in chart_rows}

    out = [
        {
            "accountCode": bucket["accountCode"],
            "accountName": (
                chart_names.get(bucket["accountCode"])
                or ADVANCE_OFFSET_ACCOUNT_NAMES.get(bucket["accountCode"])
                or ADVANCE_OFFSET_ACCOUNT_NAMES.get(bucket["accountCode"][:4], bucket["accountCode"])
            ),
            "partnerId": bucket["partnerId"],
            "partnerName": bucket["partnerName"],
            "availableBalance": money_text(bucket["balance"]),
        }
        for bucket in positive_buckets
    ]
    out.sort(
        key=lambda item: (
            item["accountCode"] == "2203",
            item["accountCode"].startswith("2203"),
            money(item["availableBalance"]),
        ),
        reverse=True,
    )
    return out


async def link_prior_payment(
    session,
    *,
    company_id: str,
    invoice_entry_id: str,
    prior_entry_id: str,
    user_id: str,
    request_id: str,
) -> dict[str, Any]:
    """确认挂接：发票主数据迁到前期凭证 → 删除收票月挂账草稿。

    先重绑再删草稿：``delete_draft`` 会清掉 ``entry_id`` 指向本凭证的发票行
    （防孤儿票），重绑后发票已指向前期凭证，得以存活（A3：主数据指向活凭证）。
    """
    from services.accounting_core_service import (
        _iso_now,
        _json_safe,
        _utcnow,
        delete_draft,
        get_journal,
        record_audit,
    )

    draft = await get_journal(session, invoice_entry_id, company_id=company_id, lock=True)
    if draft.status not in {"draft", "pending_review"}:
        raise AccountingError(
            "ENTRY_POSTED_IMMUTABLE",
            "该发票凭证已过账，不能改为前期已付款；请走冲销/重新选择流程",
            409,
            {"entryId": draft.id, "status": draft.status},
        )
    draft_meta = dict(draft.metadata_json or {})
    if str(draft_meta.get("source") or "") != "invoice_import":
        raise AccountingError(
            "NOT_INVOICE_ENTRY",
            "该凭证不是发票挂账凭证，不能挂接前期付款",
            422,
            {"entryId": draft.id, "source": str(draft_meta.get("source") or "")},
        )

    invoices = (
        await session.execute(
            select(Invoice).where(
                Invoice.company_id == company_id,
                Invoice.entry_id == invoice_entry_id,
            )
        )
    ).scalars().all()
    if not invoices:
        raise AccountingError(
            "NOT_INVOICE_ENTRY",
            "该凭证没有关联的发票主数据，不能挂接前期付款",
            422,
            {"entryId": draft.id},
        )

    prior = await get_journal(session, prior_entry_id, company_id=company_id, lock=True)
    if prior.status not in PAYMENT_LINKABLE_STATUSES:
        raise AccountingError(
            "PRIOR_ENTRY_NOT_LINKABLE",
            "前期凭证已冲销或不在可挂接状态",
            422,
            {"priorEntryId": prior.id, "status": prior.status},
        )
    prior_meta = dict(prior.metadata_json or {})
    if str(prior_meta.get("source") or "") in NON_PAYMENT_SOURCES:
        raise AccountingError(
            "PRIOR_ENTRY_NOT_PAYMENT",
            "所选凭证是发票凭证或发票付款凭证，不是可挂接的付款记录",
            422,
            {"priorEntryId": prior.id},
        )
    invoice_date = min((inv.invoice_date for inv in invoices if inv.invoice_date), default=draft.occurred_on)
    if prior.occurred_on > invoice_date:
        raise AccountingError(
            "PRIOR_ENTRY_AFTER_INVOICE",
            f"前期凭证日期 {prior.occurred_on.isoformat()} 晚于发票日期 {invoice_date.isoformat()}，"
            "请走当月付款确认流程",
            422,
            {"priorEntryId": prior.id, "occurredOn": prior.occurred_on.isoformat()},
        )
    amount = money(draft_meta.get("amount") or ZERO)
    if amount <= ZERO:
        amount = sum((inv.amount_incl_tax for inv in invoices), ZERO)
    bank_lines = (
        await session.execute(
            select(JournalLine).where(
                JournalLine.journal_entry_id == prior.id,
                JournalLine.company_id == company_id,
                JournalLine.account_code == BANK_ACCOUNT_CODE,
                JournalLine.direction == "credit",
            )
        )
    ).scalars().all()
    if not any(_tolerant_equal(line.amount, amount) for line in bank_lines):
        raise AccountingError(
            "PRIOR_PAYMENT_AMOUNT_MISMATCH",
            "前期凭证的公户付款金额与发票金额不一致，不能挂接",
            422,
            {"priorEntryId": prior.id, "invoiceAmount": money_text(amount)},
        )

    # 1. 发票主数据迁移 + 发票号写进前期凭证投影（台账/向导据此识别发票证据）
    invoice_numbers: list[str] = []
    for invoice in invoices:
        invoice.entry_id = prior.id
        invoice.updated_at = _utcnow()
        if str(invoice.invoice_number or "").strip():
            invoice_numbers.append(str(invoice.invoice_number).strip())
    projection = await session.get(LegacyEntryProjection, prior.id)
    if projection is not None and invoice_numbers:
        try:
            payload = (
                json.loads(projection.payload)
                if isinstance(projection.payload, str)
                else dict(projection.payload or {})
            )
        except (json.JSONDecodeError, TypeError):
            payload = {}
        merged = [n for n in str(payload.get("invoiceNumber") or "").split(",") if n]
        for number in invoice_numbers:
            if number not in merged:
                merged.append(number)
        payload["invoiceNumber"] = ",".join(merged)
        projection.payload = json.dumps(_json_safe(payload), ensure_ascii=False, separators=(",", ":"))
        projection.updated_at = _iso_now()
    await record_audit(
        session,
        company_id=company_id,
        user_id=user_id,
        action="rebind_invoice_entry",
        entity_type="invoice",
        entity_id=invoices[0].id,
        request_id=request_id,
        before={"entryId": draft.id},
        after={
            "entryId": prior.id,
            "reason": "prior_paid_link",
            "invoiceCount": len(invoices),
        },
        entity_version=prior.version,
    )
    await session.flush()

    # 2. 删除收票月挂账草稿（重绑后 delete_draft 的防孤儿票清理不会再动发票主数据）
    await delete_draft(session, draft.id, company_id=company_id, user_id=user_id, request_id=request_id)

    return {
        "invoiceIds": [str(inv.id) for inv in invoices],
        "priorEntry": {
            "id": prior.id,
            "summary": prior.summary,
            "occurredOn": prior.occurred_on.isoformat(),
            "status": prior.status,
        },
    }


async def find_duplicate_prior_payment_invoices(
    session,
    *,
    company_id: str,
    month_start: date,
    lookback_days: int = 90,
) -> dict[str, Any]:
    """扫描当月非公户进项发票（垫付/挂账），核对近 90 天内是否存在未挂票的同销方同金额公户付款。"""
    entries = (
        await session.execute(
            select(JournalEntry).where(
                JournalEntry.company_id == company_id,
                JournalEntry.period_start == month_start,
                JournalEntry.status.in_(PAYMENT_LINKABLE_STATUSES),
                JournalEntry.entry_type == "standard",
                JournalEntry.reversal_of_id.is_(None),
            )
        )
    ).scalars().all()

    records: list[dict[str, Any]] = []
    total_amount = ZERO
    for entry in entries:
        meta = dict(entry.metadata_json or {})
        if str(meta.get("source") or "") != "invoice_import":
            continue
        if str(meta.get("direction") or "") != "expense":
            continue
        if meta.get("is_archive_only") or meta.get("isArchiveOnly"):
            continue
        if str(meta.get("billingStatus") or "") == "reconciled":
            continue
        payer = str(meta.get("payer") or "")
        pay_status = str(meta.get("paymentStatus") or "")
        is_non_bank = (
            pay_status == "unpaid"
            or payer in ("boss_personal", "personal")
            or payer.startswith("employee_personal")
        )
        if not is_non_bank:
            continue

        projection = await session.get(LegacyEntryProjection, entry.id)
        if projection is not None:
            try:
                proj_payload = (
                    json.loads(projection.payload)
                    if isinstance(projection.payload, str)
                    else dict(projection.payload or {})
                )
            except (json.JSONDecodeError, TypeError):
                proj_payload = {}
            if str(proj_payload.get("billingStatus") or "") == "reconciled":
                continue

        prior = await find_prior_payment_candidates(
            session,
            company_id=company_id,
            invoice_entry_id=str(entry.id),
            limit=3,
            lookback_days=lookback_days,
        )
        match = next(
            (
                c
                for c in prior.get("candidates", [])
                if c.get("confidence") == "counterparty" and not str(c.get("entryId") or "").startswith("reim-")
            ),
            None,
        )
        if not match:
            continue
        amt = money(meta.get("amount") or match.get("amount") or ZERO)
        total_amount += amt
        records.append(
            {
                "entryId": str(entry.id),
                "voucherRef": str(entry.voucher_no or ""),
                "businessDate": entry.occurred_on.isoformat(),
                "summary": str(entry.summary or ""),
                "amount": money_text(amt),
                "priorEntryId": str(match["entryId"]),
                "priorOccurredOn": str(match["occurredOn"]),
                "priorSummary": str(match["summary"]),
                "reason": f"疑似与 {match['occurredOn']} 公户付款「{match['summary']}」重复",
            }
        )

    return {
        "count": len(records),
        "amount": money_text(total_amount),
        "records": records,
    }
