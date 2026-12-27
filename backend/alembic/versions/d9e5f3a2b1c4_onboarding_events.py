# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""add onboarding_events table for post-signup funnel tracking

Revision ID: d9e5f3a2b1c4
Revises: c8d4e2f1a9b3
Create Date: 2026-12-24 21:40:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "d9e5f3a2b1c4"
down_revision = "c8d4e2f1a9b3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "onboarding_events",
        sa.Column("id", sa.String(length=128), nullable=False),
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("company_id", sa.String(length=128), nullable=False, server_default=""),
        sa.Column("event", sa.String(length=48), nullable=False),
        sa.Column("source", sa.String(length=48), nullable=False, server_default=""),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["auth_users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_onboarding_events_event_created",
        "onboarding_events",
        ["event", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_onboarding_events_user_event",
        "onboarding_events",
        ["user_id", "event"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_onboarding_events_user_event", table_name="onboarding_events")
    op.drop_index("ix_onboarding_events_event_created", table_name="onboarding_events")
    op.drop_table("onboarding_events")
