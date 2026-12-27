/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { NCheckbox, NSelect } from 'naive-ui'
import { reactive } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import ClosingWizard from '@/pages/closing-wizard/index.vue'
import AskAiPanel from '@/pages/closing-wizard/AskAiPanel.vue'
import FileDropzone from '@/components/business/FileDropzone.vue'
import { useWorkspaceViewStore } from '@/stores/workspaceView'

const harness = vi.hoisted(() => {
  // 模拟用户在「本月还有单据未上传」确认弹窗里点「继续结账」：放行步骤跳转并还原弹窗生命周期
  const autoConfirmImportGapDialog = (opts: any) => {
    if (String(opts?.title || '') !== '本月还有单据未上传') return
    opts?.onPositiveClick?.()
    opts?.onAfterLeave?.()
  }
  return {
    autoConfirmImportGapDialog,
    store: null as any,
    auth: null as any,
    route: { value: { query: {} as Record<string, string> } } as any,
    get: vi.fn(), post: vi.fn(), patch: vi.fn(), del: vi.fn(), push: vi.fn(), replace: vi.fn(),
    warning: vi.fn(), error: vi.fn(), success: vi.fn(),
    dialog: { warning: vi.fn(autoConfirmImportGapDialog), error: vi.fn(), success: vi.fn() },
    rdProjects: [] as any[],
    rdExpenseTypes: [] as any[],
  }
})
vi.mock('@/stores/entry', () => ({ useEntryStore: () => harness.store }))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => harness.auth }))
vi.mock('vue-router', () => ({
  useRouter: () => ({ push: harness.push, replace: harness.replace, currentRoute: harness.route }),
  RouterLink: { name: 'RouterLink', props: ['to'], template: '<a class="router-link-stub"><slot /></a>' },
}))
vi.mock('@/api/client', () => ({
  default: { get: harness.get, post: harness.post, patch: harness.patch, delete: harness.del }, makeIdempotencyKey: () => 'test-only',
}))
vi.mock('@/composables/useDeleteConfirm', () => ({ useDeleteConfirm: () => ({ confirmDelete: vi.fn() }) }))
vi.mock('@/api/rd', () => ({
  getRdProjects: async () => harness.rdProjects,
  getRdExpenseTypes: async () => ({ items: harness.rdExpenseTypes }),
}))
vi.mock('naive-ui', async (importOriginal) => ({
  ...await importOriginal<typeof import('naive-ui')>(),
  useMessage: () => ({ warning: harness.warning, error: harness.error, success: harness.success, info: vi.fn() }),
  useDialog: () => harness.dialog,
}))

beforeEach(() => {
  // 账套资料未加载（startDate 缺失）时向导回落到上月；需要其它默认月的用例自己覆盖 harness.auth
  harness.auth = { currentCompanyId: 'c_test_company', companies: [] }
  harness.rdProjects = []
  harness.rdExpenseTypes = []
  const pinia = createPinia()
  setActivePinia(pinia)
  useWorkspaceViewStore().setMode('accounting')
})

afterEach(() => {
  vi.clearAllMocks()
  harness.route.value.query = {}
})

describe('closing wizard settlement interaction', () => {
  it('confirms both original entries and removes them from the rendered unmatched column', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const entries = reactive<any[]>([
      { id: 'fee', title: '微信手续费', direction: 'expense', amount: 0.05, occurDate: `${month}-14`, category: '银行及金融手续费', source: 'wechat_bill', billingStatus: '' },
      { id: 'income', title: '微信原始收入', direction: 'income', amount: 5, occurDate: `${month}-14`, category: '主营业务收入', source: 'wechat_bill', billingStatus: '' },
    ])
    const statement = reactive({ id: 'bank', amount: 4.95, description: '财付通结算', transaction_date: `${month}-15`, matched_entry_id: '', matched_entry_ids: [] as string[] })
    harness.store = reactive({ activeEntries: entries, fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [statement] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/bank/ai-suggest') {
        if (statement.matched_entry_id) throw new Error('AI service unavailable after confirmation')
        return { suggestions: [{
        type: 'match', statementId: 'bank', matchedEntryId: 'fee', matchedEntryIds: ['fee', 'income'],
        matchedEntries: entries, statement: { amount: 4.95, description: '财付通结算' }, confidence: 0.95,
      }] }
      }
      if (url === '/api/bank/confirm-suggestion') {
        expect(payload.type).toBe('match')
        expect(payload.matched_entry_ids).toEqual(['fee', 'income'])
        statement.matched_entry_id = 'fee'
        statement.matched_entry_ids = ['fee', 'income', 'settlement']
        entries.forEach(entry => { entry.billingStatus = 'reconciled' })
        entries.push({ id: 'settlement', title: '微信净额结算', amount: 4.95,
          direction: 'owner_transfer', occurDate: `${month}-15`, category: '微信支付结算',
          billingStatus: 'reconciled', reconciliationType: 'wechat_settlement', voucherStatus: 'draft',
          voucherLines: { debit: [{ accountCode: '1002', amount: 4.95 }], credit: [{ accountCode: '1012001', amount: 4.95 }] },
        })
        return { status: 'matched', settlementEntryId: 'settlement', settlementStatus: 'draft' }
      }
      throw new Error(`Unexpected write: ${url}`)
    })
    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('第二步：银行流水智能对账与配平')
    expect(wrapper.text()).toContain('财付通结算')
    expect(wrapper.text()).toContain('确认配对')
    // 一笔流水合并多笔账目：必须保留调整勾选入口（否则只能盲点确认）
    expect(wrapper.text()).toContain('调整多票勾选')

    const confirmBtn = wrapper.findAll('button').find(button => button.text().includes('确认配对'))!
    await confirmBtn.trigger('click')
    await flushPromises()

    expect(harness.error).not.toHaveBeenCalled()
    expect(harness.post.mock.calls.filter(([url]) => url === '/api/bank/confirm-suggestion')).toHaveLength(1)
    expect(wrapper.text()).toContain('已认领并完成流水')

    wrapper.unmount()
  })
})

describe('closing wizard undo bank-created entry', () => {
  it('撤销原入账先解链再红冲，避免流水指向已冲销凭证', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const entries = reactive<any[]>([
      { id: 'fee-bank', title: '微信支付结算', direction: 'expense', amount: 4.95,
        occurDate: `${month}-15`, category: '银行及金融手续费', source: 'bank_import',
        billingStatus: '', voucherStatus: 'posted' },
    ])
    const statement = reactive({ id: 'bank', amount: 4.95, description: '财付通结算',
      transaction_date: `${month}-15`, matched_entry_id: '', matched_entry_ids: [] as string[] })
    harness.store = reactive({ activeEntries: entries, fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [statement] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/bank/ai-suggest') {
        if (statement.matched_entry_id) return { suggestions: [] }
        return { suggestions: [{
          type: 'match', statementId: 'bank', matchedEntryId: 'fee-bank', matchedEntryIds: ['fee-bank'],
          matchedEntries: entries, statement: { amount: 4.95, description: '财付通结算' }, confidence: 0.9,
        }] }
      }
      if (url === '/api/bank/confirm-suggestion') {
        expect(payload).toMatchObject({ statement_id: 'bank', type: 'match', matched_entry_ids: [] })
        return { status: 'unmatched', entryId: null, entryIds: [] }
      }
      if (url === '/api/record/entries/fee-bank/reverse') {
        entries.splice(0, entries.length)
        return { entry: { id: 'fee-bank', status: 'reversed' } }
      }
      throw new Error(`Unexpected write: ${url}`)
    })
    harness.dialog.warning.mockImplementation((opts: any) => {
      if (opts?.title === '撤销原入账') opts.onPositiveClick?.()
      if (String(opts?.title || '') === '本月还有单据未上传') {
        opts.onPositiveClick?.()
        opts.onAfterLeave?.()
      }
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    const undoBtn = wrapper.findAll('button').find(button => button.text().includes('撤销原入账'))!
    expect(undoBtn).toBeTruthy()
    await undoBtn.trigger('click')
    await flushPromises()

    const calls = harness.post.mock.calls.map(([url]) => url)
    const unlinkAt = calls.indexOf('/api/bank/confirm-suggestion')
    const reverseAt = calls.indexOf('/api/record/entries/fee-bank/reverse')
    expect(unlinkAt).toBeGreaterThanOrEqual(0)
    expect(reverseAt).toBeGreaterThan(unlinkAt)
    expect(harness.success).toHaveBeenCalledWith('原入账已撤销，该流水已回到待处理，可重新选择分类入账')

    wrapper.unmount()
  })

  it('期初薪酬冲销草稿遗留重推配对时可撤销原入账并删除草稿', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const entries = reactive<any[]>([
      {
        id: 'bank-bs-hpf',
        title: '社保公积金缴纳',
        direction: 'expense',
        amount: 2400,
        occurDate: `${month}-21`,
        category: '社保公积金',
        source: 'opening_payroll_settlement',
        billingStatus: '',
        voucherStatus: 'draft',
      },
    ])
    const statement = reactive({
      id: 'bs-hpf',
      amount: -2400,
      description: '杭州公共事业费 | 公积金:2610201445752 (对方: 杭州住房公积金管理中心)',
      transaction_date: `${month}-21`,
      matched_entry_id: '',
      matched_entry_ids: [] as string[],
    })
    harness.store = reactive({ activeEntries: entries, fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [statement] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: [
            {
              type: 'match',
              statementId: 'bs-hpf',
              matchedEntryId: 'bank-bs-hpf',
              matchedEntryIds: ['bank-bs-hpf'],
              matchedEntries: entries,
              statement: { amount: -2400, description: statement.description },
              confidence: 0.95,
            },
          ],
        }
      }
      if (url === '/api/bank/confirm-suggestion') {
        expect(payload).toMatchObject({ statement_id: 'bs-hpf', type: 'match', matched_entry_ids: [] })
        return { status: 'unmatched', entryId: null, entryIds: [] }
      }
      throw new Error(`Unexpected write: ${url}`)
    })
    harness.del.mockImplementation(async (url: string) => {
      if (url === '/api/record/entries/bank-bs-hpf') {
        entries.splice(0, entries.length)
        return { ok: true }
      }
      throw new Error(`Unexpected delete: ${url}`)
    })
    harness.dialog.warning.mockImplementation((opts: any) => {
      if (opts?.title === '撤销原入账') opts.onPositiveClick?.()
      if (String(opts?.title || '') === '本月还有单据未上传') {
        opts.onPositiveClick?.()
        opts.onAfterLeave?.()
      }
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    const undoBtn = wrapper.findAll('button').find(button => button.text().includes('撤销原入账'))!
    expect(undoBtn).toBeTruthy()
    await undoBtn.trigger('click')
    await flushPromises()

    expect(harness.del).toHaveBeenCalledWith('/api/record/entries/bank-bs-hpf')
    expect(harness.success).toHaveBeenCalledWith('原入账已撤销，该流水已回到待处理，可重新选择分类入账')

    wrapper.unmount()
  })
})

describe('closing wizard import gap prompt', () => {
  it('第 1 步单据未齐：状态条警示并弹确认，确认后同月不再重复弹', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const entries = reactive<any[]>([
      { id: 'income', title: '服务收入', direction: 'income', amount: 100, occurDate: `${month}-08`, category: '主营业务收入', source: 'manual', billingStatus: '' },
    ])
    const statement = reactive({ id: 'bank', amount: 100, description: '公户收款', transaction_date: `${month}-08`, matched_entry_id: 'income', matched_entry_ids: ['income'] })
    harness.store = reactive({ activeEntries: entries, fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [statement] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    // 首次调用先不自动确认，验证弹窗真的拦住了跳步（后续调用恢复默认的自动确认）
    harness.dialog.warning.mockImplementationOnce(() => {})
    const wrapper = mount(ClosingWizard)
    await flushPromises()

    // 状态条升为警告样式并列出缺失项；银行流水本月有 1 笔，已导入部分仍展示
    const bar = wrapper.find('.step-status-bar')
    expect(bar.classes()).toContain('step-status-bar--warning')
    expect(bar.text()).toContain('本月单据未齐')
    expect(bar.text()).toContain('已导入：银行流水 1 笔')
    expect(bar.text()).toContain('还未上传：发票、平台账单')

    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()
    expect(harness.dialog.warning).toHaveBeenCalledTimes(1)
    expect(harness.dialog.warning.mock.calls[0]?.[0]).toMatchObject({ title: '本月还有单据未上传' })
    expect(wrapper.text()).not.toContain('第二步：银行流水智能对账与配平')

    // 用户点「继续结账」→ 放行进第 2 步
    const dialogOptions = harness.dialog.warning.mock.calls[0]?.[0] as { onPositiveClick?: () => void }
    dialogOptions.onPositiveClick?.()
    await flushPromises()
    expect(wrapper.text()).toContain('第二步：银行流水智能对账与配平')

    // 回第 1 步再跳第 2 步：本月已确认过「继续」，不再重复弹
    await wrapper.findAll('.n-step')[0]!.trigger('click')
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()
    expect(harness.dialog.warning).toHaveBeenCalledTimes(1)

    wrapper.unmount()
  })
})

describe('closing wizard bulk confirm', () => {
  it('confirms every recognized suggestion, including matches, instead of only rule statements', async () => {
    // 旧实现把整批交给 /api/bank/batch-confirm-rules，该接口只处理规则类新记账，
    // match 类建议全被跳过，却仍然提示「已自动配平并入账 N 笔」。
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const statements = reactive<any[]>([
      { id: 's-match', amount: -100, description: '转出-云服务费', transaction_date: `${month}-18`, matched_entry_id: '' },
      { id: 's-new', amount: -25, description: '扣除-账户管理费', transaction_date: `${month}-20`, matched_entry_id: '' },
      { id: 's-fallback', amount: 2400, description: '转入-技术服务预付款', transaction_date: `${month}-22`, matched_entry_id: '' },
      { id: 's-review', amount: -50000, description: '往来款（对方: 通用供应商）', transaction_date: `${month}-23`, matched_entry_id: '' },
    ])
    const confirmed: any[] = []
    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: statements.filter(s => !s.matched_entry_id) }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: statements.filter(s => !s.matched_entry_id).map(s => {
            if (s.id === 's-match') {
              return {
                type: 'match', statementId: s.id, matchedEntryId: 'e-cloud', matchedEntryIds: ['e-cloud'],
                matchedEntry: { id: 'e-cloud', title: '云服务费' }, confidence: 1,
                statement: { date: s.transaction_date, description: s.description, amount: s.amount },
              }
            }
            if (s.id === 's-fallback') {
              return {
                type: 'new', statementId: s.id, confidence: 0.3,
                reason: '无法自动分类，已按流水收支方向生成草稿',
                suggestedEntry: { title: '技术服务预付款', category: '其他业务收入' },
                statement: { date: s.transaction_date, description: s.description, amount: s.amount },
              }
            }
            if (s.id === 's-review') {
              return {
                type: 'new', statementId: s.id, confidence: 0.98, requiresReview: true,
                rule: 'company_memory_rule',
                reviewReasons: ['本次金额明显高于历史规则范围'],
                suggestedEntry: { title: '信息技术服务费', category: '信息技术服务费' },
                statement: { date: s.transaction_date, description: s.description, amount: s.amount },
              }
            }
            return {
              type: 'new', statementId: s.id, confidence: 1,
              suggestedEntry: { title: '账户管理费', category: '财务费用-手续费' },
              statement: { date: s.transaction_date, description: s.description, amount: s.amount },
            }
          }),
        }
      }
      if (url === '/api/bank/confirm-suggestion') {
        confirmed.push(payload)
        const statement = statements.find(s => s.id === payload.statement_id)!
        statement.matched_entry_id = (payload.matched_entry_ids || [])[0] || 'created-entry'
        return { status: 'matched' }
      }
      throw new Error(`Unexpected write: ${url}`)
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    const cards = wrapper.findAll('.feed-card')
    // 单笔匹配不再给「核对已有账目」：匹配单据标题已可点开凭证，旧按钮只弹无落点提示
    expect(cards[0].text()).not.toContain('核对已有账目')
    expect(cards[0].text()).not.toContain('调整多票勾选')
    expect(cards[1].text()).toContain('详细记账')
    // 兜底草稿不能冒充「建议分类」
    expect(cards[2].text()).toContain('系统兜底分类')
    expect(cards[2].text()).toContain('按此入账')
    expect(cards[2].text()).not.toContain('建议分类')
    expect(wrapper.text()).toContain('规则待复核')

    const bulkButton = wrapper.findAll('button').find(button => button.text().includes('确认所选'))!
    expect(bulkButton.text()).toContain('(2)')
    await bulkButton.trigger('click')
    await flushPromises()

    expect(confirmed).toHaveLength(2)
    expect(confirmed.map(item => item.type).sort()).toEqual(['match', 'new'])
    expect(harness.post.mock.calls.some(([url]) => url === '/api/bank/batch-confirm-rules')).toBe(false)
    expect(harness.success).toHaveBeenCalledWith('已确认 2 笔流水')
    // 兜底草稿置信度低，不参与一键确认，仍留在待处理列表里
    expect(wrapper.text()).toContain('待处理 2 笔')

    wrapper.unmount()
  })

  it('surfaces suggestedSubAccount on the Step 2 card and confirms via ensure-sub + confirm-suggestion', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const statements = reactive<any[]>([
      {
        id: 's-sub',
        amount: -500,
        description: '海口市秀英区财税服务行业协会 · 转账支出 · 年会员',
        transaction_date: `${month}-20`,
        matched_entry_id: '',
      },
      {
        id: 's-normal',
        amount: -25,
        description: '扣除-账户管理费',
        transaction_date: `${month}-21`,
        matched_entry_id: '',
      },
    ])
    const ensuredSubs: any[] = []
    const confirmed: any[] = []
    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: statements.filter(s => !s.matched_entry_id) }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: statements.filter(s => !s.matched_entry_id).map(s => {
            if (s.id === 's-sub') {
              return {
                type: 'new',
                statementId: s.id,
                confidence: 0.45,
                reason: '行业协会年会员费，建议在管理费用下新建二级科目',
                suggestedEntry: {
                  title: '行业协会年会员费',
                  category: '其他支出',
                  suggestedSubAccount: { parentCode: '5602', name: '管理费用-协会会费' },
                },
                statement: { date: s.transaction_date, description: s.description, amount: s.amount },
              }
            }
            return {
              type: 'new',
              statementId: s.id,
              confidence: 1,
              suggestedEntry: { title: '账户管理费', category: '银行及金融手续费' },
              statement: { date: s.transaction_date, description: s.description, amount: s.amount },
            }
          }),
        }
      }
      if (url === '/api/ledger/accounts/ensure-sub') {
        ensuredSubs.push(payload)
        return { code: '5602018', name: '管理费用-协会会费', parent_code: '5602' }
      }
      if (url === '/api/bank/confirm-suggestion') {
        confirmed.push(payload)
        const statement = statements.find(s => s.id === payload.statement_id)!
        statement.matched_entry_id = 'created-sub-entry'
        return { status: 'created', entryId: 'created-sub-entry' }
      }
      throw new Error(`Unexpected write: ${url}`)
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    const subCard = wrapper.findAll('.feed-card').find(c => c.text().includes('海口市秀英区财税服务行业协会'))!
    expect(subCard).toBeTruthy()
    const cardText = subCard.text()
    expect(cardText).toContain('建议新建科目：')
    expect(cardText).toContain('管理费用-协会会费')
    expect(cardText).toContain('5602 下新建二级')
    expect(cardText).toContain('AI 建议建科')
    expect(cardText).toContain('建科并入账')
    expect(cardText).not.toContain('系统兜底分类')
    expect(cardText).not.toContain('待人工指定')

    // 建科类流水不自动纳入「一键批量勾选」，防止批量误建科目
    const bulkButton = wrapper.findAll('button').find(button => button.text().includes('确认所选'))!
    expect(bulkButton.text()).toContain('(1)')
    const subCheckbox = subCard.find('[role="checkbox"]')
    expect(subCheckbox.attributes('aria-checked')).toBe('false')
    expect(subCheckbox.classes()).toContain('n-checkbox--disabled')

    const createAndBookBtn = subCard.findAll('button').find(btn => btn.text().includes('建科并入账'))!
    await createAndBookBtn.trigger('click')
    await flushPromises()

    expect(ensuredSubs).toEqual([{ parent_code: '5602', name: '管理费用-协会会费' }])
    expect(confirmed).toHaveLength(1)
    expect(confirmed[0].statement_id).toBe('s-sub')
    expect(confirmed[0].new_entry).toMatchObject({
      category: '其他支出',
      accountCode: '5602018',
      accountName: '管理费用-协会会费',
    })

    wrapper.unmount()
  })

  it('shows 建科并配对 on matched fallback card with suggestedSubAccount and rebinds reposted entry id', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const statements = reactive<any[]>([
      {
        id: 's-match-sub',
        amount: -500,
        description: '海口市秀英区财税服务行业协会 · 转账支出 · 年会员',
        transaction_date: `${month}-20`,
        matched_entry_id: '',
      },
    ])
    const postedEntry = reactive({
      id: 'e-assoc-posted',
      title: '秀英区财税服务行业协会-会费',
      amount: 500,
      direction: 'expense',
      category: '其他支出',
      categorySource: 'fallback',
      source: 'invoice_import',
      payer: 'company_account',
      occurDate: `${month}-20`,
      voucherStatus: 'posted',
      status: 'posted',
      voucherLines: {
        debit: [{ accountCode: '5602999', accountName: '管理费用-其他', amount: 500 }],
        credit: [{ accountCode: '1002', accountName: '银行存款', amount: 500 }],
      },
    })
    const ensuredSubs: any[] = []
    const patched: any[] = []
    const confirmed: any[] = []
    harness.store = reactive({ activeEntries: [postedEntry], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: statements.filter(s => !s.matched_entry_id) }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.patch.mockImplementation(async (url: string, payload: any) => {
      patched.push({ url, payload })
      return {
        entry: {
          ...postedEntry,
          id: 'e-assoc-reposted',
          category: payload.category,
          accountCode: payload.accountCode,
          accountName: payload.accountName,
        },
      }
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: statements.filter(s => !s.matched_entry_id).map(s => ({
            type: 'match',
            statementId: s.id,
            matchedEntryId: postedEntry.id,
            matchedEntryIds: [postedEntry.id],
            matchedEntry: { ...postedEntry },
            matchedEntries: [{ ...postedEntry }],
            confidence: 0.99,
            fallbackCategory: true,
            requiresReview: true,
            suggestedSubAccount: { parentCode: '5602', name: '管理费用-协会会费' },
            statement: { date: s.transaction_date, description: s.description, amount: s.amount },
          })),
        }
      }
      if (url === '/api/ledger/accounts/ensure-sub') {
        ensuredSubs.push(payload)
        return { code: '5602018', name: '管理费用-协会会费', parent_code: '5602' }
      }
      if (url === '/api/bank/confirm-suggestion') {
        confirmed.push(payload)
        const statement = statements.find(s => s.id === payload.statement_id)!
        statement.matched_entry_id = payload.matched_entry_ids[0]
        return { status: 'matched' }
      }
      throw new Error(`Unexpected write: ${url}`)
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    const matchSubCard = wrapper.find('[data-statement-id="s-match-sub"]')
    expect(matchSubCard.exists()).toBe(true)
    const cardText = matchSubCard.text()
    expect(cardText).toContain('建议新建科目：')
    expect(cardText).toContain('管理费用-协会会费')
    expect(cardText).toContain('点「建科并配对」将自动建科并归入该科目')

    const primaryActionBtn = matchSubCard.find('button.reconcile-primary-btn')
    expect(primaryActionBtn.exists()).toBe(true)
    expect(primaryActionBtn.text()).toContain('建科并配对')
    expect(primaryActionBtn.text()).not.toContain('确认配对')
    expect(primaryActionBtn.classes()).not.toContain('n-button--secondary')

    await primaryActionBtn.trigger('click')
    await flushPromises()

    expect(ensuredSubs).toEqual([{ parent_code: '5602', name: '管理费用-协会会费' }])
    expect(patched).toHaveLength(1)
    expect(patched[0].url).toBe('/api/record/entries/e-assoc-posted')
    expect(patched[0].payload).toMatchObject({
      category: '管理费用-协会会费',
      accountCode: '5602018',
      accountName: '管理费用-协会会费',
      autoReverseRepost: true,
    })
    expect(confirmed).toHaveLength(1)
    expect(confirmed[0]).toMatchObject({
      statement_id: 's-match-sub',
      type: 'match',
      matched_entry_ids: ['e-assoc-reposted'],
    })

    wrapper.unmount()
  })
})

describe('closing wizard unified view', () => {
  it('opens the ordinary AI accountant with the selected closing month', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const aiEntry = wrapper.findAll('button').find(button => button.text().includes('AI 财务官'))
    expect(aiEntry).toBeTruthy()
    await aiEntry!.trigger('click')

    expect(harness.push).toHaveBeenCalledWith({
      path: '/copilot',
      query: {
        q: expect.stringContaining(`${month} 月度结账`),
      },
    })

    wrapper.unmount()
  })

  it('shows the three import steps in boss view and folds professional invoice columns', async () => {
    // 老板与会计共用同一套向导：导入入口必须在第一步，专业列默认收起
    useWorkspaceViewStore().setMode('boss')
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const entries = reactive<any[]>([
      { id: 'inv-1', title: '云服务发票', direction: 'expense', amount: 106, occurDate: `${month}-10`, source: 'invoice_import', billingStatus: '' },
    ])
    harness.store = reactive({ activeEntries: entries, fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async () => ({ suggestions: [] }))

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const text = wrapper.text()
    expect(text).toContain('导入发票与凭证')
    expect(text).toContain('导入平台账单')
    expect(text).toContain('导入银行流水')
    expect(text).toContain('去整页管理')

    const headers = () => wrapper.findAll('.report-table th').map(th => th.text())
    expect(headers()).toEqual(['日期', '凭证名称', '记账分类', '金额', '状态'])

    const toggle = wrapper.findAll('button').find(button => button.text().includes('展开明细'))!
    await toggle.trigger('click')
    expect(headers()).not.toContain('发票类型')
    expect(headers()).toContain('入账模式')
    expect(headers()).toContain('冲销 / 删除')

    // 第三步的专业核验默认折叠，老板只看到任务卡
    await wrapper.findAll('.n-step')[2]!.trigger('click')
    await flushPromises()
    expect(wrapper.find('.readiness-row').exists()).toBe(false)

    wrapper.unmount()
    useWorkspaceViewStore().setMode('accounting')
  })
})

describe('closing wizard duplicate guard', () => {
  it('offers pairing instead of repeating the booking when the same amount exists', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const statements = reactive<any[]>([
      { id: 's-dup', amount: -431.25, description: '转出-云服务费', transaction_date: `${month}-18`, matched_entry_id: '' },
    ])
    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: statements.filter(s => !s.matched_entry_id) }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: [{
            type: 'new', statementId: 's-dup', confidence: 1,
            suggestedEntry: { title: '腾讯云服务器费用', category: '信息技术服务费' },
            statement: { date: `${month}-18`, description: '转出-云服务费', amount: -431.25 },
          }],
        }
      }
      if (url === '/api/bank/confirm-suggestion') {
        const err: any = new Error('409')
        err.response = {
          data: {
            detail: {
              code: 'EXISTING_ENTRY_MATCH',
              candidateEntryIds: ['e-old'],
              entries: [{ id: 'e-old', title: '腾讯云服务器费用', date: `${month}-18` }],
            },
          },
        }
        throw err
      }
      throw new Error(`Unexpected write: ${url}`)
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    const accept = wrapper.findAll('button').find(button => button.text().includes('认可入账'))!
    await accept.trigger('click')
    await flushPromises()

    // 跳步前的「单据未上传」确认也会走 dialog.warning，这里只统计认可入账触发的配对确认
    const pairingCalls = harness.dialog.warning.mock.calls.filter(
      (call) => String((call[0] as { title?: string })?.title || '').includes('相同金额'),
    )
    expect(pairingCalls).toHaveLength(1)
    const options = pairingCalls[0][0]
    expect(options.title).toContain('相同金额')
    expect(options.positiveText).toBe('直接配对')
    expect(options.negativeText).toBe('确认是两笔，仍要记账')

    wrapper.unmount()
  })
})

