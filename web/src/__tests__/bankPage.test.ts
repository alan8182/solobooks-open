/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import BankPage from '@/pages/bank/index.vue'

const harness = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  del: vi.fn(),
  push: vi.fn(),
  fetchBankAccounts: vi.fn(),
  fetchCashAccountsSummary: vi.fn(),
  listBankReceipts: vi.fn(),
  getRdProjects: vi.fn(),
  getRdExpenseTypes: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({ path: '/bank', query: {} }),
  useRouter: () => ({ push: harness.push }),
}))

vi.mock('@/api/client', () => ({
  default: {
    get: harness.get,
    post: harness.post,
    delete: harness.del,
  },
}))

vi.mock('@/api/bankAccounts', () => ({
  fetchBankAccounts: harness.fetchBankAccounts,
  fetchCashAccountsSummary: harness.fetchCashAccountsSummary,
  savePlatformBalanceSnapshot: vi.fn(),
}))

vi.mock('@/api/attachments', () => ({
  BANK_RECEIPT_ACCEPT: '.pdf,.png,.jpg,.jpeg',
  bindBankReceipt: vi.fn(),
  downloadAttachmentBlob: vi.fn(),
  fetchAttachmentPreviewBlob: vi.fn(),
  listBankReceipts: harness.listBankReceipts,
  relinkBankReceipts: vi.fn(),
  uploadBankReceipts: vi.fn(),
}))

vi.mock('@/api/rd', () => ({
  getRdProjects: harness.getRdProjects,
  getRdExpenseTypes: harness.getRdExpenseTypes,
}))

vi.mock('@/composables/usePageRefresh', () => ({
  usePageRefresh: vi.fn(),
}))

vi.mock('naive-ui', async (importOriginal) => ({
  ...(await importOriginal<typeof import('naive-ui')>()),
  useMessage: () => ({ error: vi.fn(), warning: vi.fn(), success: vi.fn(), info: vi.fn() }),
  useDialog: () => ({ warning: vi.fn(), info: vi.fn() }),
}))

vi.mock('@/components/business/BossTrackNav.vue', () => ({
  default: { name: 'BossTrackNav', template: '<div class="boss-track-nav-stub" />' },
}))

vi.mock('@/components/business/GuideTrigger.vue', () => ({
  default: { name: 'GuideTrigger', template: '<span />' },
}))

vi.mock('@/components/business/MailInboxCard.vue', () => ({
  default: { name: 'MailInboxCard', template: '<div />' },
}))

vi.mock('@/components/business/OpeningGateAlert.vue', () => ({
  default: { name: 'OpeningGateAlert', template: '<div />' },
}))

vi.mock('@/pages/bank/components/BankCategoryRulesDrawer.vue', () => ({
  default: { name: 'BankCategoryRulesDrawer', template: '<div />' },
}))

vi.mock('@/pages/bank/components/BankAccountsDrawer.vue', () => ({
  default: { name: 'BankAccountsDrawer', template: '<div />' },
}))

function makeCashSummary(accounts: Array<Record<string, unknown>>, isMultiBankAccount = false) {
  return {
    month: '2026-10',
    totalBookBalance: 17386.1,
    totalBookBalanceText: '17,386.10',
    bankTotalBookBalance: 10161.36,
    bankTotalBookBalanceText: '10,161.36',
    bankTotalActualBalance: 5759.84,
    bankTotalActualBalanceText: '5,759.84',
    unassignedBankBookBalance: 0,
    unassignedBankBookBalanceText: '0.00',
    inTransitBalance: 0,
    inTransitBalanceText: '0.00',
    otherClearingBalance: 0,
    otherClearingBalanceText: '0.00',
    unmatchedBankCount: 1,
    allBankReconciled: false,
    hasBankStatements: true,
    latestBankDate: '2026-10-28',
    isMultiBankAccount,
    alipayConfigured: true,
    wechatConfigured: false,
    accounts,
  }
}

