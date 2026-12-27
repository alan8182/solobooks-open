/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { reactive } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import IncomeStatementPage from '@/pages/report/income-statement.vue'
import { useWorkspaceViewStore } from '@/stores/workspaceView'
import type { IncomeStatementResponse } from '@/api/types'

const harness = vi.hoisted(() => ({
  store: null as any,
  route: { query: { month: '2026-12' } as Record<string, string> },
  push: vi.fn(),
  replace: vi.fn(),
  error: vi.fn(),
  mockResponse: null as IncomeStatementResponse | null,
}))

vi.mock('@/stores/entry', () => ({ useEntryStore: () => harness.store }))
vi.mock('vue-router', () => ({
  useRoute: () => harness.route,
  useRouter: () => ({
    push: harness.push,
    replace: harness.replace,
  }),
}))

vi.mock('@/api/report', () => ({
  getIncomeStatement: vi.fn(async () => harness.mockResponse),
}))

vi.mock('naive-ui', async (importOriginal) => ({
  ...await importOriginal<typeof import('naive-ui')>(),
  useMessage: () => ({
    warning: vi.fn(),
    error: harness.error,
    success: vi.fn(),
    info: vi.fn(),
  }),
}))

function buildSampleResponse(overrides?: Partial<IncomeStatementResponse>): IncomeStatementResponse {
  return {
    month: '2026-12',
    viewMode: 'summary',
    basis: 'posting',
    columns: [
      { key: 'current', label: '本月数' },
      { key: 'ytd', label: '本年累计' },
    ],
    rows: [
      { key: 'operating_revenue', label: '一、营业收入', level: 0, values: { current: 15000, ytd: 25000 }, isSubtotal: false },
      { key: 'operating_cost', label: '    减：营业成本', level: 1, values: { current: 3000, ytd: 3000 }, isSubtotal: false },
      { key: 'admin_expenses', label: '    管理费用', level: 1, values: { current: 2000, ytd: 4000 }, isSubtotal: false },
      { key: 'net_profit', label: '四、净利润（净亏损以"－"号填列）', level: 0, values: { current: 10000, ytd: 18000 }, isSubtotal: true },
    ],
    totals: {
      operatingProfit: { current: 10000, ytd: 18000 },
      profitTotal: { current: 10000, ytd: 18000 },
      netProfit: { current: 10000, ytd: 18000 },
    },
    vatSummary: {
      netSales: 15000,
      vatAccrued: 150,
      pendingCitAdjustment: 450,
      pendingCitItems: 1,
    },
    backfillImpact: { count: 0, amount: 0, periods: [] },
    bossBreakdown: {
      compareMonth: '2026-11',
      summary: {
        revenue: 15000,
        otherIncome: 0,
        totalIncome: 15000,
        directCost: 3000,
        grossProfit: 12000,
        grossMarginPercent: 80,
        operatingExpense: 2000,
        taxExpense: 0,
        nonOperatingExpense: 0,
        expenseAndTax: 2000,
        totalExpense: 5000,
        netProfit: 10000,
        netMarginPercent: 66.7,
        hasDirectCost: true,
        prevRevenue: 10000,
        prevDirectCost: 0,
        prevGrossProfit: 10000,
        prevExpenseAndTax: 2000,
        prevTotalExpense: 2000,
        prevNetProfit: 8000,
        revenueChangePercent: 50,
        expenseChangePercent: 150,
        netProfitChangePercent: 25,
        ytdRevenue: 25000,
        ytdOtherIncome: 0,
        ytdDirectCost: 3000,
        ytdGrossProfit: 22000,
        ytdOperatingExpense: 4000,
        ytdTaxExpense: 0,
        ytdExpenseAndTax: 4000,
        ytdTotalExpense: 7000,
        ytdNetProfit: 18000,
      },
      groups: {
        income: [
          {
            key: 'income:技术服务',
            name: '技术服务',
            currentAmount: 15000,
            prevAmount: 10000,
            changePercent: 50,
            ytdAmount: 25000,
            sharePercent: 100,
            values: { current: 15000, ytd: 25000 },
            accountCode: '5001001',
            accountName: '主营业务收入-技术服务',
            entryCount: 2,
          },
        ],
        directCost: [
          {
            key: 'directCost:外包交付成本',
            name: '外包交付成本',
            currentAmount: 3000,
            prevAmount: 0,
            changePercent: null,
            ytdAmount: 3000,
            sharePercent: 100,
            values: { current: 3000, ytd: 3000 },
            accountCode: '5401',
            accountName: '主营业务成本',
            entryCount: 1,
          },
        ],
        operatingExpense: [
          {
            key: 'operatingExpense:云服务与软件',
            name: '云服务与软件',
            currentAmount: 1200,
            prevAmount: 0,
            changePercent: null,
            ytdAmount: 1200,
            sharePercent: 60,
            values: { current: 1200, ytd: 1200 },
            accountCode: '5602',
            accountName: '管理费用',
            entryCount: 1,
          },
          {
            key: 'operatingExpense:办公费',
            name: '办公费',
            currentAmount: 800,
            prevAmount: 2000,
            changePercent: -60,
            ytdAmount: 2800,
            sharePercent: 40,
            values: { current: 800, ytd: 2800 },
            accountCode: '5602004',
            accountName: '管理费用-办公费',
            entryCount: 1,
          },
        ],
        taxAndOther: [],
      },
    },
    ...overrides,
  }
}

