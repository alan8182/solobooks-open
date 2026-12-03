/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

export interface BonusBracket {
  upperMonthly: number | null
  rate: number
  quickDeduction: number
}

/** 全年一次性奖金单独计税月度换算税率表（÷12 对照） */
export const ANNUAL_BONUS_MONTHLY_BRACKETS: readonly BonusBracket[] = [
  { upperMonthly: 3000, rate: 0.03, quickDeduction: 0 },
  { upperMonthly: 12000, rate: 0.10, quickDeduction: 210 },
  { upperMonthly: 25000, rate: 0.20, quickDeduction: 1410 },
  { upperMonthly: 35000, rate: 0.25, quickDeduction: 2660 },
  { upperMonthly: 55000, rate: 0.30, quickDeduction: 4410 },
  { upperMonthly: 80000, rate: 0.35, quickDeduction: 7160 },
  { upperMonthly: null, rate: 0.45, quickDeduction: 15160 },
]

export interface BonusBlindSpotInterval {
  low: number
  high: number
  safeTarget: number
}

/** 年终奖单独计税 6 大跳档盲区（在此区间内多发反而税后到手更少） */
export const ANNUAL_BONUS_BLIND_SPOTS: readonly BonusBlindSpotInterval[] = [
  { low: 36000, high: 38566.67, safeTarget: 36000 },
  { low: 144000, high: 160500, safeTarget: 144000 },
  { low: 300000, high: 318333.33, safeTarget: 300000 },
  { low: 420000, high: 447500, safeTarget: 420000 },
  { low: 660000, high: 706538.46, safeTarget: 660000 },
  { low: 960000, high: 1120000, safeTarget: 960000 },
]

export interface BonusBlindSpotAlert {
  safeTarget: number
  currentNet: number
  safeNet: number
  extraNetGain: number
  companySaving: number
}

function round2(n: number): number {
  return Math.round((Number(n) || 0) * 100) / 100
}

export interface SeparateBonusTaxResult {
  tax: number
  rate: number
  quickDeduction: number
  net: number
}

/** 按全年一次性奖金单独计税口径即时试算 */
export function calcSeparateBonusTax(bonusAmount: number): SeparateBonusTaxResult {
  const bonus = round2(Math.max(Number(bonusAmount) || 0, 0))
  if (bonus <= 0) {
    return { tax: 0, rate: 0, quickDeduction: 0, net: 0 }
  }
  const monthlyAvg = bonus / 12
  for (const bracket of ANNUAL_BONUS_MONTHLY_BRACKETS) {
    if (bracket.upperMonthly === null || monthlyAvg <= bracket.upperMonthly + 1e-12) {
      const tax = Math.max(round2(bonus * bracket.rate - bracket.quickDeduction), 0)
      return {
        tax,
        rate: bracket.rate,
        quickDeduction: bracket.quickDeduction,
        net: round2(bonus - tax),
      }
    }
  }
  return { tax: 0, rate: 0, quickDeduction: 0, net: bonus }
}

/** 检测是否落入「多发反而少拿」的单独计税跳档盲区 */
export function detectBonusBlindSpot(bonusAmount: number): BonusBlindSpotAlert | null {
  const bonus = round2(Math.max(Number(bonusAmount) || 0, 0))
  if (bonus <= 0) return null
  const current = calcSeparateBonusTax(bonus)
  for (const item of ANNUAL_BONUS_BLIND_SPOTS) {
    if (bonus > item.low && bonus <= item.high) {
      const safe = calcSeparateBonusTax(item.safeTarget)
      if (safe.net > current.net) {
        return {
          safeTarget: item.safeTarget,
          currentNet: current.net,
          safeNet: safe.net,
          extraNetGain: round2(safe.net - current.net),
          companySaving: round2(bonus - item.safeTarget),
        }
      }
    }
  }
  return null
}

export interface AnnualBonusTotals {
  count: number
  positiveCount: number
  totalBonus: number
  totalTax: number
  totalNet: number
}

export function computeAnnualBonusTotals(
  records: Array<{ bonus_amount?: number | string; personal_tax?: number | string; net_amount?: number | string }>,
): AnnualBonusTotals {
  let bonus = 0
  let tax = 0
  let net = 0
  let positiveCount = 0
  for (const row of records || []) {
    const b = Number(row.bonus_amount || 0)
    const t = Number(row.personal_tax || 0)
    const n = Number(row.net_amount ?? Math.max(b - t, 0))
    if (b > 0) positiveCount += 1
    bonus += b
    tax += t
    net += n
  }
  return {
    count: records?.length || 0,
    positiveCount,
    totalBonus: round2(bonus),
    totalTax: round2(tax),
    totalNet: round2(net),
  }
}

export function annualBonusStatusMeta(
  status: string | undefined,
  isBoss: boolean,
): { cls: string; icon: string; text: string } {
  switch (status) {
    case 'paid':
      return { cls: 'pill-paid', icon: 'ri-checkbox-circle-line', text: isBoss ? '已发放完结' : '已发放记账' }
    case 'accrued':
      return { cls: 'pill-accrued', icon: 'ri-time-line', text: isBoss ? '已确认（待发放）' : '已计提记账' }
    case 'pending_review':
      return { cls: 'pill-pending', icon: 'ri-shield-flash-line', text: '待复核' }
    default:
      return { cls: 'pill-draft', icon: 'ri-draft-line', text: isBoss ? '草稿（待确认）' : '草稿（待计提）' }
  }
}
