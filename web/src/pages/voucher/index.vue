<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { ref, reactive, computed, onMounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  NCard,
  NButton,
  NTag,
  NSpin,
  NPagination,
  useMessage,
  useDialog,
  NInput,
  NSelect,
  NDatePicker,
} from 'naive-ui'
import { useEntryStore } from '@/stores/entry'
import {
  getPeriodCloseChecks,
  getPendingAccruals,
  createAccrual,
  reverseAccrual,
  settleAccrual,
  type AccrualRecord,
} from '@/api/accounting'
import type { Entry } from '@/api/types'
import { getCategories } from '@/api/category'
import { formatMoney, getCurrentMonth } from '@/utils/format'
import { formatAuxiliaryLineText } from '@/utils/auxiliary'
import ReclassifyVoucherModal from '@/components/business/ReclassifyVoucherModal.vue'
import { exportVouchersToExcel } from '@/utils/export'
import {
  collectAccountOptions,
  effectiveInvoiceStatus,
  entryPeriodMonth,
  filterAndSortVouchers,
  hasVoucherDocument,
  isClosingVoucher,
  isPostedVoucher,
  isReversalVoucher,
  paginateVouchers,
  resolveEntryVoucherLines,
  summarizeVouchers,
  voucherDocumentStatusLabel,
  type ResolvedVoucherLines,
} from '@/utils/voucherList'
import {
  SoloDrawer,
  SoloEmpty,
  SoloFieldHelp,
  SoloMonthPicker,
  SoloStatusBadge,
} from '@/components/ui'
import { usePageRefresh } from '@/composables/usePageRefresh'
import { useTabGuard } from '@/composables/useTabGuard'

const router = useRouter()
const route = useRoute()
const message = useMessage()
const dialog = useDialog()
const entryStore = useEntryStore()

const loading = ref(true)
const targetMonth = computed(() =>
  typeof route.query.month === 'string' && /^\d{4}-(0[1-9]|1[0-2])$/.test(route.query.month)
    ? route.query.month
    : '',
)

// 月份筛选存 URL 查询参数（可分享、可回退），清空即查看全部月份。
const selectedMonth = computed<string | null>({
  get: () => targetMonth.value || null,
  set: (val) => {
    const query: Record<string, string> = {}
    if (val) query.month = val
    if (typeof route.query.from === 'string' && route.query.from) query.from = route.query.from
    void router.replace({ path: '/vouchers', query })
  },
})

const issues = ref<Array<{ entryId: string; title: string; date: string; reasons: string[] }>>([])

// 凭证按记账期间筛选（补记凭证归入补记期间），用于空态和月份范围基准。
const scopedEntries = computed(() =>
  entryStore.activeEntries.filter((e) => !targetMonth.value || entryPeriodMonth(e) === targetMonth.value),
)

const resolvedLinesMap = computed(() => {
  const map = new Map<string, ResolvedVoucherLines>()
  for (const entry of entryStore.activeEntries) {
    map.set(entry.id, resolveEntryVoucherLines(entry))
  }
  return map
})

const reasonLabels: Record<string, string> = {
  pending_post: '待关账封存',
  pending_review: '待复核',
  missing_source: '缺少有效来源',
  missing_rule: '缺少记账规则',
}

function statusLabel(status: string | undefined) {
  return (
    (
      {
        draft: '待关账封存',
        pending_review: '待复核',
        posted: '已过账',
        reversed: '已冲销',
      } as Record<string, string>
    )[status || ''] || '状态待核实'
  )
}

function statusTagType(status: string | undefined) {
  return (
    (
      {
        draft: 'warning',
        pending_review: 'info',
        posted: 'success',
        reversed: 'default',
      } as Record<string, 'warning' | 'info' | 'success' | 'default'>
    )[status || ''] || 'warning'
  )
}

// ── 多维筛选与排序 ───────────────────────────────────────────────
const accountFilter = ref<string | null>(null)
const statusFilter = ref('')
const billingStatusFilter = ref<string | null>(null)
const voucherKindFilter = ref<string | null>(null)
const keyword = ref('')
const sortBy = ref<'date_desc' | 'date_asc' | 'amount_desc'>('date_desc')

const statusOptions = [
  { label: '全部状态', value: '' },
  { label: '待关账封存', value: 'draft' },
  { label: '待复核', value: 'pending_review' },
  { label: '已过账', value: 'posted' },
  { label: '已冲销', value: 'reversed' },
]

const billingStatusOptions = [
  { label: '待补发票/收据', value: 'pending' },
  { label: '未开票收入（免税申报）', value: 'no_invoice' },
  { label: '已有发票/收据', value: 'complete' },
]

const voucherKindOptions = [
  { label: '业务凭证', value: 'business' },
  { label: '期末结转凭证', value: 'closing' },
  { label: '红字冲销凭证', value: 'reversal' },
]

const sortOptions = [
  { label: '按日期倒序', value: 'date_desc' },
  { label: '按日期正序', value: 'date_asc' },
  { label: '按金额降序', value: 'amount_desc' },
]

const accountOptions = computed(() =>
  collectAccountOptions(scopedEntries.value, resolvedLinesMap.value),
)

