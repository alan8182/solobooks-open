<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { usePageRefresh } from '@/composables/usePageRefresh'
import { h, ref, computed, onMounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  NCard, NButton, NTag, NSpace, NDataTable, NModal, useMessage,
  NSpin, NPagination, NSelect, NDropdown,
} from 'naive-ui'
import { SoloMonthPicker, SoloEmpty } from '@/components/ui'
import BossTrackNav from '@/components/business/BossTrackNav.vue'
import PrivateExpenseDrawer from './components/PrivateExpenseDrawer.vue'
import PrivateExpenseActionModal from './components/PrivateExpenseActionModal.vue'
import {
  getExpenses, deleteExpense, getExpenseSummary, getAllExpenses, settleExpense,
} from '@/api/private-expense'
import type {
  PrivateExpense, PrivateExpenseSummary, PrivateExpenseFilter,
  PrivateRecordType, PrivateSettlementStatus,
} from '@/api/private-expense'
import { formatMoney } from '@/utils/format'
import apiClient from '@/api/client'
import * as XLSX from 'xlsx'
import { saveWorkbook } from '@/utils/export'

const route = useRoute()
const router = useRouter()
const message = useMessage()

const drawerVisible = ref(false)
const editingExpenseId = ref<string | null>(null)

const actionModalVisible = ref(false)
const actionTarget = ref<PrivateExpense | null>(null)
const actionInitialTab = ref<'transfer' | 'link' | 'settle'>('transfer')

function openCreate() {
  editingExpenseId.value = null
  drawerVisible.value = true
}

function openEdit(id: string) {
  editingExpenseId.value = id
  drawerVisible.value = true
}

function openActionModal(row: PrivateExpense, tab: 'transfer' | 'link' | 'settle' = 'transfer') {
  actionTarget.value = row
  actionInitialTab.value = tab
  actionModalVisible.value = true
}

function handleMutationSuccess() {
  loadData()
  loadOfficialEntries()
}

watch(
  () => [route.query.create, route.query.edit],
  ([create, edit]) => {
    if (create) {
      openCreate()
    } else if (edit) {
      openEdit(String(edit))
    }
  },
  { immediate: true },
)

const loading = ref(false)
const exporting = ref(false)
const expenses = ref<PrivateExpense[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)

// Filters
const ownerName = ref('')
const recordType = ref('')
const platform = ref('')
const settlementStatus = ref('')
const selectedMonth = ref<string | null>(null)

const summary = ref<PrivateExpenseSummary>({
  count: 0,
  open_count: 0,
  open_expense_amount: 0,
  pending_invoice_expense_amount: 0,
  permanent_no_invoice_expense_amount: 0,
  open_income_gross_amount: 0,
  open_platform_deduction_amount: 0,
  open_net_income_amount: 0,
  open_available_income_amount: 0,
  open_restricted_income_amount: 0,
  open_deposit_amount: 0,
  returned_deposit_amount: 0,
  transferred_count: 0,
  transferred_amount: 0,
  platforms: [],
  available_owners: [],
  available_platforms: [],
  total_amount: 0,
  income_amount: 0,
  expense_amount: 0,
  deposit_amount: 0,
  available_income_amount: 0,
  offset_amount: 0,
  balance_amount: 0,
  owners: [],
})

