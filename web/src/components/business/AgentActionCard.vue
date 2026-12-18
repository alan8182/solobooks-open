<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { accountingErrorText } from '@/utils/errors'
import { NButton, NCheckbox, NInput, NModal, NSelect, NTag, useMessage } from 'naive-ui'
import { approveAgentAction, rejectAgentAction, type AgentActionItem } from '@/api/agent'
import { getBackfillTarget } from '@/api/accounting'
import { getAuxiliaryOptions, type AuxiliaryOptions } from '@/api/auxiliary'
import { useAuthStore } from '@/stores/auth'
import { useWorkspaceViewStore } from '@/stores/workspaceView'
import { usePayeeEmployees } from '@/composables/usePayeeEmployees'
import { guideStartDate } from '@/composables/startDateGuide'
import BookStartMonthField from '@/components/business/BookStartMonthField.vue'
import {
  assessBookStartMonth,
  currentMonthString,
  formatStartMonth,
  monthFirstDay,
  monthOf,
} from '@/utils/companyOnboarding'
import { accountForCategory, getAccountMappingItems, loadAccountMapping } from '@/utils/accounting'
import { categoryPlainHint, formatAccountPreviewLabel } from '@/utils/closingWizard'
import {
  buildBatchCategoryOptions,
  formatBatchCardTitle,
  formatBatchRowHeading,
  formatClosingBundlePreviewLine,
  formatClosingBundleRowHeadline,
  groupClosingBundleItems,
  resolveBatchClosingMonth,
  summarizeClosingBundleResult,
  type ClosingBundleItemLike,
  type VoucherRowLike,
} from '@/utils/agentActionCard'
import {
  INCOME_PAYER_OPTIONS,
  PAYER_OPTIONS,
  joinPayer,
  payerCardLabel,
  splitPayer,
  type PayerKind,
} from '@/utils/fundsChannel'
import {
  formatManualLineAux,
  summarizeManualLines,
  type ManualVoucherLineView,
} from '@/utils/manualVoucher'

interface VoucherRow extends VoucherRowLike {}

export interface ResolvedActionEvent {
  actionId: string
  status: string
  result?: Record<string, unknown> | null
}

const props = defineProps<{
  action: AgentActionItem
}>()

const emit = defineEmits<{
  (e: 'resolved', detail?: ResolvedActionEvent): void
}>()

function resolveRouter() {
  try {
    return useRouter()
  } catch {
    return null
  }
}

function resolveViewStore() {
  try {
    return useWorkspaceViewStore()
  } catch {
    return null
  }
}

const router = resolveRouter()
const viewStore = resolveViewStore()
const isBossView = computed(() => viewStore?.isBoss ?? true)
const message = useMessage()
const authStore = useAuthStore()
const mappingReady = ref(false)
const busy = reactive({ approving: false, rejecting: false })
const local = reactive({
  status: props.action.status,
  result: props.action.result,
})

watch(
  () => props.action,
  (action) => {
    local.status = action.status
    local.result = action.result
  },
  { deep: true },
)

const payload = computed(() => props.action.payload || {})
const isCompanySetup = computed(() => props.action.actionType === 'propose_company_setup')
const isManualVoucher = computed(() => props.action.actionType === 'propose_manual_voucher')
const isClosingBundle = computed(() => props.action.actionType === 'propose_closing_bundle')
const isBatch = computed(
  () =>
    !isCompanySetup.value &&
    !isManualVoucher.value &&
    !isClosingBundle.value &&
    Array.isArray(payload.value.items) &&
    payload.value.items.length > 0,
)
const isBankStatementBatch = computed(
  () =>
    isBatch.value &&
    (payload.value.items as VoucherRow[]).some(
      (item) => item.sourceType === 'bank_statement' || Boolean(item.statementId),
    ),
)
const isMatch = computed(() => props.action.actionType === 'propose_match')
const isAccrual = computed(() => props.action.actionType === 'propose_accrual')
const closingBinding = computed(() => props.action.closingBinding || null)
const statusText = computed(() =>
  local.status === 'approved' && closingBinding.value
    ? '已执行'
    : STATUS_TAG[local.status]?.text || local.status,
)

// ── 主体建账信息确认卡 ──────────────────────────────────────────
const rawEntityType = String(payload.value.type || '有限责任公司')
const rawStartDate = String(payload.value.startDate || '').trim()
const normalizedStartMonth = monthOf(rawStartDate)
const normalizedStartDate = normalizedStartMonth
  ? monthFirstDay(normalizedStartMonth)
  : `${currentMonthString()}-01`
const legacyStartDateNotice =
  rawStartDate && rawStartDate !== normalizedStartDate
    ? `原建议日期为 ${rawStartDate}，已按 ${formatStartMonth(normalizedStartDate)} 起账；确认后保存为 ${normalizedStartDate}。`
    : ''
const companyForm = reactive({
  onboardingType: (payload.value.onboardingType === 'migration' ? 'migration' : 'new') as
    | 'new'
    | 'migration',
  name: String(payload.value.name || ''),
  taxId: String(payload.value.taxId || ''),
  type: rawEntityType,
  taxpayerType: String(payload.value.taxpayerType || '小规模纳税人'),
  startDate: normalizedStartDate,
  incorporationDate: String(payload.value.incorporationDate || ''),
  industry: String(payload.value.industry || ''),
  vatFilingCycle: String(payload.value.vatFilingCycle || 'quarter'),
  auditCollectionConfirmed: String(payload.value.taxCollectionMethod || '') === 'audit',
})

const ONBOARDING_OPTIONS = [
  { label: '从零开始记账 · 没有旧账', value: 'new' },
  { label: '接续旧账 · 从代账/软件迁入', value: 'migration' },
]
const ENTITY_TYPE_OPTIONS = [
  { label: '有限责任公司', value: '有限责任公司' },
  { label: '个人独资企业', value: '个人独资企业' },
  { label: '个体工商户', value: '个体工商户' },
]
const TAXPAYER_OPTIONS = [
  { label: '小规模纳税人', value: '小规模纳税人' },
  { label: '一般纳税人', value: '一般纳税人' },
]

const matchData = computed(() => ({
  statement: (payload.value.statement || {}) as Record<string, unknown>,
  entries: (payload.value.entries || []) as Record<string, unknown>[],
}))
const accrualData = computed(() => ({
  kind: String(payload.value.kind || ''),
  month: String(payload.value.month || ''),
  preview: (payload.value.preview || {}) as Record<string, unknown>,
}))
const isAssetClosure = computed(() => isAccrual.value && accrualData.value.kind === 'asset_closure')
const accrualKindText = computed(() => {
  if (accrualData.value.kind === 'depreciation') return '折旧计提'
  if (accrualData.value.kind === 'asset_closure') return '资产处理'
  return '工资计提'
})
interface AssetClosureCard {
  name: string
  originalValue: number
  categoryName?: string
  usefulLifeMonths?: number
}
interface AssetClosureDue {
  period: string
  amount: number
  count: number
}
interface AssetClosureBlocked {
  name?: string
  period?: string
  reason: string
}

const assetClosureData = computed(() => {
  const preview = (payload.value.preview || {}) as Record<string, unknown>
  const fixed = (preview.fixedAssets || {}) as Record<string, unknown>
  const intangible = (preview.intangibles || {}) as Record<string, unknown>
  return {
    fixedCards: (fixed.missingCards || []) as AssetClosureCard[],
    fixedDue: (fixed.dueDepreciation || []) as AssetClosureDue[],
    fixedBlocked: (fixed.blockedItems || []) as AssetClosureBlocked[],
    intangibleCards: (intangible.missingCards || []) as AssetClosureCard[],
    intangibleDue: (intangible.dueAmortization || []) as AssetClosureDue[],
    intangibleBlocked: (intangible.blockedItems || []) as AssetClosureBlocked[],
  }
})
const runFixedDepreciation = computed(() => Boolean(payload.value.runFixedDepreciation))
const runIntangibleAmortization = computed(() => Boolean(payload.value.runIntangibleAmortization))