describe('closing wizard payroll step', () => {
  function mountAtPayrollStep(sheet: any) {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    harness.route.value.query = { step: '2' }
    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      if (url.includes('/api/salary/sheets/')) return { ...sheet, month }
      return { items: [], records: [], summary: {} }
    })
    return { month, wrapper: mount(ClosingWizard) }
  }

  const accruedSheet = {
    id: 'sheet-1', status: 'accrued',
    accrual_voucher_id: 'v-accrue', payment_voucher_id: null,
    ss_paid_voucher_id: null, tax_paid_voucher_id: null,
    records: [{
      employee_name: '张三', department: '技术部',
      base_salary: 20000, bonus: 0,
      company_social_security: 6600, personal_social_security: 3700, personal_tax: 1500,
      net_salary: 14800, total_cost: 26600,
    }],
  }

  it('consumes the flat salary sheet payload and allows closing once accrued', async () => {
    // GET /api/salary/sheets/{month} 返回扁平工资表对象（无 sheet 包装层）。
    // 旧代码读 res.sheet 恒为 undefined → 结账被永久阻断。
    const { wrapper } = mountAtPayrollStep(accruedSheet)
    await flushPromises()

    // 已计提：直接收敛为单行提示（不渲染冗余的手动登记发薪/社保待办按钮），发薪扣款交由银行流水自动核销
    expect(wrapper.text()).toContain('员工薪酬已计提入账')
    expect(wrapper.text()).toContain('不阻断本月关账')
    expect(wrapper.text()).toContain('发薪与社保扣款将随银行流水自动核销')
    expect(wrapper.text()).not.toContain('登记发薪/社保')
    expect(wrapper.text()).not.toContain('确认发放记账')
    expect(wrapper.text()).not.toContain('确认缴纳社保')

    // 可展开查看工资明细表，且已计提不阻断进入下一步
    const detailBtn = wrapper.findAll('button').find(button => button.text().trim() === '明细')!
    await detailBtn.trigger('click')
    expect(wrapper.text()).toContain('¥14,800.00')
    expect(wrapper.text()).toContain('¥26,600.00')

    const nextButton = wrapper.findAll('button').find(button => button.text().includes('下一步'))!
    await nextButton.trigger('click')
    expect(harness.warning).not.toHaveBeenCalled()

    wrapper.unmount()
  })

  it('blocks closing when payroll has not been accrued', async () => {
    const { wrapper } = mountAtPayrollStep({
      ...accruedSheet,
      status: 'draft',
      accrual_voucher_id: null,
    })
    await flushPromises()

    expect(wrapper.text()).toContain('一键计提记账')

    const nextButton = wrapper.findAll('button').find(button => button.text().includes('下一步'))!
    await nextButton.trigger('click')
    expect(harness.warning).toHaveBeenCalledWith('本月在职员工工资尚未完成计提，请先计提后再结账（发放可延至次月）。')

    wrapper.unmount()
  })

  it('blocks payroll actions while the accrual voucher is pending review', async () => {
    const { wrapper } = mountAtPayrollStep({ ...accruedSheet, status: 'pending_review' })
    await flushPromises()

    expect(wrapper.text()).toContain('工资计提凭证正在等待审核')
    expect(wrapper.text()).toContain('计提凭证待审核')
    expect(wrapper.text()).not.toContain('待计提（阻断关账）')
    expect(wrapper.text()).not.toContain('确认缴纳社保')
    expect(wrapper.text()).not.toContain('社保怎么申报？')

    const nextButton = wrapper.findAll('button').find(button => button.text().includes('下一步'))!
    await nextButton.trigger('click')
    expect(harness.warning).toHaveBeenCalledWith('工资计提凭证正在等待审核，审核通过后才能继续。')

    wrapper.unmount()
  })

  it('does not block closing once salary, social and tax are all settled', async () => {
    const { wrapper } = mountAtPayrollStep({
      ...accruedSheet,
      status: 'paid', payment_voucher_id: 'v-pay', paymentStatus: 'posted',
      ss_paid_voucher_id: 'v-ss', hf_paid_voucher_id: 'v-hf', tax_paid_voucher_id: 'v-tax',
      ssPaymentStatus: 'posted', hfPaymentStatus: 'posted', taxPaymentStatus: 'posted',
    })
    await flushPromises()

    expect(wrapper.text()).toContain('员工薪酬与社保已结清')
    expect(wrapper.text()).not.toContain('发薪与社保扣款将随银行流水自动核销')

    const nextButton = wrapper.findAll('button').find(button => button.text().includes('下一步'))!
    await nextButton.trigger('click')
    expect(harness.warning).not.toHaveBeenCalled()

    wrapper.unmount()
  })

  it('shows one-click confirm CTA when salary sheet is identical to previous month', async () => {
    harness.post.mockResolvedValue({ ...accruedSheet, status: 'accrued' })
    const { month, wrapper } = mountAtPayrollStep({
      ...accruedSheet,
      status: 'draft',
      accrual_voucher_id: null,
      carryForward: {
        hasPreviousSheet: true,
        sourceMonth: '2026-09',
        isIdenticalToPrevious: true,
        changeReasons: [],
      },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('已自动带出 2026-09 工资与社保明细')
    expect(wrapper.text()).toContain('金额与上月一致')
    expect(wrapper.text()).toContain('有变化，去修改')
    const confirmBtn = wrapper.findAll('button').find(b => b.text().includes('与上月无变化，直接确认'))!
    expect(confirmBtn).toBeTruthy()
    await confirmBtn.trigger('click')
    await flushPromises()

    expect(harness.post).toHaveBeenCalledWith(
      `/api/salary/sheets/${month}/accrue`,
      expect.anything(),
    )

    wrapper.unmount()
  })

  it('displays carry-forward change reasons and confirms modified sheet', async () => {
    const { month, wrapper } = mountAtPayrollStep({
      ...accruedSheet,
      status: 'draft',
      accrual_voucher_id: null,
      carryForward: {
        hasPreviousSheet: true,
        sourceMonth: '2026-09',
        isIdenticalToPrevious: false,
        clearedBonusTotal: '1000.00',
        clearedDeductionTotal: '0.00',
        changeReasons: ['上月一次性奖金 ¥1,000.00 已自动清零', '累计预扣个税较上月 +¥30.00'],
      },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('已基于 2026-09 自动带出固定工资与社保')
    expect(wrapper.text()).toContain('上月一次性奖金 ¥1,000.00 已自动清零')
    expect(wrapper.text()).toContain('累计预扣个税较上月 +¥30.00')
    expect(wrapper.text()).toContain('有变化，去修改')
    expect(wrapper.text()).toContain('确认本月工资并计提')

    const editBtn = wrapper.findAll('button').find(b => b.text().includes('有变化，去修改'))!
    await editBtn.trigger('click')
    expect(harness.push).toHaveBeenCalledWith({
      path: '/mine/salary',
      query: { month, from: `/closing-wizard?month=${month}&step=2` },
    })

    wrapper.unmount()
  })
})

describe('closing wizard tiered matching and rule memory', () => {
  it('filters attention statements and passes rememberRule when confirming a suggestion', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const statements = reactive<any[]>([
      { id: 's-mem', amount: -0.74, description: '汇兑 | 附言: 小程序注册验证 (对方: 招商银行股份有限公司深圳高新园科创支行)', transaction_date: `${month}-04`, matched_entry_id: '' },
      { id: 's-doubt', amount: -880, description: '转出-未知外部转账', transaction_date: `${month}-08`, matched_entry_id: '' },
    ])
    const confirmPayloads: any[] = []
    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: statements.filter(s => !s.matched_entry_id) }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: [
            {
              type: 'new',
              statementId: 's-mem',
              confidence: 0.98,
              rule: 'company_memory_rule',
              reason: '命中企业记忆规则：「招商银行股份有限公司深圳高新园科创支行」自动归入其他应收款',
              suggestedEntry: { title: '其他应收款-招商银行', category: '其他应收款' },
              statement: { date: `${month}-04`, description: statements[0].description, amount: -0.74 },
            },
            {
              type: 'new',
              statementId: 's-doubt',
              confidence: 0.25,
              reason: '无法自动分类',
              suggestedEntry: { title: '未知外部转账', category: '其他支出' },
              statement: { date: `${month}-08`, description: statements[1].description, amount: -880 },
            },
          ],
        }
      }
      if (url === '/api/bank/confirm-suggestion') {
        confirmPayloads.push(payload)
        statements[0].matched_entry_id = 'bank-s-mem'
        return { status: 'created', entryId: 'bank-s-mem', savedRulePattern: '招商银行股份有限公司深圳高新园科创支行' }
      }
      throw new Error(`Unexpected write: ${url}`)
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('记忆规则 98%')
    expect(wrapper.text()).toContain('需要你拍板 (1)')

    // 点击「需要你拍板」分流胶囊，仅展示低置信度待人工指定流水
    const attentionPill = wrapper.findAll('.tier-pill').find(btn => btn.text().includes('需要你拍板'))!
    await attentionPill.trigger('click')
    expect(wrapper.findAll('.feed-card')).toHaveLength(1)
    expect(wrapper.findAll('.feed-card')[0]!.text()).toContain('未知外部转账')

    // 切回全部，点击第一条的「认可入账」，验证携带 rememberRule: true 并提示已沉淀规则
    const allPill = wrapper.findAll('.tier-pill').find(btn => btn.text().includes('全部'))!
    await allPill.trigger('click')
    expect(wrapper.findAll('.feed-card')).toHaveLength(2)

    const acceptBtn = wrapper.findAll('button').find(btn => btn.text().includes('认可入账'))!
    await acceptBtn.trigger('click')
    await flushPromises()

    expect(confirmPayloads).toHaveLength(1)
    expect(confirmPayloads[0].rememberRule).toBe(true)
    expect(harness.success).toHaveBeenCalledWith(
      expect.stringContaining('已沉淀规则：后续「招商银行股份有限公司深圳高新园科创支行」自动归入此科目'),
    )

    wrapper.unmount()
  })

  it('确认入账后默认沉淀规则且展示「撤销此次确认」，点击撤销后恢复待处理状态', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const statements = reactive<any[]>([
      { id: 's-undo', amount: -500, description: '汇兑 | 附言: 云资源续费 (对方: 阿里云计算有限公司)', transaction_date: `${month}-12`, matched_entry_id: '' },
    ])
    const confirmPayloads: any[] = []
    harness.store = reactive({ activeEntries: [] as any[], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: statements.filter(s => !s.matched_entry_id) }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: statements.filter(s => !s.matched_entry_id).map(s => ({
            type: 'new',
            statementId: s.id,
            confidence: 0.96,
            reason: '信息技术服务费特征',
            suggestedEntry: { title: '阿里云云资源续费', category: '信息技术服务费' },
            statement: { date: s.transaction_date, description: s.description, amount: s.amount },
          })),
        }
      }
      if (url === '/api/bank/confirm-suggestion') {
        confirmPayloads.push(payload)
        if (payload.type === 'new') {
          statements[0].matched_entry_id = 'bank-s-undo'
          return { status: 'created', entryId: 'bank-s-undo' }
        }
        if (payload.type === 'match' && Array.isArray(payload.matched_entry_ids) && payload.matched_entry_ids.length === 0) {
          statements[0].matched_entry_id = ''
          return { status: 'unmatched' }
        }
      }
      throw new Error(`Unexpected write: ${url}`)
    })
    harness.del.mockResolvedValue({ status: 'deleted' })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    expect(wrapper.find('.row-remember-pill').exists()).toBe(false)

    const acceptBtn = wrapper.findAll('button').find(btn => btn.text().includes('认可入账'))!
    await acceptBtn.trigger('click')
    await flushPromises()

    expect(confirmPayloads[0].rememberRule).toBe(true)
    expect(wrapper.findAll('.feed-card')).toHaveLength(0)

    const undoBar = wrapper.find('.recent-confirm-undo-bar')
    expect(undoBar.exists()).toBe(true)
    expect(undoBar.text()).toContain('撤销此次确认')
    await undoBar.findAll('button').find(btn => btn.text().includes('撤销此次确认'))!.trigger('click')
    await flushPromises()

    expect(confirmPayloads).toHaveLength(2)
    expect(confirmPayloads[1]).toMatchObject({ statement_id: 's-undo', type: 'match', matched_entry_ids: [] })
    expect(harness.del).toHaveBeenCalledWith('/api/record/entries/bank-s-undo')
    expect(wrapper.find('.recent-confirm-undo-bar').exists()).toBe(false)
    expect(wrapper.findAll('.feed-card')).toHaveLength(1)

    wrapper.unmount()
  })

  it('一付一退对冲流水显示「一并冲抵入账」，点一次同时确认两笔并支持成对撤销', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const statements = reactive<any[]>([
      { id: 's-pay', amount: -0.15, description: '汇兑 | 附言: 微信开放平台注册验证 (对方: 腾讯)', transaction_date: `${month}-30`, matched_entry_id: '' },
      { id: 's-ref', amount: 0.15, description: '汇兑 | 附言: 微信公众号注册退款 (对方: 腾讯)', transaction_date: `${month}-30`, matched_entry_id: '' },
    ])
    const confirmPayloads: any[] = []
    harness.store = reactive({ activeEntries: [] as any[], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: statements.filter(s => !s.matched_entry_id) }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: statements.filter(s => !s.matched_entry_id).map(s => (
            s.id === 's-pay'
              ? {
                  type: 'new', statementId: 's-pay', pairedStatementId: 's-ref', confidence: 0.9, rule: 'refund_pair',
                  suggestedEntry: { title: '往来暂付款', category: '往来款' },
                  statement: { date: s.transaction_date, description: s.description, amount: s.amount },
                }
              : {
                  type: 'new', statementId: 's-ref', pairedStatementId: 's-pay', confidence: 0.9, rule: 'refund_pair',
                  suggestedEntry: { title: '往来退款对冲', category: '往来退款' },
                  statement: { date: s.transaction_date, description: s.description, amount: s.amount },
                }
          )),
        }
      }
      if (url === '/api/bank/confirm-suggestion') {
        confirmPayloads.push(payload)
        if (payload.type === 'new') {
          const target = statements.find(s => s.id === payload.statement_id)!
          const entryId = `entry-${target.id}`
          target.matched_entry_id = entryId
          return { status: 'created', entryId }
        }
        if (payload.type === 'match' && Array.isArray(payload.matched_entry_ids) && payload.matched_entry_ids.length === 0) {
          const target = statements.find(s => s.id === payload.statement_id)!
          target.matched_entry_id = ''
          return { status: 'unmatched' }
        }
      }
      throw new Error(`Unexpected write: ${url}`)
    })
    harness.del.mockResolvedValue({ status: 'deleted' })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('一付一退对冲（净额 ¥0.00）')
    const pairBtns = wrapper.findAll('button').filter(btn => btn.text().includes('一并冲抵入账'))
    expect(pairBtns).toHaveLength(2)

    await pairBtns[0]!.trigger('click')
    await flushPromises()

    // 点一次同时确认了付款与退款两笔，且不沉淀规则
    expect(confirmPayloads).toHaveLength(2)
    expect(confirmPayloads.map(p => p.statement_id)).toEqual(['s-pay', 's-ref'])
    expect(confirmPayloads.every(p => p.rememberRule === undefined)).toBe(true)
    expect(wrapper.findAll('.feed-card')).toHaveLength(0)

    // 撤销此次确认同时退回两笔并删除两张草稿凭证
    const undoBar = wrapper.find('.recent-confirm-undo-bar')
    expect(undoBar.exists()).toBe(true)
    await undoBar.findAll('button').find(btn => btn.text().includes('撤销此次确认'))!.trigger('click')
    await flushPromises()

    expect(confirmPayloads).toHaveLength(4)
    expect(harness.del).toHaveBeenCalledWith('/api/record/entries/entry-s-pay')
    expect(harness.del).toHaveBeenCalledWith('/api/record/entries/entry-s-ref')
    expect(wrapper.findAll('.feed-card')).toHaveLength(2)

    wrapper.unmount()
  })

  it('「改分类」弹窗把账目分类放第一位，且切换分类自动同步凭证摘要（手改后不覆盖）', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const statements = reactive<any[]>([
      { id: 's-cat', amount: -500, description: '汇兑 | 附言: 往来款 (对方: 深度求索)', transaction_date: `${month}-31`, matched_entry_id: '' },
    ])
    const confirmPayloads: any[] = []
    harness.store = reactive({ activeEntries: [] as any[], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: statements }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: [{
            type: 'new',
            statementId: 's-cat',
            confidence: 0.85,
            suggestedEntry: { title: `信息技术服务费-${month}-31`, category: '信息技术服务费' },
            statement: { date: `${month}-31`, description: statements[0].description, amount: -500 },
          }],
        }
      }
      if (url === '/api/bank/confirm-suggestion') {
        confirmPayloads.push(payload)
        return { status: 'created', entryId: 'entry-s-cat' }
      }
      throw new Error(`Unexpected write: ${url}`)
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    const modifyBtn = wrapper.findAll('button').find(btn => btn.text().includes('改分类'))!
    await modifyBtn.trigger('click')
    await flushPromises()

    const vm = wrapper.vm as any
    // 1. 通用「分类-日期」预填标题自动清洗为「对手方 · 分类」
    expect(vm.manualForm.title).toBe('深度求索 · 信息技术服务费')

    // 1.5 默认精简展示：隐藏副标题与重复「将记入：」，默认展开业务说明 AI 帮判（且可点击收起/重开），折叠摘要备注
    expect(document.body.textContent).not.toContain('可调整归属科目、补充业务说明或研发归集')
    expect(document.body.textContent).not.toContain('将记入：')
    expect(document.body.textContent).toContain('不确定分类？写业务说明让 AI 帮判')
    expect(document.body.textContent).toContain('根据说明更新 AI 建议')
    expect(document.body.querySelector('.manual-dialog textarea')).not.toBeNull()
    expect(document.body.textContent).toContain('修改凭证摘要 / 添加备注')
    expect(document.body.querySelector('.manual-dialog .manual-dialog-close')).not.toBeNull()

    const manualAiToggle = Array.from(document.querySelectorAll<HTMLButtonElement>('.manual-dialog .manual-advanced-toggle'))
      .find(btn => btn.textContent?.includes('不确定分类？写业务说明让 AI 帮判'))!
    manualAiToggle.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await flushPromises()
    expect(document.body.querySelector('.manual-dialog textarea')).toBeNull()
    manualAiToggle.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await flushPromises()
    expect(document.body.querySelector('.manual-dialog textarea')).not.toBeNull()

    // 1.6 选中态只渲染单行「分类名 + 科目代码·名称」，不把下拉 hint 塞进 34px 输入框；白话提示直接平铺无灰框包裹
    const manualSelect = wrapper.findAllComponents(NSelect).find(s =>
      String(s.props('placeholder') || '').includes('搜索分类'),
    )
    expect(manualSelect?.props('renderTag')).toBe(vm.renderCategoryTag)
    const selectedTagVnode = vm.renderCategoryTag({
      option: {
        label: '股东投入',
        value: 'owner_transfer|股东投入|3001|实收资本',
        hint: '仅收款：股东投资款进公户',
      },
    })
    const tagText = JSON.stringify(selectedTagVnode)
    expect(tagText).toContain('cat-select-tag-value')
    expect(tagText).toContain('cat-select-tag-search')
    expect(tagText).toContain('股东投入')
    expect(tagText).toContain('3001 · 实收资本')
    expect(tagText).toContain('搜索分类 / 科目名 / 代码（当前：股东投入）')
    expect(tagText).not.toContain('仅收款：股东投资款进公户')

    vm.handleManualCategoryChange('expense|其他支出|5602099|管理费用-其他')
    await flushPromises()
    const plainHintEl = document.body.querySelector('.manual-dialog .manual-account-plain-hint')
    expect(plainHintEl?.textContent).toContain('无法归入专项的零星日常费用')
    expect(plainHintEl?.closest('.manual-account-summary')).toBeNull()

    // 2. 弹窗首项为「账目分类」，切换分类后自动同步凭证摘要
    const labels = Array.from(document.body.querySelectorAll('.manual-dialog .manual-form-label')).map(el => el.textContent?.trim())
    expect(labels[0]).toContain('账目分类')
    vm.handleManualCategoryChange('expense|办公费|5602001|管理费用-办公费')
    await flushPromises()
    expect(vm.manualForm.title).toBe('深度求索 · 办公费')

    // 3. 用户手动修改摘要后，再切换分类不会覆盖用户自定义标题
    vm.manualForm.title = '自定义采购摘要'
    vm.handleManualCategoryChange('expense|业务招待费|5602002|管理费用-业务招待费')
    await flushPromises()
    expect(vm.manualForm.title).toBe('自定义采购摘要')

    // 4. 清空摘要仍可提交，后端入账自动兜底生成「对方 · 分类」
    vm.manualForm.title = ''
    await vm.handleManualClassify()
    await flushPromises()
    expect(confirmPayloads).toHaveLength(1)
    expect(confirmPayloads[0].new_entry).toMatchObject({
      category: '业务招待费',
      title: '深度求索 · 业务招待费',
    })

    wrapper.unmount()
  })

  it('改分类下拉按流水方向过滤：付款隐藏收款专属项，收款隐藏费用项，往来结算双向保留', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const statements = reactive<any[]>([
      { id: 's-filter', amount: -434, description: '移动支付 | 附言: 还垫付款 (对方: 杨云飞)', transaction_date: `${month}-12`, matched_entry_id: '' },
    ])
    harness.store = reactive({ activeEntries: [] as any[], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: statements }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/bank/ai-suggest') return { suggestions: [] }
      throw new Error(`Unexpected write: ${url}`)
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    const vm = wrapper.vm as any

    // 全量清单保持不动：新增的「还老板垫付款」必须在
    const allValues = (vm.CATEGORY_OPTIONS as any[]).map(opt => String(opt.value || ''))
    expect(allValues).toContain('owner_transfer|股东垫付报销|2241|其他应付款-股东')

    const labelsOf = (options: any[]) => options.map(opt => String(opt.label || ''))

    // 付款流水（amount<0）：收款专属项被过滤，往来结算与 2241 通用项保留
    vm.manualTarget = { id: 's-filter', amount: -434, description: statements[0].description }
    await flushPromises()
    const paymentLabels = labelsOf(vm.manualCategoryOptions)
    expect(paymentLabels).toContain('还老板垫付款')
    expect(paymentLabels).toContain('股东垫付')
    expect(paymentLabels).toContain('员工垫付报销')
    expect(paymentLabels).toContain('其他应付款')
    expect(paymentLabels).not.toContain('往来款-收（暂收款）')
    expect(paymentLabels).not.toContain('股东投入')
    expect(paymentLabels).not.toContain('主营业务收入')
    // 空组头随之清理：收入组整组被滤掉后不再出现「── 收入 ──」
    expect(paymentLabels).not.toContain('── 收入 ──')

    // 收款流水（amount>0）：费用专属项被过滤，资本类与往来收款保留
    vm.manualTarget = { id: 's-filter', amount: 434, description: statements[0].description }
    await flushPromises()
    const receiptLabels = labelsOf(vm.manualCategoryOptions)
    expect(receiptLabels).toContain('股东投入')
    expect(receiptLabels).toContain('往来款-收（暂收款）')
    expect(receiptLabels).not.toContain('办公费')
    // 往来结算类（owner_transfer 非资本类）双向保留，借贷由后端按流水符号定
    expect(receiptLabels).toContain('还老板垫付款')

    wrapper.unmount()
  })

  it('opens boss ledger detail drawer when clicking summary card and navigates to target ledger', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const entries = reactive<any[]>([
      {
        id: 'e-reimb-1',
        title: '快递费',
        direction: 'expense',
        amount: 140,
        occurDate: `${month}-15`,
        category: '办公费',
        source: 'manual',
        payer: 'employee_personal:张三',
        billingStatus: 'has_invoice',
      },
    ])
    harness.store = {
      entries,
      activeEntries: entries,
      loadAll: vi.fn(async () => entries),
      updateEntry: vi.fn(),
    }
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [], total: 0 }
      if (url === '/api/bank/reconciliation-stats') return { total: 0, matched: 0, suggested: 0, pending: 0, manual: 0, rate: 100 }
      if (url === '/api/bank/suggestions') return { suggestions: [] }
      if (url === '/api/closing/readiness') return { checks: [] }
      if (url === '/api/tax/filing-obligations') return { obligations: [] }
      if (url === '/api/employees') return [{ id: 'emp-1', name: '张三' }]
      if (url === '/api/ledger/advance-balances') {
        return {
          month,
          items: [
            {
              payer: 'employee_personal:张三',
              kind: 'employee',
              name: '张三',
              opening: '0.00',
              advance: '140.00',
              reimbursed: '0.00',
              closing: '140.00',
              count: 1,
              lastDate: `${month}-15`,
              entries: [
                {
                  id: 'v-reimb-1',
                  sourceId: 'e-reimb-1',
                  date: `${month}-15`,
                  period: month,
                  summary: '快递费',
                  category: '办公费',
                  amount: '140.00',
                  direction: 'advance',
                  isCurrentMonth: true,
                },
              ],
            },
          ],
          totals: { opening: '0.00', advance: '140.00', reimbursed: '0.00', closing: '140.00' },
        }
      }
      return {}
    })

    const wrapper = mount(ClosingWizard, {
      global: {
        stubs: {
          SoloDrawer: {
            props: ['show', 'title'],
            template: '<div v-if="show" class="stub-solo-drawer"><div class="drawer-title">{{ title }}</div><slot /><slot name="footer" /></div>',
          },
        },
      },
    })
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    const cards = wrapper.findAll('.boss-ledger-card')
    expect(cards.length).toBe(3)

    // 第三张卡片为「公司欠老板/员工」，有 ¥140 垫付款，可点击
    const cardEmp = cards[2]!
    expect(cardEmp.text()).toContain('公司欠老板/员工')
    expect(cardEmp.text()).toContain('¥140.00')
    expect(cardEmp.classes()).toContain('clickable')

    // 点击卡片，展开抽屉
    await cardEmp.trigger('click')
    await flushPromises()

    expect(wrapper.find('.stub-solo-drawer').exists()).toBe(true)
    expect(wrapper.find('.drawer-title').text()).toContain('公司欠老板/员工垫付款明细')
    expect(wrapper.text()).toContain('快递费')
    expect(wrapper.text()).toContain('员工垫付 · 张三')

    // 抽屉底部提供直达「垫付未报销汇总」台账按钮
    const targetBtn = wrapper.findAll('button').find(b => b.text().includes('查看垫付未报销汇总'))!
    expect(targetBtn).toBeDefined()
    await targetBtn.trigger('click')
    await flushPromises()

    expect(harness.push).toHaveBeenCalledWith({
      path: '/reports/advance-balances',
      query: { month },
    })

    wrapper.unmount()
  })

  it('test_boss_ledger_card_excludes_reimbursed_advances_and_uses_2241_balance', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const entries = reactive<any[]>([
      {
        id: 'inv-zhipu',
        title: '发票-浙江智谱新篇科技有限公司',
        direction: 'expense',
        amount: 693.84,
        occurDate: `${month}-08`,
        category: '信息技术服务费',
        source: 'invoice_import',
        payer: 'boss_personal',
        billingStatus: 'reconciled',
        paymentDate: `${month}-26`,
        voucherStatus: 'posted',
      },
      {
        id: 'inv-baidu',
        title: '发票-北京百度网讯科技有限公司',
        direction: 'expense',
        amount: 1794.00,
        occurDate: `${month}-17`,
        category: '信息技术服务费',
        source: 'invoice_import',
        payer: 'boss_personal',
        billingStatus: 'reconciled',
        paymentDate: `${month}-26`,
        voucherStatus: 'posted',
      },
      {
        id: 'inv-deepseek',
        title: '发票-杭州深度求索人工智能基础技术研究有限公司',
        direction: 'expense',
        amount: 210.00,
        occurDate: `${month}-20`,
        category: '信息技术服务费',
        source: 'invoice_import',
        payer: 'boss_personal',
        billingStatus: 'has_invoice',
        voucherStatus: 'posted',
      },
      {
        id: 'reim-bs-1-inv-baidu',
        title: '报销垫付款-发票-北京百度网讯科技有限公司',
        direction: 'owner_transfer',
        amount: 1794.00,
        occurDate: `${month}-26`,
        category: '股东垫付报销',
        source: 'bank_import',
        payer: 'boss_personal',
        billingStatus: 'reconciled',
        paymentDate: `${month}-26`,
        voucherStatus: 'posted',
      },
    ])
    harness.store = {
      entries,
      activeEntries: entries,
      loadAll: vi.fn(async () => entries),
      fetchEntries: vi.fn(async () => entries),
      updateEntry: vi.fn(),
    }
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [], total: 0 }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      if (url === '/api/ledger/advance-balances') {
        return {
          month,
          items: [
            {
              payer: 'boss_personal',
              kind: 'boss',
              name: '老板（股东）',
              opening: '481.33',
              advance: '2697.84',
              reimbursed: '2969.17',
              closing: '210.00',
              count: 9,
              lastDate: `${month}-26`,
              entries: [
                {
                  id: 'v-deepseek',
                  sourceId: 'inv-deepseek',
                  date: `${month}-20`,
                  period: month,
                  summary: '发票-杭州深度求索人工智能基础技术研究有限公司',
                  category: '信息技术服务费',
                  amount: '210.00',
                  direction: 'advance',
                  isCurrentMonth: true,
                },
              ],
            },
          ],
          totals: {
            opening: '481.33',
            advance: '2697.84',
            reimbursed: '2969.17',
            closing: '210.00',
          },
        }
      }
      return {}
    })

    const wrapper = mount(ClosingWizard, {
      global: {
        stubs: {
          SoloDrawer: {
            props: ['show', 'title'],
            template: '<div v-if="show" class="stub-solo-drawer"><div class="drawer-title">{{ title }}</div><slot /><slot name="footer" /></div>',
          },
        },
      },
    })
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    const cards = wrapper.findAll('.boss-ledger-card')
    const bossCard = cards[2]!
    expect(bossCard.text()).toContain('¥210.00')
    expect(bossCard.text()).not.toContain('¥2,697.84')
    expect(bossCard.text()).toContain('本月已报销 ¥2,969.17')

    // 已确认入账去向单据不含 reim-* 报销还款凭证自身
    const confirmedIds = ((wrapper.vm as any).confirmedExceptionEntries || []).map((e: any) => e.id)
    expect(confirmedIds).not.toContain('reim-bs-1-inv-baidu')

    // 抽屉明细只含未报销的 DeepSeek，不含已报销的智谱/百度云
    await bossCard.trigger('click')
    await flushPromises()
    const drawer = wrapper.find('.stub-solo-drawer')
    expect(drawer.exists()).toBe(true)
    expect(drawer.text()).toContain('杭州深度求索人工智能基础技术研究有限公司')
    expect(drawer.text()).not.toContain('浙江智谱新篇科技有限公司')
    expect(drawer.text()).not.toContain('北京百度网讯科技有限公司')

    wrapper.unmount()
  })

  it('批量过账确认清单正确识别股东投入为资金流入、去掉日期后缀并附带科目代码', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const entries = reactive<any[]>([
      {
        id: 'e-owner-in',
        title: '杨云飞 · 股东投入',
        direction: 'owner_transfer',
        amount: 50000,
        occurDate: `${month}-22`,
        category: '股东投入',
        accountCode: '3001',
        accountName: '实收资本',
        voucherStatus: 'draft',
      },
      {
        id: 'e-it-fee',
        title: `信息技术服务费-${month}-31`,
        direction: 'expense',
        amount: 500,
        occurDate: `${month}-31`,
        category: '信息技术服务费',
        voucherStatus: 'draft',
      },
    ])
    harness.store = reactive({
      activeEntries: entries,
      fetchEntries: vi.fn(async () => {}),
    })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/bank/ai-suggest') return { suggestions: [] }
      throw new Error(`Unexpected write: ${url}`)
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const list = (wrapper.vm as any).batchPostEntries
    expect(list).toHaveLength(2)
    expect(list[0]).toMatchObject({
      id: 'e-owner-in',
      isOutflow: false,
      displayTitle: '杨云飞 · 股东投入',
      subtitle: '股东投入 · 实收资本 3001',
      shortDate: `${month.slice(5, 7)}-22`,
    })
    expect(list[1]).toMatchObject({
      id: 'e-it-fee',
      isOutflow: true,
      displayTitle: '信息技术服务费',
      shortDate: `${month.slice(5, 7)}-31`,
    })
    expect(list[1].subtitle).toContain('5602015')

    wrapper.unmount()
  })
})

