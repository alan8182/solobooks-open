# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""工资记录增加多凭证 ID 列表列（支持同员工多笔银行流水合并核销工资）。

只增列、不改存量数据，也不触碰账务表。回滚方式：downgrade() 删除该列。

Revision ID: e1c3f5a7b9d2
Revises: d8f2a4c6e1b9
Create Date: 2026-12-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "e1c3f5a7b9d2"
down_revision = "d8f2a4c6e1b9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("salary_records"):
        return
    columns = {col["name"] for col in inspector.get_columns("salary_records")}
    if "payment_voucher_ids" not in columns:
        op.add_column("salary_records", sa.Column("payment_voucher_ids", sa.Text(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("salary_records"):
        return
    columns = {col["name"] for col in inspector.get_columns("salary_records")}
    if "payment_voucher_ids" in columns:
        op.drop_column("salary_records", "payment_voucher_ids")
