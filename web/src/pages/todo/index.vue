<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { usePageRefresh } from '@/composables/usePageRefresh'
import { ref, computed, onMounted, watch } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { NButton, NSpin, useMessage, NCheckbox, NPopconfirm, NDropdown, NInput, NTooltip, NModal } from 'naive-ui'
import { getTodos, updateTodoState, requestTodoAiAdvice, linkInvoiceToExpense, type SilentResolvedItem } from '@/api/todo'
import { updateEntry } from '@/api/record'
import { markDeadlineFiled } from '@/api/tax-filing'
import { useBackfillConfirm, isBackfillCancelled, readBackfillContext } from '@/composables/backfillConfirm'
import { reportErrorToast } from '@/utils/errorPresenter'
import { accountingErrorText } from '@/utils/errors'
import { formatMoney } from '@/utils/format'
import {
  buildTodoDisplayRows,
  closingTodoRoute,
  extractFilingDeadlineInfo,
  extractTaxName,
  formatTodoCardDesc,
  formatTodoCardTitle,
  formatInvoiceIdentity,
  getActionLabel,
  getActionRoute,
  isFixedAssetTodo,
  isIntangibleAssetTodo,
  showCardCheckbox,
  summarizeTodoCounts,
  todoCardBadge,
  type TaxPeriodBundle,
} from '@/utils/todoAction'
import { syncTodoBadgeIfActive } from '@/stores/todoBadge'
import type { TodoItem } from '@/api/types'
import { SoloEmpty } from '@/components/ui'
import GuideTrigger from '@/components/business/GuideTrigger.vue'

const router = useRouter()
const route = useRoute()
const message = useMessage()
const backfillConfirm = useBackfillConfirm()

function showActionError(err: unknown, fallback: string) {
  if (readBackfillContext(err)) {
    message.error(accountingErrorText(err, fallback))
    return
  }
  reportErrorToast(message, err, fallback)
}

const todos = ref<TodoItem[]>([])
const autoResolved = ref<SilentResolvedItem[]>([])
const showSilentModal = ref(false)
const requestingAi = ref(false)
const loading = ref(true)
const updating = ref<Set<string>>(new Set())
// statusFilter = 'pending' (待处理) | 'done' (已办结)
const statusFilter = ref<'pending' | 'done'>('pending')
// 关键字搜索
const searchKeyword = ref('')
// tab = 事项分类（'all' + CATEGORY_ORDER 里的 key），选中态同步 URL ?tab=
const filterTab = ref('all')
// 是否进入批量管理模式
const isBatchMode = ref(false)
const dismissingBatch = ref(false)
const updatingBatch = ref(false)

// 事项分类：分组展示顺序 + 元数据（Remix Icon）
const CATEGORY_ORDER = ['setup', 'filing', 'match', 'receipt', 'reimburse', 'billing', 'risk', 'intangible', 'other']

const categoryMeta: Record<string, { label: string; icon: string }> = {
  setup: { label: '建账配置', icon: 'ri-settings-3-line' },
  filing: { label: '待申报', icon: 'ri-calendar-check-line' },
  match: { label: '待配流水', icon: 'ri-arrow-left-right-line' },
  receipt: { label: '待补票据', icon: 'ri-file-receipt-line' },
  reimburse: { label: '待报销/付款', icon: 'ri-hand-coin-line' },
  billing: { label: '待开票', icon: 'ri-bill-line' },
  risk: { label: '风险复核', icon: 'ri-error-warning-line' },
  intangible: { label: '无形资产', icon: 'ri-copyright-line' },
  other: { label: '其他待办', icon: 'ri-task-line' },
}

// 旧后端未下发 category 字段时按 ruleId 兜底，保证分组不退化
const ruleIdCategory: Record<string, string> = {
  opening_balance_required: 'setup',
  tax_registration_unsynced: 'setup',
  filing_deadline: 'filing',
  unmatched_statement: 'match',
  missing_document: 'receipt',
  invoice_unpaid: 'reimburse',
  owner_transfer_nature: 'reimburse',
  income_invoice: 'billing',
  entertainment_limit: 'risk',
  ad_limit: 'risk',
  fixed_asset_depreciation: 'risk',
  intangible_asset_amortization: 'intangible',
}

function todoCategory(todo: TodoItem): string {
  return todo.category || ruleIdCategory[String(todo.meta?.ruleId || '')] || 'other'
}

// 跨 tab 紧急可见性与全局看板统计（与侧栏角标共用同一份 summarizeTodoCounts 口径）
const todoCounts = computed(() => summarizeTodoCounts(todos.value))
const pendingCount = computed(() => todoCounts.value.pendingCount)
const doneCount = computed(() => todoCounts.value.doneCount)

// 事项 tab：全部打头 + 紧急快筛（有高优项时展示）+ 有内容的分类（零计数隐藏）
const categoryTabs = computed(() => {
  const counts = new Map<string, number>()
  let urgentCount = 0
  for (const todo of todos.value) {
    if (todo.dismissed) continue
    const matchesStatus = statusFilter.value === 'pending' ? !todo.done : todo.done
    if (!matchesStatus) continue
    if (statusFilter.value === 'pending' && todo.priority === 'high') {
      urgentCount += 1
    }
    const cat = todoCategory(todo)
    counts.set(cat, (counts.get(cat) || 0) + 1)
  }
  const tabs: Array<{ key: string; label: string; count: number; urgent?: boolean }> = [
    { key: 'all', label: '全部', count: [...counts.values()].reduce((sum, n) => sum + n, 0) },
  ]
  if (statusFilter.value === 'pending' && urgentCount > 0) {
    tabs.push({ key: 'urgent', label: '紧急与必办', count: urgentCount, urgent: true })
  }
  for (const cat of CATEGORY_ORDER) {
    const count = counts.get(cat) || 0
    if (count > 0) tabs.push({ key: cat, label: categoryMeta[cat]?.label || '其他待办', count })
  }
  return tabs
})

const filteredTodos = computed(() => {
  let list = todos.value.filter((t) => !t.dismissed)
  // 1. 状态筛选
  if (statusFilter.value === 'pending') {
    list = list.filter((t) => !t.done)
  } else {
    list = list.filter((t) => t.done)
  }
  // 2. 分类筛选
  if (filterTab.value === 'urgent') {
    list = list.filter((t) => t.priority === 'high')
  } else if (filterTab.value !== 'all') {
    list = list.filter((t) => todoCategory(t) === filterTab.value)
  }
  // 3. 关键字搜索
  const kw = searchKeyword.value.trim().toLowerCase()
  if (kw) {
    list = list.filter(
      (t) =>
        t.title.toLowerCase().includes(kw)
        || (t.desc || t.description || '').toLowerCase().includes(kw),
    )
  }
  return list
})

// 当前分类被处理完（tab 消失）时回落到全部，避免停在空页
watch(categoryTabs, (tabs) => {
  if (filterTab.value !== 'all' && !tabs.some((tab) => tab.key === filterTab.value)) {
    filterTab.value = 'all'
  }
})

// tab 选中态写回 URL，刷新/回跳不丢
watch(filterTab, (tab) => {
  router.replace({ query: { ...route.query, tab: tab === 'all' ? undefined : tab } })
})

const priorityRank: Record<string, number> = { high: 0, medium: 1, low: 2 }

// 按事项分组；组间按固定顺序、组内按紧急程度再金额降序
const groupedTodos = computed(() => {
  const groups = new Map<string, TodoItem[]>()
  for (const todo of filteredTodos.value) {
    const cat = todoCategory(todo)
    if (!groups.has(cat)) groups.set(cat, [])
    groups.get(cat)!.push(todo)
  }
  return [...groups.entries()]
    .sort((a, b) => CATEGORY_ORDER.indexOf(a[0]) - CATEGORY_ORDER.indexOf(b[0]))
    .map(([category, items]) => ({
      category,
      label: categoryMeta[category]?.label || '其他待办',
      icon: categoryMeta[category]?.icon || 'ri-task-line',
      items: [...items].sort(
        (a, b) =>
          (priorityRank[a.priority] ?? 3) - (priorityRank[b.priority] ?? 3)
          || (Number(b.amount) || 0) - (Number(a.amount) || 0),
      ),
    }))
})

const collapsedCats = ref<Set<string>>(new Set())

function toggleGroup(category: string) {
  const next = new Set(collapsedCats.value)
  if (next.has(category)) next.delete(category)
  else next.add(category)
  collapsedCats.value = next
}

