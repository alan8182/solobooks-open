# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""Add firm workbench MVP tables and accounting period review columns.

Revision ID: 9a4c7e2b1d80
Revises: e7a9c1d3f5b8
Create Date: 2026-12-12 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "9a4c7e2b1d80"
down_revision: str | Sequence[str] | None = "e7a9c1d3f5b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _has_table(bind, table_name: str) -> bool:
    return sa.inspect(bind).has_table(table_name)


def _has_column(bind, table_name: str, column_name: str) -> bool:
    if not _has_table(bind, table_name):
        return False
    return any(col["name"] == column_name for col in sa.inspect(bind).get_columns(table_name))


def _has_index(bind, table_name: str, index_name: str) -> bool:
    if not _has_table(bind, table_name):
        return False
    return any(idx["name"] == index_name for idx in sa.inspect(bind).get_indexes(table_name))


def upgrade() -> None:
    bind = op.get_bind()

    if not _has_table(bind, "firms"):
        op.create_table(
            "firms",
            sa.Column("id", sa.String(length=128), primary_key=True, nullable=False),
            sa.Column("name", sa.String(length=255), nullable=False),
            sa.Column(
                "owner_user_id",
                sa.String(length=128),
                sa.ForeignKey("auth_users.user_id"),
                nullable=False,
            ),
            sa.Column("bind_code", sa.String(length=32), nullable=False),
            sa.Column(
                "status",
                sa.String(length=16),
                nullable=False,
                server_default=sa.text("'active'"),
            ),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.CheckConstraint("status IN ('active','disabled')", name="ck_firms_status"),
        )
        op.create_index("ix_firms_bind_code", "firms", ["bind_code"], unique=True)

    if not _has_table(bind, "firm_members"):
        op.create_table(
            "firm_members",
            sa.Column(
                "firm_id",
                sa.String(length=128),
                sa.ForeignKey("firms.id", ondelete="CASCADE"),
                primary_key=True,
                nullable=False,
            ),
            sa.Column(
                "user_id",
                sa.String(length=128),
                sa.ForeignKey("auth_users.user_id", ondelete="CASCADE"),
                primary_key=True,
                nullable=False,
            ),
            sa.Column(
                "role",
                sa.String(length=32),
                nullable=False,
                server_default=sa.text("'accountant'"),
            ),
            sa.Column(
                "display_name",
                sa.String(length=128),
                nullable=False,
                server_default=sa.text("''"),
            ),
            sa.Column(
                "status",
                sa.String(length=16),
                nullable=False,
                server_default=sa.text("'active'"),
            ),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.CheckConstraint("role IN ('admin','accountant')", name="ck_firm_members_role"),
            sa.CheckConstraint("status IN ('active','disabled')", name="ck_firm_members_status"),
        )
        op.create_index(
            "ix_firm_members_user_status",
            "firm_members",
            ["user_id", "status"],
            unique=False,
        )

    if not _has_table(bind, "firm_clients"):
        op.create_table(
            "firm_clients",
            sa.Column("id", sa.String(length=128), primary_key=True, nullable=False),
            sa.Column(
                "firm_id",
                sa.String(length=128),
                sa.ForeignKey("firms.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "company_id",
                sa.String(length=128),
                sa.ForeignKey("auth_companies.company_id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "assigned_accountant_id",
                sa.String(length=128),
                sa.ForeignKey("auth_users.user_id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "onboarding_source",
                sa.String(length=24),
                nullable=False,
                server_default=sa.text("'owner_bound'"),
            ),
            sa.Column("claim_token_hash", sa.String(length=64), nullable=True),
            sa.Column("claim_expires_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "claimed_by",
                sa.String(length=128),
                sa.ForeignKey("auth_users.user_id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "service_tag",
                sa.String(length=64),
                nullable=False,
                server_default=sa.text("''"),
            ),
            sa.Column(
                "note",
                sa.String(length=255),
                nullable=False,
                server_default=sa.text("''"),
            ),
            sa.Column(
                "status",
                sa.String(length=16),
                nullable=False,
                server_default=sa.text("'active'"),
            ),
            sa.Column(
                "created_by",
                sa.String(length=128),
                nullable=False,
                server_default=sa.text("''"),
            ),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.CheckConstraint(
                "onboarding_source IN ('firm_created','owner_bound')",
                name="ck_firm_clients_onboarding_source",
            ),
            sa.CheckConstraint("status IN ('active','unbound')", name="ck_firm_clients_status"),
        )
        op.create_index(
            "ix_firm_clients_claim_token_hash",
            "firm_clients",
            ["claim_token_hash"],
            unique=False,
        )
        op.create_index(
            "uq_firm_clients_company_active",
            "firm_clients",
            ["company_id"],
            unique=True,
            sqlite_where=sa.text("status = 'active'"),
            postgresql_where=sa.text("status = 'active'"),
        )
        op.create_index(
            "ix_firm_clients_firm_status",
            "firm_clients",
            ["firm_id", "status"],
            unique=False,
        )
        op.create_index(
            "ix_firm_clients_firm_accountant",
            "firm_clients",
            ["firm_id", "assigned_accountant_id"],
            unique=False,
        )

    if _has_table(bind, "accounting_periods"):
        review_columns = [
            (
                "review_status",
                sa.Column(
                    "review_status",
                    sa.String(length=16),
                    nullable=False,
                    server_default=sa.text("'none'"),
                ),
            ),
            ("submitted_by", sa.Column("submitted_by", sa.String(length=128), nullable=True)),
            ("submitted_at", sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True)),
            ("reviewed_by", sa.Column("reviewed_by", sa.String(length=128), nullable=True)),
            ("reviewed_at", sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True)),
            ("review_note", sa.Column("review_note", sa.Text(), nullable=True)),
        ]
        missing = [col for name, col in review_columns if not _has_column(bind, "accounting_periods", name)]
        if missing:
            with op.batch_alter_table("accounting_periods") as batch_op:
                for col in missing:
                    batch_op.add_column(col)


def downgrade() -> None:
    bind = op.get_bind()

    if _has_table(bind, "accounting_periods"):
        existing_cols = [
            name
            for name in (
                "review_note",
                "reviewed_at",
                "reviewed_by",
                "submitted_at",
                "submitted_by",
                "review_status",
            )
            if _has_column(bind, "accounting_periods", name)
        ]
        if existing_cols:
            with op.batch_alter_table("accounting_periods") as batch_op:
                for name in existing_cols:
                    batch_op.drop_column(name)

    if _has_table(bind, "firm_clients"):
        for idx_name in (
            "ix_firm_clients_firm_accountant",
            "ix_firm_clients_firm_status",
            "uq_firm_clients_company_active",
            "ix_firm_clients_claim_token_hash",
        ):
            if _has_index(bind, "firm_clients", idx_name):
                op.drop_index(idx_name, table_name="firm_clients")
        op.drop_table("firm_clients")

    if _has_table(bind, "firm_members"):
        if _has_index(bind, "firm_members", "ix_firm_members_user_status"):
            op.drop_index("ix_firm_members_user_status", table_name="firm_members")
        op.drop_table("firm_members")

    if _has_table(bind, "firms"):
        if _has_index(bind, "firms", "ix_firms_bind_code"):
            op.drop_index("ix_firms_bind_code", table_name="firms")
        op.drop_table("firms")
