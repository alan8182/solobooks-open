# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""e5f7a9c1d3b5（attachments.document_type 放行其他入账凭证类型）迁移测试。

防御点：
- 财政非税票据 / 完税证明 / 境外账单 / 普通收据可写入 attachments；
- 旧类型与 (company_id, sha256) 唯一、status CHECK 仍然生效；
- upgrade 幂等，downgrade 恢复旧约束且存量行不丢，可再次 upgrade。
"""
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
    / "e5f7a9c1d3b5_attachment_receipt_document_types.py"
)

_OLD_TYPES = (
    "'einvoice_xml','einvoice_pdf','einvoice_ofd',"
    "'bank_receipt','bank_receipt_batch','bank_statement_pdf',"
    "'payment_screenshot','reimbursement_form','payroll_sheet','contract','other'"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("migration_e5f7a9c1d3b5", MIGRATION_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_conn():
    """迁移前形态：旧 document_type 约束 + 一条历史银行回单附件。"""
    engine = sa.create_engine("sqlite://", poolclass=StaticPool)
    conn = engine.connect()
    conn.execute(sa.text(f"CREATE TABLE attachments ({_load_migration()._table_sql(_OLD_TYPES)})"))
    conn.execute(
        sa.text(
            "INSERT INTO attachments (id, company_id, document_type, file_name, content_sha256, stored_name)"
            " VALUES ('att-seed-1', 'c1', 'bank_receipt', 'receipt.pdf', :sha, 'att-seed-1.pdf')"
        ),
        {"sha": "a" * 64},
    )
    conn.commit()
    return engine, conn


def _run(monkeypatch, conn, direction: str) -> None:
    module = _load_migration()
    operations = Operations(MigrationContext.configure(conn))
    monkeypatch.setattr(module, "op", operations)
    getattr(module, direction)()
    conn.commit()


def _insert(conn, attachment_id: str, document_type: str, sha: str) -> None:
    conn.execute(
        sa.text(
            "INSERT INTO attachments (id, company_id, document_type, file_name, content_sha256, stored_name)"
            " VALUES (:id, 'c1', :doc_type, 'doc.pdf', :sha, :stored)"
        ),
        {"id": attachment_id, "doc_type": document_type, "sha": sha, "stored": f"{attachment_id}.pdf"},
    )
    conn.commit()


def test_upgrade_allows_receipt_document_types(monkeypatch):
    _engine, conn = _make_conn()
    _run(monkeypatch, conn, "upgrade")

    for idx, doc_type in enumerate(("fiscal_receipt", "tax_payment_cert", "foreign_invoice", "other_receipt")):
        _insert(conn, f"att-{doc_type}", doc_type, str(idx + 1) * 64)

    rows = conn.execute(sa.text("SELECT id FROM attachments ORDER BY id")).fetchall()
    ids = {row.id for row in rows}
    assert "att-seed-1" in ids
    assert {"att-fiscal_receipt", "att-other_receipt"} <= ids


def test_upgrade_is_idempotent_and_keeps_indexes(monkeypatch):
    _engine, conn = _make_conn()
    _run(monkeypatch, conn, "upgrade")
    _run(monkeypatch, conn, "upgrade")

    indexes = {idx["name"] for idx in sa.inspect(conn).get_indexes("attachments")}
    assert {
        "ix_attachments_company_invoice",
        "ix_attachments_company_statement",
        "ix_attachments_company_entry",
        "ix_attachments_company_period",
        "ix_attachments_company_created",
    } <= indexes


def test_upgrade_keeps_unique_sha_and_status_check(monkeypatch):
    _engine, conn = _make_conn()
    _run(monkeypatch, conn, "upgrade")

    with pytest.raises(sa.exc.IntegrityError):
        _insert(conn, "att-dup-sha", "fiscal_receipt", "a" * 64)
    conn.execute(sa.text("ROLLBACK"))

    with pytest.raises(sa.exc.IntegrityError):
        conn.execute(
            sa.text(
                "INSERT INTO attachments (id, company_id, document_type, file_name, content_sha256, stored_name, status)"
                " VALUES ('att-bad-status', 'c1', 'fiscal_receipt', 'x.pdf', :sha, 'x.pdf', 'deleted')"
            ),
            {"sha": "b" * 64},
        )
        conn.commit()


def test_downgrade_restores_old_constraint_then_reupgrade(monkeypatch):
    _engine, conn = _make_conn()
    _run(monkeypatch, conn, "upgrade")
    _run(monkeypatch, conn, "downgrade")

    # 旧约束下新类型被拒绝
    with pytest.raises(sa.exc.IntegrityError):
        _insert(conn, "att-fiscal", "fiscal_receipt", "c" * 64)
    conn.execute(sa.text("ROLLBACK"))

    # 存量历史行仍在
    row = conn.execute(sa.text("SELECT document_type FROM attachments WHERE id = 'att-seed-1'")).fetchone()
    assert row.document_type == "bank_receipt"

    _run(monkeypatch, conn, "upgrade")
    _insert(conn, "att-fiscal", "fiscal_receipt", "c" * 64)
    assert conn.execute(sa.text("SELECT COUNT(*) FROM attachments")).scalar() == 2
