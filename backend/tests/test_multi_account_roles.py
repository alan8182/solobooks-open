# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""多账号多角色协作全链路回归测试。

覆盖核心不变量：
1. 邀请链路：生成一次性链接、脱敏预览、限定手机号校验、已注册/未注册用户接受（跳过空账套）、撤销/过期/并发重放拦截；
2. 多公司归属与切换：非 owner 成员可查列表并切换至受邀公司；停用/移出后业务接口即时 403，但 /me 与 /switch-company 不死锁；
3. 四角色 RBAC 矩阵：
   - viewer 只读：报表/查询放行，所有写接口及 AI Agent 写工具/审批拦截 403；
   - preparer 制单：录单/发票/流水导入放行，过账/结账/反结账/银行对账/薪酬拦截 403；
   - accountant 会计：过账/结账/反结账/期初/年度结转放行，成员管理/公司设置/购买套餐拦截 403；
   - owner 所有者：完整权限 + 凭证双人复核（maker_checker）会计制单、老板审核过账；
4. AI 额度归属企业所有者：成员消耗扣 owner 周期计数与充值余额，llm_usage 与 AiTokenLedger 保留真实操作人；受邀公司不占 max_companies 上限。
"""
from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import config
from core.plans import PlanDef
from services import quota_service
from services.token_service import create_access_token
from tests.conftest import TEST_CORE_DB


def _headers(user_id: str, company_id: str) -> dict[str, str]:
    token = create_access_token({"sub": user_id, "company_id": company_id})
    return {"Authorization": f"Bearer {token}"}


def _exec(sql: str, params: tuple = ()) -> None:
    conn = sqlite3.connect(TEST_CORE_DB)
    try:
        conn.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


def _query_one(sql: str, params: tuple = ()):
    conn = sqlite3.connect(TEST_CORE_DB)
    try:
        return conn.execute(sql, params).fetchone()
    finally:
        conn.close()


def _seed_user(user_id: str, phone: str, nickname: str, current_cid: str = "", **extra) -> None:
    now = "2026-01-01T00:00:00+00:00"
    _exec(
        """
        INSERT OR REPLACE INTO auth_users (
            user_id, openid, phone, phone_verified_at, wechat_openid_bound_at,
            current_company_id, nickname, avatar, is_platform_admin, is_disabled,
            plan_code, token_balance, created_at, last_login_at, updated_at
        ) VALUES (?, '', ?, ?, '', ?, ?, '', 0, 0, ?, ?, ?, ?, '')
        """,
        (
            user_id,
            phone,
            now,
            current_cid,
            nickname,
            extra.get("plan_code", "trial"),
            int(extra.get("token_balance", 0)),
            now,
            now,
        ),
    )


def _seed_company(company_id: str, owner_user_id: str, name: str, posting_policy: str = "owner_self_post") -> None:
    import json

    payload = json.dumps(
        {
            "company_id": company_id,
            "name": name,
            "owner_user_id": owner_user_id,
            "taxpayerType": "小规模纳税人",
            "vatFilingCycle": "quarter",
            "created_at": "2026-01-01T00:00:00+00:00",
        },
        ensure_ascii=False,
    )
    _exec(
        """
        INSERT OR REPLACE INTO auth_companies (
            company_id, owner_user_id, payload, base_currency, accounting_standard,
            posting_policy, timezone, created_at, updated_at
        ) VALUES (?, ?, ?, 'CNY', 'small_enterprise_cn', ?, 'Asia/Shanghai', '2026-01-01T00:00:00+00:00', '')
        """,
        (company_id, owner_user_id, payload, posting_policy),
    )
    _exec(
        """
        INSERT OR REPLACE INTO company_members (company_id, user_id, role, status)
        VALUES (?, ?, 'owner', 'active')
        """,
        (company_id, owner_user_id),
    )


def test_invitation_lifecycle_and_signup_skips_empty_company(client, monkeypatch):
    # 初始化数据库表
    assert client.get("/api/health").status_code in (200, 404)

    _seed_user("u-inv-owner", "13900001001", "王老板", "c-inv-1")
    _seed_company("c-inv-1", "u-inv-owner", "星辰设计有限公司")
    _seed_user("u-inv-other", "13900001002", "路人甲", "c-inv-other")
    _seed_company("c-inv-other", "u-inv-other", "其他公司")

    owner_hdr = _headers("u-inv-owner", "c-inv-1")

    # 1. 非 owner 不能创建邀请
    _exec(
        "INSERT OR REPLACE INTO company_members (company_id, user_id, role, status) VALUES ('c-inv-1', 'u-inv-other', 'accountant', 'active')"
    )
    r_forbidden = client.post(
        "/api/auth/companies/c-inv-1/invitations",
        headers=_headers("u-inv-other", "c-inv-1"),
        json={"role": "viewer"},
    )
    assert r_forbidden.status_code == 403
    _exec("DELETE FROM company_members WHERE company_id = 'c-inv-1' AND user_id = 'u-inv-other'")

    # 2. owner 生成限定手机号的会计邀请
    r_create = client.post(
        "/api/auth/companies/c-inv-1/invitations",
        headers=owner_hdr,
        json={"role": "accountant", "inviteePhone": "13900001099", "note": "兼职张会计"},
    )
    assert r_create.status_code == 200
    inv_data = r_create.json()
    token = inv_data["token"]
    assert inv_data["status"] == "pending"
    assert inv_data["invitePath"] == f"/invite/{token}"

    # 3. 公开预览不泄密，只返回脱敏信息
    r_preview = client.get(f"/api/auth/invitations/{token}")
    assert r_preview.status_code == 200
    preview = r_preview.json()
    assert preview["companyName"] == "星辰设计有限公司"
    assert preview["role"] == "accountant"
    assert preview["requiresPhoneMatch"] is True
    assert preview["inviteePhoneMasked"] == "139****1099"
    assert "company_id" not in preview

    # 4. 手机号不符的老用户尝试接受 → 403
    r_wrong_phone = client.post(
        f"/api/auth/invitations/{token}/accept",
        headers=_headers("u-inv-other", "c-inv-other"),
    )
    assert r_wrong_phone.status_code == 403

    # 5. 新用户带着 invite_token 验证码登录：跳过自动创建空白/演示账套
    async def _fake_check(phone, code, biz_id=None):
        return True

    from routers import auth as auth_router

    monkeypatch.setattr(auth_router, "check_verify_code", _fake_check)
    r_signup = client.post(
        "/api/auth/phone/login",
        json={"phone": "13900001099", "code": "888888", "invite_token": token},
    )
    assert r_signup.status_code == 200
    signup_data = r_signup.json()
    new_uid = signup_data["user_id"]
    assert signup_data["company_id"] == ""

    # 此时新用户没有被污染出一本垃圾空账套，且 require_user_auth 接口 /me 正常可用
    new_hdr = {"Authorization": f"Bearer {signup_data['access_token']}"}
    r_me_before = client.get("/api/auth/me", headers=new_hdr)
    assert r_me_before.status_code == 200
    assert r_me_before.json()["companies"] == []

    # 6. 接受邀请 → 加入成为 accountant，并获得携带 c-inv-1 的新 JWT
    r_accept = client.post(f"/api/auth/invitations/{token}/accept", headers=new_hdr)
    assert r_accept.status_code == 200
    acc_data = r_accept.json()
    assert acc_data["company_id"] == "c-inv-1"
    assert acc_data["role"] == "accountant"

    # 7. 重复接受 → 409
    r_dup = client.post(f"/api/auth/invitations/{token}/accept", headers=new_hdr)
    assert r_dup.status_code == 409

    # 8. 撤销与过期校验
    r_inv2 = client.post(
        "/api/auth/companies/c-inv-1/invitations",
        headers=owner_hdr,
        json={"role": "viewer"},
    )
    inv2 = r_inv2.json()
    r_revoke = client.post(
        f"/api/auth/companies/c-inv-1/invitations/{inv2['id']}/revoke",
        headers=owner_hdr,
    )
    assert r_revoke.status_code == 200
    assert r_revoke.json()["status"] == "revoked"
    assert client.post(f"/api/auth/invitations/{inv2['token']}/accept", headers=new_hdr).status_code == 409

    r_inv3 = client.post(
        "/api/auth/companies/c-inv-1/invitations",
        headers=owner_hdr,
        json={"role": "viewer"},
    )
    inv3 = r_inv3.json()
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    _exec("UPDATE company_invitations SET expires_at = ? WHERE id = ?", (past, inv3["id"]))
    assert client.get(f"/api/auth/invitations/{inv3['token']}").json()["status"] == "expired"
    assert client.post(f"/api/auth/invitations/{inv3['token']}/accept", headers=new_hdr).status_code == 409


def test_multi_company_switch_and_removal_no_deadlock(client):
    _seed_user("u-sw-owner", "13900002001", "陈老板", "c-sw-1")
    _seed_company("c-sw-1", "u-sw-owner", "星火科技")
    _seed_user("u-sw-acc", "13900002002", "李会计", "c-sw-self")
    _seed_company("c-sw-self", "u-sw-acc", "个人工作室")
    _exec(
        "INSERT OR REPLACE INTO company_members (company_id, user_id, role, status) "
        "VALUES ('c-sw-1', 'u-sw-acc', 'accountant', 'active')"
    )

    acc_self_hdr = _headers("u-sw-acc", "c-sw-self")
    # /me 应同时看到自己的公司与受邀公司，且带上 role 与 postingPolicy
    me = client.get("/api/auth/me", headers=acc_self_hdr).json()
    cids = {c["company_id"]: c for c in me["companies"]}
    assert "c-sw-self" in cids and cids["c-sw-self"]["role"] == "owner"
    assert "c-sw-1" in cids and cids["c-sw-1"]["role"] == "accountant"
    assert cids["c-sw-1"]["is_owner"] is False

    # 非 owner 成员可以切换进入受邀公司
    r_sw = client.post("/api/auth/switch-company", headers=acc_self_hdr, json={"company_id": "c-sw-1"})
    assert r_sw.status_code == 200
    sw_token = r_sw.json()["access_token"]
    acc_sw_hdr = {"Authorization": f"Bearer {sw_token}"}

    me2 = client.get("/api/auth/me", headers=acc_sw_hdr).json()
    assert me2["current_company_id"] == "c-sw-1"
    assert me2["current_role"] == "accountant"

    # 老板移除成员后：业务接口即时 403，但 /me 和 /switch-company 仍可用（不死锁）
    r_del = client.delete(
        "/api/auth/companies/c-sw-1/members/u-sw-acc",
        headers=_headers("u-sw-owner", "c-sw-1"),
    )
    assert r_del.status_code == 200
    assert client.get("/api/agent/actions", headers=acc_sw_hdr).status_code == 403

    me3 = client.get("/api/auth/me", headers=acc_sw_hdr)
    assert me3.status_code == 200
    assert [c["company_id"] for c in me3.json()["companies"]] == ["c-sw-self"]

    r_back = client.post("/api/auth/switch-company", headers=acc_sw_hdr, json={"company_id": "c-sw-self"})
    assert r_back.status_code == 200


def test_four_role_rbac_and_maker_checker(client):
    cid = "c-rbac-1"
    _seed_user("u-rb-owner", "13900003001", "赵老板", cid)
    _seed_company(cid, "u-rb-owner", "远景咨询")
    _seed_user("u-rb-acc", "13900003002", "周会计", cid)
    _seed_user("u-rb-prep", "13900003003", "吴出纳", cid)
    _seed_user("u-rb-view", "13900003004", "孙股东", cid)
    for uid, role in [("u-rb-acc", "accountant"), ("u-rb-prep", "preparer"), ("u-rb-view", "viewer")]:
        _exec(
            "INSERT OR REPLACE INTO company_members (company_id, user_id, role, status) VALUES (?, ?, ?, 'active')",
            (cid, uid, role),
        )

    owner_hdr = _headers("u-rb-owner", cid)
    acc_hdr = _headers("u-rb-acc", cid)
    prep_hdr = _headers("u-rb-prep", cid)
    view_hdr = _headers("u-rb-view", cid)

    # 1. viewer 只读：报表/账簿查询放行，所有写接口 403
    assert client.post(
        "/api/report/monthly",
        headers=view_hdr,
        json={"month": "2026-06"},
    ).status_code == 200
    assert client.post(
        "/api/record/confirm",
        headers=view_hdr,
        json={"direction": "expense", "amount": "100.00", "title": "买纸", "category": "办公费"},
    ).status_code == 403
    assert client.post("/api/audit-shares", headers=view_hdr, json={"month": "2026-06"}).status_code == 403
    assert client.post("/api/mcp/tokens", headers=view_hdr, json={"name": "t1"}).status_code == 403

    # 2. preparer 可录单（生成草稿），不可过账（触发 409 REVIEW_REQUIRED）/不可调工资
    r_prep_rec = client.post(
        "/api/record/confirm",
        headers=prep_hdr,
        json={"direction": "expense", "amount": "200.00", "title": "打车费", "category": "差旅费"},
    )
    assert r_prep_rec.status_code == 200
    prep_entry_id = r_prep_rec.json()["id"]
    r_prep_post = client.post(f"/api/record/entries/{prep_entry_id}/post", headers=prep_hdr)
    assert r_prep_post.status_code == 409
    assert r_prep_post.json()["detail"]["code"] == "REVIEW_REQUIRED"
    assert client.post("/api/salary/employees", headers=prep_hdr, json={"name": "张三"}).status_code == 403
    # 批量导入与编辑详情同样属于记账角色操作
    assert client.post(
        "/api/salary/employees/import/parse", headers=prep_hdr, json={"rows": []},
    ).status_code == 403
    assert client.get("/api/salary/employees/emp-not-exist", headers=prep_hdr).status_code == 403

    # 3. accountant 可过账、可操作期初/年结/反结账入口（不被角色卡 403），不可改成员/改公司配置/买套餐
    assert client.post(f"/api/record/entries/{prep_entry_id}/post", headers=acc_hdr).status_code == 200
    assert client.post("/api/billing/orders", headers=acc_hdr, json={"planCode": "standard"}).status_code == 403
    assert client.put(f"/api/auth/companies/{cid}", headers=acc_hdr, json={"name": "改名"}).status_code == 403

    # accountant 调年度结账 / 反结账不会被 403 角色拦截（使用 2025 年验证，避免锁住当前 2026-12 期间）
    r_fy = client.post("/api/fiscal-years/2025/close", headers=acc_hdr)
    assert r_fy.status_code != 403
    r_reopen = client.post(
        "/api/periods/2026-06/reopen",
        headers=acc_hdr,
        json={"reason": "补录发票", "stepUpToken": "bad-token"},
    )
    # 角色已放行，进入 step-up 令牌校验而非「当前角色无权执行此操作」
    assert "当前角色无权" not in str(r_reopen.json())

    # 4. owner 开启双人复核（maker_checker）后：会计制单，会计自己不能过账，必须由老板过账
    r_mc = client.put(
        f"/api/auth/companies/{cid}",
        headers=owner_hdr,
        json={"postingPolicy": "maker_checker"},
    )
    assert r_mc.status_code == 200
    assert r_mc.json()["postingPolicy"] == "maker_checker"

    r_acc_rec = client.post(
        "/api/record/confirm",
        headers=acc_hdr,
        json={"direction": "expense", "amount": "300.00", "title": "快递费", "category": "办公费"},
    )
    assert r_acc_rec.status_code == 200
    acc_entry_id = r_acc_rec.json()["id"]

    # 会计自己过账被 maker-checker 拦截（409 REVIEW_REQUIRED），提交复核后老板过账成功
    r_self_post = client.post(f"/api/record/entries/{acc_entry_id}/post", headers=acc_hdr)
    assert r_self_post.status_code == 409
    assert r_self_post.json()["detail"]["code"] == "REVIEW_REQUIRED"
    assert client.post(f"/api/record/entries/{acc_entry_id}/submit-review", headers=acc_hdr).status_code == 200
    r_owner_approve = client.post(f"/api/record/entries/{acc_entry_id}/approve", headers=owner_hdr)
    assert r_owner_approve.status_code == 200
    assert r_owner_approve.json()["entry"]["voucherStatus"] == "posted"


def test_viewer_blocked_in_agent_loop_and_actions(client):
    from agent.loop import LoopContext, VIEWER_BLOCKED_TOOLS, run_agent_stream
    from db.models import AgentAction
    from db.session import session_scope

    cid = "c-ag-1"
    _seed_user("u-ag-owner", "13900004001", "老板", cid)
    _seed_company(cid, "u-ag-owner", "智行科技")
    _seed_user("u-ag-view", "13900004002", "合伙人", cid)
    _exec(
        "INSERT OR REPLACE INTO company_members (company_id, user_id, role, status) VALUES (?, 'u-ag-view', 'viewer', 'active')",
        (cid,),
    )

    # 写入一条 pending AgentAction，确认 viewer 无法 approve/reject
    async def _seed_action():
        async with session_scope() as session:
            session.add(
                AgentAction(
                    id="act-view-1",
                    company_id=cid,
                    user_id="u-ag-owner",
                    action_type="propose_voucher",
                    status="pending",
                    title="测试草稿",
                    payload={"direction": "expense", "amount": "50.00", "title": "办公", "category": "办公费"},
                )
            )

    asyncio.run(_seed_action())
    view_hdr = _headers("u-ag-view", cid)
    assert client.post("/api/agent/actions/act-view-1/approve", headers=view_hdr).status_code == 403
    assert client.post("/api/agent/actions/act-view-1/reject", headers=view_hdr).status_code == 403

    # 验证 run_agent_stream 在 viewer 模式下发给 meta 的 tools 不包含写工具
    async def _collect_meta():
        ctx = LoopContext(user_id="u-ag-view", company_id=cid, role="viewer")
        gen = run_agent_stream(ctx, [{"role": "user", "content": "查一下本月收入"}])
        first = await gen.__anext__()
        await gen.aclose()
        return first

    meta = asyncio.run(_collect_meta())
    assert meta["type"] == "meta"
    assert not (set(meta["tools"]) & VIEWER_BLOCKED_TOOLS)


def test_ai_quota_billed_to_company_owner_and_invited_exempt_company_limit(client, monkeypatch):
    cid = "c-q-1"
    _seed_user("u-q-owner", "13900005001", "买单老板", cid, plan_code="trial", token_balance=500)
    _seed_company(cid, "u-q-owner", "付费主体有限公司")
    _seed_user("u-q-acc", "13900005002", "兼职会计", cid, plan_code="trial", token_balance=0)
    _exec(
        "INSERT OR REPLACE INTO company_members (company_id, user_id, role, status) VALUES (?, 'u-q-acc', 'accountant', 'active')",
        (cid,),
    )

    limited = PlanDef(code="trial", name="免费体验版", period_type="annual", token_quota=100, max_companies=1)
    monkeypatch.setattr(config, "QUOTA_ENFORCEMENT_ENABLED", True)
    monkeypatch.setitem(quota_service.PLAN_CATALOG, "trial", limited)
    quota_service.clear_state_cache()

    # 1. 受邀公司不占用会计自己的 max_companies 上限（会计自建第 1 家公司应成功，第 2 家被拦）
    r_c1 = client.post(
        "/api/auth/companies",
        headers=_headers("u-q-acc", cid),
        json={"name": "会计自建公司1"},
    )
    assert r_c1.status_code == 200
    r_c2 = client.post(
        "/api/auth/companies",
        headers=_headers("u-q-acc", cid),
        json={"name": "会计自建公司2"},
    )
    assert r_c2.status_code == 403
    assert r_c2.json()["detail"]["code"] == "COMPANY_LIMIT_EXCEEDED"

    # 2. 会计在受邀公司内消费 150 tokens（超过套餐 100，超额 50 扣 owner 充值余额）
    from services.llm import _write_usage_sync

    _write_usage_sync(
        {
            "user_id": "u-q-acc",
            "company_id": cid,
            "scene": "invoice_ocr",
            "model": "qwen-vl",
            "prompt_tokens": 100,
            "completion_tokens": 50,
            "total_tokens": 150,
            "duration_ms": 120,
            "status": "ok",
            "error_type": None,
        }
    )

    # 验证 owner 被扣费与计数，会计个人 balance/counter 未动，且 llm_usage 仍记录会计
    owner_bal = _query_one("SELECT token_balance FROM auth_users WHERE user_id = 'u-q-owner'")[0]
    acc_bal = _query_one("SELECT token_balance FROM auth_users WHERE user_id = 'u-q-acc'")[0]
    assert owner_bal == 450  # 500 - (150 - 100)
    assert acc_bal == 0

    owner_used = _query_one(
        "SELECT used_tokens FROM user_quota_counters WHERE user_id = 'u-q-owner'"
    )[0]
    acc_used = _query_one(
        "SELECT used_tokens FROM user_quota_counters WHERE user_id = 'u-q-acc'"
    )
    assert owner_used == 150
    assert acc_used is None

    ledger_row = _query_one(
        "SELECT user_id, delta_tokens, created_by FROM ai_token_ledger WHERE user_id = 'u-q-owner' ORDER BY created_at DESC LIMIT 1"
    )
    assert ledger_row == ("u-q-owner", -50, "u-q-acc")

    # 3. /api/usage/me 在受邀公司上下文返回 owner 的配额状态与 isCompanyOwner=False
    r_usage = client.get("/api/usage/me", headers=_headers("u-q-acc", cid))
    assert r_usage.status_code == 200
    u_data = r_usage.json()
    assert u_data["isCompanyOwner"] is False
    assert u_data["quota"]["usedTokens"] == 150
    assert u_data["quota"]["tokenBalance"] == 450

    # 4. owner 额度用光（used=600, balance=0）后，会计调用 ensure_within_quota 被 402 拦截且标记 isCompanyOwner=False
    _exec("UPDATE auth_users SET token_balance = 0 WHERE user_id = 'u-q-owner'")
    _exec("UPDATE user_quota_counters SET used_tokens = 600 WHERE user_id = 'u-q-owner'")
    quota_service.clear_state_cache()
    with pytest.raises(quota_service.QuotaExceededError) as exc_info:
        quota_service.ensure_within_quota("u-q-acc", company_id=cid)
    assert exc_info.value.context["isCompanyOwner"] is False


def test_remove_member_deletes_row_revokes_mcp_token_and_refreshes_stale_jwt(client):
    from services import mcp_token_service

    cid = "c-rev-1"
    self_cid = "c-rev-self"
    _seed_user("u-rev-owner", "13900006001", "周老板", cid)
    _seed_company(cid, "u-rev-owner", "星图财税")
    _seed_user("u-rev-acc", "13900006002", "陈会计", cid)
    _seed_company(self_cid, "u-rev-acc", "陈会计个人账套")
    _exec(
        "INSERT OR REPLACE INTO company_members (company_id, user_id, role, status) "
        "VALUES (?, 'u-rev-acc', 'accountant', 'active')",
        (cid,),
    )
    raw_pat, pat_row = asyncio.run(
        mcp_token_service.issue_token(user_id="u-rev-acc", company_id=cid, name="acc-pat")
    )

    owner_hdr = _headers("u-rev-owner", cid)
    acc_hdr = _headers("u-rev-acc", cid)

    # 非所有者不能取消他人授权，所有者不能取消自己授权
    assert client.delete(f"/api/auth/companies/{cid}/members/u-rev-owner", headers=acc_hdr).status_code == 403
    assert client.delete(f"/api/auth/companies/{cid}/members/u-rev-owner", headers=owner_hdr).status_code == 403

    # 取消授权：删除成员行、清 current_company_id、吊销 MCP PAT、写入审计事件
    r_del = client.delete(f"/api/auth/companies/{cid}/members/u-rev-acc", headers=owner_hdr)
    assert r_del.status_code == 200
    assert r_del.json()["removed"] is True
    assert r_del.json()["status"] == "removed"

    # 重复删除应返回 404，成员列表不再包含该成员
    assert client.delete(f"/api/auth/companies/{cid}/members/u-rev-acc", headers=owner_hdr).status_code == 404
    members_after = client.get(f"/api/auth/companies/{cid}/members", headers=owner_hdr).json()["members"]
    assert all(m["userId"] != "u-rev-acc" for m in members_after)
    assert _query_one(
        "SELECT 1 FROM company_members WHERE company_id = ? AND user_id = 'u-rev-acc'",
        (cid,),
    ) is None

    # 旧 JWT 与 MCP PAT 立即失效，即使后续重新加入该企业，旧 PAT 仍不可用
    assert client.get("/api/agent/actions", headers=acc_hdr).status_code == 403
    revoked_row = _query_one("SELECT revoked_at FROM mcp_tokens WHERE id = ?", (pat_row.id,))
    assert revoked_row is not None and revoked_row[0] is not None
    assert asyncio.run(mcp_token_service.validate_token(raw_pat)) is None

    # 审计事件落库
    audit_row = _query_one(
        "SELECT action, entity_id FROM audit_events WHERE company_id = ? AND action = 'remove_company_member'",
        (cid,),
    )
    assert audit_row == ("remove_company_member", "u-rev-acc")

    # /api/auth/me 自动签发回退至有效账套的 refreshed_access_token，防止前端死循环 403
    me_resp = client.get("/api/auth/me", headers=acc_hdr)
    assert me_resp.status_code == 200
    me_data = me_resp.json()
    assert [c["company_id"] for c in me_data["companies"]] == [self_cid]
    refreshed_token = me_data["refreshed_access_token"]
    assert refreshed_token
    assert client.get("/api/agent/actions", headers={"Authorization": f"Bearer {refreshed_token}"}).status_code == 200


def test_invited_member_can_leave_company_and_owner_cannot(client):
    from services import mcp_token_service

    cid = "c-leave-1"
    self_cid = "c-leave-self"
    _seed_user("u-lv-owner", "13900007001", "林老板", cid)
    _seed_company(cid, "u-lv-owner", "海风贸易")
    _seed_user("u-lv-prep", "13900007002", "王出纳", self_cid)
    _seed_company(self_cid, "u-lv-prep", "个人账套")
    _exec(
        "INSERT OR REPLACE INTO company_members (company_id, user_id, role, status) "
        "VALUES (?, 'u-lv-prep', 'preparer', 'active')",
        (cid,),
    )
    raw_pat, pat_row = asyncio.run(
        mcp_token_service.issue_token(user_id="u-lv-prep", company_id=cid, name="prep-pat")
    )

    # 所有者不能主动退出自己的企业
    r_owner_leave = client.post(
        f"/api/auth/companies/{cid}/leave",
        headers=_headers("u-lv-owner", cid),
    )
    assert r_owner_leave.status_code == 403

    # 受邀成员即使当前上下文在个人账套，也可以主动退出受邀企业
    prep_self_hdr = _headers("u-lv-prep", self_cid)
    r_leave = client.post(f"/api/auth/companies/{cid}/leave", headers=prep_self_hdr)
    assert r_leave.status_code == 200
    assert r_leave.json() == {"companyId": cid, "userId": "u-lv-prep", "left": True}

    assert _query_one(
        "SELECT 1 FROM company_members WHERE company_id = ? AND user_id = 'u-lv-prep'",
        (cid,),
    ) is None
    revoked_row = _query_one("SELECT revoked_at FROM mcp_tokens WHERE id = ?", (pat_row.id,))
    assert revoked_row is not None and revoked_row[0] is not None
    assert asyncio.run(mcp_token_service.validate_token(raw_pat)) is None
    assert _query_one(
        "SELECT action, entity_id FROM audit_events WHERE company_id = ? AND action = 'leave_company'",
        (cid,),
    ) == ("leave_company", "u-lv-prep")

    me_data = client.get("/api/auth/me", headers=prep_self_hdr).json()
    assert [c["company_id"] for c in me_data["companies"]] == [self_cid]
    assert me_data["refreshed_access_token"] is None
