<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
// 归集报表 / 项目利润。
//
// 本页三条不可让步的规则：
// 1. start/end **必填**（后端 routers/aggregation.py 的 Query 无 default，漏传 422）。
//    会计视图未选月份时查询按钮直接 disabled，不发请求；老板视图默认选定「本年至今」并自动加载。
// 2. 口径只取 posted 凭证（aggregation_service.py 的 JournalEntry.status == 'posted'），
//    与待归集清单（含草稿）天然不同。会计视图顶部常驻说明，老板视图底部轻提示。
// 3. 金额一律直用——已在 api/aggregation.ts 归一化为 number。组件层禁止 Number(x.amount) 兜底。
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  NAlert,
  NButton,
  NCard,
  NDatePicker,
  NDrawer,
  NDrawerContent,
  NInput,
  NRadioButton,
  NRadioGroup,
  NSpace,
  NSpin,
  NStatistic,
  NTag,
  NText,
  useMessage,
} from 'naive-ui'
import dayjs from 'dayjs'
import * as XLSX from 'xlsx'
import DimensionPicker from './_components/DimensionPicker.vue'
import { getAggregationReport, getMemberReportLines } from '@/api/aggregation'
import type { AggregationReportResponse } from '@/api/aggregation'
import type {
  AggregationBasis,
  AggregationReportItem,
  MemberReportLineItem,
  MemberReportLinesResponse,
} from '@/api/types'
import { useAggregationStore } from '@/stores/aggregation'
import { useWorkspaceViewStore } from '@/stores/workspaceView'
import { OCCUR_DATE_WARNING, REPORT_SCOPE_NOTE, errorText } from '@/utils/aggregation'
import { formatMoney } from '@/utils/format'
import { saveWorkbook } from '@/utils/export'
import { SoloEmpty, SoloButton } from '@/components/ui'

const store = useAggregationStore()
const message = useMessage()
const router = useRouter()
const route = useRoute()
const viewStore = useWorkspaceViewStore()

const isBoss = computed(() => viewStore.isBoss)
const pageTitle = computed(() => (isBoss.value ? '项目利润' : '归集报表'))
const pageSubtitle = computed(() => (isBoss.value
  ? '看清每个项目赚了多少、花了多少，哪些在拖后腿。'
  : '按维度汇总本期已过账凭证的归集结果；三态行数必须全部可见。'))

/** 后端 DEFAULT_SCOPE_PREFIXES。筛选留空即用它，UI 必须显示默认值 */
const DEFAULT_SCOPE_PREFIXES = '5,6'

const loading = ref(false)
/** 是否已经跑过一次查询。用于区分「还没查」与「查了但空」两种空态文案 */
const queried = ref(false)

/** 月份区间。value-format='yyyy-MM' 让 NDatePicker 直接给 YYYY-MM 字符串 */
const monthRange = ref<[string, string] | null>(null)
const activeShortcut = ref<'current' | 'last' | 'quarter' | 'year' | null>(null)

const applyMonthRange = computed<any>(() => monthRange.value)

function onMonthRangeUpdate(value: any): void {
  const pair = value as [string | null, string | null] | null
  monthRange.value = pair?.[0] && pair?.[1] ? [pair[0], pair[1]] : null
  activeShortcut.value = null
  if (isBoss.value && canQuery.value) {
    void load()
  }
}

const basis = ref<AggregationBasis>('period')
const scopePrefixes = ref('')

const report = ref<AggregationReportResponse | null>(null)

const dimensionId = computed(() => store.currentDimensionId)
const hasDimension = computed(() => Boolean(dimensionId.value))
const multipleDimensions = computed(() => store.dimensions.length > 1)
const currentDimensionName = computed(() => store.currentDimension?.name || report.value?.dimensionName || '项目')

/** 月份是必填项：没选齐就不让查，也不发请求 */
const canQuery = computed(() => hasDimension.value && Boolean(monthRange.value?.[0]) && Boolean(monthRange.value?.[1]))

const showOccurDateWarning = computed(() => basis.value === 'occurDate')
const effectiveScopePrefixes = computed(() => scopePrefixes.value.trim() || DEFAULT_SCOPE_PREFIXES)

const items = computed<AggregationReportItem[]>(() => report.value?.items ?? [])
const totals = computed(() => report.value?.totals ?? null)

/** 完全没有 posted 凭证行——与「查了但该维度没有任何归集」区分开 */
const isEmptyResult = computed(() => queried.value && (totals.value?.lineCount ?? 0) === 0)

// ===== 老板视角业务指标计算 =====
function itemRevenue(item: AggregationReportItem): number {
  return item.revenue ?? 0
}

function itemCost(item: AggregationReportItem): number {
  return item.cost ?? 0
}

function itemProfit(item: AggregationReportItem): number {
  if (item.profit !== undefined) return item.profit
  return itemRevenue(item) - itemCost(item)
}

function itemMargin(item: AggregationReportItem): number | null {
  if (item.marginPercent !== undefined) return item.marginPercent
  const rev = itemRevenue(item)
  if (rev <= 0) return null
  return Math.round((itemProfit(item) / rev) * 1000) / 10
}

const bossTotals = computed(() => {
  const t = totals.value
  const totalRevenue = t?.totalRevenue ?? items.value.reduce((sum, i) => sum + itemRevenue(i), 0)
  const totalCost = t?.totalCost ?? items.value.reduce((sum, i) => sum + itemCost(i), 0)
  const totalProfit = t?.totalProfit ?? (totalRevenue - totalCost)
  const profitMarginPercent = t?.profitMarginPercent !== undefined
    ? t.profitMarginPercent
    : (totalRevenue > 0 ? Math.round((totalProfit / totalRevenue) * 1000) / 10 : null)
  const unassignedRevenue = t?.unassignedRevenue ?? 0
  const unassignedCost = t?.unassignedCost ?? 0
  const unassignedLineCount = (t?.unallocatedLineCount ?? 0) + (t?.partialLineCount ?? 0)
  const profitableCount = t?.profitableCount ?? items.value.filter((i) => itemProfit(i) > 0).length
  const lossCount = t?.lossCount ?? items.value.filter((i) => itemProfit(i) < 0).length
  return {
    totalRevenue,
    totalCost,
    totalProfit,
    profitMarginPercent,
    unassignedRevenue,
    unassignedCost,
    unassignedLineCount,
    profitableCount,
    lossCount,
  }
})

