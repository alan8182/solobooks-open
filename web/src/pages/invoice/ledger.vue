<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { usePageRefresh } from '@/composables/usePageRefresh'
import { computed, h, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NButton, NInput, NSelect, NSpin, NTag, useMessage } from 'naive-ui'
import type { DataTableColumns, DataTableRowKey } from 'naive-ui'
import {
  backfillInvoices,
  discardInvoice,
  getInvoices,
  getInvoiceSummary,
  getParkedAttachmentCount,
  rebookInvoice,
} from '@/api/invoices'
import type { InvoiceImportRow, InvoiceLedgerItem, InvoiceSummaryResponse } from '@/api/invoices'
import { deleteEntry } from '@/api/record'
import { getReceivableInvoiceSummary } from '@/api/receivableInvoice'
import { getPurchaseInvoiceSummary } from '@/api/purchaseInvoice'
import { listReceiptImports } from '@/api/receiptImport'
import { useDeleteConfirm } from '@/composables/useDeleteConfirm'
import { SoloFieldHelp, SoloMonthPicker, SoloTable } from '@/components/ui'
import { formatDate, formatMoney, getCurrentMonth } from '@/utils/format'
import {
  detectInvoicePreset,
  getPresetRange,
  resolveInvoiceDefaultPeriod,
  type InvoicePeriodPreset,
} from '@/utils/invoicePeriod'
import { accountingErrorText } from '@/utils/errors'
import { originalDocumentCellText } from '@/utils/invoiceAttachments'
import {
  canDeleteInvoiceLedgerRow,
  canDiscardInvoiceLedgerRow,
  canRebookInvoiceLedgerRow,
} from '@/utils/invoiceImport'
import InvoiceAttachmentDrawer from '@/components/business/InvoiceAttachmentDrawer.vue'
import ReceiptImportModal from '@/pages/closing-wizard/components/ReceiptImportModal.vue'
import InvoiceImportDrawer from './InvoiceImportDrawer.vue'
import ReceivableWorkbench from './components/ReceivableWorkbench.vue'
import PurchaseInvoiceWorkbench from './components/PurchaseInvoiceWorkbench.vue'
import OtherReceiptsWorkbench from './components/OtherReceiptsWorkbench.vue'

type InvoiceTab = 'ledger' | 'sales' | 'purchase' | 'receipts'

function resolveTab(raw: unknown): InvoiceTab {
  if (raw === 'sales' || raw === 'purchase' || raw === 'receipts') return raw
  return 'ledger'
}

const route = useRoute()
const router = useRouter()
const message = useMessage()
const { confirmDelete } = useDeleteConfirm()

const currentMonth = getCurrentMonth()
// 显式传入 month（如从其他页深链跳转）时尊重入参，不做默认期间判定
const explicitMonth =
  typeof route.query.month === 'string' && route.query.month ? route.query.month : ''
const activeTab = ref<InvoiceTab>(resolveTab(route.query.tab))
const initialRange = explicitMonth
  ? { from: explicitMonth, to: explicitMonth }
  : getPresetRange('thisQuarter', currentMonth)
const monthFrom = ref<string>(initialRange.from)
const monthTo = ref<string>(initialRange.to)
const workbenchRefreshKey = ref(0)
const periodReady = ref(Boolean(explicitMonth))
const fallbackNotice = ref(false)
// 仍处于「按当前页签数据自动判定默认期间」状态；用户手动改过期间后切换页签不再重算
const periodAutoResolved = ref(!explicitMonth)

