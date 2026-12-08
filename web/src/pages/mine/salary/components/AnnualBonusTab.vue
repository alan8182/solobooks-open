<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  NButton, NDatePicker, NDropdown, NInput, NInputNumber,
  NModal, NSelect, NSpace, NSpin, NTag, useMessage,
} from 'naive-ui'
import dayjs from 'dayjs'
import { formatMoney } from '@/utils/format'
import { SoloEmpty } from '@/components/ui'
import GuideTrigger from '@/components/business/GuideTrigger.vue'
import { useEntryStore } from '@/stores/entry'
import { useWorkspaceViewStore } from '@/stores/workspaceView'
import { useDeleteConfirm } from '@/composables/useDeleteConfirm'
import type { DepartmentItem, Employee } from '@/api/salary'
import {
  accrueAnnualBonusSheet,
  applyAnnualBonusPayment,
  createAnnualBonusSheet,
  deleteAnnualBonusSheet,
  exportAnnualBonusSheet,
  exportAnnualBonusSlip,
  getAnnualBonusPaymentSuggestions,
  getAnnualBonusSheet,
  listAnnualBonusSheets,
  markAnnualBonusTaxCombined,
  payAnnualBonusSheet,
  payAnnualBonusTax,
  previewAnnualBonusTax,
  unaccrueAnnualBonusSheet,
  updateAnnualBonusSheet,
  type AnnualBonusPaymentSuggestion,
  type AnnualBonusRecord,
  type AnnualBonusSheet,
  type AnnualBonusTaxMode,
} from '@/api/annual-bonus'
import {
  annualBonusStatusMeta,
  calcSeparateBonusTax,
  computeAnnualBonusTotals,
  detectBonusBlindSpot,
} from '@/utils/annualBonus'
import AnnualBonusTaxModal from './AnnualBonusTaxModal.vue'

const props = defineProps<{
  employees: Employee[]
  departments: DepartmentItem[]
  minMonth?: string
}>()

const emit = defineEmits<{
  (e: 'goto-roster'): void
  (e: 'add-employee'): void
}>()

const router = useRouter()
const message = useMessage()
const entryStore = useEntryStore()
const viewStore = useWorkspaceViewStore()
const { confirmDelete } = useDeleteConfirm()

const currentYear = dayjs().year()
const fiscalYear = ref(currentYear)
const loading = ref(false)
const busy = ref(false)
const exporting = ref(false)
const exportingRecordId = ref('')
const applyingKey = ref('')
const showSuggestions = ref(false)
const saveState = ref<'idle' | 'saving' | 'saved'>('idle')
const payDate = ref(dayjs().format('YYYY-MM-DD'))

const sheets = ref<AnnualBonusSheet[]>([])
const activeSheet = ref<AnnualBonusSheet | null>(null)
const rows = ref<AnnualBonusRecord[]>([])

// 弹窗状态
const showTaxModal = ref(false)
const taxTarget = ref<AnnualBonusRecord | null>(null)
const showCreateModal = ref(false)
const creatingBatch = ref(false)
const createForm = ref({ title: '', accrualMonth: `${currentYear}-12` })
const showUnaccrueModal = ref(false)
const unaccrueReason = ref('年终奖数据核对有误，撤销重算')
const unaccruing = ref(false)
const suggestions = ref<AnnualBonusPaymentSuggestion[]>([])

const minYear = computed(() => {
  const y = Number(String(props.minMonth || '').slice(0, 4))
  return Number.isFinite(y) && y >= 2000 ? y : currentYear - 2
})

const yearOptions = computed(() => {
  const start = Math.min(minYear.value, currentYear - 1)
  const end = currentYear + 1
  const list: Array<{ label: string; value: number }> = []
  for (let y = end; y >= start; y -= 1) {
    list.push({ label: `${y} 年度`, value: y })
  }
  return list
})

const accrualMonthOptions = computed(() => {
  const y = fiscalYear.value
  const list: Array<{ label: string; value: string; disabled: boolean }> = []
  for (let m = 12; m >= 1; m -= 1) {
    const val = `${y}-${String(m).padStart(2, '0')}`
    const disabled = Boolean(props.minMonth && val < props.minMonth)
    list.push({ label: `${y}年${m}月`, value: val, disabled })
  }
  return list
})

const isDraft = computed(() => activeSheet.value?.status === 'draft')
const statusPill = computed(() => annualBonusStatusMeta(activeSheet.value?.status, viewStore.isBoss))

const totals = computed(() => computeAnnualBonusTotals(rows.value))
const barSegments = computed(() => {
  const total = totals.value.totalBonus
  if (total <= 0) return { net: 0, tax: 0 }
  const net = Math.min(Math.max((totals.value.totalNet / total) * 100, 0), 100)
  const tax = Math.min(Math.max((totals.value.totalTax / total) * 100, 0), 100 - net)
  return { net: Number(net.toFixed(2)), tax: Number(tax.toFixed(2)) }
})

const hasRdRecords = computed(() => rows.value.some((r) => Number(r.rdProjectCount || 0) > 0))
const blindSpotCount = computed(() =>
  rows.value.filter((r) => r.tax_mode === 'separate' && detectBonusBlindSpot(Number(r.bonus_amount || 0))).length,
)

const isTaxSettled = computed(() => {
  const st = activeSheet.value?.taxPaymentStatus
  return st === 'posted' || st === 'not_required' || st === 'settled_combined'
})
const isFullySettled = computed(() =>
  Boolean(activeSheet.value && activeSheet.value.paymentStatus === 'posted' && isTaxSettled.value),
)

const voucherDropdownOptions = computed(() => {
  const s = activeSheet.value
  if (!s) return []
  const items: Array<{ label: string; key: string }> = []
  if (s.accrual_voucher_id) items.push({ label: '查看计提凭证', key: s.accrual_voucher_id })
  if (s.payment_voucher_id) items.push({ label: '查看发放凭证', key: s.payment_voucher_id })
  if (s.tax_paid_voucher_id) items.push({ label: '查看个税凭证', key: s.tax_paid_voucher_id })
  return items
})

