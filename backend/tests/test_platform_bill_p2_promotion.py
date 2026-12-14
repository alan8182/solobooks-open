# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""P2 平台账单模板沉淀机制测试：指纹聚类、隐私扫描、晋升全网生效、历史凭证兼容与热修。"""
from __future__ import annotations

import asyncio
from sqlalchemy import select

from db.models import Company
from db.session import session_scope
from services import bank_service, receivable_invoice_service
from services.accounting_core_service import ensure_tenant
from services.platform_bill_registry import (
    detect_platform_async,
    import_platform_bill,
    list_platform_metas_async,
    parse_platform_bill,
)
from services.platform_statement.profile_store import (
    compute_header_fingerprint,
    invalidate_global_profile_cache,
    list_global_profiles,
    list_promotion_candidates,
    promote_tenant_profile,
    reject_tenant_profile,
    scan_profile_privacy_risks,
    toggle_global_profile,
    upsert_company_profile,
    upsert_global_profile,
)


def _make_profile(key: str, label: str, *, bank_keywords: list[str] | None = None, keywords: list[str] | None = None) -> dict:
    return {
        "key": key,
        "label": label,
        "version": 1,
        "match": {
            "extensions": ["csv", "xlsx"],
            "keywords": keywords or ["美团"],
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
        },
        "transforms": {
            "status_map": {"已完成": "sale", "已退款": "refund"},
            "refund_keywords": ["退款"],
            "negative_is_refund": True,
            "date_formats": ["%Y-%m-%d %H:%M:%S", "%Y-%m-%d"],
            "amount_strip": ["¥", "￥", ","],
        },
        "dedup": {"fields": ["order_no"]},
        "reconciliation": {
            "clearing_code": "1012099",
            "clearing_name": "其他平台待结算",
            "bank_keywords": bank_keywords or ["美团", "三快"],
            "supports_partner_detail": True,
            "supports_summary": True,
        },
    }


