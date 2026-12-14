# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""只读：冷启动试点「产品可用性」漏斗报告。

按户回放真实业务数据，回答「他们走到哪一步、卡在哪」：

1. 注册 / 最近登录（auth_users.created_at、last_login_at）
2. 建账套（auth_companies.created_at）
3. 上手就绪度（复用 setup_readiness_service，与用户界面同一份真值）
4. 首次导入（银行流水 / 微信账单 / 发票，取最早一条）
5. 首张凭证过账（journal_entries.posted_at，排除期初/结转）
6. 首次月结（accounting_periods.closed_at）
7. 月结阻断明细（period_close_runs.checks 里 status=blocking 的检查项）

**只读**：不写任何业务表，不触发 ensure_tenant，不做修复。
**无第三方埋点**：产品没有页面级事件流，本报告只用业务表 + 审计/用量表推导。

用法::

    cd backend && venv/bin/python scripts/pilot_funnel_report.py
    cd backend && venv/bin/python scripts/pilot_funnel_report.py --since 2026-11-01
    cd backend && venv/bin/python scripts/pilot_funnel_report.py --format csv
    cd backend && venv/bin/python scripts/pilot_funnel_report.py \\
        --attribution tmp/pilot_channels.csv      # 表头：phone,channel,cohort,batch

注意：报告含手机号与真实经营数据。只输出到本机终端或 tmp/（已被 .gitignore
忽略），不要提交、不要转发到外部群。
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import io
import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from statistics import median
from typing import Any

_SCRIPT_PATH = Path(__file__)
BACKEND_DIR = (
    Path.cwd()
    if _SCRIPT_PATH.name == "<stdin>"
    else _SCRIPT_PATH.resolve().parent.parent
)
sys.path.insert(0, str(BACKEND_DIR))

try:
    from dotenv import load_dotenv

    load_dotenv(BACKEND_DIR / ".env")
except ImportError:  # python-dotenv 缺失时沿用进程环境变量
    pass

from sqlalchemy import func, or_, select  # noqa: E402

from db.models import (  # noqa: E402
    AccountingPeriod,
    AgentAction,
    AuthUser,
    Company,
    Invoice,
    JournalEntry,
    JournalLine,
    LegacyEntryProjection,
    LlmUsage,
    PeriodCloseRun,
    SourceTransaction,
)
from db.session import session_scope  # noqa: E402
from services.audit_signals_service import (  # noqa: E402
    detect_audit_signals as _detect_audit_signals_core,
)
from services.setup_readiness_service import compute_readiness  # noqa: E402

# 就绪度步骤的中文短名（长标题留给界面，报告里要能一列放下）
READINESS_SHORT = {
    "company_profile": "主体",
    "tax_registration": "税种",
    "opening_balance": "期初",
    "legacy_import": "旧账",
    "first_voucher": "首张凭证",
    "report_view": "报表",
    "chart_accounts": "科目",
}

PENDING_STATUSES = ("todo", "doing", "locked")
NON_BUSINESS_ENTRY_TYPES = ("opening", "closing")
BLOCKING = "blocking"
DASH = "—"


