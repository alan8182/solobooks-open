# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""P2: global_platform_bill_profiles + platform_bill_profiles promotion telemetry

Revision ID: e7a9c1d3f5b8
Revises: d4f6a8c0e2b4
Create Date: 2026-12-12 10:40:00.000000
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "e7a9c1d3f5b8"
down_revision = "d4f6a8c0e2b4"
branch_labels = None
depends_on = None


def _has_table(conn, name: str) -> bool:
    return name in sa.inspect(conn).get_table_names()


def _has_column(conn, table: str, column: str) -> bool:
    if not _has_table(conn, table):
        return False
    return any(col["name"] == column for col in sa.inspect(conn).get_columns(table))


def upgrade() -> None:
    conn = op.get_bind()

    if _has_table(conn, "platform_bill_profiles"):
        if not _has_column(conn, "platform_bill_profiles", "header_fingerprint"):
            op.add_column(
                "platform_bill_profiles",
                sa.Column("header_fingerprint", sa.String(64), nullable=False, server_default=""),
            )
            op.create_index(
                "ix_platform_bill_profiles_header_fingerprint",
                "platform_bill_profiles",
                ["header_fingerprint"],
            )
        if not _has_column(conn, "platform_bill_profiles", "import_success_count"):
            op.add_column(
                "platform_bill_profiles",
                sa.Column("import_success_count", sa.Integer(), nullable=False, server_default="0"),
            )
        if not _has_column(conn, "platform_bill_profiles", "last_used_at"):
            op.add_column(
                "platform_bill_profiles",
                sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
            )
        if not _has_column(conn, "platform_bill_profiles", "promotion_status"):
            op.add_column(
                "platform_bill_profiles",
                sa.Column("promotion_status", sa.String(24), nullable=False, server_default="private"),
            )
        if not _has_column(conn, "platform_bill_profiles", "promoted_global_key"):
            op.add_column(
                "platform_bill_profiles",
                sa.Column("promoted_global_key", sa.String(64), nullable=False, server_default=""),
            )

    if not _has_table(conn, "global_platform_bill_profiles"):
        op.create_table(
            "global_platform_bill_profiles",
            sa.Column("id", sa.String(128), primary_key=True),
            sa.Column("profile_key", sa.String(64), nullable=False, unique=True),
            sa.Column("label", sa.String(64), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("profile_json", sa.JSON(), nullable=False),
            sa.Column("header_fingerprint", sa.String(64), nullable=False, server_default=""),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default="1"),
            sa.Column("source_origin", sa.String(24), nullable=False, server_default="promoted"),
            sa.Column("promoted_from_profile_id", sa.String(128), nullable=False, server_default=""),
            sa.Column("promoted_by", sa.String(128), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )
        op.create_index(
            "ix_global_platform_bill_profiles_profile_key",
            "global_platform_bill_profiles",
            ["profile_key"],
            unique=True,
        )
        op.create_index(
            "ix_global_platform_bill_profiles_header_fingerprint",
            "global_platform_bill_profiles",
            ["header_fingerprint"],
        )


def downgrade() -> None:
    conn = op.get_bind()
    if _has_table(conn, "global_platform_bill_profiles"):
        op.drop_table("global_platform_bill_profiles")
    if _has_table(conn, "platform_bill_profiles"):
        for col in (
            "promoted_global_key",
            "promotion_status",
            "last_used_at",
            "import_success_count",
            "header_fingerprint",
        ):
            if _has_column(conn, "platform_bill_profiles", col):
                op.drop_column("platform_bill_profiles", col)
