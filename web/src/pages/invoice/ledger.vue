<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { usePageRefresh } from '@/composables/usePageRefresh'
import { computed, h, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NButton, NCard, NFormItem, NInput, NSelect, NTag, useMessage } from 'naive-ui'
import type { DataTableColumns, DataTableRowKey } from 'naive-ui'
import { backfillInvoices, getInvoices, getInvoiceSummary, getParkedAttachmentCount } from '@/api/invoices'
import type { InvoiceImportRow, InvoiceLedgerItem, InvoiceSummaryResponse } from '@/api/invoices'
import { deleteEntry } from '@/api/record'
import { useDeleteConfirm } from '@/composables/useDeleteConfirm'
import { SoloFieldHelp, SoloMonthPicker, SoloTable } from '@/components/ui'
import { formatDate, formatMoney, getCurrentMonth } from '@/utils/format'
import { accountingErrorText } from '@/utils/errors'
import { originalDocumentCellText } from '@/utils/invoiceAttachments'
import { canDeleteInvoiceLedgerRow } from '@/utils/invoiceImport'
import InvoiceAttachmentDrawer from '@/components/business/InvoiceAttachmentDrawer.vue'
import InvoiceImportDrawer from './InvoiceImportDrawer.vue'

const route = useRoute()
const router = useRouter()
const message = useMessage()
const { confirmDelete } = useDeleteConfirm()

const initialMonth = typeof route.query.month === 'string' && route.query.month ? route.query.month : getCurrentMonth()
const monthFrom = ref(initialMonth)
const monthTo = ref(initialMonth)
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
// 原件归档：行级抽屉 + 未匹配原件抽屉
const parkedCount = ref(0)
const showAttachments = ref(false)
const activeInvoice = ref<InvoiceLedgerItem | null>(null)
const showParked = ref(false)
const importDrawerRef = ref<InstanceType<typeof InvoiceImportDrawer> | null>(null)
const checkedRowKeys = ref<DataTableRowKey[]>([])
const deletingId = ref<string | null>(null)
const batchDeleting = ref(false)
const selectedDeletableRows = computed(() =>
  items.value.filter((row) => checkedRowKeys.value.includes(row.id) && canDeleteInvoiceLedgerRow(row)),
)

function openImport() {
  showImport.value = true
}

const directionOptions = [
  { label: '全部', value: '' },
  { label: '销项', value: 'income' },
  { label: '进项', value: 'expense' },
]

const postingOptions = [
  { label: '全部', value: '' },
  { label: '待过账', value: 'pending' },
  { label: '已过账', value: 'posted' },
]

const totals = computed(() => summary.value?.totals)

