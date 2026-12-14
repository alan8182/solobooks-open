<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { ref, computed, onMounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NAlert, NCard, NButton, NTag, NSpace, NInput, NInputNumber, NSelect, NDatePicker, NSwitch, useMessage, NModal, NForm, NFormItem, NDivider, NTooltip } from 'naive-ui'
import { useEntryStore } from '@/stores/entry'
import { useAuthStore } from '@/stores/auth'
import { useWorkspaceViewStore } from '@/stores/workspaceView'
import { moneyPresentation, generateVoucherLines, normalizeVoucherLines } from '@/utils/accounting'
import { toCents } from '@/utils/aggregation'
import { formatMoney, formatDate } from '@/utils/format'
import { getCategoriesByDirection } from '@/utils/constants'
import { getEntryNaturePresentation } from '@/utils/entryNature'
import { isIndividualBusinessType } from '@/utils/entityTerms'
import { payerDisplayLabel, joinPayer, splitPayer, type PayerKind } from '@/utils/fundsChannel'
import { usePayeeEmployees } from '@/composables/usePayeeEmployees'
import { reportErrorToast } from '@/utils/errorPresenter'
import type { Entry } from '@/api/types'
import { getRdExpenseTypes, getRdProjects } from '@/api/rd'
import type { RdExpenseTypeOption, RdProject } from '@/api/types'
import { getLedgerAccounts, type LedgerAccountOption } from '@/api/ledger'
import { assignEntryAuxiliary, getAuxiliaryOptions, type AuxiliaryItem } from '@/api/auxiliary'
import { formatAuxiliaryLineText } from '@/utils/auxiliary'
import { INVOICE_REVERSAL_RELEASE_NOTICE, manualReversalReleasesInvoice } from '@/utils/voucherList'
import {
  adjustEntryVoucherLines,
  approveEntry,
  correctEntryCategory,
  getPostingOptions,
  postEntry,
  reverseEntry,
  submitEntryForReview,
  type PostingOptions,
  type VoucherLineAdjustment,
} from '@/api/accounting'

const route = useRoute()
const router = useRouter()
const message = useMessage()
const entryStore = useEntryStore()
const authStore = useAuthStore()
const viewStore = useWorkspaceViewStore()
const isIndividualBusiness = computed(() => isIndividualBusinessType(authStore.currentCompany?.type))
const togglingMixedUse = ref(false)

const entry = ref<Entry | null>(null)
const loading = ref(true)
// 待办"报销入账"直达：?edit=1&focus=payer 自动进入编辑态
const editing = ref(String(route.query.edit || '') === '1')
const showDeleteConfirm = ref(false)
const deleting = ref(false)
const showReverseConfirm = ref(false)
const reversing = ref(false)
const reverseForm = ref({ reason: '', reversalDate: null as number | null })
const showCorrectCategory = ref(false)
const correctingCategory = ref(false)
const correctCategoryValue = ref('')
const correctCategoryReason = ref('')
const showPostConfirm = ref(false)
const posting = ref(false)
const postingOptions = ref<PostingOptions | null>(null)
const isPendingReview = computed(() => voucherStatus.value === 'pending_review')
const needsSubmitReview = computed(() => !!postingOptions.value?.canSubmit && !postingOptions.value.canPost)
const showManualPostAction = computed(() => needsSubmitReview.value || isPendingReview.value)
const postingLabel = computed(() => needsSubmitReview.value ? '提交复核' : isPendingReview.value ? '复核并过账' : '确认过账')

const returnTarget = computed(() => {
  const from = route.query.from
  if (typeof from === 'string' && from.startsWith('/')) return from
  return ''
})

const backLabel = computed(() => {
  if (returnTarget.value.includes('closing-wizard')) return '返回结账向导'
  if (returnTarget.value.includes('vouchers')) return '返回记账凭证'
  return '返回'
})

function handleBack() {
  if (returnTarget.value) {
    router.push(returnTarget.value)
    return
  }
  if (window.history.length > 1) {
    router.back()
    return
  }
  router.push('/vouchers')
}
async function confirmPost() {
  if (!entry.value || posting.value) return
  posting.value = true
  try {
    const submitting = needsSubmitReview.value
    const result = await (submitting ? submitEntryForReview(entry.value.id) : isPendingReview.value ? approveEntry(entry.value.id) : postEntry(entry.value.id))
    entry.value = result.entry
    showPostConfirm.value = false
    message.success(submitting ? '已提交复核，请由有权限的复核人处理' : `已过账，凭证号：${result.entry.voucherRef || ''}`)
    try {
      postingOptions.value = await getPostingOptions(entry.value.id)
      await entryStore.fetchEntries()
    } catch {
      postingOptions.value = null
      message.warning('处理已完成，刷新列表失败，请刷新页面查看最新状态')
    }
  } catch (err) {
    reportErrorToast(message, err, '过账失败，请核对权限、凭证及期间状态')
  } finally {
    posting.value = false
  }
}

const voucherStatus = computed(() => String(entry.value?.voucherStatus || ''))
const settlementOriginalIds = computed<string[]>(() => entry.value?.originalEntryIds || [])
const settlementBankId = computed<string>(() => entry.value?.linkedStatementId || '')
const isPosted = computed(() => voucherStatus.value === 'posted')
const isReversed = computed(() => voucherStatus.value === 'reversed')
const isReversalEntry = computed(() =>
  String(entry.value?.entryType || (entry.value as any)?.entry_type || '') === 'reversal'
  || Boolean((entry.value as any)?.isReversal)
  || Boolean((entry.value as any)?.reversalOf),
)

const saving = ref(false)
const rdProjects = ref<RdProject[]>([])
const rdExpenseTypes = ref<RdExpenseTypeOption[]>([])

// Edit form
const editForm = ref({
  title: '',
  amount: 0,
  category: '',
  direction: '',
  payer: '',
  billingStatus: '',
  paymentDate: null as string | null,
})

const auxCatalog = ref<{
  partners: AuxiliaryItem[]
  departments: AuxiliaryItem[]
  projects: AuxiliaryItem[]
  employees: AuxiliaryItem[]
}>({ partners: [], departments: [], projects: [], employees: [] })
const auxLoaded = ref(false)
const auxForm = ref<{
  partner_id: string | null
  department_id: string | null
  project_id: string | null
  employee_id: string | null
}>({ partner_id: null, department_id: null, project_id: null, employee_id: null })
const savedAux = ref({ ...auxForm.value })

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

function syncAuxFromEntry(target: Entry | null) {
  const lines = (target?.voucherLines || {}) as Record<string, any>
  const allLines = [...(lines.debit || []), ...(lines.credit || [])]
  const pick = (key: string) => {
    const hit = allLines.find((line: any) => line?.auxiliary?.[key])
    return hit ? String(hit.auxiliary[key]) : null
  }
  const initial = {
    partner_id: pick('partner_id'),
    department_id: pick('department_id'),
    project_id: pick('project_id'),
    employee_id: pick('employee_id'),
  }
  auxForm.value = { ...initial }
  savedAux.value = { ...initial }
}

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
    // 加载失败不阻塞单据编辑
  }
}

const directionOptions = [
  { label: '收入', value: 'income' },
  { label: '支出', value: 'expense' },
  { label: '资本与往来', value: 'owner_transfer' },
]

const payerOptions = [
  { label: '老板个人垫付', value: 'boss_personal' },
  { label: '员工个人垫付', value: 'employee_personal' },
  { label: '公司对公账户', value: 'company_account' },
]

// 员工垫付必须落到具体的人：payer 仍是标准串 employee_personal:<姓名>（后端 payer
// 是自由字符串），下拉拆成「类型 + 姓名」两段，保存时再拼回去。
const payerEmployees = usePayeeEmployees()
const payerKind = computed<PayerKind>({
  get: () => splitPayer(editForm.value.payer).kind,
  set: (kind) => {
    const pendingName = kind === 'employee_personal' ? splitPayer(editForm.value.payer).employeeName : ''
    editForm.value.payer = joinPayer(kind, pendingName)
    if (kind === 'employee_personal') void payerEmployees.ensure()
  },
})
const payerEmployeeName = computed<string>({
  get: () => splitPayer(editForm.value.payer).employeeName,
  set: (name) => {
    editForm.value.payer = joinPayer('employee_personal', name || '')
  },
})
const payerEmployeeOptions = computed(() => payerEmployees.options(payerEmployeeName.value))
const payerEmployeesLoading = payerEmployees.loading