// ===== 会计视角排序 =====
type SortField = 'allocatedAmount' | 'allocatedLineCount' | null
type SortOrder = 'asc' | 'desc'
const sortField = ref<SortField>(null)
const sortOrder = ref<SortOrder>('desc')

function toggleSort(field: 'allocatedAmount' | 'allocatedLineCount'): void {
  if (sortField.value === field) {
    sortOrder.value = sortOrder.value === 'asc' ? 'desc' : 'asc'
  } else {
    sortField.value = field
    sortOrder.value = 'desc'
  }
}

const displayItems = computed<AggregationReportItem[]>(() => {
  if (!sortField.value) return items.value
  const field = sortField.value
  const order = sortOrder.value
  return [...items.value].sort((a, b) => {
    const valA = a[field] ?? 0
    const valB = b[field] ?? 0
    return order === 'asc' ? valA - valB : valB - valA
  })
})

// ===== 老板视角排序（默认按净贡献从高到低） =====
type BossSortField = 'profit' | 'revenue' | 'cost' | 'marginPercent'
const bossSortField = ref<BossSortField>('profit')
const bossSortOrder = ref<SortOrder>('desc')

function toggleBossSort(field: BossSortField): void {
  if (bossSortField.value === field) {
    bossSortOrder.value = bossSortOrder.value === 'asc' ? 'desc' : 'asc'
  } else {
    bossSortField.value = field
    bossSortOrder.value = 'desc'
  }
}

const bossDisplayItems = computed<AggregationReportItem[]>(() => {
  const field = bossSortField.value
  const order = bossSortOrder.value
  return [...items.value].sort((a, b) => {
    let valA = 0
    let valB = 0
    if (field === 'profit') {
      valA = itemProfit(a)
      valB = itemProfit(b)
    } else if (field === 'revenue') {
      valA = itemRevenue(a)
      valB = itemRevenue(b)
    } else if (field === 'cost') {
      valA = itemCost(a)
      valB = itemCost(b)
    } else {
      valA = itemMargin(a) ?? -Infinity
      valB = itemMargin(b) ?? -Infinity
    }
    return order === 'asc' ? valA - valB : valB - valA
  })
})

const maxAbsProfit = computed(() => {
  const values = items.value.map((i) => Math.abs(itemProfit(i)))
  return Math.max(...values, 1)
})

function profitBarWidth(item: AggregationReportItem): string {
  const pct = Math.min(100, Math.round((Math.abs(itemProfit(item)) / maxAbsProfit.value) * 100))
  return `${Math.max(pct, itemProfit(item) === 0 ? 0 : 6)}%`
}

// ===== 单项目明细抽屉 =====
const drawerOpen = ref(false)
const drawerLoading = ref(false)
const activeMember = ref<AggregationReportItem | null>(null)
const memberDetail = ref<MemberReportLinesResponse | null>(null)
const drawerFilter = ref<'all' | 'income' | 'cost'>('all')

const filteredDrawerLines = computed<MemberReportLineItem[]>(() => {
  const list = memberDetail.value?.items ?? []
  if (drawerFilter.value === 'all') return list
  return list.filter((line) => line.nature === drawerFilter.value)
})

async function openMemberDrawer(item: AggregationReportItem): Promise<void> {
  const range = monthRange.value
  if (!dimensionId.value || !range?.[0] || !range?.[1]) return
  activeMember.value = item
  drawerFilter.value = 'all'
  drawerOpen.value = true
  drawerLoading.value = true
  memberDetail.value = null
  try {
    const res = await getMemberReportLines({
      dimensionId: dimensionId.value,
      memberId: item.memberId,
      start: range[0],
      end: range[1],
      basis: isBoss.value ? 'period' : basis.value,
      scopePrefixes: isBoss.value ? undefined : (scopePrefixes.value.trim() || undefined),
    })
    memberDetail.value = res
  } catch (err) {
    message.error(errorText(err))
  } finally {
    drawerLoading.value = false
  }
}

// ===== 查询与快捷时间 =====
async function load(): Promise<void> {
  const range = monthRange.value
  if (!dimensionId.value || !range?.[0] || !range?.[1]) return
  loading.value = true
  try {
    const res = await getAggregationReport({
      dimensionId: dimensionId.value,
      start: range[0],
      end: range[1],
      basis: isBoss.value ? 'period' : basis.value,
      scopePrefixes: isBoss.value ? undefined : (scopePrefixes.value.trim() || undefined),
    })
    report.value = res
    queried.value = true
  } catch (err) {
    report.value = null
    message.error(errorText(err))
  } finally {
    loading.value = false
  }
}

function query(): void {
  void load()
}

function buildShortcutRange(type: 'current' | 'last' | 'quarter' | 'year'): [string, string] {
  const now = dayjs()
  if (type === 'current') {
    const m = now.format('YYYY-MM')
    return [m, m]
  }
  if (type === 'last') {
    const m = now.subtract(1, 'month').format('YYYY-MM')
    return [m, m]
  }
  if (type === 'quarter') {
    return [now.subtract(2, 'month').format('YYYY-MM'), now.format('YYYY-MM')]
  }
  return [`${now.format('YYYY')}-01`, now.format('YYYY-MM')]
}

function setShortcut(type: 'current' | 'last' | 'quarter' | 'year'): void {
  activeShortcut.value = type
  monthRange.value = buildShortcutRange(type)
  if (canQuery.value) {
    void load()
  }
}

