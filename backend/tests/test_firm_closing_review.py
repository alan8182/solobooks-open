# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""月度结账协同审核流端到端测试（M2）。

覆盖验收点：
1. 独立自记账老板完全无感：
   - close-checks 返回 firmManaged=False, closingPermissions.canDirectClose=True, canReopen=True
   - 调用 /submit-review 返回 409 FIRM_BINDING_REQUIRED
   - 正常关账不受任何影响
2. 财税托管账套完整审核闭环：
   - 老板侧 close-checks 返回 firmManaged=True, canDirectClose=False, canSubmitForReview=True, canReopen=False
   - 老板直接调用 /close → 403 FORBIDDEN (firmManaged=True)
   - 老板调用 /submit-review（含备注）→ reviewStatus='submitted'，写审计日志
   - 审核中老板写锁：老板新建/修改/删除/过账均返回 409 PERIOD_SUBMITTED_FOR_REVIEW
   - 审核中会计可调账：主办会计 & 穿透进入的机构主管均可新建并过账调整凭证
   - 老板调用 /return-review → 403 FORBIDDEN
   - 主办会计调用 /return-review（必填说明）→ reviewStatus='returned'，解除老板写锁
   - 老板重新提交审核 → 主办会计调用 /close 成功（status='closed', reviewStatus='approved'）
   - 老板调用 /reopen → 403 FORBIDDEN；主办会计带 step-up token 调用 /reopen 成功（status='reopened', reviewStatus='none'）
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import uuid

from services.token_service import create_access_token


def _headers(user_id: str, company_id: str = "") -> dict[str, str]:
    token = create_access_token({"sub": user_id, "company_id": company_id})
    return {"Authorization": f"Bearer {token}"}


def _ensure_bank_schema() -> None:
    from services import bank_service

    asyncio.run(bank_service._ensure_schema())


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
            (
                company_id,
                owner_user_id,
                json.dumps(
                    {
                        "name": name,
                        "taxpayerType": "small_scale",
                        "bookStartMonth": "2026-01",
                    },
                    ensure_ascii=False,
                ),
            ),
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


def _create_posted_expense(client, headers: dict[str, str], title: str, *, date_str: str = "2026-01-15"):
    eid = f"m2-{uuid.uuid4().hex[:10]}"
    return client.post(
        "/api/record/confirm",
        json={
            "id": eid,
            "direction": "expense",
            "amount": "120.00",
            "category": "办公费",
            "title": title,
            "payer": "boss_personal",
            "occurDate": date_str,
            "sourceType": "integration_test",
            "dedupFingerprint": eid,
        },
        headers={**headers, "Idempotency-Key": f"confirm:{eid}"},
    )


def _create_draft_expense(*, company_id: str, user_id: str, title: str, date_str: str = "2026-01-15") -> str:
    async def _run() -> str:
        from db.session import session_scope
        from services.accounting_core_service import create_entry

        eid = f"m2-draft-{uuid.uuid4().hex[:10]}"
        async with session_scope() as session:
            entry = await create_entry(
                session,
                {
                    "id": eid,
                    "direction": "expense",
                    "amount": "80.00",
                    "category": "办公费",
                    "title": title,
                    "payer": "boss_personal",
                    "occurDate": date_str,
                    "sourceType": "integration_test",
                    "dedupFingerprint": eid,
                },
                company_id=company_id,
                user_id=user_id,
                request_id=f"req:{eid}",
                confirm=False,
            )
            return entry.id

    return asyncio.run(_run())


def _issue_reopen_token(*, company_id: str, user_id: str) -> str:
    async def _run() -> str:
        from db.session import session_scope
        from services.accounting_core_service import issue_step_up_token

        async with session_scope() as session:
            token = await issue_step_up_token(
                session,
                company_id=company_id,
                user_id=user_id,
                action="reopen_period",
            )
            return token["token"] if isinstance(token, dict) else token

    return asyncio.run(_run())


def test_independent_boss_closing_workflow_unaffected(client):
    _ensure_bank_schema()
    _seed_user("u-ind-boss", "13800002001", "独立自记账老板", "c-ind-1")
    _seed_company("c-ind-1", "u-ind-boss", "独立设计工作室")
    boss_h = _headers("u-ind-boss", "c-ind-1")

    # 1. close-checks 返回独立模式权限
    snap_resp = client.get("/api/periods/2026-01/close-checks", headers=boss_h)
    assert snap_resp.status_code == 200, snap_resp.text
    snap = snap_resp.json()
    assert snap["firmManaged"] is False
    assert snap["firmInfo"] is None
    assert snap["closingPermissions"]["canDirectClose"] is True
    assert snap["closingPermissions"]["canSubmitForReview"] is False
    assert snap["closingPermissions"]["canReturnReview"] is False
    assert snap["closingPermissions"]["canReopen"] is True
    assert snap["closingPermissions"]["bossWriteLocked"] is False

    # 2. 独立账套调 submit-review 返回 409 FIRM_BINDING_REQUIRED
    submit_resp = client.post(
        "/api/periods/2026-01/submit-review",
        json={"note": "试试提交"},
        headers=boss_h,
    )
    assert submit_resp.status_code == 409
    assert submit_resp.json()["detail"]["code"] == "FIRM_BINDING_REQUIRED"

    # 3. 独立老板正常直接关账
    close_resp = client.post(
        "/api/periods/2026-01/close",
        json={"expectedSnapshotHash": snap["snapshotHash"]},
        headers={**boss_h, "Idempotency-Key": "ind-close-2026-01"},
    )
    assert close_resp.status_code == 200, close_resp.text
    assert close_resp.json()["periodStatus"] == "closed"


