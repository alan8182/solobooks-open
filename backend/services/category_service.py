# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""Category persistence service (async SQLite)."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from services.database import get_conn
from services.account_mapper import (
    CATEGORY_TO_ACCOUNT,
    GROUP_ORDER,
    category_group,
    is_alias_category,
)

# Direction lookup — every category in CATEGORY_TO_ACCOUNT must be mapped.
_DIRECTION_MAP = {
    # ── 收入类 ──
    "主营业务收入": "income", "其他业务收入": "income", "营业外收入": "income",
    "非流动资产处置净收益": "income", "政府补助": "income", "捐赠收益": "income", "盘盈收益": "income",
    "利息收入": "income",
    "往来退款": "income",

    # ── 资本与往来 / 资产负债表科目 ──
    "股东投入": "owner_transfer", "资本公积": "owner_transfer",
    "股东垫付": "owner_transfer", "股东取现": "owner_transfer", "经营所得个税缴纳": "owner_transfer",
    "股东垫付报销": "owner_transfer", "员工垫付报销": "owner_transfer",
    "其他应收款": "owner_transfer", "其他应付款": "owner_transfer", "往来款": "owner_transfer",
    "老板投入": "owner_transfer", "老板垫付": "owner_transfer", "老板取现": "owner_transfer",
    "微信支付结算": "owner_transfer", "支付宝结算": "owner_transfer",
    "其他平台结算": "owner_transfer", "平台提现结算": "owner_transfer",

    # ── 支出类（不在以上两组的全部默认为支出）──
}

# 可在多个方向下使用的科目（校验时不强制方向）
_ANY_DIRECTION_CATEGORIES = {"股东垫付", "员工垫付", "微信支付结算", "支付宝结算", "其他平台结算", "平台提现结算"}

_DEFAULT_SORT = {
    "income": 0, "owner_transfer": 100, "expense": 200,
}


def _cat_direction(name: str) -> str:
    """返回分类的默认方向（seed/sort 用，未知默认 expense）。"""
    return _DIRECTION_MAP.get(name, "expense")


def _cat_bound_direction(name: str) -> Optional[str]:
    """返回分类的强制方向；未映射返回 None 表示不限制。"""
    return _DIRECTION_MAP.get(name)


def _cat_allows_any_direction(name: str) -> bool:
    return name in _ANY_DIRECTION_CATEGORIES


def _cat_sort(name: str, base: int) -> int:
    # Establish more refined ordering within expense categories
    order = [
        "原材料采购", "商品采购", "生产成本", "研发支出-费用化支出", "人力成本", "员工福利费",
        "差旅费", "办公费", "业务招待费", "推广费",
        "租金物业", "运费及物流", "水电通讯费", "信息技术服务费",
        "银行及金融手续费", "税费缴纳", "个税代缴", "所得税费用",
        "固定资产", "设备采购", "无形资产", "预付账款",
        "营业外支出", "其他支出",
    ]
    try:
        return base + order.index(name)
    except ValueError:
        return base + 999


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _system_category_id(company_id: str, name: str) -> str:
    """系统分类稳定主键：不依赖 Python 进程随机盐 hash，避免批量播种时意外撞 id。"""
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:12]
    return f"sys-{company_id}-{digest}"


async def _ensure_schema() -> None:
    conn = await get_conn()
    try:
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS categories ("
            "  id TEXT PRIMARY KEY,"
            "  company_id TEXT NOT NULL,"
            "  name TEXT NOT NULL,"
            "  direction TEXT NOT NULL,"
            "  parent_id TEXT,"
            "  sort_order INTEGER NOT NULL DEFAULT 0,"
            "  is_system INTEGER NOT NULL DEFAULT 0,"
            "  is_active INTEGER NOT NULL DEFAULT 1,"
            "  created_at TEXT NOT NULL,"
            "  updated_at TEXT NOT NULL"
            ")"
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_categories_company ON categories(company_id)"
        )
        await conn.commit()
    finally:
        await conn.close()


async def _seed_system_categories(company_id: str) -> None:
    """Insert system default categories for a company if none exist."""
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT COUNT(*) AS cnt FROM categories WHERE company_id = ?", (company_id,)
        )
        row = await cursor.fetchone()
        if row["cnt"] > 0:
            # 补齐可能缺失的系统分类（针对老公司账本）
            now = _now_iso()
            for name, info in CATEGORY_TO_ACCOUNT.items():
                cursor_check = await conn.execute(
                    "SELECT id FROM categories WHERE company_id = ? AND name = ?", (company_id, name)
                )
                if await cursor_check.fetchone():
                    continue
                direction = info.get("accountType", "损益-费用")
                cat_dir = _cat_direction(name)
                sort_order = _cat_sort(name, _DEFAULT_SORT.get(cat_dir, 200))
                cid = _system_category_id(company_id, name)
                await conn.execute(
                    "INSERT INTO categories (id, company_id, name, direction, parent_id, sort_order, is_system, is_active, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, None, ?, 1, 1, ?, ?)",
                    (cid, company_id, name, cat_dir, sort_order, now, now)
                )
            await conn.commit()
            return

        now = _now_iso()
        seen = set()
        rows = []
        for name, info in CATEGORY_TO_ACCOUNT.items():
            if name in seen:
                continue
            seen.add(name)
            direction = info.get("accountType", "损益-费用")
            cat_dir = _cat_direction(name)
            sort_order = _cat_sort(name, _DEFAULT_SORT.get(cat_dir, 200))
            cid = _system_category_id(company_id, name)
            rows.append((
                cid, company_id, name, cat_dir,
                None, sort_order, 1, 1, now, now,
            ))

        if rows:
            await conn.executemany(
                "INSERT INTO categories (id, company_id, name, direction, parent_id, sort_order, is_system, is_active, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            await conn.commit()
    finally:
        await conn.close()


async def _ensure_db_ready(company_id: str) -> None:
    await _ensure_schema()
    await _seed_system_categories(company_id)


async def list_categories(company_id: str) -> List[Dict[str, Any]]:
    await _ensure_db_ready(company_id)
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "SELECT * FROM categories WHERE company_id = ? AND is_active = 1 ORDER BY sort_order ASC, name ASC",
            (company_id,),
        )
        rows = await cursor.fetchall()
        return [dict(r) for r in rows]
    finally:
        await conn.close()