async function load() {
  loading.value = true
  try {
    const [list, summaryData] = await Promise.all([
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
    ])
    items.value = list.items
    total.value = list.total
    summary.value = summaryData
    checkedRowKeys.value = []
  } catch {
    message.error('加载发票台账失败')
  } finally {
    loading.value = false
  }
  loadParkedCount()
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
    message.warning('该发票没有关联凭证（可能是历史回填数据）')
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
        await load()
      } catch (err) {
        message.error(accountingErrorText(err, '删除发票失败'))
      } finally {
        deletingId.value = null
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
        await load()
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
    await load()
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
    width: 120,
    render(row) {
      return row.voucherRef || '待过账'
    },
  },
  {
    title: '操作',
    key: 'actions',
    width: 100,
    align: 'center',
    render(row) {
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

onMounted(() => {
  load()
  if (route.query.import === 'true' || route.query.import === '1') {
    showImport.value = true
  }
})

watch(() => route.query.import, (val) => {
  if (val === 'true' || val === '1') {
    showImport.value = true
  }
})

// 从别的标签切回来时静默重拉，避免对着旧数字干活
usePageRefresh(load)
</script>

<template>
  <div class="report-container">
    <div class="report-header">
      <div class="report-header-left">
        <div class="report-title-section">
          <h2>发票台账</h2>
          <p class="report-subtitle">进项/销项发票统一台账：按期间查询、按方向筛选，行点击直达对应凭证</p>
        </div>
      </div>
      <div class="report-header-right">
        <NButton
          v-if="selectedDeletableRows.length > 0"
          type="error"
          secondary
          :loading="batchDeleting"
          @click="confirmBatchDelete"
        >
          批量删除（{{ selectedDeletableRows.length }}）
        </NButton>
        <NButton secondary :loading="backfilling" @click="runBackfill">回填历史发票</NButton>
        <NButton type="primary" @click="openImport">导入发票</NButton>
      </div>
    </div>

    <div class="summary-cards">
      <NCard :bordered="false" class="summary-card">
        <span class="summary-label">
          销项价税合计
          <SoloFieldHelp term="销项" />
        </span>
        <span class="summary-value income">{{ formatMoney(Number(totals?.incomeAmount || 0)) }}</span>
        <span class="summary-sub">{{ totals?.incomeCount || 0 }} 张 · 税额 {{ formatMoney(Number(totals?.incomeTax || 0)) }}</span>
      </NCard>
      <NCard :bordered="false" class="summary-card">
        <span class="summary-label">
          进项价税合计
          <SoloFieldHelp term="进项" />
        </span>
        <span class="summary-value expense">{{ formatMoney(Number(totals?.expenseAmount || 0)) }}</span>
        <span class="summary-sub">{{ totals?.expenseCount || 0 }} 张 · 税额 {{ formatMoney(Number(totals?.expenseTax || 0)) }}</span>
      </NCard>
      <NCard :bordered="false" class="summary-card">
        <span class="summary-label">税额净额（销项-进项）</span>
        <span class="summary-value">{{ formatMoney(Number(totals?.netTax || 0)) }}</span>
        <span class="summary-sub">仅作参考，申报口径以税务作业包为准</span>
      </NCard>
    </div>

    <!-- 未匹配原件提醒条：原件已归档但台账还没有对应发票 -->
    <div v-if="parkedCount > 0" class="parked-banner mb-4">
      <span class="parked-text">有 {{ parkedCount }} 份未匹配的发票原件（XML 已归档，还没入账）</span>
      <NButton size="tiny" secondary @click="showParked = true">去处理</NButton>
    </div>

    <div class="filter-bar mb-4">
      <NFormItem label="起始月份" label-placement="left" :show-feedback="false">
        <SoloMonthPicker v-model:value="monthFrom" style="width: 130px;" clearable placeholder="起始月份" />
      </NFormItem>
      <NFormItem label="截止月份" label-placement="left" :show-feedback="false">
        <SoloMonthPicker v-model:value="monthTo" style="width: 130px;" clearable placeholder="截止月份" />
      </NFormItem>
      <NFormItem label="方向" label-placement="left" :show-feedback="false">
        <NSelect v-model:value="direction" :options="directionOptions" style="width: 110px;" />
      </NFormItem>
      <NFormItem label="过账状态" label-placement="left" :show-feedback="false">
        <NSelect v-model:value="posting" :options="postingOptions" style="width: 110px;" />
      </NFormItem>
      <NFormItem label="关键字" label-placement="left" :show-feedback="false">
        <NInput v-model:value="keyword" placeholder="发票号 / 对方 / 项目" style="width: 220px;" clearable @keyup.enter="search" />
      </NFormItem>
      <NButton type="primary" @click="search">查询</NButton>
    </div>

    <NCard :bordered="false" class="report-card">
      <SoloTable
        :columns="columns"
        :data="items"
        :loading="loading"
        :scroll-x="1330"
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
    </NCard>

    <!-- 发票导入抽屉：合并自原 /record/invoice-import 页面 -->
    <InvoiceImportDrawer ref="importDrawerRef" v-model:show="showImport" @success="onChanged" />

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
.mb-4 { margin-bottom: 16px; }
.report-header { align-items: flex-start; }
.report-header-right { display: flex; gap: 8px; }
.summary-cards {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 12px;
  margin-bottom: 16px;
}
/* naive-ui 的内容层类名是 .n-card-content（无下划线）。纵向布局必须打在这一层：
   打在 .summary-card 根节点上时 flex 只有一个子元素，三个 span 仍是行内流，
   22px 的金额会压住 12px 的副文案。 */
.summary-card :deep(.n-card-content) { display: flex; flex-direction: column; gap: 6px; }
.summary-label { font-size: 12px; color: var(--solo-text-muted); }
.summary-value { font-size: 22px; font-weight: 700; font-variant-numeric: tabular-nums; }
/* 收支配色只允许来自 token。此前兜底 hex 写反（income→红、expense→绿）且与 token 不同源，
   变量一旦失效整页财务语义反转 —— 不要在这里加 hex 兜底。 */
.summary-value.income { color: var(--solo-income); }
.summary-value.expense { color: var(--solo-expense); }
.summary-sub { font-size: 12px; color: var(--solo-text-muted); }
.filter-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 16px;
  padding: 10px 16px;
  background: #ffffff;
  border: 1px solid #e5e9ef;
  border-radius: 8px;
}
.filter-bar :deep(.n-form-item) { margin-bottom: 0; width: auto; flex: 0 0 auto; }
:deep(.balance) { font-weight: 700; color: var(--solo-primary); }
/* 原件列：可点击打开附件抽屉（阻断行点击跳凭证） */
.attachment-link {
  color: var(--solo-primary);
  cursor: pointer;
  font-variant-numeric: tabular-nums;
}
.attachment-link:hover { text-decoration: underline; }
/* 未匹配原件提醒条：只给待处理上色（低饱和底 + 深色字） */
.parked-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: 16px;
  padding: 10px 16px;
  background: var(--solo-warning-bg);
  border: 1px solid var(--solo-border-light);
  border-radius: 8px;
}
.parked-text { font-size: 13px; color: var(--solo-warning); }
</style>
