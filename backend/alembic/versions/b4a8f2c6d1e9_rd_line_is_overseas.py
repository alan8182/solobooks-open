# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""研发明细加 is_overseas 标志列：委托研发拆境内/境外（申报口径）。

- ``rd_journal_line_details`` 新增 ``is_overseas``（NOT NULL，默认 False）：
  方案 B——枚举保留 ``outsourced`` 单值、科目层保持 430100106 单科目，
  境内/境外只体现在申报口径（境外加计受「境内符合条件研发费用 × 2/3」限额）。
- **存量行零改值**：新列按默认 False 落地（默认境内方向安全——真实境外被
  标境内才会多算加计，故存量境外行由 ``scripts/diagnose_rd_outsourced.py``
  诊断清单人工翻 flag，不走自动迁移）。
- 查询红线：boolean 列禁止整数字面量比较（``is_overseas = 1`` 过不了
  test_postgres_compat 的源码断言），一律 ``.is_(True)`` / ``.is_(False)``。

Revision ID: b4a8f2c6d1e9
Revises: f2b6d8e4a9c1
Create Date: 2026-11-28
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "b4a8f2c6d1e9"
down_revision = "f2b6d8e4a9c1"
branch_labels = None
depends_on = None


def _has_column(bind, table: str, column: str) -> bool:
    return column in {col["name"] for col in sa.inspect(bind).get_columns(table)}


def _has_table(bind, table: str) -> bool:
    return table in sa.inspect(bind).get_table_names()


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, "rd_journal_line_details"):
        return
    if _has_column(bind, "rd_journal_line_details", "is_overseas"):
        return
    # SQLite ADD COLUMN 带常量 default 无需 batch_alter_table（batch 只用于 drop/改约束）
    op.add_column(
        "rd_journal_line_details",
        sa.Column("is_overseas", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_column(bind, "rd_journal_line_details", "is_overseas"):
        return
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("rd_journal_line_details") as batch:
            batch.drop_column("is_overseas")
    else:
        op.drop_column("rd_journal_line_details", "is_overseas")
