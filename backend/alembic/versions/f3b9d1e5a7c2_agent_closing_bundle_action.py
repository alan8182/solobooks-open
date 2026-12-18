# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""Agent 结账修复包动作：agent_actions.action_type 放行 propose_closing_bundle。"""

from alembic import op
import sqlalchemy as sa


revision = "f3b9d1e5a7c2"
down_revision = "e1c3f5a7b9d2"
branch_labels = None
depends_on = None

_CHECK_WITH_BUNDLE = (
    "action_type IN ('propose_voucher','propose_vouchers','propose_manual_voucher',"
    "'propose_match','propose_accrual','propose_closing_bundle',"
    "'propose_company_setup','propose_opening_balance')"
)
_CHECK_BEFORE = (
    "action_type IN ('propose_voucher','propose_vouchers','propose_manual_voucher',"
    "'propose_match','propose_accrual','propose_company_setup','propose_opening_balance')"
)


def _sqlite_agent_actions_table(check_expression: str) -> sa.Table:
    return sa.Table(
        "agent_actions",
        sa.MetaData(),
        sa.Column("id", sa.String(128), primary_key=True),
        sa.Column("company_id", sa.String(128), nullable=False),
        sa.Column("user_id", sa.String(128), nullable=False),
        sa.Column("conversation_id", sa.String(128)),
        sa.Column("action_type", sa.String(64), nullable=False),
        sa.Column("title", sa.String(255), nullable=False, server_default=""),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("result", sa.JSON()),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.Column("resolved_by", sa.String(128)),
        sa.CheckConstraint("status IN ('pending','approved','rejected','expired')", name="ck_agent_action_status"),
        sa.CheckConstraint(check_expression, name="ck_agent_action_type"),
    )


def _alter_action_type_check(old_expression: str, new_expression: str) -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        table = _sqlite_agent_actions_table(old_expression)
        with op.batch_alter_table("agent_actions", recreate="always", copy_from=table) as batch:
            batch.drop_constraint("ck_agent_action_type", type_="check")
            batch.create_check_constraint("ck_agent_action_type", new_expression)
    else:
        op.drop_constraint("ck_agent_action_type", "agent_actions", type_="check")
        op.create_check_constraint("ck_agent_action_type", "agent_actions", new_expression)


def upgrade() -> None:
    _alter_action_type_check(_CHECK_BEFORE, _CHECK_WITH_BUNDLE)


def downgrade() -> None:
    _alter_action_type_check(_CHECK_WITH_BUNDLE, _CHECK_BEFORE)
