# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""只读用户激活与使用分析服务（管理后台 /console/analytics）。

严格复用既有权威业务表（auth_users / auth_companies / journal_entries / audit_log），
按 Asia/Shanghai 自然日口径统计注册、新建真实账套、生成与过账凭证及活跃状态。
"""
from __future__ import annotations

import json
import logging
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import AuthUser, Company, JournalEntry

logger = logging.getLogger(__name__)

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
VALID_ENTRY_TYPES = ("standard", "accrual")
POSTED_STATUSES = ("posted", "reversed")
MAX_USER_ROWS = 200


def _parse_dt(value: Any) -> datetime | None:
    """把 datetime 或 ISO 文本统一成带时区的 datetime。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    raw = str(value).strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _to_shanghai(dt: datetime | None) -> datetime | None:
    return dt.astimezone(SHANGHAI_TZ) if dt is not None else None


def _mask_phone(phone: str | None) -> str:
    text_val = (phone or "").strip()
    if not text_val:
        return ""
    if len(text_val) >= 7:
        return f"{text_val[:3]}****{text_val[-4:]}"
    if len(text_val) <= 2:
        return "*" * len(text_val)
    return f"{text_val[0]}***{text_val[-1]}"


def _is_demo_company(payload: Any) -> bool:
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return False
    if not isinstance(payload, dict):
        return False
    return bool(payload.get("isDemo"))


async def _load_login_events(
    session: AsyncSession,
    *,
    since_utc_iso: str,
) -> list[tuple[str, datetime]]:
    """从 audit_log 读取登录记录；表不存在或查询异常时降级为空列表。"""
    try:
        async with session.begin_nested():
            rows = (
                await session.execute(
                    text(
                        "SELECT user_id, created_at FROM audit_log "
                        "WHERE action = 'login' AND created_at >= :since"
                    ),
                    {"since": since_utc_iso},
                )
            ).all()
    except Exception as exc:  # noqa: BLE001
        logger.warning("audit_log 登录记录查询失败，降级为空: %s", exc)
        return []

    events: list[tuple[str, datetime]] = []
    for user_id, created_at in rows:
        dt = _to_shanghai(_parse_dt(created_at))
        if user_id and dt is not None:
            events.append((str(user_id), dt))
    return events