type StepState = 'done' | 'current' | 'review' | 'wait'
const steps = computed<Array<{ title: string; desc: string; state: StepState }>>(() => {
  const s = activeSheet.value
  const accrued = s?.status === 'accrued' || s?.status === 'paid'
  const step1: StepState = accrued ? 'done' : s?.status === 'pending_review' ? 'review' : 'current'
  const step2: StepState = s?.paymentStatus === 'posted' ? 'done'
    : s?.paymentStatus === 'pending_review' ? 'review' : accrued ? 'current' : 'wait'
  const step3: StepState = isTaxSettled.value ? 'done'
    : s?.taxPaymentStatus === 'pending_review' ? 'review' : accrued ? 'current' : 'wait'
  const label = (st: StepState, done: string, cur: string) =>
    st === 'done' ? done : st === 'review' ? '凭证待复核' : st === 'current' ? cur : '待上一步完成'
  const boss = viewStore.isBoss
  return [
    { title: boss ? '① 确认年终奖' : '① 计提年终奖', desc: label(step1, boss ? '已确认入账' : '已列入归属月成本', boss ? '填写金额并对比计税' : '核对后计提记账'), state: step1 },
    { title: boss ? '② 登记发钱' : '② 独立发放', desc: label(step2, boss ? '已登记打款' : '已生成发放凭证', boss ? '选实际打款日或匹配流水' : '独立出账，可延至次年初'), state: step2 },
    { title: boss ? '③ 个税处理' : '③ 个税扣缴', desc: label(step3, s?.taxPaymentStatus === 'settled_combined' ? '已随月薪合并缴税' : '已完成缴税', boss ? '单独缴税或标为随月薪合并' : '单独缴税或合并标记'), state: step3 },
  ]
})

const activeDownstreamLabels = computed(() => {
  const s = activeSheet.value
  if (!s) return []
  const active = (st?: string) => st === 'posted' || st === 'pending_review'
  const labels: string[] = []
  if (active(s.paymentStatus) || Boolean(s.payment_voucher_id)) labels.push('年终奖发放')
  if (active(s.taxPaymentStatus) || Boolean(s.tax_paid_voucher_id)) labels.push('年终奖个税')
  return labels
})
const hasActiveDownstream = computed(() => activeDownstreamLabels.value.length > 0)

const unaccrueButtonLabel = computed(() => {
  if (activeSheet.value?.status === 'pending_review') return viewStore.isBoss ? '撤回重改' : '撤回计提'
  if (hasActiveDownstream.value) return viewStore.isBoss ? '撤销重算' : '全部冲销重算'
  return viewStore.isBoss ? '撤销确认' : '冲销计提'
})

// ---- 自动保存与个税联动 ----
let autoSaveTimer: ReturnType<typeof setTimeout> | null = null
const combinedTimers = new Map<string, ReturnType<typeof setTimeout>>()

function clearAutoSaveTimer() {
  if (autoSaveTimer) {
    clearTimeout(autoSaveTimer)
    autoSaveTimer = null
  }
}

function hydrateRows(sheet: AnnualBonusSheet | null) {
  activeSheet.value = sheet
  rows.value = (sheet?.records || []).map((r) => ({
    ...r,
    bonus_amount: Number(r.bonus_amount || 0),
    personal_tax: Number(r.personal_tax || 0),
    net_amount: Number(r.net_amount || 0),
  }))
}

function scheduleAutoSave() {
  if (!isDraft.value || !activeSheet.value?.id) return
  clearAutoSaveTimer()
  saveState.value = 'saving'
  const sheetId = activeSheet.value.id
  autoSaveTimer = setTimeout(async () => {
    autoSaveTimer = null
    try {
      const updated = await updateAnnualBonusSheet(sheetId, {
        records: rows.value.map((r) => ({
          id: r.id,
          bonus_amount: Number(r.bonus_amount || 0),
          tax_mode: r.tax_mode,
          personal_tax: Number(r.personal_tax || 0),
          tax_overridden: Boolean(r.tax_overridden),
        })),
      })
      hydrateRows(updated)
      const idx = sheets.value.findIndex((item) => item.id === updated.id)
      if (idx >= 0) sheets.value[idx] = updated
      saveState.value = 'saved'
    } catch {
      saveState.value = 'idle'
    }
  }, 700)
}

onBeforeUnmount(() => {
  clearAutoSaveTimer()
  combinedTimers.forEach((t) => clearTimeout(t))
})

function recalcRow(row: AnnualBonusRecord, triggerSave = true) {
  const bonus = Math.max(Number(row.bonus_amount || 0), 0)
  if (bonus <= 0) {
    row.bonus_amount = 0
    row.personal_tax = 0
    row.tax_overridden = 0
    row.net_amount = 0
    row.blindSpot = null
    if (triggerSave) scheduleAutoSave()
    return
  }

  if (!row.tax_overridden) {
    if (row.ownerIitExempt) {
      row.personal_tax = 0
    } else if (row.tax_mode === 'separate') {
      const calc = calcSeparateBonusTax(bonus)
      row.personal_tax = calc.tax
    } else {
      scheduleCombinedPreview(row)
    }
  }
  const clampedTax = Math.min(Math.max(Number(row.personal_tax || 0), 0), bonus)
  row.personal_tax = clampedTax
  row.net_amount = Math.round((bonus - clampedTax) * 100) / 100
  row.blindSpot = !row.ownerIitExempt && row.tax_mode === 'separate' ? (detectBonusBlindSpot(bonus) as any) : null
  if (triggerSave) scheduleAutoSave()
}

function scheduleCombinedPreview(row: AnnualBonusRecord) {
  if (!activeSheet.value) return
  if (combinedTimers.has(row.id)) clearTimeout(combinedTimers.get(row.id)!)
  const timer = setTimeout(async () => {
    combinedTimers.delete(row.id)
    if (!activeSheet.value || row.tax_overridden || row.tax_mode !== 'combined') return
    try {
      const res = await previewAnnualBonusTax({
        employeeId: row.employee_id,
        fiscalYear: fiscalYear.value,
        accrualMonth: activeSheet.value.accrual_month,
        bonusAmount: Number(row.bonus_amount || 0),
        excludeSheetId: activeSheet.value.id,
      })
      if (!row.tax_overridden && row.tax_mode === 'combined') {
        row.personal_tax = Number(res.combined.tax || 0)
        row.net_amount = Math.round((Number(row.bonus_amount || 0) - Number(row.personal_tax || 0)) * 100) / 100
        scheduleAutoSave()
      }
    } catch {
      // 忽略静默试算失败
    }
  }, 450)
  combinedTimers.set(row.id, timer)
}

function toggleTaxMode(row: AnnualBonusRecord) {
  if (!isDraft.value) return
  row.tax_mode = row.tax_mode === 'separate' ? 'combined' : 'separate'
  row.tax_overridden = 0
  recalcRow(row, true)
}

function fixRowBlindSpot(row: AnnualBonusRecord) {
  if (!isDraft.value) return
  const spot = detectBonusBlindSpot(Number(row.bonus_amount || 0))
  if (!spot) return
  row.bonus_amount = spot.safeTarget
  row.tax_mode = 'separate'
  row.tax_overridden = 0
  recalcRow(row, true)
  message.success(`已将 ${row.employee_name} 年终奖调整为安全临界值 ${formatMoney(spot.safeTarget)}`)
}