function isIitWithholdingTodo(todo: TodoItem): boolean {
  return todo.meta?.taxKind === 'iit_withholding' || String(todo.title || '').includes('个税扣缴')
}

function openSalaryForTodo(todo: TodoItem) {
  const raw = String(todo.meta?.period || todo.title || '')
  const match = raw.match(/\d{4}-\d{2}/)
  router.push({ path: '/mine/salary', query: match ? { month: match[0] } : {} })
}

const SKIP_LLM_CATEGORIES = new Set(['filing', 'setup', 'intangible'])
const SKIP_LLM_RULE_IDS = new Set([
  'filing_deadline',
  'personal_proxy_withholding',
  'tax_registration_unsynced',
  'opening_balance_required',
  'fixed_asset_depreciation',
  'intangible_review',
  'intangible_expiry',
  'intangible_asset_amortization',
])

function needsLlmAdvice(t: TodoItem): boolean {
  if (t.done || t.dismissed) return false
  if (SKIP_LLM_CATEGORIES.has(t.category || '')) return false
  if (SKIP_LLM_RULE_IDS.has(String(t.meta?.ruleId || ''))) return false
  return t.meta?.aiSuggestion?.source !== 'llm'
}

async function load(autoAi = true) {
  loading.value = true
  try {
    const resp = await getTodos()
    todos.value = resp.todos ?? []
    autoResolved.value = resp.autoResolved ?? []
    syncTodoBadgeIfActive(todos.value)

    // 针对尚未得到 LLM 深度建议且需语义判断的条目，后台静默拉取一次
    if (autoAi && todos.value.some(needsLlmAdvice)) {
      triggerAiAdvice()
    }
  } catch {
    message.error('加载待办失败')
  } finally {
    loading.value = false
  }
}

async function triggerAiAdvice() {
  if (requestingAi.value) return
  requestingAi.value = true
  try {
    const resp = await requestTodoAiAdvice()
    if (resp.todos && resp.todos.length > 0) {
      todos.value = resp.todos
      syncTodoBadgeIfActive(todos.value)
    }
  } catch {
    // 静默降级，继续展示确定性规则建议
  } finally {
    requestingAi.value = false
  }
}

async function handleLinkInvoice(todo: TodoItem) {
  const invEntryId = String(todo.meta?.entryId || todo.entryId || '')
  const expEntryId = String(todo.meta?.candidateExpenseId || '')
  if (!invEntryId || !expEntryId || actingKeys.value.has(todo.key)) return
  actingKeys.value.add(todo.key)
  try {
    await linkInvoiceToExpense(invEntryId, expEntryId)
    message.success('已成功关联发票并完成核销，重复发票挂账已自动消除')
    await load(false)
  } catch (err) {
    showActionError(err, '关联核销失败，请重试')
  } finally {
    actingKeys.value.delete(todo.key)
  }
}

async function handleSetPayer(todo: TodoItem, payer: 'boss_personal' | 'employee_personal', label: string) {
  const entryId = String(todo.meta?.entryId || todo.entryId || '')
  if (!entryId || actingKeys.value.has(todo.key)) return
  actingKeys.value.add(todo.key)
  try {
    await backfillConfirm.withBackfill((allowBackfill, backfillReason) =>
      updateEntry(entryId, {
        payer,
        paymentStatus: 'paid',
        billingStatus: 'reconciled',
        autoReverseRepost: true,
        ...(allowBackfill ? { allowBackfill: true, backfillReason } : {}),
      }),
    )
    message.success(`已记为${label}并核销，待办已自动完成`)
    await load(false)
  } catch (err) {
    if (isBackfillCancelled(err)) return
    reportErrorToast(message, err, '操作失败，请重试')
  } finally {
    actingKeys.value.delete(todo.key)
  }
}

async function handleSetUnpaid(todo: TodoItem) {
  const entryId = String(todo.meta?.entryId || todo.entryId || '')
  if (!entryId || actingKeys.value.has(todo.key)) return
  actingKeys.value.add(todo.key)
  try {
    await backfillConfirm.withBackfill((allowBackfill, backfillReason) =>
      updateEntry(entryId, {
        paymentStatus: 'unpaid',
        billingStatus: 'reconciled',
        autoReverseRepost: true,
        ...(allowBackfill ? { allowBackfill: true, backfillReason } : {}),
      }),
    )
    message.success('已记为暂未付款挂账，待办已自动完成')
    await load(false)
  } catch (err) {
    if (isBackfillCancelled(err)) return
    reportErrorToast(message, err, '操作失败，请重试')
  } finally {
    actingKeys.value.delete(todo.key)
  }
}

async function toggleDone(todo: TodoItem) {
  updating.value.add(todo.key)
  try {
    await updateTodoState(todo.key, { done: !todo.done })
    message.success(todo.done ? '已标为未完成' : '已标为已完成')
    await load()
  } catch (err) {
    showActionError(err, '更新失败')
  } finally {
    updating.value.delete(todo.key)
  }
}

async function dismissTodo(todo: TodoItem) {
  updating.value.add(todo.key)
  try {
    await updateTodoState(todo.key, { dismissed: true })
    message.success('已忽略该待办')
    await load()
  } catch (err) {
    showActionError(err, '操作失败')
  } finally {
    updating.value.delete(todo.key)
  }
}

const selectedKeys = ref(new Set<string>())
const actingKeys = ref(new Set<string>())
const billingBatch = ref(false)

const selectedTodos = computed(() => todos.value.filter((t) => selectedKeys.value.has(t.key)))

// 批量开票确认仅对纯开票选择开放：混选其它类型只给「忽略所选」，
// 避免"批量已开票"默默跳过不适用的条目造成假成功
const allSelectedAreBilling = computed(() =>
  selectedTodos.value.length > 0
  && selectedTodos.value.every((t) => t.meta?.ruleId === 'income_invoice' && (t.meta?.entryId || t.entryId)),
)

// 注意：@click 内联调用会丢弃返回值，handler 必须是直接执行的 async 函数，
// 不能写成"返回 async 函数"的工厂（否则点击无任何反应）
async function setBillingStatus(todo: TodoItem, label: string, billingStatus: string) {
  const entryId = String(todo.meta?.entryId || todo.entryId || '')
  if (!entryId || actingKeys.value.has(todo.key)) return
  actingKeys.value.add(todo.key)
  try {
    await updateEntry(entryId, { invoiceTrackingStatus: billingStatus })
    if (billingStatus === 'no_invoice') {
      message.success('已标记未开票收入（小规模季度 ≤ 30 万全额免税），待办已完成')
    } else {
      message.success(`已标记${label}，待办已自动完成`)
    }
    await load()
  } catch (err) {
    showActionError(err, '操作失败，请重试')
  } finally {
    actingKeys.value.delete(todo.key)
  }
}

async function markFiled(todo: TodoItem, zeroFiling = false) {
  const deadlineId = String(todo.meta?.deadlineId || '')
  if (!deadlineId || actingKeys.value.has(todo.key)) return
  actingKeys.value.add(todo.key)
  try {
    await markDeadlineFiled(deadlineId, zeroFiling ? { zeroFiling: true } : undefined)
    message.success(zeroFiling ? '已按零申报归档，待办已自动完成' : '已标记申报完成')
    await load()
  } catch (err) {
    showActionError(err, '操作失败，请重试')
  } finally {
    actingKeys.value.delete(todo.key)
  }
}

function goToMatchWizard(todo: TodoItem) {
  const month = String(todo.meta?.date || '').slice(0, 7)
  const query = new URLSearchParams()
  if (month) query.set('month', month)
  query.set('step', '4')
  router.push(`/closing-wizard?${query.toString()}`)
}

async function setNatureOwnerLoan(todo: TodoItem) {
  const entryId = String(todo.meta?.entryId || todo.entryId || '')
  if (!entryId || actingKeys.value.has(todo.key)) return
  actingKeys.value.add(todo.key)
  try {
    await updateEntry(entryId, { category: '其他应收款' })
    message.success('已记为股东往来（其他应收款），待办已自动完成')
    await load()
  } catch (err) {
    showActionError(err, '操作失败，请重试')
  } finally {
    actingKeys.value.delete(todo.key)
  }
}

function toggleSelect(todo: TodoItem, checked: boolean) {
  if (checked && (todo.meta?.nonDismissible || todo.meta?.ruleId === 'opening_balance_required')) return
  if (checked) selectedKeys.value.add(todo.key)
  else selectedKeys.value.delete(todo.key)
}