function normalizeSummary(data: Partial<PrivateExpenseSummary>): PrivateExpenseSummary {
  const openExpense = Number(data.open_expense_amount ?? data.expense_amount ?? data.total_amount ?? 0)
  const openIncomeGross = Number(data.open_income_gross_amount ?? data.income_amount ?? 0)
  const openDeduction = Number(data.open_platform_deduction_amount ?? 0)
  const openNetIncome = Number(data.open_net_income_amount ?? (openIncomeGross - openDeduction))
  const openDeposit = Number(data.open_deposit_amount ?? data.deposit_amount ?? 0)
  return {
    count: Number(data.count ?? 0),
    open_count: Number(data.open_count ?? 0),
    open_expense_amount: openExpense,
    pending_invoice_expense_amount: Number(data.pending_invoice_expense_amount ?? 0),
    permanent_no_invoice_expense_amount: Number(data.permanent_no_invoice_expense_amount ?? 0),
    open_income_gross_amount: openIncomeGross,
    open_platform_deduction_amount: openDeduction,
    open_net_income_amount: openNetIncome,
    open_available_income_amount: Number(data.open_available_income_amount ?? data.available_income_amount ?? 0),
    open_restricted_income_amount: Number(data.open_restricted_income_amount ?? 0),
    open_deposit_amount: openDeposit,
    returned_deposit_amount: Number(data.returned_deposit_amount ?? 0),
    transferred_count: Number(data.transferred_count ?? 0),
    transferred_amount: Number(data.transferred_amount ?? 0),
    platforms: data.platforms || [],
    available_owners: data.available_owners || [],
    available_platforms: data.available_platforms || [],
    total_amount: Number(data.total_amount ?? openExpense),
    income_amount: Number(data.income_amount ?? openIncomeGross),
    expense_amount: Number(data.expense_amount ?? openExpense),
    deposit_amount: openDeposit,
    available_income_amount: Number(data.available_income_amount ?? 0),
    offset_amount: Number(data.offset_amount ?? 0),
    balance_amount: Number(data.balance_amount ?? 0),
    owners: data.owners || [],
  }
}

const ownerOptions = ref<Array<{ label: string; value: string }>>([])
const platformOptions = ref<Array<{ label: string; value: string }>>([])
const deleteTarget = ref<string | null>(null)
const showDeleteModal = ref(false)

const recordTypeOptions = [
  { label: '全部业务类型', value: '' },
  { label: '无票/待补票支出', value: 'expense' },
  { label: '私下/平台收款', value: 'income' },
  { label: '平台退货/佣金', value: 'platform_deduction' },
  { label: '押金保证金', value: 'deposit' },
]

const settlementStatusOptions = [
  { label: '全部处理状态', value: '' },
  { label: '体外待处理', value: 'open' },
  { label: '已转入公账', value: 'transferred' },
  { label: '已退回/结清', value: 'returned' },
  { label: '确认仅留体外', value: 'archived_offbook' },
]

const RECORD_TYPE_TAG: Record<PrivateRecordType, { label: string; type: 'error' | 'success' | 'warning' | 'info' }> = {
  expense: { label: '无票支出', type: 'error' },
  income: { label: '平台/私收', type: 'success' },
  platform_deduction: { label: '退货/佣金', type: 'warning' },
  deposit: { label: '押金保证金', type: 'info' },
}

const hasActiveFilter = computed(() => {
  return !!(ownerName.value || recordType.value || platform.value || settlementStatus.value || selectedMonth.value)
})

function resetFilters() {
  ownerName.value = ''
  recordType.value = ''
  platform.value = ''
  settlementStatus.value = ''
  selectedMonth.value = null
  page.value = 1
  loadData()
}

function getMonthDateRange(monthStr: string | null): { startDate: string; endDate: string } {
  if (!monthStr || !/^\d{4}-\d{2}$/.test(monthStr)) {
    return { startDate: '', endDate: '' }
  }
  const [yearStr, mStr] = monthStr.split('-')
  const year = parseInt(yearStr, 10)
  const month = parseInt(mStr, 10)
  const lastDay = new Date(year, month, 0).getDate()
  const pad = (n: number) => String(n).padStart(2, '0')
  return {
    startDate: `${yearStr}-${mStr}-01`,
    endDate: `${yearStr}-${mStr}-${pad(lastDay)}`,
  }
}

function buildCurrentFilter(): PrivateExpenseFilter {
  const { startDate, endDate } = getMonthDateRange(selectedMonth.value)
  return {
    recordType: recordType.value || undefined,
    platform: platform.value || undefined,
    settlementStatus: settlementStatus.value || undefined,
    startDate: startDate || undefined,
    endDate: endDate || undefined,
  }
}

