# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""P1 平台账单模板引擎加固、Schema 校验、租户级配置隔离与 AI 一次性适配测试。"""
from __future__ import annotations

import asyncio
from decimal import Decimal
import pytest
from sqlalchemy import select

from db.models import JournalEntry
from db.session import session_scope
from services import bank_service, bank_settlement_service, receivable_invoice_service
from services.accounting_core_service import ensure_tenant
from services.bank_service import get_conn
from services.platform_bill_registry import (
    detect_platform_async,
    import_platform_bill,
    list_platform_metas_async,
    parse_platform_bill,
)
from services.platform_statement.engine import parse_statement
from services.platform_statement.profile_generator import (
    dry_run_profile,
    generate_profile_with_ai,
)
from services.platform_statement.profile_store import (
    delete_company_profile,
    list_company_profiles,
    load_company_profile_map,
    upsert_company_profile,
)
from services.platform_statement.profiles import validate_profile_dict


def _make_sample_profile(key: str = "meituan_waimai", label: str = "美团外卖") -> dict:
    return {
        "key": key,
        "label": label,
        "version": 1,
        "match": {
            "extensions": ["csv", "xlsx"],
            "keywords": ["美团"],
            "sheet": {
                "required_headers": ["美团订单号", "下单时间", "订单实付"],
                "header_scan_rows": 10,
            },
        },
        "columns": {
            "occurred_at": ["下单时间"],
            "order_no": ["美团订单号"],
            "gross_amount": ["订单实付"],
            "fee_amount": ["平台佣金"],
            "net_amount": ["预计收入"],
            "status": ["订单状态"],
            "store": ["门店名称"],
        },
        "transforms": {
            "status_map": {
                "已完成": "sale",
                "已退款": "refund",
            },
            "refund_keywords": ["退款"],
            "negative_is_refund": True,
            "date_formats": ["%Y-%m-%d %H:%M:%S", "%Y-%m-%d"],
            "amount_strip": ["¥", "￥", ","],
        },
        "dedup": {"fields": ["order_no"]},
        "reconciliation": {
            "clearing_code": "1012099",
            "clearing_name": "其他平台待结算",
            "bank_keywords": ["美团", "三快"],
            "supports_partner_detail": True,
            "supports_summary": True,
        },
    }


def _make_csv_bytes() -> bytes:
    csv_text = (
        "美团订单号,下单时间,订单实付,平台佣金,预计收入,订单状态,门店名称\n"
        "\tMT20260301001,2026-03-01 12:00:00,¥100.00,10.00,90.00,已完成,西湖总店\n"
        "'MT20260301002,2026-03-01 13:30:00,50.00,5.00,45.00,已完成,西湖总店\n"
        "MT20260301003,2026-03-01 14:00:00,-20.00,-2.00,-18.00,已退款,西湖总店\n"
        "合计,,130.00,13.00,117.00,,\n"
        "小计：3笔,,,,,,\n"
    )
    return csv_text.encode("utf-8-sig")


async def _ensure_tables() -> None:
    from db.base import Base
    import db.models  # noqa: F401
    from db.session import get_engine

    await bank_service._ensure_schema()
    engine = get_engine()
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)


async def _seed_company(company_id: str, user_id: str) -> None:
    await _ensure_tables()
    async with session_scope() as session:
        await ensure_tenant(session, company_id, user_id)


