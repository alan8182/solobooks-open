/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

/**
 * 总分类账页（P7-S2 命名对齐 + P7-S1 并入整册口径）。
 *
 * 曾经页面标题叫「总分类账」，默认视图是科目汇总（其实是余额表）、
 * 下钻是单科目逐笔流水（其实是明细账）——会计一眼看出概念错误。
 * 现在默认视图必须是真总账：每科目 12 个月汇总行 + 本年合计；
 * 余额表与明细流水视图也全部走 /api/ledger/book 同一条取数路径。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import GeneralLedgerPage from '@/pages/report/general-ledger.vue'

const harness = vi.hoisted(() => ({
  get: vi.fn(),
  push: vi.fn(),
  message: { info: vi.fn(), success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({ query: {} }),
  useRouter: () => ({ push: harness.push }),
}))

vi.mock('naive-ui', async (importOriginal) => ({
  ...await importOriginal<typeof import('naive-ui')>(),
  useMessage: () => harness.message,
}))

vi.mock('@/api/client', () => ({
  default: { get: (...args: unknown[]) => harness.get(...args) },
}))

function generalPage(overrides: Record<string, unknown> = {}) {
  const months = Array.from({ length: 12 }, (_, i) => ({
    month: `2026-${String(i + 1).padStart(2, '0')}`,
    debit: i === 5 ? '500.00' : '0.00',
    credit: i === 5 ? '200.00' : '0.00',
    balance: i < 5 ? '0.00' : '300.00',
    balanceAbs: i < 5 ? '0.00' : '300.00',
    balanceDirection: i < 5 ? 'flat' : 'debit',
    hasActivity: i === 5,
  }))
  return {
    accountCode: '1002',
    accountName: '银行存款',
    category: '资产',
    opening: '0.00',
    openingAbs: '0.00',
    openingDirection: 'flat',
    months,
    totalDebit: '500.00',
    totalCredit: '200.00',
    closing: '300.00',
    closingAbs: '300.00',
    closingDirection: 'debit',
    isParent: false,
    ...overrides,
  }
}

function balanceRow(overrides: Record<string, unknown> = {}) {
  return {
    accountCode: '1002',
    accountName: '银行存款',
    category: '资产',
    openingBalance: '0.00',
    openingAbs: '0.00',
    openingDirection: 'flat',
    debitTotal: '500.00',
    creditTotal: '200.00',
    balance: '300.00',
    closingBalance: '300.00',
    closingAbs: '300.00',
    closingDirection: 'debit',
    isParent: false,
    hasActivity: true,
    hasBalance: true,
    ...overrides,
  }
}

function detailPage(code = '1002') {
  return {
    code,
    name: '银行存款',
    category: '资产',
    opening: '0.00',
    openingAbs: '0.00',
    openingDirection: 'flat',
    lines: [
      {
        date: '2026-10-08',
        period: '2026-10-01',
        voucherRef: 'VOU-1',
        summary: '收客户款',
        debit: '500.00',
        credit: '0.00',
        balance: '500.00',
        balanceAbs: '500.00',
        balanceDirection: 'debit',
        counterparties: [{ code: '1122', name: '应收账款', amount: '500.00' }],
        backfill: false,
      },
      {
        date: '2026-10-09',
        period: '2026-10-01',
        voucherRef: 'VOU-2',
        summary: '付房租',
        debit: '0.00',
        credit: '200.00',
        balance: '300.00',
        balanceAbs: '300.00',
        balanceDirection: 'debit',
        counterparties: [],
        backfill: false,
      },
    ],
    periodTotals: { debit: '500.00', credit: '200.00' },
    yearTotals: { debit: '500.00', credit: '200.00' },
    closing: '300.00',
    closingAbs: '300.00',
    closingDirection: 'debit',
    lineCount: 2,
    hasQuantity: false,
    unit: null,
  }
}

function mockBook(generalItems: unknown[], balanceItems: unknown[] = []) {
  return {
    meta: { year: 2026 },
    balance: {
      items: balanceItems,
      totalDebit: '500.00',
      totalCredit: '200.00',
      isBalanced: true,
      hiddenZeroCount: 0,
      totalRows: balanceItems.length,
    },
    details: [],
    chronological: { items: [], voucherCount: 0, isBalanced: true },
    journals: [],
    general: { year: 2026, items: generalItems },
    pagination: { sections: [], totalPages: 1, pageSize: {} },
    warnings: [],
  }
}

async function mountPage() {
  const wrapper = mount(GeneralLedgerPage)
  await flushPromises()
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  harness.get.mockReset()
  harness.get.mockImplementation((url: string, config?: { params?: Record<string, unknown> }) => {
    if (url === '/api/ledger/accounts') {
      return Promise.resolve({ accounts: [{ code: '1002', name: '银行存款' }] })
    }
    if (url === '/api/ledger/book') {
      const params = config?.params || {}
      const book = mockBook([generalPage()])
      if (params.scope === 'year') return Promise.resolve(book)
      if (params.account_code) {
        const page = detailPage(String(params.account_code))
        return Promise.resolve({ ...book, details: [page] })
      }
      if (params.show_zero_rows) {
        return Promise.resolve({ ...book, balance: { ...book.balance, items: [balanceRow()] } })
      }
      return Promise.resolve(book)
    }
    return Promise.resolve({})
  })
})

describe('总分类账页（P7-S2 命名对齐 + P7-S1 整册口径）', () => {
  it('默认渲染真总账：每科目 12 个月汇总行 + 本年合计，数据来自账簿 general 段', async () => {
    const wrapper = await mountPage()

    expect(harness.get).toHaveBeenCalledWith(
      '/api/ledger/book',
      expect.objectContaining({ params: expect.objectContaining({ scope: 'year' }) }),
    )
    const html = wrapper.html()
    expect(html).toContain('1002 银行存款')
    expect(html).toContain('年初')
    expect(html).toContain('2026-06')
    expect(html).toContain('本年合计')

    // 一个科目组 = 科目行 + 12 个月行 + 本年合计行
    const groups = wrapper.findAll('.gl-group')
    expect(groups).toHaveLength(1)
    expect(groups[0].findAll('tr')).toHaveLength(14)
  })

  it('总账行是月度汇总而不是逐笔流水：借方显示月合计 500，不含凭证摘要', async () => {
    const wrapper = await mountPage()
    const html = wrapper.html()
    expect(html).toContain('500.00')
    // 逐笔流水才会出现的凭证摘要/凭证号列不应出现在总账视图
    expect(html).not.toContain('摘要说明')
    expect(html).not.toContain('发生日期')
  })

  it('科目余额表视图走整册接口（show_zero_rows=1），字段映射保持不变', async () => {
    const wrapper = await mountPage()
    const tab = wrapper.findAll('button').find((item) => item.text() === '科目余额表')
    expect(tab).toBeTruthy()
    await tab!.trigger('click')
    await flushPromises()
    await flushPromises()

    expect(harness.get).toHaveBeenCalledWith(
      '/api/ledger/book',
      expect.objectContaining({
        params: expect.objectContaining({ show_zero_rows: 1, month: expect.any(String) }),
      }),
    )
    const html = wrapper.html()
    expect(html).toContain('科目编码')
    expect(html).toContain('期初余额')
    expect(html).toContain('银行存款')
    // 汇总行来自 balance 段的 totalDebit/totalCredit
    expect(html).toContain('500.00')
  })

  it('余额表行钻取明细流水：走整册接口单科目模式，展示逐笔行与真实期初', async () => {
    const wrapper = await mountPage()
    const tab = wrapper.findAll('button').find((item) => item.text() === '科目余额表')
    await tab!.trigger('click')
    await flushPromises()
    const row = wrapper.find('.summary-row')
    await row.trigger('click')
    await flushPromises()
    await flushPromises()

    expect(harness.get).toHaveBeenCalledWith(
      '/api/ledger/book',
      expect.objectContaining({
        params: expect.objectContaining({ account_code: '1002' }),
      }),
    )
    const html = wrapper.html()
    expect(html).toContain('明细流水')
    expect(html).toContain('收客户款')
    expect(html).toContain('500.00')
    // 期初来自 details[0].opening，不再从首行倒推
    expect(html).toContain('期初余额')
  })

  it('容器科目在总账里标注子级小计', async () => {
    harness.get.mockImplementation((url: string, config?: { params?: Record<string, unknown> }) => {
      if (url === '/api/ledger/accounts') {
        return Promise.resolve({
          accounts: [
            { code: '1002', name: '银行存款' },
            { code: '2211', name: '应付职工薪酬' },
          ],
        })
      }
      if (url === '/api/ledger/book') {
        const params = config?.params || {}
        const book = mockBook([generalPage(), generalPage({ accountCode: '2211', accountName: '应付职工薪酬', isParent: true })])
        if (params.scope === 'year') return Promise.resolve(book)
        if (params.account_code) {
          return Promise.resolve({ ...book, details: [detailPage(String(params.account_code))] })
        }
        return Promise.resolve(book)
      }
      return Promise.resolve({})
    })

    const wrapper = await mountPage()
    expect(wrapper.html()).toContain('子级小计')
  })

  it('年度无发生额时给出明确空态', async () => {
    harness.get.mockImplementation((url: string) => {
      if (url === '/api/ledger/accounts') {
        return Promise.resolve({ accounts: [] })
      }
      if (url === '/api/ledger/book') {
        return Promise.resolve(mockBook([]))
      }
      return Promise.resolve({})
    })
    const wrapper = await mountPage()
    expect(wrapper.html()).toContain('本年度无科目发生额')
  })

  it('科目余额表默认隐藏无余额且无发生额科目，保留有余额或有本期发生额科目', async () => {
    const items = [
      balanceRow({ accountCode: '1002', accountName: '银行存款', hasActivity: false, hasBalance: true, openingBalance: '300.00', debitTotal: '0.00', creditTotal: '0.00', closingBalance: '300.00' }),
      balanceRow({ accountCode: '1122', accountName: '应收账款', hasActivity: true, hasBalance: false, openingBalance: '0.00', debitTotal: '100.00', creditTotal: '100.00', closingBalance: '0.00' }),
      balanceRow({ accountCode: '1001', accountName: '库存现金', hasActivity: false, hasBalance: false, openingBalance: '0.00', debitTotal: '0.00', creditTotal: '0.00', closingBalance: '0.00' }),
      balanceRow({ accountCode: '1403', accountName: '原材料', hasActivity: false, hasBalance: false, openingBalance: '0.00', debitTotal: '0.00', creditTotal: '0.00', closingBalance: '0.00' }),
    ]
    harness.get.mockImplementation((url: string, config?: { params?: Record<string, unknown> }) => {
      if (url === '/api/ledger/accounts') return Promise.resolve({ accounts: [] })
      if (url === '/api/ledger/book') {
        const book = mockBook([generalPage()], items)
        if (config?.params?.show_zero_rows) return Promise.resolve(book)
        return Promise.resolve(book)
      }
      return Promise.resolve({})
    })

    const wrapper = await mountPage()
    const tab = wrapper.findAll('button').find((item) => item.text() === '科目余额表')
    await tab!.trigger('click')
    await flushPromises()
    await flushPromises()

    const text = wrapper.text()
    expect(text).toContain('银行存款')
    expect(text).toContain('应收账款')
    expect(text).not.toContain('库存现金')
    expect(text).not.toContain('原材料')
    expect(text).toContain('已隐藏 2 个无余额科目')
    expect(text).toContain('显示无余额科目（2）')
  })

  it('科目余额表支持点击展开全部和收起无余额科目', async () => {
    const items = [
      balanceRow({ accountCode: '1002', accountName: '银行存款', hasActivity: false, hasBalance: true, openingBalance: '300.00', debitTotal: '0.00', creditTotal: '0.00', closingBalance: '300.00' }),
      balanceRow({ accountCode: '1001', accountName: '库存现金', hasActivity: false, hasBalance: false, openingBalance: '0.00', debitTotal: '0.00', creditTotal: '0.00', closingBalance: '0.00' }),
    ]
    harness.get.mockImplementation((url: string) => {
      if (url === '/api/ledger/accounts') return Promise.resolve({ accounts: [] })
      if (url === '/api/ledger/book') return Promise.resolve(mockBook([generalPage()], items))
      return Promise.resolve({})
    })

    const wrapper = await mountPage()
    await wrapper.findAll('button').find((item) => item.text() === '科目余额表')!.trigger('click')
    await flushPromises()
    await flushPromises()

    expect(wrapper.text()).not.toContain('库存现金')

    const expandBtn = wrapper.find('[data-testid="expand-zero-summary-rows"]')
    expect(expandBtn.exists()).toBe(true)
    await expandBtn.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('库存现金')

    const collapseBtn = wrapper.find('[data-testid="collapse-zero-summary-rows"]')
    expect(collapseBtn.exists()).toBe(true)
    await collapseBtn.trigger('click')
    await flushPromises()

    expect(wrapper.text()).not.toContain('库存现金')
  })

  it('本月全部科目均为零余额时展示空态并可一键展开全部', async () => {
    const items = [
      balanceRow({ accountCode: '1001', accountName: '库存现金', hasActivity: false, hasBalance: false, openingBalance: '0.00', debitTotal: '0.00', creditTotal: '0.00', closingBalance: '0.00' }),
      balanceRow({ accountCode: '1002', accountName: '银行存款', hasActivity: false, hasBalance: false, openingBalance: '0.00', debitTotal: '0.00', creditTotal: '0.00', closingBalance: '0.00' }),
    ]
    harness.get.mockImplementation((url: string) => {
      if (url === '/api/ledger/accounts') return Promise.resolve({ accounts: [] })
      if (url === '/api/ledger/book') return Promise.resolve(mockBook([generalPage()], items))
      return Promise.resolve({})
    })

    const wrapper = await mountPage()
    await wrapper.findAll('button').find((item) => item.text() === '科目余额表')!.trigger('click')
    await flushPromises()
    await flushPromises()

    expect(wrapper.text()).toContain('本月无有余额或发生额的科目（已隐藏 2 个无余额科目）')
    const emptyExpandBtn = wrapper.find('.report-empty-cell button')
    expect(emptyExpandBtn.exists()).toBe(true)
    await emptyExpandBtn.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('库存现金')
    expect(wrapper.text()).toContain('银行存款')
  })
})