describe('closing wizard pending entry two-step flow', () => {
  function setupPendingEntry(overrides: Record<string, any> = {}) {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const entries = reactive<any[]>([{
      id: 'e-tencent',
      title: '腾讯云服务器',
      direction: 'expense',
      amount: 481.33,
      occurDate: `${month}-18`,
      category: '业务招待费',
      source: 'invoice_import',
      invoiceNumber: 'INV-TENCENT-1',
      billingStatus: '',
      voucherStatus: 'draft',
      ...overrides,
    }])
    harness.route.value.query = { step: '2' }
    harness.store = reactive({ activeEntries: entries, fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/invoice/classify-entry/e-tencent') {
        return { category: '信息技术服务费', reason: '云服务器属于信息技术服务' }
      }
      if (url === '/api/record/entries/e-tencent/voucher-preview') {
        const category = payload?.category || '业务招待费'
        const isTech = category === '信息技术服务费'
        return {
          entryId: 'e-tencent', status: 'draft', direction: 'expense', category,
          payer: payload?.payer || 'company_account',
          paymentStatus: payload?.paymentStatus || '',
          amount: '481.33', source: 'rule', willReverse: false, warnings: [],
          debit: [{
            accountCode: isTech ? '5602015' : '5602002',
            accountName: isTech ? '管理费用-信息技术服务费' : '管理费用-业务招待费',
            amount: '481.33',
          }],
          credit: [{ accountCode: '2241', accountName: '其他应付款', amount: '481.33', partnerName: '股东' }],
        }
      }
      if (url === '/api/bank/ai-suggest') return { suggestions: [] }
      return {}
    })
    harness.patch.mockImplementation(async () => ({
      entry: { id: 'e-tencent', voucherLines: { debit: [], credit: [] } },
    }))
    return { month, entries }
  }

  it('第一步只选付款人：不发 PATCH，原地展开科目预览并采纳 AI 建议', async () => {
    setupPendingEntry()
    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const card = wrapper.find('.pending-entry-card')
    expect(card.exists()).toBe(true)
    const bossBtn = card.findAll('button').find(button => button.text() === '老板垫付')!
    await bossBtn.trigger('click')
    await flushPromises()

    // 关键：第一步绝不落库，否则单据会立刻从待确认列表消失
    expect(harness.patch).not.toHaveBeenCalled()
    expect(card.find('.pending-entry-footer').exists()).toBe(false)
    expect(wrapper.find('.pending-entry-plan').exists()).toBe(true)
    expect(wrapper.find('.pending-entry-plan-lines .plan-line.is-compact').exists()).toBe(true)
    const planText = wrapper.find('.pending-entry-plan').text()
    expect(planText).toContain('信息技术服务费')
    expect(planText).toContain('5602015')
    expect(planText).toContain('2241')
    expect(planText).toContain('往来：股东')
    // AI 建议替换了进口时错分的「业务招待费」，并重新预览了科目
    const previewCalls = harness.post.mock.calls.filter(call => String(call[0]).endsWith('/voucher-preview'))
    expect(previewCalls.length).toBe(2)
    expect(previewCalls[0][1]).toMatchObject({ payer: 'boss_personal', category: '业务招待费' })
    expect(previewCalls[1][1]).toMatchObject({ payer: 'boss_personal', category: '信息技术服务费' })

    wrapper.unmount()
  })

  it('点「认可入账」才发 PATCH：付款人 + 确认后的分类 + 自动红冲重记', async () => {
    setupPendingEntry()
    const wrapper = mount(ClosingWizard)
    await flushPromises()

    await wrapper.find('.pending-entry-card').findAll('button').find(button => button.text() === '老板垫付')!.trigger('click')
    await flushPromises()

    const accept = wrapper.find('.pending-entry-plan').findAll('button').find(button => button.text() === '认可入账')!
    await accept.trigger('click')
    await flushPromises()

    expect(harness.patch).toHaveBeenCalledTimes(1)
    const [url, payload] = harness.patch.mock.calls[0]
    expect(url).toBe('/api/record/entries/e-tencent')
    expect(payload).toMatchObject({
      payer: 'boss_personal',
      category: '信息技术服务费',
      autoReverseRepost: true,
    })

    wrapper.unmount()
  })

  it('「还没付款」只发 paymentStatus，不带 payer', async () => {
    setupPendingEntry()
    const wrapper = mount(ClosingWizard)
    await flushPromises()

    await wrapper.find('.pending-entry-card').findAll('button').find(button => button.text() === '还没付款')!.trigger('click')
    await flushPromises()
    await wrapper.find('.pending-entry-plan').findAll('button').find(button => button.text() === '认可入账')!.trigger('click')
    await flushPromises()

    const payload = harness.patch.mock.calls[0][1]
    expect(payload.paymentStatus).toBe('unpaid')
    expect(payload.payer).toBeUndefined()
    expect(payload.category).toBe('信息技术服务费')

    wrapper.unmount()
  })

  it('「更改付款人」把卡片退回第一步，账上没有任何变化', async () => {
    setupPendingEntry()
    const wrapper = mount(ClosingWizard)
    await flushPromises()

    await wrapper.find('.pending-entry-card').findAll('button').find(button => button.text() === '老板垫付')!.trigger('click')
    await flushPromises()
    await wrapper.find('.pending-entry-plan').findAll('button').find(button => button.text() === '更改付款人')!.trigger('click')
    await flushPromises()

    expect(wrapper.find('.pending-entry-plan').exists()).toBe(false)
    expect(wrapper.find('.pending-entry-card .pending-entry-footer').exists()).toBe(true)
    expect(harness.patch).not.toHaveBeenCalled()

    wrapper.unmount()
  })

  it('「修改单据」打开修改弹窗并预置付款人', async () => {
    setupPendingEntry()
    const wrapper = mount(ClosingWizard)
    await flushPromises()

    await wrapper.find('.pending-entry-card').findAll('button').find(button => button.text() === '老板垫付')!.trigger('click')
    await flushPromises()
    await wrapper.find('.pending-entry-plan').findAll('button').find(button => button.text() === '修改单据')!.trigger('click')
    await flushPromises()

    // NModal 走 teleport，内容挂在 document.body 上
    expect(document.body.querySelector('.manual-dialog-title')?.textContent).toBe('修改单据')
    expect(document.body.querySelector('.manual-dialog .manual-dialog-close')).not.toBeNull()
    expect(document.body.textContent).toContain('老板个人垫付')
    expect(document.body.textContent).toContain('不确定分类？写业务说明让 AI 帮判')
    expect(document.body.textContent).toContain('让 AI 根据说明重新建议')
    expect(document.body.querySelector('.manual-dialog textarea')).not.toBeNull()
    expect(document.body.textContent).toContain('修改账目标题')
    expect(document.body.textContent).toContain('5602015')
    expect(document.body.textContent).not.toContain('将记入：5602015')
    expect(document.body.querySelector('.manual-stmt-banner')).not.toBeNull()

    // 账目分类支持按分类名、科目名、科目代码搜索，且按支出方向过滤掉纯收入类
    const categorySelect = wrapper.findAllComponents(NSelect).find((s) =>
      String(s.props('placeholder') || '').includes('搜索分类'),
    )
    expect(categorySelect).toBeTruthy()
    expect(categorySelect!.props('filterable')).toBe(true)
    const filterFn = categorySelect!.props('filter') as (pattern: string, opt: any) => boolean
    expect(filterFn('5602011', { label: '咨询费', value: 'expense|咨询费|5602011|管理费用-咨询费' })).toBe(true)
    expect(filterFn('咨询', { label: '咨询费', value: 'expense|咨询费|5602011|管理费用-咨询费' })).toBe(true)
    const options = (categorySelect!.props('options') as any[]) || []
    expect(options.some((o) => String(o.value || '').startsWith('income|'))).toBe(false)

    wrapper.unmount()
  })

  it('「修改单据」支持搜索全部公司末级会计科目（如 5601006 销售费用-差旅费）并在预览与保存透传 accountCode', async () => {
    setupPendingEntry()
    const baseGet = harness.get.getMockImplementation()!
    const previewPayloads: any[] = []
    const patchPayloads: any[] = []

    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/ledger/accounts') {
        return {
          accounts: [
            { code: '5601', name: '销售费用', type: '费用', parentCode: '损益-费用类', level: 1, isLeaf: true },
            { code: '5601006', name: '差旅费', type: '费用', parentCode: '5601', level: 2, isLeaf: true },
            { code: '1002', name: '银行存款', type: '资产', parentCode: '资产类', level: 1, isLeaf: true },
          ],
        }
      }
      return baseGet(url)
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/record/entries/e-tencent/voucher-preview') {
        previewPayloads.push(payload)
        return {
          entryId: 'e-tencent', status: 'draft', direction: 'expense',
          category: payload?.category || '信息技术服务费',
          payer: payload?.payer || 'company_account', paymentStatus: payload?.paymentStatus || '',
          amount: '481.33', source: 'rule', willReverse: false, warnings: [],
          debit: [{
            accountCode: payload?.accountCode || '5602015',
            accountName: payload?.accountName || '管理费用-信息技术服务费',
            amount: '481.33',
          }],
          credit: [{ accountCode: '1002', accountName: '银行存款', amount: '481.33' }],
        }
      }
      if (url === '/api/bank/ai-suggest') return { suggestions: [] }
      return {}
    })
    harness.patch.mockImplementation(async (url: string, payload: any) => {
      patchPayloads.push({ url, payload })
      return { entry: { id: 'e-tencent' } }
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    await wrapper.find('.pending-entry-card').findAll('button').find(button => button.text() === '老板垫付')!.trigger('click')
    await flushPromises()
    await wrapper.find('.pending-entry-plan').findAll('button').find(button => button.text() === '修改单据')!.trigger('click')
    await flushPromises()

    const vm = wrapper.vm as any
    // 未输入搜索词时，下拉只保留常见分类
    expect(vm.editVoucherCategoryOptions.some((o: any) => String(o.value || '').includes('|5601006|'))).toBe(false)

    // 输入关键词搜索时，追加「全部会计科目」并能搜到 5601006 销售费用-差旅费
    vm.editVoucherCategoryQuery = '5601006'
    await flushPromises()
    const salesTravelOpt = vm.editVoucherCategoryOptions.find((o: any) => String(o.value || '').includes('|5601006|'))
    expect(salesTravelOpt).toMatchObject({
      label: '销售费用-差旅费',
      value: 'expense|销售费用-差旅费|5601006|销售费用-差旅费',
    })

    // 选中后触发预览与保存均透传 accountCode/accountName
    vm.editVoucherForm.categoryValue = salesTravelOpt.value
    await vm.loadEditVoucherPreview(vm.editVoucherTargetEntry)
    await flushPromises()
    expect(previewPayloads.at(-1)).toMatchObject({
      category: '销售费用-差旅费',
      accountCode: '5601006',
      accountName: '销售费用-差旅费',
    })

    const saveBtn = Array.from(document.querySelectorAll<HTMLButtonElement>('.manual-dialog-actions button'))
      .find(btn => btn.textContent?.includes('保存修改'))!
    saveBtn.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await flushPromises()
    expect(patchPayloads).toHaveLength(1)
    expect(patchPayloads[0]).toMatchObject({
      url: '/api/record/entries/e-tencent',
      payload: {
        category: '销售费用-差旅费',
        accountCode: '5601006',
        accountName: '销售费用-差旅费',
      },
    })

    wrapper.unmount()
  })

  it('已过账凭证在第二步提示将红冲重记', async () => {
    setupPendingEntry({ voucherStatus: 'posted' })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/invoice/classify-entry/e-tencent') {
        return { category: '信息技术服务费', reason: '云服务器' }
      }
      if (url === '/api/record/entries/e-tencent/voucher-preview') {
        return {
          entryId: 'e-tencent', status: 'posted', direction: 'expense', category: '信息技术服务费',
          payer: payload?.payer || '', paymentStatus: '', amount: '481.33',
          source: 'rule', willReverse: true, warnings: [],
          debit: [{ accountCode: '5602015', accountName: '管理费用-信息技术服务费', amount: '481.33' }],
          credit: [{ accountCode: '2241', accountName: '其他应付款', amount: '481.33', partnerName: '股东' }],
        }
      }
      if (url === '/api/bank/ai-suggest') return { suggestions: [] }
      return {}
    })
    const wrapper = mount(ClosingWizard)
    await flushPromises()

    await wrapper.find('.pending-entry-card').findAll('button').find(button => button.text() === '老板垫付')!.trigger('click')
    await flushPromises()

    expect(wrapper.find('.pending-entry-plan').text()).toContain('红冲原凭证')

    wrapper.unmount()
  })

  it('收款待确认「修改单据」使用「收款去向：」、plan-lines-stack 对齐分录并格式化两位小数金额', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    setupPendingEntry({
      id: 'e-alipay',
      title: '支付宝账单汇总-2026-11-19~2026-11-19',
      direction: 'income',
      amount: 5,
      occurDate: `${month}-19`,
      category: '主营业务收入',
      source: 'alipay_bill',
      invoiceNumber: '',
      voucherStatus: 'draft',
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/record/entries/e-alipay/voucher-preview') {
        return {
          entryId: 'e-alipay',
          status: 'draft',
          direction: 'income',
          category: payload?.category || '主营业务收入',
          payer: payload?.payer || 'platform_balance',
          paymentStatus: payload?.paymentStatus || '',
          amount: '5',
          source: 'rule',
          willReverse: false,
          warnings: [],
          debit: [{ accountCode: '1012099', accountName: '其他货币资金-其他平台待结算', amount: 5 }],
          credit: [
            { accountCode: '5001', accountName: '主营业务收入', amount: 4.95 },
            { accountCode: '2221026', accountName: '应交税费-应交增值税（小规模纳税人专用）', amount: 0.05 },
          ],
        }
      }
      if (url === '/api/bank/ai-suggest') return { suggestions: [] }
      return {}
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    await wrapper.find('.pending-entry-card').findAll('button').find(button => button.text() === '在平台未提现')!.trigger('click')
    await flushPromises()
    await wrapper.find('.pending-entry-plan').findAll('button').find(button => button.text() === '修改单据')!.trigger('click')
    await flushPromises()

    const bodyText = document.body.textContent || ''
    expect(bodyText).toContain('收款去向：在平台未提现')
    expect(bodyText).not.toContain('付款人：在平台未提现')
    expect(bodyText).toContain('¥5.00')
    expect(bodyText).toContain('¥4.95')
    expect(bodyText).toContain('¥0.05')
    expect(document.body.querySelectorAll('.manual-form-item .pending-entry-plan-lines .plan-lines-stack .plan-line').length).toBe(3)

    wrapper.unmount()
  })

  it('未匹配进项命中同主体收款流水时提示「平台坐扣」，选还原毛收入展示 5001+2221026 预览并保存', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    setupPendingEntry({
      id: 'e-helipay',
      title: '发票-广州合利宝支付科技有限公司',
      sellerName: '广州合利宝支付科技有限公司',
      direction: 'expense',
      amount: 22.02,
      occurDate: `${month}-14`,
      category: '信息技术服务费',
      source: 'invoice_import',
      invoiceNumber: 'INV-HELIPAY-1',
      voucherStatus: 'draft',
    })
    const baseGet = harness.get.getMockImplementation()!
    const previewPayloads: any[] = []
    const patchPayloads: any[] = []
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') {
        return {
          items: [
            {
              id: 'stmt-helipay-in',
              amount: 677.96,
              description: '小额普通 · 汇来米结算款 (对方: 广州合利宝支付科技有限公司)',
              transaction_date: `${month}-28`,
              matched_entry_id: '',
            },
          ],
        }
      }
      return baseGet(url)
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/record/entries/e-helipay/voucher-preview') {
        previewPayloads.push(payload)
        return {
          entryId: 'e-helipay',
          status: 'draft',
          direction: 'expense',
          category: payload?.category || '信息技术服务费',
          payer: payload?.payer || 'platform_fee_deduct',
          paymentStatus: payload?.paymentStatus || '',
          amount: '22.02',
          source: 'rule',
          willReverse: false,
          warnings: [],
          debit: [{ accountCode: '5602015', accountName: '管理费用-信息技术服务费', amount: '22.02' }],
          credit: [
            { accountCode: '5001', accountName: '主营业务收入', amount: '21.80' },
            { accountCode: '2221026', accountName: '应交增值税（小规模纳税人专用）', amount: '0.22' },
          ],
        }
      }
      if (url === '/api/bank/ai-suggest') return { suggestions: [] }
      return {}
    })
    harness.patch.mockImplementation(async (url: string, payload: any) => {
      patchPayloads.push({ url, payload })
      return { entry: { id: 'e-helipay' } }
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const card = wrapper.find('.pending-entry-card')
    expect(card.text()).toContain('检测到公户有同主体收款结算')
    const deductTrigger = card.findAll('button').find(btn => btn.text().includes('平台坐扣'))!
    expect(deductTrigger).toBeTruthy()
    await deductTrigger.trigger('click')
    await flushPromises()

    const grossOption = Array.from(document.body.querySelectorAll('.n-dropdown-option'))
      .find(el => el.textContent?.includes('还原毛收入'))
    expect(grossOption).toBeTruthy()
    const grossBody = (grossOption!.querySelector('.n-dropdown-option-body') || grossOption!) as HTMLElement
    grossBody.click()
    await flushPromises()

    expect(previewPayloads.at(-1)).toMatchObject({ payer: 'platform_fee_deduct' })
    const planText = wrapper.find('.pending-entry-plan').text()
    expect(planText).toContain('5602015')
    expect(planText).toContain('5001')
    expect(planText).toContain('2221026')

    const confirmBtn = wrapper.find('.pending-entry-plan').findAll('button').find(btn => btn.text().includes('认可入账'))!
    await confirmBtn.trigger('click')
    await flushPromises()

    expect(patchPayloads).toHaveLength(1)
    expect(patchPayloads[0]).toMatchObject({
      url: '/api/record/entries/e-helipay',
      payload: { payer: 'platform_fee_deduct' },
    })

    wrapper.unmount()
  })

  it('公户收款流水存在同主体服务费进项时展示对称提示与跳转按钮，且已选冲应收时警示勿重复记收入', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    setupPendingEntry({
      id: 'e-helipay-pending',
      title: '发票-广州合利宝支付科技有限公司',
      sellerName: '广州合利宝支付科技有限公司',
      direction: 'expense',
      amount: 22.02,
      occurDate: `${month}-14`,
      category: '信息技术服务费',
      source: 'invoice_import',
      invoiceNumber: 'INV-HELIPAY-2',
      billingStatus: '',
      voucherStatus: 'draft',
    })
    const stmtObj = {
      id: 'stmt-helipay-in',
      amount: 677.96,
      description: '小额普通 · 汇来米结算款 (对方: 广州合利宝支付科技有限公司)',
      transaction_date: `${month}-28`,
      matched_entry_id: '',
    }
    const baseGet = harness.get.getMockImplementation()!
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') {
        return {
          items: [stmtObj],
        }
      }
      return baseGet(url)
    })
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: [
            {
              statementId: 'stmt-helipay-in',
              type: 'new',
              confidence: 0.95,
              reason: '系统根据收款特征识别',
              suggestedEntry: {
                direction: 'income',
                category: '主营业务收入',
                title: '收款-广州合利宝支付科技有限公司',
              },
            },
          ],
        }
      }
      return {}
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const stmtCard = wrapper.find('[data-statement-id="stmt-helipay-in"]')
    expect(stmtCard.exists()).toBe(true)
    const hint = stmtCard.find('.statement-platform-fee-hint')
    expect(hint.exists()).toBe(true)
    expect(hint.text()).toContain('下方有同主体服务费进项（¥22.02）')
    expect(hint.find('.plan-inline-link').text()).toContain('查看下方发票')
    // 未核查前不可被勾选批量静默入账
    expect((wrapper.vm as any).isSelectableForBatch(stmtObj)).toBe(false)
    expect(stmtCard.find('.n-checkbox').classes()).toContain('n-checkbox--disabled')

    wrapper.unmount()

    // 若下方发票已确认按「平台坐扣·冲减应收差额」入账，收款流水卡片提示勿重复记收入
    harness.store.activeEntries = [{
      id: 'e-helipay-recv',
      title: '发票-广州合利宝支付科技有限公司',
      sellerName: '广州合利宝支付科技有限公司',
      direction: 'expense',
      amount: 22.02,
      occurDate: `${month}-14`,
      category: '信息技术服务费',
      source: 'invoice_import',
      invoiceNumber: 'INV-HELIPAY-3',
      payer: 'platform_fee_receivable',
      billingStatus: '',
      voucherStatus: 'draft',
    }]
    const wrapperRecv = mount(ClosingWizard)
    await flushPromises()
    const recvHint = wrapperRecv.find('[data-statement-id="stmt-helipay-in"] .statement-platform-fee-hint')
    expect(recvHint.exists()).toBe(true)
    expect(recvHint.text()).toContain('勿再按主营业务收入重复入账')
    expect((wrapperRecv.vm as any).isSelectableForBatch(stmtObj)).toBe(false)

    wrapperRecv.unmount()

    // 已找到汇来米原收入/手续费并给出合并核销建议时，本笔是结算到账；
    // 不能再提示「直接按主营业务收入入账」，否则会诱导重复记收入。
    harness.store.activeEntries = [{
      id: 'e-helipay-pending-2',
      title: '发票-广州合利宝支付科技有限公司',
      sellerName: '广州合利宝支付科技有限公司',
      direction: 'expense',
      amount: 22.02,
      occurDate: `${month}-14`,
      category: '信息技术服务费',
      source: 'invoice_import',
      invoiceNumber: 'INV-HELIPAY-4',
      billingStatus: '',
      voucherStatus: 'draft',
    }]
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: [{
            statementId: 'stmt-helipay-in',
            type: 'match',
            confidence: 0.95,
            rule: 'huilaimi_detail_match',
            reason: '汇来米原账目净额与到账金额一致，可一键合并对账',
            matchedEntryId: 'hui-income',
            matchedEntryIds: ['hui-income', 'hui-fee'],
            matchedEntries: [
              { id: 'hui-income', title: '汇来米收款', source: 'huilaimi_bill', amount: 680, direction: 'income' },
              { id: 'hui-fee', title: '汇来米手续费', source: 'huilaimi_bill', amount: 2.04, direction: 'expense' },
            ],
          }],
        }
      }
      return {}
    })
    const wrapperMatch = mount(ClosingWizard)
    await flushPromises()
    const matchCard = wrapperMatch.find('[data-statement-id="stmt-helipay-in"]')
    expect(matchCard.exists()).toBe(true)
    expect(matchCard.text()).toContain('确认配对')
    // 平台账单组按凭证性质标注，不再两个 chip 都显示同一个客户名
    expect(matchCard.text()).toContain('原收入 ¥680.00')
    expect(matchCard.text()).toContain('手续费 ¥2.04')
    expect(matchCard.text()).not.toContain('汇来米手续费-')
    expect(matchCard.find('.statement-platform-fee-hint').exists()).toBe(false)

    wrapperMatch.unmount()
  })
})

describe('closing wizard 研发项目费用归集快捷选项', () => {
  function setupRdPendingEntry(overrides: Record<string, any> = {}) {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    harness.route.value.query = { step: '2' }
    harness.store = reactive({
      activeEntries: [{
        id: 'e-rd',
        title: '发票-腾讯云计算（北京）有限责任公司',
        direction: 'expense',
        amount: 481.33,
        occurDate: `${month}-18`,
        category: '其他支出',
        source: 'invoice_import',
        invoiceNumber: 'INV-RD-1',
        billingStatus: '',
        voucherStatus: 'draft',
        ...overrides,
      }],
      fetchEntries: vi.fn(async () => {}),
    })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/invoice/classify-entry/e-rd') {
        // AI 也判定为研发支出：第二步不应把用户已经看到的研发分类覆盖回普通科目
        return { category: '研发支出-费用化支出', reason: '云服务费属于研发直接投入' }
      }
      if (url === '/api/record/entries/e-rd/voucher-preview') {
        const category = payload?.category || '其他支出'
        const isRd = category === '研发支出-费用化支出'
        return {
          entryId: 'e-rd', status: 'draft', direction: 'expense', category,
          payer: payload?.payer || 'company_account',
          paymentStatus: payload?.paymentStatus || '',
          amount: '481.33', source: 'rule', willReverse: false, warnings: [],
          debit: [{
            accountCode: isRd ? '430100102' : '5602015',
            accountName: isRd ? '研发支出-费用化支出-直接投入' : '管理费用-信息技术服务费',
            amount: '481.33',
          }],
          credit: [{ accountCode: '2241', accountName: '其他应付款', amount: '481.33', partnerName: '股东' }],
        }
      }
      if (url === '/api/bank/ai-suggest') return { suggestions: [] }
      return {}
    })
    harness.patch.mockImplementation(async () => ({
      entry: { id: 'e-rd', voucherLines: { debit: [], credit: [] } },
    }))
    return { month }
  }

  it('分类为研发支出时常驻归集子表单，单项目账套自动预填项目', async () => {
    const { month } = setupRdPendingEntry({ category: '研发支出-费用化支出' })
    harness.rdProjects = [{
      id: 'p-1', code: 'RD-001', name: '智能记账引擎', status: 'active',
      startDate: `${month}-01`, endDate: '', initiationDocumentStatus: 'complete',
      createdAt: '', updatedAt: '',
    }]
    harness.rdExpenseTypes = [{ value: 'direct_input', label: '直接投入', accountCode: '430100102' }]

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.find('.pending-entry-card').findAll('button').find(b => b.text() === '老板垫付')!.trigger('click')
    await flushPromises()

    const rdBox = wrapper.find('.pending-entry-rd')
    expect(rdBox.exists()).toBe(true)
    expect(rdBox.text()).toContain('研发项目归集')
    expect(rdBox.text()).toContain('按凭证金额 100% 直接归集')
    // 单项目账套默认带出项目，少一次点击
    expect(rdBox.text()).toContain('RD-001 · 智能记账引擎')

    // 明细未补齐时点「认可入账」只提示，不发 PATCH
    const accept = wrapper.find('.pending-entry-plan').findAll('button').find(b => b.text() === '认可入账')!
    await accept.trigger('click')
    await flushPromises()
    expect(harness.patch).not.toHaveBeenCalled()
    expect(harness.warning).toHaveBeenCalledWith('请先选择研发项目和费用类别')

    wrapper.unmount()
  })

  it('研发子表单填齐后「认可入账」带研发字段，落 4301 明细科目', async () => {
    const { month } = setupRdPendingEntry({ category: '研发支出-费用化支出' })
    harness.rdProjects = [{
      id: 'p-1', code: 'RD-001', name: '智能记账引擎', status: 'active',
      startDate: `${month}-01`, endDate: '', initiationDocumentStatus: 'complete',
      createdAt: '', updatedAt: '',
    }]
    harness.rdExpenseTypes = [{ value: 'direct_input', label: '直接投入', accountCode: '430100102' }]

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.find('.pending-entry-card').findAll('button').find(b => b.text() === '老板垫付')!.trigger('click')
    await flushPromises()

    // 预填项目后仍需选费用类别：直接驱动子表单的更新事件（模拟用户在选择器里选中）
    const rdSelects = wrapper.find('.pending-entry-rd-fields').findAllComponents(NSelect)
    expect(rdSelects.length).toBe(2)
    rdSelects[1]!.vm.$emit('update:value', 'direct_input')
    await flushPromises()

    const accept = wrapper.find('.pending-entry-plan').findAll('button').find(b => b.text() === '认可入账')!
    await accept.trigger('click')
    await flushPromises()

    expect(harness.patch).toHaveBeenCalledTimes(1)
    const [url, payload] = harness.patch.mock.calls[0]
    expect(url).toBe('/api/record/entries/e-rd')
    expect(payload).toMatchObject({
      payer: 'boss_personal',
      category: '研发支出-费用化支出',
      rdProjectId: 'p-1',
      rdExpenseType: 'direct_input',
      rdAllocationMethod: 'direct',
      rdOriginalAmount: '481.33',
      autoReverseRepost: true,
    })

    wrapper.unmount()
  })

  it('账号内没有有效研发项目时不出现研发子表单，也没有研发分类', async () => {
    setupRdPendingEntry()
    harness.rdProjects = [{
      id: 'p-draft', code: 'RD-D', name: '草稿项目', status: 'draft',
      startDate: '2020-01-01', endDate: '', initiationDocumentStatus: 'missing',
      createdAt: '', updatedAt: '',
    }]
    harness.rdExpenseTypes = [{ value: 'direct_input', label: '直接投入', accountCode: '430100102' }]

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.find('.pending-entry-card').findAll('button').find(b => b.text() === '老板垫付')!.trigger('click')
    await flushPromises()

    expect(wrapper.find('.pending-entry-rd').exists()).toBe(false)
    expect(wrapper.find('.pending-entry-plan-category').text()).not.toContain('研发支出-费用化支出')
    expect(wrapper.find('.pending-entry-plan-controls').text()).not.toContain('研发支出-费用化支出')

    wrapper.unmount()
  })

  it('已过账凭证不开放内联研发归集（后端只允许冲销重记）', async () => {
    const { month } = setupRdPendingEntry({ voucherStatus: 'posted', status: 'posted' })
    harness.rdProjects = [{
      id: 'p-1', code: 'RD-001', name: '智能记账引擎', status: 'active',
      startDate: `${month}-01`, endDate: '', initiationDocumentStatus: 'complete',
      createdAt: '', updatedAt: '',
    }]
    harness.rdExpenseTypes = [{ value: 'direct_input', label: '直接投入', accountCode: '430100102' }]

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.find('.pending-entry-card').findAll('button').find(b => b.text() === '老板垫付')!.trigger('click')
    await flushPromises()

    expect(wrapper.find('.pending-entry-rd').exists()).toBe(false)

    wrapper.unmount()
  })
})

describe('closing wizard post-closing todo card', () => {
  function setupClosedMonth(options: { todos: any[] }) {
    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url.includes('/close-checks')) return { periodStatus: 'closed', canClose: true, checks: [] }
      if (url === '/api/todos') return { todos: options.todos, autoResolved: [], autoResolvedCount: 0 }
      return { items: [], records: [], summary: {} }
    })
  }

  it('renders the pending todo summary on the closed-period ceremony view and routes each row', async () => {
    setupClosedMonth({
      todos: [
        { id: 'f-1', key: 'f-1', type: 'filing', category: 'filing', title: '征期临近 - 增值税（2026-10）', desc: '截止 2026-11-15（剩 10 天）', priority: 'medium', done: false, dismissed: false, meta: { ruleId: 'filing_deadline' } },
        { id: 't-1', key: 't-1', type: 'task', title: '办公用品采购 - 补充票据', desc: '缺少对应发票', priority: 'medium', done: false, dismissed: false, meta: { entryId: 'e-9', ruleId: 'missing_document' } },
        { id: 't-2', key: 't-2', type: 'task', title: '已办结事项', priority: 'medium', done: true, dismissed: false, meta: {} },
      ],
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await flushPromises()

    expect(wrapper.text()).toContain('结账成功')
    expect(wrapper.text()).toContain('结账后待办')
    expect(wrapper.text()).toContain('2 件待处理')
    expect(wrapper.text()).toContain('征期临近 - 增值税（2026-10）')
    // 已办结条目不进卡片
    expect(wrapper.text()).not.toContain('已办结事项')

    const rows = wrapper.findAll('.closing-todo-row')
    expect(rows).toHaveLength(2)
    await rows[0].trigger('click')
    expect(harness.push).toHaveBeenCalledWith('/tax-filing?period=2026-Q4')
    await rows[1].trigger('click')
    expect(harness.push).toHaveBeenCalledWith('/ledger/e-9')

    const viewAll = wrapper.findAll('button').find(b => b.text().includes('查看全部'))!
    await viewAll.trigger('click')
    expect(harness.push).toHaveBeenCalledWith('/todos')

    wrapper.unmount()
  })

  it('hides the todo card entirely when nothing is pending', async () => {
    setupClosedMonth({ todos: [{ id: 't-1', key: 't-1', type: 'task', title: '全部办结项', priority: 'medium', done: true, dismissed: false, meta: {} }] })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await flushPromises()

    expect(wrapper.text()).toContain('结账成功')
    expect(wrapper.find('.closing-todo-card').exists()).toBe(false)

    wrapper.unmount()
  })
})

