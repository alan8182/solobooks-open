/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { defineComponent, h } from 'vue'
import { NMessageProvider } from 'naive-ui'
import RdDeductionTab from '@/pages/rd/components/RdDeductionTab.vue'
import {
  A107012_FIELD_HINTS,
  DEDUCTION_COLUMNS,
  deductionLimitHints,
  isCrossYear,
} from '@/utils/rdDeduction'
import type { RdDeductionSummary } from '@/api/rd'

const sampleSummary: RdDeductionSummary = {
  year: 2026,
  startDate: '2026-01-01',
  endDate: '2026-12-31',
  taxId: '91330100MA20260001',
  companyName: '测试科技有限公司',
  policyBasis: '财税〔2015〕119号；国家税务总局公告2021年第28号',
  warnings: [],
  rows: [
    {
      projectId: 'p1',
      projectCode: 'RD-01',
      projectName: '研发项目一',
      completion: '未结束',
      expenditureType: '费用化',
      personnel: '9000.00',
      directInput: '0.00',
      depreciation: '0.00',
      amortization: '0.00',
      design: '0.00',
      firstFiveSubtotal: '9000.00',
      otherRelated: '2000.00',
      otherRelatedAdjusted: null,
      outsourcedDomestic: '0.00',
      outsourcedDomesticAllowed: '0.00',
      outsourcedOverseas: '0.00',
      outsourcedOverseasAdjusted: null,
      allowedTotal: '9000.00',
    },
  ],
  capitalizedSubtotal: {
    personnel: '0.00',
    directInput: '0.00',
    depreciation: '0.00',
    amortization: '0.00',
    design: '0.00',
    firstFiveSubtotal: '0.00',
    otherRelated: '0.00',
    otherRelatedAdjusted: '0.00',
    outsourcedDomestic: '0.00',
    outsourcedDomesticAllowed: '0.00',
    outsourcedOverseas: '0.00',
    outsourcedOverseasAdjusted: '0.00',
    allowedTotal: '0.00',
  },
  expensedSubtotal: {
    personnel: '9000.00',
    directInput: '0.00',
    depreciation: '0.00',
    amortization: '0.00',
    design: '0.00',
    firstFiveSubtotal: '9000.00',
    otherRelated: '2000.00',
    otherRelatedAdjusted: '1000.00',
    outsourcedDomestic: '0.00',
    outsourcedDomesticAllowed: '0.00',
    outsourcedOverseas: '0.00',
    outsourcedOverseasAdjusted: '0.00',
    allowedTotal: '10000.00',
  },
  otherItems: {
    personnel: '0.00',
    directInput: '0.00',
    depreciation: '0.00',
    amortization: '0.00',
    design: '0.00',
    firstFiveSubtotal: '0.00',
    otherRelated: '0.00',
    otherRelatedAdjusted: '0.00',
    outsourcedDomestic: '0.00',
    outsourcedDomesticAllowed: '0.00',
    outsourcedOverseas: '0.00',
    outsourcedOverseasAdjusted: '0.00',
    allowedTotal: '0.00',
  },
  total: {
    personnel: '9000.00',
    directInput: '0.00',
    depreciation: '0.00',
    amortization: '0.00',
    design: '0.00',
    firstFiveSubtotal: '9000.00',
    otherRelated: '2000.00',
    otherRelatedAdjusted: '1000.00',
    outsourcedDomestic: '0.00',
    outsourcedDomesticAllowed: '0.00',
    outsourcedOverseas: '0.00',
    outsourcedOverseasAdjusted: '0.00',
    allowedTotal: '10000.00',
  },
  limits: {
    otherRelated: { actual: '2000.00', cap: '1000.00', adjusted: '1000.00', isLimited: true },
    overseas: { actual: '0.00', base80: '0.00', cap: '0.00', adjusted: '0.00', isLimited: false },
  },
  projectCount: 1,
}

describe('rdDeduction utils and RdDeductionTab', () => {
  it('DEDUCTION_COLUMNS 覆盖 13 个金额栏次且 isCrossYear 判定准确', () => {
    expect(DEDUCTION_COLUMNS).toHaveLength(13)
    expect(isCrossYear('2025-01-01', '2026-12-31')).toBe(true)
    expect(isCrossYear('2026-01-01', '2026-09-30')).toBe(false)
    expect(A107012_FIELD_HINTS.length).toBeGreaterThan(0)
    const hints = deductionLimitHints(sampleSummary)
    expect(hints.some((text) => text.includes('超过限额'))).toBe(true)
  })

  it('渲染汇总表：费用化行 7.2/8.4 显示为 —，跨年时给出提示', () => {
    const Host = defineComponent({
      props: ['period', 'summary'],
      render() {
        return h(NMessageProvider, null, {
          default: () =>
            h(RdDeductionTab, {
              summary: this.summary,
              loading: false,
              period: this.period,
            }),
        })
      },
    })

    const wrapper = mount(Host, {
      props: {
        period: [new Date('2026-01-01').getTime(), new Date('2026-12-31').getTime()],
        summary: sampleSummary,
      },
    })
    expect(wrapper.text()).toContain('10,000.00')
    expect(wrapper.text()).toContain('91330100MA20260001')
    expect(wrapper.text()).toContain('触及限额')
    const firstRowCells = wrapper.findAll('.deduction-table tbody tr')[0].findAll('td')
    // 7.2 与 8.4 在费用化项目行显示 —
    expect(firstRowCells[12].text()).toBe('—')
    expect(firstRowCells[16].text()).toBe('—')

    const crossWrapper = mount(Host, {
      props: {
        period: [new Date('2025-01-01').getTime(), new Date('2026-12-31').getTime()],
        summary: null,
      },
    })
    expect(crossWrapper.text()).toContain('汇总表按纳税年度计算')
  })
})
