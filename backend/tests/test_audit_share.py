# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""Solo Audit Share 协审链接：脱敏器、令牌、公开访问与批注回流全链路。"""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from services.audit_share_service import (
    hash_token,
    mask_content_numbers,
    mask_name,
    sanitize_value,
)


# ---------------------------------------------------------------------------
# 脱敏器（纯函数）
# ---------------------------------------------------------------------------

def test_mask_name_keeps_first_char():
    assert mask_name("杭州芥子星辰智能科技有限公司") == "杭**"
    assert mask_name("王晓明") == "王**"
    assert mask_name("李") == "李"
    assert mask_name("") == ""


def test_mask_content_numbers():
    text = "联系 13812345678 收款卡 6222020200112233445 证件 330106199001011234"
    masked = mask_content_numbers(text)
    assert "13812345678" not in masked
    assert "6222020200112233445" not in masked
    assert "330106199001011234" not in masked
    assert "138****5678" in masked


def test_sanitize_value_masks_name_keys_and_recurses():
    data = {
        "partnerName": "杭州某科技有限公司",
        "merchant": "美团平台",
        "summary": "打给张三 13812345678",
        "amount": "1200.00",
        "lines": [{"employeeName": "刘强", "note": "报销 6222020200112233445"}],
    }
    out = sanitize_value(data)
    assert out["partnerName"] == "杭**"
    assert out["merchant"] == "美**"
    assert "13812345678" not in out["summary"]
    assert out["amount"] == "1200.00"  # 金额原样保留
    assert out["lines"][0]["employeeName"] == "刘**"
    assert "6222020200112233445" not in out["lines"][0]["note"]


# ---------------------------------------------------------------------------
# 结构性只读：公开模块禁止 import 记账写路径
# ---------------------------------------------------------------------------

FORBIDDEN_PUBLIC_IMPORTS = (
    "entry_service", "bank_service", "accounting_core_service", "todo_service",
    "accrual_service", "account_mapper", "save_entries", "propose_", "post_journal",
)


BACKEND_DIR = Path(__file__).resolve().parent.parent


def test_public_module_imports_no_write_paths():
    """只检查 import 行（docstring 里举例提到的模块名不算违规）。"""
    source = (BACKEND_DIR / "services" / "audit_share_public.py").read_text(encoding="utf-8")
    import_lines = [
        line.strip()
        for line in source.splitlines()
        if line.strip().startswith(("import ", "from "))
    ]
    joined = "\n".join(import_lines)
    for forbidden in FORBIDDEN_PUBLIC_IMPORTS:
        assert forbidden not in joined, f"公开模块 import 了写路径：{forbidden}"


# ---------------------------------------------------------------------------
# API 全链路（老板侧 require_auth + CPA 侧免注册）
# ---------------------------------------------------------------------------