describe('closing wizard default month', () => {
  it('启用月就是本月的公司默认落在启用月，不选启用前的上月', async () => {
    const now = new Date()
    const currentKey = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`
    const previousKey = (() => {
      const prev = new Date(now.getFullYear(), now.getMonth() - 1, 1)
      return `${prev.getFullYear()}-${String(prev.getMonth() + 1).padStart(2, '0')}`
    })()
    harness.auth = {
      currentCompanyId: 'c_new_company',
      companies: [{ company_id: 'c_new_company', name: '本月新公司', startDate: `${currentKey}-01` }],
    }
    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/periods/available') return { months: [] }
      if (url === '/api/bank/statements') return { items: [] }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const monthSelect = wrapper.findAllComponents(NSelect)[0]!
    expect(monthSelect.props('value')).toBe(currentKey)
    const optionValues = (monthSelect.props('options') as { value: string }[]).map(option => option.value)
    expect(optionValues).toContain(currentKey)
    expect(optionValues).not.toContain(previousKey)

    wrapper.unmount()
  })
})

describe('closing wizard company region entry', () => {
  it('links straight to the company province e-tax portal when 注册地 is set', async () => {
    harness.auth = {
      currentCompanyId: 'c_zj',
      companies: [{ company_id: 'c_zj', name: '杭州测试主体', province: '浙江省', city: '' }],
    }
    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async () => ({ suggestions: [] }))

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    // 注册地已填：不再让用户去省份地图里再选一次
    const entry = wrapper.findAll('a.guide-entry-link')
      .find(link => link.text().includes('去电子税务局'))
    expect(entry, '发票卡片缺电子税务局入口').toBeTruthy()
    expect(entry!.attributes('href')).toBe('https://etax.zhejiang.chinatax.gov.cn')

    wrapper.unmount()
  })
})

describe('closing wizard platform bill multi-platform import', () => {
  it('keeps the upload area reachable after an import so the other platform can be imported too', async () => {
    // 回归：平台账单卡片曾是单文件状态机——导入微信后上传区被 v-show 收起，
    // 只剩「重新导入」，同月想再导支付宝账单无路可走（用户 2026-11 反馈）。
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/platform-bill/parse') {
        const calls = harness.post.mock.calls.filter(([u]) => u === '/api/platform-bill/parse').length
        if (calls > 2) {
          return {
            platform: 'huilaimi',
            valid: [{ date: `${month}-15`, product_name: '汇来米订单', status: 'SUCCESS', order_amount: 66, fee: 0.2, refund_amount: 0, settled_amount: 65.8 }],
            errors: [],
            summary: { totalCount: 1, 总交易单数: 1, 订单总金额: 66, 退款总金额: 0, 手续费总金额: 0.2, periodStart: `${month}-15`, periodEnd: `${month}-15` },
            total: 1,
          }
        }
        return calls > 1
          ? {
            platform: 'alipay',
            valid: [{ date: `${month}-12`, product_name: '支付宝订单', status: 'SUCCESS', order_amount: 88, fee: 0.53, refund_amount: 0, settled_amount: 87.47 }],
            errors: [],
            summary: { 总交易单数: 1, 订单总金额: 88, 退款总金额: 0, 手续费总金额: 0.53, periodStart: `${month}-12`, periodEnd: `${month}-12` },
            total: 1,
          }
          : {
            platform: 'wechat',
            valid: [{ date: `${month}-10`, product_name: '微信订单', status: 'SUCCESS', order_amount: 100, fee: 0.6, refund_amount: 0, settled_amount: 99.4 }],
            errors: [],
            summary: { 总交易单数: 1, 订单总金额: 100, 退款总金额: 0, 手续费总金额: 0.6, periodStart: `${month}-10`, periodEnd: `${month}-10` },
            total: 1,
          }
      }
      if (url === '/api/platform-bill/import') {
        return { imported: 1, failed: 0, ignored_duplicates: 0, results: [{ status: 'success', title: '账单汇总' }] }
      }
      if (url === '/api/bank/ai-suggest') return { suggestions: [] }
      throw new Error(`Unexpected write: ${url}`)
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const platformDropzone = () => wrapper.findAllComponents(FileDropzone)
      .find(item => String(item.props('title') || '').includes('汇来米账单上传'))!
    const dropzoneVisible = () => platformDropzone().element.style.display !== 'none'
    expect(dropzoneVisible()).toBe(true)
    // 回归：两个平台的导出指引必须在上传前就能看到（以前按已解析平台只显示一个，
    // 没导过的人等于没有说明书）
    expect(wrapper.text()).toContain('微信账单怎么导出？')
    expect(wrapper.text()).toContain('支付宝账单怎么导出？')
    // 发票卡片同样要在上传前给出「从哪导出」的入口，并可直接跳到税局
    expect(wrapper.text()).toContain('发票在哪下载？')
    const taxEntry = wrapper.findAll('a.guide-entry-link')
      .find(link => link.text().includes('去电子税务局'))
    expect(taxEntry, '发票卡片缺电子税务局直达入口').toBeTruthy()
    expect(taxEntry!.attributes('href')).toBe('https://12366.chinatax.gov.cn/bsfw/onlinetaxation/main')

    // 第一份：微信账单 → 预览态收起上传区
    platformDropzone().vm.$emit('file', new File(['wechat'], 'wechat.csv', { type: 'text/csv' }))
    await flushPromises()
    expect(wrapper.text()).toContain('微信订单')
    expect(dropzoneVisible()).toBe(false)

    await wrapper.findAll('button').find(button => button.text().includes('生成账单汇总凭证'))!.trigger('click')
    await flushPromises()
    expect(harness.success).toHaveBeenCalled()
    expect(wrapper.text()).toContain('微信支付账单已导入')
    // 关键断言：导入成功后上方上传区保持露出（避免再多出一份「继续导入其他账单」重复按钮）
    expect(dropzoneVisible()).toBe(true)
    expect(wrapper.text()).not.toContain('继续导入其他账单')

    // 第二份：支付宝账单直接拖入 → 退出上一份的「已导入」态并进入新预览
    platformDropzone().vm.$emit('file', new File(['alipay'], 'alipay.csv', { type: 'text/csv' }))
    await flushPromises()
    expect(wrapper.text()).toContain('支付宝订单')
    expect(wrapper.text()).not.toContain('微信支付账单已导入')
    expect(wrapper.text()).toContain('支付宝')

    // 第三份：汇来米 Excel 账单 → 通用模板引擎接入后，卡片同样支持预览与平台标识
    platformDropzone().vm.$emit('file', new File(['huilaimi'], 'huilaimi.xlsx', { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' }))
    await flushPromises()
    expect(wrapper.text()).toContain('汇来米订单')
    expect(wrapper.text()).toContain('汇来米')

    wrapper.unmount()
  })
})

describe('closing wizard prior paid invoice link', () => {
  function setupPriorPaidEntry(candidates: any[], statements: any[] = []) {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const entries = reactive<any[]>([{
      id: 'e-deepseek',
      title: '发票-杭州深度求索人工智能基础技术研究有限公司',
      direction: 'expense',
      amount: 500,
      occurDate: `${month}-25`,
      category: '其他支出',
      source: 'invoice_import',
      invoiceNumber: '26332000004655508586',
      billingStatus: '',
      voucherStatus: 'draft',
    }])
    harness.route.value.query = { step: '2' }
    harness.store = reactive({ activeEntries: entries, fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: statements }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/invoices/prior-payment/candidates') {
        expect(payload.entryIds).toEqual(['e-deepseek'])
        return { candidates: { 'e-deepseek': candidates } }
      }
      if (url === '/api/invoices/prior-payment/link') {
        expect(payload).toMatchObject({ invoiceEntryId: 'e-deepseek', priorEntryId: 'prior-pay-1' })
        entries.splice(0, entries.length) // 后端已删除本月草稿
        return { invoiceIds: ['inv-1'], priorEntry: { id: 'prior-pay-1', summary: '信息技术服务费', occurredOn: '2026-05-31', status: 'posted' } }
      }
      if (url === '/api/bank/ai-suggest') return { suggestions: [] }
      return {}
    })
    return { month, entries }
  }

  const counterpartyCandidate = {
    entryId: 'prior-pay-1',
    summary: '信息技术服务费-2026-05-31',
    occurredOn: '2026-05-31',
    status: 'posted',
    amount: '500.00',
    statementDescription: '汇兑 | 附言: 往来款 (对方: 杭州深度求索人工智能基础技术研究有限公司)',
    confidence: 'counterparty',
  }

  it('检测到前期已入账付款：卡片直接给挂接建议，确认后不再重复入账', async () => {
    setupPriorPaidEntry([counterpartyCandidate])
    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const suggestion = wrapper.find('.prior-paid-suggestion')
    expect(suggestion.exists()).toBe(true)
    expect(suggestion.text()).toContain('检测到该款项已于 2026-05-31')
    expect(suggestion.text()).toContain('信息技术服务费-2026-05-31')

    await suggestion.find('button')!.trigger('click')
    await flushPromises()
    // 确认弹窗说明后果， positive 才真正落库
    const dialogOptions = harness.dialog.warning.mock.calls
      .map((call) => call[0] as any)
      .find((opts) => opts?.title === '挂接到前期已入账凭证？')
    expect(dialogOptions).toBeTruthy()
    expect(dialogOptions.content).toContain('不再生成新费用凭证')
    dialogOptions.onPositiveClick()
    await flushPromises()

    expect(harness.post.mock.calls.some(([url]) => url === '/api/invoices/prior-payment/link')).toBe(true)
    expect(harness.success).toHaveBeenCalledWith(expect.stringContaining('已挂接'))
    expect(wrapper.find('.pending-entry-card').exists()).toBe(false)

    wrapper.unmount()
  })

  it('仅弱匹配候选：不自动建议，走「前期已付款」展开列表手动挂接', async () => {
    setupPriorPaidEntry([{ ...counterpartyCandidate, confidence: 'amount_only', statementDescription: '' }])
    const wrapper = mount(ClosingWizard)
    await flushPromises()

    expect(wrapper.find('.prior-paid-suggestion').exists()).toBe(false)
    const chip = wrapper.find('.pending-entry-card').findAll('button').find(b => b.text().includes('前期已付款'))!
    await chip.trigger('click')
    await flushPromises()

    const panel = wrapper.find('.prior-paid-panel')
    expect(panel.exists()).toBe(true)
    expect(panel.text()).toContain('信息技术服务费-2026-05-31')

    await panel.findAll('button').find(b => b.text() === '挂接')!.trigger('click')
    await flushPromises()
    const dialogOptions = harness.dialog.warning.mock.calls
      .map((call) => call[0] as any)
      .find((opts) => opts?.title === '挂接到前期已入账凭证？')
    dialogOptions.onPositiveClick()
    await flushPromises()

    expect(harness.post.mock.calls.some(([url]) => url === '/api/invoices/prior-payment/link')).toBe(true)
    expect(wrapper.find('.pending-entry-card').exists()).toBe(false)

    wrapper.unmount()
  })

  it('没有等额前期付款：展开后明确提示先查前期流水', async () => {
    setupPriorPaidEntry([])
    const wrapper = mount(ClosingWizard)
    await flushPromises()

    expect(wrapper.find('.prior-paid-suggestion').exists()).toBe(false)
    const chip = wrapper.find('.pending-entry-card').findAll('button').find(b => b.text().includes('前期已付款'))!
    await chip.trigger('click')
    await flushPromises()

    expect(wrapper.find('.prior-paid-panel').text()).toContain('未找到金额一致的前期已入账款项')
    expect(harness.post.mock.calls.some(([url]) => url === '/api/invoices/prior-payment/link')).toBe(false)

    wrapper.unmount()
  })

  it('当月已有疑似流水：显示关联疑似流水，不再叠加前期挂接建议条', async () => {
    // 回归 2026-10：王翼发票既有当月疑似流水、又收到无关的前期报销凭证建议，
    // 两条提示打架且前期那条是「报销」两字交集造成的误报。
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const statement = {
      id: 'stmt-deepseek',
      amount: -500,
      description: '汇兑 | 附言: deepseek调用服务费 (对方: 杭州深度求索人工智能基础技术研究有限公司)',
      transaction_date: `${month}-31`,
      matched_entry_id: '',
      matched_entry_ids: [],
    }
    setupPriorPaidEntry([{
      entryId: 'prior-baoxiao-626',
      summary: '报销垫付款-发票-深圳市腾讯计算机系统有限公司',
      occurredOn: '2026-06-26',
      status: 'posted',
      amount: '500.00',
      statementDescription: '汇兑 | 附言: 报销微信开放平台认证费用 (对方: 杨云飞)',
      confidence: 'counterparty',
    }], [statement])
    const wrapper = mount(ClosingWizard)
    await flushPromises()

    expect(wrapper.find('.prior-paid-suggestion').exists()).toBe(false)
    const matchBanner = wrapper.find('.pending-entry-card .statement-match-suggestion')
    expect(matchBanner.exists()).toBe(true)
    expect(matchBanner.find('button').text()).toContain('关联疑似流水')
    const card = wrapper.find('.pending-entry-card')
    const actions = card.findAll('button').map(b => b.text())
    expect(actions.some(text => text.includes('关联疑似流水'))).toBe(true)
    expect(actions.some(text => text.includes('前期已付款'))).toBe(true)
    expect(card.text()).toContain('疑似对应')
    expect(card.find('.pending-entry-footer').text()).toContain('不是这笔？选其他去向：')

    wrapper.unmount()
  })

  it('点击「关联疑似流水」直接提交 match 配对并刷新', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const statement = {
      id: 'stmt-deepseek',
      amount: -500,
      description: '汇兑 | 附言: deepseek调用服务费 (对方: 杭州深度求索人工智能基础技术研究有限公司)',
      transaction_date: `${month}-31`,
      matched_entry_id: '',
      matched_entry_ids: [],
    }
    setupPriorPaidEntry([], [statement])
    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const matchBtn = wrapper.find('.pending-entry-card .statement-match-suggestion button')
    expect(matchBtn.text()).toContain('关联疑似流水')
    await matchBtn.trigger('click')
    await flushPromises()

    const confirmCall = harness.post.mock.calls.find(([url]) => url === '/api/bank/confirm-suggestion')
    expect(confirmCall?.[1]).toMatchObject({
      statement_id: 'stmt-deepseek',
      type: 'match',
      matched_entry_ids: ['e-deepseek'],
    })
    expect(harness.success).toHaveBeenCalledWith(expect.stringContaining('已关联发票并完成核对'))
    expect(wrapper.find('.recent-confirm-undo-bar').text()).toContain('关联流水')

    wrapper.unmount()
  })

  it('金额有差额的流水不再暗示疑似对应：¥210 发票不认领 ¥200 流水', async () => {
    // 回归 2026-10：±10% 容差让 ¥210 与 ¥200 两张同销方发票同时暗示同一张
    // ¥200 流水（差 ¥10.00）。账目侧提示只推金额一致，差额配对走流水侧低置信建议。
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const seller = '杭州深度求索人工智能基础技术研究有限公司'
    const entries = reactive<any[]>([
      { id: 'inv-210', title: `发票-${seller}`, direction: 'expense', amount: 210, occurDate: `${month}-20`, source: 'invoice_import', invoiceNumber: 'NUM-210', billingStatus: '', voucherStatus: 'draft' },
      { id: 'inv-200', title: `发票-${seller}`, direction: 'expense', amount: 200, occurDate: `${month}-20`, source: 'invoice_import', invoiceNumber: 'NUM-200', billingStatus: '', voucherStatus: 'draft' },
    ])
    const statement = {
      id: 'stmt-deepseek',
      amount: -200,
      description: `汇兑 | 附言: deepseek调用服务费 (对方: ${seller})`,
      transaction_date: `${month}-20`,
      matched_entry_id: '',
      matched_entry_ids: [],
    }
    harness.route.value.query = { step: '2' }
    harness.store = reactive({ activeEntries: entries, fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [statement] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/bank/ai-suggest') return { suggestions: [] }
      return {}
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const cards = wrapper.findAll('.pending-entry-card')
    const card210 = cards.find(c => c.text().includes('-¥210.00'))!
    const card200 = cards.find(c => c.text().includes('-¥200.00'))!
    expect(card210.exists()).toBe(true)
    expect(card200.exists()).toBe(true)

    // ¥210：金额不一致 → 无「疑似对应」暗示，也不给「关联疑似流水」按钮
    expect(card210.text()).not.toContain('疑似对应')
    expect(card210.findAll('button').some(b => b.text().includes('关联疑似流水'))).toBe(false)
    // ¥200：金额一致 + 对手方一致 → 正常提示
    expect(card200.text()).toContain('疑似对应')
    expect(card200.text()).toContain('金额一致')
    expect(card200.findAll('button').some(b => b.text().includes('关联疑似流水'))).toBe(true)

    wrapper.unmount()
  })

  it('流水对手方与发票销方无关：不显示「吻合发票」徽标（社保金库 ≠ 科技公司发票）', async () => {
    // 回归 2026-10：社保金库 -200 被金额巧合标成「吻合发票：发票-杭州深度求索」，
    // 「吻合」必须同时有销方↔对手方亲和，只有金额接近不算
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const statement = {
      id: 'stmt-shebao',
      amount: -500,
      description: '税费社保 (对方: 金库杭州市余杭区支库)',
      transaction_date: `${month}-15`,
      matched_entry_id: '',
      matched_entry_ids: [],
    }
    setupPriorPaidEntry([], [statement])
    const wrapper = mount(ClosingWizard)
    await flushPromises()

    expect(wrapper.text()).not.toContain('吻合发票')

    wrapper.unmount()
  })

  it('手动分类弹窗「根据说明更新 AI 建议」可将税费社保重判为罚款支出二级科目（5711011）', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const statement = {
      id: 'stmt-tax-penalty',
      amount: -200,
      description: '税费社保 (对方: 金库杭州市余杭区支库)',
      transaction_date: `${month}-15`,
      matched_entry_id: '',
      matched_entry_ids: [],
    }
    setupPriorPaidEntry([], [statement])
    const basePostImpl = harness.post.getMockImplementation()!
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/bank/classify-statement') {
        expect(payload).toEqual({
          statement_id: 'stmt-tax-penalty',
          business_context: '这笔是未及时申报个税被税务局罚了200元',
        })
        return {
          suggestedEntry: {
            direction: 'expense',
            category: '罚款支出',
            accountCode: '5711011',
            accountName: '营业外支出-罚款支出',
            title: '未及时申报个税罚款',
            confidence: 0.96,
            reason: '未及时申报个税被税务局罚款属于税务行政处罚，应计入营业外支出-罚款支出',
          },
        }
      }
      return basePostImpl(url, payload)
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const vm = wrapper.vm as any
    const values = new Set(vm.CATEGORY_OPTIONS.map((opt: any) => opt.value))
    expect(values.has('expense|罚款支出|5711011|营业外支出-罚款支出')).toBe(true)
    expect(values.has('expense|税收滞纳金|5711010|营业外支出-税收滞纳金')).toBe(true)
    expect(values.has('income|政府补助|5301002|营业外收入-政府补助')).toBe(true)
    expect(values.has('expense|个税代缴|2221012|应交税费-应交个人所得税')).toBe(true)
    expect(values.has('expense|广告费|5601015|销售费用-广告费')).toBe(true)
    expect(values.has('expense|利息费用|5603001|财务费用-利息费用')).toBe(true)

    vm.openManualClassify(statement, {
      direction: 'expense',
      category: '社保公积金',
      accountCode: '221102',
      accountName: '应付职工薪酬-单位社保',
    })
    await flushPromises()

    vm.manualForm.businessContext = '这笔是未及时申报个税被税务局罚了200元'
    await vm.refreshManualAiSuggestion()
    await flushPromises()

    expect(vm.manualForm.categoryValue).toBe('expense|罚款支出|5711011|营业外支出-罚款支出')
    expect(vm.manualForm.title).toBe('未及时申报个税罚款')
    expect(vm.manualSuggestionMeta.reason).toContain('罚款支出')
    expect(document.body.textContent).toContain('5711011')
    expect(document.body.textContent).toContain('营业外支出-罚款支出')
    expect(document.body.textContent).not.toContain('将记入：5711011')
    expect(document.body.textContent).toContain('AI 分析：')

    wrapper.unmount()
  })
})

describe('closing wizard opening payroll settlement', () => {
  it('开账首月发放上月工资：不自动勾选批量确认，按钮显示「冲销期初应付（221101）」并提交 settleOpeningPayroll', async () => {
    const month = '2026-10'
    harness.auth = {
      currentCompanyId: 'c_test_company',
      companies: [{ company_id: 'c_test_company', startDate: '2026-10-01' }],
    }
    harness.route.value.query = { month, step: '2' }
    const statements = reactive<any[]>([
      {
        id: 'stmt-opening-payroll',
        amount: -9250,
        description: '付款 · APP移动代发 · 26年9月工资',
        transaction_date: '2026-10-12',
        matched_entry_id: '',
        matched_entry_ids: [],
      },
    ])
    const confirmPayloads: any[] = []
    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: statements.filter(s => !s.matched_entry_id) }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: statements.filter(s => !s.matched_entry_id).map(s => ({
            type: 'new',
            statementId: s.id,
            confidence: 0.96,
            reason: '建账前应付工资期初余额充足，可直接冲销期初应付职工薪酬-工资（221101）',
            suggestedEntry: {
              title: '26年9月工资',
              category: '工资发放',
              accountCode: '221101',
              accountName: '应付职工薪酬-工资',
              requiresSalarySettlement: true,
            },
            payrollSettlement: {
              mode: 'opening_balance',
              kind: 'salary',
              bookStartDate: '2026-10-01',
              accountCode: '221101',
              accountName: '应付职工薪酬-工资',
              availableOpeningCredit: '9250.00',
              requiredAmount: '9250.00',
            },
            statement: { date: s.transaction_date, description: s.description, amount: s.amount },
          })),
        }
      }
      if (url === '/api/bank/confirm-suggestion') {
        confirmPayloads.push(payload)
        statements[0].matched_entry_id = 'bank-s-opening'
        return { status: 'created', entryId: 'bank-s-opening' }
      }
      throw new Error(`Unexpected write: ${url}`)
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const row = wrapper.find('[data-statement-id="stmt-opening-payroll"]')
    expect(row.exists()).toBe(true)
    expect(row.text()).toContain('冲销期初应付（221101）')
    expect(row.text()).not.toContain('认可入账')
    expect((wrapper.vm as any).selectedStatementIds).toEqual([])
    expect((wrapper.vm as any).isSelectableForBatch(statements[0])).toBe(false)
    const checkbox = row.findComponent(NCheckbox)
    expect(checkbox.exists()).toBe(true)
    expect(checkbox.props('disabled')).toBe(true)

    const settleBtn = row.findAll('button').find(btn => btn.text().includes('冲销期初应付（221101）'))!
    await settleBtn.trigger('click')
    await flushPromises()

    expect(confirmPayloads).toHaveLength(1)
    expect(confirmPayloads[0]).toMatchObject({
      statement_id: 'stmt-opening-payroll',
      type: 'new',
      settleOpeningPayroll: true,
    })
    expect(harness.success).toHaveBeenCalledWith(expect.stringContaining('221101 应付职工薪酬-工资'))

    wrapper.unmount()
  })

  it('开账首月发放上月工资但期初 221101 余额不足：展示警告提示并引导前往「/mine/opening」补录', async () => {
    const month = '2026-10'
    harness.auth = {
      currentCompanyId: 'c_test_company',
      companies: [{ company_id: 'c_test_company', startDate: '2026-10-01' }],
    }
    harness.route.value.query = { month, step: '2' }
    const statements = reactive<any[]>([
      {
        id: 'stmt-opening-missing',
        amount: -9250,
        description: '付款 · APP移动代发 · 26年9月工资',
        transaction_date: '2026-10-12',
        matched_entry_id: '',
        matched_entry_ids: [],
      },
    ])
    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: statements }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: [{
            type: 'new',
            statementId: 'stmt-opening-missing',
            confidence: 0.96,
            reason: '建账日前（2026-10-01）上月工资需先在期初设置录入 221101 贷方余额',
            suggestedEntry: {
              title: '26年9月工资',
              category: '工资发放',
              accountCode: '221101',
              accountName: '应付职工薪酬-工资',
              requiresSalarySettlement: true,
            },
            payrollSettlement: {
              mode: 'opening_balance_missing',
              kind: 'salary',
              bookStartDate: '2026-10-01',
              accountCode: '221101',
              accountName: '应付职工薪酬-工资',
              availableOpeningCredit: '0.00',
              requiredAmount: '9250.00',
            },
            statement: { date: '2026-10-12', description: statements[0].description, amount: -9250 },
          }],
        }
      }
      throw new Error(`Unexpected write: ${url}`)
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const row = wrapper.find('[data-statement-id="stmt-opening-missing"]')
    expect(row.exists()).toBe(true)
    expect(row.text()).toContain('期初 221101 余额不足')
    expect(row.text()).toContain('去期初设置补录')
    expect(row.text()).not.toContain('认可入账')

    const fixBtn = row.findAll('button').find(btn => btn.text().includes('去期初设置补录'))!
    await fixBtn.trigger('click')
    await flushPromises()

    expect(harness.push).toHaveBeenCalledWith('/mine/opening')

    wrapper.unmount()
  })

  it('开账首月合并冲销多期初子科目（情况 A 社保+工资留存）：按钮展示「冲销期初应付（221102+221101）」', async () => {
    const month = '2026-10'
    harness.auth = {
      currentCompanyId: 'c_test_company',
      companies: [{ company_id: 'c_test_company', startDate: '2026-10-01' }],
    }
    harness.route.value.query = { month, step: '2' }
    const statements = reactive<any[]>([
      {
        id: 'stmt-opening-multi',
        amount: -4250,
        description: '付款 · 社会保险费扣款（9月社保）',
        transaction_date: '2026-10-15',
        matched_entry_id: '',
        matched_entry_ids: [],
      },
    ])
    const confirmPayloads: any[] = []
    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: statements.filter(s => !s.matched_entry_id) }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: statements.filter(s => !s.matched_entry_id).map(s => ({
            type: 'new',
            statementId: s.id,
            confidence: 0.96,
            reason: '建账启用日（2026-10-01）前遗留应付，将合并冲销期初贷方余额：「221102 应付职工薪酬-单位社保」¥3000.00 + 「221101 应付职工薪酬-工资」¥1250.00，不重复计入本月费用',
            suggestedEntry: {
              title: '社会保险费扣款（9月社保）',
              category: '社保公积金',
              accountCode: '221102',
              accountName: '应付职工薪酬-单位社保',
              requiresSalarySettlement: true,
            },
            payrollSettlement: {
              mode: 'opening_balance',
              kind: 'liability',
              bookStartDate: '2026-10-01',
              accountCode: '221102',
              accountName: '应付职工薪酬-单位社保',
              availableOpeningCredit: '5250.00',
              remainingOpeningCredit: '1000.00',
              requiredAmount: '4250.00',
              allocations: [
                { accountCode: '221102', accountName: '应付职工薪酬-单位社保', amount: '3000.00' },
                { accountCode: '221101', accountName: '应付职工薪酬-工资', amount: '1250.00' },
              ],
            },
            statement: { date: s.transaction_date, description: s.description, amount: s.amount },
          })),
        }
      }
      if (url === '/api/bank/confirm-suggestion') {
        confirmPayloads.push(payload)
        statements[0].matched_entry_id = 'bank-stmt-opening-multi'
        return { status: 'created', entryId: 'bank-stmt-opening-multi', settledOpeningPayroll: true }
      }
      throw new Error(`Unexpected write: ${url}`)
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const row = wrapper.find('[data-statement-id="stmt-opening-multi"]')
    expect(row.exists()).toBe(true)
    expect(row.text()).toContain('冲销期初应付（221102+221101）')

    const settleBtn = row.findAll('button').find(btn => btn.text().includes('冲销期初应付（221102+221101）'))!
    await settleBtn.trigger('click')
    await flushPromises()

    expect(confirmPayloads).toHaveLength(1)
    expect(confirmPayloads[0]).toMatchObject({
      statement_id: 'stmt-opening-multi',
      type: 'new',
      settleOpeningPayroll: true,
    })
    expect(harness.success).toHaveBeenCalledWith(expect.stringContaining('221102 应付职工薪酬-单位社保 ¥3000.00 + 221101 应付职工薪酬-工资 ¥1250.00'))

    wrapper.unmount()
  })

  it('未匹配工资表的提成流水：展示查账诊断与「当月补提并发放」/「冲销前期应付」出口', async () => {
    const month = '2026-11'
    harness.auth = {
      currentCompanyId: 'c_test_company',
      companies: [{ company_id: 'c_test_company', startDate: '2026-10-01' }],
    }
    harness.route.value.query = { month, step: '2' }
    const statements = reactive<any[]>([
      {
        id: 'stmt-comm-diag',
        amount: -1000,
        description: '转账支出 | 附言: 提成 (对方: 吴华)',
        transaction_date: '2026-11-17',
        matched_entry_id: '',
        matched_entry_ids: [],
      },
    ])
    const postCalls: Array<{ url: string; payload: any }> = []
    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: statements.filter(s => !s.matched_entry_id) }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: statements.filter(s => !s.matched_entry_id).map(s => ({
            type: 'new',
            statementId: s.id,
            confidence: 0.96,
            reason: '2026-10 已关账，该月工资表「吴华」实发 ¥1839.48 已核销完毕（未含本笔 ¥1000.00）。若属漏计提，可在 2026-11 当月补提并发放',
            matchedEmployee: { name: '吴华' },
            suggestedEntry: {
              title: '吴华 · 提成',
              category: '工资发放',
              accountCode: '221101',
              accountName: '应付职工薪酬-工资',
              requiresSalarySettlement: true,
            },
            payrollSettlement: {
              mode: 'salary_module_required',
              kind: 'salary',
              suggestedMonth: '2026-11',
              diagnosis: {
                targetMonth: '2026-10',
                targetPeriodClosed: true,
                employeeName: '吴华',
                employeeNetSalary: '1839.48',
                employeePaid: true,
                statementMonth: '2026-11',
                canSupplementCurrentPeriod: true,
                recommendedMonth: '2026-11',
                summary: '2026-10 已关账，该月工资表「吴华」实发 ¥1839.48 已核销完毕（未含本笔 ¥1000.00）。若属漏计提，可在 2026-11 当月补提并发放',
              },
              historicalOpening: {
                canSettle: true,
                accountCode: '221101',
                accountName: '应付职工薪酬-工资',
                availableCredit: '2043.00',
                bookStartDate: '2026-10-01',
              },
            },
            statement: { date: s.transaction_date, description: s.description, amount: s.amount },
          })),
        }
      }
      postCalls.push({ url, payload })
      if (url === '/api/salary/payments/supplement') {
        statements[0].matched_entry_id = 'v-sup-pay'
        return { accrualVoucherId: 'v-sup-acc', paymentVoucherId: 'v-sup-pay', statementId: 'stmt-comm-diag', linked: true }
      }
      throw new Error(`Unexpected write: ${url}`)
    })
    harness.dialog.warning.mockImplementation((opts: any) => {
      if (String(opts?.title || '').includes('补计提')) {
        return opts?.onPositiveClick?.()
      }
      return harness.autoConfirmImportGapDialog(opts)
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const row = wrapper.find('[data-statement-id="stmt-comm-diag"]')
    expect(row.exists()).toBe(true)
    expect(row.text()).toContain('当月补提或核对')
    expect(row.text()).toContain('2026-10 已关账，该月工资表「吴华」实发 ¥1839.48 已核销完毕')
    expect(row.text()).toContain('尚余 ¥2043.00 可冲销')
    expect(row.text()).toContain('当月补提并发放')
    expect(row.text()).toContain('冲销前期应付')
    expect(row.text()).toContain('去工资表核对')

    const supBtn = row.findAll('button').find(btn => btn.text().includes('当月补提并发放'))!
    await supBtn.trigger('click')
    await flushPromises()

    expect(postCalls).toHaveLength(1)
    expect(postCalls[0].url).toBe('/api/salary/payments/supplement')
    expect(postCalls[0].payload).toMatchObject({
      statementId: 'stmt-comm-diag',
      employeeName: '吴华',
    })

    wrapper.unmount()
  })

  it('同员工多笔合并匹配工资表：显示「合并匹配工资表」并在点击核销时透传 statementIds', async () => {
    const month = '2026-11'
    harness.auth = {
      currentCompanyId: 'c_test_company',
      companies: [{ company_id: 'c_test_company', startDate: '2026-10-01' }],
    }
    harness.route.value.query = { month, step: '2' }
    const statements = reactive<any[]>([
      {
        id: 'stmt-combo-1',
        amount: -1839.48,
        description: '转账支出 | 附言: 工资 (对方: 吴华)',
        transaction_date: '2026-11-17',
        matched_entry_id: '',
        matched_entry_ids: [],
      },
    ])
    const postCalls: Array<{ url: string; payload: any }> = []
    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: statements.filter(s => !s.matched_entry_id) }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: statements.filter(s => !s.matched_entry_id).map(s => ({
            type: 'new',
            statementId: s.id,
            confidence: 0.96,
            reason: '合并 2 笔流水（¥1839.48 + ¥1000.00）与员工「吴华」实发 ¥2839.48 精确匹配，可一并核销',
            suggestedEntry: {
              title: '吴华 · 工资',
              category: '工资发放',
              accountCode: '221101',
              accountName: '应付职工薪酬-工资',
              requiresSalarySettlement: true,
            },
            payrollSettlement: {
              mode: 'salary_sheet',
              kind: 'salary',
              month: '2026-10',
              label: '工资发放（吴华，合并 2 笔）',
              amount: '2839.48',
              recordId: 'rec-wu',
              employeeName: '吴华',
              scope: 'employee',
              statementIds: ['stmt-combo-1', 'stmt-combo-2'],
            },
            statement: { date: s.transaction_date, description: s.description, amount: s.amount },
          })),
        }
      }
      postCalls.push({ url, payload })
      if (url === '/api/salary/payments/apply') {
        statements[0].matched_entry_id = 'v-pay-1'
        return { linked: true }
      }
      throw new Error(`Unexpected write: ${url}`)
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const row = wrapper.find('[data-statement-id="stmt-combo-1"]')
    expect(row.exists()).toBe(true)
    expect(row.text()).toContain('合并匹配工资表')
    expect(row.text()).toContain('核销 2026-10 工资发放（吴华，合并 2 笔）')

    const applyBtn = row.findAll('button').find(btn => btn.text().includes('核销 2026-10'))!
    await applyBtn.trigger('click')
    await flushPromises()

    expect(postCalls).toHaveLength(1)
    expect(postCalls[0].url).toBe('/api/salary/payments/apply')
    expect(postCalls[0].payload).toEqual({
      month: '2026-10',
      statementId: 'stmt-combo-1',
      recordId: 'rec-wu',
      statementIds: ['stmt-combo-1', 'stmt-combo-2'],
    })

    wrapper.unmount()
  })
})

describe('closing wizard matched draft editing', () => {
  it('未过账的已配对草稿可在卡片上改付款来源，保存后按垫付报销口径重算', async () => {
    // 用户看到「确认配对」但付款来源不对（发票草稿挂了 2241 应付供应商，
    // 实际是杨云飞垫付）时，应能就地改，而不是只能确认或去别的页面改。
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const draft = reactive<any>({
      id: 'e-tencent',
      title: '报销微信开放平台认证费用',
      direction: 'expense',
      amount: 300,
      occurDate: `${month}-26`,
      category: '信息技术服务费',
      source: 'invoice_import',
      invoiceNumber: '26442000000000001234',
      billingStatus: '',
      payer: '',
      paymentStatus: '',
      voucherStatus: 'draft',
      voucherLines: {
        debit: [{ accountCode: '5602015', accountName: '管理费用-信息技术服务费', amount: 300 }],
        credit: [{ accountCode: '2241', accountName: '其他应付款', amount: 300 }],
      },
    })
    const statement = reactive({
      id: 'stmt-tencent',
      amount: -300,
      description: '转给杨云飞-报销微信开放平台认证费用',
      transaction_date: `${month}-26`,
      matched_entry_id: '',
    })
    harness.store = reactive({ activeEntries: [draft], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [statement] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: [{
            type: 'match',
            statementId: 'stmt-tencent',
            matchedEntryId: 'e-tencent',
            matchedEntryIds: ['e-tencent'],
            matchedEntry: {
              id: 'e-tencent',
              title: '报销微信开放平台认证费用',
              amount: 300,
              direction: 'expense',
              category: '信息技术服务费',
              source: 'invoice_import',
            },
            confidence: 0.9,
            statement: { date: `${month}-26`, description: '转给杨云飞-报销微信开放平台认证费用', amount: -300 },
          }],
        }
      }
      if (url === '/api/record/entries/e-tencent/voucher-preview') {
        const partnerName = payload?.payer === 'boss_personal' ? '股东' : ''
        return {
          entryId: 'e-tencent',
          status: 'draft',
          direction: 'expense',
          category: '信息技术服务费',
          payer: payload?.payer || '',
          paymentStatus: payload?.paymentStatus || '',
          amount: '300.00',
          source: 'rule',
          willReverse: false,
          warnings: [],
          debit: [{ accountCode: '5602015', accountName: '管理费用-信息技术服务费', amount: '300.00' }],
          credit: [{ accountCode: '2241', accountName: '其他应付款', amount: '300.00', partnerName }],
        }
      }
      throw new Error(`Unexpected write: ${url}`)
    })
    harness.patch.mockImplementation(async () => ({
      entry: { ...draft, payer: 'boss_personal' },
    }))

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    const editBtn = wrapper.findAll('button').find(btn => btn.text() === '修改单据')
    expect(editBtn).toBeTruthy()
    await editBtn!.trigger('click')
    await flushPromises()
    expect(document.body.querySelector('.manual-dialog-title')?.textContent).toBe('修改单据')

    // 打开时按现有 2241 挂账反推为「还没付款」，不会把贷方误预览成 1002
    const previewCalls = () => harness.post.mock.calls
      .filter(([url]) => url === '/api/record/entries/e-tencent/voucher-preview')
      .map(([, payload]) => payload)
    expect(previewCalls().at(-1)?.paymentStatus).toBe('unpaid')

    // 改成老板垫付：预览立刻按 2241/股东往来重算
    const bossChip = Array.from(document.querySelectorAll<HTMLButtonElement>('.edit-voucher-payer-chips button'))
      .find(btn => btn.textContent?.includes('老板垫付'))!
    bossChip.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await flushPromises()
    expect(previewCalls().at(-1)?.payer).toBe('boss_personal')
    expect(document.body.textContent).toContain('老板个人垫付')

    const saveBtn = Array.from(document.querySelectorAll<HTMLButtonElement>('.manual-dialog-actions button'))
      .find(btn => btn.textContent?.includes('保存修改'))!
    saveBtn.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await flushPromises()

    expect(harness.patch).toHaveBeenCalled()
    const [url, payload] = harness.patch.mock.calls.at(-1)!
    expect(url).toBe('/api/record/entries/e-tencent')
    expect(payload).toMatchObject({
      title: '报销微信开放平台认证费用',
      category: '信息技术服务费',
      payer: 'boss_personal',
    })
    expect(payload.paymentStatus).toBeUndefined()
    expect(payload.autoReverseRepost).toBeUndefined()

    // 未关账期内即使单据已过账，也保留「修改单据」（保存时红冲重记）；仅已冲销凭证不再允许修改
    draft.voucherStatus = 'posted'
    await flushPromises()
    expect(wrapper.findAll('button').some(btn => btn.text() === '修改单据')).toBe(true)

    draft.voucherStatus = 'reversed'
    await flushPromises()
    expect(wrapper.findAll('button').some(btn => btn.text() === '修改单据')).toBe(false)

    wrapper.unmount()
  })

  it('guides two-step personal reimbursement when invoice draft matches a personal reimbursement statement', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const draft = reactive({
      id: 'e-tencent-reim',
      title: '发票-深圳市腾讯计算机系统有限公司',
      amount: 300,
      direction: 'expense',
      category: '信息技术服务费',
      occurDate: `${month}-02`,
      source: 'invoice_import',
      invoiceNumber: '26957000000148730058',
      billingStatus: 'has_invoice',
      payer: 'company_account',
      voucherStatus: 'draft',
      voucherLines: {
        debit: [{ accountCode: '5602015', accountName: '管理费用-信息技术服务费', amount: 300 }],
        credit: [{ accountCode: '2241', accountName: '其他应付款', amount: 300 }],
      },
    })
    const statement = reactive({
      id: 'stmt-tencent-reim',
      amount: -300,
      description: '汇兑 | 附言: 报销微信开放平台认证费用 (对方: 杨云飞)',
      transaction_date: `${month}-26`,
      matched_entry_id: '',
    })
    harness.store = reactive({ activeEntries: [draft], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [statement] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: [{
            type: 'match',
            statementId: 'stmt-tencent-reim',
            matchedEntryId: 'e-tencent-reim',
            matchedEntryIds: ['e-tencent-reim'],
            matchedEntry: {
              id: 'e-tencent-reim',
              title: '发票-深圳市腾讯计算机系统有限公司',
              amount: 300,
              direction: 'expense',
              category: '信息技术服务费',
              source: 'invoice_import',
              payer: 'company_account',
            },
            confidence: 0.6,
            counterpartyMismatch: true,
            requiresReview: true,
            invoiceReimbursement: {
              counterparty: '杨云飞',
              sellerName: '深圳市腾讯计算机系统有限公司',
              suggestedPayer: 'boss_personal',
              payerLabel: '老板垫付',
              entryId: 'e-tencent-reim',
            },
            statement: { date: `${month}-26`, description: statement.description, amount: -300 },
          }],
        }
      }
      if (url === '/api/bank/confirm-suggestion') {
        return { status: 'matched', entryId: 'reim-stmt-tencent-reim-e-tencent-reim' }
      }
      throw new Error(`Unexpected write: ${url}`)
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('需要你拍板')
    expect(wrapper.text()).toContain('付款对象是 杨云飞，发票销方是 深圳市腾讯计算机系统有限公司')
    expect(wrapper.text()).toContain('请先在下方「待确认单据」确认垫付人与用途分类')
    expect(wrapper.text()).toContain('5602015 管理费用-信息技术服务费')
    expect(wrapper.text()).toContain('去下方确认发票')
    expect(wrapper.text()).toContain('按公户直付')
    // requiresReview=true 时行不会被默认勾选进批量（复选框保持未选中或禁用）
    const checkedBoxes = wrapper.findAll('.reconcile-feed-row .n-checkbox--checked')
    expect(checkedBoxes).toHaveLength(0)

    // 关键闭环：发票同时保留在下方「待确认款项的单据」区，走统一「老板垫付 / 员工垫付」流程，且不被误推成「关联疑似流水」
    const pendingCard = wrapper.find('[data-pending-entry-id="e-tencent-reim"]')
    expect(pendingCard.exists()).toBe(true)
    expect(pendingCard.text()).toContain('老板垫付')
    expect(pendingCard.text()).toContain('员工垫付')
    expect(pendingCard.text()).not.toContain('关联疑似流水')

    wrapper.unmount()
  })

  it('renders plain source-and-consequence explanation on matched advancement cards', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const statement = reactive({
      id: 'stmt-cloud-reim',
      amount: -481.33,
      description: '汇兑 | 报销 (对方: 杨云飞)',
      transaction_date: `${month}-12`,
      matched_entry_id: '',
    })
    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [statement] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: [{
            type: 'match',
            statementId: 'stmt-cloud-reim',
            matchedEntryId: 'e-cloud-reim',
            matchedEntryIds: ['e-cloud-reim'],
            matchedEntry: {
              id: 'e-cloud-reim',
              title: '发票-腾讯云计算（北京）有限责任公司',
              amount: 481.33,
              direction: 'expense',
              occurDate: '2026-08-18',
              payer: 'boss_personal',
              isAdvancement: true,
            },
            confidence: 0.85,
            reason: '金额完全匹配，日期相差55天',
            statement: { date: `${month}-12`, description: statement.description, amount: -481.33 },
          }],
        }
      }
      throw new Error(`Unexpected write: ${url}`)
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('2026-08-18 老板垫付单据（¥481.33）· 确认后生成报销还款凭证（冲减其他应付款），不重复记费用')
    expect(wrapper.find('[aria-label="科目与匹配依据"]').exists()).toBe(true)

    wrapper.unmount()
  })

  it('intercepts fallback-categorized corporate invoice matches into needs-attention and clears once category is updated', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const seller = '杭州深度求索人工智能基础技术研究有限公司'
    const draft = reactive({
      id: 'e-deepseek-fallback',
      title: `发票-${seller}`,
      amount: 200,
      direction: 'expense',
      category: '其他支出',
      categorySource: 'fallback',
      occurDate: `${month}-20`,
      source: 'invoice_import',
      invoiceNumber: '26332000004655508599',
      billingStatus: 'has_invoice',
      payer: 'company_account',
      voucherStatus: 'draft',
      voucherLines: {
        debit: [{ accountCode: '5602999', accountName: '管理费用-其他', amount: 200 }],
        credit: [{ accountCode: '2241', accountName: '其他应付款', amount: 200 }],
      },
    })
    const statement = reactive({
      id: 'stmt-deepseek-fallback',
      amount: -200,
      description: `汇兑 | deepseek调用服务费 (对方: ${seller})`,
      transaction_date: `${month}-20`,
      matched_entry_id: '',
    })
    harness.store = reactive({ activeEntries: [draft], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [statement] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: [{
            type: 'match',
            statementId: 'stmt-deepseek-fallback',
            matchedEntryId: 'e-deepseek-fallback',
            matchedEntryIds: ['e-deepseek-fallback'],
            matchedEntry: {
              id: 'e-deepseek-fallback',
              title: `发票-${seller}`,
              amount: 200,
              direction: 'expense',
              category: '其他支出',
              categorySource: 'fallback',
              source: 'invoice_import',
              payer: 'company_account',
            },
            confidence: 0.99,
            fallbackCategory: true,
            requiresReview: true,
            statement: { date: `${month}-20`, description: statement.description, amount: -200 },
          }],
        }
      }
      throw new Error(`Unexpected write: ${url}`)
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    const row = wrapper.find('[data-statement-id="stmt-deepseek-fallback"]')
    expect(row.exists()).toBe(true)
    expect(wrapper.find('.feed-group-divider.attention').exists()).toBe(true)
    expect(wrapper.find('.feed-group-divider.ready').exists()).toBe(false)
    expect(row.text()).toContain('待确认科目')
    expect(row.text()).toContain('这张发票目前归在兜底科目「其他支出」')
    expect(row.findComponent(NCheckbox).props('disabled')).toBe(true)
    expect(row.findComponent(NCheckbox).props('checked')).toBe(false)

    // 修改单据改为具体科目后，提醒与「待确认科目」徽章立即消失，行恢复可勾选并回到「系统有把握」
    draft.category = '信息技术服务费'
    draft.categorySource = 'manual'
    draft.voucherLines = {
      debit: [{ accountCode: '5602015', accountName: '管理费用-信息技术服务费', amount: 200 }],
      credit: [{ accountCode: '2241', accountName: '其他应付款', amount: 200 }],
    }
    await flushPromises()

    const updatedRow = wrapper.find('[data-statement-id="stmt-deepseek-fallback"]')
    expect(wrapper.find('.feed-group-divider.ready').exists()).toBe(true)
    expect(wrapper.find('.feed-group-divider.attention').exists()).toBe(false)
    expect(updatedRow.text()).not.toContain('待确认科目')
    expect(updatedRow.text()).not.toContain('这张发票目前归在兜底科目「其他支出」')
    expect(updatedRow.text()).toContain('5602015 管理费用-信息技术服务费')
    expect(updatedRow.findComponent(NCheckbox).props('disabled')).toBe(false)

    wrapper.unmount()
  })

  it('shows cleaned invoice item name on matched card and exposes category basis tooltip even without statement match reason', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const draft = reactive({
      id: 'e-wangyi',
      title: '发票-王翼',
      amount: 300,
      direction: 'expense',
      category: '信息技术服务费',
      categorySource: 'rule',
      categoryReason: '品名关键词「软件测试」命中信息技术服务费规则',
      item_name: '*信息技术服务*软件测试服务',
      occurDate: `${month}-31`,
      source: 'invoice_import',
      invoiceNumber: '26332000004655509001',
      billingStatus: 'has_invoice',
      payer: 'company_account',
      voucherStatus: 'draft',
      voucherLines: {
        debit: [{ accountCode: '5602015', accountName: '管理费用-信息技术服务费', amount: 300 }],
        credit: [{ accountCode: '2241', accountName: '其他应付款', amount: 300 }],
      },
    })
    const statement = reactive({
      id: 'stmt-wangyi',
      amount: -300,
      description: '汇兑 | 软件测试费用 (对方: 王翼)',
      transaction_date: `${month}-31`,
      matched_entry_id: '',
    })
    harness.store = reactive({ activeEntries: [draft], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [statement] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: [{
            type: 'match',
            statementId: 'stmt-wangyi',
            matchedEntryId: 'e-wangyi',
            matchedEntryIds: ['e-wangyi'],
            matchedEntry: {
              id: 'e-wangyi',
              title: '发票-王翼',
              amount: 300,
              direction: 'expense',
              category: '信息技术服务费',
              categorySource: 'rule',
              categoryReason: '品名关键词「软件测试」命中信息技术服务费规则',
              item_name: '*信息技术服务*软件测试服务',
              source: 'invoice_import',
              payer: 'company_account',
            },
            confidence: 0.99,
            statement: { date: `${month}-31`, description: statement.description, amount: -300 },
          }],
        }
      }
      throw new Error(`Unexpected write: ${url}`)
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    const row = wrapper.find('[data-statement-id="stmt-wangyi"]')
    expect(row.exists()).toBe(true)
    expect(row.text()).toContain(`${month}-31 发票（品名：软件测试服务）· 确认后按公户付款核销该发票，不重复记费用`)
    expect(row.find('[aria-label="科目与匹配依据"]').exists()).toBe(true)

    wrapper.unmount()
  })

  it('renders AI re-suggestion result persistently inside the edit voucher dialog instead of an auto-dismissing toast', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const draft = reactive({
      id: 'e-wangyi-ai',
      title: '发票-王翼',
      amount: 300,
      direction: 'expense',
      category: '信息技术服务费',
      item_name: '*生产生活服务*软件测试服务',
      occurDate: `${month}-31`,
      source: 'invoice_import',
      billingStatus: 'has_invoice',
      payer: 'company_account',
      voucherStatus: 'draft',
    })
    const statement = reactive({
      id: 'stmt-wangyi-ai',
      amount: -300,
      description: '汇兑 | 软件测试费用 (对方: 王翼)',
      transaction_date: `${month}-31`,
      matched_entry_id: '',
    })
    const aiReason = '发票项目为*生产生活服务*软件测试服务，虽描述为兼职体验测试工具，实质为专业化软件测试服务，符合信息技术服务费口径。'
    harness.store = reactive({ activeEntries: [draft], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [statement] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: [{
            type: 'match',
            statementId: 'stmt-wangyi-ai',
            matchedEntryId: 'e-wangyi-ai',
            matchedEntryIds: ['e-wangyi-ai'],
            matchedEntry: { ...draft },
            confidence: 0.99,
            statement: { date: `${month}-31`, description: statement.description, amount: -300 },
          }],
        }
      }
      if (url === '/api/record/entries/e-wangyi-ai/voucher-preview') {
        return {
          entryId: 'e-wangyi-ai',
          status: 'draft',
          direction: 'expense',
          category: '信息技术服务费',
          payer: 'company_account',
          paymentStatus: 'unpaid',
          amount: '300.00',
          source: 'rule',
          willReverse: false,
          warnings: [],
          debit: [{ accountCode: '5602015', accountName: '管理费用-信息技术服务费', amount: '300.00' }],
          credit: [{ accountCode: '2241', accountName: '其他应付款', amount: '300.00' }],
        }
      }
      if (url === '/api/invoice/classify-entry/e-wangyi-ai') {
        return { direction: 'expense', category: '信息技术服务费', reason: aiReason }
      }
      throw new Error(`Unexpected write: ${url}`)
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    await wrapper.find('[data-statement-id="stmt-wangyi-ai"]')
      .findAll('button')
      .find(btn => btn.text() === '修改单据')!
      .trigger('click')
    await flushPromises()

    const aiToggle = Array.from(document.querySelectorAll<HTMLButtonElement>('.manual-dialog .manual-advanced-toggle'))
      .find(btn => btn.textContent?.includes('不确定分类？写业务说明让 AI 帮判'))!
    expect(aiToggle).toBeTruthy()

    const textarea = document.body.querySelector<HTMLTextAreaElement>('.manual-dialog textarea')!
    expect(textarea).toBeTruthy()
    textarea.value = '这是请的兼职来帮我们体验测试工具的，是应该算到咨询服务还是信息技术服务？'
    textarea.dispatchEvent(new Event('input', { bubbles: true }))
    await flushPromises()

    const aiBtn = Array.from(document.querySelectorAll<HTMLButtonElement>('.manual-dialog button'))
      .find(btn => btn.textContent?.includes('让 AI 根据说明重新建议'))!
    aiBtn.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await flushPromises()

    const inlineBox = document.body.querySelector('.edit-voucher-ai-suggestion')
    expect(inlineBox?.textContent).toContain('AI 建议：信息技术服务费')
    expect(inlineBox?.textContent).toContain(aiReason)
    expect(harness.success).not.toHaveBeenCalled()

    wrapper.unmount()
  })

  it('实时缴税通道流水切换点选「社保公积金」候选后，切换为「冲销期初应付（221102+221101）」并按社保提交冲销', async () => {
    const month = '2026-10'
    harness.auth = {
      currentCompanyId: 'c_test_company',
      companies: [{ company_id: 'c_test_company', startDate: '2026-10-01' }],
    }
    harness.route.value.query = { month, step: '2' }
    const statements = reactive<any[]>([
      {
        id: 'stmt-tax-ch-ss',
        amount: -3670,
        description: '暂收款·税款 · 00TX:000990:20261010:000YST26101017G7U3ZA:实时缴税:税单号:433016261013026301',
        transaction_date: '2026-10-10',
        matched_entry_id: '',
        matched_entry_ids: [],
      },
    ])
    const confirmPayloads: any[] = []
    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/categories/account-mapping') {
        return {
          items: [
            { category: '税费缴纳', direction: 'expense', accountCode: '2221026', accountName: '应交增值税（小规模纳税人专用）' },
            { category: '社保公积金', direction: 'expense', accountCode: '221102', accountName: '应付职工薪酬-单位社保' },
            { category: '个税代缴', direction: 'expense', accountCode: '2221012', accountName: '应交税费-应交个人所得税' },
            { category: '罚款支出', direction: 'expense', accountCode: '5711011', accountName: '营业外支出-罚款支出' },
            { category: '税收滞纳金', direction: 'expense', accountCode: '5711010', accountName: '营业外支出-税收滞纳金' },
            { category: '所得税费用', direction: 'expense', accountCode: '5801', accountName: '所得税费用' },
          ],
          ambiguityGroups: {
            税费缴纳: ['税费缴纳', '社保公积金', '个税代缴', '罚款支出', '税收滞纳金', '所得税费用'],
          },
        }
      }
      if (url === '/api/bank/statements') return { items: statements.filter(s => !s.matched_entry_id) }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: statements.filter(s => !s.matched_entry_id).map(s => ({
            type: 'new',
            statementId: s.id,
            confidence: 0.5,
            requiresReview: true,
            reason: '摘要走财税库行通用扣款通道（税费/社保/罚款在流水上同形）',
            suggestedEntry: {
              title: '税费缴纳-2026-10-10',
              category: '税费缴纳',
              accountCode: '2221026',
              accountName: '应交增值税（小规模纳税人专用）',
              requiresConfirmation: true,
              requiresReview: true,
            },
            payrollLiabilitySettlement: {
              mode: 'opening_balance',
              kind: 'liability',
              bookStartDate: '2026-10-01',
              accountCode: '221102',
              accountName: '应付职工薪酬-单位社保',
              availableOpeningCredit: '4695.00',
              remainingOpeningCredit: '1025.00',
              requiredAmount: '3670.00',
              reason: '建账启用日（2026-10-01）前遗留应付，将合并冲销期初贷方余额：「221102 应付职工薪酬-单位社保」¥2445.00 + 「221101 应付职工薪酬-工资」¥1225.00，不重复计入本月费用',
              allocations: [
                { accountCode: '221102', accountName: '应付职工薪酬-单位社保', amount: '2445.00' },
                { accountCode: '221101', accountName: '应付职工薪酬-工资', amount: '1225.00' },
              ],
            },
            statement: { date: s.transaction_date, description: s.description, amount: s.amount },
          })),
        }
      }
      if (url === '/api/bank/confirm-suggestion') {
        confirmPayloads.push(payload)
        statements[0].matched_entry_id = 'bank-stmt-tax-ch-ss'
        return { status: 'created', entryId: 'bank-stmt-tax-ch-ss', settledOpeningPayroll: true }
      }
      throw new Error(`Unexpected write: ${url}`)
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const row = wrapper.find('[data-statement-id="stmt-tax-ch-ss"]')
    expect(row.exists()).toBe(true)
    // 初始展示税费缴纳及「认可入账」，同时提供「社保公积金」选项
    const socialChip = row.findAll('.plan-alt-chip').find(btn => btn.text().includes('社保公积金'))
    expect(socialChip).toBeTruthy()
    expect(row.find('.reconcile-primary-btn').text()).toContain('认可入账')

    // 点选「社保公积金」后，瀑布分摊说明和按钮立即切换为「冲销期初应付（221102+221101）」
    await socialChip!.trigger('click')
    await flushPromises()

    expect(row.find('.plan-plain-hint').text()).toContain('「221102 应付职工薪酬-单位社保」¥2445.00 + 「221101 应付职工薪酬-工资」¥1225.00')
    const settleBtn = row.find('.reconcile-primary-btn')
    expect(settleBtn.text()).toContain('冲销期初应付（221102+221101）')

    await settleBtn.trigger('click')
    await flushPromises()

    expect(confirmPayloads).toHaveLength(1)
    expect(confirmPayloads[0]).toMatchObject({
      statement_id: 'stmt-tax-ch-ss',
      type: 'new',
      settleOpeningPayroll: true,
      new_entry: expect.objectContaining({
        category: '社保公积金',
        amount: 3670,
      }),
    })

    wrapper.unmount()
  })

  it('test_disposition_prompts_prior_payment_conflict_and_can_switch_to_link', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const draft = reactive({
      id: 'inv-ds-602',
      title: '发票-杭州深度求索人工智能基础技术研究有限公司',
      direction: 'expense',
      amount: 500,
      occurDate: `${month}-02`,
      category: '信息技术服务费',
      source: 'invoice_import',
      invoiceNumber: '26332000004655508586',
      payer: 'company_account',
      billingStatus: 'has_invoice',
      voucherStatus: 'draft',
    })
    const entries = reactive<any[]>([draft])
    const linkPayloads: any[] = []
    harness.store = reactive({
      entries,
      activeEntries: entries,
      fetchEntries: vi.fn(async () => entries),
      updateEntry: vi.fn(),
    })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      if (url === '/api/invoices/prior-payment/candidates') {
        return {
          candidates: {
            'inv-ds-602': [
              {
                entryId: 'prior-pay-531',
                summary: '信息技术服务费-2026-05-31',
                occurredOn: '2026-05-31',
                status: 'posted',
                amount: '500.00',
                statementDescription: '汇兑 | 附言: 往来款 (对方: 杭州深度求索人工智能基础技术研究有限公司)',
                confidence: 'counterparty',
              },
            ],
          },
        }
      }
      if (url === '/api/invoices/prior-payment/link') {
        linkPayloads.push(payload)
        const idx = entries.findIndex((e) => e.id === payload.invoiceEntryId)
        if (idx >= 0) entries.splice(idx, 1)
        return { invoiceIds: ['inv-1'], priorEntry: { id: payload.priorEntryId } }
      }
      if (url === '/api/bank/ai-suggest') return { suggestions: [] }
      if (url.includes('/preview-voucher')) {
        return {
          entryId: 'inv-ds-602',
          category: '信息技术服务费',
          debit: [{ accountCode: '5602015', accountName: '管理费用-信息技术服务费', amount: '500.00' }],
          credit: [{ accountCode: '2241', accountName: '其他应付款', amount: '500.00' }],
          warnings: [],
        }
      }
      throw new Error(`Unexpected write: ${url}`)
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    const bossBtn = wrapper.findAll('button').find((b) => b.text().trim() === '老板垫付')!
    expect(bossBtn).toBeDefined()
    await bossBtn.trigger('click')
    await flushPromises()

    const conflictCall = harness.dialog.warning.mock.calls.find(
      ([opts]: any[]) => opts?.title === '检测到前期公户可能已付过这笔钱',
    )?.[0]
    expect(conflictCall).toBeDefined()
    expect(conflictCall.positiveText).toBe('改挂到前期付款（推荐）')
    expect(conflictCall.negativeText).toBe('确为另一笔，继续选择')

    // 选择「确为另一笔，继续选择」后展开第二步去向面板
    conflictCall.onNegativeClick()
    await flushPromises()
    expect((wrapper.vm as any).expandedDispositionEntryId).toBe('inv-ds-602')
    expect(harness.patch).not.toHaveBeenCalled()

    // 若选择「改挂到前期付款（推荐）」，直接调用挂接接口不落垫付
    await conflictCall.onPositiveClick()
    await flushPromises()
    expect(linkPayloads).toEqual([{ invoiceEntryId: 'inv-ds-602', priorEntryId: 'prior-pay-531' }])
    expect(harness.patch).not.toHaveBeenCalled()

    wrapper.unmount()
  })

  it('allows editing category and undoing on posted matched bank rows, and shows pre-close review modal before closing', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const entries = reactive<any[]>([
      {
        id: 'bank-bs-1007',
        title: '微信支付提现到账-2026-10-07',
        direction: 'owner_transfer',
        amount: 4.95,
        occurDate: `${month}-07`,
        category: '微信支付结算',
        source: 'bank_import',
        billingStatus: 'reconciled',
        voucherStatus: 'posted',
        voucherRef: 'VOU-202610-000006',
        voucherLines: {
          debit: [{ accountCode: '1002', accountName: '银行存款', amount: 4.95 }],
          credit: [{ accountCode: '1012001', accountName: '微信支付待结算', amount: 4.95 }],
        },
      },
    ])
    const statements = reactive<any[]>([
      {
        id: 'bs-1007',
        amount: 4.95,
        description: '入账 | 附言: 1007_1113670810 (对方: 财付通支付科技有限公司)',
        transaction_date: `${month}-07`,
        matched_entry_id: 'bank-bs-1007',
        matched_entry_ids: ['bank-bs-1007'],
      },
    ])
    const patchPayloads: any[] = []
    const postCalls: Array<{ url: string; payload: any }> = []
    harness.store = reactive({
      entries,
      activeEntries: entries,
      fetchEntries: vi.fn(async () => entries),
      updateEntry: vi.fn(),
    })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: statements }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) {
        return {
          periodStatus: 'open',
          canClose: true,
          snapshotHash: 'snap-1',
          checks: [
            { code: 'VOUCHER_TO_SOURCE', name: '账证核对', status: 'passed', draftCount: 0, pendingReviewCount: 0, orphanVoucherCount: 0 },
            { code: 'LEDGER_TO_LEDGER', name: '账账核对', status: 'passed', debit: '4.95', credit: '4.95' },
            { code: 'BOOK_TO_ACTUAL', name: '账实核对', status: 'passed', unreconciledBankCount: 0, issues: [] },
            { code: 'LEDGER_TO_REPORT', name: '账表核对', status: 'passed', issues: [] },
            { code: 'REPORT_TO_TAX', name: '申报校验', status: 'passed', missingRuleVersionCount: 0 },
          ],
        }
      }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      postCalls.push({ url, payload })
      if (url === '/api/bank/ai-suggest') return { suggestions: [] }
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/bank/confirm-suggestion') return { status: 'unmatched' }
      if (url === '/api/report/income-statement') {
        return { rows: [{ key: 'operating_revenue', isSubtotal: false, values: { current: 4.95 } }] }
      }
      if (url.includes('/close')) return { status: 'closed', closingVoucherRefs: ['VOU-CLOSE-1'] }
      throw new Error(`Unexpected post: ${url}`)
    })
    harness.patch.mockImplementation(async (url: string, payload: any) => {
      patchPayloads.push({ url, payload })
      return { entry: { ...entries[0], id: 'corrected-1007', ...payload } }
    })
    harness.dialog.warning.mockImplementation((opts: any) => {
      if (String(opts?.title || '') === '本月还有单据未上传') {
        opts.onPositiveClick?.()
        opts.onAfterLeave?.()
        return
      }
      opts.onPositiveClick?.()
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    // 1. 已过账流水点「修改分类」-> 弹红冲提示并带 autoReverseRepost: true 保存
    const pair = (wrapper.vm as any).persistedMatchedPairs[0]
    expect(pair).toBeDefined()
    ;(wrapper.vm as any).openPairCategoryDialog(pair)
    await flushPromises()
    ;(wrapper.vm as any).pairCategoryForm.categoryValue = 'income|主营业务收入|5001|主营业务收入'
    await (wrapper.vm as any).handlePairCategorySave()
    await flushPromises()
    expect(patchPayloads).toHaveLength(1)
    expect(patchPayloads[0].payload.autoReverseRepost).toBe(true)

    // 2. 已过账流水点「撤销」-> 原子传 reversePostedBankEntries: true
    await (wrapper.vm as any).deletePair(pair.id)
    await flushPromises()
    const undoCall = postCalls.find((c) => c.url === '/api/bank/confirm-suggestion')
    expect(undoCall?.payload.reversePostedBankEntries).toBe(true)

    // 3. 第三步点击结账按钮先弹出「本月账目封存确认」确认框，点确认才调用 /close
    await wrapper.findAll('.n-step')[2]!.trigger('click')
    await flushPromises()
    const closeBtn = wrapper.findAll('button').find((b) => b.text().includes('核对账目并封存'))
    expect(closeBtn).toBeDefined()
    await closeBtn!.trigger('click')
    await flushPromises()
    expect((wrapper.vm as any).batchPostConfirmVisible).toBe(true)
    expect(postCalls.some((c) => c.url.includes('/close'))).toBe(false)

    await (wrapper.vm as any).confirmReviewAndClose()
    await flushPromises()
    expect(postCalls.some((c) => c.url.includes('/close'))).toBe(true)

    wrapper.unmount()
  })

  it('offers 修改单据, 换单据, and 不配对，改分类 on single-match cards including posted matched invoices after undo', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const postedInvoice = reactive<any>({
      id: 'e-zhipu',
      title: '发票-浙江智谱新篇科技有限公司',
      amount: 693.84,
      direction: 'expense',
      category: '信息技术服务费',
      accountCode: '5602015',
      accountName: '管理费用-信息技术服务费',
      occurDate: `${month}-08`,
      source: 'invoice_import',
      payer: 'boss_personal',
      voucherStatus: 'posted',
      voucherLines: {
        debit: [{ accountCode: '5602015', accountName: '管理费用-信息技术服务费', amount: 693.84 }],
        credit: [{ accountCode: '2241', accountName: '其他应付款', amount: 693.84, partnerName: '股东' }],
      },
    })
    const altInvoice = reactive<any>({
      id: 'e-alt-1',
      title: '发票-备选供应商',
      amount: 693.84,
      direction: 'expense',
      category: '信息技术服务费',
      accountCode: '5602015',
      accountName: '管理费用-信息技术服务费',
      occurDate: `${month}-12`,
      source: 'invoice_import',
      voucherStatus: 'draft',
    })
    const entries = reactive<any[]>([postedInvoice, altInvoice])
    const statements = reactive<any[]>([
      {
        id: 'stmt-zhipu',
        amount: -693.84,
        description: '付款 | 杨云飞·报销智谱codingplan年度订阅费',
        transaction_date: `${month}-26`,
        matched_entry_id: '',
        matched_entry_ids: [] as string[],
      },
    ])
    const postCalls: Array<{ url: string; payload: any }> = []
    const patchCalls: Array<{ url: string; payload: any }> = []

    harness.store = reactive({
      entries,
      activeEntries: entries,
      fetchEntries: vi.fn(async () => entries),
      updateEntry: vi.fn(),
    })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: statements }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, payload: any) => {
      postCalls.push({ url, payload })
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: [{
            type: 'match',
            statementId: 'stmt-zhipu',
            matchedEntryId: 'e-zhipu',
            matchedEntryIds: ['e-zhipu'],
            matchedEntry: { ...postedInvoice },
            confidence: 0.92,
            statement: { date: `${month}-26`, description: '付款 | 杨云飞·报销智谱codingplan年度订阅费', amount: -693.84 },
          }],
        }
      }
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/record/entries/e-zhipu/voucher-preview') {
        return {
          entryId: 'e-zhipu',
          status: 'posted',
          direction: 'expense',
          category: '信息技术服务费',
          amount: '693.84',
          source: 'rule',
          willReverse: true,
          warnings: [],
          debit: [{ accountCode: '5602015', accountName: '管理费用-信息技术服务费', amount: '693.84' }],
          credit: [{ accountCode: '2241', accountName: '其他应付款', amount: '693.84', partnerName: '股东' }],
        }
      }
      if (url === '/api/bank/confirm-suggestion') return { status: 'matched' }
      throw new Error(`Unexpected post: ${url}`)
    })
    harness.patch.mockImplementation(async (url: string, payload: any) => {
      patchCalls.push({ url, payload })
      return { entry: { ...postedInvoice, id: 'e-zhipu-repost' } }
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    // 单笔已过账匹配卡片除「确认配对」外，应同时提供「修改单据」「不配对，改分类」「换单据」
    const actionButtons = wrapper.find('.reconcile-cell-action').findAll('button').map(b => b.text().trim())
    expect(actionButtons).toContain('确认配对')
    expect(actionButtons).toContain('修改单据')
    expect(actionButtons).toContain('不配对，改分类')
    expect(actionButtons).toContain('换单据')

    // 1. 点「修改单据」并在弹窗保存 -> 带 autoReverseRepost: true 走红冲重记并全量刷新
    const editBtn = wrapper.find('.reconcile-cell-action').findAll('button').find(b => b.text().trim() === '修改单据')!
    await editBtn.trigger('click')
    await flushPromises()
    expect(document.body.querySelector('.manual-dialog-title')?.textContent).toBe('修改单据')
    const saveEditBtn = Array.from(document.querySelectorAll<HTMLButtonElement>('.manual-dialog-actions button'))
      .find(btn => btn.textContent?.includes('保存修改'))!
    saveEditBtn.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await flushPromises()
    expect(patchCalls).toHaveLength(1)
    expect(patchCalls[0].url).toBe('/api/record/entries/e-zhipu')
    expect(patchCalls[0].payload.autoReverseRepost).toBe(true)

    // 2. 点「不配对，改分类」-> 弹防重复提醒，确认后打开单独记账弹窗并按 type: 'new' 提交
    const bypassBtn = wrapper.find('.reconcile-cell-action').findAll('button').find(b => b.text().trim() === '不配对，改分类')!
    await bypassBtn.trigger('click')
    await flushPromises()
    expect(harness.dialog.warning).toHaveBeenCalledWith(expect.objectContaining({
      title: '确定不配对、改为单独记账？',
    }))
    expect((wrapper.vm as any).showManualDialog).toBe(true)
    expect(Array.from(document.body.querySelectorAll('.manual-dialog-title')).some(el => el.textContent === '修改分类与记账明细')).toBe(true)

    ;(wrapper.vm as any).manualForm.categoryValue = 'expense|办公费|5602001|管理费用-办公费'
    await (wrapper.vm as any).handleManualClassify()
    await flushPromises()
    const newConfirmCall = postCalls.find(c => c.url === '/api/bank/confirm-suggestion')
    expect(newConfirmCall?.payload).toMatchObject({
      statement_id: 'stmt-zhipu',
      type: 'new',
      new_entry: expect.objectContaining({
        category: '办公费',
        accountCode: '5602001',
      }),
    })

    wrapper.unmount()
  })

  it('multi-match fallback card shows fallback count and lets user open 修改待定单据', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const travelEntries = reactive<any[]>([
      {
        id: 'e-travel-1',
        title: '发票-北京我遥我控科技有限公司',
        amount: 567,
        direction: 'expense',
        category: '其他支出',
        accountCode: '5602999',
        accountName: '管理费用-其他',
        occurDate: `${month}-09`,
        source: 'invoice_import',
        voucherStatus: 'posted',
        voucherLines: {
          debit: [{ accountCode: '5602999', accountName: '管理费用-其他', amount: 567 }],
          credit: [{ accountCode: '2241', accountName: '其他应付款', amount: 567 }],
        },
      },
      {
        id: 'e-travel-2',
        title: '发票-京沈铁路客运专线辽宁有限责任公司',
        amount: 98,
        direction: 'expense',
        category: '其他支出',
        accountCode: '5602999',
        accountName: '管理费用-其他',
        occurDate: `${month}-09`,
        source: 'invoice_import',
        voucherStatus: 'posted',
      },
    ])
    const patchCalls: Array<{ url: string; payload: any }> = []
    harness.store = reactive({
      entries: travelEntries,
      activeEntries: travelEntries,
      fetchEntries: vi.fn(async () => travelEntries),
      updateEntry: vi.fn(),
    })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') {
        return {
          items: [{
            id: 'stmt-travel-multi',
            transaction_date: `${month}-12`,
            description: '移动支付 | 报销差旅交通费大连/丹东 (对方: 杨云飞)',
            amount: -665,
            matched_entry_id: '',
          }],
        }
      }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: [{
            type: 'match',
            statementId: 'stmt-travel-multi',
            matchedEntryId: 'e-travel-1',
            matchedEntryIds: ['e-travel-1', 'e-travel-2'],
            matchedEntry: travelEntries[0],
            matchedEntries: travelEntries,
            confidence: 0.95,
            rule: 'multi_invoice_subset_match',
            fallbackCategory: true,
            requiresReview: true,
            statement: { date: `${month}-12`, description: '移动支付 | 报销差旅交通费大连/丹东 (对方: 杨云飞)', amount: -665 },
          }],
        }
      }
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url.includes('/voucher-preview')) {
        return {
          entryId: 'e-travel-1',
          status: 'posted',
          direction: 'expense',
          category: '其他支出',
          amount: '665.00',
          source: 'rule',
          willReverse: true,
          warnings: [],
          debit: [{ accountCode: '5602999', accountName: '管理费用-其他', amount: '567.00' }],
          credit: [{ accountCode: '2241', accountName: '其他应付款', amount: 567 }],
        }
      }
      throw new Error(`Unexpected post: ${url}`)
    })
    harness.patch.mockImplementation(async (url: string, payload: any) => {
      patchCalls.push({ url, payload })
      return { entry: { id: url.split('/').pop(), ...payload } }
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    const row = wrapper.find('[data-statement-id="stmt-travel-multi"]')
    expect(row.text()).toContain('合并单据中有 2 笔仍归在兜底科目「其他支出」')
    const editPendingBtn = row.find('.reconcile-cell-action').findAll('button').find(b => b.text().includes('修改待定单据'))
    expect(editPendingBtn).toBeTruthy()

    await editPendingBtn!.trigger('click')
    await flushPromises()
    expect(document.body.querySelector('.manual-dialog-title')?.textContent).toBe('修改单据')
    expect(document.body.textContent).toContain('同时将所选分类应用到本组其余 1 笔待定单据')
    expect((wrapper.vm as any).editVoucherApplyToSiblings).toBe(true)

    const saveBatchBtn = Array.from(document.querySelectorAll<HTMLButtonElement>('.manual-dialog-actions button'))
      .find(btn => btn.textContent?.includes('批量保存 (2 笔)'))!
    expect(saveBatchBtn).toBeTruthy()

    ;(wrapper.vm as any).editVoucherForm.categoryValue = 'expense|差旅费|5602006|管理费用-差旅费'
    saveBatchBtn.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await flushPromises()

    expect(patchCalls).toHaveLength(2)
    expect(patchCalls[0]).toMatchObject({
      url: '/api/record/entries/e-travel-1',
      payload: { category: '差旅费', autoReverseRepost: true },
    })
    expect(patchCalls[1]).toMatchObject({
      url: '/api/record/entries/e-travel-2',
      payload: { category: '差旅费', autoReverseRepost: true },
    })

    wrapper.unmount()
  })

  it('合并配对的商标官费兜底非税票据点「修改待定单据」时自动拉取 AI 建议并预选主营业务成本', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const receiptEntries = reactive<any[]>([
      {
        id: 'e-rcpt-1',
        title: '[补记前期未入账] 商标局-受理商标注册费',
        amount: 1890,
        direction: 'expense',
        category: '其他支出',
        categorySource: 'fallback',
        accountCode: '5602999',
        accountName: '管理费用-其他',
        occurDate: `${month}-20`,
        source: 'receipt_import',
        documentKind: 'fiscal_receipt',
        voucherStatus: 'draft',
      },
      {
        id: 'e-rcpt-2',
        title: '[补记前期未入账] 商标局-受理商标注册费',
        amount: 1890,
        direction: 'expense',
        category: '其他支出',
        categorySource: 'fallback',
        accountCode: '5602999',
        accountName: '管理费用-其他',
        occurDate: `${month}-20`,
        source: 'receipt_import',
        documentKind: 'fiscal_receipt',
        voucherStatus: 'draft',
      },
    ])
    const patchCalls: Array<{ url: string; payload: any }> = []
    const classifyCalls: string[] = []
    harness.store = reactive({
      entries: receiptEntries,
      activeEntries: receiptEntries,
      fetchEntries: vi.fn(async () => receiptEntries),
      updateEntry: vi.fn(),
    })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') {
        return {
          items: [{
            id: 'stmt-rcpt-multi',
            transaction_date: `${month}-20`,
            description: '吴华 · 转账支出 · 报销',
            amount: -3780,
            matched_entry_id: '',
          }],
        }
      }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, _payload: any) => {
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: [{
            type: 'match',
            statementId: 'stmt-rcpt-multi',
            matchedEntryId: 'e-rcpt-1',
            matchedEntryIds: ['e-rcpt-1', 'e-rcpt-2'],
            matchedEntry: receiptEntries[0],
            matchedEntries: receiptEntries,
            confidence: 0.95,
            rule: 'multi_invoice_subset_match',
            fallbackCategory: true,
            requiresReview: true,
            statement: { date: `${month}-20`, description: '吴华 · 转账支出 · 报销', amount: -3780 },
          }],
        }
      }
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/invoice/classify-entry/e-rcpt-1') {
        classifyCalls.push(url)
        return {
          direction: 'expense',
          category: '主营业务成本',
          reason: '知识产权代理公司缴纳商标注册官费属于主营业务成本',
        }
      }
      if (url.includes('/voucher-preview')) {
        return {
          entryId: 'e-rcpt-1',
          status: 'draft',
          direction: 'expense',
          category: '主营业务成本',
          amount: '1890.00',
          source: 'rule',
          warnings: [],
          debit: [{ accountCode: '5401003', accountName: '主营业务成本-服务交付', amount: '1890.00' }],
          credit: [{ accountCode: '2241', accountName: '其他应付款-待付款', amount: '1890.00' }],
        }
      }
      throw new Error(`Unexpected post: ${url}`)
    })
    harness.patch.mockImplementation(async (url: string, payload: any) => {
      patchCalls.push({ url, payload })
      return { entry: { id: url.split('/').pop(), ...payload } }
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    const row = wrapper.find('[data-statement-id="stmt-rcpt-multi"]')
    const editPendingBtn = row.find('.reconcile-cell-action').findAll('button').find(b => b.text().includes('修改待定单据'))
    expect(editPendingBtn).toBeTruthy()

    await editPendingBtn!.trigger('click')
    await flushPromises()

    expect(classifyCalls).toEqual(['/api/invoice/classify-entry/e-rcpt-1'])
    expect(document.body.textContent).toContain('AI 建议：主营业务成本')
    expect((wrapper.vm as any).editVoucherForm.categoryValue).toBe('expense|主营业务成本|5401003|主营业务成本-服务交付')

    const saveBatchBtn = Array.from(document.querySelectorAll<HTMLButtonElement>('.manual-dialog-actions button'))
      .find(btn => btn.textContent?.includes('批量保存 (2 笔)'))!
    expect(saveBatchBtn).toBeTruthy()
    saveBatchBtn.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await flushPromises()

    expect(patchCalls).toHaveLength(2)
    expect(patchCalls[0]).toMatchObject({
      url: '/api/record/entries/e-rcpt-1',
      payload: { category: '主营业务成本' },
    })
    expect(patchCalls[1]).toMatchObject({
      url: '/api/record/entries/e-rcpt-2',
      payload: { category: '主营业务成本' },
    })

    wrapper.unmount()
  })

  it('无员工档案但期初或流水含薪酬痕迹时展示警告阻断卡片并支持显式跳过', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    localStorage.removeItem(`solobooks:payroll_no_emp_waived:${month}`)

    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === `/api/salary/sheets/${month}`) {
        return {
          id: 'sht-missing-emp',
          company_id: 'c_test_company',
          month,
          status: 'draft',
          records: [],
          missingEmployeesSignal: {
            hasOpeningPayroll: true,
            hasStatementPayroll: true,
            openingLabels: ['工资', '单位社保'],
            statementLabels: ['公积金'],
            summary: '检测到期初有工资、单位社保余额，且本月有公积金支出流水，但尚未录入员工档案。',
          },
        }
      }
      if (url === '/api/bank/statements') return { items: [] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/bank/ai-suggest') return { suggestions: [] }
      throw new Error(`Unexpected post: ${url}`)
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('待录入员工与社保公积金')
    expect(wrapper.text()).toContain('去录入员工与社保公积金')
    expect((wrapper.vm as any).hasBlockingPayroll).toBe(true)

    const waiveBtn = wrapper.findAll('button').find(b => b.text().includes('本月确无在职员工，跳过'))!
    expect(waiveBtn).toBeTruthy()
    await waiveBtn.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('已确认本月无在职员工（跳过薪酬计提）')
    expect((wrapper.vm as any).hasBlockingPayroll).toBe(false)

    localStorage.removeItem(`solobooks:payroll_no_emp_waived:${month}`)
    wrapper.unmount()
  })
})

describe('closing wizard initial step routing', () => {
  // 防回归：关账核验只回答「有没有阻断项」，0 单据的月份（刚启用账套，只有期初+计提工资）
  // 也会核验全绿 canClose=true。自动跳第三步必须以本月确有导入资料为前提，
  // 否则用户一步没走就被丢到锁账页、顶部还宣称「已就绪可结账」。
  const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
  const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`

  function mockReadyCloseChecks() {
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: true }
      return { items: [], records: [], summary: {} }
    })
  }

  function currentStepIndex(wrapper: any) {
    return wrapper.findAll('.n-step').findIndex((el: any) => el.classes().includes('n-step--process-status'))
  }

  it('keeps a freshly opened month without imported material on step 1 even when close checks pass vacuously', async () => {
    harness.store = reactive({
      activeEntries: [
        { id: 'opening', title: '期初余额', direction: 'income', amount: 1000, occurDate: `${month}-01`, category: '银行存款', source: 'opening' },
        { id: 'payroll', title: '计提工资社保', direction: 'expense', amount: 500, occurDate: `${month}-28`, category: '管理费用', source: 'payroll' },
      ],
      fetchEntries: vi.fn(async () => {}),
    })
    mockReadyCloseChecks()

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    expect(currentStepIndex(wrapper)).toBe(0)
    expect(wrapper.text()).toContain('本期未导入单据')
    expect(wrapper.text()).not.toContain('已就绪可结账')

    wrapper.unmount()
  })

  it('still lands on the lock step for a ready month that has imported invoices', async () => {
    harness.store = reactive({
      activeEntries: [
        { id: 'inv', title: '办公用品发票', direction: 'expense', amount: 100, occurDate: `${month}-05`, category: '办公费', source: 'invoice_import', invoiceNumber: 'INV-2026-001', billingStatus: 'reconciled' },
      ],
      fetchEntries: vi.fn(async () => {}),
    })
    mockReadyCloseChecks()

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    expect(currentStepIndex(wrapper)).toBe(2)
    expect(wrapper.text()).toContain('已就绪可结账')

    wrapper.unmount()
  })
})

