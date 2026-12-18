# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""c4f8a2d6e9b1（补服务交付成本科目 5401003）的可移植性与幂等性测试。"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.pool import StaticPool

MIGRATION_PATH = (
    Path(__file__).resolve().parent.parent
    / "alembic"
    / "versions"
    / "c4f8a2d6e9b1_service_delivery_cost_account.py"
)

LEGACY_CHART_ACCOUNTS_DDL = """
CREATE TABLE chart_accounts (
  id TEXT PRIMARY KEY,
  company_id TEXT NOT NULL,
  code TEXT NOT NULL,
  name TEXT NOT NULL,
  parent_code TEXT,
  level INTEGER NOT NULL DEFAULT 1,
  category TEXT,
  type TEXT,
  normal_side TEXT,
  is_leaf INTEGER NOT NULL DEFAULT 1,
  is_system INTEGER NOT NULL DEFAULT 1,
  is_active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
)
"""


def _load_migration():
    spec = importlib.util.spec_from_file_location("migration_c4f8a2d6e9b1", MIGRATION_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _seed_company(conn, company_id: str) -> None:
    now = "2026-01-01T00:00:00+00:00"
    rows = [
        ("5401", "主营业务成本", None, "损益-费用类", "成本", "debit", 1),
        ("5401001", "主营业务成本-人力", "5401", "损益-费用类", "成本", "debit", 1),
        ("5401002", "主营业务成本-生产", "5401", "损益-费用类", "成本", "debit", 1),
    ]
    for code, name, parent, cat, typ, side, leaf in rows:
        conn.execute(
            sa.text(
                "INSERT INTO chart_accounts "
                "(id, company_id, code, name, parent_code, level, category, type, "
                " normal_side, is_leaf, is_system, is_active, created_at, updated_at) "
                "VALUES (:id, :cid, :code, :name, :parent, :level, :cat, :typ, "
                " :side, :leaf, 1, 1, :now, :now)"
            ),
            {
                "id": f"acct-{company_id}-{code}",
                "cid": company_id,
                "code": code,
                "name": name,
                "parent": parent,
                "level": 2 if parent else 1,
                "cat": cat,
                "typ": typ,
                "side": side,
                "leaf": leaf,
                "now": now,
            },
        )
    conn.commit()


def _accounts(conn, company_id: str) -> dict[str, sa.Row]:
    rows = conn.execute(
        sa.text(
            "SELECT code, name, parent_code, level, category, type, normal_side, "
            "is_leaf, is_system, is_active FROM chart_accounts WHERE company_id = :cid"
        ),
        {"cid": company_id},
    ).fetchall()
    return {row.code: row for row in rows}


def _run_upgrade(monkeypatch, conn) -> None:
    module = _load_migration()
    operations = Operations(MigrationContext.configure(conn))
    monkeypatch.setattr(module, "op", operations)
    module.upgrade()


@pytest.fixture
def legacy_conn():
    engine = sa.create_engine("sqlite://", poolclass=StaticPool)
    conn = engine.connect()
    try:
        conn.execute(sa.text(LEGACY_CHART_ACCOUNTS_DDL))
        conn.commit()
        yield conn
    finally:
        conn.close()
        engine.dispose()


def test_upgrade_inserts_service_delivery_cost_leaf(legacy_conn, monkeypatch):
    _seed_company(legacy_conn, "c-legacy")
    _run_upgrade(monkeypatch, legacy_conn)

    accounts = _accounts(legacy_conn, "c-legacy")
    sdc = accounts["5401003"]
    assert sdc.name == "主营业务成本-服务交付"
    assert sdc.parent_code == "5401"
    assert sdc.level == 2
    assert sdc.is_leaf == 1 and sdc.is_system == 1 and sdc.is_active == 1
    assert sdc.normal_side == "debit"


def test_upgrade_is_idempotent_and_preserves_disabled_row(legacy_conn, monkeypatch):
    _seed_company(legacy_conn, "c-legacy")
    _run_upgrade(monkeypatch, legacy_conn)
    legacy_conn.execute(
        sa.text("UPDATE chart_accounts SET is_active = 0 WHERE company_id = :cid AND code = '5401003'"),
        {"cid": "c-legacy"},
    )
    legacy_conn.commit()

    _run_upgrade(monkeypatch, legacy_conn)
    accounts = _accounts(legacy_conn, "c-legacy")
    assert accounts["5401003"].is_active == 0
    assert accounts["5401003"].name == "主营业务成本-服务交付"