/** 下钻到待归集清单 */
function goToPending(): void {
  if (!dimensionId.value) return
  if (isBoss.value) viewStore.setMode('accounting')
  const range = monthRange.value
  router.push({
    path: '/aggregation/pending',
    query: {
      dimensionId: dimensionId.value,
      start: range?.[0],
      end: range?.[1],
      basis: basis.value,
    },
  })
}

function goBack(): void {
  router.push('/reports')
}

function switchToAccountingView(): void {
  viewStore.setMode('accounting')
}

/** 导出 Excel（区分老板版与会计版字段） */
function exportExcel(): void {
  if (!items.value.length || !report.value) return
  const dimName = report.value?.dimensionName || store.currentDimension?.name || '归集'
  const [s, e] = monthRange.value || ['', '']

  if (isBoss.value) {
    const header = ['项目编码', '项目名称', '状态', '项目收入', '项目支出', '净贡献', '利润率', '收入笔数', '支出笔数']
    const rows = bossDisplayItems.value.map((item) => [
      item.code || '-',
      item.name || '-',
      memberStatusLabel(item.status),
      itemRevenue(item),
      itemCost(item),
      itemProfit(item),
      formatMargin(itemMargin(item)),
      item.incomeCount ?? 0,
      item.costCount ?? 0,
    ])
    rows.push([
      '合　计',
      '-',
      '-',
      bossTotals.value.totalRevenue,
      bossTotals.value.totalCost,
      bossTotals.value.totalProfit,
      formatMargin(bossTotals.value.profitMarginPercent),
      items.value.reduce((sum, i) => sum + (i.incomeCount ?? 0), 0),
      items.value.reduce((sum, i) => sum + (i.costCount ?? 0), 0),
    ])
    const ws = XLSX.utils.aoa_to_sheet([header, ...rows])
    const wb = XLSX.utils.book_new()
    XLSX.utils.book_append_sheet(wb, ws, '项目利润')
    saveWorkbook(wb, `项目利润_${dimName}_${s}_${e}.xlsx`)
    message.success('已导出 Excel')
    return
  }

  const header = ['编码', '名称', '状态', '已归集金额', '归集行数', '占行金额']
  const rows = displayItems.value.map((item) => [
    item.code || '-',
    item.name || '-',
    memberStatusLabel(item.status),
    item.allocatedAmount,
    item.allocatedLineCount,
    shareText(item),
  ])

  rows.push([
    '合　计',
    '-',
    '-',
    totals.value?.allocatedAmount ?? 0,
    items.value.reduce((sum, item) => sum + item.allocatedLineCount, 0),
    '—',
  ])

  const ws = XLSX.utils.aoa_to_sheet([header, ...rows])
  const wb = XLSX.utils.book_new()
  XLSX.utils.book_append_sheet(wb, ws, '归集报表')
  saveWorkbook(wb, `归集报表_${dimName}_${s}_${e}.xlsx`)
  message.success('已导出 Excel')
}

/** 没建维度时给一条明确出路，而不是让用户对着一张空表猜下一步 */
async function goCreateDimension(): Promise<void> {
  if (isBoss.value) viewStore.setMode('accounting')
  await router.push('/aggregation/dimensions')
}

// ===== 展示辅助 =====
function memberStatusLabel(status: string): string {
  if (!status) return '—'
  const option = store.memberStatusOptions.find((item) => item.value === status)
  return option?.label ?? status
}

function memberStatusTagType(status: string): 'success' | 'warning' | 'info' | 'default' {
  if (status === 'active') return 'success'
  if (status === 'completed') return 'info'
  if (status === 'draft') return 'warning'
  return 'default'
}

function formatSignedMoney(value: number): string {
  if (value > 0) return `+${formatMoney(value)}`
  if (value < 0) return `-${formatMoney(Math.abs(value))}`
  return formatMoney(0)
}

function formatMargin(value: number | null): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  return `${value.toFixed(1)}%`
}

function formatLineCounts(item: AggregationReportItem): string {
  if (item.incomeCount !== undefined || item.costCount !== undefined) {
    return `${item.incomeCount ?? 0}收 · ${item.costCount ?? 0}支`
  }
  return `${item.allocatedLineCount} 笔`
}

/**
 * 该成员的已归集金额占本期行金额合计的百分比（会计视图）。
 * ⚠️ 除零保护：totals.lineAmount 是带符号的合计，为 0 时一律显示 '—'。
 */
function sharePercent(item: AggregationReportItem): number | null {
  const base = totals.value?.lineAmount ?? 0
  if (!base) return null
  return Math.round((item.allocatedAmount / base) * 1000) / 10
}

function shareText(item: AggregationReportItem): string {
  const percent = sharePercent(item)
  return percent === null ? '—' : `${percent}%`
}

onMounted(async () => {
  await store.bootstrap()
  const q = route?.query ?? {}
  if (q.dimensionId) {
    store.setCurrentDimension(String(q.dimensionId))
  }
  if (q.start && q.end) {
    monthRange.value = [String(q.start), String(q.end)]
    await load()
    return
  }
  if (isBoss.value) {
    if (q.month) {
      const m = String(q.month)
      monthRange.value = [m, m]
      activeShortcut.value = null
    } else {
      activeShortcut.value = 'year'
      monthRange.value = buildShortcutRange('year')
    }
    if (hasDimension.value) {
      await load()
    }
  }
  // 会计视图首屏未选月份时不自动查询：start/end 必填，未选月份时查询按钮保持禁用
})

watch(dimensionId, () => {
  report.value = null
  queried.value = false
  if (isBoss.value && canQuery.value) {
    void load()
  }
})

watch(isBoss, (bossNow) => {
  if (bossNow && !monthRange.value) {
    activeShortcut.value = 'year'
    monthRange.value = buildShortcutRange('year')
  }
  if (bossNow && canQuery.value && !report.value) {
    void load()
  }
})
</script>