describe('closing wizard pending entries batch disposition', () => {
  it('第二步按分类筛选并全选批量确认为老板垫付时，自动跳过受阻单据且只重载一次', async () => {
    const month = '2026-04'
    harness.route.value = { query: { month, step: '2' } }
    const entries = [
      {
        id: 'inv-1',
        title: '发票-周燕钰',
        direction: 'expense',
        amount: 200,
        occurDate: '2026-04-27',
        category: '咨询费',
        source: 'invoice_import',
        invoiceNumber: 'INV-001',
        payer: 'company_account',
        billingStatus: 'has_invoice',
      },
      {
        id: 'inv-2',
        title: '发票-张越峰',
        direction: 'expense',
        amount: 400,
        occurDate: '2026-04-27',
        category: '咨询费',
        source: 'invoice_import',
        invoiceNumber: 'INV-002',
        payer: 'company_account',
        billingStatus: 'has_invoice',
      },
      {
        id: 'inv-rd',
        title: '发票-研发测试',
        direction: 'expense',
        amount: 500,
        occurDate: '2026-04-26',
        category: '研发支出-费用化支出',
        source: 'invoice_import',
        invoiceNumber: 'INV-RD-1',
        payer: 'company_account',
        billingStatus: 'has_invoice',
      },
    ]
    const fetchEntries = vi.fn(async () => {})
    harness.store = reactive({
      activeEntries: entries,
      fetchEntries,
    })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      if (url === '/api/salary/sheet') return { status: 'draft', records: [] }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/bank/ai-suggest') return { suggestions: [] }
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      return {}
    })
    harness.patch.mockImplementation(async (url: string, body: any) => ({
      entry: { id: url.split('/').pop(), ...body, voucherLines: { debit: [], credit: [] } },
    }))
    harness.dialog.warning.mockImplementation((opts: any) => {
      if (String(opts?.title || '') === '确认批量入账') {
        void opts?.onPositiveClick?.()
        return
      }
      harness.autoConfirmImportGapDialog(opts)
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    expect(wrapper.text()).toContain('全选可批量 (2)')
    const rdCard = wrapper.find('[data-pending-entry-id="inv-rd"]')
    expect(rdCard.findComponent(NCheckbox).props('disabled')).toBe(true)

    const selectAllCheckbox = wrapper.find('.pending-batch-toolbar').findComponent(NCheckbox)
    expect(selectAllCheckbox.exists()).toBe(true)
    await selectAllCheckbox.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('已选 2 笔（合计 ¥600.00）')
    const bossBtn = wrapper.findAll('.pending-batch-chips button').find((b) => b.text().includes('老板垫付'))!
    expect(bossBtn).toBeTruthy()
    await bossBtn.trigger('click')
    await flushPromises()

    expect(harness.patch).toHaveBeenCalledTimes(2)
    expect(harness.patch).toHaveBeenNthCalledWith(
      1,
      '/api/record/entries/inv-1',
      { payer: 'boss_personal', category: '咨询费', autoReverseRepost: true },
      expect.anything(),
    )
    expect(harness.patch).toHaveBeenNthCalledWith(
      2,
      '/api/record/entries/inv-2',
      { payer: 'boss_personal', category: '咨询费', autoReverseRepost: true },
      expect.anything(),
    )
    // 初始加载 1 次 + 批量完成后统一重载 1 次（不是每笔刷新）
    expect(fetchEntries).toHaveBeenCalledTimes(2)

    wrapper.unmount()
  })

  it('shows no-auto-tax reassurance, pre-close profit preview, and post-close audit-share CTA without pre-close sales pitches', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const entries = reactive<any[]>([
      {
        id: 'e-rev-1',
        title: '主营服务费收款',
        amount: 2000,
        direction: 'income',
        category: '主营业务收入',
        occurDate: `${month}-12`,
        voucherStatus: 'draft',
        source: 'invoice_import',
        billingStatus: 'reconciled',
        voucherLines: {
          debit: [{ accountCode: '1002', accountName: '银行存款', amount: 2000 }],
          credit: [{ accountCode: '5001', accountName: '主营业务收入', amount: 2000 }],
        },
      },
      {
        id: 'e-ent-1',
        title: '客户商务招待晚餐',
        amount: 500,
        direction: 'expense',
        category: '业务招待费',
        occurDate: `${month}-15`,
        voucherStatus: 'draft',
        source: 'invoice_import',
        billingStatus: 'reconciled',
        voucherLines: {
          debit: [{ accountCode: '5602006', accountName: '管理费用-业务招待费', amount: 500 }],
          credit: [{ accountCode: '1002', accountName: '银行存款', amount: 500 }],
        },
      },
    ])

    harness.store = reactive({
      entries,
      activeEntries: entries,
      fetchEntries: vi.fn(async () => entries),
      updateEntry: vi.fn(),
    })
    harness.dialog.warning.mockImplementation((opts: any) => {
      opts.onPositiveClick?.()
      opts.onAfterLeave?.()
    })

    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/company/setup') return { id: 'co-1', setupCompleted: true, currentPeriod: month, vatType: 'small_scale' }
      if (url === '/api/ledger/advance-balances') return { items: [], totals: { opening: 0, advance: 0, reimbursed: 0, closing: 0 } }
      if (url === '/api/bank/statements') {
        return {
          items: [
            { id: 'st-1', transaction_date: `${month}-12`, amount: 2000, status: 'matched', matchStatus: 'matched', matched_entry_ids: ['e-rev-1'] },
          ],
        }
      }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) {
        return {
          periodStatus: 'open',
          canClose: true,
          snapshotHash: 'snap-reassure',
          checks: [
            { code: 'VOUCHER_TO_SOURCE', name: '账证核对', status: 'passed', draftCount: 2, pendingReviewCount: 0, orphanVoucherCount: 0 },
            { code: 'LEDGER_TO_LEDGER', name: '账账核对', status: 'passed', debit: '2500.00', credit: '2500.00' },
            { code: 'BOOK_TO_ACTUAL', name: '账实核对', status: 'passed', unreconciledBankCount: 0, issues: [] },
            { code: 'LEDGER_TO_REPORT', name: '账表核对', status: 'passed', issues: [] },
            { code: 'REPORT_TO_TAX', name: '申报校验', status: 'passed', missingRuleVersionCount: 0 },
          ],
        }
      }
      return { items: [], records: [], summary: {} }
    })

    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/bank/ai-suggest') return { suggestions: [] }
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/report/income-statement') {
        return {
          rows: [
            { key: 'operating_revenue', isSubtotal: false, values: { current: 2000 } },
            { key: 'operating_cost', isSubtotal: false, values: { current: 500 } },
          ],
          totals: { netProfit: { current: 1500 } },
        }
      }
      if (url.includes('/close')) return { status: 'closed', closingVoucherRefs: ['VOU-CLOSE-9'] }
      return {}
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await wrapper.findAll('.n-step')[2]!.trigger('click')
    await flushPromises()

    const openConfirmBtn = wrapper.findAll('button').find((b) => b.text().includes('核对账目并封存'))
    expect(openConfirmBtn).toBeDefined()
    await openConfirmBtn!.trigger('click')
    await flushPromises()

    const confirmModal = document.body.querySelector('.batch-post-confirm')
    expect(confirmModal).not.toBeNull()
    const modalText = confirmModal?.textContent || ''
    expect(modalText).toContain('本月账目封存确认')
    expect(modalText).toContain('不会自动向税务局报税')
    expect(modalText).toContain('一键反结账')
    expect(modalText).toContain('预计本月收入')
    expect(modalText).toContain('2,000.00')
    expect(modalText).toContain('500.00')
    expect(modalText).toContain('1,500.00')
    expect(modalText).toContain('不涉及自动报税')
    expect(modalText).toContain('涉及招待费扣除限额')
    expect(modalText).toContain('确认并封存本月账册')
    // 锁账确认弹窗内不放任何推销或付费话术
    expect(modalText).not.toContain('预约会计师')
    expect(modalText).not.toContain('付费')

    await (wrapper.vm as any).confirmReviewAndClose()
    await flushPromises()

    // 封存成功后在「按期申报税费」卡片自然承接会计协审入口
    const taxActionCard = wrapper.findAll('.ceremony-action-card').find((card) =>
      card.text().includes('按期申报税费'),
    )
    expect(taxActionCard).toBeDefined()
    const shareBtn = taxActionCard!.findAll('button').find((b) => b.text().includes('会计协审'))
    expect(shareBtn).toBeDefined()
    await shareBtn!.trigger('click')
    expect(harness.push).toHaveBeenCalledWith('/mine/audit-share')

    wrapper.unmount()
  })

  it('surfaces concrete CLOSE_CHECK_FAILED blocking reasons in the error toast on rollback', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const entries = reactive<any[]>([
      {
        id: 'e-draft-1',
        title: '支付宝账单汇总',
        amount: 5,
        direction: 'income',
        category: '主营业务收入',
        occurDate: `${month}-15`,
        voucherStatus: 'draft',
        source: 'alipay_bill',
        voucherLines: {
          debit: [{ accountCode: '1012099', accountName: '其他平台待结算', amount: 5 }],
          credit: [{ accountCode: '5001', accountName: '主营业务收入', amount: 5 }],
        },
      },
    ])

    harness.store = reactive({
      entries,
      activeEntries: entries,
      fetchEntries: vi.fn(async () => entries),
      updateEntry: vi.fn(),
    })
    harness.dialog.warning.mockImplementation((opts: any) => {
      opts.onPositiveClick?.()
      opts.onAfterLeave?.()
    })

    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/company/setup') return { id: 'co-1', setupCompleted: true, currentPeriod: month, vatType: 'small_scale' }
      if (url === '/api/ledger/advance-balances') return { items: [], totals: { opening: 0, advance: 0, reimbursed: 0, closing: 0 } }
      if (url === '/api/bank/statements') return { items: [] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) {
        return {
          periodStatus: 'open',
          canClose: true,
          snapshotHash: 'snap-fail-detail',
          checks: [
            { code: 'VOUCHER_TO_SOURCE', name: '账证核对', status: 'passed', draftCount: 1, pendingReviewCount: 0, orphanVoucherCount: 0 },
            { code: 'LEDGER_TO_LEDGER', name: '账账核对', status: 'passed', debit: '5.00', credit: '5.00' },
            { code: 'BOOK_TO_ACTUAL', name: '账实核对', status: 'passed', unreconciledBankCount: 0, issues: [] },
            { code: 'LEDGER_TO_REPORT', name: '账表核对', status: 'passed', issues: [] },
            { code: 'REPORT_TO_TAX', name: '申报校验', status: 'passed', missingRuleVersionCount: 0 },
          ],
        }
      }
      return { items: [], records: [], summary: {} }
    })

    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/bank/ai-suggest') return { suggestions: [] }
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url.includes('/close')) {
        const err: any = new Error('Conflict')
        err.response = {
          status: 409,
          data: {
            detail: {
              code: 'CLOSE_CHECK_FAILED',
              context: {
                checks: [
                  {
                    code: 'LEDGER_TO_REPORT',
                    name: '账表核对',
                    status: 'blocking',
                    uiStatus: 'blocked',
                    issues: [{ level: 'error', message: '资产负债表借贷差额 -5.00' }],
                  },
                ],
              },
            },
          },
        }
        throw err
      }
      return {}
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    await (wrapper.vm as any).runClosing(true)
    await flushPromises()

    expect(harness.error).toHaveBeenCalledWith(
      expect.stringContaining('账表核对：资产负债表借贷差额 -5.00'),
    )
    expect(harness.error).toHaveBeenCalledWith(
      expect.stringContaining('本次自动过账已一并回滚'),
    )

    wrapper.unmount()
  })

  it('blocks advancing from step 2 to step 3 and blocks closing while pending entries exist', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const entries = reactive<any[]>([
      {
        id: 'e-pend-inc-1',
        title: '发票-杭州惠保信网络科技有限公司',
        buyer_name: '上海豹云网络信息服务有限公司',
        direction: 'income',
        amount: 21691.58,
        occurDate: `${month}-07`,
        category: '主营业务收入',
        source: 'invoice_import',
        invoiceNumber: 'INV-PEND-1',
        billingStatus: 'has_invoice',
        voucherStatus: 'draft',
        voucherLines: {
          debit: [{ accountCode: '1122', accountName: '应收账款', amount: 21691.58 }],
          credit: [{ accountCode: '5001', accountName: '主营业务收入', amount: 21691.58 }],
        },
      },
    ])
    const postCalls: string[] = []
    harness.store = reactive({
      entries,
      activeEntries: entries,
      fetchEntries: vi.fn(async () => entries),
      updateEntry: vi.fn(),
    })
    harness.dialog.warning.mockImplementation((opts: any) => {
      if (String(opts?.title || '') === '本月还有单据未上传') {
        opts.onPositiveClick?.()
        opts.onAfterLeave?.()
      }
    })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/company/setup') return { id: 'co-1', setupCompleted: true, currentPeriod: month, vatType: 'small_scale' }
      if (url === '/api/bank/statements') return { items: [] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) {
        return {
          periodStatus: 'open',
          canClose: true,
          snapshotHash: 'snap-pend',
          checks: [
            { code: 'VOUCHER_TO_SOURCE', name: '账证核对', status: 'passed', draftCount: 1, pendingReviewCount: 0, orphanVoucherCount: 0 },
            { code: 'LEDGER_TO_LEDGER', name: '账账核对', status: 'passed', debit: '21691.58', credit: '21691.58' },
            { code: 'BOOK_TO_ACTUAL', name: '账实核对', status: 'passed', unreconciledBankCount: 0, issues: [] },
            { code: 'LEDGER_TO_REPORT', name: '账表核对', status: 'passed', issues: [] },
            { code: 'REPORT_TO_TAX', name: '申报校验', status: 'passed', missingRuleVersionCount: 0 },
          ],
        }
      }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string) => {
      postCalls.push(url)
      if (url === '/api/bank/ai-suggest') return { suggestions: [] }
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      return {}
    })
    harness.patch.mockImplementation(async (_url: string, payload: any) => {
      entries[0] = { ...entries[0], ...payload }
      return { entry: entries[0] }
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()
    expect(wrapper.text()).toContain('发票-上海豹云网络信息服务有限公司')
    expect(wrapper.text()).not.toContain('发票-杭州惠保信网络科技有限公司')

    // 从第 1 步进入第 2 步
    await wrapper.findAll('.n-step')[1]!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('待确认款项的单据 (1)')
    expect(wrapper.text()).toContain('发票-上海豹云网络信息服务有限公司')
    expect(wrapper.text()).not.toContain('发票-杭州惠保信网络科技有限公司')

    // 点击底部「下一步：前往关账检查」应被拦截，仍停留在第 2 步
    const footerNextBtn = wrapper.findAll('button').find(b => b.text().includes('下一步：前往关账检查'))
    expect(footerNextBtn).toBeDefined()
    await footerNextBtn!.trigger('click')
    await flushPromises()
    expect(harness.warning).toHaveBeenCalledWith(expect.stringContaining('待确认款项去向'))
    expect(wrapper.text()).toContain('第二步：银行流水智能对账与配平')

    // 点击顶部第 3 步步骤条也应被拦截
    await wrapper.findAll('.n-step')[2]!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('第二步：银行流水智能对账与配平')

    // 即使程序跳到第 3 步，closingReady 也必须为 false，展示待确认阻断任务，且 runClosing 拒发 /close
    ;(wrapper.vm as any).currentStep = 3
    await flushPromises()
    expect((wrapper.vm as any).closingReady).toBe(false)
    expect(wrapper.text()).toContain('还有 1 笔单据待确认款项去向')
    await (wrapper.vm as any).runClosing(true)
    await flushPromises()
    expect(postCalls.some(url => url.includes('/close'))).toBe(false)
    expect(wrapper.text()).toContain('第二步：银行流水智能对账与配平')

    // 确认款项去向（点选「客户未付款」并在展开面板点击「认可入账」）清空 pendingEntryList 后，可正常进入第 3 步
    const unpaidBtn = wrapper.findAll('button').find(b => b.text().includes('客户未付款'))
    expect(unpaidBtn).toBeDefined()
    await unpaidBtn!.trigger('click')
    await flushPromises()
    const confirmPendingBtn = wrapper.findAll('.pending-entry-plan button').find(b => b.text().includes('认可入账'))
    expect(confirmPendingBtn).toBeDefined()
    await confirmPendingBtn!.trigger('click')
    await flushPromises()
    expect((wrapper.vm as any).pendingEntryList).toHaveLength(0)

    const readyNextBtn = wrapper.findAll('button').find(b => b.text().includes('下一步：前往关账检查'))
    expect(readyNextBtn).toBeDefined()
    await readyNextBtn!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('第三步：核对并封存本月账册')

    wrapper.unmount()
  })

  it('prepaidOffsets 探测到 2203 挂账时展示建议条、冲减科目下拉并传递 offsetAccountCode，且前期已付款空态明确分流提示', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const entries: any[] = reactive([
      {
        id: 'entry-saio-10',
        occurDate: `${month}-15`,
        period: month,
        title: '发票-湖北赛欧企业咨询有限公司',
        direction: 'expense',
        category: '咨询费',
        amount: 1200,
        status: 'draft',
        voucherStatus: 'draft',
        source: 'invoice_import',
        invoiceNumber: 'INV-SAIO-01',
        billingStatus: '',
      },
    ])
    harness.route.value.query = { step: '2' }
    harness.store = reactive({ activeEntries: entries, fetchEntries: vi.fn(async () => {}) })
    const previewPayloads: any[] = []
    const patchPayloads: any[] = []

    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, data?: any) => {
      if (url === '/api/bank/ai-suggest') return { suggestions: [] }
      if (url === '/api/invoices/prior-payment/candidates') {
        return {
          candidates: {},
          prepaidOffsets: {
            'entry-saio-10': [
              {
                accountCode: '2203',
                accountName: '预收账款',
                partnerId: 'partner-saio',
                partnerName: '湖北赛欧企业咨询有限公司',
                availableBalance: '1200.00',
                coversFullAmount: true,
                exactAmountMatch: true,
                isMisclassified: true,
              },
            ],
          },
        }
      }
      if (url.includes('/voucher-preview')) {
        previewPayloads.push(data)
        const offsetCode = data?.offsetAccountCode || '1123'
        return {
          entryId: 'entry-saio-10',
          category: data?.category || '咨询费',
          source: 'rule',
          debit: [{ accountCode: '5602011', accountName: '管理费用-咨询费', amount: '1200.00' }],
          credit: [
            {
              accountCode: offsetCode,
              accountName: offsetCode === '2203' ? '预收账款' : '预付账款',
              amount: '1200.00',
              partnerName: '湖北赛欧企业咨询有限公司',
            },
          ],
          warnings: [],
        }
      }
      return {}
    })
    harness.patch.mockImplementation(async (_url: string, payload: any) => {
      patchPayloads.push(payload)
      entries[0] = { ...entries[0], ...payload }
      return { entry: entries[0] }
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    // 1) 空态分流文案：点「前期已付款」展开空态，提示改选「预存扣款」
    const priorPaidBtn = wrapper.find('.pending-entry-card').findAll('button').find(b => b.text().includes('前期已付款'))
    expect(priorPaidBtn).toBeDefined()
    await priorPaidBtn!.trigger('click')
    await flushPromises()
    expect(wrapper.find('.prior-paid-panel').text()).toContain('若款项来自期初余额或前期预付挂账（尚未计入费用），请改选「预存扣款」冲抵预付/往来余额')

    // 2) prepaidOffsets 建议条展示并一键展开预存扣款（默认选中 2203）
    expect(wrapper.text()).toContain('之前已预付给「湖北赛欧企业咨询有限公司」的余额还有 ¥1,200.00（科目 2203 预收账款），可直接抵扣这张发票，无需再付款。')
    const offsetBtn = wrapper.findAll('button').find(b => b.text().includes('用这笔预付抵扣'))
    expect(offsetBtn).toBeDefined()
    await offsetBtn!.trigger('click')
    await flushPromises()

    expect(wrapper.find('.pending-entry-plan-offset').exists()).toBe(true)
    expect(previewPayloads.some(p => p?.payer === 'prepaid_deduct' && p?.offsetAccountCode === '2203')).toBe(true)

    // 3) 点击「认可入账」应携带 payer=prepaid_deduct 与 offsetAccountCode=2203
    const confirmBtn = wrapper.findAll('.pending-entry-plan button').find(b => b.text().includes('认可入账'))
    expect(confirmBtn).toBeDefined()
    await confirmBtn!.trigger('click')
    await flushPromises()

    expect(patchPayloads).toHaveLength(1)
    expect(patchPayloads[0]).toMatchObject({
      payer: 'prepaid_deduct',
      offsetAccountCode: '2203',
    })

    wrapper.unmount()
  })

  it('advanceOffsets 探测到 112201 期初贷方余额时展示建议条、冲减科目下拉含子科目并传递 offsetAccountCode=112201', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const entries: any[] = reactive([
      {
        id: 'entry-hx-10',
        occurDate: `${month}-28`,
        period: month,
        title: '发票-海南宏翔金属处理材料有限公司',
        direction: 'income',
        category: '主营业务收入',
        amount: 5900,
        status: 'draft',
        voucherStatus: 'draft',
        source: 'invoice_import',
        invoiceNumber: 'INV-HX-01',
        billingStatus: '',
      },
    ])
    harness.route.value.query = { step: '2' }
    harness.store = reactive({ activeEntries: entries, fetchEntries: vi.fn(async () => {}) })
    const previewPayloads: any[] = []
    const patchPayloads: any[] = []

    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url === '/api/ledger/accounts') {
        return {
          accounts: [
            { code: '1122', name: '应收账款', parentCode: null, isLeaf: true },
            { code: '112201', name: '应收账款', parentCode: '1122', isLeaf: true },
            { code: '2203', name: '预收账款', parentCode: null, isLeaf: true },
          ],
        }
      }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, data?: any) => {
      if (url === '/api/bank/ai-suggest') return { suggestions: [] }
      if (url === '/api/invoices/prior-payment/candidates') {
        return {
          candidates: {},
          prepaidOffsets: {},
          advanceOffsets: {
            'entry-hx-10': [
              {
                accountCode: '112201',
                accountName: '应收账款',
                partnerId: 'partner-hx',
                partnerName: '海南宏翔金属处理材料有限公司',
                availableBalance: '5900.00',
                coversFullAmount: true,
                exactAmountMatch: true,
                isMisclassified: true,
              },
            ],
          },
        }
      }
      if (url.includes('/voucher-preview')) {
        previewPayloads.push(data)
        const offsetCode = data?.offsetAccountCode || '2203'
        return {
          entryId: 'entry-hx-10',
          category: data?.category || '主营业务收入',
          source: 'rule',
          debit: [
            {
              accountCode: offsetCode,
              accountName: offsetCode.startsWith('1122') ? '应收账款' : '预收账款',
              amount: '5900.00',
              partnerName: '海南宏翔金属处理材料有限公司',
            },
          ],
          credit: [
            { accountCode: '5001', accountName: '主营业务收入', amount: '5841.58' },
            { accountCode: '2221026', accountName: '应交增值税（小规模纳税人专用）', amount: '58.42' },
          ],
          warnings: [],
        }
      }
      return {}
    })
    harness.patch.mockImplementation(async (_url: string, payload: any) => {
      patchPayloads.push(payload)
      entries[0] = { ...entries[0], ...payload }
      return { entry: entries[0] }
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    expect(wrapper.text()).toContain('客户「海南宏翔金属处理材料有限公司」之前有多付/预付余额 ¥5,900.00（科目 112201 应收账款），可直接抵扣这张发票，无需再收款。')
    const offsetBtn = wrapper.findAll('button').find(b => b.text().includes('用这笔预收抵扣'))
    expect(offsetBtn).toBeDefined()
    await offsetBtn!.trigger('click')
    await flushPromises()

    expect(wrapper.find('.pending-entry-plan-offset').exists()).toBe(true)
    expect(previewPayloads.some(p => p?.payer === 'advance_offset' && p?.offsetAccountCode === '112201')).toBe(true)

    const confirmBtn = wrapper.findAll('.pending-entry-plan button').find(b => b.text().includes('认可入账'))
    expect(confirmBtn).toBeDefined()
    await confirmBtn!.trigger('click')
    await flushPromises()

    expect(patchPayloads).toHaveLength(1)
    expect(patchPayloads[0]).toMatchObject({
      payer: 'advance_offset',
      offsetAccountCode: '112201',
      category: '主营业务收入',
    })

    wrapper.unmount()
  })
})

