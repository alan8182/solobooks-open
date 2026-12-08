/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'
import {
  buildReportPeriodOptions,
  formatMonthZh,
  resolveDefaultReportMonth,
} from '@/utils/reportPeriod'
import type { AvailablePeriodItem } from '@/api/accounting'

describe('reportPeriod utilities', () => {
  it('formats YYYY-MM into Chinese year-month label', () => {
    expect(formatMonthZh('2026-11')).toBe('2026年11月')
    expect(formatMonthZh('2026-03')).toBe('2026年3月')
  })

  it('falls back from empty current month to latest month with data', () => {
    const periods: AvailablePeriodItem[] = [
      { month: '2026-12', status: null, postedCount: 0, activeCount: 0 },
      { month: '2026-11', status: 'open', postedCount: 5, activeCount: 5 },
      { month: '2026-10', status: 'closed', postedCount: 12, activeCount: 12 },
    ]
    expect(resolveDefaultReportMonth('2026-12', periods, true)).toEqual({
      month: '2026-11',
      fallbackFrom: '2026-12',
      hasAnyBookData: true,
    })
  })

  it('stays on current month when current month already has data', () => {
    const periods: AvailablePeriodItem[] = [
      { month: '2026-12', status: 'open', postedCount: 2, activeCount: 2 },
      { month: '2026-11', status: 'closed', postedCount: 10, activeCount: 10 },
    ]
    expect(resolveDefaultReportMonth('2026-12', periods, false)).toEqual({
      month: '2026-12',
      fallbackFrom: null,
      hasAnyBookData: true,
    })
  })

  it('treats draft-only month as having data in boss view but not accountant view', () => {
    const periods: AvailablePeriodItem[] = [
      { month: '2026-12', status: null, postedCount: 0, activeCount: 3 },
      { month: '2026-11', status: 'closed', postedCount: 8, activeCount: 8 },
    ]
    expect(resolveDefaultReportMonth('2026-12', periods, true)).toEqual({
      month: '2026-12',
      fallbackFrom: null,
      hasAnyBookData: true,
    })
    expect(resolveDefaultReportMonth('2026-12', periods, false)).toEqual({
      month: '2026-11',
      fallbackFrom: '2026-12',
      hasAnyBookData: true,
    })
  })

  it('reports hasAnyBookData=false for a brand-new book with no entries', () => {
    const periods: AvailablePeriodItem[] = []
    expect(resolveDefaultReportMonth('2026-12', periods, true)).toEqual({
      month: '2026-12',
      fallbackFrom: null,
      hasAnyBookData: false,
    })
  })

  it('annotates month, quarter, and year options with status suffixes when loaded', () => {
    const periods: AvailablePeriodItem[] = [
      { month: '2026-12', status: null, postedCount: 0, activeCount: 1 },
      { month: '2026-11', status: 'open', postedCount: 4, activeCount: 4 },
      { month: '2026-10', status: 'closed', postedCount: 9, activeCount: 9 },
    ]
    const now = new Date(2026, 11, 4)

    const bossMonths = buildReportPeriodOptions('month', periods, true, true, now)
    expect(bossMonths[0]).toEqual({ label: '2026年12月 · 待过账', value: '2026-12' })
    expect(bossMonths[1]).toEqual({ label: '2026年11月 · 已入账', value: '2026-11' })
    expect(bossMonths[2]).toEqual({ label: '2026年10月 · 已结账', value: '2026-10' })
    expect(bossMonths[3]).toEqual({ label: '2026年9月 · 暂无数据', value: '2026-09' })

    const accountantMonths = buildReportPeriodOptions('month', periods, false, true, now)
    expect(accountantMonths[0]).toEqual({ label: '2026年12月 · 暂无数据', value: '2026-12' })

    const quarters = buildReportPeriodOptions('quarter', periods, false, true, now)
    expect(quarters[0]).toEqual({ label: '2026年第4季度 · 有数据', value: '2026-Q4' })
    expect(quarters[1]).toEqual({ label: '2026年第3季度 · 暂无数据', value: '2026-Q3' })

    const years = buildReportPeriodOptions('year', periods, false, true, now)
    expect(years[0]).toEqual({ label: '2026年度 · 有数据', value: '2026' })
    expect(years[1]).toEqual({ label: '2025年度 · 暂无数据', value: '2025' })

    const unloaded = buildReportPeriodOptions('month', [], true, false, now)
    expect(unloaded[0]).toEqual({ label: '2026年12月', value: '2026-12' })
  })
})
