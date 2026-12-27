/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import CfoReportModal from '@/pages/closing-wizard/components/CfoReportModal.vue'
import type { CfoBossView, CfoDiagnosisReport } from '@/api/report'

const pushMock = vi.fn()
const messageMock = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }))
const imageMock = vi.hoisted(() => ({ saveElementImage: vi.fn() }))

vi.mock('naive-ui', () => ({
  NModal: {
    props: ['show'],
    template: '<div v-if="show"><slot name="header" /><slot /><slot name="footer" /></div>',
  },
  NTag: { template: '<span><slot /></span>' },
  NButton: {
    emits: ['click'],
    template: '<button type="button" @click="$emit(\'click\')"><slot /></button>',
  },
  NProgress: { template: '<div class="n-progress-stub" />' },
  NSpin: { template: '<div />' },
  useMessage: () => messageMock,
}))

vi.mock('@/utils/workpaperImage', () => ({
  saveElementImage: imageMock.saveElementImage,
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({
    push: pushMock,
  }),
}))

function buildBossView(): CfoBossView {
  return {
    status: {
      periodStatus: 'closed',
      closed: true,
      label: '账期已关账 · 暂无逾期申报',
      tone: 'good',
      overdueFilingCount: 0,
      upcomingFilingCount: 0,
    },
    hero: {
      headline: '本月净亏损 ¥995.01，期末现金 ¥12,984.58',
      summary: '2026-10 营业收入 ¥8,297.03、费用 ¥9,292.04，经营净现金流 -¥6,062.04。',
      rating: 'attention',
      ratingLabel: '需重点关注',
    },
    cashOverview: {
      inflow: 8297.03,
      outflow: 14359.07,
      netProfit: -995.01,
      netMarginPct: -12,
      endingCash: 12984.58,
      runwayMonths: 1.4,
      netCashIncrease: -6062.04,
      profitCashDiff: -5067.03,
      cards: [
        {
          key: 'inflow',
          label: '本月实收现金',
          value: 8297.03,
          valueText: '¥8,297.03',
          sub: '已到账回款与往来收款',
          tone: 'neutral',
          emphasis: false,
        },
        {
          key: 'outflow',
          label: '本月实付现金',
          value: 14359.07,
          valueText: '¥14,359.07',
          sub: '公户与已认领垫付',
          tone: 'neutral',
          emphasis: false,
        },
        {
          key: 'netProfit',
          label: '本月经营净利润',
          value: -995.01,
          valueText: '-¥995.01',
          sub: '净利率 -12.0%',
          tone: 'danger',
          emphasis: true,
        },
        {
          key: 'endingCash',
          label: '当前可用活钱',
          value: 12984.58,
          valueText: '¥12,984.58',
          sub: '约可覆盖 1.4 个月固定开支',
          tone: 'good',
          emphasis: true,
        },
      ],
      deltaText: '卡里净增现金 -¥6,062.04，较经营净利润少 ¥5,067.03',
      explanation: '应收占用与设备采购导致账面利润与现金流出现时间差。',
    },
    watchItems: {
      receivables: {
        total: 14137,
        totalText: '¥14,137',
        overdueTotal: 0,
        overdueTotalText: '¥0',
        items: [
          {
            name: 'A 客户',
            amount: 14137,
            amountText: '¥14,137',
            badge: '待回款',
            tone: 'neutral',
          },
        ],
        emptyText: '',
      },
      advances: {
        total: 2833.38,
        totalText: '¥2,833.38',
        monthCount: 1,
        monthAmount: 2833.38,
        monthAmountText: '¥2,833.38',
        safeReimbursable: 0,
        safeReimbursableText: '¥0',
        constrained: true,
        estimatedTaxSaving: null,
        estimatedTaxSavingText: '',
        taxSavingNote: '',
        detailText: '本月垫付 1 笔，共 ¥2,833.38；累计未报销 ¥2,833.38。',
        benefitText: '现金需优先保障经营储备，当前可安全报销 ¥0，剩余 ¥2,833.38 建议待回款后处理。',
        tone: 'warn',
      },
    },
    taxSafety: [
      {
        key: 'vat',
        applicable: true,
        label: '2026-Q4 季度小规模免税线',
        caption: '本季累计销售额 / 免税线',
        value: 8297.03,
        threshold: 300000,
        usedPct: 2.8,
        progressPct: 3,
        valueText: '¥8,297.03 / ¥300,000（2.8%）',
        tone: 'good',
        tip: '当前位于免税安全区，还剩 ¥291,703 免税额度。',
      },
      {
        key: 'incomeTaxTier',
        applicable: true,
        label: '年度小微企业低税档（5%）',
        caption: '按年累计应纳税所得额估算',
        value: 0,
        threshold: 3000000,
        usedPct: 0,
        progressPct: 0,
        valueText: '¥0 / ¥3,000,000（0%）',
        tone: 'good',
        tip: '当前位于小微企业低税负安全区，年内暂无跳档压力。',
      },
      {
        key: 'publicPrivate',
        applicable: true,
        label: '公私往来安全灯',
        caption: '资产负债表 1221 其他应收款',
        value: 0,
        threshold: null,
        usedPct: null,
        progressPct: null,
        valueText: '股东/个人往来其他应收款 ¥0',
        tone: 'good',
        tip: '公私边界清晰，无年底按 20% 视同分红补税风险。',
      },
    ],
    topSpending: {
      items: [
        {
          category: '人力成本',
          amount: 5460.52,
          amountText: '¥5,460.52',
          sharePct: 58.8,
          shareText: '58.8%',
          barPct: 59,
        },
        {
          category: '办公费',
          amount: 1242.04,
          amountText: '¥1,242.04',
          sharePct: 13.4,
          shareText: '13.4%',
          barPct: 13,
        },
      ],
      emptyText: '本月暂无费用支出记录。',
    },
    reminders: [
      {
        priority: 'P1',
        title: '补齐票据降低 ¥3,800 调增',
        detail: '年度汇算前补全合规发票。',
        impact: '减少所得税风险',
        route: '/todo',
        routeLabel: '去处理',
      },
      {
        priority: 'P1',
        title: '关注回款与现金储备',
        detail: '优先跟进应收回款，待现金充裕后再报销垫付。',
        impact: '保障现金安全',
        route: '/ledger',
        routeLabel: '查账本',
      },
    ],
  }
}