function openTaxModal(row: AnnualBonusRecord) {
  taxTarget.value = row
  showTaxModal.value = true
}

function onTaxApplied(payload: {
  bonusAmount: number
  taxMode: AnnualBonusTaxMode
  personalTax: number
  taxOverridden: boolean
}) {
  if (!taxTarget.value) return
  const target = rows.value.find((r) => r.id === taxTarget.value!.id)
  if (!target) return
  target.bonus_amount = payload.bonusAmount
  target.tax_mode = payload.taxMode
  target.personal_tax = payload.personalTax
  target.tax_overridden = payload.taxOverridden ? 1 : 0
  target.net_amount = Math.round((payload.bonusAmount - payload.personalTax) * 100) / 100
  target.blindSpot = target.tax_mode === 'separate' ? (detectBonusBlindSpot(payload.bonusAmount) as any) : null
  scheduleAutoSave()
  message.success(`已更新 ${target.employee_name} 年终奖个税为 ${formatMoney(payload.personalTax)}`)
}

// ---- 数据加载 ----
async function fetchSuggestions() {
  try {
    const res = await getAnnualBonusPaymentSuggestions()
    suggestions.value = res.suggestions || []
  } catch {
    suggestions.value = []
  }
}

async function selectSheet(sheetId: string) {
  clearAutoSaveTimer()
  saveState.value = 'idle'
  loading.value = true
  try {
    const detail = await getAnnualBonusSheet(sheetId)
    hydrateRows(detail)
  } catch (err: any) {
    message.error(err?.response?.data?.detail || '加载年终奖明细失败')
  } finally {
    loading.value = false
  }
}

async function loadYearSheets(preferredId?: string) {
  clearAutoSaveTimer()
  saveState.value = 'idle'
  loading.value = true
  try {
    const res = await listAnnualBonusSheets(fiscalYear.value)
    sheets.value = res.items || []
    if (!sheets.value.length) {
      hydrateRows(null)
      return
    }
    const target = (preferredId && sheets.value.find((s) => s.id === preferredId)) || sheets.value[0]
    const detail = await getAnnualBonusSheet(target.id)
    hydrateRows(detail)
  } catch {
    message.error('加载年终奖批次失败')
  } finally {
    loading.value = false
  }
}

function reload() {
  loadYearSheets(activeSheet.value?.id)
  fetchSuggestions()
}

watch(fiscalYear, () => {
  loadYearSheets()
})

onMounted(() => {
  loadYearSheets()
  fetchSuggestions()
})

// ---- 操作动作 ----
function errMsg(error: any, fallback: string) {
  const d = error?.response?.data?.detail
  return typeof d === 'string' ? d : d?.message || fallback
}

async function runAction(fn: () => Promise<void>, fallback: string) {
  busy.value = true
  try {
    await fn()
  } catch (error: any) {
    message.error(errMsg(error, fallback))
  } finally {
    busy.value = false
  }
}

async function afterPosting(updated: AnnualBonusSheet) {
  hydrateRows(updated)
  const idx = sheets.value.findIndex((s) => s.id === updated.id)
  if (idx >= 0) sheets.value[idx] = updated
  await Promise.all([entryStore.fetchEntries(), fetchSuggestions()])
}

function openCreateBatchModal() {
  const nextNo = sheets.value.length + 1
  const defaultMonth = accrualMonthOptions.value.find((m) => !m.disabled)?.value || `${fiscalYear.value}-12`
  createForm.value = {
    title: nextNo === 1 ? `${fiscalYear.value}年度年终奖` : `${fiscalYear.value}年度年终奖（第${nextNo}批）`,
    accrualMonth: defaultMonth,
  }
  showCreateModal.value = true
}

async function confirmCreateBatch() {
  creatingBatch.value = true
  try {
    const created = await createAnnualBonusSheet({
      fiscalYear: fiscalYear.value,
      accrualMonth: createForm.value.accrualMonth,
      title: createForm.value.title.trim() || undefined,
    })
    showCreateModal.value = false
    await loadYearSheets(created.id)
    message.success(`已创建「${created.title}」`)
  } catch (error: any) {
    message.error(errMsg(error, '创建年终奖批次失败'))
  } finally {
    creatingBatch.value = false
  }
}

async function changeAccrualMonth(month: string) {
  if (!activeSheet.value || !isDraft.value || month === activeSheet.value.accrual_month) return
  await runAction(async () => {
    clearAutoSaveTimer()
    const updated = await updateAnnualBonusSheet(activeSheet.value!.id, { accrualMonth: month })
    hydrateRows(updated)
    message.success(`计提归属月份已更新为 ${month}`)
  }, '更新归属月份失败')
}

function handleDeleteDraft() {
  const s = activeSheet.value
  if (!s || !isDraft.value) return
  confirmDelete({
    title: '删除年终奖草稿',
    content: `确定删除草稿批次「${s.title}」吗？尚未生成凭证，删除后不可恢复。`,
    positiveText: '确认删除',
    onConfirm: async () => {
      await runAction(async () => {
        await deleteAnnualBonusSheet(s.id)
        message.success('已删除年终奖草稿')
        await loadYearSheets()
      }, '删除失败')
    },
  })
}

const handleAccrue = () => runAction(async () => {
  if (!activeSheet.value) return
  clearAutoSaveTimer()
  await updateAnnualBonusSheet(activeSheet.value.id, {
    records: rows.value.map((r) => ({
      id: r.id,
      bonus_amount: Number(r.bonus_amount || 0),
      tax_mode: r.tax_mode,
      personal_tax: Number(r.personal_tax || 0),
      tax_overridden: Boolean(r.tax_overridden),
    })),
  })
  const updated = await accrueAnnualBonusSheet(activeSheet.value.id)
  await afterPosting(updated)
  message.success(
    updated.status === 'accrued'
      ? `年终奖计提凭证已生成，成本归属 ${updated.accrual_month}`
      : '年终奖计提凭证已提交审核中心复核',
  )
}, '年终奖计提失败')

function openUnaccrueModal() {
  unaccrueReason.value = '年终奖数据核对有误，撤销重算'
  showUnaccrueModal.value = true
}

async function confirmUnaccrue() {
  if (!activeSheet.value) return
  const reason = unaccrueReason.value.trim()
  if (!reason) {
    message.warning('请填写撤销原因')
    return
  }
  unaccruing.value = true
  try {
    const res = await unaccrueAnnualBonusSheet(
      activeSheet.value.id,
      reason,
      hasActiveDownstream.value,
    )
    showUnaccrueModal.value = false
    await afterPosting(res)
    const revCount = res.reversedVoucherIds?.length ?? (res.reversalVoucherId ? 1 : 0)
    message.success(
      revCount > 0
        ? `已生成 ${revCount} 笔红字冲销凭证，年终奖批次已退回草稿`
        : '已撤回待审凭证，年终奖批次已退回草稿',
    )
  } catch (error: any) {
    message.error(errMsg(error, '撤销确认失败'))
  } finally {
    unaccruing.value = false
  }
}