function toggleBatchMode() {
  isBatchMode.value = !isBatchMode.value
  if (!isBatchMode.value) {
    selectedKeys.value.clear()
  }
}

function handleCheckboxClick(todo: TodoItem, checked: boolean) {
  if (isBatchMode.value) {
    toggleSelect(todo, checked)
  } else {
    toggleDone(todo)
  }
}

// 批量标记办结
async function batchMarkDone() {
  const keys = [...selectedKeys.value]
  if (keys.length === 0 || updatingBatch.value) return
  updatingBatch.value = true
  let failed = 0
  for (const key of keys) {
    try {
      await updateTodoState(key, { done: true })
    } catch {
      failed += 1
    }
  }
  updatingBatch.value = false
  selectedKeys.value.clear()
  isBatchMode.value = false
  const doneNum = keys.length - failed
  message.success(
    failed
      ? `已办结 ${doneNum} 项，${failed} 项失败`
      : `已批量办结 ${doneNum} 项待办`,
  )
  await load()
}

// 征期税种聚合：分组与渲染行顺序都收敛在 utils/todoAction，页面只负责展开状态
const expandedTaxBundles = ref<Set<string>>(new Set())

function displayRows(groupCategory: string, items: TodoItem[]): TodoItem[] {
  // 聚合只用于「待申报」的待处理态；已办结列表仍按单卡平铺，避免历史记录被折叠成一张卡
  if (groupCategory !== 'filing' || statusFilter.value !== 'pending') return items
  return buildTodoDisplayRows(items, expandedTaxBundles.value)
}

function toggleTaxBundle(period: string) {
  const next = new Set(expandedTaxBundles.value)
  if (next.has(period)) next.delete(period)
  else next.add(period)
  expandedTaxBundles.value = next
}

async function markAllTaxFiled(bundle: TaxPeriodBundle, zeroFiling = false) {
  let failed = 0
  for (const item of bundle.items) {
    const deadlineId = String(item.meta?.deadlineId || '')
    if (!deadlineId) continue
    try {
      await markDeadlineFiled(deadlineId, zeroFiling ? { zeroFiling: true } : undefined)
    } catch {
      failed += 1
    }
  }
  const doneNum = bundle.items.length - failed
  message.success(
    failed
      ? `已处理 ${doneNum} 项，${failed} 项失败`
      : zeroFiling
        ? `已将 ${bundle.period} 全部税种按零申报归档`
        : `已标记 ${bundle.period} 全部税种在税局申报完成`,
  )
  await load()
}

function handleOtherInvoiceAction(todo: TodoItem, key: string) {
  if (key === 'boss_personal') {
    handleSetPayer(todo, 'boss_personal', '老板垫付')
  } else if (key === 'employee_personal') {
    handleSetPayer(todo, 'employee_personal', '员工垫付')
  } else if (key === 'unpaid') {
    handleSetUnpaid(todo)
  } else if (key === 'match') {
    goToMatchWizard(todo)
  }
}

const BOILERPLATE_DESC_RULES = new Set([
  'missing_document',
  'income_invoice',
  'owner_transfer_nature',
])

/** 常规模板说明与下方建议高度重复时省略模板句，压缩单卡纵向高度 */
function shouldShowCardDesc(todo: TodoItem): boolean {
  const desc = formatTodoCardDesc(todo)
  if (!desc) return false
  const hasAdvice = Boolean(todo.meta?.aiSuggestion?.reason)
  if (!hasAdvice) return true
  const ruleId = String(todo.meta?.ruleId || '')
  if (BOILERPLATE_DESC_RULES.has(ruleId)) return false
  if (ruleId === 'invoice_unpaid' && !todo.meta?.candidateExpenseId) return false
  return true
}

async function dismissSelected() {
  const keys = [...selectedKeys.value]
  if (keys.length === 0) return
  dismissingBatch.value = true
  let failed = 0
  for (const key of keys) {
    try {
      await updateTodoState(key, { dismissed: true })
    } catch {
      failed += 1
    }
  }
  dismissingBatch.value = false
  selectedKeys.value.clear()
  message.success(failed ? `已忽略 ${keys.length - failed} 条，${failed} 条失败` : `已忽略 ${keys.length} 条待办`)
  await load()
}

// 批量开票确认：与单卡按钮同一 updateEntry 路径，逐条执行、失败计数，完成后清勾选刷新
async function batchSetBillingStatus(billingStatus: string, label: string) {
  const targets = selectedTodos.value.filter((t) => t.meta?.ruleId === 'income_invoice')
  if (targets.length === 0 || billingBatch.value) return
  billingBatch.value = true
  let failed = 0
  for (const todo of targets) {
    const entryId = String(todo.meta?.entryId || todo.entryId || '')
    if (!entryId) {
      failed += 1
      continue
    }
    try {
      await updateEntry(entryId, { invoiceTrackingStatus: billingStatus })
    } catch {
      failed += 1
    }
  }
  billingBatch.value = false
  selectedKeys.value.clear()
  const done = targets.length - failed
  message.success(failed ? `已标记 ${done} 项${label}，${failed} 项失败` : `已批量标记 ${done} 项${label}，待办已自动完成`)
  await load()
}

// 已过账凭证不可编辑（要改只能冲销）；entryStatus 缺失时按可编辑兜底（兼容旧后端）
function isEntryEditable(todo: TodoItem): boolean {
  const status = String(todo.meta?.entryStatus || '')
  return !status || status === 'draft' || status === 'pending_review'
}

function filingSetupTodos(items: TodoItem[]): TodoItem[] {
  return items.filter((t) => t.meta?.ruleId === 'tax_registration_unsynced')
}

function shouldShowTodoItem(groupCategory: string, todo: TodoItem): boolean {
  if (groupCategory === 'setup' && statusFilter.value === 'pending') return false
  if (groupCategory !== 'filing' || statusFilter.value !== 'pending') return true
  // 折叠聚合卡的明细已由 displayRows 排除；这里只把税费种认定同步交给上面的前置配置卡
  return todo.meta?.ruleId !== 'tax_registration_unsynced'
}

onMounted(() => {
  // 从 URL 恢复 tab（旧状态值/非法值一律回落全部）
  const tab = String(route.query.tab || '')
  if (tab === 'all' || tab === 'urgent' || CATEGORY_ORDER.includes(tab)) {
    filterTab.value = tab
  }
  load()
})

// 从别的标签切回来时静默重拉，避免对着旧数字干活
usePageRefresh(load)
</script>

