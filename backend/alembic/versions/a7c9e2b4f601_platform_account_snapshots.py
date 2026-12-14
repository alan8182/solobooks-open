# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""新增 platform_account_snapshots 表（企业支付宝 / 微信商户号期末实有余额快照）。

- 用于持久化三方资金账户（`1012002` 企业支付宝 / `1012001` 微信商户号）的月末实有余额快照
  （资金账单解析自动落盘或手工校准），支撑与账面科目余额的逐月账实核对。
- 兼容 SQLite 与 PostgreSQL。
- 回滚方式：执行 `venv/bin/python scripts/migrate_local.py downgrade f1a2b3c4d5e6` 删除本表（不影响已有会计凭证与业务主数据）。

Revision ID: a7c9e2b4f601
Revises: f1a2b3c4d5e6
Create Date: 2026-12-09
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "a7c9e2b4f601"
down_revision = "f1a2b3c4d5e6"
branch_labels = None
depends_on = None


def _has_table(bind, table: str) -> bool:
    return table in sa.inspect(bind).get_table_names()


def upgrade() -> None:
    bind = op.get_bind()

    if not _has_table(bind, "platform_account_snapshots"):
        op.create_table(
            "platform_account_snapshots",
            sa.Column("id", sa.String(length=128), nullable=False),
            sa.Column("company_id", sa.String(length=128), nullable=False),
            sa.Column("platform", sa.String(length=32), nullable=False),
            sa.Column("period_month", sa.String(length=7), nullable=False),
            sa.Column("as_of_date", sa.String(length=16), nullable=False, server_default=""),
            sa.Column("closing_balance", sa.Numeric(precision=20, scale=2), nullable=False, server_default="0.00"),
            sa.Column("source", sa.String(length=32), nullable=False, server_default="manual"),
            sa.Column("account_label", sa.String(length=128), nullable=False, server_default=""),
            sa.Column("note", sa.Text(), nullable=False, server_default=""),
            sa.Column("updated_by", sa.String(length=128), nullable=False, server_default=""),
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
            sa.CheckConstraint("platform IN ('alipay','wechat')", name="ck_platform_snapshot_platform"),
            sa.ForeignKeyConstraint(
                ["company_id"],
                ["auth_companies.company_id"],
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "company_id",
                "platform",
                "period_month",
                name="uq_platform_snapshot_company_platform_month",
            ),
        )
        op.create_index(
            "ix_platform_account_snapshots_company_id",
            "platform_account_snapshots",
            ["company_id"],
        )
        op.create_index(
            "ix_platform_snapshot_company_platform",
            "platform_account_snapshots",
            ["company_id", "platform"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, "platform_account_snapshots"):
        op.drop_index("ix_platform_snapshot_company_platform", table_name="platform_account_snapshots")
        op.drop_index("ix_platform_account_snapshots_company_id", table_name="platform_account_snapshots")
        op.drop_table("platform_account_snapshots")
