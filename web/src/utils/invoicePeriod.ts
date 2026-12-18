/**
 * Copyright (c) 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

/**
 * 发票管理页期间筛选计算。
 *
 * 默认展示当前季度；若当前季度没有任何数据，则只回退一个季度（上季）。
 * 期间计算统一收敛在这里，避免页面里再复制一份季度/上月逻辑。
 */

export type InvoicePeriodPreset =
  | 'thisMonth'
  | 'lastMonth'
  | 'thisQuarter'
  | 'lastQuarter'
  | 'custom'

export interface InvoicePeriodRange {
  from: string
  to: string
}

export function getPreviousMonth(ym: string): string {
  const [yStr, mStr] = ym.split('-')
  const year = Number(yStr)
  const month = Number(mStr)
  if (!year || !month) return ym
  if (month === 1) return `${year - 1}-12`
  return `${year}-${String(month - 1).padStart(2, '0')}`
}

/** 返回 ym 所在自然季度的起止月份（如 2026-12 → ['2026-10', '2026-12']）。 */
export function getQuarterRange(ym: string): [string, string] {
  const [yStr, mStr] = ym.split('-')
  const year = Number(yStr)
  const month = Number(mStr)
  if (!year || !month) return [ym, ym]
  const startMonth = Math.floor((month - 1) / 3) * 3 + 1
  const endMonth = startMonth + 2
  return [
    `${year}-${String(startMonth).padStart(2, '0')}`,
    `${year}-${String(endMonth).padStart(2, '0')}`,
  ]
}

/** 返回 ym 所在自然季度的上一季度起止月份（跨年时回到上一年 Q4）。 */
export function getPreviousQuarterRange(ym: string): [string, string] {
  const [quarterStart] = getQuarterRange(ym)
  return getQuarterRange(getPreviousMonth(quarterStart))
}

export function getPresetRange(
  preset: Exclude<InvoicePeriodPreset, 'custom'>,
  currentMonth: string,
): InvoicePeriodRange {
  if (preset === 'thisMonth') {
    return { from: currentMonth, to: currentMonth }
  }
  if (preset === 'lastMonth') {
    const prevMonth = getPreviousMonth(currentMonth)
    return { from: prevMonth, to: prevMonth }
  }
  if (preset === 'lastQuarter') {
    const [from, to] = getPreviousQuarterRange(currentMonth)
    return { from, to }
  }
  const [from, to] = getQuarterRange(currentMonth)
  return { from, to }
}

export function detectInvoicePreset(
  currentMonth: string,
  from: string,
  to: string,
): InvoicePeriodPreset {
  const presets: Exclude<InvoicePeriodPreset, 'custom'>[] = [
    'thisMonth',
    'lastMonth',
    'thisQuarter',
    'lastQuarter',
  ]
  for (const preset of presets) {
    const range = getPresetRange(preset, currentMonth)
    if (range.from === from && range.to === to) return preset
  }
  return 'custom'
}

/**
 * 解析首次进入时的默认期间：
 * - 当前季度有数据 → 本季；
 * - 当前季度没有数据 → 只回退一季到上季，并标记 fellBack 以便界面提示。
 */
export function resolveInvoiceDefaultPeriod(
  currentMonth: string,
  hasCurrentQuarterData: boolean,
): { range: InvoicePeriodRange; preset: 'thisQuarter' | 'lastQuarter'; fellBack: boolean } {
  if (hasCurrentQuarterData) {
    return {
      range: getPresetRange('thisQuarter', currentMonth),
      preset: 'thisQuarter',
      fellBack: false,
    }
  }
  return {
    range: getPresetRange('lastQuarter', currentMonth),
    preset: 'lastQuarter',
    fellBack: true,
  }
}