// 批量清单：可勾选排除、可改分类
const rows = reactive<{ row: VoucherRow; include: boolean; editedCategory: string }[]>([])
if (isBatch.value) {
  for (const raw of payload.value.items as VoucherRow[]) {
    rows.push({ row: raw, include: true, editedCategory: String(raw.category ?? '') })
  }
}
// 单笔模式：分类同样可改
const singleEditedCategory = reactive({ value: '' })
if (!isBatch.value) {
  singleEditedCategory.value = String(payload.value.category ?? '')
}

// ── 付款方（公司对公 / 老板垫付 / 员工垫付）──────────────────────
// 老板固定一项、不绑员工档案；员工从在职员工里选人。is_owner=1 的人不进
// 员工列表——否则同一笔垫付会落到「员工往来」而不是「其他应付款-股东」。
const payer = reactive<{ kind: PayerKind; employeeName: string }>({
  kind: 'company_account',
  employeeName: '',
})
if (!isBatch.value) {
  const initialPayer = splitPayer(payload.value.payer)
  const note = String(props.action.evidence?.note || '')
  const isCrossPeriodSettlement =
    String(payload.value.direction) === 'income' &&
    (note.includes('待到账') || note.includes('挂应收') || /202\d-\d{2}-\d{2}\s*到账/.test(note))
  if (initialPayer.kind === 'company_account' && isCrossPeriodSettlement) {
    payer.kind = 'receivable'
  } else {
    payer.kind = initialPayer.kind
  }
  payer.employeeName = initialPayer.employeeName
}

const isIncome = computed(() => String(payload.value.direction) === 'income')
const manualVoucherLines = computed<ManualVoucherLineView[]>(() => {
  if (!isManualVoucher.value || !Array.isArray(payload.value.lines)) return []
  return (payload.value.lines as Array<Record<string, unknown>>).map((line) => ({
    direction: line.direction === 'credit' ? 'credit' : 'debit',
    accountCode: String(line.accountCode || ''),
    accountName: line.accountName ? String(line.accountName) : undefined,
    amount: (line.amount as string | number) ?? 0,
    auxiliary:
      line.auxiliary && typeof line.auxiliary === 'object'
        ? (line.auxiliary as Record<string, string | null | undefined>)
        : undefined,
  }))
})
const manualVoucherSummary = computed(() => summarizeManualLines(manualVoucherLines.value))
const cardBadges = computed(() => {
  const badges: Array<{ text: string; type: 'info' | 'warning' | 'default' | 'success' }> = []
  if (isManualVoucher.value) {
    badges.push({ text: '调账凭证', type: 'info' })
  }
  if (isClosingBundle.value && !closingBinding.value) {
    badges.push({ text: '月度结账包', type: 'info' })
    const bundleMonth = String(payload.value.month || '').trim()
    if (bundleMonth) badges.push({ text: bundleMonth, type: 'default' })
  }
  if (closingBinding.value) {
    badges.push({
      text: `结账快照 · ${closingBinding.value.month}`,
      type: 'info',
    })
  }
  const note = String(props.action.evidence?.note || '')
  if (
    note.includes('未开票') ||
    note.includes('no_invoice') ||
    payload.value.billingStatus === 'unbilled'
  ) {
    badges.push({ text: '未开票收入', type: 'info' })
  }
  if (payer.kind === 'receivable') {
    badges.push({ text: '待流水核销', type: 'warning' })
  }
  if (isBankStatementBatch.value) {
    badges.push({ text: '银行流水原始金额', type: 'info' })
  }
  return badges
})

const employeeState = usePayeeEmployees()
const employeeLoading = employeeState.loading

const employeeOptions = computed(() => employeeState.options(payer.employeeName))

// ── 辅助核算（日常记一笔单卡可选挂接：往来单位 / 部门 / 项目 / 职员） ──
const aux = reactive<{
  partner_id: string | null
  department_id: string | null
  project_id: string | null
  employee_id: string | null
}>({
  partner_id: (payload.value.partner_id as string) || null,
  department_id: (payload.value.department_id as string) || null,
  project_id: (payload.value.project_id as string) || null,
  employee_id: (payload.value.employee_id as string) || null,
})
const showAuxFields = ref(
  Boolean(aux.partner_id || aux.department_id || aux.project_id || aux.employee_id),
)
const auxLoaded = ref(false)
const auxCatalog = ref<AuxiliaryOptions>({
  partners: [],
  departments: [],
  projects: [],
  employees: [],
})

async function ensureAuxCatalog() {
  if (auxLoaded.value) return
  try {
    const data = await getAuxiliaryOptions('', 100)
    auxCatalog.value = {
      partners: data.partners || [],
      departments: data.departments || [],
      projects: data.projects || [],
      employees: data.employees || [],
    }
    auxLoaded.value = true
  } catch {
    // 档案加载失败不阻塞确认记账
  }
}

function toggleAuxFields() {
  showAuxFields.value = !showAuxFields.value
  if (showAuxFields.value) void ensureAuxCatalog()
}

if (showAuxFields.value && local.status === 'pending' && !isBatch.value && !isClosingBundle.value && !isMatch.value && !isAccrual.value && !isCompanySetup.value && !isManualVoucher.value) {
  void ensureAuxCatalog()
}

// ── 月度结账修复包（propose_closing_bundle） ─────────────────────
const bundleItems = computed<ClosingBundleItemLike[]>(() =>
  isClosingBundle.value && Array.isArray(payload.value.items)
    ? (payload.value.items as ClosingBundleItemLike[])
    : [],
)
const bundleIncludes = reactive<boolean[]>([])

watch(
  () => [props.action.id, bundleItems.value.length] as const,
  ([, len]) => {
    bundleIncludes.splice(0, bundleIncludes.length, ...Array.from({ length: len }, () => true))
  },
  { immediate: true },
)

const bundleIncludedCount = computed(() => bundleIncludes.filter(Boolean).length)
const bundleExcludedIndexes = computed(() =>
  bundleIncludes.map((inc, idx) => (inc ? -1 : idx)).filter((idx) => idx >= 0),
)
const bundleSections = computed(() => groupClosingBundleItems(bundleItems.value))
const bundleResultByIndex = computed(() => {
  const map = new Map<number, Record<string, unknown>>()
  const items = (local.result as Record<string, unknown> | null)?.items
  if (!Array.isArray(items)) return map
  items.forEach((it, pos) => {
    if (!it || typeof it !== 'object') return
    const rec = it as Record<string, unknown>
    const idx = typeof rec.index === 'number' ? rec.index : pos
    map.set(idx, rec)
  })
  return map
})
const bundleSummary = computed(() => summarizeClosingBundleResult(local.result))

function bundleRowDotStatus(index: number): string {
  const res = bundleResultByIndex.value.get(index)
  if (!res) return bundleIncludes[index] === false ? 'excluded' : 'pending'
  if (res.status === 'applied') return 'booked'
  if (res.status === 'excluded') return 'excluded'
  if (res.status === 'failed') return 'failed'
  return 'pending'
}

function bundleRowResultText(index: number): string {
  const res = bundleResultByIndex.value.get(index)
  if (!res) return ''
  if (res.status === 'applied') return `已执行 ${(res.voucherRef as string) || ''}`.trim()
  if (res.status === 'excluded') return '已跳过'
  if (res.status === 'failed') return `失败：${String(res.error || '执行出错')}`
  return ''
}

async function approveBundle() {
  if (bundleIncludedCount.value === 0) {
    message.warning('请至少保留 1 项修复操作')
    return
  }
  const excludeIndexes = bundleExcludedIndexes.value
  await doApprove(excludeIndexes.length ? { excludeIndexes } : undefined)
}

const auxPartnerOptions = computed(() =>
  auxCatalog.value.partners.map((item) => ({ label: `${item.code} ${item.name}`, value: item.id })),
)
const auxDepartmentOptions = computed(() =>
  auxCatalog.value.departments.map((item) => ({ label: item.name, value: item.id })),
)
const auxProjectOptions = computed(() =>
  auxCatalog.value.projects.map((item) => ({ label: `${item.code} ${item.name}`, value: item.id })),
)
const auxEmployeeOptions = computed(() =>
  auxCatalog.value.employees.map((item) => ({
    label: item.department ? `${item.name} · ${item.department}` : item.name,
    value: item.id,
  })),
)

function onPayerKindChange(kind: PayerKind) {
  if (kind === 'employee_personal') {
    void employeeState.ensure()
    return
  }
  payer.employeeName = ''
}

