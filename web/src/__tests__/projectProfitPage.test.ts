/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { defineComponent, h } from 'vue'
import { useAggregationStore } from '@/stores/aggregation'
import { useWorkspaceViewStore } from '@/stores/workspaceView'

const hMock = vi.hoisted(() => ({
  getReport: vi.fn(),
  getMemberLines: vi.fn(),
  getMeta: vi.fn(),
  listDimensions: vi.fn(),
  push: vi.fn(),
  msgSuccess: vi.fn(),
  msgError: vi.fn(),
  saveWorkbook: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: hMock.push }),
  useRoute: () => ({ query: {} }),
}))

vi.mock('@/utils/export', () => ({
  saveWorkbook: hMock.saveWorkbook,
}))

vi.mock('@/api/aggregation', () => ({
  getAggregationMeta: hMock.getMeta,
  listDimensions: hMock.listDimensions,
  getAggregationReport: hMock.getReport,
  getMemberReportLines: hMock.getMemberLines,
}))

vi.mock('naive-ui', async () => {
  const actual = await vi.importActual<typeof import('naive-ui')>('naive-ui')
  const DrawerStub = defineComponent({
    name: 'NDrawer',
    props: { show: Boolean },
    setup(props, { slots }) {
      return () => (props.show ? h('div', { class: 'mock-drawer' }, slots.default?.()) : null)
    },
  })
  const DrawerContentStub = defineComponent({
    name: 'NDrawerContent',
    setup(_, { slots }) {
      return () =>
        h('div', { class: 'mock-drawer-content' }, [
          slots.header?.(),
          slots.default?.(),
          slots.footer?.(),
        ])
    },
  })
  return {
    ...actual,
    NDrawer: DrawerStub,
    NDrawerContent: DrawerContentStub,
    useMessage: () => ({
      success: hMock.msgSuccess,
      error: hMock.msgError,
      warning: vi.fn(),
      info: vi.fn(),
    }),
  }
})

import ReportPage from '@/pages/aggregation/report.vue'

function makeBossReport(overrides: Record<string, unknown> = {}) {
  return {
    dimensionId: 'dim-proj',
    dimensionCode: 'project',
    dimensionName: '项目',
    basis: 'period',
    start: '2026-01-01',
    end: '2026-12-31',
    scopePrefixes: ['5', '6'],
    items: [
      {
        memberId: 'm-loss',
        code: 'P-LOSS',
        name: '政企定制项目',
        status: 'active',
        allocatedAmount: 150,
        allocatedLineCount: 2,
        revenue: 200,
        cost: 350,
        profit: -150,
        marginPercent: -75,
        incomeCount: 1,
        costCount: 1,
      },
      {
        memberId: 'm-win',
        code: 'P-WIN',
        name: '智慧园区项目',
        status: 'active',
        allocatedAmount: -600,
        allocatedLineCount: 2,
        revenue: 1000,
        cost: 400,
        profit: 600,
        marginPercent: 60,
        incomeCount: 1,
        costCount: 1,
      },
    ],
    totals: {
      lineAmount: -300,
      allocatedAmount: -450,
      unassignedAmount: 150,
      balanced: true,
      allocatedLineCount: 4,
      partialLineCount: 0,
      unallocatedLineCount: 1,
      lineCount: 5,
      totalRevenue: 1200,
      totalCost: 750,
      totalProfit: 450,
      profitMarginPercent: 37.5,
      unassignedRevenue: 0,
      unassignedCost: 150,
      unassignedProfit: -150,
      profitableCount: 1,
      lossCount: 1,
    },
    ...overrides,
  }
}

async function mountBossPage(hasDim = true) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const viewStore = useWorkspaceViewStore(pinia)
  viewStore.setMode('boss')

  hMock.getMeta.mockResolvedValue({
    kinds: [{ value: 'project', label: '项目' }],
    methods: [{ value: 'direct', label: '直接归属' }],
    memberStatuses: [
      { value: 'active', label: '启用' },
      { value: 'archived', label: '已归档' },
    ],
  })
  hMock.listDimensions.mockResolvedValue(
    hasDim
      ? [{ id: 'dim-proj', code: 'project', name: '项目', kind: 'project', status: 'active' }]
      : [],
  )

  const wrapper = mount(ReportPage, {
    global: {
      plugins: [pinia],
      stubs: {
        DimensionPicker: { template: '<div class="dim-picker-stub" />' },
      },
    },
  })
  await flushPromises()
  return { wrapper, pinia, viewStore, aggStore: useAggregationStore(pinia) }
}