const hasActiveFilters = computed(() =>
  Boolean(
    accountFilter.value ||
      statusFilter.value ||
      billingStatusFilter.value ||
      voucherKindFilter.value ||
      keyword.value.trim() ||
      sortBy.value !== 'date_desc',
  ),
)

function resetFilters() {
  accountFilter.value = null
  statusFilter.value = ''
  billingStatusFilter.value = null
  voucherKindFilter.value = null
  keyword.value = ''
  sortBy.value = 'date_desc'
}

const filteredRows = computed(() =>
  filterAndSortVouchers(entryStore.activeEntries, resolvedLinesMap.value, {
    month: targetMonth.value,
    accountCode: accountFilter.value,
    status: statusFilter.value,
    billingStatus: billingStatusFilter.value,
    voucherKind: voucherKindFilter.value,
    keyword: keyword.value,
    sortBy: sortBy.value,
  }),
)

const summary = computed(() => summarizeVouchers(filteredRows.value, resolvedLinesMap.value))
const pendingRows = computed(() => filteredRows.value.filter((e) => !isPostedVoucher(e)))

// ── 分页（按凭证张数切片，避免把多行分录拆跨两页） ───────────────
const page = ref(1)
const pageSize = ref(20)

const paged = computed(() => paginateVouchers(filteredRows.value, page.value, pageSize.value))
const pagedRows = computed(() => paged.value.pageItems)

watch(
  [targetMonth, accountFilter, statusFilter, billingStatusFilter, voucherKindFilter, keyword, sortBy],
  () => {
    page.value = 1
  },
)

watch(
  () => paged.value.safePage,
  (safePage) => {
    if (page.value !== safePage) page.value = safePage
  },
)

// ── 超长凭证折叠状态（超过 6 行默认收起，可原地展开） ───────────
const expandedIds = ref<Set<string>>(new Set())

function toggleExpand(entryId: string) {
  const next = new Set(expandedIds.value)
  if (next.has(entryId)) next.delete(entryId)
  else next.add(entryId)
  expandedIds.value = next
}

function entryDisplayLines(entry: Entry) {
  const resolved = resolvedLinesMap.value.get(entry.id) ?? { lines: [], isEstimated: false }
  const lines = resolved.lines
  const collapsible = lines.length > 6
  const expanded = expandedIds.value.has(entry.id)
  const visibleLines = collapsible && !expanded ? lines.slice(0, 4) : lines
  const rowCount = Math.max(1, visibleLines.length) + (collapsible ? 1 : 0)
  return {
    resolved,
    visibleLines,
    collapsible,
    expanded,
    hiddenCount: Math.max(0, lines.length - 4),
    rowCount,
  }
}

function lineQuantityText(quantity?: number, unitPrice?: number, unit?: string): string {
  if (quantity == null) return ''
  const qtyPart = unit ? `${quantity} ${unit}` : `${quantity}`
  if (unitPrice != null) return `${qtyPart} × ${formatMoney(unitPrice)}`
  return qtyPart
}

function docBadgeTone(entry: Entry): 'info' | 'neutral' | 'warning' {
  if (entry.direction === 'income' && effectiveInvoiceStatus(entry) === 'no_invoice') return 'info'
  return hasVoucherDocument(entry) ? 'neutral' : 'warning'
}

function goClosingWizard() {
  void router.push({
    path: '/closing-wizard',
    query: targetMonth.value ? { month: targetMonth.value } : undefined,
  })
}

function handleRowClick(row: Entry) {
  if (isPostedVoucher(row)) {
    void router.push(`/vouchers/${row.id}`)
  } else {
    openEntry(row.id)
  }
}

function handleExportExcel() {
  try {
    exportVouchersToExcel(filteredRows.value)
    message.success(`已导出 ${filteredRows.value.length} 张凭证`)
  } catch {
    message.error('导出失败，请稍后重试')
  }
}

async function loadEntries() {
  loading.value = true
  issues.value = []
  try {
    await entryStore.fetchEntries()
    if (targetMonth.value) {
      const result = await getPeriodCloseChecks(targetMonth.value)
      const checks = result.checks as Array<{ code: string; records?: typeof issues.value }> | undefined
      const records = new Map<string, (typeof issues.value)[number]>()
      for (const check of checks || []) {
        for (const record of check.records || []) {
          const previous = records.get(record.entryId)
          records.set(record.entryId, {
            ...record,
            reasons: [...new Set([...(previous?.reasons || []), ...record.reasons])],
          })
        }
      }
      issues.value = [...records.values()]
    }
  } catch {
    message.error('读取凭证或结账检查失败，请刷新重试')
  } finally {
    loading.value = false
  }
}

function openEntry(entryId: string) {
  if (route.query.from) {
    router.push({ path: `/ledger/${entryId}`, query: { from: String(route.query.from) } })
  } else {
    router.push(`/ledger/${entryId}`)
  }
}

onMounted(loadEntries)
watch(targetMonth, loadEntries)
// 从别的标签切回来时静默重拉：另一张标签里可能刚过账/冲销过凭证
usePageRefresh(loadEntries)

