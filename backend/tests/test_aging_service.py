# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""应收/应付账龄口径回归测试：方向识别、按客商 FIFO 核销、子科目覆盖及反向余额分列。"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from core.money import ZERO, money
from db.base import Base
import db.models  # noqa: F401
from db.models import ChartAccount, JournalEntry, JournalLine
from db.session import get_engine, session_scope
from services.accounting_core_service import ensure_tenant
from services.aging_service import query_ap_aging, query_ar_aging
from services.auxiliary_service import create_master


async def _setup(company_id: str) -> None:
    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with session_scope() as session:
        await ensure_tenant(session, company_id, "owner-1")


async def _add_sub_account(company_id: str, code: str, name: str, parent_code: str, normal_side: str) -> None:
    async with session_scope() as session:
        session.add(
            ChartAccount(
                id=f"acct-{company_id}-{code}",
                company_id=company_id,
                code=code,
                name=name,
                parent_code=parent_code,
                level=2,
                category="资产" if normal_side == "debit" else "负债",
                type="资产" if normal_side == "debit" else "负债",
                normal_side=normal_side,
                is_leaf=True,
                is_system=False,
                is_active=True,
                created_at="2026-09-30T00:00:00+00:00",
                updated_at="2026-09-30T00:00:00+00:00",
            )
        )


async def _post_entry(
    company_id: str,
    entry_id: str,
    occurred: date,
    summary: str,
    lines: list[tuple[str, str, str, Decimal, dict | None]],
    *,
    entry_type: str = "standard",
) -> None:
    async with session_scope() as session:
        entry = JournalEntry(
            id=entry_id,
            company_id=company_id,
            entry_type=entry_type,
            status="posted",
            occurred_on=occurred,
            period_start=occurred.replace(day=1),
            summary=summary,
            created_by="owner-1",
            metadata_json={"source": "manual"},
        )
        session.add(entry)
        await session.flush()
        for idx, (direction, acct_code, acct_name, amount, aux) in enumerate(lines, start=1):
            session.add(
                JournalLine(
                    id=f"{entry_id}-l{idx}",
                    company_id=company_id,
                    journal_entry_id=entry_id,
                    line_no=idx,
                    direction=direction,
                    account_id=f"acct-{company_id}-{acct_code}",
                    account_code=acct_code,
                    account_name=acct_name,
                    amount=amount,
                    auxiliary=aux or {},
                )
            )


@pytest.mark.asyncio
async def test_ar_aging_separates_credit_prepayment_balances_from_receivables():
    """期初 1122/112201 负应收（贷方预收）不得反号计入客户欠款，而应单独分列为贷方余额。"""
    cid = "c-aging-neg-ar"
    await _setup(cid)
    await _add_sub_account(cid, "112201", "应收账款-宏翔", "1122", "debit")

    p_huashitong = await create_master(cid, "partner", {"name": "海南华世通科技有限公司"}, user_id="owner-1")
    p_shengfulong = await create_master(cid, "partner", {"name": "盛孚龙科技（海南）有限公司"}, user_id="owner-1")
    p_hongxiang = await create_master(cid, "partner", {"name": "海南宏翔金属处理材料有限公司"}, user_id="owner-1")
    p_enchi = await create_master(cid, "partner", {"name": "海南恩驰贸易有限公司"}, user_id="owner-1")

    # 借：1122 (华世通 1140 + 盛孚龙 5200) = 6340；贷：112201 (宏翔 5900) + 1122 (恩驰 929) = 6829
    # 倒推总账净额 = 6340 - 6829 = -489
    await _post_entry(
        cid,
        "op-neg-ar",
        date(2026, 9, 30),
        "期初余额",
        [
            ("debit", "1122", "应收账款", Decimal("1140.00"), {"partner_id": p_huashitong["id"], "partner_name": p_huashitong["name"]}),
            ("debit", "1122", "应收账款", Decimal("5200.00"), {"partner_id": p_shengfulong["id"], "partner_name": p_shengfulong["name"]}),
            ("credit", "112201", "应收账款-宏翔", Decimal("5900.00"), {"partner_id": p_hongxiang["id"], "partner_name": p_hongxiang["name"]}),
            ("credit", "1122", "应收账款", Decimal("929.00"), {"partner_id": p_enchi["id"], "partner_name": p_enchi["name"]}),
            ("debit", "1002", "银行存款", Decimal("489.00"), {}),
        ],
        entry_type="opening",
    )

    ar = await query_ar_aging(cid, "2026-12-17", group_by="partner")
    assert Decimal(ar["total"]) == Decimal("6340.00")
    assert {g["partnerName"]: g["total"] for g in ar["groups"]} == {
        "海南华世通科技有限公司": "1140.00",
        "盛孚龙科技（海南）有限公司": "5200.00",
    }
    assert Decimal(ar["oppositeTotal"]) == Decimal("6829.00")
    assert {g["partnerName"]: g["total"] for g in ar["oppositeGroups"]} == {
        "海南宏翔金属处理材料有限公司": "5900.00",
        "海南恩驰贸易有限公司": "929.00",
    }
    # 账龄主表合计 − 反向余额合计 严格等于 1122* 净额
    assert Decimal(ar["total"]) - Decimal(ar["oppositeTotal"]) == Decimal("-489.00")


