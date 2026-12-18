/**
 * Copyright (c) 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'
import {
  detectInvoicePreset,
  getPresetRange,
  getPreviousQuarterRange,
  getQuarterRange,
  resolveInvoiceDefaultPeriod,
} from '@/utils/invoicePeriod'

describe('invoicePeriod', () => {
  it('计算自然季度区间，含跨年', () => {
    expect(getQuarterRange('2026-12')).toEqual(['2026-10', '2026-12'])
    expect(getQuarterRange('2026-02')).toEqual(['2026-01', '2026-03'])
    expect(getQuarterRange('2026-01')).toEqual(['2026-01', '2026-03'])
  })

  it('上一季度同步跨年：Q1 的上季是去年 Q4', () => {
    expect(getPreviousQuarterRange('2026-12')).toEqual(['2026-07', '2026-09'])
    expect(getPreviousQuarterRange('2026-02')).toEqual(['2025-10', '2025-12'])
  })

  it('识别本季/上季/本月/上月与自定义期间', () => {
    expect(detectInvoicePreset('2026-12', '2026-10', '2026-12')).toBe('thisQuarter')
    expect(detectInvoicePreset('2026-12', '2026-07', '2026-09')).toBe('lastQuarter')
    expect(detectInvoicePreset('2026-12', '2026-12', '2026-12')).toBe('thisMonth')
    expect(detectInvoicePreset('2026-12', '2026-11', '2026-11')).toBe('lastMonth')
    expect(detectInvoicePreset('2026-12', '2026-10', '2026-11')).toBe('custom')
  })

  it('本季有数据默认本季', () => {
    expect(resolveInvoiceDefaultPeriod('2026-12', true)).toEqual({
      range: { from: '2026-10', to: '2026-12' },
      preset: 'thisQuarter',
      fellBack: false,
    })
  })

  it('本季无数据只回退一季到上季', () => {
    expect(resolveInvoiceDefaultPeriod('2026-02', false)).toEqual({
      range: { from: '2025-10', to: '2025-12' },
      preset: 'lastQuarter',
      fellBack: true,
    })
    expect(getPresetRange('lastQuarter', '2026-02')).toEqual({ from: '2025-10', to: '2025-12' })
  })
})