beforeEach(() => {
  const pinia = createPinia()
  setActivePinia(pinia)
  harness.store = reactive({
    activeEntries: [{ id: '1', title: '收入', amount: 15000 }],
    fetchEntries: vi.fn(async () => {}),
  })
  harness.mockResponse = buildSampleResponse()
})

afterEach(() => {
  vi.clearAllMocks()
})

describe('IncomeStatementPage Dual-View (Boss 赚亏明细 vs Accounting 法定利润表)', () => {
  it('renders 赚亏明细 with 4-stage funnel, category breakdown, bottom tax reminder and no top accounting banners in Boss view', async () => {
    const viewStore = useWorkspaceViewStore()
    viewStore.setMode('boss')

    const wrapper = mount(IncomeStatementPage)
    await flushPromises()

    expect(wrapper.find('[data-testid="boss-income-title"]').text()).toBe('赚亏明细')
    expect(wrapper.find('[data-testid="vat-summary-strip"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('去会计黑话')
    expect(wrapper.text()).not.toContain('小企业会计准则利润表')

    // 4 步盈利漏斗（含直接成本与毛利）
    expect(wrapper.find('[data-testid="funnel-4-stage"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="funnel-3-stage"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('毛利率 80.0%')
    expect(wrapper.text()).toContain('净利率 66.7%')
    expect(wrapper.text()).toContain('较11月 +50.0%')

    // 业务分类拆解（不再全部黑盒塞进管理费用）
    expect(wrapper.text()).toContain('技术服务')
    expect(wrapper.text()).toContain('外包交付成本')
    expect(wrapper.text()).toContain('云服务与软件')
    expect(wrapper.text()).toContain('办公费')
    expect(wrapper.text()).toContain('-60.0%')

    // 底部税务提醒与会计视图切换入口
    expect(wrapper.find('[data-testid="boss-tax-reminder"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('待纳税调整')

    await wrapper.find('[data-testid="switch-to-accounting-btn"]').trigger('click')
    await flushPromises()
    expect(viewStore.isAccounting).toBe(true)
  })

  it('switches to 3-stage funnel when direct cost is zero and hides tax reminder when no pending adjustment', async () => {
    const viewStore = useWorkspaceViewStore()
    viewStore.setMode('boss')

    const sample = buildSampleResponse({
      vatSummary: { netSales: 15000, vatAccrued: 0, pendingCitAdjustment: 0, pendingCitItems: 0 },
    })
    sample.bossBreakdown!.summary.hasDirectCost = false
    sample.bossBreakdown!.summary.directCost = 0
    sample.bossBreakdown!.groups.directCost = []
    harness.mockResponse = sample

    const wrapper = mount(IncomeStatementPage)
    await flushPromises()

    expect(wrapper.find('[data-testid="funnel-3-stage"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="funnel-4-stage"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="boss-tax-reminder"]').exists()).toBe(false)
  })

  it('renders full statutory income statement and VAT strip in Accounting view', async () => {
    const viewStore = useWorkspaceViewStore()
    viewStore.setMode('accounting')

    const wrapper = mount(IncomeStatementPage)
    await flushPromises()

    expect(wrapper.find('[data-testid="accounting-income-title"]').text()).toBe('利润表')
    expect(wrapper.find('[data-testid="vat-summary-strip"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="accounting-income-table"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('编制基础：小企业会计准则')
    expect(wrapper.find('[data-testid="boss-funnel-card"]').exists()).toBe(false)
  })
})