<template>
  <div class="todo-page">
    <div class="page-header">
      <div class="header-left">
        <div class="title-with-status">
          <h2>待办事项</h2>
          <div class="status-tabs-pill">
            <button
              type="button"
              class="status-pill-btn"
              :class="{ 'is-active': statusFilter === 'pending' }"
              @click="statusFilter = 'pending'"
            >
              待处理 <span class="pill-badge">{{ pendingCount }}</span>
            </button>
            <button
              type="button"
              class="status-pill-btn"
              :class="{ 'is-active': statusFilter === 'done' }"
              @click="statusFilter = 'done'"
            >
              已办结 <span class="pill-badge">{{ doneCount }}</span>
            </button>
          </div>
        </div>
        <p class="subtitle">聚焦税务申报、票据核验与挂账确认，按优先级逐项清零</p>
      </div>
      <div class="header-right">
        <NInput
          v-model:value="searchKeyword"
          placeholder="搜索待办事项..."
          size="small"
          clearable
          class="todo-search-box"
        >
          <template #prefix><i class="ri-search-line" /></template>
        </NInput>
        <NButton
          secondary
          size="small"
          :type="isBatchMode ? 'primary' : 'default'"
          @click="toggleBatchMode"
        >
          <template #icon><i :class="isBatchMode ? 'ri-close-line' : 'ri-list-check-2'" /></template>
          {{ isBatchMode ? '退出批量' : '批量管理' }}
        </NButton>
        <NButton
          v-if="todos.length > 0"
          secondary
          size="small"
          :loading="requestingAi"
          @click="triggerAiAdvice"
        >
          <template #icon><i class="ri-search-eye-line" /></template>
          AI 深度核查
        </NButton>
        <NButton secondary size="small" :loading="loading" @click="() => load(false)">
          <template #icon><i class="ri-refresh-line" /></template>
          刷新
        </NButton>
      </div>
    </div>

    <!-- 分类与快捷筛选栏（合并紧急快筛与静默核验入口，首屏直达待办列表） -->
    <div class="filter-bar">
      <div class="tabs-scroller">
        <button
          v-for="tab in categoryTabs"
          :key="tab.key"
          type="button"
          class="category-tab-btn"
          :class="{ 'is-active': filterTab === tab.key, 'is-urgent-tab': tab.urgent }"
          @click="filterTab = tab.key"
        >
          <span class="tab-label">{{ tab.label }}</span>
          <span class="tab-counter">{{ tab.count }}</span>
        </button>
      </div>
      <button
        v-if="autoResolved.length > 0"
        type="button"
        class="silent-inline-trigger"
        @click="showSilentModal = !showSilentModal"
      >
        <i class="ri-shield-check-line" />
        <span>已静默核验 {{ autoResolved.length }} 笔</span>
        <i :class="showSilentModal ? 'ri-arrow-up-s-line' : 'ri-arrow-down-s-line'" />
      </button>
    </div>

    <!-- 静默处理事项展开明细 -->
    <div v-if="showSilentModal && autoResolved.length > 0" class="silent-items-wrapper">
      <div v-for="item in autoResolved" :key="item.id" class="silent-item-row">
        <div class="silent-item-info">
          <span class="silent-item-tag">{{ item.categoryLabel || '自动核验' }}</span>
          <strong class="silent-item-title">{{ item.title }}</strong>
          <span class="silent-item-date">{{ item.date }}</span>
          <p class="silent-item-reason">{{ item.reason }}</p>
        </div>
        <div class="silent-item-amt">
          {{ formatMoney(item.amount) }}
        </div>
      </div>
    </div>

    <!-- Todo List Items -->
    <NSpin :show="loading">
      <div v-if="filteredTodos.length > 0" class="todo-groups">
        <div v-for="group in groupedTodos" :key="group.category" class="todo-group">
          <button
            type="button"
            class="group-header"
            :disabled="filterTab !== 'all'"
            @click="toggleGroup(group.category)"
          >
            <span class="group-icon"><i :class="group.icon" /></span>
            <span class="group-label">{{ group.label }}</span>
            <span class="group-count">{{ group.items.length }}</span>
            <i
              v-if="filterTab === 'all'"
              class="ri-arrow-right-s-line group-chevron"
              :class="{ 'is-collapsed': collapsedCats.has(group.category) }"
            />
          </button>
          <!-- 具体事项 tab 下平铺展开，折叠仅用于「全部」全景视图 -->
          <div
            v-show="filterTab !== 'all' || !collapsedCats.has(group.category)"
            class="todo-list"
          >
            <!-- 建账与税种前置配置条（期初建账为必办红标，税种同步为可忽略轻提示） -->
            <template v-if="group.category === 'setup' && statusFilter === 'pending'">
              <div
                v-for="setupTodo in group.items"
                :key="setupTodo.key"
                class="filing-setup-banner"
                :class="{ 'setup-required-banner': setupTodo.meta?.ruleId === 'opening_balance_required' }"
              >
                <div class="filing-setup-main">
                  <div class="filing-setup-head">
                    <span
                      class="priority-pill"
                      :class="setupTodo.meta?.ruleId === 'opening_balance_required' ? 'urgent' : 'info'"
                    >
                      {{ setupTodo.meta?.ruleId === 'opening_balance_required' ? '前置必办' : '前置配置' }}
                    </span>
                    <strong class="filing-setup-title">{{ formatTodoCardTitle(setupTodo) }}</strong>
                  </div>
                  <p v-if="formatTodoCardDesc(setupTodo)" class="filing-setup-desc">
                    {{ formatTodoCardDesc(setupTodo) }}
                  </p>
                </div>
                <div class="filing-setup-actions">
                  <NButton
                    v-if="getActionRoute(setupTodo)"
                    size="small"
                    type="primary"
                    :secondary="setupTodo.meta?.ruleId !== 'opening_balance_required'"
                    @click="router.push(getActionRoute(setupTodo)!)"
                  >
                    {{ getActionLabel(setupTodo) }}
                  </NButton>
                  <NPopconfirm v-if="!setupTodo.meta?.nonDismissible" @positive-click="dismissTodo(setupTodo)">
                    <template #trigger>
                      <NButton text size="small" class="dismiss-btn" :loading="updating.has(setupTodo.key)">
                        忽略
                      </NButton>
                    </template>
                    确认忽略该配置提示？忽略后仍可在系统设置中同步。
                  </NPopconfirm>
                </div>
              </div>
            </template>

            <!-- 待申报前置配置提示条 + 征期税种多项智能聚合卡片 -->
            <template v-if="group.category === 'filing' && statusFilter === 'pending'">
              <div
                v-for="setupTodo in filingSetupTodos(group.items)"
                :key="setupTodo.key"
                class="filing-setup-banner"
              >
                <div class="filing-setup-main">
                  <div class="filing-setup-head">
                    <span class="priority-pill info">前置配置</span>
                    <strong class="filing-setup-title">{{ formatTodoCardTitle(setupTodo) }}</strong>
                  </div>
                  <p v-if="formatTodoCardDesc(setupTodo)" class="filing-setup-desc">
                    {{ formatTodoCardDesc(setupTodo) }}
                  </p>
                </div>
                <div class="filing-setup-actions">
                  <NButton
                    v-if="getActionRoute(setupTodo)"
                    size="small"
                    type="primary"
                    secondary
                    @click="router.push(getActionRoute(setupTodo)!)"
                  >
                    {{ getActionLabel(setupTodo) }}
                  </NButton>
                  <NPopconfirm @positive-click="dismissTodo(setupTodo)">
                    <template #trigger>
                      <NButton text size="small" class="dismiss-btn" :loading="updating.has(setupTodo.key)">
                        忽略
                      </NButton>
                    </template>
                    确认忽略该配置提示？忽略后仍可在系统设置中同步。
                  </NPopconfirm>
                </div>
              </div>
            </template>

            <!-- 聚合卡与单卡同一列表渲染：展开的明细紧跟在对应聚合卡下方 -->
            <template v-for="todo in displayRows(group.category, group.items)" :key="todo.key">
              <div
                v-if="todo.meta?.bundle"
                class="tax-bundle-box"
              >
                <div class="bundle-main-row">
                  <div class="bundle-content">
                    <div class="bundle-header-row">
                      <span
                        v-if="todo.meta.bundle.isOverdue || todo.meta.bundle.statusLabel || todo.meta.bundle.urgentCount > 0"
                        class="priority-pill"
                        :class="todo.meta.bundle.isOverdue || todo.meta.bundle.urgentCount > 0 ? 'urgent' : 'info'"
                      >{{ todo.meta.bundle.statusLabel || '紧急临期' }}</span>
                      <strong class="bundle-title">{{ todo.meta.bundle.period }} 税费综合申报（共 {{ todo.meta.bundle.items.length }} 项）</strong>
                      <span v-if="todo.meta.bundle.dueDate" class="bundle-due-meta" :class="{ 'is-overdue': todo.meta.bundle.isOverdue }">
                        截止 {{ todo.meta.bundle.dueDate }}
                      </span>
                    </div>
                    <div class="bundle-tax-tags">
                      <span v-for="t in todo.meta.bundle.items" :key="t.key" class="bundle-tax-tag">
                        <i class="ri-time-line" /> {{ extractTaxName(t.title) }}
                      </span>
                    </div>
                  </div>
                  <div class="bundle-actions">
                    <NButton size="small" type="primary" @click="router.push(closingTodoRoute(todo.meta.bundle.items[0]))">
                      <template #icon><i class="ri-external-link-line" /></template>
                      申报向导
                    </NButton>
                    <NDropdown
                      trigger="click"
                      :options="[
                        { label: '一键全部标记在税局申报', key: 'filed' },
                        { label: '一键全部按零申报归档', key: 'zero' },
                      ]"
                      @select="(key) => markAllTaxFiled(todo.meta.bundle, key === 'zero')"
                    >
                      <NButton size="small" secondary>
                        一键办结 <i class="ri-arrow-down-s-line" />
                      </NButton>
                    </NDropdown>
                    <NButton size="small" quaternary @click="toggleTaxBundle(todo.meta.bundle.period)">
                      {{ expandedTaxBundles.has(todo.meta.bundle.period) ? '收起明细' : '查看各税种' }}
                      <i :class="expandedTaxBundles.has(todo.meta.bundle.period) ? 'ri-arrow-up-s-line' : 'ri-arrow-down-s-line'" />
                    </NButton>
                  </div>
                </div>
              </div>
              <div
                v-else-if="shouldShowTodoItem(group.category, todo)"
                class="todo-card-wrapper"
                :class="{ 'is-done': todo.done, 'is-selected': isBatchMode && selectedKeys.has(todo.key) }"
              >
                <div v-if="showCardCheckbox(todo, isBatchMode)" class="card-select-area">
                  <NCheckbox
                    :checked="isBatchMode ? selectedKeys.has(todo.key) : todo.done"
                    :disabled="updating.has(todo.key)"
                    @update:checked="(checked: boolean) => handleCheckboxClick(todo, checked)"
                    class="todo-checkbox"
                    :title="isBatchMode ? (selectedKeys.has(todo.key) ? '取消选择' : '选中此项') : (todo.done ? '点击恢复为未完成' : '点击标为完成')"
                  />
                </div>

                <div class="card-main-area">
                  <div class="card-headline-row">
                    <div class="title-with-priority">
                      <span
                        v-if="todoCardBadge(todo)"
                        class="priority-pill"
                        :class="todoCardBadge(todo)!.tone"
                      >{{ todoCardBadge(todo)!.label }}</span>
                      <span class="todo-title" :class="{ 'strike-through': todo.done }">
                        {{ formatTodoCardTitle(todo) }}
                      </span>
                    </div>
                    <div
                      v-if="todo.amount || (todo.meta?.ruleId === 'filing_deadline' && extractFilingDeadlineInfo(todo).dueDate) || (todo.meta?.ruleId === 'personal_proxy_withholding' && todo.meta?.dueDate)"
                      class="card-meta-right"
                    >
                      <span
                        v-if="todo.meta?.ruleId === 'personal_proxy_withholding' && todo.meta?.dueDate"
                        class="due-date-meta"
                      >
                        截止 {{ todo.meta.dueDate }}
                      </span>
                      <span v-if="todo.amount" class="amount-val">{{ formatMoney(todo.amount) }}</span>
                      <span
                        v-else
                        class="due-date-meta"
                        :class="{ 'is-overdue': extractFilingDeadlineInfo(todo).isOverdue }"
                      >
                        截止 {{ extractFilingDeadlineInfo(todo).dueDate }}
                      </span>
                    </div>
                  </div>

                  <!-- 待报销发票身份行：同供应商同金额多张时靠日期/票号/品名区分 -->
                  <div v-if="formatInvoiceIdentity(todo).length" class="invoice-identity-line">
                    <template v-for="(part, idx) in formatInvoiceIdentity(todo)" :key="part.label">
                      <span v-if="idx > 0" class="identity-sep">·</span>
                      <span :title="part.title">{{ part.label }} {{ part.value }}</span>
                    </template>
                  </div>

                  <div v-if="shouldShowCardDesc(todo)" class="todo-desc-text">
                    {{ formatTodoCardDesc(todo) }}
                    <GuideTrigger
                      v-if="isIitWithholdingTodo(todo)"
                      guide="iit"
                      label="个税怎么申报？"
                      class="todo-desc-guide"
                    />
                  </div>

                  <!-- 轻量内联处理建议（默认规则建议为中性样式，仅 LLM 深度核查结果高亮） -->
                  <div
                    v-if="todo.meta?.aiSuggestion?.reason"
                    class="todo-ai-inline"
                    :class="{ 'is-llm': todo.meta.aiSuggestion.source === 'llm' }"
                  >
                    <span class="ai-inline-label">
                      <i v-if="todo.meta.aiSuggestion.source !== 'llm'" class="ri-lightbulb-line" />
                      <span>{{ todo.meta.aiSuggestion.source === 'llm' ? 'AI 复核' : '建议' }}：</span>
                    </span>
                    <span class="ai-inline-text">{{ todo.meta.aiSuggestion.reason }}</span>
                  </div>

                  <!-- 动作操作条：未完成态 -->
                  <div class="card-actions-row" v-if="!todo.done">
                    <div class="primary-actions">
                      <!-- 1. 发票待付款/报销 -->
                      <template v-if="todo.meta?.ruleId === 'invoice_unpaid'">
                        <template v-if="todo.meta?.candidateExpenseId">
                          <NButton
                            size="small"
                            type="primary"
                            :title="`关联「${todo.meta.candidateExpenseTitle}」核销`"
                            :loading="actingKeys.has(todo.key)"
                            @click="handleLinkInvoice(todo)"
                          >
                            <template #icon><i class="ri-link-m" /></template>
                            一键关联核销
                          </NButton>
                          <NButton size="small" secondary :loading="actingKeys.has(todo.key)" @click="handleSetPayer(todo, 'boss_personal', '老板垫付')">
                            记为老板垫付
                          </NButton>
                          <NDropdown
                            trigger="click"
                            :options="[
                              { label: '记为员工垫付', key: 'employee_personal' },
                              { label: '暂未付款挂账', key: 'unpaid' },
                              { label: '前往配对流水', key: 'match' },
                            ]"
                            @select="(key) => handleOtherInvoiceAction(todo, key)"
                          >
                            <NButton size="small" quaternary>
                              更多 <i class="ri-arrow-down-s-line" />
                            </NButton>
                          </NDropdown>
                        </template>
                        <template v-else>
                          <NButton size="small" type="primary" secondary :loading="actingKeys.has(todo.key)" @click="handleSetPayer(todo, 'boss_personal', '老板垫付')">
                            <template #icon><i class="ri-user-star-line" /></template>
                            记为老板垫付
                          </NButton>
                          <NButton size="small" secondary :loading="actingKeys.has(todo.key)" @click="handleSetPayer(todo, 'employee_personal', '员工垫付')">
                            员工垫付
                          </NButton>
                          <NDropdown
                            trigger="click"
                            :options="[
                              { label: '暂未付款挂账', key: 'unpaid' },
                              { label: '前往配对流水', key: 'match' },
                            ]"
                            @select="(key) => handleOtherInvoiceAction(todo, key)"
                          >
                            <NButton size="small" quaternary>
                              更多 <i class="ri-arrow-down-s-line" />
                            </NButton>
                          </NDropdown>
                        </template>
                      </template>

                      <!-- 2. 待补票据（独立无票支出） -->
                      <template v-else-if="todo.meta?.ruleId === 'missing_document'">
                        <NButton size="small" type="primary" secondary :loading="actingKeys.has(todo.key)" @click="setBillingStatus(todo, '无票支出', 'no_invoice')">
                          <template #icon><i class="ri-file-text-line" /></template>
                          按无票支出入账
                        </NButton>
                        <NButton size="small" secondary :loading="actingKeys.has(todo.key)" @click="setBillingStatus(todo, '已有收据/小票', 'has_receipt')">
                          已有收据/小票
                        </NButton>
                        <NButton
                          v-if="todo.meta?.entryId || todo.entryId"
                          size="small"
                          quaternary
                          @click="router.push(`/ledger/${todo.meta?.entryId || todo.entryId}`)"
                        >
                          查看凭证 <i class="ri-arrow-right-line" />
                        </NButton>
                      </template>

                      <!-- 3. 开票确认 -->
                      <template v-else-if="todo.meta?.ruleId === 'income_invoice'">
                        <NTooltip trigger="hover" placement="top">
                          <template #trigger>
                            <NButton size="small" type="primary" secondary :loading="actingKeys.has(todo.key)" @click="setBillingStatus(todo, '未开票收入', 'no_invoice')">
                              <template #icon><i class="ri-receipt-line" /></template>
                              按未开票收入申报
                            </NButton>
                          </template>
                          若客户未索要发票，可直接按未开票收入申报。小规模纳税人季度 30 万元以内全额免征增值税，期末结账时自动冲减税额。
                        </NTooltip>
                        <NButton size="small" secondary :loading="actingKeys.has(todo.key)" @click="setBillingStatus(todo, '已开票', 'issued')">
                          已开发票
                        </NButton>
                      </template>

                      <!-- 4. 征期申报 -->
                      <template v-else-if="todo.meta?.ruleId === 'filing_deadline'">
                        <NButton size="small" type="primary" :loading="actingKeys.has(todo.key)" @click="markFiled(todo)">
                          <template #icon><i class="ri-checkbox-circle-line" /></template>
                          已在税局申报
                        </NButton>
                        <NButton size="small" secondary :loading="actingKeys.has(todo.key)" @click="markFiled(todo, true)">
                          按零申报办结
                        </NButton>
                        <NButton
                          v-if="isIitWithholdingTodo(todo)"
                          size="small"
                          quaternary
                          @click="openSalaryForTodo(todo)"
                        >
                          <template #icon><i class="ri-coins-line" /></template>
                          查看工资表
                        </NButton>
                      </template>

                      <!-- 4.1 自然人代开发票代扣代缴 -->
                      <template v-else-if="todo.meta?.ruleId === 'personal_proxy_withholding'">
                        <NButton size="small" type="primary" :loading="updating.has(todo.key)" @click="toggleDone(todo)">
                          <template #icon><i class="ri-checkbox-circle-line" /></template>
                          已申报办结
                        </NButton>
                        <NButton
                          size="small"
                          secondary
                          @click="router.push({ path: '/tools', query: { tool: 'labor-tax', ...(todo.amount ? { amount: String(todo.amount) } : {}) } })"
                        >
                          <template #icon><i class="ri-calculator-line" /></template>
                          去算税
                        </NButton>
                        <GuideTrigger guide="iit" label="个税怎么申报？" />
                        <NButton
                          size="small"
                          quaternary
                          @click="router.push(todo.meta?.entryId ? `/vouchers/${todo.meta.entryId}` : '/invoices')"
                        >
                          {{ todo.meta?.entryId ? '查看凭证' : '查看发票' }}
                          <i class="ri-arrow-right-line" />
                        </NButton>
                      </template>

                      <!-- 5. 股东垫付往来 -->
                      <template v-else-if="todo.meta?.ruleId === 'owner_transfer_nature' && isEntryEditable(todo)">
                        <NButton size="small" type="primary" :loading="actingKeys.has(todo.key)" @click="setNatureOwnerLoan(todo)">
                          <template #icon><i class="ri-exchange-dollar-line" /></template>
                          记为股东往来
                        </NButton>
                        <NButton size="small" secondary @click="router.push(`/ledger/${todo.meta?.entryId}?edit=1&focus=payer`)">
                          报销入账
                        </NButton>
                      </template>

                      <!-- 其他动作路由 -->
                      <template v-else-if="getActionRoute(todo)">
                        <NButton
                          secondary
                          type="primary"
                          size="small"
                          class="action-btn"
                          @click="router.push(getActionRoute(todo)!)"
                        >
                          <span>{{ getActionLabel(todo) }}</span>
                          <i class="ri-arrow-right-line action-icon" />
                        </NButton>
                        <NButton
                          v-if="(isFixedAssetTodo(todo) || isIntangibleAssetTodo(todo)) && todo.meta?.entryId"
                          text
                          size="small"
                          @click="router.push(`/ledger/${todo.meta.entryId}`)"
                        >
                          查看交易
                        </NButton>
                      </template>
                    </div>

                    <div v-if="!todo.meta?.nonDismissible" class="secondary-actions">
                      <NPopconfirm @positive-click="dismissTodo(todo)">
                        <template #trigger>
                          <NButton text size="small" class="dismiss-btn" :loading="updating.has(todo.key)">
                            <i class="ri-close-circle-line" />&nbsp;忽略
                          </NButton>
                        </template>
                        确认忽略该待办事项？忽略后可在账目中重新查阅。
                      </NPopconfirm>
                    </div>
                  </div>

                  <!-- 动作操作条：已完成态 -->
                  <div class="card-actions-row" v-else>
                    <div class="primary-actions">
                      <span class="done-tag"><i class="ri-checkbox-circle-fill" /> 已办结归档</span>
                    </div>
                    <div class="secondary-actions">
                      <NButton text size="small" class="reopen-btn" :loading="updating.has(todo.key)" @click="toggleDone(todo)">
                        恢复为待处理
                      </NButton>
                    </div>
                  </div>
                </div>
              </div>
            </template>
          </div>
        </div>
      </div>

      <!-- Empty State -->
      <div v-else-if="!loading" class="empty-state">
        <SoloEmpty
          :title="statusFilter === 'done' ? '暂无已办结事项' : '太棒了，目前没有待处理事项'"
          :description="statusFilter === 'done' ? '办结后的待办事项会在此处归档备查。' : '新的草稿、征期和对账任务会出现在这里。'"
          icon="ri-checkbox-circle-line"
        />
      </div>
    </NSpin>

    <!-- 底部悬浮批量操作栏 -->
    <Transition name="slide-up">
      <div v-if="isBatchMode && selectedKeys.size > 0" class="floating-batch-bar">
        <div class="batch-bar-content">
          <span class="batch-count-info">已选择 <strong>{{ selectedKeys.size }}</strong> 项待办</span>
          <div class="batch-actions">
            <NButton
              size="small"
              type="primary"
              :loading="updatingBatch"
              @click="batchMarkDone"
            >
              <template #icon><i class="ri-check-line" /></template>
              批量标记办结
            </NButton>
            <template v-if="allSelectedAreBilling">
              <NButton
                size="small"
                secondary
                :loading="billingBatch"
                @click="batchSetBillingStatus('issued', '已开票')"
              >
                批量已开票
              </NButton>
              <NButton
                size="small"
                secondary
                :loading="billingBatch"
                @click="batchSetBillingStatus('no_invoice', '不开票')"
              >
                批量不开票
              </NButton>
            </template>
            <NPopconfirm @positive-click="dismissSelected">
              <template #trigger>
                <NButton size="small" secondary type="warning" :loading="dismissingBatch">
                  忽略所选
                </NButton>
              </template>
              确认批量忽略选中的 {{ selectedKeys.size }} 项待办？
            </NPopconfirm>
            <NButton size="small" quaternary @click="selectedKeys.clear()">
              清空所选
            </NButton>
          </div>
        </div>
      </div>
    </Transition>

    <NModal
      v-model:show="backfillConfirm.state.show"
      preset="card"
      title="原月份已关账，需要补记到下个月"
      style="max-width: 460px;"
      :mask-closable="false"
      @close="backfillConfirm.cancel"
    >
      <div class="backfill-copy">
        <p v-if="backfillConfirm.state.businessPeriod">
          <strong>{{ backfillConfirm.state.businessPeriod }}</strong> 已经关账，本次更正将在
          <strong>{{ backfillConfirm.state.targetPeriod }}</strong> 自动红冲并按新去向补记，原始单据日期不变；如尚未报税也可取消后先去结账向导反结账。
        </p>
        <p v-else>
          单据所属期间已关账，本次更正将在
          <strong>{{ backfillConfirm.state.targetPeriod }}</strong> 自动红冲并按新去向补记，原始单据日期不变；如尚未报税也可取消后先去结账向导反结账。
        </p>
        <p class="backfill-legal">
          依据《小企业会计准则》第 88 条，差错在发现当期更正，不追溯调整已关账月份。
        </p>
        <p v-if="backfillConfirm.state.crossQuarter" class="backfill-warn">
          注意：这次补记跨越季度，会同时影响两个季度的所得税预缴；小规模纳税人的季度
          30 万免税判断也可能因此变化。
        </p>
      </div>
      <NInput
        v-model:value="backfillConfirm.state.reason"
        type="textarea"
        placeholder="补记原因（必填，例如：11 月已结账，12 月确认由老板个人垫付）"
        :autosize="{ minRows: 2, maxRows: 4 }"
      />
      <template #footer>
        <div class="backfill-actions">
          <NButton size="small" quaternary @click="backfillConfirm.cancel">取消</NButton>
          <NButton
            size="small"
            type="primary"
            :disabled="!backfillConfirm.state.reason.trim()"
            @click="backfillConfirm.submit"
          >
            确认补记到 {{ backfillConfirm.state.targetPeriod }}
          </NButton>
        </div>
      </template>
    </NModal>
  </div>
