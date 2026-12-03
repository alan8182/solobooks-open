# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""员工档案增加身份证号、银行卡号（选填 PII）。

回滚方式：downgrade() 删除部分唯一索引并删除两列；
不修改任何存量员工数据，也不触碰账务表。

Revision ID: b9c1e4f7a2d6
Revises: a8d4e9c2f1b7
Create Date: 2026-12-03
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "b9c1e4f7a2d6"
down_revision = "a8d4e9c2f1b7"
branch_labels = None
depends_on = None

_INDEX_NAME = "uq_employees_company_idcard_nonempty"
_INDEX_WHERE = "id_card_no IS NOT NULL AND id_card_no != ''"


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("employees"):
        return

    columns = {col["name"] for col in inspector.get_columns("employees")}
    if "id_card_no" not in columns:
        op.add_column("employees", sa.Column("id_card_no", sa.Text(), nullable=True))
    if "bank_account_no" not in columns:
        op.add_column("employees", sa.Column("bank_account_no", sa.Text(), nullable=True))

    indexes = {idx["name"] for idx in inspector.get_indexes("employees")}
    if _INDEX_NAME not in indexes:
        op.create_index(
            _INDEX_NAME,
            "employees",
            ["company_id", "id_card_no"],
            unique=True,
            sqlite_where=sa.text(_INDEX_WHERE),
            postgresql_where=sa.text(_INDEX_WHERE),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("employees"):
        return

    indexes = {idx["name"] for idx in inspector.get_indexes("employees")}
    if _INDEX_NAME in indexes:
        op.drop_index(_INDEX_NAME, table_name="employees")

    columns = {col["name"] for col in inspector.get_columns("employees")}
    if "bank_account_no" in columns:
        op.drop_column("employees", "bank_account_no")
    if "id_card_no" in columns:
        op.drop_column("employees", "id_card_no")