// ── 暂估入账（月末票未到） ──────────────────────────────────
const pendingAccruals = ref<AccrualRecord[]>([])
const pendingAccrualTotal = ref('0.00')
const categoryOptions = ref<{ label: string; value: string }[]>([])
const accrualSaving = ref(false)
const accrualForm = reactive({
  show: false,
  vendor: '',
  amount: '',
  category: '',
  businessDate: '',
  expectedInvoiceDate: '',
  basis: 'contract' as 'contract' | 'receipt' | 'estimate',
  notes: '',
})
const settleForm = reactive({ show: false, target: null as AccrualRecord | null, amount: '', invoiceNumber: '' })

const basisOptions = [
  { label: '按合同', value: 'contract' },
  { label: '按入库单/验收单', value: 'receipt' },
  { label: '按估算', value: 'estimate' },
]

function hasUnsavedVoucherDraft(): boolean {
  if (accrualForm.show) {
    return Boolean(
      accrualForm.vendor.trim() ||
        accrualForm.amount.trim() ||
        accrualForm.category ||
        accrualForm.businessDate ||
        accrualForm.expectedInvoiceDate ||
        accrualForm.notes.trim(),
    )
  }
  if (settleForm.show) {
    return Boolean(settleForm.amount.trim() || settleForm.invoiceNumber.trim())
  }
  return false
}

useTabGuard(hasUnsavedVoucherDraft)

async function loadPendingAccruals() {
  try {
    const payload = await getPendingAccruals()
    pendingAccruals.value = payload.records || []
    pendingAccrualTotal.value = payload.amount || '0.00'
  } catch {
    pendingAccruals.value = []
  }
}

async function loadAccrualCategories() {
  if (categoryOptions.value.length) return
  try {
    const items = await getCategories()
    categoryOptions.value = (items || [])
      .filter((item) => item.direction === 'expense' && item.is_active)
      .map((item) => ({ label: item.name, value: item.name }))
  } catch {
    categoryOptions.value = []
  }
}

function openAccrualForm() {
  void loadAccrualCategories()
  const today = new Date()
  const monthEnd = new Date(today.getFullYear(), today.getMonth() + 1, 0)
  const nextMonthEnd = new Date(today.getFullYear(), today.getMonth() + 2, 0)
  accrualForm.vendor = ''
  accrualForm.amount = ''
  accrualForm.category = ''
  accrualForm.businessDate = monthEnd.toISOString().slice(0, 10)
  accrualForm.expectedInvoiceDate = nextMonthEnd.toISOString().slice(0, 10)
  accrualForm.basis = 'contract'
  accrualForm.notes = ''
  accrualForm.show = true
}

async function submitAccrual() {
  if (!accrualForm.vendor.trim()) return message.warning('请填写供应商或对方名称')
  const amount = Number(accrualForm.amount)
  if (!(amount > 0)) return message.warning('请填写大于零的暂估金额')
  if (!accrualForm.category) return message.warning('请选择费用/存货分类')
  if (!accrualForm.expectedInvoiceDate) return message.warning('请填写预计取票日期')
  accrualSaving.value = true
  try {
    await createAccrual({
      amount,
      vendor: accrualForm.vendor.trim(),
      category: accrualForm.category,
      businessDate: accrualForm.businessDate || undefined,
      expectedInvoiceDate: accrualForm.expectedInvoiceDate,
      basis: accrualForm.basis,
      notes: accrualForm.notes,
    })
    message.success('暂估已入账，次月初记得红冲')
    accrualForm.show = false
    await Promise.all([loadEntries(), loadPendingAccruals()])
  } catch (err: any) {
    message.error(err?.response?.data?.detail?.message || '暂估入账失败')
  } finally {
    accrualSaving.value = false
  }
}

function handleReverseAccrual(row: AccrualRecord) {
  dialog.warning({
    title: '红冲这笔暂估？',
    content: `将按次月 1 日生成红字冲销凭证：${row.summary}，金额 ${formatMoney(Number(row.amount))}。`,
    positiveText: '红冲',
    negativeText: '取消',
    onPositiveClick: async () => {
      try {
        await reverseAccrual(row.entryId, '暂估次月红冲')
        message.success('已红冲')
        await Promise.all([loadEntries(), loadPendingAccruals()])
      } catch {
        message.error('红冲失败')
      }
    },
  })
}

function openSettleForm(row: AccrualRecord) {
  settleForm.target = row
  settleForm.amount = row.amount
  settleForm.invoiceNumber = ''
  settleForm.show = true
}

async function submitSettle() {
  if (!settleForm.target) return
  const amount = Number(settleForm.amount)
  if (!(amount > 0)) return message.warning('请填写发票金额')
  try {
    await settleAccrual(settleForm.target.entryId, {
      amount,
      occurDate: new Date().toISOString().slice(0, 10),
      invoiceNumber: settleForm.invoiceNumber || undefined,
    })
    message.success('已冲回暂估并按发票入账')
    settleForm.show = false
    await Promise.all([loadEntries(), loadPendingAccruals()])
  } catch (err: any) {
    message.error(err?.response?.data?.detail || '票到冲抵失败')
  }
}

onMounted(() => {
  void loadPendingAccruals()
})

const reclassifyVisible = ref(false)
async function handleReclassifySuccess() {
  await entryStore.fetchEntries()
}
</script>

