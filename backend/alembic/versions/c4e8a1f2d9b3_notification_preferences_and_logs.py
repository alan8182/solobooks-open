# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""新增 notification_preferences 与 notification_logs（主动提醒偏好与只增去重流水）。

- 兼容 SQLite 与 PostgreSQL。
- 回滚方式：执行 `venv/bin/python scripts/migrate_local.py downgrade b3d5f7a9c1e2` 删除本迁移两张表（不影响任何会计凭证与业务主数据）。

Revision ID: c4e8a1f2d9b3
Revises: e9b2d4a6c8f1
Create Date: 2026-12-06
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "c4e8a1f2d9b3"
down_revision = "e9b2d4a6c8f1"
branch_labels = None
depends_on = None


def _has_table(bind, table: str) -> bool:
    return table in sa.inspect(bind).get_table_names()


def upgrade() -> None:
    bind = op.get_bind()

    if not _has_table(bind, "notification_preferences"):
        op.create_table(
            "notification_preferences",
            sa.Column("id", sa.String(length=128), nullable=False),
            sa.Column("user_id", sa.String(length=128), nullable=False),
            sa.Column("company_id", sa.String(length=128), nullable=False),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column(
                "tax_remind_days", sa.String(length=32), nullable=False, server_default="7,3,1"
            ),
            sa.Column(
                "remind_pending_actions", sa.Boolean(), nullable=False, server_default=sa.true()
            ),
            sa.Column(
                "remind_high_todos", sa.Boolean(), nullable=False, server_default=sa.true()
            ),
            sa.Column("webhook_url", sa.String(length=512), nullable=False, server_default=""),
            sa.Column("webhook_type", sa.String(length=24), nullable=False, server_default="auto"),
            sa.Column("email", sa.String(length=255), nullable=False, server_default=""),
            sa.Column(
                "wx_subscribe_credits", sa.Integer(), nullable=False, server_default="0"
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
            sa.ForeignKeyConstraint(
                ["user_id"],
                ["auth_users.user_id"],
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["company_id"],
                ["auth_companies.company_id"],
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("user_id", "company_id", name="uq_notification_pref_user_company"),
        )

    if not _has_table(bind, "notification_logs"):
        op.create_table(
            "notification_logs",
            sa.Column("id", sa.String(length=128), nullable=False),
            sa.Column("user_id", sa.String(length=128), nullable=False),
            sa.Column("company_id", sa.String(length=128), nullable=False),
            sa.Column("dedupe_key", sa.String(length=160), nullable=False),
            sa.Column("channel", sa.String(length=32), nullable=False),
            sa.Column("event_type", sa.String(length=32), nullable=False),
            sa.Column("title", sa.String(length=255), nullable=False, server_default=""),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("error_message", sa.Text(), nullable=False, server_default=""),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.ForeignKeyConstraint(
                ["user_id"],
                ["auth_users.user_id"],
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["company_id"],
                ["auth_companies.company_id"],
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "user_id",
                "company_id",
                "dedupe_key",
                "channel",
                name="uq_notification_log_dedupe",
            ),
        )
        op.create_index(
            "ix_notification_logs_user_company_created",
            "notification_logs",
            ["user_id", "company_id", "created_at"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, "notification_logs"):
        op.drop_index("ix_notification_logs_user_company_created", table_name="notification_logs")
        op.drop_table("notification_logs")
    if _has_table(bind, "notification_preferences"):
        op.drop_table("notification_preferences")
