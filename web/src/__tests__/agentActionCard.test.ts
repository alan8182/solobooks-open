/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { NSelect } from 'naive-ui'
import AgentActionCard from '@/components/business/AgentActionCard.vue'
import {
  buildBatchCategoryOptions,
  formatBatchCardTitle,
  formatBatchRowHeading,
  resolveBatchClosingMonth,
} from '@/utils/agentActionCard'

const harness = vi.hoisted(() => ({
  approve: vi.fn(),
  reject: vi.fn(),
  push: vi.fn(),
  warning: vi.fn(),
  success: vi.fn(),
  error: vi.fn(),
  isBoss: true,
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: harness.push }),
}))
vi.mock('@/stores/workspaceView', () => ({
  useWorkspaceViewStore: () => ({ isBoss: harness.isBoss }),
}))
vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({ token: '', fetchProfile: vi.fn() }),
}))
vi.mock('@/api/agent', () => ({
  approveAgentAction: harness.approve,
  rejectAgentAction: harness.reject,
}))
vi.mock('@/api/accounting', () => ({
  getBackfillTarget: vi.fn(async () => ({ needsBackfill: false })),
}))
vi.mock('@/utils/accounting', () => ({
  loadAccountMapping: vi.fn(async () => undefined),
  getAccountMappingItems: () => [
    { category: '往来款', direction: 'expense', accountCode: '2241', accountName: '其他应付款' },
    { category: '业务招待费', direction: 'expense', accountCode: '5602003', accountName: '管理费用-业务招待费' },
    { category: '主营业务收入', direction: 'income', accountCode: '5001', accountName: '主营业务收入' },
  ],
  accountForCategory: (cat: string) => {
    if (cat === '往来款') return { code: '2241', name: '其他应付款' }
    if (cat === '业务招待费') return { code: '5602003', name: '管理费用-业务招待费' }
    return undefined
  },
}))
vi.mock('@/composables/usePayeeEmployees', async () => {
  const { ref } = await import('vue')
  return {
    usePayeeEmployees: () => ({
      loading: ref(false),
      loaded: ref(true),
      list: ref([]),
      ensure: vi.fn(),
      options: () => [],
    }),
  }
})
vi.mock('@/composables/startDateGuide', () => ({ guideStartDate: () => false }))
vi.mock('naive-ui', async (importOriginal) => ({
  ...await importOriginal<typeof import('naive-ui')>(),
  useMessage: () => ({
    warning: harness.warning,
    success: harness.success,
    error: harness.error,
    info: vi.fn(),
  }),
}))

describe('agentActionCard helpers', () => {
  it('formats singular and batch titles differently for bank statements vs general drafts', () => {
    expect(formatBatchCardTitle(1, true)).toBe('银行流水入账确认')
    expect(formatBatchCardTitle(1, false)).toBe('记账确认')
    expect(formatBatchCardTitle(3, true)).toBe('银行流水批量入账（3 笔）')
    expect(formatBatchCardTitle(3, false)).toBe('批量记账（3 笔）')
  })

  it('extracts counterparty and keeps summary secondary without duplication', () => {
    expect(
      formatBatchRowHeading({
        title: '移动支付',
        merchant: '杨云飞',
        statementDescription: '出账 | 移动支付 (对方: 杨云飞)',
      }),
    ).toEqual({
      primary: '杨云飞',
      secondary: '移动支付',
      rawTooltip: '出账 | 移动支付 (对方: 杨云飞)',
    })

    expect(
      formatBatchRowHeading({
        title: '实缴出资款',
        statementDescription: '入账 | 附言: 实缴出资款 (对方: 张三)',
      }),
    ).toEqual({
      primary: '张三',
      secondary: '实缴出资款',
      rawTooltip: '入账 | 附言: 实缴出资款 (对方: 张三)',
    })
  })

  it('filters category options by direction and preserves current category', () => {
    const items = [
      { category: '主营业务收入', direction: 'income' },
      { category: '往来款', direction: 'expense' },
      { category: '业务招待费', direction: 'expense' },
    ]
    expect(buildBatchCategoryOptions(items, 'expense', '自定义分类')).toEqual([
      { label: '自定义分类', value: '自定义分类' },
      { label: '往来款', value: '往来款' },
      { label: '业务招待费', value: '业务招待费' },
    ])
  })

  it('resolves closing month from binding first then occurDate', () => {
    expect(resolveBatchClosingMonth([{ occurDate: '2026-10-12' }], '2026-11')).toBe('2026-11')
    expect(resolveBatchClosingMonth([{ occurDate: '2026-10-12' }], null)).toBe('2026-10')
    expect(resolveBatchClosingMonth([{ occurDate: 'invalid' }], null)).toBeNull()
  })
})