<template>
  <div class="voucher-page">
    <div class="page-header">
      <div class="header-title-group">
        <NButton v-if="route.query.from" text size="small" @click="router.push(String(route.query.from))">
          <template #icon><i class="ri-arrow-left-line" /></template>
          返回结账向导
        </NButton>
        <h2>记账凭证</h2>
      </div>
      <div class="header-actions">
        <NButton size="small" secondary :disabled="filteredRows.length === 0" @click="handleExportExcel">
          <template #icon><i class="ri-download-2-line" /></template>
          导出 Excel
        </NButton>
        <NButton size="small" secondary @click="router.push({ path: '/vouchers/print', query: { month: targetMonth } })">
          <template #icon><i class="ri-printer-line" /></template>
          打印本月凭证
        </NButton>
        <NButton size="small" secondary @click="router.push({ path: '/vouchers/book', query: { month: targetMonth } })">
          <template #icon><i class="ri-booklet-line" /></template>
          装订凭证册
        </NButton>
        <NButton size="small" secondary @click="reclassifyVisible = true">
          <template #icon><i class="ri-exchange-funds-line" /></template>
          科目重分类
        </NButton>
        <NButton size="small" secondary @click="openAccrualForm">
          <template #icon><i class="ri-file-add-line" /></template>
          暂估入账
        </NButton>
        <label class="month-field">
          月份
          <SoloMonthPicker
            v-model:value="selectedMonth"
            clearable
            placeholder="全部月份"
            style="width: 132px;"
          />
        </label>
      </div>
    </div>

    <NSpin :show="loading">
      <p class="page-hint">
        按记账期间展示凭证与借贷分录科目。未关账期间保持草稿可随时调整，月度关账时统一生成正式凭证号封存。
      </p>

      <div v-if="pendingAccruals.length" class="section mb-4 accrual-section">
        <div class="section-label">
          未冲回暂估（{{ pendingAccruals.length }} 笔 · {{ formatMoney(Number(pendingAccrualTotal)) }}）
        </div>
        <NCard
          v-for="row in pendingAccruals"
          :key="row.entryId"
          :bordered="false"
          class="entry-card accrual-card"
        >
          <div class="accrual-row">
            <div class="accrual-main">
              <span class="cell-title">{{ row.summary }}</span>
              <span class="entry-sub">
                {{ row.businessDate }} · 预计取票 {{ row.expectedInvoiceDate || '—' }}
                <NTag v-if="row.overdueDays > 0" size="tiny" type="error" :bordered="false">
                  逾期 {{ row.overdueDays }} 天
                </NTag>
              </span>
            </div>
            <div class="accrual-actions">
              <span class="cell-amount">{{ formatMoney(Number(row.amount)) }}</span>
              <NButton size="tiny" secondary @click="openSettleForm(row)">票到冲抵</NButton>
              <NButton size="tiny" quaternary @click="handleReverseAccrual(row)">红冲</NButton>
            </div>
          </div>
        </NCard>
      </div>

      <div v-if="issues.length" class="section mb-4">
        <div class="section-label">{{ targetMonth }} 结账待处理记录 ({{ issues.length }})</div>
        <NCard v-for="issue in issues" :key="issue.entryId" :bordered="false" class="entry-card" @click="openEntry(issue.entryId)">
          <div class="entry-info">
            <span class="cell-title">{{ issue.title }}</span>
            <NButton size="tiny" @click.stop="openEntry(issue.entryId)">查看与处理</NButton>
          </div>
          <div class="entry-meta">
            <span>{{ issue.date }}</span>
            <NTag v-for="reason in issue.reasons" :key="reason" size="tiny" type="warning">
              {{ reasonLabels[reason] || reason }}
            </NTag>
          </div>
          <p v-if="issue.reasons.includes('missing_source')">请核对原始业务记录及关联；补齐来源后重新检查。</p>
        </NCard>
      </div>

      <section v-if="scopedEntries.length > 0 || hasActiveFilters" class="voucher-workspace" aria-label="记账凭证列表">
        <div class="summary-bar">
          <div class="summary-metrics">
            <span class="summary-item">
              共 <strong>{{ summary.voucherCount }}</strong> 张凭证
            </span>
            <span class="summary-divider" aria-hidden="true" />
            <span class="summary-item">
              借方合计 <strong class="tabular">{{ formatMoney(summary.debitTotal) }}</strong>
            </span>
            <span class="summary-divider" aria-hidden="true" />
            <span class="summary-item">
              贷方合计 <strong class="tabular">{{ formatMoney(summary.creditTotal) }}</strong>
            </span>
            <button
              v-if="summary.pendingDocCount > 0"
              type="button"
              class="summary-link warn"
              @click="billingStatusFilter = 'pending'"
            >
              {{ summary.pendingDocCount }} 笔待补单据
            </button>
            <button
              v-if="summary.uninvoicedCount > 0"
              type="button"
              class="summary-link info"
              @click="billingStatusFilter = 'no_invoice'"
            >
              {{ summary.uninvoicedCount }} 笔未开票收入
            </button>
          </div>
          <NButton
            v-if="pendingRows.length > 0"
            size="small"
            type="primary"
            ghost
            @click="goClosingWizard"
          >
            前往月度结账 ({{ pendingRows.length }} 笔待封存)
          </NButton>
        </div>

        <div class="table-toolbar">
          <NInput
            v-model:value="keyword"
            size="small"
            clearable
            class="toolbar-search"
            placeholder="搜摘要 / 科目 / 凭证号 / 交易方 / 发票号"
          >
            <template #prefix><i class="ri-search-line toolbar-search-icon" /></template>
          </NInput>
          <NSelect
            v-model:value="accountFilter"
            size="small"
            clearable
            filterable
            class="toolbar-account"
            placeholder="全部科目"
            :options="accountOptions"
          />
          <NSelect
            v-model:value="statusFilter"
            size="small"
            class="toolbar-select"
            placeholder="全部状态"
            :options="statusOptions"
          />
          <NSelect
            v-model:value="billingStatusFilter"
            size="small"
            clearable
            class="toolbar-doc"
            placeholder="全部单据"
            :options="billingStatusOptions"
          />
          <NSelect
            v-model:value="voucherKindFilter"
            size="small"
            clearable
            class="toolbar-select"
            placeholder="全部类型"
            :options="voucherKindOptions"
          />
          <NSelect
            v-model:value="sortBy"
            size="small"
            class="toolbar-sort"
            :options="sortOptions"
          />
          <NButton v-if="hasActiveFilters" size="small" quaternary @click="resetFilters">重置</NButton>
        </div>

        <div v-if="pagedRows.length > 0" class="voucher-table-wrap">
          <table class="voucher-ledger-table">
            <thead>
              <tr>
                <th class="col-ref">日期 / 凭证号</th>
                <th class="col-summary">摘要与单据</th>
                <th class="col-account">会计科目</th>
                <th class="col-amount">借方金额</th>
                <th class="col-amount">贷方金额</th>
                <th class="col-status">状态</th>
              </tr>
            </thead>
            <tbody
              v-for="row in pagedRows"
              :key="row.id"
              class="voucher-group"
              :class="{ 'is-reversed': row.voucherStatus === 'reversed' }"
              :data-entry-id="row.id"
              tabindex="0"
              role="link"
              :aria-label="`查看凭证 ${row.title || row.voucherRef || ''}`"
              @click="handleRowClick(row)"
              @keydown.enter.prevent="handleRowClick(row)"
              @keydown.space.prevent="handleRowClick(row)"
            >
              <template
                v-for="(meta, lineIdx) in [entryDisplayLines(row)]"
                :key="`${row.id}-meta`"
              >
                <tr v-if="meta.visibleLines.length === 0" class="voucher-line-row">
                  <td class="cell-ref-col" :rowspan="meta.rowCount">
                    <div class="cell-date">{{ row.occurDate || '—' }}</div>
                    <div class="cell-ref" :class="{ draft: !row.voucherRef }">
                      {{ row.voucherRef || '草稿' }}
                    </div>
                    <div v-if="row.isBackfill || isClosingVoucher(row) || isReversalVoucher(row)" class="ref-tags">
                      <span v-if="row.isBackfill" class="micro-tag primary">补记 · 原 {{ row.backfillFromPeriod || '' }}</span>
                      <span v-if="isClosingVoucher(row)" class="micro-tag neutral">结转</span>
                      <span v-if="isReversalVoucher(row)" class="micro-tag neutral">冲销</span>
                    </div>
                  </td>
                  <td class="cell-summary-col" :rowspan="meta.rowCount">
                    <div class="cell-title">{{ row.title || '未命名记录' }}</div>
                    <div class="cell-sub-row">
                      <span v-if="row.merchant" class="cell-merchant">{{ row.merchant }}</span>
                      <SoloStatusBadge :tone="docBadgeTone(row)" plain>
                        {{ voucherDocumentStatusLabel(row) }}
                      </SoloStatusBadge>
                    </div>
                  </td>
                  <td class="cell-account-col">
                    <span class="account-empty">—</span>
                  </td>
                  <td class="cell-amount-col" />
                  <td class="cell-amount-col" />
                  <td class="cell-status-col" :rowspan="meta.rowCount">
                    <NTag size="small" :bordered="false" :type="statusTagType(row.voucherStatus)">
                      {{ statusLabel(row.voucherStatus) }}
                    </NTag>
                  </td>
                </tr>

                <tr
                  v-for="(line, idx) in meta.visibleLines"
                  :key="`${row.id}-${lineIdx}-${idx}`"
                  class="voucher-line-row"
                  :class="{
                    'is-matched-account': Boolean(accountFilter && line.code === accountFilter),
                  }"
                >
                  <td v-if="idx === 0" class="cell-ref-col" :rowspan="meta.rowCount">
                    <div class="cell-date">{{ row.occurDate || '—' }}</div>
                    <div class="cell-ref" :class="{ draft: !row.voucherRef }">
                      {{ row.voucherRef || '草稿' }}
                    </div>
                    <div v-if="row.isBackfill || isClosingVoucher(row) || isReversalVoucher(row)" class="ref-tags">
                      <span v-if="row.isBackfill" class="micro-tag primary">补记 · 原 {{ row.backfillFromPeriod || '' }}</span>
                      <span v-if="isClosingVoucher(row)" class="micro-tag neutral">结转</span>
                      <span v-if="isReversalVoucher(row)" class="micro-tag neutral">冲销</span>
                    </div>
                  </td>
                  <td v-if="idx === 0" class="cell-summary-col" :rowspan="meta.rowCount">
                    <div class="cell-title">{{ row.title || '未命名记录' }}</div>
                    <div class="cell-sub-row">
                      <span v-if="row.merchant" class="cell-merchant">{{ row.merchant }}</span>
                      <SoloStatusBadge :tone="docBadgeTone(row)" plain>
                        {{ voucherDocumentStatusLabel(row) }}
                      </SoloStatusBadge>
                      <span v-if="meta.resolved.isEstimated" class="estimated-hint">预估科目</span>
                    </div>
                  </td>
                  <td class="cell-account-col">
                    <div class="account-line">
                      <span v-if="line.code" class="account-code">{{ line.code }}</span>
                      <span class="account-name">{{ line.name || '未指定科目' }}</span>
                    </div>
                    <div
                      v-if="formatAuxiliaryLineText(line.auxiliary) || line.quantity != null"
                      class="account-sub"
                    >
                      <span v-if="formatAuxiliaryLineText(line.auxiliary)" class="aux-chip">
                        {{ formatAuxiliaryLineText(line.auxiliary) }}
                      </span>
                      <span v-if="line.quantity != null" class="qty-meta">
                        {{ lineQuantityText(line.quantity, line.unitPrice, line.unit) }}
                      </span>
                    </div>
                  </td>
                  <td class="cell-amount-col">
                    <span v-if="line.side === 'debit'" class="cell-amount">
                      {{ formatMoney(line.amount) }}
                    </span>
                  </td>
                  <td class="cell-amount-col">
                    <span v-if="line.side === 'credit'" class="cell-amount">
                      {{ formatMoney(line.amount) }}
                    </span>
                  </td>
                  <td v-if="idx === 0" class="cell-status-col" :rowspan="meta.rowCount">
                    <NTag size="small" :bordered="false" :type="statusTagType(row.voucherStatus)">
                      {{ statusLabel(row.voucherStatus) }}
                    </NTag>
                  </td>
                </tr>

                <tr v-if="meta.collapsible" class="voucher-fold-row">
                  <td colspan="3" class="cell-fold-col">
                    <button
                      type="button"
                      class="fold-toggle-btn"
                      @click.stop="toggleExpand(row.id)"
                    >
                      <i :class="meta.expanded ? 'ri-arrow-up-s-line' : 'ri-arrow-down-s-line'" />
                      {{ meta.expanded ? '收起分录' : `展开其余 ${meta.hiddenCount} 行分录` }}
                    </button>
                  </td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>

        <div v-else class="filter-empty-state">
          <SoloEmpty
            icon="ri-filter-off-line"
            title="没有符合条件的凭证"
            description="换个科目或筛选条件，或清掉当前筛选看看全部凭证。"
          >
            <template #action>
              <NButton size="small" @click="resetFilters">清除筛选</NButton>
            </template>
          </SoloEmpty>
        </div>

        <div v-if="filteredRows.length > 0" class="table-pagination">
          <span class="pagination-count">共 {{ filteredRows.length }} 张凭证</span>
          <NPagination
            v-model:page="page"
            v-model:page-size="pageSize"
            :item-count="filteredRows.length"
            :page-sizes="[10, 20, 50]"
            size="small"
            show-size-picker
          />
        </div>
      </section>

      <div v-if="scopedEntries.length === 0 && !hasActiveFilters && !loading" class="empty-section">
        <SoloEmpty
          title="还没有记账凭证"
          description="一句话、一张发票或一条流水就能生成凭证，不用手填借贷。"
          icon="ri-file-list-3-line"
        >
          <template #action>
            <div class="empty-actions">
              <NButton type="primary" size="small" @click="router.push('/copilot')">
                去 AI 记账
              </NButton>
              <NButton size="small" @click="router.push('/invoices?import=true')">
                导入发票
              </NButton>
            </div>
          </template>
        </SoloEmpty>
      </div>
    </NSpin>

    <SoloDrawer
      v-model:show="accrualForm.show"
      title="暂估入账（票未到）"
      :width="520"
      :mask="false"
    >
      <div class="accrual-form">
        <p class="accrual-tip">
          月末货已到、票未到时按合同或入库单暂估。次月初会自动提示红冲，
          票到后在「票到冲抵」里按发票金额重新入账。暂估不含进项税额。
        </p>
        <div class="form-row">
          <label>供应商 / 对方</label>
          <NInput v-model:value="accrualForm.vendor" placeholder="例如：某某供应商" />
        </div>
        <div class="form-row">
          <label>金额（不含税）</label>
          <NInput v-model:value="accrualForm.amount" placeholder="0.00" />
        </div>
        <div class="form-row">
          <label>费用 / 存货分类</label>
          <NSelect
            v-model:value="accrualForm.category"
            :options="categoryOptions"
            filterable
            placeholder="选择分类"
          />
        </div>
        <div class="form-row">
          <label>业务日期</label>
          <NDatePicker
            v-model:formatted-value="accrualForm.businessDate"
            type="date"
            fast-month-select
            value-format="yyyy-MM-dd"
            style="width: 100%;"
          />
        </div>
        <div class="form-row">
          <label>预计取票日期</label>
          <NDatePicker
            v-model:formatted-value="accrualForm.expectedInvoiceDate"
            type="date"
            fast-month-select
            value-format="yyyy-MM-dd"
            style="width: 100%;"
          />
        </div>
        <div class="form-row">
          <label>
            暂估依据
            <SoloFieldHelp text="货到了发票没到时，填合同或订单作为估价来源" />
          </label>
          <NSelect v-model:value="accrualForm.basis" :options="basisOptions" />
        </div>
        <div class="form-row">
          <label>备注</label>
          <NInput v-model:value="accrualForm.notes" type="textarea" :autosize="{ minRows: 2 }" />
        </div>
      </div>
      <template #footer>
        <div class="modal-actions">
          <NButton size="small" quaternary @click="accrualForm.show = false">取消</NButton>
          <NButton size="small" type="primary" :loading="accrualSaving" @click="submitAccrual">
            确认暂估
          </NButton>
        </div>
      </template>
    </SoloDrawer>

    <SoloDrawer
      v-model:show="settleForm.show"
      title="票到冲抵"
      :width="460"
      :mask="false"
    >
      <div class="accrual-form">
        <p class="accrual-tip">
          将红冲这笔暂估（{{ settleForm.target?.summary }}），再按发票金额正式入账。
          两步在同一事务内完成，金额有差异时差额进当期成本。
        </p>
        <div class="form-row">
          <label>发票金额</label>
          <NInput v-model:value="settleForm.amount" placeholder="0.00" />
        </div>
        <div class="form-row">
          <label>发票号</label>
          <NInput v-model:value="settleForm.invoiceNumber" placeholder="选填，用于去重" />
        </div>
      </div>
      <template #footer>
        <div class="modal-actions">
          <NButton size="small" quaternary @click="settleForm.show = false">取消</NButton>
          <NButton size="small" type="primary" @click="submitSettle">确认冲抵</NButton>
        </div>
      </template>
    </SoloDrawer>

    <ReclassifyVoucherModal
      v-model:show="reclassifyVisible"
      :initial-month="targetMonth || getCurrentMonth()"
      @success="handleReclassifySuccess"
    />
  </div>
