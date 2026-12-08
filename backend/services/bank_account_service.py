# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""对公银行账户档案服务（人民币多账户 MVP）。

核心口径：
- 仅单账户公司零感知：首次导流水时按需创建「默认对公账户」，前端仅在活跃账户 >= 2 时展开选卡与筛选；
- 期中建账从旧代账导入期初余额表时，可一键同步多张卡的档案及 opening_balance（用于首月衔接与沉睡户兜底）；
- 停用账户前要求当前余额归零，防止仍持有资金的账户被隐藏导致 1002 汇总对账缺口。
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from core.money import ZERO, money, money_text
from db.models import BankAccount
from db.session import session_scope

ACCOUNT_TYPES = ("basic", "general", "personal_biz")
_DEFAULT_PLACEHOLDER_NAME = "默认对公账户"
_BALANCE_TOLERANCE = Decimal("0.01")


def normalize_account_no(value: Any) -> str:
    """去除空格/短横线等格式字符，保留数字与大写字母，便于跨银行导出比对。"""
    raw = str(value or "").strip()
    if not raw:
        return ""
    return re.sub(r"[\s\-_]+", "", raw).upper()


def account_no_last4(value: Any) -> str:
    """提取账号后 4 位数字（不足 4 位返回归一化原串）。"""
    norm = normalize_account_no(value)
    digits = re.sub(r"\D", "", norm)
    if len(digits) >= 4:
        return digits[-4:]
    return norm[-4:] if len(norm) >= 4 else norm


def serialize_bank_account(model: BankAccount) -> dict[str, Any]:
    norm_no = normalize_account_no(model.account_no)
    return {
        "id": model.id,
        "companyId": model.company_id,
        "name": model.name,
        "bankName": model.bank_name or "",
        "accountNo": norm_no,
        "accountNoLast4": account_no_last4(norm_no),
        "accountType": model.account_type or "general",
        "openingBalance": float(money(model.opening_balance)),
        "openingBalanceText": money_text(model.opening_balance),
        "isDefault": bool(model.is_default),
        "isActive": bool(model.is_active),
        "note": model.note or "",
        "createdAt": model.created_at.isoformat() if model.created_at else "",
        "updatedAt": model.updated_at.isoformat() if model.updated_at else "",
    }


def _parse_opening_balance(value: Any) -> Decimal:
    if value in (None, ""):
        return ZERO
    try:
        return money(value)
    except Exception as exc:
        raise ValueError(f"期初余额格式不合法：{value!r}") from exc


def _validate_account_type(
    value: Any,
    *,
    default: str = "general",
    allow_personal_biz: bool = False,
) -> str:
    text_val = str(value or "").strip().lower() or default
    if text_val not in ACCOUNT_TYPES:
        raise ValueError("账户类型仅支持 basic（基本户）、general（一般户）或 personal_biz（经营专用个人卡）")
    if text_val == "personal_biz" and not allow_personal_biz:
        raise ValueError("有限责任公司仅支持 basic（基本户）或 general（一般户），不支持将个人卡设为对公银行账户")
    return text_val


async def _allow_personal_biz_account(session: AsyncSession, company_id: str) -> bool:
    from db.models import Company
    from services.company_entity_service import normalize_entity_type, pays_corporate_income_tax

    row = await session.get(Company, company_id)
    payload = row.payload if row is not None and isinstance(row.payload, dict) else {}
    entity_type = normalize_entity_type(payload.get("type"))
    return not pays_corporate_income_tax(entity_type)


async def _clear_other_defaults(
    session: AsyncSession,
    company_id: str,
    keep_id: str | None = None,
) -> None:
    rows = (
        await session.execute(
            select(BankAccount).where(
                BankAccount.company_id == company_id,
                BankAccount.is_default.is_(True),
            )
        )
    ).scalars().all()
    for row in rows:
        if keep_id is None or row.id != keep_id:
            row.is_default = False
    await session.flush()