const handlePay = () => runAction(async () => {
  if (!activeSheet.value) return
  const updated = await payAnnualBonusSheet(activeSheet.value.id, payDate.value)
  await afterPosting(updated)
  message.success(`年终奖发放记账成功（打款日 ${payDate.value}）`)
}, '登记发放失败')

const handlePayTax = () => runAction(async () => {
  if (!activeSheet.value) return
  const updated = await payAnnualBonusTax(activeSheet.value.id, payDate.value)
  await afterPosting(updated)
  message.success(`年终奖个税缴纳记账成功（扣款日 ${payDate.value}）`)
}, '缴纳个税失败')

const handleToggleCombinedTax = (undo: boolean) => runAction(async () => {
  if (!activeSheet.value) return
  const updated = await markAnnualBonusTaxCombined(activeSheet.value.id, { undo })
  await afterPosting(updated)
  message.success(undo ? '已恢复为单独缴纳年终奖个税' : '已标记为随当月工资个税合并缴纳')
}, '操作失败')

async function applySuggestion(item: AnnualBonusPaymentSuggestion) {
  applyingKey.value = `${item.sheetId}-${item.kind}-${item.statement.id}`
  try {
    const res = await applyAnnualBonusPayment({
      sheetId: item.sheetId,
      kind: item.kind,
      statementId: item.statement.id,
    })
    await Promise.all([entryStore.fetchEntries(), fetchSuggestions()])
    if (activeSheet.value?.id === item.sheetId) {
      hydrateRows(res)
    }
    const idx = sheets.value.findIndex((s) => s.id === res.id)
    if (idx >= 0) sheets.value[idx] = res
    message.success(
      res.linked
        ? `${item.title} ${item.label}已按 ${item.statement.date} 流水核销入账`
        : `凭证已生成，但流水自动关联失败：${res.linkError || '请到银行流水页手工核销'}`,
    )
  } catch (error: any) {
    message.error(errMsg(error, '流水核销失败'))
  } finally {
    applyingKey.value = ''
  }
}

