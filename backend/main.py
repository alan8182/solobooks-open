"""SoloBooks FastAPI 入口。"""
import logging
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from config import CORS_ORIGINS

# 无这句时 Python 根日志级别默认 WARNING，各 service 的 logger.info（如邮件收取的
# 「轮询启动」/收取摘要）在生产全被吞掉，运维排查失去唯一线索（2026-11-06）
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Validate the production database; only tests may create SQLite tables."""
    from sqlalchemy import text
    from db.base import Base
    import db.models  # noqa: F401
    from db.session import database_url, dispose_engine, get_engine

    url = database_url()
    test_mode = os.getenv("ACCOUNTING_TEST_MODE") == "1"
    if not test_mode and not url.startswith("postgresql+"):
        raise RuntimeError("正式运行时 DATABASE_URL 必须使用 PostgreSQL")
    async with get_engine().begin() as connection:
        if test_mode:
            await connection.run_sync(Base.metadata.create_all)
        else:
            await connection.execute(text("SELECT 1"))
    # MCP 子应用（/mcp）的 session manager 生命周期必须显式接管：
    # FastAPI 不会自动运行挂载子应用的 lifespan；lifespan(app) 返回异步上下文
    from agent.mcp_server import mcp_app

    # 邮件单据收取轮询：配置齐全才启动（services/mail_fetcher.start_polling）
    from services.mail_fetcher import start_polling
    from services.notification_service import start_polling as start_notification_polling

    mail_task = start_polling()
    notification_task = start_notification_polling()

    async with mcp_app.lifespan(_app):
        yield

    for bg_task in (mail_task, notification_task):
        if bg_task is not None:
            bg_task.cancel()
            try:
                await bg_task
            except Exception:
                pass
    await dispose_engine()


app = FastAPI(title="梭罗记账 API", version="3.0.0", lifespan=lifespan)


from core.errors import AccountingError
from core.money import MoneyError


@app.exception_handler(AccountingError)
async def accounting_error_handler(_request: Request, exc: AccountingError):
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail()})


@app.exception_handler(MoneyError)
async def money_error_handler(_request: Request, exc: MoneyError):
    err = AccountingError("INVALID_MONEY", str(exc) or "金额格式无效，请检查后重试", 422)
    return JSONResponse(status_code=422, content={"detail": err.detail()})

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS.split(","),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

from routers.record import router as record_router
from routers.copilot import router as copilot_router
from routers.copilot_attachments import router as copilot_attachments_router
from routers.ledger import router as ledger_router
from routers.report import router as report_router
from routers.voucher import router as voucher_router
from routers.auth import router as auth_router
from routers.members import router as members_router
from routers.asset import router as asset_router
from routers.intangible import router as intangible_router
from routers.todo import router as todo_router
from routers.category import router as category_router
from routers.opening import router as opening_router
from routers.aging import router as aging_router
from routers.bank import router as bank_router
from routers.search import router as search_router
from routers.invoice import router as invoice_router
from routers.invoices import router as invoices_router
from routers.invoice_attachments import router as invoice_attachments_router
from routers.receipt_import import router as receipt_import_router
from routers.invoice_prior_payment import router as invoice_prior_payment_router
from routers.voucher_book import router as voucher_book_router
from routers.voucher_attachments import router as voucher_attachments_router
from routers.auxiliary import router as auxiliary_router
from routers.shareholders import router as shareholders_router
from routers.legacy_import import router as legacy_import_router
from routers.backup import router as backup_router
from routers.audit import router as audit_router
from routers.private_expense import router as private_expense_router
from routers.salary import router as salary_router
from routers.annual_bonus import router as annual_bonus_router
from routers.tax_report import router as tax_report_router
from routers.wechat_bill import router as wechat_bill_router
from routers.platform_bill import router as platform_bill_router
from routers.receivable_invoice import router as receivable_invoice_router
from routers.purchase_invoice import router as purchase_invoice_router
from routers.accounting import router as accounting_router
from routers.rd import router as rd_router
from routers.aggregation import router as aggregation_router
from routers.agent import router as agent_router
from routers.tax_filing import router as tax_filing_router
from routers.tax_registration import router as tax_registration_router
from routers.mcp_tokens import router as mcp_tokens_router
from routers.usage import router as usage_router
from routers.setup import router as setup_router
from routers.industry_templates import router as industry_templates_router
from routers.audit_share import owner_router as audit_share_owner_router
from routers.audit_share import public_router as audit_share_public_router
from routers.health_scan import router as health_scan_router
from routers.mailbox import router as mailbox_router
from routers.notifications import router as notifications_router
from routers.billing import owner_router as billing_owner_router
from routers.billing import public_router as billing_public_router
from routers.billing import public_wechat_router as billing_wechat_public_router
from routers.firm import router as firm_router

app.include_router(record_router)
app.include_router(copilot_router)
app.include_router(copilot_attachments_router)
app.include_router(ledger_router)
app.include_router(report_router)
app.include_router(voucher_router)
app.include_router(auth_router)
app.include_router(members_router)
app.include_router(asset_router)
app.include_router(intangible_router)
app.include_router(todo_router)
app.include_router(category_router)
app.include_router(opening_router)
app.include_router(aging_router)
app.include_router(bank_router)
app.include_router(search_router)
app.include_router(invoice_router)
app.include_router(invoices_router)
app.include_router(invoice_attachments_router)
app.include_router(receipt_import_router)
app.include_router(invoice_prior_payment_router)
app.include_router(voucher_book_router)
app.include_router(voucher_attachments_router)
app.include_router(auxiliary_router)
app.include_router(shareholders_router)
app.include_router(legacy_import_router)
app.include_router(backup_router)
app.include_router(audit_router)
app.include_router(private_expense_router)
app.include_router(salary_router)
app.include_router(annual_bonus_router)
app.include_router(tax_report_router)
app.include_router(wechat_bill_router)
app.include_router(platform_bill_router)
app.include_router(receivable_invoice_router)
app.include_router(purchase_invoice_router)
app.include_router(accounting_router)
app.include_router(rd_router)
app.include_router(aggregation_router)
app.include_router(agent_router)
app.include_router(tax_filing_router)
app.include_router(tax_registration_router)
app.include_router(mcp_tokens_router)
app.include_router(usage_router)
# 上手引导：必须注册在 app.mount("/", mcp_asgi_app) 之前，否则会被 MCP 兜底吞掉
app.include_router(setup_router)
app.include_router(industry_templates_router)
app.include_router(audit_share_owner_router)
app.include_router(audit_share_public_router)
app.include_router(health_scan_router)
app.include_router(mailbox_router)
app.include_router(notifications_router)
# 平台自营收款：公开回调路由（/api/billing/alipay/* 与 /api/billing/wechat/*）
# 也必须注册在 MCP 兜底 mount 之前
app.include_router(billing_owner_router)
app.include_router(billing_public_router)
app.include_router(billing_wechat_public_router)
app.include_router(firm_router)


@app.middleware("http")
async def add_engine_fingerprint_header(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Powered-By-Engine"] = "SoloBooks-Core/jzxc-2026"
    return response


@app.get("/api/health")
async def health():
    from sqlalchemy import text
    from db.session import get_engine

    async with get_engine().connect() as connection:
        await connection.execute(text("SELECT 1"))
    return {
        "status": "ok",
        "service": "SoloBooks",
        "engine": "SoloBooks-Core (芥子星辰)",
        "fingerprint": "736f6c6f626f6f6b732d6a7a7863-2026-core",
        "database": "test" if os.getenv("ACCOUNTING_TEST_MODE") == "1" else "postgresql",
    }


# MCP（Model Context Protocol）端点：PAT 鉴权由 agent/mcp_server.PatAuthMiddleware
# 独立完成，不走 AUTH_DEV_FALLBACK 开发兜底。挂载在根路径，且必须位于全部业务
# 路由（含 /api/health）之后——未命中 /api/* 的请求才落到 MCP 应用（内部路径 /mcp）
from agent.mcp_server import app as mcp_asgi_app  # noqa: E402

app.mount("/", mcp_asgi_app)
