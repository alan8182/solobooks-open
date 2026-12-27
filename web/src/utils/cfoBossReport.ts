/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import type {
  CfoBossAdvances,
  CfoBossCard,
  CfoBossCashOverview,
  CfoBossHero,
  CfoBossReceivables,
  CfoBossReminder,
  CfoBossSpendingItem,
  CfoBossStatus,
  CfoBossTaxRow,
  CfoBossTone,
  CfoBossTopSpending,
  CfoBossView,
} from '@/api/report'

const TONES: CfoBossTone[] = ['good', 'warn', 'danger', 'neutral']

/** 仅做缺省态归一；业务数值、标签、tone 均由后端 bossView 计算。 */
export function normalizeBossTone(tone: unknown): CfoBossTone {
  return TONES.includes(tone as CfoBossTone) ? (tone as CfoBossTone) : 'neutral'
}

/** 进度条宽度兜底：非数字按 0，范围限制在 0~100。 */
export function clampBossProgress(value: unknown): number {
  const num = Number(value)
  if (!Number.isFinite(num)) return 0
  return Math.min(100, Math.max(0, Math.round(num)))
}

function asRecord(value: unknown): Record<string, any> {
  return value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, any>) : {}
}

function asArray(value: unknown): any[] {
  return Array.isArray(value) ? value : []
}

function str(value: unknown): string {
  return value == null ? '' : String(value)
}

function normalizeCard(raw: unknown, index: number): CfoBossCard {
  const item = asRecord(raw)
  const value = item.value == null ? null : Number(item.value)
  return {
    key: str(item.key) || `card-${index}`,
    label: str(item.label),
    value: value != null && Number.isFinite(value) ? value : null,
    valueText: str(item.valueText) || '—',
    sub: str(item.sub),
    tone: normalizeBossTone(item.tone),
    emphasis: Boolean(item.emphasis),
  }
}

function normalizeStatus(raw: unknown): CfoBossStatus {
  const item = asRecord(raw)
  return {
    periodStatus: str(item.periodStatus) || 'open',
    closed: Boolean(item.closed),
    label: str(item.label),
    tone: normalizeBossTone(item.tone),
    overdueFilingCount: Number(item.overdueFilingCount) || 0,
    upcomingFilingCount: Number(item.upcomingFilingCount) || 0,
  }
}

function normalizeHero(raw: unknown): CfoBossHero {
  const item = asRecord(raw)
  return {
    headline: str(item.headline),
    summary: str(item.summary),
    rating: str(item.rating) || 'attention',
    ratingLabel: str(item.ratingLabel) || '经营复盘',
  }
}

function normalizeCash(raw: unknown): CfoBossCashOverview {
  const item = asRecord(raw)
  const nullableNumber = (v: unknown): number | null => {
    if (v == null) return null
    const num = Number(v)
    return Number.isFinite(num) ? num : null
  }
  return {
    inflow: nullableNumber(item.inflow),
    outflow: nullableNumber(item.outflow),
    netProfit: Number(item.netProfit) || 0,
    netMarginPct: nullableNumber(item.netMarginPct),
    endingCash: Number(item.endingCash) || 0,
    runwayMonths: nullableNumber(item.runwayMonths),
    netCashIncrease: Number(item.netCashIncrease) || 0,
    profitCashDiff: Number(item.profitCashDiff) || 0,
    cards: asArray(item.cards).map(normalizeCard),
    deltaText: str(item.deltaText),
    explanation: str(item.explanation),
  }
}

function normalizeReceivables(raw: unknown): CfoBossReceivables {
  const item = asRecord(raw)
  return {
    total: Number(item.total) || 0,
    totalText: str(item.totalText) || '¥0',
    overdueTotal: Number(item.overdueTotal) || 0,
    overdueTotalText: str(item.overdueTotalText) || '¥0',
    items: asArray(item.items).map((row, idx) => {
      const r = asRecord(row)
      return {
        name: str(r.name) || `客户 ${idx + 1}`,
        amount: Number(r.amount) || 0,
        amountText: str(r.amountText) || '¥0',
        badge: str(r.badge),
        tone: normalizeBossTone(r.tone),
      }
    }),
    emptyText: str(item.emptyText),
  }
}