watch(() => payer.kind, onPayerKindChange, { immediate: true })

const DIRECTION_TEXT: Record<string, string> = {
  income: '收入',
  expense: '支出',
  owner_transfer: '老板投入',
}
const STATUS_TAG: Record<string, { text: string; type: 'info' | 'success' | 'default' | 'warning' }> = {
  pending: { text: '待确认', type: 'warning' },
  approved: { text: '已记录', type: 'success' },
  rejected: { text: '已放弃', type: 'default' },
  expired: { text: '已过期', type: 'default' },
}

function amountText(v: unknown) {
  const amount = Number(v ?? 0)
  return amount.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}
function rowAmount(row: VoucherRow) {
  const amount = Number(row.amount ?? 0)
  const sign = row.direction === 'owner_transfer' ? (amount >= 0 ? '+' : '−') : row.direction === 'income' ? '+' : '−'
  return `${sign}¥ ${amountText(Math.abs(amount))}`
}

function rowDotStatus(index: number) {
  if (local.status === 'rejected' || local.status === 'expired') return 'excluded'
  return String(batchResults.value?.[index]?.status || 'pending')
}

const includedIndexes = computed(() =>
  rows.map((r, i) => (r.include ? i : -1)).filter((i) => i >= 0),
)

onMounted(() => {
  if (isBatch.value && local.status === 'pending') {
    void loadAccountMapping().finally(() => {
      mappingReady.value = true
    })
  }
})

function batchHeading(row: VoucherRow) {
  return formatBatchRowHeading(row)
}

function batchDirectionTag(direction?: string): string {
  if (direction === 'income') return '收入'
  if (direction === 'owner_transfer') return '调拨'
  return '支出'
}

function categoryOptionsFor(item: { row: VoucherRow; editedCategory: string }) {
  void mappingReady.value
  return buildBatchCategoryOptions(
    getAccountMappingItems(),
    item.row.direction,
    item.editedCategory || item.row.category,
  )
}

function rowAccountPreview(item: { row: VoucherRow; editedCategory: string }) {
  void mappingReady.value
  const cat = String(item.editedCategory || item.row.category || '').trim()
  if (!cat) return { accountLabel: '', plainHint: '' }
  const account = accountForCategory(cat)
  return {
    accountLabel: formatAccountPreviewLabel(cat, account),
    plainHint: categoryPlainHint(cat),
  }
}

const batchClosingMonth = computed(() =>
  resolveBatchClosingMonth(
    rows.map((r) => r.row),
    closingBinding.value?.month,
  ),
)

function goToClosingWizard() {
  if (!router?.push) return
  const query: Record<string, string> = { step: '2' }
  if (batchClosingMonth.value) query.month = batchClosingMonth.value
  void router.push({ path: '/closing-wizard', query })
}

function goToVoucherDetail(entryId: unknown) {
  const id = String(entryId || '').trim()
  if (!id || !router?.push) return
  void router.push(`/vouchers/${id}`)
}

async function doApprove(opts: Parameters<typeof approveAgentAction>[1] = {}) {
  busy.approving = true
  try {
    const resp = await approveAgentAction(props.action.id, opts)
    local.status = 'approved'
    local.result = resp.result || null
    if (isCompanySetup.value && resp.result) {
      const r = resp.result as Record<string, unknown>
      if (r.accessToken) {
        authStore.token = String(r.accessToken)
        localStorage.setItem('auth_token', String(r.accessToken))
      }
      await authStore.fetchProfile().catch(() => {})
      message.success(r.switchedFromDemo ? '已创建正式账套并完成切换！' : '主体建账信息已保存！')
    }
    emit('resolved', {
      actionId: props.action.id,
      status: local.status,
      result: (local.result as Record<string, unknown> | null) ?? null,
    })
  } catch (err) {
    if (guideStartDate(err)) return
    const detail = (err as any)?.response?.data?.detail
    if (detail?.code === 'CLOSING_SNAPSHOT_STALE') {
      local.status = 'expired'
      local.result = detail as Record<string, unknown>
      emit('resolved', {
        actionId: props.action.id,
        status: local.status,
        result: (local.result as Record<string, unknown> | null) ?? null,
      })
    }
    message.error(accountingErrorText(err))
  } finally {
    busy.approving = false
  }
}

async function approveSingle() {
  if (isCompanySetup.value) {
    if (!companyForm.name.trim()) {
      message.warning('请填写公司全称')
      return
    }
    // 与「新增主体」表单同口径：税号是申报与报表报送的必填项，建账时就要填全。
    const rawTaxId = companyForm.taxId.trim().toUpperCase()
    if (!rawTaxId) {
      message.warning('请填写统一社会信用代码')
      return
    }
    if (!/^[0-9A-Z]{15}$|^[0-9A-Z]{17}$|^[0-9A-Z]{18}$|^[0-9A-Z]{20}$/.test(rawTaxId)) {
      message.warning('统一社会信用代码格式不正确（15/17/18/20 位字母数字）')
      return
    }
    const startIssue = assessBookStartMonth({
      startDate: companyForm.startDate,
      incorporationDate: companyForm.incorporationDate,
      onboardingType: companyForm.onboardingType,
    })
    if (startIssue?.level === 'block') {
      message.warning(startIssue.message)
      return
    }
    if (companyForm.type !== '有限责任公司' && !companyForm.auditCollectionConfirmed) {
      message.warning('请确认本主体为查账征收（定期定额/核定征收暂不适用）')
      return
    }
    return doApprove({
      edits: {
        '0': {
          onboardingType: companyForm.onboardingType,
          name: companyForm.name.trim(),
          taxId: rawTaxId,
          type: companyForm.type,
          taxpayerType: companyForm.taxpayerType,
          startDate: companyForm.startDate,
          incorporationDate: companyForm.incorporationDate.trim(),
          industry: companyForm.industry.trim(),
          vatFilingCycle: companyForm.vatFilingCycle,
          ...(companyForm.type !== '有限责任公司' ? { taxCollectionMethod: 'audit' } : {}),
        },
      },
    })
  }
  if (isMatch.value || isAccrual.value) return doApprove()
  if (isManualVoucher.value) {
    if (!(await guardBackfill({}, [String(payload.value.occurDate || '')]))) return
    await doApprove({})
    return
  }
  if (payer.kind === 'employee_personal' && !payer.employeeName.trim()) {
    message.warning('请选择垫付的员工，或改为老板垫付')
    return
  }
  const edits: Record<string, Record<string, string>> = {}
  const edit: Record<string, string> = {}
  if (singleEditedCategory.value && singleEditedCategory.value !== payload.value.category) {
    edit.category = singleEditedCategory.value
  }
  const nextPayer = joinPayer(payer.kind, payer.employeeName)
  if (nextPayer !== String(payload.value.payer || 'company_account')) {
    edit.payer = nextPayer
  }
  for (const key of ['partner_id', 'department_id', 'project_id', 'employee_id'] as const) {
    if (aux[key]) edit[key] = aux[key]!
  }
  if (Object.keys(edit).length) edits['0'] = edit
  const opts = Object.keys(edits).length ? { edits } : {}
  if (!(await guardBackfill(opts, [String(payload.value.occurDate || '')]))) return
  await doApprove(opts)
}

async function approveBatch() {
  const excludeIndexes = rows.map((r, i) => (r.include ? -1 : i)).filter((i) => i >= 0)
  if (excludeIndexes.length === rows.length) {
    message.warning('请至少保留一笔，或直接放弃整单')
    return
  }
  const edits: Record<string, { category?: string }> = {}
  rows.forEach((r, i) => {
    if (r.include && r.editedCategory && r.editedCategory !== r.row.category) {
      edits[String(i)] = { category: r.editedCategory }
    }
  })
  const opts = {
    excludeIndexes: excludeIndexes.length ? excludeIndexes : undefined,
    edits: Object.keys(edits).length ? edits : undefined,
  }
  const dates = rows.filter((r) => r.include).map((r) => String(r.row.occurDate || ''))
  if (!(await guardBackfill(opts, dates))) return
  await doApprove(opts)
}

