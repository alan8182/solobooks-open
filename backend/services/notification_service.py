# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""主动提醒引擎：微信小程序订阅消息 + 群机器人 Webhook + SMTP 邮件兜底。"""
from __future__ import annotations

import asyncio
import logging
import re
import smtplib
import time
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

import certifi
import httpx
from sqlalchemy import desc, select
from sqlalchemy.exc import IntegrityError

import config
from agent import actions as agent_actions
from db.models import AuthUser, Company, NotificationLog, NotificationPreference
from db.session import session_scope
from services import filing_deadline_service, todo_service

logger = logging.getLogger(__name__)

_CN_TZ = timezone(timedelta(hours=8))

# 已逾期征期仅在逾期第 1 / 3 / 7 天补提醒，避免历史未勾选已申报的期间每天无限刷屏
_OVERDUE_REMIND_DAYS = {1, 3, 7}

_WEBHOOK_HOSTS = {
    "qyapi.weixin.qq.com": "wecom",
    "open.feishu.cn": "feishu",
    "open.larksuite.com": "feishu",
    "oapi.dingtalk.com": "dingtalk",
}

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")

# 小程序 access_token 内存缓存（仅用于订阅消息发送）
_wx_token_cache: dict[str, Any] = {"token": "", "expires_at": 0.0}


def validate_webhook_url(raw_url: str) -> tuple[str, str]:
    """校验群机器人 Webhook 地址，防 SSRF；返回 (归一化URL, 识别渠道)。"""
    url = (raw_url or "").strip()
    if not url:
        return "", "auto"
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or parsed.username or parsed.password or not parsed.path or parsed.path == "/":
        raise ValueError("仅支持企业微信、飞书或钉钉官方 HTTPS 群机器人地址")
    provider = _WEBHOOK_HOSTS.get(host)
    if not provider:
        raise ValueError("仅支持企业微信、飞书或钉钉官方 HTTPS 群机器人地址")
    return url, provider


def validate_email(raw_email: str) -> str:
    """校验通知邮箱格式；空串表示关闭邮箱兜底。"""
    val = (raw_email or "").strip()
    if not val:
        return ""
    if len(val) > 255 or not _EMAIL_RE.match(val):
        raise ValueError("邮箱格式不正确")
    return val


def normalize_tax_remind_days(raw: str) -> str:
    """归一化提前提醒天数（0~45 天，降序去重），默认 7,3,1。"""
    days: set[int] = set()
    for part in (raw or "").split(","):
        token = part.strip()
        if not token:
            continue
        try:
            n = int(token)
        except ValueError as exc:
            raise ValueError("提醒天数必须为整数") from exc
        if 0 <= n <= 45:
            days.add(n)
    if not days:
        return "7,3,1"
    return ",".join(str(d) for d in sorted(days, reverse=True))


def _parse_days_set(raw: str) -> set[int]:
    out: set[int] = set()
    for part in (raw or "7,3,1").split(","):
        part = part.strip()
        if part.isdigit():
            out.add(int(part))
    return out or {7, 3, 1}


def _serialize_pref(
    row: NotificationPreference | None,
    *,
    user_id: str,
    company_id: str,
    wechat_bound: bool,
) -> dict[str, Any]:
    templates = config.wechat_subscribe_templates()
    return {
        "user_id": user_id,
        "company_id": company_id,
        "enabled": bool(row.enabled) if row is not None else True,
        "tax_remind_days": row.tax_remind_days if row is not None else "7,3,1",
        "remind_pending_actions": bool(row.remind_pending_actions) if row is not None else True,
        "remind_high_todos": bool(row.remind_high_todos) if row is not None else True,
        "webhook_url": row.webhook_url if row is not None else "",
        "webhook_type": row.webhook_type if row is not None else "auto",
        "email": row.email if row is not None else "",
        "wx_subscribe_credits": int(row.wx_subscribe_credits) if row is not None else 0,
        "wechat_bound": wechat_bound,
        "wechat_templates": templates,
        "smtp_configured": config.smtp_enabled(),
    }


async def get_preference(user_id: str, company_id: str) -> dict[str, Any]:
    """读取当前用户-账套提醒偏好及通道能力快照（只读，不隐式建行）。"""
    async with session_scope() as session:
        user = await session.get(AuthUser, user_id)
        pref = (
            await session.execute(
                select(NotificationPreference).where(
                    NotificationPreference.user_id == user_id,
                    NotificationPreference.company_id == company_id,
                )
            )
        ).scalar_one_or_none()
    wechat_bound = bool(user and (user.openid or "").strip())
    return _serialize_pref(pref, user_id=user_id, company_id=company_id, wechat_bound=wechat_bound)