async def _list_models(
    session: AsyncSession,
    company_id: str,
    *,
    include_inactive: bool = False,
) -> list[BankAccount]:
    stmt = select(BankAccount).where(BankAccount.company_id == company_id)
    if not include_inactive:
        stmt = stmt.where(BankAccount.is_active.is_(True))
    stmt = stmt.order_by(
        BankAccount.is_active.desc(),
        BankAccount.is_default.desc(),
        BankAccount.created_at.asc(),
        BankAccount.id.asc(),
    )
    return list((await session.execute(stmt)).scalars().all())


async def list_bank_accounts(
    company_id: str,
    *,
    include_inactive: bool = False,
    session: AsyncSession | None = None,
) -> list[dict[str, Any]]:
    if session is not None:
        rows = await _list_models(session, company_id, include_inactive=include_inactive)
        return [serialize_bank_account(r) for r in rows]
    async with session_scope() as scoped:
        rows = await _list_models(scoped, company_id, include_inactive=include_inactive)
        return [serialize_bank_account(r) for r in rows]


async def ensure_default_bank_account(
    company_id: str,
    *,
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    """确保公司至少有一条启用且设为默认的对公银行账户，并返回其序列化结果。"""
    async def _run(s: AsyncSession) -> dict[str, Any]:
        active = await _list_models(s, company_id, include_inactive=False)
        for row in active:
            if row.is_default:
                return serialize_bank_account(row)
        if active:
            first = active[0]
            first.is_default = True
            first.updated_at = datetime.now(timezone.utc)
            await s.flush()
            return serialize_bank_account(first)

        created = BankAccount(
            id=f"ba-{uuid4().hex[:12]}",
            company_id=company_id,
            name=_DEFAULT_PLACEHOLDER_NAME,
            bank_name="",
            account_no="",
            account_type="basic",
            opening_balance=ZERO,
            is_default=True,
            is_active=True,
            note="",
        )
        s.add(created)
        await s.flush()
        return serialize_bank_account(created)

    if session is not None:
        return await _run(session)
    async with session_scope() as scoped:
        return await _run(scoped)


async def resolve_bank_account_id(
    company_id: str,
    requested_account_id: str | None = None,
    *,
    session: AsyncSession | None = None,
) -> str:
    """校验传入账户属于本公司且处于启用状态；未传则回落到默认账户。"""
    req_id = str(requested_account_id or "").strip()

    async def _run(s: AsyncSession) -> str:
        if req_id:
            row = (
                await s.execute(
                    select(BankAccount).where(
                        BankAccount.company_id == company_id,
                        BankAccount.id == req_id,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                raise ValueError("指定的对公银行账户不存在")
            if not row.is_active:
                raise ValueError(f"银行账户「{row.name}」已停用，不能继续导入流水")
            return row.id
        default_acct = await ensure_default_bank_account(company_id, session=s)
        return str(default_acct["id"])

    if session is not None:
        return await _run(session)
    async with session_scope() as scoped:
        return await _run(scoped)


async def create_bank_account(
    company_id: str,
    *,
    name: str,
    bank_name: str = "",
    account_no: str = "",
    account_type: str = "general",
    opening_balance: Any = ZERO,
    is_default: bool = False,
    note: str = "",
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    clean_name = str(name or "").strip()
    if not clean_name:
        raise ValueError("请填写银行账户名称（如「招商银行基本户」）")
    clean_bank = str(bank_name or "").strip()
    clean_no = normalize_account_no(account_no)
    clean_opening = _parse_opening_balance(opening_balance)
    clean_note = str(note or "").strip()

    async def _run(s: AsyncSession) -> dict[str, Any]:
        allow_personal_biz = await _allow_personal_biz_account(s, company_id)
        clean_type = _validate_account_type(account_type, allow_personal_biz=allow_personal_biz)
        active = await _list_models(s, company_id, include_inactive=False)
        if any(row.name.strip() == clean_name for row in active):
            raise ValueError(f"已存在同名启用账户「{clean_name}」，请换一个名称区分")
        make_default = bool(is_default) or len(active) == 0
        if make_default and active:
            await _clear_other_defaults(s, company_id)

        model = BankAccount(
            id=f"ba-{uuid4().hex[:12]}",
            company_id=company_id,
            name=clean_name,
            bank_name=clean_bank,
            account_no=clean_no,
            account_type="basic" if (len(active) == 0 and not account_type) else clean_type,
            opening_balance=clean_opening,
            is_default=make_default,
            is_active=True,
            note=clean_note,
        )
        s.add(model)
        await s.flush()
        return serialize_bank_account(model)

    if session is not None:
        return await _run(session)
    async with session_scope() as scoped:
        return await _run(scoped)


async def update_bank_account(
    company_id: str,
    account_id: str,
    *,
    name: str | None = None,
    bank_name: str | None = None,
    account_no: str | None = None,
    account_type: str | None = None,
    opening_balance: Any = None,
    is_default: bool | None = None,
    note: str | None = None,
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    async def _run(s: AsyncSession) -> dict[str, Any]:
        model = (
            await s.execute(
                select(BankAccount).where(
                    BankAccount.company_id == company_id,
                    BankAccount.id == account_id,
                )
            )
        ).scalar_one_or_none()
        if model is None:
            raise ValueError("银行账户不存在")

        if name is not None:
            clean_name = str(name).strip()
            if not clean_name:
                raise ValueError("银行账户名称不能为空")
            dup = (
                await s.execute(
                    select(BankAccount).where(
                        BankAccount.company_id == company_id,
                        BankAccount.id != account_id,
                        BankAccount.is_active.is_(True),
                        BankAccount.name == clean_name,
                    )
                )
            ).scalar_one_or_none()
            if dup is not None:
                raise ValueError(f"已存在同名启用账户「{clean_name}」")
            model.name = clean_name

        if bank_name is not None:
            model.bank_name = str(bank_name).strip()
        if account_no is not None:
            model.account_no = normalize_account_no(account_no)
        if account_type is not None:
            if account_type == model.account_type:
                # 主体后来从个体户/个独切回有限公司时，允许继续编辑存量经营专卡的名称/备注等字段
                model.account_type = _validate_account_type(account_type, allow_personal_biz=True)
            else:
                allow_personal_biz = await _allow_personal_biz_account(s, company_id)
                model.account_type = _validate_account_type(account_type, allow_personal_biz=allow_personal_biz)
        if opening_balance is not None:
            model.opening_balance = _parse_opening_balance(opening_balance)
        if note is not None:
            model.note = str(note).strip()
        if is_default is True:
            if not model.is_active:
                raise ValueError("已停用的账户不能设为默认账户")
            await _clear_other_defaults(s, company_id, keep_id=model.id)
            model.is_default = True
        elif is_default is False and model.is_default:
            # 若关闭默认，确保同公司还有其他默认账户；否则拒绝取消唯一默认
            others = [
                r for r in await _list_models(s, company_id, include_inactive=False)
                if r.id != model.id
            ]
            if not others:
                raise ValueError("至少需要保留一个默认对公账户")
            model.is_default = False
            await s.flush()
            others[0].is_default = True

        model.updated_at = datetime.now(timezone.utc)
        await s.flush()
        return serialize_bank_account(model)

    if session is not None:
        return await _run(session)
    async with session_scope() as scoped:
        return await _run(scoped)


async def deactivate_bank_account(
    company_id: str,
    account_id: str,
    *,
    latest_balance: Decimal,
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    """停用已销户/不再使用的对公银行账户（停用前要求余额归零，防 1002 汇总缺口）。"""
    bal = money(latest_balance)
    if abs(bal) > _BALANCE_TOLERANCE:
        raise ValueError(
            f"该账户当前余额为 ¥{money_text(bal)}，请先核对结清或划转至 0.00 元后再停用，"
            "以免影响 1002 银行存款汇总对账。"
        )

    async def _run(s: AsyncSession) -> dict[str, Any]:
        model = (
            await s.execute(
                select(BankAccount).where(
                    BankAccount.company_id == company_id,
                    BankAccount.id == account_id,
                )
            )
        ).scalar_one_or_none()
        if model is None:
            raise ValueError("银行账户不存在")
        if not model.is_active:
            return serialize_bank_account(model)

        others = [
            r for r in await _list_models(s, company_id, include_inactive=False)
            if r.id != model.id
        ]
        if not others:
            raise ValueError("至少需要保留一个启用中的对公银行账户")

        was_default = bool(model.is_default)
        model.is_default = False
        model.is_active = False
        model.updated_at = datetime.now(timezone.utc)
        await s.flush()

        if was_default:
            others[0].is_default = True
            others[0].updated_at = datetime.now(timezone.utc)
            await s.flush()
        return serialize_bank_account(model)

    if session is not None:
        return await _run(session)
    async with session_scope() as scoped:
        return await _run(scoped)


async def _account_statement_count(session: AsyncSession, company_id: str, account_id: str) -> int:
    try:
        res = await session.execute(
            text(
                "SELECT COUNT(1) FROM bank_statements "
                "WHERE company_id = :cid AND bank_account_id = :aid"
            ),
            {"cid": company_id, "aid": account_id},
        )
        return int(res.scalar() or 0)
    except Exception:
        return 0


async def get_bank_account_latest_balance(
    company_id: str,
    account_id: str,
    *,
    as_of_month: str | None = None,
    session: AsyncSession | None = None,
) -> Decimal:
    """获取某对公账户的最新余额（优先截至目标月的最后一笔流水余额，无流水回落至期初余额）。"""
    from services.bank_service import _order_statements_chronologically, safe_money

    async def _run(s: AsyncSession) -> Decimal:
        model = (
            await s.execute(
                select(BankAccount).where(
                    BankAccount.company_id == company_id,
                    BankAccount.id == account_id,
                )
            )
        ).scalar_one_or_none()
        opening = money(model.opening_balance) if model is not None else ZERO
        try:
            params: dict[str, Any] = {"cid": company_id, "aid": account_id}
            where = "WHERE company_id = :cid AND bank_account_id = :aid"
            if as_of_month:
                where += " AND substr(transaction_date, 1, 7) <= :month"
                params["month"] = as_of_month
            rows = (
                await s.execute(
                    text(
                        "SELECT id, transaction_date, amount, balance, created_at, source_row_index "
                        f"FROM bank_statements {where}"
                    ),
                    params,
                )
            ).mappings().all()
        except Exception:
            rows = []
        if not rows:
            return opening
        ordered = _order_statements_chronologically([dict(r) for r in rows])
        return safe_money(ordered[-1].get("balance"))

    if session is not None:
        return await _run(session)
    async with session_scope() as scoped:
        return await _run(scoped)


async def sync_bank_accounts_from_opening(
    company_id: str,
    accounts: list[dict[str, Any]],
    *,
    session: AsyncSession | None = None,
) -> list[dict[str, Any]]:
    """期中建账（旧代账余额表导入）一键同步多对公银行账户档案与期初余额（幂等）。

    规则：
    - 若当前仅有一条空壳「默认对公账户」（无账号、无流水），复用它承接第一个导入账户，避免遗留僵尸户；
    - 已有活跃账户按账号（完整号或同银行同尾号）或名称去重更新 opening_balance，不重复建档；
    - 确保恰好有一条活跃账户为 is_default=True。
    """
    cleaned: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for raw in accounts or []:
        name = str(raw.get("name") or "").strip()
        if not name or name in seen_names:
            continue
        seen_names.add(name)
        cleaned.append({
            "name": name,
            "bank_name": str(raw.get("bankName") or raw.get("bank_name") or "").strip(),
            "account_no": normalize_account_no(raw.get("accountNo") or raw.get("account_no") or ""),
            "account_type": _validate_account_type(
                raw.get("accountType") or raw.get("account_type") or ("basic" if not cleaned else "general")
            ),
            "opening_balance": _parse_opening_balance(
                raw.get("openingBalance") if raw.get("openingBalance") is not None else raw.get("opening_balance")
            ),
            "note": str(raw.get("note") or "").strip(),
        })
    if not cleaned:
        return await list_bank_accounts(company_id, session=session)

    async def _run(s: AsyncSession) -> list[dict[str, Any]]:
        existing = await _list_models(s, company_id, include_inactive=False)
        placeholder: BankAccount | None = None
        if (
            len(existing) == 1
            and existing[0].name == _DEFAULT_PLACEHOLDER_NAME
            and not normalize_account_no(existing[0].account_no)
            and await _account_statement_count(s, company_id, existing[0].id) == 0
        ):
            placeholder = existing[0]

        def _find_match(item: dict[str, Any]) -> BankAccount | None:
            item_no = item["account_no"]
            item_last4 = account_no_last4(item_no)
            for row in existing:
                row_no = normalize_account_no(row.account_no)
                if item_no and row_no and item_no == row_no:
                    return row
                if row.name.strip() == item["name"]:
                    return row
                if (
                    item_last4
                    and len(item_last4) == 4
                    and account_no_last4(row_no) == item_last4
                    and item["bank_name"]
                    and row.bank_name
                    and item["bank_name"] == row.bank_name
                ):
                    return row
            return None

        now = datetime.now(timezone.utc)
        for idx, item in enumerate(cleaned):
            matched = _find_match(item)
            if matched is None and idx == 0 and placeholder is not None:
                matched = placeholder
                placeholder = None

            if matched is not None:
                matched.name = item["name"]
                if item["bank_name"]:
                    matched.bank_name = item["bank_name"]
                if item["account_no"]:
                    matched.account_no = item["account_no"]
                matched.opening_balance = item["opening_balance"]
                if item["note"]:
                    matched.note = item["note"]
                matched.updated_at = now
            else:
                has_default = any(row.is_default for row in existing)
                created = BankAccount(
                    id=f"ba-{uuid4().hex[:12]}",
                    company_id=company_id,
                    name=item["name"],
                    bank_name=item["bank_name"],
                    account_no=item["account_no"],
                    account_type=item["account_type"],
                    opening_balance=item["opening_balance"],
                    is_default=not has_default,
                    is_active=True,
                    note=item["note"] or "期初余额表导入自动创建",
                )
                s.add(created)
                existing.append(created)
            await s.flush()

        # 保证有且仅有一个默认账户
        active = await _list_models(s, company_id, include_inactive=False)
        defaults = [r for r in active if r.is_default]
        if not defaults and active:
            active[0].is_default = True
            await s.flush()
        elif len(defaults) > 1:
            await _clear_other_defaults(s, company_id, keep_id=defaults[0].id)

        return [serialize_bank_account(r) for r in await _list_models(s, company_id, include_inactive=False)]

    if session is not None:
        return await _run(session)
    async with session_scope() as scoped:
        return await _run(scoped)


def match_bank_account_by_number(
    accounts: list[dict[str, Any]],
    raw_account_no: str,
    raw_bank_name: str = "",
) -> dict[str, Any] | None:
    """根据网银流水里的己方账号 / 开户行匹配启用账户。"""
    norm_no = normalize_account_no(raw_account_no)
    last4 = account_no_last4(norm_no)
    clean_bank = str(raw_bank_name or "").strip()
    active = [a for a in accounts if a.get("isActive", True)]
    if not active:
        return None
    if norm_no:
        for acct in active:
            acct_no = normalize_account_no(acct.get("accountNo"))
            if acct_no and (acct_no == norm_no or (len(acct_no) >= 6 and (acct_no in norm_no or norm_no in acct_no))):
                return acct
    if len(last4) == 4:
        last4_hits = [
            acct for acct in active
            if account_no_last4(acct.get("accountNo")) == last4
            or last4 in str(acct.get("name") or "")
        ]
        if len(last4_hits) == 1:
            return last4_hits[0]
        if len(last4_hits) > 1 and clean_bank:
            narrowed = [a for a in last4_hits if a.get("bankName") and a["bankName"] in clean_bank]
            if len(narrowed) == 1:
                return narrowed[0]
    if clean_bank:
        bank_hits = [
            acct for acct in active
            if (acct.get("bankName") and acct["bankName"] in clean_bank)
            or (acct.get("name") and acct["name"] in clean_bank)
        ]
        if len(bank_hits) == 1:
            return bank_hits[0]
    return None