</template>

<style scoped>
.voucher-page {
  max-width: var(--page-width);
  margin: 0 auto;
}

.page-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  margin-bottom: 16px;
  flex-wrap: wrap;
}

.header-title-group {
  display: flex;
  align-items: center;
  gap: 8px;
}

.page-header h2 {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  color: var(--solo-text-primary);
}

.header-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.month-field {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  color: var(--solo-text-secondary);
}

.mb-4 {
  margin-bottom: 16px;
}

.page-hint {
  margin: 0 0 16px;
  font-size: 13px;
  color: var(--solo-text-muted);
}

.section {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.section-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--solo-text-secondary);
}

.entry-card {
  border-radius: var(--solo-radius-lg);
  cursor: pointer;
}

.entry-card:hover {
  box-shadow: var(--solo-shadow);
}

.entry-info {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}

.entry-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 6px;
  font-size: 12px;
  color: var(--solo-text-muted);
}

.entry-sub {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.accrual-card {
  border-left: 3px solid var(--solo-warning);
}

.accrual-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.accrual-main {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.accrual-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

/* ── 统一凭证工作区容器 ── */
.voucher-workspace {
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius-lg);
  background: var(--solo-bg-card);
  overflow: hidden;
}

.summary-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 12px 16px;
  background: var(--solo-bg-soft);
  border-bottom: 1px solid var(--solo-border-light);
}