beforeEach(() => {
  vi.clearAllMocks()
  hMock.getReport.mockResolvedValue(makeBossReport())
  hMock.getMemberLines.mockResolvedValue({
    member: { id: 'm-win', code: 'P-WIN', name: '智慧园区项目', status: 'active' },
    summary: {
      revenue: 1000,
      cost: 400,
      profit: 600,
      marginPercent: 60,
      incomeCount: 1,
      costCount: 1,
    },
    items: [
      {
        entryId: 'e1',
        lineId: 'l1',
        voucherNo: '记-001',
        occurredOn: '2026-10-18',
        periodStart: '2026-10-01',
        summary: '园区一期收款',
        accountCode: '5001',
        accountName: '主营业务收入',
        nature: 'income',
        amount: 1000,
        allocationRate: '1.00',
        allocationMethod: 'direct',
        allocationBasis: null,
      },
      {
        entryId: 'e2',
        lineId: 'l2',
        voucherNo: '记-002',
        occurredOn: '2026-10-15',
        periodStart: '2026-10-01',
        summary: '园区实施人工',
        accountCode: '5602001',
        accountName: '管理人员职工薪酬',
        nature: 'cost',
        amount: 400,
        allocationRate: '1.00',
        allocationMethod: 'direct',
        allocationBasis: '按工时',
      },
    ],
  })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('Boss View 项目利润页面', () => {
  it('auto-loads on mount and renders 4 business KPI cards without accounting jargon', async () => {
    const { wrapper } = await mountBossPage(true)

    expect(hMock.getReport).toHaveBeenCalledTimes(1)
    const text = wrapper.text()
    expect(text).toContain('项目利润')
    expect(text).toContain('已归属项目收入')
    expect(text).toContain('已归属项目支出')
    expect(text).toContain('项目净贡献')
    expect(text).toContain('盈利 / 亏损项目')
    expect(text).toContain('37.5%')
    // 隐藏会计筛选字段
    expect(text).not.toContain('科目前缀预设')
    expect(text).not.toContain('按业务日期')
  })

  it('sorts projects by profit descending with signed amounts', async () => {
    const { wrapper } = await mountBossPage(true)

    const rows = wrapper.findAll('tbody tr.clickable-row')
    expect(rows).toHaveLength(2)
    // 盈利项目排第一，亏损项目排第二
    expect(rows[0].text()).toContain('智慧园区项目')
    expect(rows[0].text()).toContain('+¥600.00')
    expect(rows[0].text()).toContain('60.0%')
    expect(rows[1].text()).toContain('政企定制项目')
    expect(rows[1].text()).toContain('-¥150.00')
    expect(rows[1].text()).toContain('-75.0%')
  })

  it('displays unassigned banner when unallocated lines exist', async () => {
    const { wrapper } = await mountBossPage(true)

    expect(wrapper.find('.unassigned-banner').exists()).toBe(true)
    expect(wrapper.text()).toContain('本期还有 1 笔收支未归属到具体项目')
    expect(wrapper.text()).toContain('去分配归属')
  })

  it('opens detail drawer and loads member lines on project row click', async () => {
    const { wrapper } = await mountBossPage(true)

    const firstRow = wrapper.find('tbody tr.clickable-row')
    await firstRow.trigger('click')
    await flushPromises()

    expect(hMock.getMemberLines).toHaveBeenCalledTimes(1)
    expect(hMock.getMemberLines.mock.calls[0][0]).toMatchObject({
      dimensionId: 'dim-proj',
      memberId: 'm-win',
    })
    const drawer = wrapper.find('.mock-drawer')
    expect(drawer.exists()).toBe(true)
    expect(drawer.text()).toContain('园区一期收款')
    expect(drawer.text()).toContain('园区实施人工')
    expect(drawer.text()).toContain('按工时')
  })

  it('shows clean empty state without table when no dimension exists', async () => {
    const { wrapper } = await mountBossPage(false)

    expect(hMock.getReport).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('还没有可看的项目')
    expect(wrapper.find('.boss-kpi-grid').exists()).toBe(false)
    expect(wrapper.find('.boss-profit-table').exists()).toBe(false)
  })

  it('switches to accounting view when clicking footer button', async () => {
    const { wrapper, viewStore } = await mountBossPage(true)

    const btn = wrapper.findAll('button').find((b) => b.text().includes('查看会计版归集报表'))
    expect(btn).toBeTruthy()
    await btn!.trigger('click')
    await flushPromises()

    expect(viewStore.isBoss).toBe(false)
    expect(wrapper.text()).toContain('归集报表')
  })
})