function downloadBlob(blob: unknown, filename: string) {
  const url = URL.createObjectURL(blob as Blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  URL.revokeObjectURL(url)
}

async function handleExportSheet() {
  if (!activeSheet.value) return
  exporting.value = true
  try {
    if (isDraft.value) {
      clearAutoSaveTimer()
      const saved = await updateAnnualBonusSheet(activeSheet.value.id, {
        records: rows.value.map((r) => ({
          id: r.id,
          bonus_amount: Number(r.bonus_amount || 0),
          tax_mode: r.tax_mode,
          personal_tax: Number(r.personal_tax || 0),
          tax_overridden: Boolean(r.tax_overridden),
        })),
      })
      hydrateRows(saved)
    }
    downloadBlob(
      await exportAnnualBonusSheet(activeSheet.value.id),
      `年终奖-${activeSheet.value.fiscal_year}-第${activeSheet.value.batch_no}批.csv`,
    )
  } catch (error: any) {
    message.error(errMsg(error, '导出年终奖表失败'))
  } finally {
    exporting.value = false
  }
}

async function handleExportSlip(row: AnnualBonusRecord) {
  if (!activeSheet.value) return
  exportingRecordId.value = row.id
  try {
    downloadBlob(
      await exportAnnualBonusSlip(activeSheet.value.id, row.id),
      `年终奖明细-${activeSheet.value.fiscal_year}-${row.employee_name}.csv`,
    )
  } catch (error: any) {
    message.error(errMsg(error, '导出明细条失败'))
  } finally {
    exportingRecordId.value = ''
  }
}

const viewVoucher = (id: string) => router.push(`/ledger/${id}`)
defineExpose({ reload })
</script>

<template>
  <NSpin :show="loading || busy">
    <div class="bonus-tab">
      <!-- 顶部年度、批次与总览 -->
      <section class="overview-panel">
        <div class="overview-top">
          <div class="overview-meta">
            <span class="control-label">发放年度</span>
            <NSelect v-model:value="fiscalYear" :options="yearOptions" size="small" style="width: 112px" />

            <template v-if="sheets.length > 0">
              <div class="batch-pills">
                <button
                  v-for="item in sheets"
                  :key="item.id"
                  type="button"
                  class="batch-pill"
                  :class="{ 'is-active': activeSheet?.id === item.id }"
                  @click="selectSheet(item.id)"
                >
                  第{{ item.batch_no }}批 · {{ formatMoney(Number(item.totalBonus || 0)) }}
                </button>
              </div>
            </template>

            <NButton size="small" secondary type="primary" @click="openCreateBatchModal">
              <template #icon><i class="ri-add-line" /></template>
              新建{{ fiscalYear }}年终奖批次
            </NButton>

            <span v-if="activeSheet" class="status-pill" :class="statusPill.cls">
              <i :class="statusPill.icon" />{{ statusPill.text }}
            </span>
          </div>

          <NSpace v-if="activeSheet" size="small" align="center">
            <NButton
              v-if="rows.length"
              size="small"
              secondary
              :loading="exporting"
              @click="handleExportSheet"
            >
              <template #icon><i class="ri-download-2-line" /></template>
              导出年终奖表
            </NButton>
            <NButton
              v-if="isDraft"
              size="small"
              quaternary
              type="error"
              @click="handleDeleteDraft"
            >
              删除草稿
            </NButton>
          </NSpace>
        </div>

        <template v-if="activeSheet && rows.length">
          <div class="accrual-month-row">
            <span class="control-label">成本归属月份</span>
            <NSelect
              v-if="isDraft"
              :value="activeSheet.accrual_month"
              :options="accrualMonthOptions"
              size="tiny"
              style="width: 124px"
              @update:value="changeAccrualMonth"
            />
            <strong v-else class="accrual-month-static">{{ activeSheet.accrual_month }}</strong>
            <span class="accrual-month-hint">
              计提凭证将记入 {{ activeSheet.accrual_month }} 月末成本（纳入 {{ fiscalYear }} 年度税前扣除）；实际打款可安排在 12 月或次年初。
            </span>
          </div>

          <div class="overview-body">
            <div class="overview-primary">
              <div class="overview-label">税前年终奖总额（企业成本）</div>
              <div class="overview-hero">{{ formatMoney(totals.totalBonus) }}</div>
              <div class="overview-sub">
                共 {{ totals.positiveCount }} 人有发放 · 不额外增加五险一金
              </div>
            </div>

            <div class="overview-flows">
              <div class="flow-item">
                <div class="flow-label"><span class="flow-dot dot-net" />发给员工（实发到手）</div>
                <div class="flow-value">{{ formatMoney(totals.totalNet) }}</div>
                <div class="flow-sub">独立出账可与月薪分开打款</div>
              </div>
              <div class="flow-item">
                <div class="flow-label"><span class="flow-dot dot-tax" />代扣个税（缴税务局）</div>
                <div class="flow-value">{{ formatMoney(totals.totalTax) }}</div>
                <div class="flow-sub">支持单独计税与并入综合比优</div>
              </div>
            </div>
          </div>

          <div v-if="totals.totalBonus > 0" class="overview-bar" aria-hidden="true">
            <div class="bar-seg bar-net" :style="{ width: `${barSegments.net}%` }" />
            <div class="bar-seg bar-tax" :style="{ width: `${barSegments.tax}%` }" />
          </div>
        </template>
      </section>

      <!-- 无批次空状态 -->
      <div v-if="!activeSheet" class="empty-wrap">
        <SoloEmpty
          :title="`${fiscalYear} 年度暂未创建年终奖发放单`"
          description="支持与月度工资分开发放：自动带出花名册、对比「单独计税 vs 并入综合所得」、预警 6 大跳档盲区，并可独立匹配银行发薪流水。"
        />
        <NSpace>
          <NButton type="primary" @click="openCreateBatchModal">
            <template #icon><i class="ri-gift-line" /></template>
            创建 {{ fiscalYear }} 年终奖发放单
          </NButton>
        </NSpace>
      </div>

      <!-- 有批次但无在职员工 -->
      <div v-else-if="!rows.length" class="empty-wrap">
        <SoloEmpty
          title="当前批次暂无可发放在职员工"
          description="请先在「员工花名册」添加在职员工（并确认入职日期不晚于计提归属月份）。"
        />
        <NSpace>
          <NButton type="primary" @click="emit('add-employee')">
            <template #icon><i class="ri-user-add-line" /></template>立即添加员工
          </NButton>
          <NButton secondary @click="emit('goto-roster')">查看员工花名册</NButton>
        </NSpace>
      </div>

      <template v-else>
        <!-- 三阶段流程 -->
        <section class="workflow-panel">
          <div class="workflow-head">
            <div class="steps-inline">
              <template v-for="(step, idx) in steps" :key="step.title">
                <div class="step-inline" :class="`is-${step.state}`">
                  <span class="step-inline-title">
                    <i v-if="step.state === 'done'" class="ri-checkbox-circle-fill" />
                    <i v-else-if="step.state === 'review'" class="ri-shield-flash-line" />
                    <i v-else-if="step.state === 'current'" class="ri-record-circle-line" />
                    <i v-else class="ri-checkbox-blank-circle-line" />
                    {{ step.title }}
                  </span>
                  <span class="step-inline-desc">{{ step.desc }}</span>
                </div>
                <i v-if="idx < steps.length - 1" class="ri-arrow-right-s-line step-arrow" />
              </template>
            </div>

            <div class="workflow-cta">
              <template v-if="isDraft">
                <span class="cta-note">
                  {{ blindSpotCount > 0 ? `有 ${blindSpotCount} 人处于跳档盲区，建议先点查看` : (viewStore.isBoss ? '核对金额与个税后确认入账' : '核对后计提记账') }}
                </span>
                <NButton type="primary" size="small" :disabled="totals.totalBonus <= 0" @click="handleAccrue">
                  <template #icon><i class="ri-check-double-line" /></template>
                  {{ viewStore.isBoss ? '确认年终奖并计提' : '计提记账（列入归属月成本）' }}
                </NButton>
              </template>
              <template v-else-if="activeSheet.status === 'pending_review'">
                <span class="cta-warn"><i class="ri-shield-flash-line" /> 计提凭证待复核</span>
                <NButton size="small" quaternary type="warning" @click="openUnaccrueModal">
                  <template #icon><i class="ri-arrow-go-back-line" /></template>
                  {{ unaccrueButtonLabel }}
                </NButton>
                <NButton
                  v-if="!viewStore.isBoss && activeSheet.accrual_voucher_id"
                  size="small"
                  secondary
                  @click="viewVoucher(activeSheet.accrual_voucher_id!)"
                >
                  查看计提凭证
                </NButton>
              </template>
              <template v-else-if="isFullySettled">
                <span class="settled-badge">
                  <i class="ri-checkbox-circle-fill" />
                  本批年终奖发放与个税已全部完结
                </span>
                <NDropdown
                  v-if="!viewStore.isBoss && voucherDropdownOptions.length"
                  :options="voucherDropdownOptions"
                  @select="(key) => viewVoucher(String(key))"
                >
                  <NButton size="small" secondary>查看凭证 <i class="ri-arrow-down-s-line" /></NButton>
                </NDropdown>
                <NButton size="small" quaternary type="warning" @click="openUnaccrueModal">
                  <template #icon><i class="ri-arrow-go-back-line" /></template>
                  {{ unaccrueButtonLabel }}
                </NButton>
              </template>
            </div>
          </div>

          <!-- 待办操作栏：独立发放 + 个税处理 -->
          <div v-if="!isDraft && activeSheet.status !== 'pending_review' && !isFullySettled" class="workflow-todos">
            <div class="todos-toolbar">
              <div class="todos-toolbar-left">
                <span class="pay-date-wrap">
                  <span class="control-label">实际打款/扣税日</span>
                  <NDatePicker
                    v-model:formatted-value="payDate"
                    value-format="yyyy-MM-dd"
                    type="date"
                    fast-month-select
                    :clearable="false"
                    size="small"
                    class="pay-date-picker"
                  />
                </span>
                <GuideTrigger guide="iit" label="年终奖个税怎么申报？" />
              </div>
              <NSpace size="small" align="center">
                <NButton size="small" quaternary type="warning" @click="openUnaccrueModal">
                  <template #icon><i class="ri-arrow-go-back-line" /></template>
                  {{ unaccrueButtonLabel }}
                </NButton>
                <NButton
                  v-if="!viewStore.isBoss && activeSheet.accrual_voucher_id"
                  size="small"
                  secondary
                  @click="viewVoucher(activeSheet.accrual_voucher_id!)"
                >
                  查看计提凭证
                </NButton>
              </NSpace>
            </div>

            <div class="todo-grid">
              <div class="todo-item">
                <div class="todo-info">
                  <span class="todo-name">年终奖实发</span>
                  <span class="todo-amount">{{ formatMoney(totals.totalNet) }}</span>
                </div>
                <NButton
                  v-if="activeSheet.paymentStatus === 'unpaid'"
                  size="tiny"
                  type="primary"
                  @click="handlePay"
                >
                  登记发放记账
                </NButton>
                <NButton
                  v-else-if="activeSheet.paymentStatus === 'pending_review'"
                  size="tiny"
                  secondary
                  disabled
                >
                  发放凭证待复核
                </NButton>
                <NButton
                  v-else-if="activeSheet.payment_voucher_id"
                  size="tiny"
                  secondary
                  @click="viewVoucher(activeSheet.payment_voucher_id!)"
                >
                  查看发放凭证
                </NButton>
                <span v-else class="todo-done-text">无需发放</span>
              </div>

              <div class="todo-item">
                <div class="todo-info">
                  <span class="todo-name">年终奖个税</span>
                  <span class="todo-amount">{{ formatMoney(totals.totalTax) }}</span>
                </div>
                <NSpace v-if="activeSheet.taxPaymentStatus === 'unpaid'" size="small">
                  <NButton size="tiny" type="primary" secondary @click="handlePayTax">
                    单独缴税记账
                  </NButton>
                  <NButton size="tiny" quaternary @click="handleToggleCombinedTax(false)">
                    已随月薪合并缴税
                  </NButton>
                </NSpace>
                <NSpace v-else-if="activeSheet.taxPaymentStatus === 'settled_combined'" size="small" align="center">
                  <span class="todo-done-text">已随月薪合并缴税</span>
                  <NButton size="tiny" quaternary @click="handleToggleCombinedTax(true)">
                    撤销
                  </NButton>
                </NSpace>
                <NButton
                  v-else-if="activeSheet.taxPaymentStatus === 'pending_review'"
                  size="tiny"
                  secondary
                  disabled
                >
                  个税凭证待复核
                </NButton>
                <NButton
                  v-else-if="activeSheet.tax_paid_voucher_id"
                  size="tiny"
                  secondary
                  @click="viewVoucher(activeSheet.tax_paid_voucher_id!)"
                >
                  查看个税凭证
                </NButton>
                <span v-else class="todo-done-text">无需缴纳</span>
              </div>
            </div>
          </div>
        </section>

        <!-- 银行流水智能认领 -->
        <div v-if="suggestions.length" class="suggest-bar">
          <span class="suggest-title">
            <i class="ri-bank-line" /> 银行流水发现 {{ suggestions.length }} 笔可核销的年终奖发放/缴税流水
          </span>
          <NButton size="tiny" quaternary type="primary" @click="showSuggestions = !showSuggestions">
            {{ showSuggestions ? '收起' : '展开处理' }}
          </NButton>
        </div>
        <div v-if="suggestions.length && showSuggestions" class="suggest-list">
          <div
            v-for="item in suggestions"
            :key="`${item.sheetId}-${item.kind}-${item.statement.id}`"
            class="suggest-row"
          >
            <span class="suggest-main">{{ item.title }} · {{ item.label }} <b>¥{{ item.amount }}</b></span>
            <NTag size="tiny" :type="item.confidence === 'high' ? 'success' : 'warning'" :bordered="false">
              {{ item.confidence === 'high' ? '高置信' : '请确认' }}
            </NTag>
            <span class="suggest-desc" :title="item.reason">{{ item.statement.date }} · {{ item.statement.description }}</span>
            <NButton
              size="small"
              type="primary"
              :loading="applyingKey === `${item.sheetId}-${item.kind}-${item.statement.id}`"
              @click="applySuggestion(item)"
            >
              确认{{ item.kind === 'pay' ? '发放' : '缴税' }}并核销
            </NButton>
          </div>
        </div>

        <!-- 编辑提示 -->
        <p v-if="isDraft" class="auto-save-hint">
          <i class="ri-magic-line" /> 填写税前年终奖后自动试算个税（默认单独计税），点击「个税」数字或「比优/微调」可对比并入综合所得并手工调整
          <span v-if="saveState === 'saving'" class="save-state">保存中…</span>
          <span v-else-if="saveState === 'saved'" class="save-state saved">已自动保存</span>
        </p>

        <!-- 明细表 -->
        <div class="table-container">
          <table class="bonus-table">
            <thead>
              <tr>
                <th style="min-width: 120px">姓名 / 部门</th>
                <th class="col-amount" style="min-width: 140px">税前年终奖</th>
                <th style="min-width: 132px">计税方式</th>
                <th class="col-amount" style="min-width: 112px">代扣个税</th>
                <th class="col-amount" style="min-width: 112px">实发到手</th>
                <th style="min-width: 124px; text-align: center">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in rows" :key="row.id">
                <td class="emp-cell">
                  <span class="emp-name">{{ row.employee_name }}</span>
                  <NTag v-if="row.department" size="tiny" :bordered="false">{{ row.department }}</NTag>
                  <NTag v-if="Number(row.rdProjectCount || 0) > 0" size="tiny" type="info" :bordered="false">
                    研发 {{ (Number(row.rdAllocationRate || 0) * 100).toFixed(0) }}%
                  </NTag>
                </td>
                <td class="col-amount">
                  <NInputNumber
                    v-if="isDraft"
                    v-model:value="(row.bonus_amount as number)"
                    :min="0"
                    :precision="2"
                    :show-button="false"
                    size="small"
                    class="amount-input"
                    @update:value="recalcRow(row, true)"
                  />
                  <span v-else class="num-cell">{{ formatMoney(Number(row.bonus_amount || 0)) }}</span>
                  <div
                    v-if="!row.ownerIitExempt && row.tax_mode === 'separate' && detectBonusBlindSpot(Number(row.bonus_amount || 0))"
                    class="blind-spot-inline"
                  >
                    <span>处于盲区</span>
                    <button
                      v-if="isDraft"
                      type="button"
                      class="blind-fix-btn"
                      @click="fixRowBlindSpot(row)"
                    >
                      调为 {{ formatMoney(detectBonusBlindSpot(Number(row.bonus_amount || 0))!.safeTarget) }}
                    </button>
                  </div>
                </td>
                <td>
                  <button
                    type="button"
                    class="mode-pill"
                    :class="[row.tax_mode === 'separate' ? 'mode-sep' : 'mode-comb', { 'is-locked': !isDraft }]"
                    :title="isDraft ? '点击切换：单独计税 / 并入当年综合所得' : ''"
                    @click="toggleTaxMode(row)"
                  >
                    {{ row.tax_mode === 'separate' ? '单独计税' : '并入综合' }}
                  </button>
                </td>
                <td class="col-amount">
                  <button
                    type="button"
                    class="tax-trigger num-cell"
                    @click="openTaxModal(row)"
                  >
                    {{ formatMoney(Number(row.personal_tax || 0)) }}
                  </button>
                  <div v-if="row.ownerIitExempt" class="cell-sub" :title="row.ownerIitNotice">业主免代扣</div>
                  <div v-else-if="row.tax_overridden" class="cell-sub">手工调整</div>
                </td>
                <td class="col-amount net-salary num-cell">
                  {{ formatMoney(Number(row.net_amount || 0)) }}
                </td>
                <td class="action-cell">
                  <NSpace justify="center" align="center" :size="4" :wrap="false">
                    <NButton size="tiny" quaternary type="primary" @click="openTaxModal(row)">
                      {{ isDraft ? '比优/微调' : '算税明细' }}
                    </NButton>
                    <NButton
                      size="tiny"
                      quaternary
                      :loading="exportingRecordId === row.id"
                      title="导出个人年终奖明细条"
                      @click="handleExportSlip(row)"
                    >
                      <template #icon><i class="ri-file-download-line" /></template>
                    </NButton>
                  </NSpace>
                </td>
              </tr>
            </tbody>
            <tfoot>
              <tr class="totals-row">
                <td>合计 · {{ totals.positiveCount }}/{{ totals.count }} 人</td>
                <td class="col-amount num-cell">{{ formatMoney(totals.totalBonus) }}</td>
                <td />
                <td class="col-amount num-cell">{{ formatMoney(totals.totalTax) }}</td>
                <td class="col-amount net-salary num-cell">{{ formatMoney(totals.totalNet) }}</td>
                <td />
              </tr>
            </tfoot>
          </table>

          <p class="rd-reuse-hint">
            <i class="ri-flask-line" />
            <template v-if="hasRdRecords">
              已检测到归属月（{{ activeSheet.accrual_month }}）存在研发项目工时分摊配置：计提时将自动按同比例拆入「研发支出-人员人工」，其余计入「管理费用」。
            </template>
            <template v-else>
              若员工在归属月（{{ activeSheet.accrual_month }}）配置了研发项目工时，计提时将自动沿用该比例拆分研发支出；未配置则计入「管理人员职工薪酬」。
            </template>
          </p>
        </div>
      </template>

      <!-- 新建批次弹窗 -->
      <NModal
        v-model:show="showCreateModal"
        preset="card"
        :title="`新建 ${fiscalYear} 年度年终奖批次`"
        style="width: min(440px, 92vw); border-radius: var(--solo-radius-lg)"
      >
        <div class="modal-form">
          <div class="modal-field">
            <label class="modal-label">批次名称</label>
            <NInput v-model:value="createForm.title" maxlength="128" placeholder="例如：2026年度年终奖" />
          </div>
          <div class="modal-field">
            <label class="modal-label">成本计提归属月份</label>
            <NSelect v-model:value="createForm.accrualMonth" :options="accrualMonthOptions" />
            <span class="modal-sub">计提凭证日期落在该月月末，实际发钱日可另外选择 12 月或次年初。</span>
          </div>
        </div>
        <template #footer>
          <NSpace justify="end">
            <NButton :disabled="creatingBatch" @click="showCreateModal = false">取消</NButton>
            <NButton type="primary" :loading="creatingBatch" @click="confirmCreateBatch">创建批次</NButton>
          </NSpace>
        </template>
      </NModal>

      <!-- 撤销确认 / 红字冲销弹窗 -->
      <NModal
        v-model:show="showUnaccrueModal"
        preset="card"
        :title="activeSheet?.status === 'pending_review' ? '撤回待复核年终奖' : (hasActiveDownstream ? '连带冲销年终奖及付款凭证' : '冲销年终奖计提并退回草稿')"
        style="width: min(480px, 92vw); border-radius: var(--solo-radius-lg)"
      >
        <p class="unaccrue-desc">
          <template v-if="activeSheet?.status === 'pending_review'">
            计提凭证尚未复核过账，撤回后将删除待审凭证，当前批次将退回草稿状态。
          </template>
          <template v-else>
            已确认的年终奖不能原地修改。系统将按会计规范生成红字冲销凭证抵消原入账记录，并退回草稿供重新核对。
          </template>
        </p>
        <div v-if="hasActiveDownstream" class="unaccrue-cascade-warn">
          <i class="ri-alert-line" />
          <div>
            本批已登记 <b>{{ activeDownstreamLabels.join('、') }}</b>，确认后将<b>一并红字冲销并解除银行流水对账</b>；若归属月份已关账，请先在结账页反结账。
          </div>
        </div>
        <div class="modal-field" style="margin-top: 12px">
          <label class="modal-label">撤销原因（留存审计记录）</label>
          <NInput v-model:value="unaccrueReason" maxlength="200" placeholder="例如：奖金金额调整" />
        </div>
        <template #footer>
          <NSpace justify="end">
            <NButton :disabled="unaccruing" @click="showUnaccrueModal = false">取消</NButton>
            <NButton type="warning" :loading="unaccruing" @click="confirmUnaccrue">
              {{ activeSheet?.status === 'pending_review' ? '确认撤回' : '确认冲销并退回草稿' }}
            </NButton>
          </NSpace>
        </template>
      </NModal>

      <!-- 双口径比优与手工微调弹窗 -->
      <AnnualBonusTaxModal
        v-if="activeSheet"
        v-model:show="showTaxModal"
        :target="taxTarget"
        :sheet-id="activeSheet.id"
        :fiscal-year="fiscalYear"
        :accrual-month="activeSheet.accrual_month"
        :readonly="!isDraft"
        @apply="onTaxApplied"
      />
    </div>
  </NSpin>
</template>

<style scoped>
.bonus-tab { display: flex; flex-direction: column; gap: 12px; }

.overview-panel {
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius-lg);
  padding: 14px 18px;
}
.overview-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.overview-meta {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.control-label {
  font-size: 13px;
  font-weight: 500;
  color: var(--solo-text-secondary);
  white-space: nowrap;
}
.batch-pills {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.batch-pill {
  padding: 4px 10px;
  border-radius: var(--solo-radius-pill);
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-card);
  color: var(--solo-text-secondary);
  font-size: 12px;
  cursor: pointer;
  font-variant-numeric: tabular-nums;
}
.batch-pill.is-active {
  border-color: var(--solo-primary);
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
  font-weight: 600;
}
.status-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 10px;
  border-radius: var(--solo-radius-pill);
  font-size: 12px;
  font-weight: 600;
}
.pill-draft { background: var(--solo-bg-soft); color: var(--solo-text-secondary); }
.pill-pending { background: var(--solo-warning-bg); color: var(--solo-warning); }
.pill-accrued { background: var(--solo-bg-blue-soft); color: var(--solo-primary); }
.pill-paid { background: var(--solo-income-bg); color: var(--solo-income); }

