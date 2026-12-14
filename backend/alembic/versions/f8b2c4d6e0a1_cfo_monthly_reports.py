# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""新增 cfo_monthly_reports 表（月度 CFO 财务诊断报告缓存与数据指纹）。

- 按 (company_id, period_month) 持久化已生成的月度 CFO 经营诊断报告与结构化事实快照；
- 通过 data_fingerprint 检测反结账重结或凭证变动后的过期状态，避免重复打开已结账月重复消耗 LLM token；
- 兼容 SQLite 与 PostgreSQL。
- 回滚方式：执行 `venv/bin/python scripts/migrate_local.py downgrade e5f7a9c1d3b5` 删除本表。

Revision ID: f8b2c4d6e0a1
Revises: e5f7a9c1d3b5
Create Date: 2026-12-10
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "f8b2c4d6e0a1"
down_revision = "e5f7a9c1d3b5"
branch_labels = None
depends_on = None

_JSON_TYPE = sa.JSON().with_variant(JSONB(), "postgresql")


def _has_table(bind, table: str) -> bool:
    return table in sa.inspect(bind).get_table_names()


def upgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, "cfo_monthly_reports"):
        return

    op.create_table(
        "cfo_monthly_reports",
        sa.Column("id", sa.String(length=128), nullable=False),
        sa.Column("company_id", sa.String(length=128), nullable=False),
        sa.Column("period_month", sa.String(length=7), nullable=False),
        sa.Column("data_fingerprint", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("report_json", _JSON_TYPE, nullable=False),
        sa.Column("facts_json", _JSON_TYPE, nullable=False),
        sa.Column("source", sa.String(length=24), nullable=False, server_default="llm"),
        sa.Column("generated_by", sa.String(length=128), nullable=False, server_default=""),
        sa.Column(
            "generated_at",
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
            ["company_id"],
            ["auth_companies.company_id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "company_id",
            "period_month",
            name="uq_cfo_monthly_report_company_month",
        ),
    )
    op.create_index(
        "ix_cfo_monthly_reports_company_id",
        "cfo_monthly_reports",
        ["company_id"],
    )
    op.create_index(
        "ix_cfo_monthly_report_company_month",
        "cfo_monthly_reports",
        ["company_id", "period_month"],
    )


def downgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, "cfo_monthly_reports"):
        op.drop_index("ix_cfo_monthly_report_company_month", table_name="cfo_monthly_reports")
        op.drop_index("ix_cfo_monthly_reports_company_id", table_name="cfo_monthly_reports")
        op.drop_table("cfo_monthly_reports")