async def activation_report(
    session: AsyncSession,
    *,
    from_day: date,
    to_day: date,
    now: datetime | None = None,
) -> dict[str, Any]:
    """生成用户注册、新建真实账套与凭证使用分析报告（纯读）。"""
    # ponytail: 全量加载后在 Python 聚合，公测量级（万级凭证）够用；变慢了就改成 SQL GROUP BY 按天聚合
    current_now = _to_shanghai(now) if now is not None else datetime.now(SHANGHAI_TZ)
    assert current_now is not None
    seven_days_ago = current_now - timedelta(days=7)

    start_dt = datetime(from_day.year, from_day.month, from_day.day, tzinfo=SHANGHAI_TZ)
    end_dt = datetime(to_day.year, to_day.month, to_day.day, tzinfo=SHANGHAI_TZ) + timedelta(days=1)

    user_rows = (
        await session.execute(
            select(
                AuthUser.user_id,
                AuthUser.phone,
                AuthUser.nickname,
                AuthUser.created_at,
                AuthUser.last_login_at,
                AuthUser.is_platform_admin,
            )
        )
    ).all()

    users_by_id: dict[str, dict[str, Any]] = {}
    for user_id, phone, nickname, created_at, last_login_at, is_admin in user_rows:
        if is_admin:
            continue
        users_by_id[user_id] = {
            "user_id": user_id,
            "phone": phone or "",
            "nickname": nickname or "",
            "signup_dt": _to_shanghai(_parse_dt(created_at)),
            "last_login_dt": _to_shanghai(_parse_dt(last_login_at)),
        }

    company_rows = (
        await session.execute(
            select(
                Company.company_id,
                Company.owner_user_id,
                Company.payload,
                Company.created_at,
            )
        )
    ).all()

    # ponytail: 演示账套生成失败时会自动补建一本空白非演示账套，会被算作「已建账」
    company_owner: dict[str, str] = {}
    companies_by_user: dict[str, int] = defaultdict(int)
    daily_companies: dict[date, int] = defaultdict(int)
    companies_in_range = 0

    for company_id, owner_user_id, payload, created_at in company_rows:
        if owner_user_id not in users_by_id:
            continue
        if _is_demo_company(payload):
            continue
        company_owner[company_id] = owner_user_id
        companies_by_user[owner_user_id] += 1
        c_dt = _to_shanghai(_parse_dt(created_at))
        if c_dt is not None and start_dt <= c_dt < end_dt:
            companies_in_range += 1
            daily_companies[c_dt.date()] += 1

    voucher_count_by_user: dict[str, int] = defaultdict(int)
    posted_count_by_user: dict[str, int] = defaultdict(int)
    last_voucher_by_user: dict[str, datetime] = {}
    daily_vouchers: dict[date, int] = defaultdict(int)
    vouchers_created_in_range = 0
    vouchers_posted_in_range = 0

    real_company_ids = list(company_owner.keys())
    if real_company_ids:
        entry_rows = (
            await session.execute(
                select(
                    JournalEntry.company_id,
                    JournalEntry.created_at,
                    JournalEntry.status,
                    JournalEntry.posted_at,
                ).where(
                    JournalEntry.company_id.in_(real_company_ids),
                    JournalEntry.entry_type.in_(VALID_ENTRY_TYPES),
                )
            )
        ).all()

        for cid, created_at, status, posted_at in entry_rows:
            owner_id = company_owner.get(cid)
            if not owner_id:
                continue
            voucher_count_by_user[owner_id] += 1
            created_dt = _to_shanghai(_parse_dt(created_at))
            if created_dt is not None:
                prev = last_voucher_by_user.get(owner_id)
                if prev is None or created_dt > prev:
                    last_voucher_by_user[owner_id] = created_dt
                if start_dt <= created_dt < end_dt:
                    vouchers_created_in_range += 1
                    daily_vouchers[created_dt.date()] += 1

            if status in POSTED_STATUSES and posted_at is not None:
                posted_count_by_user[owner_id] += 1
                posted_dt = _to_shanghai(_parse_dt(posted_at))
                if posted_dt is not None and start_dt <= posted_dt < end_dt:
                    vouchers_posted_in_range += 1

    since_utc_iso = (start_dt.astimezone(timezone.utc) - timedelta(days=1)).isoformat()
    login_events = await _load_login_events(session, since_utc_iso=since_utc_iso)
    daily_login_users: dict[date, set[str]] = defaultdict(set)
    for uid, login_dt in login_events:
        if uid in users_by_id and start_dt <= login_dt < end_dt:
            daily_login_users[login_dt.date()].add(uid)

    def _user_status(uid: str) -> str:
        last_v = last_voucher_by_user.get(uid)
        if last_v is not None and last_v >= seven_days_ago:
            return "active"
        if voucher_count_by_user.get(uid, 0) >= 1:
            return "using"
        if companies_by_user.get(uid, 0) >= 1:
            return "set_up"
        return "signed_up"

    active_users_7d = 0
    users_with_voucher = 0
    daily_signups: dict[date, int] = defaultdict(int)
    cohort_users: list[dict[str, Any]] = []

    for uid, info in users_by_id.items():
        status = _user_status(uid)
        if status == "active":
            active_users_7d += 1
        if voucher_count_by_user.get(uid, 0) >= 1:
            users_with_voucher += 1

        signup_dt = info["signup_dt"]
        if signup_dt is not None and start_dt <= signup_dt < end_dt:
            daily_signups[signup_dt.date()] += 1
            cohort_users.append(
                {
                    "userId": uid,
                    "phone": _mask_phone(info["phone"]),
                    "nickname": info["nickname"],
                    "signupAt": signup_dt.isoformat(),
                    "companyCount": companies_by_user.get(uid, 0),
                    "voucherCount": voucher_count_by_user.get(uid, 0),
                    "postedCount": posted_count_by_user.get(uid, 0),
                    "lastVoucherAt": (
                        last_voucher_by_user[uid].isoformat()
                        if uid in last_voucher_by_user
                        else None
                    ),
                    "lastLoginAt": (
                        info["last_login_dt"].isoformat()
                        if info["last_login_dt"] is not None
                        else None
                    ),
                    "status": status,
                }
            )

    cohort_users.sort(key=lambda u: u["signupAt"] or "", reverse=True)

    daily: list[dict[str, Any]] = []
    cursor = from_day
    while cursor <= to_day:
        daily.append(
            {
                "date": cursor.isoformat(),
                "signups": daily_signups.get(cursor, 0),
                "companies": daily_companies.get(cursor, 0),
                "vouchers": daily_vouchers.get(cursor, 0),
                "loginUsers": len(daily_login_users.get(cursor, set())),
            }
        )
        cursor += timedelta(days=1)

    funnel = [
        {"key": "signup", "label": "注册", "count": len(cohort_users)},
        {
            "key": "company",
            "label": "建真实账套",
            "count": sum(1 for u in cohort_users if u["companyCount"] >= 1),
        },
        {
            "key": "first_voucher",
            "label": "生成首张凭证",
            "count": sum(1 for u in cohort_users if u["voucherCount"] >= 1),
        },
        {
            "key": "voucher_10",
            "label": "凭证 ≥ 10 张",
            "count": sum(1 for u in cohort_users if u["voucherCount"] >= 10),
        },
        {
            "key": "active_7d",
            "label": "近 7 天活跃",
            "count": sum(1 for u in cohort_users if u["status"] == "active"),
        },
    ]

    return {
        "from": from_day.isoformat(),
        "to": to_day.isoformat(),
        "summary": {
            "signups": len(cohort_users),
            "companiesCreated": companies_in_range,
            "vouchersCreated": vouchers_created_in_range,
            "vouchersPosted": vouchers_posted_in_range,
            "activeUsers7d": active_users_7d,
            "usersWithVoucher": users_with_voucher,
        },
        "daily": daily,
        "funnel": funnel,
        "users": cohort_users[:MAX_USER_ROWS],
    }