.accrual-month-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px dashed var(--solo-border-light);
}
.accrual-month-static {
  font-size: 13px;
  color: var(--solo-text-primary);
}
.accrual-month-hint {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.overview-body {
  display: grid;
  grid-template-columns: minmax(220px, 1.1fr) minmax(300px, 1.4fr);
  gap: 16px;
  align-items: center;
  margin-top: 14px;
}
.overview-label {
  font-size: 12px;
  color: var(--solo-text-muted);
}
.overview-hero {
  font-size: 26px;
  font-weight: 700;
  color: var(--solo-primary);
  font-variant-numeric: tabular-nums;
  line-height: 1.2;
  margin-top: 2px;
}
.overview-sub {
  font-size: 12px;
  color: var(--solo-text-secondary);
  margin-top: 4px;
}
.overview-flows {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}
.flow-item {
  padding: 10px 12px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-soft);
}
.flow-label {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--solo-text-secondary);
}
.flow-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
}
.dot-net { background: var(--solo-income); }
.dot-tax { background: var(--solo-warning); }
.flow-value {
  font-size: 17px;
  font-weight: 700;
  color: var(--solo-text-primary);
  font-variant-numeric: tabular-nums;
  margin-top: 3px;
}
.flow-sub {
  font-size: 11.5px;
  color: var(--solo-text-muted);
  margin-top: 2px;
}
.overview-bar {
  display: flex;
  height: 6px;
  border-radius: var(--solo-radius-pill);
  overflow: hidden;
  background: var(--solo-bg-soft);
  margin-top: 12px;
}
.bar-seg { height: 100%; }
.bar-net { background: var(--solo-income); }
.bar-tax { background: var(--solo-warning); }