def _make_csv_bytes(order_prefix: str = "MT") -> bytes:
    csv_text = (
        "美团订单号,下单时间,订单实付,平台佣金,预计收入,订单状态\n"
        f"{order_prefix}20260401001,2026-04-01 12:00:00,100.00,10.00,90.00,已完成\n"
        f"{order_prefix}20260401002,2026-04-01 13:00:00,-20.00,-2.00,-18.00,已退款\n"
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


async def _seed_company(company_id: str, user_id: str, name: str = "") -> None:
    await _ensure_tables()
    async with session_scope() as session:
        await ensure_tenant(session, company_id, user_id)
        if name:
            comp = await session.get(Company, company_id)
            if comp is not None:
                payload = dict(comp.payload or {})
                payload["name"] = name
                comp.payload = payload
                await session.flush()


def test_fingerprint_and_privacy_risk_scanner():
    p1 = _make_profile("mt_a", "美团外卖")
    p2 = _make_profile("mt_b", "美团")
    # 顺序不同、全角/空格差异应产出相同指纹
    p2["match"]["sheet"]["required_headers"] = ["订单实付", " 美团订单号 ", "下单时间"]
    fp1 = compute_header_fingerprint(p1)
    fp2 = compute_header_fingerprint(p2)
    assert fp1 and fp1 == fp2

    risky = _make_profile(
        "mt_risky",
        "西湖面馆美团外卖",
        bank_keywords=["美团", "商户号8899001122"],
        keywords=["西湖面馆"],
    )
    warnings = scan_profile_privacy_risks(risky, company_name="西湖面馆餐饮管理有限公司")
    assert any("西湖面馆" in w for w in warnings)
    assert any("8899001122" in w for w in warnings)


def test_p2_cross_tenant_cluster_promote_legacy_compat_and_hotfix():
    async def run():
        invalidate_global_profile_cache()
        comp_a = "comp-p2-tenant-a"
        comp_b = "comp-p2-tenant-b"
        comp_c = "comp-p2-tenant-c"
        user_a, user_b, admin_id = "user-p2-a", "user-p2-b", "admin-p2"
        await _seed_company(comp_a, user_a, name="杭州星辰餐饮有限公司")
        await _seed_company(comp_b, user_b, name="上海月光咖啡有限公司")
        await _seed_company(comp_c, "user-p2-c", name="深圳晨曦烘焙有限公司")

        # 1. 公司 A 与公司 B 各自保存同表头私有模板并完成实际导入
        prof_a = _make_profile("mt_a_private", "星辰餐饮美团外卖", bank_keywords=["美团", "星辰餐饮"])
        prof_b = _make_profile("mt_b_private", "美团外卖B")
        saved_a = await upsert_company_profile(comp_a, user_a, prof_a)
        saved_b = await upsert_company_profile(comp_b, user_b, prof_b)

        csv_a = _make_csv_bytes("MTA")
        csv_b = _make_csv_bytes("MTB")
        parsed_a = await parse_platform_bill("mt_a_private", csv_a, company_id=comp_a, filename="美团_A.csv")
        imp_a = await import_platform_bill(
            "mt_a_private", comp_a, user_a, import_mode="detail", rows=parsed_a["valid"], summary=parsed_a["summary"]
        )
        assert imp_a["imported"] == 2

        parsed_b = await parse_platform_bill("mt_b_private", csv_b, company_id=comp_b, filename="美团_B.csv")
        imp_b = await import_platform_bill(
            "mt_b_private", comp_b, user_b, import_mode="detail", rows=parsed_b["valid"], summary=parsed_b["summary"]
        )
        assert imp_b["imported"] == 2

        # 2. 候选池按 header_fingerprint 自动聚类，并带出公司 A 的隐私告警
        candidates = await list_promotion_candidates()
        fp = compute_header_fingerprint(prof_a)
        cluster = next((c for c in candidates if c["headerFingerprint"] == fp), None)
        assert cluster is not None
        assert cluster["tenantCount"] >= 2
        assert cluster["totalImportCount"] >= 2
        item_a = next((i for i in cluster["items"] if i["id"] == saved_a["id"]), None)
        assert item_a is not None
        assert any("星辰餐饮" in w for w in item_a["sanitizeWarnings"])

        # 3. 管理员脱敏后晋升为全网标准模板 meituan_p2_global
        clean_global = _make_profile("meituan_p2_global", "美团外卖", bank_keywords=["美团", "三快"])
        promoted = await promote_tenant_profile(saved_a["id"], admin_id, override_profile=clean_global)
        assert promoted["profileKey"] == "meituan_p2_global"
        assert promoted["isActive"] is True

        # 4. 全新租户公司 C 零配置立即可识别并解析
        assert await detect_platform_async(csv_a, "美团_C.csv", company_id=comp_c) == "meituan_p2_global"
        metas_c = await list_platform_metas_async(comp_c)
        assert any(m["key"] == "meituan_p2_global" for m in metas_c)

        # 5. 历史凭证兼容：公司 A 旧凭证 source=mt_a_private 仍可在应收工作台查询，
        #    但公司 A 新上传同格式文件自动优先匹配全局标准模板 meituan_p2_global
        rec_a = await receivable_invoice_service.get_summary(
            comp_a, month_from="2026-04", month_to="2026-04", source="mt_a_private"
        )
        assert rec_a["totals"]["receiptCount"] == 1
        assert rec_a["totals"]["refundCount"] == 1
        assert await detect_platform_async(csv_a, "美团_A_new.csv", company_id=comp_a) == "meituan_p2_global"

        # 6. 热修覆盖 & 停用即时生效（缓存失效）
        hotfix_prof = _make_profile("meituan_p2_global", "美团外卖（热修版）", bank_keywords=["美团", "三快"])
        updated = await upsert_global_profile(admin_id, hotfix_prof, source_origin="hotfix")
        assert updated["version"] >= 2
        metas_c_after = await list_platform_metas_async(comp_c)
        meta_hotfix = next(m for m in metas_c_after if m["key"] == "meituan_p2_global")
        assert meta_hotfix["label"] == "美团外卖（热修版）"

        await toggle_global_profile("meituan_p2_global", is_active=False)
        assert await detect_platform_async(csv_a, "美团_C.csv", company_id=comp_c) == ""

        # 7. 全局列表与忽略接口正常
        g_list = await list_global_profiles()
        assert any(g["profileKey"] == "meituan_p2_global" for g in g_list["global"])
        rej = await reject_tenant_profile(saved_b["id"])
        assert rej["promotionStatus"] == "rejected"

    asyncio.run(run())
