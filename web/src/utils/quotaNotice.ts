/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

/**
 * 额度耗尽的展示文案与动作，唯一真相。
 *
 * Copilot 对话卡片、结账向导 AskAiPanel、axios 402 全局通知都从这里取文案，
 * 避免同一种「额度用完」在三个地方说三套话。
 */
import type { QuotaExceededContext } from '@/api/agent'

export const QUOTA_EXCEEDED_CODE = 'QUOTA_EXCEEDED'

export function isQuotaExceededCode(code?: string | null): boolean {
  return code === QUOTA_EXCEEDED_CODE
}

export interface QuotaNoticeAction {
  label: string
  to: string
  primary?: boolean
}

export interface QuotaNotice {
  badge: string
  title: string
  description: string
  actions: QuotaNoticeAction[]
}

const PLAN_NAMES: Record<string, string> = {
  standard: '云端标准版',
  pro: '人机双签版',
  plus: '订阅版',
}

const BADGE = '额度已用完'

/**
 * 分支顺序很重要：
 * 1. 企业成员先于套餐/资格判断——成员没有购买权，任何 promo 资格都不应露出购买按钮。
 * 2. 体验版才允许新人首月入口，避免付费套餐 + 残留资格时文案错位。
 */
export function quotaNoticeFor(context?: QuotaExceededContext | null): QuotaNotice {
  if (context?.isCompanyOwner === false) {
    return {
      badge: BADGE,
      title: '当前企业 AI 额度已用完',
      description: '当前账套的 AI 额度归企业所有者账号统一配额，请联系企业所有者扩容或充值。',
      actions: [],
    }
  }

  const planCode = context?.planCode || ''

  if (planCode === 'trial') {
    if (context?.promoEligible === true) {
      return {
        badge: BADGE,
        title: '本期体验额度已用完',
        description:
          '免费体验版当期 AI Token 额度已耗尽。新人可 ¥1 解锁 80 万 Token（30 天有效），或直接升级云端标准版（598 元/年）。',
        actions: [
          { label: '¥1 解锁 80 万', to: '/mine/plan?promo=first_month', primary: true },
          { label: '升级标准版 ¥598/年', to: '/mine/plan?plan=standard' },
        ],
      }
    }
    return {
      badge: BADGE,
      title: '本期体验额度已用完',
      description:
        '免费体验版当期 AI Token 额度已耗尽，升级云端标准版即可畅用并获注册会计师 1 对 1 旧账导入。',
      actions: [{ label: '去升级套餐', to: '/mine/plan?plan=standard', primary: true }],
    }
  }

  if (planCode) {
    const planName = PLAN_NAMES[planCode]
    return {
      badge: BADGE,
      title: '本期 AI 额度已用完',
      description: planName
        ? `当前套餐（${planName}）的 AI 额度已耗尽，升级套餐或充值后即可继续使用 AI 记账与分析。`
        : '当前套餐的 AI 额度已耗尽，升级套餐或充值后即可继续使用 AI 记账与分析。',
      actions: [{ label: '去升级套餐', to: '/mine/plan?plan=standard', primary: true }],
    }
  }

  return {
    badge: BADGE,
    title: '本期 AI 额度已用完',
    description: '当前账号的 AI 额度已用完，请前往套餐页查看用量或调整套餐。',
    actions: [{ label: '查看套餐', to: '/mine/plan', primary: true }],
  }
}
