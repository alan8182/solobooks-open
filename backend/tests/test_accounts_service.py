# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

from pathlib import Path
from uuid import uuid4

from deps.auth import AuthContext, require_auth
from main import app
from services.accounts_service import _build_seed_rows


def test_chart_account_seed_uses_database_booleans():
    rows = _build_seed_rows("company-test", "2026-07-11T00:00:00+00:00")

    assert rows
    for row in rows:
        assert type(row[8]) is bool
        assert type(row[9]) is bool
        assert type(row[10]) is bool


def _override_company(company_id: str):
    app.dependency_overrides[require_auth] = lambda: AuthContext(
        user_id=f"owner-{company_id}",
        company_id=company_id,
    )


def test_create_sub_account_accepts_seven_digit_under_seven_digit_parent(client, auth_headers):
    company_id = f"sub-acct-7-{uuid4().hex}"
    _override_company(company_id)
    try:
        res = client.post(
            "/api/ledger/accounts",
            json={
                "code": "5601017",
                "name": "销售费用-展台搭建",
                "parent_code": "5601",
                "level": 2,
                "category": "损益-费用类",
                "type": "费用",
            },
            headers=auth_headers,
        )
        assert res.status_code == 200, res.text
        assert res.json()["code"] == "5601017"

        tree_res = client.get("/api/ledger/accounts/tree", headers=auth_headers)
        assert tree_res.status_code == 200, tree_res.text
        expense_group = next(node for node in tree_res.json() if node["code"] == "损益-费用类")
        sales_parent = next(node for node in expense_group["children"] if node["code"] == "5601")
        assert any(child["code"] == "5601017" for child in sales_parent["children"])
    finally:
        app.dependency_overrides.pop(require_auth, None)


def test_create_sub_account_rejects_mismatched_width_and_prefix_collision(client, auth_headers):
    company_id = f"sub-acct-mismatch-{uuid4().hex}"
    _override_company(company_id)
    try:
        res = client.post(
            "/api/ledger/accounts",
            json={
                "code": "560101",
                "name": "非法6位",
                "parent_code": "5601",
                "level": 2,
                "category": "损益-费用类",
                "type": "费用",
            },
            headers=auth_headers,
        )
        assert res.status_code == 400, res.text
        assert "7 位数字" in res.json()["detail"]
    finally:
        app.dependency_overrides.pop(require_auth, None)


def test_create_sub_account_respects_six_digit_parent(client, auth_headers):
    company_id = f"sub-acct-6-{uuid4().hex}"
    _override_company(company_id)
    try:
        ok_res = client.post(
            "/api/ledger/accounts",
            json={
                "code": "122104",
                "name": "其他应收款-押金",
                "parent_code": "1221",
                "level": 2,
                "category": "资产类",
                "type": "流动资产",
            },
            headers=auth_headers,
        )
        assert ok_res.status_code == 200, ok_res.text

        bad_res = client.post(
            "/api/ledger/accounts",
            json={
                "code": "1221004",
                "name": "非法7位",
                "parent_code": "1221",
                "level": 2,
                "category": "资产类",
                "type": "流动资产",
            },
            headers=auth_headers,
        )
        assert bad_res.status_code == 400, bad_res.text
        assert "6 位数字" in bad_res.json()["detail"]
    finally:
        app.dependency_overrides.pop(require_auth, None)


def test_create_sub_account_allows_six_or_seven_digit_for_childless_parent(client, auth_headers):
    company_id = f"sub-acct-empty-{uuid4().hex}"
    _override_company(company_id)
    try:
        res7 = client.post(
            "/api/ledger/accounts",
            json={
                "code": "1002001",
                "name": "银行存款-招商银行",
                "parent_code": "1002",
                "level": 2,
                "category": "资产类",
                "type": "流动资产",
            },
            headers=auth_headers,
        )
        assert res7.status_code == 200, res7.text

        res6 = client.post(
            "/api/ledger/accounts",
            json={
                "code": "100101",
                "name": "库存现金-备用金",
                "parent_code": "1001",
                "level": 2,
                "category": "资产类",
                "type": "流动资产",
            },
            headers=auth_headers,
        )
        assert res6.status_code == 200, res6.text
    finally:
        app.dependency_overrides.pop(require_auth, None)


def test_accounts_service_uses_boolean_true_for_is_active():
    source = (
        Path(__file__).resolve().parents[1] / "services" / "accounts_service.py"
    ).read_text(encoding="utf-8")
    assert "is_active = 1" not in source