<template>
  <div class="report-container">
    <!-- ========== 老板视角：项目利润 ========== -->
    <template v-if="isBoss">
      <div class="boss-back-row">
        <button type="button" class="back-link" @click="goBack">
          <i class="ri-arrow-left-line" />
          <span>返回经营概览</span>
        </button>
      </div>

      <div class="boss-header">
        <div class="boss-title-group">
          <div class="boss-title-line">
            <h2>{{ pageTitle }}</h2>
            <span v-if="hasDimension && !multipleDimensions" class="dim-pill">
              {{ currentDimensionName }}
            </span>
          </div>
          <p class="report-subtitle">{{ pageSubtitle }}</p>
        </div>

        <div v-if="hasDimension" class="boss-controls">
          <DimensionPicker v-if="multipleDimensions" />
          <div class="shortcut-pills">
            <button
              type="button"
              class="shortcut-pill"
              :class="{ active: activeShortcut === 'current' }"
              @click="setShortcut('current')"
            >
              本月
            </button>
            <button
              type="button"
              class="shortcut-pill"
              :class="{ active: activeShortcut === 'quarter' }"
              @click="setShortcut('quarter')"
            >
              近3月
            </button>
            <button
              type="button"
              class="shortcut-pill"
              :class="{ active: activeShortcut === 'year' }"
              @click="setShortcut('year')"
            >
              本年
            </button>
          </div>
          <NDatePicker
            :value="applyMonthRange"
            type="monthrange"
            value-format="yyyy-MM"
            :clearable="false"
            size="small"
            style="width: 210px"
            @update:value="onMonthRangeUpdate"
          />
          <SoloButton
            variant="secondary"
            size="small"
            :disabled="!items.length"
            @click="exportExcel"
          >
            <template #icon>
              <i class="ri-download-2-line" />
            </template>
            导出 Excel
          </SoloButton>
        </div>
      </div>

      <!-- 尚未建立维度：干净单一引导态 -->
      <NCard v-if="!hasDimension" :bordered="false" class="boss-card mb-4">
        <SoloEmpty
          title="还没有可看的项目"
          description="先建立归集维度（例如「项目」或「客户」），把收支按项目归属好，这里就能看到每个项目到底赚了多少。"
          icon="ri-node-tree"
        >
          <template #action>
            <NButton type="primary" @click="goCreateDimension">去建立项目维度</NButton>
          </template>
        </SoloEmpty>
      </NCard>

      <template v-else>
        <!-- 4 卡经营总览 -->
        <div v-if="totals" class="boss-kpi-grid mb-4">
          <div class="boss-kpi-card">
            <div class="kpi-label">已归属项目收入</div>
            <div class="kpi-value kpi-income">{{ formatMoney(bossTotals.totalRevenue) }}</div>
            <div class="kpi-sub">已分配到各项目的确认收入</div>
          </div>
          <div class="boss-kpi-card">
            <div class="kpi-label">已归属项目支出</div>
            <div class="kpi-value kpi-expense">{{ formatMoney(bossTotals.totalCost) }}</div>
            <div class="kpi-sub">直接成本与分摊至项目的费用</div>
          </div>
          <div class="boss-kpi-card boss-kpi-highlight">
            <div class="kpi-label-row">
              <span class="kpi-label">项目净贡献</span>
              <span
                v-if="bossTotals.profitMarginPercent !== null"
                class="margin-badge"
                :class="bossTotals.totalProfit >= 0 ? 'is-positive' : 'is-negative'"
              >
                利润率 {{ formatMargin(bossTotals.profitMarginPercent) }}
              </span>
            </div>
            <div
              class="kpi-value"
              :class="bossTotals.totalProfit >= 0 ? 'kpi-income' : 'kpi-expense'"
            >
              {{ formatSignedMoney(bossTotals.totalProfit) }}
            </div>
            <div class="kpi-sub">已归属项目收入 − 支出</div>
          </div>
          <div class="boss-kpi-card">
            <div class="kpi-label">盈利 / 亏损项目</div>
            <div class="kpi-value kpi-split">
              <span class="kpi-income">{{ bossTotals.profitableCount }}</span>
              <span class="kpi-unit">盈</span>
              <span class="kpi-dot">·</span>
              <span :class="bossTotals.lossCount > 0 ? 'kpi-expense' : 'kpi-muted'">
                {{ bossTotals.lossCount }}
              </span>
              <span class="kpi-unit">亏</span>
            </div>
            <div class="kpi-sub">共 {{ items.length }} 个有发生额项目</div>
          </div>
        </div>

        <NAlert
          v-if="totals && !totals.balanced"
          type="error"
          :bordered="false"
          class="mb-4"
          title="行金额 ≠ 已归集 + 未归集，请检查数据"
        />

        <!-- 未归属收支提示条 -->
        <div v-if="totals && bossTotals.unassignedLineCount > 0" class="unassigned-banner mb-4">
          <div class="unassigned-left">
            <i class="ri-information-line unassigned-icon" />
            <span>
              本期还有 <strong>{{ bossTotals.unassignedLineCount }}</strong> 笔收支未归属到具体项目
              <span class="unassigned-detail">
                （未归属收入 {{ formatMoney(bossTotals.unassignedRevenue) }} · 未归属支出 {{ formatMoney(bossTotals.unassignedCost) }}）
              </span>
              ，归属后项目利润更准确
            </span>
          </div>
          <button type="button" class="unassigned-action" @click="goToPending">
            去分配归属 <i class="ri-arrow-right-line" />
          </button>
        </div>

        <!-- 项目盈亏排行表 -->
        <NCard :bordered="false" class="boss-card mb-4">
          <template #header>
            <div class="table-card-header">
              <span>项目盈亏排行</span>
              <span class="table-card-hint">点击任意项目查看收支明细</span>
            </div>
          </template>
          <NSpin :show="loading">
            <div class="report-table-wrapper">
              <table class="report-table boss-profit-table">
                <thead>
                  <tr>
                    <th>项目名称</th>
                    <th class="amount sortable" @click="toggleBossSort('revenue')">
                      项目收入
                      <span class="sort-icon">{{ bossSortField === 'revenue' ? (bossSortOrder === 'asc' ? '↑' : '↓') : '↕' }}</span>
                    </th>
                    <th class="amount sortable" @click="toggleBossSort('cost')">
                      项目支出
                      <span class="sort-icon">{{ bossSortField === 'cost' ? (bossSortOrder === 'asc' ? '↑' : '↓') : '↕' }}</span>
                    </th>
                    <th class="amount sortable" style="min-width: 180px" @click="toggleBossSort('profit')">
                      净贡献
                      <span class="sort-icon">{{ bossSortField === 'profit' ? (bossSortOrder === 'asc' ? '↑' : '↓') : '↕' }}</span>
                    </th>
                    <th class="amount sortable" @click="toggleBossSort('marginPercent')">
                      利润率
                      <span class="sort-icon">{{ bossSortField === 'marginPercent' ? (bossSortOrder === 'asc' ? '↑' : '↓') : '↕' }}</span>
                    </th>
                    <th class="amount">收支笔数</th>
                    <th style="width: 96px; text-align: right">操作</th>
                  </tr>
                </thead>
                <tbody>
                  <tr
                    v-for="item in bossDisplayItems"
                    :key="item.memberId"
                    class="clickable-row"
                    @click="openMemberDrawer(item)"
                  >
                    <td>
                      <div class="project-name-cell">
                        <span class="project-name">{{ item.name || item.code || '-' }}</span>
                        <span v-if="item.code && item.code !== item.name" class="project-code">
                          {{ item.code }}
                        </span>
                        <NTag
                          v-if="item.status && item.status !== 'active'"
                          size="tiny"
                          :type="memberStatusTagType(item.status)"
                        >
                          {{ memberStatusLabel(item.status) }}
                        </NTag>
                      </div>
                    </td>
                    <td class="amount amount-cell">{{ formatMoney(itemRevenue(item)) }}</td>
                    <td class="amount amount-cell">{{ formatMoney(itemCost(item)) }}</td>
                    <td class="amount amount-cell">
                      <div class="profit-bar-cell">
                        <span
                          class="profit-num"
                          :class="itemProfit(item) > 0 ? 'kpi-income' : itemProfit(item) < 0 ? 'kpi-expense' : 'kpi-muted'"
                        >
                          {{ formatSignedMoney(itemProfit(item)) }}
                        </span>
                        <div class="profit-bar-track">
                          <div
                            class="profit-bar-fill"
                            :class="itemProfit(item) >= 0 ? 'bar-positive' : 'bar-negative'"
                            :style="{ width: profitBarWidth(item) }"
                          />
                        </div>
                      </div>
                    </td>
                    <td
                      class="amount amount-cell"
                      :class="(itemMargin(item) ?? 0) > 0 ? 'kpi-income' : (itemMargin(item) ?? 0) < 0 ? 'kpi-expense' : 'kpi-muted'"
                    >
                      {{ formatMargin(itemMargin(item)) }}
                    </td>
                    <td class="amount amount-cell count-cell">{{ formatLineCounts(item) }}</td>
                    <td style="text-align: right">
                      <span class="row-action-link">查看明细 →</span>
                    </td>
                  </tr>
                  <tr v-if="!items.length">
                    <td colspan="7" class="empty report-empty-cell">
                      {{ isEmptyResult ? '该期间暂无已过账的项目收支记录。' : '正在加载项目利润数据…' }}
                    </td>
                  </tr>
                </tbody>
                <tfoot v-if="items.length">
                  <tr class="total-row">
                    <td class="total-cell">已归属合计</td>
                    <td class="amount amount-cell total-cell">{{ formatMoney(bossTotals.totalRevenue) }}</td>
                    <td class="amount amount-cell total-cell">{{ formatMoney(bossTotals.totalCost) }}</td>
                    <td
                      class="amount amount-cell total-cell"
                      :class="bossTotals.totalProfit >= 0 ? 'kpi-income' : 'kpi-expense'"
                    >
                      {{ formatSignedMoney(bossTotals.totalProfit) }}
                    </td>
                    <td class="amount amount-cell total-cell">
                      {{ formatMargin(bossTotals.profitMarginPercent) }}
                    </td>
                    <td class="amount amount-cell total-cell">
                      {{ items.reduce((sum, i) => sum + i.allocatedLineCount, 0) }} 笔
                    </td>
                    <td class="total-cell" style="text-align: right">—</td>
                  </tr>
                </tfoot>
              </table>
            </div>
          </NSpin>
        </NCard>

        <!-- 底部口径轻脚注 + 切会计版 -->
        <div class="boss-footer-bar">
          <span class="boss-footer-note">
            以上数据按已过账收支归集计算，未包含草稿单据；如需按科目前缀、业务日期或检查三态勾稽，可切换会计视图。
          </span>
          <NButton size="small" secondary @click="switchToAccountingView">
            查看会计版归集报表
          </NButton>
        </div>
      </template>

      <!-- 单项目收支明细抽屉 -->
      <NDrawer v-model:show="drawerOpen" :width="540" placement="right">
        <NDrawerContent closable>
          <template #header>
            <div class="drawer-header-block">
              <div class="drawer-title">
                {{ activeMember?.name || activeMember?.code || '项目明细' }}
              </div>
              <div class="drawer-subtitle">
                {{ monthRange ? `${monthRange[0]} 至 ${monthRange[1]}` : '' }} · 已过账收支明细
              </div>
            </div>
          </template>

          <NSpin :show="drawerLoading">
            <div v-if="memberDetail" class="drawer-body">
              <div class="drawer-summary-strip">
                <div class="drawer-metric">
                  <span class="drawer-metric-label">项目收入</span>
                  <span class="drawer-metric-value kpi-income">
                    {{ formatMoney(memberDetail.summary.revenue) }}
                  </span>
                </div>
                <div class="drawer-metric">
                  <span class="drawer-metric-label">项目支出</span>
                  <span class="drawer-metric-value kpi-expense">
                    {{ formatMoney(memberDetail.summary.cost) }}
                  </span>
                </div>
                <div class="drawer-metric">
                  <span class="drawer-metric-label">净贡献</span>
                  <span
                    class="drawer-metric-value"
                    :class="memberDetail.summary.profit >= 0 ? 'kpi-income' : 'kpi-expense'"
                  >
                    {{ formatSignedMoney(memberDetail.summary.profit) }}
                  </span>
                </div>
                <div class="drawer-metric">
                  <span class="drawer-metric-label">利润率</span>
                  <span class="drawer-metric-value">
                    {{ formatMargin(memberDetail.summary.marginPercent) }}
                  </span>
                </div>
              </div>

              <div class="drawer-filter-row">
                <button
                  type="button"
                  class="shortcut-pill"
                  :class="{ active: drawerFilter === 'all' }"
                  @click="drawerFilter = 'all'"
                >
                  全部 ({{ memberDetail.items.length }})
                </button>
                <button
                  type="button"
                  class="shortcut-pill"
                  :class="{ active: drawerFilter === 'income' }"
                  @click="drawerFilter = 'income'"
                >
                  收入 ({{ memberDetail.summary.incomeCount }})
                </button>
                <button
                  type="button"
                  class="shortcut-pill"
                  :class="{ active: drawerFilter === 'cost' }"
                  @click="drawerFilter = 'cost'"
                >
                  支出 ({{ memberDetail.summary.costCount }})
                </button>
              </div>

              <div v-if="filteredDrawerLines.length" class="drawer-line-list">
                <div
                  v-for="line in filteredDrawerLines"
                  :key="`${line.lineId}-${line.allocationMethod}`"
                  class="drawer-line-item"
                >
                  <div class="drawer-line-main">
                    <div class="drawer-line-summary">{{ line.summary || line.accountName }}</div>
                    <div class="drawer-line-meta">
                      <span>{{ line.occurredOn }}</span>
                      <span>·</span>
                      <span>{{ line.accountName }}</span>
                      <span v-if="line.allocationBasis" class="basis-pill">
                        {{ line.allocationBasis }}
                      </span>
                    </div>
                  </div>
                  <div
                    class="drawer-line-amount"
                    :class="line.nature === 'income' ? 'kpi-income' : 'kpi-expense'"
                  >
                    {{ line.nature === 'income' ? '+' : '-' }}{{ formatMoney(Math.abs(line.amount)) }}
                  </div>
                </div>
              </div>
              <div v-else class="drawer-empty">当前筛选下暂无明细记录</div>
            </div>
          </NSpin>

          <template #footer>
            <NSpace justify="space-between" align="center" style="width: 100%">
              <NText depth="3" style="font-size: 12px">仅展示已过账凭证的归集分摊金额</NText>
              <NButton size="small" secondary @click="goToPending">去调整项目归属</NButton>
            </NSpace>
          </template>
        </NDrawerContent>
      </NDrawer>
    </template>

    <!-- ========== 会计视角：归集报表（完整保留原有核算能力与契约） ========== -->
    <template v-else>
      <div class="boss-back-row">
        <button type="button" class="back-link" @click="goBack">
          <i class="ri-arrow-left-line" />
          <span>返回报表中心</span>
        </button>
      </div>

      <div class="report-header">
        <div class="report-title-section">
          <h2>{{ pageTitle }}</h2>
          <p class="report-subtitle">{{ pageSubtitle }}</p>
        </div>
        <div class="report-header-right">
          <DimensionPicker />
          <SoloButton
            variant="secondary"
            size="small"
            :disabled="!items.length"
            @click="exportExcel"
          >
            <template #icon>
              <i class="ri-download-2-line" />
            </template>
            导出 Excel
          </SoloButton>
        </div>
      </div>

      <NAlert type="info" :bordered="false" class="mb-4">{{ REPORT_SCOPE_NOTE }}</NAlert>

      <NCard v-if="!hasDimension" :bordered="false" class="mb-4">
        <SoloEmpty
          title="还没有可看的项目"
          description="先建立归集维度（例如「研发项目」），把账目按项目分好，这里就会显示每个项目的净贡献。"
          icon="ri-node-tree"
        >
          <template #action>
            <NButton type="primary" @click="goCreateDimension">去建立项目维度</NButton>
          </template>
        </SoloEmpty>
      </NCard>

      <NCard :bordered="false" title="筛选" class="mb-4">
        <NSpace align="center" wrap :size="12">
          <NDatePicker
            :value="applyMonthRange"
            type="monthrange"
            value-format="yyyy-MM"
            :clearable="true"
            style="width: 240px"
            @update:value="onMonthRangeUpdate"
          />
          <NSpace :size="6" align="center">
            <NButton size="tiny" quaternary @click="setShortcut('current')">本月</NButton>
            <NButton size="tiny" quaternary @click="setShortcut('last')">上月</NButton>
            <NButton size="tiny" quaternary @click="setShortcut('quarter')">近3月</NButton>
            <NButton size="tiny" quaternary @click="setShortcut('year')">本年</NButton>
          </NSpace>
          <NText depth="3" style="font-size: 12px">月份为必填项</NText>
          <NRadioGroup v-model:value="basis" size="small">
            <NRadioButton value="period">按记账期间</NRadioButton>
            <NRadioButton value="occurDate">按业务日期</NRadioButton>
          </NRadioGroup>
          <NInput
            v-model:value="scopePrefixes"
            :placeholder="`科目前缀（逗号分隔，留空＝${DEFAULT_SCOPE_PREFIXES}）`"
            style="width: 260px"
          />
          <NButton type="primary" :disabled="!canQuery" :loading="loading" @click="query">查询</NButton>
        </NSpace>

        <div class="preset-row mt-2">
          <span class="preset-label">科目前缀预设：</span>
          <NButton size="tiny" quaternary :type="scopePrefixes === '5,6' ? 'primary' : 'default'" @click="scopePrefixes = '5,6'">
            损益支出 (5,6)
          </NButton>
          <NButton size="tiny" quaternary :type="scopePrefixes === '4' ? 'primary' : 'default'" @click="scopePrefixes = '4'">
            成本类 (4)
          </NButton>
          <NButton size="tiny" quaternary :type="scopePrefixes === '4,5,6' ? 'primary' : 'default'" @click="scopePrefixes = '4,5,6'">
            全部成本费用 (4,5,6)
          </NButton>
          <NButton size="tiny" quaternary :type="scopePrefixes === '' ? 'primary' : 'default'" @click="scopePrefixes = ''">
            默认
          </NButton>
        </div>

        <NAlert v-if="showOccurDateWarning" type="warning" :bordered="false" class="mt-4">
          {{ OCCUR_DATE_WARNING }}
        </NAlert>
        <div class="mt-2">
          <NText depth="3" style="font-size: 12px">
            当前生效的科目前缀：{{ effectiveScopePrefixes }}；月份按「记账期间」匹配，业务日期口径仅在管理报表开放。
          </NText>
        </div>
      </NCard>

      <template v-if="totals">
        <div class="stats-bar mb-4">
          <NCard :bordered="false"><NStatistic label="凭证行数" :value="totals.lineCount" /></NCard>
          <NCard :bordered="false"><NStatistic label="已归集行" :value="totals.allocatedLineCount" /></NCard>
          <NCard :bordered="false"><NStatistic label="部分归集行" :value="totals.partialLineCount" /></NCard>
          <NCard :bordered="false"><NStatistic label="未归集行" :value="totals.unallocatedLineCount" /></NCard>
        </div>

        <NAlert
          v-if="!totals.balanced"
          type="error"
          :bordered="false"
          class="mb-4"
          title="行金额 ≠ 已归集 + 未归集，请检查数据"
        />

        <NCard :bordered="false" title="金额合计" class="mb-4">
          <NSpace :size="24" wrap>
            <NText>行金额合计：{{ formatMoney(totals.lineAmount) }}</NText>
            <NText>已归集合计：{{ formatMoney(totals.allocatedAmount) }}</NText>
            <NText>未归集合计：{{ formatMoney(totals.unassignedAmount) }}</NText>
          </NSpace>
        </NCard>
      </template>

      <NCard :bordered="false" title="成员归集明细">
        <NSpin :show="loading">
          <div class="report-table-wrapper">
            <table class="report-table">
              <thead>
                <tr>
                  <th class="code-cell">编码</th>
                  <th>名称</th>
                  <th style="width: 100px">状态</th>
                  <th class="amount sortable" @click="toggleSort('allocatedAmount')">
                    已归集金额
                    <span class="sort-icon">{{ sortField === 'allocatedAmount' ? (sortOrder === 'asc' ? '↑' : '↓') : '↕' }}</span>
                  </th>
                  <th class="amount sortable" @click="toggleSort('allocatedLineCount')">
                    归集行数
                    <span class="sort-icon">{{ sortField === 'allocatedLineCount' ? (sortOrder === 'asc' ? '↑' : '↓') : '↕' }}</span>
                  </th>
                  <th class="amount">占行金额</th>
                  <th style="width: 90px; text-align: center">操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="item in displayItems" :key="item.memberId">
                  <td class="code-cell">{{ item.code || '-' }}</td>
                  <td>{{ item.name || '-' }}</td>
                  <td>
                    <NTag size="small" :type="memberStatusTagType(item.status)">
                      {{ memberStatusLabel(item.status) }}
                    </NTag>
                  </td>
                  <td class="amount amount-cell">{{ formatMoney(item.allocatedAmount) }}</td>
                  <td class="amount amount-cell">{{ item.allocatedLineCount }}</td>
                  <td class="amount amount-cell">{{ shareText(item) }}</td>
                  <td style="text-align: center">
                    <NButton size="tiny" quaternary type="primary" @click="goToPending">
                      清单
                    </NButton>
                  </td>
                </tr>
                <tr v-if="!items.length">
                  <td colspan="7" class="empty report-empty-cell">
                    {{ isEmptyResult ? '该期间无已过账的损益类凭证行。' : '暂无数据：选择月份后点击查询。' }}
                  </td>
                </tr>
              </tbody>
              <tfoot v-if="items.length">
                <tr class="total-row">
                  <td colspan="3" class="total-cell">合　计</td>
                  <td class="amount amount-cell total-cell">{{ formatMoney(totals?.allocatedAmount ?? 0) }}</td>
                  <td class="amount amount-cell total-cell">
                    {{ items.reduce((sum, item) => sum + item.allocatedLineCount, 0) }}
                  </td>
                  <td class="amount amount-cell total-cell">—</td>
                  <td class="total-cell">—</td>
                </tr>
              </tfoot>
            </table>
          </div>
        </NSpin>
      </NCard>
    </template>
  </div>
