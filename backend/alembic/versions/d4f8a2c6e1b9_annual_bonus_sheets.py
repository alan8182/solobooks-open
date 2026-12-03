# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""年终奖独立主单与明细表（annual_bonus_sheets / annual_bonus_records）。

回滚方式：downgrade() 直接先删 annual_bonus_records 再删 annual_bonus_sheets
（本迁移纯新增表，不修改任何既有表结构或存量数据），可安全无损回滚。

PostgreSQL 下对 solobooks_app 授予标准 DML 权限（幂等 DO 块，SQLite 跳过）。

Revision ID: d4f8a2c6e1b9
Revises: a1b3c5d7e9f1
Create Date: 2026-11-30
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "d4f8a2c6e1b9"
down_revision = "a1b3c5d7e9f1"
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
        'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.annual_bonus_sheets TO %I',
        app_role
    );
    EXECUTE format(
        'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.annual_bonus_records TO %I',
        app_role
    );
END
$$;
"""


def upgrade() -> None:
    op.create_table(
        "annual_bonus_sheets",
        sa.Column("id", sa.String(128), primary_key=True),
        sa.Column("company_id", sa.String(128), nullable=False),
        sa.Column("fiscal_year", sa.Integer(), nullable=False),
        sa.Column("batch_no", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("title", sa.String(128), nullable=False, server_default=""),
        sa.Column("accrual_month", sa.String(7), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="draft"),
        sa.Column("accrual_voucher_id", sa.String(128), nullable=True),
        sa.Column("payment_voucher_id", sa.String(128), nullable=True),
        sa.Column("tax_paid_voucher_id", sa.String(128), nullable=True),
        sa.Column("tax_settlement_mode", sa.String(32), nullable=False, server_default="separate"),
        sa.Column("tax_combined_note", sa.String(255), nullable=False, server_default=""),
        sa.Column("accrual_generation", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("payment_generation", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tax_generation", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.String(64), nullable=False),
        sa.Column("updated_at", sa.String(64), nullable=False),
        sa.UniqueConstraint("company_id", "fiscal_year", "batch_no", name="uq_annual_bonus_company_year_batch"),
    )
    op.create_index("ix_annual_bonus_sheets_company_year", "annual_bonus_sheets", ["company_id", "fiscal_year"])

    op.create_table(
        "annual_bonus_records",
        sa.Column("id", sa.String(128), primary_key=True),
        sa.Column(
            "sheet_id",
            sa.String(128),
            sa.ForeignKey("annual_bonus_sheets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("employee_id", sa.String(128), nullable=False),
        sa.Column("employee_name", sa.String(255), nullable=False),
        sa.Column("bonus_amount", sa.Numeric(20, 2), nullable=False, server_default="0.00"),
        sa.Column("tax_mode", sa.String(16), nullable=False, server_default="separate"),
        sa.Column("personal_tax", sa.Numeric(20, 2), nullable=False, server_default="0.00"),
        sa.Column("tax_overridden", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("net_amount", sa.Numeric(20, 2), nullable=False, server_default="0.00"),
        sa.Column("created_at", sa.String(64), nullable=False),
        sa.Column("updated_at", sa.String(64), nullable=False),
        sa.UniqueConstraint("sheet_id", "employee_id", name="uq_annual_bonus_record_sheet_emp"),
    )
    op.create_index("ix_annual_bonus_records_sheet", "annual_bonus_records", ["sheet_id"])
    op.create_index("ix_annual_bonus_records_employee", "annual_bonus_records", ["employee_id"])

    if op.get_bind().dialect.name == "postgresql":
        op.execute(sa.text(_APP_GRANT_SQL))


def downgrade() -> None:
    op.drop_index("ix_annual_bonus_records_employee", table_name="annual_bonus_records")
    op.drop_index("ix_annual_bonus_records_sheet", table_name="annual_bonus_records")
    op.drop_table("annual_bonus_records")
    op.drop_index("ix_annual_bonus_sheets_company_year", table_name="annual_bonus_sheets")
    op.drop_table("annual_bonus_sheets")