def test_engine_hardening_footer_skip_clean_id_and_default_zero_fee():
    profile = _make_sample_profile()
    result = parse_statement(
        _make_csv_bytes(),
        filename="美团外卖_202603.csv",
        template=profile,
    )
    # 合计 / 小计行被静默跳过，不报错
    assert result.errors == []
    assert result.totals.row_count == 3
    assert result.totals.sale_count == 2
    assert result.totals.refund_count == 1
    # 单号前缀 \t 和 ' 被清洗
    assert result.rows[0].order_no == "MT20260301001"
    assert result.rows[1].order_no == "MT20260301002"
    assert result.totals.gross_amount == Decimal("130.00")
    assert result.totals.fee_amount == Decimal("13.00")
    assert result.totals.net_amount == Decimal("117.00")

    # default_zero_fee 模式：账单只有交易额没有手续费/净额列时，允许按 0 手续费解析
    no_fee_csv = (
        "单号,时间,金额,状态\n"
        "ORD001,2026-03-02 10:00:00,88.00,成功\n"
    ).encode("utf-8")
    no_fee_profile = {
        "key": "simple_pos",
        "label": "极简收银",
        "match": {"sheet": {"required_headers": ["单号", "时间", "金额"]}},
        "columns": {
            "order_no": ["单号"],
            "occurred_at": ["时间"],
            "gross_amount": ["金额"],
            "status": ["状态"],
        },
        "transforms": {
            "status_map": {"成功": "sale"},
            "default_zero_fee": True,
        },
    }
    res2 = parse_statement(no_fee_csv, filename="pos.csv", template=no_fee_profile)
    assert res2.errors == []
    assert res2.totals.row_count == 1
    assert res2.rows[0].fee_amount == Decimal("0.00")
    assert res2.rows[0].net_amount == Decimal("88.00")
    assert res2.rows[0].fee_source == "default_zero"


def test_validate_profile_dict_constraints():
    # 合法模板通过
    cleaned = validate_profile_dict(_make_sample_profile())
    assert cleaned["key"] == "meituan_waimai"

    # 保留 key 被拒
    bad_reserved = _make_sample_profile(key="wechat")
    with pytest.raises(ValueError, match="系统保留"):
        validate_profile_dict(bad_reserved)

    # 非法 key 格式被拒
    bad_key = _make_sample_profile(key="美团-外卖")
    with pytest.raises(ValueError, match="小写字母"):
        validate_profile_dict(bad_key)

    # 缺少必需字段被拒
    bad_cols = _make_sample_profile()
    del bad_cols["columns"]["gross_amount"]
    with pytest.raises(ValueError, match="gross_amount"):
        validate_profile_dict(bad_cols)

    # 非法正则被拒
    bad_regex = _make_sample_profile()
    bad_regex["period"] = {"sheet_title_regex": "[invalid"}
    with pytest.raises(ValueError, match="正则"):
        validate_profile_dict(bad_regex)


def test_ai_generate_profile_and_dry_run_mocked(monkeypatch):
    def fake_chat_text_json(system_prompt: str, user_message: str, **kwargs):
        assert "美团订单号" in user_message
        return _make_sample_profile()

    monkeypatch.setattr("services.platform_statement.profile_generator.chat_text_json", fake_chat_text_json)

    res = asyncio.run(
        generate_profile_with_ai(
            _make_csv_bytes(),
            "美团外卖_202603.csv",
            hint_label="美团外卖",
            hint_bank_keywords=["美团", "三快"],
        )
    )
    assert res["profile"]["key"] == "meituan_waimai"
    assert res["profile"]["label"] == "美团外卖"
    assert res["preview"]["ok"] is True
    assert res["preview"]["totalRows"] == 3
    assert res["preview"]["totals"]["net_amount"] == "117.00"
    assert res["preview"]["errors"] == []
    assert len(res["preview"]["sampleRows"]) == 3

    # 纯干跑（不调 LLM）
    dry = dry_run_profile(_make_csv_bytes(), "美团外卖_202603.csv", res["profile"])
    assert dry["preview"]["ok"] is True
    assert dry["preview"]["totalRows"] == 3


