<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NCard, NSpin, useMessage, NSelect, NButton, NRadioGroup, NRadioButton } from 'naive-ui'
import { useEntryStore } from '@/stores/entry'
import { useWorkspaceViewStore } from '@/stores/workspaceView'
import { getIncomeStatement } from '@/api/report'
import { formatMoney, formatAmountPlain, getCurrentMonth } from '@/utils/format'
import type {
  BossIncomeBreakdown,
  BossIncomeBreakdownItem,
  IncomeStatementBasis,
  IncomeStatementResponse,
  IncomeStatementRow,
  IncomeStatementViewMode,
} from '@/api/types'
import ReportScopeNote from '@/components/business/ReportScopeNote.vue'
import ProStatementHeader from '@/components/business/ProStatementHeader.vue'
import { SoloEmpty } from '@/components/ui'

// 双视图分流（统一跟随全局 useWorkspaceViewStore）：
// - 老板视图「赚亏明细」：去掉会计横幅与黑话，直接呈现盈利漏斗 + 按业务分类的收支拆解 + 环比 + 底部轻量税务提醒
// - 会计视图「利润表」：保留小企业会计准则全量 32 行法定报表结构与口径说明
const route = useRoute()
const router = useRouter()
const message = useMessage()
const entryStore = useEntryStore()
const viewStore = useWorkspaceViewStore()

const requestedMonth = String(route.query.month || '')
const hasRequestedMonth = /^\d{4}-(0[1-9]|1[0-2])$/.test(requestedMonth)
const month = ref(hasRequestedMonth ? requestedMonth : getCurrentMonth())
const viewMode = ref<IncomeStatementViewMode>('summary')
const basis = ref<IncomeStatementBasis>('posting')
const loading = ref(false)
const result = ref<IncomeStatementResponse | null>(null)

const isBossView = computed(() => viewStore.isBoss)

const bossModeOptions = [
  { label: '月度', value: 'summary' },
  { label: '季度', value: 'quarterly' },
]

const accountingModeOptions = [
  { label: '总表', value: 'summary' },
  { label: '季报', value: 'quarterly' },
]

const basisOptions: { label: string; value: IncomeStatementBasis }[] = [
  { label: '法定口径', value: 'posting' },
  { label: '按业务日期', value: 'business' },
]

const backfillImpact = computed(() => result.value?.backfillImpact || null)

function toggleBasis() {
  basis.value = basis.value === 'posting' ? 'business' : 'posting'
  load()
}

function switchToAccountingView() {
  viewStore.setMode('accounting')
}

const monthOptions = computed(() => {
  const options: { label: string; value: string }[] = []
  const now = new Date()
  for (let i = 0; i < 12; i++) {
    const d = new Date(now.getFullYear(), now.getMonth() - i, 1)
    const val = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
    const label = `${d.getFullYear()}年${d.getMonth() + 1}月`
    options.push({ label, value: val })
  }
  return options
})

const displayPeriod = computed(() => {
  const [year, monthValue] = month.value.split('-')
  return `${year}年${Number(monthValue)}月`
})

const proPeriodText = computed(() => {
  const [year, monthValue] = month.value.split('-').map(Number)
  if (viewMode.value === 'quarterly') {
    return `${year}年第${Math.floor((monthValue - 1) / 3) + 1}季度`
  }
  return `${year}年${monthValue}月`
})

const vatSummary = computed(() => result.value?.vatSummary || null)

// 兜底：若旧版后端或测试 mock 未返回 bossBreakdown，从 rows/totals 推导出基础汇总
const bossBreakdown = computed<BossIncomeBreakdown | null>(() => {
  if (!result.value) return null
  if (result.value.bossBreakdown) return result.value.bossBreakdown

  const primaryKey = viewMode.value === 'summary' ? 'current' : 'ytd'
  const findVal = (key: string, col: string) => {
    const row = result.value?.rows.find(r => r.key === key)
    return row ? (row.values[col] || 0) : 0
  }

  const revenue = findVal('operating_revenue', primaryKey)
  const otherIncome = findVal('investment_income', primaryKey) + findVal('nonoperating_income', primaryKey)
  const directCost = findVal('operating_cost', primaryKey)
  const grossProfit = revenue - directCost
  const operatingExpense =
    findVal('selling_expenses', primaryKey) +
    findVal('admin_expenses', primaryKey) +
    findVal('finance_expenses', primaryKey)
  const taxExpense = findVal('tax_surcharges', primaryKey) + findVal('income_tax_expense', primaryKey)
  const nonOperatingExpense = findVal('nonoperating_expense', primaryKey)
  const expenseAndTax = operatingExpense + taxExpense + nonOperatingExpense
  const netProfit = result.value.totals.netProfit?.[primaryKey] ?? (revenue + otherIncome - directCost - expenseAndTax)

  const ytdRevenue = findVal('operating_revenue', 'ytd')
  const ytdOtherIncome = findVal('investment_income', 'ytd') + findVal('nonoperating_income', 'ytd')
  const ytdDirectCost = findVal('operating_cost', 'ytd')
  const ytdGrossProfit = ytdRevenue - ytdDirectCost
  const ytdOperatingExpense =
    findVal('selling_expenses', 'ytd') +
    findVal('admin_expenses', 'ytd') +
    findVal('finance_expenses', 'ytd')
  const ytdTaxExpense = findVal('tax_surcharges', 'ytd') + findVal('income_tax_expense', 'ytd')
  const ytdExpenseAndTax = ytdOperatingExpense + ytdTaxExpense + findVal('nonoperating_expense', 'ytd')
  const ytdNetProfit = result.value.totals.netProfit?.ytd ?? 0

  return {
    compareMonth: '',
    summary: {
      revenue,
      otherIncome,
      totalIncome: revenue + otherIncome,
      directCost,
      grossProfit,
      grossMarginPercent: revenue > 0 ? Number(((grossProfit / revenue) * 100).toFixed(1)) : null,
      operatingExpense,
      taxExpense,
      nonOperatingExpense,
      expenseAndTax,
      totalExpense: directCost + expenseAndTax,
      netProfit,
      netMarginPercent: revenue > 0 ? Number(((netProfit / revenue) * 100).toFixed(1)) : null,
      hasDirectCost: directCost !== 0 || ytdDirectCost !== 0,
      prevRevenue: 0,
      prevDirectCost: 0,
      prevGrossProfit: 0,
      prevExpenseAndTax: 0,
      prevTotalExpense: 0,
      prevNetProfit: 0,
      revenueChangePercent: null,
      expenseChangePercent: null,
      netProfitChangePercent: null,
      ytdRevenue,
      ytdOtherIncome,
      ytdDirectCost,
      ytdGrossProfit,
      ytdOperatingExpense,
      ytdTaxExpense,
      ytdExpenseAndTax,
      ytdTotalExpense: ytdDirectCost + ytdExpenseAndTax,
      ytdNetProfit,
    },
    groups: {
      income: [],
      directCost: [],
      operatingExpense: [],
      taxAndOther: [],
    },
  }
})

