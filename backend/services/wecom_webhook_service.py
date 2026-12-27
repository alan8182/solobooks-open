# Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
# Licensed under the SoloBooks License v2.0.

"""企业微信群机器人推送（运营事件：新用户注册 / 订单待支付 / 收款到账）。

只外发不落库：三个 notify_* 公开函数整体捕获异常、只记日志、绝不向调用方
抛错——注册、下单、支付回调的主流程不允许被一次推送失败拖垮（对齐
routers/auth.py「演示失败不能阻断注册」的容错纪律）。未配置
``WECOM_WEBHOOK_URL`` 时推送整体静默（config.wecom_webhook_enabled()）。

注意：URL 在函数内运行时经 ``config.WECOM_WEBHOOK_URL`` 读取（而非模块顶
``from config import``），测试可用 ``monkeypatch.setattr(config, ...)`` 注入。
"""
from __future__ import annotations

import logging
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

import config

logger = logging.getLogger(__name__)

# 推送挂在注册/下单/支付回调的同步链路上，3 秒封顶，超时不拖垮网关应答
_SEND_TIMEOUT_SECONDS = 3.0

# payment_channel → 展示名（未知渠道原样展示）
_CHANNEL_LABELS = {"alipay": "支付宝", "wechat": "微信支付"}

# order_type 兜底展示（subject 缺失且 plan_code 不在目录时用）
_ORDER_TYPE_LABELS = {
    "plan": "套餐订购",
    "token_topup": "AI 点数充值",
    "first_month_promo": "新人首月体验包",
}

# acquisition_source → 展示名（与前端 web/src/utils/companyOnboarding.ts 保持一致）
_ACQUISITION_SOURCE_LABELS = {
    "github": "GitHub",
    "wechat_mp": "公众号（梭罗账本）",
    "search": "搜索",
    "ai_qa": "AI 问答",
    "short_video": "短视频",
    "xiaohongshu": "小红书",
    "referral": "朋友或同行推荐",
    "other": "其他",
}


def format_attribution_label(
    *,
    utm_source: str = "",
    utm_medium: str = "",
    utm_campaign: str = "",
    acquisition_source: str = "",
) -> str:
    """组装获客来源展示文案（UTM 三元组 + 引导页自报来源）。"""
    utm_parts = [
        part
        for part in (
            (utm_source or "").strip(),
            (utm_medium or "").strip(),
            (utm_campaign or "").strip(),
        )
        if part
    ]
    utm_text = " / ".join(utm_parts)
    acq_code = (acquisition_source or "").strip()
    acq_text = _ACQUISITION_SOURCE_LABELS.get(acq_code, acq_code) if acq_code else ""
    if utm_text and acq_text:
        return f"{utm_text}（自报：{acq_text}）"
    if utm_text:
        return utm_text
    if acq_text:
        return f"自报：{acq_text}"
    return ""


def _mask_phone(phone: str) -> str:
    """138****5678；非 11 位纯数字原样返回（只用于运营群展示，不出全号）。"""
    value = (phone or "").strip()
    if len(value) == 11 and value.isdigit():
        return f"{value[:3]}****{value[-4:]}"
    return value


def user_display_label(*, phone: str, nickname: str, fallback: str = "") -> str:
    """用户展示标签：打码手机号优先，其次昵称，再退回 fallback（user_id）。"""
    masked = _mask_phone(phone)
    if masked:
        return masked
    name = (nickname or "").strip()
    return name or (fallback or "").strip()


def _company_name(company: Any) -> str:
    """账套展示名：create_company 返回 dict 带 name；兼容 payload JSON 存储。"""
    if not isinstance(company, dict):
        return ""
    name = company.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    payload = company.get("payload")
    if isinstance(payload, dict):
        value = payload.get("name")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _channel_label(channel: str) -> str:
    value = (channel or "").strip()
    return _CHANNEL_LABELS.get(value, value or "未知渠道")


def _now_text() -> str:
    from datetime import datetime

    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _format_amount(amount: Any) -> str:
    """金额统一两位小数展示；入参可能是 Decimal/str/数值，解析失败原样返回。"""
    try:
        return f"¥{Decimal(str(amount)):.2f}"
    except (InvalidOperation, ValueError, TypeError):
        return f"¥{amount}"


def _product_label(*, subject: str, plan_code: str, order_type: str) -> str:
    """商品行：subject 优先，其次套餐目录名，再退回 order_type 兜底标签。"""
    text = (subject or "").strip()
    if text:
        return text
    from core.plans import PLAN_CATALOG

    plan = PLAN_CATALOG.get((plan_code or "").strip())
    if plan is not None:
        return plan.name
    return _ORDER_TYPE_LABELS.get((order_type or "").strip(), (order_type or "").strip() or "订单")


def _assemble(title: str, rows: list[tuple[str, str]]) -> str:
    """标题 + 「> 标签：值」行；空值行直接省略，避免群里出现空白字段。"""
    lines = [title]
    for label, value in rows:
        text = (value or "").strip()
        if text:
            lines.append(f"> {label}：{text}")
    return "\n".join(lines)


