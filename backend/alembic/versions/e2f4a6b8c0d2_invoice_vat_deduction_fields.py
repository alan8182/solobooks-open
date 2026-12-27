# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""invoices 增加一般纳税人进项抵扣状态与认证属期预留字段。

Revision ID: e2f4a6b8c0d2
Revises: d9e5f3a2b1c4
Create Date: 2026-12-25 10:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "e2f4a6b8c0d2"
down_revision = "d9e5f3a2b1c4"
branch_labels = None
depends_on = None


def _existing_columns(table_name: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(table_name):
        return set()
    return {col["name"] for col in inspector.get_columns(table_name)}


def _existing_indexes(table_name: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(table_name):
        return set()
    return {idx["name"] for idx in inspector.get_indexes(table_name) if idx.get("name")}


def upgrade() -> None:
    existing = _existing_columns("invoices")
    if "deduction_status" not in existing:
        op.add_column(
            "invoices",
            sa.Column(
                "deduction_status",
                sa.String(length=24),
                nullable=False,
                server_default="not_applicable",
            ),
        )
    if "certified_period" not in existing:
        op.add_column(
            "invoices",
            sa.Column("certified_period", sa.String(length=7), nullable=True),
        )
    indexes = _existing_indexes("invoices")
    if "ix_invoice_company_certified_period" not in indexes:
        op.create_index(
            "ix_invoice_company_certified_period",
            "invoices",
            ["company_id", "certified_period"],
            unique=False,
        )


def downgrade() -> None:
    indexes = _existing_indexes("invoices")
    if "ix_invoice_company_certified_period" in indexes:
        op.drop_index("ix_invoice_company_certified_period", table_name="invoices")
    existing = _existing_columns("invoices")
    if "certified_period" in existing:
        op.drop_column("invoices", "certified_period")
    if "deduction_status" in existing:
        op.drop_column("invoices", "deduction_status")
