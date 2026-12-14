<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, h, onMounted, ref, watch } from 'vue'
import {
  NButton,
  NDrawer,
  NDrawerContent,
  NInput,
  NRadioButton,
  NRadioGroup,
  NTag,
  useMessage,
} from 'naive-ui'
import type { DataTableColumns } from 'naive-ui'
import { SoloTable } from '@/components/ui'
import { useAuthStore } from '@/stores/auth'
import {
  getPurchaseInvoiceCandidates,
  getPurchaseInvoiceDetail,
  getPurchaseInvoiceSummary,
  linkPurchaseInvoice,
  markPurchaseNoInvoice,
  type PurchaseCandidateRow,
  type PurchaseDocumentStatusFilter,
  type PurchaseExpenseRow,
  type PurchaseSupplierRow,
  type PurchaseSummaryResponse,
} from '@/api/purchaseInvoice'
import { accountingErrorText } from '@/utils/errors'
import { formatMoney } from '@/utils/format'
import {
  purchaseCandidateHint,
  purchaseDocumentStateLabel,
  purchaseMarkLabel,
  purchaseStatusLabel,
} from '@/utils/purchaseInvoice'

const props = defineProps<{
  monthFrom: string
  monthTo: string
  refreshKey: number
}>()

const message = useMessage()
const auth = useAuthStore()

const loading = ref(false)
const statusFilter = ref<PurchaseDocumentStatusFilter>('pending')
const keyword = ref('')
const summary = ref<PurchaseSummaryResponse | null>(null)

const suppliers = computed<PurchaseSupplierRow[]>(() => summary.value?.suppliers ?? [])
const totals = computed(() => summary.value?.totals)

const filteredSuppliers = computed<PurchaseSupplierRow[]>(() => {
  const kw = keyword.value.trim().toLowerCase()
  if (!kw) return suppliers.value
  return suppliers.value.filter((row) => {
    const name = (row.supplierName || '未指定供应商').toLowerCase()
    return name.includes(kw)
  })
})

function agingClass(days: number | undefined): string {
  if (!days || days <= 0) return 'amount-zero'
  if (days >= 30) return 'aging-urgent'
  if (days >= 7) return 'aging-warn'
  return ''
}

async function loadSummary() {
  loading.value = true
  try {
    summary.value = await getPurchaseInvoiceSummary({
      month_from: props.monthFrom || undefined,
      month_to: props.monthTo || undefined,
      status: statusFilter.value,
    })
  } catch (e) {
    message.error(accountingErrorText(e, '加载待收票汇总失败'))
  } finally {
    loading.value = false
  }
}

watch(
  () => [props.monthFrom, props.monthTo, props.refreshKey, statusFilter.value],
  () => {
    void loadSummary()
  },
)

const isPendingView = computed(() => statusFilter.value === 'pending')

const supplierColumns = computed<DataTableColumns<PurchaseSupplierRow>>(() => [
  {
    title: '供应商',
    key: 'supplierName',
    minWidth: 210,
    render: (row) =>
      h('div', { class: 'supplier-cell' }, [
        h('span', { class: 'supplier-name' }, row.supplierName || '未指定供应商'),
        row.unassigned
          ? h(NTag, { size: 'tiny', type: 'warning', bordered: false }, {
              default: () => '未指定',
            })
          : null,
      ]),
  },
  {
    title: isPendingView.value ? '缺票笔数' : '支出笔数',
    key: 'expenseCount',
    width: 96,
    align: 'right',
    className: 'amount-cell',
  },
  {
    title: isPendingView.value ? '待收票金额' : '涉及金额',
    key: 'amount',
    width: 130,
    align: 'right',
    className: 'amount-cell',
    render: (row) => {
      const val = Number(row.amount)
      return h(
        'span',
        { class: isPendingView.value && val > 0 ? 'amount-pending' : '' },
        formatMoney(val),
      )
    },
  },
  {
    title: '草稿',
    key: 'draftCount',
    width: 78,
    align: 'right',
    className: 'amount-cell',
    render: (row) => h('span', { class: row.draftCount > 0 ? '' : 'amount-zero' }, String(row.draftCount)),
  },
  {
    title: '已过账',
    key: 'postedCount',
    width: 86,
    align: 'right',
    className: 'amount-cell',
    render: (row) => h('span', { class: row.postedCount > 0 ? '' : 'amount-zero' }, String(row.postedCount)),
  },
  {
    title: '最早一笔',
    key: 'oldestDays',
    width: 106,
    align: 'right',
    className: 'amount-cell',
    render: (row) =>
      h(
        'span',
        { class: agingClass(row.oldestDays) },
        row.oldestDays ? `${row.oldestDays} 天前` : '—',
      ),
  },
  {
    title: '操作',
    key: 'actions',
    width: 86,
    align: 'right',
    render: (row) =>
      h(
        NButton,
        {
          size: 'tiny',
          text: true,
          type: 'primary',
          onClick: (event: MouseEvent) => {
            event.stopPropagation()
            openDetail(row)
          },
        },
        { default: () => '处理明细' },
      ),
  },
])

