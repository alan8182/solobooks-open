/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

export type WebhookProvider = 'none' | 'wecom' | 'feishu' | 'dingtalk' | 'invalid'

export interface WebhookDetectResult {
  valid: boolean
  provider: WebhookProvider
  label: string
}

const OFFICIAL_HOSTS: Record<
  string,
  { provider: 'wecom' | 'feishu' | 'dingtalk'; label: string }
> = {
  'qyapi.weixin.qq.com': { provider: 'wecom', label: '企业微信机器人' },
  'open.feishu.cn': { provider: 'feishu', label: '飞书机器人' },
  'open.larksuite.com': { provider: 'feishu', label: 'Lark 机器人' },
  'oapi.dingtalk.com': { provider: 'dingtalk', label: '钉钉机器人' },
}

const EMAIL_RE = /^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$/

/** 识别并校验群机器人 Webhook 地址（与后端官方白名单及 SSRF 校验保持一致）。 */
export function detectWebhookProvider(rawUrl?: string): WebhookDetectResult {
  const url = String(rawUrl || '').trim()
  if (!url) {
    return { valid: true, provider: 'none', label: '未填写' }
  }

  let parsed: URL
  try {
    parsed = new URL(url)
  } catch {
    return { valid: false, provider: 'invalid', label: '请输入合法的 HTTPS 地址' }
  }

  if (parsed.protocol !== 'https:') {
    return { valid: false, provider: 'invalid', label: '需以 https:// 开头' }
  }
  if (parsed.username || parsed.password) {
    return { valid: false, provider: 'invalid', label: '地址不能包含账号或密码' }
  }

  const host = parsed.hostname.toLowerCase()
  const hit = OFFICIAL_HOSTS[host]
  if (!hit || !parsed.pathname || parsed.pathname === '/') {
    return {
      valid: false,
      provider: 'invalid',
      label: '仅支持企微 / 飞书 / 钉钉官方群机器人地址',
    }
  }
  return { valid: true, provider: hit.provider, label: hit.label }
}

/** 校验通知接收邮箱；留空表示关闭邮件通知。 */
export function isValidNotificationEmail(rawEmail?: string): boolean {
  const val = String(rawEmail || '').trim()
  if (!val) return true
  return val.length <= 255 && EMAIL_RE.test(val)
}

/** 解析提前提醒天数字符串（0~45 整数去重降序），异常时回落默认 7,3,1。 */
export function parseRemindDays(raw?: string): number[] {
  const out = new Set<number>()
  for (const part of String(raw || '7,3,1').split(',')) {
    const trimmed = part.trim()
    if (!trimmed) continue
    const n = Number(trimmed)
    if (Number.isInteger(n) && n >= 0 && n <= 45) {
      out.add(n)
    }
  }
  const sorted = Array.from(out).sort((a, b) => b - a)
  return sorted.length ? sorted : [7, 3, 1]
}

/** 序列化提前提醒天数为后端接受的逗号分隔字符串。 */
export function formatRemindDays(days: number[]): string {
  const clean = Array.from(
    new Set(days.filter((d) => Number.isInteger(d) && d >= 0 && d <= 45)),
  ).sort((a, b) => b - a)
  return clean.length ? clean.join(',') : '7,3,1'
}

export function channelLabel(channel?: string): string {
  switch (channel) {
    case 'wechat_subscribe':
      return '微信订阅'
    case 'wecom':
      return '企业微信'
    case 'feishu':
      return '飞书群'
    case 'dingtalk':
      return '钉钉群'
    case 'email':
      return '邮箱'
    default:
      return channel || '通知'
  }
}

export function logStatusLabel(status?: string): string {
  switch (status) {
    case 'sent':
      return '已发送'
    case 'failed':
      return '发送失败'
    case 'skipped':
      return '已去重'
    default:
      return status || '未知'
  }
}

export function eventTypeLabel(eventType?: string): string {
  switch (eventType) {
    case 'tax_deadline':
      return '报税征期'
    case 'todo_digest':
      return '待办摘要'
    case 'test':
      return '测试通知'
    default:
      return eventType || '提醒'
  }
}