function resolveRecordType(row: PrivateExpense): PrivateRecordType {
  if (row.record_type) return row.record_type
  if (row.category === '押金保证金') return 'deposit'
  if (row.direction === 'income') return 'income'
  return 'expense'
}

function resolveSettlementStatus(row: PrivateExpense): PrivateSettlementStatus {
  if (row.settlement_status) return row.settlement_status
  if (row.linked_entry_id || row.substitute_entry_id) return 'transferred'
  return 'open'
}

async function loadData() {
  loading.value = true
  try {
    const filter = buildCurrentFilter()
    const [listRes, summaryRes] = await Promise.all([
      getExpenses(page.value, pageSize.value, ownerName.value, filter),
      getExpenseSummary(ownerName.value, filter),
    ])
    expenses.value = listRes.items
    total.value = listRes.total
    summary.value = normalizeSummary(summaryRes)

    const owners = summaryRes.available_owners?.length
      ? summaryRes.available_owners
      : (summaryRes.owners || []).map(item => item.owner_name)
    if (owners.length) {
      ownerOptions.value = owners.map(name => ({ label: name, value: name }))
    }
    const plats = summaryRes.available_platforms || []
    platformOptions.value = plats.map(p => ({ label: p, value: p }))
  } catch {
    message.error('加载失败')
  } finally {
    loading.value = false
  }
}

function handleFilterChange() {
  page.value = 1
  loadData()
}

watch([ownerName, recordType, platform, settlementStatus, selectedMonth], () => {
  handleFilterChange()
})

function togglePlatformFilter(platName: string) {
  if (platName === '未分平台') return
  platform.value = platform.value === platName ? '' : platName
}

function confirmDelete(id: string) {
  deleteTarget.value = id
  showDeleteModal.value = true
}

async function handleDelete() {
  if (!deleteTarget.value) return
  try {
    await deleteExpense(deleteTarget.value)
    message.success('已删除')
    showDeleteModal.value = false
    deleteTarget.value = null
    await loadData()
  } catch {
    message.error('删除失败')
  }
}

async function handleReopen(row: PrivateExpense) {
  try {
    await settleExpense(row.id, 'open')
    message.success('已恢复为待处理')
    await loadData()
  } catch {
    message.error('操作失败')
  }
}

function handlePageChange(p: number) {
  page.value = p
  loadData()
}

const officialEntries = ref<any[]>([])

async function loadOfficialEntries() {
  try {
    const resp: any = await apiClient.get('/api/record/entries')
    officialEntries.value = resp.entries || []
  } catch {
    // silent
  }
}

function goVoucher(entryId: string) {
  if (!entryId) return
  router.push({ path: `/vouchers/${entryId}` })
}

onMounted(async () => {
  await loadOfficialEntries()
  loadData()
})

const visiblePlatforms = computed(() => (
  (summary.value.platforms || []).filter(p => p.platform && p.platform !== '未分平台')
))