.summary-metrics {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
  font-size: 13px;
  color: var(--solo-text-secondary);
}

.summary-item strong {
  color: var(--solo-text-primary);
  font-weight: 600;
}

.tabular {
  font-variant-numeric: tabular-nums;
}

.summary-divider {
  width: 1px;
  height: 12px;
  background: var(--solo-border);
}

.summary-link {
  border: 0;
  background: transparent;
  padding: 0;
  font: inherit;
  font-size: 12px;
  cursor: pointer;
  text-decoration: underline;
  text-underline-offset: 2px;
}

.summary-link.warn {
  color: var(--solo-warning);
}

.summary-link.info {
  color: var(--solo-primary);
}

.table-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 12px 16px;
  border-bottom: 1px solid var(--solo-border-light);
}

.toolbar-search {
  width: min(260px, 100%);
}

.toolbar-search-icon {
  color: var(--solo-text-muted);
  font-size: 14px;
}

.toolbar-account {
  width: 210px;
}

.toolbar-select {
  width: 124px;
}

.toolbar-doc {
  width: 148px;
}

.toolbar-sort {
  width: 124px;
}

/* ── 形态一：分录展平式凭证表 ── */
.voucher-table-wrap {
  width: 100%;
  overflow-x: auto;
}

.voucher-ledger-table {
  width: 100%;
  min-width: 900px;
  border-collapse: collapse;
  table-layout: fixed;
}

