/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { reactive } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import HealthPage from '@/pages/report/health.vue'
import { useWorkspaceViewStore } from '@/stores/workspaceView'
import type { HealthScoreResponse } from '@/api/types'

const harness = vi.hoisted(() => ({
  store: null as any,
  route: { query: { month: '2026-10' } as Record<string, string> },
  push: vi.fn(),
  replace: vi.fn(),
  error: vi.fn(),
  mockResponse: null as HealthScoreResponse | null,
}))

vi.mock('@/stores/entry', () => ({ useEntryStore: () => harness.store }))
vi.mock('vue-router', () => ({
  useRoute: () => harness.route,
  useRouter: () => ({
    push: harness.push,
    replace: harness.replace,
  }),
}))

vi.mock('vue-echarts', () => ({
  default: {
    name: 'VChart',
    template: '<div class="v-chart-mock"></div>',
  },
}))

vi.mock('echarts/core', () => ({
  use: vi.fn(),
}))

vi.mock('@/api/report', () => ({
  getHealthScore: vi.fn(async () => harness.mockResponse),
}))

vi.mock('naive-ui', async (importOriginal) => ({
  ...await importOriginal<typeof import('naive-ui')>(),
  useMessage: () => ({
    error: harness.error,
    warning: vi.fn(),
    success: vi.fn(),
    info: vi.fn(),
  }),
}))

function buildSampleResponse(): HealthScoreResponse {
  return {
    totalScore: 72,
    level: '一般',
    levelCode: 'fair',
    levelLabel: '需关注',
    summary: '账面存量发现股东长期借款挂账，且当月存在未补齐发票，建议优先整改。',
    engineVersion: 'UNIFIED-HEALTH-V2',
    dimensions: {
      accounting_compliance: 85,
      tax_compliance: 65,
      cash_health: 90,
      receivable_payable: 60,
      profit_efficiency: 80,
    },
    dimensionDetails: [
      {
        code: 'accounting_compliance',
        name: '账实相符',
        score: 85,
        weight: 20,
        status: 'warning',
        highlight: '1 笔本月支出尚未补齐合规票据',
        tips: '建议尽快补开发票并在凭证中上传附件',
      },
      {
        code: 'receivable_payable',
        name: '公私边界与往来',
        score: 60,
        weight: 20,
        status: 'danger',
        highlight: '发现股东长期借款挂账',
        tips: '跨年未还可能被视同分红按 20% 征收个税',
      },
    ],
    keyMetrics: [
      { label: '可支撑月数', value: '5.2个月', status: 'pass' },
      { label: '缺票金额', value: '¥3,200.00', status: 'warning' },
    ],
    suggestions: [
      '建议优先归还股东长期借款或补签借款协议',
      '请补齐当月 2 笔支出的合规发票',
    ],
    penalties: [
      {
        id: 'bal-r01',
        code: 'R-01',
        source: 'balance',
        dimensionCode: 'receivable_payable',
        title: '股东长期借款挂账（1221）',
        description: '其他应收款-股东借款余额较高，存在个税视同分红风险。',
        bossTitle: '老板个人从公司拿的钱长期没还',
        bossDescription: '账上挂着 15 万股东借款，跨纳税年度未归还可能被税局视同分红补缴 20% 个税。',
        accountingTitle: 'R-01 其他应收款-股东借款期末余额异常（1221）',
        accountingDescription: '1221 科目借方期末余额 ¥150,000.00，建议核查借款协议及跨年清欠记录。',
        amount: '¥150,000.00',
        estimatedExposure: '潜在个税敞口约 ¥30,000.00（20%）',
        legalBasis: '财税〔2003〕158号',
        deduction: 18,
        severity: 'high',
        actionLabel: '去核对往来',
        targetRoute: '/reports/advance-balances',
        targetRouteAccounting: '/accounting/ledger?account=1221',
      },
      {
        id: 'mon-inv',
        code: 'M-INV',
        source: 'monthly',
        dimensionCode: 'accounting_compliance',
        title: '本月 2 笔支出缺少发票',
        description: '当月 2 笔费用支出未关联合规发票。',
        bossTitle: '本月有 2 笔开销还没拿发票',
        bossDescription: '合计 ¥3,200.00 暂缺发票，年底算所得税时不能抵扣。',
        accountingTitle: '当月无票费用凭证 2 笔（需纳税调增）',
        accountingDescription: '共 2 笔费用类凭证缺失合规发票附件，涉及金额 ¥3,200.00。',
        deduction: 10,
        severity: 'medium',
        actionLabel: '去补录发票',
        targetRoute: '/reports/voucher-audit',
        targetRouteAccounting: '/reports/voucher-audit',
      },
    ],
    taxBureauView: {
      riskLevel: 'high',
      details: '重点关注股东长期借款跨年未还（视同分红风险）与当月无票支出。',
      checkChain: 'R-01 → M-INV',
    },
    bankFunderView: {
      creditLevel: 'medium',
      details: '账面现金跑道尚可，但公私往来挂账会影响银行尽调评分。',
      checkChain: 'R-01',
    },
    passedChecks: [
      {
        code: 'R-04',
        name: '借贷试算平衡核验',
        dimension: 'integrity',
        source: 'balance',
        observed: '期末借贷方发生额及余额完全平衡',
      },
      {
        code: 'M-CASH',
        name: '现金流安全线核验',
        dimension: 'cashflow',
        source: 'monthly',
        observed: '账面资金可支撑 5.2 个月开销',
      },
    ],
    balanceScanSummary: {
      scannedAccounts: 12,
      triggeredCount: 1,
      passedCount: 1,
    },
  }
}

