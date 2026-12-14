# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""租户级三方平台账单模板（platform_bill_profiles）。

允许企业通过 AI 模板向导或 JSON 编辑器保存自定义平台账单 Profile，
与内置模板共用同一套声明式引擎，实现「新增平台零发版」。

回滚方式：``python scripts/migrate_local.py downgrade c9e1b3d5f7a2``

Revision ID: d4f6a8c0e2b4
Revises: c9e1b3d5f7a2
Create Date: 2026-12-12
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "d4f6a8c0e2b4"
down_revision = "c9e1b3d5f7a2"
branch_labels = None
depends_on = None

_JSON_TYPE = sa.JSON().with_variant(JSONB(), "postgresql")
_TABLE = "platform_bill_profiles"


def _has_table(bind, name: str) -> bool:
    return name in sa.inspect(bind).get_table_names()


def upgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, _TABLE):
        return
    op.create_table(
        _TABLE,
        sa.Column("id", sa.String(128), primary_key=True),
        sa.Column(
            "company_id",
            sa.String(128),
            sa.ForeignKey("auth_companies.company_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("profile_key", sa.String(64), nullable=False),
        sa.Column("label", sa.String(64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("profile_json", _JSON_TYPE, nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_by", sa.String(128), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("company_id", "profile_key", name="uq_platform_bill_profile_company_key"),
    )
    op.create_index("ix_platform_bill_profile_company", _TABLE, ["company_id"])


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, _TABLE):
        return
    op.drop_index("ix_platform_bill_profile_company", table_name=_TABLE)
    op.drop_table(_TABLE)
