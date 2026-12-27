# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""Account and company persistence (async SQLite)."""
from __future__ import annotations

import hashlib
import json
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Tuple

from config import WECHAT_WEB_TICKET_TTL_SECONDS
from db.session import database_url
from core.errors import (
    INCORPORATION_AFTER_START_MONTH,
    INVALID_START_MONTH,
    AccountingError,
    START_DATE_CONFLICT,
)
from services.database import get_conn


def _json_object(value: Any) -> Dict:
    if isinstance(value, dict):
        return dict(value)
    try:
        parsed = json.loads(value or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize_attribution(value: Any, max_len: int = 64) -> str:
    """裁剪并清洗获客来源字段，避免脏参数或超长字符串落库。"""
    if value is None:
        return ""
    return str(value).strip()[:max_len]


def _normalize_vat_fields(payload: Dict) -> Dict:
    """把前端传来的增值税配置收敛成可计算的值，不做纳税人身份校验。

    纳税人身份（小规模/一般）在凭证生成与申报底稿处校验：档案可以先填写，
    但用错口径出账必须失败。
    """
    out: Dict[str, Any] = {}
    raw_rate = payload.get("vatRate")
    if raw_rate not in (None, ""):
        text = str(raw_rate).strip()
        if text.endswith("%"):
            text = format(float(text[:-1]) / 100, ".6f")
        try:
            value = float(text)
        except ValueError:
            value = -1
        if value <= 0 or value > 0.03:
            raise ValueError("小规模征收率只支持 1% 或 3%")
        out["vatRate"] = round(value, 6)
    raw_cycle = payload.get("vatFilingCycle")
    if raw_cycle not in (None, ""):
        text = str(raw_cycle).strip().lower()
        if text.startswith("month") or text in {"月", "月报", "月度"}:
            out["vatFilingCycle"] = "month"
        elif text.startswith("quarter") or text in {"季", "季报", "季度"}:
            out["vatFilingCycle"] = "quarter"
        else:
            raise ValueError("增值税申报周期只支持月报或季报")
    # 经营所得 A 表预缴周期：由用户按税局核定的征收方式设置（月/季），
    # 与增值税周期独立（两税种核定节奏可能不一致）。
    raw_iit_cycle = payload.get("businessIncomeIitFilingCycle")
    if raw_iit_cycle not in (None, ""):
        text = str(raw_iit_cycle).strip().lower()
        if text.startswith("month") or text in {"月", "月报", "月度"}:
            out["businessIncomeIitFilingCycle"] = "month"
        elif text.startswith("quarter") or text in {"季", "季报", "季度"}:
            out["businessIncomeIitFilingCycle"] = "quarter"
        else:
            raise ValueError("经营所得税预缴周期只支持月报或季报")
    return out


async def _ensure_schema() -> None:
    # Production PostgreSQL schema is owned by Alembic. This compatibility
    # initializer is deliberately limited to SQLite test/migration fixtures.
    if not database_url().startswith("sqlite+"):
        return
    conn = await get_conn()
    try:
        await conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS auth_users (
                user_id TEXT PRIMARY KEY,
                openid TEXT NOT NULL DEFAULT '',
                phone TEXT NOT NULL DEFAULT '',
                phone_verified_at TEXT NOT NULL DEFAULT '',
                wechat_openid_bound_at TEXT NOT NULL DEFAULT '',
                wechat_web_openid TEXT NOT NULL DEFAULT '',
                wechat_unionid TEXT NOT NULL DEFAULT '',
                wechat_web_bound_at TEXT NOT NULL DEFAULT '',
                current_company_id TEXT NOT NULL DEFAULT '',
                nickname TEXT NOT NULL DEFAULT '',
                avatar TEXT NOT NULL DEFAULT '',
                password_hash TEXT NOT NULL DEFAULT '',
                password_updated_at TEXT NOT NULL DEFAULT '',
                is_platform_admin INTEGER NOT NULL DEFAULT 0,
                is_disabled INTEGER NOT NULL DEFAULT 0,
                token_balance INTEGER NOT NULL DEFAULT 0,
                promo_token_balance INTEGER NOT NULL DEFAULT 0,
                utm_source TEXT NOT NULL DEFAULT '',
                utm_medium TEXT NOT NULL DEFAULT '',
                utm_campaign TEXT NOT NULL DEFAULT '',
                acquisition_source TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                last_login_at TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_auth_users_openid ON auth_users(openid);
            CREATE INDEX IF NOT EXISTS idx_auth_users_phone ON auth_users(phone);
            CREATE UNIQUE INDEX IF NOT EXISTS uniq_auth_users_openid_nonempty
                ON auth_users(openid) WHERE openid != '';
            CREATE UNIQUE INDEX IF NOT EXISTS uniq_auth_users_phone_nonempty
                ON auth_users(phone) WHERE phone != '';
            CREATE UNIQUE INDEX IF NOT EXISTS uniq_auth_users_wechat_web_openid_nonempty
                ON auth_users(wechat_web_openid) WHERE wechat_web_openid != '';
            CREATE UNIQUE INDEX IF NOT EXISTS uniq_auth_users_wechat_unionid_nonempty
                ON auth_users(wechat_unionid) WHERE wechat_unionid != '';

            CREATE TABLE IF NOT EXISTS wechat_login_tickets (
                ticket_hash TEXT PRIMARY KEY,
                openid TEXT NOT NULL DEFAULT '',
                unionid TEXT NOT NULL DEFAULT '',
                nickname TEXT NOT NULL DEFAULT '',
                avatar TEXT NOT NULL DEFAULT '',
                privacy_accepted_at TEXT NOT NULL DEFAULT '',
                tos_version TEXT NOT NULL DEFAULT '',
                privacy_version TEXT NOT NULL DEFAULT '',
                purpose TEXT NOT NULL,
                user_id TEXT,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                used_at TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS ix_wechat_login_tickets_expires
                ON wechat_login_tickets(expires_at);

            CREATE TABLE IF NOT EXISTS auth_companies (
                company_id TEXT PRIMARY KEY,
                owner_user_id TEXT NOT NULL,
                payload TEXT NOT NULL,
                base_currency TEXT NOT NULL DEFAULT 'CNY',
                accounting_standard TEXT NOT NULL DEFAULT 'small_enterprise_cn',
                posting_policy TEXT NOT NULL DEFAULT 'owner_self_post',
                timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_auth_companies_owner ON auth_companies(owner_user_id);

            CREATE TABLE IF NOT EXISTS company_members (
                company_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                role TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (company_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS auth_consents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                privacy_accepted_at TEXT NOT NULL,
                tos_version TEXT NOT NULL,
                privacy_version TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_consents_user ON auth_consents(user_id);
            """
        )
        await conn.commit()
    finally:
        await conn.close()


_INIT_DONE = False


async def _ensure_db_ready() -> None:
    global _INIT_DONE
    if _INIT_DONE:
        # Double-check: if the DB was wiped the table won't exist anymore
        conn = await get_conn()
        try:
            cursor = await conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='auth_users'"
            )
            exists = await cursor.fetchone()
        finally:
            await conn.close()
        if exists:
            return
        # Table gone (DB was deleted) — reset flag and recreate
        _INIT_DONE = False

    await _ensure_schema()
    _INIT_DONE = True


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _row_to_user(row) -> Dict:
    keys = set(row.keys()) if hasattr(row, "keys") else set()
    return {
        "user_id": row["user_id"],
        "openid": row["openid"] or "",
        "phone": row["phone"] or "",
        "phone_verified_at": row["phone_verified_at"] or "",
        "wechat_openid_bound_at": row["wechat_openid_bound_at"] or "",
        "wechat_web_openid": row["wechat_web_openid"] or "",
        "wechat_unionid": row["wechat_unionid"] or "",
        "wechat_web_bound_at": row["wechat_web_bound_at"] or "",
        "current_company_id": row["current_company_id"] or "",
        "nickname": row["nickname"] or "",
        "avatar": row["avatar"] or "",
        "password_hash": row["password_hash"] or "",
        "password_updated_at": row["password_updated_at"] or "",
        "is_disabled": bool(row["is_disabled"]) if "is_disabled" in keys else False,
        "utm_source": (row["utm_source"] or "") if "utm_source" in keys else "",
        "utm_medium": (row["utm_medium"] or "") if "utm_medium" in keys else "",
        "utm_campaign": (row["utm_campaign"] or "") if "utm_campaign" in keys else "",
        "acquisition_source": (row["acquisition_source"] or "") if "acquisition_source" in keys else "",
        "created_at": row["created_at"] or "",
        "last_login_at": row["last_login_at"] or "",
        "updated_at": row["updated_at"] or "",
    }


async def _persist_user(conn, user: Dict) -> None:
    # 密码列与获客来源列（utm_* / acquisition_source）只随 INSERT 落库、不进 DO UPDATE SET：
    # 登录等高频路径都会全量覆盖写用户，若纳入更新集，后续登录会把首次来源或已设密码抹掉。
    # 改密码走 set_user_password，更新自报来源走 update_user_profile。
    # is_platform_admin/is_disabled 同理只在 INSERT 给默认 0（PG 迁移有 server_default、
    # SQLite create_all 没有，显式写死让两边行为一致），管理后台改标志走 ORM 直写。
    await conn.execute(
        """
        INSERT INTO auth_users (
            user_id, openid, phone, phone_verified_at, wechat_openid_bound_at,
            wechat_web_openid, wechat_unionid, wechat_web_bound_at,
            current_company_id, nickname, avatar, password_hash, password_updated_at,
            is_platform_admin, is_disabled,
            utm_source, utm_medium, utm_campaign, acquisition_source,
            created_at, last_login_at, updated_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,FALSE,FALSE,?,?,?,?,?,?,?)
        ON CONFLICT(user_id) DO UPDATE SET
            openid=excluded.openid,
            phone=excluded.phone,
            phone_verified_at=excluded.phone_verified_at,
            wechat_openid_bound_at=excluded.wechat_openid_bound_at,
            current_company_id=excluded.current_company_id,
            nickname=excluded.nickname,
            avatar=excluded.avatar,
            last_login_at=excluded.last_login_at,
            updated_at=excluded.updated_at
        """,
        (
            user["user_id"],
            user.get("openid") or "",
            user.get("phone") or "",
            user.get("phone_verified_at") or "",
            user.get("wechat_openid_bound_at") or "",
            user.get("wechat_web_openid") or "",
            user.get("wechat_unionid") or "",
            user.get("wechat_web_bound_at") or "",
            user.get("current_company_id") or "",
            user.get("nickname") or "",
            user.get("avatar") or "",
            user.get("password_hash") or "",
            user.get("password_updated_at") or "",
            _sanitize_attribution(user.get("utm_source")),
            _sanitize_attribution(user.get("utm_medium")),
            _sanitize_attribution(user.get("utm_campaign")),
            _sanitize_attribution(user.get("acquisition_source")),
            user.get("created_at") or _now_iso(),
            user.get("last_login_at") or _now_iso(),
            user.get("updated_at") or "",
        ),
    )


def _hydrate_company_row(row, user_id: str) -> Dict | None:
    try:
        co = _json_object(row["payload"])
    except Exception:
        return None
    cid = row["company_id"]
    owner_uid = row["owner_user_id"]
    co.setdefault("company_id", cid)
    co.setdefault("owner_user_id", owner_uid)
    member_role = row["member_role"] if "member_role" in row.keys() else None
    role = member_role or ("owner" if owner_uid == user_id else "viewer")
    policy = (row["posting_policy"] if "posting_policy" in row.keys() else None) or co.get("postingPolicy") or "owner_self_post"
    co["role"] = role
    co["is_owner"] = owner_uid == user_id
    co["postingPolicy"] = policy
    co["posting_policy"] = policy
    return co


async def _list_companies_for_user(conn, user_id: str) -> List[Dict]:
    cursor = await conn.execute(
        """
        SELECT ac.company_id, ac.owner_user_id, ac.payload, ac.posting_policy,
               cm.role AS member_role
        FROM auth_companies ac
        LEFT JOIN company_members cm
          ON cm.company_id = ac.company_id AND cm.user_id = ?
        WHERE (cm.user_id IS NOT NULL AND cm.status = 'active')
           OR (cm.user_id IS NULL AND ac.owner_user_id = ?)
        ORDER BY ac.created_at ASC
        """,
        (user_id, user_id),
    )
    rows = await cursor.fetchall()
    out: List[Dict] = []
    for r in rows:
        co = _hydrate_company_row(r, user_id)
        if co is not None:
            out.append(co)
    return out


async def _get_company(conn, company_id: str) -> Dict | None:
    cursor = await conn.execute(
        "SELECT payload FROM auth_companies WHERE company_id = ?",
        (company_id,),
    )
    row = await cursor.fetchone()
    if not row:
        return None
    try:
        return _json_object(row["payload"])
    except Exception:
        return None


async def get_company(company_id: str) -> Dict | None:
    """读取主体档案（含 taxpayerType / vatRate / vatFilingCycle 等税务口径字段）。

    仅供内部服务读取配置使用；对外接口仍需走成员权限校验。
    """
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        return await _get_company(conn, company_id)
    finally:
        await conn.close()


async def _insert_company(conn, company: Dict) -> None:
    now = _now_iso()
    created = company.get("created_at") or now
    updated = company.get("updated_at") or ""
    payload = json.dumps(company, ensure_ascii=False)
    # 非空口径列显式给模型默认值：PG 迁移有 server_default，SQLite create_all 没有
    await conn.execute(
        """
        INSERT INTO auth_companies (
            company_id, owner_user_id, payload, base_currency, accounting_standard,
            posting_policy, timezone, created_at, updated_at
        ) VALUES (?,?,?,?,?,?,?,?,?)
        """,
        (
            company["company_id"],
            company["owner_user_id"],
            payload,
            company.get("base_currency") or "CNY",
            company.get("accounting_standard") or "small_enterprise_cn",
            company.get("posting_policy") or "owner_self_post",
            company.get("timezone") or "Asia/Shanghai",
            created,
            updated,
        ),
    )


async def _update_company_payload(conn, company: Dict) -> None:
    company["updated_at"] = company.get("updated_at") or _now_iso()
    await conn.execute(
        "UPDATE auth_companies SET payload = ?, updated_at = ? WHERE company_id = ?",
        (json.dumps(company, ensure_ascii=False), company["updated_at"], company["company_id"]),
    )


async def _ensure_user_company(conn, user: Dict) -> Dict | None:
    """返回当前账套；没有就返回 None。

    不再自动补一本「默认账本」：新用户由注册链路生成演示账套，
    删除演示账套时由删除逻辑补一本空白正式账套，系统始终保证有账可用。
    """
    companies = await _list_companies_for_user(conn, user["user_id"])
    cid = user.get("current_company_id") or ""
    company = next((c for c in companies if c.get("company_id") == cid), None)
    if company is None:
        if companies:
            # 当前账套失效（如被删除/被移出）时回到第一本，避免登录后无账套
            company = companies[0]
            user["current_company_id"] = company["company_id"]
            await _persist_user(conn, user)
        elif cid:
            user["current_company_id"] = ""
            await _persist_user(conn, user)
    return company


async def get_or_create_user(
    openid: str,
    *,
    utm_source: str = "",
    utm_medium: str = "",
    utm_campaign: str = "",
) -> Tuple[Dict, Dict | None, bool]:
    """返回 ``(user, company, is_new)``；company 可能为 None（新用户尚未建账套）。"""
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        cursor = await conn.execute("SELECT * FROM auth_users WHERE openid = ?", (openid,))
        row = await cursor.fetchone()
        is_new = row is None
        if row is None:
            user = {
                "user_id": _new_id("u"),
                "openid": openid,
                "phone": "",
                "phone_verified_at": "",
                "wechat_openid_bound_at": _now_iso(),
                "wechat_web_openid": "",
                "wechat_unionid": "",
                "wechat_web_bound_at": "",
                "current_company_id": "",
                "nickname": "",
                "avatar": "",
                "utm_source": _sanitize_attribution(utm_source),
                "utm_medium": _sanitize_attribution(utm_medium),
                "utm_campaign": _sanitize_attribution(utm_campaign),
                "acquisition_source": "",
                "created_at": _now_iso(),
                "last_login_at": _now_iso(),
                "updated_at": "",
            }
            await _persist_user(conn, user)
        else:
            user = _row_to_user(row)
            user["last_login_at"] = _now_iso()
            if not user.get("wechat_openid_bound_at"):
                user["wechat_openid_bound_at"] = _now_iso()
            await _persist_user(conn, user)

        company = await _ensure_user_company(conn, user)
        await conn.commit()
        return user, company, is_new
    finally:
        await conn.close()


async def get_or_create_user_by_phone(
    phone: str,
    *,
    utm_source: str = "",
    utm_medium: str = "",
    utm_campaign: str = "",
) -> Tuple[Dict, Dict | None, bool]:
    """返回 ``(user, company, is_new)``；company 可能为 None（新用户尚未建账套）。"""
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        cursor = await conn.execute("SELECT * FROM auth_users WHERE phone = ?", (phone,))
        row = await cursor.fetchone()
        is_new = row is None
        if row is None:
            user = {
                "user_id": _new_id("u"),
                "openid": "",
                "phone": phone,
                "phone_verified_at": _now_iso(),
                "wechat_openid_bound_at": "",
                "wechat_web_openid": "",
                "wechat_unionid": "",
                "wechat_web_bound_at": "",
                "current_company_id": "",
                "nickname": "",
                "avatar": "",
                "utm_source": _sanitize_attribution(utm_source),
                "utm_medium": _sanitize_attribution(utm_medium),
                "utm_campaign": _sanitize_attribution(utm_campaign),
                "acquisition_source": "",
                "created_at": _now_iso(),
                "last_login_at": _now_iso(),
                "updated_at": "",
            }
            await _persist_user(conn, user)
        else:
            user = _row_to_user(row)
            user["phone"] = phone
            user["phone_verified_at"] = _now_iso()
            user["last_login_at"] = _now_iso()
            await _persist_user(conn, user)

        company = await _ensure_user_company(conn, user)
        await conn.commit()
        return user, company, is_new
    finally:
        await conn.close()


async def bind_wechat_openid(user_id: str, openid: str) -> Dict:
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        cursor = await conn.execute("SELECT * FROM auth_users WHERE user_id = ?", (user_id,))
        row = await cursor.fetchone()
        if not row:
            raise ValueError("用户不存在")
        cursor = await conn.execute(
            "SELECT user_id FROM auth_users WHERE openid = ? AND user_id != ?",
            (openid, user_id),
        )
        occupied = await cursor.fetchone()
        if occupied:
            raise ValueError("该微信已绑定其他账号")
        target = _row_to_user(row)
        target["openid"] = openid
        target["wechat_openid_bound_at"] = _now_iso()
        await _persist_user(conn, target)
        await conn.commit()
        return target
    finally:
        await conn.close()


async def bind_phone(user_id: str, phone: str) -> Dict:
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        cursor = await conn.execute("SELECT * FROM auth_users WHERE user_id = ?", (user_id,))
        row = await cursor.fetchone()
        if not row:
            raise ValueError("用户不存在")
        cursor = await conn.execute(
            "SELECT user_id FROM auth_users WHERE phone = ? AND user_id != ?",
            (phone, user_id),
        )
        occupied = await cursor.fetchone()
        if occupied:
            raise ValueError("该手机号已绑定其他账号")
        target = _row_to_user(row)
        target["phone"] = phone
        target["phone_verified_at"] = _now_iso()
        await _persist_user(conn, target)
        await conn.commit()
        return target
    finally:
        await conn.close()


async def get_user_login_by_phone(phone: str) -> Dict | None:
    """按手机号只读查用户（密码登录用；不自动建号）。"""
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        cursor = await conn.execute("SELECT * FROM auth_users WHERE phone = ?", (phone,))
        row = await cursor.fetchone()
        return _row_to_user(row) if row else None
    finally:
        await conn.close()


# ── 微信开放平台网站应用扫码登录（与小程序 openid 严格分开）─────────────────


def _ticket_hash(token: str) -> str:
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def _row_to_dict(row) -> Dict:
    """aiosqlite.Row / CompatRow 统一转 dict。"""
    if hasattr(row, "keys"):
        return {key: row[key] for key in row.keys()}
    return dict(row)


def _is_unique_violation(exc: Exception) -> bool:
    text = str(exc).lower()
    return "unique" in text or "duplicate key" in text


async def _insert_consent_on(conn, user_id: str, ticket: Dict) -> None:
    """在调用方事务内写一条隐私同意记录（与用户绑定同提交/回滚）。"""
    accepted_at = (ticket or {}).get("privacy_accepted_at") or ""
    if not accepted_at:
        return
    await conn.execute(
        "INSERT INTO auth_consents "
        "(user_id, privacy_accepted_at, tos_version, privacy_version, created_at) "
        "VALUES (?,?,?,?,?)",
        (
            user_id,
            accepted_at,
            (ticket or {}).get("tos_version") or "v1.0",
            (ticket or {}).get("privacy_version") or "v1.0",
            _now_iso(),
        ),
    )


async def find_user_by_wechat_web(
    openid: str, unionid: str = ""
) -> Tuple[Dict, Dict | None] | None:
    """按网站应用 openid / unionid 查账号。

    两者都命中但指向不同用户时视为数据冲突，交由上层拒绝，绝不自行搬移。
    """
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        by_union = None
        by_openid = None
        if unionid:
            cursor = await conn.execute(
                "SELECT * FROM auth_users WHERE wechat_unionid = ?", (unionid,)
            )
            by_union = await cursor.fetchone()
        if openid:
            cursor = await conn.execute(
                "SELECT * FROM auth_users WHERE wechat_web_openid = ?", (openid,)
            )
            by_openid = await cursor.fetchone()
        if (
            by_union is not None
            and by_openid is not None
            and by_union["user_id"] != by_openid["user_id"]
        ):
            raise ValueError("该微信身份已绑定不同账号")
        row = by_union if by_union is not None else by_openid
        if row is None:
            return None
        user = _row_to_user(row)
        company = await _ensure_user_company(conn, user)
        await conn.commit()
        return user, company
    finally:
        await conn.close()


async def create_wechat_login_ticket(
    *,
    openid: str,
    unionid: str = "",
    nickname: str = "",
    avatar: str = "",
    privacy_accepted_at: str = "",
    tos_version: str = "v1.0",
    privacy_version: str = "v1.0",
    purpose: str,
    user_id: str | None = None,
) -> str:
    """生成一次性 ticket；返回明文，库里只落 SHA-256。"""
    await _ensure_db_ready()
    plain = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    conn = await get_conn()
    try:
        await conn.execute(
            "INSERT INTO wechat_login_tickets ("
            "ticket_hash, openid, unionid, nickname, avatar, privacy_accepted_at,"
            "tos_version, privacy_version, purpose, user_id, created_at, expires_at, used_at"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                _ticket_hash(plain),
                openid or "",
                unionid or "",
                nickname or "",
                avatar or "",
                privacy_accepted_at or "",
                tos_version or "v1.0",
                privacy_version or "v1.0",
                purpose,
                user_id,
                now.isoformat(),
                (now + timedelta(seconds=WECHAT_WEB_TICKET_TTL_SECONDS)).isoformat(),
                "",
            ),
        )
        await conn.commit()
        return plain
    finally:
        await conn.close()


async def get_wechat_login_ticket(token: str, purpose: str | None = None) -> Dict | None:
    """只读查询未使用且未过期的 ticket。"""
    if not token:
        return None
    await _ensure_db_ready()
    now = _now_iso()
    sql = (
        "SELECT * FROM wechat_login_tickets "
        "WHERE ticket_hash = ? AND used_at = '' AND expires_at > ?"
    )
    params: list[Any] = [_ticket_hash(token), now]
    if purpose:
        sql += " AND purpose = ?"
        params.append(purpose)
    conn = await get_conn()
    try:
        cursor = await conn.execute(sql, tuple(params))
        row = await cursor.fetchone()
        return _row_to_dict(row) if row else None
    finally:
        await conn.close()


async def _consume_wechat_login_ticket(conn, token: str, purpose: str) -> Dict | None:
    """在调用方事务内原子消费 ticket；并发只有一次 rowcount==1。"""
    if not token:
        return None
    now = _now_iso()
    cursor = await conn.execute(
        "UPDATE wechat_login_tickets SET used_at = ? "
        "WHERE ticket_hash = ? AND purpose = ? AND used_at = '' AND expires_at > ?",
        (now, _ticket_hash(token), purpose, now),
    )
    if int(getattr(cursor, "rowcount", 0) or 0) != 1:
        return None
    cursor = await conn.execute(
        "SELECT * FROM wechat_login_tickets WHERE ticket_hash = ?", (_ticket_hash(token),)
    )
    row = await cursor.fetchone()
    return _row_to_dict(row) if row else None


async def exchange_wechat_login_ticket(token: str) -> Tuple[Dict, Dict | None]:
    """消费 login ticket 并返回 (user, company)；company 可能为 None。"""
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        ticket = await _consume_wechat_login_ticket(conn, token, "login")
        if ticket is None:
            await conn.rollback()
            raise ValueError("登录会话已失效，请重新扫码")
        user_id = ticket.get("user_id") or ""
        cursor = await conn.execute("SELECT * FROM auth_users WHERE user_id = ?", (user_id,))
        row = await cursor.fetchone()
        if row is None or bool(row["is_disabled"]):
            await conn.rollback()
            raise ValueError("账号不可用")
        user = _row_to_user(row)
        user["last_login_at"] = _now_iso()
        await _persist_user(conn, user)
        await _insert_consent_on(conn, user_id, ticket)
        company = await _ensure_user_company(conn, user)
        await conn.commit()
        return user, company
    except Exception:
        await conn.rollback()
        raise
    finally:
        await conn.close()


async def bind_phone_with_wechat_web(
    token: str,
    phone: str,
    *,
    utm_source: str = "",
    utm_medium: str = "",
    utm_campaign: str = "",
    _retry: bool = False,
) -> Tuple[Dict, Dict | None, bool, bool]:
    """短信验证通过后，把网站微信身份绑定到手机号账号（不存在则新建）。

    返回 ``(user, company, is_new, merged)``。ticket 消费、用户写入、隐私同意
    在同一事务内；号码冲突回滚后 ticket 不烧掉，允许用户换号重试。
    """
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        ticket = await _consume_wechat_login_ticket(conn, token, "bind")
        if ticket is None:
            await conn.rollback()
            raise ValueError("绑定会话已失效，请重新扫码")
        openid = (ticket.get("openid") or "").strip()
        unionid = (ticket.get("unionid") or "").strip()
        if not openid:
            await conn.rollback()
            raise ValueError("微信身份缺失，请重新扫码")

        # 该 openid / unionid 是否已属于某个账号
        cursor = await conn.execute(
            "SELECT user_id FROM auth_users WHERE wechat_web_openid = ? "
            "OR (wechat_unionid != '' AND wechat_unionid = ?)",
            (openid, unionid),
        )
        occupied = await cursor.fetchone()

        cursor = await conn.execute("SELECT * FROM auth_users WHERE phone = ?", (phone,))
        row = await cursor.fetchone()
        now = _now_iso()
        nickname = (ticket.get("nickname") or "")[:255]
        avatar = ticket.get("avatar") or ""

        if row is not None:
            user = _row_to_user(row)
            if bool(row["is_disabled"]):
                await conn.rollback()
                raise ValueError("该手机号账号已被禁用，请联系管理员")
            if user.get("wechat_web_openid") and user["wechat_web_openid"] != openid:
                await conn.rollback()
                raise ValueError("该手机号已绑定其他微信账号")
            if occupied is not None and occupied["user_id"] != user["user_id"]:
                await conn.rollback()
                raise ValueError("该微信已绑定其他账号")
            cursor = await conn.execute(
                "UPDATE auth_users SET "
                "wechat_web_openid = ?, wechat_unionid = ?, wechat_web_bound_at = ?, "
                "nickname = CASE WHEN nickname = '' THEN ? ELSE nickname END, "
                "avatar = CASE WHEN avatar = '' THEN ? ELSE avatar END, "
                "last_login_at = ?, updated_at = ? "
                "WHERE user_id = ? AND is_disabled = FALSE "
                "AND (wechat_web_openid = '' OR wechat_web_openid = ?) "
                "AND (wechat_unionid = '' OR wechat_unionid = ?)",
                (
                    openid,
                    unionid,
                    now,
                    nickname,
                    avatar,
                    now,
                    now,
                    user["user_id"],
                    openid,
                    unionid,
                ),
            )
            if int(getattr(cursor, "rowcount", 0) or 0) != 1:
                await conn.rollback()
                raise ValueError("绑定冲突，请重试")
            cursor = await conn.execute(
                "SELECT * FROM auth_users WHERE user_id = ?", (user["user_id"],)
            )
            row = await cursor.fetchone()
            if row is None:
                await conn.rollback()
                raise ValueError("用户不存在")
            user = _row_to_user(row)
            is_new = False
            merged = True
        else:
            user = {
                "user_id": _new_id("u"),
                "openid": "",
                "phone": phone,
                "phone_verified_at": now,
                "wechat_openid_bound_at": "",
                "wechat_web_openid": openid,
                "wechat_unionid": unionid,
                "wechat_web_bound_at": now,
                "current_company_id": "",
                "nickname": nickname,
                "avatar": avatar,
                "utm_source": _sanitize_attribution(utm_source),
                "utm_medium": _sanitize_attribution(utm_medium),
                "utm_campaign": _sanitize_attribution(utm_campaign),
                "acquisition_source": "",
                "created_at": now,
                "last_login_at": now,
                "updated_at": "",
            }
            try:
                await _persist_user(conn, user)
            except Exception as exc:  # noqa: BLE001 - 区分唯一索引冲突
                if not _is_unique_violation(exc):
                    raise
                await conn.rollback()
                if _retry:
                    raise ValueError("手机号绑定冲突，请重试") from exc
                # 并发下同号先被别人创建：回滚（ticket 未烧）后重走一次合并
                return await bind_phone_with_wechat_web(
                    token,
                    phone,
                    utm_source=utm_source,
                    utm_medium=utm_medium,
                    utm_campaign=utm_campaign,
                    _retry=True,
                )
            is_new = True
            merged = False

        await _insert_consent_on(conn, user["user_id"], ticket)
        company = await _ensure_user_company(conn, user)
        await conn.commit()
        return user, company, is_new, merged
    except Exception:
        await conn.rollback()
        raise
    finally:
        await conn.close()


async def bind_wechat_web_for_user(token: str, user_id: str) -> Dict:
    """已登录账号手动绑定网站微信身份（一次性 account_bind ticket，仅写 wechat_web_* 字段）。

    严禁覆盖已有微信绑定或非空昵称；与小程序 ``openid`` 严格隔离。
    """
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        ticket = await _consume_wechat_login_ticket(conn, token, "account_bind")
        if ticket is None:
            await conn.rollback()
            raise ValueError("绑定会话已失效，请重新扫码")
        if (ticket.get("user_id") or "") != user_id:
            await conn.rollback()
            raise ValueError("绑定会话与当前登录账号不匹配，请重新扫码")

        openid = (ticket.get("openid") or "").strip()
        unionid = (ticket.get("unionid") or "").strip()
        if not openid:
            await conn.rollback()
            raise ValueError("微信身份缺失，请重新扫码")

        cursor = await conn.execute("SELECT * FROM auth_users WHERE user_id = ?", (user_id,))
        row = await cursor.fetchone()
        if row is None or bool(row["is_disabled"]):
            await conn.rollback()
            raise ValueError("账号不可用")

        user = _row_to_user(row)
        if user.get("wechat_web_openid"):
            if user["wechat_web_openid"] == openid:
                await conn.commit()
                return user
            await conn.rollback()
            raise ValueError("当前账号已绑定其他微信账号")

        cursor = await conn.execute(
            "SELECT user_id FROM auth_users WHERE wechat_web_openid = ? "
            "OR (wechat_unionid != '' AND wechat_unionid = ?)",
            (openid, unionid),
        )
        occupied = await cursor.fetchone()
        if occupied is not None and occupied["user_id"] != user_id:
            await conn.rollback()
            raise ValueError("该微信已绑定其他账号")

        now = _now_iso()
        nickname = (ticket.get("nickname") or "")[:255]
        avatar = ticket.get("avatar") or ""
        try:
            cursor = await conn.execute(
                "UPDATE auth_users SET "
                "wechat_web_openid = ?, wechat_unionid = ?, wechat_web_bound_at = ?, "
                "nickname = CASE WHEN nickname = '' THEN ? ELSE nickname END, "
                "avatar = CASE WHEN avatar = '' THEN ? ELSE avatar END, "
                "updated_at = ? "
                "WHERE user_id = ? AND is_disabled = FALSE "
                "AND (wechat_web_openid = '' OR wechat_web_openid = ?) "
                "AND (wechat_unionid = '' OR wechat_unionid = ?)",
                (
                    openid,
                    unionid,
                    now,
                    nickname,
                    avatar,
                    now,
                    user_id,
                    openid,
                    unionid,
                ),
            )
        except Exception as exc:  # noqa: BLE001 - 区分唯一索引冲突
            if not _is_unique_violation(exc):
                raise
            await conn.rollback()
            raise ValueError("该微信已绑定其他账号") from exc

        if int(getattr(cursor, "rowcount", 0) or 0) != 1:
            await conn.rollback()
            raise ValueError("绑定冲突，请重试")

        cursor = await conn.execute("SELECT * FROM auth_users WHERE user_id = ?", (user_id,))
        updated_row = await cursor.fetchone()
        if updated_row is None:
            await conn.rollback()
            raise ValueError("账号不可用")
        await conn.commit()
        return _row_to_user(updated_row)
    except Exception:
        await conn.rollback()
        raise
    finally:
        await conn.close()


async def set_user_password(user_id: str, password_hash: str) -> None:
    """写入密码哈希。密码列不参与 _persist_user 的覆盖更新，只能从这里改。"""
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "UPDATE auth_users SET password_hash = ?, password_updated_at = ?, updated_at = ? "
            "WHERE user_id = ?",
            (password_hash, _now_iso(), _now_iso(), user_id),
        )
        if cursor.rowcount == 0:
            raise ValueError("用户不存在")
        await conn.commit()
    finally:
        await conn.close()


async def save_privacy_consent(
    user_id: str,
    privacy_accepted_at: str,
    tos_version: str,
    privacy_version: str,
) -> None:
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        await conn.execute(
            "INSERT INTO auth_consents (user_id, privacy_accepted_at, tos_version, privacy_version, created_at) VALUES (?,?,?,?,?)",
            (user_id, privacy_accepted_at, tos_version, privacy_version, _now_iso()),
        )
        await conn.commit()
    finally:
        await conn.close()


async def get_user_profile(user_id: str) -> Dict | None:
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        cursor = await conn.execute("SELECT * FROM auth_users WHERE user_id = ?", (user_id,))
        row = await cursor.fetchone()
        if not row:
            return None
        user = _row_to_user(row)
        companies = await _list_companies_for_user(conn, user_id)
        current_company = None
        cid = user.get("current_company_id") or ""
        if cid:
            current_company = next(
                (c for c in companies if c.get("company_id") == cid),
                None,
            )
        if current_company is None and companies:
            current_company = companies[0]
        return {"user": user, "companies": companies, "current_company": current_company}
    finally:
        await conn.close()


async def set_user_current_company(user_id: str, company_id: str) -> Tuple[Dict, Dict] | None:
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        cursor = await conn.execute("SELECT * FROM auth_users WHERE user_id = ?", (user_id,))
        row = await cursor.fetchone()
        if not row:
            return None
        cursor = await conn.execute(
            """
            SELECT ac.company_id, ac.owner_user_id, ac.payload, ac.posting_policy,
                   cm.role AS member_role
            FROM auth_companies ac
            LEFT JOIN company_members cm
              ON cm.company_id = ac.company_id AND cm.user_id = ?
            WHERE ac.company_id = ?
              AND ((cm.user_id IS NOT NULL AND cm.status = 'active')
                   OR (cm.user_id IS NULL AND ac.owner_user_id = ?))
            """,
            (user_id, company_id, user_id),
        )
        company = await cursor.fetchone()
        if not company:
            try:
                cursor = await db.execute(
                    """
                    SELECT ac.*, 'accountant' AS member_role
                    FROM auth_companies ac
                    INNER JOIN firm_clients fc
                        ON fc.company_id = ac.company_id AND fc.status = 'active'
                    INNER JOIN firms f
                        ON f.id = fc.firm_id AND f.status = 'active'
                    INNER JOIN firm_members fm
                        ON fm.firm_id = f.id
                       AND fm.user_id = ?
                       AND fm.role = 'admin'
                       AND fm.status = 'active'
                    WHERE ac.company_id = ?
                    LIMIT 1
                    """,
                    (user_id, company_id),
                )
                company = await cursor.fetchone()
            except Exception:
                company = None
        if not company:
            return None
        co = _hydrate_company_row(company, user_id)
        if co is None:
            return None
        user = _row_to_user(row)
        # payload 可能是空对象（历史数据/精简创建路径），公司 id 以列值为准
        user["current_company_id"] = co.get("company_id") or company_id
        await _persist_user(conn, user)
        await conn.commit()
        return user, co
    finally:
        await conn.close()


async def update_user_profile(
    user_id: str,
    nickname: str | None = None,
    avatar: str | None = None,
    acquisition_source: str | None = None,
) -> Dict:
    await _ensure_db_ready()
    conn = await get_conn()
    try:
        cursor = await conn.execute("SELECT * FROM auth_users WHERE user_id = ?", (user_id,))
        row = await cursor.fetchone()
        if not row:
            raise ValueError("用户不存在")
        user = _row_to_user(row)
        if nickname is not None:
            user["nickname"] = nickname
        if avatar is not None:
            user["avatar"] = avatar
        now = _now_iso()
        user["updated_at"] = now
        await _persist_user(conn, user)
        if acquisition_source is not None:
            clean_source = _sanitize_attribution(acquisition_source)
            user["acquisition_source"] = clean_source
            await conn.execute(
                "UPDATE auth_users SET acquisition_source = ?, updated_at = ? WHERE user_id = ?",
                (clean_source, now, user_id),
            )
        await conn.commit()
        return user
    finally:
        await conn.close()


def _normalize_create_start_month(extra: dict) -> dict:
    """新建账套时把开始记账月份收敛到该月 1 日，并校验成立月不晚于起账月。

    只在新数据写入前生效；update_company 不改，避免影响存量账套。
    接受 YYYY-MM 与 YYYY-MM-DD：移动端历史上传月份、Agent/API 传完整日期。
    """
    raw = str(extra.get("startDate") or "").strip()
    if not raw:
        return extra
    parsed = None
    for fmt in ("%Y-%m-%d", "%Y-%m"):
        try:
            parsed = datetime.strptime(raw, fmt)
            break
        except ValueError:
            continue
    if parsed is None:
        raise AccountingError(
            INVALID_START_MONTH,
            "开始记账月份格式无效，请选择年月",
            422,
        )
    start_month = parsed.strftime("%Y-%m")
    incorporation_raw = str(extra.get("incorporationDate") or "").strip()
    if incorporation_raw:
        incorporation = None
        for fmt in ("%Y-%m-%d", "%Y-%m"):
            try:
                incorporation = datetime.strptime(incorporation_raw, fmt)
                break
            except ValueError:
                continue
        # OCR/旧数据可能带脏成立日期：解析不了就不做先后比较，不阻断建账。
        if incorporation is not None and incorporation.strftime("%Y-%m") > start_month:
            raise AccountingError(
                INCORPORATION_AFTER_START_MONTH,
                "开始记账月份不能早于公司成立月份",
                422,
                {
                    "startMonth": start_month,
                    "incorporationMonth": incorporation.strftime("%Y-%m"),
                },
            )
    return {**extra, "startDate": f"{start_month}-01"}


async def create_company(user_id: str, name: str, extra: dict | None = None) -> Dict:
    await _ensure_db_ready()
    from services.industry_template_service import normalize_company_industry_payload

    extra_clean = {k: v for k, v in (extra or {}).items() if k != "employeeCount"}
    extra_clean.update(_normalize_vat_fields(extra_clean))
    extra_clean = await normalize_company_industry_payload(extra_clean)
    extra_clean = _normalize_create_start_month(extra_clean)
    conn = await get_conn()
    try:
        company = {
            "company_id": _new_id("c"),
            "name": str(name).strip(),
            "owner_user_id": user_id,
            "created_at": _now_iso(),
            **extra_clean,
        }
        await _insert_company(conn, company)
        await conn.commit()
        return {
            **company,
            "role": "owner",
            "is_owner": True,
            "postingPolicy": "owner_self_post",
            "posting_policy": "owner_self_post",
        }
    finally:
        await conn.close()


async def _assert_start_date_not_before_entries(conn, company_id: str, start_date: Any) -> None:
    """启用日期后移不得越过已有最早分录，否则会出现"账未启用已有账"的矛盾口径。

    期初凭证（opening）承载启用日之前的历史，不参与比较；已冲销的原分录与冲销
    分录净额为零，也不参与——否则「先冲销启用前错账、再把启用日期改到其后」这条
    正常更正路径会被自己的冲销记录永久挡住。
    """
    raw = str(start_date or "").strip()
    if not raw:
        return
    try:
        new_start = datetime.strptime(raw[:10], "%Y-%m-%d").date()
    except ValueError:
        return
    cursor = await conn.execute(
        "SELECT MIN(occurred_on) FROM journal_entries "
        "WHERE company_id = ? AND entry_type NOT IN ('opening', 'reversal') "
        "AND status != 'reversed'",
        (company_id,),
    )
    row = await cursor.fetchone()
    earliest = row[0] if row else None
    if not earliest:
        return
    try:
        earliest_date = datetime.strptime(str(earliest)[:10], "%Y-%m-%d").date()
    except ValueError:
        return
    if earliest_date < new_start:
        raise AccountingError(
            START_DATE_CONFLICT,
            f"启用日期不能晚于已有记账记录的最早日期 {earliest_date.isoformat()}："
            "如需此后开始记账，请先冲销或调整启用日之前的凭证",
            422,
            {"startDate": new_start.isoformat(), "earliestEntryDate": earliest_date.isoformat()},
        )


async def update_company(user_id: str, company_id: str, updates: dict) -> Dict:
    await _ensure_db_ready()
    from services.industry_template_service import normalize_company_industry_payload

    normalized_updates = dict(updates)
    if any(key in updates for key in ("industry", "industryCode")):
        previous = await get_company(company_id)
        if previous is not None:
            industry_updates = {
                key: updates[key]
                for key in (
                    "industry",
                    "industryCode",
                    "industryTemplateCode",
                    "restrictedIndustry",
                )
                if key in updates
            }
            normalized_updates = {
                **updates,
                **(
                    await normalize_company_industry_payload(
                        industry_updates,
                        previous=previous,
                    )
                ),
            }
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT payload FROM auth_companies WHERE company_id = ? AND owner_user_id = ?",
            (company_id, user_id),
        )
        row = await cursor.fetchone()
        if not row:
            raise ValueError("主体不存在或无权操作")
        try:
            company = _json_object(row["payload"])
        except Exception as e:
            raise ValueError("主体数据损坏") from e

        if company.get("isDemo"):
            raise AccountingError(
                "DEMO_READONLY",
                "演示账套仅供体验，不能修改账套信息。需要正式记账请新建账套",
                403,
            )

        previous = dict(company)
        for key in [
            "name", "type", "taxpayerType", "startDate", "incorporationDate", "taxId",
            "restrictedIndustry", "industry", "industryCode",
            "industryTemplateVersion", "industryTemplateAppliedAt",
            "vatRate", "vatFilingCycle", "businessIncomeIitFilingCycle",
            "taxCollectionMethod", "onboardingType",
            # 注册地：决定跳转哪个省的电子税务局、社保费率口径。缺省不影响记账，
            # 因此允许为空，但一旦提交就按字符串存（前端只给固定选项）。
            "province", "city",
        ]:
            if key in normalized_updates:
                company[key] = normalized_updates[key]
        if "province" in normalized_updates or "city" in normalized_updates:
            company["province"] = str(company.get("province") or "").strip()
            company["city"] = str(company.get("city") or "").strip()
        if (
            any(key in updates for key in ("industry", "industryCode"))
            and not str(normalized_updates.get("industryCode") or "").strip()
            and not str(normalized_updates.get("industry") or "").strip()
        ):
            company.pop("industryTemplateVersion", None)
            company.pop("industryTemplateAppliedAt", None)
        # 只归一/校验本次提交的增值税字段：对存量 payload 整体重跑会让历史脏数据
        # 阻断任何无关字段的更新（如改名也 500）
        vat_update = {
            key: updates[key]
            for key in ("vatRate", "vatFilingCycle", "businessIncomeIitFilingCycle")
            if key in updates
        }
        if vat_update:
            company.update(_normalize_vat_fields(vat_update))
        if "name" in updates:
            company["name"] = str(company["name"]).strip()

        await _assert_start_date_not_before_entries(conn, company_id, company.get("startDate"))
        company["updated_at"] = _now_iso()
        await _update_company_payload(conn, company)
        await conn.commit()
        return company
    finally:
        await conn.close()
