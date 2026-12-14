# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""把通用对账单模板接入平台账单导入管线。

解析由 ``engine`` + 声明式 Profile 完成；本模块负责与微信/支付宝一致的口径：

- 销售：借 结算科目（平台待结算） / 贷 5001 主营业务收入（价税分离）+ 2221026 应交增值税
- 手续费：借 5603002 财务费用-手续费 / 贷 结算科目
- 退款：红字冲销收入，手续费退回反向冲销
- 汇总模式：一张期间综合凭证，净额挂结算科目

新平台只需要在 ``builtin_profiles/`` 下新增一份声明式 Profile JSON，
不需要再写解析/导入代码或修改此文件。
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

from core.money import ZERO, money
from services.auxiliary_service import resolve_active_partners
from services.database import get_conn
from services.entry_service import save_entries_bulk
from services.platform_bill_common import (
    OTHER_PLATFORM_CLEARING_CODE,
    load_existing_source_keys,
    split_revenue_vat,
)
from services.platform_statement.engine import StatementParseError, parse_statement
from services.platform_statement.profiles import ProfileError, get_profile
from services.platform_statement.reader import SUPPORTED_EXTENSIONS, file_extension
from services.platform_statement.types import (
    KIND_REFUND,
    KIND_SALE,
    StatementParseResult,
    StatementRow,
)
from services.vat_service import (
    VAT_PAYABLE_ACCOUNT,
    VAT_PAYABLE_ACCOUNT_NAME,
    get_vat_config_by_id,
    is_vat_sales_entry,
)

REVENUE_CODE = "5001"
REVENUE_NAME = "主营业务收入"
FEE_CODE = "5603002"
FEE_NAME = "财务费用-手续费"

_DEFAULT_SHEET_TITLE_PERIOD_REGEX = r"(\d{4})(\d{2})(\d{2})\s*-\s*(\d{4})(\d{2})(\d{2})"