@pytest.mark.asyncio
async def test_ar_aging_fifo_settlement_clears_paid_and_ages_remaining():
    """同客商收到回款后按 FIFO 冲抵最早挂账；收清自动退出，不再出现借+贷翻倍。"""
    cid = "c-aging-fifo-ar"
    await _setup(cid)
    cust_a = await create_master(cid, "partner", {"name": "甲客户"}, user_id="owner-1")
    cust_b = await create_master(cid, "partner", {"name": "乙客户"}, user_id="owner-1")
    aux_a = {"partner_id": cust_a["id"], "partner_name": cust_a["name"]}
    aux_b = {"partner_id": cust_b["id"], "partner_name": cust_b["name"]}

    # 甲客户：9-01 挂 5000，11-20 挂 3000，11-25 回款 6000 → 早笔 5000 全清，晚笔剩 2000（30天内）
    await _post_entry(
        cid, "ar-a1", date(2026, 9, 1), "甲销售1",
        [("debit", "1122", "应收账款", Decimal("5000.00"), aux_a), ("credit", "5001", "主营业务收入", Decimal("5000.00"), {})],
    )
    await _post_entry(
        cid, "ar-a2", date(2026, 11, 20), "甲销售2",
        [("debit", "1122", "应收账款", Decimal("3000.00"), aux_a), ("credit", "5001", "主营业务收入", Decimal("3000.00"), {})],
    )
    await _post_entry(
        cid, "ar-a-pay", date(2026, 11, 25), "甲回款",
        [("debit", "1002", "银行存款", Decimal("6000.00"), {}), ("credit", "1122", "应收账款", Decimal("6000.00"), aux_a)],
    )

    # 乙客户：10-10 挂 1500，10-20 全额回款 1500 → 净额归零退出账龄
    await _post_entry(
        cid, "ar-b1", date(2026, 10, 10), "乙销售",
        [("debit", "1122", "应收账款", Decimal("1500.00"), aux_b), ("credit", "5001", "主营业务收入", Decimal("1500.00"), {})],
    )
    await _post_entry(
        cid, "ar-b-pay", date(2026, 10, 20), "乙回款",
        [("debit", "1002", "银行存款", Decimal("1500.00"), {}), ("credit", "1122", "应收账款", Decimal("1500.00"), aux_b)],
    )

    ar = await query_ar_aging(cid, "2026-11-30", group_by="partner")
    assert ar["total"] == "2000.00"
    assert ar["count"] == 1
    assert len(ar["groups"]) == 1
    g_a = ar["groups"][0]
    assert g_a["partnerName"] == "甲客户"
    assert g_a["total"] == "2000.00"
    assert g_a["buckets"] == [
        {
            "label": "30天内",
            "total": "2000.00",
            "count": 1,
            "items": [
                {
                    "entryId": "ar-a2",
                    "voucherRef": None,
                    "date": "2026-11-20",
                    "title": "甲销售2",
                    "amount": "2000.00",
                    "direction": "借",
                    "days": 10,
                    "bucket": "30天内",
                }
            ],
        }
    ]
    assert ar["oppositeTotal"] == "0.00"

    # 按凭证视图（group_by='none'）同样只见剩余 2000.00
    ar_flat = await query_ar_aging(cid, "2026-11-30", group_by="none")
    assert ar_flat["total"] == "2000.00"
    assert ar_flat["count"] == 1


