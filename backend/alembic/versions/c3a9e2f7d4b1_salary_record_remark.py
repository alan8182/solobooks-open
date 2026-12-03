# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""工资记录增加备注列（补助/扣款说明，用于可打印工资表）。

只增列、不改存量数据，也不触碰账务表。回滚方式：downgrade() 删除该列。

Revision ID: c3a9e2f7d4b1
Revises: b9c1e4f7a2d6
Create Date: 2026-12-03
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "c3a9e2f7d4b1"
down_revision = "b9c1e4f7a2d6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("salary_records"):
        return
    columns = {col["name"] for col in inspector.get_columns("salary_records")}
    if "remark" not in columns:
        op.add_column("salary_records", sa.Column("remark", sa.Text(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("salary_records"):
        return
    columns = {col["name"] for col in inspector.get_columns("salary_records")}
    if "remark" in columns:
        op.drop_column("salary_records", "remark")
