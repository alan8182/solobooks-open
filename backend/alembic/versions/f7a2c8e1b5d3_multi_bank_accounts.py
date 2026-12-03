# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""多对公银行账户档案（bank_accounts）与流水账户归属（bank_statements.bank_account_id）。

回滚方式：downgrade() 删除 bank_statements.bank_account_id 索引/列与 bank_accounts 表；
本迁移不修改任何凭证（journal_entries/journal_lines）或已关账期间数据。

数据回填（幂等，A2）：
对已有 bank_statements 记录但尚无 bank_accounts 的公司，自动生成一条「默认对公账户」
（is_default=true, account_type='basic'），并将该函数下 bank_account_id IS NULL 的历史流水
回填到默认账户。重复执行因存在性判断自动跳过。

Revision ID: f7a2c8e1b5d3
Revises: e6b9d3f2a4c8
Create Date: 2026-12-03
"""

from __future__ import annotations

import hashlib

import sqlalchemy as sa
from alembic import op

revision = "f7a2c8e1b5d3"
down_revision = "e6b9d3f2a4c8"
branch_labels = None
depends_on = None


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
    inspector = sa.inspect(bind)

    if not inspector.has_table("bank_accounts"):
        op.create_table(
            "bank_accounts",
            sa.Column("id", sa.String(128), primary_key=True),
            sa.Column(
                "company_id",
                sa.String(128),
                sa.ForeignKey("auth_companies.company_id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("name", sa.String(255), nullable=False),
            sa.Column("bank_name", sa.String(128), nullable=False, server_default=""),
            sa.Column("account_no", sa.String(64), nullable=False, server_default=""),
            sa.Column("account_type", sa.String(16), nullable=False, server_default="general"),
            sa.Column("opening_balance", sa.Numeric(20, 2), nullable=False, server_default="0.00"),
            sa.Column("is_default", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default="1"),
            sa.Column("note", sa.Text(), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.CheckConstraint("account_type IN ('basic','general')", name="ck_bank_account_type"),
        )
        op.create_index("ix_bank_account_company_active", "bank_accounts", ["company_id", "is_active"])
        op.create_index(
            "uq_bank_accounts_company_name_active",
            "bank_accounts",
            ["company_id", "name"],
            unique=True,
            sqlite_where=sa.text("is_active"),
            postgresql_where=sa.text("is_active"),
        )
        op.create_index(
            "uq_bank_accounts_company_default",
            "bank_accounts",
            ["company_id"],
            unique=True,
            sqlite_where=sa.text("is_default"),
            postgresql_where=sa.text("is_default"),
        )

    stmt_cols = _column_names(bind, "bank_statements")
    if stmt_cols:
        if "bank_account_id" not in stmt_cols:
            op.add_column(
                "bank_statements",
                sa.Column("bank_account_id", sa.String(128), nullable=True),
            )
        stmt_indexes = _index_names(bind, "bank_statements")
        if "idx_bank_company_account" not in stmt_indexes:
            op.create_index(
                "idx_bank_company_account",
                "bank_statements",
                ["company_id", "bank_account_id"],
            )
        _backfill_default_accounts(bind)


def _backfill_default_accounts(bind) -> None:
    """为已有银行流水的公司幂等补建默认对公账户并回填 bank_account_id。"""
    inspector = sa.inspect(bind)
    if not inspector.has_table("bank_accounts") or not inspector.has_table("bank_statements"):
        return

    # 仅回填 auth_companies 中实际存在的公司，避免测试/脏数据触发外键冲突
    has_companies = inspector.has_table("auth_companies")
    if has_companies:
        rows = bind.execute(
            sa.text(
                "SELECT DISTINCT bs.company_id AS company_id "
                "FROM bank_statements bs "
                "INNER JOIN auth_companies ac ON ac.company_id = bs.company_id "
                "WHERE bs.bank_account_id IS NULL OR bs.bank_account_id = ''"
            )
        ).fetchall()
    else:
        rows = bind.execute(
            sa.text(
                "SELECT DISTINCT company_id FROM bank_statements "
                "WHERE bank_account_id IS NULL OR bank_account_id = ''"
            )
        ).fetchall()

    for row in rows:
        cid = str(row.company_id or "").strip()
        if not cid:
            continue
        existing = bind.execute(
            sa.text(
                "SELECT id FROM bank_accounts "
                "WHERE company_id = :cid AND is_active = TRUE "
                "ORDER BY is_default DESC, created_at ASC LIMIT 1"
            ),
            {"cid": cid},
        ).fetchone()
        if existing:
            default_id = str(existing.id)
        else:
            default_id = "ba-def-" + hashlib.sha256(cid.encode("utf-8")).hexdigest()[:10]
            bind.execute(
                sa.text(
                    "INSERT INTO bank_accounts "
                    "(id, company_id, name, bank_name, account_no, account_type, opening_balance, is_default, is_active, note) "
                    "VALUES (:id, :cid, '默认对公账户', '', '', 'basic', 0.00, TRUE, TRUE, '系统迁移自动创建')"
                ),
                {"id": default_id, "cid": cid},
            )
        bind.execute(
            sa.text(
                "UPDATE bank_statements SET bank_account_id = :aid "
                "WHERE company_id = :cid AND (bank_account_id IS NULL OR bank_account_id = '')"
            ),
            {"aid": default_id, "cid": cid},
        )


def downgrade() -> None:
    bind = op.get_bind()
    stmt_indexes = _index_names(bind, "bank_statements")
    if "idx_bank_company_account" in stmt_indexes:
        op.drop_index("idx_bank_company_account", table_name="bank_statements")
    stmt_cols = _column_names(bind, "bank_statements")
    if "bank_account_id" in stmt_cols:
        with op.batch_alter_table("bank_statements") as batch_op:
            batch_op.drop_column("bank_account_id")

    inspector = sa.inspect(bind)
    if inspector.has_table("bank_accounts"):
        op.drop_index("uq_bank_accounts_company_default", table_name="bank_accounts")
        op.drop_index("uq_bank_accounts_company_name_active", table_name="bank_accounts")
        op.drop_index("ix_bank_account_company_active", table_name="bank_accounts")
        op.drop_table("bank_accounts")
