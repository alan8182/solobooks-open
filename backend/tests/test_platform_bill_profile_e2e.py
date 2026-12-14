# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""P0 端到端验证：仅新增 1 份声明式 Profile JSON（零代码修改）打通全链路。

验证范围：
1. 动态发现：`list_platform_metas()` / `get_platform_meta()` 自动暴露新平台；
2. 自动识别与解析：`detect_platform()` + `parse_platform_bill()` 返回正确的平台名与客户归属能力；
3. 逐笔明细导入：`import_platform_bill()` 落账到 1012099 其他平台待结算，source/platform 元数据完整；
4. 银行快捷规则：`identify_statement_fast_rule()` 通过 Profile 的 `bank_keywords` 自动命中新平台；
5. 1012099 多平台隔离：`platform_clearing_info()` 产出「收钱吧净额结算」而非「汇来米净额结算」，
   且 `bank_settlement_service` 拒绝同一银行流水混配汇来米 + 收钱吧（SETTLEMENT_PLATFORM_MIXED）；
6. 结算凭证来源保护：`is_platform_settlement_source("shouqianba_settlement")` 为 True；
7. 销项发票工作台：`receivable_invoice_service.get_summary(source="shouqianba")` 与 `source="platform"` 均可用。
"""
from __future__ import annotations

import json
import shutil
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from core.errors import AccountingError
from db.session import session_scope
from services import bank_service, bank_settlement_service, platform_bill_registry
from services import receivable_invoice_service
from services.accounting_core_service import create_entry, ensure_tenant
from services.platform_bill_common import is_platform_settlement_source
from services.platform_statement import profiles
from services.vat_service import VatConfig

SHOUQIANBA_PROFILE = {
    "key": "shouqianba",
    "label": "收钱吧",
    "version": 1,
    "match": {
        "extensions": ["csv", "xlsx"],
        "keywords": ["收钱吧", "shouqianba"],
        "sheet": {
            "required_headers": ["交易时间", "收钱吧订单号", "订单金额", "实收净额"],
            "any_of": [["手续费"]],
            "header_scan_rows": 10,
        },
    },
    "columns": {
        "occurred_at": ["交易时间"],
        "settled_at": ["结算日期"],
        "order_no": ["收钱吧订单号"],
        "merchant_order_no": ["商户单号"],
        "gross_amount": ["订单金额"],
        "fee_amount": ["手续费"],
        "net_amount": ["实收净额"],
        "channel": ["支付方式"],
        "status": ["状态"],
        "description": ["商品描述"],
    },
    "transforms": {
        "date_formats": ["%Y-%m-%d %H:%M:%S", "%Y-%m-%d"],
        "amount_strip": ["¥", "￥", ","],
        "status_map": {
            "支付成功": "sale",
            "退款成功": "refund",
            "已关闭": "void",
        },
        "refund_keywords": ["退款"],
        "negative_is_refund": True,
    },
    "dedup": {"fields": ["order_no"]},
    "accounting": {
        "clearing_code": "1012099",
        "clearing_name": "其他平台待结算",
        "source": "shouqianba_bill",
        "settlement_source": "shouqianba_settlement",
        "supports_partner_detail": True,
    },
    "reconciliation": {
        "bank_keywords": ["收钱吧", "喔噻", "Shouqianba"],
    },
    "period": {
        "sheet_title_regex": r"(\d{4})(\d{2})(\d{2})\s*-\s*(\d{4})(\d{2})(\d{2})",
    },
    "currency": "CNY",
}

SHOUQIANBA_CSV = (
    "交易时间,结算日期,收钱吧订单号,商户单号,订单金额,手续费,实收净额,支付方式,状态,商品描述\n"
    "2026-10-27 10:00:00,2026-10-28,SQB-001,M-001,1000.00,3.00,997.00,微信,支付成功,收钱吧测试收款\n"
).encode("utf-8-sig")


@pytest.fixture()
def temp_profile_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """复制内置 Profile 并额外放入 test-only 的 shouqianba.json，不污染仓库目录。"""
    src_dir = profiles.PROFILE_DIR
    for item in src_dir.glob("*.json"):
        shutil.copy2(item, tmp_path / item.name)
    (tmp_path / "shouqianba.json").write_text(
        json.dumps(SHOUQIANBA_PROFILE, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    monkeypatch.setattr(profiles, "PROFILE_DIR", tmp_path)
    profiles.load_builtin_profiles.cache_clear()
    try:
        yield tmp_path
    finally:
        profiles.load_builtin_profiles.cache_clear()


async def _ensure_tables() -> None:
    from db.base import Base
    import db.models  # noqa: F401
    from db.session import get_engine

    await bank_service._ensure_schema()
    engine = get_engine()
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)


async def _setup_company(company_id: str) -> None:
    await _ensure_tables()
    async with session_scope() as session:
        await ensure_tenant(session, company_id, "owner-1")


def test_dynamic_profile_discovery_and_bank_fast_rule(temp_profile_dir):
    metas = {m["key"]: m for m in platform_bill_registry.list_platform_metas()}
    assert "shouqianba" in metas
    assert metas["shouqianba"]["label"] == "收钱吧"
    assert metas["shouqianba"]["source"] == "shouqianba_bill"
    assert metas["shouqianba"]["settlementSource"] == "shouqianba_settlement"
    assert metas["shouqianba"]["supportsPartnerDetail"] is True
    assert platform_bill_registry.is_platform_bill_source("shouqianba_bill") is True
    assert is_platform_settlement_source("shouqianba_settlement") is True

    # 文件自动识别
    detected = platform_bill_registry.detect_platform(SHOUQIANBA_CSV, "收钱吧交易明细.csv")
    assert detected == "shouqianba"

    # 银行流水快捷规则命中
    fast = bank_service.identify_statement_fast_rule({
        "description": "上海喔噻互联网科技-收钱吧清算款",
        "amount": "997.00",
        "transaction_date": "2026-10-28",
    })
    assert fast is not None
    assert fast["rule"] == "shouqianba_withdrawal"
    assert fast["category"] == "其他平台结算"
    assert fast["title"] == "收钱吧结算到账-2026-10-28"

    # 1012099 清算信息按凭证平台识别，不会误标为汇来米
    clearing = bank_service.platform_clearing_info(
        {"description": "清算款", "transaction_date": "2026-10-28"},
        [{
            "source": "shouqianba_bill",
            "platform": "shouqianba",
            "voucherLines": {
                "debit": [{"accountCode": "1012099", "accountName": "其他平台待结算", "amount": "1000.00"}],
                "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "1000.00"}],
            },
        }],
    )
    assert clearing["platform"] == "shouqianba"
    assert clearing["reconciliationType"] == "shouqianba_settlement"
    assert clearing["titlePrefix"] == "收钱吧净额结算"


@pytest.mark.asyncio
async def test_dynamic_profile_full_pipeline_import_reconcile_and_receivable(
    temp_profile_dir,
    monkeypatch: pytest.MonkeyPatch,
):
    company_id = f"co-sqb-{uuid4().hex[:8]}"
    await _setup_company(company_id)

    async def _fake_vat(_company_id: str) -> VatConfig:
        return VatConfig(rate=Decimal("0.01"), taxpayer_type="small_scale")

    monkeypatch.setattr("services.platform_statement.bill_adapter.get_vat_config_by_id", _fake_vat)

    # 1. 解析
    parsed = await platform_bill_registry.parse_platform_bill(
        "shouqianba", SHOUQIANBA_CSV, company_id=company_id, filename="收钱吧交易明细.csv"
    )
    assert parsed["platform"] == "shouqianba"
    assert parsed["platformLabel"] == "收钱吧"
    assert parsed["supportsPartnerDetail"] is True
    assert parsed["total"] == 1

    # 2. 逐笔导入
    imported = await platform_bill_registry.import_platform_bill(
        "shouqianba",
        company_id,
        "owner-1",
        import_mode="detail",
        rows=parsed["valid"],
        summary=parsed["summary"],
    )
    assert imported["imported"] == 1
    assert imported["failed"] == 0

    # 3. 销项发票工作台按新平台 key 和 platform 聚合均可查出
    summary_by_key = await receivable_invoice_service.get_summary(
        company_id, month_from="2026-10", month_to="2026-10", source="shouqianba"
    )
    assert summary_by_key["totals"]["receiptCount"] == 1
    assert summary_by_key["totals"]["receiptAmount"] == "1000.00"

    summary_platform = await receivable_invoice_service.get_summary(
        company_id, month_from="2026-10", month_to="2026-10", source="platform"
    )
    assert summary_platform["totals"]["receiptCount"] == 1

    # 4. 银行净额结算：收钱吧单平台核销应生成「收钱吧净额结算」（而非汇来米），
    #    同挂 1012099 的汇来米 + 收钱吧混配必须被 SETTLEMENT_PLATFORM_MIXED 拦截。
    async with session_scope() as session:
        sqb_sale = await create_entry(
            session,
            {
                "id": f"{company_id}-sqb-sale",
                "source": "shouqianba_bill",
                "platform": "shouqianba",
                "direction": "income",
                "amount": "100.00",
                "category": "主营业务收入",
                "title": "收钱吧收入",
                "occurDate": "2026-10-27",
                "voucherAuthority": "system",
                "voucherLines": {
                    "debit": [{"accountCode": "1012099", "accountName": "其他平台待结算", "amount": "100.00"}],
                    "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "100.00"}],
                },
            },
            company_id=company_id,
            user_id="owner-1",
            request_id=f"req-sqb-sale-{uuid4().hex[:6]}",
            confirm=True,
        )
        sqb_fee = await create_entry(
            session,
            {
                "id": f"{company_id}-sqb-fee",
                "source": "shouqianba_bill",
                "platform": "shouqianba",
                "direction": "expense",
                "amount": "3.00",
                "category": "银行及金融手续费",
                "title": "收钱吧手续费",
                "occurDate": "2026-10-27",
                "voucherAuthority": "system",
                "voucherLines": {
                    "debit": [{"accountCode": "5603002", "accountName": "财务费用-手续费", "amount": "3.00"}],
                    "credit": [{"accountCode": "1012099", "accountName": "其他平台待结算", "amount": "3.00"}],
                },
            },
            company_id=company_id,
            user_id="owner-1",
            request_id=f"req-sqb-fee-{uuid4().hex[:6]}",
            confirm=True,
        )
        hlm_entry = await create_entry(
            session,
            {
                "id": f"{company_id}-hlm-1",
                "source": "huilaimi_bill",
                "platform": "huilaimi",
                "direction": "income",
                "amount": "200.00",
                "category": "主营业务收入",
                "title": "汇来米收入",
                "occurDate": "2026-10-27",
                "voucherAuthority": "system",
                "voucherLines": {
                    "debit": [{"accountCode": "1012099", "accountName": "其他平台待结算", "amount": "200.00"}],
                    "credit": [{"accountCode": "5001", "accountName": "主营业务收入", "amount": "200.00"}],
                },
            },
            company_id=company_id,
            user_id="owner-1",
            request_id=f"req-hlm-{uuid4().hex[:6]}",
            confirm=True,
        )

        from sqlalchemy import text

        stmt_ok_id = f"{company_id}-stmt-sqb-ok"
        stmt_mixed_id = f"{company_id}-stmt-mixed"
        await session.execute(
            text(
                "INSERT INTO bank_statements (id, company_id, transaction_date, description, amount, balance, statement_id, created_at) "
                "VALUES (:id, :cid, :dt, :desc, :amt, :bal, :sid, :ts)"
            ),
            [
                {
                    "id": stmt_ok_id,
                    "cid": company_id,
                    "dt": "2026-10-28",
                    "desc": "收钱吧清算款",
                    "amt": 97.0,
                    "bal": 97.0,
                    "sid": "batch-1",
                    "ts": "2026-10-28T00:00:00Z",
                },
                {
                    "id": stmt_mixed_id,
                    "cid": company_id,
                    "dt": "2026-10-28",
                    "desc": "清算款合并测试",
                    "amt": 300.0,
                    "bal": 397.0,
                    "sid": "batch-1",
                    "ts": "2026-10-28T00:00:00Z",
                },
            ],
        )
        await session.flush()

        # 4a. 同挂 1012099 的两家平台混配必须被 SETTLEMENT_PLATFORM_MIXED 拒绝
        with pytest.raises(AccountingError) as exc_info:
            await bank_settlement_service.confirm_statement_match(
                session,
                company_id=company_id,
                user_id="owner-1",
                statement_id=stmt_mixed_id,
                entry_ids=[sqb_sale.id, hlm_entry.id],
                request_id=f"req-match-mix-{uuid4().hex[:6]}",
            )
        assert exc_info.value.code == "SETTLEMENT_PLATFORM_MIXED"

        # 4b. 收钱吧单平台净额结算成功，结算凭证标题与来源精确归属收钱吧（不误标为汇来米）
        ok_res = await bank_settlement_service.confirm_statement_match(
            session,
            company_id=company_id,
            user_id="owner-1",
            statement_id=stmt_ok_id,
            entry_ids=[sqb_sale.id, sqb_fee.id],
            request_id=f"req-match-ok-{uuid4().hex[:6]}",
        )
        settlement_id = ok_res.get("settlementEntryId")
        assert settlement_id
        from db.models import JournalEntry
        settlement_entry = await session.get(JournalEntry, settlement_id)
        assert settlement_entry is not None
        assert settlement_entry.summary == "收钱吧净额结算-2026-10-28"
        assert (settlement_entry.metadata_json or {}).get("source") == "shouqianba_settlement"