def test_tenant_profile_isolation_and_full_e2e_flow():
    async def run():
        comp_a = "comp-p1-tenant-a"
        comp_b = "comp-p1-tenant-b"
        user_a = "user-p1-a"
        user_b = "user-p1-b"
        await _seed_company(comp_a, user_a)
        await _seed_company(comp_b, user_b)

        profile = _make_sample_profile(key="meituan_p1", label="美团外卖P1")
        saved = await upsert_company_profile(comp_a, user_a, profile)
        assert saved["profileKey"] == "meituan_p1"

        # 租户隔离：公司 A 可见，公司 B 不可见
        map_a = await load_company_profile_map(comp_a)
        map_b = await load_company_profile_map(comp_b)
        assert "meituan_p1" in map_a
        assert "meituan_p1" not in map_b

        metas_a = await list_platform_metas_async(comp_a)
        metas_b = await list_platform_metas_async(comp_b)
        assert any(m["key"] == "meituan_p1" for m in metas_a)
        assert all(m["key"] != "meituan_p1" for m in metas_b)

        csv_bytes = _make_csv_bytes()
        assert await detect_platform_async(csv_bytes, "美团外卖_202603.csv", company_id=comp_a) == "meituan_p1"
        assert await detect_platform_async(csv_bytes, "美团外卖_202603.csv", company_id=comp_b) == ""

        # 解析 + 逐笔导入到公司 A
        parsed = await parse_platform_bill(
            "meituan_p1",
            csv_bytes,
            company_id=comp_a,
            filename="美团外卖_202603.csv",
        )
        assert parsed["platform"] == "meituan_p1"
        assert len(parsed["valid"]) == 3

        imported = await import_platform_bill(
            "meituan_p1",
            comp_a,
            user_a,
            import_mode="detail",
            rows=parsed["valid"],
            summary=parsed["summary"],
        )
        assert imported["imported"] == 3
        assert imported["failed"] == 0

        # 应收开票工作台按租户自定义平台筛选
        rec = await receivable_invoice_service.get_summary(
            comp_a,
            month_from="2026-03",
            month_to="2026-03",
            source="meituan_p1",
        )
        assert rec["totals"]["receiptCount"] == 2
        assert rec["totals"]["refundCount"] == 1

        # 银行快捷规则识别 + 核销凭证标题/科目隔离
        fast = bank_service.identify_statement_fast_rule(
            {"description": "北京三快在线科技有限公司美团外卖结算", "amount": "117.00", "transaction_date": "2026-03-02"},
            extra_profiles=map_a,
        )
        assert fast is not None
        assert fast["category"] == "其他平台结算"
        assert "美团外卖P1" in fast["title"]
        assert fast["rule"] == "meituan_p1_withdrawal"

        # 写入一条银行流水并核销
        await bank_service._ensure_schema()
        stmt_id = "stmt-p1-meituan-001"
        conn = await get_conn()
        try:
            await conn.execute(
                """
                INSERT OR REPLACE INTO bank_statements
                (id, company_id, statement_id, transaction_date, description, amount, balance, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, '2026-03-02T10:00:00Z')
                """,
                (stmt_id, comp_a, "batch-p1", "2026-03-02", "北京三快在线科技有限公司美团结算", 117.0, 117.0),
            )
            await conn.commit()
        finally:
            await conn.close()

        async with session_scope() as session:
            entry_ids = list(
                (
                    await session.execute(
                        select(JournalEntry.id).where(JournalEntry.company_id == comp_a)
                    )
                ).scalars().all()
            )
        assert len(entry_ids) > 0

        async with session_scope() as session:
            matched = await bank_settlement_service.confirm_statement_match(
                session,
                company_id=comp_a,
                user_id=user_a,
                statement_id=stmt_id,
                entry_ids=entry_ids,
                request_id="req-p1-meituan-001",
            )
            settlement_id = matched.get("settlementEntryId") or ""
            assert settlement_id
            settlement_entry = await session.get(JournalEntry, settlement_id)
            assert settlement_entry is not None
            assert "美团外卖P1" in settlement_entry.summary

        # 删除自定义模板后不再可见
        assert await delete_company_profile(comp_a, "meituan_p1") is True
        assert await list_company_profiles(comp_a, include_builtin=False) == []

    asyncio.run(run())