/** 只读展示：个人垫付要显示到人，公司账户仍按资金渠道口径（含微信待结算） */
function payerLabel(record: Entry) {
  const { kind, employeeName } = splitPayer(record.payer)
  if (kind === 'employee_personal') return employeeName ? `员工垫付 · ${employeeName}` : '员工垫付'
  if (kind === 'boss_personal') return '股东个人'
  return payerDisplayLabel(record.payer, record.voucherLines)
}

const billingOptions = [
  { label: '有发票', value: 'has_invoice' },
  { label: '有收据', value: 'has_receipt' },
  { label: '无票据', value: 'no_document' },
  { label: '已对账', value: 'reconciled' },
]

const categoryOptions = computed(() =>
  getCategoriesByDirection(editForm.value.direction || entry.value?.direction || 'expense')
    .map(c => ({ label: c, value: c }))
)

const voucherLines = computed(() => {
  if (!entry.value) return []
  const storedLines = normalizeVoucherLines(entry.value.voucherLines)
  if (storedLines.length > 0) return storedLines
  return generateVoucherLines({
    type: entry.value.direction as 'income' | 'expense' | 'owner_transfer',
    amount: entry.value.amount,
    category: entry.value.category || '',
    payer: entry.value.payer || 'company_account',
  })
})

const totalVoucherDebit = computed(() =>
  voucherLines.value.filter((l) => l.side === 'debit').reduce((s, l) => s + l.amount, 0),
)

const totalVoucherCredit = computed(() =>
  voucherLines.value.filter((l) => l.side === 'credit').reduce((s, l) => s + l.amount, 0),
)
const voucherBalanced = computed(() =>
  voucherLines.value.length > 0
  && Math.abs(totalVoucherDebit.value - totalVoucherCredit.value) < 0.005,
)
const hasVatPayableLine = computed(() =>
  voucherLines.value.some(line => line.code === '2221026' && line.side === 'credit' && line.amount > 0),
)
const rdVoucherLines = computed(() => voucherLines.value.filter(line => line.rdDetail))

// ── 人工调整分录（会计纠错）────────────────────────────────────────────────
// 系统按「方向 + 分类 + 付款方式」生成分录，规则偶有记错科目。这里让会计在
// 过账前直接改科目/方向/金额，后端再复核平衡、金额与末级科目。
interface VoucherDraftLine {
  direction: 'debit' | 'credit'
  accountCode: string
  amount: number
  partnerId: string | null
  partnerName: string
  otherAuxiliary: Record<string, unknown>
}

const editingVoucher = ref(false)
const adjusting = ref(false)
const adjustReason = ref('')
const voucherDraft = ref<VoucherDraftLine[]>([])
const showResetVoucherConfirm = ref(false)
const ledgerAccounts = ref<LedgerAccountOption[]>([])
const loadingAccounts = ref(false)

const isManuallyAdjusted = computed(() => !!entry.value?.voucherManuallyAdjusted)
const showOverwriteVoucherConfirm = ref(false)
// 「改交易」的哪些字段会触发按规则重算分录（与后端 financial_fields 对齐）
const editTouchesVoucher = computed(() => {
  const base = entry.value
  if (!base) return false
  return toCents(Number(editForm.value.amount || 0)) !== toCents(Number(base.amount || 0))
    || editForm.value.direction !== base.direction
    || editForm.value.category !== (base.category || '')
    || (editForm.value.payer || 'company_account') !== (base.payer || 'company_account')
})
const editOverwritesVoucher = computed(() => isManuallyAdjusted.value && editTouchesVoucher.value)
const isSystemVoucher = computed(() =>
  ['opening', 'closing', 'reversal'].includes(String(entry.value?.entryType || ''))
)
// 老板视图不出现会计术语；已过账/已冲销/系统凭证/银行结算凭证都不允许直接改分录
const canAdjustVoucher = computed(() =>
  !viewStore.isBoss
  && voucherLines.value.length > 0
  && !isPosted.value
  && !isReversed.value
  && !settlementBankId.value
  && !isSystemVoucher.value
)
const accountOptions = computed(() =>
  ledgerAccounts.value
    // 只给末级科目：容器科目（1221/2211/2221）本身不允许记账
    .filter(item => item.isLeaf)
    .map(item => ({ label: `${item.code} ${item.name}`, value: item.code, name: item.name }))
)

const accountInfoMap = computed(() => {
  const map = new Map<string, LedgerAccountOption>()
  for (const item of ledgerAccounts.value) map.set(item.code, item)
  return map
})

function accountSupportsPartner(code: string): boolean {
  if (!code) return false
  const info = accountInfoMap.value.get(code)
  return Boolean(info?.auxiliaryKinds?.includes('partner'))
}

function partnerOptionsForLine(line: VoucherDraftLine) {
  const base = auxPartnerOptions.value
  if (line.partnerId && !base.some(opt => opt.value === line.partnerId)) {
    return [{ label: line.partnerName || line.partnerId, value: line.partnerId }, ...base]
  }
  return base
}

function handleDraftAccountChange(line: VoucherDraftLine, code: string) {
  line.accountCode = code
  if (!accountSupportsPartner(code)) {
    line.partnerId = null
    line.partnerName = ''
  }
}

/** 分为单位的整数还原成金额文本（避免裸浮点参与展示比较）。 */
function centsText(cents: number): string {
  return formatMoney(Number((cents / 100).toFixed(2)))
}

const draftDebitCents = computed(() =>
  voucherDraft.value.filter(l => l.direction === 'debit').reduce((sum, l) => sum + toCents(l.amount || 0), 0)
)
const draftCreditCents = computed(() =>
  voucherDraft.value.filter(l => l.direction === 'credit').reduce((sum, l) => sum + toCents(l.amount || 0), 0)
)
const draftDiffCents = computed(() => draftDebitCents.value - draftCreditCents.value)
const draftTradeAmountCents = computed(() => toCents(Number(entry.value?.amount || 0)))
const draftBalanced = computed(() => voucherDraft.value.length >= 2 && draftDiffCents.value === 0)
// 借方合计必须仍是这笔交易的金额：改科目不能顺带改交易
const draftAmountMatches = computed(() => draftDebitCents.value === draftTradeAmountCents.value)
const draftLinesComplete = computed(() =>
  voucherDraft.value.every(line => line.accountCode && toCents(line.amount || 0) > 0)
)
const canSaveVoucherDraft = computed(() =>
  draftBalanced.value && draftAmountMatches.value && draftLinesComplete.value
)

async function ensureLedgerAccounts() {
  if (ledgerAccounts.value.length > 0 || loadingAccounts.value) return
  loadingAccounts.value = true
  try {
    const data = await getLedgerAccounts()
    ledgerAccounts.value = data.accounts || []
  } catch (err) {
    reportErrorToast(message, err, '读取科目表失败，请稍后重试')
  } finally {
    loadingAccounts.value = false
  }
}

async function startAdjustVoucher() {
  if (!canAdjustVoucher.value) return
  await Promise.all([ensureLedgerAccounts(), ensureAuxCatalog()])
  voucherDraft.value = voucherLines.value.map((line) => {
    const rawAux = (line.auxiliary && typeof line.auxiliary === 'object') ? { ...line.auxiliary } : {}
    const partnerId = rawAux.partner_id ? String(rawAux.partner_id) : null
    const partnerName = rawAux.partner_name ? String(rawAux.partner_name) : ''
    delete rawAux.partner_id
    delete rawAux.partner_name
    return {
      direction: line.side,
      accountCode: line.code,
      amount: line.amount,
      partnerId,
      partnerName,
      otherAuxiliary: rawAux,
    }
  })
  adjustReason.value = ''
  editingVoucher.value = true
}

function cancelAdjustVoucher() {
  editingVoucher.value = false
  voucherDraft.value = []
  adjustReason.value = ''
}

function addDraftLine(direction: 'debit' | 'credit') {
  voucherDraft.value.push({
    direction,
    accountCode: '',
    amount: 0,
    partnerId: null,
    partnerName: '',
    otherAuxiliary: {},
  })
}

function removeDraftLine(index: number) {
  if (voucherDraft.value.length <= 2) {
    message.warning('分录至少保留一借一贷两行')
    return
  }
  voucherDraft.value.splice(index, 1)
}