describe('closing wizard reopened period notice', () => {
  it('explains that posted business vouchers stay posted after a reopen', async () => {
    harness.route.value.query = { step: '2' }
    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'reopened', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async () => ({}))

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    expect(wrapper.text()).toContain('本期曾关账后反结账')
    expect(wrapper.text()).toContain('已过账的业务凭证仍保持过账，不会退回草稿')
    const voucherBtn = wrapper.findAll('button').find(button => button.text().includes('去记账凭证'))!
    expect(voucherBtn).toBeTruthy()
    await voucherBtn.trigger('click')
    expect(harness.push).toHaveBeenCalledWith('/vouchers')

    wrapper.unmount()
  })
})

describe('closing wizard confirmed disposition posting status', () => {
  it('marks posted confirmed entries and explains why 重新选择 is unavailable', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const entries = reactive<any[]>([{
      id: 'e-posted-invoice',
      title: '发票-广州合利宝支付科技有限公司',
      direction: 'expense',
      amount: 22.02,
      occurDate: `${month}-14`,
      category: '信息技术服务费',
      source: 'invoice_import',
      invoiceNumber: 'INV-POSTED-1',
      billingStatus: '',
      voucherStatus: 'posted',
      voucherRef: 'VOU-202610-000008',
      payer: 'platform_fee_deduct',
    }])
    harness.route.value.query = { step: '2' }
    harness.store = reactive({ activeEntries: entries, fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'reopened', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async () => ({}))

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    expect(wrapper.text()).toContain('已确认入账去向的单据 (1)')
    expect(wrapper.text()).toContain('未过账可直接重新选择，已过账需到记账凭证红冲')
    const confirmedHeader = wrapper.findAll('.n-collapse-item__header-main')
      .find(header => header.text().includes('已确认入账去向的单据'))!
    await confirmedHeader.trigger('click')
    await flushPromises()
    const card = wrapper.find('.pending-entry-card')
    expect(card.exists()).toBe(true)
    expect(card.text()).toContain('已过账')
    expect(card.findAll('button').some(button => button.text().includes('重新选择'))).toBe(false)

    wrapper.unmount()
  })
})