// ── 跨期补记确认 ──────────────────────────────────────────────
// 单据所属期间已关账时，后端默认抛 PERIOD_CLOSED。这里先预判、再让用户
// 明确选「补记到 X 月」并填原因，最后带 allowBackfill 重新提交。
const backfill = reactive({
  show: false,
  businessPeriod: '',
  targetPeriod: '',
  crossQuarter: false,
  reason: '',
  pending: null as Parameters<typeof approveAgentAction>[1] | null,
})

async function guardBackfill(
  opts: Parameters<typeof approveAgentAction>[1],
  dates: string[],
): Promise<boolean> {
  const unique = [...new Set(dates.map((d) => String(d).slice(0, 10)).filter(Boolean))]
  for (const day of unique) {
    let target
    try {
      target = await getBackfillTarget(day)
    } catch {
      continue // 预判失败不阻塞正常入账，后端仍会做最终校验
    }
    if (!target?.needsBackfill) continue
    if (!target.canBackfill) {
      message.error(
        `${day} 属于 ${target.businessPeriod || day.slice(0, 7)}，该年度已结账，不能补记。` +
          '请由财税人员按以前年度应扣未扣支出做专项申报，或在「结账 → 导出清单」中下载底稿。',
        { duration: 8000 },
      )
      return false
    }
    backfill.pending = opts
    backfill.businessPeriod = target.businessPeriod || day.slice(0, 7)
    backfill.targetPeriod = target.targetPeriod || ''
    backfill.crossQuarter = !!target.crossQuarter
    backfill.reason = ''
    backfill.show = true
    return false
  }
  return true
}

async function confirmBackfill() {
  const reason = backfill.reason.trim()
  if (!reason) {
    message.warning('请填写补记原因，它会写进跨期补记台账')
    return
  }
  const opts = { ...(backfill.pending || {}), allowBackfill: true, backfillReason: reason }
  backfill.show = false
  await doApprove(opts)
}

async function reject() {
  busy.rejecting = true
  try {
    await rejectAgentAction(props.action.id)
    local.status = 'rejected'
    emit('resolved', {
      actionId: props.action.id,
      status: local.status,
      result: (local.result as Record<string, unknown> | null) ?? null,
    })
  } catch (err) {
    message.error(accountingErrorText(err))
  } finally {
    busy.rejecting = false
  }
}

// 批量结果按行展示
const batchResults = computed(() => {
  const items = (local.result as Record<string, unknown> | null)?.items
  return Array.isArray(items) ? (items as Record<string, unknown>[]) : null
})
// 来源图片归档失败不回滚已入账凭证，但必须在结果卡片上明确提示
const imageArchiveWarnings = computed(() => {
  const warnings = (local.result as Record<string, unknown> | null)?.imageArchiveWarnings
  return Array.isArray(warnings) && warnings.length ? warnings.map(String).join('；') : ''
})
function resultLine(r: Record<string, unknown>): string {
  if (r.status === 'booked') return `已入账 ${(r.voucherRef as string) || ''}`.trim()
  if (r.status === 'excluded') return '已排除'
  if (r.status === 'failed') return `失败：${(r.error as string) || ''}`
  return ''
}

function summarizeAccrualResult(result: unknown): string {
  const accrual = (result as Record<string, unknown>)?.accrual as Record<string, unknown> | undefined
  const summary = (accrual?.summary || {}) as Record<string, unknown>
  const parts: string[] = []
  for (const key of ['processed_count', 'processedCount', 'booked_count', 'total_depreciation', 'total']) {
    if (summary[key] != null) parts.push(`${key}: ${summary[key]}`)
  }
  const text = parts.length ? `计提完成（${parts.join('，')}）` : '计提已执行'
  return text
}

function summarizeAssetClosureResult(result: unknown): string {
  const closure = (result as Record<string, unknown>)?.assetClosure as Record<string, unknown> | undefined
  if (!closure) return '资产处理已完成'
  const fixedCards = Array.isArray(closure.fixedCards) ? closure.fixedCards.length : 0
  const intangibleCards = Array.isArray(closure.intangibleCards) ? closure.intangibleCards.length : 0
  const fixedDep = closure.fixedDepreciation as Record<string, unknown> | null | undefined
  const intangibleAmt = closure.intangibleAmortization as Record<string, unknown> | null | undefined
  const parts = [
    fixedCards ? `固定资产卡 ${fixedCards} 张` : '',
    intangibleCards ? `无形资产卡 ${intangibleCards} 张` : '',
    fixedDep?.processedCount ? `固定资产折旧 ${fixedDep.processedCount} 期` : '',
    intangibleAmt?.processedCount ? `无形资产摊销 ${intangibleAmt.processedCount} 期` : '',
  ].filter(Boolean)
  return parts.length ? `资产处理完成：${parts.join('，')}` : '资产处理已完成'
}

const approveText = computed(() => {
  if (isCompanySetup.value) return payload.value.isFromDemo ? '确认创建正式账套' : '确认保存建账信息'
  if (isManualVoucher.value) return '确认入账'
  if (isMatch.value) return '确认对账'
  if (isAssetClosure.value) return '确认处理'
  if (isAccrual.value) return '确认计提'
  if (isClosingBundle.value) return `确认执行（${bundleIncludedCount.value} 项）`
  if (isBatch.value) return rows.length === 1 ? '确认入账' : `确认记录（${includedIndexes.value.length} 笔）`
  return '确认记录'
})
</script>