async function saveVoucherAdjustment() {
  if (!entry.value || adjusting.value) return
  if (!canSaveVoucherDraft.value) {
    message.warning(
      draftBalanced.value && !draftAmountMatches.value
        ? `借方合计需等于交易金额 ${formatMoney(entry.value.amount)}`
        : '请先让借贷平衡并补齐科目',
    )
    return
  }
  adjusting.value = true
  try {
    const lines: VoucherLineAdjustment[] = voucherDraft.value.map((line) => {
      const aux: Record<string, string | null> = {}
      for (const [k, v] of Object.entries(line.otherAuxiliary || {})) {
        if (v != null && String(v).trim() !== '') aux[k] = String(v)
      }
      if (accountSupportsPartner(line.accountCode) && line.partnerId) {
        aux.partner_id = line.partnerId
      }
      return {
        direction: line.direction,
        accountCode: line.accountCode,
        amount: line.amount,
        auxiliary: aux,
      }
    })
    const result = await adjustEntryVoucherLines(entry.value.id, {
      lines,
      reason: adjustReason.value.trim(),
    })
    entry.value = result.entry
    editingVoucher.value = false
    voucherDraft.value = []
    message.success('分录已调整，账簿与报表将按新科目归集')
    try {
      await entryStore.fetchEntries()
    } catch {
      // 列表缓存刷新失败不影响单据本身，用户回列表时会重新拉取
    }
  } catch (err) {
    reportErrorToast(message, err, '调整分录失败')
  } finally {
    adjusting.value = false
  }
}

async function resetVoucherToSystem() {
  if (!entry.value || adjusting.value) return
  adjusting.value = true
  try {
    const result = await adjustEntryVoucherLines(entry.value.id, { resetToSystem: true })
    entry.value = result.entry
    editingVoucher.value = false
    voucherDraft.value = []
    showResetVoucherConfirm.value = false
    message.success('已恢复系统建议分录')
    try {
      await entryStore.fetchEntries()
    } catch {
      // 同上：列表刷新失败不影响单据本身
    }
  } catch (err) {
    reportErrorToast(message, err, '恢复系统分录失败')
  } finally {
    adjusting.value = false
  }
}

// ── P2: 未开票收入补开发票 ──
const showBackfillInvoiceModal = ref(false)
const backfillingInvoice = ref(false)
const backfillInvoiceForm = ref({
  invoiceType: '增值税普通发票',
  invoiceNumber: '',
  invoiceDate: null as number | null,
})

const invoiceTypeOptions = [
  { label: '增值税普通发票', value: '增值税普通发票' },
  { label: '增值税专用发票', value: '增值税专用发票' },
  { label: '全电普通发票', value: '全电普通发票' },
  { label: '全电专用发票', value: '全电专用发票' },
]

function openBackfillInvoiceModal() {
  backfillInvoiceForm.value = {
    invoiceType: '增值税普通发票',
    invoiceNumber: '',
    invoiceDate: entry.value?.occurDate ? new Date(entry.value.occurDate).getTime() : Date.now(),
  }
  showBackfillInvoiceModal.value = true
}

async function confirmBackfillInvoice() {
  if (!entry.value) return
  if (!backfillInvoiceForm.value.invoiceNumber.trim()) {
    message.warning('请输入发票号码')
    return
  }
  backfillingInvoice.value = true
  try {
    const updated = await entryStore.updateEntryField(entry.value.id, {
      billingStatus: 'has_invoice',
      invoiceType: backfillInvoiceForm.value.invoiceType,
      invoiceNumber: backfillInvoiceForm.value.invoiceNumber.trim(),
    })
    entry.value = updated || {
      ...entry.value,
      billingStatus: 'has_invoice',
      invoiceType: backfillInvoiceForm.value.invoiceType,
      invoiceNumber: backfillInvoiceForm.value.invoiceNumber.trim(),
    }
    showBackfillInvoiceModal.value = false
    message.success('🎉 发票关联成功！该笔未开票收入已转为已开票状态，申报表将自动归入开票收入并冲减未开票额度。')
    try {
      await entryStore.fetchEntries()
    } catch {
      // ignore
    }
  } catch (err) {
    reportErrorToast(message, err, '补开发票关联失败')
  } finally {
    backfillingInvoice.value = false
  }
}

async function toggleMixedUse(val: boolean) {
  if (!entry.value) return
  togglingMixedUse.value = true
  try {
    const updated = await entryStore.updateEntryField(entry.value.id, {
      mixedUsePersonalBusiness: val,
    })
    entry.value = updated || { ...entry.value, mixedUsePersonalBusiness: val }
    message.success(val ? '已标记为家商混用费用（按 40% 税前扣除，60% B 表调增）' : '已取消家商混用费用标记')
  } catch (err) {
    reportErrorToast(message, err, '更新家商混用标记失败')
  } finally {
    togglingMixedUse.value = false
  }
}

function rdProjectLabel(projectId: string) {
  const project = rdProjects.value.find(item => item.id === projectId)
  return project ? `${project.code} · ${project.name}` : projectId
}

function rdExpenseTypeLabel(expenseType: string) {
  return rdExpenseTypes.value.find(item => item.value === expenseType)?.label || expenseType
}

async function loadRdReferences() {
  try {
    const [projects, types] = await Promise.all([getRdProjects(true), getRdExpenseTypes()])
    rdProjects.value = projects
    rdExpenseTypes.value = types.items
  } catch {
    // 凭证仍可查看，项目名称暂以 ID 展示。
  }
}

function directionConfig(dir: string, category = '') {
  const presentation = getEntryNaturePresentation(dir, category)
  return { label: presentation.detailLabel, color: presentation.color, background: presentation.background }
}

// 金额展示统一走 moneyPresentation（冲退类负金额按资金流向显示 +¥x/-¥x）；
// 色调跟随展示口径：冲退时可能与账面方向徽标不同色（如手续费退还显示绿色 +¥0.07）
function moneyDisplay(direction: string, category: string, amount: number | string) {
  const presentation = moneyPresentation(direction, category, amount)
  const color = presentation.tone === 'neutral'
    ? directionConfig(direction, category).color
    : getEntryNaturePresentation(presentation.tone === 'income' ? 'income' : 'expense', '').color
  return { text: presentation.text, color }
}

async function loadEntry() {
  loading.value = true
  await loadRdReferences()
  const id = route.params.id as string
  if (entryStore.activeEntries.length === 0) {
    await entryStore.fetchEntries()
  }
  let found = entryStore.activeEntries.find((e) => e.id === id)
  if (!found) {
    // 缓存可能过期，尝试重新从后端获取最新记录
    await entryStore.fetchEntries()
    found = entryStore.activeEntries.find((e) => e.id === id)
  }
  if (!found) {
    message.error('记录不存在')
    handleBack()
    return
  }
  entry.value = found
  try {
    postingOptions.value = await getPostingOptions(found.id)
  } catch {
    message.error('读取过账权限失败，请刷新重试')
  }
  editForm.value = {
    title: found.title || '',
    amount: found.amount,
    category: found.category || '',
    direction: found.direction,
    payer: found.payer || 'company_account',
    billingStatus: found.billingStatus || '',
    paymentDate: found.paymentDate || null,
  }
  syncAuxFromEntry(found)
  if (isPosted.value || isReversed.value || isReversalEntry.value) {
    editing.value = false
  } else if (editing.value) {
    void ensureAuxCatalog()
  }
  loading.value = false
}
onMounted(loadEntry)
watch(() => route.params.id, loadEntry)

function startEdit() {
  if (!entry.value || isPosted.value || isReversed.value || isReversalEntry.value) return
  editForm.value = {
    title: entry.value.title || '',
    amount: entry.value.amount,
    category: entry.value.category || '',
    direction: entry.value.direction,
    payer: entry.value.payer || 'company_account',
    billingStatus: entry.value.billingStatus || '',
    paymentDate: entry.value.paymentDate || null,
  }
  syncAuxFromEntry(entry.value)
  editing.value = true
  void ensureAuxCatalog()
  // 已经是员工垫付的旧数据：进编辑就先把名单拉好，别等用户再点一次
  if (payerKind.value === 'employee_personal') void payerEmployees.ensure()
}