const supplierRowProps = (row: PurchaseSupplierRow) => ({
  class: row.unassigned ? 'unassigned-row' : '',
  onClick: () => openDetail(row),
})

/* ── 明细抽屉 ───────────────────────────────────────────── */

const showDetail = ref(false)
const detailLoading = ref(false)
const candidatesLoading = ref(false)
const activeSupplier = ref<PurchaseSupplierRow | null>(null)
const detail = ref<Awaited<ReturnType<typeof getPurchaseInvoiceDetail>> | null>(null)
const selectedExpenseIds = ref<string[]>([])
const candidateExpenseId = ref('')
const candidates = ref<PurchaseCandidateRow[]>([])
const actionLoading = ref('')

const candidateExpense = computed<PurchaseExpenseRow | null>(() => {
  if (!candidateExpenseId.value) return null
  return (detail.value?.expenses ?? []).find((row) => row.entryId === candidateExpenseId.value) || null
})
const canWrite = computed(() => auth.canWrite)
const canMark = computed(() => canWrite.value && selectedExpenseIds.value.length > 0)

function clearSelection() {
  selectedExpenseIds.value = []
}

function closeCandidates() {
  candidateExpenseId.value = ''
  candidates.value = []
}

async function loadDetail() {
  if (!activeSupplier.value) return
  detailLoading.value = true
  try {
    detail.value = await getPurchaseInvoiceDetail({
      supplier_key: activeSupplier.value.supplierKey,
      month_from: props.monthFrom || undefined,
      month_to: props.monthTo || undefined,
      status: statusFilter.value,
    })
    selectedExpenseIds.value = []
    candidateExpenseId.value = ''
    candidates.value = []
  } catch (e) {
    message.error(accountingErrorText(e, '加载待收票明细失败'))
  } finally {
    detailLoading.value = false
  }
}

function openDetail(row: PurchaseSupplierRow) {
  activeSupplier.value = row
  showDetail.value = true
  void loadDetail()
}

async function refreshAfterWrite() {
  await loadSummary()
  if (showDetail.value) await loadDetail()
}

async function loadCandidates(expense: PurchaseExpenseRow) {
  candidateExpenseId.value = expense.entryId
  candidatesLoading.value = true
  candidates.value = []
  try {
    const res = await getPurchaseInvoiceCandidates(expense.entryId)
    candidates.value = res.candidates || []
    if (res.message) message.info(res.message)
  } catch (e) {
    message.error(accountingErrorText(e, '加载候选发票失败'))
  } finally {
    candidatesLoading.value = false
  }
}

async function runMark(status: 'no_invoice' | 'has_receipt' | 'no_document') {
  if (!canMark.value) {
    message.warning('请先勾选支出记录')
    return
  }
  actionLoading.value = status
  try {
    const res = await markPurchaseNoInvoice({
      entryIds: selectedExpenseIds.value,
      status,
    })
    message.success(
      res.updated > 0
        ? `已将 ${res.updated} 笔支出更新为「${purchaseMarkLabel(status)}」`
        : `所选支出已是「${purchaseMarkLabel(status)}」状态`,
    )
    await refreshAfterWrite()
  } catch (e) {
    message.error(accountingErrorText(e, '标记失败'))
  } finally {
    actionLoading.value = ''
  }
}