const direction = ref<string>(typeof route.query.direction === 'string' ? route.query.direction : '')
const posting = ref<string>('')
const keyword = ref('')
const loading = ref(false)
const items = ref<InvoiceLedgerItem[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const summary = ref<InvoiceSummaryResponse | null>(null)
const backfilling = ref(false)
const showImport = ref(false)
const showReceiptImport = ref(false)

// 原件归档：行级抽屉 + 未匹配原件抽屉
const parkedCount = ref(0)
const showAttachments = ref(false)
const activeInvoice = ref<InvoiceLedgerItem | null>(null)
const showParked = ref(false)
const importDrawerRef = ref<InstanceType<typeof InvoiceImportDrawer> | null>(null)
const checkedRowKeys = ref<DataTableRowKey[]>([])
const deletingId = ref<string | null>(null)
const rebookingId = ref<string | null>(null)
const discardingId = ref<string | null>(null)
const rebookPendingCount = ref(0)
const batchDeleting = ref(false)

const selectedDeletableRows = computed(() =>
  items.value.filter((row) => checkedRowKeys.value.includes(row.id) && canDeleteInvoiceLedgerRow(row)),
)

const subtitleText = computed(() => {
  if (activeTab.value === 'sales') {
    return '按客户核对每笔收款的开票状态，支持批量归属客户、关联销项发票或标记无需开票。'
  }
  if (activeTab.value === 'purchase') {
    return '按供应商归集缺票支出，支持快速关联进项发票或批量标记无票、已有收据。'
  }
  if (activeTab.value === 'receipts') {
    return '统一管理财政非税票据、完税证明、境外账单与普通收据，与增值税发票台账隔离，支持原件预览下载与税前扣除口径核对。'
  }
  return '统一管理进项/销项已入账发票、电子原件与红冲重记，点击行直达对应记账凭证。'
})

function changeTab(tab: InvoiceTab) {
  if (activeTab.value === tab) return
  const nextQuery = { ...route.query }
  if (tab === 'ledger') {
    delete nextQuery.tab
  } else {
    nextQuery.tab = tab
  }
  void router.replace({ query: nextQuery })
  void activateTab(tab)
}

async function activateTab(tab: InvoiceTab) {
  if (activeTab.value === tab) return
  if (periodAutoResolved.value) {
    periodReady.value = false
    activeTab.value = tab
    await resolveDefaultPeriodForTab(tab)
  } else {
    activeTab.value = tab
  }
  if (tab === 'ledger') {
    page.value = 1
    void load()
  }
}

const activePreset = computed<InvoicePeriodPreset>(() =>
  detectInvoicePreset(currentMonth, monthFrom.value, monthTo.value),
)

function markPeriodManual() {
  periodAutoResolved.value = false
  fallbackNotice.value = false
}

function applyPreset(preset: Exclude<InvoicePeriodPreset, 'custom'>) {
  const range = getPresetRange(preset, currentMonth)
  monthFrom.value = range.from
  monthTo.value = range.to
  markPeriodManual()
  if (activeTab.value === 'ledger') {
    page.value = 1
    void load()
  }
}

function updateMonthFrom(val: string | null) {
  monthFrom.value = val || ''
  markPeriodManual()
  if (activeTab.value === 'ledger') {
    page.value = 1
    void load()
  }
}

function updateMonthTo(val: string | null) {
  monthTo.value = val || ''
  markPeriodManual()
  if (activeTab.value === 'ledger') {
    page.value = 1
    void load()
  }
}

/**
 * 各页签按自己的数据口径判断当前季度是否已有数据：
 * 台账看已入账发票、销项工作台看收款、进项工作台看待收票支出、其他票据看收据。
 * 探测失败时保持本季，不擅自回退。
 */
async function tabHasCurrentQuarterData(tab: InvoiceTab, from: string, to: string): Promise<boolean> {
  try {
    if (tab === 'sales') {
      const data = await getReceivableInvoiceSummary({ month_from: from, month_to: to })
      return Number(data?.totals?.receiptCount || 0) + Number(data?.totals?.refundCount || 0) > 0
    }
    if (tab === 'purchase') {
      const data = await getPurchaseInvoiceSummary({
        month_from: from,
        month_to: to,
        status: 'pending',
      })
      return Number(data?.totals?.expenseCount || 0) > 0
    }
    if (tab === 'receipts') {
      const data = await listReceiptImports({ month_from: from, month_to: to, page: 1, page_size: 1 })
      return Number(data?.total || 0) > 0 || Number(data?.summary?.totalCount || 0) > 0
    }
    const data = await getInvoiceSummary({ month_from: from, month_to: to })
    return Number(data?.totals?.incomeCount || 0) + Number(data?.totals?.expenseCount || 0) > 0
  } catch {
    return true
  }
}

async function resolveDefaultPeriodForTab(tab: InvoiceTab) {
  periodReady.value = false
  const quarter = getPresetRange('thisQuarter', currentMonth)
  const hasData = await tabHasCurrentQuarterData(tab, quarter.from, quarter.to)
  const resolved = resolveInvoiceDefaultPeriod(currentMonth, hasData)
  monthFrom.value = resolved.range.from
  monthTo.value = resolved.range.to
  fallbackNotice.value = resolved.fellBack
  page.value = 1
  periodReady.value = true
}

function refreshCurrent() {
  if (activeTab.value === 'ledger') {
    void load()
  } else {
    workbenchRefreshKey.value += 1
  }
}

function openImport() {
  showImport.value = true
}

const directionOptions = [
  { label: '全部方向', value: '' },
  { label: '销项', value: 'income' },
  { label: '进项', value: 'expense' },
]

const postingOptions = [
  { label: '全部状态', value: '' },
  { label: '待过账', value: 'pending' },
  { label: '已过账', value: 'posted' },
  { label: '待重新入账', value: 'rebook' },
]

const totals = computed(() => summary.value?.totals)

async function load() {
  if (!periodReady.value) return
  loading.value = true
  try {
    const [list, summaryData, rebookPending] = await Promise.all([
      getInvoices({
        month_from: monthFrom.value || undefined,
        month_to: monthTo.value || undefined,
        direction: direction.value || undefined,
        posting: posting.value || undefined,
        keyword: keyword.value.trim() || undefined,
        page: page.value,
        page_size: pageSize.value,
      }),
      getInvoiceSummary({
        month_from: monthFrom.value || undefined,
        month_to: monthTo.value || undefined,
      }),
      // 红冲退回的发票可能不在当前筛选月份内，单独取跨期计数做提醒
      getInvoices({ posting: 'rebook', page: 1, page_size: 1 }),
    ])
    items.value = list.items
    total.value = list.total
    summary.value = summaryData
    rebookPendingCount.value = rebookPending.total
    checkedRowKeys.value = []
  } catch {
    message.error('加载发票台账失败')
  } finally {
    loading.value = false
  }
  loadParkedCount()
}

/** 跳到「待重新入账」筛选（清掉月份/方向，跨期展示全部退回发票） */
function showRebookPending() {
  posting.value = 'rebook'
  monthFrom.value = ''
  monthTo.value = ''
  markPeriodManual()
  direction.value = ''
  keyword.value = ''
  page.value = 1
  load()
}

async function loadParkedCount() {
  try {
    parkedCount.value = (await getParkedAttachmentCount()).count
  } catch {
    // 提醒条失败不打扰主列表
  }
}

function openAttachments(row: InvoiceLedgerItem) {
  activeInvoice.value = row
  showAttachments.value = true
}

async function onChanged() {
  await load()
  workbenchRefreshKey.value += 1
}

function generateFromParked(rows: InvoiceImportRow[]) {
  showParked.value = false
  void importDrawerRef.value?.openWithRows(rows)
}

function search() {
  page.value = 1
  load()
}

function openEntry(row: InvoiceLedgerItem, event?: MouseEvent) {
  const target = event?.target
  if (
    target instanceof Element &&
    target.closest('.n-data-table-td--selection, .n-checkbox, button, a, .attachment-link')
  ) {
    return
  }
  if (!row.entryId) {
    if (row.rebookAvailable) {
      message.info('该发票已红冲退回，可点击「重新入账」生成草稿凭证')
    } else {
      message.warning('该发票没有关联凭证（可能是历史回填数据）')
    }
    return
  }
  router.push(`/vouchers/${row.entryId}`)
}

function confirmDeleteSingle(row: InvoiceLedgerItem) {
  if (!row.entryId || !canDeleteInvoiceLedgerRow(row)) return
  const label = row.invoiceNumber ? `发票 ${row.invoiceNumber}` : (row.itemName || '该发票')
  confirmDelete({
    content: `确定删除待过账的${label}吗？对应的未过账凭证将一并删除；如有电子原件将自动退回暂存区保留。`,
    onConfirm: async () => {
      deletingId.value = row.id
      try {
        await deleteEntry(row.entryId!)
        message.success('已删除发票及对应待过账凭证')
        await onChanged()
      } catch (err) {
        message.error(accountingErrorText(err, '删除发票失败'))
      } finally {
        deletingId.value = null
      }
    },
  })
}

async function confirmRebook(row: InvoiceLedgerItem) {
  if (!canRebookInvoiceLedgerRow(row) || rebookingId.value) return
  rebookingId.value = row.id
  try {
    const result = await rebookInvoice(row.id)
    const ref = result.voucherRef || '草稿凭证'
    message.success(`已重新入账（${ref}），请核对后过账`)
    await onChanged()
  } catch (err) {
    message.error(accountingErrorText(err, '重新入账失败'))
  } finally {
    rebookingId.value = null
  }
}

function confirmDiscard(row: InvoiceLedgerItem) {
  if (!canDiscardInvoiceLedgerRow(row) || discardingId.value) return
  const label = row.invoiceNumber ? `发票 ${row.invoiceNumber}` : (row.itemName || '该发票')
  confirmDelete({
    title: '确认不再入账',
    content: `确定不再入账并删除${label}吗？发票台账行将被删除，已归档的电子原件会退回「未匹配暂存」保留。`,
    positiveText: '不再入账',
    onConfirm: async () => {
      discardingId.value = row.id
      try {
        await discardInvoice(row.id)
        message.success('已删除，电子原件已退回暂存区')
        await onChanged()
      } catch (err) {
        message.error(accountingErrorText(err, '删除发票失败'))
      } finally {
        discardingId.value = null
      }
    },
  })
}

function confirmBatchDelete() {
  const targets = selectedDeletableRows.value
  if (targets.length === 0 || batchDeleting.value) return
  confirmDelete({
    title: '确认批量删除',
    content: `确定删除选中的 ${targets.length} 张待过账发票吗？对应的未过账凭证将一并删除；如有电子原件将自动退回暂存区保留。`,
    onConfirm: async () => {
      batchDeleting.value = true
      let deleted = 0
      let failed = 0
      let firstError = ''
      try {
        for (const row of targets) {
          if (!row.entryId) continue
          try {
            await deleteEntry(row.entryId)
            deleted++
          } catch (err) {
            failed++
            if (!firstError) firstError = accountingErrorText(err, '删除失败')
          }
        }
        if (failed === 0) {
          message.success(`已删除 ${deleted} 张待过账发票`)
        } else {
          message.warning(`已删除 ${deleted} 张，${failed} 张未能删除（${firstError}）`)
        }
        checkedRowKeys.value = []
        await onChanged()
      } finally {
        batchDeleting.value = false
      }
    },
  })
}

async function runBackfill() {
  backfilling.value = true
  try {
    const result = await backfillInvoices()
    message.success(`已扫描 ${result.scanned} 条历史记录，新增 ${result.created} 张发票`)
    await onChanged()
  } catch {
    message.error('回填失败，请稍后重试')
  } finally {
    backfilling.value = false
  }
}

const columns: DataTableColumns<InvoiceLedgerItem> = [
  {
    type: 'selection',
    disabled: (row: InvoiceLedgerItem) => !canDeleteInvoiceLedgerRow(row),
  },
  {
    title: '类型',
    key: 'direction',
    width: 70,
    render(row) {
      return h(
        NTag,
        {
          size: 'small',
          type: row.direction === 'income' ? 'success' : 'info',
          bordered: false,
        },
        { default: () => (row.direction === 'income' ? '销项' : '进项') },
      )
    },
  },
  {
    title: '开票日期',
    key: 'invoiceDate',
    width: 110,
    className: 'mono',
    render(row) {
      return row.invoiceDate ? formatDate(row.invoiceDate) : '—'
    },
  },
  {
    title: '发票号码',
    key: 'invoiceNumber',
    width: 170,
    className: 'mono',
    render(row) {
      return row.invoiceNumber || '—'
    },
  },
  {
    title: '对方单位',
    key: 'counterparty',
    minWidth: 160,
    ellipsis: { tooltip: true },
    render(row) {
      return (row.direction === 'income' ? row.buyerName : row.sellerName) || '—'
    },
  },
  {
    title: '货物/服务',
    key: 'itemName',
    width: 160,
    ellipsis: { tooltip: true },
    render(row) {
      return row.itemName || '—'
    },
  },
  {
    title: '不含税',
    key: 'amountExclTax',
    width: 120,
    align: 'right',
    className: 'amount-cell',
    render(row) {
      return formatMoney(Number(row.amountExclTax))
    },
  },
  {
    title: '税额',
    key: 'taxAmount',
    width: 100,
    align: 'right',
    className: 'amount-cell',
    render(row) {
      return formatMoney(Number(row.taxAmount))
    },
  },
  {
    title: '价税合计',
    key: 'amountInclTax',
    width: 120,
    align: 'right',
    className: 'amount-cell balance',
    render(row) {
      return formatMoney(Number(row.amountInclTax))
    },
  },
  {
    title: '原件',
    key: 'attachments',
    width: 140,
    render(row) {
      const children: ReturnType<typeof h>[] = [
        h(
          'span',
          {
            class: 'attachment-link',
            title: '查看/补传电子原件（XML/PDF/OFD）',
            onClick: (event: MouseEvent) => {
              event.stopPropagation()
              openAttachments(row)
            },
          },
          originalDocumentCellText(row.attachmentCount, row.hasOriginalXml),
        ),
      ]
      if (row.verifyStatus === 'verified') {
        children.push(
          h(NTag, { size: 'tiny', type: 'success', bordered: false, style: 'margin-left: 6px;' }, () => '已查验'),
        )
      }
      return h('div', { style: 'display:flex;align-items:center;' }, children)
    },
  },
  {
    title: '凭证号',
    key: 'voucherRef',
    width: 130,
    render(row) {
      if (row.rebookAvailable) {
        return h(NTag, { size: 'small', type: 'warning', bordered: false }, () => '待重新入账')
      }
      if (row.voucherStatus === 'reversed') {
        return h(NTag, { size: 'small', type: 'default', bordered: false }, () => '已冲销')
      }
      return row.voucherRef || '待过账'
    },
  },
  {
    title: '操作',
    key: 'actions',
    width: 170,
    align: 'center',
    render(row) {
      if (canRebookInvoiceLedgerRow(row)) {
        return h('div', { class: 'row-actions' }, [
          h(
            NButton,
            {
              size: 'tiny',
              text: true,
              type: 'primary',
              loading: rebookingId.value === row.id,
              onClick: (event: MouseEvent) => {
                event.stopPropagation()
                void confirmRebook(row)
              },
            },
            { default: () => '重新入账' },
          ),
          h(
            NButton,
            {
              size: 'tiny',
              text: true,
              type: 'error',
              loading: discardingId.value === row.id,
              disabled: rebookingId.value !== null,
              onClick: (event: MouseEvent) => {
                event.stopPropagation()
                confirmDiscard(row)
              },
            },
            { default: () => '不再入账' },
          ),
        ])
      }
      if (canDeleteInvoiceLedgerRow(row)) {
        return h(
          NButton,
          {
            size: 'tiny',
            type: 'error',
            ghost: true,
            loading: deletingId.value === row.id,
            onClick: (event: MouseEvent) => {
              event.stopPropagation()
              confirmDeleteSingle(row)
            },
          },
          { default: () => '删除' },
        )
      }
      if (row.entryId) {
        return h(
          NButton,
          {
            size: 'tiny',
            text: true,
            type: 'primary',
            onClick: (event: MouseEvent) => {
              event.stopPropagation()
              router.push(`/vouchers/${row.entryId}`)
            },
          },
          { default: () => '查看凭证' },
        )
      }
      return '—'
    },
  },
]

const pagination = computed(() => ({
  page: page.value,
  pageSize: pageSize.value,
  itemCount: total.value,
  pageSizes: [20, 50, 100],
  showSizePicker: true,
  onChange: (p: number) => {
    page.value = p
    load()
  },
  onUpdatePageSize: (s: number) => {
    pageSize.value = s
    page.value = 1
    load()
  },
}))

onMounted(async () => {
  if (!explicitMonth) {
    await resolveDefaultPeriodForTab(activeTab.value)
  }
  load()
  if (route.query.import === 'true' || route.query.import === '1') {
    showImport.value = true
  }
})

watch(() => route.query.tab, (val) => {
  const tab = resolveTab(val)
  if (tab !== activeTab.value) {
    void activateTab(tab)
  }
})

watch(() => route.query.import, (val) => {
  if (val === 'true' || val === '1') {
    showImport.value = true
  }
})

watch(() => route.query.direction, (val) => {
  if (typeof val === 'string' && val !== direction.value) {
    direction.value = val
    page.value = 1
    void load()
  }
})

// 从别的标签切回来时静默重拉，避免对着旧数字干活
usePageRefresh(refreshCurrent)
</script>

<template>
  <div class="report-container invoice-hub-page">
    <div class="report-header">
      <div class="report-header-left">
        <div class="report-title-section">
          <h2>发票管理</h2>
          <p class="report-subtitle">{{ subtitleText }}</p>
        </div>
      </div>
      <div class="report-header-right">
        <NButton
          v-if="activeTab === 'receipts'"
          type="primary"
          @click="showReceiptImport = true"
        >
          上传其他凭证
        </NButton>
        <template v-else>
          <NButton
            v-if="activeTab === 'ledger' && selectedDeletableRows.length > 0"
            type="error"
            secondary
            :loading="batchDeleting"
            @click="confirmBatchDelete"
          >
            批量删除（{{ selectedDeletableRows.length }}）
          </NButton>
          <NButton
            v-if="activeTab === 'ledger'"
            secondary
            :loading="backfilling"
            @click="runBackfill"
          >
            回填历史发票
          </NButton>
          <NButton type="primary" @click="openImport">导入发票</NButton>
        </template>
      </div>
    </div>

    <div class="workbench-toolbar">
      <div class="workbench-tabs" role="tablist" aria-label="发票管理视角">
        <button
          type="button"
          role="tab"
          :aria-selected="activeTab === 'ledger'"
          class="workbench-tab"
          :class="{ 'is-active': activeTab === 'ledger' }"
          @click="changeTab('ledger')"
        >
          发票台账
        </button>
        <button
          type="button"
          role="tab"
          :aria-selected="activeTab === 'sales'"
          class="workbench-tab"
          :class="{ 'is-active': activeTab === 'sales' }"
          @click="changeTab('sales')"
        >
          销项 · 待开票
        </button>
        <button
          type="button"
          role="tab"
          :aria-selected="activeTab === 'purchase'"
          class="workbench-tab"
          :class="{ 'is-active': activeTab === 'purchase' }"
          @click="changeTab('purchase')"
        >
          进项 · 待收票
        </button>
        <button
          type="button"
          role="tab"
          :aria-selected="activeTab === 'receipts'"
          class="workbench-tab"
          :class="{ 'is-active': activeTab === 'receipts' }"
          @click="changeTab('receipts')"
        >
          其他票据
        </button>
      </div>

      <div class="period-controls">
        <div class="period-presets" role="group" aria-label="快捷期间">
          <button
            type="button"
            class="preset-btn"
            :class="{ 'is-active': activePreset === 'thisMonth' }"
            @click="applyPreset('thisMonth')"
          >
            本月
          </button>
          <button
            type="button"
            class="preset-btn"
            :class="{ 'is-active': activePreset === 'lastMonth' }"
            @click="applyPreset('lastMonth')"
          >
            上月
          </button>
          <button
            type="button"
            class="preset-btn"
            :class="{ 'is-active': activePreset === 'thisQuarter' }"
            @click="applyPreset('thisQuarter')"
          >
            本季
          </button>
          <button
            type="button"
            class="preset-btn"
            :class="{ 'is-active': activePreset === 'lastQuarter' }"
            @click="applyPreset('lastQuarter')"
          >
            上季
          </button>
        </div>
        <span v-if="fallbackNotice" class="period-fallback-hint">
          本季暂无数据，已自动显示上季
        </span>

        <div class="period-range">
          <SoloMonthPicker
            :value="monthFrom || null"
            size="small"
            clearable
            placeholder="起始月份"
            style="width: 118px;"
            @update:value="updateMonthFrom"
          />
          <span class="range-sep">至</span>
          <SoloMonthPicker
            :value="monthTo || null"
            size="small"
            clearable
            placeholder="截止月份"
            style="width: 118px;"
            @update:value="updateMonthTo"
          />
        </div>

        <NButton size="small" secondary @click="refreshCurrent">刷新</NButton>
      </div>
    </div>

    <div v-if="!periodReady" class="period-resolving">
      <NSpin size="small" />
    </div>

    <div v-if="activeTab === 'ledger' && periodReady" class="ledger-body">
      <section class="kpi-strip" aria-label="发票台账汇总">
        <div class="kpi-cell">
          <span class="kpi-label">
            销项价税合计
            <SoloFieldHelp term="销项" />
          </span>
          <span class="kpi-value is-income">{{ formatMoney(Number(totals?.incomeAmount || 0)) }}</span>
          <span class="kpi-sub">{{ totals?.incomeCount || 0 }} 张 · 税额 {{ formatMoney(Number(totals?.incomeTax || 0)) }}</span>
        </div>

        <div class="kpi-cell">
          <span class="kpi-label">
            进项价税合计
            <SoloFieldHelp term="进项" />
          </span>
          <span class="kpi-value is-expense">{{ formatMoney(Number(totals?.expenseAmount || 0)) }}</span>
          <span class="kpi-sub">{{ totals?.expenseCount || 0 }} 张 · 税额 {{ formatMoney(Number(totals?.expenseTax || 0)) }}</span>
        </div>

        <div class="kpi-cell">
          <span class="kpi-label">税额净额（销项-进项）</span>
          <span class="kpi-value">{{ formatMoney(Number(totals?.netTax || 0)) }}</span>
          <span class="kpi-sub">仅作参考，申报口径以税务作业包为准</span>
        </div>
      </section>

      <!-- 红冲退回提醒条：跨期统计，点击跳到「待重新入账」筛选 -->
      <div v-if="rebookPendingCount > 0" class="rebook-banner">
        <span class="rebook-text">有 {{ rebookPendingCount }} 张红冲退回的发票待重新入账（电子原件仍保留在发票上）</span>
        <NButton size="tiny" secondary @click="showRebookPending">去处理</NButton>
      </div>

      <!-- 未匹配原件提醒条：原件已归档但台账还没有对应发票 -->
      <div v-if="parkedCount > 0" class="parked-banner">
        <span class="parked-text">有 {{ parkedCount }} 份未匹配的发票原件（XML 已归档，还没入账）</span>
        <NButton size="tiny" secondary @click="showParked = true">去处理</NButton>
      </div>

      <section class="workbench-panel">
        <div class="panel-toolbar">
          <div class="panel-filters">
            <NSelect
              v-model:value="direction"
              :options="directionOptions"
              size="small"
              style="width: 112px;"
              @update:value="search"
            />
            <NSelect
              v-model:value="posting"
              :options="postingOptions"
              size="small"
              style="width: 120px;"
              @update:value="search"
            />
            <NInput
              v-model:value="keyword"
              size="small"
              placeholder="发票号 / 对方 / 项目"
              style="width: 220px;"
              clearable
              @keyup.enter="search"
            />
            <NButton size="small" type="primary" secondary @click="search">查询</NButton>
          </div>
          <div class="panel-meta">共 {{ total }} 张发票</div>
        </div>

        <SoloTable
          :columns="columns"
          :data="items"
          :loading="loading"
          :scroll-x="1410"
          :pagination="pagination"
          :checked-row-keys="checkedRowKeys"
          remote
          clickable
          empty-title="本期没有发票"
          empty-description="该期间没有发票记录；可批量导入或回填历史发票。"
          @update:checked-row-keys="(keys: DataTableRowKey[]) => { checkedRowKeys = keys }"
          @row-click="openEntry"
        >
          <template #empty-action>
            <NButton size="small" @click="openImport">
              导入发票
            </NButton>
          </template>
        </SoloTable>
      </section>
    </div>

    <ReceivableWorkbench
      v-else-if="activeTab === 'sales' && periodReady"
      :month-from="monthFrom"
      :month-to="monthTo"
      :refresh-key="workbenchRefreshKey"
    />

    <OtherReceiptsWorkbench
      v-else-if="activeTab === 'receipts' && periodReady"
      :month-from="monthFrom"
      :month-to="monthTo"
      :refresh-key="workbenchRefreshKey"
      @upload="showReceiptImport = true"
    />

    <PurchaseInvoiceWorkbench
      v-else-if="activeTab === 'purchase' && periodReady"
      :month-from="monthFrom"
      :month-to="monthTo"
      :refresh-key="workbenchRefreshKey"
    />

    <!-- 发票导入抽屉：三个视角共享，原地导入不丢上下文 -->
    <InvoiceImportDrawer ref="importDrawerRef" v-model:show="showImport" @success="onChanged" />

    <!-- 其他入账凭证上传弹窗 -->
    <ReceiptImportModal v-model:show="showReceiptImport" @imported="onChanged" />

    <!-- 原件抽屉：行级管理 + 未匹配暂存 -->
    <InvoiceAttachmentDrawer
      :show="showAttachments"
      :invoice="activeInvoice"
      @update:show="showAttachments = $event"
      @changed="onChanged"
    />
    <InvoiceAttachmentDrawer
      :show="showParked"
      :invoice="null"
      @update:show="showParked = $event"
      @changed="onChanged"
      @generate="generateFromParked"
    />
  </div>
</template>

<style scoped>
.invoice-hub-page .report-header {
  align-items: flex-start;
  margin-bottom: 16px;
}

.invoice-hub-page .report-header-right {
  display: flex;
  align-items: center;
  gap: 8px;
}

.workbench-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px 16px;
  padding: 10px 14px;
  margin-bottom: 16px;
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg);
}