<template>
  <div class="agent-action-card" :class="local.status">
    <div class="card-head">
      <span class="card-title">
        {{
          isCompanySetup
            ? companyForm.onboardingType === 'migration'
              ? '代账/旧账迁入 · 主体建账确认'
              : '新公司从零记账 · 主体建账确认'
            : isMatch
              ? '银行流水对账建议'
              : isAccrual
                ? `${accrualKindText}（${accrualData.month}）`
                : isManualVoucher
                  ? action.title || '科目调账凭证'
                  : isClosingBundle
                    ? action.title || `月度结账修复包（${bundleItems.length} 项）`
                    : isBatch
                      ? formatBatchCardTitle((payload.items as VoucherRow[]).length, isBankStatementBatch)
                      : action.title || '记账草稿'
        }}
      </span>
      <div class="card-head-tags">
        <NTag
          v-for="b in cardBadges"
          :key="b.text"
          size="small"
          :type="b.type"
          :bordered="false"
        >
          {{ b.text }}
        </NTag>
        <NTag size="small" :type="STATUS_TAG[local.status]?.type || 'default'" :bordered="false">
          {{
            local.status === 'approved' && isCompanySetup
              ? '已建账'
              : statusText
          }}
        </NTag>
      </div>
    </div>

    <!-- 主体建账信息确认卡 -->
    <template v-if="isCompanySetup">
      <div class="card-fields setup-fields">
        <div class="field field-span-2">
          <span class="field-label">建账场景</span>
          <NSelect
            v-if="local.status === 'pending'"
            v-model:value="companyForm.onboardingType"
            :options="ONBOARDING_OPTIONS"
            size="tiny"
          />
          <span v-else class="field-value">
            {{ companyForm.onboardingType === 'migration' ? '接续旧账' : '从零开始记账' }}
          </span>
        </div>
        <div class="field">
          <span class="field-label">开始记账月份</span>
          <BookStartMonthField
            v-if="local.status === 'pending'"
            v-model:start-date="companyForm.startDate"
            :onboarding-type="companyForm.onboardingType"
            :incorporation-date="companyForm.incorporationDate"
            compact
            size="small"
          />
          <span v-else class="field-value">{{ formatStartMonth(companyForm.startDate) || '—' }}</span>
          <div
            v-if="legacyStartDateNotice && local.status === 'pending' && companyForm.startDate === normalizedStartDate"
            class="field-beta-hint"
          >
            {{ legacyStartDateNotice }}
          </div>
        </div>
        <div class="field">
          <span class="field-label">公司成立日期（选填）</span>
          <NInput
            v-if="local.status === 'pending'"
            v-model:value="companyForm.incorporationDate"
            size="tiny"
            placeholder="营业执照日期 YYYY-MM-DD"
          />
          <span v-else class="field-value">{{ companyForm.incorporationDate || '—' }}</span>
        </div>
        <div class="field field-span-2">
          <span class="field-label">公司全称（必填）</span>
          <NInput
            v-if="local.status === 'pending'"
            v-model:value="companyForm.name"
            size="tiny"
            placeholder="营业执照上的完整名称"
          />
          <span v-else class="field-value">{{ companyForm.name }}</span>
        </div>
        <div class="field">
          <span class="field-label">统一社会信用代码（必填）</span>
          <NInput
            v-if="local.status === 'pending'"
            v-model:value="companyForm.taxId"
            size="tiny"
            maxlength="20"
            placeholder="15/17/18/20 位字母数字"
          />
          <span v-else class="field-value">{{ companyForm.taxId || '暂未填' }}</span>
        </div>
        <div class="field">
          <span class="field-label">主体类型</span>
          <template v-if="local.status === 'pending'">
            <NSelect
              v-model:value="companyForm.type"
              :options="ENTITY_TYPE_OPTIONS"
              size="tiny"
              @update:value="companyForm.auditCollectionConfirmed = false"
            />
            <div v-if="companyForm.type !== '有限责任公司'" class="field-beta-hint">
              <NCheckbox v-model:checked="companyForm.auditCollectionConfirmed" size="small">
                已确认本主体为查账征收（非定期定额/核定征收）
              </NCheckbox>
              <div style="margin-top: 2px">可在电子税务局 → 税费种认定查看征收方式</div>
            </div>
          </template>
          <span v-else class="field-value">{{ companyForm.type }}</span>
        </div>
        <div class="field">
          <span class="field-label">纳税人身份</span>
          <NSelect
            v-if="local.status === 'pending'"
            v-model:value="companyForm.taxpayerType"
            :options="TAXPAYER_OPTIONS"
            size="tiny"
          />
          <span v-else class="field-value">{{ companyForm.taxpayerType }}</span>
        </div>
        <div class="field">
          <span class="field-label">所属行业</span>
          <NInput
            v-if="local.status === 'pending'"
            v-model:value="companyForm.industry"
            size="tiny"
            placeholder="如：软件和信息技术服务"
          />
          <span v-else class="field-value">{{ companyForm.industry || '—' }}</span>
        </div>
      </div>
      <div class="card-result" v-if="local.status === 'approved'">
        {{
          (local.result as any)?.switchedFromDemo
            ? '正式账套已创建并切换生效 ✓'
            : '主体建账信息已更新 ✓'
        }}
      </div>
    </template>

    <!-- 期初余额导入确认卡 -->
    <!-- 对账建议 -->
    <template v-else-if="isMatch">
      <div class="match-block">
        <div class="match-row">
          <span class="match-side">流水</span>
          <span class="match-main">
            {{ matchData.statement.description || '—' }}
            <span class="muted">{{ matchData.statement.date }}</span>
          </span>
          <span class="row-amount">¥ {{ amountText(matchData.statement.amount) }}</span>
        </div>
        <div class="match-row" v-for="(e, i) in matchData.entries" :key="i">
          <span class="match-side">账目</span>
          <span class="match-main">{{ e.title || e.id }}</span>
          <span class="row-amount is-income">¥ {{ amountText(e.amount) }}</span>
        </div>
      </div>
      <div class="card-result" v-if="local.status === 'approved'">
        {{ (local.result as any)?.match?.status === 'matched' ? '已对账 ✓' : '已处理' }}
      </div>
    </template>

    <!-- 资产处理确认 -->
    <template v-else-if="isAssetClosure">
      <div class="card-fields">
        <div class="field">
          <span class="field-label">处理月份</span>
          <span class="field-value">{{ accrualData.month }}</span>
        </div>
      </div>

      <div v-if="assetClosureData.fixedCards.length" class="match-block">
        <div class="match-row">
          <span class="match-side">固定资产</span>
          <span class="match-main">将建立 {{ assetClosureData.fixedCards.length }} 张资产卡</span>
        </div>
        <div v-for="(card, i) in assetClosureData.fixedCards" :key="`fa-${i}`" class="match-row">
          <span class="match-side" />
          <span class="match-main">
            {{ card.name }}
            <span class="muted">{{ card.categoryName }} · {{ card.usefulLifeMonths }} 个月</span>
          </span>
          <span class="row-amount">¥ {{ amountText(card.originalValue) }}</span>
        </div>
      </div>

      <div v-if="assetClosureData.intangibleCards.length" class="match-block">
        <div class="match-row">
          <span class="match-side">无形资产</span>
          <span class="match-main">将建立 {{ assetClosureData.intangibleCards.length }} 张资产卡</span>
        </div>
        <div v-for="(card, i) in assetClosureData.intangibleCards" :key="`ia-${i}`" class="match-row">
          <span class="match-side" />
          <span class="match-main">
            {{ card.name }}
            <span class="muted">{{ card.categoryName }} · {{ card.usefulLifeMonths }} 个月</span>
          </span>
          <span class="row-amount">¥ {{ amountText(card.originalValue) }}</span>
        </div>
      </div>

      <div v-if="runFixedDepreciation && assetClosureData.fixedDue.length" class="match-block">
        <div class="match-row">
          <span class="match-side">折旧</span>
          <span class="match-main">将补提 {{ assetClosureData.fixedDue.length }} 个期间</span>
        </div>
        <div v-for="item in assetClosureData.fixedDue" :key="`fd-${item.period}`" class="match-row">
          <span class="match-side" />
          <span class="match-main">{{ item.period }} · {{ item.count }} 项</span>
          <span class="row-amount">¥ {{ amountText(item.amount) }}</span>
        </div>
      </div>

      <div v-if="runIntangibleAmortization && assetClosureData.intangibleDue.length" class="match-block">
        <div class="match-row">
          <span class="match-side">摊销</span>
          <span class="match-main">将补提 {{ assetClosureData.intangibleDue.length }} 个期间</span>
        </div>
        <div v-for="item in assetClosureData.intangibleDue" :key="`id-${item.period}`" class="match-row">
          <span class="match-side" />
          <span class="match-main">{{ item.period }} · {{ item.count }} 项</span>
          <span class="row-amount">¥ {{ amountText(item.amount) }}</span>
        </div>
      </div>

      <div
        v-if="assetClosureData.fixedBlocked.length || assetClosureData.intangibleBlocked.length"
        class="card-evidence"
      >
        <div>以下项目暂不能处理：</div>
        <div
          v-for="(item, i) in [...assetClosureData.fixedBlocked, ...assetClosureData.intangibleBlocked]"
          :key="`blocked-${i}`"
        >
          · {{ item.name || item.period }}：{{ item.reason }}
        </div>
      </div>

      <div class="card-result" v-if="local.status === 'approved' && local.result">
        {{ summarizeAssetClosureResult(local.result) }}
      </div>
    </template>

    <!-- 计提确认 -->
    <template v-else-if="isAccrual">
      <div class="card-fields">
        <div class="field">
          <span class="field-label">计提类型</span>
          <span class="field-value">{{ accrualKindText }}</span>
        </div>
        <div class="field">
          <span class="field-label">月份</span>
          <span class="field-value">{{ accrualData.month }}</span>
        </div>
        <div class="field" v-if="accrualData.kind === 'depreciation'">
          <span class="field-label">待计提</span>
          <span class="field-value amount">
            {{ accrualData.preview.pendingCount ?? 0 }} 项 / ¥ {{ amountText(accrualData.preview.pendingTotal ?? 0) }}
          </span>
        </div>
        <div class="field" v-else>
          <span class="field-label">工资表</span>
          <span class="field-value">{{ accrualData.preview.message || (accrualData.preview.sheetExists ? '已创建' : '未创建') }}</span>
        </div>
      </div>
      <div class="card-result" v-if="local.status === 'approved' && local.result">
        {{ summarizeAccrualResult(local.result) }}
      </div>
    </template>

    <!-- 手工调账 / 科目重分类分录卡 -->
    <template v-else-if="isManualVoucher">
      <div class="card-fields">
        <div class="field">
          <span class="field-label">记账日期</span>
          <span class="field-value">{{ payload.occurDate || '—' }}</span>
        </div>
        <div class="field">
          <span class="field-label">凭证金额</span>
          <span class="field-value amount">¥ {{ amountText(payload.amount) }}</span>
        </div>
        <div class="field">
          <span class="field-label">调账原因</span>
          <span class="field-value" :title="String(payload.reason || '')">{{ payload.reason || '—' }}</span>
        </div>
      </div>

      <div class="manual-lines">
        <div
          v-for="(line, idx) in manualVoucherLines"
          :key="`${line.direction}-${line.accountCode}-${idx}`"
          class="manual-line-row"
        >
          <span class="manual-dir-tag" :class="line.direction === 'debit' ? 'is-debit' : 'is-credit'">
            {{ line.direction === 'debit' ? '借' : '贷' }}
          </span>
          <div class="manual-acct-col">
            <span class="manual-acct-name">
              {{ line.accountCode }} {{ line.accountName || '' }}
            </span>
            <span
              v-for="auxLabel in formatManualLineAux(line.auxiliary)"
              :key="auxLabel"
              class="manual-aux-chip"
            >
              {{ auxLabel }}
            </span>
          </div>
          <span class="manual-line-amount">¥ {{ amountText(line.amount) }}</span>
        </div>
        <div class="manual-balance-bar">
          <span>
            借方合计 ¥ {{ amountText(manualVoucherSummary.debitCents / 100) }} ·
            贷方合计 ¥ {{ amountText(manualVoucherSummary.creditCents / 100) }}
          </span>
          <span :class="manualVoucherSummary.isBalanced ? 'balance-ok' : 'balance-warn'">
            {{ manualVoucherSummary.isBalanced ? '借贷平衡' : '借贷未平衡' }}
          </span>
        </div>
      </div>

      <p v-if="local.status === 'pending'" class="manual-hint">
        如需修改日期或分录，请先放弃后告知 AI 调整，或在「记账凭证 → 科目重分类」录入。
      </p>
    </template>

    <!-- 月度结账修复包 -->
    <div v-else-if="isClosingBundle" class="bundle-sections">
      <p v-if="payload.note && payload.note !== action.evidence?.note" class="bundle-note">
        {{ String(payload.note) }}
      </p>
      <div v-for="section in bundleSections" :key="section.op" class="bundle-section">
        <div class="bundle-section-head">
          <span class="bundle-section-title">{{ section.label }}</span>
          <NTag size="tiny" :bordered="false" type="info">{{ section.items.length }} 项</NTag>
        </div>
        <div
          v-for="{ index, item } in section.items"
          :key="`${section.op}-${index}`"
          class="bundle-row"
          :class="{ 'is-excluded': bundleIncludes[index] === false }"
        >
          <div class="bundle-row-head">
            <NCheckbox
              v-if="local.status === 'pending'"
              v-model:checked="bundleIncludes[index]"
              size="small"
            />
            <span v-else class="row-dot" :class="bundleRowDotStatus(index)" />
            <span
              class="bundle-row-title"
              :title="formatClosingBundleRowHeadline(item).primary"
            >
              {{ formatClosingBundleRowHeadline(item).primary }}
            </span>
            <span
              v-if="formatClosingBundleRowHeadline(item).amountText"
              class="row-amount bundle-row-amount"
              :class="item.direction === 'income' ? 'is-income' : ''"
            >
              {{ formatClosingBundleRowHeadline(item).amountText }}
            </span>
          </div>
          <div
            v-if="item.date || formatClosingBundleRowHeadline(item).secondary"
            class="bundle-row-sub"
            :class="{ 'no-checkbox': local.status !== 'pending' }"
          >
            <span v-if="item.date" class="bundle-row-date">{{ item.date }}</span>
            <span
              v-if="formatClosingBundleRowHeadline(item).secondary"
              class="bundle-row-memo"
              :title="formatClosingBundleRowHeadline(item).secondary"
            >
              {{ formatClosingBundleRowHeadline(item).secondary }}
            </span>
          </div>
          <div
            v-if="item.reason"
            class="bundle-row-reason"
            :class="{ 'no-checkbox': local.status !== 'pending' }"
          >
            {{ item.reason }}
          </div>
          <div
            v-if="item.previewLines && item.previewLines.length"
            class="bundle-preview-lines"
            :class="{ 'no-checkbox': local.status !== 'pending' }"
          >
            <span
              v-for="(line, li) in item.previewLines"
              :key="li"
              class="bundle-preview-line"
            >
              {{ formatClosingBundlePreviewLine(line, isBossView) }}
            </span>
          </div>
          <div
            v-if="item.balanceWarning || item.futureNote || bundleRowResultText(index)"
            class="bundle-row-meta"
            :class="{ 'no-checkbox': local.status !== 'pending' }"
          >
            <span v-if="item.balanceWarning" class="bundle-warning">
              <i class="ri-alert-line"></i> {{ item.balanceWarning }}
            </span>
            <span v-if="item.futureNote" class="bundle-future-note">{{ item.futureNote }}</span>
            <span v-if="bundleRowResultText(index)" class="bundle-row-status">
              {{ bundleRowResultText(index) }}
            </span>
          </div>
        </div>
      </div>
    </div>

    <!-- 批量清单 -->
    <div v-else-if="isBatch" class="batch-list">
      <div v-for="(r, i) in rows" :key="i" class="batch-row">
        <div class="row-head">
          <NCheckbox
            v-if="local.status === 'pending' && rows.length > 1"
            v-model:checked="r.include"
            size="small"
          />
          <span v-else class="row-dot" :class="rowDotStatus(i)" />
          <span
            class="row-dir-tag"
            :class="
              r.row.direction === 'income'
                ? 'is-income'
                : r.row.direction === 'owner_transfer'
                  ? 'is-transfer'
                  : 'is-expense'
            "
          >
            {{ batchDirectionTag(r.row.direction) }}
          </span>
          <span
            class="row-title-wrap"
            :title="batchHeading(r.row).rawTooltip || batchHeading(r.row).primary"
          >
            <span class="row-title">{{ batchHeading(r.row).primary }}</span>
            <span v-if="batchHeading(r.row).secondary" class="row-subtitle">
              · {{ batchHeading(r.row).secondary }}
            </span>
          </span>
          <span class="row-amount" :class="r.row.direction === 'income' ? 'is-income' : ''">
            {{ rowAmount(r.row) }}
          </span>
        </div>
        <div class="row-fields" :class="{ 'no-checkbox': !(local.status === 'pending' && rows.length > 1) }">
          <NSelect
            v-if="local.status === 'pending'"
            v-model:value="r.editedCategory"
            :options="categoryOptionsFor(r)"
            filterable
            tag
            size="tiny"
            placeholder="选择分类"
            class="row-category-select"
          />
          <span v-else class="row-field">
            {{ (batchResults?.[i]?.category as string) || r.row.category }}
          </span>
          <span class="row-field muted" v-if="r.row.occurDate">{{ r.row.occurDate }}</span>
          <span class="row-field muted" v-if="r.row.payer">{{ payerCardLabel(r.row.payer) }}</span>
          <span class="row-result" v-if="batchResults && batchResults[i]">
            {{ resultLine(batchResults[i]) }}
          </span>
        </div>
        <div
          v-if="
            rowAccountPreview(r).accountLabel ||
            (isBossView && rowAccountPreview(r).plainHint) ||
            r.row.note
          "
          class="row-preview"
          :class="{ 'no-checkbox': !(local.status === 'pending' && rows.length > 1) }"
        >
          <span
            v-if="isBossView && rowAccountPreview(r).plainHint"
            class="row-preview-plain"
          >
            {{ rowAccountPreview(r).plainHint }}
          </span>
          <span v-if="rowAccountPreview(r).accountLabel" class="row-preview-acct">
            {{ isBossView ? '科目：' : '映射科目：' }}{{ rowAccountPreview(r).accountLabel }}
          </span>
          <span v-if="r.row.note" class="row-preview-note">{{ r.row.note }}</span>
        </div>
      </div>
    </div>

    <!-- 单笔草稿 -->
    <template v-else>
      <div class="card-fields">
        <div class="field">
          <span class="field-label">方向</span>
          <span class="field-value" :class="String(payload.direction) === 'income' ? 'is-income' : ''">
            {{ DIRECTION_TEXT[String(payload.direction)] || payload.direction || '—' }}
          </span>
        </div>
        <div class="field">
          <span class="field-label">金额</span>
          <span class="field-value amount">¥ {{ amountText(payload.amount) }}</span>
        </div>
        <div class="field">
          <span class="field-label">分类（可修改）</span>
          <NInput
            v-if="local.status === 'pending'"
            v-model:value="singleEditedCategory.value"
            size="tiny"
            placeholder="分类"
          />
          <span v-else class="field-value">{{ payload.category || '—' }}</span>
        </div>
        <div class="field">
          <span class="field-label">日期</span>
          <span class="field-value">{{ payload.occurDate || '—' }}</span>
        </div>
        <div class="field field-payer">
          <span class="field-label">{{ isIncome ? '结算方式' : '付款方' }}</span>
          <template v-if="local.status === 'pending'">
            <NSelect
              v-model:value="payer.kind"
              :options="isIncome ? INCOME_PAYER_OPTIONS : PAYER_OPTIONS"
              size="tiny"
            />
            <NSelect
              v-if="payer.kind === 'employee_personal'"
              v-model:value="payer.employeeName"
              :options="employeeOptions"
              size="tiny"
              filterable
              clearable
              :loading="employeeLoading"
              placeholder="选择垫付员工"
              class="employee-select"
            />
          </template>
          <span v-else class="field-value">{{ payerCardLabel(payload.payer) }}</span>
        </div>
        <div class="field" v-if="payload.merchant">
          <span class="field-label">对方</span>
          <span class="field-value">{{ payload.merchant }}</span>
        </div>
      </div>

      <div v-if="local.status === 'pending'" class="aux-section">
        <button type="button" class="aux-toggle-btn" @click="toggleAuxFields">
          <i :class="showAuxFields ? 'ri-arrow-up-s-line' : 'ri-price-tag-3-line'" />
          <span>{{ showAuxFields ? '收起辅助核算' : '挂接辅助核算（往来 / 部门 / 项目 / 职员）' }}</span>
        </button>
        <div v-if="showAuxFields" class="aux-grid">
          <NSelect v-model:value="aux.partner_id" :options="auxPartnerOptions" size="tiny" clearable filterable placeholder="往来单位（可选）" />
          <NSelect v-model:value="aux.department_id" :options="auxDepartmentOptions" size="tiny" clearable filterable placeholder="部门（可选）" />
          <NSelect v-model:value="aux.project_id" :options="auxProjectOptions" size="tiny" clearable filterable placeholder="项目（可选）" />
          <NSelect v-model:value="aux.employee_id" :options="auxEmployeeOptions" size="tiny" clearable filterable placeholder="职员（可选）" />
        </div>
      </div>
    </template>

    <div class="card-evidence" v-if="action.evidence?.note">
      {{ action.evidence.note }}
    </div>

    <div class="card-result" v-if="local.status === 'approved' && isManualVoucher && local.result">
      <template v-if="(local.result as Record<string, unknown>).voucherStatus === 'pending_review'">
        已生成待复核调账凭证（等待复核过账）
      </template>
      <template v-else>
        已记入账簿，凭证号 {{ (local.result as Record<string, unknown>).voucherRef || '—' }}
      </template>
      <button
        v-if="router && (local.result as Record<string, unknown>).entryId"
        type="button"
        class="field-beta-link"
        style="margin-left: 8px;"
        @click="goToVoucherDetail((local.result as Record<string, unknown>).entryId)"
      >
        查看凭证
      </button>
    </div>
    <div class="card-result" v-else-if="local.status === 'approved' && isClosingBundle">
      {{ bundleSummary.text }}
    </div>
    <div class="card-result" v-else-if="local.status === 'approved' && !isBatch && !isClosingBundle && !isMatch && !isAccrual && !isCompanySetup && local.result">
      已记入账簿，凭证号 {{ (local.result as Record<string, unknown>).voucherRef || '—' }}
      <span v-if="payer.kind === 'receivable'" class="muted" style="margin-left: 6px;">
        （已挂入应收账款，后续导入银行流水时直接对账核销）
      </span>
    </div>
    <div class="card-result rejected" v-if="local.status === 'rejected'">
      {{
        isBankStatementBatch
          ? '该待确认动作已放弃，没有执行任何写入；银行流水保持原状态。'
          : '该待确认动作已放弃，没有执行任何记账。'
      }}
    </div>
    <div class="card-result rejected" v-else-if="local.status === 'expired'">
      {{
        closingBinding
          ? '结账数据已变化，此修复动作已过期；请重新运行结账检查后再发起，本次没有执行任何写入。'
          : '清单已过期，没有执行记账。'
      }}
    </div>
    <div class="card-result" v-else-if="local.status === 'approved' && isBatch && !batchResults?.some((r) => r.status === 'booked')">
      未入账任何一笔
    </div>
    <div class="card-result warning" v-if="local.status === 'approved' && imageArchiveWarnings">
      {{ imageArchiveWarnings }}
    </div>

    <div class="card-actions" v-if="local.status === 'pending'">
      <div class="card-actions-left">
        <NButton
          v-if="isBankStatementBatch && router"
          size="small"
          text
          type="primary"
          @click="goToClosingWizard"
        >
          去月度结账核对
          <template #icon><i class="ri-arrow-right-line" /></template>
        </NButton>
      </div>
      <div class="card-actions-right">
        <NButton size="small" quaternary :disabled="busy.approving" @click="reject">
          放弃
        </NButton>
        <NButton
          size="small"
          type="primary"
          :loading="busy.approving"
          :disabled="(isCompanySetup && companyForm.type !== '有限责任公司' && !companyForm.auditCollectionConfirmed) || (isClosingBundle && bundleIncludedCount === 0)"
          @click="isClosingBundle ? approveBundle() : isBatch ? approveBatch() : approveSingle()"
        >
          {{ approveText }}
        </NButton>
      </div>
    </div>

    <NModal
      v-model:show="backfill.show"
      preset="card"
      title="这笔业务要补记到下个月"
      style="max-width: 460px;"
      :mask-closable="false"
    >
      <div class="backfill-copy">
        <p>
          <strong>{{ backfill.businessPeriod }}</strong> 已经关账，这笔业务将按
          <strong>{{ backfill.targetPeriod }}</strong> 记账（原始单据日期不变）。
        </p>
        <p class="muted">
          依据《小企业会计准则》第 88 条，差错在发现当期更正，不追溯调整已关账月份。
        </p>
        <p v-if="backfill.crossQuarter" class="backfill-warn">
          注意：这次补记跨越季度，会同时影响两个季度的所得税预缴；小规模纳税人的
          季度 30 万免税判断也可能因此变化。
        </p>
      </div>
      <NInput
        v-model:value="backfill.reason"
        type="textarea"
        placeholder="补记原因（必填，例如：8 月发票 9 月才收到）"
        :autosize="{ minRows: 2, maxRows: 4 }"
      />
      <template #footer>
        <div class="backfill-actions">
          <NButton size="small" quaternary @click="backfill.show = false">取消</NButton>
          <NButton size="small" type="primary" @click="confirmBackfill">确认补记到 {{ backfill.targetPeriod }}</NButton>
        </div>
      </template>
    </NModal>
  </div>
