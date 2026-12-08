# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""rd_projects 增加 capitalization_start_date（进入开发/资本化阶段开始日期）。

- 只增可空列、不改存量数据：默认 NULL 表示项目仍处于费用化阶段，与既有行为一致。
- 回滚方式：downgrade() 删除该列。

Revision ID: d5b7e1f3a9c2
Revises: c3a9e2f7d4b1
Create Date: 2026-12-04
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "d5b7e1f3a9c2"
down_revision = "c3a9e2f7d4b1"
branch_labels = None
depends_on = None


def _has_table(bind, table: str) -> bool:
    return table in sa.inspect(bind).get_table_names()


def _has_column(bind, table: str, column: str) -> bool:
    return column in {col["name"] for col in sa.inspect(bind).get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, "rd_projects"):
        return
    if _has_column(bind, "rd_projects", "capitalization_start_date"):
        return
    op.add_column(
        "rd_projects",
        sa.Column("capitalization_start_date", sa.Date(), nullable=True),
    )


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, "rd_projects") or not _has_column(bind, "rd_projects", "capitalization_start_date"):
        return
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("rd_projects") as batch:
            batch.drop_column("capitalization_start_date")
    else:
        op.drop_column("rd_projects", "capitalization_start_date")