async def _lookup_user_profile(user_id: str) -> tuple[str, str]:
    """user_id → (展示标签, 获客来源文案)；自开短会话一次查 auth_users。"""
    from sqlalchemy import select

    from db.models import AuthUser
    from db.session import session_scope

    if not user_id:
        return "", ""
    try:
        async with session_scope() as session:
            user = (
                await session.execute(
                    select(AuthUser).where(AuthUser.user_id == user_id)
                )
            ).scalars().first()
        label = user_display_label(
            phone=str(getattr(user, "phone", "") or ""),
            nickname=str(getattr(user, "nickname", "") or ""),
            fallback=user_id,
        )
        attribution = format_attribution_label(
            utm_source=str(getattr(user, "utm_source", "") or ""),
            utm_medium=str(getattr(user, "utm_medium", "") or ""),
            utm_campaign=str(getattr(user, "utm_campaign", "") or ""),
            acquisition_source=str(getattr(user, "acquisition_source", "") or ""),
        )
        return label, attribution
    except Exception:  # noqa: BLE001 — 标签查不到就退回 user_id，不影响推送
        logger.exception("企业微信推送取用户标签失败 user_id=%s", user_id)
        return user_id, ""


async def _lookup_user_label(user_id: str) -> str:
    label, _ = await _lookup_user_profile(user_id)
    return label


async def _post_markdown(content: str) -> None:
    """POST markdown 消息到群机器人；失败/errcode 非 0 只记日志不抛。"""
    url = config.WECOM_WEBHOOK_URL
    if not url:
        return
    async with httpx.AsyncClient(timeout=_SEND_TIMEOUT_SECONDS) as client:
        resp = await client.post(
            url, json={"msgtype": "markdown", "markdown": {"content": content}}
        )
    body = resp.json() if resp.status_code < 400 else {}
    errcode = body.get("errcode") if isinstance(body, dict) else None
    if errcode not in (0, "0"):
        errmsg = body.get("errmsg") if isinstance(body, dict) else resp.status_code
        logger.warning("企业微信推送未成功 errcode=%s errmsg=%s", errcode, errmsg)


async def notify_new_signup(
    *,
    user_id: str,
    phone: str = "",
    nickname: str = "",
    company: Any = None,
    source: str = "",
    utm_source: str = "",
    utm_medium: str = "",
    utm_campaign: str = "",
    acquisition_source: str = "",
) -> None:
    """新用户注册推送（挂点：routers/auth.py _prepare_signup_company，is_new 时）。"""
    try:
        if not config.wecom_webhook_enabled():
            return
        who = user_display_label(
            phone=phone, nickname=nickname, fallback=str(user_id or "")
        )
        nickname_text = (nickname or "").strip()
        display = f"{who}（昵称：{nickname_text}）" if nickname_text and who != nickname_text else who
        attribution = format_attribution_label(
            utm_source=utm_source,
            utm_medium=utm_medium,
            utm_campaign=utm_campaign,
            acquisition_source=acquisition_source,
        )
        content = _assemble(
            "**🎉 新用户注册**",
            [
                ("注册方式", source),
                ("获客来源", attribution or "自然访问"),
                ("用户", display),
                ("账套", _company_name(company)),
                ("user_id", str(user_id or "")),
                ("时间", _now_text()),
            ],
        )
        await _post_markdown(content)
    except Exception:  # noqa: BLE001 — 推送失败不能阻断注册
        logger.exception("企业微信新用户注册推送失败 user_id=%s", user_id)


async def notify_order_created(
    *,
    user_id: str,
    order_no: str,
    subject: str,
    amount: Any,
    channel: str,
) -> None:
    """订单待支付推送（挂点：billing_service 三个 create_*，网关凭据建成之后）。

    此处挂点在事务外，自开短会话取用户标签与获客来源。
    """
    try:
        if not config.wecom_webhook_enabled():
            return
        user_label, attribution = await _lookup_user_profile(str(user_id or ""))
        content = _assemble(
            "**🧾 新订单（待支付）**",
            [
                ("商品", (subject or "").strip()),
                ("金额", _format_amount(amount)),
                ("渠道", _channel_label(channel)),
                ("订单号", str(order_no or "")),
                ("用户", user_label),
                ("获客来源", attribution or "自然访问"),
                ("时间", _now_text()),
            ],
        )
        await _post_markdown(content)
    except Exception:  # noqa: BLE001 — 推送失败不能阻断下单
        logger.exception("企业微信待支付订单推送失败 order=%s", order_no)


async def notify_order_paid(
    *,
    order_no: str,
    amount: Any,
    subject: str,
    plan_code: str,
    order_type: str,
    channel: str,
    user_label: str,
    attribution: str = "",
) -> None:
    """收款到账推送（挂点：billing_service._fulfill_paid_order，三路径唯一汇聚点）。"""
    try:
        if not config.wecom_webhook_enabled():
            return
        content = _assemble(
            "**💰 收款到账**",
            [
                ("商品", _product_label(subject=subject, plan_code=plan_code, order_type=order_type)),
                ("金额", _format_amount(amount)),
                ("渠道", _channel_label(channel)),
                ("订单号", str(order_no or "")),
                ("用户", (user_label or "").strip()),
                ("获客来源", (attribution or "").strip() or "自然访问"),
                ("时间", _now_text()),
            ],
        )
        await _post_markdown(content)
    except Exception:  # noqa: BLE001 — 推送失败不能阻断支付结算
        logger.exception("企业微信收款推送失败 order=%s", order_no)
