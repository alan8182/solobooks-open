# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""测试库清理回归：主库与 SQLite 旁文件必须一并删除。

根因：conftest 过去只 unlink 主库 `.db`，残留的 `-wal` 会被下一次运行的新库
回放，触发 `database disk image is malformed`（2026-12-09 并发 pytest 时发生）。
"""
from __future__ import annotations

from pathlib import Path

from tests.conftest import accounting_test_db_artifacts, reset_test_database


def test_reset_test_database_removes_wal_shm_and_journal_artifacts(tmp_path: Path) -> None:
    db_path = tmp_path / ".pytest_accounting.db"
    for artifact in accounting_test_db_artifacts(db_path):
        artifact.write_bytes(b"stale")

    reset_test_database(db_path)

    leftovers = [str(p) for p in accounting_test_db_artifacts(db_path) if p.exists()]
    assert leftovers == [], f"测试库旁文件未清理：{leftovers}"


def test_reset_test_database_is_idempotent_when_artifacts_missing(tmp_path: Path) -> None:
    reset_test_database(tmp_path / "missing.db")
