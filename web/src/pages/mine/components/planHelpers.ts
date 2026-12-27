/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import type { BillingOrderStatus } from '@/api/billing'

/** 统一全页 Token 格式化口径：≥ 1 万显示「X.X 万」，其余千分位整数 */
export function formatTokens(n: number): string {
  if (!n) return '0'
  if (n >= 10_000) return `${(n / 10_000).toFixed(1)} 万`
  return n.toLocaleString('zh-CN')
}

export function formatPriceDisplay(raw?: string | null, fallback = ''): string {
  if (!raw) return fallback
  const num = Number(raw)
  if (!Number.isFinite(num)) return raw
  return Number.isInteger(num) ? num.toLocaleString('zh-CN') : raw
}

export interface PlanCardItem {
  code: 'trial' | 'standard' | 'pro'
  badge: string
  name: string
  tagline: string
  fallbackPrice: string
  unit: string
  recommended?: boolean
  features: { text: string; included: boolean }[]
}

/** 套餐方案展示目录（价格严格取后端 /api/billing/pricing 唯一真相） */
export const PLAN_CARDS: PlanCardItem[] = [
  {
    code: 'trial',
    badge: '默认入门 · 首月 20 万 Token',
    name: '免费体验版',
    tagline: '免部署开箱即用，功能与标准版一致',
    fallbackPrice: '0',
    unit: '基础免费',
    features: [
      { text: '全功能开放：AI 记账、三张报表与申报小抄（最多 3 个公司账套）', included: true },
      { text: '新用户首月 20 万 Token（新人可 ¥1 扩容至 100 万），次月起每月 10 万 Token', included: true },
      { text: '银行流水、微信 / 支付宝账单与发票自动解析导入', included: true },
      { text: '1 对 1 历史旧账导入（需自助导入）', included: false },
      { text: '专属服务群与会计师季度审账', included: false },
    ],
  },
  {
    code: 'standard',
    badge: '主力推荐 · 每日仅 ¥1.6',
    name: '云端标准版',
    tagline: '专业财务顾问/会计师 1 对 1 帮你把旧账导进来',
    fallbackPrice: '598',
    unit: '元 / 年',
    recommended: true,
    features: [
      { text: '每年 1000 万 AI Token 额度（含文本问答与多模态票据识别）', included: true },
      { text: '多账套管理：最多 3 个公司账套，可随时切换', included: true },
      { text: '1 对 1 历史旧账导入与期初建账（专业财务顾问/会计师协助）', included: true },
      { text: '专属问题服务群（系统实操指导 + 日常财税问题响应）', included: true },
      { text: '老板私卡垫资合规冲销归还、研发辅助账与申报小抄', included: true },
    ],
  },
  {
    code: 'pro',
    badge: '人机双签 · 会计师季度护航',
    name: '人机双签版',
    tagline: 'AI 处理日常流水，专业会计师每季度审账复核',
    fallbackPrice: '2,980',
    unit: '元 / 年',
    features: [
      { text: '含标准版全部软件功能、每年 1000 万 Token（3 个账套）与 1 对 1 旧账导入', included: true },
      { text: '专业会计师每季度审账复核（内部管理把关，非事务所法定审计报告）', included: true },
      { text: '每季度出具专属《季度财务分析报告》', included: true },
      { text: '每季度 30 分钟视频在线问答（1 对 1 筹划与解读）', included: true },
      { text: '经营财务问题随时问（合同、公户转个人账户合规）', included: true },
    ],
  },
]

export const ORDER_STATUS_META: Record<
  BillingOrderStatus,
  { label: string; tone: 'neutral' | 'info' | 'success' | 'warning' | 'danger' }
> = {
  created: { label: '待支付', tone: 'warning' },
  paid: { label: '已支付处理中', tone: 'info' },
  activated: { label: '已开通', tone: 'success' },
  closed: { label: '已关闭', tone: 'neutral' },
  failed: { label: '异常/失败', tone: 'danger' },
}