</template>

<style scoped>
.mb-4 { margin-bottom: 16px; }
.mt-2 { margin-top: 8px; }
.mt-4 { margin-top: 16px; }

.boss-back-row {
  margin-bottom: 8px;
}

.back-link {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 0;
  border: none;
  background: transparent;
  color: var(--solo-text-secondary);
  font-size: 13px;
  cursor: pointer;
  transition: color 0.15s ease;
}

.back-link:hover {
  color: var(--solo-primary);
}

.boss-header {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  margin-bottom: 18px;
}

.boss-title-line {
  display: flex;
  align-items: center;
  gap: 10px;
}

.boss-title-line h2 {
  margin: 0;
  font-size: 22px;
  font-weight: 700;
  color: var(--solo-text-primary);
}

.dim-pill {
  display: inline-flex;
  align-items: center;
  padding: 2px 10px;
  border-radius: 999px;
  background: rgba(23, 71, 176, 0.08);
  color: #1747b0;
  font-size: 12px;
  font-weight: 500;
}

.boss-controls {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.shortcut-pills {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px;
  border-radius: 8px;
  background: #f1f4f9;
}

.shortcut-pill {
  padding: 4px 10px;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: var(--solo-text-secondary);
  font-size: 12.5px;
  cursor: pointer;
  transition: all 0.15s ease;
}

.shortcut-pill:hover {
  color: var(--solo-text-primary);
}

.shortcut-pill.active {
  background: #ffffff;
  color: #1747b0;
  font-weight: 600;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
}

.boss-kpi-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px;
}