const bossSummary = computed(() => bossBreakdown.value?.summary || null)
const bossGroups = computed(() => bossBreakdown.value?.groups || null)

const compareMonthLabel = computed(() => {
  const cm = bossBreakdown.value?.compareMonth
  if (!cm || !cm.includes('-')) return '上月'
  const [, m] = cm.split('-')
  return `${Number(m)}月`
})

const hasAnyBossItems = computed(() => {
  if (!bossGroups.value) return false
  return (
    bossGroups.value.income.length > 0 ||
    bossGroups.value.directCost.length > 0 ||
    bossGroups.value.operatingExpense.length > 0 ||
    bossGroups.value.taxAndOther.length > 0
  )
})

function formatSignedMoney(value: number) {
  if (value > 0) return `+${formatMoney(value)}`
  return formatMoney(value)
}

function formatChangePill(pct: number | null | undefined) {
  if (pct === null || pct === undefined || Number.isNaN(pct)) return null
  const rounded = Number(pct).toFixed(1)
  if (pct > 0) return `+${rounded}%`
  return `${rounded}%`
}

function changePillClass(pct: number | null | undefined, inverse = false) {
  if (pct === null || pct === undefined || pct === 0) return 'neutral'
  const isPositive = inverse ? pct < 0 : pct > 0
  return isPositive ? 'up' : 'down'
}

function formatPercent(val: number | null | undefined) {
  if (val === null || val === undefined || Number.isNaN(val)) return null
  return `${Number(val).toFixed(1)}%`
}

function barWidth(sharePercent: number) {
  const clamped = Math.max(0, Math.min(100, Number(sharePercent || 0)))
  return `${clamped}%`
}

function rowLabel(row: IncomeStatementRow) {
  return row.label.trim()
}

function rowPadding(row: IncomeStatementRow) {
  return `${row.level * 18}px`
}

const ROW_ACCOUNT_MAP: Record<string, { code: string; name: string }> = {
  operating_revenue: { code: '5001', name: '主营业务收入' },
  operating_cost: { code: '5401', name: '主营业务成本' },
  tax_surcharges: { code: '5403', name: '税金及附加' },
  selling_expenses: { code: '5601', name: '销售费用' },
  advertising_expense: { code: '5601015', name: '广告费和宣传费' },
  admin_expenses: { code: '5602', name: '管理费用' },
  business_entertainment: { code: '5602002', name: '业务招待费' },
  research_expense: { code: '4301', name: '研发支出' },
  finance_expenses: { code: '5603', name: '财务费用' },
  interest_expense: { code: '5603001', name: '利息费用/手续费' },
  nonoperating_income: { code: '5301', name: '营业外收入' },
}

function getDrillDownAccount(row: IncomeStatementRow) {
  return ROW_ACCOUNT_MAP[row.key]
}

function drillDown(row: IncomeStatementRow) {
  const acc = getDrillDownAccount(row)
  if (!acc) return
  router.push({
    path: '/reports/sub-ledger',
    query: {
      account_code: acc.code,
      account_name: acc.name,
      month: month.value,
      from: 'income-statement',
    },
  })
}

function drillDownBossItem(item: BossIncomeBreakdownItem) {
  if (!item.accountCode) return
  router.push({
    path: '/reports/sub-ledger',
    query: {
      account_code: item.accountCode,
      account_name: item.accountName || item.name,
      month: month.value,
      from: 'income-statement',
    },
  })
}

function goArchiveChecklist() {
  router.push({ path: '/reports/archive-checklist', query: { month: month.value } })
}

function handleMonthChange() {
  router.replace({ query: { ...route.query, month: month.value } })
  load()
}

function handleBack() {
  router.push({ path: '/reports', query: { month: month.value } })
}

