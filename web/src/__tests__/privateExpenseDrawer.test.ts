/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import PrivateExpenseDrawer from '@/pages/private-expense/components/PrivateExpenseDrawer.vue'
import * as privateExpenseApi from '@/api/private-expense'

vi.mock('@/api/client', () => ({
  default: {
    get: vi.fn().mockResolvedValue([]),
    post: vi.fn(),
    put: vi.fn(),
    delete: vi.fn(),
  },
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

describe('PrivateExpenseDrawer Component', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
  })

  it('renders 4-type selector and presets for new record', async () => {
    vi.spyOn(privateExpenseApi, 'getExpenseSummary').mockResolvedValue({
      count: 0,
      total_amount: 0,
      income_amount: 0,
      expense_amount: 0,
      offset_amount: 0,
      balance_amount: 0,
      available_owners: ['沈剑'],
      available_platforms: ['视频号小店'],
      owners: [],
    })

    const wrapper = mount(PrivateExpenseDrawer, {
      props: {
        show: true,
        expenseId: null,
      },
      global: {
        stubs: {
          SoloDrawer: {
            props: ['show', 'title', 'width'],
            template: '<div v-if="show" class="stub-drawer"><div class="title">{{ title }}</div><slot /><slot name="footer" /></div>',
          },
          NDatePicker: true,
          NInputNumber: true,
        },
      },
    })

    await nextTick()
    await new Promise((resolve) => setTimeout(resolve, 50))

    expect(wrapper.text()).toContain('记一笔私账')
    expect(wrapper.text()).toContain('无票支出')
    expect(wrapper.text()).toContain('平台/私收')
    expect(wrapper.text()).toContain('退货/佣金')
    expect(wrapper.text()).toContain('押金保证金')
    expect(wrapper.text()).toContain('Claude 订阅')
    expect(wrapper.text()).toContain('GPT 订阅')
  })

  it('populates fields when editing an existing record', async () => {
    vi.spyOn(privateExpenseApi, 'getExpense').mockResolvedValue({
      id: 'pe-999',
      company_id: 'test-co',
      user_id: 'u-1',
      title: '视频号小店退货',
      amount: 10,
      direction: 'expense',
      record_type: 'platform_deduction',
      platform: '视频号小店',
      category: '平台退货退款',
      occur_date: '2026-11-28',
      payer: '',
      owner_name: '沈剑',
      private_account: '个人微信',
      is_available: true,
      memo: '',
      invoice_status: 'no_invoice',
      settlement_status: 'open',
      created_at: '2026-11-28T10:00:00Z',
      updated_at: '2026-11-28T10:00:00Z',
    })

    const wrapper = mount(PrivateExpenseDrawer, {
      props: {
        show: true,
        expenseId: 'pe-999',
      },
      global: {
        stubs: {
          SoloDrawer: {
            props: ['show', 'title', 'width'],
            template: '<div v-if="show" class="stub-drawer"><div class="title">{{ title }}</div><slot /><slot name="footer" /></div>',
          },
          NDatePicker: true,
          NInputNumber: true,
        },
      },
    })

    await nextTick()
    await new Promise((resolve) => setTimeout(resolve, 50))

    expect(wrapper.text()).toContain('编辑私账记录')
    expect(privateExpenseApi.getExpense).toHaveBeenCalledWith('pe-999')
  })
})
