# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""Aging analysis sourced only from posted journal lines."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from core.money import ZERO, money, money_text
from db.models import JournalEntry, JournalLine, Partner
from db.session import session_scope


def _bucket_label(days: int) -> str:
    if days <= 30:
        return "30天内"
    if days <= 60:
        return "31-60天"
    if days <= 90:
        return "61-90天"
    if days <= 120:
        return "91-120天"
    return "120天以上"


def _bucket_sort_key(label: str) -> int:
    return {"30天内": 0, "31-60天": 1, "61-90天": 2, "91-120天": 3, "120天以上": 4}.get(label, 99)


def _fifo_consume(
    lots: list[tuple[Any, Any, Decimal]],
    offset_total: Decimal,
) -> list[tuple[Any, Any, Decimal]]:
    """按时间顺序用对向发生额 FIFO 冲抵最早挂账，仅保留尚有未结余额的分录。"""
    remaining_offset = offset_total
    open_lots: list[tuple[Any, Any, Decimal]] = []
    for entry, line, amt in lots:
        if amt <= ZERO:
            continue
        if remaining_offset >= amt:
            remaining_offset -= amt
            continue
        if remaining_offset > ZERO:
            open_lots.append((entry, line, amt - remaining_offset))
            remaining_offset = ZERO
        else:
            open_lots.append((entry, line, amt))
    return open_lots


def _partner_identity(
    line: JournalLine,
    partner_names: dict[str, str] | None = None,
) -> tuple[str, str, str, bool]:
    aux = line.auxiliary if isinstance(line.auxiliary, dict) else {}
    partner_id = str(aux.get("partner_id") or "").strip()
    snapshot_name = str(aux.get("partner_name") or "").strip()
    if partner_id:
        live_name = str((partner_names or {}).get(partner_id) or "").strip()
        return f"id:{partner_id}", partner_id, live_name or snapshot_name or partner_id, False
    if snapshot_name:
        return f"name:{snapshot_name.lower()}", "", snapshot_name, False
    return "__unassigned__", "", "未指定往来单位", True


def _build_grouped_aging(
    lots_by_partner: list[tuple[str, str, str, bool, list[tuple[Any, Any, Decimal]]]],
    *,
    reference: date,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, Decimal, int]:
    groups: list[dict[str, Any]] = []
    unassigned: dict[str, Any] | None = None
    total = ZERO
    count = 0

    for _key, partner_id, partner_name, is_unassigned, open_lots in lots_by_partner:
        if not open_lots:
            continue
        bucket_map: dict[str, dict[str, Any]] = {}
        group_total = ZERO
        group_count = 0
        for entry, line, amt in open_lots:
            days = max(0, (reference - entry.occurred_on).days)
            label = _bucket_label(days)
            row = {
                "entryId": entry.id,
                "voucherRef": entry.voucher_no,
                "date": entry.occurred_on.isoformat(),
                "title": entry.summary,
                "amount": money_text(amt),
                "direction": "借" if line.direction == "debit" else "贷",
                "days": days,
                "bucket": label,
            }
            bucket = bucket_map.setdefault(
                label, {"label": label, "total": ZERO, "count": 0, "items": []}
            )
            bucket["total"] += amt
            bucket["count"] += 1
            bucket["items"].append(row)
            group_total += amt
            group_count += 1

        buckets = sorted(bucket_map.values(), key=lambda b: _bucket_sort_key(b["label"]))
        for bucket in buckets:
            bucket["total"] = money_text(bucket["total"])
        output = {
            "partnerId": partner_id,
            "partnerName": partner_name,
            "unassigned": is_unassigned,
            "buckets": buckets,
            "total": money_text(group_total),
            "count": group_count,
        }
        total += group_total
        count += group_count
        if is_unassigned:
            unassigned = output
        else:
            groups.append(output)

    groups.sort(key=lambda item: item["partnerName"])
    return groups, unassigned, total, count


def _build_flat_buckets(
    open_lots: list[tuple[Any, Any, Decimal]],
    *,
    reference: date,
) -> tuple[list[dict[str, Any]], Decimal, int]:
    bucket_map: dict[str, dict[str, Any]] = {}
    total = ZERO
    count = 0
    for entry, line, amt in open_lots:
        days = max(0, (reference - entry.occurred_on).days)
        label = _bucket_label(days)
        row = {
            "entryId": entry.id,
            "voucherRef": entry.voucher_no,
            "date": entry.occurred_on.isoformat(),
            "title": entry.summary,
            "amount": money_text(amt),
            "direction": "借" if line.direction == "debit" else "贷",
            "days": days,
            "bucket": label,
        }
        bucket = bucket_map.setdefault(
            label, {"label": label, "total": ZERO, "count": 0, "items": []}
        )
        bucket["total"] += amt
        bucket["count"] += 1
        bucket["items"].append(row)
        total += amt
        count += 1

    output = sorted(bucket_map.values(), key=lambda b: _bucket_sort_key(b["label"]))
    for bucket in output:
        bucket["total"] = money_text(bucket["total"])
    return output, total, count