.workbench-tabs {
  display: inline-flex;
  align-items: center;
  padding: 3px;
  background: var(--solo-bg-soft);
  border-radius: var(--solo-radius);
  gap: 2px;
}

.workbench-tab {
  appearance: none;
  border: none;
  background: transparent;
  padding: 6px 14px;
  border-radius: var(--solo-radius-sm);
  font-size: 13px;
  font-weight: 500;
  color: var(--solo-text-secondary);
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease;
  white-space: nowrap;
}

.workbench-tab:hover:not(.is-active) {
  color: var(--solo-text-primary);
}

.workbench-tab.is-active {
  background: var(--solo-bg-card);
  color: var(--solo-primary);
  font-weight: 600;
  box-shadow: var(--solo-shadow-sm);
}

.period-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.period-presets {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px;
  background: var(--solo-bg-soft);
  border-radius: var(--solo-radius);
}

.preset-btn {
  appearance: none;
  border: none;
  background: transparent;
  padding: 4px 10px;
  border-radius: var(--solo-radius-sm);
  font-size: 12px;
  font-weight: 500;
  color: var(--solo-text-secondary);
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease;
}

.preset-btn:hover:not(.is-active) {
  color: var(--solo-text-primary);
}

.preset-btn.is-active {
  background: var(--solo-bg-card);
  color: var(--solo-primary);
  font-weight: 600;
  box-shadow: var(--solo-shadow-sm);
}