// Columns
const columns = [
  { title: '日期', key: 'occur_date', width: 96 },
  {
    title: '类型', key: 'record_type', width: 88,
    render: (row: PrivateExpense) => {
      const rt = resolveRecordType(row)
      const meta = RECORD_TYPE_TAG[rt]
      return h(NTag, { size: 'small', type: meta.type, bordered: false }, { default: () => meta.label })
    },
  },
  {
    title: '事由 / 平台', key: 'title', minWidth: 180,
    render: (row: PrivateExpense) => h('div', { class: 'title-cell' }, [
      h('span', { class: 'row-title', title: row.title }, row.title),
      h('div', { class: 'row-sub' }, [
        row.platform ? h(NTag, { size: 'tiny', bordered: false, type: 'default' }, { default: () => row.platform }) : null,
        row.category ? h('span', { class: 'row-cat' }, row.category) : null,
      ]),
    ]),
  },
  {
    title: '归属 / 账户', key: 'owner_name', width: 126,
    render: (row: PrivateExpense) => h('div', { class: 'owner-cell' }, [
      h('span', { class: 'owner-name' }, row.owner_name || '本人'),
      h('span', { class: 'account-name' }, row.private_account || '其他'),
    ]),
  },
  {
    title: '金额', key: 'amount', width: 118, align: 'right' as const,
    render: (row: PrivateExpense) => {
      const rt = resolveRecordType(row)
      const isIncome = rt === 'income'
      return h('span', {
        style: {
          color: rt === 'deposit' ? 'var(--solo-primary)' : isIncome ? 'var(--solo-income)' : 'var(--solo-expense)',
          fontWeight: 600,
          fontVariantNumeric: 'tabular-nums',
        },
      }, `${isIncome ? '+' : '-'}${formatMoney(row.amount)}`)
    },
  },
  {
    title: '状态与公账衔接', key: 'settlement_status', width: 165,
    render: (row: PrivateExpense) => {
      const st = resolveSettlementStatus(row)
      const rt = resolveRecordType(row)
      if (st === 'transferred') {
        const entryId = row.linked_entry_id || row.substitute_entry_id || ''
        const vLabel = row.linked_voucher_no || (entryId ? '查看凭证' : '已入公账')
        return h(NSpace, { vertical: true, size: 2 }, {
          default: () => [
            h(NTag, { size: 'small', type: 'success', bordered: false }, { default: () => '已转入公账' }),
            entryId
              ? h('a', {
                class: 'voucher-link',
                onClick: (e: MouseEvent) => { e.preventDefault(); goVoucher(entryId) },
              }, vLabel)
              : null,
          ],
        })
      }
      if (st === 'returned') {
        return h(NTag, { size: 'small', type: 'info', bordered: false }, {
          default: () => rt === 'deposit' ? '押金已退回' : '已结清',
        })
      }
      if (st === 'archived_offbook') {
        return h(NTag, { size: 'small', type: 'default', bordered: false }, { default: () => '仅留体外' })
      }
      // open 状态：显示细粒度提示
      if (rt === 'deposit') {
        return h(NTag, { size: 'small', type: 'info', bordered: false }, { default: () => '在途押金' })
      }
      if (rt === 'income') {
        const avail = row.is_available === undefined ? true : Boolean(row.is_available)
        return h(NTag, { size: 'small', type: avail ? 'warning' : 'default', bordered: false }, {
          default: () => avail ? '待转公账/开票' : '平台待结算',
        })
      }
      if (row.tax_deduct_expectation === 'permanent_no_invoice') {
        return h(NTag, { size: 'small', type: 'default', bordered: false }, { default: () => '永久无票' })
      }
      return h(NTag, { size: 'small', type: 'warning', bordered: false }, {
        default: () => row.invoice_status === 'has_invoice' ? '已有票待入账' : '待补发票',
      })
    },
  },
  {
    title: '操作', key: 'actions', width: 136,
    render: (row: PrivateExpense) => {
      const st = resolveSettlementStatus(row)
      const rt = resolveRecordType(row)

      const moreOptions = [
        ...(st === 'open' ? [
          { label: '关联已有公账凭证', key: 'link' },
          { label: rt === 'deposit' ? '标记押金已退回' : '确认仅留体外', key: 'settle' },
        ] : []),
        ...(st === 'returned' || st === 'archived_offbook' ? [
          { label: '恢复为待处理', key: 'reopen' },
        ] : []),
        { label: '编辑', key: 'edit' },
        { label: '删除', key: 'delete' },
      ]

      const handleMore = (key: string) => {
        if (key === 'link') openActionModal(row, 'link')
        else if (key === 'settle') openActionModal(row, 'settle')
        else if (key === 'reopen') handleReopen(row)
        else if (key === 'edit') openEdit(row.id)
        else if (key === 'delete') confirmDelete(row.id)
      }

      return h(NSpace, { size: 4, wrap: false }, {
        default: () => [
          st === 'open'
            ? h(NButton, {
              size: 'tiny',
              type: 'primary',
              secondary: true,
              onClick: () => openActionModal(row, rt === 'deposit' ? 'settle' : 'transfer'),
            }, { default: () => rt === 'deposit' ? '退回' : '转公账' })
            : h(NButton, {
              size: 'tiny',
              quaternary: true,
              onClick: () => openEdit(row.id),
            }, { default: () => '详情' }),
          h(NDropdown, {
            trigger: 'click',
            options: moreOptions,
            onSelect: handleMore,
          }, {
            default: () => h(NButton, { size: 'tiny', quaternary: true }, { default: () => '更多' }),
          }),
        ],
      })
    },
  },
]