.voucher-ledger-table thead th {
  padding: 10px 12px;
  text-align: left;
  font-size: 12px;
  font-weight: 500;
  color: var(--solo-text-secondary);
  background: var(--solo-bg-card);
  border-bottom: 1px solid var(--solo-border);
  white-space: nowrap;
}

.voucher-ledger-table thead th.col-amount {
  text-align: right;
}

.col-ref {
  width: 156px;
}

.col-summary {
  width: 230px;
}

.col-account {
  width: auto;
}

.col-amount {
  width: 124px;
}

.col-status {
  width: 108px;
}

.voucher-group {
  cursor: pointer;
  border-bottom: 1px solid var(--solo-border);
  transition: background-color 120ms ease-out;
}

.voucher-group:last-child {
  border-bottom: 0;
}

.voucher-group:hover {
  background: var(--solo-bg-soft);
}

.voucher-group:focus-visible {
  outline: 2px solid var(--solo-primary);
  outline-offset: -2px;
}

.voucher-group.is-reversed {
  opacity: 0.58;
}

.voucher-group.is-reversed .cell-amount {
  text-decoration: line-through;
}

.voucher-ledger-table td {
  padding: 9px 12px;
  vertical-align: top;
  border-bottom: 1px solid var(--solo-border-light);
  font-size: 13px;
}

