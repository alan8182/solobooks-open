/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import type { AvailablePeriodItem } from '@/api/accounting'

export type ReportPeriodType = 'month' | 'quarter' | 'year'

export type ReportPeriodOption = {
  label: string
  value: string
}

export function formatMonthZh(month: string): string {
  const match = /^(\d{4})-(\d{2})$/.exec(month)
  if (!match) return month
  return `${match[1]}年${parseInt(match[2], 10)}月`
}

export function hasPeriodData(item: AvailablePeriodItem, isBoss: boolean): boolean {
  if (isBoss) {
    return (item.activeCount ?? item.postedCount ?? 0) > 0
  }
  return (item.postedCount ?? 0) > 0
}

export function findLatestDataMonth(
  periods: AvailablePeriodItem[],
  isBoss: boolean,
  currentMonth?: string,
): string | null {
  const withData = periods
    .filter((item) => /^\d{4}-\d{2}$/.test(item.month) && hasPeriodData(item, isBoss))
    .map((item) => item.month)
    .sort((a, b) => b.localeCompare(a))

  if (withData.length === 0) return null
  if (currentMonth) {
    const notFuture = withData.find((m) => m <= currentMonth)
    if (notFuture) return notFuture
  }
  return withData[0]
}

export function resolveDefaultReportMonth(
  currentMonth: string,
  periods: AvailablePeriodItem[],
  isBoss: boolean,
): { month: string; fallbackFrom: string | null; hasAnyBookData: boolean } {
  const currentItem = periods.find((item) => item.month === currentMonth)
  if (currentItem && hasPeriodData(currentItem, isBoss)) {
    return { month: currentMonth, fallbackFrom: null, hasAnyBookData: true }
  }

  const latest = findLatestDataMonth(periods, isBoss, currentMonth)
  if (latest) {
    return {
      month: latest,
      fallbackFrom: latest === currentMonth ? null : currentMonth,
      hasAnyBookData: true,
    }
  }

  return { month: currentMonth, fallbackFrom: null, hasAnyBookData: false }
}

function monthStatusSuffix(
  item: AvailablePeriodItem | undefined,
  isBoss: boolean,
  periodsLoaded: boolean,
): string {
  if (!periodsLoaded) return ''
  if (item?.status === 'closed') return ' · 已结账'
  if ((item?.postedCount ?? 0) > 0) return ' · 已入账'
  if (isBoss && (item?.activeCount ?? 0) > 0) return ' · 待过账'
  return ' · 暂无数据'
}

export function buildReportPeriodOptions(
  periodType: ReportPeriodType,
  periods: AvailablePeriodItem[],
  isBoss: boolean,
  periodsLoaded: boolean,
  now: Date = new Date(),
): ReportPeriodOption[] {
  const periodMap = new Map<string, AvailablePeriodItem>()
  for (const item of periods) {
    periodMap.set(item.month, item)
  }

  if (periodType === 'month') {
    const monthSet = new Set<string>()
    for (let i = 0; i < 12; i++) {
      const d = new Date(now.getFullYear(), now.getMonth() - i, 1)
      monthSet.add(`${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`)
    }
    for (const item of periods) {
      if (/^\d{4}-\d{2}$/.test(item.month) && (hasPeriodData(item, isBoss) || item.status === 'closed')) {
        monthSet.add(item.month)
      }
    }
    return Array.from(monthSet)
      .sort((a, b) => b.localeCompare(a))
      .map((val) => {
        const suffix = monthStatusSuffix(periodMap.get(val), isBoss, periodsLoaded)
        return {
          label: `${formatMonthZh(val)}${suffix}`,
          value: val,
        }
      })
  }

  if (periodType === 'quarter') {
    const options: ReportPeriodOption[] = []
    const currentQuarterIndex = now.getFullYear() * 4 + Math.floor(now.getMonth() / 3)
    for (let i = 0; i < 8; i++) {
      const absoluteQuarter = currentQuarterIndex - i
      const year = Math.floor(absoluteQuarter / 4)
      const quarter = ((absoluteQuarter % 4) + 4) % 4 + 1
      const val = `${year}-Q${quarter}`
      let suffix = ''
      if (periodsLoaded) {
        const startMonth = (quarter - 1) * 3 + 1
        const qMonths = [0, 1, 2].map(
          (offset) => `${year}-${String(startMonth + offset).padStart(2, '0')}`,
        )
        const hasData = qMonths.some((m) => {
          const item = periodMap.get(m)
          return item ? hasPeriodData(item, isBoss) : false
        })
        suffix = hasData ? ' · 有数据' : ' · 暂无数据'
      }
      options.push({
        label: `${year}年第${quarter}季度${suffix}`,
        value: val,
      })
    }
    return options
  }

  const options: ReportPeriodOption[] = []
  const currentYear = now.getFullYear()
  for (let i = 0; i < 5; i++) {
    const year = currentYear - i
    const val = `${year}`
    let suffix = ''
    if (periodsLoaded) {
      const hasData = periods.some(
        (item) => item.month.startsWith(`${year}-`) && hasPeriodData(item, isBoss),
      )
      suffix = hasData ? ' · 有数据' : ' · 暂无数据'
    }
    options.push({
      label: `${year}年度${suffix}`,
      value: val,
    })
  }
  return options
}
