# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""系统默认分类播种回归测试。"""
from __future__ import annotations

import hashlib

import pytest

from services.account_mapper import CATEGORY_TO_ACCOUNT
from services.category_service import (
    _system_category_id,
    list_categories,
)


def test_system_category_ids_are_stable_and_unique():
    """分类 id 不能依赖进程随机盐 hash，且同一公司全部系统分类 id 必须唯一。"""
    company_id = "c-category-seed"
    ids = [_system_category_id(company_id, name) for name in CATEGORY_TO_ACCOUNT]
    assert len(ids) == len(set(ids))

    name = "主营业务收入"
    expected_digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:12]
    assert _system_category_id(company_id, name) == f"sys-{company_id}-{expected_digest}"


@pytest.mark.asyncio
async def test_seed_system_categories_inserts_all_and_is_idempotent():
    company_id = "c-category-seed-idempotent"
    expected_names = set(CATEGORY_TO_ACCOUNT)

    first = await list_categories(company_id)
    second = await list_categories(company_id)

    assert {row["name"] for row in first} == expected_names
    assert len(first) == len(expected_names)
    assert [row["id"] for row in second] == [row["id"] for row in first]
