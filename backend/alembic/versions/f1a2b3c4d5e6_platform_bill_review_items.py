# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""新增 platform_bill_review_items 表（三方支付资金账单待确认动账暂存）。

- 与 `bank_statements`（1002 银行存款）隔离，持久化非销售资金动账（转账/充值/返费等），
  供用户在月度结账第二步复用银行流水模板确认或跳过。
- 兼容 SQLite 与 PostgreSQL。
- 回滚方式：执行 `venv/bin/python scripts/migrate_local.py downgrade c4e8a1f2d9b3` 删除本表（不影响已有会计凭证与业务主数据）。

Revision ID: f1a2b3c4d5e6
Revises: c4e8a1f2d9b3
Create Date: 2026-12-08
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "f1a2b3c4d5e6"
down_revision = "c4e8a1f2d9b3"
branch_labels = None
depends_on = None


def _has_table(bind, table: str) -> bool:
    return table in sa.inspect(bind).get_table_names()


def upgrade() -> None:
    bind = op.get_bind()

    if not _has_table(bind, "platform_bill_review_items"):
        op.create_table(
            "platform_bill_review_items",
            sa.Column("id", sa.String(length=128), nullable=False),
            sa.Column("company_id", sa.String(length=128), nullable=False),
            sa.Column("platform", sa.String(length=32), nullable=False, server_default="alipay"),
            sa.Column("dedup_fingerprint", sa.String(length=160), nullable=False),
            sa.Column("occurred_on", sa.String(length=16), nullable=False),
            sa.Column("occurred_at", sa.String(length=32), nullable=False, server_default=""),
            sa.Column("business_type", sa.String(length=64), nullable=False, server_default=""),
            sa.Column("product_name", sa.String(length=255), nullable=False, server_default=""),
            sa.Column("counterparty", sa.String(length=255), nullable=False, server_default=""),
            sa.Column("remark", sa.Text(), nullable=False, server_default=""),
            sa.Column("channel", sa.String(length=64), nullable=False, server_default=""),
            sa.Column("account_log_no", sa.String(length=128), nullable=False, server_default=""),
            sa.Column("trade_no", sa.String(length=128), nullable=False, server_default=""),
            sa.Column("merchant_order_no", sa.String(length=128), nullable=False, server_default=""),
            sa.Column("signed_amount", sa.Numeric(precision=18, scale=2), nullable=False),
            sa.Column("status", sa.String(length=24), nullable=False, server_default="pending"),
            sa.Column("user_note", sa.Text(), nullable=False, server_default=""),
            sa.Column("suggestion_json", sa.Text(), nullable=True),
            sa.Column("matched_entry_id", sa.String(length=128), nullable=True),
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
                ["company_id"],
                ["auth_companies.company_id"],
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "company_id",
                "dedup_fingerprint",
                name="uq_platform_bill_review_company_fp",
            ),
        )
        op.create_index(
            "ix_platform_bill_review_company_id",
            "platform_bill_review_items",
            ["company_id"],
        )
        op.create_index(
            "ix_platform_bill_review_company_date",
            "platform_bill_review_items",
            ["company_id", "occurred_on"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, "platform_bill_review_items"):
        op.drop_index("ix_platform_bill_review_company_date", table_name="platform_bill_review_items")
        op.drop_index("ix_platform_bill_review_company_id", table_name="platform_bill_review_items")
        op.drop_table("platform_bill_review_items")
