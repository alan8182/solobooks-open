# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""企业多账号邀请凭证表（company_invitations）。

回滚方式：downgrade() 删除 company_invitations 表及其索引；
本迁移不修改任何存量账务数据或已有表结构。

Revision ID: a8d4e9c2f1b7
Revises: f7a2c8e1b5d3
Create Date: 2026-12-03
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "a8d4e9c2f1b7"
down_revision = "f7a2c8e1b5d3"
branch_labels = None
depends_on = None

_APP_GRANT_SQL = """
DO $$
DECLARE
    app_role text;
BEGIN
    SELECT rolname INTO app_role FROM pg_roles WHERE rolname = 'solobooks_app';
    IF app_role IS NULL THEN
        RETURN;
    END IF;
    EXECUTE format(
        'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.company_invitations TO %I',
        app_role
    );
END
$$;
"""


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("company_invitations"):
        if bind.dialect.name == "postgresql":
            op.execute(sa.text(_APP_GRANT_SQL))
        return

    op.create_table(
        "company_invitations",
        sa.Column("id", sa.String(128), primary_key=True),
        sa.Column(
            "company_id",
            sa.String(128),
            sa.ForeignKey("auth_companies.company_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("role", sa.String(32), nullable=False),
        sa.Column("invitee_phone", sa.String(32), nullable=False, server_default=""),
        sa.Column("note", sa.String(255), nullable=False, server_default=""),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column(
            "invited_by",
            sa.String(128),
            sa.ForeignKey("auth_users.user_id"),
            nullable=False,
        ),
        sa.Column(
            "accepted_by",
            sa.String(128),
            sa.ForeignKey("auth_users.user_id"),
            nullable=True,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("role IN ('accountant','preparer','viewer')", name="ck_invitation_role"),
        sa.CheckConstraint(
            "status IN ('pending','accepted','revoked','expired')",
            name="ck_invitation_status",
        ),
    )
    op.create_index(
        "ix_company_invitations_company_status",
        "company_invitations",
        ["company_id", "status"],
    )
    op.create_index(
        "ix_company_invitations_expires",
        "company_invitations",
        ["expires_at"],
    )

    if bind.dialect.name == "postgresql":
        op.execute(sa.text(_APP_GRANT_SQL))


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("company_invitations"):
        return
    op.drop_index("ix_company_invitations_expires", table_name="company_invitations")
    op.drop_index("ix_company_invitations_company_status", table_name="company_invitations")
    op.drop_table("company_invitations")
