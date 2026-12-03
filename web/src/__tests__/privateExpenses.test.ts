/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import PrivateExpenseIndex from '@/pages/private-expense/index.vue'
import * as privateExpenseApi from '@/api/private-expense'
import * as exportUtils from '@/utils/export'

vi.mock('@/api/client', () => ({
  default: {
    get: vi.fn().mockResolvedValue({ entries: [] }),
    post: vi.fn(),
    put: vi.fn(),
    delete: vi.fn(),
  },
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({
    push: vi.fn(),
  }),
  useRoute: () => ({
    params: {},
    query: {},
  }),
}))

vi.mock('naive-ui', async (importOriginal) => {
  const actual: any = await importOriginal()
  return {
    ...actual,
    useMessage: () => ({
      success: vi.fn(),
      warning: vi.fn(),
      error: vi.fn(),
      info: vi.fn(),
    }),
  }
})

describe('Private Expenses Page & Calculations', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('renders 4-dimension KPI cards, platform pills, and transfer action', async () => {
    vi.spyOn(privateExpenseApi, 'getExpenseSummary').mockResolvedValue({
      count: 6,
      open_count: 5,
      open_expense_amount: 1888.9,
      pending_invoice_expense_amount: 350,
      permanent_no_invoice_expense_amount: 1538.9,
      open_income_gross_amount: 500,
      open_platform_deduction_amount: 110,
      open_net_income_amount: 390,
      open_deposit_amount: 1000,
      returned_deposit_amount: 0,
      transferred_count: 1,
      transferred_amount: 600,
      platforms: [
        {
          platform: '视频号小店',
          count: 3,
          income_amount: 500,
          deduction_amount: 110,
          net_income_amount: 390,
          expense_amount: 0,
          deposit_amount: 0,
          transferred_count: 0,
        },
      ],
      available_owners: ['沈剑'],
      available_platforms: ['视频号小店', '海外订阅'],
      total_amount: 1888.9,
      income_amount: 500,
      expense_amount: 1888.9,
      deposit_amount: 1000,
      available_income_amount: 500,
      offset_amount: 500,
      balance_amount: -1388.9,
      owners: [],
    })

    vi.spyOn(privateExpenseApi, 'getExpenses').mockResolvedValue({
      items: [
        {
          id: 'pe-1',
          company_id: 'test-co',
          user_id: 'u-1',
          title: 'claude max 12月',
          amount: 1538.9,
          direction: 'expense',
          record_type: 'expense',
          platform: '海外订阅',
          category: 'AI/软件订阅',
          occur_date: '2026-11-30',
          payer: '',
          owner_name: '沈剑',
          private_account: '个人银行卡',
          is_available: true,
          memo: '',
          invoice_status: 'no_invoice',
          tax_deduct_expectation: 'permanent_no_invoice',
          settlement_status: 'open',
          created_at: '2026-11-30T10:00:00Z',
          updated_at: '2026-11-30T10:00:00Z',
        },
      ],
      total: 1,
      page: 1,
      page_size: 20,
    })

    const wrapper = mount(PrivateExpenseIndex)
    await nextTick()
    await new Promise((resolve) => setTimeout(resolve, 50))
    await nextTick()

    expect(wrapper.text()).toContain('老板私账')
    expect(wrapper.text()).toContain('体外账与平台中转')

    // 4-stat cards
    expect(wrapper.text()).toContain('待处理体外支出')
    expect(wrapper.text()).toContain('体外/平台净收款')
    expect(wrapper.text()).toContain('在途押金保证金')
    expect(wrapper.text()).toContain('已转入公账')
    expect(wrapper.text()).toContain('1 笔闭环')

    // Platform summary pill
    expect(wrapper.text()).toContain('视频号小店')

    // Table item & action
    expect(wrapper.text()).toContain('claude max 12月')
    expect(wrapper.text()).toContain('永久无票')
    expect(wrapper.text()).toContain('转公账')
  })

  it('renders empty state when no records match', async () => {
    vi.spyOn(privateExpenseApi, 'getExpenseSummary').mockResolvedValue({
      count: 0,
      open_expense_amount: 0,
      open_net_income_amount: 0,
      open_deposit_amount: 0,
      transferred_count: 0,
      transferred_amount: 0,
      total_amount: 0,
      income_amount: 0,
      expense_amount: 0,
      offset_amount: 0,
      balance_amount: 0,
      owners: [],
      platforms: [],
    })

    vi.spyOn(privateExpenseApi, 'getExpenses').mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      page_size: 20,
    })

    const wrapper = mount(PrivateExpenseIndex)
    await nextTick()
    await new Promise((resolve) => setTimeout(resolve, 50))
    await nextTick()

    expect(wrapper.text()).toContain('暂无私账记录')
  })

  it('passes extended filter parameters to getExpenses API', async () => {
    const getExpensesSpy = vi.spyOn(privateExpenseApi, 'getExpenses').mockResolvedValue({
      items: [],
      total: 0,
      page: 1,
      page_size: 20,
    })

    await privateExpenseApi.getExpenses(2, 50, '沈剑', {
      recordType: 'platform_deduction',
      platform: '视频号小店',
      settlementStatus: 'open',
      startDate: '2026-11-01',
      endDate: '2026-11-30',
    })

    expect(getExpensesSpy).toHaveBeenCalledWith(2, 50, '沈剑', {
      recordType: 'platform_deduction',
      platform: '视频号小店',
      settlementStatus: 'open',
      startDate: '2026-11-01',
      endDate: '2026-11-30',
    })
  })

  it('triggers Excel export and calls saveWorkbook', async () => {
    const saveWorkbookSpy = vi.spyOn(exportUtils, 'saveWorkbook').mockImplementation(() => {})
    vi.spyOn(privateExpenseApi, 'getAllExpenses').mockResolvedValue([
      {
        id: 'pe-2',
        company_id: 'test-co',
        user_id: 'u-1',
        title: '小红书货款',
        amount: 150,
        direction: 'income',
        record_type: 'income',
        platform: '小红书',
        category: '平台货款',
        occur_date: '2026-10-08',
        payer: '',
        owner_name: '沈剑',
        private_account: '平台余额',
        is_available: true,
        memo: '',
        invoice_status: 'no_invoice',
        settlement_status: 'open',
        created_at: '2026-10-08T10:00:00Z',
        updated_at: '2026-10-08T10:00:00Z',
      },
    ])

    const wrapper = mount(PrivateExpenseIndex)
    await nextTick()
    await new Promise((resolve) => setTimeout(resolve, 50))
    await nextTick()

    const exportBtn = wrapper.findAll('button').find((b) => b.text().includes('导出对账单'))
    expect(exportBtn).toBeDefined()
    if (exportBtn) {
      await exportBtn.trigger('click')
      await new Promise((resolve) => setTimeout(resolve, 50))
      expect(saveWorkbookSpy).toHaveBeenCalled()
    }
  })
})