</template>

<style scoped>
.todo-page {
  max-width: var(--page-width);
  margin: 0 auto;
  padding: 20px 16px 72px 16px;
  box-sizing: border-box;
}

/* 页头 */
.page-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 20px;
  gap: 16px;
  flex-wrap: wrap;
}
.header-left {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.title-with-status {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
}
.title-with-status h2 {
  margin: 0;
  font-size: 22px;
  font-weight: 700;
  color: var(--solo-text-primary, #182230);
  letter-spacing: -0.3px;
}
.status-tabs-pill {
  display: inline-flex;
  align-items: center;
  background: var(--solo-bg-soft, #f1f4f8);
  padding: 3px;
  border-radius: 8px;
  gap: 2px;
}
.status-pill-btn {
  border: none;
  background: transparent;
  padding: 4px 10px;
  border-radius: 6px;
  font-size: 13px;
  font-weight: 500;
  color: var(--solo-text-secondary, #586474);
  cursor: pointer;
  display: flex;
  align-items: center;
  gap: 6px;
  transition: all 0.15s ease;
}
.status-pill-btn:hover {
  color: var(--solo-text-primary, #182230);
}
.status-pill-btn.is-active {
  background: #ffffff;
  color: var(--solo-primary, #1747b0);
  font-weight: 600;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.08);
}
.pill-badge {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 999px;
  background: rgba(0, 0, 0, 0.05);
  font-variant-numeric: tabular-nums;
}
.status-pill-btn.is-active .pill-badge {
  background: var(--solo-bg-blue-soft, #edf3ff);
  color: var(--solo-primary, #1747b0);
}
.subtitle {
  margin: 0;
  font-size: 13px;
  color: var(--solo-text-muted, #636e7c);
}
.header-right {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.todo-search-box {
  width: 190px;
}

/* 🤖 静默核验留痕横幅 */
.auto-resolved-banner {
  background: var(--solo-income-bg, #f0faf5);
  border: 1px solid rgba(15, 115, 84, 0.2);
  border-radius: var(--solo-radius-lg, 12px);
  padding: 12px 16px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 20px;
  font-size: 13px;
  color: var(--solo-income, #0f7354);
}
.banner-left {
  display: flex;
  align-items: center;
  gap: 8px;
}
.banner-icon {
  font-size: 18px;
  color: var(--solo-income, #0f7354);
}
.banner-btn {
  background: transparent;
  border: none;
  cursor: pointer;
  color: var(--solo-primary, #1747b0);
  font-weight: 600;
  font-size: 12.5px;
  display: inline-flex;
  align-items: center;
  gap: 2px;
}
.silent-items-wrapper {
  background: #ffffff;
  border: 1px solid var(--solo-border-light, #edf0f4);
  border-radius: 8px;
  padding: 12px;
  margin-top: -12px;
  margin-bottom: 20px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.silent-item-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 8px 10px;
  background: var(--solo-bg-soft, #f8fafc);
  border-radius: 6px;
  font-size: 12.5px;
}
.silent-item-info {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.silent-item-tag {
  align-self: flex-start;
  font-size: 10.5px;
  padding: 1px 6px;
  border-radius: 4px;
  background: #eaf7f1;
  color: #0f7354;
  font-weight: 600;
}
.silent-item-title {
  color: var(--solo-text-primary, #182230);
}
.silent-item-date {
  font-size: 11px;
  color: var(--solo-text-muted, #636e7c);
}
.silent-item-reason {
  margin: 2px 0 0;
  font-size: 11.5px;
  color: var(--solo-text-secondary, #586474);
}
.silent-item-amt {
  font-family: var(--font-mono, monospace);
  font-weight: 700;
  color: var(--solo-income, #0f7354);
}

/* 轻量内联建议条：默认规则建议用中性灰底，仅 LLM 深度复核高亮主色 */
.todo-ai-inline {
  display: flex;
  align-items: baseline;
  gap: 5px;
  padding: 4px 10px;
  border-left: 2px solid var(--solo-border);
  border-radius: 0 6px 6px 0;
  background: var(--solo-bg-page);
  font-size: 12px;
  line-height: 1.45;
}
.todo-ai-inline.is-llm {
  border-left-color: var(--solo-primary);
  background: var(--solo-bg-blue-soft);
}
.ai-inline-label {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  flex-shrink: 0;
  font-weight: 600;
  color: var(--solo-text-secondary);
}
.todo-ai-inline.is-llm .ai-inline-label {
  color: var(--solo-primary);
}
.ai-inline-text {
  color: var(--solo-text-secondary);
  min-width: 0;
}

/* 顶部 4 格待办态势看板 */
.stats-grid {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 14px;
  margin-bottom: 22px;
}
.stat-card {
  background: var(--solo-bg-card, #ffffff);
  border: 1px solid var(--solo-border, #dde3ea);
  border-radius: var(--solo-radius-lg, 12px);
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  transition: all 0.2s ease;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.02);
}
.stat-card.clickable {
  cursor: pointer;
}
.stat-card:hover {
  border-color: rgba(23, 71, 176, 0.3);
  box-shadow: 0 4px 12px rgba(0, 0, 0, 0.04);
}
.stat-card.has-urgent {
  border-color: rgba(189, 61, 61, 0.3);
  background: #ffffff;
}
.stat-card-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.stat-label {
  font-size: 12px;
  font-weight: 500;
  color: var(--solo-text-secondary, #586474);
}
.stat-badge {
  font-size: 11px;
  font-weight: 600;
  padding: 1px 7px;
  border-radius: 999px;
}
/* 状态徽标统一走语义 token：此前这里是 Arco 的配色（绿 00b42a / 红 f53f3f），
   与品牌语义色并存，且浅底上仅 2.6–3.3:1，白底小字不达标。 */
.stat-badge.urgent {
  background: var(--solo-expense-bg);
  color: var(--solo-expense);
}
.stat-badge.safe {
  background: var(--solo-income-bg);
  color: var(--solo-income);
}
.stat-badge.default {
  background: rgba(0, 0, 0, 0.05);
  color: var(--solo-text-secondary, #586474);
}
.stat-badge.info {
  background: var(--solo-info-bg);
  color: var(--solo-info);
}
.stat-badge.success {
  background: var(--solo-income-bg);
  color: var(--solo-income);
}
.stat-value {
  font-size: 24px;
  font-weight: 700;
  color: var(--solo-text-primary, #182230);
  margin: 8px 0 4px;
  font-variant-numeric: tabular-nums;
}
.stat-value.urgent-text {
  color: var(--solo-expense);
}
.stat-value.text-success {
  color: var(--solo-income);
}
.stat-desc {
  font-size: 11.5px;
  color: var(--solo-text-muted, #636e7c);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* 分类 Tab 栏（右侧挂接静默核验轻量入口） */
.filter-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 16px;
  border-bottom: 1px solid var(--solo-border, #dde3ea);
  padding-bottom: 8px;
}
.tabs-scroller {
  display: flex;
  align-items: center;
  gap: 6px;
  overflow-x: auto;
  padding-bottom: 2px;
}
.category-tab-btn {
  appearance: none;
  border: none;
  background: transparent;
  padding: 6px 12px;
  border-radius: 8px;
  cursor: pointer;
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 500;
  color: var(--solo-text-secondary, #586474);
  transition: all 0.18s ease;
  white-space: nowrap;
}
.category-tab-btn:hover {
  background: rgba(0, 0, 0, 0.04);
  color: var(--solo-text-primary, #182230);
}
.category-tab-btn.is-urgent-tab:not(.is-active) {
  color: var(--solo-expense);
  background: var(--solo-expense-bg);
}
.category-tab-btn.is-urgent-tab:not(.is-active) .tab-counter {
  background: rgba(220, 38, 38, 0.14);
  color: var(--solo-expense);
}
.category-tab-btn.is-active {
  background: var(--solo-primary, #1747b0);
  color: #ffffff;
  font-weight: 600;
}
.category-tab-btn.is-urgent-tab.is-active {
  background: var(--solo-expense);
}
.tab-counter {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 999px;
  background: rgba(0, 0, 0, 0.06);
  color: inherit;
  font-variant-numeric: tabular-nums;
}
.category-tab-btn.is-active .tab-counter {
  background: rgba(255, 255, 255, 0.24);
  color: #ffffff;
}
.silent-inline-trigger {
  appearance: none;
  border: none;
  background: transparent;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 8px;
  border-radius: 6px;
  font-size: 12px;
  color: var(--solo-income);
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 0.15s ease;
}
.silent-inline-trigger:hover {
  background: var(--solo-income-bg);
}

/* 待办分组 */
.todo-groups {
  display: flex;
  flex-direction: column;
  gap: 20px;
}
.group-header {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 4px;
  background: transparent;
  border: none;
  cursor: pointer;
  margin-bottom: 8px;
  user-select: none;
}
.group-icon {
  font-size: 16px;
  color: var(--solo-primary, #1747b0);
  display: flex;
  align-items: center;
}
.group-label {
  font-size: 14.5px;
  font-weight: 650;
  color: var(--solo-text-primary, #182230);
}
.group-count {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--solo-text-muted, #636e7c);
  /* 原本是半透明黑叠在分组头底色上，实际落到一个比 --solo-bg-soft 更暗的灰，
     muted 在它上面只有 4.43:1；改用 token 底色后回到 4.53 */
  background: var(--solo-bg-soft);
  padding: 1px 7px;
  border-radius: 999px;
}
.group-chevron {
  margin-left: auto;
  font-size: 18px;
  color: var(--solo-text-muted, #636e7c);
  transform: rotate(90deg);
  transition: transform 0.2s ease;
}
.group-chevron.is-collapsed {
  transform: rotate(0deg);
}

/* 待办卡片列表 */
.todo-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

/* 征期前置配置置顶引导条 */
.filing-setup-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  flex-wrap: wrap;
  padding: 10px 14px;
  border-radius: var(--solo-radius, 8px);
  border: 1px solid rgba(23, 71, 176, 0.16);
  border-left: 3px solid var(--solo-primary);
  background: var(--solo-bg-blue-soft);
}
.setup-required-banner {
  border-color: var(--solo-expense-bg);
  border-left-color: var(--solo-expense);
  background: var(--solo-warning-bg);
}
.filing-setup-main {
  flex: 1;
  min-width: 240px;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.filing-setup-head {
  display: flex;
  align-items: center;
  gap: 8px;
}
.filing-setup-title {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--solo-text-primary);
}
.filing-setup-desc {
  margin: 0;
  font-size: 12px;
  line-height: 1.45;
  color: var(--solo-text-secondary);
}
.filing-setup-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

/* 征期税种多项综合卡片 */
.tax-bundle-box {
  background: var(--solo-bg-card, #ffffff);
  border: 1px solid rgba(189, 61, 61, 0.25);
  border-radius: var(--solo-radius-lg, 12px);
  padding: 14px 18px;
  margin-bottom: 2px;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.02);
  transition: all 0.2s ease;
}
.tax-bundle-box:hover {
  border-color: rgba(189, 61, 61, 0.45);
  box-shadow: 0 4px 12px rgba(189, 61, 61, 0.04);
}
.bundle-main-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  flex-wrap: wrap;
}
.bundle-content {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.bundle-header-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.bundle-title {
  font-size: 15px;
  font-weight: 650;
  color: var(--solo-text-primary, #182230);
}
.bundle-due-meta,
.due-date-meta {
  font-size: 12px;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  color: var(--solo-text-muted);
}
.bundle-due-meta.is-overdue,
.due-date-meta.is-overdue {
  color: var(--solo-expense);
  font-weight: 600;
}
.bundle-tax-tags {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.bundle-tax-tag {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11.5px;
  padding: 2px 8px;
  border-radius: 4px;
  background: var(--solo-bg-soft, #f1f4f8);
  color: var(--solo-text-secondary, #586474);
  font-weight: 500;
}
.bundle-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-left: auto;
  flex-wrap: wrap;
}
.todo-card-wrapper {
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg, 12px);
  padding: 12px 16px;
  display: flex;
  align-items: flex-start;
  gap: 12px;
  transition: all 0.2s ease;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.02);
}
.todo-card-wrapper:hover {
  border-color: rgba(23, 71, 176, 0.35);
  box-shadow: 0 4px 12px rgba(23, 71, 176, 0.05);
  transform: translateY(-1px);
}
.todo-card-wrapper.is-selected {
  border-color: var(--solo-primary, #1747b0);
  background: linear-gradient(180deg, rgba(23, 71, 176, 0.02) 0%, var(--solo-bg-card, #ffffff) 100%);
}
.todo-card-wrapper.is-done {
  opacity: 0.55;
  background: rgba(0, 0, 0, 0.01);
}
.card-select-area {
  padding-top: 2px;
  flex-shrink: 0;
}
.card-main-area {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.card-headline-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.title-with-priority {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  min-width: 0;
}
.priority-pill {
  font-size: 11px;
  font-weight: 600;
  padding: 1px 6px;
  border-radius: 4px;
  white-space: nowrap;
  flex-shrink: 0;
}
.priority-pill.urgent {
  background: var(--solo-expense-bg);
  color: var(--solo-expense);
  border: 1px solid rgba(189, 61, 61, 0.2);
}
.priority-pill.medium {
  /* 原来是 Arco 橙 #ff7d00 配 #fff7e8，11px 下只有 2.41:1 —— 等于看不见 */
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
  border: 1px solid rgba(160, 92, 16, 0.2);
}
.priority-pill.match {
  background: var(--solo-income-bg);
  color: var(--solo-income);
  border: 1px solid rgba(15, 115, 84, 0.2);
}
.priority-pill.info {
  background: var(--solo-info-bg);
  color: var(--solo-primary);
  border: 1px solid rgba(23, 71, 176, 0.16);
}
.todo-title {
  font-size: 14.5px;
  font-weight: 600;
  color: var(--solo-text-primary, #182230);
  line-height: 1.4;
}
.todo-title.strike-through {
  text-decoration: line-through;
  color: var(--solo-text-muted, #636e7c);
}
.card-meta-right {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
  margin-left: auto;
}
.amount-val {
  font-size: 15px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  color: var(--solo-text-primary, #182230);
}
.todo-desc-text {
  font-size: 13px;
  line-height: 1.5;
  color: var(--solo-text-secondary, #586474);
}
.invoice-identity-line {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  line-height: 1.4;
  color: var(--solo-text-muted, #6b7785);
  font-variant-numeric: tabular-nums;
}
.invoice-identity-line .identity-sep {
  color: var(--solo-text-muted, #9aa4b2);
}
.todo-desc-guide {
  margin-left: 6px;
}
.card-actions-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  margin-top: 2px;
  padding-top: 2px;
}
.primary-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.secondary-actions {
  margin-left: auto;
}
.done-tag {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 13px;
  font-weight: 600;
  color: var(--solo-income, #0f7354);
}
.reopen-btn {
  color: var(--solo-text-muted, #636e7c);
  font-size: 12px;
}
.reopen-btn:hover {
  color: var(--solo-primary, #1747b0);
}
.dismiss-btn {
  color: var(--solo-text-muted, #636e7c);
  font-size: 12px;
  transition: color 0.15s ease;
}
.dismiss-btn:hover {
  color: #bd3d3d;
}
.action-icon {
  margin-left: 4px;
}

/* 底部悬浮批量操作栏 */
.floating-batch-bar {
  position: fixed;
  bottom: 24px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 99;
  background: #182230;
  color: #ffffff;
  border-radius: 12px;
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.22);
  padding: 10px 20px;
}
.batch-bar-content {
  display: flex;
  align-items: center;
  gap: 20px;
}
.batch-count-info {
  font-size: 13.5px;
  color: rgba(255, 255, 255, 0.85);
}
.batch-count-info strong {
  color: #ffffff;
  font-size: 15px;
}
.batch-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}
.slide-up-enter-active,
.slide-up-leave-active {
  transition: all 0.25s cubic-bezier(0.16, 1, 0.3, 1);
}
.slide-up-enter-from,
.slide-up-leave-to {
  opacity: 0;
  transform: translate(-50%, 20px);
}

/* Empty State */
.empty-state {
  display: flex;
  justify-content: center;
  padding: 64px 0;
  background: var(--solo-bg-card, #ffffff);
  border: 1px dashed var(--solo-border, #dde3ea);
  border-radius: var(--solo-radius-lg, 12px);
}
.empty-icon-circle {
  width: 56px;
  height: 56px;
  border-radius: 50%;
  background: rgba(24, 160, 88, 0.1);
  color: #0f7354;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 26px;
  margin: 0 auto 12px auto;
}

@media (max-width: 900px) {
  .stats-grid {
    grid-template-columns: repeat(2, 1fr);
  }
}
@media (max-width: 600px) {
  .stats-grid {
    grid-template-columns: 1fr;
  }
  .floating-batch-bar {
    width: calc(100% - 32px);
    left: 16px;
    transform: none;
    bottom: 16px;
  }
  .batch-bar-content {
    flex-direction: column;
    align-items: flex-start;
    gap: 10px;
  }
}

.backfill-copy {
  margin-bottom: 10px;
  font-size: 13px;
  line-height: 1.7;
}
.backfill-copy p {
  margin: 0 0 6px;
}
.backfill-legal {
  color: var(--solo-text-muted);
  font-size: 12px;
}
.backfill-warn {
  padding: 8px 10px;
  border-radius: 4px;
  background: var(--solo-warning-bg, #fff5e8);
  color: var(--solo-warning, #a05c10);
  font-size: 12px;
}
.backfill-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
</style>
