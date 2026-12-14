# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""工资模块空库建表回归：唯一索引必须在补 id_card_no 列之后创建。

根因：``_ensure_schema`` 过去先对 ``employees(company_id, id_card_no)`` 建唯一索引，
再执行增量列 ALTER。空库初始建表不含 ``id_card_no``，会直接报
``no such column: id_card_no``（2026-12-09 单独运行工资相关用例时暴露）。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import aiosqlite

from services import salary_service


async def test_ensure_schema_creates_id_card_index_after_column_on_fresh_db(
    tmp_path: Path, monkeypatch
) -> None:
    db_path = tmp_path / "salary-fresh.db"

    async def _fresh_conn() -> aiosqlite.Connection:
        return await aiosqlite.connect(db_path)

    monkeypatch.setattr(salary_service, "get_conn", _fresh_conn)

    await salary_service._ensure_schema()

    with sqlite3.connect(db_path) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(employees)")}
        indexes = {row[1] for row in conn.execute("PRAGMA index_list(employees)")}
    assert "id_card_no" in columns
    assert "uq_employees_company_idcard_nonempty" in indexes
