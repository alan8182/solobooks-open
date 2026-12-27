# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""auth_users 增加获客来源归因字段（utm_* 与自报 acquisition_source）。

Revision ID: c8d4e2f1a9b3
Revises: f3b9d1e5a7c2
"""

from alembic import op
import sqlalchemy as sa


revision = "c8d4e2f1a9b3"
down_revision = "f3b9d1e5a7c2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "auth_users",
        sa.Column("utm_source", sa.String(length=64), nullable=False, server_default=""),
    )
    op.add_column(
        "auth_users",
        sa.Column("utm_medium", sa.String(length=64), nullable=False, server_default=""),
    )
    op.add_column(
        "auth_users",
        sa.Column("utm_campaign", sa.String(length=64), nullable=False, server_default=""),
    )
    op.add_column(
        "auth_users",
        sa.Column("acquisition_source", sa.String(length=64), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_column("auth_users", "acquisition_source")
    op.drop_column("auth_users", "utm_campaign")
    op.drop_column("auth_users", "utm_medium")
    op.drop_column("auth_users", "utm_source")