// Export to Excel
async function handleExport() {
  exporting.value = true
  try {
    const filter = buildCurrentFilter()
    const allItems = await getAllExpenses(ownerName.value, filter)
    if (allItems.length === 0) {
      message.warning('当前筛选条件下没有可导出的私账记录')
      return
    }

    const statusTextMap: Record<PrivateSettlementStatus, string> = {
      open: '体外待处理',
      transferred: '已转入公账',
      returned: '已退回/结清',
      archived_offbook: '确认仅留体外',
    }

    const detailRows = allItems.map(item => {
      const rt = resolveRecordType(item)
      const st = resolveSettlementStatus(item)
      const isIncome = rt === 'income'
      return {
        '发生日期': item.occur_date || '',
        '业务类型': RECORD_TYPE_TAG[rt].label,
        '所属平台': item.platform || '',
        '事由': item.title,
        '归属人': item.owner_name || '本人',
        '收付账户': item.private_account || '其他',
        '金额': (isIncome ? 1 : -1) * Number(item.amount),
        '分类': item.category || '',
        '处理状态': statusTextMap[st],
        '关联公账凭证号': item.linked_voucher_no || item.linked_entry_id || '',
        '备注': item.settled_note || item.memo || '',
      }
    })

    const summaryRows = [
      { '项目': '统计范围', '数值/说明': ownerName.value ? `归属人：${ownerName.value}` : '全部归属人' },
      { '项目': '总记录数', '数值/说明': `${summary.value.count} 笔` },
      { '项目': '待处理体外支出', '数值/说明': summary.value.open_expense_amount || 0 },
      { '项目': '其中：待补发票支出', '数值/说明': summary.value.pending_invoice_expense_amount || 0 },
      { '项目': '其中：永久无票支出', '数值/说明': summary.value.permanent_no_invoice_expense_amount || 0 },
      { '项目': '体外/平台净收款', '数值/说明': summary.value.open_net_income_amount || 0 },
      { '项目': '其中：平台/私户收款总额', '数值/说明': summary.value.open_income_gross_amount || 0 },
      { '项目': '其中：平台退货与佣金扣减', '数值/说明': summary.value.open_platform_deduction_amount || 0 },
      { '项目': '在途押金保证金', '数值/说明': summary.value.open_deposit_amount || 0 },
      { '项目': '已转入公账', '数值/说明': `${summary.value.transferred_count || 0} 笔（¥${Number(summary.value.transferred_amount || 0).toFixed(2)}）` },
    ]

    const wb = XLSX.utils.book_new()
    const wsDetail = XLSX.utils.json_to_sheet(detailRows)
    wsDetail['!cols'] = [
      { wch: 12 }, { wch: 12 }, { wch: 12 }, { wch: 24 }, { wch: 10 },
      { wch: 14 }, { wch: 12 }, { wch: 14 }, { wch: 14 }, { wch: 20 }, { wch: 22 },
    ]
    XLSX.utils.book_append_sheet(wb, wsDetail, '私账收支明细')

    const wsSummary = XLSX.utils.json_to_sheet(summaryRows)
    wsSummary['!cols'] = [{ wch: 24 }, { wch: 36 }]
    XLSX.utils.book_append_sheet(wb, wsSummary, '体外账与转公账汇总')

    const dateStr = new Date().toISOString().slice(0, 10)
    const fileName = `老板私账对账单_${ownerName.value || '全部'}_${dateStr}.xlsx`
    saveWorkbook(wb, fileName)
    message.success('已导出对账单 Excel')
  } catch {
    message.error('导出失败，请重试')
  } finally {
    exporting.value = false
  }
}