.voucher-group tr:last-child td {
  border-bottom: 0;
}

.cell-ref-col,
.cell-summary-col,
.cell-status-col {
  padding-top: 11px;
  padding-bottom: 11px;
}

.cell-date {
  font-size: 12.5px;
  color: var(--solo-text-secondary);
  font-variant-numeric: tabular-nums;
}

.cell-ref {
  margin-top: 2px;
  font-size: 11.5px;
  color: var(--solo-primary);
  font-family: var(--solo-font-mono);
  word-break: break-all;
}

.cell-ref.draft {
  color: var(--solo-text-muted);
  font-family: inherit;
}

.ref-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 5px;
}

.micro-tag {
  display: inline-flex;
  align-items: center;
  padding: 1px 6px;
  border-radius: var(--solo-radius-sm);
  font-size: 11px;
  line-height: 1.4;
}

.micro-tag.primary {
  color: var(--solo-primary);
  background: var(--solo-bg-blue-soft);
}

.micro-tag.neutral {
  color: var(--solo-text-secondary);
  background: var(--solo-bg-soft);
}

.cell-title {
  font-size: 13.5px;
  font-weight: 500;
  color: var(--solo-text-primary);
  line-height: 1.4;
  word-break: break-word;
}

.cell-sub-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 4px;
}

.cell-merchant {
  font-size: 12px;
  color: var(--solo-text-muted);
  max-width: 140px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.estimated-hint {
  font-size: 11px;
  color: var(--solo-text-muted);
}

.voucher-line-row.is-matched-account .cell-account-col,
.voucher-line-row.is-matched-account .cell-amount-col {
  background: var(--solo-bg-blue-soft);
}

.account-line {
  display: flex;
  align-items: baseline;
  gap: 8px;
  line-height: 1.45;
}

.account-code {
  flex-shrink: 0;
  font-family: var(--solo-font-mono);
  font-size: 12px;
  color: var(--solo-text-secondary);
}

.account-name {
  color: var(--solo-text-primary);
  font-weight: 450;
  word-break: break-word;
}

.account-empty {
  color: var(--solo-text-muted);
}

.account-sub {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 3px;
}

.aux-chip {
  display: inline-flex;
  align-items: center;
  padding: 1px 6px;
  border-radius: var(--solo-radius-sm);
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
  font-size: 11px;
}

.qty-meta {
  font-size: 11.5px;
  color: var(--solo-text-muted);
  font-variant-numeric: tabular-nums;
}

.cell-amount-col {
  text-align: right;
  white-space: nowrap;
}

.cell-amount {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--solo-text-primary);
  font-variant-numeric: tabular-nums;
}

.cell-status-col {
  white-space: nowrap;
}

.cell-fold-col {
  padding: 6px 12px;
}

.fold-toggle-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border: 0;
  background: transparent;
  padding: 2px 4px;
  border-radius: var(--solo-radius-sm);
  font: inherit;
  font-size: 12px;
  color: var(--solo-primary);
  cursor: pointer;
}

.fold-toggle-btn:hover {
  background: var(--solo-bg-blue-soft);
}

.filter-empty-state {
  padding: 36px 16px;
}

.table-pagination {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 12px 16px;
  border-top: 1px solid var(--solo-border-light);
}

.pagination-count {
  font-size: 12.5px;
  color: var(--solo-text-muted);
}

.empty-section {
  margin-top: 48px;
}

.empty-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.accrual-form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.accrual-tip {
  margin: 0;
  font-size: 12px;
  line-height: 1.7;
  color: var(--solo-text-muted);
}

.form-row {
  display: grid;
  grid-template-columns: 110px 1fr;
  align-items: center;
  gap: 10px;
  font-size: 13px;
}

.modal-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

@media (max-width: 760px) {
  .toolbar-search,
  .toolbar-account,
  .toolbar-select,
  .toolbar-doc,
  .toolbar-sort {
    width: 100%;
  }
}
</style>