function buildSampleReport(): CfoDiagnosisReport {
  return {
    month: '2026-10',
    healthRating: 'attention',
    healthLabel: '需重点关注',
    headline: '本月净亏损 ¥995.01，期末现金 ¥12,984.58',
    executiveSummary: '2026-10 营业收入 ¥8,297.03、费用 ¥9,292.04，经营净现金流 -¥6,062.04。',
    diagnosis: '2026-10 营业收入 ¥8,297.03。',
    keyMetrics: [
      { label: '本月净利率', value: '-12.0%', trend: 'down', comment: '净利润 -¥995.01' },
      { label: '现金跑道', value: '1.4个月', trend: 'stable', comment: '期末现金 ¥12,985' },
      { label: '季度免税进度', value: '2.8%', trend: 'stable', comment: '剩余免税额度 ¥291,703' },
      { label: '税务调增风险', value: '¥3,800', trend: 'warning', comment: '需票支出合规率 50.0%' },
    ],
    profitAnalysis: {
      summary: '本月收入 ¥8,297.03（较上月 +¥8,297.03），净利润 -¥995.01。',
      highlights: ['主要支出项：「人力成本」¥5,460.52（58.8%）'],
    },
    cashFlowInsight: {
      summary: '期末货币资金 ¥12,984.58，经营净现金流 -¥6,062.04。',
      highlights: ['截至 2026-10-31 往后 60 天预测稳健'],
    },
    workingCapitalAndAdvances: {
      summary: '期末应收 ¥14,137.00，累计未报销垫付 ¥2,833.38。',
      highlights: ['扣除安全储备后建议待回款后报销'],
    },
    taxAndCompliance: {
      summary: '截至期末本季累计销售额 ¥8,297.03，潜在纳税调增 ¥3,800.00。',
      highlights: ['需票支出合规率 50.0%（1/2 笔）'],
    },
    actionPlan: [
      {
        priority: 'P1',
        title: '补齐票据降低 ¥3,800 调增',
        detail: '年度汇算前补全合规发票。',
        impact: '减少所得税风险',
        route: '/todo',
        routeLabel: '去处理',
      },
      {
        priority: 'P1',
        title: '关注回款与现金储备',
        detail: '优先跟进应收回款，待现金充裕后再报销垫付。',
        impact: '保障现金安全',
        route: '/ledger',
        routeLabel: '查账本',
      },
    ],
    urgentActions: ['补齐票据降低 ¥3,800 调增'],
    disclaimer: '以上分析仅供参考。',
    generatedAt: '2026-12-22T06:03:00+00:00',
    cached: true,
    isStale: false,
    source: 'deterministic_fallback',
    bossView: buildBossView(),
    facts: {
      profitStructure: {
        revenue: 8297.03,
        fixedCost: 8050,
        variableCost: 1242.04,
        fixedCostRatioPct: 86.6,
        breakevenRevenue: 9467.21,
      },
      attribution: {
        bridgeSteps: [
          { label: '当期账面净利润', amount: -995.01, type: 'profit', explanation: '账面净利' },
          { label: '减：客户应收账款占用', amount: -11614.1, type: 'sub', explanation: '应收占用' },
          { label: '加：应付账款暂缓支付', amount: 2400, type: 'add', explanation: '应付留存' },
          { name: '兼容旧缓存name字段', amount: 4147.07, type: 'add', explanation: '其他调节' },
          { label: '当期实际现金净变动', amount: -6062.04, type: 'cash', explanation: '净变动' },
        ],
      },
      workingCapital: {
        ar: { total: 14137 },
        ap: { total: 0 },
        safeTaxFreeReimbursementHeadroom: 0,
        reimbursementConstrainedByCash: true,
      },
      taxAndCompliance: {
        vat: { taxpayerType: 'small_scale', quarter: '2026-Q4', usedPct: 2.8, remainingQuota: 291702.97 },
      },
    },
  }
}