usePageRefresh(loadData)
</script>

<template>
  <div class="pe-page">
    <BossTrackNav />
    <div class="page-header">
      <div class="header-left">
        <div class="title-row">
          <h2>老板私账</h2>
          <NTag size="small" :bordered="false" round type="info">体外账与平台中转</NTag>
        </div>
        <p class="subtitle">
          集中记录暂未入公账的无票支出、非对公平台收支与在途押金；补票或确认申报时一键转入公司公账，自动进入凭证与垫付台账
        </p>
      </div>
      <div class="header-actions">
        <NButton size="small" secondary :loading="exporting" @click="handleExport">
          <template #icon><i class="ri-download-2-line" /></template>
          导出对账单
        </NButton>
        <NButton size="small" type="primary" @click="openCreate">
          <template #icon><i class="ri-add-line" /></template>
          记一笔私账
        </NButton>
      </div>
    </div>

    <!-- 4-Stat Synced Cards -->
    <div class="stats-grid">
      <div class="stat-card">
        <div class="stat-header">
          <span class="stat-label">待处理体外支出</span>
          <span class="stat-badge expense">未入公账</span>
        </div>
        <div class="stat-value expense-text">{{ formatMoney(summary.open_expense_amount || 0) }}</div>
        <div class="stat-desc">
          待补票 {{ formatMoney(summary.pending_invoice_expense_amount || 0) }} · 永久无票 {{ formatMoney(summary.permanent_no_invoice_expense_amount || 0) }}
        </div>
      </div>

      <div class="stat-card">
        <div class="stat-header">
          <span class="stat-label">体外/平台净收款</span>
          <span class="stat-badge income">扣退货佣金</span>
        </div>
        <div class="stat-value income-text">{{ formatMoney(summary.open_net_income_amount || 0) }}</div>
        <div class="stat-desc">
          代收 {{ formatMoney(summary.open_income_gross_amount || 0) }} − 退货/佣金 {{ formatMoney(summary.open_platform_deduction_amount || 0) }}
        </div>
      </div>

      <div class="stat-card">
        <div class="stat-header">
          <span class="stat-label">在途押金保证金</span>
          <span class="stat-badge muted">可收回资产</span>
        </div>
        <div class="stat-value">{{ formatMoney(summary.open_deposit_amount || 0) }}</div>
        <div class="stat-desc">
          不计入损益<template v-if="(summary.returned_deposit_amount || 0) > 0"> · 已退回 {{ formatMoney(summary.returned_deposit_amount || 0) }}</template>
        </div>
      </div>

      <div class="stat-card highlight-card is-success">
        <div class="stat-header">
          <span class="stat-label">已转入公账</span>
          <span class="stat-badge badge-success">{{ summary.transferred_count || 0 }} 笔闭环</span>
        </div>
        <div class="stat-value income-text">{{ formatMoney(summary.transferred_amount || 0) }}</div>
        <div class="stat-desc">已生成或关联正式凭证，首页含私账自动去重</div>
      </div>
    </div>

    <!-- Platform Quick Summary Pills -->
    <div v-if="visiblePlatforms.length > 0" class="platform-strip">
      <span class="strip-label">按平台速览：</span>
      <button
        v-for="p in visiblePlatforms"
        :key="p.platform"
        type="button"
        class="platform-pill"
        :class="{ active: platform === p.platform }"
        @click="togglePlatformFilter(p.platform)"
      >
        <strong>{{ p.platform }}</strong>
        <span v-if="Number(p.income_amount) > 0 || Number(p.deduction_amount) > 0" class="pill-income">
          净收 {{ formatMoney(p.net_income_amount) }}
        </span>
        <span v-if="Number(p.expense_amount) > 0" class="pill-expense">
          支出 {{ formatMoney(p.expense_amount) }}
        </span>
        <span v-if="Number(p.deposit_amount) > 0" class="pill-deposit">
          押金 {{ formatMoney(p.deposit_amount) }}
        </span>
      </button>
    </div>

    <!-- Unified Filter Bar -->
    <div class="filter-bar">
      <div class="filter-left">
        <NSelect
          v-model:value="ownerName"
          :options="[{ label: '全部归属人', value: '' }, ...ownerOptions]"
          placeholder="归属人"
          size="small"
          style="width: 120px"
        />
        <NSelect
          v-model:value="recordType"
          :options="recordTypeOptions"
          placeholder="业务类型"
          size="small"
          style="width: 145px"
        />
        <NSelect
          v-model:value="platform"
          :options="[{ label: '全部平台/渠道', value: '' }, ...platformOptions]"
          placeholder="所属平台"
          size="small"
          style="width: 135px"
        />
        <NSelect
          v-model:value="settlementStatus"
          :options="settlementStatusOptions"
          placeholder="处理状态"
          size="small"
          style="width: 130px"
        />
        <SoloMonthPicker
          v-model:value="selectedMonth"
          placeholder="按月份筛选"
          clearable
          style="width: 130px"
        />
      </div>
      <div class="filter-right" v-if="hasActiveFilter">
        <NButton quaternary size="small" @click="resetFilters">
          <template #icon><i class="ri-refresh-line" /></template>
          重置筛选
        </NButton>
      </div>
    </div>

    <!-- Table or Empty -->
    <NSpin :show="loading">
      <NCard :bordered="false" class="table-card">
        <template v-if="!loading && expenses.length === 0">
          <SoloEmpty
            title="暂无私账记录"
            description="未查询到符合条件的记录，可调整筛选或点击右上角「记一笔私账」"
          />
        </template>
        <template v-else>
          <NDataTable
            :columns="columns"
            :data="expenses"
            :row-key="(row: PrivateExpense) => row.id"
            :bordered="false"
            striped
            size="small"
          />
          <div class="pagination-wrap" v-if="total > 0">
            <NPagination
              :page="page"
              :page-size="pageSize"
              :item-count="total"
              :prefix="({ itemCount }) => `共 ${itemCount ?? 0} 条`"
              @update:page="handlePageChange"
            />
          </div>
        </template>
      </NCard>
    </NSpin>

    <p class="pe-disclaimer">
      提示：体外私账仅供经营跟踪与转入公账前的中转管理；正式入账后的老板/员工垫付请前往「垫付未报销汇总」核销还款，永久无票支出入账时请按税法口径在企业所得税汇算清缴时作纳税调增。
    </p>

    <!-- Delete confirm -->
    <NModal
      v-model:show="showDeleteModal"
      preset="dialog"
      title="确认删除"
      content="确定要删除这条私账记录吗？（如已转入公账，不会自动删除对应公账凭证）"
      positive-text="删除"
      negative-text="取消"
      @positive-click="handleDelete"
      @negative-click="showDeleteModal = false"
    />

    <!-- Private expense create/edit drawer -->
    <PrivateExpenseDrawer
      v-model:show="drawerVisible"
      :expense-id="editingExpenseId"
      @success="handleMutationSuccess"
    />

    <!-- Transfer / Link / Settle action modal -->
    <PrivateExpenseActionModal
      v-model:show="actionModalVisible"
      :expense="actionTarget"
      :initial-tab="actionInitialTab"
      :official-entries="officialEntries"
      @success="handleMutationSuccess"
    />
  </div>