async def create_category(company_id: str, name: str, direction: str, parent_id: Optional[str] = None, sort_order: int = 0) -> Dict[str, Any]:
    await _ensure_db_ready(company_id)
    conn = await get_conn()
    try:
        now = _now_iso()
        cid = f"cat-{company_id}-{int(datetime.now(timezone.utc).timestamp() * 1000)}"
        await conn.execute(
            "INSERT INTO categories (id, company_id, name, direction, parent_id, sort_order, is_system, is_active, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 0, 1, ?, ?)",
            (cid, company_id, name, direction, parent_id, sort_order, now, now),
        )
        await conn.commit()
        cursor = await conn.execute("SELECT * FROM categories WHERE id = ?", (cid,))
        row = await cursor.fetchone()
        return dict(row) if row else {}
    finally:
        await conn.close()


async def update_category(company_id: str, category_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    await _ensure_db_ready(company_id)
    conn = await get_conn()
    try:
        fields = []
        values = []
        for key in ("name", "direction", "parent_id", "sort_order", "is_active"):
            if key in updates and updates[key] is not None:
                fields.append(f"{key} = ?")
                values.append(updates[key])
        if not fields:
            return None
        fields.append("updated_at = ?")
        values.append(_now_iso())
        values.extend([category_id, company_id])
        await conn.execute(
            f"UPDATE categories SET {', '.join(fields)} WHERE id = ? AND company_id = ?",
            values,
        )
        await conn.commit()
        cursor = await conn.execute("SELECT * FROM categories WHERE id = ?", (category_id,))
        row = await cursor.fetchone()
        return dict(row) if row else None
    finally:
        await conn.close()


async def delete_category(company_id: str, category_id: str) -> bool:
    await _ensure_db_ready(company_id)
    conn = await get_conn()
    try:
        cursor = await conn.execute(
            "DELETE FROM categories WHERE id = ? AND company_id = ? AND is_system = 0",
            (category_id, company_id),
        )
        await conn.commit()
        return cursor.rowcount > 0
    finally:
        await conn.close()


def list_account_mapping() -> List[Dict[str, Any]]:
    """下发「分类 → 科目」权威映射（单一来源：account_mapper.CATEGORY_TO_ACCOUNT）。"""
    group_rank = {name: idx * 100 for idx, name in enumerate(GROUP_ORDER)}
    return [
        {
            "category": name,
            "direction": _cat_direction(name),
            "accountCode": info.get("accountCode"),
            "accountName": info.get("accountName"),
            "accountType": info.get("accountType", ""),
            "group": category_group(name),
            "isAlias": is_alias_category(name),
            "sortOrder": group_rank.get(category_group(name), 900) + index,
        }
        for index, (name, info) in enumerate(CATEGORY_TO_ACCOUNT.items())
    ]


# ── 模糊分类组 ──
# 这些分类在银行流水层面不可判定：正确科目取决于账外事实（认缴进度、缴款
# 性质、合同条款），同一附言未必每次同科目。前端在置信度不足时展开组内候选
# 交由用户选择，且组内分类禁止沉淀自动入账规则（见 confirm_suggestion）。
AMBIGUITY_GROUPS: Dict[str, List[str]] = {
    "股东投入": ["股东投入", "资本公积", "股东垫付"],
    "资本公积": ["股东投入", "资本公积", "股东垫付"],
    "股东垫付": ["股东投入", "资本公积", "股东垫付"],
    "主营业务收入": ["主营业务收入", "其他业务收入", "营业外收入"],
    "其他业务收入": ["主营业务收入", "其他业务收入", "营业外收入"],
    "营业外收入": ["主营业务收入", "其他业务收入", "营业外收入"],
    # 其他支出（管理费用-其他）只对支出方向有意义，前端按流水方向过滤后再展示
    "往来款": ["往来款", "主营业务收入", "营业外收入", "其他支出"],
    # 财税库行/金库通用扣款通道（如「税费社保」）无法仅凭摘要区分正常缴税、社保、
    # 个税代缴、罚款、滞纳金或所得税——社保费自 2020 年起由税务代收，摘要与
    # 增值税缴款完全同形，没有「社保」字样也必须让用户能选到正确去向。
    "税费缴纳": ["税费缴纳", "社保公积金", "个税代缴", "罚款支出", "税收滞纳金", "所得税费用"],
}


def get_ambiguity_group(category: str) -> List[str]:
    """返回该分类所属模糊组的完整候选；非模糊分类返回空列表。"""
    return list(AMBIGUITY_GROUPS.get(str(category or "").strip(), []))


def is_ambiguity_category(category: str) -> bool:
    return str(category or "").strip() in AMBIGUITY_GROUPS


def get_ambiguity_groups() -> Dict[str, List[str]]:
    """全量模糊组（随 /account-mapping 下发，与前端 chips 同源）。"""
    return {name: list(members) for name, members in AMBIGUITY_GROUPS.items()}
