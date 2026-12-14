<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, h, onMounted, ref, watch } from 'vue'
import {
  NButton,
  NDrawer,
  NDrawerContent,
  NInput,
  NSelect,
  NSwitch,
  NTag,
  useMessage,
} from 'naive-ui'
import type { DataTableColumns } from 'naive-ui'
import { SoloTable } from '@/components/ui'
import { useAuthStore } from '@/stores/auth'
import { listAuxiliary } from '@/api/auxiliary'
import {
  assignReceivableCustomer,
  getReceivableInvoiceDetail,
  getReceivableInvoiceSummary,
  linkReceivableInvoice,
  markReceivableNoInvoice,
  unlinkReceivableInvoice,
  type ReceivableCustomerRow,
  type ReceivableEntry,
  type ReceivableInvoiceCandidate,
  type ReceivableSourceFilter,
  type ReceivableSummaryResponse,
} from '@/api/receivableInvoice'
import { accountingErrorText } from '@/utils/errors'
import { formatMoney } from '@/utils/format'
import { ensurePlatformBillMetas, platformBillMetas } from '@/utils/platformBill'
import { toBillPartnerOptions, type PlatformBillPartnerOption } from '@/utils/platformBillPartner'
import {
  amountToCents,
  candidateMatch,
  entriesTotalCents,
  isEntrySelectable,
  postedInvoiceRisk,
  receivableSourceLabel,
  receivableStateLabel,
  receivableStateTagType,
} from '@/utils/receivableInvoice'

const props = defineProps<{
  monthFrom: string
  monthTo: string
  refreshKey: number
}>()

const message = useMessage()
const auth = useAuthStore()

const source = ref<ReceivableSourceFilter>('all')
const keyword = ref('')
const onlyPending = ref(false)
const loading = ref(false)
const summary = ref<ReceivableSummaryResponse | null>(null)

const sourceOptions = computed(() => [
  { label: '全部来源', value: 'all' },
  { label: '平台收款', value: 'platform' },
  ...platformBillMetas.value.map((item) => ({ label: item.label, value: item.key })),
  { label: '银行收款', value: 'bank' },
  { label: '手工/其他', value: 'other' },
])

const customers = computed<ReceivableCustomerRow[]>(() => summary.value?.customers ?? [])
const totals = computed(() => summary.value?.totals)

const invoicedRateText = computed(() => {
  const receipt = amountToCents(totals.value?.receiptAmount)
  const invoiced = amountToCents(totals.value?.invoicedAmount)
  if (receipt <= 0) return '已关联发票或填写发票号'
  const pct = Math.min(100, Math.round((invoiced / receipt) * 100))
  return `占收款 ${pct}% · 已关联或填号`
})

const filteredCustomers = computed<ReceivableCustomerRow[]>(() => {
  const kw = keyword.value.trim().toLowerCase()
  return customers.value.filter((row) => {
    if (onlyPending.value) {
      const needsAttention =
        Number(row.uninvoicedAmount) > 0 || row.unassigned || row.invalidLinkCount > 0
      if (!needsAttention) return false
    }
    if (kw) {
      const name = (row.customerName || (row.unassigned ? '未归属客户' : '')).toLowerCase()
      if (!name.includes(kw)) return false
    }
    return true
  })
})

function toggleOnlyPending() {
  onlyPending.value = !onlyPending.value
}

async function loadSummary() {
  loading.value = true
  try {
    summary.value = await getReceivableInvoiceSummary({
      month_from: props.monthFrom || undefined,
      month_to: props.monthTo || undefined,
      source: source.value,
    })
  } catch (e) {
    message.error(accountingErrorText(e, '加载待开票汇总失败'))
  } finally {
    loading.value = false
  }
}

watch(
  () => [props.monthFrom, props.monthTo, props.refreshKey],
  () => {
    void loadSummary()
  },
)
watch(source, () => {
  void loadSummary()
})