def statement_platform(
    platform_key: str,
    *,
    extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """从声明式 Profile 动态派生平台账单管线配置，未显式配置时给出安全默认值。"""
    try:
        profile = get_profile(platform_key, extra_profiles=extra_profiles)
    except ProfileError as exc:
        raise ValueError(f"暂不支持的平台账单模板：{platform_key}") from exc
    accounting = profile.get("accounting") or {}
    reconciliation = profile.get("reconciliation") or {}
    period = profile.get("period") or {}
    label = str(profile.get("label") or platform_key).strip() or platform_key
    keywords = tuple(
        str(item).strip()
        for item in (reconciliation.get("bank_keywords") or ())
        if str(item).strip()
    )
    return {
        "key": platform_key,
        "label": label,
        "source": str(accounting.get("source") or f"{platform_key}_bill").strip(),
        "settlement_source": str(
            accounting.get("settlement_source") or f"{platform_key}_settlement"
        ).strip(),
        "settlement_code": str(
            accounting.get("clearing_code") or OTHER_PLATFORM_CLEARING_CODE
        ).strip(),
        "settlement_name": str(
            accounting.get("clearing_name") or "其他平台待结算"
        ).strip(),
        "supports_partner_detail": bool(accounting.get("supports_partner_detail", True)),
        "bank_keywords": keywords,
        "sheet_title_regex": str(period.get("sheet_title_regex") or "").strip(),
    }


def platform_source(platform_key: str) -> str:
    return str(statement_platform(platform_key)["source"])


def _upload_filename(content: bytes, filename: str) -> str:
    """``/parse`` 上传可能没有扩展名；按文件魔数补一个，供读取器选择格式。"""
    if file_extension(filename or "") in SUPPORTED_EXTENSIONS:
        return filename
    return "statement.xlsx" if content[:2] == b"PK" else "statement.csv"


def _transaction_key(row: StatementRow) -> str:
    """与微信/支付宝一致的来源键：success:<订单号> / refund:<订单号>:<退款标识>。"""
    if row.kind == KIND_REFUND:
        identity = row.refund_no or f"{row.occurred_at}:{row.refund_amount:.2f}"
        return f"refund:{row.order_no}:{identity}"
    return f"success:{row.order_no}"


def _money_float(value: Any) -> float:
    return float(money(value))


def _preview_row(row: StatementRow, meta: Dict[str, str], *, is_duplicate: bool) -> Dict[str, Any]:
    is_refund = row.kind == KIND_REFUND
    product = row.description or (
        f"{meta['label']}{row.channel or ''}{'退款' if is_refund else '收款'}"
    )
    return {
        "status": "REFUND" if is_refund else "SUCCESS",
        "transaction_time": row.occurred_at,
        "settlement_date": row.settled_at or row.occurred_date,
        "date": row.occurred_date,
        "product_name": product,
        "order_amount": 0.0 if is_refund else _money_float(row.gross_amount),
        "refund_amount": _money_float(row.refund_amount) if is_refund else 0.0,
        # 预览/导入沿用微信语义：退款行的手续费为「退回」的正数
        "fee": _money_float(abs(row.fee_amount)),
        "fee_rate": "",
        "settled_amount": _money_float(row.net_amount),
        "order_no": row.order_no,
        "merchant_order_no": row.merchant_order_no,
        "refund_order_no": row.refund_no,
        "merchant_refund_no": "",
        "platform_transaction_key": _transaction_key(row),
        "channel": row.channel,
        "store": row.store,
        "is_duplicate": is_duplicate,
    }


def _period_from_sheet_title(title: str, regex_pattern: str = "") -> Tuple[str, str]:
    """从工作表名提取导出区间（如 20261001-20261031交易明细）。

    汇总模式的期间必须用账单导出区间，不能用最后一笔交易日期：否则同月两份
    不同区间的账单会生成不同的汇总去重键，重复计收入。
    """
    pattern = regex_pattern or _DEFAULT_SHEET_TITLE_PERIOD_REGEX
    try:
        match = re.search(pattern, title or "")
    except re.error:
        return "", ""
    if not match or match.lastindex is None or match.lastindex < 6:
        return "", ""
    start = f"{match.group(1)}-{match.group(2)}-{match.group(3)}"
    end = f"{match.group(4)}-{match.group(5)}-{match.group(6)}"
    return start, end


def _build_summary(
    platform_key: str,
    result: StatementParseResult,
    *,
    sheet_title_regex: str = "",
) -> Dict[str, Any]:
    totals = result.totals
    count = totals.sale_count + totals.refund_count
    period_start, period_end = _period_from_sheet_title(result.sheet_title, sheet_title_regex)
    return {
        "platform": platform_key,
        # 前端导入判定与微信/支付宝汇总共用这两个键
        "totalCount": count,
        "总交易单数": count,
        "订单总金额": float(totals.sales_amount),
        "退款总金额": float(totals.refund_amount),
        "手续费总金额": float(totals.fee_amount),
        "应结订单金额": float(totals.sales_amount - totals.refund_amount),
        "periodStart": period_start or result.date_from,
        "periodEnd": period_end or result.date_to,
    }


async def parse_statement_bill(
    platform_key: str,
    content: bytes,
    *,
    company_id: str = "",
    filename: str = "",
    extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """解析对账单并返回与微信/支付宝同形的预览结果。"""
    meta = statement_platform(platform_key, extra_profiles=extra_profiles)
    result = parse_statement(
        content,
        filename=_upload_filename(content, filename),
        profile=platform_key,
        extra_profiles=extra_profiles,
        include_raw=False,
    )

    existing = await load_existing_source_keys(
        company_id,
        meta["source"],
        legacy_fields=(f"{platform_key}_transaction_key",),
    )

    valid: List[Dict[str, Any]] = []
    for row in result.rows:
        if row.kind not in (KIND_SALE, KIND_REFUND):
            continue
        transaction_key = _transaction_key(row)
        valid.append(
            _preview_row(row, meta, is_duplicate=transaction_key in existing)
        )

    warnings = [{"reason": item} for item in result.warnings]
    if result.totals.void_count:
        warnings.append({"reason": f"{result.totals.void_count} 笔关闭/失败交易未计入导入"})

    return {
        "platform": platform_key,
        "valid": valid,
        "errors": result.errors,
        "warnings": warnings,
        "summary": _build_summary(
            platform_key,
            result,
            sheet_title_regex=str(meta.get("sheet_title_regex") or ""),
        ),
        "total": len(valid),
    }


def _entry_common(
    *,
    platform_key: str,
    meta: Dict[str, str],
    order_no: str,
    merchant_order_no: str,
    status: str,
    transaction_key: str,
    order_amount: Any,
    fee_signed: Any,
    settled_amount: Any,
) -> Dict[str, Any]:
    return {
        "merchant": meta["label"],
        "source": meta["source"],
        "voucherAuthority": "system",
        "platform": platform_key,
        "platform_order_no": order_no,
        "platform_merchant_order_no": merchant_order_no,
        "platform_status": status,
        "platform_order_amount": money(order_amount),
        "platform_fee": money(fee_signed),
        "platform_settled_amount": money(settled_amount),
        "dedupFingerprint": transaction_key,
        f"{platform_key}_transaction_key": transaction_key,
    }


def _partner_ids(rows: List[Dict[str, Any]]) -> Set[str]:
    return {
        str(row.get("partnerId") or row.get("partner_id") or "").strip()
        for row in rows
        if str(row.get("status") or "").upper() in ("SUCCESS", "REFUND")
    } - {""}


def _row_partner(
    row: Dict[str, Any],
    active_partners: Dict[str, Dict[str, str]],
    *,
    fallback: Optional[Tuple[str, str]] = None,
) -> Optional[Tuple[str, str]]:
    """读取行上选的客户并校验；未选客户返回 fallback（退款继承原销售行客户）。"""
    partner_id = str(row.get("partnerId") or row.get("partner_id") or "").strip()
    if not partner_id:
        return fallback
    partner = active_partners.get(partner_id)
    if partner is None:
        raise ValueError("客户不存在或已停用")
    return partner_id, partner["name"]


def _sale_entries(
    *,
    platform_key: str,
    meta: Dict[str, str],
    row: Dict[str, Any],
    transaction_key: str,
    vat_config: Any,
    accrue_vat: bool,
    partner: Optional[Tuple[str, str]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    order_amount = money(row.get("order_amount") or 0)
    if order_amount <= ZERO:
        raise ValueError("销售金额必须大于 0")
    fee = money(row.get("fee") or 0)
    if fee < ZERO:
        fee = money(-fee)
    settled = money(row.get("settled_amount") if row.get("settled_amount") is not None else order_amount - fee)
    date_str = str(row.get("date") or "").strip()
    product = str(row.get("product_name") or f"{meta['label']}收款").strip()

    revenue_net, revenue_tax = (
        split_revenue_vat(order_amount, vat_config.rate) if accrue_vat else (order_amount, ZERO)
    )
    credit = [{"accountCode": REVENUE_CODE, "accountName": REVENUE_NAME, "amount": revenue_net}]
    if revenue_tax > ZERO:
        credit.append({
            "accountCode": VAT_PAYABLE_ACCOUNT,
            "accountName": VAT_PAYABLE_ACCOUNT_NAME,
            "amount": revenue_tax,
        })

    common = _entry_common(
        platform_key=platform_key, meta=meta, order_no=str(row.get("order_no") or ""),
        merchant_order_no=str(row.get("merchant_order_no") or ""),
        status="SUCCESS", transaction_key=transaction_key,
        order_amount=order_amount, fee_signed=fee, settled_amount=settled,
    )
    revenue_entry = {
        **common,
        "title": product,
        "amount": order_amount,
        "direction": "income",
        "category": "主营业务收入",
        "occurDate": date_str,
        "remark": f"{meta['label']}收款",
        "voucherLines": {
            "debit": [{
                "accountCode": meta["settlement_code"],
                "accountName": meta["settlement_name"],
                "amount": order_amount,
            }],
            "credit": credit,
        },
    }
    if partner:
        revenue_entry["partnerId"] = partner[0]
        revenue_entry["partnerName"] = partner[1]
    if accrue_vat:
        revenue_entry.update({
            "vatRate": vat_config.rate,
            "vatAmount": revenue_tax,
            "vatSeparated": True,
            "amountExcludingTax": revenue_net,
        })

    entries = [revenue_entry]
    if fee > ZERO:
        fee_key = f"{transaction_key}:fee"
        fee_common = _entry_common(
            platform_key=platform_key, meta=meta, order_no=str(row.get("order_no") or ""),
            merchant_order_no=str(row.get("merchant_order_no") or ""),
            status="FEE", transaction_key=fee_key,
            order_amount=order_amount, fee_signed=fee, settled_amount=settled,
        )
        entries.append({
            **fee_common,
            "title": f"{meta['label']}手续费-{product}",
            "amount": fee,
            "direction": "expense",
            "category": "银行及金融手续费",
            "occurDate": date_str,
            "remark": f"{meta['label']}手续费",
            "voucherLines": {
                "debit": [{"accountCode": FEE_CODE, "accountName": FEE_NAME, "amount": fee}],
                "credit": [{
                    "accountCode": meta["settlement_code"],
                    "accountName": meta["settlement_name"],
                    "amount": fee,
                }],
            },
        })
    return entries, {"status": "success", "title": product, "amount": order_amount}


def _refund_entries(
    *,
    platform_key: str,
    meta: Dict[str, str],
    row: Dict[str, Any],
    transaction_key: str,
    vat_config: Any,
    accrue_vat: bool,
    partner: Optional[Tuple[str, str]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    refund_amount = abs(money(row.get("refund_amount") or 0))
    if refund_amount <= ZERO:
        raise ValueError("退款金额必须大于 0")
    fee = money(row.get("fee") or 0)
    if fee < ZERO:
        fee = money(-fee)
    settled = money(row.get("settled_amount") if row.get("settled_amount") is not None else -refund_amount + fee)
    date_str = str(row.get("date") or "").strip()
    product = str(row.get("product_name") or f"{meta['label']}退款").strip()

    refund_net, refund_tax = (
        split_revenue_vat(-refund_amount, vat_config.rate) if accrue_vat else (-refund_amount, ZERO)
    )
    debit = [{"accountCode": REVENUE_CODE, "accountName": REVENUE_NAME, "amount": -refund_net}]
    if refund_tax < ZERO:
        debit.append({
            "accountCode": VAT_PAYABLE_ACCOUNT,
            "accountName": VAT_PAYABLE_ACCOUNT_NAME,
            "amount": -refund_tax,
        })

    common = _entry_common(
        platform_key=platform_key, meta=meta, order_no=str(row.get("order_no") or ""),
        merchant_order_no=str(row.get("merchant_order_no") or ""),
        status="REFUND", transaction_key=transaction_key,
        order_amount=money(-refund_amount), fee_signed=money(-fee), settled_amount=settled,
    )
    refund_entry = {
        **common,
        "title": f"退款-{product}",
        "amount": money(-refund_amount),
        "direction": "income",
        "category": "主营业务收入",
        "occurDate": date_str,
        "remark": f"{meta['label']}退款冲销",
        "voucherLines": {
            "debit": debit,
            "credit": [{
                "accountCode": meta["settlement_code"],
                "accountName": meta["settlement_name"],
                "amount": refund_amount,
            }],
        },
    }
    if partner:
        refund_entry["partnerId"] = partner[0]
        refund_entry["partnerName"] = partner[1]
    if accrue_vat:
        refund_entry.update({
            "vatRate": vat_config.rate,
            "vatAmount": refund_tax,
            "vatSeparated": True,
            "amountExcludingTax": refund_net,
        })

    entries = [refund_entry]
    if fee > ZERO:
        fee_key = f"{transaction_key}:fee"
        fee_common = _entry_common(
            platform_key=platform_key, meta=meta, order_no=str(row.get("order_no") or ""),
            merchant_order_no=str(row.get("merchant_order_no") or ""),
            status="FEE", transaction_key=fee_key,
            order_amount=money(-refund_amount), fee_signed=money(-fee), settled_amount=settled,
        )
        entries.append({
            **fee_common,
            "title": f"{meta['label']}手续费退还-{product}",
            "amount": money(-fee),
            "direction": "expense",
            "category": "银行及金融手续费",
            "occurDate": date_str,
            "remark": "退款手续费退还",
            "voucherLines": {
                "debit": [{
                    "accountCode": meta["settlement_code"],
                    "accountName": meta["settlement_name"],
                    "amount": fee,
                }],
                "credit": [{"accountCode": FEE_CODE, "accountName": FEE_NAME, "amount": fee}],
            },
        })
    return entries, {"status": "success", "title": f"退款-{product}", "amount": money(-refund_amount)}


def _summary_entry(
    *,
    platform_key: str,
    meta: Dict[str, str],
    summary: Dict[str, Any],
    transaction_key: str,
    occur_date: str,
    period_start: str,
    period_end: str,
    month_str: str,
    vat_config: Any,
    accrue_vat: bool,
) -> Dict[str, Any]:
    order_amount = money(summary.get("订单总金额") or summary.get("order_amount") or 0)
    refund_amount = money(summary.get("退款总金额") or summary.get("refund_amount") or 0)
    fee_amount = money(summary.get("手续费总金额") or summary.get("fee_amount") or 0)
    total_count = int(money(summary.get("总交易单数") or summary.get("totalCount") or 0))

    net_revenue = money(order_amount - refund_amount)
    net_clearing = money(net_revenue - fee_amount)
    revenue_net, revenue_tax = (
        split_revenue_vat(net_revenue, vat_config.rate) if accrue_vat and net_revenue != ZERO
        else (net_revenue, ZERO)
    )

    debit: List[Dict[str, Any]] = []
    credit: List[Dict[str, Any]] = []
    if net_clearing > ZERO:
        debit.append({
            "accountCode": meta["settlement_code"],
            "accountName": meta["settlement_name"],
            "amount": net_clearing,
        })
    elif net_clearing < ZERO:
        credit.append({
            "accountCode": meta["settlement_code"],
            "accountName": meta["settlement_name"],
            "amount": abs(net_clearing),
        })
    if fee_amount > ZERO:
        debit.append({"accountCode": FEE_CODE, "accountName": FEE_NAME, "amount": fee_amount})
    elif fee_amount < ZERO:
        credit.append({"accountCode": FEE_CODE, "accountName": FEE_NAME, "amount": abs(fee_amount)})
    if net_revenue > ZERO:
        credit.append({"accountCode": REVENUE_CODE, "accountName": REVENUE_NAME, "amount": revenue_net})
        if revenue_tax > ZERO:
            credit.append({
                "accountCode": VAT_PAYABLE_ACCOUNT,
                "accountName": VAT_PAYABLE_ACCOUNT_NAME,
                "amount": revenue_tax,
            })
    elif net_revenue < ZERO:
        debit.append({"accountCode": REVENUE_CODE, "accountName": REVENUE_NAME, "amount": -revenue_net})
        if revenue_tax < ZERO:
            debit.append({
                "accountCode": VAT_PAYABLE_ACCOUNT,
                "accountName": VAT_PAYABLE_ACCOUNT_NAME,
                "amount": -revenue_tax,
            })

    entry = {
        **_entry_common(
            platform_key=platform_key, meta=meta,
            order_no=f"SUMMARY-{month_str}", merchant_order_no="", status="SUMMARY",
            transaction_key=transaction_key,
            order_amount=net_revenue, fee_signed=fee_amount, settled_amount=net_clearing,
        ),
        "title": f"{meta['label']}账单汇总-{month_str}",
        "amount": net_revenue,
        "direction": "income" if net_revenue >= ZERO else "expense",
        "category": REVENUE_NAME,
        "occurDate": occur_date,
        "remark": (
            f"{meta['label']}账单汇总（共 {total_count} 笔交易，"
            f"订单总额 {order_amount}，退款 {refund_amount}，手续费 {fee_amount}）"
        ),
        "is_monthly_summary": True,
        "billPeriodStart": period_start,
        "billPeriodEnd": period_end,
        "voucherLines": {"debit": debit, "credit": credit},
    }
    if accrue_vat:
        entry.update({
            "vatRate": vat_config.rate,
            "vatAmount": revenue_tax,
            "vatSeparated": True,
            "amountExcludingTax": revenue_net,
        })
    return entry


async def import_statement_bill(
    platform_key: str,
    company_id: str,
    user_id: str,
    rows: List[Dict[str, Any]],
    *,
    allow_backfill: bool = False,
    backfill_reason: Optional[str] = None,
    extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """逐笔明细导入：每条销售/退款生成收入凭证，手续费另生成一张凭证。"""
    meta = statement_platform(platform_key, extra_profiles=extra_profiles)
    vat_config = await get_vat_config_by_id(company_id)
    accrue_vat = is_vat_sales_entry(REVENUE_NAME, REVENUE_CODE)
    existing = await load_existing_source_keys(
        company_id,
        meta["source"],
        legacy_fields=(f"{platform_key}_transaction_key",),
    )
    summary_months = await _load_summary_months(company_id, meta["source"])
    active_partners = await resolve_active_partners(company_id, _partner_ids(rows))
    # 退款行未单独选客户时，继承同一批内相同订单号销售行选的客户
    sale_partners: Dict[str, Tuple[str, str]] = {}
    for row in rows:
        if str(row.get("status") or "").upper() != "SUCCESS":
            continue
        order_no = str(row.get("order_no") or "").strip()
        if not order_no:
            continue
        try:
            resolved_partner = _row_partner(row, active_partners)
        except ValueError:
            continue  # 该销售行会在主循环里单独报“客户不存在或已停用”
        if resolved_partner:
            sale_partners[order_no] = resolved_partner

    seen: Set[str] = set()
    pending_entries: List[Dict[str, Any]] = []
    pending_results: List[Dict[str, Any]] = []
    failed = 0
    ignored_duplicates = 0
    results: List[Dict[str, Any]] = []

    for row in rows:
        status = str(row.get("status") or "").upper()
        if status not in ("SUCCESS", "REFUND"):
            continue
        order_no = str(row.get("order_no") or "").strip()
        product = str(row.get("product_name") or f"{meta['label']}交易").strip()
        date_str = str(row.get("date") or "").strip()
        if not order_no:
            failed += 1
            results.append({"status": "failed", "title": product, "error": "缺少订单号"})
            continue

        transaction_key = str(row.get("platform_transaction_key") or "").strip() or (
            f"success:{order_no}" if status == "SUCCESS" else f"refund:{order_no}"
        )
        if transaction_key in seen or transaction_key in existing:
            ignored_duplicates += 1
            continue
        seen.add(transaction_key)

        month = date_str[:7]
        if month and month in summary_months:
            failed += 1
            results.append({
                "status": "failed",
                "title": product,
                "error": (
                    f"{month} 已按账单汇总入账，不能再逐笔导入同一期间；"
                    "如为更正，请先冲销原汇总凭证"
                ),
            })
            continue

        try:
            partner = _row_partner(
                row,
                active_partners,
                fallback=sale_partners.get(order_no) if status == "REFUND" else None,
            )
            if status == "SUCCESS":
                entries, item_result = _sale_entries(
                    platform_key=platform_key, meta=meta, row=row,
                    transaction_key=transaction_key,
                    vat_config=vat_config, accrue_vat=accrue_vat,
                    partner=partner,
                )
            else:
                entries, item_result = _refund_entries(
                    platform_key=platform_key, meta=meta, row=row,
                    transaction_key=transaction_key,
                    vat_config=vat_config, accrue_vat=accrue_vat,
                    partner=partner,
                )
            pending_entries.extend(entries)
            pending_results.append(item_result)
        except (ValueError, TypeError) as exc:
            failed += 1
            results.append({"status": "failed", "title": product, "error": str(exc)})

    imported = 0
    if pending_entries:
        try:
            await save_entries_bulk(
                pending_entries,
                user_id=user_id,
                company_id=company_id,
                trusted_voucher=True,
                allow_backfill=allow_backfill,
                backfill_reason=backfill_reason,
            )
            imported = len(pending_results)
            results.extend(pending_results)
        except Exception as exc:  # noqa: BLE001 - 与微信/支付宝批量导入一致，整批失败回传原因
            failed += len(pending_results)
            results.extend([
                {"status": "failed", "title": item.get("title", ""), "error": str(exc)}
                for item in pending_results
            ])

    return {
        "imported": imported,
        "failed": failed,
        "ignored_duplicates": ignored_duplicates,
        "results": results,
    }


async def import_statement_summary(
    platform_key: str,
    company_id: str,
    user_id: str,
    summary: Dict[str, Any],
    *,
    occur_date: str = "",
    allow_backfill: bool = False,
    backfill_reason: Optional[str] = None,
    extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """按账单期间生成一张综合凭证，并与逐笔明细/其他汇总互斥。"""
    meta = statement_platform(platform_key, extra_profiles=extra_profiles)
    vat_config = await get_vat_config_by_id(company_id)
    accrue_vat = is_vat_sales_entry(REVENUE_NAME, REVENUE_CODE)

    period_start = str(summary.get("periodStart") or "")[:10]
    period_end = str(summary.get("periodEnd") or occur_date or "")[:10]
    if not period_end:
        period_end = datetime.now().strftime("%Y-%m-%d")
    month_str = period_end[:7]
    occur_date = occur_date or period_end
    transaction_key = (
        f"monthly_summary:{period_start}:{period_end}"
        if period_start else f"monthly_summary:{month_str}"
    )
    title = f"{meta['label']}账单汇总-{month_str}"

    order_amount = money(summary.get("订单总金额") or summary.get("order_amount") or 0)
    refund_amount = money(summary.get("退款总金额") or summary.get("refund_amount") or 0)
    fee_amount = money(summary.get("手续费总金额") or summary.get("fee_amount") or 0)
    if order_amount == ZERO and refund_amount == ZERO and fee_amount == ZERO:
        return {
            "imported": 0, "failed": 1, "ignored_duplicates": 0,
            "results": [{"status": "failed", "title": title, "error": "账单汇总金额为 0，无需导入"}],
        }

    existing = await load_existing_source_keys(
        company_id,
        meta["source"],
        legacy_fields=(f"{platform_key}_transaction_key",),
    )
    if transaction_key in existing:
        return {
            "imported": 0, "failed": 0, "ignored_duplicates": 1,
            "results": [{"status": "duplicate", "title": title, "error": "该账单期间的汇总凭证已存在"}],
        }

    if period_start:
        for existing_start, existing_end in await _load_summary_periods(company_id, meta["source"]):
            if period_start <= existing_end and existing_start <= period_end:
                return {
                    "imported": 0, "failed": 1, "ignored_duplicates": 0,
                    "results": [{
                        "status": "failed", "title": title,
                        "error": (
                            f"与已导入账单期间 {existing_start}~{existing_end} 重叠，"
                            "为避免重复记账已中止；如为更正，请先红冲原汇总凭证"
                        ),
                    }],
                }
        if await _has_detail_in_period(company_id, meta["source"], period_start, period_end):
            return {
                "imported": 0, "failed": 1, "ignored_duplicates": 0,
                "results": [{
                    "status": "failed", "title": title,
                    "error": (
                        f"账单期间 {period_start}~{period_end} 已有逐笔明细入账，"
                        "不能再按汇总导入；如为更正，请先冲销原明细凭证"
                    ),
                }],
            }

    entry = _summary_entry(
        platform_key=platform_key, meta=meta, summary=summary,
        transaction_key=transaction_key, occur_date=occur_date,
        period_start=period_start, period_end=period_end, month_str=month_str,
        vat_config=vat_config, accrue_vat=accrue_vat,
    )
    try:
        await save_entries_bulk(
            [entry],
            user_id=user_id,
            company_id=company_id,
            trusted_voucher=True,
            allow_backfill=allow_backfill,
            backfill_reason=backfill_reason,
        )
        return {
            "imported": 1, "failed": 0, "ignored_duplicates": 0,
            "results": [{"status": "success", "title": title, "amount": entry["amount"]}],
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "imported": 0, "failed": 1, "ignored_duplicates": 0,
            "results": [{"status": "failed", "title": title, "error": str(exc)}],
        }


async def _load_summary_months(company_id: str, source: str) -> Set[str]:
    """已有汇总凭证覆盖的月份（用于阻止「先汇总、后明细」重复入账）。"""
    months: Set[str] = set()
    for payload in await _load_source_payloads(company_id, source, summary_only=True):
        for value in (
            str(payload.get("billPeriodStart") or "")[:10],
            str(payload.get("billPeriodEnd") or "")[:10],
            str(payload.get("occurDate") or "")[:10],
        ):
            if value:
                months.add(value[:7])
    return months


async def _load_summary_periods(company_id: str, source: str) -> List[Tuple[str, str]]:
    return [
        (start, end)
        for payload in await _load_source_payloads(company_id, source, summary_only=True)
        for start, end in [(
            str(payload.get("billPeriodStart") or "")[:10],
            str(payload.get("billPeriodEnd") or "")[:10],
        )]
        if start and end
    ]


async def _has_detail_in_period(company_id: str, source: str, start: str, end: str) -> bool:
    if not company_id or not start or not end:
        return False
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT 1 FROM entries "
            "WHERE company_id = ? "
            "AND json_extract(payload, '$.source') = ? "
            "AND json_extract(payload, '$.occurDate') >= ? "
            "AND json_extract(payload, '$.occurDate') <= ? "
            # 该键只写 true；IS NOT NULL 在 SQLite/PG 上均可移植
            "AND json_extract(payload, '$.is_monthly_summary') IS NULL "
            "LIMIT 1",
            (company_id, source, start, end),
        )
        return await cursor.fetchone() is not None
    finally:
        await conn.close()


async def _load_source_payloads(
    company_id: str, source: str, *, summary_only: bool = False,
) -> List[Dict[str, Any]]:
    if not company_id:
        return []
    conn = await get_conn()
    try:
        condition = (
            "AND json_extract(payload, '$.is_monthly_summary') IS NOT NULL "
            if summary_only else ""
        )
        cursor = await conn.execute(
            "SELECT payload FROM entries "
            "WHERE company_id = ? "
            "AND json_extract(payload, '$.source') = ? "
            f"{condition}",
            (company_id, source),
        )
        rows = await cursor.fetchall()
    finally:
        await conn.close()

    payloads: List[Dict[str, Any]] = []
    for row in rows:
        payload = row["payload"]
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
        if isinstance(payload, dict):
            payloads.append(payload)
    return payloads


async def list_statement_bill_records(
    platform_key: str,
    company_id: str,
    month: str,
    *,
    extra_profiles: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """已导入记录：按平台订单号聚合收入与手续费，与微信/支付宝列表同形。"""
    meta = statement_platform(platform_key, extra_profiles=extra_profiles)
    month = str(month or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}", month):
        raise ValueError("month 格式必须为 YYYY-MM")
    empty_summary = {
        "total": 0, "totalOrderAmount": 0.0, "totalFee": 0.0, "totalSettled": 0.0, "totalSubsidy": 0.0,
    }
    if not company_id:
        return {"month": month, "platform": platform_key, "items": [], "summary": empty_summary}

    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT payload FROM entries "
            "WHERE company_id = ? "
            "AND json_extract(payload, '$.source') = ? "
            "AND json_extract(payload, '$.occurDate') LIKE ?",
            (company_id, meta["source"], f"{month}-%"),
        )
        rows = await cursor.fetchall()
    finally:
        await conn.close()

    items: List[Dict[str, Any]] = []
    for row in rows:
        payload = row["payload"]
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
        if not isinstance(payload, dict):
            continue
        status = str(payload.get("platform_status") or "").upper()
        if status not in ("SUCCESS", "REFUND", "SUMMARY"):
            # FEE 已并入对应收入行的手续费展示
            continue
        order_amount = money(payload.get("platform_order_amount") or payload.get("amount") or 0)
        fee = money(payload.get("platform_fee") or 0)
        settled = money(payload.get("platform_settled_amount") or (order_amount - fee))
        items.append({
            "orderNo": str(payload.get("platform_order_no") or ""),
            "date": str(payload.get("occurDate") or "")[:10],
            "title": str(payload.get("title") or ""),
            "status": status,
            "orderAmount": float(order_amount),
            "fee": float(fee),
            "settledAmount": float(settled),
            "platform": platform_key,
        })

    items.sort(key=lambda item: (item["date"], item["orderNo"]))
    summary = {
        "total": len(items),
        "totalOrderAmount": sum(item["orderAmount"] for item in items),
        "totalFee": sum(item["fee"] for item in items),
        "totalSettled": sum(item["settledAmount"] for item in items),
        "totalSubsidy": 0.0,
    }
    return {"month": month, "platform": platform_key, "items": items, "summary": summary}
