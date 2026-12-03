# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""股东主数据表（shareholders）：认缴/实缴、出资比例与单一经营者标记。

回滚方式：downgrade 直接 drop shareholders 表（本迁移只新增表与行，
不修改任何既有数据）；回填行随表一起删除，无残留。

回填范围（幂等，A2）：仅对「当前没有任何股东行」的公司，从
employees.is_owner=1 的在职员工生成股东行（is_controller=true）——
把既有「唯一真值」平移为新主数据，不猜、不扩散；重跑因存在性判断
自动跳过。

Revision ID: a1b3c5d7e9f1
Revises: b4a8f2c6d1e9
Create Date: 2026-11-30
"""

from __future__ import annotations

import hashlib

import sqlalchemy as sa
from alembic import op

revision = "a1b3c5d7e9f1"
down_revision = "b4a8f2c6d1e9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "shareholders",
        sa.Column("id", sa.String(128), primary_key=True),
        sa.Column(
            "company_id",
            sa.String(128),
            sa.ForeignKey("auth_companies.company_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("entity_type", sa.String(16), nullable=False, server_default="natural"),
        sa.Column("subscribed_capital", sa.Numeric(20, 2), nullable=True),
        sa.Column("capital_ratio", sa.String(32), nullable=False, server_default=""),
        sa.Column("tax_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("is_controller", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("partner_id", sa.String(128), sa.ForeignKey("partners.id"), nullable=True),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("entity_type IN ('natural','corporate')", name="ck_shareholder_entity_type"),
    )
    op.create_index("ix_shareholder_company_name", "shareholders", ["company_id", "name"])
    op.create_index(
        "uq_shareholders_company_name_active",
        "shareholders",
        ["company_id", "name"],
        unique=True,
        sqlite_where=sa.text("is_active"),
        postgresql_where=sa.text("is_active"),
    )
    op.create_index(
        "uq_shareholders_company_controller",
        "shareholders",
        ["company_id"],
        unique=True,
        sqlite_where=sa.text("is_controller"),
        postgresql_where=sa.text("is_controller"),
    )

    _backfill_from_owner_employees()


def _backfill_from_owner_employees() -> None:
    """employees.is_owner=1 → 股东行（仅限当前没有任何股东行的公司，幂等）。"""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("shareholders") or not inspector.has_table("employees"):
        return
    employee_columns = {col["name"] for col in inspector.get_columns("employees")}
    # 老库可能缺列（与 auxiliary_service._boss_display_name 同款防御）
    if not {"company_id", "name", "is_owner", "is_active"} <= employee_columns:
        return

    rows = bind.execute(
        sa.text(
            "SELECT DISTINCT e.company_id AS company_id, e.name AS name "
            "FROM employees e "
            "WHERE e.is_owner = 1 AND e.is_active = 1 "
            "AND e.name != '' "
            "AND NOT EXISTS (SELECT 1 FROM shareholders s WHERE s.company_id = e.company_id)"
        )
    ).fetchall()
    for row in rows:
        bind.execute(
            sa.text(
                "INSERT INTO shareholders (id, company_id, name, entity_type, is_controller, note, is_active) "
                "VALUES (:id, :company_id, :name, 'natural', TRUE, '', TRUE)"
            ),
            {
                # id 必须按「公司:姓名」取哈希：只按姓名哈希时，两个不同公司
                # 恰好同名老板会撞主键（2026-11-30 全量 pytest 实测 c-sal-pg-flags
                # 与 c-sh-backfill 都是「杨云飞」触发 UNIQUE constraint failed）
                "id": "sh-" + hashlib.sha256(
                    f"{row.company_id}:{row.name}".encode("utf-8")
                ).hexdigest()[:10],
                "company_id": row.company_id,
                "name": row.name,
            },
        )


def downgrade() -> None:
    op.drop_index("uq_shareholders_company_controller", table_name="shareholders")
    op.drop_index("uq_shareholders_company_name_active", table_name="shareholders")
    op.drop_index("ix_shareholder_company_name", table_name="shareholders")
    op.drop_table("shareholders")