async function runLink(candidate: PurchaseCandidateRow) {
  if (!candidateExpense.value) {
    message.warning('请先在支出明细中选择一笔支出')
    return
  }
  actionLoading.value = `link-${candidate.invoiceEntryId}`
  try {
    await linkPurchaseInvoice({
      expenseEntryId: candidateExpense.value.entryId,
      invoiceEntryId: candidate.invoiceEntryId,
    })
    message.success(`已关联发票 ${candidate.invoiceNumber}，重复挂账已按会计规则核销`)
    await refreshAfterWrite()
  } catch (e) {
    message.error(accountingErrorText(e, '关联进项发票失败'))
  } finally {
    actionLoading.value = ''
  }
}

const expenseRowProps = (row: PurchaseExpenseRow) => ({
  class: candidateExpenseId.value === row.entryId ? 'active-expense-row' : '',
})

const expenseColumns = computed<DataTableColumns<PurchaseExpenseRow>>(() => {
  const columns: DataTableColumns<PurchaseExpenseRow> = []
  if (auth.canWrite) {
    columns.push({ type: 'selection' })
  }
  columns.push(
    { title: '日期', key: 'occurDate', width: 102, className: 'mono' },
    { title: '摘要', key: 'title', minWidth: 165, ellipsis: { tooltip: true } },
    {
      title: '金额',
      key: 'amount',
      width: 108,
      align: 'right',
      className: 'amount-cell',
      render: (row) => formatMoney(Number(row.amount)),
    },
    { title: '分类', key: 'category', width: 116, ellipsis: { tooltip: true } },
    {
      title: '对方',
      key: 'counterparty',
      minWidth: 125,
      ellipsis: { tooltip: true },
      render: (row) => row.counterparty || row.merchant || '—',
    },
    {
      title: '票据',
      key: 'documentState',
      width: 82,
      render: (row) => {
        const state = row.documentState || 'pending'
        const type = state === 'pending' ? 'warning' : 'default'
        return h(NTag, { size: 'tiny', type, bordered: false }, {
          default: () => purchaseDocumentStateLabel(state),
        })
      },
    },
    {
      title: '凭证',
      key: 'entryStatus',
      width: 78,
      render: (row) => purchaseStatusLabel(row.entryStatus),
    },
    {
      title: '',
      key: 'actions',
      width: 92,
      align: 'right',
      render: (row) => {
        if ((row.documentState || 'pending') !== 'pending') return null
        const isActive = candidateExpenseId.value === row.entryId
        return h(
          NButton,
          {
            size: 'tiny',
            secondary: !isActive,
            type: isActive ? 'primary' : 'default',
            onClick: () => loadCandidates(row),
          },
          { default: () => (isActive ? '匹配中' : '查发票') },
        )
      },
    },
  )
  return columns
})

const candidateRowProps = (row: PurchaseCandidateRow) => ({
  class: row.recommended ? 'matched-row' : '',
})

const candidateColumns = computed<DataTableColumns<PurchaseCandidateRow>>(() => [
  {
    title: '发票号',
    key: 'invoiceNumber',
    minWidth: 135,
    className: 'mono',
    render: (row) =>
      h('div', { class: 'candidate-number' }, [
        h('span', row.invoiceNumber),
        row.recommended
          ? h(NTag, { size: 'tiny', type: 'success', bordered: false }, {
              default: () => '推荐',
            })
          : null,
      ]),
  },
  { title: '开票日期', key: 'invoiceDate', width: 102, className: 'mono' },
  { title: '销售方', key: 'sellerName', minWidth: 145, ellipsis: { tooltip: true } },
  {
    title: '价税合计',
    key: 'amountInclTax',
    width: 108,
    align: 'right',
    className: 'amount-cell',
    render: (row) => formatMoney(Number(row.amountInclTax)),
  },
  {
    title: '差额',
    key: 'difference',
    width: 92,
    align: 'right',
    className: 'amount-cell',
    render: (row) =>
      h(
        'span',
        { class: row.difference === '0.00' ? 'diff-match' : 'diff-warn' },
        row.difference,
      ),
  },
  {
    title: '匹配说明',
    key: 'matchReason',
    minWidth: 140,
    render: (row) => purchaseCandidateHint(row),
  },
  {
    title: '',
    key: 'actions',
    width: 84,
    align: 'right',
    render: (row) =>
      h(
        NButton,
        {
          size: 'tiny',
          type: 'primary',
          secondary: !row.recommended,
          loading: actionLoading.value === `link-${row.invoiceEntryId}`,
          disabled: !canWrite.value || !candidateExpense.value,
          onClick: () => runLink(row),
        },
        { default: () => '关联' },
      ),
  },
])

