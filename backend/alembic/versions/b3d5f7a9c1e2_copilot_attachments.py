# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""新增 copilot_attachments（Copilot 对话临时图片）。

- 只存归一化后的 JPEG 副本，原图不落盘；expires_at 到期后由清理任务删除。
- 与 attachments 分表：聊天临时图片不进入会计原件台账，也不参与原件 sha256 去重。
- 回滚方式：downgrade() 删除本表（仅影响聊天临时图，不触碰会计数据）。

Revision ID: b3d5f7a9c1e2
Revises: d5b7e1f3a9c2
Create Date: 2026-12-04
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "b3d5f7a9c1e2"
down_revision = "d5b7e1f3a9c2"
branch_labels = None
depends_on = None


def _has_table(bind, table: str) -> bool:
    return table in sa.inspect(bind).get_table_names()


def upgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, "copilot_attachments"):
        return
    op.create_table(
        "copilot_attachments",
        sa.Column("id", sa.String(length=128), nullable=False),
        sa.Column("company_id", sa.String(length=128), nullable=False),
        sa.Column("user_id", sa.String(length=128), nullable=False, server_default=""),
        sa.Column("file_name", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("file_ext", sa.String(length=16), nullable=False, server_default="jpg"),
        sa.Column("mime_type", sa.String(length=32), nullable=False, server_default="image/jpeg"),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("original_size_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("stored_name", sa.String(length=255), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("height", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["company_id"],
            ["auth_companies.company_id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "company_id",
            "content_sha256",
            name="uq_copilot_attachment_company_sha256",
        ),
    )
    op.create_index(
        "ix_copilot_attachments_company_expires",
        "copilot_attachments",
        ["company_id", "expires_at"],
    )


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind, "copilot_attachments"):
        return
    op.drop_index("ix_copilot_attachments_company_expires", table_name="copilot_attachments")
    op.drop_table("copilot_attachments")