.boss-kpi-card {
  background: #ffffff;
  border: 1px solid #eaedf3;
  border-radius: 12px;
  padding: 16px 18px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.boss-kpi-highlight {
  background: linear-gradient(180deg, #f8faff 0%, #ffffff 100%);
  border-color: #d6e2fb;
}

.kpi-label-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.kpi-label {
  font-size: 12.5px;
  color: var(--solo-text-secondary);
}

.kpi-value {
  font-size: 22px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  line-height: 1.25;
  color: var(--solo-text-primary);
}

.kpi-income {
  color: #0f7354;
}

.kpi-expense {
  color: #bd3d3d;
}

.kpi-muted {
  color: var(--solo-text-muted);
}

.kpi-split {
  display: flex;
  align-items: baseline;
  gap: 4px;
}

.kpi-unit {
  font-size: 13px;
  font-weight: 500;
  color: var(--solo-text-secondary);
}

.kpi-dot {
  margin: 0 4px;
  color: var(--solo-text-muted);
}

.kpi-sub {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.margin-badge {
  display: inline-flex;
  align-items: center;
  padding: 1px 8px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.margin-badge.is-positive {
  background: rgba(15, 115, 84, 0.1);
  color: #0f7354;
}

.margin-badge.is-negative {
  background: rgba(189, 61, 61, 0.1);
  color: #bd3d3d;
}

.unassigned-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 11px 16px;
  border-radius: 10px;
  background: #fffbeb;
  border: 1px solid #fde68a;
  font-size: 13px;
  color: #92400e;
}

.unassigned-left {
  display: flex;
  align-items: center;
  gap: 8px;
}

.unassigned-icon {
  font-size: 16px;
  color: #d97706;
}

.unassigned-detail {
  color: #b45309;
}

.unassigned-action {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border: none;
  background: transparent;
  color: #1747b0;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}

.unassigned-action:hover {
  text-decoration: underline;
}

.boss-card {
  border-radius: 12px;
  border: 1px solid #eaedf3;
}

.table-card-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.table-card-hint {
  font-size: 12px;
  font-weight: 400;
  color: var(--solo-text-muted);
}

.clickable-row {
  cursor: pointer;
  transition: background-color 0.12s ease;
}

.clickable-row:hover {
  background-color: #f7f9fc;
}

.project-name-cell {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.project-name {
  font-weight: 600;
  color: var(--solo-text-primary);
}

.project-code {
  font-size: 12px;
  color: var(--solo-text-muted);
  font-variant-numeric: tabular-nums;
}

.profit-bar-cell {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 4px;
}

.profit-num {
  font-weight: 600;
}

.profit-bar-track {
  width: 110px;
  height: 5px;
  border-radius: 999px;
  background: #eef1f6;
  overflow: hidden;
  display: flex;
  justify-content: flex-end;
}

.profit-bar-fill {
  height: 100%;
  border-radius: 999px;
  transition: width 0.2s ease;
}

.bar-positive {
  background: #0f7354;
}

.bar-negative {
  background: #bd3d3d;
}

.count-cell {
  color: var(--solo-text-secondary);
  font-size: 12.5px;
}

.row-action-link {
  font-size: 12.5px;
  color: #1747b0;
  font-weight: 500;
}

.boss-footer-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
  padding: 12px 16px;
  border-radius: 10px;
  background: #f8f9fb;
  border: 1px solid #eaedf3;
}

.boss-footer-note {
  font-size: 12.5px;
  color: var(--solo-text-secondary);
}

/* 抽屉样式 */
.drawer-header-block {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.drawer-title {
  font-size: 16px;
  font-weight: 700;
  color: var(--solo-text-primary);
}

.drawer-subtitle {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.drawer-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.drawer-summary-strip {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
  padding: 12px;
  border-radius: 10px;
  background: #f8faff;
  border: 1px solid #e2e8f6;
}

.drawer-metric {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.drawer-metric-label {
  font-size: 11.5px;
  color: var(--solo-text-secondary);
}

.drawer-metric-value {
  font-size: 14px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}

.drawer-filter-row {
  display: flex;
  align-items: center;
  gap: 6px;
}

.drawer-line-list {
  display: flex;
  flex-direction: column;
  divide-y: 1px solid #eef1f6;
}

.drawer-line-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 11px 0;
  border-bottom: 1px solid #f0f2f7;
}

.drawer-line-main {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.drawer-line-summary {
  font-size: 13.5px;
  font-weight: 500;
  color: var(--solo-text-primary);
  word-break: break-word;
}

.drawer-line-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  font-size: 12px;
  color: var(--solo-text-muted);
}

.basis-pill {
  padding: 0 6px;
  border-radius: 4px;
  background: #f1f4f9;
  color: var(--solo-text-secondary);
}

.drawer-line-amount {
  font-size: 14px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.drawer-empty {
  text-align: center;
  color: var(--solo-text-muted);
  padding: 32px 0;
  font-size: 13px;
}

/* 会计视角保留样式 */
.stats-bar { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }
.preset-row { display: flex; align-items: center; gap: 4px; font-size: 12px; flex-wrap: wrap; }
.preset-label { color: var(--solo-text-muted); font-size: 12px; margin-right: 4px; }
.amount { text-align: right; font-variant-numeric: tabular-nums; }
.total-cell { font-weight: 700; }
.empty { text-align: center; color: var(--solo-text-muted); padding: 28px; }
.sortable { cursor: pointer; user-select: none; }
.sortable:hover { color: var(--solo-primary); }
.sort-icon { font-size: 11px; margin-left: 2px; opacity: 0.6; }

@media (max-width: 900px) {
  .boss-kpi-grid,
  .stats-bar { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .drawer-summary-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
