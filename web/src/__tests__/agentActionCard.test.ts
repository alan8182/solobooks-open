/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { NCheckbox, NSelect } from 'naive-ui'
import AgentActionCard from '@/components/business/AgentActionCard.vue'
import {
  buildBatchCategoryOptions,
  buildReconciliationTriagePrompt,
  formatBatchCardTitle,
  formatBatchRowHeading,
  formatClosingBundlePreviewLine,
  formatClosingBundleRowHeadline,
  groupClosingBundleItems,
  resolveBatchClosingMonth,
  summarizeClosingBundleResult,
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

describe('closing bundle helpers & AgentActionCard bundle card', () => {
  beforeEach(() => {
    harness.approve.mockReset()
    harness.reject.mockReset()
    harness.push.mockReset()
    harness.warning.mockReset()
    harness.success.mockReset()
    harness.error.mockReset()
    harness.isBoss = true
  })

  it('groups items in canonical op order while preserving original payload indexes', () => {
    const sections = groupClosingBundleItems([
      { op: 'payroll_supplement_and_pay', employeeName: '张三', amount: 8000 },
      { op: 'match_statement', statementId: 'bs-2', amount: 20000, entries: [{ title: '销项发票-广联达' }] },
      { op: 'classify_statement_with_partner', category: '收回客户欠款', partnerName: '广联达通', amount: 15000 },
    ])
    expect(sections.map((s) => s.op)).toEqual([
      'match_statement',
      'classify_statement_with_partner',
      'payroll_supplement_and_pay',
    ])
    expect(sections[0]!.items[0]!.index).toBe(1)
    expect(sections[1]!.items[0]!.index).toBe(2)
    expect(sections[2]!.items[0]!.index).toBe(0)
  })

  it('formats headlines, preview lines (boss vs accounting), result summary, and caps triage prompt at 15 ids', () => {
    expect(
      formatClosingBundleRowHeadline({
        op: 'classify_statement_with_partner',
        category: '收回客户欠款',
        partnerName: '海南广联达通科技有限公司',
        amount: 20000,
      }),
    ).toEqual({
      primary: '收回客户欠款 · 海南广联达通科技有限公司',
      secondary: '',
      amountText: '¥20,000.00',
    })

    const line = {
      direction: 'credit',
      accountCode: '1122',
      accountName: '应收账款',
      amount: '20000.00',
      partnerName: '海南广联达通科技有限公司',
    }
    expect(formatClosingBundlePreviewLine(line, true)).toBe('贷 应收账款 ¥20,000.00（海南广联达通科技有限公司）')
    expect(formatClosingBundlePreviewLine(line, false)).toBe('贷 1122 应收账款 ¥20,000.00（海南广联达通科技有限公司）')

    expect(summarizeClosingBundleResult({ appliedCount: 2, excludedCount: 1, failedCount: 0 }).text).toBe(
      '已执行 2 项、跳过 1 项',
    )

    const ids = Array.from({ length: 20 }, (_, i) => `bs-${i + 1}`)
    ids.unshift('bs-1')
    const prompt = buildReconciliationTriagePrompt('2026-12', ids)
    expect(prompt).toContain('15 笔疑难未平流水')
    expect(prompt).toContain('"bs-15"')
    expect(prompt).not.toContain('"bs-16"')
  })

  it('renders sectioned bundle card, maps unchecked reordered item to original excludeIndexes without edits, and emits resolved payload', async () => {
    harness.approve.mockResolvedValue({
      result: {
        appliedCount: 2,
        excludedCount: 1,
        failedCount: 0,
        items: [
          { index: 0, op: 'payroll_supplement_and_pay', status: 'excluded' },
          { index: 1, op: 'match_statement', status: 'applied', voucherRef: '记-0088' },
          { index: 2, op: 'classify_statement_with_partner', status: 'applied', voucherRef: '记-0089' },
        ],
      },
    })

    const wrapper = mount(AgentActionCard, {
      props: {
        action: {
          id: 'act-bundle-1',
          actionType: 'propose_closing_bundle',
          status: 'pending',
          title: '2026-12 结账修复包（3 项）',
          payload: {
            month: '2026-12',
            note: '按老板确认后的实收实付方案一次性处理。',
            items: [
              {
                op: 'payroll_supplement_and_pay',
                statementId: 'bs-salary',
                date: '2026-12-18',
                amount: 8000,
                direction: 'expense',
                employeeName: '张三',
                salaryMonth: '2026-12',
                reason: '补提 12 月工资并发放',
              },
              {
                op: 'match_statement',
                statementId: 'bs-match',
                date: '2026-12-12',
                amount: 12000,
                direction: 'income',
                entries: [{ entryId: 'ent-1', title: '销项发票-华润' }],
                reason: '全额核销华润应收',
              },
              {
                op: 'classify_statement_with_partner',
                statementId: 'bs-partner',
                date: '2026-12-15',
                amount: 20000,
                direction: 'income',
                category: '收回客户欠款',
                partnerName: '海南广联达通科技有限公司',
                balanceWarning: '客商预收池将扣减 20,000.00 元',
                previewLines: [
                  { direction: 'debit', accountCode: '1002', accountName: '银行存款', amount: '20000.00' },
                  { direction: 'credit', accountCode: '1122', accountName: '应收账款', amount: '20000.00', partnerName: '海南广联达通科技有限公司' },
                ],
                reason: '冲抵 11 月应收欠款',
              },
            ],
          },
        } as any,
      },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('月度结账包')
    expect(wrapper.text()).toContain('流水与已有凭证匹配')
    expect(wrapper.text()).toContain('新建分类/往来凭证')
    expect(wrapper.text()).toContain('补提并发放员工薪酬')
    expect(wrapper.text()).toContain('客商预收池将扣减 20,000.00 元')
    expect(wrapper.text()).toContain('借 银行存款 ¥20,000.00')

    // 勾选框按展示顺序渲染：match(原index=1), classify(原index=2), payroll(原index=0)
    const checkboxes = wrapper.findAllComponents(NCheckbox)
    expect(checkboxes).toHaveLength(3)
    // 取消勾选最后一个展示项（原 payload index = 0）
    checkboxes[2]!.vm.$emit('update:checked', false)
    await flushPromises()

    const approveBtn = wrapper.findAll('button').find((b) => b.text().includes('确认执行（2 项）'))
    expect(approveBtn).toBeTruthy()
    await approveBtn!.trigger('click')
    await flushPromises()

    expect(harness.approve).toHaveBeenCalledTimes(1)
    expect(harness.approve).toHaveBeenCalledWith('act-bundle-1', { excludeIndexes: [0] })
    expect(harness.approve.mock.calls[0]![1]).not.toHaveProperty('edits')
    expect(wrapper.emitted('resolved')?.[0]?.[0]).toMatchObject({
      actionId: 'act-bundle-1',
      status: 'approved',
      result: { appliedCount: 2, excludedCount: 1, failedCount: 0 },
    })
    expect(wrapper.text()).toContain('已执行 2 项、跳过 1 项')
    expect(wrapper.text()).toContain('已执行 记-0088')
    expect(wrapper.text()).toContain('已跳过')
    wrapper.unmount()
  })
})