@pytest.mark.asyncio
async def test_ar_aging_opening_prepayment_cleared_by_subsequent_invoice():
    """期初贷 112201 ¥5,900，10 月开票借 112201 ¥5,900 后，主表与反向余额双双归零。"""
    cid = "c-aging-hx-clear"
    await _setup(cid)
    await _add_sub_account(cid, "112201", "应收账款-宏翔", "1122", "debit")
    hx = await create_master(cid, "partner", {"name": "海南宏翔金属处理材料有限公司"}, user_id="owner-1")
    aux_hx = {"partner_id": hx["id"], "partner_name": hx["name"]}

    await _post_entry(
        cid, "op-hx", date(2026, 9, 30), "期初余额",
        [
            ("credit", "112201", "应收账款-宏翔", Decimal("5900.00"), aux_hx),
            ("debit", "1002", "银行存款", Decimal("5900.00"), {}),
        ],
        entry_type="opening",
    )
    await _post_entry(
        cid, "sale-hx", date(2026, 10, 28), "开票冲期初预收",
        [
            ("debit", "112201", "应收账款-宏翔", Decimal("5900.00"), aux_hx),
            ("credit", "5001", "主营业务收入", Decimal("5900.00"), {}),
        ],
    )

    ar = await query_ar_aging(cid, "2026-10-31", group_by="partner")
    assert ar["total"] == "0.00"
    assert ar["groups"] == []
    assert ar["oppositeTotal"] == "0.00"
    assert ar["oppositeGroups"] == []


@pytest.mark.asyncio
async def test_ap_aging_separates_debit_prepayment_and_clears_on_payment():
    """AP（2202*）完全对称：贷方应付进主表，借方付款冲抵，期初借方预付（-2400）进 oppositeGroups。"""
    cid = "c-aging-ap-sym"
    await _setup(cid)
    await _add_sub_account(cid, "220205", "应付账款-东方信联", "2202", "credit")

    sup_paid = await create_master(cid, "partner", {"name": "已结清供应商"}, user_id="owner-1")
    sup_open = await create_master(cid, "partner", {"name": "未付供应商"}, user_id="owner-1")
    sup_pre = await create_master(cid, "partner", {"name": "东方信联"}, user_id="owner-1")

    await _post_entry(
        cid, "ap-op", date(2026, 9, 30), "期初余额",
        [
            ("credit", "2202", "应付账款", Decimal("1000.00"), {"partner_id": sup_paid["id"], "partner_name": sup_paid["name"]}),
            ("credit", "2202", "应付账款", Decimal("3000.00"), {"partner_id": sup_open["id"], "partner_name": sup_open["name"]}),
            ("debit", "220205", "应付账款-东方信联", Decimal("2400.00"), {"partner_id": sup_pre["id"], "partner_name": sup_pre["name"]}),
            ("credit", "1002", "银行存款", Decimal("1600.00"), {}),
        ],
        entry_type="opening",
    )
    await _post_entry(
        cid, "ap-pay-1", date(2026, 10, 15), "付款给已结清供应商",
        [
            ("debit", "2202", "应付账款", Decimal("1000.00"), {"partner_id": sup_paid["id"], "partner_name": sup_paid["name"]}),
            ("credit", "1002", "银行存款", Decimal("1000.00"), {}),
        ],
    )

    ap = await query_ap_aging(cid, "2026-10-31", group_by="partner")
    assert ap["total"] == "3000.00"
    assert [g["partnerName"] for g in ap["groups"]] == ["未付供应商"]
    assert ap["oppositeTotal"] == "2400.00"
    assert [g["partnerName"] for g in ap["oppositeGroups"]] == ["东方信联"]


@pytest.mark.asyncio
async def test_ar_aging_uses_live_partner_name_after_rename():
    """改客商档案名称后，账龄表必须实时显示主数据最新名称而非历史分录快照名。"""
    from services.auxiliary_service import update_master

    cid = "c-aging-live-rename"
    await _setup(cid)
    partner = await create_master(cid, "partner", {"name": "旧名字科技有限公司"}, user_id="owner-1")
    await _post_entry(
        cid,
        "ar-rename-1",
        date(2026, 10, 10),
        "客户应收",
        [
            ("debit", "1122", "应收账款", Decimal("1800.00"), {"partner_id": partner["id"], "partner_name": "旧名字科技有限公司"}),
            ("credit", "5001", "主营业务收入", Decimal("1800.00"), {}),
        ],
    )
    await update_master(cid, "partner", partner["id"], {"name": "纠正后科技有限公司"}, user_id="owner-1")

    ar = await query_ar_aging(cid, "2026-10-31", group_by="partner")
    assert [g["partnerName"] for g in ar["groups"]] == ["纠正后科技有限公司"]
