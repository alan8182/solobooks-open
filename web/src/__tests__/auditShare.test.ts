/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ShareView from '@/pages/share/index.vue'
import OwnerAuditShareView from '@/pages/mine/audit-share.vue'
import { routes } from '@/router'
import * as auditShareApi from '@/api/auditShare'

const harness = vi.hoisted(() => ({
  message: { warning: vi.fn(), success: vi.fn(), error: vi.fn(), info: vi.fn() },
  routerPush: vi.fn(),
}))

vi.mock('vue-router', async (importOriginal) => ({
  // 保留 createRouter 等真实导出（本测试要 import 真实 routes 做公开性断言），只替换组合式 API
  ...await importOriginal<typeof import('vue-router')>(),
  useRoute: () => ({ params: { token: 'sas_example_token' } }),
  useRouter: () => ({ push: harness.routerPush }),
}))
vi.mock('naive-ui', async (importOriginal) => ({
  ...await importOriginal<typeof import('naive-ui')>(),
  useMessage: () => harness.message,
}))

const SNAPSHOT = {
  generatedAt: '2026-10-20T10:00:00+00:00',
  month: '2026-09',
  disclaimer: '本页面为账套数据健康度体检视图，不构成法定代理记账或审计意见。',
  checks: {
    debit: '100.00', credit: '100.00',
    checks: [
      { code: 'LEDGER_TO_LEDGER', name: '账账核对', status: 'passed' },
      { code: 'VOUCHER_TO_SOURCE', name: '账证核对', status: 'blocking', pendingCount: 2 },
    ],
    accounts: [],
  },
  trialBalance: [
    { accountCode: '1002', accountName: '银行存款', debit: '100.00', credit: '0.00', balance: '100.00' },
  ],
  anomalies: [
    { id: 'a1', type: 'receipt', level: 'high', title: '客户餐饮 - 补充票据', description: '¥500，这笔支出需要补齐发票', entryId: 'e1', amount: '500' },
    { id: 'a2', type: 'risk', level: 'medium', title: '招待费复核', entryId: 'e2' },
  ],
  unmatched: { bank_only_count: 1, book_only_count: 0, bank_only: [{ date: '2026-09-01', description: '转账', amount: 10 }] },
  accruals: { estimateCount: 0 },
  incomeSummary: { revenue: '10000.00', expense: '3000.00', profit: '7000.00' },
}

function mockApi(overrides: Partial<typeof auditShareApi> = {}) {
  vi.mocked(auditShareApi.fetchShareView).mockResolvedValue({
    share: {
      shareId: 's1', month: '2026-09', anonymized: true, companyName: '杭**科技',
      expiresAt: null, viewCount: 1, generatedAt: '2026-10-20T10:00:00+00:00',
      disclaimer: SNAPSHOT.disclaimer,
    },
    snapshot: SNAPSHOT as never,
  })
  vi.mocked(auditShareApi.fetchShareAnnotations).mockResolvedValue([])
  Object.assign(overrides)
}

function mountView() {
  return mount(ShareView, { global: { stubs: { NSpin: true, NTag: true, NButton: true, NInput: true } } })
}