function makeDiffReport(isMultiAccount = false) {
  return {
    bank_only: [{ date: '2026-10-20', description: '商标局官费', amount: -300 }],
    bank_only_count: 1,
    book_only: [],
    book_only_count: 0,
    matched_effect_issues: [],
    balance_reconciliation: {
      has_data: true,
      fully_reconciled: false,
      flow_balanced: true,
      opening_balance: 11821.88,
      income_total: 2477.96,
      expense_total: 8540.0,
      calculated_closing_balance: 5759.84,
      bank_closing_balance: 5759.84,
      flow_difference: 0,
      book_bank_balance: 10161.36,
      book_difference: -4401.52,
      is_multi_account: isMultiAccount,
      accounts: [],
    },
  }
}

function makeStatements() {
  return [
    {
      id: 'st-1',
      bank_account_id: 'acct-1',
      bank_account_name: '基本户',
      transaction_date: '2026-10-20',
      description: '商标局官费',
      amount: -300,
      balance: 5759.84,
      matched_entry_id: null,
    },
    {
      id: 'st-2',
      bank_account_id: 'acct-2',
      bank_account_name: '一般户',
      transaction_date: '2026-10-22',
      description: '客户回款',
      amount: 1200,
      balance: 6959.84,
      matched_entry_id: 'entry-2',
    },
  ]
}

beforeEach(() => {
  vi.clearAllMocks()
  setActivePinia(createPinia())
  harness.listBankReceipts.mockResolvedValue({ byStatement: {}, parked: [] })
  harness.getRdProjects.mockResolvedValue([])
  harness.getRdExpenseTypes.mockResolvedValue({ items: [] })
})

