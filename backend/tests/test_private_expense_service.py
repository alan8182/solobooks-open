# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

import aiosqlite
import pytest

from core.errors import AccountingError
from services import entry_service
from services import private_expense_service as service


def _patch_sqlite(tmp_path, monkeypatch, filename="private-expenses.db"):
    db_path = tmp_path / filename

    async def get_test_conn():
        conn = await aiosqlite.connect(db_path)
        conn.row_factory = aiosqlite.Row
        return conn

    async def ignore_audit(*args, **kwargs):
        return None

    monkeypatch.setattr(service, "get_conn", get_test_conn)
    monkeypatch.setattr(service, "log_action", ignore_audit)
    return db_path


@pytest.mark.asyncio
async def test_summary_offsets_only_available_income_for_same_owner(tmp_path, monkeypatch):
    _patch_sqlite(tmp_path, monkeypatch, "pe-legacy.db")

    await service.create_expense("c1", "u1", {
        "title": "A代收款", "amount": 100, "direction": "income",
        "owner_name": "股东A", "private_account": "个人微信", "is_available": True,
    })
    await service.create_expense("c1", "u1", {
        "title": "A垫付款", "amount": 60, "direction": "expense",
        "owner_name": "股东A", "private_account": "个人微信",
    })
    await service.create_expense("c1", "u1", {
        "title": "B垫付款", "amount": 80, "direction": "expense",
        "owner_name": "股东B", "private_account": "个人支付宝",
    })
    await service.create_expense("c1", "u1", {
        "title": "平台扣缴收入", "amount": 50, "direction": "income",
        "owner_name": "平台", "private_account": "平台保证金", "is_available": False,
    })

    summary = await service.get_expense_summary("c1")
    owners = {item["owner_name"]: item for item in summary["owners"]}

    assert summary["income_amount"] == "150.00"
    assert summary["available_income_amount"] == "100.00"
    assert summary["expense_amount"] == "140.00"
    assert summary["offset_amount"] == "60.00"
    assert summary["balance_amount"] == "-40.00"
    assert owners["股东A"]["offset_amount"] == "60.00"
    assert owners["股东B"]["offset_amount"] == "0.00"
    assert owners["平台"]["available_income_amount"] == "0.00"


@pytest.mark.asyncio
async def test_owner_filter_applies_to_list_and_summary(tmp_path, monkeypatch):
    _patch_sqlite(tmp_path, monkeypatch, "pe-filter.db")

    for owner in ("股东A", "股东B"):
        await service.create_expense("c1", "u1", {
            "title": f"{owner}记录", "amount": 10, "direction": "income",
            "owner_name": owner, "private_account": "个人微信", "is_available": True,
        })

    listed = await service.list_expenses("c1", owner_name="股东B")
    summary = await service.get_expense_summary("c1", owner_name="股东B")

    assert listed["total"] == 1
    assert listed["items"][0]["owner_name"] == "股东B"
    assert summary["count"] == 1
    assert summary["owners"][0]["owner_name"] == "股东B"


@pytest.mark.asyncio
async def test_four_type_summary_and_platform_net_income_sync_with_filters(tmp_path, monkeypatch):
    _patch_sqlite(tmp_path, monkeypatch, "pe-v2-summary.db")

    # 复现真实业务：海外订阅 + 国内云主机 + 视频号小店收款/退货/佣金 + 保证金
    await service.create_expense("c1", "u1", {
        "title": "claude max 12月", "amount": "1538.90", "record_type": "expense",
        "platform": "海外订阅", "tax_deduct_expectation": "permanent_no_invoice",
        "occur_date": "2026-11-30", "owner_name": "沈剑", "private_account": "个人银行卡",
    })
    await service.create_expense("c1", "u1", {
        "title": "云主机费用", "amount": "350.00", "record_type": "expense",
        "platform": "个人日常", "tax_deduct_expectation": "pending_invoice",
        "occur_date": "2026-11-12", "owner_name": "沈剑", "private_account": "个人微信",
    })
    await service.create_expense("c1", "u1", {
        "title": "视频号小店11月货款", "amount": "500.00", "record_type": "income",
        "platform": "视频号小店", "occur_date": "2026-11-11",
        "owner_name": "沈剑", "private_account": "个人微信",
    })
    await service.create_expense("c1", "u1", {
        "title": "视频号小店退货", "amount": "10.00", "record_type": "platform_deduction",
        "platform": "视频号小店", "occur_date": "2026-11-28",
        "owner_name": "沈剑", "private_account": "个人微信",
    })
    await service.create_expense("c1", "u1", {
        "title": "视频号小店11月佣金", "amount": "100.00", "record_type": "platform_deduction",
        "platform": "视频号小店", "occur_date": "2026-11-21",
        "owner_name": "沈剑", "private_account": "个人微信",
    })
    await service.create_expense("c1", "u1", {
        "title": "小红书保证金", "amount": "1000.00", "record_type": "deposit",
        "platform": "小红书", "occur_date": "2026-11-26",
        "owner_name": "沈剑", "private_account": "个人支付宝",
    })

    summary = await service.get_expense_summary("c1")
    assert summary["open_expense_amount"] == "1888.90"
    assert summary["permanent_no_invoice_expense_amount"] == "1538.90"
    assert summary["pending_invoice_expense_amount"] == "350.00"
    assert summary["open_income_gross_amount"] == "500.00"
    assert summary["open_platform_deduction_amount"] == "110.00"
    assert summary["open_net_income_amount"] == "390.00"
    assert summary["open_deposit_amount"] == "1000.00"

    # 按平台筛选联动汇总
    vc_summary = await service.get_expense_summary("c1", platform="视频号小店")
    assert vc_summary["count"] == 3
    assert vc_summary["open_net_income_amount"] == "390.00"
    assert vc_summary["open_expense_amount"] == "0.00"