async function saveEdit(confirmOverwriteVoucher = false) {
  if (!entry.value) return
  // 员工垫付必须落到具体的人，否则凭证只挂个「其他应付款-员工往来」谁也不认
  if (payerKind.value === 'employee_personal' && !payerEmployeeName.value.trim()) {
    message.warning('请选择垫付的员工，或改为股东个人/公司账户')
    return
  }
  // 分录已被会计手改过：改方向/分类/付款方式/金额会按规则重算并覆盖手改结果，
  // 必须先确认。后端也有同名拦截（VOUCHER_ADJUSTMENT_WILL_BE_LOST）兜底。
  if (editOverwritesVoucher.value && !confirmOverwriteVoucher) {
    showOverwriteVoucherConfirm.value = true
    return
  }
  saving.value = true
  try {
    const updated = await entryStore.updateEntryField(entry.value.id, {
      title: editForm.value.title,
      amount: editForm.value.amount,
      direction: editForm.value.direction,
      category: editForm.value.category,
      billingStatus: editForm.value.billingStatus,
      payer: editForm.value.payer,
      paymentDate: editForm.value.paymentDate || null,
      ...(confirmOverwriteVoucher ? { confirmRegenerateVoucher: true } : {}),
    })
    const auxChanged =
      auxForm.value.partner_id !== savedAux.value.partner_id ||
      auxForm.value.department_id !== savedAux.value.department_id ||
      auxForm.value.project_id !== savedAux.value.project_id ||
      auxForm.value.employee_id !== savedAux.value.employee_id
    const hasAnyAux = Boolean(
      auxForm.value.partner_id ||
        auxForm.value.department_id ||
        auxForm.value.project_id ||
        auxForm.value.employee_id,
    )
    if ((auxChanged || hasAnyAux) && !isPosted.value && !isReversed.value) {
      await assignEntryAuxiliary(entry.value.id, {
        partner_id: auxForm.value.partner_id,
        department_id: auxForm.value.department_id,
        project_id: auxForm.value.project_id,
        employee_id: auxForm.value.employee_id,
      })
      await entryStore.fetchEntries()
    }
    entry.value = entryStore.activeEntries.find((e) => e.id === entry.value?.id) || updated || {
      ...entry.value,
      title: editForm.value.title,
      amount: editForm.value.amount,
      category: editForm.value.category,
      direction: editForm.value.direction,
      payer: editForm.value.payer,
      billingStatus: editForm.value.billingStatus,
      paymentDate: editForm.value.paymentDate || undefined,
    }
    syncAuxFromEntry(entry.value)
    showOverwriteVoucherConfirm.value = false
    editing.value = false
    message.success('已保存')
  } catch (err) {
    reportErrorToast(message, err, '保存失败')
  } finally {
    saving.value = false
  }
}

async function confirmReverse() {
  if (!entry.value) return
  if (!reverseForm.value.reason.trim()) {
    message.warning('请填写冲销原因')
    return
  }
  reversing.value = true
  const releasesInvoice = reverseReleasesInvoice.value
  try {
    const reversalDate = reverseForm.value.reversalDate
      ? new Date(reverseForm.value.reversalDate).toISOString().slice(0, 10)
      : undefined
    await reverseEntry(entry.value.id, reverseForm.value.reason.trim(), reversalDate)
    showReverseConfirm.value = false
    message.success(
      releasesInvoice
        ? '已生成冲销凭证，该笔不再计入余额；发票已解除入账绑定，可在「发票台账」重新入账'
        : '已生成冲销凭证，该笔不再计入余额',
    )
    await entryStore.fetchEntries()
    entry.value = entryStore.activeEntries.find((e) => e.id === entry.value?.id) || entry.value
  } catch (err) {
    reportErrorToast(message, err, '冲销失败')
  } finally {
    reversing.value = false
  }
}

// 冲销凭证默认落在原凭证期间（后端 reverse_journal 口径：留空→原凭证日，
// 原期间已关账→回落当期）。可选月份限制为「原凭证月份 ∪ 当前月份」，
// 防止误选无关月份造成跨期红冲；原月份=当前月份时预填原凭证日，
// 原期间可能已关账时保持留空由后端按口径落入正确期间（显式选已关账月份会 409）。
const reversalEntryMonth = computed(() => {
  const occur = String(entry.value?.occurDate || entry.value?.created_at || '')
  return /^\d{4}-\d{2}/.test(occur) ? occur.slice(0, 7) : ''
})