onMounted(() => {
  void loadSummary()
})
</script>

<template>
  <div class="workbench-body">
    <section class="kpi-strip" aria-label="进项收票汇总">
      <div class="kpi-cell">
        <span class="kpi-label">{{ isPendingView ? '待收票金额' : '当前口径金额' }}</span>
        <span class="kpi-value is-pending">{{ formatMoney(Number(totals?.amount || 0)) }}</span>
        <span class="kpi-sub">{{ totals?.expenseCount || 0 }} 笔支出{{ isPendingView ? '缺少发票' : '' }}</span>
      </div>

      <div class="kpi-cell">
        <span class="kpi-label">最早一笔</span>
        <span class="kpi-value" :class="agingClass(totals?.oldestDays)">
          {{ totals?.oldestDays || 0 }} 天
        </span>
        <span class="kpi-sub">距今天数，越久越应优先催票</span>
      </div>

      <div class="kpi-cell">
        <span class="kpi-label">涉及供应商</span>
        <span class="kpi-value">{{ totals?.supplierCount || 0 }}</span>
        <span class="kpi-sub">{{ totals?.unassignedCount || 0 }} 组未指定供应商</span>
      </div>

      <div class="kpi-cell">
        <span class="kpi-label">草稿 / 已过账</span>
        <span class="kpi-value">{{ totals?.draftCount || 0 }} / {{ totals?.postedCount || 0 }}</span>
        <span class="kpi-sub">草稿凭证先补票再封存更稳妥</span>
      </div>
    </section>

    <section class="workbench-panel">
      <div class="panel-toolbar">
        <div class="panel-filters">
          <NRadioGroup v-model:value="statusFilter" size="small">
            <NRadioButton value="pending">待收票</NRadioButton>
            <NRadioButton value="resolved">已标无票/收据</NRadioButton>
            <NRadioButton value="all">全部</NRadioButton>
          </NRadioGroup>
          <NInput
            v-model:value="keyword"
            size="small"
            clearable
            placeholder="搜索供应商名称"
            style="width: 200px;"
          />
        </div>

        <div class="panel-meta">
          <span v-if="filteredSuppliers.length !== suppliers.length">
            显示 {{ filteredSuppliers.length }} / {{ suppliers.length }} 家供应商
          </span>
          <span v-else>共 {{ suppliers.length }} 家供应商</span>
        </div>
      </div>

      <div class="scope-note">
        与「补充票据」待办同口径：税费、工资社保、银行利息/汇兑、内部划转等无需发票的支出不会出现。
      </div>

      <SoloTable
        :columns="supplierColumns"
        :data="filteredSuppliers"
        :loading="loading"
        :row-key="(row: PurchaseSupplierRow) => row.supplierKey"
        :row-props="supplierRowProps"
        clickable
        remote
        :empty-title="suppliers.length > 0 ? '当前筛选下没有匹配的供应商' : '该期间没有待收票支出'"
        :empty-description="
          suppliers.length > 0
            ? '可清空搜索词查看全部供应商。'
            : '银行付款、手工支出等已发生但未取得发票的支出会按供应商归集在这里；已关联发票或已标记无票/有收据的支出会自动移出。'
        "
      />
    </section>

    <NDrawer v-model:show="showDetail" width="min(960px, 96vw)" placement="right">
      <NDrawerContent closable :native-scrollbar="false">
        <template #header>
          <div class="drawer-head">
            <div class="drawer-title">
              <span>{{ detail?.supplierName || activeSupplier?.supplierName || '待收票明细' }}</span>
              <NTag v-if="activeSupplier?.unassigned" size="tiny" type="warning" :bordered="false">未指定供应商</NTag>
            </div>
            <div v-if="detail" class="drawer-metrics">
              <span>缺票 <strong class="is-pending">{{ formatMoney(Number(detail.totals.amount)) }}</strong></span>
              <span class="metric-dot">·</span>
              <span><strong>{{ detail.totals.expenseCount }}</strong> 笔</span>
              <span class="metric-dot">·</span>
              <span>草稿 <strong>{{ detail.totals.draftCount }}</strong> / 已过账 <strong>{{ detail.totals.postedCount }}</strong></span>
            </div>
          </div>
        </template>

        <div v-if="auth.canWrite">
          <div v-if="!canMark" class="selection-guide">
            勾选下方支出可批量标记「无票 / 已有收据」；点击单笔支出的「查发票」可关联进项发票。
          </div>

          <div v-else class="action-bar is-active">
            <div class="action-row">
              <span class="selection-summary">
                已选 <strong>{{ selectedExpenseIds.length }}</strong> 笔支出
              </span>
              <NButton
                size="small"
                secondary
                :loading="actionLoading === 'no_invoice'"
                @click="runMark('no_invoice')"
              >
                无票（凭付款记录入账）
              </NButton>
              <NButton
                size="small"
                secondary
                :loading="actionLoading === 'has_receipt'"
                @click="runMark('has_receipt')"
              >
                已有收据
              </NButton>
              <NButton
                v-if="statusFilter !== 'pending'"
                size="small"
                secondary
                :loading="actionLoading === 'no_document'"
                @click="runMark('no_document')"
              >
                恢复待收票
              </NButton>
              <NButton size="tiny" text class="clear-link" @click="clearSelection">清空选择</NButton>
            </div>
          </div>
        </div>

        <div class="section-header">
          <div class="section-title">
            <span>{{ isPendingView ? '缺票支出' : '支出明细' }}</span>
            <span v-if="detail" class="section-count">{{ detail.expenses.length }} 笔</span>
          </div>
          <span class="section-hint">点击「查发票」查找金额相符的进项发票</span>
        </div>

        <div class="drawer-table-wrap">
          <SoloTable
            :columns="expenseColumns"
            :data="detail?.expenses || []"
            :loading="detailLoading"
            :row-key="(row: PurchaseExpenseRow) => row.entryId"
            :row-props="expenseRowProps"
            remote
            empty-title="没有待收票支出"
            empty-description="可调整月份后重试，或到发票台账核对。"
            :checked-row-keys="selectedExpenseIds"
            @update:checked-row-keys="(keys: string[]) => (selectedExpenseIds = keys)"
          />
        </div>

        <template v-if="candidateExpense">
          <div class="section-header">
            <div class="section-title">
              <span>候选进项发票</span>
              <span class="section-count">{{ candidates.length }} 张</span>
            </div>
            <NButton size="tiny" text @click="closeCandidates">收起匹配</NButton>
          </div>

          <div class="matching-banner">
            正在匹配：<strong>{{ candidateExpense.title }}</strong> ·
            <span class="mono-num">{{ formatMoney(Number(candidateExpense.amount)) }}</span>
          </div>

          <div class="drawer-table-wrap">
            <SoloTable
              :columns="candidateColumns"
              :data="candidates"
              :loading="candidatesLoading"
              :row-key="(row: PurchaseCandidateRow) => row.invoiceEntryId"
              :row-props="candidateRowProps"
              remote
              empty-title="没有可用候选发票"
              empty-description="候选池只包含未付款、未冲销、未归档的进项发票；可先到发票台账导入或核对。"
            />
          </div>

          <div class="footnote">
            关联会调用与「补充票据」待办相同的会计服务：草稿发票直接删除；已过账发票按规则冲销重记，并把发票台账指向实际支出凭证。工作台只允许一张发票对应一笔等额支出，多笔合并请到发票台账处理。
          </div>
        </template>
      </NDrawerContent>
    </NDrawer>
  </div>