@pytest.mark.asyncio
async def test_transfer_to_ledger_and_duplicate_guard(tmp_path, monkeypatch):
    _patch_sqlite(tmp_path, monkeypatch, "pe-transfer.db")

    captured_payloads = []

    async def fake_save_entry(payload, *, user_id, company_id, confirm=False, **kwargs):
        captured_payloads.append(payload)
        return {
            "id": f"je-{len(captured_payloads)}",
            "voucherRef": f"VOU-202611-00000{len(captured_payloads)}",
            "voucherStatus": "posted",
            "title": payload["title"],
        }

    monkeypatch.setattr(entry_service, "save_entry", fake_save_entry)

    # 1. 永久无票支出勾选汇算清缴纳税调增
    exp = await service.create_expense("c1", "u1", {
        "title": "claude max 12月", "amount": "1538.90", "record_type": "expense",
        "category": "AI/软件订阅", "tax_deduct_expectation": "permanent_no_invoice",
        "occur_date": "2026-11-30", "owner_name": "本人", "private_account": "个人银行卡",
    })
    res_exp = await service.transfer_to_ledger("c1", exp["id"], "u1", {
        "billing_status": "no_invoice",
        "mark_tax_adjustment": True,
    })
    assert res_exp["expense"]["settlement_status"] == "transferred"
    assert res_exp["expense"]["linked_entry_id"] == "je-1"
    assert res_exp["expense"]["linked_voucher_no"] == "VOU-202611-000001"
    assert captured_payloads[0]["payer"] == "boss_personal"
    assert captured_payloads[0]["taxNonDeductible"] is True

    # 重复转公账拦截
    with pytest.raises(AccountingError) as exc_info:
        await service.transfer_to_ledger("c1", exp["id"], "u1", {})
    assert exc_info.value.code == "ALREADY_TRANSFERRED"

    # 2. 私户收入补开发票转公账（钱暂在私户 → boss_personal 挂 122102）
    inc = await service.create_expense("c1", "u1", {
        "title": "小红书货款", "amount": "150.00", "record_type": "income",
        "platform": "小红书", "occur_date": "2026-10-08",
        "owner_name": "本人", "private_account": "平台余额",
    })
    res_inc = await service.transfer_to_ledger("c1", inc["id"], "u1", {
        "billing_status": "has_invoice",
        "invoice_number": "263300000001",
        "fund_destination": "private_account",
    })
    assert res_inc["expense"]["settlement_status"] == "transferred"
    assert captured_payloads[1]["direction"] == "income"
    assert captured_payloads[1]["payer"] == "boss_personal"
    assert captured_payloads[1]["invoiceNumber"] == "263300000001"


@pytest.mark.asyncio
async def test_link_existing_entry_and_settle_deposit(tmp_path, monkeypatch):
    _patch_sqlite(tmp_path, monkeypatch, "pe-link-settle.db")

    async def fake_get_entry(entry_id, *, user_id, company_id):
        if entry_id == "je-rev":
            return {"id": "je-rev", "voucherStatus": "reversed", "title": "已冲销"}
        return {
            "id": entry_id,
            "voucherStatus": "posted",
            "voucherRef": "VOU-202611-000099",
            "title": "正式收入凭证",
            "billingStatus": "has_invoice",
        }

    monkeypatch.setattr(entry_service, "get_entry", fake_get_entry)

    inc = await service.create_expense("c1", "u1", {
        "title": "视频号货款", "amount": "500.00", "record_type": "income",
        "occur_date": "2026-11-11", "owner_name": "本人", "private_account": "个人微信",
    })
    with pytest.raises(AccountingError) as exc_info:
        await service.link_existing_entry("c1", inc["id"], "u1", "je-rev")
    assert exc_info.value.code == "ENTRY_REVERSED"

    linked = await service.link_existing_entry("c1", inc["id"], "u1", "je-ok", note="月底统一开票")
    assert linked["expense"]["settlement_status"] == "transferred"
    assert linked["expense"]["linked_voucher_no"] == "VOU-202611-000099"

    dep = await service.create_expense("c1", "u1", {
        "title": "微信小店保证金", "amount": "1000.00", "record_type": "deposit",
        "occur_date": "2026-11-09", "owner_name": "本人", "private_account": "个人微信",
    })
    settled = await service.settle_expense("c1", dep["id"], "u1", "returned", settled_at="2026-12-01", note="关店退回")
    assert settled["settlement_status"] == "returned"

    summary = await service.get_expense_summary("c1")
    assert summary["open_deposit_amount"] == "0.00"
    assert summary["returned_deposit_amount"] == "1000.00"
    assert summary["transferred_count"] == 1