function normalizeAdvances(raw: unknown): CfoBossAdvances {
  const item = asRecord(raw)
  const taxSaving = item.estimatedTaxSaving == null ? null : Number(item.estimatedTaxSaving)
  return {
    total: Number(item.total) || 0,
    totalText: str(item.totalText) || '¥0',
    monthCount: Number(item.monthCount) || 0,
    monthAmount: Number(item.monthAmount) || 0,
    monthAmountText: str(item.monthAmountText) || '¥0',
    safeReimbursable: Number(item.safeReimbursable) || 0,
    safeReimbursableText: str(item.safeReimbursableText) || '¥0',
    constrained: Boolean(item.constrained),
    estimatedTaxSaving: taxSaving != null && Number.isFinite(taxSaving) ? taxSaving : null,
    estimatedTaxSavingText: str(item.estimatedTaxSavingText),
    taxSavingNote: str(item.taxSavingNote),
    detailText: str(item.detailText),
    benefitText: str(item.benefitText),
    tone: normalizeBossTone(item.tone),
  }
}

function normalizeTaxRow(raw: unknown, index: number): CfoBossTaxRow {
  const item = asRecord(raw)
  const nullableNumber = (v: unknown): number | null => {
    if (v == null) return null
    const num = Number(v)
    return Number.isFinite(num) ? num : null
  }
  const progress = item.progressPct == null ? null : clampBossProgress(item.progressPct)
  return {
    key: str(item.key) || `tax-${index}`,
    applicable: Boolean(item.applicable),
    label: str(item.label),
    caption: str(item.caption),
    value: nullableNumber(item.value),
    threshold: nullableNumber(item.threshold),
    usedPct: nullableNumber(item.usedPct),
    progressPct: progress,
    valueText: str(item.valueText) || '—',
    tone: normalizeBossTone(item.tone),
    tip: str(item.tip),
  }
}

function normalizeSpending(raw: unknown): CfoBossTopSpending {
  const item = asRecord(raw)
  return {
    items: asArray(item.items).map((row, idx) => {
      const r = asRecord(row)
      return {
        category: str(r.category) || `费用 ${idx + 1}`,
        amount: Number(r.amount) || 0,
        amountText: str(r.amountText) || '¥0',
        sharePct: Number(r.sharePct) || 0,
        shareText: str(r.shareText) || '0%',
        barPct: clampBossProgress(r.barPct),
      } satisfies CfoBossSpendingItem
    }),
    emptyText: str(item.emptyText),
  }
}

function normalizeReminder(raw: unknown, index: number): CfoBossReminder {
  const item = asRecord(raw)
  return {
    priority: str(item.priority) || 'P1',
    title: str(item.title) || `提醒 ${index + 1}`,
    detail: str(item.detail),
    impact: str(item.impact),
    route: str(item.route),
    routeLabel: str(item.routeLabel) || '去处理',
  }
}

export function normalizeCfoBossView(view?: unknown): CfoBossView {
  const raw = asRecord(view)
  const watch = asRecord(raw.watchItems)
  return {
    status: normalizeStatus(raw.status),
    hero: normalizeHero(raw.hero),
    cashOverview: normalizeCash(raw.cashOverview),
    watchItems: {
      receivables: normalizeReceivables(watch.receivables),
      advances: normalizeAdvances(watch.advances),
    },
    taxSafety: asArray(raw.taxSafety).map(normalizeTaxRow),
    topSpending: normalizeSpending(raw.topSpending),
    reminders: asArray(raw.reminders).map(normalizeReminder),
  }
}
