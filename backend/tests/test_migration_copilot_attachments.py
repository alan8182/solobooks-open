# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""b3d5f7a9c1e2（copilot_attachments 表）迁移测试。

防御点：
- 建表幂等：重复 upgrade 不报错；
- 唯一键 (company_id, content_sha256) 生效；
- downgrade 可回滚，回滚后可重新 upgrade。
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
    / "b3d5f7a9c1e2_copilot_attachments.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("migration_b3d5f7a9c1e2", MIGRATION_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_conn():
    engine = sa.create_engine("sqlite://", poolclass=StaticPool)
    conn = engine.connect()
    conn.execute(
        sa.text(
            "CREATE TABLE auth_companies ("
            " company_id VARCHAR(128) PRIMARY KEY,"
            " owner_user_id VARCHAR(128) NOT NULL"
            ")"
        )
    )
    conn.execute(sa.text("INSERT INTO auth_companies (company_id, owner_user_id) VALUES ('c1', 'u1')"))
    conn.commit()
    return engine, conn


def _run(monkeypatch, conn, direction: str) -> None:
    module = _load_migration()
    operations = Operations(MigrationContext.configure(conn))
    monkeypatch.setattr(module, "op", operations)
    getattr(module, direction)()
    conn.commit()


def test_upgrade_is_idempotent_and_unique_key_holds(monkeypatch):
    _engine, conn = _make_conn()
    _run(monkeypatch, conn, "upgrade")
    _run(monkeypatch, conn, "upgrade")
    columns = {column["name"] for column in sa.inspect(conn).get_columns("copilot_attachments")}
    assert {"id", "company_id", "content_sha256", "expires_at", "stored_name"} <= columns

    insert = sa.text(
        "INSERT INTO copilot_attachments"
        " (id, company_id, user_id, file_name, file_ext, mime_type, size_bytes,"
        "  original_size_bytes, content_sha256, stored_name, width, height, expires_at, created_at)"
        " VALUES (:id, 'c1', 'u1', 'a.png', 'jpg', 'image/jpeg', 10, 20, :sha, :stored,"
        "  100, 100, '2026-12-10 00:00:00', '2026-12-04 00:00:00')"
    )
    conn.execute(insert, {"id": "a1", "sha": "same-sha", "stored": "a1.jpg"})
    try:
        conn.execute(insert, {"id": "a2", "sha": "same-sha", "stored": "a2.jpg"})
        raised = False
    except sa.exc.IntegrityError:
        raised = True
    assert raised


def test_downgrade_then_upgrade(monkeypatch):
    _engine, conn = _make_conn()
    _run(monkeypatch, conn, "upgrade")
    _run(monkeypatch, conn, "downgrade")
    assert "copilot_attachments" not in sa.inspect(conn).get_table_names()
    _run(monkeypatch, conn, "upgrade")
    assert "copilot_attachments" in sa.inspect(conn).get_table_names()
