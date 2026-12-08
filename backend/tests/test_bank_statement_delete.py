# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""银行流水删除保护与外键安全清理回归测试。"""
from __future__ import annotations

import sqlite3
import uuid
from datetime import date
from pathlib import Path

from sqlalchemy import event, select, text

from db.base import Base
from db.models import (
    AccountingPeriod,
    JournalEntry,
    ReconciliationLink,
    SourceTransaction,
)
from db.session import dispose_engine, get_engine, session_scope
from services import bank_service
from services.accounting_core_service import ensure_tenant


def _test_db() -> Path:
    return Path(__file__).resolve().parent.parent / "data" / ".pytest_accounting.db"


def _auth_headers(company_id: str, user_id: str | None = None) -> dict[str, str]:
    from services.token_service import create_access_token

    resolved_user = user_id or f"u-{company_id}"
    token = create_access_token({"sub": resolved_user, "company_id": company_id})
    return {"Authorization": f"Bearer {token}"}


def _import_single_statement(
    client,
    headers: dict[str, str],
    *,
    tx_date: str = "2036-04-10",
    description: str = "测试删除流水",
    amount: float = -500.0,
    balance: str = "9500.00",
    statement_id: str | None = None,
) -> str:
    batch_id = statement_id or f"batch-{uuid.uuid4().hex[:8]}"
    resp = client.post(
        "/api/bank/import-json",
        json={
            "statement_id": batch_id,
            "rows": [
                {
                    "transaction_date": tx_date,
                    "description": description,
                    "amount": amount,
                    "balance": balance,
                }
            ],
        },
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["imported"] == 1
    items = client.get(
        f"/api/bank/statements?statement_id={batch_id}",
        headers=headers,
    ).json()["items"]
    assert len(items) == 1
    return str(items[0]["id"])


def _confirm_bank_entry(
    client,
    headers: dict[str, str],
    *,
    entry_id: str,
    tx_date: str = "2036-04-10",
    amount: str = "500.00",
    title: str = "办公采购",
) -> str:
    resp = client.post(
        "/api/record/confirm",
        json={
            "id": entry_id,
            "direction": "expense",
            "amount": amount,
            "category": "办公费",
            "title": title,
            "occurDate": tx_date,
            "payer": "company_account",
            "sourceType": "bank_delete_test",
            "dedupFingerprint": entry_id,
        },
        headers={**headers, "Idempotency-Key": f"confirm:{entry_id}"},
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["id"])


class TestBankStatementDeleteProtection:
    def test_delete_matched_bank_statement_returns_structured_409(self, client):
        cid = f"c-del-matched-{uuid.uuid4().hex[:6]}"
        headers = _auth_headers(cid)
        stmt_id = _import_single_statement(client, headers, tx_date="2036-04-10", description="已匹配流水")
        entry_id = _confirm_bank_entry(client, headers, entry_id=f"je-matched-{uuid.uuid4().hex[:6]}")

        matched = client.post(
            "/api/bank/confirm-suggestion",
            json={
                "statement_id": stmt_id,
                "type": "match",
                "matched_entry_id": entry_id,
            },
            headers=headers,
        )
        assert matched.status_code == 200, matched.text

        resp = client.delete(f"/api/bank/statements/{stmt_id}", headers=headers)
        assert resp.status_code == 409, resp.text
        detail = resp.json()["detail"]
        assert detail["code"] == "BANK_STATEMENT_MATCHED"
        assert "取消匹配" in detail["message"]
        assert detail["context"]["entryId"] == entry_id
        assert detail["context"]["count"] == 1

        remaining = client.get("/api/bank/statements", headers=headers).json()["items"]
        assert [row["id"] for row in remaining] == [stmt_id]

    def test_delete_unmatched_bank_statement_with_void_reconciliation_link_succeeds(self, client):
        cid = f"c-del-void-link-{uuid.uuid4().hex[:6]}"
        headers = _auth_headers(cid)
        stmt_id = _import_single_statement(client, headers, tx_date="2036-04-11", description="取消匹配后再删")
        entry_id = _confirm_bank_entry(client, headers, entry_id=f"je-voidlink-{uuid.uuid4().hex[:6]}")

        matched = client.post(
            "/api/bank/confirm-suggestion",
            json={"statement_id": stmt_id, "type": "match", "matched_entry_id": entry_id},
            headers=headers,
        )
        assert matched.status_code == 200, matched.text

        # 取消匹配会留下 reconciliation_links.status = 'void'
        unmatched = client.post(
            "/api/bank/confirm-suggestion",
            json={
                "statement_id": stmt_id,
                "type": "match",
                "matched_entry_id": "",
                "matched_entry_ids": [],
            },
            headers=headers,
        )
        assert unmatched.status_code == 200, unmatched.text

        att_id = f"att-{uuid.uuid4().hex[:8]}"
        conn = sqlite3.connect(_test_db())
        try:
            conn.execute(
                "INSERT INTO attachments (id, company_id, bank_statement_id, document_type, "
                "file_name, file_ext, size_bytes, content_sha256, stored_name, status, created_by) "
                "VALUES (?, ?, ?, 'bank_receipt', 'receipt.pdf', 'pdf', 128, ?, ?, 'active', 'u-bank-del')",
                (att_id, cid, stmt_id, uuid.uuid4().hex * 2, f"{att_id}.pdf"),
            )
            conn.commit()
        finally:
            conn.close()

        deleted = client.delete(f"/api/bank/statements/{stmt_id}", headers=headers)
        assert deleted.status_code == 200, deleted.text

        conn = sqlite3.connect(_test_db())
        try:
            stmt_count = conn.execute(
                "SELECT COUNT(*) FROM bank_statements WHERE company_id = ? AND id = ?",
                (cid, stmt_id),
            ).fetchone()[0]
            assert stmt_count == 0

            src_count = conn.execute(
                "SELECT COUNT(*) FROM source_transactions WHERE company_id = ? AND external_key = ?",
                (cid, stmt_id),
            ).fetchone()[0]
            assert src_count == 0

            link_count = conn.execute(
                "SELECT COUNT(*) FROM reconciliation_links WHERE company_id = ?",
                (cid,),
            ).fetchone()[0]
            assert link_count == 0

            att_stmt_id = conn.execute(
                "SELECT bank_statement_id FROM attachments WHERE id = ?",
                (att_id,),
            ).fetchone()[0]
            assert att_stmt_id is None
        finally:
            conn.close()

    def test_delete_bank_statement_in_closed_period_returns_409(self, client):
        cid = f"c-del-closed-{uuid.uuid4().hex[:6]}"
        headers = _auth_headers(cid)
        stmt_id = _import_single_statement(client, headers, tx_date="2036-03-15", description="已关账月份流水")

        conn = sqlite3.connect(_test_db())
        try:
            conn.execute(
                "INSERT INTO accounting_periods (id, company_id, period_start, status, version) "
                "VALUES (?, ?, '2036-03-01', 'closed', 1)",
                (f"ap-{uuid.uuid4().hex[:8]}", cid),
            )
            conn.commit()
        finally:
            conn.close()

        resp = client.delete(f"/api/bank/statements/{stmt_id}", headers=headers)
        assert resp.status_code == 409, resp.text
        detail = resp.json()["detail"]
        assert detail["code"] == "BANK_STATEMENT_PERIOD_CLOSED"
        assert detail["context"]["period"] == "2036-03"
        assert "月末结账" in detail["message"]

        remaining = client.get("/api/bank/statements", headers=headers).json()["items"]
        assert [row["id"] for row in remaining] == [stmt_id]

    def test_delete_bank_statement_with_active_journal_source_returns_409(self, client):
        cid = f"c-del-je-{uuid.uuid4().hex[:6]}"
        headers = _auth_headers(cid)
        stmt_id = _import_single_statement(client, headers, tx_date="2036-04-12", description="直接生凭证流水")
        je_id = f"je-direct-{uuid.uuid4().hex[:6]}"

        conn = sqlite3.connect(_test_db())
        try:
            src_id = conn.execute(
                "SELECT id FROM source_transactions WHERE company_id = ? AND external_key = ?",
                (cid, stmt_id),
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO journal_entries (id, company_id, source_transaction_id, voucher_no, "
                "occurred_on, period_start, summary, status, entry_type, currency, created_by, "
                "rule_version, metadata, version) "
                "VALUES (?, ?, ?, '记-0099', '2036-04-12', '2036-04-01', '直接由流水生成', "
                "'posted', 'standard', 'CNY', 'u-bank-del', 'account-mapping-v2', '{}', 1)",
                (je_id, cid, src_id),
            )
            conn.commit()
        finally:
            conn.close()

        resp = client.delete(f"/api/bank/statements/{stmt_id}", headers=headers)
        assert resp.status_code == 409, resp.text
        detail = resp.json()["detail"]
        assert detail["code"] == "BANK_STATEMENT_HAS_VOUCHER"
        assert detail["context"]["entryId"] == je_id
        assert detail["context"]["voucherNo"] == "记-0099"

    def test_delete_bank_statement_with_reversed_journal_source_voids_source_and_succeeds(self, client):
        cid = f"c-del-rev-je-{uuid.uuid4().hex[:6]}"
        headers = _auth_headers(cid)
        stmt_id = _import_single_statement(client, headers, tx_date="2036-04-13", description="原凭证已冲销流水")
        je_id = f"je-rev-{uuid.uuid4().hex[:6]}"

        conn = sqlite3.connect(_test_db())
        try:
            src_id = conn.execute(
                "SELECT id FROM source_transactions WHERE company_id = ? AND external_key = ?",
                (cid, stmt_id),
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO journal_entries (id, company_id, source_transaction_id, voucher_no, "
                "occurred_on, period_start, summary, status, entry_type, currency, created_by, "
                "rule_version, metadata, version) "
                "VALUES (?, ?, ?, '记-0100', '2036-04-13', '2036-04-01', '已冲销的流水凭证', "
                "'reversed', 'standard', 'CNY', 'u-bank-del', 'account-mapping-v2', '{}', 1)",
                (je_id, cid, src_id),
            )
            conn.commit()
        finally:
            conn.close()

        resp = client.delete(f"/api/bank/statements/{stmt_id}", headers=headers)
        assert resp.status_code == 200, resp.text

        conn = sqlite3.connect(_test_db())
        try:
            stmt_count = conn.execute(
                "SELECT COUNT(*) FROM bank_statements WHERE company_id = ? AND id = ?",
                (cid, stmt_id),
            ).fetchone()[0]
            assert stmt_count == 0

            src_status = conn.execute(
                "SELECT status FROM source_transactions WHERE id = ?",
                (src_id,),
            ).fetchone()[0]
            assert src_status == "void"
        finally:
            conn.close()


async def test_delete_statements_foreign_keys_enforced(tmp_path, monkeypatch):
    """在强制开启外键约束的引擎上验证删流水（含 void 对账链 & reversed 凭证引用）不触发外键冲突。"""
    db_file = tmp_path / "fk_delete.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file.as_posix()}")
    monkeypatch.setattr(bank_service, "_schema_ready", False)
    await dispose_engine()

    engine = get_engine()

    def _enable_fk(dbapi_conn, _connection_record) -> None:
        cursor = dbapi_conn.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys = ON")
        finally:
            cursor.close()

    event.listen(engine.sync_engine, "connect", _enable_fk)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await bank_service.ensure_bank_schema()

        cid = "c-fk-enforced"
        uid = "u-fk-enforced"
        async with session_scope() as session:
            await ensure_tenant(session, cid, uid)

        # 场景 A：含 void 状态的 ReconciliationLink
        stmt_void = "bs-fk-void"
        src_void = "src-fk-void"
        je_old = "je-fk-old"
        # 场景 B：含 reversed 凭证的 source_transaction_id 外键引用
        stmt_rev = "bs-fk-rev"
        src_rev = "src-fk-rev"
        je_rev = "je-fk-rev"

        async with session_scope() as session:
            await session.execute(
                text(
                    "INSERT INTO bank_statements (id, company_id, transaction_date, description, amount, "
                    "balance, statement_id, description_normalized, created_at) "
                    "VALUES (:id1, :cid, '2036-05-01', 'FK void link', -100, 900, 'b1', 1, '2036-05-01T00:00:00'), "
                    "(:id2, :cid, '2036-05-02', 'FK reversed je', -200, 700, 'b1', 1, '2036-05-02T00:00:00')"
                ),
                {"id1": stmt_void, "id2": stmt_rev, "cid": cid},
            )
            session.add_all([
                SourceTransaction(
                    id=src_void,
                    company_id=cid,
                    source_type="bank",
                    external_key=stmt_void,
                    occurred_on=date(2036, 5, 1),
                    description="FK void link",
                    amount=100,
                    currency="CNY",
                    status="candidate",
                    created_by=uid,
                ),
                SourceTransaction(
                    id=src_rev,
                    company_id=cid,
                    source_type="bank",
                    external_key=stmt_rev,
                    occurred_on=date(2036, 5, 2),
                    description="FK reversed je",
                    amount=200,
                    currency="CNY",
                    status="confirmed",
                    created_by=uid,
                ),
            ])
            await session.flush()
            session.add_all([
                JournalEntry(
                    id=je_old,
                    company_id=cid,
                    occurred_on=date(2036, 5, 1),
                    period_start=date(2036, 5, 1),
                    summary="已取消匹配的凭证",
                    status="posted",
                    entry_type="standard",
                    currency="CNY",
                    created_by=uid,
                ),
                JournalEntry(
                    id=je_rev,
                    company_id=cid,
                    source_transaction_id=src_rev,
                    occurred_on=date(2036, 5, 2),
                    period_start=date(2036, 5, 1),
                    summary="已冲销的流水凭证",
                    status="reversed",
                    entry_type="standard",
                    currency="CNY",
                    created_by=uid,
                ),
            ])
            await session.flush()
            session.add(
                ReconciliationLink(
                    company_id=cid,
                    source_transaction_id=src_void,
                    journal_entry_id=je_old,
                    reconciliation_type="bank_statement",
                    amount=100,
                    status="void",
                    created_by=uid,
                )
            )

        deleted = await bank_service.delete_statements(cid, [stmt_void, stmt_rev], user_id=uid)
        assert deleted == 2

        async with session_scope() as session:
            links = (
                await session.execute(
                    select(ReconciliationLink).where(ReconciliationLink.company_id == cid)
                )
            ).scalars().all()
            assert links == []
            assert await session.get(SourceTransaction, src_void) is None
            rev_src = await session.get(SourceTransaction, src_rev)
            assert rev_src is not None
            assert rev_src.status == "void"
    finally:
        event.remove(engine.sync_engine, "connect", _enable_fk)
        await dispose_engine()
