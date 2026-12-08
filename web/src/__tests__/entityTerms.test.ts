/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'
import {
  getEntityTerms,
  isIndividualBusinessType,
  isNonLtdEntityType,
  mapEquityRowLabel,
  normalizeFrontendEntityType,
} from '@/utils/entityTerms'

describe('entityTerms 主体术语映射', () => {
  it('未知或空主体一律兜底为 ltd，保留有限责任公司全部原词', () => {
    expect(normalizeFrontendEntityType(undefined)).toBe('ltd')
    expect(normalizeFrontendEntityType('')).toBe('ltd')
    expect(normalizeFrontendEntityType('有限责任公司')).toBe('ltd')
    expect(isNonLtdEntityType('有限责任公司')).toBe(false)

    const terms = getEntityTerms('有限责任公司')
    expect(terms.ownerRole).toBe('股东')
    expect(terms.paidInCapital).toBe('实收资本（或股本）')
    expect(terms.hasSurplusReserve).toBe(true)
    expect(mapEquityRowLabel('paid_in_capital', '实收资本（或股本）', '有限责任公司')).toBe('实收资本（或股本）')
    expect(mapEquityRowLabel('surplus_reserve', '盈余公积', '有限责任公司')).toBe('盈余公积')
  })

  it('个体工商户与个人独资企业映射亲和术语并标注盈余公积不适用', () => {
    expect(normalizeFrontendEntityType('个体工商户')).toBe('individual_business')
    expect(normalizeFrontendEntityType('个人独资企业')).toBe('sole_proprietorship')
    expect(isNonLtdEntityType('个体工商户')).toBe(true)
    expect(isIndividualBusinessType('个体工商户')).toBe(true)
    expect(isIndividualBusinessType('个人独资企业')).toBe(false)

    const indTerms = getEntityTerms('个体工商户')
    expect(indTerms.ownerRole).toBe('经营者')
    expect(indTerms.paidInCapital).toBe('业主投资（实收资本）')
    expect(indTerms.ownerDraw).toBe('业主提款')
    expect(indTerms.incomeTax).toBe('经营所得个人所得税')
    expect(indTerms.hasSurplusReserve).toBe(false)

    const spTerms = getEntityTerms('个人独资企业')
    expect(spTerms.ownerRole).toBe('投资人')
    expect(mapEquityRowLabel('paid_in_capital', '实收资本（或股本）', '个人独资企业')).toBe('业主投资（实收资本）')
    expect(mapEquityRowLabel('surplus_reserve', '盈余公积', '个体工商户')).toBe('盈余公积（不适用）')
    expect(mapEquityRowLabel('retained_earnings', '未分配利润', '个体工商户')).toBe('未分配利润')
  })
})
