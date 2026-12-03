# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""老板私账升级：4 类业务模型、平台维度、生命周期状态机与公账凭证关联。

回滚方式：downgrade() 删除本次新增的索引与 8 个增量字段（保留原有数据列不变）。
数据回填（幂等）：
1. 按现有 direction / category / title 回填 record_type、platform、tax_deduct_expectation；
2. 修正历史硬编码 SQL 误将「小红书货款」改成「小红书平台保证金（不可用）」的脏数据；
3. 已有 substitute_entry_id 的记录自动迁移至 linked_entry_id 并标为 transferred。

Revision ID: e6b9d3f2a4c8
Revises: d4f8a2c6e1b9
Create Date: 2026-12-01
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "e6b9d3f2a4c8"
down_revision = "d4f8a2c6e1b9"
branch_labels = None
depends_on = None

_NEW_COLUMNS: tuple[tuple[str, sa.types.TypeEngine, str], ...] = (
    ("record_type", sa.String(32), "expense"),
    ("platform", sa.String(64), ""),
    ("tax_deduct_expectation", sa.String(32), "pending_invoice"),
    ("settlement_status", sa.String(32), "open"),
    ("linked_entry_id", sa.String(128), ""),
    ("linked_voucher_no", sa.String(64), ""),
    ("settled_at", sa.String(64), ""),
    ("settled_note", sa.Text(), ""),
)


def _column_names(bind, table: str) -> set[str]:
    inspector = sa.inspect(bind)
    if not inspector.has_table(table):
        return set()
    return {col["name"] for col in inspector.get_columns(table)}


def _index_names(bind, table: str) -> set[str]:
    inspector = sa.inspect(bind)
    if not inspector.has_table(table):
        return set()
    return {idx["name"] for idx in inspector.get_indexes(table)}


def upgrade() -> None:
    bind = op.get_bind()
    existing_cols = _column_names(bind, "private_expenses")
    if not existing_cols:
        return

    for col_name, col_type, default_val in _NEW_COLUMNS:
        if col_name not in existing_cols:
            op.add_column(
                "private_expenses",
                sa.Column(col_name, col_type, nullable=False, server_default=default_val),
            )

    existing_indexes = _index_names(bind, "private_expenses")
    if "ix_pe_company_status" not in existing_indexes:
        op.create_index("ix_pe_company_status", "private_expenses", ["company_id", "settlement_status"])
    if "ix_pe_company_linked" not in existing_indexes:
        op.create_index("ix_pe_company_linked", "private_expenses", ["company_id", "linked_entry_id"])

    # 1. 修复历史硬编码 SQL 误改「小红书货款」为「小红书平台保证金（不可用）」的脏数据
    bind.execute(
        sa.text(
            "UPDATE private_expenses "
            "SET private_account = '平台余额', is_available = 1 "
            "WHERE direction = 'income' "
            "AND private_account = '小红书平台保证金' "
            "AND (title LIKE '%货款%' OR title LIKE '%收款%' OR title LIKE '%收入%')"
        )
    )

    # 2. 回填 record_type
    bind.execute(
        sa.text(
            "UPDATE private_expenses SET record_type = 'deposit' "
            "WHERE category = '押金保证金'"
        )
    )
    bind.execute(
        sa.text(
            "UPDATE private_expenses SET record_type = 'income' "
            "WHERE direction = 'income' AND category != '押金保证金'"
        )
    )
    bind.execute(
        sa.text(
            "UPDATE private_expenses SET record_type = 'platform_deduction' "
            "WHERE (direction IS NULL OR direction = '' OR direction = 'expense') "
            "AND category != '押金保证金' "
            "AND (title LIKE '%退货%' OR title LIKE '%退款%' OR title LIKE '%佣金%' OR category = '平台服务费')"
        )
    )

    # 3. 回填 platform（平台/渠道归属）
    bind.execute(
        sa.text(
            "UPDATE private_expenses SET platform = '视频号小店' "
            "WHERE platform = '' AND (title LIKE '%视频号%' OR private_account LIKE '%视频号%')"
        )
    )
    bind.execute(
        sa.text(
            "UPDATE private_expenses SET platform = '小红书' "
            "WHERE platform = '' AND (title LIKE '%小红书%' OR private_account LIKE '%小红书%')"
        )
    )
    bind.execute(
        sa.text(
            "UPDATE private_expenses SET platform = '微信小店' "
            "WHERE platform = '' AND (title LIKE '%微信小店%' OR private_account LIKE '%微信小店%')"
        )
    )
    bind.execute(
        sa.text(
            "UPDATE private_expenses SET platform = '海外订阅' "
            "WHERE platform = '' AND ("
            "  LOWER(title) LIKE '%claude%' OR LOWER(title) LIKE '%gpt%' "
            "  OR LOWER(title) LIKE '%openai%' OR LOWER(title) LIKE '%cursor%'"
            ")"
        )
    )

    # 4. 回填 tax_deduct_expectation
    bind.execute(
        sa.text(
            "UPDATE private_expenses SET tax_deduct_expectation = 'invoiced' "
            "WHERE invoice_status = 'has_invoice'"
        )
    )
    bind.execute(
        sa.text(
            "UPDATE private_expenses SET tax_deduct_expectation = 'not_applicable' "
            "WHERE record_type IN ('deposit', 'income') AND invoice_status != 'has_invoice'"
        )
    )
    bind.execute(
        sa.text(
            "UPDATE private_expenses SET tax_deduct_expectation = 'permanent_no_invoice' "
            "WHERE record_type = 'expense' AND invoice_status != 'has_invoice' AND ("
            "  LOWER(title) LIKE '%claude%' OR LOWER(title) LIKE '%gpt%' "
            "  OR LOWER(title) LIKE '%openai%' OR LOWER(title) LIKE '%cursor%'"
            ")"
        )
    )

    # 5. 回填已关联正式凭证的旧数据
    bind.execute(
        sa.text(
            "UPDATE private_expenses "
            "SET linked_entry_id = substitute_entry_id, settlement_status = 'transferred' "
            "WHERE substitute_entry_id IS NOT NULL AND substitute_entry_id != '' "
            "AND linked_entry_id = ''"
        )
    )


def downgrade() -> None:
    bind = op.get_bind()
    existing_indexes = _index_names(bind, "private_expenses")
    if "ix_pe_company_linked" in existing_indexes:
        op.drop_index("ix_pe_company_linked", table_name="private_expenses")
    if "ix_pe_company_status" in existing_indexes:
        op.drop_index("ix_pe_company_status", table_name="private_expenses")

    existing_cols = _column_names(bind, "private_expenses")
    for col_name, _, _ in reversed(_NEW_COLUMNS):
        if col_name in existing_cols:
            op.drop_column("private_expenses", col_name)