</template>

<style scoped>
.pe-page {
  max-width: var(--page-width);
  margin: 0 auto;
  padding: 16px 0 48px 0;
  width: 100%;
  box-sizing: border-box;
}

.page-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 18px;
}

.header-left {
  flex: 1;
  min-width: 0;
}

.title-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

.title-row h2 {
  margin: 0;
  font-size: 20px;
  font-weight: 600;
  color: var(--solo-text-primary);
}

.subtitle {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--solo-text-muted);
}

.header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
  white-space: nowrap;
}

.stats-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
  margin-bottom: 14px;
  width: 100%;
  box-sizing: border-box;
}

.stat-card {
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius-lg);
  padding: 10px 14px;
  display: flex;
  flex-direction: column;
  justify-content: center;
  min-height: 84px;
  min-width: 0;
  box-sizing: border-box;
  overflow: hidden;
}

.stat-card.highlight-card.is-success {
  background: color-mix(in oklch, var(--solo-bg-card) 94%, var(--solo-income) 6%);
  border-color: color-mix(in oklch, var(--solo-border-light) 65%, var(--solo-income) 35%);
}

.stat-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-bottom: 4px;
}

.stat-label {
  font-size: 12px;
  color: var(--solo-text-secondary);
  font-weight: 500;
  white-space: nowrap;
}

