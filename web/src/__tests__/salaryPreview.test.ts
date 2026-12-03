/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'
import {
  computeEmployeeCostPreview,
  formatPayrollRatesBrief,
  formatRatePct,
} from '@/utils/salaryPreview'

describe('salaryPreview helpers', () => {
  const rates = {
    socialCompany: '0.25',
    socialPersonal: '0.105',
    housingCompany: '0.08',
    housingPersonal: '0.08',
  }

  it('formats decimal rates concisely without trailing zeros', () => {
    expect(formatRatePct('0.25')).toBe('25%')
    expect(formatRatePct('0.105')).toBe('10.5%')
    expect(formatRatePct(0.08)).toBe('8%')
    expect(formatRatePct(0)).toBe('0%')
    expect(formatPayrollRatesBrief(rates)).toBe(
      '社保 单位 25% / 个人 10.5% · 公积金 单位 8% / 个人 8%',
    )
  })

  it('splits social security and housing fund totals for bank receipt reconciliation', () => {
    const preview = computeEmployeeCostPreview({
      baseSalary: 5000,
      ssBase: 5122,
      hfBase: 5000,
      rates,
    })

    expect(preview.personalSocial).toBe(537.81)
    expect(preview.companySocial).toBe(1280.5)
    expect(preview.socialTotal).toBe(1818.31)

    expect(preview.personalHousing).toBe(400)
    expect(preview.companyHousing).toBe(400)
    expect(preview.housingTotal).toBe(800)

    expect(preview.personalTotal).toBe(937.81)
    expect(preview.preTaxNet).toBe(4062.19)
    expect(preview.totalCost).toBe(6680.5)
  })

  it('inherits ssBase when hfBase is null and zeros housing fund when hfBase is 0', () => {
    const inherit = computeEmployeeCostPreview({
      baseSalary: 6000,
      ssBase: 5000,
      hfBase: null,
      rates,
    })
    expect(inherit.housingTotal).toBe(800)

    const zeroHf = computeEmployeeCostPreview({
      baseSalary: 6000,
      ssBase: 5000,
      hfBase: 0,
      rates,
    })
    expect(zeroHf.housingTotal).toBe(0)
    expect(zeroHf.personalTotal).toBe(525)
  })
})
