# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""c9e1b3d5f7a2（invoices.rebook_payload）迁移测试。

防御点：
- 旧表无列时 upgrade 增加可空 JSON 列，存量发票行不丢；
- upgrade 幂等；
- downgrade 删除列后发票行仍保留，可再次 upgrade。
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.pool import StaticPool

MIGRATION_PATH = (
    Path(__file__).resolve().parent.parent
    / "alembic"
    / "versions"
    / "c9e1b3d5f7a2_invoice_rebook_payload.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("migration_c9e1b3d5f7a2", MIGRATION_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_conn():
    """迁移前形态：invoices 尚无 rebook_payload，保留一张历史发票。"""
    engine = sa.create_engine("sqlite://", poolclass=StaticPool)
    conn = engine.connect()
    conn.execute(
        sa.text(
            "CREATE TABLE invoices ("
            "id VARCHAR(128) PRIMARY KEY, "
            "company_id VARCHAR(128) NOT NULL, "
            "entry_id VARCHAR(128), "
            "invoice_number VARCHAR(64) NOT NULL DEFAULT ''"
            ")"
        )
    )
    conn.execute(
        sa.text(
            "INSERT INTO invoices (id, company_id, invoice_number) "
            "VALUES ('inv-seed-1', 'c1', 'INV-SEED-1')"
        )
    )
    conn.commit()
    return engine, conn


def _run(monkeypatch, conn, direction: str) -> None:
    module = _load_migration()
    operations = Operations(MigrationContext.configure(conn))
    monkeypatch.setattr(module, "op", operations)
    getattr(module, direction)()
    conn.commit()


def _columns(conn) -> set[str]:
    return {column["name"] for column in sa.inspect(conn).get_columns("invoices")}


def test_upgrade_adds_nullable_payload_and_is_idempotent(monkeypatch):
    _engine, conn = _make_conn()
    _run(monkeypatch, conn, "upgrade")
    _run(monkeypatch, conn, "upgrade")

    columns = {column["name"]: column for column in sa.inspect(conn).get_columns("invoices")}
    assert "rebook_payload" in columns
    assert columns["rebook_payload"]["nullable"] is True

    conn.execute(
        sa.text(
            "UPDATE invoices SET rebook_payload = :payload WHERE id = 'inv-seed-1'"
        ),
        {"payload": '{"originalEntryId": "entry-1"}'},
    )
    conn.commit()
    stored = conn.execute(
        sa.text("SELECT rebook_payload FROM invoices WHERE id = 'inv-seed-1'")
    ).scalar_one()
    assert "entry-1" in stored


def test_downgrade_drops_column_but_keeps_invoice_rows(monkeypatch):
    _engine, conn = _make_conn()
    _run(monkeypatch, conn, "upgrade")
    _run(monkeypatch, conn, "downgrade")

    assert "rebook_payload" not in _columns(conn)
    row = conn.execute(
        sa.text("SELECT invoice_number FROM invoices WHERE id = 'inv-seed-1'")
    ).fetchone()
    assert row.invoice_number == "INV-SEED-1"

    _run(monkeypatch, conn, "upgrade")
    assert "rebook_payload" in _columns(conn)
    assert conn.execute(sa.text("SELECT COUNT(*) FROM invoices")).scalar() == 1