.workflow-panel {
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius-lg);
  padding: 12px 16px;
}
.workflow-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  flex-wrap: wrap;
}
.steps-inline {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.step-inline {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 6px 10px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-soft);
}
.step-inline.is-done { background: var(--solo-income-bg); color: var(--solo-income); }
.step-inline.is-current { background: var(--solo-bg-blue-soft); color: var(--solo-primary); }
.step-inline.is-review { background: var(--solo-warning-bg); color: var(--solo-warning); }
.step-inline-title {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12.5px;
  font-weight: 600;
}
.step-inline-desc {
  font-size: 11.5px;
  opacity: 0.85;
}
.step-arrow { color: var(--solo-text-muted); }

.workflow-cta {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.cta-note { font-size: 12px; color: var(--solo-text-secondary); }
.cta-warn { font-size: 12px; color: var(--solo-warning); font-weight: 600; }
.settled-badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--solo-income);
}

.workflow-todos {
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px dashed var(--solo-border-light);
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.todos-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}
.todos-toolbar-left {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.pay-date-wrap {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}
.pay-date-picker { width: 136px; }
.todo-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
.todo-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-soft);
}
.todo-info { display: flex; flex-direction: column; gap: 2px; }
.todo-name { font-size: 12px; color: var(--solo-text-secondary); }
.todo-amount {
  font-size: 15px;
  font-weight: 700;
  color: var(--solo-text-primary);
  font-variant-numeric: tabular-nums;
}
.todo-done-text { font-size: 12px; font-weight: 600; color: var(--solo-income); }