async function load() {
  loading.value = true
  try {
    if (entryStore.activeEntries.length === 0) {
      await entryStore.fetchEntries()
    }
    result.value = await getIncomeStatement(
      month.value,
      viewMode.value,
      basis.value,
    )
  } catch {
    message.error('加载利润表失败')
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="report-container">
    <!-- ==================== 老板视图：赚亏明细 ==================== -->
    <template v-if="isBossView">
      <div class="report-header boss-income-header">
        <div class="report-header-left">
          <NButton text class="report-back-btn" @click="handleBack">
            <template #icon><i class="ri-arrow-left-line" /></template>
            返回经营概览
          </NButton>
          <div class="report-title-section">
            <h2 data-testid="boss-income-title">赚亏明细</h2>
            <p class="report-subtitle boss-subtitle">看清每笔钱怎么赚进来、花去哪儿，最终落袋多少</p>
          </div>
        </div>
        <div class="report-header-right income-header-actions">
          <NRadioGroup
            v-model:value="viewMode"
            size="small"
            data-testid="boss-viewmode-toggle"
            @update:value="load"
          >
            <NRadioButton
              v-for="opt in bossModeOptions"
              :key="opt.value"
              :value="opt.value"
            >
              {{ opt.label }}
            </NRadioButton>
          </NRadioGroup>
          <NSelect
            v-model:value="month"
            :options="monthOptions"
            size="small"
            style="width: 136px;"
            @update:value="handleMonthChange"
          />
        </div>
      </div>

      <!-- 仅当本期存在跨期补记或已切到按业务日期时，轻量展示口径切换条 -->
      <div
        v-if="(backfillImpact && backfillImpact.count > 0) || basis === 'business'"
        class="backfill-impact-strip"
        data-testid="backfill-impact-strip"
      >
        <i class="ri-information-line" />
        <span class="backfill-impact-copy">
          <template v-if="backfillImpact && backfillImpact.count > 0">
            本期有 <strong>{{ backfillImpact.count }}</strong> 笔（{{ formatMoney(backfillImpact.amount) }}）补记自
            <template v-for="(p, i) in backfillImpact.periods" :key="p.originalPeriod">
              {{ i ? '、' : '' }}{{ p.originalPeriod }}
            </template>
            ，当前按{{ basis === 'business' ? '业务实际发生日期' : '记账期间' }}统计。
          </template>
          <template v-else>
            当前正按业务实际发生日期查看，与记账期间口径可能存在跨月差异。
          </template>
        </span>
        <NButton text type="primary" size="tiny" @click="toggleBasis">
          {{ basis === 'posting' ? '按业务日期看看' : '切回记账期间' }}
        </NButton>
      </div>

      <NSpin :show="loading">
        <template v-if="result && bossSummary && bossGroups">
          <!-- 1. 自适应盈利漏斗总览卡 -->
          <NCard :bordered="false" class="report-card boss-funnel-card mb-4" data-testid="boss-funnel-card">
            <div class="funnel-head">
              <div class="funnel-title">
                <i class="ri-funds-box-line" />
                <span>盈利概览（{{ displayPeriod }} · {{ viewMode === 'summary' ? '本月' : '本年累计' }}）</span>
              </div>
              <span class="funnel-meta">单位：元</span>
            </div>

            <!-- 4 步漏斗：存在直接成本时（收入 -> 毛利 -> 日常费用与税 -> 落袋净赚） -->
            <div
              v-if="bossSummary.hasDirectCost"
              class="funnel-grid funnel-grid-4"
              data-testid="funnel-4-stage"
            >
              <div class="funnel-card">
                <div class="funnel-card-top">
                  <span class="funnel-badge income">营业收入</span>
                  <span
                    v-if="viewMode === 'summary' && formatChangePill(bossSummary.revenueChangePercent)"
                    class="mom-pill"
                    :class="changePillClass(bossSummary.revenueChangePercent)"
                  >
                    较{{ compareMonthLabel }} {{ formatChangePill(bossSummary.revenueChangePercent) }}
                  </span>
                </div>
                <div class="funnel-num" :class="bossSummary.revenue > 0 ? 'income' : ''">
                  {{ formatMoney(bossSummary.revenue) }}
                </div>
                <div class="funnel-sub">
                  本年累计 {{ formatMoney(bossSummary.ytdRevenue) }}
                </div>
              </div>

              <div class="funnel-card">
                <div class="funnel-card-top">
                  <span class="funnel-badge neutral">毛利</span>
                  <span v-if="formatPercent(bossSummary.grossMarginPercent)" class="margin-pill pos">
                    毛利率 {{ formatPercent(bossSummary.grossMarginPercent) }}
                  </span>
                </div>
                <div class="funnel-num">
                  {{ formatMoney(bossSummary.grossProfit) }}
                </div>
                <div class="funnel-sub">
                  扣直接成本 {{ formatMoney(bossSummary.directCost) }}
                </div>
              </div>

              <div class="funnel-card">
                <div class="funnel-card-top">
                  <span class="funnel-badge expense">日常费用与税</span>
                </div>
                <div class="funnel-num" :class="bossSummary.expenseAndTax > 0 ? 'expense' : ''">
                  {{ formatMoney(bossSummary.expenseAndTax) }}
                </div>
                <div class="funnel-sub">
                  本年累计 {{ formatMoney(bossSummary.ytdExpenseAndTax) }}
                </div>
              </div>

              <div
                class="funnel-card profit-card"
                :class="{ 'is-loss': bossSummary.netProfit < 0 }"
              >
                <div class="funnel-card-top">
                  <span class="funnel-badge profit">
                    {{ bossSummary.netProfit < 0 ? '本期净亏' : '落袋净赚' }}
                  </span>
                  <span
                    v-if="formatPercent(bossSummary.netMarginPercent)"
                    class="margin-pill"
                    :class="bossSummary.netProfit >= 0 ? 'pos' : 'neg'"
                  >
                    净利率 {{ formatPercent(bossSummary.netMarginPercent) }}
                  </span>
                </div>
                <div
                  class="funnel-num"
                  :class="bossSummary.netProfit > 0 ? 'income' : (bossSummary.netProfit < 0 ? 'expense' : '')"
                >
                  {{ formatSignedMoney(bossSummary.netProfit) }}
                </div>
                <div class="funnel-sub">
                  本年累计 {{ formatSignedMoney(bossSummary.ytdNetProfit) }}
                </div>
              </div>
            </div>

            <!-- 3 步漏斗：无直接成本的轻资产/服务型公司（营业收入 - 日常开支与税 = 落袋净赚） -->
            <div
              v-else
              class="funnel-steps-3"
              data-testid="funnel-3-stage"
            >
              <div class="funnel-card">
                <div class="funnel-card-top">
                  <span class="funnel-badge income">营业收入</span>
                  <span
                    v-if="viewMode === 'summary' && formatChangePill(bossSummary.revenueChangePercent)"
                    class="mom-pill"
                    :class="changePillClass(bossSummary.revenueChangePercent)"
                  >
                    较{{ compareMonthLabel }} {{ formatChangePill(bossSummary.revenueChangePercent) }}
                  </span>
                </div>
                <div class="funnel-num" :class="bossSummary.revenue > 0 ? 'income' : ''">
                  {{ formatMoney(bossSummary.revenue) }}
                </div>
                <div class="funnel-sub">
                  本年累计 {{ formatMoney(bossSummary.ytdRevenue) }}
                </div>
              </div>

              <div class="step-operator">
                <span class="operator-badge"><i class="ri-subtract-line" /></span>
              </div>

              <div class="funnel-card">
                <div class="funnel-card-top">
                  <span class="funnel-badge expense">日常开支与税</span>
                  <span
                    v-if="viewMode === 'summary' && formatChangePill(bossSummary.expenseChangePercent)"
                    class="mom-pill"
                    :class="changePillClass(bossSummary.expenseChangePercent, true)"
                  >
                    较{{ compareMonthLabel }} {{ formatChangePill(bossSummary.expenseChangePercent) }}
                  </span>
                </div>
                <div class="funnel-num" :class="bossSummary.expenseAndTax > 0 ? 'expense' : ''">
                  {{ formatMoney(bossSummary.expenseAndTax) }}
                </div>
                <div class="funnel-sub">
                  本年累计 {{ formatMoney(bossSummary.ytdExpenseAndTax) }}
                </div>
              </div>

              <div class="step-operator">
                <span class="operator-badge"><i class="ri-equal-line" /></span>
              </div>

              <div
                class="funnel-card profit-card"
                :class="{ 'is-loss': bossSummary.netProfit < 0 }"
              >
                <div class="funnel-card-top">
                  <span class="funnel-badge profit">
                    {{ bossSummary.netProfit < 0 ? '本期净亏' : '落袋净赚' }}
                  </span>
                  <span
                    v-if="formatPercent(bossSummary.netMarginPercent)"
                    class="margin-pill"
                    :class="bossSummary.netProfit >= 0 ? 'pos' : 'neg'"
                  >
                    净利率 {{ formatPercent(bossSummary.netMarginPercent) }}
                  </span>
                </div>
                <div
                  class="funnel-num"
                  :class="bossSummary.netProfit > 0 ? 'income' : (bossSummary.netProfit < 0 ? 'expense' : '')"
                >
                  {{ formatSignedMoney(bossSummary.netProfit) }}
                </div>
                <div class="funnel-sub">
                  本年累计 {{ formatSignedMoney(bossSummary.ytdNetProfit) }}
                </div>
              </div>
            </div>
          </NCard>

          <!-- 2. 收支明细拆解（按业务分类，告别 32 行法定黑话表） -->
          <NCard :bordered="false" class="report-card mb-4" data-testid="boss-breakdown-card">
            <div class="breakdown-head">
              <div>
                <h3 class="report-section-title mb-0">收支明细拆解</h3>
                <p class="breakdown-sub">
                  按实际业务分类汇总，点击任意项目可下钻查看对应明细账
                </p>
              </div>
              <span class="income-unit">单位：元</span>
            </div>

            <div v-if="!hasAnyBossItems" class="boss-empty-state" data-testid="boss-empty-breakdown">
              <SoloEmpty
                title="本期暂无已过账收支记录"
                description="记账并过账后，这里会自动按收入来源与开销类别拆解展示。"
                icon="ri-pie-chart-2-line"
              />
            </div>

            <div v-else class="report-table-wrapper boss-table-wrapper">
              <table class="report-table boss-breakdown-table">
                <thead>
                  <tr>
                    <th class="boss-item-col">业务项目</th>
                    <th class="boss-share-col">占比</th>
                    <template v-if="viewMode === 'summary'">
                      <th class="amount-head">本月金额</th>
                      <th class="mom-head">较{{ compareMonthLabel }}</th>
                      <th class="amount-head">本年累计</th>
                    </template>
                    <template v-else>
                      <th
                        v-for="column in result.columns"
                        :key="column.key"
                        class="amount-head"
                      >
                        {{ column.label }}
                      </th>
                    </template>
                  </tr>
                </thead>
                <tbody>
                  <!-- 分组一：钱从哪来 -->
                  <tr class="boss-group-row">
                    <td :colspan="viewMode === 'summary' ? 2 : 2">
                      <span class="group-dot income" />
                      <span class="group-title">一、钱从哪来（收入构成）</span>
                    </td>
                    <template v-if="viewMode === 'summary'">
                      <td class="amount-cell group-total income">
                        {{ formatMoney(bossSummary.totalIncome) }}
                      </td>
                      <td class="mom-cell">—</td>
                      <td class="amount-cell group-total">
                        {{ formatMoney(bossSummary.ytdRevenue + bossSummary.ytdOtherIncome) }}
                      </td>
                    </template>
                    <template v-else>
                      <td
                        v-for="(column, idx) in result.columns"
                        :key="column.key"
                        class="amount-cell group-total"
                      >
                        {{ idx === 0 ? formatMoney(bossSummary.totalIncome) : '' }}
                      </td>
                    </template>
                  </tr>
                  <tr v-if="bossGroups.income.length === 0" class="boss-empty-row">
                    <td :colspan="viewMode === 'summary' ? 5 : 2 + result.columns.length">
                      本期暂无收入入账
                    </td>
                  </tr>
                  <tr
                    v-for="item in bossGroups.income"
                    :key="item.key"
                    :class="{ 'clickable-row': Boolean(item.accountCode) }"
                    @click="item.accountCode ? drillDownBossItem(item) : undefined"
                  >
                    <td class="boss-item-cell">
                      <span class="boss-item-name">{{ item.name }}</span>
                      <span v-if="item.entryCount > 0" class="entry-count">{{ item.entryCount }} 笔</span>
                      <span v-if="item.accountCode" class="drill-tag">明细 ↗</span>
                    </td>
                    <td class="boss-share-cell">
                      <div class="share-bar-wrap">
                        <div class="share-bar-track">
                          <div class="share-bar-fill income" :style="{ width: barWidth(item.sharePercent) }" />
                        </div>
                        <span class="share-text">{{ Number(item.sharePercent).toFixed(0) }}%</span>
                      </div>
                    </td>
                    <template v-if="viewMode === 'summary'">
                      <td class="amount-cell income">{{ formatMoney(item.currentAmount) }}</td>
                      <td class="mom-cell">
                        <span
                          v-if="formatChangePill(item.changePercent)"
                          class="mom-pill"
                          :class="changePillClass(item.changePercent)"
                        >
                          {{ formatChangePill(item.changePercent) }}
                        </span>
                        <span v-else class="mom-dash">—</span>
                      </td>
                      <td class="amount-cell">{{ formatMoney(item.ytdAmount) }}</td>
                    </template>
                    <template v-else>
                      <td
                        v-for="column in result.columns"
                        :key="column.key"
                        class="amount-cell"
                      >
                        {{ formatMoney(item.values[column.key] || 0) }}
                      </td>
                    </template>
                  </tr>

                  <!-- 分组二 A：直接成本（仅当有直接成本时展示） -->
                  <template v-if="bossGroups.directCost.length > 0">
                    <tr class="boss-group-row">
                      <td colspan="2">
                        <span class="group-dot cost" />
                        <span class="group-title">二、直接业务成本</span>
                      </td>
                      <template v-if="viewMode === 'summary'">
                        <td class="amount-cell group-total expense">
                          {{ formatMoney(bossSummary.directCost) }}
                        </td>
                        <td class="mom-cell">—</td>
                        <td class="amount-cell group-total">
                          {{ formatMoney(bossSummary.ytdDirectCost) }}
                        </td>
                      </template>
                      <template v-else>
                        <td
                          v-for="(column, idx) in result.columns"
                          :key="column.key"
                          class="amount-cell group-total"
                        >
                          {{ idx === 0 ? formatMoney(bossSummary.directCost) : '' }}
                        </td>
                      </template>
                    </tr>
                    <tr
                      v-for="item in bossGroups.directCost"
                      :key="item.key"
                      :class="{ 'clickable-row': Boolean(item.accountCode) }"
                      @click="item.accountCode ? drillDownBossItem(item) : undefined"
                    >
                      <td class="boss-item-cell">
                        <span class="boss-item-name">{{ item.name }}</span>
                        <span v-if="item.entryCount > 0" class="entry-count">{{ item.entryCount }} 笔</span>
                        <span v-if="item.accountCode" class="drill-tag">明细 ↗</span>
                      </td>
                      <td class="boss-share-cell">
                        <div class="share-bar-wrap">
                          <div class="share-bar-track">
                            <div class="share-bar-fill cost" :style="{ width: barWidth(item.sharePercent) }" />
                          </div>
                          <span class="share-text">{{ Number(item.sharePercent).toFixed(0) }}%</span>
                        </div>
                      </td>
                      <template v-if="viewMode === 'summary'">
                        <td class="amount-cell">{{ formatMoney(item.currentAmount) }}</td>
                        <td class="mom-cell">
                          <span
                            v-if="formatChangePill(item.changePercent)"
                            class="mom-pill"
                            :class="changePillClass(item.changePercent, true)"
                          >
                            {{ formatChangePill(item.changePercent) }}
                          </span>
                          <span v-else class="mom-dash">—</span>
                        </td>
                        <td class="amount-cell">{{ formatMoney(item.ytdAmount) }}</td>
                      </template>
                      <template v-else>
                        <td
                          v-for="column in result.columns"
                          :key="column.key"
                          class="amount-cell"
                        >
                          {{ formatMoney(item.values[column.key] || 0) }}
                        </td>
                      </template>
                    </tr>
                  </template>

                  <!-- 分组二 B：钱花哪儿了（日常经营费用） -->
                  <tr class="boss-group-row">
                    <td colspan="2">
                      <span class="group-dot expense" />
                      <span class="group-title">
                        {{ bossGroups.directCost.length > 0 ? '三、钱花哪儿了（日常经营费用）' : '二、钱花哪儿了（日常经营费用）' }}
                      </span>
                    </td>
                    <template v-if="viewMode === 'summary'">
                      <td class="amount-cell group-total expense">
                        {{ formatMoney(bossSummary.operatingExpense) }}
                      </td>
                      <td class="mom-cell">—</td>
                      <td class="amount-cell group-total">
                        {{ formatMoney(bossSummary.ytdOperatingExpense) }}
                      </td>
                    </template>
                    <template v-else>
                      <td
                        v-for="(column, idx) in result.columns"
                        :key="column.key"
                        class="amount-cell group-total"
                      >
                        {{ idx === 0 ? formatMoney(bossSummary.operatingExpense) : '' }}
                      </td>
                    </template>
                  </tr>
                  <tr v-if="bossGroups.operatingExpense.length === 0" class="boss-empty-row">
                    <td :colspan="viewMode === 'summary' ? 5 : 2 + result.columns.length">
                      本期暂无日常费用支出
                    </td>
                  </tr>
                  <tr
                    v-for="item in bossGroups.operatingExpense"
                    :key="item.key"
                    :class="{ 'clickable-row': Boolean(item.accountCode) }"
                    @click="item.accountCode ? drillDownBossItem(item) : undefined"
                  >
                    <td class="boss-item-cell">
                      <span class="boss-item-name">{{ item.name }}</span>
                      <span v-if="item.entryCount > 0" class="entry-count">{{ item.entryCount }} 笔</span>
                      <span v-if="item.accountCode" class="drill-tag">明细 ↗</span>
                    </td>
                    <td class="boss-share-cell">
                      <div class="share-bar-wrap">
                        <div class="share-bar-track">
                          <div class="share-bar-fill expense" :style="{ width: barWidth(item.sharePercent) }" />
                        </div>
                        <span class="share-text">{{ Number(item.sharePercent).toFixed(0) }}%</span>
                      </div>
                    </td>
                    <template v-if="viewMode === 'summary'">
                      <td class="amount-cell">{{ formatMoney(item.currentAmount) }}</td>
                      <td class="mom-cell">
                        <span
                          v-if="formatChangePill(item.changePercent)"
                          class="mom-pill"
                          :class="changePillClass(item.changePercent, true)"
                        >
                          {{ formatChangePill(item.changePercent) }}
                        </span>
                        <span v-else class="mom-dash">—</span>
                      </td>
                      <td class="amount-cell">{{ formatMoney(item.ytdAmount) }}</td>
                    </template>
                    <template v-else>
                      <td
                        v-for="column in result.columns"
                        :key="column.key"
                        class="amount-cell"
                      >
                        {{ formatMoney(item.values[column.key] || 0) }}
                      </td>
                    </template>
                  </tr>

                  <!-- 分组三：税费与其他（仅当有发生额时展示） -->
                  <template v-if="bossGroups.taxAndOther.length > 0">
                    <tr class="boss-group-row">
                      <td colspan="2">
                        <span class="group-dot tax" />
                        <span class="group-title">
                          {{ bossGroups.directCost.length > 0 ? '四、税费与其他' : '三、税费与其他' }}
                        </span>
                      </td>
                      <template v-if="viewMode === 'summary'">
                        <td class="amount-cell group-total">
                          {{ formatMoney(bossSummary.taxExpense + bossSummary.nonOperatingExpense) }}
                        </td>
                        <td class="mom-cell">—</td>
                        <td class="amount-cell group-total">
                          {{ formatMoney(bossSummary.ytdTaxExpense) }}
                        </td>
                      </template>
                      <template v-else>
                        <td
                          v-for="(column, idx) in result.columns"
                          :key="column.key"
                          class="amount-cell group-total"
                        >
                          {{ idx === 0 ? formatMoney(bossSummary.taxExpense + bossSummary.nonOperatingExpense) : '' }}
                        </td>
                      </template>
                    </tr>
                    <tr
                      v-for="item in bossGroups.taxAndOther"
                      :key="item.key"
                      :class="{ 'clickable-row': Boolean(item.accountCode) }"
                      @click="item.accountCode ? drillDownBossItem(item) : undefined"
                    >
                      <td class="boss-item-cell">
                        <span class="boss-item-name">{{ item.name }}</span>
                        <span v-if="item.entryCount > 0" class="entry-count">{{ item.entryCount }} 笔</span>
                        <span v-if="item.accountCode" class="drill-tag">明细 ↗</span>
                      </td>
                      <td class="boss-share-cell">
                        <div class="share-bar-wrap">
                          <div class="share-bar-track">
                            <div class="share-bar-fill tax" :style="{ width: barWidth(item.sharePercent) }" />
                          </div>
                          <span class="share-text">{{ Number(item.sharePercent).toFixed(0) }}%</span>
                        </div>
                      </td>
                      <template v-if="viewMode === 'summary'">
                        <td class="amount-cell">{{ formatMoney(item.currentAmount) }}</td>
                        <td class="mom-cell">
                          <span
                            v-if="formatChangePill(item.changePercent)"
                            class="mom-pill"
                            :class="changePillClass(item.changePercent, true)"
                          >
                            {{ formatChangePill(item.changePercent) }}
                          </span>
                          <span v-else class="mom-dash">—</span>
                        </td>
                        <td class="amount-cell">{{ formatMoney(item.ytdAmount) }}</td>
                      </template>
                      <template v-else>
                        <td
                          v-for="column in result.columns"
                          :key="column.key"
                          class="amount-cell"
                        >
                          {{ formatMoney(item.values[column.key] || 0) }}
                        </td>
                      </template>
                    </tr>
                  </template>

                  <!-- 最终结余行 -->
                  <tr class="boss-net-row" data-testid="boss-net-row">
                    <td colspan="2">
                      <strong>
                        {{ viewMode === 'summary'
                          ? (bossSummary.netProfit < 0 ? '本月净亏' : '本月落袋净赚')
                          : (bossSummary.netProfit < 0 ? '本年累计净亏' : '本年累计净赚')
                        }}
                      </strong>
                    </td>
                    <template v-if="viewMode === 'summary'">
                      <td
                        class="amount-cell"
                        :class="bossSummary.netProfit > 0 ? 'income' : (bossSummary.netProfit < 0 ? 'expense' : '')"
                      >
                        {{ formatSignedMoney(bossSummary.netProfit) }}
                      </td>
                      <td class="mom-cell">
                        <span
                          v-if="formatChangePill(bossSummary.netProfitChangePercent)"
                          class="mom-pill"
                          :class="changePillClass(bossSummary.netProfitChangePercent)"
                        >
                          {{ formatChangePill(bossSummary.netProfitChangePercent) }}
                        </span>
                        <span v-else class="mom-dash">—</span>
                      </td>
                      <td
                        class="amount-cell"
                        :class="bossSummary.ytdNetProfit > 0 ? 'income' : (bossSummary.ytdNetProfit < 0 ? 'expense' : '')"
                      >
                        {{ formatSignedMoney(bossSummary.ytdNetProfit) }}
                      </td>
                    </template>
                    <template v-else>
                      <td
                        v-for="column in result.columns"
                        :key="column.key"
                        class="amount-cell"
                        :class="(result.totals.netProfit?.[column.key] || 0) > 0 ? 'income' : ((result.totals.netProfit?.[column.key] || 0) < 0 ? 'expense' : '')"
                      >
                        {{ formatSignedMoney(result.totals.netProfit?.[column.key] || 0) }}
                      </td>
                    </template>
                  </tr>
                </tbody>
              </table>
            </div>
          </NCard>

          <!-- 3. 底部轻量税务提醒（仅当存在待纳税调整时显示） -->
          <div
            v-if="vatSummary && vatSummary.pendingCitAdjustment > 0"
            class="boss-tax-reminder mb-4"
            data-testid="boss-tax-reminder"
          >
            <div class="tax-reminder-left">
              <i class="ri-alarm-warning-line" />
              <span>
                税务提醒：本年有 <strong>{{ vatSummary.pendingCitItems }}</strong> 项待纳税调整（共
                <strong>{{ formatMoney(vatSummary.pendingCitAdjustment) }}</strong>），补齐合规发票后可减少企业所得税。
              </span>
            </div>
            <NButton text type="primary" size="small" @click="goArchiveChecklist">
              去单据合规检查 →
            </NButton>
          </div>

          <!-- 4. 底部口径脚注 & 切至会计版法定利润表 -->
          <div class="boss-footer-bar" data-testid="boss-footer-bar">
            <span class="boss-footer-note">
              按已过账凭证统计，收入为不含税口径；仅供内部经营参考，正式报税请以法定利润表为准。
            </span>
            <NButton
              secondary
              type="primary"
              size="small"
              data-testid="switch-to-accounting-btn"
              @click="switchToAccountingView"
            >
              查看会计版法定利润表
            </NButton>
          </div>
        </template>
        <SoloEmpty
          v-else-if="!loading"
          title="本期没有收入和费用"
          description="记几笔账并过账后，这里会自动生成赚亏明细。"
          icon="ri-file-chart-line"
        />
      </NSpin>
    </template>

    <!-- ==================== 会计视图：小企业会计准则法定利润表 ==================== -->
    <template v-else>
      <ReportScopeNote
        :scope="basis === 'business'
          ? '管理口径：按业务发生日期归集，用于看清每月真实经营，不作为申报口径'
          : '本表由系统按已过账复式分录自动编制，用于内部经营分析与报税准备'"
      />
      <div
        v-if="backfillImpact && backfillImpact.count > 0"
        class="backfill-impact-strip"
        data-testid="backfill-impact-strip"
      >
        <i class="ri-information-line" />
        <span class="backfill-impact-copy">
          本期有 <strong>{{ backfillImpact.count }}</strong> 笔、金额
          <strong>{{ formatMoney(backfillImpact.amount) }}</strong> 的凭证补记自
          <template v-for="(p, i) in backfillImpact.periods" :key="p.originalPeriod">
            {{ i ? '、' : '' }}{{ p.originalPeriod }}（{{ p.count }} 笔）
          </template>
          ，原始单据日期仍保留在原月份。
        </span>
        <NButton text type="primary" size="tiny" @click="toggleBasis">
          {{ basis === 'posting' ? '按业务日期看看' : '回到法定口径' }}
        </NButton>
      </div>
      <div v-if="vatSummary" class="vat-summary-strip" data-testid="vat-summary-strip">
        <span class="vat-summary-item">
          不含税收入 <strong>{{ formatMoney(vatSummary.netSales) }}</strong>
        </span>
        <span class="vat-summary-divider" />
        <span class="vat-summary-item">
          已计提增值税 <strong>{{ formatMoney(vatSummary.vatAccrued) }}</strong>
        </span>
        <span class="vat-summary-divider" />
        <span class="vat-summary-item">
          待纳税调整
          <strong>{{ formatMoney(vatSummary.pendingCitAdjustment) }}</strong>
          <span v-if="vatSummary.pendingCitItems > 0" class="vat-summary-count">
            （{{ vatSummary.pendingCitItems }} 项，补票后可转回）
          </span>
        </span>
      </div>
      <div class="report-header">
        <div class="report-header-left">
          <NButton text class="report-back-btn" @click="handleBack">
            <template #icon><i class="ri-arrow-left-line" /></template>
            返回报表中心
          </NButton>
          <div class="report-title-section">
            <h2 data-testid="accounting-income-title">利润表</h2>
            <p class="report-subtitle">反映企业在特定期间的经营成果与利润形成结构</p>
          </div>
        </div>
        <div class="report-header-right income-header-actions">
          <NRadioGroup
            v-model:value="basis"
            size="small"
            @update:value="load"
          >
            <NRadioButton
              v-for="opt in basisOptions"
              :key="opt.value"
              :value="opt.value"
            >
              {{ opt.label }}
            </NRadioButton>
          </NRadioGroup>
          <NRadioGroup
            v-model:value="viewMode"
            size="small"
            @update:value="load"
          >
            <NRadioButton
              v-for="opt in accountingModeOptions"
              :key="opt.value"
              :value="opt.value"
            >
              {{ opt.label }}
            </NRadioButton>
          </NRadioGroup>
          <NSelect
            v-model:value="month"
            :options="monthOptions"
            size="small"
            style="width: 140px;"
            @update:value="handleMonthChange"
          />
        </div>
      </div>

      <NSpin :show="loading">
        <template v-if="result">
          <NCard :bordered="false" class="report-card" data-testid="accounting-income-table">
            <ProStatementHeader title="利润表" :period-text="proPeriodText" />
            <div class="report-table-wrapper income-table-wrapper">
              <table class="report-table income-table pro-income-table">
                <thead>
                  <tr>
                    <th class="rowno-col">行次</th>
                    <th class="item-col">项目</th>
                    <th
                      v-for="column in result.columns"
                      :key="column.key"
                      class="amount-head"
                    >
                      {{ column.label }}
                    </th>
                  </tr>
                </thead>
                <tbody>
                  <tr
                    v-for="(row, idx) in result.rows"
                    :key="row.key"
                    :class="{ 'subtotal-row': row.isSubtotal, 'clickable-row': Boolean(getDrillDownAccount(row)) }"
                    @click="getDrillDownAccount(row) ? drillDown(row) : undefined"
                  >
                    <td class="rowno-cell">{{ idx + 1 }}</td>
                    <td class="item-cell" :style="{ paddingLeft: rowPadding(row) }">
                      <span :class="{ 'account-link': Boolean(getDrillDownAccount(row)) }">{{ rowLabel(row) }}</span>
                      <span v-if="getDrillDownAccount(row)" class="drill-tag">明细账 ↗</span>
                    </td>
                    <td
                      v-for="column in result.columns"
                      :key="column.key"
                      class="amount-cell"
                    >
                      {{ formatAmountPlain(row.values[column.key] || 0) }}
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
            <p class="pro-compiler-note">编制基础：小企业会计准则；金额单位：元。</p>
          </NCard>
        </template>
        <SoloEmpty
          v-else-if="!loading"
          title="本期没有收入和费用"
          description="利润表暂时是空的。记几笔账再回来看。"
          icon="ri-file-chart-line"
        />
      </NSpin>
    </template>
  </div>
</template>

<style scoped>
.mb-0 { margin-bottom: 0 !important; }
.mb-4 { margin-bottom: 16px; }

/* ── 公共头部与提示条 ── */
.income-header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  justify-content: flex-end;
}

.boss-income-header {
  align-items: flex-end;
}

.boss-subtitle {
  white-space: nowrap;
}

.backfill-impact-strip {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 12px;
  margin-bottom: 12px;
  border: 1px dashed var(--solo-warning, #a05c10);
  border-radius: 8px;
  background: var(--solo-warning-bg, #fff5e8);
  color: var(--solo-text-secondary);
  font-size: 12px;
  line-height: 1.7;
}

.backfill-impact-strip strong {
  font-weight: 600;
  color: var(--solo-warning, #a05c10);
}

.backfill-impact-copy {
  flex: 1 1 260px;
}

.vat-summary-strip {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding: 8px 12px;
  margin-bottom: 12px;
  border: 1px dashed rgba(128, 128, 128, 0.35);
  border-radius: 8px;
  font-size: 12px;
}

.vat-summary-strip strong {
  font-weight: 600;
  margin-left: 2px;
}

.vat-summary-count {
  opacity: 0.7;
}

.vat-summary-divider {
  width: 1px;
  height: 14px;
  background: rgba(128, 128, 128, 0.35);
}

/* ── 老板视图：自适应盈利漏斗总览卡 ── */
.boss-funnel-card {
  padding: 18px 22px;
  background: var(--solo-bg-card, #ffffff);
  border: 1px solid var(--solo-border-light, #edf0f4);
  border-radius: var(--solo-radius-lg, 12px);
  box-shadow: 0 1px 3px rgba(24, 34, 48, 0.03);
}

.funnel-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  margin-bottom: 16px;
  border-bottom: 1px solid var(--solo-border-light, #edf0f4);
  padding-bottom: 10px;
}

.funnel-title {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
  font-weight: 700;
  color: var(--solo-text-primary, #182230);
}

.funnel-title i {
  color: var(--solo-primary, #1747b0);
  font-size: 16px;
}

.funnel-meta {
  font-size: 12px;
  color: var(--solo-text-muted, #636e7c);
  white-space: nowrap;
}

.funnel-grid-4 {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px;
}

.funnel-steps-3 {
  display: flex;
  align-items: stretch;
  justify-content: space-between;
  gap: 14px;
}

.funnel-card {
  flex: 1;
  min-width: 0;
  padding: 14px 16px;
  background: #ffffff;
  border: 1px solid var(--solo-border, #dde3ea);
  border-radius: var(--solo-radius-md, 10px);
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 8px;
  transition: border-color 0.18s ease, box-shadow 0.18s ease;
}

.funnel-card:hover {
  border-color: #c7d2fe;
  box-shadow: 0 4px 12px rgba(23, 71, 176, 0.05);
}

.funnel-card.profit-card {
  background: var(--solo-bg-blue-soft, #edf3ff);
  border-color: rgba(23, 71, 176, 0.25);
}

.funnel-card.profit-card.is-loss {
  background: var(--solo-expense-bg, #fbeeee);
  border-color: rgba(189, 61, 61, 0.35);
}

.funnel-card-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.funnel-badge {
  display: inline-flex;
  align-items: center;
  font-size: 12px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 6px;
  line-height: 1.4;
  white-space: nowrap;
  flex-shrink: 0;
}

.funnel-badge.income {
  background: var(--solo-income-bg, #eaf7f1);
  color: var(--solo-income, #0f7354);
}

.funnel-badge.expense {
  background: var(--solo-expense-bg, #fbeeee);
  color: var(--solo-expense, #bd3d3d);
}

.funnel-badge.neutral {
  background: #f1f5f9;
  color: #334155;
}

.funnel-badge.profit {
  background: rgba(23, 71, 176, 0.12);
  color: var(--solo-primary, #1747b0);
}

.profit-card.is-loss .funnel-badge.profit {
  background: rgba(189, 61, 61, 0.14);
  color: var(--solo-expense, #bd3d3d);
}

.funnel-num {
  font-size: 24px;
  font-weight: 700;
  font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif;
  font-variant-numeric: tabular-nums;
  line-height: 1.25;
  letter-spacing: -0.5px;
  color: var(--solo-text-primary, #182230);
}

.funnel-sub {
  font-size: 12px;
  color: var(--solo-text-muted, #636e7c);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.step-operator {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.operator-badge {
  width: 26px;
  height: 26px;
  border-radius: 999px;
  background: #ffffff;
  border: 1px solid var(--solo-border, #dde3ea);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: var(--solo-text-secondary, #586474);
  font-size: 13px;
}

.margin-pill,
.mom-pill {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 7px;
  border-radius: 999px;
  line-height: 1.3;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}

.margin-pill.pos,
.mom-pill.up {
  background: var(--solo-income-bg, #eaf7f1);
  color: var(--solo-income, #0f7354);
}

.margin-pill.neg,
.mom-pill.down {
  background: var(--solo-expense-bg, #fbeeee);
  color: var(--solo-expense, #bd3d3d);
}

.mom-pill.neutral {
  background: #f1f5f9;
  color: var(--solo-text-muted, #636e7c);
}

.mom-dash {
  color: var(--solo-text-muted, #94a3b8);
  font-size: 12px;
}

/* ── 老板视图：收支明细拆解表 ── */
.breakdown-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-end;
  gap: 12px;
  margin-bottom: 14px;
}

.breakdown-sub {
  margin: 4px 0 0;
  font-size: 12px;
  color: var(--solo-text-muted, #636e7c);
}

.boss-empty-state {
  padding: 12px 0;
}

.boss-table-wrapper {
  overflow-x: auto;
}

.boss-breakdown-table {
  min-width: 640px;
}

.boss-item-col {
  min-width: 210px;
}

.boss-share-col {
  width: 140px;
}

.mom-head,
.mom-cell {
  text-align: right;
  width: 110px;
  white-space: nowrap;
}

.boss-group-row td {
  background: #f8fafc;
  font-weight: 600;
  color: var(--solo-text-primary, #182230);
  padding-top: 10px;
  padding-bottom: 10px;
}

.group-dot {
  display: inline-block;
  width: 8px;
  height: 8px;
  border-radius: 999px;
  margin-right: 8px;
  vertical-align: middle;
}

.group-dot.income { background: var(--solo-income, #0f7354); }
.group-dot.cost { background: #d97706; }
.group-dot.expense { background: var(--solo-expense, #bd3d3d); }
.group-dot.tax { background: #64748b; }

.group-title {
  font-size: 13px;
  vertical-align: middle;
}

.group-total {
  font-weight: 700;
}

.boss-empty-row td {
  color: var(--solo-text-muted, #94a3b8);
  font-size: 12px;
  padding-left: 24px;
}

.boss-item-cell {
  padding-left: 24px !important;
  color: var(--solo-text-primary, #182230);
  white-space: nowrap;
}

.boss-item-name {
  font-weight: 500;
}

.entry-count {
  margin-left: 8px;
  font-size: 11px;
  color: var(--solo-text-muted, #94a3b8);
}

.boss-share-cell {
  vertical-align: middle;
}

.share-bar-wrap {
  display: flex;
  align-items: center;
  gap: 8px;
}

.share-bar-track {
  flex: 1;
  height: 6px;
  background: #eef2f6;
  border-radius: 999px;
  overflow: hidden;
}

.share-bar-fill {
  height: 100%;
  border-radius: 999px;
  transition: width 0.25s ease;
}

.share-bar-fill.income { background: var(--solo-income, #0f7354); }
.share-bar-fill.cost { background: #d97706; }
.share-bar-fill.expense { background: #e05252; }
.share-bar-fill.tax { background: #64748b; }

.share-text {
  width: 34px;
  text-align: right;
  font-size: 12px;
  color: var(--solo-text-muted, #636e7c);
  font-variant-numeric: tabular-nums;
}

.boss-net-row td {
  background: var(--solo-bg-blue-soft, #edf3ff);
  font-weight: 700;
  font-size: 14px;
  color: var(--solo-text-primary, #182230);
  border-top: 2px solid rgba(23, 71, 176, 0.18);
  padding-top: 12px;
  padding-bottom: 12px;
}

/* ── 底部税务提醒与脚注 ── */
.boss-tax-reminder {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 12px 16px;
  background: var(--solo-warning-bg, #fff5e8);
  border: 1px solid rgba(160, 92, 16, 0.22);
  border-radius: 10px;
  font-size: 13px;
  color: var(--solo-text-secondary, #586474);
}

.tax-reminder-left {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.tax-reminder-left i {
  color: var(--solo-warning, #a05c10);
  font-size: 16px;
}

.tax-reminder-left strong {
  color: var(--solo-warning, #a05c10);
}

.boss-footer-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 12px 16px;
  background: #f8fafc;
  border: 1px solid var(--solo-border-light, #edf0f4);
  border-radius: 10px;
}

.boss-footer-note {
  font-size: 12px;
  color: var(--solo-text-muted, #636e7c);
}

/* ── 通用表格与会计视图样式 ── */
.income-unit {
  font-size: 12px;
  color: var(--solo-text-muted, #636e7c);
  white-space: nowrap;
}

.income-table-wrapper {
  overflow-x: auto;
}

.income-table {
  min-width: 680px;
}

.item-col {
  min-width: 280px;
}

.amount-head {
  text-align: right;
  min-width: 120px;
}

.item-cell {
  color: var(--solo-text-secondary, #586474);
  white-space: nowrap;
}

.subtotal-row td {
  font-weight: 750;
  color: var(--solo-text-primary, #182230);
  background: rgba(15, 23, 42, 0.025);
}

.income { color: var(--solo-income, #0f7354); }
.expense { color: var(--solo-expense, #bd3d3d); }

.clickable-row {
  cursor: pointer;
  transition: background-color 0.15s ease;
}

.clickable-row:hover {
  background: rgba(23, 71, 176, 0.045);
}

.account-link {
  font-weight: 500;
}

.drill-tag {
  margin-left: 8px;
  font-size: 11px;
  color: var(--solo-primary, #1747b0);
  opacity: 0;
  transition: opacity 0.15s ease;
}

.clickable-row:hover .drill-tag {
  opacity: 1;
}

.rowno-col,
.rowno-cell {
  width: 48px;
  text-align: center;
  color: var(--solo-text-muted, #636e7c);
  font-size: 12px;
}

.pro-income-table {
  min-width: 720px;
}

.pro-compiler-note {
  margin-top: 12px;
  font-size: 12px;
  color: var(--solo-text-muted, #636e7c);
  line-height: 1.6;
}

@media (max-width: 1024px) {
  .funnel-grid-4 {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 860px) {
  .funnel-steps-3 {
    flex-direction: column;
    align-items: stretch;
  }
  .step-operator {
    text-align: center;
  }
  .boss-subtitle {
    white-space: normal;
  }
}

@media (max-width: 640px) {
  .funnel-grid-4 {
    grid-template-columns: 1fr;
  }
  .income-header-actions {
    justify-content: flex-start;
    width: 100%;
  }
}
</style>