beforeEach(() => {
  vi.spyOn(auditShareApi, 'fetchShareView')
  vi.spyOn(auditShareApi, 'fetchShareAnnotations')
  vi.spyOn(auditShareApi, 'createShareAnnotation')
  vi.spyOn(auditShareApi, 'fetchAuditShareEntitlement').mockResolvedValue({
    allowed: true,
    reason: 'open_source',
    effectivePlan: 'trial',
    requiredPlan: 'pro',
    whitelisted: false,
    message: '',
  })
  vi.spyOn(auditShareApi, 'listAuditShares').mockResolvedValue([])
  vi.spyOn(auditShareApi, 'previewAuditShare').mockResolvedValue({
    month: '2026-10',
    checkCount: 5,
    blockingCount: 0,
    anomalyCount: 0,
    signalCount: 1,
    historicalSignalCount: 1,
    draftCount: 0,
    trialBalanceRows: 2,
    incomeSummary: { revenue: '0.00', expense: '0.00', profit: '0.00' },
    anonymized: true,
    sampleAnomalies: [],
    sampleSignals: [
      { code: 'HIGH_SHAREHOLDER_RECEIVABLE', level: 'high', category: 'historical', title: '公私往来待理顺', detail: '' },
    ],
    entitlement: {
      allowed: false,
      reason: 'upgrade_required',
      effectivePlan: 'trial',
      requiredPlan: 'pro',
      whitelisted: false,
      message: '请升级',
    },
  })
  localStorage.removeItem('audit_share_author')
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('audit share 路由', () => {
  it('/share/:token 是公开路由（CPA 免注册可达）', () => {
    const route = routes.find((r) => r.name === 'AuditShareView')
    expect(route).toBeTruthy()
    expect(route?.meta?.requiresAuth).toBe(false)
    expect(route?.path).toBe('/share/:token')
  })

  it('/mine/audit-share 管理页需要登录', () => {
    const root = routes.find((r) => r.path === '/')
    const workbenchShell = root?.children?.find((r) => r.path === '')
    const flatten = (list: typeof routes): typeof routes =>
      list.flatMap((r) => [r, ...(r.children ? flatten(r.children) : [])])
    const child = flatten(workbenchShell?.children ?? []).find((r) => r.name === 'AuditShareManage')
    expect(child?.path).toBe('mine/audit-share')
    expect(workbenchShell?.meta?.requiresAuth).toBe(true)
  })
})

describe('CPA 协审视图', () => {
  it('渲染体检五段动线与免责声明', async () => {
    mockApi()
    const wrapper = mountView()
    await flushPromises()

    const text = wrapper.text()
    expect(text).toContain('杭**科技')
    expect(text).toContain('不构成法定代理记账')
    expect(text).toContain('一、体检总览')
    expect(text).toContain('二、异常清单（2）')
    expect(text).toContain('三、票流账勾稽')
    expect(text).toContain('四、科目余额表')
    expect(text).toContain('五、总体意见')
    // 账账核对通过、账证核对阻塞
    expect(text).toContain('账账核对')
    expect(text).toContain('待过账 2')
  })

  it('提交总体意见：先要求署名，署名后调用批注接口', async () => {
    mockApi()
    vi.mocked(auditShareApi.createShareAnnotation).mockResolvedValue({
      id: 'ann1', anchorType: 'overall', anchorId: null, body: '账实基本相符',
      authorName: '注册会计师·陈', status: 'open', createdAt: '2026-10-20T10:05:00+00:00',
    })
    const wrapper = mountView()
    await flushPromises()

    const vm = wrapper.vm as unknown as {
      overallOpinion: string
      authorName: string
      nicknameEditing: boolean
      submitOverall: () => Promise<void>
    }
    vm.overallOpinion = '账实基本相符，注意招待费限额'
    await vm.submitOverall()
    // 未署名：不发请求，进入署名编辑态
    expect(auditShareApi.createShareAnnotation).not.toHaveBeenCalled()
    expect(vm.nicknameEditing).toBe(true)

    vm.authorName = '注册会计师·陈'
    await vm.submitOverall()
    expect(auditShareApi.createShareAnnotation).toHaveBeenCalledWith('sas_example_token', {
      authorName: '注册会计师·陈',
      anchorType: 'overall',
      anchorId: null,
      body: '账实基本相符，注意招待费限额',
    })
    // 署名已记住，意见框清空
    expect(localStorage.getItem('audit_share_author')).toBe('注册会计师·陈')
    expect(vm.overallOpinion).toBe('')
  })

  it('链接失效（410）渲染终止态而非重试态', async () => {
    mockApi()
    vi.mocked(auditShareApi.fetchShareView).mockRejectedValue({
      response: { status: 410, data: { detail: '链接已撤销' } },
    })
    const wrapper = mountView()
    await flushPromises()

    const text = wrapper.text()
    expect(text).toContain('协审链接已失效')
    expect(text).toContain('请联系经营者重新生成')
  })

  it('季度模式展示逐月损益、风险探针分组、草稿分布并支持探针批注与模板插入', async () => {
    vi.mocked(auditShareApi.fetchShareView).mockResolvedValue({
      share: {
        shareId: 's-q4',
        month: '2026-Q4',
        scope: 'quarter',
        periodLabel: '2026-Q4',
        taxpayerType: '小规模纳税人',
        anonymized: true,
        companyName: '海南中旗网络科技有限公司',
        expiresAt: null,
        viewCount: 2,
        generatedAt: '2026-12-08T10:00:00+00:00',
        disclaimer: SNAPSHOT.disclaimer,
      },
      snapshot: {
        ...SNAPSHOT,
        month: '2026-Q4',
        scope: 'quarter',
        periodLabel: '2026-Q4',
        months: ['2026-10', '2026-11', '2026-12'],
        incomeSummary: {
          revenue: '30000.00',
          expense: '9000.00',
          profit: '21000.00',
          monthlyBreakdown: [
            { month: '2026-10', revenue: '10000.00', expense: '3000.00', profit: '7000.00' },
            { month: '2026-11', revenue: '20000.00', expense: '6000.00', profit: '14000.00' },
            { month: '2026-12', revenue: '0.00', expense: '0.00', profit: '0.00' },
          ],
        },
        auditSignals: [
          {
            code: 'HIGH_SHAREHOLDER_RECEIVABLE',
            level: 'high',
            category: 'historical',
            title: '公私往来待理顺：其他应收款/股东挂账较高',
            detail: '期初 122102 股东往来借方净额 1,259,727.94 元',
            suggestedAction: '建议按季度分步核查并化解',
          },
          {
            code: 'ENTERTAINMENT_OVER_LIMIT',
            level: 'high',
            category: 'current',
            title: '税前扣除提醒：业务招待费超出营收 5‰ 参考线',
            detail: '累计业务招待费 42,404.44 元',
            suggestedAction: '区分差旅餐补与职工福利费',
          },
        ],
        draftSummary: {
          total: 46,
          unbalanced: 0,
          byMonth: [{ month: '2026-11', count: 46 }],
          topAccountPairs: [{ debit: '5602002 管理费用-业务招待费', credit: '2241 其他应付款', count: 10 }],
        },
      } as never,
    })
    vi.mocked(auditShareApi.fetchShareAnnotations).mockResolvedValue([])
    vi.mocked(auditShareApi.createShareAnnotation).mockResolvedValue({
      id: 'ann-sig-1',
      anchorType: 'report_section',
      anchorId: 'HIGH_SHAREHOLDER_RECEIVABLE',
      body: '先核对历史垫付单据',
      authorName: '高级会计师·王',
      status: 'open',
      createdAt: '2026-12-08T10:05:00+00:00',
    })

    const wrapper = mountView()
    await flushPromises()

    const text = wrapper.text()
    expect(text).toContain('2026-Q4 季度复核')
    expect(text).toContain('小规模纳税人')
    expect(text).toContain('专项诊断 · 高级会计师风险探针（2）')
    expect(text).toContain('历史遗留待清理')
    expect(text).toContain('当期经营与税务合规提醒')
    expect(text).toContain('待过账草稿科目分布（共 46 张，不平 0 张）')
    expect(text).toContain('2026-11')

    const vm = wrapper.vm as unknown as {
      authorName: string
      overallOpinion: string
      commentDraft: string
      insertQuarterTemplate: () => void
      submitSignalComment: (sig: auditShareApi.AuditSignalItem) => Promise<void>
    }
    vm.insertQuarterTemplate()
    expect(vm.overallOpinion).toContain('一、账实与合规总体结论')

    vm.authorName = '高级会计师·王'
    vm.commentDraft = '先核对历史垫付单据'
    await vm.submitSignalComment({
      code: 'HIGH_SHAREHOLDER_RECEIVABLE',
      level: 'high',
      category: 'historical',
      title: '公私往来待理顺',
      detail: '...',
    })
    expect(auditShareApi.createShareAnnotation).toHaveBeenCalledWith('sas_example_token', {
      authorName: '高级会计师·王',
      anchorType: 'report_section',
      anchorId: 'HIGH_SHAREHOLDER_RECEIVABLE',
      body: '先核对历史垫付单据',
    })
  })
  it('兼容旧快照 trialBalance 为空时从 checks.snapshot 回退渲染科目余额与本期发生额', async () => {
    vi.mocked(auditShareApi.fetchShareView).mockResolvedValue({
      share: {
        shareId: 's-legacy-tb',
        month: '2026-10',
        scope: 'month',
        periodLabel: '2026-10',
        anonymized: true,
        companyName: '杭**公司',
        expiresAt: null,
        viewCount: 1,
        generatedAt: '2026-12-08T16:32:43+00:00',
        disclaimer: SNAPSHOT.disclaimer,
      },
      snapshot: {
        ...SNAPSHOT,
        month: '2026-10',
        checks: {
          ...SNAPSHOT.checks,
          debit: undefined,
          credit: undefined,
          snapshot: {
            period: '2026-10',
            debit: '187127.24',
            credit: '187127.24',
            accounts: [
              { accountCode: '1002', accountName: '银行存款', debit: '54536.19', credit: '18824.07', balance: '35712.12' },
              { accountCode: '5001', accountName: '主营业务收入', debit: '0.00', credit: '83705.14', balance: '-83705.14' },
            ],
          },
        },
        trialBalance: [],
      } as never,
    })
    vi.mocked(auditShareApi.fetchShareAnnotations).mockResolvedValue([])

    const wrapper = mountView()
    await flushPromises()

    const text = wrapper.text()
    expect(text).toContain('四、科目余额表（截至 2026-10）')
    expect(text).toContain('银行存款')
    expect(text).toContain('35712.12')
    expect(text).toContain('主营业务收入')
    expect(text).toContain('2026-10 发生额：借 187127.24 / 贷 187127.24')
  })
})

describe('OwnerAuditShareView 付费墙与种子白名单', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    harness.routerPush.mockReset()
  })

  it('未解锁时展示 Pro 升级引导，保留预览入口并跳转套餐页', async () => {
    mockApi()
    vi.mocked(auditShareApi.fetchAuditShareEntitlement).mockResolvedValue({
      allowed: false,
      reason: 'upgrade_required',
      effectivePlan: 'trial',
      requiredPlan: 'pro',
      whitelisted: false,
      message: '外部协审链接仅对「人机双签版（Pro）」及受邀种子用户开放',
    })

    const wrapper = mount(OwnerAuditShareView, {
      global: { stubs: { SoloMonthPicker: true } },
    })
    await flushPromises()

    const text = wrapper.text()
    expect(text).toContain('外部协审链接仅对「人机双签版（Pro）」及受邀种子用户开放')
    expect(text).toContain('预览风险探针')
    expect(text).toContain('升级人机双签版')

    const vm = wrapper.vm as unknown as { goUpgrade: () => void }
    vm.goUpgrade()
    expect(harness.routerPush).toHaveBeenCalledWith('/mine/plan?plan=pro')
  })

  it('种子白名单用户展示专属徽标与生成入口', async () => {
    mockApi()
    vi.mocked(auditShareApi.fetchAuditShareEntitlement).mockResolvedValue({
      allowed: true,
      reason: 'whitelist',
      effectivePlan: 'trial',
      requiredPlan: 'pro',
      whitelisted: true,
      message: '当前企业已入选种子协审白名单',
    })

    const wrapper = mount(OwnerAuditShareView, {
      global: { stubs: { SoloMonthPicker: true } },
    })
    await flushPromises()

    const text = wrapper.text()
    expect(text).toContain('种子白名单已开通')
    expect(text).toContain('生成协审链接')
    expect(text).not.toContain('升级人机双签版解锁协审链接')
  })
})
