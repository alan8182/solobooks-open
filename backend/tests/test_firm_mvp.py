# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""财税机构工作台 MVP 端到端测试（M1）。

覆盖验收点：
1. 独立自记账老板无感：GET /api/firm/me 返回 hasFirm=False，原有业务接口不受影响
2. 机构创建 + 团队管理（手机号添加会计、角色变更、停用前客户交接拦截与成功交接、保留最后一名主管）
3. 双路径建账：
   - 路径 A（firm_created）：主管代建客户账套 → 生成一次性认领链接 → 预览 → 老板认领接管所有权 → 令牌失效
   - 路径 B（owner_bound）：老板用机构 bind_code 自助绑定已有账套 → 重复绑定 409
4. 两级 RBAC 隔离与主管穿透：
   - 主办会计仅见分配给自己的客户，越权进入未分配客户返回 403
   - 主管可见全部客户并穿透进入任意客户账套（有效角色 accountant）
5. 分配/改派同步 company_members + 审计留痕（audit_events / admin_audit_logs）
6. 解绑后主办会计权限立即撤销，老板恢复独立自记账状态
"""
from __future__ import annotations

import sqlite3

from services.token_service import create_access_token


def _headers(user_id: str, company_id: str = "") -> dict[str, str]:
    token = create_access_token({"sub": user_id, "company_id": company_id})
    return {"Authorization": f"Bearer {token}"}


def _seed_user(user_id: str, phone: str, nickname: str, company_id: str = "") -> None:
    from tests.conftest import TEST_CORE_DB

    conn = sqlite3.connect(TEST_CORE_DB)
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO auth_users (
                user_id, openid, phone, phone_verified_at, wechat_openid_bound_at,
                current_company_id, nickname, avatar, is_platform_admin, is_disabled,
                created_at, last_login_at, updated_at
            ) VALUES (?, '', ?, '', '', ?, ?, '', 0, 0, '2026-01-01', '2026-01-01', '')
            """,
            (user_id, phone, company_id, nickname),
        )
        conn.commit()
    finally:
        conn.close()


