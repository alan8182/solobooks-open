# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""工资记录增加分人发放凭证列（支持按员工分笔核销工资表）。

只增列、不改存量数据，也不触碰账务表。回滚方式：downgrade() 删除两列。

Revision ID: d7e2a9c4b1f8
Revises: c4f8a2d6e9b1
Create Date: 2026-12-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "d7e2a9c4b1f8"
down_revision = "c4f8a2d6e9b1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("salary_records"):
        return
    columns = {col["name"] for col in inspector.get_columns("salary_records")}
    if "payment_voucher_id" not in columns:
        op.add_column("salary_records", sa.Column("payment_voucher_id", sa.Text(), nullable=True))
    if "payment_generation" not in columns:
        op.add_column(
            "salary_records",
            sa.Column("payment_generation", sa.Integer(), nullable=False, server_default="0"),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("salary_records"):
        return
    columns = {col["name"] for col in inspector.get_columns("salary_records")}
    if "payment_generation" in columns:
        op.drop_column("salary_records", "payment_generation")
    if "payment_voucher_id" in columns:
        op.drop_column("salary_records", "payment_voucher_id")