def _create_share(client, auth_headers, month="2026-09", **overrides):
    payload = {"month": month, "anonymized": True, "expiresInDays": 30, **overrides}
    resp = client.post("/api/audit-shares", json=payload, headers=auth_headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_create_share_returns_token_once_and_stores_hash(client, auth_headers):
    data = _create_share(client, auth_headers)
    assert data["token"].startswith("sas_")
    assert data["url"] == f"/share/{data['token']}"
    assert data["month"] == "2026-09"
    assert data["state"] == "active"
    assert data["stats"]["month"] == "2026-09"

    # 再查列表/详情：明文 token 不再出现
    listing = client.get("/api/audit-shares", headers=auth_headers).json()
    assert len(listing) >= 1
    assert all("token" not in row and "url" not in row for row in listing)

    # 库里只存 sha256 哈希，明文 token 不落库（同步读测试 SQLite 文件，避免跨事件循环）
    import sqlite3

    conn = sqlite3.connect(BACKEND_DIR / "data" / ".pytest_accounting.db")
    try:
        rows = conn.execute(
            "SELECT token_hash, snapshot FROM audit_shares WHERE id = ?", (data["id"],)
        ).fetchall()
    finally:
        conn.close()
    assert rows and rows[0][0] == hash_token(data["token"])
    assert data["token"] not in (rows[0][1] or "")


def test_public_view_annotation_and_revocation_flow(client, auth_headers):
    data = _create_share(client, auth_headers)

    # CPA 免注册打开（无 Authorization 头）
    view = client.get(f"/api/share/{data['token']}")
    assert view.status_code == 200, view.text
    body = view.json()
    assert body["share"]["month"] == "2026-09"
    assert body["share"]["anonymized"] is True
    assert "checks" in body["snapshot"] and "anomalies" in body["snapshot"]

    # 视图带免责声明（非代理记账边界）
    assert "不构成法定代理记账" in body["share"]["disclaimer"]

    # CPA 写批注
    ann = client.post(
        f"/api/share/{data['token']}/annotations",
        json={"authorName": "注册会计师·陈", "anchorType": "entry",
              "anchorId": "e1", "body": "此笔建议补充发票复印件"},
    )
    assert ann.status_code == 200, ann.text
    annotation_id = ann.json()["id"]
    assert ann.json()["status"] == "open"

    # 总体意见锚点也合法
    overall = client.post(
        f"/api/share/{data['token']}/annotations",
        json={"anchorType": "overall", "body": "账实基本相符，注意招待费限额"},
    )
    assert overall.status_code == 200

    # 老板端看到批注并处理
    detail = client.get(f"/api/audit-shares/{data['id']}", headers=auth_headers).json()
    assert detail["annotationCount"] == 2
    assert detail["annotations"][0]["body"].startswith("此笔")

    handled = client.post(
        f"/api/audit-shares/{data['id']}/annotations/{annotation_id}/status",
        json={"status": "resolved", "resolutionNote": "已补票"},
        headers=auth_headers,
    )
    assert handled.status_code == 200
    assert handled.json()["status"] == "resolved"

    # 撤销后公开访问立即失效
    revoked = client.post(f"/api/audit-shares/{data['id']}/revoke", headers=auth_headers)
    assert revoked.status_code == 200
    assert revoked.json()["state"] == "revoked"
    assert client.get(f"/api/share/{data['token']}").status_code == 410
    assert client.post(
        f"/api/share/{data['token']}/annotations", json={"body": "还能写吗"}
    ).status_code == 410


def test_expired_share_returns_410(client, auth_headers):
    data = _create_share(client, auth_headers, expiresInDays=0)
    assert data["expiresAt"] is None  # 永久链接

    # 直接把过期时间改到过去，模拟过期（同步改测试 SQLite 文件）
    import sqlite3

    conn = sqlite3.connect(BACKEND_DIR / "data" / ".pytest_accounting.db")
    try:
        conn.execute(
            "UPDATE audit_shares SET expires_at = ? WHERE id = ?",
            ((datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S"), data["id"]),
        )
        conn.commit()
    finally:
        conn.close()
    resp = client.get(f"/api/share/{data['token']}")
    assert resp.status_code == 410


def test_unknown_token_is_404(client):
    assert client.get("/api/share/sas_nosuchtoken").status_code == 404


def test_annotation_daily_limit(client, auth_headers, monkeypatch):
    from services import audit_share_public

    monkeypatch.setattr(audit_share_public, "DAILY_ANNOTATION_LIMIT", 2)
    data = _create_share(client, auth_headers)
    for _i in range(2):
        resp = client.post(
            f"/api/share/{data['token']}/annotations", json={"body": "批注"}
        )
        assert resp.status_code == 200
    third = client.post(
        f"/api/share/{data['token']}/annotations", json={"body": "第三条"}
    )
    assert third.status_code == 429


def test_annotation_validation(client, auth_headers):
    data = _create_share(client, auth_headers)
    assert client.post(
        f"/api/share/{data['token']}/annotations",
        json={"anchorType": "bogus", "body": "x"},
    ).status_code == 400
    assert client.post(
        f"/api/share/{data['token']}/annotations",
        json={"anchorType": "entry", "body": "   "},
    ).status_code == 400


def test_preview_returns_sanitized_samples(client, auth_headers):
    resp = client.post(
        "/api/audit-shares/preview",
        json={"month": "2026-09", "anonymized": True},
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    preview = resp.json()
    assert preview["anonymized"] is True
    assert isinstance(preview["sampleAnomalies"], list)
    assert isinstance(preview["sampleSignals"], list)
    assert "incomeSummary" in preview


def test_invalid_period_returns_400(client, auth_headers):
    resp = client.post(
        "/api/audit-shares",
        json={"month": "2026-Q9", "anonymized": True},
        headers=auth_headers,
    )
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_income_summary_uses_small_enterprise_coa_and_excludes_closing():
    from datetime import date
    from decimal import Decimal
    from uuid import uuid4

    from sqlalchemy import select

    from db.base import Base
    from db.models import AuthUser, ChartAccount, Company, CompanyMember, JournalEntry, JournalLine
    from db.session import get_engine, session_scope
    from services.accounting_core_service import ensure_tenant
    from services.audit_share_service import _income_summary

    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    suffix = uuid4().hex[:8]
    uid = f"u-inc-{suffix}"
    cid = f"c-inc-{suffix}"
    now = "2026-10-01T00:00:00+00:00"
    async with session_scope() as session:
        session.add(
            AuthUser(
                user_id=uid, nickname="测试", current_company_id=cid,
                last_login_at=now, created_at=now, updated_at=now,
            )
        )
        session.add(
            Company(
                company_id=cid, owner_user_id=uid,
                payload={"name": "测试损益公司", "taxpayerType": "小规模纳税人"},
                created_at=now, updated_at=now,
            )
        )
        session.add(CompanyMember(company_id=cid, user_id=uid, role="owner", status="active"))
        await session.flush()
        await ensure_tenant(session, cid, uid)

        accts = {
            a.code: a
            for a in (
                await session.execute(
                    select(ChartAccount).where(
                        ChartAccount.company_id == cid,
                        ChartAccount.code.in_(("1002", "3103", "5001", "5401", "5602002")),
                    )
                )
            ).scalars().all()
        }

        # 正常营业收入 10,000 + 主营成本 4,000 + 招待费 1,000
        e1 = JournalEntry(
            id=f"je-rev-{suffix}", company_id=cid, occurred_on=date(2026, 10, 10),
            period_start=date(2026, 10, 1), summary="销售收入",
            status="posted", entry_type="standard", currency="CNY", created_by=uid,
        )
        e2 = JournalEntry(
            id=f"je-cost-{suffix}", company_id=cid, occurred_on=date(2026, 10, 15),
            period_start=date(2026, 10, 1), summary="成本与费用",
            status="posted", entry_type="standard", currency="CNY", created_by=uid,
        )
        # 期末结转分录（必须排除，否则借方 5001 / 贷方 5401 把当月损益抵消成 0）
        e_close = JournalEntry(
            id=f"je-cls-{suffix}", company_id=cid, occurred_on=date(2026, 10, 31),
            period_start=date(2026, 10, 1), summary="结转本月损益",
            status="posted", entry_type="closing", currency="CNY", created_by=uid,
        )
        session.add_all([e1, e2, e_close])
        session.add_all([
            JournalLine(id=f"l1-{suffix}", journal_entry_id=e1.id, company_id=cid, line_no=1,
                        account_id=accts["1002"].id, account_code="1002", account_name=accts["1002"].name,
                        direction="debit", amount=Decimal("10000.00")),
            JournalLine(id=f"l2-{suffix}", journal_entry_id=e1.id, company_id=cid, line_no=2,
                        account_id=accts["5001"].id, account_code="5001", account_name=accts["5001"].name,
                        direction="credit", amount=Decimal("10000.00")),
            JournalLine(id=f"l3-{suffix}", journal_entry_id=e2.id, company_id=cid, line_no=1,
                        account_id=accts["5401"].id, account_code="5401", account_name=accts["5401"].name,
                        direction="debit", amount=Decimal("4000.00")),
            JournalLine(id=f"l4-{suffix}", journal_entry_id=e2.id, company_id=cid, line_no=2,
                        account_id=accts["5602002"].id, account_code="5602002", account_name=accts["5602002"].name,
                        direction="debit", amount=Decimal("1000.00")),
            JournalLine(id=f"l5-{suffix}", journal_entry_id=e2.id, company_id=cid, line_no=3,
                        account_id=accts["1002"].id, account_code="1002", account_name=accts["1002"].name,
                        direction="credit", amount=Decimal("5000.00")),
            JournalLine(id=f"l6-{suffix}", journal_entry_id=e_close.id, company_id=cid, line_no=1,
                        account_id=accts["5001"].id, account_code="5001", account_name=accts["5001"].name,
                        direction="debit", amount=Decimal("10000.00")),
            JournalLine(id=f"l7-{suffix}", journal_entry_id=e_close.id, company_id=cid, line_no=2,
                        account_id=accts["3103"].id, account_code="3103", account_name=accts["3103"].name,
                        direction="credit", amount=Decimal("10000.00")),
        ])
        await session.flush()

        summary = await _income_summary(session, cid, [date(2026, 10, 1)])
        assert summary["revenue"] == "10000.00"
        assert summary["expense"] == "5000.00"
        assert summary["profit"] == "5000.00"


def test_quarterly_share_aggregates_three_months_and_exposes_company_name_and_signals(client):
    import asyncio
    from datetime import date
    from decimal import Decimal
    from uuid import uuid4

    from sqlalchemy import select

    from db.base import Base
    from db.models import AuthUser, ChartAccount, Company, CompanyMember, JournalEntry, JournalLine
    from db.session import get_engine, session_scope
    from services.accounting_core_service import ensure_tenant
    from services.token_service import create_access_token

    async def _seed():
        from services.audit_service import _ensure_schema as audit_schema
        from services.bank_service import _ensure_schema as bank_schema
        from services.todo_service import _ensure_schema as todo_schema

        engine = get_engine()
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await audit_schema()
        await bank_schema()
        await todo_schema()

        suffix = uuid4().hex[:8]
        uid = f"u-qtr-{suffix}"
        cid = f"c-qtr-{suffix}"
        now = "2026-10-01T00:00:00+00:00"
        async with session_scope() as session:
            session.add(
                AuthUser(
                    user_id=uid, nickname="季审老板", current_company_id=cid,
                    last_login_at=now, created_at=now, updated_at=now,
                )
            )
            session.add(
                Company(
                    company_id=cid, owner_user_id=uid,
                    payload={
                        "companyName": "海口季审样板科技有限公司",
                        "name": "海口季审样板科技有限公司",
                        "taxpayerType": "小规模纳税人",
                        "startDate": "2026-10-01",
                    },
                    created_at=now, updated_at=now,
                )
            )
            session.add(CompanyMember(company_id=cid, user_id=uid, role="owner", status="active"))
            await session.flush()
            await ensure_tenant(session, cid, uid)

            accts = {
                a.code: a
                for a in (
                    await session.execute(
                        select(ChartAccount).where(
                            ChartAccount.company_id == cid,
                            ChartAccount.code.in_(("1002", "122102", "3001", "5001", "5602002")),
                        )
                    )
                ).scalars().all()
            }

            # 10 月期初含 200,000 股东往来挂账
            open_e = JournalEntry(
                id=f"opening-{cid}-2026", company_id=cid, occurred_on=date(2026, 10, 1),
                period_start=date(2026, 10, 1), summary="2026 年 10 月期初余额",
                status="posted", entry_type="opening", currency="CNY", created_by=uid,
            )
            # 10 月收入 10,000 + 11 月招待费 2,000（超 5‰ 上限） + 12 月草稿 1 张
            e_oct = JournalEntry(
                id=f"je-oct-{suffix}", company_id=cid, occurred_on=date(2026, 10, 12),
                period_start=date(2026, 10, 1), summary="10月收入",
                status="posted", entry_type="standard", currency="CNY", created_by=uid,
            )
            e_nov = JournalEntry(
                id=f"je-nov-{suffix}", company_id=cid, occurred_on=date(2026, 11, 15),
                period_start=date(2026, 11, 1), summary="11月客户招待",
                status="posted", entry_type="standard", currency="CNY", created_by=uid,
            )
            e_dec_draft = JournalEntry(
                id=f"je-dec-{suffix}", company_id=cid, occurred_on=date(2026, 12, 5),
                period_start=date(2026, 12, 1), summary="12月待过账草稿",
                status="draft", entry_type="standard", currency="CNY", created_by=uid,
            )
            session.add_all([open_e, e_oct, e_nov, e_dec_draft])
            session.add_all([
                JournalLine(id=f"qo1-{suffix}", journal_entry_id=open_e.id, company_id=cid, line_no=1,
                            account_id=accts["122102"].id, account_code="122102", account_name=accts["122102"].name,
                            direction="debit", amount=Decimal("200000.00")),
                JournalLine(id=f"qo2-{suffix}", journal_entry_id=open_e.id, company_id=cid, line_no=2,
                            account_id=accts["3001"].id, account_code="3001", account_name=accts["3001"].name,
                            direction="credit", amount=Decimal("200000.00")),
                JournalLine(id=f"qc1-{suffix}", journal_entry_id=e_oct.id, company_id=cid, line_no=1,
                            account_id=accts["1002"].id, account_code="1002", account_name=accts["1002"].name,
                            direction="debit", amount=Decimal("10000.00")),
                JournalLine(id=f"qc2-{suffix}", journal_entry_id=e_oct.id, company_id=cid, line_no=2,
                            account_id=accts["5001"].id, account_code="5001", account_name=accts["5001"].name,
                            direction="credit", amount=Decimal("10000.00")),
                JournalLine(id=f"qn1-{suffix}", journal_entry_id=e_nov.id, company_id=cid, line_no=1,
                            account_id=accts["5602002"].id, account_code="5602002", account_name=accts["5602002"].name,
                            direction="debit", amount=Decimal("2000.00")),
                JournalLine(id=f"qn2-{suffix}", journal_entry_id=e_nov.id, company_id=cid, line_no=2,
                            account_id=accts["1002"].id, account_code="1002", account_name=accts["1002"].name,
                            direction="credit", amount=Decimal("2000.00")),
                JournalLine(id=f"qd1-{suffix}", journal_entry_id=e_dec_draft.id, company_id=cid, line_no=1,
                            account_id=accts["5602002"].id, account_code="5602002", account_name=accts["5602002"].name,
                            direction="debit", amount=Decimal("300.00")),
                JournalLine(id=f"qd2-{suffix}", journal_entry_id=e_dec_draft.id, company_id=cid, line_no=2,
                            account_id=accts["1002"].id, account_code="1002", account_name=accts["1002"].name,
                            direction="credit", amount=Decimal("300.00")),
            ])
        token = create_access_token({"sub": uid, "company_id": cid})
        return {"Authorization": f"Bearer {token}"}

    headers = asyncio.run(_seed())
    created = _create_share(client, headers, month="2026-Q4")
    assert created["month"] == "2026-Q4"
    assert created["scope"] == "quarter"

    view = client.get(f"/api/share/{created['token']}")
    assert view.status_code == 200, view.text
    body = view.json()
    assert body["share"]["companyName"] == "海口季审样板科技有限公司"
    assert body["share"]["taxpayerType"] == "小规模纳税人"
    assert body["share"]["scope"] == "quarter"

    snap = body["snapshot"]
    assert snap["months"] == ["2026-10", "2026-11", "2026-12"]
    assert snap["incomeSummary"]["revenue"] == "10000.00"
    assert snap["incomeSummary"]["expense"] == "2000.00"
    assert snap["incomeSummary"]["profit"] == "8000.00"
    assert len(snap["incomeSummary"]["monthlyBreakdown"]) == 3
    assert snap["draftSummary"]["total"] == 1

    # 科目余额表取自 checks["snapshot"]["accounts"]，不能空表
    assert created["stats"]["trialBalanceRows"] >= 2
    assert len(snap["trialBalance"]) >= 2
    tb_by_code = {row["accountCode"]: row for row in snap["trialBalance"]}
    assert {"1002", "122102", "5001"}.issubset(tb_by_code.keys())
    assert float(tb_by_code["1002"]["balance"]) != 0
    assert float(tb_by_code["122102"]["balance"]) != 0
    assert float(tb_by_code["5001"]["balance"]) != 0

    signal_codes = {s["code"] for s in snap["auditSignals"]}
    assert {"HIGH_SHAREHOLDER_RECEIVABLE", "ENTERTAINMENT_OVER_LIMIT"}.issubset(signal_codes)

    ann = client.post(
        f"/api/share/{created['token']}/annotations",
        json={
            "authorName": "高级会计师·林",
            "anchorType": "report_section",
            "anchorId": "HIGH_SHAREHOLDER_RECEIVABLE",
            "body": "建议四季度核查历史挂账单据",
        },
    )
    assert ann.status_code == 200, ann.text


def test_paywall_blocks_trial_and_standard_but_allows_preview_hook(client, monkeypatch):
    import asyncio
    from datetime import date
    from decimal import Decimal
    from uuid import uuid4

    from sqlalchemy import select

    import config
    from db.base import Base
    from db.models import AuthUser, ChartAccount, Company, CompanyMember, JournalEntry, JournalLine
    from db.session import get_engine, session_scope
    from services.accounting_core_service import ensure_tenant
    from services.token_service import create_access_token

    async def _seed_user_company(plan_code: str, phone: str):
        engine = get_engine()
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        suffix = uuid4().hex[:8]
        uid = f"u-pw-{plan_code}-{suffix}"
        cid = f"c-pw-{plan_code}-{suffix}"
        now = "2026-12-01T00:00:00+00:00"
        async with session_scope() as session:
            session.add(
                AuthUser(
                    user_id=uid, nickname=f"{plan_code}用户", phone=phone,
                    current_company_id=cid, plan_code=plan_code,
                    plan_expires_at="2099-12-31T23:59:59+00:00",
                    last_login_at=now, created_at=now, updated_at=now,
                )
            )
            session.add(
                Company(
                    company_id=cid, owner_user_id=uid,
                    payload={"name": f"付费墙测试-{plan_code}", "taxpayerType": "小规模纳税人"},
                    created_at=now, updated_at=now,
                )
            )
            session.add(CompanyMember(company_id=cid, user_id=uid, role="owner", status="active"))
            await session.flush()
            await ensure_tenant(session, cid, uid)

            accts = {
                a.code: a
                for a in (
                    await session.execute(
                        select(ChartAccount).where(
                            ChartAccount.company_id == cid,
                            ChartAccount.code.in_(("122102", "3001")),
                        )
                    )
                ).scalars().all()
            }
            open_e = JournalEntry(
                id=f"je-pw-{suffix}", company_id=cid, occurred_on=date(2026, 10, 1),
                period_start=date(2026, 10, 1), summary="股东往来期初建账",
                status="posted", entry_type="opening", currency="CNY", created_by=uid,
            )
            session.add(open_e)
            session.add_all([
                JournalLine(
                    id=f"pw1-{suffix}", journal_entry_id=open_e.id, company_id=cid, line_no=1,
                    account_id=accts["122102"].id, account_code="122102", account_name=accts["122102"].name,
                    direction="debit", amount=Decimal("200000.00"),
                ),
                JournalLine(
                    id=f"pw2-{suffix}", journal_entry_id=open_e.id, company_id=cid, line_no=2,
                    account_id=accts["3001"].id, account_code="3001", account_name=accts["3001"].name,
                    direction="credit", amount=Decimal("200000.00"),
                ),
            ])
        token = create_access_token({"sub": uid, "company_id": cid})
        return {"Authorization": f"Bearer {token}"}

    trial_headers = asyncio.run(_seed_user_company("trial", "13800001001"))
    standard_headers = asyncio.run(_seed_user_company("standard", "13800001002"))
    monkeypatch.setattr(config, "QUOTA_ENFORCEMENT_ENABLED", True)

    for hdrs, expected_plan in ((trial_headers, "trial"), (standard_headers, "standard")):
        ent = client.get("/api/audit-shares/entitlement", headers=hdrs)
        assert ent.status_code == 200, ent.text
        ent_body = ent.json()
        assert ent_body["allowed"] is False
        assert ent_body["reason"] == "upgrade_required"
        assert ent_body["effectivePlan"] == expected_plan
        assert ent_body["requiredPlan"] == "pro"

        denied = client.post(
            "/api/audit-shares",
            json={"month": "2026-10", "anonymized": True, "expiresInDays": 30},
            headers=hdrs,
        )
        assert denied.status_code == 403, denied.text

    # 预览钩子放行 200，但 sampleSignals 剥离 suggestedAction 与 detail
    prev = client.post(
        "/api/audit-shares/preview",
        json={"month": "2026-10", "anonymized": True},
        headers=trial_headers,
    )
    assert prev.status_code == 200, prev.text
    prev_body = prev.json()
    assert prev_body["entitlement"]["allowed"] is False
    assert len(prev_body["sampleSignals"]) >= 1
    for sig in prev_body["sampleSignals"]:
        assert {"code", "level", "category", "title"}.issubset(sig.keys())
        assert "suggestedAction" not in sig
        assert "detail" not in sig


def test_paywall_allows_pro_plan_and_seed_whitelist_and_admin(client, monkeypatch):
    import asyncio
    from datetime import date
    from decimal import Decimal
    from uuid import uuid4

    from sqlalchemy import select

    import config
    from db.base import Base
    from db.models import AdminAuditLog, AuthUser, ChartAccount, Company, CompanyMember, JournalEntry, JournalLine
    from db.session import get_engine, session_scope
    from services.accounting_core_service import ensure_tenant
    from services.token_service import create_access_token

    async def _seed_role(plan_code: str, phone: str, *, is_admin: bool = False):
        engine = get_engine()
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        suffix = uuid4().hex[:8]
        uid = f"u-ok-{suffix}"
        cid = f"c-ok-{suffix}"
        now = "2026-12-01T00:00:00+00:00"
        async with session_scope() as session:
            session.add(
                AuthUser(
                    user_id=uid, nickname="权益用户", phone=phone,
                    current_company_id=cid, plan_code=plan_code,
                    plan_expires_at="2099-12-31T23:59:59+00:00",
                    is_platform_admin=is_admin,
                    last_login_at=now, created_at=now, updated_at=now,
                )
            )
            session.add(
                Company(
                    company_id=cid, owner_user_id=uid,
                    payload={"name": f"放行测试-{suffix}", "taxpayerType": "小规模纳税人"},
                    created_at=now, updated_at=now,
                )
            )
            session.add(CompanyMember(company_id=cid, user_id=uid, role="owner", status="active"))
            await session.flush()
            await ensure_tenant(session, cid, uid)

            accts = {
                a.code: a
                for a in (
                    await session.execute(
                        select(ChartAccount).where(
                            ChartAccount.company_id == cid,
                            ChartAccount.code.in_(("122102", "3001")),
                        )
                    )
                ).scalars().all()
            }
            open_e = JournalEntry(
                id=f"je-ok-{suffix}", company_id=cid, occurred_on=date(2026, 10, 1),
                period_start=date(2026, 10, 1), summary="股东往来",
                status="posted", entry_type="opening", currency="CNY", created_by=uid,
            )
            session.add(open_e)
            session.add_all([
                JournalLine(
                    id=f"ok1-{suffix}", journal_entry_id=open_e.id, company_id=cid, line_no=1,
                    account_id=accts["122102"].id, account_code="122102", account_name=accts["122102"].name,
                    direction="debit", amount=Decimal("180000.00"),
                ),
                JournalLine(
                    id=f"ok2-{suffix}", journal_entry_id=open_e.id, company_id=cid, line_no=2,
                    account_id=accts["3001"].id, account_code="3001", account_name=accts["3001"].name,
                    direction="credit", amount=Decimal("180000.00"),
                ),
            ])
        token = create_access_token({"sub": uid, "company_id": cid})
        return cid, {"Authorization": f"Bearer {token}"}

    _, pro_headers = asyncio.run(_seed_role("pro", "13800002001"))
    trial_cid, trial_headers = asyncio.run(_seed_role("trial", "13800002002"))
    _, phone_wl_headers = asyncio.run(_seed_role("trial", "13911112222"))
    _, admin_headers = asyncio.run(_seed_role("trial", "13800002003", is_admin=True))

    monkeypatch.setattr(config, "QUOTA_ENFORCEMENT_ENABLED", True)
    monkeypatch.setattr(config, "AUDIT_SHARE_WHITELIST_PHONES", ("+86 139-1111-2222",))

    # 1. Pro 用户正常签发且预览保留 detail 与 suggestedAction
    pro_ent = client.get("/api/audit-shares/entitlement", headers=pro_headers).json()
    assert pro_ent["allowed"] is True
    assert pro_ent["reason"] == "plan"
    pro_prev_resp = client.post(
        "/api/audit-shares/preview",
        json={"month": "2026-10", "anonymized": True},
        headers=pro_headers,
    )
    assert pro_prev_resp.status_code == 200, pro_prev_resp.text
    pro_prev = pro_prev_resp.json()
    assert pro_prev["sampleSignals"], pro_prev
    assert "suggestedAction" in pro_prev["sampleSignals"][0]
    assert "detail" in pro_prev["sampleSignals"][0]
    assert client.post(
        "/api/audit-shares",
        json={"month": "2026-10", "anonymized": True, "expiresInDays": 30},
        headers=pro_headers,
    ).status_code == 200

    # 2. 手机号环境白名单放行（兼容 +86 与分隔符）
    pwl_ent = client.get("/api/audit-shares/entitlement", headers=phone_wl_headers).json()
    assert pwl_ent["allowed"] is True
    assert pwl_ent["reason"] == "whitelist"
    assert pwl_ent["whitelisted"] is True

    # 3. 平台管理员始终放行
    adm_ent = client.get("/api/audit-shares/entitlement", headers=admin_headers).json()
    assert adm_ent["allowed"] is True
    assert adm_ent["reason"] == "admin"

