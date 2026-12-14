# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""Shared test fixtures and FastAPI TestClient."""
import os
import sqlite3
import sys
from decimal import Decimal
from pathlib import Path

TEST_CORE_DB = Path(__file__).resolve().parent.parent / "data" / ".pytest_accounting.db"


def accounting_test_db_artifacts(db_path: Path) -> tuple[Path, ...]:
    """测试库主文件及 SQLite WAL 旁文件（-wal / -shm / -journal）。"""
    return tuple(
        db_path if suffix == "" else db_path.with_name(db_path.name + suffix)
        for suffix in ("", "-wal", "-shm", "-journal")
    )


def reset_test_database(db_path: Path) -> None:
    """删除测试库主文件及旁文件，保证每次 pytest 从空库开始。

    只删主库、保留陈旧 -wal 时，SQLite 打开新库可能回放旧页并报
    ``database disk image is malformed``（2026-12-09 并发 pytest 触发过）。
    """
    for artifact in accounting_test_db_artifacts(db_path):
        artifact.unlink(missing_ok=True)


reset_test_database(TEST_CORE_DB)
os.environ.setdefault("ACCOUNTING_TEST_MODE", "1")
# 测试用 test-token 兜底身份，与本地开发行为保持一致（生产 compose 显式关闭）
os.environ.setdefault("AUTH_DEV_FALLBACK", "1")
os.environ.setdefault("DATABASE_URL", f"sqlite+aiosqlite:///{TEST_CORE_DB.as_posix()}")
# 企业微信推送在测试进程强制静默（硬置空而非 setdefault）：config 的 load_dotenv
# 不覆盖已有环境变量，即使本地 backend/.env 配了真实 webhook，测试也绝不外发。
# 需要测推送的用例用 monkeypatch.setattr(config, "WECOM_WEBHOOK_URL", ...) 注入。
os.environ["WECOM_WEBHOOK_URL"] = ""
# 同样硬置空短信/商业化限额开关，防止本地 backend/.env 泄漏到单测导致走真实短信或配额拦截
os.environ["ALIYUN_ACCESS_KEY_ID"] = ""
os.environ["ALIYUN_ACCESS_KEY_SECRET"] = ""
os.environ["QUOTA_ENFORCEMENT_ENABLED"] = "0"
os.environ["NOTIFICATION_POLL_SECONDS"] = "0"
os.environ["SMTP_HOST"] = ""
sqlite3.register_adapter(Decimal, lambda value: format(value, "f"))

# Ensure backend/ is on sys.path so imports like `from main import app` work
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def _isolated_archive_dir(monkeypatch, tmp_path):
    """归档产物一律写进临时目录（D-013 防再犯）。

    此前测试触发 build_archive 时直接往真实 backend/data/archives 写文件，
    本地已累积数百个测试产物。服务在调用时才解析模块常量 ARCHIVE_DIR，
    monkeypatch 模块属性即可让所有测试路径生效。
    """
    from services import backup_archive_service

    target = tmp_path / "archives"
    target.mkdir()
    monkeypatch.setattr(backup_archive_service, "ARCHIVE_DIR", target)


@pytest.fixture(autouse=True)
def _isolated_attachments_dir(monkeypatch, tmp_path):
    """发票原件附件一律写进临时目录（同 D-013 防再犯）。

    attachment_storage_service 在调用时才解析模块常量 ATTACHMENTS_DIR，
    monkeypatch 后上传/下载/作废测试均落在 tmp_path。
    """
    from services import attachment_storage_service

    target = tmp_path / "attachments"
    target.mkdir()
    monkeypatch.setattr(attachment_storage_service, "ATTACHMENTS_DIR", target)


@pytest.fixture
def client():
    """FastAPI TestClient isolated from pytest-asyncio event loops."""
    from main import app
    with TestClient(app) as c:
        yield c


@pytest.fixture
def auth_headers():
    """Headers with a test-token that bypasses JWT verification."""
    return {"Authorization": "Bearer test-token-unit-test"}


@pytest.fixture
def sample_entries():
    """A minimal set of bookkeeping entries for report tests."""
    return [
        {
            "id": "e1",
            "direction": "income",
            "amount": 10000.0,
            "category": "主营业务收入",
            "title": "服务收入",
            "date": "2026-06-01",
            "occurDate": "2026-06-01",
            "company_id": "c1",
            "payer": "company_account",
            "vatAmount": 0.0,
            "billingStatus": "has_invoice",
        },
        {
            "id": "e2",
            "direction": "expense",
            "amount": 3000.0,
            "category": "办公费",
            "title": "办公用品采购",
            "date": "2026-06-05",
            "occurDate": "2026-06-05",
            "company_id": "c1",
            "payer": "company_account",
            "vatAmount": 0.0,
            "billingStatus": "has_invoice",
            "taxDeductible": True,
        },
        {
            "id": "e3",
            "direction": "expense",
            "amount": 500.0,
            "category": "业务招待费",
            "title": "客户餐饮",
            "date": "2026-06-10",
            "occurDate": "2026-06-10",
            "company_id": "c1",
            "payer": "company_account",
            "taxDeductible": True,
        },
    ]
