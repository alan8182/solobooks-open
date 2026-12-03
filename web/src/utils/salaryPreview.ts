/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import type { PayrollRates } from '@/api/salary'

const round2 = (n: number) => Math.round(n * 100) / 100

/** 把 0~1 的小数比例格式化为百分比文本（如 0.105 → 10.5%、0.08 → 8%）。 */
export function formatRatePct(rate: number | string | undefined | null): string {
  const num = Number(rate ?? 0)
  if (!Number.isFinite(num) || num <= 0) return '0%'
  const pct = Math.round(num * 10000) / 100
  return `${Number(pct.toFixed(2))}%`
}

/** 简要汇总当前账套的社保与公积金缴纳比例，方便对照申报表/回单核对。 */
export function formatPayrollRatesBrief(
  rates: PayrollRates['rates'] | Record<string, number | string> | null | undefined,
): string {
  if (!rates) return ''
  return (
    `社保 单位 ${formatRatePct(rates.socialCompany)} / 个人 ${formatRatePct(rates.socialPersonal)}` +
    ` · 公积金 单位 ${formatRatePct(rates.housingCompany)} / 个人 ${formatRatePct(rates.housingPersonal)}`
  )
}

export interface EmployeeCostPreview {
  personalSocial: number
  companySocial: number
  socialTotal: number
  personalHousing: number
  companyHousing: number
  housingTotal: number
  personalTotal: number
  companyTotal: number
  preTaxNet: number
  totalCost: number
}

/** 按当前比例与基数试算员工社保、公积金（企+个合计）与税前实发/企业总成本。 */
export function computeEmployeeCostPreview(input: {
  baseSalary: number
  ssBase: number
  hfBase: number | null
  rates: PayrollRates['rates'] | Record<string, number | string>
}): EmployeeCostPreview {
  const base = Math.max(Number(input.baseSalary || 0), 0)
  const ssBase = Math.max(Number(input.ssBase || 0), 0)
  const hfBase = input.hfBase != null
    ? Math.max(Number(input.hfBase || 0), 0)
    : ssBase

  const personalSocial = round2(ssBase * Number(input.rates.socialPersonal || 0))
  const companySocial = round2(ssBase * Number(input.rates.socialCompany || 0))
  const personalHousing = round2(hfBase * Number(input.rates.housingPersonal || 0))
  const companyHousing = round2(hfBase * Number(input.rates.housingCompany || 0))

  const socialTotal = round2(personalSocial + companySocial)
  const housingTotal = round2(personalHousing + companyHousing)
  const personalTotal = round2(personalSocial + personalHousing)
  const companyTotal = round2(companySocial + companyHousing)

  return {
    personalSocial,
    companySocial,
    socialTotal,
    personalHousing,
    companyHousing,
    housingTotal,
    personalTotal,
    companyTotal,
    preTaxNet: round2(base - personalTotal),
    totalCost: round2(base + companyTotal),
  }
}