</template>

<style scoped>
.workbench-body {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.kpi-strip {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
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

.kpi-value.is-pending {
  color: var(--solo-warning);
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

.scope-note {
  padding: 8px 16px;
  background: var(--solo-bg-soft);
  border-bottom: 1px solid var(--solo-border-light);
  font-size: 12px;
  color: var(--solo-text-muted);
}

.supplier-cell {
  display: flex;
  align-items: center;
  gap: 6px;
}

.supplier-name {
  font-weight: 500;
  color: var(--solo-text-primary);
}

.amount-pending {
  color: var(--solo-warning);
  font-weight: 600;
}

.amount-zero {
  color: var(--solo-text-muted);
}

.aging-warn {
  color: var(--solo-warning);
  font-weight: 600;
}

.aging-urgent {
  color: var(--solo-expense);
  font-weight: 600;
}

:deep(.unassigned-row td) {
  background-color: var(--solo-warning-bg);
}

:deep(.unassigned-row td:first-child) {
  box-shadow: inset 3px 0 0 var(--solo-warning);
}

:deep(.active-expense-row td) {
  background-color: var(--solo-bg-blue-soft);
}

:deep(.matched-row td) {
  background-color: var(--solo-income-bg);
}

.drawer-head {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.drawer-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 16px;
  font-weight: 650;
  color: var(--solo-text-primary);
}

.drawer-metrics {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 12.5px;
  color: var(--solo-text-secondary);
  font-variant-numeric: tabular-nums;
}

.drawer-metrics strong {
  font-weight: 600;
  color: var(--solo-text-primary);
}

.drawer-metrics strong.is-pending {
  color: var(--solo-warning);
}

.metric-dot {
  color: var(--solo-text-muted);
}

.selection-guide {
  padding: 10px 14px;
  margin-bottom: 16px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
  font-size: 12.5px;
  line-height: 1.5;
}

.action-bar {
  padding: 12px 14px;
  margin-bottom: 16px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius);
  background: var(--solo-bg-soft);
}

.action-bar.is-active {
  background: var(--solo-bg-blue-soft);
  border-color: var(--solo-primary-light);
}

.action-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.selection-summary {
  font-size: 12.5px;
  color: var(--solo-text-primary);
  margin-right: 4px;
}

.selection-summary strong {
  color: var(--solo-primary);
  font-weight: 650;
}

.clear-link {
  margin-left: auto;
}

.section-header {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  margin: 18px 0 8px;
}

.section-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13.5px;
  font-weight: 650;
  color: var(--solo-text-primary);
}

.section-count {
  padding: 1px 7px;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
  font-size: 11px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.section-hint {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.matching-banner {
  padding: 8px 12px;
  margin-bottom: 10px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
  font-size: 12.5px;
}

.matching-banner strong {
  font-weight: 600;
}

.mono-num {
  font-family: 'Inter', sans-serif;
  font-variant-numeric: tabular-nums;
}

.drawer-table-wrap {
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius);
  overflow: hidden;
}

.candidate-number {
  display: flex;
  align-items: center;
  gap: 6px;
}

.diff-match {
  color: var(--solo-income);
  font-weight: 600;
}

.diff-warn {
  color: var(--solo-warning);
  font-weight: 600;
}

.footnote {
  margin-top: 12px;
  padding: 10px 12px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-soft);
  font-size: 12px;
  line-height: 1.6;
  color: var(--solo-text-muted);
}

@media (max-width: 960px) {
  .kpi-strip {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .kpi-cell {
    border-bottom: 1px solid var(--solo-border-light);
  }
}

@media (max-width: 640px) {
  .kpi-cell {
    padding: 12px 14px;
  }

  .kpi-value {
    font-size: 18px;
  }
}
</style>
