# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""发票台账：手动红冲后保留待重记快照。

手动红冲发票凭证时不再删除 ``invoices`` 行，而是：
- ``entry_id`` 置空，发票回到台账「待重新入账」列表；
- ``rebook_payload`` 保存原凭证 payload / 分录行快照，供「重新入账」直接
  生成草稿凭证，无需重新导入或重新解析电子原件；
- 电子原件继续挂在发票上，不再退回未匹配暂存。

回滚方式：``python scripts/migrate_local.py downgrade f8b2c4d6e0a1``
删除 ``rebook_payload`` 列；已释放的发票行与凭证均保持不变，不影响报表。

Revision ID: c9e1b3d5f7a2
Revises: f8b2c4d6e0a1
Create Date: 2026-12-11
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "c9e1b3d5f7a2"
down_revision = "f8b2c4d6e0a1"
branch_labels = None
depends_on = None

_JSON_TYPE = sa.JSON().with_variant(JSONB(), "postgresql")
_INVOICES = "invoices"
_COLUMN = "rebook_payload"


def _columns(bind) -> set[str]:
    if _INVOICES not in sa.inspect(bind).get_table_names():
        return set()
    return {column["name"] for column in sa.inspect(bind).get_columns(_INVOICES)}


def upgrade() -> None:
    bind = op.get_bind()
    if _COLUMN in _columns(bind):
        return
    op.add_column(_INVOICES, sa.Column(_COLUMN, _JSON_TYPE, nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    if _COLUMN not in _columns(bind):
        return
    with op.batch_alter_table(_INVOICES) as batch:
        batch.drop_column(_COLUMN)
