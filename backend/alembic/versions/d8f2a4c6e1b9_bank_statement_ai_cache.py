# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""bank_statements 增加 ai_classify_cache 列持久化 LLM 分类/匹配缓存。

背景：结账向导第二步每次操作触发全量重载都会调用 /api/bank/ai-suggest，
未命中规则的流水会重复调用大模型，既耗时又造成分类结果在刷新间摇摆。
在 bank_statements 上增加可空文本列保存按内容指纹索引的 LLM 原始结果，
避免重复推理并保持页面多次操作间顺序与分级稳定。

不涉及账务凭证/分录表，也不修改任何存量数据。
回滚方式：downgrade() 删除 bank_statements.ai_classify_cache 列即可。

Revision ID: d8f2a4c6e1b9
Revises: d7e2a9c4b1f8
Create Date: 2026-12-17
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "d8f2a4c6e1b9"
down_revision = "d7e2a9c4b1f8"
branch_labels = None
depends_on = None

_COLUMN_NAME = "ai_classify_cache"


def _column_names(bind, table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(bind).get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("bank_statements"):
        return
    if _COLUMN_NAME not in _column_names(bind, "bank_statements"):
        op.add_column("bank_statements", sa.Column(_COLUMN_NAME, sa.Text, nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("bank_statements"):
        return
    if _COLUMN_NAME in _column_names(bind, "bank_statements"):
        op.drop_column("bank_statements", _COLUMN_NAME)
