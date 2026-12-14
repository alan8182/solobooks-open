# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""Agent 调账凭证动作：agent_actions.action_type 放行 propose_manual_voucher。"""

from alembic import op


revision = "c2e4f6a8b0d2"
down_revision = "a7c9e2b4f601"
branch_labels = None
depends_on = None

_CHECK_WITH_MANUAL = (
    "action_type IN ('propose_voucher','propose_vouchers','propose_manual_voucher',"
    "'propose_match','propose_accrual','propose_company_setup','propose_opening_balance')"
)
_CHECK_BEFORE = (
    "action_type IN ('propose_voucher','propose_vouchers','propose_match',"
    "'propose_accrual','propose_company_setup','propose_opening_balance')"
)


def _alter_action_type_check(expression: str) -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("agent_actions", recreate="always") as batch:
            batch.drop_constraint("ck_agent_action_type", type_="check")
            batch.create_check_constraint("ck_agent_action_type", expression)
    else:
        op.drop_constraint("ck_agent_action_type", "agent_actions", type_="check")
        op.create_check_constraint("ck_agent_action_type", "agent_actions", expression)


def upgrade() -> None:
    _alter_action_type_check(_CHECK_WITH_MANUAL)


def downgrade() -> None:
    _alter_action_type_check(_CHECK_BEFORE)
