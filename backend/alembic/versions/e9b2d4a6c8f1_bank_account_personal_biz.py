# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""扩展 bank_accounts.account_type 支持个体工商户/个人独资企业「经营专用个人卡」（personal_biz）。

方言策略：
- PostgreSQL（生产）：幂等 DROP CONSTRAINT IF EXISTS ck_bank_account_type 后重建 CHECK 约束；
- SQLite（测试迁移验证）：显式重建 bank_accounts 并恢复全部 3 条索引（含 2 条部分唯一索引），
  避开 batch_alter_table 对 named CHECK / partial index 的方言差异。

回滚方式：downgrade() 将存量 account_type = 'personal_biz' 记录归一为 'general' 后，
恢复 ck_bank_account_type CHECK (account_type IN ('basic','general'))。
本迁移不修改任何凭证（journal_entries/journal_lines）或银行流水数据。

Revision ID: e9b2d4a6c8f1
Revises: b3d5f7a9c1e2
Create Date: 2026-12-07
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "e9b2d4a6c8f1"
down_revision = "b3d5f7a9c1e2"
branch_labels = None
depends_on = None

_TABLE = "bank_accounts"
_CONSTRAINT = "ck_bank_account_type"
_NEW_EXPR = "account_type IN ('basic','general','personal_biz')"
_OLD_EXPR = "account_type IN ('basic','general')"


def _sqlite_rebuild(bind, *, check_expr: str) -> None:
    tmp = f"{_TABLE}_rebuild_tmp"
    bind.execute(
        sa.text(
            f"CREATE TABLE {tmp} ("
            "  id VARCHAR(128) PRIMARY KEY,"
            "  company_id VARCHAR(128) NOT NULL REFERENCES auth_companies(company_id) ON DELETE CASCADE,"
            "  name VARCHAR(255) NOT NULL,"
            "  bank_name VARCHAR(128) NOT NULL DEFAULT '',"
            "  account_no VARCHAR(64) NOT NULL DEFAULT '',"
            "  account_type VARCHAR(16) NOT NULL DEFAULT 'general',"
            "  opening_balance NUMERIC(20, 2) NOT NULL DEFAULT 0.00,"
            "  is_default BOOLEAN NOT NULL DEFAULT 0,"
            "  is_active BOOLEAN NOT NULL DEFAULT 1,"
            "  note TEXT NOT NULL DEFAULT '',"
            "  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,"
            "  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,"
            f"  CONSTRAINT {_CONSTRAINT} CHECK ({check_expr})"
            ")"
        )
    )
    cols = (
        "id, company_id, name, bank_name, account_no, account_type, "
        "opening_balance, is_default, is_active, note, created_at, updated_at"
    )
    bind.execute(sa.text(f"INSERT INTO {tmp} ({cols}) SELECT {cols} FROM {_TABLE}"))
    bind.execute(sa.text(f"DROP TABLE {_TABLE}"))
    bind.execute(sa.text(f"ALTER TABLE {tmp} RENAME TO {_TABLE}"))
    bind.execute(
        sa.text(
            f"CREATE INDEX IF NOT EXISTS ix_bank_account_company_active ON {_TABLE} (company_id, is_active)"
        )
    )
    bind.execute(
        sa.text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_bank_accounts_company_name_active "
            f"ON {_TABLE} (company_id, name) WHERE is_active"
        )
    )
    bind.execute(
        sa.text(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_bank_accounts_company_default "
            f"ON {_TABLE} (company_id) WHERE is_default"
        )
    )


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(_TABLE):
        return

    if bind.dialect.name == "postgresql":
        op.execute(sa.text(f"ALTER TABLE {_TABLE} DROP CONSTRAINT IF EXISTS {_CONSTRAINT}"))
        op.create_check_constraint(_CONSTRAINT, _TABLE, _NEW_EXPR)
    else:
        _sqlite_rebuild(bind, check_expr=_NEW_EXPR)


def downgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table(_TABLE):
        return

    bind.execute(
        sa.text(f"UPDATE {_TABLE} SET account_type = 'general' WHERE account_type = 'personal_biz'")
    )
    if bind.dialect.name == "postgresql":
        op.execute(sa.text(f"ALTER TABLE {_TABLE} DROP CONSTRAINT IF EXISTS {_CONSTRAINT}"))
        op.create_check_constraint(_CONSTRAINT, _TABLE, _OLD_EXPR)
    else:
        _sqlite_rebuild(bind, check_expr=_OLD_EXPR)
