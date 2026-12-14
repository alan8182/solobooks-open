/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import { createPinia, setActivePinia } from 'pinia'
import BankBalanceWidget from '@/components/widgets/BankBalanceWidget.vue'
import apiClient from '@/api/client'

vi.mock('@/api/client', () => ({
  default: {
    get: vi.fn(),
  },
}))

function makeRouter() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: { template: '<div>home</div>' } },
      { path: '/bank', component: { template: '<div>bank</div>' } },
    ],
  })
  router.push('/')
  return router
}

async function mountWidget() {
  const pinia = createPinia()
  setActivePinia(pinia)
  const router = makeRouter()
  await router.isReady()

  const wrapper = mount(BankBalanceWidget, {
    global: { plugins: [router, pinia] },
  })
  return { wrapper, router }
}

describe('BankBalanceWidget business widget', () => {
  it('renders single-account bank balance and reconciled status cleanly', async () => {
    vi.mocked(apiClient.get).mockImplementation(async (url: string) => {
      if (url === '/api/bank/cash-accounts-summary') {
        return {
          month: '2026-11',
          totalBookBalance: 128450.5,
          bankTotalBookBalance: 128450.5,
          bankTotalActualBalance: 128450.5,
          unassignedBankBookBalance: 0,
          inTransitBalance: 0,
          otherClearingBalance: 0,
          unmatchedBankCount: 0,
          allBankReconciled: true,
          hasBankStatements: true,
          latestBankDate: '2026-11-05',
          isMultiBankAccount: false,
          alipayConfigured: false,
          wechatConfigured: false,
          accounts: [
            {
              id: 'ba-1',
              kind: 'bank',
              accountCode: '1002',
              name: '招行基本户',
              subLabel: '基本户',
              bankName: '招商银行',
              accountNoLast4: '5719',
              accountType: 'basic',
              isDefault: true,
              isActive: true,
              hasStatements: true,
              bookBalance: 128450.5,
              actualBalance: 128450.5,
              difference: 0,
              reconciled: true,
              flowBalanced: true,
              unmatchedCount: 0,
              pendingReviewCount: 0,
            },
          ],
        }
      }
      return {}
    })

    const { wrapper, router } = await mountWidget()
    await flushPromises()

    expect(wrapper.text()).toContain('公司公户实时余额')
    expect(wrapper.text()).toContain('128,450.50')
    expect(wrapper.text()).toContain('账银已对齐')

    await wrapper.trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/bank')
  })

  it('sums multi-bank accounts and shows Enterprise Alipay breakdown without picking only latest statement', async () => {
    vi.mocked(apiClient.get).mockImplementation(async (url: string) => {
      if (url === '/api/bank/cash-accounts-summary') {
        return {
          month: '2026-11',
          totalBookBalance: 165000,
          bankTotalBookBalance: 150000,
          bankTotalActualBalance: 150000,
          unassignedBankBookBalance: 0,
          inTransitBalance: 0,
          otherClearingBalance: 0,
          unmatchedBankCount: 0,
          allBankReconciled: true,
          hasBankStatements: true,
          latestBankDate: '2026-11-28',
          isMultiBankAccount: true,
          alipayConfigured: true,
          wechatConfigured: false,
          accounts: [
            {
              id: 'ba-1',
              kind: 'bank',
              accountCode: '1002',
              name: '招行基本户',
              isActive: true,
              hasStatements: true,
              bookBalance: 100000,
              actualBalance: 100000,
              difference: 0,
              reconciled: true,
              flowBalanced: true,
              unmatchedCount: 0,
              pendingReviewCount: 0,
            },
            {
              id: 'ba-2',
              kind: 'bank',
              accountCode: '1002',
              name: '工行一般户',
              isActive: true,
              hasStatements: true,
              bookBalance: 50000,
              actualBalance: 50000,
              difference: 0,
              reconciled: true,
              flowBalanced: true,
              unmatchedCount: 0,
              pendingReviewCount: 0,
            },
            {
              id: 'platform:alipay',
              kind: 'alipay',
              accountCode: '1012002',
              name: '企业支付宝',
              isActive: true,
              hasStatements: true,
              bookBalance: 15000,
              actualBalance: 15000,
              difference: 0,
              reconciled: true,
              flowBalanced: true,
              unmatchedCount: 0,
              pendingReviewCount: 0,
            },
          ],
        }
      }
      return {}
    })

    const { wrapper } = await mountWidget()
    await flushPromises()

    expect(wrapper.text()).toContain('资金账户余额')
    expect(wrapper.text()).toContain('165,000.00')
    expect(wrapper.text()).toContain('招行基本户')
    expect(wrapper.text()).toContain('工行一般户')
    expect(wrapper.text()).toContain('企业支付宝')
    expect(wrapper.text()).toContain('各户已平')
  })

  it('shows warning status when there are unmatched statements', async () => {
    vi.mocked(apiClient.get).mockImplementation(async (url: string) => {
      if (url === '/api/bank/cash-accounts-summary') {
        return {
          month: '2026-11',
          totalBookBalance: 90000,
          bankTotalBookBalance: 90000,
          bankTotalActualBalance: 90000,
          unassignedBankBookBalance: 0,
          inTransitBalance: 0,
          otherClearingBalance: 0,
          unmatchedBankCount: 3,
          allBankReconciled: false,
          hasBankStatements: true,
          latestBankDate: '2026-11-01',
          isMultiBankAccount: false,
          alipayConfigured: false,
          wechatConfigured: false,
          accounts: [
            {
              id: 'ba-1',
              kind: 'bank',
              accountCode: '1002',
              name: '默认对公账户',
              isActive: true,
              hasStatements: true,
              bookBalance: 90000,
              actualBalance: 90000,
              difference: 0,
              reconciled: false,
              flowBalanced: true,
              unmatchedCount: 3,
              pendingReviewCount: 0,
            },
          ],
        }
      }
      return {}
    })

    const { wrapper } = await mountWidget()
    await flushPromises()

    expect(wrapper.text()).toContain('90,000.00')
    expect(wrapper.text()).toContain('待核对 3 笔')
    expect(wrapper.find('.status-warning').exists()).toBe(true)
  })

  it('shows empty hint when no statements are imported yet', async () => {
    vi.mocked(apiClient.get).mockImplementation(async () => ({ items: [] }))

    const { wrapper } = await mountWidget()
    await flushPromises()

    expect(wrapper.text()).toContain('待导入')
    expect(wrapper.text()).toContain('0.00')
    expect(wrapper.text()).toContain('点击上传流水，自动对账入账')
  })
})