async def query_aging(
    company_id: str,
    account_code: str,
    as_of: str = "",
    *,
    group_by: str = "none",
) -> dict[str, Any]:
    """账龄分析（按客商 FIFO 核销未结余额，并分列反向挂账余额）。

    - 支持前缀匹配 ``account_code%``（覆盖 ``112201`` / ``220205`` 等往来子科目）。
    - 同客商先以对向发生额按时间 FIFO 冲抵最早挂账：已结清自动退出；
      净额为正常方向（AR 借余 / AP 贷余）计入主表；
      净额为反向（AR 贷余 = 预收、AP 借余 = 预付）单独返回 ``opposite*``，
      绝不把负数反号算作客户/供应商欠款。
    """
    try:
        reference = date.fromisoformat(as_of[:10]) if as_of else datetime.now().date()
    except ValueError:
        reference = datetime.now().date()

    async with session_scope() as session:
        partner_rows = (
            await session.execute(
                select(Partner.id, Partner.name).where(Partner.company_id == company_id)
            )
        ).all()
        partner_names = {str(pid): str(name or "").strip() for pid, name in partner_rows}
        rows = (
            await session.execute(
                select(JournalEntry, JournalLine)
                .join(JournalLine, JournalLine.journal_entry_id == JournalEntry.id)
                .where(
                    JournalEntry.company_id == company_id,
                    JournalEntry.status.in_(("posted", "reversed")),
                    JournalEntry.occurred_on <= reference,
                    JournalLine.company_id == company_id,
                    JournalLine.account_code.like(f"{account_code}%"),
                )
                .order_by(JournalEntry.occurred_on, JournalEntry.voucher_no, JournalLine.line_no)
            )
        ).all()

    # 冲销对相互抵消，不参与账龄（口径同 closing_validation_service 的 reversal_ids 处理）。
    reversal_of_ids = {
        str(entry.reversal_of_id)
        for entry, _ in rows
        if entry.entry_type == "reversal" and entry.reversal_of_id
    }
    rows = [
        (entry, line)
        for entry, line in rows
        if entry.entry_type != "reversal" and str(entry.id) not in reversal_of_ids
    ]

    normal_direction = "credit" if str(account_code).startswith(("2", "3")) else "debit"

    partner_buckets: dict[str, dict[str, Any]] = {}
    for entry, line in rows:
        key, partner_id, partner_name, is_unassigned = _partner_identity(line, partner_names)
        bucket = partner_buckets.setdefault(
            key,
            {
                "partner_id": partner_id,
                "partner_name": partner_name,
                "unassigned": is_unassigned,
                "normal_lots": [],
                "opposite_lots": [],
                "norm_total": ZERO,
                "opp_total": ZERO,
            },
        )
        # 若同 key 曾先遇到仅带 partner_id 的行，后续补上名称（主数据已有名称时不退化回旧快照）
        if (
            partner_name
            and bucket["partner_name"] in (partner_id, "未指定往来单位")
            and not (partner_id and partner_names.get(partner_id))
        ):
            bucket["partner_name"] = partner_name
        amt = money(line.amount)
        if amt <= ZERO:
            continue
        if line.direction == normal_direction:
            bucket["normal_lots"].append((entry, line, amt))
            bucket["norm_total"] += amt
        else:
            bucket["opposite_lots"].append((entry, line, amt))
            bucket["opp_total"] += amt

    normal_by_partner: list[tuple[str, str, str, bool, list[tuple[Any, Any, Decimal]]]] = []
    opposite_by_partner: list[tuple[str, str, str, bool, list[tuple[Any, Any, Decimal]]]] = []
    flat_normal_lots: list[tuple[Any, Any, Decimal]] = []
    flat_opposite_lots: list[tuple[Any, Any, Decimal]] = []

    for key, info in partner_buckets.items():
        norm_total: Decimal = info["norm_total"]
        opp_total: Decimal = info["opp_total"]
        if norm_total > opp_total:
            open_lots = _fifo_consume(info["normal_lots"], opp_total)
            normal_by_partner.append(
                (key, info["partner_id"], info["partner_name"], info["unassigned"], open_lots)
            )
            flat_normal_lots.extend(open_lots)
        elif opp_total > norm_total:
            opp_open = _fifo_consume(info["opposite_lots"], norm_total)
            opposite_by_partner.append(
                (key, info["partner_id"], info["partner_name"], info["unassigned"], opp_open)
            )
            flat_opposite_lots.extend(opp_open)

    if group_by == "partner":
        groups, unassigned, total, count = _build_grouped_aging(
            normal_by_partner, reference=reference
        )
        opp_groups, opp_unassigned, opp_total, opp_count = _build_grouped_aging(
            opposite_by_partner, reference=reference
        )
        return {
            "account_code": account_code,
            "as_of": reference.isoformat(),
            "group_by": "partner",
            "groups": groups,
            "unassigned": unassigned,
            "total": money_text(total),
            "count": count,
            "oppositeGroups": opp_groups,
            "oppositeUnassigned": opp_unassigned,
            "oppositeTotal": money_text(opp_total),
            "oppositeCount": opp_count,
        }

    flat_normal_lots.sort(key=lambda item: (item[0].occurred_on, str(item[0].voucher_no or ""), item[1].line_no))
    flat_opposite_lots.sort(key=lambda item: (item[0].occurred_on, str(item[0].voucher_no or ""), item[1].line_no))
    buckets, total, count = _build_flat_buckets(flat_normal_lots, reference=reference)
    opp_buckets, opp_total, opp_count = _build_flat_buckets(
        flat_opposite_lots, reference=reference
    )
    return {
        "account_code": account_code,
        "as_of": reference.isoformat(),
        "buckets": buckets,
        "total": money_text(total),
        "count": count,
        "oppositeBuckets": opp_buckets,
        "oppositeTotal": money_text(opp_total),
        "oppositeCount": opp_count,
    }


async def query_ar_aging(company_id: str, as_of: str = "", *, group_by: str = "none") -> dict[str, Any]:
    return await query_aging(company_id, "1122", as_of, group_by=group_by)


async def query_ap_aging(company_id: str, as_of: str = "", *, group_by: str = "none") -> dict[str, Any]:
    return await query_aging(company_id, "2202", as_of, group_by=group_by)
