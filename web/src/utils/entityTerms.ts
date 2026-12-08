/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

/**
 * 主体类型归一化与轻量术语映射（唯一前端真相源，对应 AGENTS.md A3）。
 *
 * 底层《小企业会计准则》科目编码（3001/3101/3104 等）不变，
 * 仅在界面展示层对个体工商户与个人独资企业做亲和术语映射；
 * 有限责任公司（及缺失/未知兜底）100% 保留原有措辞。
 */

export type NormalizedEntityType = 'ltd' | 'sole_proprietorship' | 'individual_business'

const ALIASES: Record<string, NormalizedEntityType> = {
  有限责任公司: 'ltd',
  有限公司: 'ltd',
  ltd: 'ltd',
  llc: 'ltd',
  company: 'ltd',
  个人独资企业: 'sole_proprietorship',
  个人独资: 'sole_proprietorship',
  sole_proprietorship: 'sole_proprietorship',
  sole: 'sole_proprietorship',
  个体工商户: 'individual_business',
  个体户: 'individual_business',
  individual_business: 'individual_business',
  individual: 'individual_business',
  self_employed: 'individual_business',
}

export function normalizeFrontendEntityType(raw?: string | null): NormalizedEntityType {
  const text = String(raw || '').trim()
  if (!text) return 'ltd'
  return ALIASES[text] ?? ALIASES[text.toLowerCase()] ?? 'ltd'
}

export function isNonLtdEntityType(raw?: string | null): boolean {
  return normalizeFrontendEntityType(raw) !== 'ltd'
}

export function isIndividualBusinessType(raw?: string | null): boolean {
  return normalizeFrontendEntityType(raw) === 'individual_business'
}

export interface EntityTerms {
  entityType: NormalizedEntityType
  isNonLtd: boolean
  ownerRole: string
  ownerTitle: string
  paidInCapital: string
  ownerDraw: string
  ownerAdvance: string
  incomeTax: string
  hasSurplusReserve: boolean
  equitySubtitle: string
}

export function getEntityTerms(raw?: string | null): EntityTerms {
  const et = normalizeFrontendEntityType(raw)
  if (et === 'ltd') {
    return {
      entityType: 'ltd',
      isNonLtd: false,
      ownerRole: '股东',
      ownerTitle: '股东档案',
      paidInCapital: '实收资本（或股本）',
      ownerDraw: '股东取现',
      ownerAdvance: '股东垫付',
      incomeTax: '企业所得税',
      hasSurplusReserve: true,
      equitySubtitle: '小企业会计准则简化年度口径：实收资本 / 资本公积 / 盈余公积 / 未分配利润（含本年利润）',
    }
  }
  const ownerRole = et === 'individual_business' ? '经营者' : '投资人'
  return {
    entityType: et,
    isNonLtd: true,
    ownerRole,
    ownerTitle: '经营者 / 投资人档案',
    paidInCapital: '业主投资（实收资本）',
    ownerDraw: '业主提款',
    ownerAdvance: '业主垫付',
    incomeTax: '经营所得个人所得税',
    hasSurplusReserve: false,
    equitySubtitle: '小企业会计准则简化年度口径：业主投资 / 资本公积 / 未分配利润（个体户/个独无需计提法定盈余公积）',
  }
}

export function mapEquityRowLabel(
  rowKey: string,
  defaultLabel: string,
  rawEntityType?: string | null,
): string {
  const terms = getEntityTerms(rawEntityType)
  if (!terms.isNonLtd) return defaultLabel
  if (rowKey === 'paid_in_capital') return terms.paidInCapital
  if (rowKey === 'surplus_reserve') return '盈余公积（不适用）'
  return defaultLabel
}