const reversalCurrentMonth = () => {
  const now = new Date()
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`
}

const reversalDateDisabled = (current: number) => {
  const allow = new Set([reversalEntryMonth.value, reversalCurrentMonth()].filter(Boolean))
  const d = new Date(current)
  const month = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
  return !allow.has(month)
}

const reversalDateHint = computed(() => {
  const entryMonth = reversalEntryMonth.value
  if (!entryMonth) return ''
  if (entryMonth === reversalCurrentMonth()) {
    return `冲销凭证将记回原凭证期间（${entryMonth}），与原凭证红字相消。`
  }
  return `原凭证期间为 ${entryMonth}：留空则系统按口径落入正确期间（原期间可写则记原期间，否则记当期）。`
})

const reverseReleasesInvoice = computed(() => manualReversalReleasesInvoice(entry.value))

function openReverseConfirm() {
  if (!entry.value) return
  const occur = String(entry.value.occurDate || entry.value.created_at || '')
  const defaultDate = reversalEntryMonth.value === reversalCurrentMonth() && occur
    ? new Date(occur).getTime()
    : null
  reverseForm.value = { reason: '', reversalDate: defaultDate }
  showReverseConfirm.value = true
}

function openCorrectCategory() {
  if (!entry.value) return
  correctCategoryValue.value = entry.value.category || ''
  correctCategoryReason.value = ''
  showCorrectCategory.value = true
}

async function submitCorrectCategory() {
  if (!entry.value) return
  if (!correctCategoryValue.value) {
    message.warning('请选择更正后的分类')
    return
  }
  if (correctCategoryValue.value === entry.value.category) {
    message.info('分类未变化，无需更正')
    return
  }
  correctingCategory.value = true
  try {
    await correctEntryCategory(entry.value.id, correctCategoryValue.value, correctCategoryReason.value.trim())
    showCorrectCategory.value = false
    message.success('已红字冲销原凭证，并按新分类重建过账')
    await entryStore.fetchEntries()
    entry.value = entryStore.activeEntries.find((e) => e.id === entry.value?.id) || entry.value
  } catch (err) {
    reportErrorToast(message, err, '更正科目失败')
  } finally {
    correctingCategory.value = false
  }
}

async function deleteEntry() {
  if (!entry.value) return
  deleting.value = true
  try {
    await entryStore.removeEntry(entry.value.id)
    message.success('已删除')
    handleBack()
  } catch (err) {
    reportErrorToast(message, err, '删除失败')
  } finally {
    deleting.value = false
  }
}
</script>

<template>
  <div class="detail-page" v-if="!loading && entry">
    <div class="page-header">
      <div class="header-left">
        <NButton text class="back-btn" @click="handleBack">
          <template #icon><i class="ri-arrow-left-line" /></template>
          {{ backLabel }}
        </NButton>
        <div class="title-section">
          <h2>交易明细</h2>
          <p class="subtitle">查看这笔交易的明细流水、凭证生成状态及附件信息</p>
        </div>
      </div>
      <div class="header-right">
        <NSpace>
          <template v-if="!editing">
            <NButton v-if="returnTarget" size="small" secondary @click="handleBack">
              {{ backLabel }}
            </NButton>
            <NTag v-if="isReversed" size="small" :bordered="false" round>已冲销</NTag>
            <template v-else-if="isPosted">
              <NTag size="small" type="info" :bordered="false" round>已过账</NTag>
              <NTag v-if="isReversalEntry" size="small" type="warning" :bordered="false" round>冲销凭证</NTag>
              <NButton v-else size="small" type="warning" ghost @click="openReverseConfirm">冲销</NButton>
            </template>
            <template v-else>
              <NTag size="small" type="warning">{{ isPendingReview ? '待复核' : '待关账封存' }}</NTag>
              <NButton v-if="showManualPostAction && (postingOptions?.canApprove || postingOptions?.canSubmit)" size="small" type="primary" @click="showPostConfirm = true">
                {{ postingLabel }}
              </NButton>
              <NButton v-if="!settlementBankId" size="small" @click="startEdit">编辑</NButton>
              <NButton v-if="!settlementBankId" size="small" type="error" ghost @click="showDeleteConfirm = true">删除</NButton>
            </template>
          </template>
        </NSpace>
      </div>
    </div>

    <!-- Main info -->
    <NCard :bordered="false" class="detail-card">
      <div class="amount-row">
        <span class="direction-badge" :style="{ background: directionConfig(entry.direction, entry.category).background, color: directionConfig(entry.direction, entry.category).color }">
          {{ directionConfig(entry.direction, entry.category).label }}
        </span>
        <span class="amount" :style="{ color: moneyDisplay(entry.direction, entry.category, entry.amount).color }">
          {{ moneyDisplay(entry.direction, entry.category, entry.amount).text }}
        </span>
      </div>

      <NDivider style="margin: 12px 0;" />

      <template v-if="!editing">
        <div class="info-grid">
          <div class="info-item span-2">
            <span class="label">摘要</span>
            <span class="value">{{ entry.title || '—' }}</span>
          </div>
          <div class="info-item">
            <span class="label">分类</span>
            <span class="value">
              <NTag size="small" :bordered="false">{{ entry.category }}</NTag>
            </span>
          </div>
          <div class="info-item">
            <span class="label">付款方式</span>
            <span class="value">{{ payerLabel(entry) }}</span>
          </div>
          <div class="info-item">
            <span class="label">业务/票据日期</span>
            <span class="value">{{ formatDate(entry.occurDate || entry.created_at || '') }}</span>
          </div>
          <div class="info-item">
            <span class="label">付款日</span>
            <span class="value">{{ entry.paymentDate ? formatDate(entry.paymentDate) : '未记录' }}</span>
          </div>
          <div class="info-item" v-if="entry.merchant">
            <span class="label">商家</span>
            <span class="value">{{ entry.merchant }}</span>
          </div>
          <div class="info-item" v-if="entry.billingStatus">
            <span class="label">票据状态</span>
            <span class="value doc-status-row">
              <NTag size="small" :type="entry.billingStatus === 'no_invoice' ? 'info' : entry.billingStatus === 'no_document' ? 'warning' : 'success'" :bordered="false">
                {{ entry.direction === 'income' && entry.billingStatus === 'no_invoice' ? '未开票收入（免税申报）' : { has_invoice: '有发票', has_receipt: '有收据', no_document: '无票据', no_invoice: '不开票', reconciled: '已对账' }[entry.billingStatus] || entry.billingStatus }}
              </NTag>
              <NButton
                v-if="entry.direction === 'income' && entry.billingStatus === 'no_invoice'"
                size="tiny"
                type="primary"
                secondary
                @click="openBackfillInvoiceModal"
              >
                <template #icon><i class="ri-file-add-line" /></template>
                补开发票
              </NButton>
            </span>
          </div>
          <div class="info-item" v-if="entry.invoiceNumber">
            <span class="label">关联发票</span>
            <span class="value">{{ entry.invoiceType || '发票' }} · {{ entry.invoiceNumber }}</span>
          </div>
          <div class="info-item" v-if="isIndividualBusiness && entry.direction === 'expense' && !isReversed && !isReversalEntry">
            <span class="label">家商混用费用</span>
            <span class="value doc-status-row">
              <NSwitch
                :value="Boolean(entry.mixedUsePersonalBusiness)"
                :loading="togglingMixedUse"
                size="small"
                @update:value="toggleMixedUse"
              />
              <span style="font-size: 12px; color: var(--color-text-secondary);">按 40% 税前扣除（60% B 表调增）</span>
            </span>
          </div>
          <div class="info-item" v-if="entry.riskTags?.length">
            <span class="label">风险标签</span>
            <NSpace size="small">
              <NTag v-for="tag in entry.riskTags" :key="tag" size="tiny" type="warning" :bordered="false">{{ tag }}</NTag>
            </NSpace>
          </div>
        </div>

        <div v-if="settlementBankId" class="info-grid" style="margin-top: 16px;">
          <div class="info-item span-2">
            <span class="label">结算来源</span>
            <span class="value">银行净额到账；原收款与手续费合并结算</span>
          </div>
          <div class="info-item">
            <span class="label">银行流水</span>
            <span class="value">{{ settlementBankId }}</span>
          </div>
          <div class="info-item" v-for="id in settlementOriginalIds" :key="id">
            <span class="label">原收款 / 手续费</span>
            <NButton text type="primary" @click="router.push(`/ledger/${id}`)">{{ entryStore.activeEntries.find(item => item.id === id)?.title || id }}</NButton>
          </div>
        </div>
      </template>

      <!-- Edit mode -->
      <template v-else-if="editing && !isPosted && !isReversed && !isReversalEntry">
        <div class="edit-section">
          <NForm class="edit-grid">
            <NFormItem label="摘要" class="span-2">
              <NInput v-model:value="editForm.title" />
            </NFormItem>
            <NFormItem label="金额">
              <NInputNumber
                v-model:value="editForm.amount"
                :step="0.01"
                :precision="2"
                :show-button="false"
                style="width: 100%;"
              />
            </NFormItem>
            <NFormItem label="方向">
              <NSelect v-model:value="editForm.direction" :options="directionOptions" />
            </NFormItem>
            <NFormItem label="分类">
              <NSelect v-model:value="editForm.category" :options="categoryOptions" filterable />
            </NFormItem>
            <NFormItem label="付款方式" class="span-2">
              <NSpace size="small" style="flex-wrap: wrap;">
                <NButton
                  v-for="opt in payerOptions"
                  :key="opt.value"
                  size="small"
                  round
                  :type="payerKind === opt.value ? 'primary' : 'default'"
                  :secondary="payerKind === opt.value"
                  @click="payerKind = opt.value as PayerKind"
                >
                  {{ opt.label }}
                </NButton>
              </NSpace>
            </NFormItem>
            <NFormItem v-if="payerKind === 'employee_personal'" label="垫付员工">
              <NSelect
                v-model:value="payerEmployeeName"
                :options="payerEmployeeOptions"
                :loading="payerEmployeesLoading"
                filterable
                clearable
                placeholder="选择垫付的员工"
                :autofocus="String(route.query.focus || '') === 'payer'"
                :default-open="String(route.query.focus || '') === 'payer' && payerEmployeeName === ''"
              />
            </NFormItem>
            <NFormItem label="付款日">
              <NDatePicker
                v-model:formatted-value="editForm.paymentDate"
                value-format="yyyy-MM-dd"
                type="date"
                fast-month-select
                clearable
                style="width: 100%;"
              />
            </NFormItem>
            <NFormItem label="票据状态">
              <NSelect v-model:value="editForm.billingStatus" :options="billingOptions" clearable />
            </NFormItem>
            <template v-if="!isPosted && !isReversed">
              <NFormItem label="往来单位（辅助核算）">
                <NSelect v-model:value="auxForm.partner_id" :options="auxPartnerOptions" clearable filterable placeholder="可选" />
              </NFormItem>
              <NFormItem label="部门（辅助核算）">
                <NSelect v-model:value="auxForm.department_id" :options="auxDepartmentOptions" clearable filterable placeholder="可选" />
              </NFormItem>
              <NFormItem label="项目（辅助核算）">
                <NSelect v-model:value="auxForm.project_id" :options="auxProjectOptions" clearable filterable placeholder="可选" />
              </NFormItem>
              <NFormItem label="职员（辅助核算）">
                <NSelect v-model:value="auxForm.employee_id" :options="auxEmployeeOptions" clearable filterable placeholder="可选" />
              </NFormItem>
            </template>
          </NForm>
          <NSpace justify="end">
            <NButton @click="editing = false">取消</NButton>
            <NButton type="primary" :loading="saving" @click="() => saveEdit()">保存</NButton>
          </NSpace>
        </div>
      </template>
    </NCard>

    <NCard v-if="rdVoucherLines.length" :bordered="false" class="detail-card mt-4">
      <div class="voucher-header"><h3>研发归集信息</h3></div>
      <div v-for="line in rdVoucherLines" :key="`${line.code}-${line.rdDetail?.projectId}`" class="rd-detail-row">
        <div class="info-item"><span class="label">研发项目</span><span class="value">{{ rdProjectLabel(line.rdDetail!.projectId) }}</span></div>
        <div class="info-item"><span class="label">费用类别</span><span class="value">{{ rdExpenseTypeLabel(line.rdDetail!.expenseType) }}（{{ line.code }}）</span></div>
        <div class="info-item"><span class="label">研发金额</span><span class="value">{{ formatMoney(line.rdDetail!.rdAmount ?? line.amount) }} / 原金额 {{ formatMoney(line.rdDetail!.originalAmount) }}</span></div>
        <div class="info-item"><span class="label">分摊方式</span><span class="value">{{ line.rdDetail!.allocationMethod }}<template v-if="line.rdDetail!.allocationRate"> · {{ Number(line.rdDetail!.allocationRate) * 100 }}%</template></span></div>
        <div class="info-item"><span class="label">分摊依据</span><span class="value">{{ line.rdDetail!.allocationBasis || '直接归集' }}</span></div>
        <div v-if="line.rdDetail!.notes" class="info-item"><span class="label">说明</span><span class="value">{{ line.rdDetail!.notes }}</span></div>
      </div>
    </NCard>

    <!-- 待入账引导区：未入账前彻底不展示正式会计分录表格，避免模板分录误导 -->
    <NCard :bordered="false" class="detail-card unposted-guide-card mt-4" v-if="!isPosted && !isReversed">
      <div class="unposted-guide-content">
        <div class="guide-text">
          <div class="guide-title">
            <i class="ri-time-line" />
            <span>该交易尚未正式入账</span>
            <NTag size="tiny" type="warning" :bordered="false">未生成记账凭证</NTag>
            <NTooltip v-if="isManuallyAdjusted">
              <template #trigger>
                <NTag size="tiny" type="info" :bordered="false">已预设科目</NTag>
              </template>
              <div style="max-width: 260px;">
                <div>{{ entry?.voucherAdjustment?.reason || '会计已手工预设调整过科目' }}</div>
                <div v-if="entry?.voucherAdjustment?.adjustedAt" style="opacity: 0.75;">
                  {{ formatDate(entry.voucherAdjustment.adjustedAt) }}
                </div>
              </div>
            </NTooltip>
          </div>
          <p class="guide-desc">
            {{ showManualPostAction
              ? '当前凭证处于复核流程中，请提交复核或由有权限的复核人审核过账。'
              : '当前处于未关账草稿阶段，可随时编辑或调整分录；月度关账时将自动生成正式凭证号并计入正式报表。' }}
          </p>
        </div>
        <div class="guide-actions">
          <NButton
            v-if="showManualPostAction && (postingOptions?.canApprove || postingOptions?.canSubmit)"
            type="primary"
            size="medium"
            @click="showPostConfirm = true"
          >
            <template #icon><i class="ri-check-line" /></template>
            {{ postingLabel }}
          </NButton>
          <NButton
            v-if="!viewStore.isBoss && canAdjustVoucher && !editingVoucher"
            size="medium"
            secondary
            @click="startAdjustVoucher"
          >
            {{ isManuallyAdjusted ? '修改预设科目' : '预设会计科目' }}
          </NButton>
        </div>
      </div>

      <!-- 会计调整态：仅在会计主动点击预设科目时才展开编辑 -->
      <div v-if="editingVoucher" class="voucher-editor mt-4">
        <div class="editor-tip">
          <i class="ri-information-line" />
          <span>预设入账分录科目（过账时将按此科目生成正式凭证）：</span>
        </div>
        <table class="voucher-table voucher-table-edit" style="margin-top: 8px;">
          <thead>
            <tr>
              <th class="col-name">科目</th>
              <th class="col-side">方向</th>
              <th class="col-amount">金额</th>
              <th class="col-op" />
            </tr>
          </thead>
          <tbody>
            <tr v-for="(line, index) in voucherDraft" :key="index">
              <td>
                <NSelect
                  :value="line.accountCode"
                  :options="accountOptions"
                  size="small"
                  filterable
                  placeholder="搜索科目编码或名称"
                  :loading="loadingAccounts"
                  @update:value="(val) => handleDraftAccountChange(line, val)"
                />
                <NSelect
                  v-if="accountSupportsPartner(line.accountCode)"
                  v-model:value="line.partnerId"
                  :options="partnerOptionsForLine(line)"
                  size="small"
                  filterable
                  clearable
                  placeholder="往来单位（选填）"
                  style="margin-top: 6px;"
                />
              </td>
              <td>
                <NSelect
                  v-model:value="line.direction"
                  size="small"
                  :options="[{ label: '借方', value: 'debit' }, { label: '贷方', value: 'credit' }]"
                />
              </td>
              <td>
                <NInputNumber
                  v-model:value="line.amount"
                  size="small"
                  :show-button="false"
                  :precision="2"
                  :min="0"
                  style="width: 100%;"
                />
              </td>
              <td class="col-op">
                <NButton text size="tiny" type="error" @click="removeDraftLine(index)">
                  <template #icon><i class="ri-delete-bin-line" /></template>
                </NButton>
              </td>
            </tr>
          </tbody>
        </table>

        <div class="voucher-add-row">
          <NButton size="tiny" dashed @click="addDraftLine('debit')">+ 借方行</NButton>
          <NButton size="tiny" dashed @click="addDraftLine('credit')">+ 贷方行</NButton>
        </div>

        <div class="voucher-draft-summary">
          <span>借 {{ centsText(draftDebitCents) }} · 贷 {{ centsText(draftCreditCents) }}</span>
          <span :class="draftBalanced ? 'ok' : 'bad'">
            {{ draftBalanced ? '借贷平衡' : `差额 ${centsText(Math.abs(draftDiffCents))}` }}
          </span>
          <span :class="draftAmountMatches ? 'ok' : 'bad'">
            交易金额 {{ formatMoney(entry.amount) }}{{ draftAmountMatches ? '' : '（借方合计需等于交易金额）' }}
          </span>
        </div>

        <NInput
          v-model:value="adjustReason"
          size="small"
          placeholder="调整原因（选填，例如：客户赊账，应记应收账款）"
          style="margin-top: 10px;"
        />

        <NSpace justify="end" style="margin-top: 12px;">
          <NButton size="small" @click="cancelAdjustVoucher">取消</NButton>
          <NButton v-if="isManuallyAdjusted" size="small" @click="showResetVoucherConfirm = true">
            恢复系统建议
          </NButton>
          <NButton
            size="small"
            type="primary"
            :loading="adjusting"
            :disabled="!canSaveVoucherDraft"
            @click="saveVoucherAdjustment"
          >
            保存预设
          </NButton>
        </NSpace>
      </div>
    </NCard>

    <!-- Voucher Preview: 已入账正式底账凭证分录（固定展开） -->
    <NCard :bordered="false" class="voucher-card mt-4" v-else-if="isPosted && voucherLines.length > 0">
      <div class="voucher-toggle-header">
        <div class="toggle-title-group">
          <i class="ri-file-list-3-line" />
          <span class="toggle-heading">
            {{ viewStore.isBoss ? '查看会计处理（借贷分录）' : '会计凭证分录（合规底账）' }}
          </span>
          <NTooltip v-if="isManuallyAdjusted">
            <template #trigger>
              <span class="adjusted-badge" @click.stop>
                <NTag size="tiny" type="warning" :bordered="false">已人工调整</NTag>
              </span>
            </template>
            <div style="max-width: 260px;">
              <div>{{ entry?.voucherAdjustment?.reason || '会计已手工调整过科目' }}</div>
              <div v-if="entry?.voucherAdjustment?.adjustedAt" style="opacity: 0.75;">
                {{ formatDate(entry.voucherAdjustment.adjustedAt) }}
              </div>
            </div>
          </NTooltip>
        </div>
      </div>

      <div class="voucher-table-wrapper">
        <table class="voucher-table">
          <thead>
            <tr>
              <th class="col-code">科目编码</th>
              <th class="col-name">科目名称</th>
              <th class="col-side">方向</th>
              <th class="col-amount">金额</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="line in voucherLines" :key="line.code + line.side">
              <td>{{ line.code }}</td>
              <td>
                <div class="line-name-with-badge">
                  <span>{{ line.name }}</span>
                  <NTooltip v-if="line.code === '2221026' && line.side === 'credit'" trigger="hover" placement="top">
                    <template #trigger>
                      <span class="vat-exempt-badge" role="note" aria-label="小微免税预告">
                        <i class="ri-shield-check-line" /> 免税预告
                      </span>
                    </template>
                    💡 小微企业免税政策：小规模纳税人季度销售额 ≤ 30 万元时，期末结账系统将自动生成免税凭证全额冲平转入收益，无需实际缴税。
                  </NTooltip>
                </div>
                <div v-if="formatAuxiliaryLineText(line.auxiliary)" class="line-aux">
                  辅助：{{ formatAuxiliaryLineText(line.auxiliary) }}
                </div>
              </td>
              <td>
                <NTag size="tiny" :type="line.side === 'debit' ? 'error' : 'success'" :bordered="false">
                  {{ line.side === 'debit' ? '借方' : '贷方' }}
                </NTag>
              </td>
              <td class="amount-cell">{{ formatMoney(line.amount) }}</td>
            </tr>
          </tbody>
          <tfoot>
            <tr>
              <td colspan="3" class="total-label">合计</td>
              <td class="amount-cell">{{ formatMoney(Math.max(totalVoucherDebit, totalVoucherCredit)) }}</td>
            </tr>
          </tfoot>
        </table>
        <div v-if="hasVatPayableLine" class="vat-policy-banner">
          <i class="ri-information-line banner-icon" />
          <div class="banner-content">
            <strong>小微免税预告：</strong>
            本单据按小规模征收率标准计提增值税（价税分离）。若当季度销售额累计未超 30 万元且非专票，<strong>期末结账时将自动减免转入营业外收入</strong>，无需实际缴税。
          </div>
        </div>
        <div class="voucher-footer-row">
          <span class="voucher-footer" v-if="entry.voucherRef">凭证号：{{ entry.voucherRef }}</span>
          <span v-else class="voucher-footer" />
          <NTooltip v-if="!viewStore.isBoss && !isSystemVoucher" placement="top">
            <template #trigger>
              <NButton size="tiny" secondary @click="openCorrectCategory">
                更正科目
              </NButton>
            </template>
            红字冲销原凭证并按新分类重建，符合会计规范
          </NTooltip>
        </div>
      </div>
    </NCard>

    <!-- 恢复系统建议确认 -->
    <NModal v-model:show="showResetVoucherConfirm" title="恢复系统建议分录" preset="card" style="width: 420px;">
      <p style="margin: 0;">
        将丢弃会计手工调整的科目，按「方向 + 分类 + 付款方式」重新生成分录。此操作会留痕，但手改内容不会保留。
      </p>
      <template #footer>
        <NSpace justify="end">
          <NButton @click="showResetVoucherConfirm = false">取消</NButton>
          <NButton type="warning" :loading="adjusting" @click="resetVoucherToSystem">确认恢复</NButton>
        </NSpace>
      </template>
    </NModal>

    <!-- 改交易字段会重算分录：手改过的必须先确认 -->
    <NModal v-model:show="showOverwriteVoucherConfirm" title="分录将被重新生成" preset="card" style="width: 460px;">
      <p style="margin: 0 0 8px;">这笔凭证的分录已被会计人工调整过。</p>
      <p style="margin: 0;">
        继续保存会按「方向 + 分类 + 付款方式」重新生成分录，覆盖手工调整的科目。
        如需保留手改结果，请取消，只修改摘要等不影响分录的字段。
      </p>
      <template #footer>
        <NSpace justify="end">
          <NButton @click="showOverwriteVoucherConfirm = false">取消</NButton>
          <NButton type="warning" :loading="saving" @click="saveEdit(true)">仍然保存并覆盖</NButton>
        </NSpace>
      </template>
    </NModal>

    <!-- Delete Confirm -->
    <NModal v-model:show="showDeleteConfirm" title="确认删除" preset="card" style="width: 400px;">
      <p>确定要删除这条记账记录吗？此操作不可撤销。</p>
      <template #footer>
        <NSpace justify="end">
          <NButton @click="showDeleteConfirm = false">取消</NButton>
          <NButton type="error" :loading="deleting" @click="deleteEntry">确认删除</NButton>
        </NSpace>
      </template>
    </NModal>

    <!-- Post Confirm -->
    <NModal v-model:show="showPostConfirm" :title="postingLabel" preset="card" style="width: 560px;">
      <div v-if="entry" class="post-id-row">
        <span
          class="direction-badge"
          :style="{ background: directionConfig(entry.direction, entry.category).background, color: directionConfig(entry.direction, entry.category).color }"
        >
          {{ directionConfig(entry.direction, entry.category).label }}
        </span>
        <div class="post-id-main">
          <p class="post-id-title">{{ entry.title || '—' }}</p>
          <p class="post-id-meta">{{ formatDate(entry.occurDate || entry.created_at || '') }} · {{ entry.category }}</p>
        </div>
        <span
          class="post-id-amount"
          :style="{ color: moneyDisplay(entry.direction, entry.category, entry.amount).color }"
        >
          {{ moneyDisplay(entry.direction, entry.category, entry.amount).text }}
        </span>
      </div>

      <div class="post-lines">
        <div v-for="side in (['debit', 'credit'] as const)" :key="side" class="post-line-card" :class="side">
          <p class="post-line-side">{{ side === 'debit' ? '借方 DR' : '贷方 CR' }}</p>
          <template v-for="(line, index) in voucherLines.filter(l => l.side === side)" :key="index">
            <p class="post-line-name"><b>{{ line.code }}</b> {{ line.name }}</p>
            <p class="post-line-amount">{{ formatMoney(line.amount) }}</p>
          </template>
        </div>
      </div>
      <p class="post-balance" :class="voucherBalanced ? 'ok' : 'bad'">
        <i :class="voucherBalanced ? 'ri-checkbox-circle-fill' : 'ri-error-warning-fill'" />
        {{ voucherBalanced ? '借贷平衡' : `借贷不平衡：借 ${formatMoney(totalVoucherDebit)} / 贷 ${formatMoney(totalVoucherCredit)}` }}
      </p>

      <div class="post-notes">
        <p class="post-note">
          <i class="ri-information-line" />
          {{ needsSubmitReview ? '提交后等待复核人审批。' : '过账后将生成正式凭证号，修改需通过冲销处理。' }}
        </p>
      </div>

      <template #footer>
        <NSpace justify="end">
          <NButton :disabled="posting" @click="showPostConfirm = false">取消</NButton>
          <NButton type="primary" :loading="posting" @click="confirmPost">
            {{ postingLabel }}{{ entry ? ` ${formatMoney(entry.amount)}` : '' }}
          </NButton>
        </NSpace>
      </template>
    </NModal>

    <NModal v-model:show="showReverseConfirm" title="冲销凭证" preset="card" style="width: 440px;">
      <p style="margin: 0 0 12px;">
        已过账凭证不能直接删除。冲销会生成一笔方向相反的红字凭证抵消本笔影响，
        两张凭证均保留留档（符合会计规范）。
      </p>
      <NAlert
        v-if="reverseReleasesInvoice"
        type="warning"
        :bordered="false"
        style="margin-bottom: 12px;"
      >
        <template #header>这张凭证关联发票</template>
        {{ INVOICE_REVERSAL_RELEASE_NOTICE }}
      </NAlert>
      <NForm>
        <NFormItem label="冲销原因（必填）">
          <NInput
            v-model:value="reverseForm.reason"
            type="textarea"
            :rows="2"
            placeholder="例如：测试数据清理 / 记账错误，重新录入"
          />
        </NFormItem>
        <NFormItem label="冲销日期">
          <NDatePicker
            v-model:value="reverseForm.reversalDate"
            type="date"
            fast-month-select
            clearable
            :is-date-disabled="reversalDateDisabled"
            style="width: 100%;"
          />
        </NFormItem>
        <p v-if="reversalDateHint" class="reverse-date-hint">{{ reversalDateHint }}</p>
      </NForm>
      <template #footer>
        <NSpace justify="end">
          <NButton @click="showReverseConfirm = false">取消</NButton>
          <NButton type="warning" :loading="reversing" @click="confirmReverse">确认冲销</NButton>
        </NSpace>
      </template>
    </NModal>

    <NModal v-model:show="showCorrectCategory" title="更正科目（分类）" preset="card" style="width: 460px;">
      <p style="margin: 0 0 12px;">
        系统将红字冲销原凭证，再按你选择的新分类重建一张凭证并双双过账，
        原凭证与冲销凭证均留档（符合会计规范）。
      </p>
      <NForm>
        <NFormItem label="更正后的分类">
          <NSelect
            v-model:value="correctCategoryValue"
            :options="categoryOptions"
            filterable
            placeholder="选择新分类"
          />
        </NFormItem>
        <NFormItem label="更正原因（选填）">
          <NInput
            v-model:value="correctCategoryReason"
            type="textarea"
            :rows="2"
            placeholder="例如：原分类选错，应为办公费"
          />
        </NFormItem>
      </NForm>
      <template #footer>
        <NSpace justify="end">
          <NButton @click="showCorrectCategory = false">取消</NButton>
          <NButton type="primary" :loading="correctingCategory" @click="submitCorrectCategory">确认更正</NButton>
        </NSpace>
      </template>
    </NModal>

    <!-- 补开发票弹窗 (P2) -->
    <NModal v-model:show="showBackfillInvoiceModal" title="未开票收入 · 补开发票核销" preset="card" style="width: 460px;">
      <p style="font-size: 13px; color: var(--solo-text-secondary); margin-bottom: 16px;">
        客户索要发票并已补开时，请在此录入发票信息。系统将把本单据状态更新为「已有发票」，后续增值税申报表会自动转入开票收入并冲减未开票申报额度。
      </p>
      <NForm label-placement="left" label-width="84">
        <NFormItem label="发票类型">
          <NSelect v-model:value="backfillInvoiceForm.invoiceType" :options="invoiceTypeOptions" />
        </NFormItem>
        <NFormItem label="发票号码">
          <NInput v-model:value="backfillInvoiceForm.invoiceNumber" placeholder="请输入发票号码（如全电20位或普票8位）" />
        </NFormItem>
        <NFormItem label="开票日期">
          <NDatePicker v-model:value="backfillInvoiceForm.invoiceDate" type="date" fast-month-select style="width: 100%;" />
        </NFormItem>
      </NForm>
      <template #footer>
        <NSpace justify="end">
          <NButton @click="showBackfillInvoiceModal = false">取消</NButton>
          <NButton type="primary" :loading="backfillingInvoice" @click="confirmBackfillInvoice">
            确认关联发票
          </NButton>
        </NSpace>
      </template>
    </NModal>
  </div>
</template>

<style scoped>
.detail-page {
  max-width: var(--page-width-narrow);
  margin: 0 auto;
}
.reverse-date-hint {
  margin: -8px 0 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--solo-text-secondary);
}
.page-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 16px;
}
.header-left {
  display: flex;
  align-items: center;
  gap: 12px;
}
.header-left h2 {
  margin: 0;
  font-size: 18px;
  font-weight: 600;
}
.mt-4 {
  margin-top: 16px;
}
.detail-card {
  border-radius: var(--solo-radius-lg);
}
.amount-row {
  display: flex;
  align-items: center;
  gap: 12px;
}
.direction-badge {
  font-size: 12px;
  font-weight: 600;
  padding: 3px 10px;
  border-radius: 999px;
}
.amount {
  font-size: 28px;
  font-weight: 700;
}
.info-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px 24px;
}
.info-item {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  min-width: 0;
}
.info-item.span-2 {
  grid-column: 1 / -1;
}
.info-item .label {
  font-size: 12px;
  color: var(--solo-text-muted);
  width: 80px;
  flex-shrink: 0;
}
.info-item .value {
  font-size: 14px;
  color: var(--solo-text-primary);
  min-width: 0;
  word-break: break-all;
}
.edit-section {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.edit-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0 20px;
}
.edit-grid .span-2 {
  grid-column: 1 / -1;
}
@media (max-width: 640px) {
  .info-grid,
  .edit-grid {
    grid-template-columns: 1fr;
  }
}
.rd-detail-row + .rd-detail-row {
  border-top: 1px solid var(--solo-border-light);
  margin-top: 12px;
  padding-top: 12px;
}

/* Voucher */
.voucher-card {
  border-radius: var(--solo-radius-lg);
}
.voucher-toggle-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  cursor: pointer;
  user-select: none;
  padding: 4px 0;
  transition: opacity 0.2s;
}
.voucher-toggle-header:hover {
  opacity: 0.85;
}
.toggle-title-group {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--solo-text-primary);
  font-size: 15px;
  font-weight: 600;
}
.toggle-heading {
  font-size: 14px;
}
.toggle-badge {
  font-size: 11px;
  color: var(--solo-primary);
  background: var(--solo-bg-blue-soft);
  padding: 2px 8px;
  border-radius: 8px;
  font-weight: 500;
}
.toggle-chevron {
  font-size: 18px;
  color: var(--solo-text-muted);
}
.voucher-table-wrapper {
  margin-top: 14px;
  border-top: 1px solid var(--solo-border-light);
  padding-top: 12px;
}
.voucher-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
.voucher-table th,
.voucher-table td {
  padding: 8px 12px;
  text-align: left;
  border-bottom: 1px solid var(--solo-border-light);
}
.voucher-table th {
  background: var(--solo-bg-page);
  font-weight: 600;
  color: var(--solo-text-secondary);
  font-size: 12px;
}
.col-code { width: 20%; }
.col-name { width: 35%; }
.col-side { width: 15%; }
.col-amount { width: 30%; text-align: right; }
.amount-cell {
  text-align: right;
  font-weight: 600;
  font-family: 'Inter', monospace;
}
.total-label {
  text-align: right;
  font-weight: 600;
  color: var(--solo-text-secondary);
}
.voucher-footer {
  margin-top: 8px;
  font-size: 12px;
  color: var(--solo-text-muted);
}

/* 确认过账弹窗 */
.post-id-row {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 14px;
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius, 8px);
  background: var(--solo-bg-soft, #f1f4f8);
}

.post-id-main {
  flex: 1;
  min-width: 0;
}

.post-id-title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--solo-text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.post-id-meta {
  margin: 3px 0 0;
  font-size: 12px;
  color: var(--solo-text-muted);
}

.post-id-amount {
  font-size: 20px;
  font-weight: 750;
  white-space: nowrap;
}

.post-lines {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  margin-top: 14px;
}

.post-line-card {
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius, 8px);
  padding: 10px 12px;
  min-width: 0;
}

.post-line-card.debit {
  border-top: 3px solid var(--solo-expense, #bd3d3d);
}

.post-line-card.credit {
  border-top: 3px solid var(--solo-income, #0f7354);
}

.post-line-side {
  margin: 0 0 6px;
  font-size: 11px;
  letter-spacing: 0.5px;
  color: var(--solo-text-muted);
}

.post-line-name {
  margin: 0 0 2px;
  font-size: 13px;
  color: var(--solo-text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.post-line-name b {
  font-weight: 600;
  margin-right: 4px;
}

.post-line-amount {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
  color: var(--solo-text-primary);
}

.post-balance {
  display: flex;
  align-items: center;
  gap: 5px;
  justify-content: center;
  margin: 12px 0 0;
  font-size: 12px;
}

.post-balance.ok {
  color: var(--solo-income, #0f7354);
}

.post-balance.bad {
  color: var(--solo-expense, #bd3d3d);
  font-weight: 600;
}

.post-notes {
  margin-top: 14px;
}

.post-note {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0;
  font-size: 12px;
  color: var(--solo-text-muted);
}

.post-note i {
  color: var(--solo-info, #1747b0);
}

@media (max-width: 640px) {
  .post-lines {
    grid-template-columns: 1fr;
  }
}

/* 人工调整分录 */
.voucher-footer-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 10px;
}
.voucher-editor {
  display: flex;
  flex-direction: column;
}
.voucher-table-edit th,
.voucher-table-edit td {
  padding: 6px 8px;
}
.voucher-table-edit .col-op {
  width: 40px;
  text-align: center;
}
.voucher-add-row {
  display: flex;
  gap: 8px;
  margin-top: 8px;
}
.voucher-draft-summary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px 14px;
  margin-top: 10px;
  font-size: 12px;
  color: var(--solo-text-secondary);
}
.voucher-draft-summary .ok {
  color: var(--solo-income, #0f7354);
  font-weight: 600;
}
.voucher-draft-summary .bad {
  color: var(--solo-expense, #bd3d3d);
  font-weight: 600;
}
.line-name-with-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.line-aux {
  margin-top: 2px;
  font-size: 11px;
  color: var(--solo-text-muted, #6b7280);
}
.vat-exempt-badge {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 1px 6px;
  border-radius: 4px;
  background: rgba(15, 115, 84, 0.1);
  color: var(--solo-income, #0f7354);
  font-size: 11px;
  font-weight: 500;
  cursor: help;
}
.vat-policy-banner {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin-top: 10px;
  padding: 8px 12px;
  border-radius: 6px;
  background: var(--solo-bg-secondary, #f8f9fa);
  border: 1px solid var(--solo-border-light, #eaecf0);
  font-size: 12px;
  line-height: 1.5;
  color: var(--solo-text-secondary, #475467);
}
.vat-policy-banner .banner-icon {
  font-size: 15px;
  color: var(--solo-primary, #1890ff);
  flex-shrink: 0;
  margin-top: 1px;
}
.vat-policy-banner strong {
  color: var(--solo-text-primary, #1d2939);
}
.doc-status-row {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

/* 待入账引导卡片 */
.unposted-guide-card {
  border: 1px dashed var(--solo-border, #dde3ea);
  background: var(--solo-bg-page, #f6f7f9);
}
.unposted-guide-content {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
}
.guide-text {
  flex: 1;
  min-width: 0;
}
.guide-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
  font-weight: 600;
  color: var(--solo-text-primary, #182230);
  flex-wrap: wrap;
}
.guide-title i {
  color: var(--solo-warning, #a05c10);
  font-size: 16px;
}
.guide-desc {
  margin: 6px 0 0;
  font-size: 12.5px;
  color: var(--solo-text-muted, #636e7c);
  line-height: 1.5;
}
.guide-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
}
.editor-tip {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--solo-text-secondary, #586474);
  font-weight: 500;
}
@media (max-width: 640px) {
  .unposted-guide-content {
    flex-direction: column;
    align-items: flex-start;
  }
  .guide-actions {
    width: 100%;
    justify-content: flex-end;
  }
}

</style>