</template>

<style scoped>
.agent-action-card {
  border: 1px solid var(--solo-border, #dde3ea);
  border-left: 3px solid var(--solo-primary, #1747b0);
  border-radius: var(--solo-radius, 8px);
  padding: 11px 13px;
  background: var(--solo-bg-card, #ffffff);
  font-size: 13px;
  transition: all 0.2s ease;
  min-width: 0;
  max-width: 100%;
  box-sizing: border-box;
}
.agent-action-card.approved {
  border-left-color: var(--solo-income, #0f7354);
  background: var(--solo-income-bg);
}
.agent-action-card.rejected {
  border-left-color: var(--solo-text-muted, #636e7c);
  opacity: 0.8;
}
.card-head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
}
.card-head-tags {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}
.card-title {
  flex: 1 1 200px;
  min-width: 0;
  line-height: 1.4;
  font-weight: 600;
  color: var(--solo-text-primary, #182230);
}
.card-fields {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 6px 12px;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.field-label {
  font-size: 11px;
  color: var(--solo-text-muted, #636e7c);
}
.field-value {
  color: var(--solo-text-primary, #182230);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.field-value.amount {
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.field-value.is-income,
.row-amount.is-income {
  color: var(--solo-income, #0f7354);
}

/* 付款方：选「员工垫付」时级联出员工名单，两个选择器竖排 */
.field-payer {
  gap: 4px;
}
.employee-select {
  margin-top: 2px;
}

/* 批量清单 */
.batch-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 300px;
  overflow-y: auto;
}
.batch-row {
  border: 1px solid var(--solo-border, #dde3ea);
  border-radius: var(--solo-radius, 4px);
  padding: 6px 8px;
  background: var(--solo-bg-page, #f6f7f9);
}
.row-head {
  display: flex;
  align-items: center;
  gap: 8px;
}
.row-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--solo-primary, #1747b0);
  flex-shrink: 0;
}
.row-dot.booked {
  background: var(--solo-income, #0f7354);
}
.row-dot.pending {
  background: var(--solo-primary, #1747b0);
}
.row-dot.excluded {
  background: var(--solo-text-muted, #636e7c);
}
.row-dot.failed {
  background: var(--solo-expense, #bd3d3d);
}
.row-title-wrap {
  display: flex;
  align-items: baseline;
  gap: 4px;
  flex: 1;
  min-width: 0;
  overflow: hidden;
}
.row-title {
  color: var(--solo-text-primary);
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.row-subtitle {
  color: var(--solo-text-muted);
  font-size: 12px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.row-dir-tag {
  flex-shrink: 0;
  padding: 1px 6px;
  border-radius: var(--solo-radius-sm);
  font-size: 11px;
  font-weight: 600;
}
.row-dir-tag.is-income {
  background: var(--solo-income-bg);
  color: var(--solo-income);
}
.row-dir-tag.is-expense {
  background: var(--solo-expense-bg);
  color: var(--solo-expense);
}
.row-dir-tag.is-transfer {
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
}
.row-amount {
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  flex-shrink: 0;
}
.row-fields {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 6px;
  padding-left: 24px;
  flex-wrap: wrap;
}
.row-fields.no-checkbox {
  padding-left: 16px;
}
.row-category-select {
  width: 170px;
}
.row-preview {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 4px 10px;
  margin-top: 5px;
  padding-left: 24px;
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--solo-text-secondary);
}
.row-preview.no-checkbox {
  padding-left: 16px;
}
.row-preview-plain {
  color: var(--solo-text-secondary);
}
.row-preview-acct {
  color: var(--solo-text-muted);
  font-variant-numeric: tabular-nums;
}
.row-preview-note {
  color: var(--solo-text-muted);
}
.row-field {
  font-size: 12px;
  color: var(--solo-text-primary, #182230);
}
.row-field.muted {
  color: var(--solo-text-muted, #636e7c);
}
.row-result {
  font-size: 12px;
  color: var(--solo-income, #0f7354);
}

.card-evidence {
  margin-top: 8px;
  font-size: 12px;
  color: var(--solo-text-muted, #636e7c);
}
.card-result {
  margin-top: 8px;
  font-size: 12px;
  color: var(--solo-income, #0f7354);
}
.card-result.rejected {
  color: var(--solo-text-muted, #636e7c);
}
.card-result.warning {
  color: var(--solo-warning, #a05c10);
}
.card-actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: 10px;
}
.card-actions-left,
.card-actions-right {
  display: flex;
  align-items: center;
  gap: 8px;
}

/* 对账建议 */
.match-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.match-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.match-side {
  flex-shrink: 0;
  font-size: 11px;
  color: var(--solo-text-muted);
  border: 1px solid var(--solo-border, #dde3ea);
  border-radius: 4px;
  padding: 1px 6px;
}
.match-main {
  flex: 1;
  color: var(--solo-text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.muted {
  color: var(--solo-text-muted);
  font-size: 12px;
}

.backfill-copy {
  margin-bottom: 10px;
  font-size: 13px;
  line-height: 1.7;
}

.backfill-copy p {
  margin: 0 0 6px;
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

.field-span-2 {
  grid-column: span 2;
}
.aux-section {
  margin-top: 8px;
}
.aux-toggle-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 0;
  border: none;
  background: transparent;
  font-size: 12px;
  color: var(--solo-primary);
  cursor: pointer;
}
.aux-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px 8px;
  margin-top: 6px;
}
.field-beta-hint {
  margin-top: 4px;
  font-size: 11px;
  line-height: 1.4;
  color: var(--solo-text-muted);
}
.field-beta-link {
  display: inline;
  padding: 0;
  border: none;
  background: transparent;
  font-size: inherit;
  color: var(--solo-primary);
  cursor: pointer;
}
.field-beta-link:hover {
  text-decoration: underline;
}
.manual-lines {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 8px;
  padding: 8px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius);
  background: var(--solo-bg-page);
}
.manual-line-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.manual-dir-tag {
  flex-shrink: 0;
  padding: 1px 6px;
  border-radius: var(--solo-radius-sm);
  font-size: 11px;
  font-weight: 600;
}
.manual-dir-tag.is-debit {
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
}
.manual-dir-tag.is-credit {
  background: var(--solo-income-bg);
  color: var(--solo-income);
}
.manual-acct-col {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 6px;
  flex: 1;
  min-width: 0;
}
.manual-acct-name {
  font-size: 12.5px;
  color: var(--solo-text-primary);
}
.manual-aux-chip {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: var(--solo-radius-sm);
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-card);
  color: var(--solo-text-secondary);
}
.manual-line-amount {
  flex-shrink: 0;
  font-size: 12.5px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  color: var(--solo-text-primary);
}
.manual-balance-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding-top: 6px;
  border-top: 1px dashed var(--solo-border);
  font-size: 11.5px;
  font-variant-numeric: tabular-nums;
  color: var(--solo-text-muted);
}
.balance-ok {
  color: var(--solo-income);
  font-weight: 600;
}
.balance-warn {
  color: var(--solo-expense);
  font-weight: 600;
}
.manual-hint {
  margin: 6px 0 0;
  font-size: 11.5px;
  color: var(--solo-text-muted);
}

/* 月度结账修复包 */
.bundle-sections {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.bundle-note {
  margin: 0;
  padding: 6px 10px;
  border-radius: var(--solo-radius-sm);
  background: var(--solo-bg-blue-soft);
  color: var(--solo-text-secondary);
  font-size: 12px;
  line-height: 1.5;
}
.bundle-section {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.bundle-section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.bundle-section-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--solo-text-secondary);
}
.bundle-row {
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius);
  padding: 9px 11px;
  background: var(--solo-bg-page);
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}
.bundle-row.is-excluded {
  opacity: 0.6;
}
.bundle-row-head {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  min-width: 0;
}
.bundle-row-title {
  flex: 1;
  min-width: 0;
  color: var(--solo-text-primary);
  font-weight: 600;
  line-height: 1.45;
  word-break: break-word;
}
.bundle-row-amount {
  flex-shrink: 0;
  white-space: nowrap;
  font-size: 13.5px;
}
.bundle-row-sub {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  padding-left: 24px;
  font-size: 11.5px;
  color: var(--solo-text-muted);
}
.bundle-row-date {
  flex-shrink: 0;
  font-variant-numeric: tabular-nums;
}
.bundle-row-memo {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.bundle-row-reason,
.bundle-row-meta {
  padding-left: 24px;
  font-size: 12px;
  line-height: 1.55;
  word-break: break-word;
}
.bundle-row-sub.no-checkbox,
.bundle-row-reason.no-checkbox,
.bundle-row-meta.no-checkbox {
  padding-left: 16px;
}
.bundle-row-reason {
  color: var(--solo-text-secondary);
}
.bundle-preview-lines {
  display: flex;
  flex-direction: column;
  gap: 3px;
  margin-top: 2px;
  margin-left: 24px;
  padding: 6px 9px;
  border-radius: var(--solo-radius-sm);
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  font-size: 12px;
  line-height: 1.5;
  color: var(--solo-text-primary);
}
.bundle-preview-lines.no-checkbox {
  margin-left: 16px;
}
.bundle-preview-line {
  font-variant-numeric: tabular-nums;
}
.bundle-row-meta {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
}
.bundle-warning {
  color: var(--solo-expense);
  font-weight: 500;
}
.bundle-future-note {
  padding: 4px 8px;
  border-radius: var(--solo-radius-sm);
  background: var(--solo-bg-blue-soft);
  color: var(--solo-text-secondary);
  font-size: 11.5px;
}
.bundle-row-status {
  color: var(--solo-primary);
  font-weight: 500;
}
</style>