.stat-badge {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 999px;
  font-weight: 500;
  white-space: nowrap;
}

.stat-badge.expense {
  background: color-mix(in oklch, var(--solo-expense) 12%, transparent);
  color: var(--solo-expense);
}

.stat-badge.income {
  background: color-mix(in oklch, var(--solo-income) 12%, transparent);
  color: var(--solo-income);
}

.stat-badge.muted {
  background: var(--solo-bg-hover);
  color: var(--solo-text-muted);
}

.stat-badge.badge-success {
  background: color-mix(in oklch, var(--solo-income) 15%, transparent);
  color: var(--solo-income);
}

.stat-value {
  font-size: 18px;
  font-weight: 700;
  color: var(--solo-text-primary);
  line-height: 1.2;
  margin-bottom: 3px;
  font-variant-numeric: tabular-nums;
}

.stat-value.expense-text {
  color: var(--solo-expense);
}

.stat-value.income-text {
  color: var(--solo-income);
}

.stat-desc {
  font-size: 11.5px;
  color: var(--solo-text-muted);
  line-height: 1.3;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.platform-strip {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}

.strip-label {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.platform-pill {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 5px 10px;
  border-radius: 999px;
  border: 1px solid var(--solo-border-light);
  background: var(--solo-bg-card);
  color: var(--solo-text-primary);
  font-size: 12px;
  cursor: pointer;
  transition: all 0.15s ease;
}

.platform-pill:hover,
.platform-pill.active {
  border-color: var(--solo-primary);
  background: var(--solo-bg-blue-soft, #edf3ff);
}

.pill-income {
  color: var(--solo-income);
  font-variant-numeric: tabular-nums;
}

.pill-expense {
  color: var(--solo-expense);
  font-variant-numeric: tabular-nums;
}

.pill-deposit {
  color: var(--solo-primary);
  font-variant-numeric: tabular-nums;
}

.filter-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: 14px;
  padding: 10px 14px;
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius-lg);
}

.filter-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.title-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.row-title {
  color: var(--solo-text-primary);
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.row-sub {
  display: flex;
  align-items: center;
  gap: 6px;
}

.row-cat {
  font-size: 11.5px;
  color: var(--solo-text-muted);
}

.owner-cell {
  display: flex;
  min-width: 0;
  flex-direction: column;
  line-height: 1.35;
}

.owner-name {
  color: var(--solo-text-primary);
  font-weight: 500;
}

.account-name {
  overflow: hidden;
  color: var(--solo-text-muted);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.voucher-link {
  font-size: 11.5px;
  color: var(--solo-primary);
  cursor: pointer;
  text-decoration: none;
}

.voucher-link:hover {
  text-decoration: underline;
}

.table-card {
  border-radius: var(--solo-radius-lg);
}

.pagination-wrap {
  margin-top: 16px;
  display: flex;
  justify-content: center;
}

.pe-disclaimer {
  margin: 12px 2px 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--solo-text-muted);
}

@media (max-width: 768px) {
  .stats-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 480px) {
  .stats-grid {
    grid-template-columns: 1fr;
  }
  .page-header {
    flex-direction: column;
    align-items: stretch;
  }
}
</style>