describe('CfoReportModal', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    imageMock.saveElementImage.mockResolvedValue(undefined)
  })

  it('renders boss one-pager by default and keeps deep diagnosis collapsed until expanded', async () => {
    pushMock.mockClear()
    const wrapper = mount(CfoReportModal, {
      props: {
        show: true,
        month: '2026-10',
        report: buildSampleReport(),
        loading: false,
        pdfLoading: false,
      },
    })

    const text = wrapper.text()
    // 默认展示老板一页纸五模块
    expect(text).toContain('钱真赚了多少？手头还剩多少活钱？')
    expect(text).toContain('两笔最容易忘的钱')
    expect(text).toContain('税负安全进度条')
    expect(text).toContain('本月钱主要花哪去了？（Top 3）')
    expect(text).toContain('主办会计给你的 2 条下月提醒')
    expect(text).toContain('账期已关账 · 暂无逾期申报')
    expect(text).toContain('¥14,359.07')
    expect(text).toContain('一句话说明：')
    expect(text).toContain('较经营净利润少 ¥5,067.03')
    expect(wrapper.findAll('.boss-kpi-card')).toHaveLength(4)
    expect(wrapper.find('.boss-track-fill').attributes('style')).toContain('width: 3%')

    // 深度诊断默认收起
    expect(wrapper.find('.cfo-deep-panel').exists()).toBe(false)
    expect(text).not.toContain('盈利归因与成本结构')
    expect(text).not.toContain('完整优先行动清单')

    // 点击展开后才显示利现桥、成本结构与完整行动清单
    const expandBtn = wrapper.find('.cfo-deep-toggle-row button')
    expect(expandBtn.exists()).toBe(true)
    expect(expandBtn.text()).toContain('展开深度诊断')
    await expandBtn.trigger('click')
    await flushPromises()
    const expandedText = wrapper.text()
    expect(wrapper.find('.cfo-deep-panel').exists()).toBe(true)
    expect(expandedText).toContain('盈利归因与成本结构')
    expect(expandedText).toContain('完整优先行动清单')
    expect(expandedText).toContain('固定开支 86.6%（¥8,050.00）')
    expect(expandedText).toContain('月度盈亏平衡线 ¥9,467.21')
    expect(expandedText).toContain('达成 87.6%')

    const chips = wrapper.findAll('.cfo-bridge-chip')
    expect(chips).toHaveLength(5)
    expect(chips[0].text()).toBe('当期账面净利润：-¥995.01')
    expect(chips[1].text()).toBe('减：客户应收账款占用：-¥11,614.10')
    expect(chips[4].text()).toBe('当期实际现金净变动：-¥6,062.04')
    expect(expandedText).not.toContain('¥-')

    // 点击税务调增 KPI 卡片直达 /todo
    const kpis = wrapper.findAll('.cfo-kpi-card')
    await kpis[3].trigger('click')
    expect(pushMock).toHaveBeenCalledWith('/todo')
  })

  it('saves only the boss one-pager as one PNG without internal pipeline wording', async () => {
    let snapshot: { capturing: boolean; header: string; content: string } | null = null
    imageMock.saveElementImage.mockImplementation(async (node: HTMLElement, filename: string) => {
      snapshot = {
        capturing: node.classList.contains('is-capturing'),
        header: node.querySelector('.cfo-capture-header')?.textContent || '',
        content: node.textContent || '',
      }
      expect(filename).toBe('CFO经营简报_2026-10.png')
    })

    const wrapper = mount(CfoReportModal, {
      props: {
        show: true,
        month: '2026-10',
        report: { ...buildSampleReport(), aiPending: true },
        loading: false,
        pdfLoading: false,
      },
    })

    const saveButton = wrapper
      .findAll('button')
      .find(btn => btn.text().includes('保存为图片'))
    expect(saveButton).toBeTruthy()
    await saveButton!.trigger('click')
    await flushPromises()

    expect(imageMock.saveElementImage).toHaveBeenCalledTimes(1)
    expect(snapshot).not.toBeNull()
    expect(snapshot!.capturing).toBe(true)
    expect(snapshot!.header).toContain('2026-10 月度经营简报')
    expect(snapshot!.header).toContain('SoloBooks · 老板经营月报')
    expect(snapshot!.header).not.toContain('确定性事实简报')
    expect(snapshot!.header).not.toContain('AI 深度解读生成中')
    expect(snapshot!.content).toContain('钱真赚了多少？手头还剩多少活钱？')
    expect(snapshot!.content).toContain('两笔最容易忘的钱')
    expect(snapshot!.content).toContain('税负安全进度条')
    expect(snapshot!.content).toContain('主办会计给你的 2 条下月提醒')
    expect(snapshot!.content).not.toContain('完整优先行动清单')
    expect(snapshot!.content).not.toContain('盈利归因与成本结构')
    expect(messageMock.success).toHaveBeenCalledWith('CFO 简报图片已保存')
    expect(wrapper.find('.cfo-report-capture').classes()).not.toContain('is-capturing')
  })

  it('shows background AI upgrade state while aiPending is true', () => {
    const wrapper = mount(CfoReportModal, {
      props: {
        show: true,
        month: '2026-10',
        report: { ...buildSampleReport(), aiPending: true },
        loading: false,
        pdfLoading: false,
      },
    })
    expect(wrapper.text()).toContain('AI 深度解读生成中…')
  })
})