.period-range {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.range-sep {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.period-fallback-hint {
  font-size: 12px;
  color: var(--solo-text-muted);
  white-space: nowrap;
}

.period-resolving {
  display: flex;
  justify-content: center;
  padding: 48px 0;
}

.ledger-body {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.kpi-strip {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg);
  overflow: hidden;
}

.kpi-cell {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 16px 18px;
  border-right: 1px solid var(--solo-border-light);
  min-width: 0;
}

.kpi-cell:last-child {
  border-right: none;
}

.kpi-label {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  font-weight: 500;
  color: var(--solo-text-secondary);
}

.kpi-value {
  font-family: 'Inter', sans-serif;
  font-size: 22px;
  font-weight: 700;
  line-height: 1.25;
  color: var(--solo-text-primary);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.kpi-value.is-income {
  color: var(--solo-income);
}

.kpi-value.is-expense {
  color: var(--solo-expense);
}

.kpi-sub {
  font-size: 12px;
  color: var(--solo-text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.workbench-panel {
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg);
  overflow: hidden;
}

.panel-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 16px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--solo-border-light);
}

.panel-filters {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.panel-meta {
  font-size: 12px;
  color: var(--solo-text-muted);
  font-variant-numeric: tabular-nums;
}

:deep(.balance) {
  font-weight: 700;
  color: var(--solo-primary);
}

.attachment-link {
  color: var(--solo-primary);
  cursor: pointer;
  font-variant-numeric: tabular-nums;
}

.attachment-link:hover {
  text-decoration: underline;
}

.parked-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 16px;
  background: var(--solo-warning-bg);
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius);
}

.parked-text {
  font-size: 13px;
  color: var(--solo-warning);
}

.rebook-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 16px;
  background: var(--solo-info-bg);
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius);
}

.rebook-text {
  font-size: 13px;
  color: var(--solo-info);
}

.row-actions {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
}

@media (max-width: 768px) {
  .workbench-toolbar {
    padding: 10px 12px;
  }

  .workbench-tabs {
    width: 100%;
  }

  .workbench-tab {
    flex: 1;
    text-align: center;
    padding: 6px 8px;
  }

  .period-controls {
    width: 100%;
    justify-content: space-between;
  }

  .kpi-strip {
    grid-template-columns: 1fr;
  }

  .kpi-cell {
    border-right: none;
    border-bottom: 1px solid var(--solo-border-light);
  }

  .kpi-cell:last-child {
    border-bottom: none;
  }
}
</style>