describe('closing wizard cross-period backfilled documents visibility', () => {
  it('shows backfilled prior-period receipt and confirmed entry in current month pending and confirmed document lists', async () => {
    const now = new Date()
    const currentMonth = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`
    const prevDate = new Date(now.getFullYear(), now.getMonth() - 1, 16)
    const prevMonth = `${prevDate.getFullYear()}-${String(prevDate.getMonth() + 1).padStart(2, '0')}`
    const entries = reactive<any[]>([
      {
        id: 'e-backfill-receipt-pending',
        title: `补记${prevMonth}｜商标局-受理商标注册费`,
        direction: 'expense',
        amount: 810,
        occurDate: `${prevMonth}-16`,
        period: currentMonth,
        isBackfill: true,
        backfillFromPeriod: prevMonth,
        category: '其他支出',
        categorySource: 'fallback',
        source: 'receipt_import',
        documentKind: 'fiscal_receipt',
        billingStatus: 'has_receipt',
        isPendingInvoice: true,
        payer: 'company_account',
        voucherStatus: 'draft',
      },
      {
        id: 'e-backfill-invoice-confirmed',
        title: `补记${prevMonth}｜发票-先期供应商`,
        direction: 'expense',
        amount: 320,
        occurDate: `${prevMonth}-18`,
        period: currentMonth,
        isBackfill: true,
        backfillFromPeriod: prevMonth,
        category: '办公费',
        source: 'invoice_import',
        invoiceNumber: 'INV-BF-01',
        billingStatus: 'reconciled',
        payer: 'boss_personal',
        voucherStatus: 'draft',
      },
    ])
    harness.route.value.query = { month: currentMonth, step: '2' }
    harness.store = reactive({ activeEntries: entries, fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async () => ({}))

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    expect(wrapper.text()).toContain('待确认款项的单据 (1)')
    const pendingCard = wrapper.find('[data-pending-entry-id="e-backfill-receipt-pending"]')
    expect(pendingCard.exists()).toBe(true)
    expect(pendingCard.text()).toContain(`补记${prevMonth}｜商标局-受理商标注册费`)

    expect(wrapper.text()).toContain('已确认入账去向的单据 (1)')
    const confirmedHeader = wrapper.findAll('.n-collapse-item__header-main')
      .find(header => header.text().includes('已确认入账去向的单据'))!
    await confirmedHeader.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain(`补记${prevMonth}｜发票-先期供应商`)

    wrapper.unmount()
  })

  it('shows receipt_import entries in Step 1 table with inline badges without miscounting VAT invoices', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const entries = reactive<any[]>([
      {
        id: 'vat-sale-1',
        title: '发票-客户A',
        direction: 'income',
        amount: 1000,
        occurDate: `${month}-05`,
        source: 'invoice_import',
        invoiceNumber: 'INV-SALE-1',
        category: '主营业务收入',
      },
      {
        id: 'rcpt-1',
        title: '国家知识产权局-商标注册费',
        direction: 'expense',
        amount: 300,
        occurDate: `${month}-10`,
        source: 'receipt_import',
        documentKind: 'fiscal_receipt',
        category: '办公费',
        voucherStatus: 'draft',
      },
      {
        id: 'rcpt-2',
        title: 'AWS-Cloud Bill',
        direction: 'expense',
        amount: 120,
        occurDate: `${month}-12`,
        source: 'receipt_import',
        documentKind: 'foreign_invoice',
        category: '软件服务费',
        voucherStatus: 'draft',
      },
      {
        id: 'rcpt-3',
        title: 'AWS-Cloud Bill',
        direction: 'expense',
        amount: 120,
        occurDate: `${month}-12`,
        source: 'receipt_import',
        documentKind: 'foreign_invoice',
        category: '软件服务费',
        voucherStatus: 'draft',
      },
      {
        id: 'rcpt-reversed',
        title: '已冲销旧收据',
        direction: 'expense',
        amount: 50,
        occurDate: `${month}-08`,
        source: 'receipt_import',
        documentKind: 'informal_receipt',
        voucherStatus: 'reversed',
      },
    ])
    harness.route.value.query = { month, step: '1' }
    harness.store = reactive({ activeEntries: entries, fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async () => ({ suggestions: [] }))

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    // 卡片头部汇总：销项 1 · 进项 0 · 其他凭证 3（待核对 4），已冲销的不计入
    expect(wrapper.text()).toContain('销项 1 · 进项 0 · 其他凭证 3（待核对 4）')
    expect(wrapper.text()).toContain('上传其他凭证 (图片/PDF) (3)')

    // 同日同额同标题的两条无票号其他凭证都应显示，不互相覆盖
    const rows = wrapper.findAll('.report-table tbody tr')
    expect(rows.length).toBe(4)
    expect(wrapper.text()).toContain('财政票据')
    expect(wrapper.text()).toContain('境外账单')
    expect(wrapper.text()).toContain('国家知识产权局-商标注册费')
    expect(wrapper.text()).not.toContain('已冲销旧收据')

    // 展开明细后：VAT 发票有入账模式 checkbox，其他凭证只显示 —
    const toggle = wrapper.findAll('button').find(button => button.text().includes('展开明细'))!
    await toggle.trigger('click')
    expect(wrapper.findAll('.report-table tbody tr .n-checkbox').length).toBe(1)
    expect(wrapper.findAll('.report-table tbody tr .receipt-archive-na').length).toBe(3)

    wrapper.unmount()
  })

  it('keeps VAT invoice missing warning when only receipt_import entries exist in Step 1', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    const entries = reactive<any[]>([
      {
        id: 'rcpt-only-1',
        title: '电子缴税凭证',
        direction: 'expense',
        amount: 500,
        occurDate: `${month}-15`,
        source: 'receipt_import',
        documentKind: 'tax_payment_cert',
        category: '税金及附加',
        voucherStatus: 'draft',
      },
    ])
    harness.route.value.query = { month, step: '1' }
    harness.store = reactive({ activeEntries: entries, fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async () => ({ suggestions: [] }))

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    // 卡片展开并展示该凭证与类型标签
    expect(wrapper.findAll('.report-table tbody tr').length).toBe(1)
    expect(wrapper.text()).toContain('完税证明')
    expect(wrapper.text()).toContain('电子缴税凭证')
    // 没有增值税发票时，上传引导保持初始文案，且缺件提示仍然提醒未上传发票
    expect(wrapper.text()).toContain('点击或拖拽开票表 / 收票表上传')
    expect(wrapper.text()).toContain('已导入：其他凭证 1 张；还未上传：发票')

    wrapper.unmount()
  })

  it('triggers forceRefresh when clicking 重新识别 button in Step 2', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    harness.route.value.query = { month, step: '2' }
    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    const statements = [
      {
        id: 'stmt-refresh-1',
        transaction_date: `${month}-18`,
        description: '转账支出 | 附言: 临时采购 (对方: 测试商户)',
        amount: -200,
        balance: 5000,
        matched_entry_id: null,
      },
    ]
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: statements }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: [
            {
              statementId: 'stmt-refresh-1',
              type: 'new',
              confidence: 0.9,
              suggestedEntry: {
                title: '临时采购',
                category: '办公费',
                accountCode: '5602001',
                accountName: '管理费用-办公费',
                direction: 'expense',
                amount: 200,
              },
            },
          ],
        }
      }
      return {}
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const refreshBtn = wrapper.findAll('button').find((btn) => btn.text().includes('重新识别'))
    expect(refreshBtn).toBeTruthy()
    await refreshBtn!.trigger('click')
    await flushPromises()

    const aiCalls = harness.post.mock.calls.filter((call) => call[0] === '/api/bank/ai-suggest')
    expect(aiCalls.length).toBeGreaterThanOrEqual(2)
    expect(aiCalls[aiCalls.length - 1][1]).toEqual({ month, forceRefresh: true })

    wrapper.unmount()
  })

  it('shows fuzzy partial advance offset warning and hides one-click full offset button', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    harness.route.value.query = { month, step: '2' }
    harness.store = reactive({
      activeEntries: [
        {
          id: 'inv-gldt-2450',
          title: '发票-海南广联达通科技有限公司',
          buyerName: '海南广联达通科技有限公司',
          direction: 'income',
          amount: 2450,
          occurDate: `${month}-25`,
          source: 'invoice_import',
          category: '主营业务收入',
          voucherStatus: 'draft',
          payer: 'company_account',
        },
      ],
      fetchEntries: vi.fn(async () => {}),
    })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/bank/ai-suggest') return { suggestions: [] }
      if (url === '/api/invoices/prior-payment/candidates') {
        return {
          candidates: {},
          prepaidOffsets: {},
          advanceOffsets: {
            'inv-gldt-2450': [
              {
                accountCode: '1122',
                accountName: '应收账款',
                partnerId: 'pt-gldt-open',
                partnerName: '海南广联达通科技股份有限公司',
                availableBalance: '450.00',
                coversFullAmount: false,
                exactAmountMatch: false,
                isMisclassified: true,
                fuzzyPartnerMatch: true,
              },
            ],
          },
        }
      }
      return {}
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const pendingCard = wrapper.find('[data-pending-entry-id="inv-gldt-2450"]')
    expect(pendingCard.exists()).toBe(true)
    expect(pendingCard.text()).toContain('账上名称相近的客户「海南广联达通科技股份有限公司」之前有多付/预付余额 ¥450.00（科目 1122 应收账款），还不够抵扣这张发票的全部金额（还差 ¥2,000.00）。请先确认是否同一家客户，再点下方「客户未付款」记入欠款，后续收到尾款后再分笔核销。')
    expect(pendingCard.findAll('button').some((b) => b.text().includes('用这笔预收抵扣') || b.text().includes('确认同一客户并抵扣'))).toBe(false)

    // 老板视图不出现 1122 / 贷方挂账 等会计术语
    useWorkspaceViewStore().setMode('boss')
    await flushPromises()
    expect(pendingCard.text()).toContain('之前有多付/预付余额 ¥450.00，还不够抵扣这张发票的全部金额（还差 ¥2,000.00）')
    expect(pendingCard.text()).not.toContain('1122')
    expect(pendingCard.text()).not.toContain('贷方挂账')

    wrapper.unmount()
  })

  it('renders customer receivable settlement reminder and action buttons on inflow cards', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    harness.route.value.query = { month, step: '2' }
    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    const stmt = {
      id: 'stmt-zg-780',
      transaction_date: `${month}-06`,
      description: '转账收入 | 附言: 商标版权登记费 (对方: 海南止观山芝健康产业有限公司)',
      amount: 780,
      balance: 8529.84,
      matched_entry_id: null,
    }
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [stmt] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: [
            {
              statementId: 'stmt-zg-780',
              type: 'new',
              rule: 'customer_receivable',
              requiresReview: true,
              confidence: 0.9,
              reason: '客户账上尚有期初应收欠款',
              receivableSettlement: {
                counterparty: '海南止观山芝健康产业有限公司',
                partnerId: 'pt-zg-1',
                accountCode: '1122',
                accountName: '应收账款',
                postedBalance: '2200.00',
                draftInvoiceTotal: '1260.00',
                totalReceivable: '3460.00',
                hasOpening: true,
                original: { direction: 'income', category: '主营业务收入', accountCode: '5001', accountName: '主营业务收入', title: '商标收入' },
              },
              suggestedEntry: {
                title: '海南止观山芝健康产业有限公司-收回欠款',
                category: '收回客户欠款',
                accountCode: '1122',
                accountName: '应收账款',
                direction: 'income',
                amount: 780,
                counterparty: '海南止观山芝健康产业有限公司',
              },
            },
          ],
        }
      }
      return {}
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const card = wrapper.find('[data-statement-id="stmt-zg-780"]')
    expect(card.exists()).toBe(true)
    expect(card.text()).toContain('期初/前期应收欠款 ¥2200.00')
    expect(card.text()).toContain('待核销销项发票 ¥1260.00')
    expect(card.text()).toContain('避免重复记收入')
    expect(card.findAll('button').some((b) => b.text().includes('是，收回欠款'))).toBe(true)
    expect(card.findAll('button').some((b) => b.text().includes('不是，新收入'))).toBe(true)

    wrapper.unmount()
  })

  it('requires secondary confirmation dialog when confirming a counterpartyMismatch match', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    harness.route.value.query = { month, step: '2' }
    harness.store = reactive({
      activeEntries: [
        {
          id: 'inv-jh-380',
          title: '发票-江西汇海电子商务有限公司',
          buyerName: '江西汇海电子商务有限公司',
          direction: 'income',
          amount: 380,
          occurDate: `${month}-25`,
          source: 'invoice_import',
          category: '主营业务收入',
          voucherStatus: 'draft',
        },
      ],
      fetchEntries: vi.fn(async () => {}),
    })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') {
        return {
          items: [
            {
              id: 'stmt-mismatch-380',
              transaction_date: `${month}-20`,
              description: '转账收入 | 附言: 商标注册 (对方: 海南止观山芝健康产业有限公司)',
              amount: 380,
              balance: 4345.36,
              matched_entry_id: null,
            },
          ],
        }
      }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: [
            {
              statementId: 'stmt-mismatch-380',
              type: 'match',
              matchedEntryId: 'inv-jh-380',
              matchedEntry: {
                id: 'inv-jh-380',
                title: '发票-江西汇海电子商务有限公司',
                amount: 380,
                direction: 'income',
                category: '主营业务收入',
                source: 'invoice_import',
              },
              confidence: 0.6,
              counterpartyMismatch: true,
              requiresReview: true,
            },
          ],
        }
      }
      return {}
    })

    // 取消二次确认时不得发 /api/bank/confirm-suggestion
    harness.dialog.warning.mockImplementation((opts: any) => {
      opts.onNegativeClick?.()
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const card = wrapper.find('[data-statement-id="stmt-mismatch-380"]')
    const confirmBtn = card.findAll('button').find((b) => b.text().includes('确认配对'))
    expect(confirmBtn).toBeTruthy()
    await confirmBtn!.trigger('click')
    await flushPromises()

    expect(harness.dialog.warning.mock.calls.some((c: any) => c[0]?.title === '确认跨客商配对？')).toBe(true)
    expect(harness.post.mock.calls.some((c) => c[0] === '/api/bank/confirm-suggestion')).toBe(false)

    wrapper.unmount()
  })

  it('shows same-counterparty month statements summary on pending entry card when no exact match exists', async () => {
    const previousMonth = new Date(new Date().getFullYear(), new Date().getMonth() - 1, 1)
    const month = `${previousMonth.getFullYear()}-${String(previousMonth.getMonth() + 1).padStart(2, '0')}`
    harness.route.value.query = { month, step: '2' }
    harness.store = reactive({
      activeEntries: [
        {
          id: 'inv-zg-1260',
          title: '发票-海南止观山芝健康产业有限公司',
          buyerName: '海南止观山芝健康产业有限公司',
          direction: 'income',
          amount: 1260,
          occurDate: `${month}-25`,
          source: 'invoice_import',
          category: '主营业务收入',
          voucherStatus: 'draft',
          payer: 'company_account',
        },
        {
          id: 'bank-zg-780',
          title: '商标版权收入',
          direction: 'income',
          amount: 780,
          occurDate: `${month}-06`,
          source: 'bank_import',
          billingStatus: 'reconciled',
        },
      ],
      fetchEntries: vi.fn(async () => {}),
    })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') {
        return {
          items: [
            {
              id: 'stmt-zg-780',
              transaction_date: `${month}-06`,
              description: '转账收入 | 附言: 商标版权 (对方: 海南止观山芝健康产业有限公司)',
              amount: 780,
              balance: 8529.84,
              matched_entry_id: 'bank-zg-780',
            },
            {
              id: 'stmt-zg-380',
              transaction_date: `${month}-20`,
              description: '转账收入 | 附言: 商标注册 (对方: 海南止观山芝健康产业有限公司)',
              amount: 380,
              balance: 4345.36,
              matched_entry_id: null,
            },
          ],
        }
      }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async () => ({ suggestions: [] }))

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const pendingCard = wrapper.find('[data-pending-entry-id="inv-zg-1260"]')
    expect(pendingCard.exists()).toBe(true)
    expect(pendingCard.text()).toContain('本月公户查到该客商 2 笔收款共 ¥1,160.00')
    expect(pendingCard.text()).toContain('定位到上方流水')
    expect(pendingCard.text()).toContain('已核对？选择该单据去向：')
    expect(pendingCard.text()).not.toContain('公户未查到该笔收款')

    wrapper.unmount()
  })

  it('平台待结算账单（如汇来米 380）不误标为「吻合发票」，保留客户应收欠款核销建议', async () => {
    const month = '2026-11'
    harness.route.value.query = { month, step: '2' }
    harness.store = reactive({
      activeEntries: [
        {
          id: 'hlm-380',
          title: '海口中旗红知识产权代理有限公司',
          direction: 'income',
          amount: 380,
          occurDate: `${month}-30`,
          source: 'huilaimi_bill',
          category: '主营业务收入',
          voucherStatus: 'draft',
          payer: 'company_account',
          voucherLines: {
            debit: [{ accountCode: '1012099', accountName: '其他平台待结算', amount: 380 }],
            credit: [{ accountCode: '5001', accountName: '主营业务收入', amount: 376.24 }],
          },
        },
      ],
      fetchEntries: vi.fn(async () => {}),
    })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') {
        return {
          items: [
            {
              id: 'stmt-zg-380-hlm',
              transaction_date: `${month}-20`,
              description: '转账收入 | 附言: 商标注册 (对方: 海南止观山芝健康产业有限公司)',
              amount: 380,
              balance: 4345.36,
              matched_entry_id: null,
            },
          ],
        }
      }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: [
            {
              statementId: 'stmt-zg-380-hlm',
              type: 'new',
              rule: 'customer_receivable',
              requiresReview: true,
              confidence: 0.8,
              receivableSettlement: {
                counterparty: '海南止观山芝健康产业有限公司',
                partnerId: 'pt-zg-1',
                accountCode: '1122',
                accountName: '应收账款',
                postedBalance: '2200.00',
                draftInvoiceTotal: '1260.00',
                totalReceivable: '3460.00',
                hasOpening: true,
                original: { direction: 'income', category: '主营业务收入', accountCode: '5001', accountName: '主营业务收入', title: '商标注册代理服务收款' },
              },
              suggestedEntry: {
                title: '商标注册代理服务收款',
                category: '收回客户欠款',
                accountCode: '1122',
                accountName: '应收账款',
                direction: 'income',
                amount: 380,
                counterparty: '海南止观山芝健康产业有限公司',
              },
            },
          ],
        }
      }
      return {}
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const card = wrapper.find('[data-statement-id="stmt-zg-380-hlm"]')
    expect(card.exists()).toBe(true)
    expect(card.text()).not.toContain('吻合发票')
    expect(card.text()).not.toContain('海口中旗红知识产权代理有限公司')
    expect(card.text()).toContain('收回客户欠款')
    expect(card.findAll('button').some((b) => b.text().includes('是，收回欠款'))).toBe(true)
    expect(card.findAll('button').some((b) => b.text().includes('不是，新收入'))).toBe(true)

    wrapper.unmount()
  })

  it('冲前期预收支持选择跨客商公共预收池（如广州合利宝 2203），预览与入账携带 offsetPartnerId', async () => {
    const month = '2026-11'
    harness.route.value.query = { month, step: '2' }
    const entries = reactive<any[]>([
      {
        id: 'entry-zg-1260',
        title: '发票-海南止观山芝健康产业有限公司',
        buyer_name: '海南止观山芝健康产业有限公司',
        buyerName: '海南止观山芝健康产业有限公司',
        direction: 'income',
        amount: 1260,
        occurDate: `${month}-25`,
        source: 'invoice_import',
        invoiceNumber: '26462000000870538591',
        category: '主营业务收入',
        voucherStatus: 'draft',
        payer: 'company_account',
      },
    ])
    const previewPayloads: any[] = []
    const patchPayloads: any[] = []
    harness.store = reactive({ activeEntries: entries, fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, data: any) => {
      if (url === '/api/invoices/prior-payment/candidates') {
        return {
          candidates: {},
          prepaidOffsets: {},
          advanceOffsets: {},
          advanceOffsetPool: [
            {
              accountCode: '2203',
              accountName: '预收账款',
              partnerId: 'pt-hlb',
              partnerName: '广州合利宝支付科技有限公司',
              availableBalance: '16176.67',
            },
          ],
        }
      }
      if (url.includes('/voucher-preview')) {
        previewPayloads.push(data)
        const partnerName = data?.offsetPartnerId === 'pt-hlb'
          ? '广州合利宝支付科技有限公司'
          : '海南止观山芝健康产业有限公司'
        return {
          entryId: 'entry-zg-1260',
          category: data?.category || '主营业务收入',
          source: 'rule',
          debit: [
            {
              accountCode: data?.offsetAccountCode || '2203',
              accountName: '预收账款',
              amount: '1260.00',
              partnerName,
            },
          ],
          credit: [
            { accountCode: '5001', accountName: '主营业务收入', amount: '1247.52' },
            { accountCode: '2221026', accountName: '应交增值税（小规模纳税人专用）', amount: '12.48' },
          ],
          warnings: [],
        }
      }
      return {}
    })
    harness.patch.mockImplementation(async (_url: string, payload: any) => {
      patchPayloads.push(payload)
      entries[0] = { ...entries[0], ...payload }
      return { entry: entries[0] }
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const advBtn = wrapper.findAll('button').find((b) => b.text().includes('冲前期预收'))
    expect(advBtn).toBeDefined()
    await advBtn!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('冲减客商')
    const selects = wrapper.findAllComponents(NSelect)
    const partnerSelect = selects.find((s) =>
      Array.isArray(s.props('options'))
      && (s.props('options') as any[]).some((opt) => opt.value === 'pt-hlb')
    )
    expect(partnerSelect).toBeDefined()
    await partnerSelect!.vm.$emit('update:value', 'pt-hlb')
    await flushPromises()

    expect(previewPayloads.some((p) => p?.payer === 'advance_offset' && p?.offsetPartnerId === 'pt-hlb')).toBe(true)
    expect(wrapper.text()).toContain('（往来：广州合利宝支付科技有限公司）')

    const confirmBtn = wrapper.findAll('.pending-entry-plan button').find((b) => b.text().includes('认可入账'))
    expect(confirmBtn).toBeDefined()
    await confirmBtn!.trigger('click')
    await flushPromises()

    expect(patchPayloads).toHaveLength(1)
    expect(patchPayloads[0]).toMatchObject({
      payer: 'advance_offset',
      offsetAccountCode: '2203',
      offsetPartnerId: 'pt-hlb',
      category: '主营业务收入',
    })

    wrapper.unmount()
  })

  it('excludes partner_merge reclassification vouchers from Step 2 pending entries', async () => {
    const month = '2026-11'
    harness.route.value.query = { month, step: '2' }
    harness.store = reactive({
      activeEntries: [
        {
          id: 'e-partner-merge-1',
          title: '客商合并结转：海南广联达通科技股份有限公司 → 海南广联达通科技有限公司',
          direction: 'expense',
          amount: 450,
          occurDate: `${month}-30`,
          sourceType: 'reclassification',
          category: '往来客商合并结转',
          voucherStatus: 'posted',
          payer: '',
          voucherLines: {
            debit: [{ accountCode: '1122', accountName: '应收账款', amount: 450 }],
            credit: [{ accountCode: '1122', accountName: '应收账款', amount: 450 }],
          },
        },
      ],
      fetchEntries: vi.fn(async () => {}),
    })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: [] }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: true }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/bank/ai-suggest') return { suggestions: [] }
      return {}
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    expect(wrapper.text()).not.toContain('客商合并结转')
    expect(wrapper.text()).not.toContain('待确认款项的单据')
    expect(wrapper.text()).toContain('下一步：前往关账检查')

    harness.route.value.query = {}
    wrapper.unmount()
  })

  it('shows in-transit platform bills hint in Step 2 for unsettled detail orders while excluding matched ones', async () => {
    const month = '2026-11'
    harness.route.value.query = { month, step: '2' }
    harness.store = reactive({
      activeEntries: [
        {
          id: 'hlm-1125-sale',
          title: '海口中旗红知识产权代理有限公司',
          direction: 'income',
          amount: 1360,
          occurDate: `${month}-25`,
          source: 'huilaimi_bill',
          platform_status: 'SUCCESS',
          platform_order_no: 'ord-1125',
          category: '主营业务收入',
          voucherStatus: 'draft',
          voucherLines: {
            debit: [{ accountCode: '1012099', accountName: '其他平台待结算', amount: 1360 }],
            credit: [{ accountCode: '5001', accountName: '主营业务收入', amount: 1346.53 }],
          },
        },
        {
          id: 'hlm-1125-fee',
          title: '汇来米手续费-海口中旗红知识产权代理有限公司',
          direction: 'expense',
          amount: 4.08,
          occurDate: `${month}-25`,
          source: 'huilaimi_bill',
          platform_status: 'FEE',
          platform_order_no: 'ord-1125',
          category: '银行及金融手续费',
          voucherStatus: 'draft',
          voucherLines: {
            debit: [{ accountCode: '5603002', accountName: '财务费用-手续费', amount: 4.08 }],
            credit: [{ accountCode: '1012099', accountName: '其他平台待结算', amount: 4.08 }],
          },
        },
        {
          id: 'hlm-1130-sale',
          title: '海口中旗红知识产权代理有限公司',
          direction: 'income',
          amount: 380,
          occurDate: `${month}-30`,
          source: 'huilaimi_bill',
          platform_status: 'SUCCESS',
          platform_order_no: 'ord-1130',
          category: '主营业务收入',
          voucherStatus: 'draft',
          voucherLines: {
            debit: [{ accountCode: '1012099', accountName: '其他平台待结算', amount: 380 }],
            credit: [{ accountCode: '5001', accountName: '主营业务收入', amount: 376.24 }],
          },
        },
        {
          id: 'hlm-1130-fee',
          title: '汇来米手续费-海口中旗红知识产权代理有限公司',
          direction: 'expense',
          amount: 1.14,
          occurDate: `${month}-30`,
          source: 'huilaimi_bill',
          platform_status: 'FEE',
          platform_order_no: 'ord-1130',
          category: '银行及金融手续费',
          voucherStatus: 'draft',
          voucherLines: {
            debit: [{ accountCode: '5603002', accountName: '财务费用-手续费', amount: 1.14 }],
            credit: [{ accountCode: '1012099', accountName: '其他平台待结算', amount: 1.14 }],
          },
        },
      ],
      fetchEntries: vi.fn(async () => {}),
    })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') {
        return {
          items: [
            {
              id: 'stmt-hlm-1126',
              transaction_date: `${month}-26`,
              description: '小额普通 | 附言: 汇来米结算款 (对方: 广州合利宝支付科技有限公司)',
              amount: 1355.92,
              balance: 5000,
              matched_entry_id: null,
            },
          ],
        }
      }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: [
            {
              statementId: 'stmt-hlm-1126',
              type: 'match',
              rule: 'huilaimi_detail_match',
              matchedEntryId: 'hlm-1125-sale',
              matchedEntryIds: ['hlm-1125-sale', 'hlm-1125-fee'],
              matchedEntry: { id: 'hlm-1125-sale', title: '海口中旗红知识产权代理有限公司', source: 'huilaimi_bill', amount: 1360, direction: 'income' },
              matchedEntries: [
                { id: 'hlm-1125-sale', title: '海口中旗红知识产权代理有限公司', source: 'huilaimi_bill', amount: 1360, direction: 'income' },
                { id: 'hlm-1125-fee', title: '汇来米手续费-海口中旗红知识产权代理有限公司', source: 'huilaimi_bill', amount: 4.08, direction: 'expense' },
              ],
              confidence: 0.95,
              reason: '汇来米原账目净额与到账金额一致，可一键合并对账',
            },
          ],
        }
      }
      return {}
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const hint = wrapper.find('[data-testid="in-transit-platform-bills-hint"]')
    expect(hint.exists()).toBe(true)
    expect(hint.text()).toContain('另有 1 笔汇来米收款已入账（11-30，净额 ¥378.86）')
    expect(wrapper.text()).not.toContain('待确认款项的单据')

    harness.route.value.query = {}
    wrapper.unmount()
  })

  it('shows partner balance preview, allows partner switch, and submits partnerId in manual classify dialog', async () => {
    const month = '2026-11'
    harness.route.value.query = { month, step: '2' }
    const previewCalls: any[] = []
    const confirmCalls: any[] = []
    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') {
        return {
          items: [
            {
              id: 'stmt-gldt-2000',
              transaction_date: `${month}-06`,
              description: '小额普通 | 附言: 回款 (对方: 海南广联达通科技有限公司)',
              amount: 2000,
              balance: 7749.84,
              matched_entry_id: null,
            },
          ],
        }
      }
      if (url === '/api/partners') {
        return {
          items: [
            { id: 'pt-gldt-new', name: '海南广联达通科技有限公司', isActive: true },
            { id: 'pt-other-b', name: '海南另一家客户有限公司', isActive: true },
          ],
          total: 2,
          page: 1,
          pageSize: 500,
        }
      }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, data: any) => {
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: [
            {
              statementId: 'stmt-gldt-2000',
              type: 'new',
              rule: 'customer_receivable',
              confidence: 0.9,
              suggestedEntry: {
                direction: 'income',
                category: '收回客户欠款',
                accountCode: '1122',
                accountName: '应收账款',
                title: '收回海南广联达通科技有限公司欠款',
              },
            },
          ],
        }
      }
      if (url === '/api/bank/manual-classify-preview') {
        previewCalls.push(data)
        if (data?.partner_id === 'pt-other-b') {
          return {
            showPartnerPreview: true,
            allowPartnerOverride: true,
            accountCode: '1122',
            accountName: '应收账款',
            normalSide: 'debit',
            statementCounterparty: '海南广联达通科技有限公司',
            resolutionSource: 'explicit',
            resolvedPartner: { id: 'pt-other-b', name: '海南另一家客户有限公司', isNew: false },
            postedSigned: '0.00',
            draftSigned: '0.00',
            draftCount: 0,
            currentSigned: '0.00',
            lineDirection: 'credit',
            lineAmount: '2000.00',
            lineDelta: '-2000.00',
            afterSigned: '-2000.00',
            futurePostedSigned: '0.00',
            futureNote: '',
            overrideNote: '流水对方为「海南广联达通科技有限公司」，已指定挂账至「海南另一家客户有限公司」',
            warning: '该客商在「应收账款（1122）」当前余额不足，本笔入账后将形成贷方余额 ¥2,000.00（相当于预收/多收款）',
            fuzzyMatches: [],
            voucherLines: [
              { direction: 'debit', accountCode: '1002', accountName: '银行存款', amount: '2000.00', partnerName: '' },
              { direction: 'credit', accountCode: '1122', accountName: '应收账款', amount: '2000.00', partnerName: '海南另一家客户有限公司' },
            ],
          }
        }
        return {
          showPartnerPreview: true,
          allowPartnerOverride: true,
          accountCode: '1122',
          accountName: '应收账款',
          normalSide: 'debit',
          statementCounterparty: '海南广联达通科技有限公司',
          resolutionSource: 'statement_exact',
          resolvedPartner: { id: 'pt-gldt-new', name: '海南广联达通科技有限公司', isNew: false },
          postedSigned: '0.00',
          draftSigned: '2450.00',
          draftCount: 1,
          currentSigned: '2450.00',
          lineDirection: 'credit',
          lineAmount: '2000.00',
          lineDelta: '-2000.00',
          afterSigned: '450.00',
          futurePostedSigned: '-450.00',
          futureNote: '后续期间另有已过账变动（贷余 ¥450.00），合并后余额为 ¥0.00',
          overrideNote: '',
          warning: '',
          fuzzyMatches: [
            {
              partnerId: 'pt-gldt-old',
              partnerName: '海南广联达通科技股份有限公司',
              signedBalance: '-450.00',
              balanceSide: '贷余',
              balanceAbs: '450.00',
            },
          ],
          voucherLines: [
            { direction: 'debit', accountCode: '1002', accountName: '银行存款', amount: '2000.00', partnerName: '' },
            { direction: 'credit', accountCode: '1122', accountName: '应收账款', amount: '2000.00', partnerName: '海南广联达通科技有限公司' },
          ],
        }
      }
      if (url === '/api/bank/confirm-suggestion') {
        confirmCalls.push(data)
        return { status: 'created', entryId: 'bank-stmt-gldt-2000' }
      }
      return {}
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const vm = wrapper.vm as any
    await vm.openManualClassify(
      {
        id: 'stmt-gldt-2000',
        transaction_date: `${month}-06`,
        description: '小额普通 | 附言: 回款 (对方: 海南广联达通科技有限公司)',
        amount: 2000,
      },
      {
        direction: 'income',
        category: '收回客户欠款',
        accountCode: '1122',
        accountName: '应收账款',
      },
    )
    await flushPromises()

    expect(previewCalls).toHaveLength(1)
    expect(previewCalls[0]).toMatchObject({
      statement_id: 'stmt-gldt-2000',
      category: '收回客户欠款',
      account_code: '1122',
      period: month,
    })
    const modalText = document.body.textContent || ''
    expect(modalText).toContain('往来客商')
    expect(modalText).toContain('当前应收 ¥2,450.00（含本月草稿） → 冲减 ¥2,000.00 → 剩余应收 ¥450.00')
    expect(modalText).toContain('另有相近客商 / 跨期变动说明')
    // 余额正常时次要背景说明默认收起
    expect(modalText).not.toContain('后续期间另有已过账变动')

    await vm.handleManualPartnerChange('pt-other-b')
    await flushPromises()
    expect(previewCalls).toHaveLength(2)
    expect(previewCalls[1].partner_id).toBe('pt-other-b')
    expect(document.body.textContent || '').toContain('已指定挂账至「海南另一家客户有限公司」')
    expect(document.body.textContent || '').toContain('当前应收 ¥0.00 → 入账后将形成预收/多收 ¥2,000.00')

    await vm.handleManualClassify()
    await flushPromises()
    expect(confirmCalls).toHaveLength(1)
    expect(confirmCalls[0]).toMatchObject({
      statement_id: 'stmt-gldt-2000',
      type: 'new',
      new_entry: expect.objectContaining({
        category: '收回客户欠款',
        accountCode: '1122',
        partnerId: 'pt-other-b',
      }),
    })

    harness.route.value.query = {}
    wrapper.unmount()
  })

  it('renders receivable settlement suggestion instead of unassigned fallback for difference type', async () => {
    const month = '2026-11'
    harness.route.value.query = { month, step: '2' }
    const confirmCalls: any[] = []
    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') {
        return {
          items: [
            {
              id: 'stmt-gldt-diff',
              transaction_date: `${month}-06`,
              description: '小额普通 | 附言: beps.121.001.01 (对方: 海南广联达通科技有限公司)',
              amount: 2000,
              balance: 7749.84,
              matched_entry_id: null,
            },
          ],
        }
      }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string, data: any) => {
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: [
            {
              statementId: 'stmt-gldt-diff',
              type: 'difference',
              rule: 'customer_receivable',
              matchedEntryId: 'inv-gldt-2450',
              matchedEntry: {
                id: 'inv-gldt-2450',
                title: '发票-海南广联达通科技有限公司',
                amount: 2450,
                direction: 'income',
              },
              amountDifference: 450,
              confidence: 0.85,
              requiresReview: true,
              suggestedEntry: {
                direction: 'income',
                category: '收回客户欠款',
                accountCode: '1122',
                accountName: '应收账款',
                title: '收回海南广联达通科技有限公司欠款',
              },
              receivableSettlement: {
                counterparty: '海南广联达通科技有限公司',
                postedBalance: '-450.00',
                draftInvoiceTotal: '2450.00',
                totalReceivable: '2000.00',
                hasOpening: false,
              },
              reason: '客户「海南广联达通科技有限公司」账上尚有待核销销项发票 ¥2450.00（抵扣前期预收 ¥450.00 后净应收 ¥2000.00），建议按「收回客户欠款」贷记 1122 应收账款',
            },
          ],
        }
      }
      if (url === '/api/bank/confirm-suggestion') {
        confirmCalls.push(data)
        return { status: 'created', entryId: 'bank-stmt-gldt-diff' }
      }
      return {}
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const text = wrapper.text()
    expect(text).not.toContain('待指定核算科目')
    expect(text).toContain('收回客户欠款')
    expect(text).toContain('疑似收回欠款')
    expect(text).toContain('抵扣前期预收 ¥450.00 后净应收 ¥2000.00')

    const acceptBtn = wrapper.findAll('button').find((btn) => btn.text().includes('是，收回欠款'))
    expect(acceptBtn).toBeTruthy()
    await acceptBtn!.trigger('click')
    await flushPromises()

    expect(confirmCalls).toHaveLength(1)
    expect(confirmCalls[0]).toMatchObject({
      statement_id: 'stmt-gldt-diff',
      type: 'new',
      new_entry: expect.objectContaining({
        category: '收回客户欠款',
      }),
    })

    harness.route.value.query = {}
    wrapper.unmount()
  })

  it('renders difference near-match hint with suggestedEntry when not receivable settlement', async () => {
    const month = '2026-11'
    harness.route.value.query = { month, step: '2' }
    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') {
        return {
          items: [
            {
              id: 'stmt-cloud-diff',
              transaction_date: `${month}-10`,
              description: '转账支出 | 附言: 腾讯云服务器 (对方: 腾讯云计算（北京）有限责任公司)',
              amount: -980,
              balance: 4020,
              matched_entry_id: null,
            },
          ],
        }
      }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/bank/ai-suggest') {
        return {
          suggestions: [
            {
              statementId: 'stmt-cloud-diff',
              type: 'difference',
              matchedEntryId: 'exp-cloud-1000',
              matchedEntry: {
                id: 'exp-cloud-1000',
                title: '腾讯云服务器续费',
                amount: 1000,
                direction: 'expense',
              },
              amountDifference: 20,
              confidence: 0.85,
              requiresReview: true,
              suggestedEntry: {
                direction: 'expense',
                category: '信息技术服务费',
                accountCode: '5602016',
                accountName: '管理费用-信息技术服务费',
                title: '腾讯云服务器费',
              },
              reason: '金额接近（差额20.00元）',
            },
          ],
        }
      }
      return {}
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const text = wrapper.text()
    expect(text).not.toContain('待指定核算科目')
    expect(text).toContain('信息技术服务费')
    expect(text).toContain('疑似关联单据「腾讯云服务器续费」')
    expect(text).toContain('与本笔流水差额 ¥20.00')

    harness.route.value.query = {}
    wrapper.unmount()
  })

  it('Step 2 展示 AI 会诊疑难项入口并在包执行后刷新与提示已处理和剩余笔数', async () => {
    const month = '2026-12'
    harness.route.value.query = { month, step: '2' }
    const statements = reactive<any[]>([
      {
        id: 'stmt-triage-1',
        transaction_date: `${month}-15`,
        description: '转入-货款 (对方: 海南广联达通科技)',
        amount: 20000,
        balance: 50000,
        matched_entry_id: null,
      },
    ])
    harness.store = reactive({ activeEntries: [], fetchEntries: vi.fn(async () => {}) })
    harness.get.mockImplementation(async (url: string) => {
      if (url === '/api/bank/statements') return { items: statements }
      if (url === '/api/bank/reconciliation-health') return { summary: { highRiskCount: 0, warningCount: 0 } }
      if (url.includes('/close-checks')) return { periodStatus: 'open', canClose: false }
      return { items: [], records: [], summary: {} }
    })
    harness.post.mockImplementation(async (url: string) => {
      if (url === '/api/invoices/prior-payment/candidates') return { candidates: {} }
      if (url === '/api/bank/ai-suggest') {
        if (statements.length === 0) return { suggestions: [] }
        return {
          suggestions: [
            {
              statementId: 'stmt-triage-1',
              type: 'difference',
              matchedEntryId: 'ent-inv-1',
              matchedEntry: {
                id: 'ent-inv-1',
                title: '销项发票-广联达通',
                amount: 21200,
                direction: 'income',
              },
              amountDifference: 1200,
              confidence: 0.72,
              requiresReview: true,
              suggestedEntry: {
                direction: 'income',
                category: '收回客户欠款',
                accountCode: '1122',
                accountName: '应收账款',
                title: '收回客户欠款',
              },
              reason: '部分回款差额 1200 元需确认',
            },
          ],
        }
      }
      return {}
    })

    const wrapper = mount(ClosingWizard)
    await flushPromises()

    const triageBtn = wrapper
      .findAll('button')
      .find((b) => b.text().includes('AI 帮对 (1)'))
    expect(triageBtn).toBeTruthy()
    await triageBtn!.trigger('click')
    await flushPromises()

    const panel = wrapper.findComponent(AskAiPanel)
    expect(panel.props('show')).toBe(true)
    expect(panel.props('mode')).toBe('reconciliation_triage')
    expect(panel.props('month')).toBe(month)
    expect(panel.props('statementIds')).toEqual(['stmt-triage-1'])

    // 模拟修复包执行完成，后端该流水已核销出列
    statements.splice(0, statements.length)
    panel.vm.$emit('bundle-resolved', {
      actionId: 'act-bundle-99',
      status: 'approved',
      result: { appliedCount: 1, excludedCount: 0, failedCount: 0 },
    })
    await flushPromises()

    expect(harness.success).toHaveBeenCalledWith('已处理 1 笔，剩余 0 笔')

    harness.route.value.query = {}
    wrapper.unmount()
  })
})