def test_firm_closing_review_submit_lock_return_close_and_reopen(client):
    _ensure_bank_schema()
    _seed_user("u-m2-admin", "13900002001", "赵主管")
    _seed_user("u-m2-acct", "13900002002", "钱会计")
    _seed_user("u-m2-boss", "13900002003", "孙老板", "c-m2-client")
    _seed_company("c-m2-client", "u-m2-boss", "孙氏电商有限公司")

    admin_h = _headers("u-m2-admin")
    boss_h = _headers("u-m2-boss", "c-m2-client")

    # 建机构 + 加会计 + 老板绑定 + 分配给钱会计
    firm_resp = client.post(
        "/api/firm",
        json={"name": "精锐财税事务所", "displayName": "赵主管"},
        headers=admin_h,
    )
    assert firm_resp.status_code == 200, firm_resp.text
    bind_code = firm_resp.json()["firm"]["bindCode"]

    add_acct = client.post(
        "/api/firm/members",
        json={"phone": "13900002002", "role": "accountant", "displayName": "钱主办"},
        headers=admin_h,
    )
    assert add_acct.status_code == 200, add_acct.text

    bind_resp = client.post(
        "/api/firm/bind",
        json={"bindCode": bind_code},
        headers=boss_h,
    )
    assert bind_resp.status_code == 200, bind_resp.text

    assign_resp = client.patch(
        "/api/firm/clients/c-m2-client/assign",
        json={"assignedAccountantId": "u-m2-acct"},
        headers=admin_h,
    )
    assert assign_resp.status_code == 200, assign_resp.text

    acct_h = _headers("u-m2-acct", "c-m2-client")
    # 主管穿透获取客户 token
    enter_resp = client.post("/api/firm/clients/c-m2-client/enter", headers=admin_h)
    assert enter_resp.status_code == 200, enter_resp.text
    admin_client_h = {"Authorization": f"Bearer {enter_resp.json()['accessToken']}"}

    # 老板先录一笔草稿凭证（用于后续验证写锁期间的改/删/过账拦截）
    draft_id = _create_draft_expense(
        company_id="c-m2-client",
        user_id="u-m2-boss",
        title="老板草稿办公费",
    )

    # 1. 老板查 close-checks：可见财税托管信息，不能直接关账/反结账，可提交审核
    boss_snap = client.get("/api/periods/2026-01/close-checks", headers=boss_h).json()
    assert boss_snap["firmManaged"] is True
    assert boss_snap["firmInfo"]["name"] == "精锐财税事务所"
    assert boss_snap["firmInfo"]["assignedAccountantName"] == "钱主办"
    assert boss_snap["firmReview"]["status"] == "none"
    assert boss_snap["closingPermissions"]["canDirectClose"] is False
    assert boss_snap["closingPermissions"]["canSubmitForReview"] is True
    assert boss_snap["closingPermissions"]["canReopen"] is False
    assert boss_snap["closingPermissions"]["bossWriteLocked"] is False

    # 2. 老板尝试直接关账 → 403 FORBIDDEN (firmManaged=True)
    boss_close = client.post(
        "/api/periods/2026-01/close",
        json={"expectedSnapshotHash": boss_snap["snapshotHash"]},
        headers={**boss_h, "Idempotency-Key": "boss-close-2026-01"},
    )
    assert boss_close.status_code == 403
    assert boss_close.json()["detail"]["context"]["firmManaged"] is True

    # 3. 老板提交会计审核
    sub_resp = client.post(
        "/api/periods/2026-01/submit-review",
        json={"note": "1月单据已录完，请钱会计复核"},
        headers=boss_h,
    )
    assert sub_resp.status_code == 200, sub_resp.text
    sub_snap = sub_resp.json()
    assert sub_snap["firmReview"]["status"] == "submitted"
    assert sub_snap["firmReview"]["reviewNote"] == "1月单据已录完，请钱会计复核"
    assert sub_snap["closingPermissions"]["bossWriteLocked"] is True
    assert sub_snap["closingPermissions"]["canSubmitForReview"] is False

    # 确认审计事件落库
    audit_sub = _query_one(
        "SELECT action FROM audit_events WHERE company_id = 'c-m2-client' AND action = 'submit_period_for_review'"
    )
    assert audit_sub is not None

    # 4. 审核中老板写锁：新建、修改、删除、过账均返回 409 PERIOD_SUBMITTED_FOR_REVIEW
    boss_create_locked = _create_posted_expense(client, boss_h, "审核中老板尝试新建")
    assert boss_create_locked.status_code == 409
    assert boss_create_locked.json()["detail"]["code"] == "PERIOD_SUBMITTED_FOR_REVIEW"

    boss_update_locked = client.patch(
        f"/api/record/entries/{draft_id}",
        json={"title": "审核中老板尝试修改"},
        headers=boss_h,
    )
    assert boss_update_locked.status_code == 409
    assert boss_update_locked.json()["detail"]["code"] == "PERIOD_SUBMITTED_FOR_REVIEW"

    boss_post_locked = client.post(f"/api/record/entries/{draft_id}/post", json={}, headers=boss_h)
    assert boss_post_locked.status_code == 409
    assert boss_post_locked.json()["detail"]["code"] == "PERIOD_SUBMITTED_FOR_REVIEW"

    boss_del_locked = client.delete(f"/api/record/entries/{draft_id}", headers=boss_h)
    assert boss_del_locked.status_code == 409
    assert boss_del_locked.json()["detail"]["code"] == "PERIOD_SUBMITTED_FOR_REVIEW"

    # 5. 审核中主办会计 & 穿透主管均可正常调账、过账
    acct_adj = _create_posted_expense(client, acct_h, "钱会计审核调账凭证")
    assert acct_adj.status_code == 200, acct_adj.text

    admin_adj = _create_posted_expense(client, admin_client_h, "赵主管穿透调账凭证")
    assert admin_adj.status_code == 200, admin_adj.text

    # 会计把老板的草稿也过账（避免关账阻断）
    acct_post_draft = client.post(f"/api/record/entries/{draft_id}/post", json={}, headers=acct_h)
    assert acct_post_draft.status_code == 200, acct_post_draft.text

    # 6. 老板尝试退回审核 → 403
    boss_ret = client.post(
        "/api/periods/2026-01/return-review",
        json={"note": "我自己退回"},
        headers=boss_h,
    )
    assert boss_ret.status_code == 403

    # 7. 会计查 close-checks 可见 canDirectClose=True, canReturnReview=True
    acct_snap = client.get("/api/periods/2026-01/close-checks", headers=acct_h).json()
    assert acct_snap["closingPermissions"]["canDirectClose"] is True
    assert acct_snap["closingPermissions"]["canReturnReview"] is True
    assert acct_snap["closingPermissions"]["bossWriteLocked"] is False

    # 8. 主办会计退回老板修改 → reviewStatus='returned'，解除老板写锁
    ret_resp = client.post(
        "/api/periods/2026-01/return-review",
        json={"note": "请补充1月18日房租发票"},
        headers=acct_h,
    )
    assert ret_resp.status_code == 200, ret_resp.text
    assert ret_resp.json()["firmReview"]["status"] == "returned"
    assert ret_resp.json()["firmReview"]["reviewNote"] == "请补充1月18日房租发票"

    # 老板写锁解除，可以正常新增并过账
    boss_after_return = _create_posted_expense(client, boss_h, "补录1月18日房租", date_str="2026-01-18")
    assert boss_after_return.status_code == 200, boss_after_return.text

    # 9. 老板重新提交审核 → 主办会计确认并关账
    resub = client.post(
        "/api/periods/2026-01/submit-review",
        json={"note": "房租已补录"},
        headers=boss_h,
    )
    assert resub.status_code == 200, resub.text
    assert resub.json()["firmReview"]["status"] == "submitted"

    acct_snap2 = client.get("/api/periods/2026-01/close-checks", headers=acct_h).json()
    acct_close = client.post(
        "/api/periods/2026-01/close",
        json={"expectedSnapshotHash": acct_snap2["snapshotHash"]},
        headers={**acct_h, "Idempotency-Key": "acct-close-2026-01"},
    )
    assert acct_close.status_code == 200, acct_close.text
    closed_data = acct_close.json()
    assert closed_data["periodStatus"] == "closed"
    assert closed_data["firmReview"]["status"] == "approved"

    # 10. 老板尝试反结账 → 403
    boss_reopen = client.post(
        "/api/periods/2026-01/reopen",
        json={"reason": "老板尝试反结账", "stepUpToken": "dummy"},
        headers=boss_h,
    )
    assert boss_reopen.status_code == 403
    assert boss_reopen.json()["detail"]["context"]["firmManaged"] is True

    # 11. 主办会计持 step-up token 反结账 → status='reopened', reviewStatus='none'
    step_up_token = _issue_reopen_token(company_id="c-m2-client", user_id="u-m2-acct")
    acct_reopen = client.post(
        "/api/periods/2026-01/reopen",
        json={"reason": "发现跨期费用需调整", "stepUpToken": step_up_token},
        headers=acct_h,
    )
    assert acct_reopen.status_code == 200, acct_reopen.text
    assert acct_reopen.json()["status"] == "reopened"

    after_reopen_snap = client.get("/api/periods/2026-01/close-checks", headers=boss_h).json()
    assert after_reopen_snap["firmReview"]["status"] == "none"
    assert after_reopen_snap["closingPermissions"]["canSubmitForReview"] is True
    assert after_reopen_snap["closingPermissions"]["bossWriteLocked"] is False