const customerColumns = computed<DataTableColumns<ReceivableCustomerRow>>(() => [
  {
    title: '客户',
    key: 'customerName',
    minWidth: 200,
    render: (row) =>
      h('div', { class: 'customer-cell' }, [
        h('span', { class: 'customer-name' }, row.customerName || (row.unassigned ? '未归属客户' : '—')),
        row.unassigned
          ? h(NTag, { size: 'tiny', type: 'warning', bordered: false }, {
              default: () => '待归属',
            })
          : null,
        row.invalidLinkCount > 0
          ? h(NTag, { size: 'tiny', type: 'error', bordered: false }, {
              default: () => `${row.invalidLinkCount} 笔关联失效`,
            })
          : null,
      ]),
  },
  {
    title: '收款笔数',
    key: 'receiptCount',
    width: 90,
    align: 'right',
    className: 'amount-cell',
  },
  {
    title: '收款金额',
    key: 'receiptAmount',
    width: 125,
    align: 'right',
    className: 'amount-cell',
    render: (row) => formatMoney(Number(row.receiptAmount)),
  },
  {
    title: '已开票',
    key: 'invoicedAmount',
    width: 120,
    align: 'right',
    className: 'amount-cell',
    render: (row) => {
      const val = Number(row.invoicedAmount)
      return h('span', { class: val > 0 ? 'amount-done' : 'amount-zero' }, formatMoney(val))
    },
  },
  {
    title: '待确认开票',
    key: 'uninvoicedAmount',
    width: 125,
    align: 'right',
    className: 'amount-cell',
    render: (row) => {
      const val = Number(row.uninvoicedAmount)
      return h('span', { class: val > 0 ? 'amount-pending' : 'amount-zero' }, formatMoney(val))
    },
  },
  {
    title: '不开票',
    key: 'noInvoiceAmount',
    width: 110,
    align: 'right',
    className: 'amount-cell',
    render: (row) => {
      const val = Number(row.noInvoiceAmount)
      return h('span', { class: val > 0 ? '' : 'amount-zero' }, formatMoney(val))
    },
  },
  {
    title: '退款',
    key: 'refundAmount',
    width: 110,
    align: 'right',
    className: 'amount-cell',
    render: (row) => {
      const val = Number(row.refundAmount)
      return h('span', { class: val > 0 ? 'amount-refund' : 'amount-zero' }, formatMoney(val))
    },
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

const customerRowProps = (row: ReceivableCustomerRow) => ({
  class: row.unassigned ? 'unassigned-row' : '',
  onClick: () => openDetail(row),
})

/* ── 明细抽屉 ───────────────────────────────────────────── */

const showDetail = ref(false)
const detailLoading = ref(false)
const activeCustomerId = ref('')
const detail = ref<Awaited<ReturnType<typeof getReceivableInvoiceDetail>> | null>(null)
const selectedEntryIds = ref<string[]>([])
const assignCustomerId = ref<string | null>(null)
const manualInvoiceNumber = ref('')
const actionLoading = ref('')
const partnerOptions = ref<PlatformBillPartnerOption[]>([])

const selectedEntries = computed<ReceivableEntry[]>(() => {
  const ids = new Set(selectedEntryIds.value)
  return (detail.value?.entries ?? []).filter((entry) => ids.has(entry.entryId))
})
const selectedValidCount = computed(
  () => selectedEntries.value.filter((entry) => !entry.isRefund).length,
)
const selectedTotalCents = computed(() =>
  entriesTotalCents(detail.value?.entries, selectedEntryIds.value),
)
const canSelectForActions = computed(
  () => auth.canWrite && selectedValidCount.value > 0,
)

function clearSelection() {
  selectedEntryIds.value = []
}

async function loadPartnerOptions() {
  try {
    const res = await listAuxiliary('partner', { includeInactive: false, pageSize: 200 })
    partnerOptions.value = toBillPartnerOptions(res.items || [])
  } catch {
    // 客户下拉读取失败不影响查看；重试时会再次加载
  }
}

async function loadDetail() {
  detailLoading.value = true
  try {
    detail.value = await getReceivableInvoiceDetail({
      customer_id: activeCustomerId.value,
      month_from: props.monthFrom || undefined,
      month_to: props.monthTo || undefined,
      source: source.value,
    })
    selectedEntryIds.value = []
    manualInvoiceNumber.value = ''
  } catch (e) {
    message.error(accountingErrorText(e, '加载收款明细失败'))
  } finally {
    detailLoading.value = false
  }
}

function openDetail(row: ReceivableCustomerRow) {
  activeCustomerId.value = row.customerId
  assignCustomerId.value = row.unassigned ? null : row.customerId
  showDetail.value = true
  void loadDetail()
}

async function refreshAfterWrite() {
  await loadSummary()
  if (showDetail.value) await loadDetail()
}

const entryColumns = computed<DataTableColumns<ReceivableEntry>>(() => {
  const columns: DataTableColumns<ReceivableEntry> = []
  if (auth.canWrite) {
    columns.push({
      type: 'selection',
      disabled: (row) => !isEntrySelectable(row),
    })
  }
  columns.push(
    { title: '日期', key: 'occurredOn', width: 102, className: 'mono' },
    { title: '摘要', key: 'title', minWidth: 150, ellipsis: { tooltip: true } },
    {
      title: '来源',
      key: 'source',
      width: 96,
      render: (row) => receivableSourceLabel(row.sourceKey, row.source, row.platform),
    },
    {
      title: '付款方',
      key: 'counterparty',
      minWidth: 120,
      ellipsis: { tooltip: true },
      render: (row) => row.counterparty || '—',
    },
    {
      title: '收款金额',
      key: 'amount',
      width: 110,
      align: 'right',
      className: 'amount-cell',
      render: (row) =>
        h('span', { class: row.isRefund ? 'amount-refund' : '' }, formatMoney(Math.abs(Number(row.amount)))),
    },
    {
      title: '状态',
      key: 'invoiceState',
      width: 88,
      render: (row) =>
        h(
          NTag,
          { size: 'small', type: receivableStateTagType(row.invoiceState), bordered: false },
          { default: () => receivableStateLabel(row.invoiceState) },
        ),
    },
    {
      title: '发票号',
      key: 'invoiceNumber',
      minWidth: 135,
      className: 'mono',
      render: (row) => {
        if (row.invoiceNumber) return row.invoiceNumber
        if (row.linkStatus === 'invalid') return h('span', { class: 'link-invalid' }, '关联凭证已失效')
        return '—'
      },
    },
    {
      title: '收款凭证',
      key: 'entryStatus',
      width: 84,
      render: (row) =>
        ({ draft: '草稿', pending_review: '待复核', posted: '已过账' })[row.entryStatus] || row.entryStatus,
    },
  )
  return columns
})

const candidateRowProps = (row: ReceivableInvoiceCandidate) => ({
  class: candidateMatch(row, detail.value?.entries, selectedEntryIds.value) === 'match' ? 'matched-row' : '',
})

const candidateColumns = computed<DataTableColumns<ReceivableInvoiceCandidate>>(() => [
  { title: '发票号', key: 'invoiceNumber', minWidth: 130, className: 'mono' },
  { title: '开票日期', key: 'invoiceDate', width: 102, className: 'mono' },
  {
    title: '价税合计',
    key: 'amountInclTax',
    width: 108,
    align: 'right',
    className: 'amount-cell',
    render: (row) => formatMoney(Number(row.amountInclTax)),
  },
  {
    title: '已关联',
    key: 'linkedReceiptAmount',
    width: 100,
    align: 'right',
    className: 'amount-cell',
    render: (row) => formatMoney(Number(row.linkedReceiptAmount)),
  },
  {
    title: '剩余可关联',
    key: 'remainingAmount',
    width: 112,
    align: 'right',
    className: 'amount-cell',
    render: (row) => formatMoney(Number(row.remainingAmount)),
  },
  {
    title: '状态',
    key: 'entryStatus',
    width: 100,
    render: (row) =>
      h('div', { class: 'candidate-status' }, [
        h(
          NTag,
          { size: 'small', bordered: false, type: row.entryStatus === 'posted' ? 'warning' : 'default' },
          { default: () => (row.entryStatus === 'posted' ? '发票已过账' : row.entryStatus === 'draft' ? '发票草稿' : '待复核') },
        ),
        postedInvoiceRisk(row)
          ? h('div', { class: 'risk-hint' }, '收款与发票都已确认收入，关联前请确认是否需冲销其一')
          : null,
      ]),
  },
  {
    title: '',
    key: 'actions',
    width: 146,
    align: 'right',
    render: (row) => {
      const match = candidateMatch(row, detail.value?.entries, selectedEntryIds.value)
      return h('div', { class: 'candidate-actions' }, [
        h(
          NButton,
          {
            size: 'tiny',
            type: 'primary',
            secondary: match !== 'match',
            loading: actionLoading.value === `link-${row.invoiceEntryId}`,
            disabled: !canSelectForActions.value || match === 'empty',
            onClick: () => linkToCandidate(row),
          },
          { default: () => '关联所选收款' },
        ),
        h(
          'span',
          { class: match === 'match' ? 'match-hint is-match' : 'match-hint' },
          candidateMatchText(row, match),
        ),
      ])
    },
  },
])

function candidateMatchText(
  candidate: ReceivableInvoiceCandidate,
  match: ReturnType<typeof candidateMatch>,
): string {
  if (match === 'empty') return '先勾选收款'
  const remaining = amountToCents(candidate.remainingAmount)
  if (match === 'match') return '金额一致'
  const diff = selectedTotalCents.value - remaining
  return `差额 ${formatMoney(Math.abs(diff) / 100)}${diff > 0 ? '（超出）' : ''}`
}

async function runAssignCustomer() {
  if (!canSelectForActions.value || !selectedEntryIds.value.length) {
    message.warning('请先勾选需要归属客户的收款')
    return
  }
  const targetId = assignCustomerId.value || ''
  actionLoading.value = 'assign'
  try {
    const res = await assignReceivableCustomer({
      entryIds: selectedEntryIds.value,
      customerId: targetId,
    })
    message.success(
      targetId
        ? `已将 ${res.updated} 笔收款归属到「${res.customerName}」`
        : `已清空 ${res.updated} 笔收款的客户归属`,
    )
    await refreshAfterWrite()
  } catch (e) {
    message.error(accountingErrorText(e, '归属客户失败'))
  } finally {
    actionLoading.value = ''
  }
}

async function linkToCandidate(candidate: ReceivableInvoiceCandidate) {
  if (!canSelectForActions.value || !selectedEntryIds.value.length) {
    message.warning('请先勾选需要关联的收款')
    return
  }
  actionLoading.value = `link-${candidate.invoiceEntryId}`
  try {
    const res = await linkReceivableInvoice({
      entryIds: selectedEntryIds.value,
      invoiceEntryId: candidate.invoiceEntryId,
    })
    message.success(res.updated > 0 ? `已关联 ${res.updated} 笔收款到发票 ${res.invoiceNumber || ''}` : '所选收款已关联该发票')
    await refreshAfterWrite()
  } catch (e) {
    message.error(accountingErrorText(e, '关联发票失败'))
  } finally {
    actionLoading.value = ''
  }
}

async function linkByInvoiceNumber() {
  const invoiceNumber = manualInvoiceNumber.value.trim()
  if (!invoiceNumber) {
    message.warning('请输入发票号，或从下方候选发票中选择')
    return
  }
  if (!canSelectForActions.value || !selectedEntryIds.value.length) {
    message.warning('请先勾选需要关联的收款')
    return
  }
  actionLoading.value = 'link-manual'
  try {
    const res = await linkReceivableInvoice({
      entryIds: selectedEntryIds.value,
      invoiceNumber,
    })
    const suffix = res.invoiceEntryId ? '，已同时关联发票台账凭证' : ''
    message.success(`已按发票号标记 ${res.updated} 笔收款已开票${suffix}`)
    manualInvoiceNumber.value = ''
    await refreshAfterWrite()
  } catch (e) {
    message.error(accountingErrorText(e, '按发票号关联失败'))
  } finally {
    actionLoading.value = ''
  }
}

async function runUnlink() {
  if (!canSelectForActions.value || !selectedEntryIds.value.length) {
    message.warning('请先勾选需要取消关联的收款')
    return
  }
  actionLoading.value = 'unlink'
  try {
    const res = await unlinkReceivableInvoice(selectedEntryIds.value)
    message.success(res.updated > 0 ? `已取消 ${res.updated} 笔收款的发票关联` : '所选收款没有可取消的发票关联')
    await refreshAfterWrite()
  } catch (e) {
    message.error(accountingErrorText(e, '取消关联失败'))
  } finally {
    actionLoading.value = ''
  }
}

async function runMarkNoInvoice() {
  if (!canSelectForActions.value || !selectedEntryIds.value.length) {
    message.warning('请先勾选无需开票的收款')
    return
  }
  actionLoading.value = 'no-invoice'
  try {
    const res = await markReceivableNoInvoice(selectedEntryIds.value)
    message.success(res.updated > 0 ? `已标记 ${res.updated} 笔收款无需开票` : '所选收款已是无需开票状态')
    await refreshAfterWrite()
  } catch (e) {
    message.error(accountingErrorText(e, '标记不开票失败'))
  } finally {
    actionLoading.value = ''
  }
}

onMounted(() => {
  void ensurePlatformBillMetas()
  void loadSummary()
  void loadPartnerOptions()
})
</script>

<template>
  <div class="workbench-body">
    <section class="kpi-strip" aria-label="销项开票汇总">
      <button
        type="button"
        class="kpi-cell is-primary-focus"
        :class="{ 'is-filtered': onlyPending }"
        title="点击切换「仅看待处理」筛选"
        @click="toggleOnlyPending"
      >
        <span class="kpi-label">
          待确认开票
          <span v-if="onlyPending" class="kpi-pill">已筛选</span>
        </span>
        <span class="kpi-value is-pending">{{ formatMoney(Number(totals?.uninvoicedAmount || 0)) }}</span>
        <span class="kpi-sub">
          {{ totals?.invalidLinkCount ? `${totals.invalidLinkCount} 笔关联已失效` : '尚未处理开票' }}
        </span>
      </button>

      <div class="kpi-cell">
        <span class="kpi-label">未归属客户</span>
        <span class="kpi-value" :class="{ 'is-warn': Number(totals?.unassignedAmount || 0) > 0 }">
          {{ formatMoney(Number(totals?.unassignedAmount || 0)) }}
        </span>
        <span class="kpi-sub">{{ totals?.unassignedCount || 0 }} 笔待归属</span>
      </div>

      <div class="kpi-cell">
        <span class="kpi-label">收款合计</span>
        <span class="kpi-value">{{ formatMoney(Number(totals?.receiptAmount || 0)) }}</span>
        <span class="kpi-sub">{{ totals?.receiptCount || 0 }} 笔 · 退款 {{ formatMoney(Number(totals?.refundAmount || 0)) }}</span>
      </div>

      <div class="kpi-cell">
        <span class="kpi-label">已开票</span>
        <span class="kpi-value is-income">{{ formatMoney(Number(totals?.invoicedAmount || 0)) }}</span>
        <span class="kpi-sub">{{ invoicedRateText }}</span>
      </div>

      <div class="kpi-cell">
        <span class="kpi-label">不开票</span>
        <span class="kpi-value is-muted">{{ formatMoney(Number(totals?.noInvoiceAmount || 0)) }}</span>
        <span class="kpi-sub">已标记无需开票</span>
      </div>
    </section>

    <section class="workbench-panel">
      <div class="panel-toolbar">
        <div class="panel-filters">
          <NSelect
            v-model:value="source"
            :options="sourceOptions"
            size="small"
            style="width: 132px;"
          />
          <NInput
            v-model:value="keyword"
            size="small"
            clearable
            placeholder="搜索客户名称"
            style="width: 200px;"
          />
          <label class="pending-toggle">
            <NSwitch v-model:value="onlyPending" size="small" />
            <span>仅看待处理</span>
          </label>
        </div>

        <div class="panel-meta">
          <span v-if="filteredCustomers.length !== customers.length">
            显示 {{ filteredCustomers.length }} / {{ customers.length }} 位客户
          </span>
          <span v-else>共 {{ customers.length }} 位客户</span>
        </div>
      </div>

      <SoloTable
        :columns="customerColumns"
        :data="filteredCustomers"
        :loading="loading"
        :row-key="(row: ReceivableCustomerRow) => row.customerId"
        :row-props="customerRowProps"
        clickable
        remote
        :empty-title="customers.length > 0 ? '当前筛选下没有匹配的客户' : '该期间没有需要确认开票的收款'"
        :empty-description="
          customers.length > 0
            ? '可清空搜索词或关闭「仅看待处理」查看全部客户。'
            : '平台逐笔收款、银行导入收入和手工收入都会进入这里；平台提现、银行结息、股东注资与往来款等非应税收入不纳入。'
        "
      />
    </section>

    <NDrawer v-model:show="showDetail" width="min(900px, 96vw)" placement="right">
      <NDrawerContent closable :native-scrollbar="false">
        <template #header>
          <div class="drawer-head">
            <div class="drawer-title">
              <span>{{ detail?.customerName || '收款明细' }}</span>
              <NTag v-if="detail?.unassigned" size="tiny" type="warning" :bordered="false">待归属客户</NTag>
            </div>
            <div v-if="detail" class="drawer-metrics">
              <span>收款 <strong>{{ formatMoney(Number(detail.totals.receiptAmount)) }}</strong></span>
              <span class="metric-dot">·</span>
              <span>已开票 <strong class="is-income">{{ formatMoney(Number(detail.totals.invoicedAmount)) }}</strong></span>
              <span class="metric-dot">·</span>
              <span>待确认 <strong class="is-pending">{{ formatMoney(Number(detail.totals.uninvoicedAmount)) }}</strong></span>
            </div>
          </div>
        </template>

        <div v-if="auth.canWrite">
          <div v-if="!canSelectForActions" class="selection-guide">
            勾选下方收款记录，可批量归属客户、关联候选发票、按发票号标记或标记不开票。
          </div>

          <div v-else class="action-bar is-active">
            <div class="action-bar-head">
              <div class="selection-summary">
                已选 <strong>{{ selectedValidCount }}</strong> 笔收款 · 合计
                <strong class="mono-num">{{ formatMoney(selectedTotalCents / 100) }}</strong>
              </div>
              <NButton size="tiny" text @click="clearSelection">清空选择</NButton>
            </div>

            <div class="action-grid">
              <div class="action-row">
                <span class="action-label">客户归属</span>
                <NSelect
                  v-model:value="assignCustomerId"
                  :options="partnerOptions"
                  clearable
                  filterable
                  size="small"
                  placeholder="选择客户（清空则取消归属）"
                  style="width: 220px;"
                />
                <NButton size="small" secondary :loading="actionLoading === 'assign'" @click="runAssignCustomer">
                  应用
                </NButton>
              </div>

              <div class="action-row">
                <span class="action-label">按发票号</span>
                <NInput
                  v-model:value="manualInvoiceNumber"
                  size="small"
                  placeholder="台账未导入的发票可直接填号"
                  style="width: 220px;"
                  clearable
                  @keyup.enter="linkByInvoiceNumber"
                />
                <NButton size="small" type="primary" secondary :loading="actionLoading === 'link-manual'" @click="linkByInvoiceNumber">
                  标记已开票
                </NButton>
              </div>

              <div class="action-row">
                <span class="action-label">状态操作</span>
                <NButton size="small" secondary :loading="actionLoading === 'no-invoice'" @click="runMarkNoInvoice">
                  标记不开票
                </NButton>
                <NButton size="small" secondary :loading="actionLoading === 'unlink'" @click="runUnlink">
                  取消发票关联
                </NButton>
              </div>
            </div>
          </div>
        </div>

        <div class="section-header">
          <div class="section-title">
            <span>收款明细</span>
            <span v-if="detail" class="section-count">{{ detail.entries.length }} 笔</span>
          </div>
          <span class="section-hint">退款行不参与开票关联</span>
        </div>

        <div class="drawer-table-wrap">
          <SoloTable
            :columns="entryColumns"
            :data="detail?.entries || []"
            :loading="detailLoading"
            :row-key="(row: ReceivableEntry) => row.entryId"
            remote
            empty-title="没有收款记录"
            empty-description="可调整月份或来源筛选后重试。"
            :checked-row-keys="selectedEntryIds"
            @update:checked-row-keys="(keys: string[]) => (selectedEntryIds = keys)"
          />
        </div>

        <template v-if="!detail?.unassigned">
          <div class="section-header">
            <div class="section-title">
              <span>候选销项发票</span>
              <span v-if="detail" class="section-count">{{ detail.candidates.length }} 张</span>
            </div>
            <span class="section-hint">先勾选上方收款，再点击金额相符的发票关联</span>
          </div>

          <div class="drawer-table-wrap">
            <SoloTable
              :columns="candidateColumns"
              :data="detail?.candidates || []"
              :loading="detailLoading"
              :row-key="(row: ReceivableInvoiceCandidate) => row.invoiceEntryId"
              :row-props="candidateRowProps"
              remote
              empty-title="没有可关联的销项发票"
              empty-description="该客户在所选期间前后 3 个月内没有正常状态的销项发票；可换月份，或直接按发票号标记已开票。"
            />
          </div>

          <div class="footnote">
            关联只写入收款凭证的开票跟踪字段，不会创建、过账或冲销发票凭证。若发票凭证已过账，收款与发票可能各自确认了一次收入，请到发票台账按会计口径处理其中一张。
          </div>
        </template>
        <div v-else class="footnote">
          未归属客户的收款无法匹配候选发票。请先勾选收款并使用上方「客户归属」归到具体客户，或到发票台账核对。
        </div>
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
  grid-template-columns: repeat(5, minmax(0, 1fr));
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
  text-align: left;
  background: transparent;
  border: none;
  border-right: 1px solid var(--solo-border-light);
  min-width: 0;
}

.kpi-cell:last-child {
  border-right: none;
}

.kpi-cell.is-primary-focus {
  cursor: pointer;
  transition: background-color 0.15s ease;
}

.kpi-cell.is-primary-focus:hover {
  background: var(--solo-warning-bg);
}

.kpi-cell.is-primary-focus.is-filtered {
  background: var(--solo-warning-bg);
  box-shadow: inset 0 -2px 0 var(--solo-warning);
}

.kpi-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  font-weight: 500;
  color: var(--solo-text-secondary);
}

.kpi-pill {
  padding: 1px 6px;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-warning);
  color: var(--solo-bg-card);
  font-size: 10px;
  font-weight: 600;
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

.kpi-value.is-income {
  color: var(--solo-income);
}

.kpi-value.is-warn {
  color: var(--solo-expense);
}

.kpi-value.is-muted {
  color: var(--solo-text-secondary);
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

.pending-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: var(--solo-text-secondary);
  cursor: pointer;
  user-select: none;
}

.panel-meta {
  font-size: 12px;
  color: var(--solo-text-muted);
  font-variant-numeric: tabular-nums;
}

.customer-cell {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.customer-name {
  font-weight: 500;
  color: var(--solo-text-primary);
}

.amount-pending {
  color: var(--solo-warning);
  font-weight: 600;
}

.amount-done {
  color: var(--solo-income);
}

.amount-refund {
  color: var(--solo-expense);
}

.amount-zero {
  color: var(--solo-text-muted);
}

.link-invalid {
  color: var(--solo-expense);
  font-weight: 500;
}

:deep(.unassigned-row td) {
  background-color: var(--solo-warning-bg);
}

:deep(.unassigned-row td:first-child) {
  box-shadow: inset 3px 0 0 var(--solo-warning);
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

.drawer-metrics strong.is-income {
  color: var(--solo-income);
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
  display: flex;
  flex-direction: column;
  gap: 10px;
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

.action-bar-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--solo-border);
}

.selection-summary {
  font-size: 12.5px;
  color: var(--solo-text-primary);
}

.selection-summary strong {
  color: var(--solo-primary);
  font-weight: 650;
}

.mono-num {
  font-family: 'Inter', sans-serif;
  font-variant-numeric: tabular-nums;
}

.action-grid {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.action-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.action-label {
  width: 58px;
  font-size: 12px;
  font-weight: 500;
  color: var(--solo-text-secondary);
  flex-shrink: 0;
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

.drawer-table-wrap {
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius);
  overflow: hidden;
}

.candidate-status {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.risk-hint {
  font-size: 11px;
  line-height: 1.4;
  color: var(--solo-warning);
}

.candidate-actions {
  display: flex;
  flex-direction: column;
  gap: 4px;
  align-items: flex-end;
}

.match-hint {
  font-size: 11px;
  color: var(--solo-text-muted);
  font-variant-numeric: tabular-nums;
}

.match-hint.is-match {
  color: var(--solo-income);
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

@media (max-width: 1100px) {
  .kpi-strip {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }

  .kpi-cell {
    border-bottom: 1px solid var(--solo-border-light);
  }
}

@media (max-width: 640px) {
  .kpi-strip {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .kpi-cell {
    padding: 12px 14px;
  }

  .kpi-value {
    font-size: 18px;
  }
}
</style>
