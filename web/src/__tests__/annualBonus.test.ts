/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'
import {
  ANNUAL_BONUS_BLIND_SPOTS,
  annualBonusStatusMeta,
  calcSeparateBonusTax,
  computeAnnualBonusTotals,
  detectBonusBlindSpot,
} from '@/utils/annualBonus'

describe('annualBonus helpers', () => {
  it('calculates 7-tier separate annual bonus tax at exact thresholds', () => {
    expect(calcSeparateBonusTax(0)).toEqual({ tax: 0, rate: 0, quickDeduction: 0, net: 0 })

    // 36,000 -> 3%
    expect(calcSeparateBonusTax(36000)).toEqual({
      tax: 1080,
      rate: 0.03,
      quickDeduction: 0,
      net: 34920,
    })

    // 36,000.01 -> jumps to 10% bracket (-210)
    expect(calcSeparateBonusTax(36000.01)).toEqual({
      tax: 3390,
      rate: 0.1,
      quickDeduction: 210,
      net: 32610.01,
    })

    // 144,000 -> 10% (-210) = 14190
    expect(calcSeparateBonusTax(144000)).toEqual({
      tax: 14190,
      rate: 0.1,
      quickDeduction: 210,
      net: 129810,
    })

    // 144,000.01 -> 20% (-1410)
    expect(calcSeparateBonusTax(144000.01).rate).toBe(0.2)
  })

  it('detects all 6 blind-spot jump brackets and ignores safe amounts', () => {
    expect(ANNUAL_BONUS_BLIND_SPOTS).toHaveLength(6)

    const cases: Array<[number, number]> = [
      [37000, 36000],
      [150000, 144000],
      [310000, 300000],
      [430000, 420000],
      [680000, 660000],
      [1000000, 960000],
    ]
    for (const [bonus, target] of cases) {
      const alert = detectBonusBlindSpot(bonus)
      expect(alert, `expected blind spot for ${bonus}`).not.toBeNull()
      expect(alert!.safeTarget).toBe(target)
      expect(alert!.extraNetGain).toBeGreaterThan(0)
      expect(alert!.companySaving).toBeGreaterThan(0)
    }

    expect(detectBonusBlindSpot(36000)).toBeNull()
    expect(detectBonusBlindSpot(40000)).toBeNull()
    expect(detectBonusBlindSpot(144000)).toBeNull()
    expect(detectBonusBlindSpot(170000)).toBeNull()
  })

  it('computes totals and boss/accountant status labels', () => {
    const totals = computeAnnualBonusTotals([
      { bonus_amount: '36000.00', personal_tax: '1080.00', net_amount: '34920.00' },
      { bonus_amount: 0, personal_tax: 0, net_amount: 0 },
      { bonus_amount: 10000, personal_tax: 250, net_amount: 9750 },
    ])
    expect(totals).toEqual({
      count: 3,
      positiveCount: 2,
      totalBonus: 46000,
      totalTax: 1330,
      totalNet: 44670,
    })

    expect(annualBonusStatusMeta('accrued', true).text).toBe('已确认（待发放）')
    expect(annualBonusStatusMeta('accrued', false).text).toBe('已计提记账')
    expect(annualBonusStatusMeta('paid', true).text).toBe('已发放完结')
  })
})