describe('AgentActionCard bank statement batch card', () => {
  beforeEach(() => {
    harness.approve.mockReset()
    harness.push.mockReset()
    harness.warning.mockReset()
    harness.success.mockReset()
    harness.error.mockReset()
    harness.isBoss = true
  })

  function makeStatementAction() {
    return {
      id: 'act-stmt-1',
      actionType: 'propose_vouchers',
      status: 'pending',
      title: '批量记账（1 笔）',
      payload: {
        items: [
          {
            direction: 'expense',
            amount: 434,
            title: '移动支付',
            category: '往来款',
            payer: 'company_account',
            occurDate: '2026-10-12',
            merchant: '杨云飞',
            statementId: 'stmt-434',
            sourceType: 'bank_statement',
            statementDescription: '出账 | 移动支付 (对方: 杨云飞)',
          },
        ],
      },
      evidence: {
        note: '10-12 付杨云飞 434.00 元属报销已入账的垫付费用，按冲减其他应付款处理。',
      },
    } as any
  }

  it('renders counterparty, plain hint, account preview, closing link, and submits category edits', async () => {
    harness.approve.mockResolvedValue({ result: { items: [{ status: 'booked', voucherRef: '记-0010' }] } })
    const wrapper = mount(AgentActionCard, { props: { action: makeStatementAction() } })
    await flushPromises()

    expect(wrapper.text()).toContain('银行流水入账确认')
    expect(wrapper.text()).toContain('杨云飞')
    expect(wrapper.text()).toContain('移动支付')
    expect(wrapper.text()).toContain('支出')
    expect(wrapper.text()).toContain('暂付/暂收押金、保证金或验证退款，不计入利润或费用')
    expect(wrapper.text()).toContain('科目：其他应付款 2241')

    const closingBtn = wrapper.findAll('button').find((b) => b.text().includes('去月度结账核对'))
    expect(closingBtn).toBeTruthy()
    await closingBtn!.trigger('click')
    expect(harness.push).toHaveBeenCalledWith({
      path: '/closing-wizard',
      query: { step: '2', month: '2026-10' },
    })

    const select = wrapper.findComponent(NSelect)
    select.vm.$emit('update:value', '业务招待费')
    await flushPromises()
    expect(wrapper.text()).toContain('科目：管理费用-业务招待费 5602003')

    const approveBtn = wrapper.findAll('button').find((b) => b.text().includes('确认入账'))
    expect(approveBtn).toBeTruthy()
    await approveBtn!.trigger('click')
    await flushPromises()

    expect(harness.approve).toHaveBeenCalledWith('act-stmt-1', {
      excludeIndexes: undefined,
      edits: { '0': { category: '业务招待费' } },
    })
  })
})

describe('AgentActionCard manual adjustment voucher card', () => {
  beforeEach(() => {
    harness.approve.mockReset()
    harness.push.mockReset()
    harness.warning.mockReset()
    harness.success.mockReset()
    harness.error.mockReset()
    harness.isBoss = true
  })

  it('renders debit/credit lines with auxiliary tags, approves, and links to voucher detail', async () => {
    harness.approve.mockResolvedValue({
      result: {
        entryId: 'entry-adj-99',
        voucherStatus: 'posted',
        voucherRef: 'VOU-202612-000001',
      },
    })
    const wrapper = mount(AgentActionCard, {
      props: {
        action: {
          id: 'act-manual-1',
          actionType: 'propose_manual_voucher',
          status: 'pending',
          title: '重分类期初支付宝应收至待结算',
          payload: {
            title: '重分类期初支付宝应收至待结算',
            occurDate: '2026-12-10',
            reason: '原期初导入科目记错，调至 1012002',
            amount: '3724.74',
            lines: [
              {
                direction: 'debit',
                accountCode: '1012002',
                accountName: '其他货币资金-支付宝待结算',
                amount: '3724.74',
                auxiliary: {},
              },
              {
                direction: 'credit',
                accountCode: '1122',
                accountName: '应收账款',
                amount: '3724.74',
                auxiliary: { partner_id: 'pt-1', partner_name: '支付宝账户' },
              },
            ],
          },
          evidence: { note: '资产内部一进一出，不影响利润和增值税。' },
        } as any,
      },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('调账凭证')
    expect(wrapper.text()).toContain('1012002 其他货币资金-支付宝待结算')
    expect(wrapper.text()).toContain('1122 应收账款')
    expect(wrapper.text()).toContain('往来：支付宝账户')
    expect(wrapper.text()).toContain('借贷平衡')

    const approveBtn = wrapper.findAll('button').find((b) => b.text().includes('确认入账'))
    expect(approveBtn).toBeTruthy()
    await approveBtn!.trigger('click')
    await flushPromises()

    expect(harness.approve).toHaveBeenCalledWith('act-manual-1', {})
    expect(wrapper.text()).toContain('已记入账簿，凭证号 VOU-202612-000001')

    const detailBtn = wrapper.findAll('button').find((b) => b.text().includes('查看凭证'))
    expect(detailBtn).toBeTruthy()
    await detailBtn!.trigger('click')
    expect(harness.push).toHaveBeenCalledWith('/vouchers/entry-adj-99')
  })
})