def _seed_company(company_id: str, owner_user_id: str, name: str) -> None:
    from tests.conftest import TEST_CORE_DB
    import json

    conn = sqlite3.connect(TEST_CORE_DB)
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO auth_companies (
                company_id, owner_user_id, payload, base_currency, accounting_standard,
                posting_policy, timezone, created_at, updated_at
            ) VALUES (?, ?, ?, 'CNY', 'small_enterprise_cn', 'owner_self_post', 'Asia/Shanghai',
                      '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')
            """,
            (company_id, owner_user_id, json.dumps({"name": name, "taxpayerType": "small_scale"}, ensure_ascii=False)),
        )
        conn.execute(
            "INSERT OR REPLACE INTO company_members (company_id, user_id, role, status)"
            " VALUES (?, ?, 'owner', 'active')",
            (company_id, owner_user_id),
        )
        conn.commit()
    finally:
        conn.close()


def _query_one(sql: str, params: tuple = ()):
    from tests.conftest import TEST_CORE_DB

    conn = sqlite3.connect(TEST_CORE_DB)
    try:
        return conn.execute(sql, params).fetchone()
    finally:
        conn.close()


def test_independent_boss_unaffected(client):
    _seed_user("u-solo-boss", "13800001001", "独立老板", "c-solo-1")
    _seed_company("c-solo-1", "u-solo-boss", "独立小微科技")

    resp = client.get("/api/firm/me", headers=_headers("u-solo-boss", "c-solo-1"))
    assert resp.status_code == 200
    assert resp.json()["hasFirm"] is False

    binding = client.get("/api/firm/binding", headers=_headers("u-solo-boss", "c-solo-1"))
    assert binding.status_code == 200
    assert binding.json()["bound"] is False

    # 独立老板原有业务接口完全正常
    actions = client.get("/api/agent/actions", headers=_headers("u-solo-boss", "c-solo-1"))
    assert actions.status_code == 200


def test_firm_dual_onboarding_rbac_and_offboarding(client):
    _seed_user("u-firm-admin", "13900000001", "张主管")
    _seed_user("u-acct-a", "13900000002", "李会计")
    _seed_user("u-acct-b", "13900000003", "王会计")
    _seed_user("u-boss-a", "13900000004", "陈老板")
    _seed_user("u-boss-b", "13900000005", "周老板", "c-boss-b")
    _seed_company("c-boss-b", "u-boss-b", "周氏贸易有限公司")

    # 1. 创建财税机构
    create_resp = client.post(
        "/api/firm",
        json={"name": "精算财税工作室", "displayName": "张主管"},
        headers=_headers("u-firm-admin"),
    )
    assert create_resp.status_code == 200, create_resp.text
    firm_data = create_resp.json()
    firm_id = firm_data["firm"]["id"]
    bind_code = firm_data["firm"]["bindCode"]
    assert bind_code.startswith("SL-")

    # 确认写入了机构级审计日志 AdminAuditLog
    audit_row = _query_one(
        "SELECT action, target_id FROM admin_audit_logs WHERE action = 'create_firm' AND target_id = ?",
        (firm_id,),
    )
    assert audit_row is not None

    # 2. 添加两位主办会计（按手机号）
    add_a = client.post(
        "/api/firm/members",
        json={"phone": "13900000002", "role": "accountant", "displayName": "李主办"},
        headers=_headers("u-firm-admin"),
    )
    assert add_a.status_code == 200, add_a.text
    add_b = client.post(
        "/api/firm/members",
        json={"phone": "13900000003", "role": "accountant", "displayName": "王主办"},
        headers=_headers("u-firm-admin"),
    )
    assert add_b.status_code == 200, add_b.text

    # 最后一名主管不可被降级或停用
    demote_last = client.patch(
        "/api/firm/members/u-firm-admin",
        json={"role": "accountant"},
        headers=_headers("u-firm-admin"),
    )
    assert demote_last.status_code == 409

    # 3. 路径 A（firm_created）：主管代建客户账套并分配给李主办
    created_client = client.post(
        "/api/firm/clients",
        json={
            "name": "星火智能科技",
            "taxpayerType": "small_scale",
            "assignedAccountantId": "u-acct-a",
            "serviceTag": "代理记账",
        },
        headers=_headers("u-firm-admin"),
    )
    assert created_client.status_code == 200, created_client.text
    client_a = created_client.json()
    company_a = client_a["companyId"]
    claim_token = client_a["claimToken"]
    assert claim_token.startswith("claim_")

    # 预览认领链接
    preview = client.get(f"/api/firm/claim/preview?token={claim_token}")
    assert preview.status_code == 200
    assert preview.json()["companyName"] == "星火智能科技"
    assert preview.json()["firmName"] == "精算财税工作室"

    # 老板 A 认领账套
    claim_resp = client.post(
        "/api/firm/claim",
        json={"token": claim_token},
        headers=_headers("u-boss-a"),
    )
    assert claim_resp.status_code == 200, claim_resp.text
    assert claim_resp.json()["role"] == "owner"
    assert claim_resp.json()["companyId"] == company_a

    # 令牌一次性失效
    claim_again = client.post(
        "/api/firm/claim",
        json={"token": claim_token},
        headers=_headers("u-boss-a"),
    )
    assert claim_again.status_code == 404

    # 4. 路径 B（owner_bound）：老板 B 使用 bind_code 自助绑定已有账套
    bind_resp = client.post(
        "/api/firm/bind",
        json={"bindCode": bind_code, "note": "2026 年度合作"},
        headers=_headers("u-boss-b", "c-boss-b"),
    )
    assert bind_resp.status_code == 200, bind_resp.text
    assert bind_resp.json()["onboardingSource"] == "owner_bound"

    # 重复绑定返回 409
    bind_dup = client.post(
        "/api/firm/bind",
        json={"bindCode": bind_code},
        headers=_headers("u-boss-b", "c-boss-b"),
    )
    assert bind_dup.status_code == 409

    # 5. 两级 RBAC 隔离检查
    # 主管看到全部 2 家客户
    admin_list = client.get("/api/firm/clients?month=2026-12", headers=_headers("u-firm-admin"))
    assert admin_list.status_code == 200
    admin_data = admin_list.json()
    assert admin_data["summary"]["total"] == 2
    assert admin_data["summary"]["unassigned"] == 1
    assert {item["companyId"] for item in admin_data["items"]} == {company_a, "c-boss-b"}

    # 李主办仅见分配给自己的星火智能科技，看不到周氏贸易
    acct_a_list = client.get("/api/firm/clients?month=2026-12", headers=_headers("u-acct-a"))
    assert acct_a_list.status_code == 200
    assert [item["companyId"] for item in acct_a_list.json()["items"]] == [company_a]

    # 王主办暂未分配客户，列表为空
    acct_b_list = client.get("/api/firm/clients?month=2026-12", headers=_headers("u-acct-b"))
    assert acct_b_list.status_code == 200
    assert acct_b_list.json()["items"] == []

    # 王主办越权进入星火智能科技 → 403
    forbidden_enter = client.post(
        f"/api/firm/clients/{company_a}/enter",
        headers=_headers("u-acct-b"),
    )
    assert forbidden_enter.status_code == 403

    # 主管穿透进入任意绑定客户（包括未分配的 c-boss-b），并正常访问业务接口
    admin_enter = client.post(
        "/api/firm/clients/c-boss-b/enter",
        headers=_headers("u-firm-admin"),
    )
    assert admin_enter.status_code == 200, admin_enter.text
    admin_client_token = admin_enter.json()["accessToken"]
    assert admin_enter.json()["role"] == "accountant"

    penetrate_resp = client.get(
        "/api/agent/actions",
        headers={"Authorization": f"Bearer {admin_client_token}"},
    )
    assert penetrate_resp.status_code == 200

    # 6. 会计离职停用守卫：李主办名下有星火智能科技，不指定交接人时 409 拦截
    block_disable = client.patch(
        "/api/firm/members/u-acct-a",
        json={"status": "disabled"},
        headers=_headers("u-firm-admin"),
    )
    assert block_disable.status_code == 409
    assert block_disable.json()["detail"]["code"] == "MEMBER_HAS_ASSIGNED_CLIENTS"

    # 指定交接给王主办后成功停用并自动转移账套权限
    ok_disable = client.patch(
        "/api/firm/members/u-acct-a",
        json={"status": "disabled", "reassignToUserId": "u-acct-b"},
        headers=_headers("u-firm-admin"),
    )
    assert ok_disable.status_code == 200, ok_disable.text
    assert ok_disable.json()["reassignedCount"] == 1

    # 李主办失去对 company_a 的访问权，王主办获得访问权
    assert client.get("/api/agent/actions", headers=_headers("u-acct-a", company_a)).status_code == 403
    assert client.get("/api/agent/actions", headers=_headers("u-acct-b", company_a)).status_code == 200

    # 7. 解绑客户：老板 A 解绑后，王主办与主管穿透权限立即撤销
    unbind_resp = client.post(
        f"/api/firm/clients/{company_a}/unbind",
        json={"reason": "暂停合作"},
        headers=_headers("u-boss-a", company_a),
    )
    assert unbind_resp.status_code == 200, unbind_resp.text

    assert client.get("/api/agent/actions", headers=_headers("u-acct-b", company_a)).status_code == 403
    assert client.get("/api/agent/actions", headers=_headers("u-firm-admin", company_a)).status_code == 403
    # 老板 A 自身仍完全正常访问
    assert client.get("/api/agent/actions", headers=_headers("u-boss-a", company_a)).status_code == 200

    # 审计事件落库校验
    audit_actions = _query_one(
        "SELECT COUNT(*) FROM audit_events WHERE company_id = ? AND action IN ('firm_client_created','firm_client_claimed','firm_client_assigned','firm_client_unbound')",
        (company_a,),
    )
    assert audit_actions[0] >= 4

    # 8. 团队邀请链接：主管签发 -> 公开预览 -> 新会计自助加入 -> 幂等重复加入 -> 已停用会计不能借旧链接绕过恢复
    _seed_user("u-acct-c", "13900000006", "赵会计")
    invite_resp = client.post(
        "/api/firm/members/invite-token",
        headers=_headers("u-firm-admin"),
    )
    assert invite_resp.status_code == 200, invite_resp.text
    invite_token = invite_resp.json()["inviteToken"]

    preview_invite = client.get("/api/firm/members/invite/preview", params={"token": invite_token})
    assert preview_invite.status_code == 200, preview_invite.text
    assert preview_invite.json()["firmName"] == "精算财税工作室"
    assert preview_invite.json()["role"] == "accountant"

    join_resp = client.post(
        "/api/firm/members/join",
        json={"token": invite_token, "displayName": "赵主办"},
        headers=_headers("u-acct-c"),
    )
    assert join_resp.status_code == 200, join_resp.text
    assert join_resp.json()["alreadyMember"] is False
    assert join_resp.json()["member"]["role"] == "accountant"
    assert join_resp.json()["member"]["displayName"] == "赵主办"

    # 幂等重复点击
    rejoin_resp = client.post(
        "/api/firm/members/join",
        json={"token": invite_token},
        headers=_headers("u-acct-c"),
    )
    assert rejoin_resp.status_code == 200
    assert rejoin_resp.json()["alreadyMember"] is True

    # 已离职停用的李主办不能用旧群链接重新自助入组
    disabled_rejoin = client.post(
        "/api/firm/members/join",
        json={"token": invite_token},
        headers=_headers("u-acct-a"),
    )
    assert disabled_rejoin.status_code == 403
