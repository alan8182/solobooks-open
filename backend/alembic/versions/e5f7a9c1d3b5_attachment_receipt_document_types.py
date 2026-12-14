# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""attachments.document_type 放行「其他入账凭证」类型（财政非税票据/完税证明/境外账单/普通收据）。

方言策略沿用 a3c7e9b2d4f1：
- PostgreSQL（生产）：DROP CONSTRAINT IF EXISTS + ADD CONSTRAINT；
- SQLite（测试迁移验证）：冻结列清单整表重建，避开 batch_alter_table 反射 named CHECK
  产出的损坏 DDL。

回滚方式：先清理这四类 document_type 的附件（或改回 other），再执行 downgrade 恢复旧约束。

Revision ID: e5f7a9c1d3b5
Revises: c2e4f6a8b0d2
Create Date: 2026-12-10
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "e5f7a9c1d3b5"
down_revision = "c2e4f6a8b0d2"
branch_labels = None
depends_on = None

_TABLE = "attachments"
_CONSTRAINT = "ck_attachment_document_type"
_OLD_TYPES = (
    "'einvoice_xml','einvoice_pdf','einvoice_ofd',"
    "'bank_receipt','bank_receipt_batch','bank_statement_pdf',"
    "'payment_screenshot','reimbursement_form','payroll_sheet','contract','other'"
)
_NEW_TYPES = (
    "'einvoice_xml','einvoice_pdf','einvoice_ofd',"
    "'bank_receipt','bank_receipt_batch','bank_statement_pdf',"
    "'payment_screenshot','reimbursement_form','payroll_sheet','contract',"
    "'fiscal_receipt','tax_payment_cert','foreign_invoice','other_receipt','other'"
)

_COLUMNS = (
    "id",
    "company_id",
    "invoice_id",
    "bank_statement_id",
    "journal_entry_id",
    "period",
    "parent_attachment_id",
    "document_type",
    "file_name",
    "file_ext",
    "size_bytes",
    "content_sha256",
    "stored_name",
    "status",
    "parsed_json",
    "source",
    "created_by",
    "voided_at",
    "void_reason",
    "created_at",
    "updated_at",
)

_INDEXES = (
    ("ix_attachments_company_invoice", "company_id, invoice_id"),
    ("ix_attachments_company_statement", "company_id, bank_statement_id"),
    ("ix_attachments_company_entry", "company_id, journal_entry_id"),
    ("ix_attachments_company_period", "company_id, period"),
    ("ix_attachments_company_created", "company_id, created_at"),
)


def _table_sql(doc_types: str) -> str:
    # 与 db/models.py 的 Attachment 列定义保持一致（冻结清单，避免反射）
    return (
        "id VARCHAR(128) PRIMARY KEY, "
        "company_id VARCHAR(128) NOT NULL REFERENCES auth_companies(company_id) ON DELETE CASCADE, "
        "invoice_id VARCHAR(128) REFERENCES invoices(id) ON DELETE SET NULL, "
        "bank_statement_id VARCHAR(128), "
        "journal_entry_id VARCHAR(128) REFERENCES journal_entries(id) ON DELETE SET NULL, "
        "period VARCHAR(16), "
        "parent_attachment_id VARCHAR(128), "
        "document_type VARCHAR(32) NOT NULL DEFAULT 'other', "
        "file_name VARCHAR(255) NOT NULL, "
        "file_ext VARCHAR(16) NOT NULL DEFAULT '', "
        "size_bytes BIGINT NOT NULL DEFAULT 0, "
        "content_sha256 VARCHAR(64) NOT NULL, "
        "stored_name VARCHAR(255) NOT NULL, "
        "status VARCHAR(16) NOT NULL DEFAULT 'active', "
        "parsed_json JSON, "
        "source VARCHAR(16) NOT NULL DEFAULT 'upload', "
        "created_by VARCHAR(128) NOT NULL DEFAULT '', "
        "voided_at TIMESTAMP, "
        "void_reason VARCHAR(255) NOT NULL DEFAULT '', "
        "created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, "
        "updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, "
        f"CONSTRAINT {_CONSTRAINT} CHECK (document_type IN ({doc_types})), "
        "CONSTRAINT ck_attachment_status CHECK (status IN ('active','void')), "
        "CONSTRAINT uq_attachment_company_sha256 UNIQUE (company_id, content_sha256)"
    )


def _sqlite_rebuild(bind, doc_types: str) -> None:
    tmp = f"{_TABLE}_rebuild_tmp"
    bind.execute(sa.text(f"CREATE TABLE {tmp} ({_table_sql(doc_types)})"))
    cols = ", ".join(_COLUMNS)
    bind.execute(sa.text(f"INSERT INTO {tmp} ({cols}) SELECT {cols} FROM {_TABLE}"))
    bind.execute(sa.text(f"DROP TABLE {_TABLE}"))
    bind.execute(sa.text(f"ALTER TABLE {tmp} RENAME TO {_TABLE}"))
    for idx_name, idx_cols in _INDEXES:
        bind.execute(sa.text(f"CREATE INDEX IF NOT EXISTS {idx_name} ON {_TABLE} ({idx_cols})"))


def _sqlite_table_sql(bind) -> str:
    return str(
        bind.execute(
            sa.text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :name"),
            {"name": _TABLE},
        ).scalar()
        or ""
    )


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(_TABLE):
        return

    if bind.dialect.name == "postgresql":
        bind.execute(sa.text(f"ALTER TABLE {_TABLE} DROP CONSTRAINT IF EXISTS {_CONSTRAINT}"))
        bind.execute(sa.text(f"ALTER TABLE {_TABLE} ADD CONSTRAINT {_CONSTRAINT} CHECK (document_type IN ({_NEW_TYPES}))"))
        return

    if "'fiscal_receipt'" not in _sqlite_table_sql(bind):
        _sqlite_rebuild(bind, _NEW_TYPES)


def downgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(_TABLE):
        return

    if bind.dialect.name == "postgresql":
        bind.execute(sa.text(f"ALTER TABLE {_TABLE} DROP CONSTRAINT IF EXISTS {_CONSTRAINT}"))
        bind.execute(sa.text(f"ALTER TABLE {_TABLE} ADD CONSTRAINT {_CONSTRAINT} CHECK (document_type IN ({_OLD_TYPES}))"))
        return

    if "'fiscal_receipt'" in _sqlite_table_sql(bind):
        _sqlite_rebuild(bind, _OLD_TYPES)