async def save_preference(
    user_id: str, company_id: str, payload: dict[str, Any]
) -> dict[str, Any]:
    """校验并保存用户-账套提醒偏好。"""
    webhook_url, webhook_type = validate_webhook_url(str(payload.get("webhook_url") or ""))
    email = validate_email(str(payload.get("email") or ""))
    tax_remind_days = normalize_tax_remind_days(str(payload.get("tax_remind_days") or "7,3,1"))
    enabled = bool(payload.get("enabled", True))
    remind_pending_actions = bool(payload.get("remind_pending_actions", True))
    remind_high_todos = bool(payload.get("remind_high_todos", True))

    async with session_scope() as session:
        user = await session.get(AuthUser, user_id)
        row = (
            await session.execute(
                select(NotificationPreference).where(
                    NotificationPreference.user_id == user_id,
                    NotificationPreference.company_id == company_id,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            row = NotificationPreference(
                user_id=user_id,
                company_id=company_id,
                enabled=enabled,
                tax_remind_days=tax_remind_days,
                remind_pending_actions=remind_pending_actions,
                remind_high_todos=remind_high_todos,
                webhook_url=webhook_url,
                webhook_type=webhook_type,
                email=email,
            )
            session.add(row)
        else:
            row.enabled = enabled
            row.tax_remind_days = tax_remind_days
            row.remind_pending_actions = remind_pending_actions
            row.remind_high_todos = remind_high_todos
            row.webhook_url = webhook_url
            row.webhook_type = webhook_type
            row.email = email
        await session.flush()
        wechat_bound = bool(user and (user.openid or "").strip())
        return _serialize_pref(row, user_id=user_id, company_id=company_id, wechat_bound=wechat_bound)


async def record_wechat_subscribe(
    user_id: str, company_id: str, accepted_count: int
) -> dict[str, Any]:
    """累加小程序一次性订阅消息授权次数。"""
    if accepted_count < 1 or accepted_count > 20:
        raise ValueError("accepted_count 需在 1~20 之间")

    async with session_scope() as session:
        user = await session.get(AuthUser, user_id)
        row = (
            await session.execute(
                select(NotificationPreference).where(
                    NotificationPreference.user_id == user_id,
                    NotificationPreference.company_id == company_id,
                )
            )
        ).scalar_one_or_none()
        if row is None:
            row = NotificationPreference(
                user_id=user_id,
                company_id=company_id,
                wx_subscribe_credits=accepted_count,
            )
            session.add(row)
        else:
            row.wx_subscribe_credits = int(row.wx_subscribe_credits or 0) + accepted_count
        await session.flush()
        wechat_bound = bool(user and (user.openid or "").strip())
        return _serialize_pref(row, user_id=user_id, company_id=company_id, wechat_bound=wechat_bound)


async def list_logs(user_id: str, company_id: str, limit: int = 20) -> list[dict[str, Any]]:
    """查询最近提醒发送记录（按时间倒序）。"""
    safe_limit = min(max(int(limit or 20), 1), 100)
    async with session_scope() as session:
        rows = (
            await session.execute(
                select(NotificationLog)
                .where(
                    NotificationLog.user_id == user_id,
                    NotificationLog.company_id == company_id,
                )
                .order_by(desc(NotificationLog.created_at))
                .limit(safe_limit)
            )
        ).scalars().all()
    return [
        {
            "id": r.id,
            "channel": r.channel,
            "event_type": r.event_type,
            "title": r.title,
            "status": r.status,
            "error_message": r.error_message,
            "created_at": r.created_at.isoformat() if r.created_at else "",
        }
        for r in rows
    ]


async def send_webhook(
    url: str,
    webhook_type: str,
    title: str,
    lines: list[str],
    *,
    action_label: str = "",
    action_url: str = "",
) -> None:
    """向企业微信 / 飞书 / 钉钉群机器人发送 Markdown 或文本提醒。"""
    clean_url, detected = validate_webhook_url(url)
    if not clean_url:
        raise ValueError("未配置群机器人 Webhook 地址")
    provider = detected if webhook_type in ("", "auto") else webhook_type
    clean_action_url = (action_url or "").strip()
    clean_action_label = (action_label or "").strip() or "查看详情"

    if provider == "feishu":
        text_lines = list(lines)
        if clean_action_url:
            text_lines.append(f"{clean_action_label}：{clean_action_url}")
        body_text = "\n".join(text_lines)
        payload: dict[str, Any] = {
            "msg_type": "text",
            "content": {"text": f"{title}\n{body_text}"},
        }
    elif provider == "dingtalk":
        md_lines = [f"- {line}" for line in lines]
        if clean_action_url:
            md_lines.append(f"- [{clean_action_label}]({clean_action_url})")
        md = "\n".join(md_lines)
        payload = {
            "msgtype": "markdown",
            "markdown": {"title": title, "text": f"### {title}\n\n{md}"},
        }
    else:
        md_lines = [f"> {line}" for line in lines]
        if clean_action_url:
            md_lines.append(f"> [{clean_action_label}]({clean_action_url})")
        md = "\n".join(md_lines)
        payload = {
            "msgtype": "markdown",
            "markdown": {"content": f"**{title}**\n{md}"},
        }

    async with httpx.AsyncClient(timeout=8, verify=certifi.where(), trust_env=False) as client:
        resp = await client.post(clean_url, json=payload)
        resp.raise_for_status()
        data = resp.json() if resp.content else {}
    if isinstance(data, dict):
        code = data.get("errcode", data.get("StatusCode", data.get("code", 0)))
        if code not in (0, None):
            raise RuntimeError(str(data.get("errmsg") or data.get("msg") or f"Webhook 返回错误码 {code}"))


def _send_email_sync(to_email: str, subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = config.SMTP_FROM
    msg["To"] = to_email
    msg.set_content(body)

    if config.SMTP_USE_SSL:
        with smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, timeout=10) as smtp:
            smtp.login(config.SMTP_USER, config.SMTP_PASSWORD)
            smtp.send_message(msg)
    else:
        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=10) as smtp:
            smtp.starttls()
            smtp.login(config.SMTP_USER, config.SMTP_PASSWORD)
            smtp.send_message(msg)


async def send_email(to_email: str, subject: str, body: str) -> None:
    """使用标准库 smtplib 异步发送邮件提醒。"""
    clean_email = validate_email(to_email)
    if not clean_email:
        raise ValueError("未配置接收邮箱")
    if not config.smtp_enabled():
        raise RuntimeError("服务端暂未配置 SMTP 发信，可先配置群机器人 Webhook")
    await asyncio.to_thread(_send_email_sync, clean_email, subject, body)


async def _get_wx_access_token() -> str:
    now = time.time()
    cached = _wx_token_cache.get("token") or ""
    if cached and now < float(_wx_token_cache.get("expires_at") or 0) - 60:
        return cached
    if not config.WECHAT_APPID or not config.WECHAT_SECRET:
        raise RuntimeError("服务端未配置微信小程序 AppID/Secret")

    async with httpx.AsyncClient(timeout=8, verify=certifi.where(), trust_env=False) as client:
        resp = await client.get(
            "https://api.weixin.qq.com/cgi-bin/token",
            params={
                "grant_type": "client_credential",
                "appid": config.WECHAT_APPID,
                "secret": config.WECHAT_SECRET,
            },
        )
        resp.raise_for_status()
        data = resp.json()
    token = data.get("access_token")
    if not token:
        raise RuntimeError(str(data.get("errmsg") or "获取微信 access_token 失败"))
    _wx_token_cache["token"] = token
    _wx_token_cache["expires_at"] = now + int(data.get("expires_in") or 7200)
    return token


async def send_wechat_subscribe(
    openid: str,
    template_id: str,
    title: str,
    summary: str,
    due_text: str,
    page: str = "pages/todo/todo",
) -> None:
    """调用微信订阅消息接口推送提醒（字段按常见模板 thing1/time2/thing3 兼容填充）。"""
    if not openid:
        raise RuntimeError("用户未绑定微信小程序 openid")
    if not template_id:
        raise RuntimeError("服务端未配置小程序订阅消息模板 ID")
    access_token = await _get_wx_access_token()
    payload = {
        "touser": openid,
        "template_id": template_id,
        "page": page,
        "data": {
            "thing1": {"value": title[:20]},
            "time2": {"value": due_text[:20]},
            "thing3": {"value": summary[:20]},
        },
    }
    async with httpx.AsyncClient(timeout=8, verify=certifi.where(), trust_env=False) as client:
        resp = await client.post(
            "https://api.weixin.qq.com/cgi-bin/message/subscribe/send",
            params={"access_token": access_token},
            json=payload,
        )
        resp.raise_for_status()
        data = resp.json()
    if data.get("errcode", 0) != 0:
        raise RuntimeError(f"微信推送失败({data.get('errcode')}): {data.get('errmsg', '')}")


async def _log_exists(user_id: str, company_id: str, dedupe_key: str, channel: str) -> bool:
    async with session_scope() as session:
        row = (
            await session.execute(
                select(NotificationLog.id).where(
                    NotificationLog.user_id == user_id,
                    NotificationLog.company_id == company_id,
                    NotificationLog.dedupe_key == dedupe_key,
                    NotificationLog.channel == channel,
                )
            )
        ).first()
    return row is not None


async def _record_log(
    *,
    user_id: str,
    company_id: str,
    dedupe_key: str,
    channel: str,
    event_type: str,
    title: str,
    status: str,
    error_message: str = "",
) -> bool:
    try:
        async with session_scope() as session:
            session.add(
                NotificationLog(
                    user_id=user_id,
                    company_id=company_id,
                    dedupe_key=dedupe_key,
                    channel=channel,
                    event_type=event_type,
                    title=title[:255],
                    status=status,
                    error_message=error_message[:1000],
                )
            )
        return True
    except IntegrityError:
        return False


def _truncate_preview(raw: str, max_len: int = 36) -> str:
    text = re.sub(r"\s+", " ", raw or "").strip()
    if len(text) <= max_len:
        return text
    return f"{text[: max_len - 1]}…"


async def collect_company_alerts(
    user_id: str,
    company_id: str,
    pref: dict[str, Any],
    *,
    today_date: date | None = None,
) -> list[dict[str, Any]]:
    """收集当前账套当日应触发的报税征期与待办摘要提醒。"""
    today = today_date or datetime.now(_CN_TZ).date()
    today_str = today.isoformat()
    remind_days = _parse_days_set(str(pref.get("tax_remind_days") or "7,3,1"))
    alerts: list[dict[str, Any]] = []

    deadlines = await filing_deadline_service.list_deadlines(company_id, upcoming_days=45)
    for d in deadlines:
        if d.get("status") == "filed":
            continue
        days_left = int(d.get("daysLeft", 999))
        should_notify = (
            days_left in remind_days
            if days_left >= 0
            else abs(days_left) in _OVERDUE_REMIND_DAYS
        )
        if not should_notify:
            continue

        if days_left < 0:
            day_tag = f"已逾期 {abs(days_left)} 天"
        elif days_left == 0:
            day_tag = "今日截止"
        else:
            day_tag = f"剩余 {days_left} 天"

        due_str = str(d.get("dueDate") or "")[:10]
        alerts.append(
            {
                "dedupe_key": f"tax:{d['id']}:d{days_left}:{today_str}",
                "event_type": "tax_deadline",
                "title": f"报税提醒：{d.get('taxName')}（{day_tag}）",
                "lines": [
                    f"所属期间：{d.get('period')}",
                    f"申报截止：{due_str}（{day_tag}）",
                    "请及时前往梭罗记账查看申报资料包并完成申报。",
                ],
                "due_text": due_str or today_str,
                "action_label": "查看申报资料包",
                "action_url": f"{config.APP_PUBLIC_URL}/tax-filing",
            }
        )

    pending_items: list[dict[str, Any]] = []
    if pref.get("remind_pending_actions", True):
        pending_items = await agent_actions.list_actions(company_id, status="pending", limit=20)
    pending_count = len(pending_items)

    high_todo_items: list[dict[str, Any]] = []
    if pref.get("remind_high_todos", True):
        bundle = await todo_service.list_todos_bundle(user_id, company_id)
        high_todo_items = [
            t
            for t in (bundle.get("todos") or [])
            if t.get("level") == "high" and not t.get("done") and not t.get("dismissed")
        ]
    high_todo_count = len(high_todo_items)

    if pending_count > 0 or high_todo_count > 0:
        parts = []
        if pending_count > 0:
            parts.append(f"{pending_count} 项待确认草稿")
        if high_todo_count > 0:
            parts.append(f"{high_todo_count} 项紧急账务待办")
        summary_line = "、".join(parts)

        previews: list[str] = []
        for item in pending_items:
            item_title = _truncate_preview(str(item.get("title") or "待确认草稿"))
            previews.append(f"待确认：{item_title}")
        for todo in high_todo_items:
            todo_title = _truncate_preview(str(todo.get("title") or "紧急账务待办"))
            previews.append(f"高优待办：{todo_title}")

        total_count = pending_count + high_todo_count
        digest_lines = [f"当前有 {summary_line} 需要你确认处理。"]
        for preview in previews[:3]:
            digest_lines.append(f"· {preview}")
        if total_count > 3:
            digest_lines.append(f"· ……等共 {total_count} 项")
        digest_lines.append("打开「梭罗记账」（网页端或小程序）待办页可 10 秒完成确认。")

        alerts.append(
            {
                "dedupe_key": f"digest:{today_str}",
                "event_type": "todo_digest",
                "title": f"经营待办提醒：{summary_line}",
                "lines": digest_lines,
                "due_text": today_str,
                "action_label": "前往待办页处理",
                "action_url": f"{config.APP_PUBLIC_URL}/todos",
            }
        )

    return alerts


async def _company_name(company_id: str) -> str:
    async with session_scope() as session:
        c = await session.get(Company, company_id)
    # 账套名称存放在 auth_companies.payload.name，模型上没有独立 name 列
    name = str(((c.payload if c else None) or {}).get("name") or "").strip()
    return name or "当前账套"


async def _deliver_to_channels(
    *,
    user_id: str,
    company_id: str,
    pref_dict: dict[str, Any],
    alert: dict[str, Any],
    allow_dedupe: bool = True,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    company_label = await _company_name(company_id)
    full_title = f"[{company_label}] {alert['title']}"
    lines = list(alert["lines"])
    dedupe_key = alert["dedupe_key"]
    event_type = alert["event_type"]
    action_label = str(alert.get("action_label") or "").strip()
    action_url = str(alert.get("action_url") or "").strip()

    async def _send_one(channel: str, coro_fn):
        if allow_dedupe and await _log_exists(user_id, company_id, dedupe_key, channel):
            results.append({"channel": channel, "status": "skipped", "reason": "今日已发送"})
            return
        try:
            await coro_fn()
            await _record_log(
                user_id=user_id,
                company_id=company_id,
                dedupe_key=dedupe_key,
                channel=channel,
                event_type=event_type,
                title=full_title,
                status="sent",
            )
            results.append({"channel": channel, "status": "sent"})
        except Exception as exc:
            logger.warning("提醒发送失败 channel=%s user=%s err=%s", channel, user_id, exc)
            await _record_log(
                user_id=user_id,
                company_id=company_id,
                dedupe_key=dedupe_key,
                channel=channel,
                event_type=event_type,
                title=full_title,
                status="failed",
                error_message=str(exc),
            )
            results.append({"channel": channel, "status": "failed", "reason": str(exc)})

    webhook_url = str(pref_dict.get("webhook_url") or "").strip()
    if webhook_url:
        _, provider = validate_webhook_url(webhook_url)
        await _send_one(
            provider,
            lambda: send_webhook(
                webhook_url,
                str(pref_dict.get("webhook_type") or "auto"),
                full_title,
                lines,
                action_label=action_label,
                action_url=action_url,
            ),
        )

    email = str(pref_dict.get("email") or "").strip()
    if email and config.smtp_enabled():
        email_lines = list(lines)
        if action_url:
            email_lines.append(f"{action_label or '查看详情'}：{action_url}")
        await _send_one(
            "email",
            lambda: send_email(email, full_title, "\n".join(email_lines)),
        )

    credits = int(pref_dict.get("wx_subscribe_credits") or 0)
    templates = config.wechat_subscribe_templates()
    if credits > 0 and templates and pref_dict.get("wechat_bound"):
        async with session_scope() as session:
            user = await session.get(AuthUser, user_id)
        openid = (user.openid if user else "") or ""
        if openid:
            tid = (
                config.WECHAT_SUBSCRIBE_TAX_TEMPLATE_ID or templates[0]
                if event_type == "tax_deadline"
                else config.WECHAT_SUBSCRIBE_TODO_TEMPLATE_ID or templates[0]
            )
            summary = "；".join(lines)[:20]

            async def _send_wx():
                await send_wechat_subscribe(
                    openid=openid,
                    template_id=tid,
                    title=alert["title"],
                    summary=summary,
                    due_text=str(alert.get("due_text") or ""),
                )
                async with session_scope() as s:
                    pref_row = (
                        await s.execute(
                            select(NotificationPreference).where(
                                NotificationPreference.user_id == user_id,
                                NotificationPreference.company_id == company_id,
                            )
                        )
                    ).scalar_one_or_none()
                    if pref_row and pref_row.wx_subscribe_credits > 0:
                        pref_row.wx_subscribe_credits -= 1

            await _send_one("wechat_subscribe", _send_wx)

    return results


async def send_test_notification(user_id: str, company_id: str) -> dict[str, Any]:
    """立即向当前已配置的通道发送一条测试提醒，并记录测试发送结果。"""
    pref = await get_preference(user_id, company_id)
    has_webhook = bool(str(pref.get("webhook_url") or "").strip())
    has_email = bool(str(pref.get("email") or "").strip())
    has_wx = bool(
        int(pref.get("wx_subscribe_credits") or 0) > 0
        and pref.get("wechat_bound")
        and config.wechat_subscribe_templates()
    )
    if not (has_webhook or (has_email and config.smtp_enabled()) or has_wx):
        if has_email and not config.smtp_enabled():
            return {
                "ok": False,
                "message": "服务端暂未配置 SMTP 发信，建议填写企微/飞书/钉钉群机器人 Webhook 进行测试。",
                "results": [],
            }
        empty_hint = (
            "请先填写群机器人 Webhook，或配置邮箱/开启小程序订阅后再试。"
            if config.smtp_enabled()
            else "请先填写群机器人 Webhook，或开启小程序订阅后再试。"
        )
        return {
            "ok": False,
            "message": empty_hint,
            "results": [],
        }

    alert = {
        "dedupe_key": f"test:{uuid4().hex}",
        "event_type": "test",
        "title": "测试提醒：梭罗记账主动提醒已就绪",
        "lines": [
            "这是一条测试通知。",
            "临近报税征期与紧急账务待办将按你的设置自动推送。",
        ],
        "due_text": datetime.now(_CN_TZ).date().isoformat(),
        "action_label": "管理消息提醒设置",
        "action_url": f"{config.APP_PUBLIC_URL}/mine/notifications",
    }
    results = await _deliver_to_channels(
        user_id=user_id,
        company_id=company_id,
        pref_dict=pref,
        alert=alert,
        allow_dedupe=False,
    )
    any_sent = any(r.get("status") == "sent" for r in results)
    return {
        "ok": any_sent,
        "message": "测试提醒已发送" if any_sent else "发送失败，请检查通道配置",
        "results": results,
    }


async def run_scheduled_scan(*, today_date: date | None = None) -> dict[str, int]:
    """扫描所有开启提醒的用户-账套偏好并幂等分发当日提醒。"""
    summary = {"scanned": 0, "sent": 0, "skipped": 0, "failed": 0}
    async with session_scope() as session:
        rows = (
            await session.execute(
                select(NotificationPreference).where(NotificationPreference.enabled.is_(True))
            )
        ).scalars().all()

    for row in rows:
        summary["scanned"] += 1
        pref = await get_preference(row.user_id, row.company_id)
        alerts = await collect_company_alerts(
            row.user_id, row.company_id, pref, today_date=today_date
        )
        for alert in alerts:
            results = await _deliver_to_channels(
                user_id=row.user_id,
                company_id=row.company_id,
                pref_dict=pref,
                alert=alert,
                allow_dedupe=True,
            )
            for res in results:
                st = res.get("status")
                if st in ("sent", "skipped", "failed"):
                    summary[st] += 1
    return summary


async def _poll_loop() -> None:
    logger.info("主动提醒：轮询启动，间隔 %ss", config.NOTIFICATION_POLL_SECONDS)
    while True:
        try:
            now_cn = datetime.now(_CN_TZ)
            if now_cn.hour >= config.NOTIFICATION_SEND_HOUR:
                summary = await run_scheduled_scan(today_date=now_cn.date())
                if summary["sent"] or summary["failed"]:
                    logger.info("主动提醒：本轮扫描 %s", summary)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("主动提醒：本轮扫描异常")
        await asyncio.sleep(config.NOTIFICATION_POLL_SECONDS)


def start_polling() -> asyncio.Task | None:
    """配置 NOTIFICATION_POLL_SECONDS > 0 时启动后台提醒任务。"""
    if config.NOTIFICATION_POLL_SECONDS <= 0:
        return None
    return asyncio.create_task(_poll_loop())