.suggest-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 14px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
  font-size: 12.5px;
}
.suggest-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 14px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border-light);
}
.suggest-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  font-size: 12.5px;
}
.suggest-desc {
  flex: 1;
  min-width: 180px;
  color: var(--solo-text-secondary);
}

.auto-save-hint {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin: 0;
  font-size: 12px;
  color: var(--solo-text-muted);
}
.save-state { font-weight: 600; color: var(--solo-primary); }
.save-state.saved { color: var(--solo-income); }

.table-container {
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius-lg);
  overflow-x: auto;
}
.bonus-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
.bonus-table th,
.bonus-table td {
  padding: 10px 12px;
  border-bottom: 1px solid var(--solo-border-light);
  text-align: left;
  vertical-align: middle;
}
.bonus-table th {
  font-size: 12px;
  font-weight: 600;
  color: var(--solo-text-secondary);
  background: var(--solo-bg-soft);
}
.bonus-table th.col-amount,
.bonus-table td.col-amount {
  text-align: right;
}
.emp-cell {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.emp-name { font-weight: 600; color: var(--solo-text-primary); }
.amount-input { width: 130px; }
.amount-input :deep(.n-input__input-el) {
  text-align: right !important;
  font-variant-numeric: tabular-nums;
}
.num-cell { font-variant-numeric: tabular-nums; }
.blind-spot-inline {
  margin-top: 4px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  color: var(--solo-warning);
}
.blind-fix-btn {
  border: 0;
  padding: 1px 6px;
  border-radius: var(--solo-radius-sm);
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
}
.mode-pill {
  padding: 3px 9px;
  border-radius: var(--solo-radius-pill);
  border: 1px solid transparent;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}
.mode-pill.mode-sep {
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
}
.mode-pill.mode-comb {
  background: var(--solo-income-bg);
  color: var(--solo-income);
}
.mode-pill.is-locked { cursor: default; }
.tax-trigger {
  border: 0;
  background: transparent;
  padding: 2px 6px;
  border-radius: var(--solo-radius-sm);
  color: var(--solo-primary);
  font-weight: 600;
  cursor: pointer;
}
.tax-trigger:hover { background: var(--solo-bg-blue-soft); }
.cell-sub {
  font-size: 11px;
  color: var(--solo-warning);
}
.net-salary {
  font-weight: 700;
  color: var(--solo-income);
}
.totals-row td {
  background: var(--solo-bg-soft);
  font-weight: 700;
  border-bottom: none;
}
.rd-reuse-hint {
  margin: 0;
  padding: 10px 14px;
  font-size: 12px;
  color: var(--solo-text-muted);
  border-top: 1px solid var(--solo-border-light);
  display: flex;
  align-items: center;
  gap: 6px;
}

.empty-wrap {
  padding: 40px 20px;
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius-lg);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 14px;
}

.modal-form { display: flex; flex-direction: column; gap: 14px; }
.modal-field { display: flex; flex-direction: column; gap: 6px; }
.modal-label { font-size: 12.5px; font-weight: 600; color: var(--solo-text-primary); }
.modal-sub { font-size: 12px; color: var(--solo-text-muted); }
.unaccrue-desc {
  margin: 0;
  font-size: 13px;
  color: var(--solo-text-secondary);
  line-height: 1.5;
}
.unaccrue-cascade-warn {
  margin-top: 10px;
  padding: 10px 12px;
  border-radius: var(--solo-radius);
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
  font-size: 12.5px;
  display: flex;
  gap: 8px;
}

@media (max-width: 768px) {
  .overview-body,
  .overview-flows,
  .todo-grid {
    grid-template-columns: 1fr;
  }
}
</style>