describe('BankPage simplified hierarchy', () => {
  it('places month selector in header and keeps balance formula collapsed until toggled', async () => {
    harness.fetchBankAccounts.mockResolvedValue({
      defaultAccountId: 'acct-1',
      items: [{ id: 'acct-1', name: '基本户', isActive: true, isDefault: true }],
    })
    harness.fetchCashAccountsSummary.mockResolvedValue(
      makeCashSummary([
        {
          id: 'acct-1',
          kind: 'bank',
          accountCode: '1002',
          name: '基本户',
          subLabel: '基本户',
          bankName: '工行',
          accountNoLast4: '1234',
          accountType: 'basic',
          isDefault: true,
          isActive: true,
          hasStatements: true,
          bookBalance: 10161.36,
          bookBalanceText: '10,161.36',
          actualBalance: 5759.84,
          actualBalanceText: '5,759.84',
          actualBalanceSource: 'statement',
          actualBalanceDate: '2026-10-31',
          difference: -4401.52,
          differenceText: '-4,401.52',
          reconciled: false,
          flowBalanced: true,
          unmatchedCount: 1,
          pendingReviewCount: 0,
        },
        {
          id: 'alipay',
          kind: 'alipay',
          accountCode: '1012002',
          name: '企业支付宝',
          subLabel: '1012002 · 三方资金账户',
          bankName: '',
          accountNoLast4: '',
          accountType: 'alipay',
          isDefault: false,
          isActive: true,
          hasStatements: false,
          bookBalance: 3724.74,
          bookBalanceText: '3,724.74',
          actualBalance: null,
          actualBalanceText: null,
          actualBalanceSource: '',
          actualBalanceDate: '',
          difference: null,
          differenceText: null,
          reconciled: false,
          flowBalanced: true,
          unmatchedCount: 0,
          pendingReviewCount: 0,
        },
      ]),
    )
    harness.get.mockImplementation((url: string) => {
      if (url === '/api/bank/statements') {
        return Promise.resolve({ items: makeStatements().slice(0, 1) })
      }
      if (url === '/api/bank/difference') {
        return Promise.resolve(makeDiffReport(false))
      }
      return Promise.resolve({})
    })

    const wrapper = mount(BankPage)
    await flushPromises()

    const header = wrapper.find('.page-header')
    expect(header.find('.month-select').exists()).toBe(true)
    expect(header.text()).toContain('智能对账')
    expect(header.text()).toContain('导入文件')
    expect(header.text()).toContain('设置')

    const panel = wrapper.find('.fund-recon-panel')
    expect(panel.exists()).toBe(true)
    expect(panel.find('.recon-bar').exists()).toBe(true)
    expect(panel.text()).toContain('货币资金合计')
    expect(panel.text()).toContain('¥17,386.10')
    expect(panel.find('.balance-equation').exists()).toBe(false)

    // 单银行户点击不应进入选中态（避免无效筛选）
    const bankItem = panel.find('.fund-account-item')
    expect(bankItem.classes()).not.toContain('is-clickable')
    await bankItem.trigger('click')
    expect(bankItem.classes()).not.toContain('is-selected')

    // 点击「核对公式」后才展开公式明细
    const formulaBtn = panel.findAll('button').find(b => b.text().includes('核对公式'))
    expect(formulaBtn).toBeDefined()
    await formulaBtn!.trigger('click')
    expect(panel.find('.balance-equation').exists()).toBe(true)
    expect(panel.find('.balance-equation').text()).toContain('¥11,821.88')
    expect(panel.find('.balance-equation').text()).toContain('¥5,759.84')

    wrapper.unmount()
  })

  it('allows clicking bank account items to filter statements in multi-account mode', async () => {
    harness.fetchBankAccounts.mockResolvedValue({
      defaultAccountId: 'acct-1',
      items: [
        { id: 'acct-1', name: '基本户', isActive: true, isDefault: true },
        { id: 'acct-2', name: '一般户', isActive: true, isDefault: false },
      ],
    })
    harness.fetchCashAccountsSummary.mockResolvedValue(
      makeCashSummary(
        [
          {
            id: 'acct-1',
            kind: 'bank',
            accountCode: '1002',
            name: '基本户',
            subLabel: '基本户',
            bankName: '工行',
            accountNoLast4: '1234',
            accountType: 'basic',
            isDefault: true,
            isActive: true,
            hasStatements: true,
            bookBalance: 5000,
            bookBalanceText: '5,000.00',
            actualBalance: 5000,
            actualBalanceText: '5,000.00',
            actualBalanceSource: 'statement',
            actualBalanceDate: '2026-10-31',
            difference: 0,
            differenceText: '0.00',
            reconciled: true,
            flowBalanced: true,
            unmatchedCount: 0,
            pendingReviewCount: 0,
          },
          {
            id: 'acct-2',
            kind: 'bank',
            accountCode: '1002',
            name: '一般户',
            subLabel: '一般户',
            bankName: '招行',
            accountNoLast4: '5678',
            accountType: 'general',
            isDefault: false,
            isActive: true,
            hasStatements: true,
            bookBalance: 1200,
            bookBalanceText: '1,200.00',
            actualBalance: 1200,
            actualBalanceText: '1,200.00',
            actualBalanceSource: 'statement',
            actualBalanceDate: '2026-10-31',
            difference: 0,
            differenceText: '0.00',
            reconciled: true,
            flowBalanced: true,
            unmatchedCount: 0,
            pendingReviewCount: 0,
          },
        ],
        true,
      ),
    )
    harness.get.mockImplementation((url: string) => {
      if (url === '/api/bank/statements') {
        return Promise.resolve({ items: makeStatements() })
      }
      if (url === '/api/bank/difference') {
        return Promise.resolve(makeDiffReport(true))
      }
      return Promise.resolve({})
    })

    const wrapper = mount(BankPage)
    await flushPromises()

    expect(wrapper.find('.table-result-meta').text()).toContain('共 2 条，当前显示 2 条')

    const items = wrapper.findAll('.fund-account-item')
    expect(items[0].classes()).toContain('is-clickable')

    await items[0].trigger('click')
    await flushPromises()
    expect(items[0].classes()).toContain('is-selected')
    expect(wrapper.find('.table-result-meta').text()).toContain('共 2 条，当前显示 1 条')

    await items[0].trigger('click')
    await flushPromises()
    expect(items[0].classes()).not.toContain('is-selected')
    expect(wrapper.find('.table-result-meta').text()).toContain('共 2 条，当前显示 2 条')

    wrapper.unmount()
  })
})