beforeEach(() => {
  const pinia = createPinia()
  setActivePinia(pinia)
  harness.store = reactive({
    activeEntries: [{ id: '1', title: '测试流水', amount: 1000 }],
    fetchEntries: vi.fn(async () => {}),
  })
  harness.mockResponse = buildSampleResponse()
})

afterEach(() => {
  vi.clearAllMocks()
})

describe('HealthPage Dual-View & Unified Engine UX', () => {
  it('renders boss-friendly language, dual perspectives, source filters, interactive dimensions and passed checks in Boss view', async () => {
    const viewStore = useWorkspaceViewStore()
    viewStore.setMode('boss')

    const wrapper = mount(HealthPage, {
      global: { stubs: { VChart: true } },
    })
    await flushPromises()

    // 老板视图标题、返回文案与扫描覆盖度
    expect(wrapper.text()).toContain('企业健康体检')
    expect(wrapper.text()).toContain('返回经营概览')
    expect(wrapper.text()).toContain('已扫描 12 个存量科目')

    // 税局 & 银行双视角卡片存在，但老板视图不展示规则链代号
    expect(wrapper.text()).toContain('税局稽查视角')
    expect(wrapper.text()).toContain('银行 / 资方尽调视角')
    expect(wrapper.text()).not.toContain('命中规则：R-01')

    // 老板大白话文案生效，不暴露会计规则码与法规文号
    expect(wrapper.text()).toContain('老板个人从公司拿的钱长期没还')
    expect(wrapper.text()).toContain('本月有 2 笔开销还没拿发票')
    expect(wrapper.text()).toContain('潜在个税敞口约 ¥30,000.00（20%）')
    expect(wrapper.text()).not.toContain('财税〔2003〕158号')
    expect(wrapper.find('.code-pill').exists()).toBe(false)

    // 已移除重复的底部 AI 财务经理点评卡片
    expect(wrapper.text()).not.toContain('AI 财务经理经营点评')

    // 来源筛选：点击「账面存量」后仅保留 R-01
    const filterButtons = wrapper.findAll('.filter-pill')
    expect(filterButtons).toHaveLength(3)
    await filterButtons[1].trigger('click')
    expect(wrapper.findAll('.penalty-row')).toHaveLength(1)
    expect(wrapper.text()).toContain('老板个人从公司拿的钱长期没还')
    expect(wrapper.text()).not.toContain('本月有 2 笔开销还没拿发票')

    // 恢复「全部」，再点击维度卡片筛选「账实相符」
    await filterButtons[0].trigger('click')
    expect(wrapper.findAll('.penalty-row')).toHaveLength(2)
    const dimCards = wrapper.findAll('.dim-card')
    await dimCards[0].trigger('click')
    expect(wrapper.findAll('.penalty-row')).toHaveLength(1)
    expect(wrapper.text()).toContain('本月有 2 笔开销还没拿发票')

    // 再次点击同一维度卡片取消筛选
    await dimCards[0].trigger('click')
    expect(wrapper.findAll('.penalty-row')).toHaveLength(2)

    // 老板视图点击去核对往来 -> 跳转到老板路由 /reports/advance-balances
    const actionBtn = wrapper.findAll('.penalty-action button')[0]
    await actionBtn.trigger('click')
    expect(harness.push).toHaveBeenCalledWith('/reports/advance-balances')

    // 已通过核验默认折叠，点击展开后显示明细
    expect(wrapper.text()).toContain('已通过的 2 项健康核验')
    expect(wrapper.find('.passed-grid').exists()).toBe(false)
    await wrapper.find('.passed-toggle-btn').trigger('click')
    expect(wrapper.find('.passed-grid').exists()).toBe(true)
    expect(wrapper.text()).toContain('借贷试算平衡核验')
    expect(wrapper.text()).toContain('现金流安全线核验')
  })

  it('switches to Accounting view with rule codes, legal basis, checkChain and accounting drilldown routes', async () => {
    const viewStore = useWorkspaceViewStore()
    viewStore.setMode('accounting')

    const wrapper = mount(HealthPage, {
      global: { stubs: { VChart: true } },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('账套合规体检')
    expect(wrapper.text()).toContain('返回报表中心')
    expect(wrapper.text()).toContain('合规扣分与风险排查台账')
    expect(wrapper.text()).toContain('命中规则：R-01 → M-INV')
    expect(wrapper.text()).toContain('R-01 其他应收款-股东借款期末余额异常（1221）')
    expect(wrapper.text()).toContain('依据：财税〔2003〕158号')
    expect(wrapper.find('.code-pill').text()).toBe('R-01')

    // 会计视图点击去核对往来 -> 跳转到明细账 /accounting/ledger?account=1221
    const actionBtn = wrapper.findAll('.penalty-action button')[0]
    await actionBtn.trigger('click')
    expect(harness.push).toHaveBeenCalledWith('/accounting/ledger?account=1221')

    // 底部一键切回老板视角
    await wrapper.find('.view-switch-footer button').trigger('click')
    expect(viewStore.mode).toBe('boss')
    expect(wrapper.text()).toContain('企业健康体检')
  })
})