def _parse_dt(value: Any) -> datetime | None:
    """把 datetime 或 ISO 文本统一成带时区的 datetime。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _fmt_date(value: Any) -> str:
    parsed = _parse_dt(value)
    return parsed.date().isoformat() if parsed else DASH


def _days_between(start: Any, end: Any) -> float | None:
    start_dt, end_dt = _parse_dt(start), _parse_dt(end)
    if start_dt is None or end_dt is None:
        return None
    return max((end_dt - start_dt).total_seconds() / 86400, 0.0)


def _median_days(values: list[float | None]) -> float | None:
    clean = [value for value in values if value is not None]
    return round(median(clean), 1) if clean else None


def _norm_phone(value: Any) -> str:
    """归一化手机号，容忍 +86 / 空格 / 短横线。"""
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    if len(digits) == 13 and digits.startswith("86"):
        digits = digits[2:]
    return digits


def _mask_phone(value: Any) -> str:
    """脱敏显示手机号，保留首尾识别位。"""
    raw = str(value or "").strip()
    if not raw:
        return ""
    digits = _norm_phone(raw)
    if len(digits) == 11:
        return f"{digits[:3]}****{digits[-4:]}"
    if len(raw) <= 4:
        return "****"
    return f"{raw[:2]}****{raw[-2:]}"


def load_exclude_phones(
    inline: str | None = None,
    file_path: Path | None = None,
) -> set[str]:
    """从命令行串或本地文本文件读取需排除的内部/熟人手机号集合。"""
    phones: set[str] = set()
    if inline:
        for token in re.split(r"[\s,;，；]+", inline.strip()):
            norm = _norm_phone(token)
            if norm:
                phones.add(norm)
    if file_path and file_path.exists():
        for raw_line in file_path.read_text(encoding="utf-8-sig").splitlines():
            clean = raw_line.split("#", 1)[0].strip()
            if not clean:
                continue
            for token in re.split(r"[\s,;，；]+", clean):
                norm = _norm_phone(token)
                if norm:
                    phones.add(norm)
    return phones


def load_attribution(path: Path) -> dict[str, dict[str, str]]:
    """报名渠道表：phone,channel,cohort,batch（其余列忽略）。"""
    mapping: dict[str, dict[str, str]] = {}
    with path.open(newline="", encoding="utf-8-sig") as handle:
        for raw in csv.DictReader(handle):
            phone = _norm_phone(raw.get("phone"))
            if not phone:
                continue
            mapping[phone] = {
                "channel": (raw.get("channel") or "").strip(),
                "cohort": (raw.get("cohort") or "").strip(),
                "batch": (raw.get("batch") or "").strip(),
            }
    return mapping


def _blocked_summary(checks: Any) -> tuple[list[str], dict[str, str]]:
    """从一次关账运行的 checks 里取出阻断项名称。

    返回 (阻断项名称列表, code→name 映射)。checks 结构见
    accounting_core_service.period_close_checks：每项含 code/name/status。
    """
    names: list[str] = []
    code_names: dict[str, str] = {}
    if not isinstance(checks, list):
        return names, code_names
    for item in checks:
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or "").strip()
        name = str(item.get("name") or code or "未命名检查").strip()
        if code and name:
            code_names[code] = name
        if str(item.get("status") or "") == BLOCKING:
            names.append(name)
    return names, code_names


async def collect_report(
    session,
    *,
    since: str | None = None,
    company_id: str | None = None,
    include_demo: bool = False,
    attribution: dict[str, dict[str, str]] | None = None,
    exclude_phones: set[str] | None = None,
) -> dict[str, Any]:
    """生成漏斗报告数据（纯读，调用方负责 session 生命周期）。

    ``since`` 按 auth_companies.created_at（ISO 文本）做前缀比较，
    传 ``2026-11-01`` 即只看该日之后创建的账套。
    """
    attribution = attribution or {}
    norm_excludes = {_norm_phone(p) for p in (exclude_phones or set()) if _norm_phone(p)}

    all_users = list((await session.execute(select(AuthUser))).scalars().all())
    users: dict[str, AuthUser] = {user.user_id: user for user in all_users}

    all_companies = list(
        (await session.execute(select(Company).order_by(Company.created_at))).scalars().all()
    )
    all_non_demo_owners = {
        company.owner_user_id
        for company in all_companies
        if not (company.payload or {}).get("isDemo")
    }

    companies = all_companies
    if since:
        companies = [c for c in companies if str(c.created_at or "") >= since]
    if company_id:
        companies = [c for c in companies if c.company_id == company_id]
    if not include_demo:
        companies = [
            company
            for company in companies
            if not (company.payload or {}).get("isDemo")
        ]

    excluded_households = 0
    if norm_excludes:
        kept: list[Company] = []
        for company in companies:
            owner = users.get(company.owner_user_id)
            owner_phone = _norm_phone(owner.phone if owner else "")
            if owner_phone and owner_phone in norm_excludes:
                excluded_households += 1
                continue
            kept.append(company)
        companies = kept

    company_ids = [company.company_id for company in companies]

    first_source: dict[str, Any] = {}
    first_wechat: dict[str, Any] = {}
    first_invoice: dict[str, Any] = {}
    first_posted: dict[str, Any] = {}
    posted_counts: dict[str, int] = {}
    draft_counts: dict[str, int] = {}
    tx_counts: dict[str, int] = {}
    invoice_counts: dict[str, int] = {}
    first_closed: dict[str, Any] = {}
    closed_counts: dict[str, int] = {}
    llm_stats: dict[str, tuple[int, int]] = {}
    agent_counts: dict[str, int] = {}
    runs_by_company: dict[str, list[PeriodCloseRun]] = {}

    if company_ids:
        source_rows = (
            await session.execute(
                select(
                    SourceTransaction.company_id,
                    func.min(SourceTransaction.created_at),
                    func.count(SourceTransaction.id),
                )
                .where(SourceTransaction.company_id.in_(company_ids))
                .group_by(SourceTransaction.company_id)
            )
        ).all()
        for cid, min_at, count in source_rows:
            first_source[cid] = min_at
            tx_counts[cid] = int(count or 0)
        first_wechat = dict(
            (
                await session.execute(
                    select(
                        LegacyEntryProjection.company_id,
                        func.min(LegacyEntryProjection.created_at),
                    )
                    .where(
                        LegacyEntryProjection.company_id.in_(company_ids),
                        or_(
                            LegacyEntryProjection.payload.like(
                                '%"wechat_transaction_key"%'
                            ),
                            LegacyEntryProjection.payload.like('%"wechat_order_no"%'),
                        ),
                    )
                    .group_by(LegacyEntryProjection.company_id)
                )
            ).all()
        )
        invoice_rows = (
            await session.execute(
                select(
                    Invoice.company_id,
                    func.min(Invoice.created_at),
                    func.count(Invoice.id),
                )
                .where(Invoice.company_id.in_(company_ids))
                .group_by(Invoice.company_id)
            )
        ).all()
        for cid, min_at, count in invoice_rows:
            first_invoice[cid] = min_at
            invoice_counts[cid] = int(count or 0)
        posted_rows = (
            await session.execute(
                select(
                    JournalEntry.company_id,
                    func.min(JournalEntry.posted_at),
                    func.count(JournalEntry.id),
                )
                .where(
                    JournalEntry.company_id.in_(company_ids),
                    JournalEntry.posted_at.is_not(None),
                    JournalEntry.status.in_(("posted", "reversed")),
                    JournalEntry.entry_type.not_in(NON_BUSINESS_ENTRY_TYPES),
                )
                .group_by(JournalEntry.company_id)
            )
        ).all()
        for cid, posted_at, count in posted_rows:
            first_posted[cid] = posted_at
            posted_counts[cid] = int(count or 0)
        draft_counts = dict(
            (
                await session.execute(
                    select(JournalEntry.company_id, func.count(JournalEntry.id))
                    .where(
                        JournalEntry.company_id.in_(company_ids),
                        JournalEntry.status == "draft",
                    )
                    .group_by(JournalEntry.company_id)
                )
            ).all()
        )
        closed_rows = (
            await session.execute(
                select(
                    AccountingPeriod.company_id,
                    func.min(AccountingPeriod.closed_at),
                    func.count(AccountingPeriod.id),
                )
                .where(
                    AccountingPeriod.company_id.in_(company_ids),
                    AccountingPeriod.status == "closed",
                    AccountingPeriod.closed_at.is_not(None),
                )
                .group_by(AccountingPeriod.company_id)
            )
        ).all()
        for cid, closed_at, count in closed_rows:
            first_closed[cid] = closed_at
            closed_counts[cid] = int(count or 0)
        for cid, calls, tokens in (
            await session.execute(
                select(
                    LlmUsage.company_id,
                    func.count(LlmUsage.id),
                    func.coalesce(func.sum(LlmUsage.total_tokens), 0),
                )
                .where(LlmUsage.company_id.in_(company_ids))
                .group_by(LlmUsage.company_id)
            )
        ).all():
            llm_stats[cid] = (int(calls or 0), int(tokens or 0))
        agent_counts = dict(
            (
                await session.execute(
                    select(AgentAction.company_id, func.count(AgentAction.id))
                    .where(AgentAction.company_id.in_(company_ids))
                    .group_by(AgentAction.company_id)
                )
            ).all()
        )
        for run in (
            await session.execute(
                select(PeriodCloseRun)
                .where(PeriodCloseRun.company_id.in_(company_ids))
                .order_by(PeriodCloseRun.created_at)
            )
        ).scalars():
            runs_by_company.setdefault(run.company_id, []).append(run)

    pending_counter: Counter[str] = Counter()
    blocked_counter: Counter[str] = Counter()
    blocked_companies: dict[str, set[str]] = {}
    rows: list[dict[str, Any]] = []

    for company in companies:
        user = users.get(company.owner_user_id)
        payload = company.payload or {}
        signup_at = user.created_at if user else company.created_at
        last_login_at = user.last_login_at if user else None
        attr = attribution.get(_norm_phone(user.phone if user else ""), {})

        readiness_completed: int | None = None
        readiness_total: int | None = None
        pending_short: list[str] = []
        try:
            readiness = await compute_readiness(
                session,
                company.company_id,
                user_id=company.owner_user_id,
                view="boss",
            )
            readiness_completed = int(readiness["completed"])
            readiness_total = int(readiness["total"])
            for item in readiness["items"]:
                if item.get("informational"):
                    continue
                if item.get("status") in PENDING_STATUSES:
                    short = READINESS_SHORT.get(item["key"], item["key"])
                    pending_short.append(short)
                    pending_counter[short] += 1
        except Exception as exc:  # 单户异常不拖垮整份只读报告
            pending_short = [f"读取失败：{type(exc).__name__}"]

        import_candidates = [
            _parse_dt(first_source.get(company.company_id)),
            _parse_dt(first_wechat.get(company.company_id)),
            _parse_dt(first_invoice.get(company.company_id)),
        ]
        import_candidates = [item for item in import_candidates if item is not None]
        first_import = min(import_candidates) if import_candidates else None
        first_posted_at = _parse_dt(first_posted.get(company.company_id))
        first_closed_at = _parse_dt(first_closed.get(company.company_id))

        runs = runs_by_company.get(company.company_id, [])
        blocked_names: list[str] = []
        company_blocked = 0
        for run in runs:
            if run.status != "blocked":
                continue
            company_blocked += 1
            names, _ = _blocked_summary(run.checks)
            for name in names:
                blocked_names.append(name)
                blocked_counter[name] += 1
                blocked_companies.setdefault(name, set()).add(company.company_id)

        blocked_display = ""
        if blocked_names:
            parts = [
                f"{name}×{count}"
                for name, count in Counter(blocked_names).most_common()
            ]
            blocked_display = "、".join(parts)

        calls, tokens = llm_stats.get(company.company_id, (0, 0))
        company_name = str(
            payload.get("companyName") or payload.get("name") or ""
        ).strip()
        taxpayer_type = str(
            payload.get("taxpayerType") or payload.get("taxpayer_type") or ""
        ).strip()
        rows.append(
            {
                "company_id": company.company_id,
                "company_name": company_name,
                "taxpayer_type": taxpayer_type,
                "phone": (user.phone if user else "") or "",
                "nickname": (
                    (user.nickname if user else "") or company_name
                ),
                "channel": attr.get("channel", ""),
                "cohort": attr.get("cohort", ""),
                "batch": attr.get("batch", ""),
                "signup_at": _fmt_date(signup_at),
                "last_login_at": _fmt_date(last_login_at),
                "company_created_at": _fmt_date(company.created_at),
                "readiness": (
                    f"{readiness_completed}/{readiness_total}"
                    if readiness_total is not None
                    else DASH
                ),
                "readiness_pending": "、".join(pending_short),
                "first_import_at": _fmt_date(first_import),
                "first_posted_at": _fmt_date(first_posted_at),
                "first_closed_at": _fmt_date(first_closed_at),
                "close_attempts": len(runs),
                "close_blocked": company_blocked,
                "blocked_codes": blocked_display,
                "ai_calls": calls,
                "ai_tokens": tokens,
                "agent_actions": int(agent_counts.get(company.company_id, 0) or 0),
                "tx_count": int(tx_counts.get(company.company_id, 0) or 0),
                "invoice_count": int(invoice_counts.get(company.company_id, 0) or 0),
                "posted_entries": int(posted_counts.get(company.company_id, 0) or 0),
                "draft_entries": int(draft_counts.get(company.company_id, 0) or 0),
                "closed_periods": int(closed_counts.get(company.company_id, 0) or 0),
                # 内部计算用，不输出
                "_first_import": first_import,
                "_first_posted": first_posted_at,
                "_first_closed": first_closed_at,
                "_signup": _parse_dt(signup_at),
                "_last_login": _parse_dt(last_login_at),
            }
        )

    orphan_users: list[dict[str, str]] = []
    if not company_id:
        for user in sorted(
            all_users, key=lambda u: str(u.created_at or ""), reverse=True
        ):
            if user.user_id in all_non_demo_owners:
                continue
            if norm_excludes and _norm_phone(user.phone) in norm_excludes:
                continue
            if since and str(user.created_at or "") < since:
                continue
            orphan_users.append(
                {
                    "user_id": user.user_id,
                    "phone": user.phone or "",
                    "nickname": user.nickname or "",
                    "signup_at": _fmt_date(user.created_at),
                    "last_login_at": _fmt_date(user.last_login_at),
                }
            )

    now = datetime.now(timezone.utc)
    active_7d = sum(
        1
        for row in rows
        if row["_last_login"] is not None
        and (now - row["_last_login"]) <= timedelta(days=7)
    )
    total = len(rows)
    summary = {
        "generated_at": now.isoformat(timespec="seconds"),
        "since": since or "",
        "company_filter": company_id or "",
        "include_demo": include_demo,
        "excluded_households": excluded_households,
        "households": total,
        "imported": sum(1 for row in rows if row["_first_import"]),
        "posted": sum(1 for row in rows if row["_first_posted"]),
        "closed": sum(1 for row in rows if row["_first_closed"]),
        "active_7d": active_7d,
        "median_days": {
            "import": _median_days(
                [_days_between(row["_signup"], row["_first_import"]) for row in rows]
            ),
            "post": _median_days(
                [_days_between(row["_signup"], row["_first_posted"]) for row in rows]
            ),
            "close": _median_days(
                [_days_between(row["_signup"], row["_first_closed"]) for row in rows]
            ),
        },
        "readiness_pending_top": pending_counter.most_common(),
        "blocked_top": [
            {
                "name": name,
                "count": count,
                "companies": len(blocked_companies.get(name, set())),
            }
            for name, count in blocked_counter.most_common()
        ],
        "rows": rows,
        "orphan_users": orphan_users,
    }
    return summary


def _pct(part: int, whole: int) -> str:
    return f"{part / whole * 100:.0f}%" if whole else DASH


def _channel_display(row: dict[str, Any]) -> str:
    bits = [bit for bit in (row.get("channel"), row.get("batch")) if bit]
    return " / ".join(bits) if bits else DASH


def _md_cell(value: Any) -> str:
    text = str(value if value not in (None, "") else DASH)
    return text.replace("|", "\\|")


def render_markdown(report: dict[str, Any], *, mask_phone: bool = False) -> str:
    summary = report
    rows = summary["rows"]
    total = summary["households"]
    lines: list[str] = []
    lines.append("# 冷启动试点 · 产品可用性漏斗（只读）")
    lines.append("")
    lines.append(f"生成时间：{summary['generated_at']}")
    scope = f"公司创建于 {summary['since']} 之后" if summary["since"] else "全部账套"
    demo = "含演示账套" if summary["include_demo"] else "不含演示账套"
    excluded = int(summary.get("excluded_households") or 0)
    excl_note = f"，已排除内部/熟人测试 {excluded} 户" if excluded else ""
    lines.append(f"统计范围：{scope}，{demo}{excl_note}；共 {total} 户。")
    lines.append("")
    lines.append("> 含手机号与真实经营数据：只存本机 / `tmp/`，不要提交、不要外发。")
    lines.append("")
    lines.append("## 漏斗总览")
    lines.append("")
    lines.append("| 环节 | 户数 | 占建账套 |")
    lines.append("| --- | ---: | ---: |")
    lines.append(f"| 建账套 | {total} | {_pct(total, total)} |")
    lines.append(
        f"| 有导入（银行/微信/发票任一） | {summary['imported']} | "
        f"{_pct(summary['imported'], total)} |"
    )
    lines.append(
        f"| 有凭证过账 | {summary['posted']} | {_pct(summary['posted'], total)} |"
    )
    lines.append(
        f"| 有月结关账 | {summary['closed']} | {_pct(summary['closed'], total)} |"
    )
    lines.append(
        f"| 近 7 天有登录 | {summary['active_7d']} | "
        f"{_pct(summary['active_7d'], total)} |"
    )
    lines.append("")
    medians = summary["median_days"]
    lines.append("## 速度（中位，天）")
    lines.append("")
    lines.append("| 区间 | 中位天数 |")
    lines.append("| --- | ---: |")
    for label, key in (
        ("注册 → 首次导入", "import"),
        ("注册 → 首张凭证过账", "post"),
        ("注册 → 首次月结", "close"),
    ):
        value = medians[key]
        lines.append(f"| {label} | {value if value is not None else DASH} |")
    lines.append("")
    lines.append("## 上手未完成步骤 Top")
    lines.append("")
    if summary["readiness_pending_top"]:
        lines.append("| 步骤 | 未完成户数 |")
        lines.append("| --- | ---: |")
        for name, count in summary["readiness_pending_top"][:10]:
            lines.append(f"| {_md_cell(name)} | {count} |")
    else:
        lines.append("无（全部就绪或未采集到就绪度）。")
    lines.append("")
    lines.append("## 月结阻断 Top（period_close_runs）")
    lines.append("")
    if summary["blocked_top"]:
        lines.append("| 检查项 | 阻断次数 | 涉及户数 |")
        lines.append("| --- | ---: | ---: |")
        for item in summary["blocked_top"][:10]:
            lines.append(
                f"| {_md_cell(item['name'])} | {item['count']} | {item['companies']} |"
            )
    else:
        lines.append("无阻断记录（或尚未有人尝试月结）。")
    lines.append("")
    lines.append("## 分户明细")
    lines.append("")
    headers = [
        "手机号",
        "昵称",
        "公司名",
        "渠道/批次",
        "注册",
        "最近登录",
        "就绪度",
        "未完成",
        "流水/票",
        "过账/草稿",
        "首次导入",
        "首张过账",
        "首次月结",
        "月结阻断",
        "AI调用",
        "Token",
    ]
    lines.append("| " + " | ".join(headers) + " |")
    lines.append("|" + "|".join([" --- "] * len(headers)) + "|")
    for row in rows:
        phone_val = _mask_phone(row["phone"]) if mask_phone else row["phone"]
        lines.append(
            "| "
            + " | ".join(
                [
                    _md_cell(phone_val),
                    _md_cell(row["nickname"]),
                    _md_cell(row.get("company_name", "")),
                    _md_cell(_channel_display(row)),
                    _md_cell(row["signup_at"]),
                    _md_cell(row["last_login_at"]),
                    _md_cell(row["readiness"]),
                    _md_cell(row["readiness_pending"]),
                    _md_cell(f"{row.get('tx_count', 0)}/{row.get('invoice_count', 0)}"),
                    _md_cell(f"{row.get('posted_entries', 0)}/{row.get('draft_entries', 0)}"),
                    _md_cell(row["first_import_at"]),
                    _md_cell(row["first_posted_at"]),
                    _md_cell(row["first_closed_at"]),
                    _md_cell(
                        f"{row['close_blocked']} 次（{row['blocked_codes']}）"
                        if row["close_blocked"] and row["blocked_codes"]
                        else (f"{row['close_blocked']} 次" if row["close_blocked"] else "")
                    ),
                    _md_cell(row["ai_calls"]),
                    _md_cell(row["ai_tokens"]),
                ]
            )
            + " |"
        )
    lines.append("")
    orphan_users = summary.get("orphan_users") or []
    lines.append(f"## 已注册未建账套用户（{len(orphan_users)}）")
    lines.append("")
    if orphan_users:
        lines.append("| 注册 | 最近登录 | 手机号 | 昵称 |")
        lines.append("| --- | --- | --- | --- |")
        for u in orphan_users:
            phone_val = _mask_phone(u["phone"]) if mask_phone else u["phone"]
            lines.append(
                "| "
                + " | ".join(
                    [
                        _md_cell(u["signup_at"]),
                        _md_cell(u["last_login_at"]),
                        _md_cell(phone_val),
                        _md_cell(u["nickname"]),
                    ]
                )
                + " |"
            )
    else:
        lines.append("无。")
    lines.append("")
    return "\n".join(lines)


CSV_COLUMNS = [
    ("company_id", "company_id"),
    ("company_name", "company_name"),
    ("taxpayer_type", "taxpayer_type"),
    ("phone", "phone"),
    ("nickname", "nickname"),
    ("channel", "channel"),
    ("cohort", "cohort"),
    ("batch", "batch"),
    ("signup_at", "signup_at"),
    ("last_login_at", "last_login_at"),
    ("company_created_at", "company_created_at"),
    ("readiness", "readiness"),
    ("readiness_pending", "readiness_pending"),
    ("first_import_at", "first_import_at"),
    ("first_posted_at", "first_posted_at"),
    ("first_closed_at", "first_closed_at"),
    ("close_attempts", "close_attempts"),
    ("close_blocked", "close_blocked"),
    ("blocked_codes", "blocked_codes"),
    ("ai_calls", "ai_calls"),
    ("ai_tokens", "ai_tokens"),
    ("agent_actions", "agent_actions"),
    ("tx_count", "tx_count"),
    ("invoice_count", "invoice_count"),
    ("posted_entries", "posted_entries"),
    ("draft_entries", "draft_entries"),
    ("closed_periods", "closed_periods"),
]


def render_csv(report: dict[str, Any], *, mask_phone: bool = False) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([header for _, header in CSV_COLUMNS])
    for row in report["rows"]:
        values = []
        for key, _ in CSV_COLUMNS:
            val = row.get(key, "")
            if key == "phone" and mask_phone:
                val = _mask_phone(val)
            values.append(val)
        writer.writerow(values)
    return buffer.getvalue()


def _fmt_entry_sample(
    entry: JournalEntry,
    lines: list[JournalLine],
) -> dict[str, Any]:
    ordered = sorted(lines, key=lambda ln: ln.line_no)
    line_parts = [
        f"{'Dr' if ln.direction == 'debit' else 'Cr'} "
        f"{ln.account_code} {ln.account_name} {float(ln.amount):.2f}"
        for ln in ordered
    ]
    return {
        "entry_id": entry.id,
        "occurred_on": str(entry.occurred_on or ""),
        "entry_type": entry.entry_type,
        "status": entry.status,
        "summary": str(entry.summary or ""),
        "lines_text": "; ".join(line_parts),
    }


_LEVEL_ZH = {"high": "高", "medium": "中", "low": "低"}


def detect_audit_signals(
    *,
    taxpayer_type: str,
    entries: list[JournalEntry],
    lines_by_entry: dict[str, list[JournalLine]],
    source_transactions: list[SourceTransaction],
) -> list[dict[str, str]]:
    """委派至共享只读探针，并将风险级别映射为中文展示。"""
    raw = _detect_audit_signals_core(
        taxpayer_type=taxpayer_type,
        entries=entries,
        lines_by_entry=lines_by_entry,
        source_transactions=source_transactions,
    )
    return [
        {
            **item,
            "level": _LEVEL_ZH.get(item.get("level", ""), item.get("level", "")),
        }
        for item in raw
    ]


async def collect_inspect(session, query: str) -> list[dict[str, Any]]:
    """按 company_id 精确或公司名模糊匹配，只读输出单户深度体检结构。"""
    needle = query.strip()
    if not needle:
        return []

    companies = list(
        (await session.execute(select(Company).order_by(Company.created_at.desc()))).scalars().all()
    )
    non_demo = [c for c in companies if not (c.payload or {}).get("isDemo")]
    exact = [c for c in non_demo if c.company_id == needle]
    if exact:
        matched = exact
    else:
        lowered = needle.lower()
        matched = [
            c
            for c in non_demo
            if lowered in str((c.payload or {}).get("companyName") or (c.payload or {}).get("name") or "").lower()
        ]
    if not matched:
        return []

    owner_ids = {c.owner_user_id for c in matched}
    users = {
        u.user_id: u
        for u in (
            await session.execute(select(AuthUser).where(AuthUser.user_id.in_(owner_ids)))
        ).scalars()
    }

    results: list[dict[str, Any]] = []
    for company in matched:
        cid = company.company_id
        payload = company.payload or {}
        owner = users.get(company.owner_user_id)
        company_name = str(payload.get("companyName") or payload.get("name") or "").strip()
        taxpayer_type = str(
            payload.get("taxpayerType") or payload.get("taxpayer_type") or ""
        ).strip()

        readiness_items: list[tuple[str, str]] = []
        try:
            readiness = await compute_readiness(
                session, cid, user_id=company.owner_user_id, view="boss"
            )
            for st in readiness.get("items") or []:
                key = st.get("key") or st.get("id") or ""
                readiness_items.append(
                    (READINESS_SHORT.get(key, key), str(st.get("status") or ""))
                )
        except Exception as exc:
            readiness_items.append(("读取失败", type(exc).__name__))

        periods = list(
            (
                await session.execute(
                    select(AccountingPeriod).where(AccountingPeriod.company_id == cid)
                )
            ).scalars().all()
        )
        period_list = [
            (str(ap.period_start)[:7], ap.status)
            for ap in sorted(periods, key=lambda x: str(x.period_start))
        ]

        entries = list(
            (await session.execute(select(JournalEntry).where(JournalEntry.company_id == cid)))
            .scalars()
            .all()
        )
        entry_ids = [e.id for e in entries]
        lines_by_entry: dict[str, list[JournalLine]] = {}
        if entry_ids:
            all_lines = (
                await session.execute(
                    select(JournalLine).where(JournalLine.journal_entry_id.in_(entry_ids))
                )
            ).scalars().all()
            for ln in all_lines:
                lines_by_entry.setdefault(ln.journal_entry_id, []).append(ln)

        status_counter = Counter(
            (e.status, e.entry_type, "from_tx" if e.source_transaction_id else "no_tx")
            for e in entries
        )
        drafts = [e for e in entries if e.status == "draft"]
        draft_by_month = sorted(
            Counter(str(e.occurred_on or e.period_start or "")[:7] for e in drafts).items()
        )

        acct_pairs: Counter[tuple[str, str]] = Counter()
        unbalanced = 0
        zero_lines = 0
        for e in drafts:
            lns = lines_by_entry.get(e.id, [])
            if not lns:
                zero_lines += 1
            dr_sum = sum((ln.amount for ln in lns if ln.direction == "debit"), Decimal("0"))
            cr_sum = sum((ln.amount for ln in lns if ln.direction == "credit"), Decimal("0"))
            if abs(dr_sum - cr_sum) > Decimal("0.01"):
                unbalanced += 1
            dr_labels = sorted(
                {f"{ln.account_code} {ln.account_name}" for ln in lns if ln.direction == "debit"}
            )
            cr_labels = sorted(
                {f"{ln.account_code} {ln.account_name}" for ln in lns if ln.direction == "credit"}
            )
            acct_pairs[(" + ".join(dr_labels), " + ".join(cr_labels))] += 1

        posted = sorted(
            [e for e in entries if e.status == "posted"],
            key=lambda x: str(x.occurred_on or ""),
        )
        drafts_sorted = sorted(drafts, key=lambda x: str(x.occurred_on or ""))

        invoices = list(
            (await session.execute(select(Invoice).where(Invoice.company_id == cid))).scalars().all()
        )
        inv_breakdown = Counter(
            (
                inv.direction,
                inv.invoice_status,
                inv.verify_status,
                "has_entry" if inv.entry_id else "no_entry",
            )
            for inv in invoices
        )

        source_txs = list(
            (
                await session.execute(
                    select(SourceTransaction).where(SourceTransaction.company_id == cid)
                )
            ).scalars().all()
        )
        linked_tx_ids = {
            e.source_transaction_id for e in entries if e.source_transaction_id
        }
        tx_breakdown = Counter(
            (
                tx.source_type,
                tx.status,
                "linked" if tx.id in linked_tx_ids else "unlinked",
            )
            for tx in source_txs
        )

        signals = detect_audit_signals(
            taxpayer_type=taxpayer_type,
            entries=entries,
            lines_by_entry=lines_by_entry,
            source_transactions=source_txs,
        )

        results.append(
            {
                "company_id": cid,
                "company_name": company_name,
                "phone": (owner.phone if owner else "") or "",
                "nickname": (owner.nickname if owner else "") or "",
                "last_login_at": _fmt_date(owner.last_login_at if owner else None),
                "created_at": str(company.created_at or "")[:19],
                "taxpayer_type": taxpayer_type,
                "industry": str(payload.get("industry") or ""),
                "onboarding_type": str(payload.get("onboardingType") or ""),
                "start_date": str(payload.get("startDate") or ""),
                "vat_filing_cycle": str(payload.get("vatFilingCycle") or ""),
                "readiness": readiness_items,
                "periods": period_list,
                "entries_total": len(entries),
                "entries_by_status": status_counter.most_common(),
                "draft_count": len(drafts),
                "draft_by_month": draft_by_month,
                "draft_unbalanced": unbalanced,
                "draft_zero_lines": zero_lines,
                "draft_account_pairs": acct_pairs.most_common(20),
                "posted_count": len(posted),
                "posted_samples": [
                    _fmt_entry_sample(e, lines_by_entry.get(e.id, [])) for e in posted[:15]
                ],
                "draft_samples": [
                    _fmt_entry_sample(e, lines_by_entry.get(e.id, []))
                    for e in drafts_sorted[:15]
                ],
                "invoices_total": len(invoices),
                "invoices_breakdown": inv_breakdown.most_common(),
                "source_tx_total": len(source_txs),
                "source_tx_breakdown": tx_breakdown.most_common(),
                "signals": signals,
            }
        )
    return results


def render_inspect_markdown(
    items: list[dict[str, Any]],
    *,
    mask_phone: bool = False,
) -> str:
    if not items:
        return "# 单户深度体检（只读）\n\n未匹配到任何非演示账套。\n"

    lines: list[str] = ["# 单户深度体检报告（只读）", ""]
    for item in items:
        phone_val = _mask_phone(item["phone"]) if mask_phone else item["phone"]
        lines.append(f"## {item['company_name'] or item['company_id']}（`{item['company_id']}`）")
        lines.append("")
        lines.append(
            f"- **账号**：{phone_val or DASH} | 昵称：{item['nickname'] or DASH} | 最近登录：{item['last_login_at']}"
        )
        lines.append(
            f"- **档案**：{item['taxpayer_type'] or DASH} | 行业：{item['industry'] or DASH} | "
            f"建账模式：{item['onboarding_type'] or DASH} | startDate：{item['start_date'] or DASH} | "
            f"报税周期：{item['vat_filing_cycle'] or DASH}"
        )
        readiness_str = "、".join(f"{k}:{v}" for k, v in item["readiness"]) or DASH
        lines.append(f"- **就绪度**：{readiness_str}")
        periods_str = ", ".join(f"{p}({st})" for p, st in item["periods"]) or DASH
        lines.append(f"- **期间状态**：{periods_str}")
        lines.append("")

        lines.append("### 高级会计师风险探针")
        lines.append("")
        if item["signals"]:
            for sig in item["signals"]:
                lines.append(
                    f"- **[{sig['level']}] {sig['title']}**（`{sig['code']}`）：{sig['detail']}"
                )
        else:
            lines.append("- 暂未命中预设高危探针。")
        lines.append("")

        lines.append(
            f"### 凭证分布（共 {item['entries_total']} 张：过账 {item['posted_count']}，草稿 {item['draft_count']}，不平衡 {item['draft_unbalanced']}，空分录 {item['draft_zero_lines']}）"
        )
        lines.append("")
        for (status, etype, src), cnt in item["entries_by_status"]:
            lines.append(f"- `status={status}` / `type={etype}` / `{src}`：**{cnt}**")
        if item["draft_by_month"]:
            month_str = ", ".join(f"{m}:{cnt}" for m, cnt in item["draft_by_month"])
            lines.append(f"- 草稿按月：{month_str}")
        lines.append("")

        if item["draft_account_pairs"]:
            lines.append("#### 草稿借贷科目分布 Top")
            lines.append("")
            lines.append("| 张数 | 借方科目 | 贷方科目 |")
            lines.append("| ---: | --- | --- |")
            for (drp, crp), cnt in item["draft_account_pairs"]:
                lines.append(f"| {cnt} | {_md_cell(drp)} | {_md_cell(crp)} |")
            lines.append("")

        if item["posted_samples"]:
            lines.append(f"#### 已过账样本（前 {len(item['posted_samples'])}/{item['posted_count']}）")
            lines.append("")
            for s in item["posted_samples"]:
                lines.append(
                    f"- `[{s['occurred_on']}]` ({s['entry_type']}) {s['summary']} | {s['lines_text']}"
                )
            lines.append("")

        if item["draft_samples"]:
            lines.append(f"#### 草稿样本（前 {len(item['draft_samples'])}/{item['draft_count']}）")
            lines.append("")
            for s in item["draft_samples"]:
                lines.append(
                    f"- `[{s['occurred_on']}]` ({s['entry_type']}) {s['summary']} | {s['lines_text']}"
                )
            lines.append("")

        lines.append(
            f"### 发票与流水现状（发票 {item['invoices_total']} 张，源流水 {item['source_tx_total']} 条）"
        )
        lines.append("")
        for (direction, inv_st, verify_st, has_e), cnt in item["invoices_breakdown"]:
            lines.append(
                f"- 发票 `dir={direction}` `status={inv_st}` `verify={verify_st}` `{has_e}`：**{cnt}**"
            )
        for (src_type, tx_st, linked), cnt in item["source_tx_breakdown"]:
            lines.append(f"- 流水 `src={src_type}` `status={tx_st}` `{linked}`：**{cnt}**")
        lines.append("")
    return "\n".join(lines)


async def _run(args: argparse.Namespace) -> None:
    exclude_phones = load_exclude_phones(
        inline=args.exclude_phones,
        file_path=Path(args.exclude_phones_file) if args.exclude_phones_file else None,
    )
    if args.inspect:
        async with session_scope() as session:
            items = await collect_inspect(session, args.inspect)
        sys.stdout.write(render_inspect_markdown(items, mask_phone=args.mask_phone))
        return

    attribution = (
        load_attribution(Path(args.attribution)) if args.attribution else {}
    )
    async with session_scope() as session:
        report = await collect_report(
            session,
            since=args.since,
            company_id=args.company,
            include_demo=args.include_demo,
            attribution=attribution,
            exclude_phones=exclude_phones,
        )
    if args.format == "csv":
        sys.stdout.write(render_csv(report, mask_phone=args.mask_phone))
    else:
        sys.stdout.write(render_markdown(report, mask_phone=args.mask_phone))


def main() -> None:
    parser = argparse.ArgumentParser(
        description="冷启动试点产品可用性漏斗（只读，不写库）"
    )
    parser.add_argument(
        "--since",
        help="只看该公司创建日期之后的账套，如 2026-11-01",
    )
    parser.add_argument("--company", help="只看单个公司 ID")
    parser.add_argument(
        "--format",
        choices=("md", "csv"),
        default="md",
        help="输出格式，默认 md",
    )
    parser.add_argument(
        "--attribution",
        help="报名渠道映射 CSV（phone,channel,cohort,batch）",
    )
    parser.add_argument(
        "--include-demo",
        action="store_true",
        help="包含演示账套（默认排除 payload.isDemo）",
    )
    parser.add_argument(
        "--exclude-phones",
        help="逗号分隔的内部/熟人测试手机号列表，将从统计与未建账套列表中排除",
    )
    parser.add_argument(
        "--exclude-phones-file",
        help="每行一个内部测试手机号的本地文本文件路径（支持 # 注释）",
    )
    parser.add_argument(
        "--mask-phone",
        action="store_true",
        help="输出时对手机号做中间四位脱敏",
    )
    parser.add_argument(
        "--inspect",
        help="单户深度体检模式：传入 company_id 或公司名子串",
    )
    args = parser.parse_args()
    asyncio.run(_run(args))


if __name__ == "__main__":
    main()
