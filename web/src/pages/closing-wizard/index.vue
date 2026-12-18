<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { usePageRefresh } from '@/composables/usePageRefresh'
import { ref, computed, onMounted, nextTick, watch, h } from 'vue'
import { useRouter } from 'vue-router'
import {
  NAlert,
  NButton,
  NCard,
  NCheckbox,
  NCollapse,
  NCollapseItem,
  NDivider,
  NDropdown,
  NInput,
  NModal,
  NSelect,
  NSpin,
  NSwitch,
  NStep,
  NSteps,
  NText,
  NTag,
  NTooltip,
  type SelectOption,
  useDialog,
  useMessage,
} from 'naive-ui'
import { formatMoney } from '@/utils/format'
import {
  ensurePlatformBillMetas,
  formatReviewVoucherLines,
  getReviewSelectOptions,
  platformBillLabel as platformBillLabelOf,
  resolvePlatformReviewCardState,
} from '@/utils/platformBill'
import { supportsBillPartner } from '@/utils/platformBillPartner'
import { SETTLEMENT_TYPE_LABELS, settlementTypeLabel } from '@/utils/settlementType'
import GuideTrigger from '@/components/business/GuideTrigger.vue'
import PlatformProfileWizardModal from './components/PlatformProfileWizardModal.vue'
import GuideEntryLink from '@/components/business/GuideEntryLink.vue'
import {
  amountClassForDirection,
  invoiceDisplayAmount,
  formatDispositionTag,
  invoiceRowStatus,
  formatDispositionExplanation,
  isSettledAsOfMonth,
  formatAccountPreviewLabel,
  detectPlatformFeeDeductHint,
  formatMatchAccountLabel,
  formatMatchCategoryBasis,
  formatMatchExplanation,
  formatMatchedEntryChipLabel,
  categoryPlainHint,
  parseBankStatementDisplay,
  openingPayrollActionLabel,
  displayEntryTitle,
  isReceiptImportEntry,
  isVatInvoiceEntry,
  receiptKindTagLabel,
  step1DocumentTypeBadge,
  formatOffsetSuggestionNotice,
  formatPreviewWarningMessage,
} from '@/utils/closingWizard'
import {
  buildClosingImportChecklist,
  deriveMissingClosingImports,
  filterStatementsInMonth,
  formatMissingImportLabels,
} from '@/utils/closingImportGaps'
import { useEntryStore } from '@/stores/entry'
import { useDeleteConfirm } from '@/composables/useDeleteConfirm'
import apiClient from '@/api/client'
import { useBackfillConfirm } from '@/composables/backfillConfirm'
import { refreshClosingStatus } from '@/composables/useClosingStatus'
import { useAuthStore } from '@/stores/auth'
import { useWorkspaceViewStore } from '@/stores/workspaceView'
import {
  getClosingReadiness,
  canBatchPostDrafts,
  deriveClosingTasks,
  summarizeFiveChecks,
  countOtherPendingReadiness,
  formatClosingNoticeTitle,
  hasClosingNoticeActions,
  noticeAlertType,
  noticeExportScope,
  type ClosingNotice,
  type ClosingNoticeRecord,
  type ClosingReadinessItem,
  type ClosingTask,
  type ClosingTaskAction,
} from '@/utils/closingReadiness'
import { getFilingObligations, submitPeriodForReview, returnPeriodReview, type FilingObligation, type FilingObligations } from '@/api/accounting'
import {
  BANK_RECEIPT_ACCEPT,
  relinkBankReceipts,
  uploadBankReceipts,
  type BankReceiptUploadResult,
} from '@/api/attachments'
import { loadAccountMapping } from '@/utils/accounting'
import { postingStatusPresentation } from '@/utils/postingStatus'
import ReopenPeriodDialog from './ReopenPeriodDialog.vue'
import AskAiPanel from './AskAiPanel.vue'
import PayrollCheckCard from './components/PayrollCheckCard.vue'
import { usePayrollFlow } from './composables/usePayrollFlow'
import { useClosingImports } from './composables/useClosingImports'
import { useClosingFlow } from './composables/useClosingFlow'
import { useBatchPost } from './composables/useBatchPost'
import { useReconciliationWorkspace } from './composables/useReconciliationWorkspace'
import FileDropzone from '@/components/business/FileDropzone.vue'
import CfoReportModal from './components/CfoReportModal.vue'
import ReceiptImportModal from './components/ReceiptImportModal.vue'
import MailInboxCard from '@/components/business/MailInboxCard.vue'
import MultiInvoiceMatchModal from '@/components/business/MultiInvoiceMatchModal.vue'
import OpeningGateAlert from '@/components/business/OpeningGateAlert.vue'
import { SoloDrawer, SoloEmpty } from '@/components/ui'

// 「重新上传/重新导入」按钮复用拖拽区的文件选择器
const wechatDropzone = ref<InstanceType<typeof FileDropzone> | null>(null)
const invoiceDropzone = ref<InstanceType<typeof FileDropzone> | null>(null)
const showMailInbox = ref(false)
const showDiagnosisModal = ref(false)

const router = useRouter()
const message = useMessage()
const dialog = useDialog()

function openClosingCopilot() {
  const prompt = [
    `请检查 ${targetMonth.value} 月度结账。`,
    '先运行 run_close_checks，只按工具返回的 snapshotHash、findingId、金额和权威 ID 说明阻断项；',
    '需要处理时只创建待确认的修复草稿，不要声称已经入账或结账。',
    '最终锁账由我回到月度结账向导确认。',
  ].join('')
  router.push({ path: '/copilot', query: { q: prompt } })
}

async function handleOpenOrGenerateDiagnosis() {
  if (cfoDiagnosis.value) {
    showDiagnosisModal.value = true
    return
  }
  const ok = await generateDiagnosis(false)
  if (ok) {
    showDiagnosisModal.value = true
  }
}

function openCfoDeepDive() {
  const report = cfoDiagnosis.value
  showDiagnosisModal.value = false
  const headline = report?.headline ? `核心结论：${report.headline}。` : ''
  const firstAction = report?.actionPlan?.[0]?.title
    ? `最优先事项：${report.actionPlan[0].title}。`
    : ''
  const prompt = [
    `请帮我深度复盘 ${targetMonth.value} 的 CFO 经营诊断报告。`,
    headline,
    firstAction,
    '请结合本月损益结构、现金流变化和涉税风险，给出下个月最具体的改善方案与执行步骤。',
  ].filter(Boolean).join('')
  router.push({ path: '/copilot', query: { q: prompt } })
}

/* 行内分类菜单给足宽度，避免长分类名被省略；限高后由 virtual-list 滚动。 */
const CATEGORY_MENU_PROPS = { style: '--n-height: 220px; width: 320px; max-width: calc(100vw - 16px)' }

// 研发类科目要求先选「研发项目 + 费用类别」才能提交，项目没建好就会卡在弹窗里。
// 这里给一个直达研发项目页的出口。弹窗是 Teleport 到 body 的，页面被 KeepAlive
// 缓存后切走，弹窗 DOM 不会跟着走——所以必须先关掉再跳，否则新页面上会压着一个僵尸弹窗。
const goCreateRdProject = () => {
  showManualDialog.value = false
  showPairCategoryDialog.value = false
  showEditVoucherDialog.value = false
  router.push({ path: '/rd-expenses', query: { tab: 'projects' } })
}
const entryStore = useEntryStore()
const authStore = useAuthStore()
const viewStore = useWorkspaceViewStore()
const openingBlocked = computed(() => Boolean(authStore?.openingBalanceRequired))
const { confirmDelete } = useDeleteConfirm()
const currentCompany = computed(
  () => authStore.companies?.find((company) => company.company_id === authStore.currentCompanyId) ?? null,
)
// 导入/对账遇到「所属期间已关账」时的补记确认（不静默换期）
const backfillConfirm = useBackfillConfirm()

/** 确认单据的过账标记：草稿不渲染，保持列表干净；已过账/待复核给出明确标签。 */
function entryPostingStatus(entry: any) {
  return postingStatusPresentation(entry?.voucherStatus || entry?.status)
}

const currentStep = ref(1)

// 步骤变化同步到 URL：否则任何 loadAllData 刷新都会按旧的 query.step 把用户弹回第一步
watch(currentStep, (step) => {
  const route = router.currentRoute.value
  if (String(route.query.step || '') === String(step)) return
  router.replace({ query: { ...route.query, month: targetMonth.value, step: String(step) } })
})
const loading = ref(false)
const periodCloseChecks = ref<any | null>(null)
// 反结账只红冲期末损益结转，已过账业务凭证仍保持 posted。reopened 账期若只按
// 「未结账」展示，会让人误以为系统在结账前就提前过账了，这里显式提示。
const periodWasReopened = computed(() => periodCloseChecks.value?.periodStatus === 'reopened')
// 结账按月、申报按税种：向导要告诉用户「这个月结完，本期该报什么」
const filingInfo = ref<FilingObligations | null>(null)
// Target Month options: every month from the company's book start month to the current month
const now = new Date()
const currentYear = now.getFullYear()
const currentMonth = now.getMonth() // 0-11
const availablePeriods = ref<{ month: string; status: string | null }[]>([])
// 账套启用月：结账月份不能早于它，后端会以 PERIOD_BEFORE_BOOK_START 拒绝
function bookStartMonthKey(): string | null {
  const match = String(currentCompany.value?.startDate || '').match(/^(\d{4})-(0[1-9]|1[0-2])/)
  return match ? `${match[1]}-${match[2]}` : null
}
const defaultPrevMonth = new Date(currentYear, currentMonth - 1, 1)
const defaultPrevMonthKey = `${defaultPrevMonth.getFullYear()}-${String(defaultPrevMonth.getMonth() + 1).padStart(2, '0')}`
// 启用月就是本月的公司：默认上月会落在启用前，直接从启用月开始
const defaultMonthKey = (() => {
  const startKey = bookStartMonthKey()
  return startKey && startKey > defaultPrevMonthKey ? startKey : defaultPrevMonthKey
})()
const targetMonth = ref(defaultMonthKey)
// 待办/关账任务跳入时按 query.month 定位月份（YYYY-MM），step/statement 见 loadAllData
const queryMonth = String(router.currentRoute?.value?.query?.month || '')
const hasQueryMonth = /^\d{4}-\d{2}$/.test(queryMonth)
if (hasQueryMonth) targetMonth.value = queryMonth
let initialPeriodResolved = false
// 期次下拉 = 账套启用月至今 ∪ 有数据的月份，保证启用后无业务的首月也能进入结账流程
const monthOptions = computed(() => {
  const labelOf = (val: string) => {
    const [yearStr, monthStr] = val.split('-')
    return `${yearStr}年${parseInt(monthStr, 10)}月`
  }
  const map = new Map<string, { label: string; value: string }>()
  const addMonth = (d: Date) => {
    const val = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
    map.set(val, { label: labelOf(val), value: val })
  }

  const startKey = bookStartMonthKey()
  if (startKey) {
    const startYear = Number(startKey.slice(0, 4))
    const startMonth = Number(startKey.slice(5, 7)) - 1
    const endMonth = new Date(currentYear, currentMonth, 1)
    for (let d = new Date(startYear, startMonth, 1); d <= endMonth; d = new Date(d.getFullYear(), d.getMonth() + 1, 1)) {
      addMonth(d)
    }
  } else {
    // 账套资料尚未加载或未填写启用日期时，保留原有最近 6 个月的安全兜底
    for (let i = 0; i < 6; i++) {
      addMonth(new Date(currentYear, currentMonth - i, 1))
    }
  }
  for (const item of availablePeriods.value) {
    if (/^\d{4}-\d{2}$/.test(item.month)) {
      map.set(item.month, { label: labelOf(item.month), value: item.month })
    }
  }
  // 显式深链的月份照旧保留；但默认选中的上月若落在启用前，不能混进候选，
  // 否则 getEarliestOpenMonth 会把它当成「最早未结账月」选中。
  if (targetMonth.value && !map.has(targetMonth.value) && (!startKey || targetMonth.value >= startKey || hasQueryMonth)) {
    map.set(targetMonth.value, { label: labelOf(targetMonth.value), value: targetMonth.value })
  }
  return [...map.values()].sort((a, b) => b.value.localeCompare(a.value))
})

function getEarliestOpenMonth(): string {
  const currentKey = `${currentYear}-${String(currentMonth + 1).padStart(2, '0')}`
  const statuses = new Map(availablePeriods.value.map(({ month, status }) => [month, status]))
  const startKey = bookStartMonthKey()
  // 账套启用月还没读到（月份下拉只剩最近 6 个月的兜底）时回落到上月，
  // 否则会按兜底列表取到半年前，用户点开向导却停在老账期。
  if (!startKey) {
    return statuses.get(defaultPrevMonthKey) === 'closed' ? currentKey : defaultPrevMonthKey
  }
  const candidates = monthOptions.value
    .map(option => option.value)
    .filter(month => month >= startKey && month <= currentKey)
    .sort((a, b) => a.localeCompare(b))
  return candidates.find(month => statuses.get(month) !== 'closed') || currentKey
}

// 启用日期可能晚于页面挂载到达（AppLayout 挂载后才拉 profile）：
// 先停在启用前时补一次定位并重载，否则首屏会一直显示不可结账的月份。
watch(
  () => currentCompany.value?.startDate,
  () => {
    if (hasQueryMonth) return
    const startKey = bookStartMonthKey()
    if (!startKey || targetMonth.value >= startKey) return
    targetMonth.value = getEarliestOpenMonth()
    if (initialPeriodResolved) loadAllData()
  },
)

const closedQuarter = computed(() => {
  if (!targetMonth.value) return ''
  const [yearStr, monthStr] = targetMonth.value.split('-')
  const monthNum = parseInt(monthStr, 10)
  const q = Math.ceil(monthNum / 3)
  return `${yearStr}-Q${q}`
})

const isQuarterEndMonth = computed(() => {
  if (!targetMonth.value) return false
  const monthStr = targetMonth.value.split('-')[1]
  return ['03', '06', '09', '12'].includes(monthStr)
})

const nextClosingMonth = computed(() => {
  const match = String(targetMonth.value || '').match(/^(\d{4})-(\d{2})$/)
  if (!match) return ''
  const nextDate = new Date(Number(match[1]), Number(match[2]), 1)
  const nextKey = `${nextDate.getFullYear()}-${String(nextDate.getMonth() + 1).padStart(2, '0')}`
  const currentKey = `${currentYear}-${String(currentMonth + 1).padStart(2, '0')}`
  return nextKey <= currentKey ? nextKey : ''
})

function goNextClosingMonth() {
  if (!nextClosingMonth.value) return
  targetMonth.value = nextClosingMonth.value
  currentStep.value = 1
  router.replace({ query: { month: nextClosingMonth.value, step: '1' } })
  void loadAllData()
}

function formatCeremonyTodo(item: { title?: string; desc?: string }) {
  const rawTitle = String(item.title || '')
  const rawDesc = String(item.desc || '')
  if (!/^逾期未申报\s*-\s*/.test(rawTitle)) {
    return { overdueBadge: '', title: rawTitle, desc: rawDesc }
  }
  const overdueMatch = rawDesc.match(/已?(逾期\s*\d+\s*天)/)
  const overdueBadge = overdueMatch ? overdueMatch[1].replace(/\s+/g, ' ').trim() : '逾期'
  const title = rawTitle.replace(/^逾期未申报\s*-\s*/, '').trim()
  const firstClause = (rawDesc.split('。')[0] || '')
    .replace(/[（(]已?逾期[^)）]*[)）]/g, '')
    .trim()
  return { overdueBadge, title, desc: firstClause }
}

// Real Unmatched Data lists
// ponytail: explicit detection of zero-transaction periods to prevent false "ready to close" reports
const confirmZeroActivity = ref(false)

// 期间归集以记账期间为准：补记凭证的业务日期在上个月，按 occurDate 过滤会让它
// 在自己的记账期间里消失（与凭证列表同一处坑）。
const entryPeriod = (e: any): string =>
  String(e.period || '').slice(0, 7) || String(e.occurDate || '').slice(0, 7)

const monthEntries = computed(() =>
  entryStore.activeEntries.filter(e =>
    entryPeriod(e) === targetMonth.value &&
    (e as any).entryType !== 'closing' &&
    !(e as any).isClosingTransfer
  )
)
const monthStatements = computed(() =>
  filterStatementsInMonth(rawStatements.value, targetMonth.value)
)
const monthInvoices = computed(() =>
  invoicesList.value.filter(inv => (inv.period || String(inv.date || '').slice(0, 7)) === targetMonth.value)
)
const isZeroRecordMonth = computed(() =>
  monthEntries.value.length === 0 &&
  monthStatements.value.length === 0 &&
  monthInvoices.value.length === 0
)
// 本月是否导入过资料：发票 / 银行流水 / 平台账单任一非空。平台账单记录是后台异步
// 加载，首屏判定时可能还没到——此时按「未导入」保守处理（停在第一步，不自动跳）。
const hasImportedMaterial = computed(() =>
  monthInvoices.value.length > 0 ||
  monthStatements.value.length > 0 ||
  wechatBillRecords.value.length > 0
)
// 拖拽上传的校验失败提示（统一入口）
function onFileError(msg: string) {
  message.error(msg)
}

// 启用日期拦截是「账套配置问题」而非数据问题，一键直达编辑弹窗修正
function gotoAdjustStartDate() {
  const companyId = authStore.currentCompanyId
  router.push({ path: '/mine/companies', query: companyId ? { edit: companyId } : {} })
}

function apiErrorMessage(err: any, fallback: string) {
  const detail = (err as { response?: { data?: { detail?: unknown } } } | null)?.response?.data?.detail
  if (typeof detail === 'string' && detail.trim()) return detail
  if (detail && typeof detail === 'object' && 'message' in detail) {
    const msg = (detail as { message?: unknown }).message
    if (typeof msg === 'string' && msg.trim()) return msg
  }
  const raw = err as { message?: unknown } | null
  if (typeof raw?.message === 'string' && raw.message.trim()) return raw.message
  return fallback
}

// 工资计提核对状态（状态/请求/口径已拆入 composables/usePayrollFlow；发放与扣缴随银行流水自动核销）
const {
  payrollAccrued,
  payrollPendingReview,
  employees,
  showSalaryTable,
  missingEmployeesSignal,
  missingEmployeesWaived,
  waiveMissingEmployees,
  restoreMissingEmployees,
  hasBlockingPayroll,
  totalNetSalary,
  totalCompanyCost,
  payrollAllSettled,
  payrollCarryForward,
  loadSalarySheet,
  handleAccruePayroll,
} = usePayrollFlow({
  month: targetMonth,
  loading,
  entryStore,
  reloadAll: loadAllData,
})

// 三类导入流程（平台账单/发票/银行，状态与请求已拆入 composables/useClosingImports）
const {
  platformBillPlatform,
  platformBillSupportsPartner,
  supportedPlatformsHint,
  lastFailedPlatformBillFile,
  wechatBillRows,
  wechatBillSummary,
  wechatBillImported,
  wechatBillImporting,
  wechatImportMode,
  billPartnerOptions,
  billPartnerOptionsLoading,
  applyRowBillPartner,
  wechatBillParseError,
  wechatBillParseWarnings,
  wechatBillParseErrors,
  wechatBillStagedReviewPreview,
  platformBillReviewItems,
  wechatBillReviewSuggestingAll,
  wechatBillFailures,
  wechatBillRecords,
  wechatBillRecordsSummary,
  loadWechatBillRecords,
  loadPlatformBillReviewItems,
  processWechatBillFile,
  suggestAllReviewItems,
  suggestSingleReviewItem,
  confirmSingleReviewItem,
  toggleSkipReviewItem,
  removeWechatRow,
  confirmWechatBillImport,
  processInvoiceFile,
  processInvoiceFiles,
  handleDeleteInvoice,
  toggleArchiveMode,
  bankUploadResult,
  processBankFile,
  selectedClosingBankAccountId,
  isMultiBankAccount,
  closingBankAccountOptions,
  loadClosingBankAccounts,
} = useClosingImports({
  month: targetMonth,
  loading,
  entryStore,
  reloadAll: loadAllData,
})

const showBankImportDetailModal = ref(false)
watch(bankUploadResult, (res) => {
  if (!res) {
    showBankImportDetailModal.value = false
  } else if (res.errors > 0 || res.skipped > 0 || res.dateSkips.totalDateSkipped > 0) {
    showBankImportDetailModal.value = true
  }
})

const platformBillLabel = computed(() => platformBillLabelOf(platformBillPlatform.value))
const showPlatformProfileModal = ref(false)
const platformProfileModalTab = ref<'wizard' | 'manage'>('wizard')

function openPlatformProfileWizard(tab: 'wizard' | 'manage' = 'wizard') {
  platformProfileModalTab.value = tab
  showPlatformProfileModal.value = true
}

async function handlePlatformProfileSaved(payload: { profileKey: string; label: string; file: File | null }) {
  await ensurePlatformBillMetas(true)
  if (payload.file) {
    await processWechatBillFile(payload.file)
  }
}

async function handlePlatformProfileDeleted() {
  await ensurePlatformBillMetas(true)
}

function reviewSelectOptions(flowDirection: 'inflow' | 'outflow', currentValue?: string): SelectOption[] {
  return getReviewSelectOptions(flowDirection, currentValue).map((o) => ({
    label: o.label,
    value: o.value,
  }))
}

function reviewCardState(item: (typeof platformBillReviewItems.value)[number]) {
  return resolvePlatformReviewCardState(item)
}

const showPlatformReviewDialog = ref(false)
const platformReviewDialogFingerprint = ref<string | null>(null)
const platformReviewAiOpen = ref(true)
const platformReviewSummaryOpen = ref(false)
const platformReviewDialogTarget = computed(() =>
  platformBillReviewItems.value.find(
    (item) => item.dedupFingerprint === platformReviewDialogFingerprint.value,
  ) || null,
)
const platformReviewDialogState = computed(() =>
  platformReviewDialogTarget.value ? reviewCardState(platformReviewDialogTarget.value) : null,
)

function openPlatformReviewDialog(dedupFingerprint: string) {
  platformReviewDialogFingerprint.value = dedupFingerprint
  platformReviewAiOpen.value = true
  platformReviewSummaryOpen.value = false
  showPlatformReviewDialog.value = true
}

async function handleConfirmPlatformReviewFromDialog() {
  const target = platformReviewDialogTarget.value
  if (!target) return
  await confirmSingleReviewItem(target.dedupFingerprint)
  if (!platformReviewDialogTarget.value || platformReviewDialogTarget.value.uiStatus === 'confirmed') {
    showPlatformReviewDialog.value = false
  }
}

// 邮件收件箱「导入」：附件构造 File 后路由到对应解析向导（与手动上传同一条链路，
// 解析预览后仍由用户确认入账；重复防线在业务层去重）
const INBOX_IMPORT_ROUTES: Record<string, (file: File) => unknown> = {
  invoice: processInvoiceFile,
  bank: processBankFile,
  wechat_bill: processWechatBillFile,
  alipay_bill: processWechatBillFile,
}
function handleInboxImport({ kind, file }: { kind: string; file: File }) {
  const route = INBOX_IMPORT_ROUTES[kind]
  if (route) route(file)
}

// 批量过账域（状态/请求已拆入 composables/useBatchPost）
const {
  showVoucherModal,
  voucherModalLoading,
  batchPostConfirmVisible,
  showVerifiedEntries,
  batchPostWalkthrough,
  batchPostWalkthroughTotal,
  walkthroughIndex,
  currentVoucherEntry,
  batchPostEntries,
  preCloseMetrics,
  preCloseReviewGroups,
  openVoucherModal,
  openBatchPostConfirm,
  startWalkthrough,
  advanceWalkthrough,
  startWalkthroughFromConfirm,
  modalVoucherLines,
  modalDebitTotal,
  modalCreditTotal,
} = useBatchPost({
  month: targetMonth,
  entryPeriod,
  entryStore,
  reloadAll: loadAllData,
  errorMessage: apiErrorMessage,
})

// 对账工作台（AI 建议/配对/批量确认/分类编辑/处置/速记）已整体拆入
// composables/useReconciliationWorkspace.ts，按名解构保持模板兼容。
const {
  rawStatements,
  bankStatements,
  invoicesList,
  monthInvoiceRows,
  showInvoiceDetails,
  selectedInvoiceIds,
  selectedBank,
  matchedPairs,
  persistedMatchedPairs,
  aiSuggestionsLoading,
  filterUnmatchedData,
  loadAiSuggestions,
  loadReconciliationHealth,
  deletePair,
  matchUndoableEntries,
  undoMatchEntry,
  safeFloat,
  isItemAutoMatched,
  unmatchedInvoices,
  buildPersistedMatchedPairs,
  allUnmatchedEntries,
  unmatchedStatements,
  historicalUnmatchedStatements,
  reconciliationStats,
  reconciliationHealthSummary,
  hasBlockingReconciliationRisk,
  getAiSuggestion,
  hasExistingEntrySuggestion,
  suggestedSubAccountOf,
  isFallbackSuggestion,
  pairCategoryPreview,
  CATEGORY_OPTIONS,
  loadCompanyAccounts,
  manualCategoryQuery,
  pairCategoryQuery,
  editVoucherCategoryQuery,
  manualCategoryOptions,
  pairCategoryOptions,
  editVoucherCategoryOptions,
  refreshCategoryOptions,
  categoryValueNatureLabel,
  filterCategory,
  renderCategoryLabel,
  renderCategoryTag,
  rdProjectOptions,
  rdExpenseTypeOptions,
  loadRdOptions,
  isRdCategoryValue,
  showManualDialog,
  manualTarget,
  manualForm,
  manualSubmitting,
  manualAiLoading,
  manualAdvancedOpen,
  manualSuggestionMeta,
  showPairCategoryDialog,
  pairCategoryTarget,
  pairCategoryForm,
  pairCategorySubmitting,
  showEditVoucherDialog,
  editVoucherForm,
  editVoucherSaving,
  editVoucherTargetEntry,
  editVoucherBatchSiblings,
  editVoucherApplyToSiblings,
  cleanStatementTitle,
  suggestionAccountPreview,
  rowCategoryChoice,
  ambiguityGroupOf,
  effectiveSuggestion,
  findRefundPairPartner,
  askAiVisible,
  askAiStmt,
  askAiPrompt,
  askAiCandidateLines,
  askAiMode,
  askAiStatementIds,
  triageTargetStatements,
  openAskAi,
  openReconciliationTriage,
  handleTriageBundleResolved,
  handleAskAiAccept,
  openManualClassify,
  openPairCategoryDialog,
  handlePairCategorySave,
  openEditVoucher,
  setEditVoucherSettlement,
  editableMatchedEntryOf,
  saveEditVoucher,
  refreshManualAiSuggestion,
  handleManualCategoryChange,
  handleManualPartnerChange,
  handleManualClassify,
  manualPartnerPreview,
  manualPartnerPreviewLoading,
  manualPartnerNotesOpen,
  manualPartnerSelectOptions,
  isManualPartnerCategory,
  formatBankManualBalanceSummary,
  statementTierFilter,
  selectedStatementIds,
  rememberRuleOnConfirm,
  lastConfirmedAction,
  undoingLastConfirm,
  undoLastConfirmed,
  dismissLastConfirmed,
  getPayrollSettlement,
  payrollDiagnosisOf,
  payrollHistoricalOpeningOf,
  advancePayableOf,
  advancePayableSourceText,
  receivableSettlementOf,
  handleReceivableAsNewIncome,
  invoiceReimbursementOf,
  statementPlatformFeeHintOf,
  fallbackMatchedEntriesOf,
  matchedFallbackCategoryOf,
  handleAdvanceAsNewExpense,
  isSelectableForBatch,
  isNeedsAttentionStatement,
  suggestionBadgeLabel,
  selectableBatchStatements,
  readyStatements,
  attentionStatements,
  filteredUnmatchedStatements,
  toggleStatementSelection,
  allSelectableChecked,
  someSelectableChecked,
  toggleSelectAllStatements,
  batchTargetStatements,
  batchConfirming,
  handleBatchConfirmRules,
  quickSubmittingId,
  handlePayrollSettlementAction,
  handlePayrollSupplementAction,
  handleHistoricalOpeningPayrollAction,
  handleAcceptSuggested,
  handleQuickSelectCategory,
  findMatchingInvoiceForStatement,
  findStatementCandidateForEntry,
  sameCounterpartyStatementsOf,
  statementCandidateText,
  handleEntryPaid,
  beginDisposition,
  acceptPendingDisposition,
  cancelDisposition,
  setDispositionCategory,
  dispositionRecommendationReason,
  dispositionPreviewOf,
  dispositionPreviewDebitLines,
  dispositionPreviewCreditLines,
  dispositionCategorySelectGroups,
  expandedDispositionEntryId,
  dispositionChoice,
  dispositionRecommendation,
  dispositionCategorySelected,
  dispositionPreview,
  dispositionSubmittingId,
  dispositionRdEnabled,
  rdChoiceOf,
  setDispositionRdField,
  effectiveRdProjectOptions,
  editVoucherBusinessContext,
  editVoucherAiLoading,
  editVoucherAiSuggestion,
  editVoucherPreview,
  refreshEditVoucherAi,
  loadEditVoucherPreview,
  openPendingEntryEdit,
  resetEntryDisposition,
  canResetEntryDisposition,
  dispositionResettingId,
  employeePayerOptions,
  pendingEntryList,
  redOffsetInvoicePairs,
  isRedInvoiceEntry,
  bankMatchedPendingEntriesCount,
  inTransitPlatformBills,
  entryIsOutflow,
  confirmedExceptionEntries,
  unreimbursedAdvanceEntries,
  loadAdvanceBalances,
  shareholderPayerOptions,
  loadShareholderOptions,
  bossLedgerSummary,
  pendingInvoiceList,
  unpaidInvoiceCount,
  handleMatchInvoiceDirect,
  getMultiMatchCandidatesForStatement,
  confirmMultiMatch,
  bossExpenseOptions,
  bossIncomeOptions,
  priorPaidCandidatesLoading,
  priorPaidLinkingId,
  expandedPriorPaidEntryId,
  loadPriorPaymentCandidates,
  priorPaidSuggestionOf,
  dispositionOffsetAccount,
  dispositionOffsetPartner,
  prepaidOffsetSuggestionOf,
  prepaidOffsetOptionsFor,
  advanceOffsetSuggestionOf,
  advanceOffsetOptionsFor,
  advanceOffsetPartnerOptionsFor,
  setDispositionOffsetAccount,
  setDispositionOffsetPartner,
  beginPrepaidOffset,
  beginAdvanceOffset,
  priorPaidListFor,
  priorPaidCandidateTitle,
  linkToPriorPayment,
  pendingCategoryFilter,
  pendingCategoryBuckets,
  filteredPendingEntryList,
  selectedPendingIds,
  selectedPendingEntries,
  selectedPendingDirection,
  selectedPendingSummary,
  visibleCompatibleSelectableEntries,
  allVisiblePendingSelected,
  someVisiblePendingSelected,
  batchDispositionSubmitting,
  pendingCheckboxDisabledReason,
  togglePendingEntrySelected,
  toggleSelectAllPending,
  clearPendingSelection,
  batchAcceptPendingDisposition,
} = useReconciliationWorkspace({
  month: targetMonth,
  currentStep,
  entryPeriod,
  entryStore,
  backfillConfirm,
  openVoucherModal,
  scrollIntoBank,
  employees,
  currentVoucherEntry,
  reloadAll: loadAllData,
  apiErrorMessage,
})
// 供单测断言全量常见分类清单
void CATEGORY_OPTIONS

const editVoucherAiOpen = ref(true)
const editVoucherTitleOpen = ref(false)
watch(showEditVoucherDialog, (open) => {
  if (open) {
    editVoucherAiOpen.value = true
    editVoucherTitleOpen.value = false
  }
})

const manualAiOpen = ref(true)
watch(showManualDialog, (open) => {
  if (open) {
    manualAiOpen.value = true
  }
})

function liveMatchedEntryOf(stmt: any): any | undefined {
  const sug = getAiSuggestion(stmt?.id)
  if (!sug || sug.type !== 'match') return undefined
  const id = String(sug.matchedEntryId || sug.matchedEntryIds?.[0] || '')
  return id ? entryStore.activeEntries.find((item: any) => String(item.id) === id) : undefined
}

function matchExplanationOf(stmt: any): string {
  const sug = getAiSuggestion(stmt?.id)
  if (!sug || sug.type !== 'match') return ''
  return formatMatchExplanation(sug, liveMatchedEntryOf(stmt))
}

function matchAccountLabelOf(stmt: any): string {
  const sug = getAiSuggestion(stmt?.id)
  if (!sug || sug.type !== 'match') return ''
  return formatMatchAccountLabel(sug, liveMatchedEntryOf(stmt))
}

function matchCategoryBasisOf(stmt: any): string {
  const sug = getAiSuggestion(stmt?.id)
  if (!sug || sug.type !== 'match') return ''
  return formatMatchCategoryBasis(sug, liveMatchedEntryOf(stmt))
}

const showMultiMatchModal = ref(false)
const multiMatchTargetStmt = ref<any | null>(null)
const multiMatchInitialIds = ref<string[]>([])
const multiMatchSubmitting = ref(false)
const multiMatchCandidates = computed(() =>
  multiMatchTargetStmt.value ? getMultiMatchCandidatesForStatement(multiMatchTargetStmt.value) : [],
)

function openMultiMatchModal(stmt: any, initialIds: string[] = []) {
  multiMatchTargetStmt.value = stmt
  multiMatchInitialIds.value = [...initialIds]
  showMultiMatchModal.value = true
}

async function handleConfirmMultiMatch(entryIds: string[]) {
  if (!multiMatchTargetStmt.value || !entryIds.length || multiMatchSubmitting.value) return
  multiMatchSubmitting.value = true
  try {
    const ok = await confirmMultiMatch(multiMatchTargetStmt.value, entryIds)
    if (ok) {
      showMultiMatchModal.value = false
    }
  } finally {
    multiMatchSubmitting.value = false
  }
}

const monthSalesInvoiceCount = computed(() =>
  monthInvoiceRows.value.filter((inv) => isVatInvoiceEntry(inv) && inv.direction === 'income').length,
)
const monthPurchaseInvoiceCount = computed(() =>
  monthInvoiceRows.value.filter((inv) => isVatInvoiceEntry(inv) && inv.direction === 'expense').length,
)
const monthVatInvoiceCount = computed(() =>
  monthSalesInvoiceCount.value + monthPurchaseInvoiceCount.value,
)
const invoiceContinueUploadLabel = computed(() => {
  if (monthVatInvoiceCount.value === 0) {
    return '+ 上传发票'
  }
  if (monthSalesInvoiceCount.value > 0 && monthPurchaseInvoiceCount.value === 0) {
    return '+ 上传收票表（进项）'
  }
  if (monthPurchaseInvoiceCount.value > 0 && monthSalesInvoiceCount.value === 0) {
    return '+ 上传开票表（销项）'
  }
  return '+ 继续上传发票'
})
const invoiceDropzoneTitle = computed(() => {
  if (monthVatInvoiceCount.value === 0) {
    return '点击或拖拽开票表 / 收票表上传'
  }
  if (monthSalesInvoiceCount.value > 0 && monthPurchaseInvoiceCount.value === 0) {
    return '继续拖拽或点击上传「收票表（进项发票）」'
  }
  if (monthPurchaseInvoiceCount.value > 0 && monthSalesInvoiceCount.value === 0) {
    return '继续拖拽或点击上传「开票表（销项发票）」'
  }
  return '继续拖拽或点击追加上传发票 Excel'
})

// 「修改凭证」弹窗：从待确认卡片进入时带出第一步选的付款人；
// 已过账凭证只能红冲重记，标题与自定义分录在弹窗里锁住。
const editVoucherIsPosted = computed(() => {
  const entry = editVoucherTargetEntry.value
  return String(entry?.voucherStatus || entry?.status || '') === 'posted'
})
// 弹窗里当前付款来源的白话说明：与第二步卡片同一套语义，改了立刻可见
const editVoucherIsOutflowEntry = computed(() =>
  !editVoucherTargetEntry.value || entryIsOutflow(editVoucherTargetEntry.value),
)
const editVoucherPayerSummary = computed(() => {
  const form = editVoucherForm.value
  const outflow = editVoucherIsOutflowEntry.value
  if (form.paymentStatus === 'unpaid') {
    return outflow ? '还没付款（挂应付）' : '客户未付款（挂应收）'
  }
  const payer = String(form.payer || '')
  if (!payer) return ''
  if (payer === 'boss_personal') {
    return outflow ? '老板个人垫付（免税报销）' : '老板私户代收'
  }
  if (payer.startsWith('employee_personal')) {
    const name = payer.split(':')[1]
    return name ? `员工垫付（${name}）` : '员工垫付'
  }
  if (payer.startsWith('shareholder_personal')) {
    const name = payer.split(':')[1]
    return name ? `股东垫付（${name}）` : '股东垫付'
  }
  if (payer === 'prepaid_deduct') return '预存扣款'
  if (payer === 'platform_balance') return '在平台未提现'
  if (payer === 'platform_fee_deduct') return '平台收款坐扣（还原毛收入）'
  if (payer === 'platform_fee_receivable') return '平台坐扣（冲减应收差额）'
  return outflow ? '公司账户付款' : '公司账户收款'
})

const platformFeeDeductOptions = [
  { label: '还原毛收入（公户按净额入收入，未开全额销项票）', key: 'platform_fee_deduct' },
  { label: '冲减应收差额（已开全额销项票，应收比实收多这笔）', key: 'platform_fee_receivable' },
]

function platformFeeDeductLabel(key: string): string {
  return key === 'platform_fee_receivable'
    ? '平台坐扣·冲减应收差额（核销应收账款）'
    : '平台坐扣·还原毛收入（补足销售额与增值税）'
}

function platformFeeHintOf(entry: any) {
  return detectPlatformFeeDeductHint(entry, monthStatements.value)
}
const editVoucherPayerNeedsReimbursement = computed(() => {
  const form = editVoucherForm.value
  if (form.paymentStatus === 'unpaid' || editVoucherIsOutflowEntry.value === false) return false
  return form.payer === 'boss_personal' || String(form.payer || '').startsWith('employee_personal')
})

// 第 1 步「单据未上传」提示：三类单据统一按本月口径判定（银行流水不再是账套全量），
// 派生逻辑收敛在 utils/closingImportGaps，状态条、卡片标签与跳转确认共用同一份结论。
const missingImportGaps = computed(() =>
  deriveMissingClosingImports({
    invoiceCount: monthVatInvoiceCount.value,
    wechatBillCount: wechatBillRecordsSummary.value.total || wechatBillRecords.value.length,
    bankStatementCount: monthStatements.value.length,
  })
)
// 零账目月不催上传：第 3 步已有「零业务确认」横幅兜底，这里再催一遍是噪音
const showImportGapWarning = computed(() =>
  !isZeroRecordMonth.value && missingImportGaps.value.length > 0
)
const importGapWarningText = computed(() => {
  const wechatCount = wechatBillRecordsSummary.value.total || wechatBillRecords.value.length
  const imported: string[] = []
  if (monthVatInvoiceCount.value > 0) imported.push(`发票 ${monthVatInvoiceCount.value} 张`)
  if (monthReceiptImportCount.value > 0) imported.push(`其他凭证 ${monthReceiptImportCount.value} 张`)
  if (wechatCount > 0) imported.push(`平台账单 ${wechatCount} 笔`)
  if (monthStatements.value.length > 0) imported.push(`银行流水 ${monthStatements.value.length} 笔`)
  const importedPart = imported.length > 0 ? `已导入：${imported.join(' · ')}；` : ''
  return `${importedPart}还未上传：${formatMissingImportLabels(missingImportGaps.value)} —— 上传后系统才能自动记账与对账`
})

// 卡片「还没导入」标签：整体有缺失提示时升为警告色，零账目月保持中性灰
function importCardTagType(
  hasData: boolean,
  filledType: 'info' | 'success' | 'default',
): 'info' | 'success' | 'warning' | 'default' {
  if (hasData) return filledType
  return showImportGapWarning.value ? 'warning' : 'default'
}

// ── 其他入账凭证（财政非税票据 / 完税证明 / 境外账单 / 收据） ──
const showReceiptImportModal = ref(false)
const monthReceiptImportCount = computed(() =>
  monthInvoiceRows.value.filter((inv) => isReceiptImportEntry(inv)).length,
)

async function handleReceiptImported() {
  await loadAllData()
}

// ── 银行电子回单 & 标准对账单上传 ──
const bankReceiptInputRef = ref<HTMLInputElement | null>(null)
const bankReceiptUploading = ref(false)
const bankReceiptRelinking = ref(false)
const bankReceiptResult = ref<BankReceiptUploadResult | null>(null)

function triggerBankReceiptUpload() {
  bankReceiptInputRef.value?.click()
}

async function handleBankReceiptFiles(event: Event) {
  const input = event.target as HTMLInputElement | null
  const files = input?.files ? Array.from(input.files) : []
  if (input) input.value = ''
  if (!files.length) return
  bankReceiptUploading.value = true
  try {
    const res = await uploadBankReceipts(files, true)
    bankReceiptResult.value = res
    const { receiptTotal, matchedCount, parkedCount, statementPdfCount, duplicateCount } = res.summary
    const parts: string[] = []
    if (receiptTotal > 0) parts.push(`拆出回单 ${receiptTotal} 笔（已挂流水 ${matchedCount}，待挂 ${parkedCount}）`)
    if (statementPdfCount > 0) parts.push(`对账单 PDF ${statementPdfCount} 份`)
    if (duplicateCount > 0) parts.push(`重复跳过 ${duplicateCount} 份`)
    message.success(parts.length ? parts.join(' · ') : '回单文件处理完成')
  } catch (err) {
    message.error((err as { response?: { data?: { detail?: string } } })?.response?.data?.detail || '上传银行回单失败')
  } finally {
    bankReceiptUploading.value = false
  }
}

async function handleRelinkBankReceipts() {
  bankReceiptRelinking.value = true
  try {
    const res = await relinkBankReceipts()
    if (bankReceiptResult.value) {
      bankReceiptResult.value = {
        ...bankReceiptResult.value,
        summary: {
          ...bankReceiptResult.value.summary,
          matchedCount: bankReceiptResult.value.summary.matchedCount + res.relinked,
          parkedCount: Math.max(0, bankReceiptResult.value.summary.parkedCount - res.relinked),
        },
      }
    }
    message.success(res.relinked > 0 ? `已自动挂接 ${res.relinked} 笔银行回单到流水` : '当前没有可新挂接的待匹配回单')
  } catch {
    message.error('重新匹配回单失败')
  } finally {
    bankReceiptRelinking.value = false
  }
}

const pendingPlatformReviewItems = computed(() =>
  platformBillReviewItems.value.filter((item) => item.uiStatus === 'pending'),
)
const hasUnanalyzedPlatformReviewItems = computed(() =>
  pendingPlatformReviewItems.value.some((item) => !item.suggestion),
)
const allPlatformReviewHighConf = computed(() =>
  pendingPlatformReviewItems.value.length > 0
  && pendingPlatformReviewItems.value.every((item) => reviewCardState(item).isHighConf),
)
const skippedPlatformReviewItems = computed(() =>
  platformBillReviewItems.value.filter((item) => item.uiStatus === 'skipped'),
)

const readinessItems = computed(() => getClosingReadiness(periodCloseChecks.value))
const closingTasks = computed<ClosingTask[]>(() => {
  const tasks = deriveClosingTasks(periodCloseChecks.value)
  if (pendingEntryList.value.length > 0) {
    return [
      {
        id: 'pending-entries',
        title: `还有 ${pendingEntryList.value.length} 笔单据待确认款项去向`,
        count: pendingEntryList.value.length,
        detail: '这些发票或日常收支在公户未查到对应流水，请先返回第二步确认实际收付款方式（未付款 / 老板垫付 / 私户收款等）后再结账。',
        affects: ['资金与往来余额', '利润表与资产负债表'],
        actions: [{ label: '返回第二步确认', kind: 'detail' }],
        severity: 'blocked',
      },
      ...tasks,
    ]
  }
  return tasks
})
const step2AllDone = computed(() =>
  unmatchedStatements.value.length === 0
  && pendingPlatformReviewItems.value.length === 0
  && pendingEntryList.value.length === 0
  && !hasBlockingPayroll.value,
)

// 五项核对常显条：把结账检查里最核心的五项从折叠明细提到顶部，
// 关账前一眼看到「账证 / 账账 / 账实 / 账表 / 申报」是否都通过。
// 其余准备项（折旧、摊销、工资、关账顺序）仍在下方清单里逐项展开。
const fiveCheckItems = computed(() => summarizeFiveChecks(readinessItems.value))
const otherReadinessPending = computed(() => countOtherPendingReadiness(readinessItems.value))
const preCloseEndorsements = computed(() => [
  {
    key: 'balanced',
    label: preCloseMetrics.value.allBalanced ? '借贷已平衡' : '部分凭证待核对借贷',
    ok: preCloseMetrics.value.allBalanced,
  },
  {
    key: 'reconciled',
    label: fiveCheckItems.value.some(item => item.status === 'blocked') ? '有核对项待处理' : '票流已勾稽',
    ok: !fiveCheckItems.value.some(item => item.status === 'blocked'),
  },
  {
    key: 'no-auto-tax',
    label: '不涉及自动报税',
    ok: true,
  },
])

// 提示项：跨期未处理单据 / 本期补记。不阻断结账，只要求用户知情。
const closingNotices = computed<ClosingNotice[]>(() => periodCloseChecks.value?.notices ?? [])

// 向导是「月度」的，但申报是「分税种」的：只显示与本期结账真正相关的两类申报义务，
// 个税扣缴、印花税等留给申报作业台，避免向导变成税务清单。
const MAIN_FILING_KINDS = new Set(['vat', 'cit', 'business_income_iit_prepay'])
const mainFilingObligations = computed<FilingObligation[]>(() =>
  (filingInfo.value?.obligations || []).filter(item => MAIN_FILING_KINDS.has(item.taxKind)),
)

function openBetaContactModal() {
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent('solo:open-beta-contact'))
  }
}

function goFilingPackage(item?: FilingObligation) {
  const period = item?.period || filingInfo.value?.quarter
  if (!period) return
  router.push({ path: '/tax-filing', query: { period } })
}

// 往来款项明细穿透抽屉 (方案 B: 结账上下文穿透 + 外部业务台账直达)
type BossLedgerDetailType = 'customer_owes' | 'supplier_owes' | 'boss_and_emp' | null
const activeBossLedgerType = ref<BossLedgerDetailType>(null)
const showBossLedgerDrawer = ref(false)

function openBossLedgerDetail(type: 'customer_owes' | 'supplier_owes' | 'boss_and_emp') {
  activeBossLedgerType.value = type
  showBossLedgerDrawer.value = true
}

const currentBossLedgerDetail = computed(() => {
  if (!activeBossLedgerType.value) return null
  if (activeBossLedgerType.value === 'customer_owes') {
    const list = confirmedExceptionEntries.value.filter(
      (e) => e.paymentStatus === 'unpaid' && e.direction === 'income' && !isSettledAsOfMonth(e, targetMonth.value),
    )
    return {
      type: 'customer_owes' as const,
      title: '客户欠款明细（应收账款）',
      amountLabel: '本月汇总金额',
      amount: bossLedgerSummary.value.customerOwes,
      count: bossLedgerSummary.value.customerCount,
      bossOnly: 0,
      empOnly: 0,
      shareholderOnly: 0,
      advanceBreakdown: null,
      tip: '本月销项发票或应收业务中，客户尚未完成公户支付的款项。等公户收到回款流水时，系统将自动对账核销。',
      targetRoute: '/invoices',
      targetQuery: { direction: 'income', month: targetMonth.value },
      targetLabel: '前往发票台账（销项） ↗',
      entries: list,
    }
  }
  if (activeBossLedgerType.value === 'supplier_owes') {
    const list = confirmedExceptionEntries.value.filter(
      (e) => e.paymentStatus === 'unpaid' && e.direction === 'expense' && !isSettledAsOfMonth(e, targetMonth.value),
    )
    return {
      type: 'supplier_owes' as const,
      title: '待付供应商款明细（应付挂账）',
      amountLabel: '本月汇总金额',
      amount: bossLedgerSummary.value.companyOwesSupplier,
      count: bossLedgerSummary.value.supplierCount,
      bossOnly: 0,
      empOnly: 0,
      shareholderOnly: 0,
      advanceBreakdown: null,
      tip: '本月进项发票或应付业务中，公司尚未付款挂账的款项。后续从公司银行公户付款打款时，系统将自动核销。',
      targetRoute: '/invoices',
      targetQuery: { direction: 'expense', month: targetMonth.value },
      targetLabel: '前往发票台账（进项） ↗',
      entries: list,
    }
  }
  if (activeBossLedgerType.value === 'boss_and_emp') {
    const list = unreimbursedAdvanceEntries.value
    const summary = bossLedgerSummary.value
    return {
      type: 'boss_and_emp' as const,
      title: '公司欠老板/员工垫付款明细',
      amountLabel: summary.fromAdvanceLedger ? `截至 ${targetMonth.value} 待报销余额` : '本月待报销金额',
      amount: summary.companyOwesBossAndEmp,
      count: list.length,
      bossOnly: summary.bossOnly,
      empOnly: summary.empOnly,
      shareholderOnly: summary.shareholderOnly,
      advanceBreakdown: summary.fromAdvanceLedger
        ? {
            opening: summary.advanceOpening,
            occurred: summary.advanceMonthOccurred,
            reimbursed: summary.advanceMonthReimbursed,
          }
        : null,
      tip: '以下为截至本期末尚未报销的垫付单据。公户资金充裕时，可通过公对私转账归还个人并在对账中核销，属于往来款返还不涉及个税。',
      targetRoute: '/reports/advance-balances',
      targetQuery: { month: targetMonth.value } as Record<string, string>,
      targetLabel: '查看垫付未报销汇总 ↗',
      entries: list,
    }
  }
  return null
})

function handleGoToTarget(routePath: string, query?: Record<string, string>) {
  showBossLedgerDrawer.value = false
  router.push({ path: routePath, query })
}

function noticeRecordTitle(record: ClosingNoticeRecord): string {
  return String(record.summary || record.description || '')
}

function noticeRecordMeta(record: ClosingNoticeRecord): string {
  if (record.businessFilingPeriod) {
    return `纳税义务 ${record.businessFilingPeriod} → 记账 ${record.postingFilingPeriod}`
  }
  if (record.originalPeriod) return `原期间 ${record.originalPeriod}`
  if (record.businessPeriod) return `所属 ${record.businessPeriod}`
  if (record.reason) return String(record.reason)
  return ''
}

function noticeRecordAmount(record: ClosingNoticeRecord): string {
  return String(record.amount ?? record.vatAmount ?? '')
}

async function exportBackfillNotice(notice: ClosingNotice) {
  const scope = noticeExportScope(notice)
  if (!scope) return
  try {
    const blob = (await apiClient.get('/api/periods/backfills/export', {
      params: { scope, month: targetMonth.value },
      responseType: 'blob',
    })) as unknown as Blob
    if (!(blob instanceof Blob)) throw new Error('导出响应格式异常')
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `${notice.name}_${targetMonth.value}.csv`
    document.body.appendChild(a)
    a.click()
    a.remove()
    URL.revokeObjectURL(url)
    message.success(`${notice.name}已导出`)
  } catch {
    message.error('导出失败，请稍后重试')
  }
}

function normalizeStep(s: number): number {
  if (s === 4) return 2
  if (s === 5) return 3
  if (s >= 1 && s <= 3) return s
  return 1
}

async function runTaskAction(action: ClosingTaskAction) {
  if (action.month) {
    targetMonth.value = action.month
    loadAllData()
    return
  }
  if (action.kind === 'run-closing') {
    runClosing()
    return
  }
  if (action.kind === 'match') {
    // 分裂自愈：个别入账路径只写 matched 指针、漏了对账同步（第二步显示已认领、
    // 第三步银行核对却说未配对）。先尝试幂等重建核心链接；真未配对才跳第二步。
    if (action.statementId) {
      try {
        const res: any = await apiClient.post(`/api/bank/reconciliations/resync/${action.statementId}`)
        if (res?.resynced) {
          message.success('检测到对账记录缺失，已自动重建配对，可重新检查锁账')
          await loadAllData()
          return
        }
      } catch {
        /* 自愈失败则按原流程跳转第二步手工处理 */
      }
    }
    currentStep.value = 2
    if (action.statementId) {
      selectedBank.value = action.statementId
      scrollIntoBank(action.statementId)
    }
    return
  }
  if (action.kind === 'walkthrough') {
    startWalkthrough()
    return
  }
  if (action.kind === 'balance-detail') {
    showBankBalanceDetail.value = true
    return
  }
  if (action.kind === 'import-bill') {
    currentStep.value = 1
    return
  }
  if (action.kind === 'vouchers') {
    const voucherCheck = periodCloseChecks.value?.checks?.find((c: any) => c.code === 'VOUCHER_TO_SOURCE')
    const firstEntryId = voucherCheck?.records?.[0]?.entryId
    if (firstEntryId) {
      openVoucherModal(String(firstEntryId))
      return
    }
    router.push({ path: action.route || '/vouchers', query: { month: targetMonth.value, from: `/closing-wizard?month=${targetMonth.value}&step=3` } })
    return
  }
  currentStep.value = 2
  if (pendingEntryList.value.length > 0) {
    void nextTick(() => {
      document.getElementById('closing-pending-entries')?.scrollIntoView?.({ behavior: 'smooth', block: 'start' })
    })
  }
}

function scrollIntoBank(statementId: string) {
  void nextTick(() => {
    document.querySelector(`[data-statement-id="${statementId}"]`)?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  })
}

function scrollToPendingEntry(entryId: string) {
  if (!entryId) return
  if (
    pendingCategoryFilter.value !== 'all'
    && !filteredPendingEntryList.value.some((item: any) => String(item.id) === String(entryId))
  ) {
    pendingCategoryFilter.value = 'all'
  }
  void nextTick(() => {
    document.querySelector(`[data-pending-entry-id="${entryId}"]`)?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  })
}
function handleReadinessAction(item: ClosingReadinessItem) {
  if (item.code === 'PERIOD_ORDER') {
    const orderCheck = periodCloseChecks.value?.checks?.find((c: any) => c.code === 'PERIOD_ORDER')
    const earliest = String(orderCheck?.earliestOpenMonth || '')
    if (earliest) {
      targetMonth.value = earliest
      loadAllData()
    }
    return
  }
  if (item.code === 'VOUCHER_TO_SOURCE') {
    const voucherCheck = periodCloseChecks.value?.checks?.find((c: any) => c.code === 'VOUCHER_TO_SOURCE')
    const firstEntryId = voucherCheck?.records?.[0]?.entryId
    if (firstEntryId) {
      openVoucherModal(String(firstEntryId))
      return
    }
  }
  if (item.route) router.push({ path: item.route, query: { month: targetMonth.value, from: `/closing-wizard?month=${targetMonth.value}&step=3` } })
  else currentStep.value = normalizeStep(item.step)
}
const closeDraftCount = computed(() => Number(periodCloseChecks.value?.checks?.find((check: any) => check.code === 'VOUCHER_TO_SOURCE')?.autoPostAtCloseCount || 0))
const showBankBalanceDetail = ref(false)
const bankBalanceRecon = computed(() => {
  const check = periodCloseChecks.value?.checks?.find((c: any) => c.code === 'BOOK_TO_ACTUAL')
  return check?.balanceReconciliation || null
})
const canBatchPostAndClose = computed(() => canBatchPostDrafts(periodCloseChecks.value))

function handleClickCloseMonth() {
  if (!isZeroRecordMonth.value && batchPostEntries.value.length > 0) {
    openBatchPostConfirm()
    return
  }
  void runClosing()
}

async function confirmReviewAndClose() {
  batchPostConfirmVisible.value = false
  await runClosing()
}

// 结账域（状态/请求已拆入 composables/useClosingFlow；阻断判定由各域传入）
const {
  closed,
  closingLoading,
  reportLoading,
  monthlyIncome,
  monthlyExpense,
  netProfit,
  monthlyInterestIncome,
  cfoDiagnosis,
  diagnosisLoading,
  cfoPdfLoading,
  closingVoucherRefs,
  vatExemptAmount,
  vatExemptVoucherRefs,
  closingTodos,
  fetchClosedMetrics,
  fetchClosingTodos,
  fetchCachedDiagnosis,
  generateDiagnosis,
  downloadCfoPdf,
  runClosing,
  downloadReport,
} = useClosingFlow({
  month: targetMonth,
  currentStep,
  periodCloseChecks,
  hasBlockingPayroll,
  isZeroRecordMonth,
  confirmZeroActivity,
  loadReconciliationHealth,
  hasBlockingReconciliationRisk: () => hasBlockingReconciliationRisk.value,
  pendingEntryCount: () => pendingEntryList.value.length,
  entryStore,
})

const closingReady = computed(() => {
  if (!periodCloseChecks.value?.canClose && !canBatchPostDrafts(periodCloseChecks.value)) return false
  if (hasBlockingPayroll.value) return false
  if (pendingEntryList.value.length > 0) return false
  if (isZeroRecordMonth.value && !confirmZeroActivity.value) return false
  return true
})

// 顶部状态标签。空资料月即使核验全绿（canClose 空放通过）也不得宣称「已就绪可结账」
// ——单据还没导，「就绪」只会误导用户直接去锁账。
const readinessTag = computed<{ type: 'success' | 'info' | 'default' | 'warning'; label: string }>(() => {
  if (closed.value) return { type: 'success', label: '已结账归档' }
  if (isZeroRecordMonth.value) {
    return confirmZeroActivity.value
      ? { type: 'info', label: '已确认零申报' }
      : { type: 'default', label: '本月无账目' }
  }
  if (!hasImportedMaterial.value) {
    return closingReady.value
      ? { type: 'default', label: '本期未导入单据' }
      : { type: 'warning', label: '待处理结账' }
  }
  return closingReady.value
    ? { type: 'info', label: '已就绪可结账' }
    : { type: 'warning', label: '待处理结账' }
})


// Load all data on mount
onMounted(async () => {
  await Promise.all([loadAllData(), loadClosingBankAccounts(), loadRdOptions(), loadAccountMapping(), loadCompanyAccounts()])
  refreshCategoryOptions()
})

async function loadAllData() {
  loading.value = true
  confirmZeroActivity.value = false
  // 切月/重载后重新提示单据缺失（同一月份内确认过「继续」就不重复弹）
  importGapConfirmed.value = false
  try {
    // 1. 先加载月份无关数据与账期列表，首次直达时据此定位最早未结账月份
    const [_, res, availRes] = await Promise.all([
      entryStore.fetchEntries(),
      apiClient.get('/api/bank/statements', { timeout: 30000 }),
      apiClient.get('/api/periods/available').catch(() => null),
    ])
    rawStatements.value = (res as any).items || []
    availablePeriods.value = (availRes as any)?.months || []

    if (!initialPeriodResolved) {
      if (!hasQueryMonth) targetMonth.value = getEarliestOpenMonth()
      initialPeriodResolved = true
    }

    // 月份确定后再读取当期结账检查、申报信息与 2241 垫付台账，保证首屏内容和选择月份一致。
    const [periodChecks, obligations] = await Promise.all([
      apiClient.get(`/api/periods/${targetMonth.value}/close-checks`),
      getFilingObligations(targetMonth.value).catch(() => null),
      loadAdvanceBalances(),
      loadShareholderOptions(),
    ])
    filingInfo.value = (obligations as unknown as FilingObligations | null) ?? null
    periodCloseChecks.value = periodChecks as any
    
    // 2. 账期状态只以后端为准
    closed.value = (periodChecks as any).periodStatus === 'closed'
    const queryStep = String(router.currentRoute?.value?.query?.step || '')
    if (closed.value) {
      currentStep.value = 3
    } else if (queryStep) {
      const s = parseInt(queryStep, 10)
      if (!isNaN(s)) currentStep.value = normalizeStep(s)
    }

    // 待办跳入：预选指定银行流水并滚动定位（清掉 query 避免刷新后重复触发）
    const queryStatementId = String(router.currentRoute?.value?.query?.statement || '')
    if (queryStatementId) {
      const found = bankStatements.value.find((statement: any) => statement.id === queryStatementId)
      if (found) {
        selectedBank.value = queryStatementId
        scrollIntoBank(queryStatementId)
      }
      router.replace({ query: { month: targetMonth.value, step: String(currentStep.value) } })
    }
    
    // 3. 更新同步的待对账数据过滤
    filterUnmatchedData()
    matchedPairs.value = buildPersistedMatchedPairs()
    const selectableIds = new Set(allUnmatchedEntries.value.map((entry) => entry.id))
    selectedInvoiceIds.value = selectedInvoiceIds.value.filter((id) => selectableIds.has(id))
    if (!bankStatements.value.some((statement) => statement.id === selectedBank.value)) selectedBank.value = null

    // 「就绪即自动跳锁账步」必须在发票/流水过滤之后判定，且以本月确有导入资料为前提：
    // 关账核验只回答「有没有阻断项」，刚启用账套的空月（只有期初+计提工资）也会
    // 核验全绿，不能据此跳过导入/确认步直接落在第三步。
    if (!closed.value && !queryStep && closingReady.value && currentStep.value === 1 && hasImportedMaterial.value) {
      currentStep.value = 3
    }

    // 第二步首屏/重载时同步等待 AI 建议与挂账候选就绪再释放 loading，避免先渲染空建议态再异步跨组跳动
    if (currentStep.value === 2 && !closed.value) {
      await loadAiSuggestions()
      await loadPriorPaymentCandidates()
    }
  } catch (err: any) {
    console.error('[loadAllData] Core error occurred:', err)
    message.error(`加载核心账目数据失败: ${err.message || err}`)
  } finally {
    // 4. 核心数据已加载或报错后，立即关闭大 Loading，让 UI 保持流畅
    loading.value = false
  }

  // 5. 辅助与 AI 接口转为后台异步并行加载，防止慢接口超时阻断整个 UI 正常渲染
  loadReconciliationHealth()
  loadSalarySheet()
  loadWechatBillRecords()
  loadPlatformBillReviewItems()
  
  if (closed.value) {
    fetchClosedMetrics()
    fetchClosingTodos()
    fetchCachedDiagnosis()
  } else {
    cfoDiagnosis.value = null
  }
  if (currentStep.value !== 2 || closed.value) {
    loadAiSuggestions().then(() => loadPriorPaymentCandidates())
  }
}

async function handleRefreshAiSuggestions() {
  await loadAiSuggestions({ forceRefresh: true })
  await loadPriorPaymentCandidates()
  message.success('已重新识别本月银行流水')
}



function readinessStatusLabel(status: string) {
  return {
    complete: '已完成',
    blocked: '需要处理',
    needs_review: '需要复核',
    incomplete: '尚未完成',
    not_required: '本期不需要',
  }[status] || '尚未完成'
}

function readinessStatusIcon(status: string) {
  return {
    complete: 'ri-checkbox-circle-fill',
    blocked: 'ri-error-warning-line',
    needs_review: 'ri-eye-line',
    incomplete: 'ri-time-line',
    not_required: 'ri-subtract-line',
  }[status] || 'ri-time-line'
}

function fiveCheckStatusLabel(item: { status: string; waitingForPosting?: boolean }) {
  if (isZeroRecordMonth.value) return '本月无记录'
  if (item.waitingForPosting) return '待过账后核验'
  return readinessStatusLabel(item.status)
}

function goLedgerDetail(entryId: string) {
  router.push({ path: `/ledger/${entryId}`, query: { from: `/closing-wizard?month=${targetMonth}&step=1` } })
}

// ── 反结账：状态与请求已拆入 ReopenPeriodDialog.vue，成功后由 handleReopened 刷新 ──
const reopenVisible = ref(false)

async function handleReopened() {
  closingVoucherRefs.value = []
  closed.value = false
  // 反结账后侧栏徽标同步回「待结」，与重新打开期间的结账状态一致
  void refreshClosingStatus()
  await entryStore.fetchEntries()
  periodCloseChecks.value = await apiClient.get(`/api/periods/${targetMonth.value}/close-checks`)
}

// ── 财税机构月结审核协同（仅绑定财税机构时生效，独立老板完全无感） ──
const isFirmManaged = computed(() => Boolean(periodCloseChecks.value?.firmManaged))
const firmInfo = computed(() => periodCloseChecks.value?.firmInfo ?? null)
const firmReview = computed(() => periodCloseChecks.value?.firmReview ?? null)
const firmReviewStatus = computed(() => firmReview.value?.status || 'none')
const closingPermissions = computed(() => periodCloseChecks.value?.closingPermissions ?? null)
const canDirectClose = computed(() =>
  isFirmManaged.value ? Boolean(closingPermissions.value?.canDirectClose) : true,
)
const canSubmitForReview = computed(() => Boolean(closingPermissions.value?.canSubmitForReview))
const canReturnReview = computed(() => Boolean(closingPermissions.value?.canReturnReview))
const canReopenPeriod = computed(() =>
  isFirmManaged.value ? Boolean(closingPermissions.value?.canReopen) : true,
)

const submitReviewVisible = ref(false)
const submitReviewNote = ref('')
const submitReviewLoading = ref(false)

const returnReviewVisible = ref(false)
const returnReviewNote = ref('')
const returnReviewLoading = ref(false)

function openSubmitReviewModal() {
  submitReviewNote.value = ''
  submitReviewVisible.value = true
}

async function confirmSubmitForReview() {
  submitReviewLoading.value = true
  try {
    const snapshot = await submitPeriodForReview(targetMonth.value, submitReviewNote.value.trim())
    periodCloseChecks.value = snapshot as any
    submitReviewVisible.value = false
    message.success('已提交主办会计审核，审核期间账务暂由会计处理')
  } catch (err: any) {
    message.error(err?.response?.data?.detail?.message || err?.message || '提交审核失败')
  } finally {
    submitReviewLoading.value = false
  }
}

function openReturnReviewModal() {
  returnReviewNote.value = ''
  returnReviewVisible.value = true
}

async function confirmReturnReview() {
  const note = returnReviewNote.value.trim()
  if (!note) {
    message.warning('请填写退回修改原因')
    return
  }
  returnReviewLoading.value = true
  try {
    const snapshot = await returnPeriodReview(targetMonth.value, note)
    periodCloseChecks.value = snapshot as any
    returnReviewVisible.value = false
    message.success('已退回老板修改并解除锁定')
  } catch (err: any) {
    message.error(err?.response?.data?.detail?.message || err?.message || '退回失败')
  } finally {
    returnReviewLoading.value = false
  }
}

// 用户主动的步骤跳转统一走 goStep：离开第 1 步前若有单据缺失先弹确认（可继续，不硬拦）。
// 程序性赋值不走这里——待办跳入、结账流程、URL 恢复等场景不应被提示打断。
const importGapConfirmed = ref(false)
const pendingStepTarget = ref(1)
// NStep 的 @click 与 NSteps 的 update:current 在同一次点击里都会调 goStep（naive-ui 合并两个
// onClick），弹窗路径必须幂等，否则一击会叠出两个确认框。
let importGapDialogOpen = false

function goStep(target: number) {
  if (target < 1 || target > 3 || target === currentStep.value) return
  if (
    currentStep.value === 1 &&
    target > 1 &&
    showImportGapWarning.value &&
    !importGapConfirmed.value
  ) {
    pendingStepTarget.value = target
    if (importGapDialogOpen) return
    importGapDialogOpen = true
    dialog.warning({
      title: '本月还有单据未上传',
      class: 'import-gap-dialog',
      style: { width: '468px', maxWidth: '92vw' },
      icon: () => h('span', { class: 'import-gap-dialog-icon', 'aria-hidden': 'true' }, [
        h('i', { class: 'ri-file-warning-line' }),
      ]),
      content: () => {
        const items = buildClosingImportChecklist({
          invoiceCount: monthVatInvoiceCount.value,
          wechatBillCount: wechatBillRecordsSummary.value.total || wechatBillRecords.value.length,
          bankStatementCount: monthStatements.value.length,
        })
        return h('div', { class: 'import-gap-dialog-body' }, [
          h('p', { class: 'import-gap-lead' }, `${targetMonth.value} 月结前建议先核对以下单据，补齐后系统可自动记账与对账：`),
          h('ul', { class: 'import-gap-checklist' }, items.map((item) =>
            h('li', { class: ['import-gap-row', item.uploaded ? 'is-uploaded' : 'is-missing'] }, [
              h('span', { class: 'import-gap-row-icon', 'aria-hidden': 'true' }, [
                h('i', { class: item.uploaded ? 'ri-checkbox-circle-fill' : 'ri-error-warning-line' }),
              ]),
              h('div', { class: 'import-gap-row-copy' }, [
                h('span', { class: 'import-gap-row-label' }, item.label),
                h('span', { class: 'import-gap-row-hint' }, item.hint),
              ]),
              h('span', {
                class: [
                  'import-gap-row-badge',
                  item.uploaded ? 'is-uploaded' : (item.optional ? 'is-optional' : 'is-missing'),
                ],
              }, item.uploaded ? `已上传 ${item.count} ${item.unit}` : (item.optional ? '未上传 · 可选' : '未上传')),
            ]),
          )),
          h('p', { class: 'import-gap-footnote' }, '若本月确实没有上述单据，可直接继续结账；后续仍可随时返回第一步补传。'),
        ])
      },
      negativeText: '返回上传',
      negativeButtonProps: { type: 'primary', size: 'medium' },
      positiveText: '继续结账',
      positiveButtonProps: { type: 'default', secondary: true, size: 'medium' },
      maskClosable: false,
      onPositiveClick: () => {
        importGapConfirmed.value = true
        goStep(pendingStepTarget.value)
      },
      // 无论用户走哪个出口关闭弹窗都要复位，否则之后点步骤不会再弹确认
      onAfterLeave: () => {
        importGapDialogOpen = false
      },
    })
    return
  }
  if (target === 3 && currentStep.value === 2 && hasBlockingPayroll.value) {
    if (payrollPendingReview.value) {
      message.warning('工资计提凭证正在等待审核，审核通过后才能继续。')
    } else {
      message.warning('本月在职员工工资尚未完成计提，请先计提后再结账（发放可延至次月）。')
    }
    return
  }
  if (target === 3 && currentStep.value === 2 && pendingEntryList.value.length > 0) {
    message.warning(`还有 ${pendingEntryList.value.length} 笔单据待确认款项去向，请先确认后再进入下一步。`)
    void nextTick(() => {
      document.getElementById('closing-pending-entries')?.scrollIntoView?.({ behavior: 'smooth', block: 'start' })
    })
    return
  }
  currentStep.value = target
}

function nextStep() {
  goStep(currentStep.value + 1)
}

function prevStep() {
  goStep(currentStep.value - 1)
}


// 研发项目选项跟账套绑定：切账套时必须重拉，否则会拿着上一家的项目做归集
watch(
  () => authStore.currentCompanyId,
  (next, prev) => {
    if (!next || next === prev) return
    void Promise.all([loadAllData(), loadRdOptions()])
  },
)

// 从别的标签切回来时静默重拉，避免对着旧数字干活
usePageRefresh(() => Promise.all([loadAllData(), loadRdOptions()]))
</script>

<template>
  <div class="report-container closing-wizard-container" :class="{ 'closing-wizard--wide': currentStep === 1 || currentStep === 2 || currentStep === 3 }">
    <!-- Header -->
    <div class="report-header">
      <div class="report-header-left">
        <NButton text class="report-back-btn" @click="router.push('/')">
          <template #icon><i class="ri-arrow-left-line" /></template>
          返回首页
        </NButton>
        <div class="report-title-section">
          <div class="closing-title-row">
            <h2>月度结账向导</h2>
            <NSelect
              v-model:value="targetMonth"
              :options="monthOptions"
              style="width: 140px;"
              size="small"
              @update:value="loadAllData"
            />
            <NTag :type="readinessTag.type" size="small" :bordered="false">
              {{ readinessTag.label }}
            </NTag>
            <NTooltip trigger="hover" placement="bottom" :style="{ maxWidth: '320px' }">
              <template #trigger>
                <NButton
                  type="primary"
                  secondary
                  size="small"
                  aria-label="打开 AI 财务官检查本月结账"
                  @click="openClosingCopilot"
                >
                  <template #icon><i class="ri-chat-3-line" aria-hidden="true" /></template>
                  问 AI 财务官
                </NButton>
              </template>
              检查本月结账、解释差异并创建待确认修复草稿；最终锁账仍由你在此页确认。
            </NTooltip>
          </div>
        </div>
      </div>
    </div>

    <!-- 一套月结向导同时服务老板与会计：默认大白话，专业明细折叠可展开 -->
    <!-- Steps Card (未结账时持续展示步骤导引) -->
    <NCard v-if="!closed" :bordered="false" class="report-card steps-card mb-3">
      <NSteps :current="currentStep" size="small" @update:current="(val: number) => goStep(val)">
        <NStep title="导入单据" description="发票、流水、账单" style="cursor: pointer;" @click="goStep(1)" />
        <NStep title="确认收支" description="系统已自动记账，逐笔确认例外" style="cursor: pointer;" @click="goStep(2)" />
        <NStep title="一键锁账" description="检查通过后封账归档" style="cursor: pointer;" @click="goStep(3)" />
      </NSteps>
    </NCard>

    <!-- 反结账后的账期仍保留已过账业务凭证：明确说明，避免「结账前不应有过账凭证」的误解 -->
    <NAlert v-if="!closed && periodWasReopened" type="warning" :bordered="false" class="mb-3">
      <template #header>本期曾关账后反结账</template>
      <div class="reopened-period-body">
        <span>
          反结账只自动红冲了期末损益结转凭证；已过账的业务凭证仍保持过账，不会退回草稿。如需修改，请到「记账凭证」对原凭证红冲后重记。
        </span>
        <NButton size="small" secondary type="primary" @click="router.push('/vouchers')">去记账凭证</NButton>
      </div>
    </NAlert>

    <!-- 本月进度条：资料汇总 + 邮箱免传快捷入口 + 下一步入口，与步骤导航分开；单据未齐时整体升为警告样式 -->
    <div v-if="!closed && currentStep === 1" class="step-status-bar mb-3" :class="{ 'step-status-bar--warning': showImportGapWarning }">
      <div class="step-status-main">
        <i class="step-status-icon" :class="showImportGapWarning ? 'ri-error-warning-line' : 'ri-folder-shared-line'" />
        <span class="step-status-label">{{ showImportGapWarning ? '本月单据未齐' : (monthStatements.length || pendingInvoiceList.length || wechatBillRows.length) ? '本月已导入' : '第一步' }}</span>
        <span class="step-status-text">
          <template v-if="showImportGapWarning">{{ importGapWarningText }}</template>
          <template v-else-if="monthStatements.length || pendingInvoiceList.length || wechatBillRows.length">
            银行流水 {{ monthStatements.length }} 笔 · 待确认凭证 {{ pendingInvoiceList.length }} 张{{ unpaidInvoiceCount > 0 ? `（另有 ${unpaidInvoiceCount} 张已确认去向）` : '' }} · 平台账单 {{ wechatBillRecordsSummary.total || wechatBillRecords.length }} 笔
          </template>
          <template v-else>
            上传本月发票与银行流水后进入下一步
          </template>
        </span>
      </div>
      <div class="step-status-actions">
        <button
          v-if="!openingBlocked"
          type="button"
          class="step-status-inbox-btn"
          :class="{ 'is-active': showMailInbox }"
          @click="showMailInbox = !showMailInbox"
        >
          <i class="ri-mail-send-line" aria-hidden="true" />
          <span>邮箱免传收单</span>
          <i :class="showMailInbox ? 'ri-arrow-up-s-line' : 'ri-arrow-down-s-line'" aria-hidden="true" />
        </button>
        <NButton type="primary" size="small" @click="nextStep">
          {{ unmatchedStatements.length > 0 ? `下一步：确认 ${unmatchedStatements.length} 笔收支` : '下一步：确认收支' }}
          <template #icon><i class="ri-arrow-right-line" /></template>
        </NButton>
      </div>
    </div>

    <!-- Step 1 Layout: 资料归集与导入 (发票 · 网银流水 · 平台账单) -->
    <div v-if="currentStep === 1">
      <OpeningGateAlert v-if="openingBlocked" class="mb-3" />
      <NSpin :show="loading">
        <MailInboxCard
          v-if="!openingBlocked"
          collapsible
          hide-trigger
          v-model:expanded="showMailInbox"
          @import="handleInboxImport"
          @error="onFileError"
        />
        <div class="step1-import-grid">
        <NCard :bordered="false" class="report-card" :class="{ 'step1-card-expanded': monthInvoiceRows.length > 0 }">
          <div class="step-import-head">
            <h3 class="report-section-title"><span class="step-import-num">1</span>导入发票</h3>
            <div class="step-import-meta">
              <NTag size="small" :type="importCardTagType(monthInvoiceRows.length > 0, unmatchedInvoices.length > 0 ? 'info' : 'default')" :bordered="false">
                {{ monthInvoiceRows.length === 0
                  ? '未导入'
                  : `销项 ${monthSalesInvoiceCount} · 进项 ${monthPurchaseInvoiceCount}${monthReceiptImportCount > 0 ? ` · 其他凭证 ${monthReceiptImportCount}` : ''}${unmatchedInvoices.length > 0 ? `（待核对 ${unmatchedInvoices.length}）` : ''}` }}
              </NTag>
            </div>
          </div>
          <p class="report-subtitle">
            税局进项 / 销项 Excel
            <GuideTrigger guide="invoice-list" label="发票在哪下载？" />
            <GuideEntryLink guide="invoice-list" />
          </p>

          <div v-if="openingBlocked" class="opening-locked-slot">
            <i class="ri-lock-line" aria-hidden="true" />
            <span>完成期初建账后开放上传</span>
          </div>
          <FileDropzone
            v-else
            ref="invoiceDropzone"
            accept=".xlsx,.xls,.csv"
            multiple
            icon="ri-file-excel-2-line"
            :title="invoiceDropzoneTitle"
            :loading="loading"
            :style="monthInvoiceRows.length > 0 ? 'margin-bottom: 10px;' : undefined"
            @files="processInvoiceFiles"
            @error="onFileError"
          />

          <div class="step1-card-footer">
            <div class="step1-card-footer-left">
              <NButton
                v-if="monthInvoiceRows.length > 0 && !openingBlocked"
                size="tiny"
                secondary
                type="primary"
                @click="invoiceDropzone?.openPicker()"
              >
                {{ invoiceContinueUploadLabel }}
              </NButton>
              <NButton
                v-if="!openingBlocked"
                size="tiny"
                secondary
                @click="showReceiptImportModal = true"
              >
                上传其他凭证 (图片/PDF)<template v-if="monthReceiptImportCount > 0"> ({{ monthReceiptImportCount }})</template>
              </NButton>
              <NButton v-if="monthInvoiceRows.length > 0" text size="tiny" @click="showInvoiceDetails = !showInvoiceDetails">
                {{ showInvoiceDetails ? '收起明细' : '展开明细' }}
              </NButton>
            </div>
            <NButton text size="tiny" @click="router.push('/invoices')">去整页管理</NButton>
          </div>
  
          <div v-if="monthInvoiceRows.length > 0" class="report-table-wrapper" style="max-height: 320px; overflow-y: auto;">
            <table class="report-table">
              <thead>
                <tr>
                  <th>日期</th>
                  <th>凭证名称</th>
                  <th>记账分类</th>
                  <th style="text-align: right;">金额</th>
                  <th v-if="showInvoiceDetails" style="text-align: center; width: 130px;">入账模式</th>
                  <th style="text-align: center; width: 120px;">状态</th>
                  <th v-if="showInvoiceDetails" style="text-align: center; width: 80px;">冲销 / 删除</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="inv in monthInvoiceRows" :key="inv.id" :style="inv.is_archive_only ? 'opacity: 0.7;' : ''">
                  <td>{{ inv.date }}</td>
                  <td>
                    <div class="step1-doc-title-cell">
                      <NTag
                        size="tiny"
                        :type="step1DocumentTypeBadge(inv).tagType"
                        :bordered="false"
                        class="step1-doc-type-tag"
                      >{{ step1DocumentTypeBadge(inv).label }}</NTag>
                      <span>{{ displayEntryTitle(inv) }}</span>
                    </div>
                  </td>
                  <td>
                    <span>{{ inv.category || '系统未分类' }}</span>
                    <small
                      v-if="findStatementCandidateForEntry(inv)"
                      class="invoice-candidate-hint"
                    >{{ statementCandidateText(findStatementCandidateForEntry(inv)) }}</small>
                  </td>
                  <td class="amount-cell" :class="amountClassForDirection(inv.direction, inv.amount)">
                    {{ formatMoney(invoiceDisplayAmount(inv)) }}
                  </td>
                  <td v-if="showInvoiceDetails" style="text-align: center;">
                    <span
                      v-if="isReceiptImportEntry(inv)"
                      class="receipt-archive-na"
                      title="其他入账凭证固定参与记账，不需要入账可直接删除草稿"
                    >—</span>
                    <NCheckbox
                      v-else
                      :checked="!inv.is_archive_only"
                      @update:checked="toggleArchiveMode(inv.id, !$event)"
                    >
                      {{ inv.is_archive_only ? '仅归档' : '参与记账' }}
                    </NCheckbox>
                  </td>
                  <td style="text-align: center;">
                    <NTag size="small" :type="invoiceRowStatus(inv).tagType" :bordered="false">
                      {{ invoiceRowStatus(inv).label }}
                    </NTag>
                  </td>
                  <td v-if="showInvoiceDetails" style="text-align: center;">
                    <NButton
                      v-if="inv.voucherStatus === 'posted'"
                      size="tiny"
                      type="warning"
                      ghost
                      @click="goLedgerDetail(inv.id)"
                    >
                      已入账·去冲销
                    </NButton>
                    <NButton
                      v-else
                      size="tiny"
                      type="error"
                      ghost
                      @click="confirmDelete({
                        content: isReceiptImportEntry(inv)
                          ? `确定删除凭证“${displayEntryTitle(inv) || '未命名凭证'}”吗？对应的未过账草稿将一并删除，此操作不可撤销。`
                          : `确定删除发票“${displayEntryTitle(inv) || '未命名发票'}”吗？此操作不可撤销。`,
                        onConfirm: () => handleDeleteInvoice(inv.id, isReceiptImportEntry(inv)),
                      })"
                    >
                      删除
                    </NButton>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </NCard>

        <!-- WeChat Pay Bill Import Card -->
        <!-- 展开条件两态都要算：wechatBillRows=上传预览中的行；wechatBillRecords=服务端已导入记录。
             只判前者会导致「已导入 15 笔」的常驻状态依然收起，表格挤在 1/3 卡片里。 -->
        <NCard :bordered="false" class="report-card" :class="{ 'step1-card-expanded': wechatBillRows.length > 0 || wechatBillRecords.length > 0 }">
          <div class="step-import-head">
            <h3 class="report-section-title"><span class="step-import-num">2</span>导入平台账单</h3>
            <div class="step-import-meta">
              <NTag
                size="small"
                :type="importCardTagType((wechatBillRecordsSummary.total || wechatBillRows.length) > 0, 'success')"
                :bordered="false"
              >
                {{ (wechatBillRecordsSummary.total || wechatBillRows.length) > 0
                  ? `已导入 ${wechatBillRecordsSummary.total || wechatBillRows.length} 笔`
                  : '未导入' }}
              </NTag>
            </div>
          </div>
          <p class="report-subtitle">
            {{ supportedPlatformsHint }}商家账单（CSV / Excel）
            <span class="report-subtitle-guides">
              <GuideTrigger guide="wechat-bill" label="微信账单怎么导出？" />
              <GuideTrigger guide="alipay-bill" label="支付宝账单怎么导出？" />
            </span>
          </p>

          <!-- 有预览时收起上传区；导入完成后重新露出，同月可继续导入另一平台账单 -->
          <div v-if="openingBlocked" class="opening-locked-slot">
            <i class="ri-lock-line" aria-hidden="true" />
            <span>完成期初建账后开放上传</span>
          </div>
          <FileDropzone
            v-else
            v-show="wechatBillRows.length === 0 && wechatBillStagedReviewPreview.length === 0"
            ref="wechatDropzone"
            accept=".csv,.xlsx"
            icon="ri-file-chart-line"
            icon-color="var(--primary-color)"
            :title="`点击或拖拽${supportedPlatformsHint}账单上传（CSV / Excel）`"
            :loading="loading"
            @file="processWechatBillFile"
            @error="onFileError"
          />

          <div v-if="wechatBillRows.length === 0 && wechatBillStagedReviewPreview.length === 0" class="step1-card-footer">
            <span class="step1-optional-hint">可选 · 无商家账单可跳过</span>
            <div style="display: flex; align-items: center; gap: 10px;">
              <NTooltip trigger="hover" placement="top" :style="{ maxWidth: '300px' }">
                <template #trigger>
                  <NButton text size="tiny" type="primary" @click="openPlatformProfileWizard('wizard')">
                    其他平台账单？点此用 AI 识别
                  </NButton>
                </template>
                支持美团、抖音、收钱吧、有赞等未列出的第三方平台：上传一次由 AI 自动生成识别规则，后续同类账单可直接导入；也可在此查看和管理已添加的平台。
              </NTooltip>
              <NButton text size="tiny" @click="openBetaContactModal">联系反馈</NButton>
            </div>
          </div>

          <NAlert
            v-if="wechatBillParseError"
            type="error"
            title="账单文件无法导入"
            closable
            style="margin-top: 12px;"
            @close="wechatBillParseError = ''"
          >
            <div style="font-size: 13px; line-height: 1.6;">{{ wechatBillParseError }}</div>
            <div style="margin-top: 8px; display: flex; align-items: center; gap: 12px; flex-wrap: wrap;">
              <NButton
                v-if="lastFailedPlatformBillFile"
                size="tiny"
                type="primary"
                @click="openPlatformProfileWizard('wizard')"
              >
                用 AI 识别这个平台的账单
              </NButton>
              <GuideTrigger v-if="wechatBillParseError.includes('支付宝')" guide="alipay-bill" label="查看支付宝交易账单导出步骤" />
              <GuideTrigger v-else-if="wechatBillParseError.includes('微信')" guide="wechat-bill" label="查看微信账单导出步骤" />
            </div>
          </NAlert>

          <NAlert
            v-if="wechatBillParseWarnings.length > 0"
            type="info"
            title="账单口径与处理说明"
            closable
            style="margin-top: 12px;"
            @close="wechatBillParseWarnings = []"
          >
            <ul style="margin: 0; padding-left: 18px;">
              <li v-for="(w, i) in wechatBillParseWarnings" :key="i" style="font-size: 13px; line-height: 1.7;">
                {{ w }}
              </li>
            </ul>
          </NAlert>

          <NAlert
            v-if="wechatBillParseErrors.length > 0"
            type="warning"
            title="以下记录未纳入自动记账，请人工核实处理"
            closable
            style="margin-top: 12px;"
            @close="wechatBillParseErrors = []"
          >
            <ul style="margin: 0; padding-left: 18px;">
              <li
                v-for="(item, i) in wechatBillParseErrors.slice(0, 10)"
                :key="i"
                style="font-size: 13px; line-height: 1.7;"
              >
                第 {{ item.row }} 行：{{ item.reason }}
              </li>
            </ul>
            <div v-if="wechatBillParseErrors.length > 10" style="margin-top: 4px; font-size: 12px; color: var(--text-tertiary);">
              等共 {{ wechatBillParseErrors.length }} 条记录
            </div>
          </NAlert>

          <!-- Preview and Import Configuration -->
          <div v-if="wechatBillRows.length > 0">
            <!-- Summary card for monthly statement -->
            <div style="background: var(--card-background-hover); border-radius: 8px; padding: 14px 16px; margin-bottom: 12px; border: 1px solid var(--border-color);">
              <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px;">
                <span style="font-weight: 600; font-size: 14px; display: flex; align-items: center; gap: 6px;">
                  <i class="ri-file-chart-line" style="color: var(--primary-color);" /> 账单汇总核对（共 {{ wechatBillSummary.总交易单数 || wechatBillRows.length }} 笔）
                  <NTag size="tiny" :bordered="false" type="info">{{ platformBillLabel }}</NTag>
                </span>
                <!-- 记账模式切换 -->
                <div style="display: flex; align-items: center; gap: 12px;">
                  <span style="font-size: 13px; color: var(--text-secondary);">记账方式：</span>
                  <label style="font-size: 13px; cursor: pointer; display: flex; align-items: center; gap: 4px;">
                    <input type="radio" value="summary" v-model="wechatImportMode" />
                    <strong>按账单期间汇总</strong>（推荐·生成1张凭证）
                  </label>
                  <label style="font-size: 13px; cursor: pointer; display: flex; align-items: center; gap: 4px; color: var(--text-secondary);">
                    <input type="radio" value="detail" v-model="wechatImportMode" />
                    逐笔明细记账（生成多张凭证）
                  </label>
                </div>
              </div>
              <div
                v-if="platformBillSupportsPartner && wechatImportMode === 'summary'"
                style="font-size: 12px; color: var(--text-tertiary); margin-bottom: 8px;"
              >
                账单汇总凭证无法拆分到客户；如需按客户核对「谁还没开票」，请切换到「逐笔明细记账」。
              </div>
              <div style="display: flex; gap: 24px; font-size: 13px; flex-wrap: wrap;">
                <div>订单总额：<strong>{{ formatMoney(wechatBillSummary.订单总金额 || wechatBillRows.filter(r => r.status === 'SUCCESS').reduce((s, r) => s + r.order_amount, 0)) }}</strong></div>
                <div v-if="Number(wechatBillSummary.退款总金额 || 0) > 0" style="color: var(--solo-expense);">
                  退款总额：-{{ formatMoney(wechatBillSummary.退款总金额) }}
                </div>
                <div style="color: var(--solo-expense);">
                  平台手续费：{{ formatMoney(wechatBillSummary.手续费总金额 || wechatBillRows.reduce((s, r) => s + r.fee, 0)) }}
                </div>
                <div>
                  预计待结算净额：<strong style="color: var(--primary-color);">
                    {{ formatMoney(
                      Number(wechatBillSummary.订单总金额 || wechatBillSummary.应结订单总金额 || 0) -
                      Number(wechatBillSummary.退款总金额 || 0) -
                      Number(wechatBillSummary.手续费总金额 || 0)
                    ) }}
                  </strong>
                </div>
              </div>
            </div>

            <!-- Detail preview table (collapsible or scrollable) -->
            <div class="report-table-wrapper" style="max-height: 260px; overflow-y: auto;">
              <table class="report-table">
                <thead>
                  <tr>
                    <th class="date-cell">日期</th>
                    <th>商品名称</th>
                    <th
                      v-if="supportsBillPartner(platformBillPlatform, wechatImportMode, platformBillSupportsPartner)"
                      style="width: 150px;"
                    >
                      客户（可选）
                    </th>
                    <th style="text-align: center; width: 80px;">状态</th>
                    <th class="amount-cell" style="text-align: right;">订单金额</th>
                    <th class="amount-cell" style="text-align: right;">手续费</th>
                    <th class="amount-cell" style="text-align: right;">到账净额</th>
                    <th style="text-align: center; width: 60px;">删除</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="(row, idx) in wechatBillRows" :key="idx" :style="row.is_duplicate ? 'opacity: 0.55; background-color: var(--card-background-hover);' : ''">
                    <td class="date-cell">{{ row.date }}</td>
                    <td>
                      {{ row.product_name }}
                      <NTag v-if="row.is_duplicate" size="tiny" type="error" :bordered="false" style="margin-left: 6px;">系统已存在</NTag>
                    </td>
                    <td v-if="supportsBillPartner(platformBillPlatform, wechatImportMode, platformBillSupportsPartner)">
                      <NSelect
                        :value="row.partnerId || null"
                        :options="billPartnerOptions"
                        :loading="billPartnerOptionsLoading"
                        clearable
                        filterable
                        tag
                        size="tiny"
                        placeholder="未归属"
                        style="width: 140px;"
                        @update:value="(value: string | null) => applyRowBillPartner(row, value)"
                      />
                    </td>
                    <td style="text-align: center;">
                      <NTag v-if="row.status === 'SUCCESS'" size="small" type="success" :bordered="false">收款</NTag>
                      <NTag v-else-if="row.status === 'FEE'" size="small" type="info" :bordered="false">服务费</NTag>
                      <NTag v-else size="small" type="warning" :bordered="false">退款</NTag>
                    </td>
                    <td class="amount-cell" style="text-align: right;" :style="row.status === 'REFUND' ? 'color:var(--solo-expense)' : ''">
                      {{ row.status === 'REFUND' ? '-' : '' }}{{ formatMoney(row.status === 'REFUND' ? row.refund_amount : row.order_amount) }}
                    </td>
                    <td class="amount-cell" style="text-align: right; color: var(--solo-expense);">{{ formatMoney(row.fee) }}</td>
                    <td class="amount-cell" style="text-align: right;">{{ formatMoney(row.settled_amount) }}</td>
                    <td style="text-align: center;">
                      <NButton size="tiny" type="error" ghost @click="removeWechatRow(idx)">删除</NButton>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div
              v-if="wechatBillStagedReviewPreview.length > 0"
              style="margin-top: 10px; font-size: 12px; color: var(--solo-text-secondary);"
            >
              另有 {{ wechatBillStagedReviewPreview.length }} 笔非销售资金动账（转账/充值/返费等），点击导入后将转入「第二步 · 对账与确认」处理。
            </div>
            <div style="display: flex; justify-content: space-between; align-items: center; margin-top: 12px;">
              <span style="font-size: 13px; color: var(--text-secondary);">
                <template v-if="wechatImportMode === 'summary'">
                  当前模式：将按账单期间汇总生成 <strong>1 张综合记账凭证</strong>（自动轧平收入、退款与手续费，收入按征收率价税分离计提增值税）
                </template>
                <template v-else-if="wechatBillRows.some(r => r.is_duplicate)">
                  逐笔明细模式：将导入 {{ wechatBillRows.filter(r => !r.is_duplicate).length }} 条新记录 · 自动过滤 {{ wechatBillRows.filter(r => r.is_duplicate).length }} 条已存在记录
                </template>
                <template v-else>
                  逐笔明细模式：共 {{ wechatBillRows.length }} 条 · 合计手续费 {{ formatMoney(wechatBillRows.reduce((s, r) => s + r.fee, 0)) }}
                </template>
              </span>
              <div style="display: flex; gap: 8px;">
                <NButton size="small" ghost @click="wechatDropzone?.openPicker()">重新上传</NButton>
                <NButton
                  size="small"
                  type="primary"
                  @click="confirmWechatBillImport"
                  :loading="wechatBillImporting"
                  :disabled="wechatBillImporting || (wechatImportMode === 'detail' && wechatBillRows.filter(r => !r.is_duplicate).length === 0 && wechatBillStagedReviewPreview.length === 0)"
                >
                  {{ wechatImportMode === 'summary' ? '生成账单汇总凭证' : '确认逐笔导入' }}
                </NButton>
              </div>
            </div>
          </div>

          <!-- 纯资金动账文件的紧凑导入预览（实际 AI 识别与确认在 Step 2） -->
          <div
            v-if="wechatBillRows.length === 0 && wechatBillStagedReviewPreview.length > 0"
            class="bank-upload-summary-bar"
            style="margin-top: 12px; flex-wrap: wrap;"
          >
            <div class="bank-upload-summary-left">
              <i class="ri-sparkling-line bank-upload-summary-icon" aria-hidden="true" />
              <div>
                <div class="bank-upload-summary-title">
                  已解析 {{ wechatBillStagedReviewPreview.length }} 笔待确认资金动账（非直接销售/退款）
                </div>
                <div class="bank-upload-summary-stats">
                  导入后将在「第二步 · 对账与确认」按银行流水同款模板展示，支持 AI 识别与补充说明后入账
                </div>
              </div>
            </div>
            <div class="bank-upload-summary-actions" style="display: flex; gap: 8px;">
              <NButton size="small" ghost @click="wechatDropzone?.openPicker()">重新上传</NButton>
              <NButton size="small" type="primary" :loading="wechatBillImporting" @click="confirmWechatBillImport">
                导入待确认项（去第二步处理）
              </NButton>
            </div>
          </div>

          <!-- Imported success compact bar (avoids duplicating the upload dropzone above) -->
          <div
            v-if="wechatBillImported"
            class="bank-upload-summary-bar mb-4"
            :class="{ 'is-warn': wechatBillFailures.length > 0 }"
          >
            <div class="bank-upload-summary-left">
              <i
                :class="wechatBillFailures.length > 0 ? 'ri-error-warning-line' : 'ri-checkbox-circle-line'"
                class="bank-upload-summary-icon"
                aria-hidden="true"
              />
              <span class="bank-upload-summary-title">
                {{ wechatBillFailures.length > 0 ? `导入完成，${wechatBillFailures.reduce((n, f) => n + f.count, 0)} 条交易未能入账（原因见下）` : `${platformBillLabel}账单已导入，收款、退款与手续费已自动分录` }}
              </span>
              <span class="bank-upload-summary-stats">
                如需导入另一平台账单请直接在上方上传，同平台重复上传自动判重
              </span>
            </div>
            <div class="bank-upload-summary-actions">
              <NButton
                size="tiny"
                quaternary
                aria-label="关闭导入提示"
                @click="() => { wechatBillImported = false; wechatBillFailures = [] }"
              >
                <i class="ri-close-line" aria-hidden="true" />
              </NButton>
            </div>
          </div>

          <!-- Import failure details: aggregated by cause; start-date issues link to the company editor -->
          <NAlert
            v-if="wechatBillFailures.length > 0"
            type="warning"
            title="部分或全部交易未能入账"
            style="margin-top: 12px;"
          >
            <ul style="margin: 0; padding-left: 18px;">
              <li v-for="(f, i) in wechatBillFailures" :key="i" style="font-size: 13px; line-height: 1.8;">
                {{ f.message }}
                <NTag v-if="f.count > 1" size="small" :bordered="false" style="margin-left: 6px;">× {{ f.count }}</NTag>
              </li>
            </ul>
            <div v-if="wechatBillFailures.some(f => f.isStartDateIssue)" style="margin-top: 8px;">
              <NButton size="small" type="primary" @click="gotoAdjustStartDate">
                <i class="ri-calendar-line" />&nbsp;去调整启用日期
              </NButton>
              <span style="margin-left: 8px; font-size: 12px; color: var(--text-tertiary);">把启用日期改到账单最早日期之前，再回来重新导入</span>
            </div>
          </NAlert>

          <!-- Previously imported records for the target month -->
          <div v-if="wechatBillRecords.length > 0" style="margin-top: 16px;">
            <div style="display: flex; justify-content: space-between; align-items: baseline; flex-wrap: wrap; gap: 4px; margin-bottom: 8px;">
              <h4 class="report-section-title" style="font-size: 14px;">
                <i class="ri-history-line"></i> 已导入记录（{{ wechatBillRecordsSummary.total || wechatBillRecords.length }} 笔订单）
              </h4>
              <span style="font-size: 13px; color: var(--text-secondary);">
                合计手续费 {{ formatMoney(wechatBillRecordsSummary.totalFee ?? 0) }} · 合计到账净额 {{ formatMoney(wechatBillRecordsSummary.totalSettled ?? 0) }}
              </span>
            </div>
            <div class="report-table-wrapper" style="max-height: 260px; overflow-y: auto;">
              <table class="report-table">
                <thead>
                  <tr>
                    <th class="date-cell">日期</th>
                    <th>商品名称</th>
                    <th style="text-align: center; width: 80px;">状态</th>
                    <th class="amount-cell" style="text-align: right;">订单金额</th>
                    <th class="amount-cell" style="text-align: right;">手续费</th>
                    <th class="amount-cell" style="text-align: right;">到账净额</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="rec in wechatBillRecords" :key="rec.orderNo">
                    <td class="date-cell">{{ rec.date }}</td>
                    <td>
                      <NTag size="tiny" :type="rec.platform === 'wechat' ? 'success' : 'info'" :bordered="false" style="margin-right: 6px;">
                        {{ platformBillLabelOf(rec.platform) }}
                      </NTag>
                      {{ rec.title }}
                    </td>
                    <td style="text-align: center;">
                      <NTag :type="rec.status === 'SUCCESS' ? 'success' : (rec.status === 'SUMMARY' || rec.status === 'REVIEW') ? 'info' : 'warning'" size="small" :bordered="false">
                        {{ rec.status === 'SUCCESS' ? '收款' : rec.status === 'SUMMARY' ? '账单汇总' : rec.status === 'REVIEW' ? '资金确认' : '退款' }}
                      </NTag>
                    </td>
                    <td class="amount-cell" style="text-align: right;" :style="rec.orderAmount < 0 ? 'color: var(--solo-expense)' : ''">{{ formatMoney(rec.orderAmount) }}</td>
                    <td class="amount-cell" style="text-align: right;" :style="rec.fee < 0 ? 'color: var(--solo-income)' : 'color: var(--solo-expense)'">{{ formatMoney(rec.fee) }}</td>
                    <td class="amount-cell" style="text-align: right;" :style="rec.settledAmount < 0 ? 'color: var(--solo-expense)' : ''">{{ formatMoney(rec.settledAmount) }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </NCard>

        <!-- 网银流水 -->
        <NCard :bordered="false" class="report-card" :class="{ 'step1-card-expanded': unmatchedStatements.length > 0 }">
          <div class="step-import-head">
            <h3 class="report-section-title"><span class="step-import-num">3</span>导入银行流水</h3>
            <div class="step-import-meta">
              <NTag size="small" :type="importCardTagType(monthStatements.length > 0, 'success')" :bordered="false">
                {{ monthStatements.length > 0 ? `已导入 ${monthStatements.length} 笔` : '未导入' }}
              </NTag>
            </div>
          </div>
          <p class="report-subtitle">
            网银导出的本月流水单
            <GuideTrigger guide="bank-statement" label="流水怎么下载？" />
          </p>

          <div v-if="isMultiBankAccount && !openingBlocked" class="closing-bank-account-row">
            <span class="closing-bank-account-label">归属账户</span>
            <NSelect
              v-model:value="selectedClosingBankAccountId"
              :options="closingBankAccountOptions"
              size="small"
              placeholder="选择归属银行账户"
            />
          </div>
          <div v-if="openingBlocked" class="opening-locked-slot">
            <i class="ri-lock-line" aria-hidden="true" />
            <span>完成期初建账后开放上传</span>
          </div>
          <FileDropzone
            v-else
            accept=".xlsx,.xls,.csv"
            icon="ri-download-cloud-2-line"
            title="点击或拖拽网银流水上传"
            :loading="loading"
            @file="processBankFile"
            @error="onFileError"
          />

          <div class="step1-card-footer">
            <div class="step1-card-footer-left">
              <input
                ref="bankReceiptInputRef"
                type="file"
                :accept="BANK_RECEIPT_ACCEPT"
                multiple
                hidden
                @change="handleBankReceiptFiles"
              />
              <NButton
                v-if="!openingBlocked"
                size="tiny"
                secondary
                :loading="bankReceiptUploading"
                @click="triggerBankReceiptUpload"
              >
                上传银行回单 (ZIP/PDF)
              </NButton>
            </div>
            <NButton text size="tiny" @click="router.push('/bank')">去整页管理</NButton>
          </div>
  
          <!-- Upload Feedback Compact Bar (details in modal to avoid duplicate tables on page) -->
          <div
            v-if="bankUploadResult"
            class="bank-upload-summary-bar mb-4"
            :class="{ 'is-warn': bankUploadResult.errors > 0 || bankUploadResult.skipped > 0 || bankUploadResult.dateSkips.totalDateSkipped > 0 }"
          >
            <div class="bank-upload-summary-left">
              <i
                :class="bankUploadResult.errors > 0 || bankUploadResult.skipped > 0 || bankUploadResult.dateSkips.totalDateSkipped > 0 ? 'ri-error-warning-line' : 'ri-checkbox-circle-line'"
                class="bank-upload-summary-icon"
                aria-hidden="true"
              />
              <span class="bank-upload-summary-title">
                {{ bankUploadResult.errors > 0 || bankUploadResult.skipped > 0 || bankUploadResult.dateSkips.totalDateSkipped > 0 ? '本次文件解析完成（含异常或跳过）' : '本次文件解析与导入成功' }}
              </span>
              <span class="bank-upload-summary-stats">
                已导入 <strong class="stat-income">{{ bankUploadResult.imported }}</strong> 条 ·
                失败 <strong class="stat-expense">{{ bankUploadResult.errors }}</strong> 条<template v-if="bankUploadResult.skipped > 0"> ·
                跳过 <strong class="stat-warn">{{ bankUploadResult.skipped }}</strong> 条（无有效交易日期）</template><template v-if="bankUploadResult.dateSkips.skippedBeforeStartDate > 0"> ·
                跳过 <strong class="stat-warn">{{ bankUploadResult.dateSkips.skippedBeforeStartDate }}</strong> 条（早于启用日期 {{ bankUploadResult.dateSkips.bookStartDate }}）</template><template v-if="bankUploadResult.dateSkips.skippedPreOpening > 0"> ·
                跳过 <strong class="stat-warn">{{ bankUploadResult.dateSkips.skippedPreOpening }}</strong> 条（早于期初余额日期 {{ bankUploadResult.dateSkips.openingDate }}）</template>
              </span>
            </div>
            <div class="bank-upload-summary-actions">
              <NButton
                v-if="bankUploadResult.rows?.length > 0 || bankUploadResult.dateSkips.details.length > 0"
                size="tiny"
                quaternary
                type="primary"
                @click="showBankImportDetailModal = true"
              >
                查看本次明细（{{ (bankUploadResult.rows?.length || 0) + bankUploadResult.dateSkips.details.length }}）
              </NButton>
              <NButton
                size="tiny"
                quaternary
                aria-label="关闭导入提示"
                @click="bankUploadResult = null"
              >
                <i class="ri-close-line" aria-hidden="true" />
              </NButton>
            </div>
          </div>

          <div
            v-if="bankReceiptResult"
            class="bank-upload-summary-bar mb-4"
            :class="{ 'is-warn': bankReceiptResult.summary.parkedCount > 0 || bankReceiptResult.summary.rejectedCount > 0 }"
          >
            <div class="bank-upload-summary-left">
              <i
                :class="bankReceiptResult.summary.parkedCount > 0 ? 'ri-error-warning-line' : 'ri-checkbox-circle-line'"
                class="bank-upload-summary-icon"
                aria-hidden="true"
              />
              <span class="bank-upload-summary-title">银行回单与对账单归档</span>
              <span class="bank-upload-summary-stats">
                回单 <strong class="stat-income">{{ bankReceiptResult.summary.receiptTotal }}</strong> 笔（已挂流水
                {{ bankReceiptResult.summary.matchedCount }} · 待挂
                <strong :class="{ 'stat-warn': bankReceiptResult.summary.parkedCount > 0 }">{{ bankReceiptResult.summary.parkedCount }}</strong>）
                <template v-if="bankReceiptResult.summary.statementPdfCount > 0">
                  · 标准对账单 {{ bankReceiptResult.summary.statementPdfCount }} 份
                </template>
                <template v-if="bankReceiptResult.summary.duplicateCount > 0">
                  · 重复跳过 {{ bankReceiptResult.summary.duplicateCount }}
                </template>
              </span>
            </div>
            <div class="bank-upload-summary-actions">
              <NButton
                v-if="bankReceiptResult.summary.parkedCount > 0"
                size="tiny"
                quaternary
                type="primary"
                :loading="bankReceiptRelinking"
                @click="handleRelinkBankReceipts"
              >
                重新匹配流水
              </NButton>
              <NButton
                size="tiny"
                quaternary
                aria-label="关闭回单提示"
                @click="bankReceiptResult = null"
              >
                <i class="ri-close-line" aria-hidden="true" />
              </NButton>
            </div>
          </div>
  
          <div v-if="unmatchedStatements.length > 0">
            <div style="font-size: 12px; font-weight: bold; color: var(--solo-text-secondary); margin-bottom: 8px;">
              <i class="ri-bank-line"></i> 本月待匹配流水明细列表：
            </div>
            <div class="report-table-wrapper" style="max-height: 320px; overflow-y: auto;">
              <table class="report-table">
                <thead>
                  <tr>
                    <th>日期</th>
                    <th>交易摘要</th>
                    <th style="text-align: right;">发生额</th>
                    <th style="text-align: center;">状态</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="stmt in unmatchedStatements" :key="stmt.id">
                    <td>{{ stmt.transaction_date?.slice(0, 10) }}</td>
                    <td>{{ stmt.description }}</td>
                    <td class="amount-cell" :class="stmt.amount >= 0 ? 'income' : 'expense'">{{ formatMoney(stmt.amount) }}</td>
                    <td style="text-align: center;">
                      <NTooltip v-if="getAiSuggestion(stmt.id)?.type === 'match'" trigger="hover">
                        <template #trigger>
                          <NTag size="small" type="success" :bordered="false">已找到对应账目</NTag>
                        </template>
                        {{ getAiSuggestion(stmt.id)?.reason || '系统已匹配待确认账目，去下一步认领即可' }}
                      </NTooltip>
                      <NTag v-else size="small" type="warning">待匹配</NTag>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </NCard>
        </div>
      </NSpin>
    </div>

    <!-- Step 2 Layout: 流水认领与薪酬 (员工薪酬核对 · 智能流水认领与配平) -->
    <div v-if="currentStep === 2">
      <!-- 2.1 员工薪酬核对卡片（按是否阻断本月关账 3 态自适应） -->
      <PayrollCheckCard
        :month="targetMonth"
        :employees="employees"
        v-model:show-salary-table="showSalaryTable"
        :payroll-accrued="payrollAccrued"
        :payroll-pending-review="payrollPendingReview"
        :total-net-salary="totalNetSalary"
        :total-company-cost="totalCompanyCost"
        :payroll-all-settled="payrollAllSettled"
        :carry-forward="payrollCarryForward"
        :missing-employees-signal="missingEmployeesSignal"
        :missing-employees-waived="missingEmployeesWaived"
        @go-edit="router.push({ path: '/mine/salary', query: targetMonth ? { month: targetMonth } : {} })"
        @accrue="handleAccruePayroll"
        @waive-no-employees="waiveMissingEmployees"
        @restore-no-employees="restoreMissingEmployees"
      />

      <!-- 2.2 智能流水认领与配平工作台 -->
      <NCard :bordered="false" class="report-card mb-4" style="padding: 16px 20px;">
        <div class="page-header" style="margin-bottom: 12px !important;">
          <div class="header-left">
            <h3 class="report-section-title" style="margin: 0;"><i class="ri-bank-card-line" style="color: var(--solo-primary);"></i> 第二步：银行流水智能对账与配平</h3>
            <p class="report-subtitle">把每一笔进出账说清楚来龙去脉，报表才经得起银行授信与投资人尽调。系统有把握的可一键确认，标「需要你拍板」的请花 10 秒点选用途。</p>
          </div>
          <div class="header-right">
            <NTag size="small" type="info" :bordered="false">票流一致 · 尽调就绪</NTag>
          </div>
        </div>

        <!-- Two-in-One Compact Top Action & Filter Bar -->
        <div class="feed-summary-hero">
          <div class="feed-hero-top">
            <div class="feed-hero-progress">
              <span class="hero-progress-ratio">
                已入账 <strong>{{ reconciliationStats.total ? `${reconciliationStats.matched}/${reconciliationStats.total}` : '—' }}</strong>
              </span>
              <div class="hero-progress-track">
                <div
                  class="hero-progress-fill"
                  :style="{ width: `${reconciliationStats.total ? Math.min(100, Math.max(0, reconciliationStats.rate || 0)) : 0}%` }"
                ></div>
              </div>
              <span class="hero-progress-sep">·</span>
              <span class="hero-progress-pending">待处理银行流水 ({{ unmatchedStatements.length }})</span>
              <span v-if="reconciliationStats.linkedUnposted?.length > 0" class="hero-unposted-warn">
                <i class="ri-error-warning-line"></i> {{ reconciliationStats.linkedUnposted.length }} 笔待过账
              </span>
            </div>
            <NButton
              v-if="batchTargetStatements.length > 0"
              type="primary"
              size="medium"
              class="hero-action-btn"
              :loading="batchConfirming"
              @click="handleBatchConfirmRules"
            >
              <template #icon><i class="ri-check-double-line" /></template>
              确认已勾选的已识别流水 ({{ batchTargetStatements.length }} 笔)
            </NButton>
            <div v-else-if="unmatchedStatements.length === 0" class="feed-hero-done-wrap">
              <span v-if="reconciliationStats.total > 0" class="feed-hero-done-badge">
                <i class="ri-checkbox-circle-fill" /> 全部流水已认领平衡
              </span>
              <NButton v-if="step2AllDone" type="primary" size="small" @click="nextStep">
                前往关账检查
                <template #icon><i class="ri-arrow-right-line" /></template>
              </NButton>
            </div>
          </div>

          <div v-if="unmatchedStatements.length > 0" class="feed-hero-bottom">
            <div class="tier-filter-pills">
              <button
                type="button"
                class="tier-pill"
                :class="{ active: statementTierFilter === 'all' }"
                @click="statementTierFilter = 'all'"
              >
                全部 ({{ unmatchedStatements.length }})
              </button>
              <button
                type="button"
                class="tier-pill"
                :class="{ active: statementTierFilter === 'ready' }"
                @click="statementTierFilter = 'ready'"
              >
                系统有把握 ({{ readyStatements.length }})
              </button>
              <button
                v-if="attentionStatements.length > 0"
                type="button"
                class="tier-pill attention"
                :class="{ active: statementTierFilter === 'attention' }"
                @click="statementTierFilter = 'attention'"
              >
                需要你拍板 · 疑义待定 ({{ attentionStatements.length }})
              </button>
            </div>
            <div class="feed-hero-controls">
              <NCheckbox
                v-if="selectableBatchStatements.length > 0"
                size="small"
                :checked="allSelectableChecked"
                :indeterminate="someSelectableChecked"
                @update:checked="toggleSelectAllStatements"
              >
                <span style="font-size: 12px; color: var(--solo-text-secondary);">全选 ({{ selectableBatchStatements.length }})</span>
              </NCheckbox>
              <NTooltip trigger="hover" placement="top" :style="{ maxWidth: '320px' }">
                <template #trigger>
                  <span>
                    <NCheckbox v-model:checked="rememberRuleOnConfirm" size="small">
                      <span style="font-size: 12px; color: var(--solo-text-secondary);">记住此规则</span>
                    </NCheckbox>
                  </span>
                </template>
                勾选后，确认或调整某笔流水的入账科目时，系统会自动记住该对方户名或摘要特征；后续导入同类流水将直接按 98% 记忆规则自动归类。
              </NTooltip>
              <NButton
                v-if="triageTargetStatements.length > 0"
                size="tiny"
                type="primary"
                secondary
                :disabled="loading || batchConfirming"
                @click="openReconciliationTriage"
              >
                <template #icon><i class="ri-sparkling-2-line" /></template>
                AI 帮我对这 {{ triageTargetStatements.length }} 笔疑难项
              </NButton>
              <NTooltip trigger="hover" placement="top">
                <template #trigger>
                  <NButton
                    size="tiny"
                    quaternary
                    :loading="aiSuggestionsLoading"
                    :disabled="loading || batchConfirming"
                    @click="handleRefreshAiSuggestions"
                  >
                    <template #icon><i class="ri-refresh-line" /></template>
                    重新识别
                  </NButton>
                </template>
                清除本月 AI 分类缓存并重新识别
              </NTooltip>
            </div>
          </div>
        </div>

        <!-- 老板往来小账本汇总：让老板一眼看懂确认后的应收、应付、可免税报销垫付款 -->
        <div v-if="bossLedgerSummary.hasAny" class="boss-ledger-summary-bar">
          <!-- 卡片 1: 客户还欠公司（应收账款） -->
          <div
            class="boss-ledger-card"
            :class="{ clickable: bossLedgerSummary.customerOwes > 0 || bossLedgerSummary.customerCount > 0 }"
            @click="(bossLedgerSummary.customerOwes > 0 || bossLedgerSummary.customerCount > 0) && openBossLedgerDetail('customer_owes')"
          >
            <div class="boss-ledger-card-header">
              <span class="boss-ledger-card-title">
                <i class="ri-hand-coin-line" style="color: var(--solo-income);"></i> 客户还欠公司（应收账款）
              </span>
              <span v-if="bossLedgerSummary.customerOwes > 0 || bossLedgerSummary.customerCount > 0" class="boss-ledger-card-link">
                查看明细 <i class="ri-arrow-right-s-line"></i>
              </span>
            </div>
            <div class="boss-ledger-card-amount">
              {{ formatMoney(bossLedgerSummary.customerOwes) }}
            </div>
            <div class="boss-ledger-card-meta">
              {{ bossLedgerSummary.customerCount > 0 ? `${bossLedgerSummary.customerCount} 张销项票待客户打款，回款时自动核销` : '本月无客户欠款' }}
            </div>
          </div>

          <!-- 卡片 2: 公司还欠供应商（应付挂账） -->
          <div
            class="boss-ledger-card"
            :class="{ clickable: bossLedgerSummary.companyOwesSupplier > 0 || bossLedgerSummary.supplierCount > 0 }"
            @click="(bossLedgerSummary.companyOwesSupplier > 0 || bossLedgerSummary.supplierCount > 0) && openBossLedgerDetail('supplier_owes')"
          >
            <div class="boss-ledger-card-header">
              <span class="boss-ledger-card-title">
                <i class="ri-bill-line" style="color: #d97706;"></i> 公司还欠供应商（应付挂账）
              </span>
              <span v-if="bossLedgerSummary.companyOwesSupplier > 0 || bossLedgerSummary.supplierCount > 0" class="boss-ledger-card-link">
                查看明细 <i class="ri-arrow-right-s-line"></i>
              </span>
            </div>
            <div class="boss-ledger-card-amount">
              {{ formatMoney(bossLedgerSummary.companyOwesSupplier) }}
            </div>
            <div class="boss-ledger-card-meta">
              {{ bossLedgerSummary.supplierCount > 0 ? `${bossLedgerSummary.supplierCount} 张进项票未付款，后续公户打款时核销` : '本月无待付供应商款' }}
            </div>
          </div>

          <!-- 卡片 3: 公司欠老板/员工（可免税报销提取） -->
          <div
            class="boss-ledger-card"
            :class="{ clickable: bossLedgerSummary.companyOwesBossAndEmp > 0 || bossLedgerSummary.advanceMonthReimbursed > 0 }"
            @click="(bossLedgerSummary.companyOwesBossAndEmp > 0 || bossLedgerSummary.advanceMonthReimbursed > 0) && openBossLedgerDetail('boss_and_emp')"
          >
            <div class="boss-ledger-card-header">
              <span class="boss-ledger-card-title">
                <i class="ri-user-heart-line" style="color: var(--solo-primary);"></i> 公司欠老板/员工（可免税报销提取）
              </span>
              <span v-if="bossLedgerSummary.companyOwesBossAndEmp > 0 || bossLedgerSummary.advanceMonthReimbursed > 0" class="boss-ledger-card-link">
                查看明细 <i class="ri-arrow-right-s-line"></i>
              </span>
            </div>
            <div class="boss-ledger-card-amount" style="color: var(--solo-primary);">
              {{ formatMoney(bossLedgerSummary.companyOwesBossAndEmp) }}
            </div>
            <div class="boss-ledger-card-meta">
              <template v-if="bossLedgerSummary.companyOwesBossAndEmp > 0">
                老板垫付 {{ formatMoney(bossLedgerSummary.bossOnly) }} · 员工垫付 {{ formatMoney(bossLedgerSummary.empOnly) }}<template v-if="bossLedgerSummary.shareholderOnly > 0"> · 其他股东垫付 {{ formatMoney(bossLedgerSummary.shareholderOnly) }}</template><template v-if="bossLedgerSummary.advanceMonthReimbursed > 0">（本月已报销 {{ formatMoney(bossLedgerSummary.advanceMonthReimbursed) }}，余款可随时转回私卡）</template><template v-else>（公户有钱可随时转回私卡）</template>
              </template>
              <template v-else-if="bossLedgerSummary.advanceMonthReimbursed > 0">
                本月已报销 {{ formatMoney(bossLedgerSummary.advanceMonthReimbursed) }}，垫付款已结清
              </template>
              <template v-else>本月无个人垫付报销款</template>
            </div>
          </div>
        </div>

        <!-- 最近一次确认的就地撤销条 -->
        <div v-if="lastConfirmedAction" class="recent-confirm-undo-bar">
          <div class="recent-confirm-undo-text">
            <i class="ri-checkbox-circle-fill" style="color: var(--solo-income); font-size: 15px;"></i>
            <span>已确认 {{ lastConfirmedAction.label }}</span>
          </div>
          <div class="recent-confirm-undo-actions">
            <NButton
              size="tiny"
              type="primary"
              secondary
              :loading="undoingLastConfirm"
              @click="undoLastConfirmed"
            >
              撤销此次确认
            </NButton>
            <button
              type="button"
              class="recent-confirm-dismiss"
              aria-label="关闭提示"
              @click="dismissLastConfirmed"
            >
              <i class="ri-close-line"></i>
            </button>
          </div>
        </div>

        <!-- Empty state -->
        <div v-if="unmatchedStatements.length === 0 && pendingPlatformReviewItems.length === 0" class="feed-empty-box">
          <i class="ri-shield-check-line feed-empty-icon"></i>
          <div style="font-size: 15px; font-weight: 600; color: var(--solo-text-primary); margin-top: 8px;">
            本月所有银行流水已处理完成
          </div>
          <div style="font-size: 12px; color: var(--solo-text-muted); margin-top: 4px;">
            <template v-if="step2AllDone">
              资金进出已 100% 对应入账，可直接进入下一步进行关账合规检查。
            </template>
            <template v-else-if="hasBlockingPayroll && pendingEntryList.length > 0">
              流水已清空，请先完成上方员工薪酬计提，并确认下方 {{ pendingEntryList.length }} 笔待确认单据的资金去向。
            </template>
            <template v-else-if="hasBlockingPayroll">
              流水已清空，请先完成上方员工薪酬计提后即可进入下一步。
            </template>
            <template v-else>
              流水已清空，请先确认下方 {{ pendingEntryList.length }} 笔待确认单据的资金去向。
            </template>
          </div>
          <NButton
            v-if="step2AllDone"
            type="primary"
            size="medium"
            style="margin-top: 14px;"
            @click="nextStep"
          >
            下一步：前往关账检查
            <template #icon><i class="ri-arrow-right-line" /></template>
          </NButton>
        </div>

        <!-- Statement Cards List (Compact Reconcile Feed) -->
        <div v-if="unmatchedStatements.length > 0" class="feed-card-list">
          <template v-for="(stmt, idx) in filteredUnmatchedStatements" :key="stmt.id">
            <div
              v-if="statementTierFilter === 'all' && !isNeedsAttentionStatement(stmt) && idx === 0"
              class="feed-group-divider ready"
            >
              <span><i class="ri-check-double-line"></i> 系统有把握（{{ readyStatements.length }} 笔）</span>
              <span class="feed-group-sub">分类明确，可勾选后批量确认或逐笔认可</span>
            </div>
            <div
              v-else-if="statementTierFilter === 'all' && isNeedsAttentionStatement(stmt) && (idx === 0 || !isNeedsAttentionStatement(filteredUnmatchedStatements[idx - 1]))"
              class="feed-group-divider attention"
            >
              <span><i class="ri-question-answer-line"></i> 需要你拍板（{{ attentionStatements.length }} 笔）</span>
              <span class="feed-group-sub">存在多种可能用途或需复核，请点选用途后逐笔确认</span>
            </div>
            <div
              :data-statement-id="stmt.id"
              class="feed-card reconcile-row"
              :class="{
                'high-conf': (getAiSuggestion(stmt.id)?.confidence || 0) >= 0.95 && !isNeedsAttentionStatement(stmt) && !ambiguityGroupOf(stmt).length,
                'needs-attention': isNeedsAttentionStatement(stmt) && !rowCategoryChoice[stmt.id],
              }"
            >
            <!-- 事实区：批量勾选 + 方向Tag + 对手方/事由 + 通道/日期/金额 -->
            <div class="reconcile-cell-fact">
              <div class="fact-lead">
                <NCheckbox
                  size="small"
                  :checked="selectedStatementIds.includes(stmt.id)"
                  :disabled="!isSelectableForBatch(stmt)"
                  @update:checked="(val: boolean) => toggleStatementSelection(stmt.id, val)"
                />
                <NTag
                  size="small"
                  :type="stmt.amount >= 0 ? 'success' : 'error'"
                  :bordered="false"
                  style="font-weight: 600; flex-shrink: 0;"
                >
                  {{ stmt.amount >= 0 ? '收款' : '付款' }}
                </NTag>
                <span class="fact-desc" :title="stmt.description">
                  <template v-if="parseBankStatementDisplay(stmt.description).counterparty">
                    <span class="fact-party">{{ parseBankStatementDisplay(stmt.description).counterparty }}</span>
                    <template v-if="parseBankStatementDisplay(stmt.description).summary">
                      <span class="fact-sep">·</span>
                      <span class="fact-summary">{{ parseBankStatementDisplay(stmt.description).summary }}</span>
                    </template>
                  </template>
                  <template v-else>{{ parseBankStatementDisplay(stmt.description).summary || stmt.description }}</template>
                </span>
              </div>
              <div class="fact-meta">
                <span v-if="parseBankStatementDisplay(stmt.description).channel" class="fact-channel">
                  {{ parseBankStatementDisplay(stmt.description).channel }}
                </span>
                <span class="fact-date">{{ stmt.transaction_date ? stmt.transaction_date.slice(0, 10) : '未指定日期' }}</span>
                <div class="fact-amount" :class="stmt.amount >= 0 ? 'income' : 'expense'">
                  {{ stmt.amount >= 0 ? '+' : '' }}{{ formatMoney(stmt.amount) }}
                </div>
              </div>
            </div>

            <!-- 第二行：方案与核算依据 + 操作调整 -->
            <div class="reconcile-row-detail">
              <div class="reconcile-cell-plan">
              <!-- Case 1: 匹配记账单据（支持 1:1 单票与 1:N 多票/多垫付合并核销） -->
              <div v-if="getAiSuggestion(stmt.id)?.type === 'match'" class="plan-badge match">
                <i class="ri-link-m" aria-hidden="true" style="font-size: 14px; color: var(--solo-primary);"></i>
                <template v-if="(getAiSuggestion(stmt.id)?.matchedEntryIds?.length || 0) > 1">
                  <span class="plan-label">合并核销 {{ getAiSuggestion(stmt.id)?.matchedEntryIds?.length }} 笔单据：</span>
                  <span class="multi-match-chips">
                    <NButton
                      v-for="(item, idx) in (getAiSuggestion(stmt.id)?.matchedEntries || []).slice(0, 3)"
                      :key="item.id || idx"
                      text
                      size="tiny"
                      type="primary"
                      class="feed-rec-link"
                      @click="openVoucherModal(item.id)"
                    >
                      <strong>{{ formatMatchedEntryChipLabel(item) }}</strong>
                    </NButton>
                    <span
                      v-if="(getAiSuggestion(stmt.id)?.matchedEntryIds?.length || 0) > 3"
                      class="multi-match-more"
                    >
                      等 {{ getAiSuggestion(stmt.id)?.matchedEntryIds?.length }} 笔
                    </span>
                  </span>
                </template>
                <template v-else>
                  <span class="plan-label">匹配单据：</span>
                  <NButton
                    text
                    size="tiny"
                    type="primary"
                    class="feed-rec-link"
                    @click="openVoucherModal(getAiSuggestion(stmt.id)?.matchedEntryId || getAiSuggestion(stmt.id)?.matchedEntryIds?.[0])"
                  >
                    <strong>{{ getAiSuggestion(stmt.id)?.matchedEntry?.title || getAiSuggestion(stmt.id)?.reason }}</strong>
                  </NButton>
                  <span v-if="matchAccountLabelOf(stmt)" class="plan-account-preview">
                    <i class="ri-arrow-right-line" style="font-size: 11px;"></i>
                    {{ matchAccountLabelOf(stmt) }}
                  </span>
                </template>
                <span v-if="matchedFallbackCategoryOf(stmt)" class="plan-evidence-pill attention">
                  <i class="ri-alert-line" style="font-size: 11px;"></i>
                  <span>{{ suggestionBadgeLabel(stmt) }}</span>
                </span>
                <NTooltip
                  v-if="getAiSuggestion(stmt.id)?.reason || matchCategoryBasisOf(stmt)"
                  trigger="hover"
                  placement="top"
                  :style="{ maxWidth: '380px' }"
                >
                  <template #trigger>
                    <span class="plan-reason-hint" aria-label="科目与匹配依据">
                      <i class="ri-information-line"></i>
                    </span>
                  </template>
                  <div style="font-size: 12px; line-height: 1.5; color: rgba(255, 255, 255, 0.82);">
                    <template v-if="matchCategoryBasisOf(stmt)">
                      <div style="font-weight: 600; margin-bottom: 3px; color: var(--solo-bg-blue-soft);">科目归类依据</div>
                      <div>{{ matchCategoryBasisOf(stmt) }}</div>
                    </template>
                    <template v-if="getAiSuggestion(stmt.id)?.reason">
                      <div
                        style="font-weight: 600; margin-bottom: 3px; color: var(--solo-bg-blue-soft);"
                        :style="matchCategoryBasisOf(stmt) ? { marginTop: '6px' } : undefined"
                      >
                        流水匹配依据
                      </div>
                      <div>{{ getAiSuggestion(stmt.id)?.reason }}</div>
                    </template>
                  </div>
                </NTooltip>
              </div>

              <!-- Case 2: 匹配未关联发票 -->
              <div v-else-if="findMatchingInvoiceForStatement(stmt)" class="plan-badge match">
                <i class="ri-file-list-3-line" style="font-size: 14px; color: var(--solo-primary);"></i>
                <span class="plan-label">吻合发票：</span>
                <strong class="ellipsis" :title="findMatchingInvoiceForStatement(stmt)?.title" style="max-width: 180px;">
                  {{ findMatchingInvoiceForStatement(stmt)?.title }}
                </strong>
                <span style="font-size: 11px; color: var(--solo-text-muted);">({{ formatMoney(findMatchingInvoiceForStatement(stmt)?.amount || 0) }})</span>
              </div>

              <!-- Case 3a: 多义项候选（白话在前 + 去重轻视觉科目在后 + 选中项一句白话后果说明） -->
              <div
                v-else-if="getAiSuggestion(stmt.id)?.suggestedEntry?.category && ambiguityGroupOf(stmt).length"
                class="plan-ambiguity-stack"
              >
                <div class="plan-alternatives">
                  <span class="plan-label">请确认用途：</span>
                  <button
                    v-for="altCat in ambiguityGroupOf(stmt)"
                    :key="altCat"
                    type="button"
                    class="plan-alt-chip"
                    :class="{ selected: effectiveSuggestion(stmt)?.suggestedEntry?.category === altCat }"
                    :title="categoryPlainHint(altCat) || undefined"
                    @click="rowCategoryChoice[stmt.id] = altCat"
                  >
                    <i
                      v-if="effectiveSuggestion(stmt)?.suggestedEntry?.category === altCat"
                      class="ri-check-line"
                      style="font-size: 11px;"
                    ></i>
                    <span>{{ altCat }}</span>
                    <span
                      v-if="formatAccountPreviewLabel(altCat, suggestionAccountPreview(stmt, altCat))"
                      class="plan-alt-account"
                    >{{ formatAccountPreviewLabel(altCat, suggestionAccountPreview(stmt, altCat)) }}</span>
                  </button>
                  <button type="button" class="plan-ask-ai" @click="openAskAi(stmt)">
                    <i class="ri-chat-sm-2-line" style="font-size: 12px;"></i> 问 AI
                  </button>
                  <NTooltip trigger="hover" placement="top" :style="{ maxWidth: '360px' }">
                    <template #trigger>
                      <span class="plan-reason-hint" aria-label="记账依据分析">
                        <i class="ri-information-line"></i>
                      </span>
                    </template>
                    <div style="font-size: 12px; line-height: 1.5; color: rgba(255, 255, 255, 0.82);">
                      <div style="font-weight: 600; margin-bottom: 3px; color: var(--solo-bg-blue-soft);">
                        记账依据分析 · {{ suggestionBadgeLabel(stmt) }}
                      </div>
                      <div>{{ getAiSuggestion(stmt.id)?.reason || '系统根据往来特征与账目特征智能匹配' }}</div>
                    </div>
                  </NTooltip>
                </div>
                <div
                  v-if="getPayrollSettlement(stmt)?.reason || categoryPlainHint(effectiveSuggestion(stmt)?.suggestedEntry?.category)"
                  class="plan-plain-hint"
                >
                  {{ getPayrollSettlement(stmt)?.reason || categoryPlainHint(effectiveSuggestion(stmt)?.suggestedEntry?.category) }}
                </div>
              </div>

              <!-- Case 3b: 单义建议分类（带 Tooltip 解释） -->
              <div
                v-else-if="getAiSuggestion(stmt.id)?.suggestedEntry?.category"
                class="plan-badge"
                :class="isFallbackSuggestion(stmt) ? 'fallback' : 'standard'"
              >
                <span class="plan-label">{{
                  suggestedSubAccountOf(stmt)
                    ? '建议新建科目：'
                    : isFallbackSuggestion(stmt)
                      ? '系统兜底分类：'
                      : '建议分类：'
                }}</span>
                <strong class="plan-category">{{
                  suggestedSubAccountOf(stmt)?.name || effectiveSuggestion(stmt)?.suggestedEntry?.category
                }}</strong>
                <span
                  v-if="suggestedSubAccountOf(stmt)"
                  class="plan-account-preview"
                >
                  <i class="ri-arrow-right-line" style="font-size: 11px;"></i>
                  {{ suggestedSubAccountOf(stmt)!.parentCode }} 下新建二级
                </span>
                <span
                  v-else-if="formatAccountPreviewLabel(effectiveSuggestion(stmt)?.suggestedEntry?.category, suggestionAccountPreview(stmt))"
                  class="plan-account-preview"
                >
                  <i class="ri-arrow-right-line" style="font-size: 11px;"></i>
                  {{ formatAccountPreviewLabel(effectiveSuggestion(stmt)?.suggestedEntry?.category, suggestionAccountPreview(stmt)) }}
                </span>

                <NTooltip trigger="hover" placement="top" :style="{ maxWidth: '360px' }">
                  <template #trigger>
                    <span
                      class="plan-evidence-pill"
                      :class="
                        isFallbackSuggestion(stmt)
                          || ['opening_balance_missing', 'salary_module_required'].includes(getPayrollSettlement(stmt)?.mode)
                          ? 'attention'
                          : getAiSuggestion(stmt.id)?.rule === 'company_memory_rule'
                            ? 'memory-rule'
                            : 'verified'
                      "
                    >
                      <i
                        :class="
                          suggestedSubAccountOf(stmt)
                            ? 'ri-sparkling-2-line'
                            : isFallbackSuggestion(stmt)
                              || ['opening_balance_missing', 'salary_module_required'].includes(getPayrollSettlement(stmt)?.mode)
                              ? 'ri-alert-line'
                              : getAiSuggestion(stmt.id)?.rule === 'company_memory_rule'
                                ? 'ri-bookmark-3-line'
                                : 'ri-shield-check-line'
                        "
                        style="font-size: 11px;"
                      ></i>
                      <span>{{ suggestionBadgeLabel(stmt) }}</span>
                    </span>
                  </template>
                  <div style="font-size: 12px; line-height: 1.5; color: rgba(255, 255, 255, 0.82);">
                    <div style="font-weight: 600; margin-bottom: 3px; color: var(--solo-bg-blue-soft);">记账依据分析</div>
                    <div>{{ getAiSuggestion(stmt.id)?.reason || '系统根据往来特征与账目特征智能匹配' }}</div>
                  </div>
                </NTooltip>
              </div>

              <!-- Case 4: 无推荐分类（区分分析加载中与需人工/AI协助） -->
              <div v-else class="plan-alternatives">
                <div class="plan-badge none">
                  <i :class="aiSuggestionsLoading ? 'ri-loader-4-line' : 'ri-question-line'" style="font-size: 13px;"></i>
                  <span class="plan-label">{{ aiSuggestionsLoading ? 'AI 正在分析推荐分类...' : '待指定核算科目' }}</span>
                </div>
                <button v-if="!aiSuggestionsLoading" type="button" class="plan-ask-ai" @click="openAskAi(stmt)">
                  <i class="ri-chat-sm-2-line" style="font-size: 12px;"></i> 问 AI
                </button>
              </div>
              <!-- 未匹配工资表的薪酬/提成流水：直接展示后端查账结论与历史期初可用提示 -->
              <div
                v-if="payrollDiagnosisOf(stmt)?.summary"
                class="plan-plain-hint"
                style="margin-top: 4px;"
              >
                {{ payrollDiagnosisOf(stmt)!.summary }}
                <template v-if="payrollHistoricalOpeningOf(stmt)">
                  （若本笔确属建账前遗留应付，期初 {{ payrollHistoricalOpeningOf(stmt)!.accountCode }} 尚余 ¥{{ payrollHistoricalOpeningOf(stmt)!.availableCredit }} 可冲销）
                </template>
              </div>
              <!-- 匹配单据的一句话来源与确认后果说明（避免只有「确认配对」按钮显得突兀） -->
              <div
                v-if="getAiSuggestion(stmt.id)?.type === 'match' && !invoiceReimbursementOf(stmt) && matchExplanationOf(stmt)"
                class="plan-plain-hint"
                style="margin-top: 4px;"
              >
                {{ matchExplanationOf(stmt) }}
              </div>
              <!-- 垫付报销：不替老板断言「可冲减」，只把欠款来源说清并问一句白话 -->
              <div v-if="advancePayableOf(stmt)" class="plan-advance-payable">
                <i class="ri-question-line" aria-hidden="true"></i>
                <span>
                  {{ advancePayableOf(stmt).kind === 'opening' ? '建账时你欠' : '账上还欠' }}
                  「{{ advancePayableOf(stmt).accountName }} · {{ advancePayableOf(stmt).counterparty }}」
                  <strong>¥{{ advancePayableOf(stmt).available }}</strong>
                  <template v-if="advancePayableSourceText(stmt)">（{{ advancePayableSourceText(stmt) }}）</template>。
                  这笔是还他的垫付款吗？
                </span>
              </div>
              <!-- 收回客户欠款：检测到该客户账上有 1122 应收余额/待核销发票，提醒勿重复记收入 -->
              <div v-if="receivableSettlementOf(stmt)" class="plan-advance-payable is-warn">
                <i class="ri-error-warning-line" aria-hidden="true"></i>
                <span>
                  客户「{{ receivableSettlementOf(stmt).counterparty }}」账上有
                  <template v-if="Number(receivableSettlementOf(stmt).postedBalance) > 0">
                    {{ receivableSettlementOf(stmt).hasOpening ? '期初/前期' : '已入账' }}应收欠款 <strong>¥{{ receivableSettlementOf(stmt).postedBalance }}</strong>
                  </template>
                  <template v-if="Number(receivableSettlementOf(stmt).postedBalance) > 0 && Number(receivableSettlementOf(stmt).draftInvoiceTotal) > 0">、</template>
                  <template v-if="Number(receivableSettlementOf(stmt).draftInvoiceTotal) > 0">
                    待核销销项发票 <strong>¥{{ receivableSettlementOf(stmt).draftInvoiceTotal }}</strong>
                    <template v-if="Number(receivableSettlementOf(stmt).postedBalance) < 0">
                      ，抵扣前期预收 <strong>¥{{ Math.abs(Number(receivableSettlementOf(stmt).postedBalance)).toFixed(2) }}</strong> 后净应收 <strong>¥{{ receivableSettlementOf(stmt).totalReceivable }}</strong>
                    </template>
                  </template>。
                  这笔是收回客户欠款/部分回款吗？（避免重复记收入）
                </span>
              </div>
              <!-- 非应收场景的差额候选单据线索：有相近单据但金额不一致，不自动配对，提醒核实 -->
              <div
                v-if="getAiSuggestion(stmt.id)?.type === 'difference' && getAiSuggestion(stmt.id)?.matchedEntry && !receivableSettlementOf(stmt)"
                class="plan-advance-payable is-warn"
              >
                <i class="ri-error-warning-line" aria-hidden="true"></i>
                <span>
                  疑似关联单据「{{ getAiSuggestion(stmt.id).matchedEntry.title }}」（¥{{ Number(getAiSuggestion(stmt.id).matchedEntry.amount || 0).toFixed(2) }}，与本笔流水差额 ¥{{ Number(getAiSuggestion(stmt.id).amountDifference || 0).toFixed(2) }}），因金额不一致未自动配对；请核实是部分收付款还是按上述分类入账。
                </span>
              </div>
              <!-- 发票疑似个人垫付报销：引导先在下方「待确认单据」按统一流程确认垫付人与分类 -->
              <div v-if="invoiceReimbursementOf(stmt)" class="plan-advance-payable is-warn">
                <i class="ri-error-warning-line" aria-hidden="true"></i>
                <span>
                  付款对象是 <strong>{{ invoiceReimbursementOf(stmt).counterparty || '个人' }}</strong>，发票销方是 <strong>{{ invoiceReimbursementOf(stmt).sellerName }}</strong>——请先在下方「待确认单据」确认垫付人与用途分类，再回来一键配对。
                </span>
              </div>
              <!-- 流水对方与发票销方不一致的兜底提醒 -->
              <div
                v-else-if="getAiSuggestion(stmt.id)?.type === 'match' && getAiSuggestion(stmt.id)?.counterpartyMismatch"
                class="plan-advance-payable is-warn"
              >
                <i class="ri-error-warning-line" aria-hidden="true"></i>
                <span>流水对方与发票{{ Number(stmt.amount || 0) > 0 ? '购方' : '销方' }}不一致，请核对后再确认配对。</span>
              </div>
              <!-- 对公发票仍归在兜底科目（其他支出）时的提醒：确认配对前先通过「修改单据」改具体科目 -->
              <div
                v-else-if="matchedFallbackCategoryOf(stmt)"
                class="plan-advance-payable is-warn"
              >
                <i class="ri-error-warning-line" aria-hidden="true"></i>
                <span v-if="suggestedSubAccountOf(stmt)">
                  建议新建科目：<strong>{{ suggestedSubAccountOf(stmt)!.name }}</strong>（{{ suggestedSubAccountOf(stmt)!.parentCode }} 下新建二级），点「建科并配对」将自动建科并归入该科目；也可点「修改单据」手动指定。
                </span>
                <span v-else-if="(getAiSuggestion(stmt.id)?.matchedEntryIds?.length || 0) > 1">
                  合并单据中有 {{ fallbackMatchedEntriesOf(stmt).length || (getAiSuggestion(stmt.id)?.matchedEntryIds?.length || 0) }} 笔仍归在兜底科目「其他支出」，请先点「修改待定单据」确认具体用途科目，再确认配对。
                </span>
                <span v-else>这张发票目前归在兜底科目「其他支出」，建议先点「修改单据」确认具体用途科目，再确认配对。</span>
              </div>
              <!-- 同主体服务费进项与公户收款对称提示：防止已开全额销项票时先点流水重复记收入 -->
              <div
                v-if="statementPlatformFeeHintOf(stmt)"
                class="plan-advance-payable statement-platform-fee-hint"
                :class="{ 'is-warn': statementPlatformFeeHintOf(stmt)!.state !== 'deducted' }"
              >
                <i
                  :class="statementPlatformFeeHintOf(stmt)!.state === 'deducted' ? 'ri-exchange-funds-line' : 'ri-error-warning-line'"
                  aria-hidden="true"
                ></i>
                <span>
                  {{ statementPlatformFeeHintOf(stmt)!.reason }}
                  <button
                    v-if="statementPlatformFeeHintOf(stmt)!.state === 'pending' && statementPlatformFeeHintOf(stmt)!.matchedEntryId"
                    type="button"
                    class="plan-inline-link"
                    @click="scrollToPendingEntry(statementPlatformFeeHintOf(stmt)!.matchedEntryId)"
                  >查看下方发票</button>
                </span>
              </div>
              </div>

              <!-- 操作与调整区（左次右主：次级修改在左，主确认按钮固定最右对齐） -->
              <div class="reconcile-cell-action">
                <!-- 非配对场景次级入口：关联多票（有可用单据时）/ 改分类 -->
                <NButton
                  v-if="!hasExistingEntrySuggestion(stmt) && getMultiMatchCandidatesForStatement(stmt).length >= 1"
                  size="small"
                  tertiary
                  class="reconcile-multi-btn"
                  :disabled="quickSubmittingId === stmt.id"
                  @click="openMultiMatchModal(stmt)"
                >
                  <template #icon><i class="ri-stack-line" aria-hidden="true" /></template>
                  关联多票
                </NButton>
                <NButton
                  v-if="advancePayableOf(stmt)"
                  size="small"
                  tertiary
                  class="reconcile-new-expense-btn"
                  :disabled="quickSubmittingId === stmt.id"
                  @click="handleAdvanceAsNewExpense(stmt)"
                >
                  <template #icon><i class="ri-add-line" /></template>
                  不是，新支出
                </NButton>
                <NButton
                  v-if="receivableSettlementOf(stmt)"
                  size="small"
                  tertiary
                  class="reconcile-new-expense-btn"
                  :disabled="quickSubmittingId === stmt.id"
                  @click="handleReceivableAsNewIncome(stmt)"
                >
                  <template #icon><i class="ri-add-line" /></template>
                  不是，新收入
                </NButton>
                <NButton
                  v-if="!hasExistingEntrySuggestion(stmt)"
                  size="small"
                  tertiary
                  class="reconcile-modify-btn"
                  :disabled="quickSubmittingId === stmt.id"
                  @click="openManualClassify(stmt, effectiveSuggestion(stmt)?.suggestedEntry)"
                >
                  <template #icon><i class="ri-edit-line" /></template>
                  改分类<span class="sr-only">详细记账</span>
                </NButton>
                <!-- 已配对指向有效凭证（草稿可直接改；已过账可红冲重记）：确认前允许调整 -->
                <NButton
                  v-if="editableMatchedEntryOf(stmt)"
                  size="small"
                  tertiary
                  class="reconcile-modify-btn"
                  :disabled="quickSubmittingId === stmt.id"
                  @click="openPendingEntryEdit(editableMatchedEntryOf(stmt))"
                >
                  <template #icon><i class="ri-edit-line" /></template>
                  修改单据
                </NButton>
                <NButton
                  v-else-if="fallbackMatchedEntriesOf(stmt).length > 0"
                  size="small"
                  tertiary
                  class="reconcile-modify-btn"
                  :disabled="quickSubmittingId === stmt.id"
                  @click="openPendingEntryEdit(fallbackMatchedEntriesOf(stmt)[0], fallbackMatchedEntriesOf(stmt).slice(1))"
                >
                  <template #icon><i class="ri-edit-line" /></template>
                  修改待定单据
                </NButton>
                <NButton
                  v-if="hasExistingEntrySuggestion(stmt) && !invoiceReimbursementOf(stmt)"
                  size="small"
                  tertiary
                  class="reconcile-modify-btn"
                  :disabled="quickSubmittingId === stmt.id"
                  @click="openManualClassify(stmt, null, { bypassMatch: true })"
                >
                  <template #icon><i class="ri-price-tag-3-line" /></template>
                  不配对，改分类
                </NButton>
                <NButton
                  v-if="getAiSuggestion(stmt.id)?.type === 'match' && (getAiSuggestion(stmt.id)?.matchedEntryIds?.length || 0) <= 1 && getMultiMatchCandidatesForStatement(stmt).length > 1"
                  size="small"
                  quaternary
                  class="reconcile-detail-btn"
                  @click="openMultiMatchModal(stmt, getAiSuggestion(stmt.id)?.matchedEntryIds || (getAiSuggestion(stmt.id)?.matchedEntryId ? [getAiSuggestion(stmt.id).matchedEntryId] : []))"
                >
                  <template #icon><i class="ri-arrow-left-right-line" /></template>
                  换单据
                </NButton>

                <!-- 已匹配多张发票：这里是唯一能调整合并清单的入口。
                     单笔匹配不再给「核对已有账目」：匹配单据标题本身可点开凭证弹窗，
                     旧按钮只弹一句无落点的提示。 -->
                <NButton
                  v-if="(getAiSuggestion(stmt.id)?.matchedEntryIds?.length || 0) > 1"
                  size="small"
                  quaternary
                  class="reconcile-detail-btn"
                  @click="openMultiMatchModal(stmt, getAiSuggestion(stmt.id)?.matchedEntryIds || [])"
                >
                  <template #icon><i class="ri-link-m" /></template>
                  调整多票勾选
                </NButton>
                <NButton
                  v-if="matchUndoableEntries(stmt).length"
                  size="small"
                  quaternary
                  type="error"
                  @click="undoMatchEntry(stmt)"
                >
                  撤销原入账
                </NButton>

                <!-- 次级入口：确属公户直付而非个人报销时的退路 -->
                <NButton
                  v-if="getAiSuggestion(stmt.id)?.type === 'match' && invoiceReimbursementOf(stmt)"
                  size="small"
                  tertiary
                  class="reconcile-modify-btn"
                  :loading="quickSubmittingId === stmt.id"
                  @click="handleAcceptSuggested(stmt)"
                >
                  按公户直付
                </NButton>

                <!-- 主确认按钮：固定最右侧对齐 -->
                <NButton
                  v-if="getAiSuggestion(stmt.id)?.type === 'match' && invoiceReimbursementOf(stmt)"
                  size="small"
                  type="primary"
                  class="reconcile-primary-btn"
                  @click="scrollToPendingEntry(invoiceReimbursementOf(stmt).entryId)"
                >
                  <template #icon><i class="ri-arrow-down-line" /></template>
                  去下方确认发票
                </NButton>
                <NButton
                  v-else-if="getAiSuggestion(stmt.id)?.type === 'match'"
                  size="small"
                  type="primary"
                  :secondary="!suggestedSubAccountOf(stmt)"
                  class="reconcile-primary-btn"
                  :loading="quickSubmittingId === stmt.id"
                  @click="handleAcceptSuggested(stmt)"
                >
                  <template v-if="suggestedSubAccountOf(stmt)" #icon><i class="ri-add-circle-line" /></template>
                  {{ suggestedSubAccountOf(stmt) ? '建科并配对' : '确认配对' }}
                </NButton>
                <NButton
                  v-else-if="findMatchingInvoiceForStatement(stmt)"
                  size="small"
                  type="primary"
                  secondary
                  class="reconcile-primary-btn"
                  :loading="quickSubmittingId === stmt.id"
                  @click="handleMatchInvoiceDirect(stmt, findMatchingInvoiceForStatement(stmt)!)"
                >
                  关联发票
                </NButton>
                <template v-else-if="getPayrollSettlement(stmt)">
                  <NButton
                    v-if="getPayrollSettlement(stmt).mode === 'salary_module_required' && payrollDiagnosisOf(stmt)?.canSupplementCurrentPeriod"
                    size="small"
                    type="primary"
                    class="reconcile-primary-btn"
                    :loading="quickSubmittingId === stmt.id"
                    @click="handlePayrollSupplementAction(stmt)"
                  >
                    <template #icon><i class="ri-add-circle-line" /></template>
                    当月补提并发放
                  </NButton>
                  <NButton
                    v-if="getPayrollSettlement(stmt).mode === 'salary_module_required' && payrollHistoricalOpeningOf(stmt)"
                    size="small"
                    type="default"
                    secondary
                    :loading="quickSubmittingId === stmt.id"
                    @click="handleHistoricalOpeningPayrollAction(stmt)"
                  >
                    冲销前期应付
                  </NButton>
                  <NButton
                    size="small"
                    :type="['salary_sheet', 'opening_balance'].includes(getPayrollSettlement(stmt).mode) ? 'primary' : (payrollDiagnosisOf(stmt)?.canSupplementCurrentPeriod ? 'default' : 'warning')"
                    :tertiary="getPayrollSettlement(stmt).mode === 'salary_module_required' && Boolean(payrollDiagnosisOf(stmt)?.canSupplementCurrentPeriod)"
                    :secondary="!(getPayrollSettlement(stmt).mode === 'salary_module_required' && Boolean(payrollDiagnosisOf(stmt)?.canSupplementCurrentPeriod)) && !['salary_sheet', 'opening_balance'].includes(getPayrollSettlement(stmt).mode)"
                    :class="!(getPayrollSettlement(stmt).mode === 'salary_module_required' && Boolean(payrollDiagnosisOf(stmt)?.canSupplementCurrentPeriod)) ? 'reconcile-primary-btn' : ''"
                    :loading="quickSubmittingId === stmt.id"
                    @click="handlePayrollSettlementAction(stmt)"
                  >
                    <template #icon>
                      <i :class="['salary_sheet', 'opening_balance'].includes(getPayrollSettlement(stmt).mode) ? 'ri-check-line' : 'ri-arrow-right-up-line'" />
                    </template>
                    <template v-if="getPayrollSettlement(stmt).mode === 'salary_sheet'">
                      核销 {{ getPayrollSettlement(stmt).month }} {{ getPayrollSettlement(stmt).label }}
                    </template>
                    <template v-else-if="getPayrollSettlement(stmt).mode === 'opening_balance'">
                      {{ openingPayrollActionLabel(getPayrollSettlement(stmt), viewStore.isBoss) }}
                    </template>
                    <template v-else-if="getPayrollSettlement(stmt).mode === 'opening_balance_missing'">
                      去期初设置补录
                    </template>
                    <template v-else>
                      去工资表核对
                    </template>
                  </NButton>
                </template>
                <NButton
                  v-else-if="getAiSuggestion(stmt.id)?.suggestedEntry?.category"
                  size="small"
                  type="primary"
                  class="reconcile-primary-btn"
                  :loading="quickSubmittingId === stmt.id"
                  @click="handleAcceptSuggested(stmt)"
                >
                  <template #icon><i class="ri-check-line" /></template>
                  {{
                    advancePayableOf(stmt)
                      ? '是，还他垫付款'
                      : receivableSettlementOf(stmt)
                        ? '是，收回欠款'
                        : findRefundPairPartner(stmt)
                          ? '一并冲抵入账'
                          : suggestedSubAccountOf(stmt)
                            ? '建科并入账'
                            : isFallbackSuggestion(stmt)
                              ? '按此入账'
                              : '认可入账'
                  }}
                </NButton>
              </div>
            </div>
            </div>
          </template>
        </div>

        <!-- 支付宝资金账单待确认动账（与银行流水 feed-card reconcile-row 1:1 对齐；底层隔离 1002） -->
        <div v-if="pendingPlatformReviewItems.length > 0" class="feed-card-list" style="margin-top: 16px;">
          <div
            class="feed-group-divider"
            :class="allPlatformReviewHighConf ? 'ready' : 'attention'"
            style="justify-content: space-between;"
          >
            <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap;">
              <span>
                <i :class="allPlatformReviewHighConf ? 'ri-check-double-line' : 'ri-question-answer-line'"></i>
                支付宝待确认资金动账（{{ pendingPlatformReviewItems.length }} 笔）
              </span>
              <span class="feed-group-sub">非销售/退款动账（资金侧固定 1012002 支付宝待结算），点「改分类」可补充说明并重判</span>
            </div>
            <NButton
              size="tiny"
              :type="hasUnanalyzedPlatformReviewItems ? 'primary' : 'default'"
              :secondary="!hasUnanalyzedPlatformReviewItems"
              :loading="wechatBillReviewSuggestingAll"
              :disabled="wechatBillReviewSuggestingAll"
              @click="suggestAllReviewItems"
            >
              <template #icon><i class="ri-magic-line" aria-hidden="true" /></template>
              {{ hasUnanalyzedPlatformReviewItems ? 'AI 识别建议' : '重新识别全部' }}
            </NButton>
          </div>
          <div
            v-for="item in pendingPlatformReviewItems"
            :key="item.dedupFingerprint"
            class="feed-card reconcile-row"
            :class="{
              'high-conf': reviewCardState(item).isHighConf,
              'needs-attention': reviewCardState(item).isNeedsAttention,
            }"
          >
            <div class="reconcile-cell-fact">
              <div class="fact-lead">
                <NTag
                  size="small"
                  :type="item.signed_amount >= 0 ? 'success' : 'error'"
                  :bordered="false"
                  style="font-weight: 600; flex-shrink: 0;"
                >
                  {{ item.signed_amount >= 0 ? '收款' : '付款' }}
                </NTag>
                <span class="fact-desc" :title="item.remark || item.product_name">
                  <template v-if="item.counterparty">
                    <span class="fact-party">{{ item.counterparty }}</span>
                    <template v-if="item.remark || item.product_name">
                      <span class="fact-sep">·</span>
                      <span class="fact-summary">{{ item.remark || item.product_name }}</span>
                    </template>
                  </template>
                  <template v-else>{{ item.remark || item.product_name }}</template>
                </span>
              </div>
              <div class="fact-meta">
                <span class="fact-channel">支付宝 · {{ item.business_type || '动账' }}</span>
                <span class="fact-date">{{ item.occurred_on }}</span>
                <div class="fact-amount" :class="item.signed_amount >= 0 ? 'income' : 'expense'">
                  {{ item.signed_amount >= 0 ? '+' : '-' }}{{ formatMoney(item.amount) }}
                </div>
              </div>
            </div>

            <div class="reconcile-row-detail no-checkbox">
              <div class="reconcile-cell-plan">
                <!-- Case A: 已推荐或已手动选定科目（与银行流水 Case 3b 同款单行 plan-badge） -->
                <div
                  v-if="reviewCardState(item).activeChoice"
                  class="plan-badge"
                  :class="reviewCardState(item).isNeedsAttention ? 'fallback' : 'standard'"
                >
                  <span class="plan-label">{{ reviewCardState(item).matchesSuggestion ? '建议分类：' : '已选分类：' }}</span>
                  <strong class="plan-category">{{ reviewCardState(item).activeChoice!.category }}</strong>
                  <span class="plan-account-preview">
                    <i class="ri-arrow-right-line" style="font-size: 11px;"></i>
                    {{ reviewCardState(item).activeChoice!.accountCode }} {{ reviewCardState(item).activeChoice!.accountName }}
                  </span>
                  <NTooltip
                    v-if="item.suggestion?.reason || reviewCardState(item).badgeLabel"
                    trigger="hover"
                    placement="top"
                    :style="{ maxWidth: '380px' }"
                  >
                    <template #trigger>
                      <span
                        class="plan-evidence-pill"
                        :class="reviewCardState(item).isNeedsAttention ? 'attention' : 'verified'"
                      >
                        <i
                          :class="reviewCardState(item).isNeedsAttention ? 'ri-alert-line' : 'ri-shield-check-line'"
                          style="font-size: 11px;"
                        ></i>
                        <span>{{ reviewCardState(item).badgeLabel }}</span>
                      </span>
                    </template>
                    <div style="font-size: 12px; line-height: 1.5; color: rgba(255, 255, 255, 0.82);">
                      <div style="font-weight: 600; margin-bottom: 3px; color: var(--solo-bg-blue-soft);">记账依据分析</div>
                      <div>
                        {{
                          reviewCardState(item).matchesSuggestion
                            ? (item.suggestion?.reason || '系统根据交易对手与动账特征识别')
                            : '已由你手动指定核算科目（资金侧固定 1012002 支付宝待结算）。'
                        }}
                      </div>
                      <template v-if="reviewCardState(item).matchesSuggestion && item.suggestion?.voucherPreview">
                        <div style="font-weight: 600; margin-top: 6px; margin-bottom: 3px; color: var(--solo-bg-blue-soft);">分录预览</div>
                        <div>{{ formatReviewVoucherLines(item.suggestion.voucherPreview) }}</div>
                      </template>
                    </div>
                  </NTooltip>
                </div>

                <!-- Case B: AI 建议跳过 -->
                <div
                  v-else-if="reviewCardState(item).isSkipSuggested"
                  class="plan-badge fallback"
                >
                  <span class="plan-label">AI 建议跳过：</span>
                  <strong class="plan-category">{{ item.suggestion?.category || '内部划转/无需入账' }}</strong>
                  <NTooltip trigger="hover" placement="top" :style="{ maxWidth: '380px' }">
                    <template #trigger>
                      <span class="plan-evidence-pill attention">
                        <i class="ri-alert-line" style="font-size: 11px;"></i>
                        <span>{{ reviewCardState(item).badgeLabel }}</span>
                      </span>
                    </template>
                    <div style="font-size: 12px; line-height: 1.5; color: rgba(255, 255, 255, 0.82);">
                      <div style="font-weight: 600; margin-bottom: 3px; color: var(--solo-bg-blue-soft);">记账依据分析</div>
                      <div>{{ item.suggestion?.reason || '建议跳过（如内部充值划转，避免与银行端重复入账）' }}</div>
                    </div>
                  </NTooltip>
                </div>

                <!-- Case C: 尚未 AI 识别且未手动指定科目（与银行流水 Case 4 同款） -->
                <div v-else class="plan-alternatives">
                  <div class="plan-badge none">
                    <i :class="item.suggestLoading ? 'ri-loader-4-line' : 'ri-question-line'" style="font-size: 13px;"></i>
                    <span class="plan-label">{{ item.suggestLoading ? 'AI 正在分析推荐分类...' : '待指定核算科目' }}</span>
                  </div>
                  <button
                    v-if="!item.suggestLoading"
                    type="button"
                    class="plan-ask-ai"
                    @click="suggestSingleReviewItem(item.dedupFingerprint)"
                  >
                    <i class="ri-magic-line" style="font-size: 12px;"></i> AI 识别
                  </button>
                </div>
              </div>

              <div class="reconcile-cell-action">
                <NButton
                  size="small"
                  tertiary
                  class="reconcile-modify-btn"
                  :disabled="item.confirmLoading"
                  @click="openPlatformReviewDialog(item.dedupFingerprint)"
                >
                  <template #icon><i class="ri-edit-line" /></template>
                  改分类
                </NButton>
                <NButton
                  v-if="!reviewCardState(item).isSkipSuggested"
                  size="small"
                  quaternary
                  class="reconcile-detail-btn"
                  :disabled="item.confirmLoading"
                  @click="toggleSkipReviewItem(item.dedupFingerprint)"
                >
                  跳过
                </NButton>
                <NButton
                  v-if="reviewCardState(item).activeChoice"
                  size="small"
                  type="primary"
                  class="reconcile-primary-btn"
                  :loading="item.confirmLoading"
                  :disabled="item.confirmLoading"
                  @click="confirmSingleReviewItem(item.dedupFingerprint)"
                >
                  <template #icon><i class="ri-check-line" /></template>
                  认可入账
                </NButton>
                <NButton
                  v-else-if="reviewCardState(item).isSkipSuggested"
                  size="small"
                  type="warning"
                  secondary
                  class="reconcile-primary-btn"
                  :disabled="item.confirmLoading"
                  @click="toggleSkipReviewItem(item.dedupFingerprint)"
                >
                  <template #icon><i class="ri-forbid-2-line" /></template>
                  确认跳过
                </NButton>
              </div>
            </div>
          </div>
        </div>

        <div
          v-if="skippedPlatformReviewItems.length > 0"
          class="matched-pending-hint"
          style="margin-top: 10px; justify-content: space-between; flex-wrap: wrap;"
        >
          <span>已跳过 {{ skippedPlatformReviewItems.length }} 笔支付宝非销售动账（如内部充值划转等）</span>
          <div style="display: flex; gap: 6px; flex-wrap: wrap;">
            <NButton
              v-for="item in skippedPlatformReviewItems"
              :key="item.dedupFingerprint"
              size="tiny"
              quaternary
              @click="toggleSkipReviewItem(item.dedupFingerprint)"
            >
              恢复 {{ item.occurred_on }} {{ formatMoney(item.amount) }}
            </NButton>
          </div>
        </div>

        <!-- 当全月单据均已被上方银行流水认领时的简短状态说明，避免误以为单据凭空消失 -->
        <div
          v-if="pendingEntryList.length === 0 && bankMatchedPendingEntriesCount > 0 && unmatchedStatements.length > 0"
          class="matched-pending-hint"
        >
          <i class="ri-links-line" aria-hidden="true"></i>
          <span>另有 {{ bankMatchedPendingEntriesCount }} 笔发票/单据已在上方银行流水中自动匹配，确认流水即可一并核销。</span>
        </div>

        <!-- 已挂 1012 平台待结算、尚未在当月银行流水到账的逐笔平台订单（如月底跨月 T+1 结算） -->
        <div
          v-if="inTransitPlatformBills"
          class="matched-pending-hint"
          data-testid="in-transit-platform-bills-hint"
        >
          <i class="ri-time-line" aria-hidden="true"></i>
          <span>
            另有 {{ inTransitPlatformBills.count }} 笔{{ inTransitPlatformBills.platformLabels.join(' / ') || '平台' }}收款已入账（<template v-if="inTransitPlatformBills.dates.length === 1">{{ inTransitPlatformBills.dates[0].slice(5) }}，</template>净额 {{ formatMoney(inTransitPlatformBills.netAmount) }}），挂在平台待结算科目（1012），待银行结算到账后自动核销，无需在此重复操作。
          </span>
        </div>

        <!-- 待确认的发票与日常收支：仅列在上方公户流水尚未对上的孤儿单据，兜底确认垫付/挂账去向 -->
        <template v-if="pendingEntryList.length > 0">
          <div id="closing-pending-entries" class="feed-section-header" style="margin-top: 20px;">
            <div style="font-weight: 600; font-size: 14px; color: var(--solo-text-primary); display: flex; align-items: center; gap: 6px;">
              <i class="ri-file-list-3-line" style="color: var(--solo-primary);"></i>
              <span>待确认款项的单据 ({{ pendingEntryList.length }})</span>
            </div>
            <span style="font-size: 12px; color: var(--solo-text-muted);">
              以下发票或日常收支在本月公户未找到对应流水，点一下确认实际收付情况即可自动入账
              <template v-if="bankMatchedPendingEntriesCount > 0"> · 另有 {{ bankMatchedPendingEntriesCount }} 笔已在上方流水中自动匹配</template>
            </span>
          </div>
          <NAlert v-if="monthStatements.length === 0" type="warning" :bordered="false" style="margin-bottom: 12px;">
            本月还没有导入公户流水，请先确认是否漏导银行流水；若确定是通过个人垫付或尚未收付款，请直接点选下方胶囊按钮。
          </NAlert>

          <div v-if="pendingEntryList.length >= 2" class="pending-batch-toolbar">
            <div class="pending-batch-top">
              <NCheckbox
                :checked="allVisiblePendingSelected"
                :indeterminate="someVisiblePendingSelected"
                :disabled="visibleCompatibleSelectableEntries.length === 0 || batchDispositionSubmitting"
                @update:checked="toggleSelectAllPending"
              >
                <span class="pending-batch-select-label">全选可批量 ({{ visibleCompatibleSelectableEntries.length }})</span>
              </NCheckbox>
              <div v-if="pendingCategoryBuckets.length >= 2" class="pending-batch-filters">
                <NButton
                  size="tiny"
                  round
                  :type="pendingCategoryFilter === '__all__' ? 'primary' : 'default'"
                  :secondary="pendingCategoryFilter === '__all__'"
                  :quaternary="pendingCategoryFilter !== '__all__'"
                  @click="pendingCategoryFilter = '__all__'"
                >全部 ({{ pendingEntryList.length }})</NButton>
                <NButton
                  v-for="bucket in pendingCategoryBuckets"
                  :key="bucket.key"
                  size="tiny"
                  round
                  :type="pendingCategoryFilter === bucket.key ? 'primary' : 'default'"
                  :secondary="pendingCategoryFilter === bucket.key"
                  :quaternary="pendingCategoryFilter !== bucket.key"
                  @click="pendingCategoryFilter = bucket.key"
                >{{ bucket.label }} ({{ bucket.count }})</NButton>
              </div>
            </div>
            <div v-if="selectedPendingEntries.length > 0" class="pending-batch-actions">
              <span class="pending-batch-summary">
                已选 <strong>{{ selectedPendingEntries.length }}</strong> 笔（合计 {{ formatMoney(selectedPendingSummary.totalAmount) }}）→ 统一确认为：
              </span>
              <div class="pending-batch-chips">
                <template v-if="selectedPendingDirection === 'expense'">
                  <NButton
                    size="tiny"
                    round
                    type="primary"
                    secondary
                    :loading="batchDispositionSubmitting"
                    :disabled="batchDispositionSubmitting"
                    @click="batchAcceptPendingDisposition({ payer: 'boss_personal', label: '老板垫付（计入公司欠老板款）' })"
                  >老板垫付</NButton>
                  <NDropdown
                    trigger="click"
                    :options="employeePayerOptions"
                    :disabled="batchDispositionSubmitting"
                    @select="(key: string) => batchAcceptPendingDisposition({ payer: key, label: key.includes(':') ? `员工垫付（${key.split(':')[1]}）` : '员工垫付' })"
                  >
                    <NButton size="tiny" round secondary :disabled="batchDispositionSubmitting">
                      员工垫付 <i class="ri-arrow-down-s-line" style="font-size: 11px; margin-left: 2px;"></i>
                    </NButton>
                  </NDropdown>
                  <NDropdown
                    v-if="shareholderPayerOptions.length"
                    trigger="click"
                    :options="shareholderPayerOptions"
                    :disabled="batchDispositionSubmitting"
                    @select="(key: string) => batchAcceptPendingDisposition({ payer: key, label: `股东垫付（${key.split(':')[1]}）` })"
                  >
                    <NButton size="tiny" round secondary :disabled="batchDispositionSubmitting">
                      股东垫付 <i class="ri-arrow-down-s-line" style="font-size: 11px; margin-left: 2px;"></i>
                    </NButton>
                  </NDropdown>
                  <NButton
                    size="tiny"
                    round
                    secondary
                    :disabled="batchDispositionSubmitting"
                    @click="batchAcceptPendingDisposition({ paymentStatus: 'unpaid', label: '还没付款（计入应付供应商挂账）' })"
                  >还没付款</NButton>
                  <NButton
                    size="tiny"
                    round
                    secondary
                    :disabled="batchDispositionSubmitting"
                    @click="batchAcceptPendingDisposition({ payer: 'prepaid_deduct', label: '预存扣款（冲减前期预付余额）' })"
                  >预存扣款</NButton>
                  <NDropdown
                    trigger="click"
                    :options="platformFeeDeductOptions"
                    :disabled="batchDispositionSubmitting"
                    @select="(key: string) => batchAcceptPendingDisposition({ payer: key, label: platformFeeDeductLabel(key) })"
                  >
                    <NButton size="tiny" round secondary :disabled="batchDispositionSubmitting">
                      平台坐扣 <i class="ri-arrow-down-s-line" style="font-size: 11px; margin-left: 2px;"></i>
                    </NButton>
                  </NDropdown>
                </template>
                <template v-else>
                  <NButton
                    size="tiny"
                    round
                    type="primary"
                    secondary
                    :loading="batchDispositionSubmitting"
                    :disabled="batchDispositionSubmitting"
                    @click="batchAcceptPendingDisposition({ paymentStatus: 'unpaid', label: '客户未付款（计入客户应收欠款）' })"
                  >客户未付款</NButton>
                  <NButton
                    size="tiny"
                    round
                    secondary
                    :disabled="batchDispositionSubmitting"
                    @click="batchAcceptPendingDisposition({ payer: 'boss_personal', label: '老板私户代收（计入老板暂存公款）' })"
                  >老板私户收</NButton>
                  <NDropdown
                    v-if="shareholderPayerOptions.length"
                    trigger="click"
                    :options="shareholderPayerOptions"
                    :disabled="batchDispositionSubmitting"
                    @select="(key: string) => batchAcceptPendingDisposition({ payer: key, label: `股东私户代收（${key.split(':')[1]}）` })"
                  >
                    <NButton size="tiny" round secondary :disabled="batchDispositionSubmitting">
                      股东私户收 <i class="ri-arrow-down-s-line" style="font-size: 11px; margin-left: 2px;"></i>
                    </NButton>
                  </NDropdown>
                  <NButton
                    size="tiny"
                    round
                    secondary
                    :disabled="batchDispositionSubmitting"
                    @click="batchAcceptPendingDisposition({ payer: 'platform_balance', label: '在平台未提现（计入平台待提现余额）' })"
                  >在平台未提现</NButton>
                  <NButton
                    size="tiny"
                    round
                    secondary
                    :disabled="batchDispositionSubmitting"
                    @click="batchAcceptPendingDisposition({ payer: 'advance_offset', label: '冲前期预收（核销前期预收客户款）' })"
                  >冲前期预收</NButton>
                </template>
                <NButton size="tiny" quaternary :disabled="batchDispositionSubmitting" @click="clearPendingSelection">
                  取消选择
                </NButton>
              </div>
            </div>
          </div>

          <div class="pending-entry-list">
            <div
              v-for="entry in filteredPendingEntryList"
              :key="entry.id"
              :data-pending-entry-id="entry.id"
              class="pending-entry-card"
              :class="{
                'pending-entry-card--expanded': expandedDispositionEntryId === entry.id || expandedPriorPaidEntryId === entry.id,
                'pending-entry-card--suggested': !!findStatementCandidateForEntry(entry) || !!priorPaidSuggestionOf(entry) || !!prepaidOffsetSuggestionOf(entry) || !!platformFeeHintOf(entry),
              }"
            >
              <div class="pending-entry-header">
                <div class="pending-entry-main">
                  <div class="pending-entry-title">
                    <NCheckbox
                      v-if="pendingEntryList.length >= 2"
                      :checked="selectedPendingIds.includes(String(entry.id))"
                      :disabled="!!pendingCheckboxDisabledReason(entry) || batchDispositionSubmitting"
                      :title="pendingCheckboxDisabledReason(entry) || '勾选参与批量确认'"
                      @update:checked="(checked: boolean) => togglePendingEntrySelected(entry, checked)"
                    />
                    <NTag v-if="isRedInvoiceEntry(entry)" size="small" :bordered="false" type="error">
                      {{ entry.direction === 'income' ? '销项红字' : '进项红字' }}
                    </NTag>
                    <NTag v-else-if="entry.source === 'invoice_import' || entry.invoiceNumber" size="small" :bordered="false" :type="entry.direction === 'income' ? 'success' : 'warning'">
                      {{ entry.direction === 'income' ? '销项发票' : '进项发票' }}
                    </NTag>
                    <NTag v-else-if="entry.source === 'receipt_import'" size="small" :bordered="false" :type="entry.documentKind === 'informal_receipt' ? 'default' : 'warning'">
                      {{ receiptKindTagLabel(entry) }}
                    </NTag>
                    <NTag v-else size="small" :bordered="false" type="info">
                      {{ entry.direction === 'income' ? '日常收入' : '日常支出' }}
                    </NTag>
                    <strong>{{ displayEntryTitle(entry) }}</strong>
                    <span class="pending-entry-date">{{ entry.date }}</span>
                    <span class="pending-entry-category">用途分类：{{ entry.category || '日常经营' }}</span>
                  </div>
                </div>
                <div class="pending-entry-amount" :class="entryIsOutflow(entry) ? 'expense' : 'income'">
                  {{ entryIsOutflow(entry) ? '-' : '+' }}{{ formatMoney(Math.abs(Number(entry.amount) || 0)) }}
                </div>
              </div>

              <!-- 疑似对应当月银行流水：整行浅蓝建议条 + 唯一实心蓝主按钮，避免挤压标题与动作区 -->
              <div v-if="findStatementCandidateForEntry(entry)" class="statement-match-suggestion">
                <i class="ri-links-line" aria-hidden="true"></i>
                <span class="pending-entry-hint">
                  {{ statementCandidateText(findStatementCandidateForEntry(entry)) }}
                </span>
                <NButton
                  size="tiny"
                  round
                  type="primary"
                  :loading="quickSubmittingId === findStatementCandidateForEntry(entry)?.statement?.id"
                  @click="handleEntryPaid(entry)"
                >关联疑似流水</NButton>
              </div>
              <!-- 无精确等额流水时：若本月公户查到同客商同方向流水（如分笔回款/已错配），提醒核对 -->
              <div
                v-else-if="sameCounterpartyStatementsOf(entry)"
                class="statement-match-suggestion same-counterparty-hint"
              >
                <i class="ri-information-line" aria-hidden="true"></i>
                <span class="pending-entry-hint">
                  本月公户查到该客商 {{ sameCounterpartyStatementsOf(entry)!.count }} 笔{{ entry.direction === 'income' ? '收款' : '付款' }}共 {{ formatMoney(sameCounterpartyStatementsOf(entry)!.totalAmount) }}（{{ sameCounterpartyStatementsOf(entry)!.items.map((item) => `${item.date.slice(5)} ${formatMoney(item.amount)} ${item.matched ? '已入账' : '待处理'}`).join('、') }}），可能为部分回款或已关联其他单据
                  <button
                    v-if="sameCounterpartyStatementsOf(entry)!.items.some((item) => !item.matched && item.id)"
                    type="button"
                    class="plan-inline-link"
                    @click="scrollIntoBank(sameCounterpartyStatementsOf(entry)!.items.find((item) => !item.matched && item.id)!.id)"
                  >定位到上方流水</button>
                </span>
              </div>

              <!-- 先付款后收票：检测到前期已入账的付款凭证，整行建议挂接（本月不重复入账） -->
              <div v-if="priorPaidSuggestionOf(entry)" class="prior-paid-suggestion">
                <i class="ri-links-line" aria-hidden="true"></i>
                <span>
                  检测到该款项已于 {{ priorPaidSuggestionOf(entry)?.occurredOn?.slice(0, 10) }}
                  入账「{{ priorPaidSuggestionOf(entry)?.summary }}」
                </span>
                <NButton
                  size="tiny"
                  round
                  type="primary"
                  :loading="priorPaidLinkingId === entry.id"
                  @click="linkToPriorPayment(entry, priorPaidSuggestionOf(entry)!)"
                >挂接到该凭证（不重复入账）</NButton>
              </div>

              <!-- 期初/前期预付或往来借方挂账建议：点击一键以「预存扣款」冲抵该往来科目 -->
              <div
                v-if="expandedDispositionEntryId !== entry.id && prepaidOffsetSuggestionOf(entry)"
                class="prior-paid-suggestion prepaid-offset-suggestion"
                :class="{ 'is-warn': !prepaidOffsetSuggestionOf(entry)?.coversFullAmount || prepaidOffsetSuggestionOf(entry)?.fuzzyPartnerMatch }"
              >
                <i class="ri-wallet-3-line" aria-hidden="true"></i>
                <span>{{ formatOffsetSuggestionNotice('prepaid', prepaidOffsetSuggestionOf(entry)!, entry.amount, viewStore.isBoss).text }}</span>
                <NButton
                  v-if="prepaidOffsetSuggestionOf(entry)?.coversFullAmount"
                  size="tiny"
                  round
                  type="primary"
                  @click="beginPrepaidOffset(entry, prepaidOffsetSuggestionOf(entry)!)"
                >{{ formatOffsetSuggestionNotice('prepaid', prepaidOffsetSuggestionOf(entry)!, entry.amount, viewStore.isBoss).buttonLabel }}</NButton>
              </div>

              <!-- 期初/前期预收或应收贷方挂账建议：点击一键以「冲前期预收」冲抵该往来科目 -->
              <div
                v-if="expandedDispositionEntryId !== entry.id && advanceOffsetSuggestionOf(entry)"
                class="prior-paid-suggestion prepaid-offset-suggestion advance-offset-suggestion"
                :class="{ 'is-warn': !advanceOffsetSuggestionOf(entry)?.coversFullAmount || advanceOffsetSuggestionOf(entry)?.fuzzyPartnerMatch }"
              >
                <i class="ri-wallet-3-line" aria-hidden="true"></i>
                <span>{{ formatOffsetSuggestionNotice('advance', advanceOffsetSuggestionOf(entry)!, entry.amount, viewStore.isBoss).text }}</span>
                <NButton
                  v-if="advanceOffsetSuggestionOf(entry)?.coversFullAmount"
                  size="tiny"
                  round
                  type="primary"
                  @click="beginAdvanceOffset(entry, advanceOffsetSuggestionOf(entry)!)"
                >{{ formatOffsetSuggestionNotice('advance', advanceOffsetSuggestionOf(entry)!, entry.amount, viewStore.isBoss).buttonLabel }}</NButton>
              </div>

              <div
                v-if="expandedDispositionEntryId !== entry.id && platformFeeHintOf(entry)"
                class="statement-match-suggestion platform-fee-hint"
              >
                <i class="ri-exchange-funds-line" aria-hidden="true"></i>
                <span :title="platformFeeHintOf(entry)!.reason">{{ platformFeeHintOf(entry)!.reason }}</span>
              </div>

              <div v-if="expandedDispositionEntryId !== entry.id" class="pending-entry-footer">
                <div class="pending-entry-actions">
                  <template v-if="isRedInvoiceEntry(entry)">
                    <span class="pending-entry-hint muted">
                      红字发票已自动冲减原应收/应付；若实际发生银行退款，请到上方流水区关联对应退款流水。
                    </span>
                  </template>
                  <template v-else>
                  <span class="pending-entry-hint muted">
                    {{
                      findStatementCandidateForEntry(entry) || priorPaidSuggestionOf(entry)
                        ? '不是这笔？选其他去向：'
                        : sameCounterpartyStatementsOf(entry)
                          ? '已核对？选择该单据去向：'
                          : (entry.direction === 'income' ? '公户未查到该笔收款，请确认款项去向：' : '公户未查到该笔扣款，请确认谁付的钱：')
                    }}
                  </span>

                  <!-- 第一步：只确认「谁付的钱」，不落库；第二步在下方原地展开确认科目 -->
                  <template v-if="entry.direction === 'expense'">
                    <NButton
                      size="tiny"
                      round
                      secondary
                      :class="{ 'disposition-chip--active': dispositionChoice[entry.id]?.payer === 'boss_personal' }"
                      @click="beginDisposition(entry, { payer: 'boss_personal', label: '老板个人垫付（计入公司欠老板款，可免税转回私卡）' })"
                    >老板垫付</NButton>
                    <NDropdown
                      trigger="click"
                      :options="employeePayerOptions"
                      @select="(key: string) => beginDisposition(entry, { payer: key, label: key.includes(':') ? `员工垫付（计入公司欠${key.split(':')[1]}报销款）` : '员工垫付（计入员工待报销款）' })"
                    >
                      <NButton
                        size="tiny"
                        round
                        secondary
                        :class="{ 'disposition-chip--active': !!dispositionChoice[entry.id]?.payer?.startsWith('employee_personal') }"
                      >
                        员工垫付 <i class="ri-arrow-down-s-line" style="font-size: 11px; margin-left: 2px;"></i>
                      </NButton>
                    </NDropdown>
                    <!-- 其他股东垫付：老板本人用左『老板垫付』，非老板股东按人拆桶（与员工垫付对称） -->
                    <NDropdown
                      v-if="shareholderPayerOptions.length"
                      trigger="click"
                      :options="shareholderPayerOptions"
                      @select="(key: string) => beginDisposition(entry, { payer: key, label: `股东垫付（计入公司欠${key.split(':')[1]}款）` })"
                    >
                      <NButton
                        size="tiny"
                        round
                        secondary
                        :class="{ 'disposition-chip--active': !!dispositionChoice[entry.id]?.payer?.startsWith('shareholder_personal') }"
                      >
                        股东垫付 <i class="ri-arrow-down-s-line" style="font-size: 11px; margin-left: 2px;"></i>
                      </NButton>
                    </NDropdown>
                    <NButton
                      size="tiny"
                      round
                      secondary
                      :class="{ 'disposition-chip--active': dispositionChoice[entry.id]?.paymentStatus === 'unpaid' }"
                      @click="beginDisposition(entry, { paymentStatus: 'unpaid', label: '还没付款（计入应付供应商挂账）' })"
                    >还没付款</NButton>
                    <NButton
                      size="tiny"
                      round
                      secondary
                      :class="{ 'disposition-chip--active': dispositionChoice[entry.id]?.payer === 'prepaid_deduct' }"
                      @click="beginDisposition(entry, { payer: 'prepaid_deduct', label: '预存扣款（冲减前期预付余额）' })"
                    >预存扣款</NButton>
                    <NDropdown
                      trigger="click"
                      :options="platformFeeDeductOptions"
                      @select="(key: string) => beginDisposition(entry, { payer: key, label: platformFeeDeductLabel(key) })"
                    >
                      <NButton
                        size="tiny"
                        round
                        :type="platformFeeHintOf(entry) ? 'primary' : 'default'"
                        secondary
                        :class="{ 'disposition-chip--active': dispositionChoice[entry.id]?.payer === 'platform_fee_deduct' || dispositionChoice[entry.id]?.payer === 'platform_fee_receivable' }"
                      >
                        平台坐扣 <i class="ri-arrow-down-s-line" style="font-size: 11px; margin-left: 2px;"></i>
                      </NButton>
                    </NDropdown>
                    <!-- 发票专用的第 5 选项：钱在前期已付并已入账，把票挂回原凭证而不是再记一笔 -->
                    <NButton
                      v-if="entry.source === 'invoice_import' || entry.invoiceNumber"
                      size="tiny"
                      round
                      secondary
                      :loading="priorPaidCandidatesLoading"
                      :class="{ 'disposition-chip--active': expandedPriorPaidEntryId === entry.id }"
                      @click="expandedPriorPaidEntryId = expandedPriorPaidEntryId === entry.id ? null : entry.id"
                    >前期已付款<i class="ri-arrow-down-s-line" style="font-size: 11px; margin-left: 2px;"></i></NButton>
                  </template>

                  <!-- 收入（销项发票 / 日常收入手工账）胶囊选项 -->
                  <template v-else>
                    <NButton
                      size="tiny"
                      round
                      secondary
                      :class="{ 'disposition-chip--active': dispositionChoice[entry.id]?.paymentStatus === 'unpaid' }"
                      @click="beginDisposition(entry, { paymentStatus: 'unpaid', label: '客户未付款（计入客户应收欠款）' })"
                    >客户未付款</NButton>
                    <NButton
                      size="tiny"
                      round
                      secondary
                      :class="{ 'disposition-chip--active': dispositionChoice[entry.id]?.payer === 'boss_personal' }"
                      @click="beginDisposition(entry, { payer: 'boss_personal', label: '老板私户代收（计入老板暂存公款）' })"
                    >老板私户收</NButton>
                    <NDropdown
                      v-if="shareholderPayerOptions.length"
                      trigger="click"
                      :options="shareholderPayerOptions"
                      @select="(key: string) => beginDisposition(entry, { payer: key, label: `股东私户代收（计入欠${key.split(':')[1]}款）` })"
                    >
                      <NButton
                        size="tiny"
                        round
                        secondary
                        :class="{ 'disposition-chip--active': !!dispositionChoice[entry.id]?.payer?.startsWith('shareholder_personal') }"
                      >
                        股东私户收 <i class="ri-arrow-down-s-line" style="font-size: 11px; margin-left: 2px;"></i>
                      </NButton>
                    </NDropdown>
                    <NButton
                      size="tiny"
                      round
                      secondary
                      :class="{ 'disposition-chip--active': dispositionChoice[entry.id]?.payer === 'platform_balance' }"
                      @click="beginDisposition(entry, { payer: 'platform_balance', label: '在平台未提现（计入平台待提现余额）' })"
                    >在平台未提现</NButton>
                    <NButton
                      size="tiny"
                      round
                      secondary
                      :class="{ 'disposition-chip--active': dispositionChoice[entry.id]?.payer === 'advance_offset' }"
                      @click="beginDisposition(entry, { payer: 'advance_offset', label: '冲前期预收（核销前期预收客户款）' })"
                    >冲前期预收</NButton>
                  </template>
                  </template>
                </div>

                <!-- 手改分录入口降为轻量文字/幽灵按钮并右置，不再抢主 CTA 视觉权重 -->
                <NButton size="tiny" quaternary class="pending-entry-edit-btn" @click="openPendingEntryEdit(entry)">
                  <template #icon><i class="ri-edit-line" /></template>
                  修改
                </NButton>
              </div>

              <!-- 前期已付款候选列表：弱匹配/多候选时展开逐条挑，空列表说明前期没有等额付款 -->
              <div v-if="expandedPriorPaidEntryId === entry.id" class="prior-paid-panel">
                <div v-if="priorPaidListFor(entry).length === 0" class="prior-paid-empty">
                  未找到金额一致的前期已入账款项。若确定已在前期付款，请先检查前期流水是否已导入并入账；若款项来自期初余额或前期预付挂账（尚未计入费用），请改选「预存扣款」冲抵预付/往来余额；否则请选择上方付款方式。
                </div>
                <div
                  v-for="candidate in priorPaidListFor(entry)"
                  :key="candidate.entryId"
                  class="prior-paid-item"
                >
                  <div class="prior-paid-item-main">
                    <strong>{{ priorPaidCandidateTitle(candidate) }}</strong>
                    <span class="prior-paid-item-desc">{{ candidate.statementDescription || candidate.summary }}</span>
                  </div>
                  <NButton
                    size="tiny"
                    round
                    type="primary"
                    secondary
                    :loading="priorPaidLinkingId === entry.id"
                    @click="linkToPriorPayment(entry, candidate)"
                  >挂接</NButton>
                </div>
              </div>

              <!-- 第二步：原地接管底部操作栏，合并去向、分类与单行分录预览 -->
              <div v-if="expandedDispositionEntryId === entry.id" class="pending-entry-plan">
                <div class="pending-entry-plan-head">
                  <div class="pending-entry-plan-payer">
                    <span class="plan-label">已选去向</span>
                    <NTag size="small" :bordered="false" type="info">
                      {{ dispositionChoice[entry.id]?.label || '已选付款方式' }}
                    </NTag>
                    <NButton text size="tiny" type="primary" @click="cancelDisposition(entry)">更改付款人</NButton>
                  </div>
                  <div
                    v-if="dispositionChoice[entry.id]?.payer === 'prepaid_deduct' || dispositionChoice[entry.id]?.payer === 'advance_offset'"
                    class="pending-entry-plan-category pending-entry-plan-offset"
                  >
                    <span class="plan-label">冲减科目</span>
                    <NSelect
                      :value="dispositionOffsetAccount[entry.id] || (dispositionChoice[entry.id]?.payer === 'advance_offset' ? '2203' : '1123')"
                      :options="dispositionChoice[entry.id]?.payer === 'advance_offset' ? advanceOffsetOptionsFor(entry) : prepaidOffsetOptionsFor(entry)"
                      size="small"
                      class="plan-category-select"
                      @update:value="(value: string) => setDispositionOffsetAccount(entry, value)"
                    />
                  </div>
                  <div
                    v-if="dispositionChoice[entry.id]?.payer === 'advance_offset' && advanceOffsetPartnerOptionsFor(entry).length > 1"
                    class="pending-entry-plan-category pending-entry-plan-offset"
                  >
                    <span class="plan-label">冲减客商</span>
                    <NSelect
                      :value="dispositionOffsetPartner[entry.id] || ''"
                      :options="advanceOffsetPartnerOptionsFor(entry)"
                      filterable
                      size="small"
                      class="plan-category-select"
                      @update:value="(value: string) => setDispositionOffsetPartner(entry, value)"
                    />
                  </div>
                  <div class="pending-entry-plan-category">
                    <span class="plan-label">记入分类</span>
                    <NSelect
                      :value="dispositionCategorySelected[entry.id]"
                      :options="dispositionCategorySelectGroups(entry)"
                      placeholder="换分类"
                      size="small"
                      class="plan-category-select"
                      :menu-props="CATEGORY_MENU_PROPS"
                      @update:value="(value: string) => setDispositionCategory(entry, value)"
                    />
                    <NTag
                      v-if="dispositionPreview[entry.id]?.preview?.source === 'fallback'"
                      size="tiny"
                      :bordered="false"
                      type="warning"
                    >兜底科目，建议换分类</NTag>
                    <span
                      v-else-if="dispositionRecommendationReason(entry)"
                      class="plan-ai-reason"
                    >
                      AI 建议：{{ dispositionRecommendationReason(entry) }}
                    </span>
                    <span v-if="dispositionRecommendation[entry.id] === 'loading'" class="plan-muted">AI 正在看这张票…</span>
                  </div>
                </div>
                <div v-if="dispositionPreview[entry.id]?.preview?.willReverse" class="plan-note">
                  该凭证已过账，确认后会红冲原凭证并按新科目重记。
                </div>
                <div
                  v-for="warning in dispositionPreview[entry.id]?.preview?.warnings || []"
                  :key="warning.code"
                  class="plan-note warning"
                >{{ formatPreviewWarningMessage(warning, viewStore.isBoss) }}</div>
                <div class="pending-entry-plan-controls">
                  <div class="pending-entry-plan-lines">
                    <NSpin v-if="dispositionPreview[entry.id]?.loading" size="small" />
                    <template v-else-if="dispositionPreviewOf(entry)">
                      <template v-if="dispositionPreviewDebitLines(entry).length === 1 && dispositionPreviewCreditLines(entry).length === 1">
                        <span class="plan-line is-compact">
                          <span class="plan-side debit">借</span>
                          <span class="plan-code">{{ dispositionPreviewDebitLines(entry)[0].accountCode }}</span>
                          <span class="plan-name">{{ dispositionPreviewDebitLines(entry)[0].accountName }}</span>
                          <span v-if="dispositionPreviewDebitLines(entry)[0].partnerName" class="plan-partner">（往来：{{ dispositionPreviewDebitLines(entry)[0].partnerName }}）</span>
                        </span>
                        <i class="ri-arrow-right-line plan-line-arrow" aria-hidden="true" />
                        <span class="plan-line is-compact">
                          <span class="plan-side credit">贷</span>
                          <span class="plan-code">{{ dispositionPreviewCreditLines(entry)[0].accountCode }}</span>
                          <span class="plan-name">{{ dispositionPreviewCreditLines(entry)[0].accountName }}</span>
                          <span v-if="dispositionPreviewCreditLines(entry)[0].partnerName" class="plan-partner">（往来：{{ dispositionPreviewCreditLines(entry)[0].partnerName }}）</span>
                        </span>
                      </template>
                      <div v-else class="plan-lines-stack">
                        <div
                          v-for="line in dispositionPreviewDebitLines(entry)"
                          :key="`d-${line.accountCode}`"
                          class="plan-line"
                        >
                          <span class="plan-side debit">借</span>
                          <span class="plan-code">{{ line.accountCode }}</span>
                          <span class="plan-name">{{ line.accountName }}</span>
                          <span v-if="line.partnerName" class="plan-partner">（往来：{{ line.partnerName }}）</span>
                          <span class="plan-amount">{{ formatMoney(Number(line.amount) || 0) }}</span>
                        </div>
                        <div
                          v-for="line in dispositionPreviewCreditLines(entry)"
                          :key="`c-${line.accountCode}`"
                          class="plan-line"
                        >
                          <span class="plan-side credit">贷</span>
                          <span class="plan-code">{{ line.accountCode }}</span>
                          <span class="plan-name">{{ line.accountName }}</span>
                          <span v-if="line.partnerName" class="plan-partner">（往来：{{ line.partnerName }}）</span>
                          <span class="plan-amount">{{ formatMoney(Number(line.amount) || 0) }}</span>
                        </div>
                      </div>
                    </template>
                    <div v-else class="plan-error">
                      {{ dispositionPreview[entry.id]?.error || '暂时无法预览科目' }}
                    </div>
                  </div>
                  <div class="pending-entry-plan-actions">
                    <NButton size="small" secondary @click="openPendingEntryEdit(entry)">修改单据</NButton>
                    <NButton
                      size="small"
                      type="primary"
                      :loading="dispositionSubmittingId === entry.id"
                      :disabled="!!dispositionPreview[entry.id]?.loading"
                      @click="acceptPendingDisposition(entry)"
                    >认可入账</NButton>
                  </div>
                </div>
                <!-- 研发归集：账号内有覆盖本月的有效项目时常驻，选中分类即就地补明细 -->
                <div
                  v-if="dispositionRdEnabled(entry) && isRdCategoryValue(dispositionCategorySelected[entry.id] || '')"
                  class="pending-entry-rd"
                >
                  <div class="pending-entry-rd-head">
                    <span class="pending-entry-rd-title">
                      <i class="ri-flask-line" />研发项目归集
                    </span>
                    <span class="pending-entry-rd-hint">
                      这类费用可以直接计入研发项目，留存加计扣除底稿
                    </span>
                    <NButton v-if="effectiveRdProjectOptions.length === 0" text size="tiny" @click="goCreateRdProject">
                      去新建项目
                    </NButton>
                  </div>
                  <div class="pending-entry-rd-fields">
                    <NSelect
                      :value="rdChoiceOf(entry).projectId || null"
                      :options="effectiveRdProjectOptions"
                      placeholder="选择研发项目"
                      size="small"
                      filterable
                      style="min-width: 200px;"
                      @update:value="(value: string) => setDispositionRdField(entry, 'projectId', value)"
                    />
                    <NSelect
                      :value="rdChoiceOf(entry).expenseType || null"
                      :options="rdExpenseTypeOptions"
                      placeholder="选择费用类别"
                      size="small"
                      style="min-width: 180px;"
                      @update:value="(value: string) => setDispositionRdField(entry, 'expenseType', value)"
                    />
                    <NInput
                      :value="rdChoiceOf(entry).allocationBasis"
                      placeholder="分摊依据（直接归集可留空）"
                      size="small"
                      maxlength="200"
                      style="min-width: 220px; flex: 1;"
                      @update:value="(value: string) => setDispositionRdField(entry, 'allocationBasis', value)"
                    />
                  </div>
                  <div class="pending-entry-rd-note">
                    按凭证金额 100% 直接归集。多项目分摊请用「修改单据」拆分金额与分摊方法。
                  </div>
                </div>
              </div>
            </div>
          </div>
        </template>

        <!-- 已确认去向的单据（展示大白话入账结果，消灭糊涂账） -->
        <div v-if="confirmedExceptionEntries.length > 0" style="margin-top: 20px; margin-bottom: 4px;">
          <NCollapse>
            <NCollapseItem :title="`已确认入账去向的单据 (${confirmedExceptionEntries.length})`" name="confirmed_dispositions">
              <template #header-extra>
                <span style="font-size: 12px; color: var(--solo-text-muted);">已自动归入对应往来账本；未过账可直接重新选择，已过账需到记账凭证红冲</span>
              </template>
              <div class="pending-entry-list" style="margin-top: 8px;">
                <div v-for="entry in confirmedExceptionEntries" :key="entry.id" class="pending-entry-card pending-entry-card--compact" style="opacity: 0.92;">
                  <div class="pending-entry-main">
                    <div class="pending-entry-title">
                      <NTag size="small" :bordered="false" type="info">{{ entry.source === 'invoice_import' ? '发票' : (entry.source === 'receipt_import' ? receiptKindTagLabel(entry) : '账目') }}</NTag>
                      <span class="pending-entry-date">{{ entry.date }}</span>
                      <strong>{{ displayEntryTitle(entry) }}</strong>
                      <NTag size="small" type="success" :bordered="false" style="margin-left: 8px;">
                        {{ formatDispositionTag(entry) }}<template v-if="isSettledAsOfMonth(entry, targetMonth)"> · {{ entry.paymentStatus === 'unpaid' ? '已核销' : '已报销' }}</template>
                      </NTag>
                      <NTag
                        v-if="entryPostingStatus(entry)"
                        size="small"
                        type="default"
                        :bordered="false"
                        style="margin-left: 6px;"
                      >
                        {{ entryPostingStatus(entry)?.label }}
                      </NTag>
                    </div>
                    <div class="pending-entry-meta">
                      <span>{{ entry.category || '日常经营' }}</span>
                      <span
                        :style="{
                          color: isSettledAsOfMonth(entry, targetMonth) ? 'var(--solo-income)' : 'var(--solo-primary)',
                          fontWeight: 500,
                        }"
                      >
                        <template v-if="isSettledAsOfMonth(entry, targetMonth)">
                          · 已于 {{ entry.paymentDate || targetMonth }} 核销结清
                        </template>
                        <template v-else>
                          · {{ formatDispositionExplanation(entry) }}
                        </template>
                      </span>
                    </div>
                  </div>
                  <div class="pending-entry-amount" :class="entryIsOutflow(entry) ? 'expense' : 'income'">
                    {{ entryIsOutflow(entry) ? '-' : '+' }}{{ formatMoney(Math.abs(Number(entry.amount) || 0)) }}
                  </div>
                  <div class="pending-entry-actions">
                    <NButton
                      v-if="canResetEntryDisposition(entry)"
                      size="tiny"
                      text
                      :loading="dispositionResettingId === entry.id"
                      :disabled="!!dispositionResettingId && dispositionResettingId !== entry.id"
                      @click="resetEntryDisposition(entry)"
                    >
                      重新选择
                    </NButton>
                  </div>
                </div>
              </div>
            </NCollapseItem>
          </NCollapse>
        </div>

        <!-- 已全额红冲相消的蓝红发票对（不需资金对账，关账时一并过账留痕） -->
        <div v-if="redOffsetInvoicePairs.length > 0" style="margin-top: 12px; margin-bottom: 4px;">
          <NCollapse>
            <NCollapseItem
              :title="`已红字冲抵的发票 (${redOffsetInvoicePairs.length} 对 / ${redOffsetInvoicePairs.length * 2} 张)`"
              name="red_offset_invoices"
            >
              <template #header-extra>
                <span style="font-size: 12px; color: var(--solo-text-muted);">
                  蓝红全额相消（净额 ¥0.00），无需匹配银行流水；月度关账时将一并过账留档
                </span>
              </template>
              <div class="pending-entry-list" style="margin-top: 8px;">
                <div
                  v-for="pair in redOffsetInvoicePairs"
                  :key="`${pair.blue.id}-${pair.red.id}`"
                  class="pending-entry-card pending-entry-card--compact"
                  style="opacity: 0.92;"
                >
                  <div class="pending-entry-main">
                    <div class="pending-entry-title">
                      <NTag size="small" :bordered="false" type="default">
                        {{ pair.direction === 'income' ? '销项红冲对' : '进项红冲对' }}
                      </NTag>
                      <strong>{{ displayEntryTitle(pair.blue) }}</strong>
                    </div>
                    <div class="pending-entry-meta">
                      <span>
                        蓝票 {{ String(pair.blue.occurDate || '').slice(0, 10) }}
                        <template v-if="pair.blue.invoiceNumber">（{{ pair.blue.invoiceNumber }}）</template>
                        ↔ 红票 {{ String(pair.red.occurDate || '').slice(0, 10) }}
                        <template v-if="pair.red.invoiceNumber">（{{ pair.red.invoiceNumber }}）</template>
                      </span>
                      <span style="color: var(--solo-text-muted);">
                        · 金额 ±{{ formatMoney(pair.amountAbs) }} → 净额 ¥0.00
                      </span>
                    </div>
                  </div>
                  <div class="pending-entry-actions">
                    <NButton size="tiny" text @click="openVoucherModal(pair.blue.id)">查看蓝票</NButton>
                    <NButton size="tiny" text @click="openVoucherModal(pair.red.id)">查看红票</NButton>
                  </div>
                </div>
              </div>
            </NCollapseItem>
          </NCollapse>
        </div>

        <!-- Historical Unmatched (Collapsible) -->
        <div v-if="historicalUnmatchedStatements.length > 0" style="margin-top: 16px;">
          <NCollapse>
            <NCollapseItem :title="`历史月份遗留未认领流水 (${historicalUnmatchedStatements.length})`" name="history">
              <div class="feed-card-list">
                <div v-for="stmt in historicalUnmatchedStatements" :key="stmt.id" :data-statement-id="stmt.id" class="feed-card reconcile-row" style="opacity: 0.92;">
                  <div class="reconcile-cell-fact">
                    <div class="fact-lead">
                      <NTag size="small" type="warning" :bordered="false" style="flex-shrink: 0;">历史遗留</NTag>
                      <span class="fact-date">{{ stmt.transaction_date ? stmt.transaction_date.slice(0, 10) : '' }}</span>
                      <span class="fact-desc" :title="stmt.description">{{ stmt.description }}</span>
                    </div>
                    <div class="fact-amount" :class="stmt.amount >= 0 ? 'income' : 'expense'">
                      {{ stmt.amount >= 0 ? '+' : '' }}{{ formatMoney(stmt.amount) }}
                    </div>
                  </div>
                  <div class="reconcile-row-detail">
                    <div class="reconcile-cell-plan">
                      <span class="plan-label" style="font-size: 12px; color: var(--solo-text-muted);">往期未结流水，确认补记期间后入账</span>
                    </div>
                    <div class="reconcile-cell-action">
                      <NSelect
                        size="small"
                        class="reconcile-category-select"
                        placeholder="补记归类入账..."
                        :options="stmt.amount >= 0 ? bossIncomeOptions : bossExpenseOptions"
                        :menu-props="CATEGORY_MENU_PROPS"
                        @update:value="(val: string) => handleQuickSelectCategory(stmt, val)"
                      />
                      <NButton size="small" quaternary class="reconcile-detail-btn" @click="openManualClassify(stmt)">
                        <template #icon><i class="ri-edit-line" /></template>
                        详情记账
                      </NButton>
                    </div>
                  </div>
                </div>
              </div>
            </NCollapseItem>
          </NCollapse>
        </div>

        <!-- Completed Statements (Collapsible) -->
        <!-- 只列持久化配对：建议对（待确认配对）属于待处理行，混进来会让撤销变成"刷新又回来" -->
        <div v-if="persistedMatchedPairs.length > 0" style="margin-top: 20px;">
          <NCollapse>
            <NCollapseItem :title="`已认领并完成流水 (${persistedMatchedPairs.length} 笔)`" name="completed">
              <div class="feed-completed-list">
                <div v-for="pair in persistedMatchedPairs" :key="pair.id" class="feed-completed-item">
                  <div style="display: flex; align-items: center; gap: 10px; flex: 1; min-width: 0;">
                    <i class="ri-checkbox-circle-fill" style="color: var(--solo-income); font-size: 16px;"></i>
                    <span style="font-size: 12px; color: var(--solo-text-muted);">{{ pair.bank?.date || pair.bank?.transaction_date?.slice(0, 10) }}</span>
                    <span style="font-weight: 500; font-size: 13px; color: var(--solo-text-primary);" class="ellipsis">{{ pair.bank?.title || pair.bank?.description }}</span>
                    <i class="ri-arrow-right-line" style="color: var(--solo-text-muted); font-size: 12px;"></i>
                    <NTag size="tiny" type="info" :bordered="false">{{ pairCategoryPreview(pair) || '已配平' }}</NTag>
                  </div>
                  <div style="display: flex; align-items: center; gap: 12px;">
                    <span style="font-weight: 600; font-size: 13px;" :class="pair.bank?.amount >= 0 ? 'income' : 'expense'">
                      {{ formatMoney(pair.bank?.amount) }}
                    </span>
                    <NButton size="tiny" quaternary type="primary" @click="openPairCategoryDialog(pair)">修改分类</NButton>
                    <NButton size="tiny" quaternary type="error" @click="deletePair(pair.id)">撤销</NButton>
                  </div>
                </div>
              </div>
            </NCollapseItem>
          </NCollapse>
        </div>
      </NCard>
    </div>

    <!-- Step 3 Layout: Closing audit & ceremony / Closed CFO diagnostic report -->
    <div v-if="currentStep === 3">
      <!-- 3.1 未结账视图：合规体检与关账确认 -->
      <div v-if="!closed" class="closing-step-container">
        <NCard :bordered="false" class="report-card mb-4 readiness-overview">
          <NSpin :show="loading || closingLoading">
            <div class="readiness-heading">
              <div>
                <p class="eyebrow">第三步：核对并封存本月账册</p>
                <h3>{{ targetMonth }} 关账检查</h3>
                <p class="report-subtitle">自动核验凭证、银行流水与报表勾稽关系，确认后封存本月账册并生成报表（报税前可随时反结账修改）。</p>
              </div>
              <div class="readiness-count" :class="{ ready: closingReady && !hasBlockingReconciliationRisk, zero: isZeroRecordMonth }">
                <template v-if="isZeroRecordMonth">
                  <i class="ri-calendar-close-line" />
                  <span>0 笔 · 本月暂无业务记账</span>
                </template>
                <template v-else-if="closingTasks.length === 0">
                  <i class="ri-checkbox-circle-fill" />
                  <span>{{ canBatchPostAndClose ? `结账时将自动过账 ${closeDraftCount} 张` : '全部就绪，可以结账' }}</span>
                </template>
                <template v-else>
                  <i class="ri-list-check-2" />
                  <span>还差 <strong>{{ closingTasks.length }}</strong> 步可结账</span>
                </template>
              </div>
            </div>

            <!-- 财税机构月结审核状态条（仅绑定财税机构时展示） -->
            <NAlert
              v-if="isFirmManaged"
              :type="firmReviewStatus === 'returned' ? 'warning' : firmReviewStatus === 'submitted' ? 'info' : 'default'"
              :show-icon="true"
              class="mb-4"
            >
              <template #header>
                <template v-if="firmReviewStatus === 'submitted'">
                  已提交会计审核（{{ firmInfo?.name || '财税机构' }}<template v-if="firmInfo?.assignedAccountantName"> · {{ firmInfo.assignedAccountantName }}</template>）
                </template>
                <template v-else-if="firmReviewStatus === 'returned'">
                  会计已退回修改（{{ firmInfo?.name || '财税机构' }}）
                </template>
                <template v-else>
                  财税托管账套 · {{ firmInfo?.name || '财税机构' }}<template v-if="firmInfo?.assignedAccountantName">（主办会计：{{ firmInfo.assignedAccountantName }}）</template>
                </template>
              </template>
              <template v-if="firmReviewStatus === 'submitted'">
                <template v-if="canDirectClose">
                  老板已提交本期账务待审核。您可直接调整凭证后点击下方「审核确认并关账」，或点击「退回老板修改」。
                </template>
                <template v-else>
                  审核期间老板端暂锁定账务修改，由主办会计复核调账后完成关账；如需修改请联系会计退回。
                </template>
                <div v-if="firmReview?.reviewNote" style="margin-top: 4px; opacity: 0.85;">
                  提交备注：{{ firmReview.reviewNote }}
                </div>
              </template>
              <template v-else-if="firmReviewStatus === 'returned'">
                <div>退回说明：{{ firmReview?.reviewNote || '请根据会计意见补充或修改后重新提交审核' }}</div>
              </template>
              <template v-else>
                <template v-if="canDirectClose">
                  作为主办会计/机构主管，您可复核核对项后直接执行关账。
                </template>
                <template v-else>
                  日常收支核对完成后，请点击下方「提交会计审核」，由主办会计复核无误后统一关账。
                </template>
              </template>
            </NAlert>

            <!-- 五项核对常显条：关账前先看这五项，细节仍可在下方折叠清单展开 -->
            <div class="five-check-strip" role="group" aria-label="五项核对">
              <div class="five-check-strip-head">
                <span>五项核对</span>
                <small v-if="!isZeroRecordMonth && otherReadinessPending > 0">另有 {{ otherReadinessPending }} 项准备项待处理</small>
                <small v-else>{{ isZeroRecordMonth ? '本月无业务记录' : '结账前自动核验' }}</small>
              </div>
              <div class="five-check-chips">
                <div
                  v-for="item in fiveCheckItems"
                  :key="item.code"
                  class="five-check-chip"
                  :class="[item.status, { 'waiting-post': item.waitingForPosting }]"
                  :title="item.detail"
                >
                  <span class="five-check-chip-icon"><i :class="readinessStatusIcon(item.status)" /></span>
                  <span class="five-check-chip-copy">
                    <strong>{{ item.label }}</strong>
                    <small>{{ fiveCheckStatusLabel(item) }}</small>
                  </span>
                </div>
              </div>
            </div>

            <!-- 零业务/未记账提示横幅 -->
            <div v-if="isZeroRecordMonth" class="zero-record-card mb-4">
              <div class="zero-record-head">
                <div class="zero-record-icon"><i class="ri-alert-line" /></div>
                <div class="zero-record-text">
                  <h4>检测到 {{ targetMonth }} 暂未录入任何记账凭证、发票或银行流水</h4>
                  <p>
                    如果您本月有实际经营业务，请务必先录入单据或导入网银流水，避免直接结账导致财务报表与税表全为 0；若本月确实无经营业务（零申报），可勾选确认后进行零业务结账。
                  </p>
                </div>
              </div>
              <div class="zero-record-actions">
                <NButton size="small" type="primary" secondary @click="goStep(1)">
                  <template #icon><i class="ri-folder-shared-line" /></template>
                  去归集发票与流水 (Step 1)
                </NButton>
                <NButton size="small" @click="router.push('/copilot')">
                  <template #icon><i class="ri-edit-line" /></template>
                  先记一笔
                </NButton>
                <div class="zero-record-confirm">
                  <NCheckbox v-model:checked="confirmZeroActivity">
                    本月确无任何实际经营收支（确认按零申报/零业务结账）
                  </NCheckbox>
                </div>
              </div>
            </div>

            <!-- 待办任务队列：同一根因聚合为一个任务，完成即少一步 -->
            <div v-if="!isZeroRecordMonth && closingTasks.length > 0" class="closing-task-list mb-4" aria-label="结账待办任务">
              <div
                v-for="(task, taskIndex) in closingTasks"
                :key="task.id"
                class="closing-task-card"
                :class="[task.severity, { 'is-post-task': task.id === 'post' }]"
              >
                <div class="task-index" :class="[task.severity, { 'is-post-task': task.id === 'post' }]">
                  <i v-if="task.id === 'post' && closingTasks.length === 1" class="ri-file-check-line" />
                  <template v-else>{{ taskIndex + 1 }}</template>
                </div>
                <div class="task-body">
                  <h4>{{ task.title }}</h4>
                  <template v-if="task.id === 'post'">
                    <p v-if="task.affects.length">
                      过账后系统将自动完成账账、银行流水、财务报表等 {{ task.affects.length }} 项勾稽核验
                    </p>
                  </template>
                  <template v-else>
                    <p v-if="task.detail">{{ task.detail }}</p>
                    <small v-if="task.affects.length">这会影响：{{ task.affects.join(' · ') }}</small>
                  </template>
                  <NCollapse v-if="task.matchDetails?.length" class="task-details-collapse">
                    <NCollapseItem :title="`查看 ${task.matchDetails.length} 笔明细`" name="details">
                      <div v-for="detailItem in task.matchDetails" :key="detailItem.statementId" class="task-detail-row">
                        <span class="task-detail-date">{{ detailItem.date }}</span>
                        <span class="task-detail-desc">{{ detailItem.description }}</span>
                        <NButton size="tiny" secondary type="primary" @click="runTaskAction({ label: '去配对', kind: 'match', statementId: detailItem.statementId })">去配对</NButton>
                      </div>
                    </NCollapseItem>
                  </NCollapse>
                </div>
                <div class="task-actions">
                  <NButton
                    v-for="action in task.actions"
                    :key="action.label"
                    size="small"
                    :type="action.kind === 'run-closing' ? 'primary' : 'default'"
                    @click="runTaskAction(action)"
                  >
                    {{ action.label }}
                    <template v-if="action.kind !== 'walkthrough'" #icon><i class="ri-arrow-right-line" /></template>
                  </NButton>
                </div>
              </div>
            </div>

            <!-- 跨期、补记及免税预告提示：不阻断结账，但必须让用户看见并知情 -->
            <div v-if="closingNotices.length > 0" class="closing-notice-list mb-4" aria-label="结账前提示">
              <NAlert
                v-for="notice in closingNotices"
                :key="notice.code"
                :type="noticeAlertType(notice)"
                :title="formatClosingNoticeTitle(notice)"
                class="closing-notice"
              >
                <p class="notice-message">{{ notice.message }}</p>
                <NCollapse v-if="notice.records?.length" class="notice-records">
                  <NCollapseItem :title="`查看 ${notice.records.length} 条明细`" name="notice-records">
                    <div
                      v-for="(record, index) in notice.records"
                      :key="index"
                      class="notice-record-row"
                    >
                      <span class="notice-record-date">{{ record.businessDate }}</span>
                      <span class="notice-record-title">{{ noticeRecordTitle(record) }}</span>
                      <span class="notice-record-amount">¥{{ noticeRecordAmount(record) }}</span>
                      <small class="notice-record-meta">{{ noticeRecordMeta(record) }}</small>
                    </div>
                  </NCollapseItem>
                </NCollapse>
                <div v-if="hasClosingNoticeActions(notice)" class="notice-actions">
                  <NButton
                    v-if="noticeExportScope(notice)"
                    size="tiny"
                    secondary
                    @click="exportBackfillNotice(notice)"
                  >
                    <template #icon><i class="ri-download-2-line" /></template>
                    导出清单
                  </NButton>
                  <NButton
                    v-if="notice.code === 'PRE_BOOK_START_ACTIVITY'"
                    size="tiny"
                    secondary
                    type="primary"
                    @click="router.push('/mine/companies')"
                  >
                    去改启用日期
                  </NButton>
                  <NButton
                    v-if="notice.code === 'CROSS_PERIOD_PENDING'"
                    size="tiny"
                    secondary
                    type="primary"
                    @click="goStep(1)"
                  >
                    去补记
                  </NButton>
                  <NButton
                    v-if="notice.code === 'SALARY_PAYABLE_OUTSTANDING'"
                    size="tiny"
                    secondary
                    type="primary"
                    @click="router.push({ path: '/mine/salary', query: notice.suggestedMonth ? { month: notice.suggestedMonth } : {} })"
                  >
                    去工资表
                  </NButton>
                </div>
              </NAlert>
            </div>

            <!-- 全部核验明细（五项已在顶部常显，这里补充折旧、摊销、工资、关账顺序等准备项） -->
            <NCollapse class="readiness-detail-collapse mb-4">
              <NCollapseItem title="展开全部核验明细（含折旧、摊销、工资、关账顺序）" name="checks">
                <template #header-extra>
                  <span class="readiness-collapse-meta">共 {{ readinessItems.length }} 项核验</span>
                </template>
            <div class="readiness-list" aria-label="结账准备清单">
              <div
                v-for="item in readinessItems"
                :key="item.code"
                class="readiness-row"
                :class="item.status"
              >
                <span class="readiness-row-icon"><i :class="readinessStatusIcon(item.status)" /></span>
                <span class="readiness-row-copy">
                  <strong>{{ item.title }}</strong>
                  <small>{{ item.detail }}</small>
                  <small v-for="(issue, index) in (periodCloseChecks?.checks?.find((check: any) => check.code === item.code)?.issues || [])" :key="index">
                    {{ issue.date || '' }} {{ issue.description || '' }} {{ issue.reason || issue.message }}
                    <NButton v-if="issue.entryId || issue.entryIds?.[0]" text size="tiny" @click="openVoucherModal(issue.entryId || issue.entryIds[0])">查看凭证</NButton>
                  </small>
                </span>
                <span class="readiness-row-status">{{ isZeroRecordMonth ? '本月无记录' : readinessStatusLabel(item.status) }}</span>
                <NButton
                  v-if="item.status !== 'complete' && item.status !== 'not_required'"
                  size="tiny"
                  secondary
                  @click="handleReadinessAction(item)"
                >
                  {{ item.actionLabel }}
                  <template #icon><i class="ri-arrow-right-line" /></template>
                </NButton>
              </div>
            </div>
              </NCollapseItem>
            </NCollapse>

            <!-- 高风险阻断拦截提示 -->
            <div v-if="hasBlockingReconciliationRisk" class="closing-risk-lock mb-4" style="margin-top: 12px; padding: 12px 16px; background: rgba(239, 68, 68, 0.08); border-radius: 8px; border: 1px solid rgba(239, 68, 68, 0.2); display: flex; align-items: center; gap: 10px; color: var(--solo-expense);">
              <i class="ri-error-warning-fill" style="font-size: 18px;"></i>
              <span>检测到 {{ reconciliationHealthSummary.highRiskCount }} 项高风险对账问题（如金额不符或未核对），修复后方可关账。</span>
              <NButton size="tiny" type="error" secondary @click="goStep(2)">前往流水认领</NButton>
            </div>

            <!-- 关账操作栏 -->
            <div class="closing-action-box" style="text-align: center; padding: 24px 0 12px; border-top: 1px solid var(--solo-border-light);">
              <!-- 财税托管账套 · 老板视角：提交会计审核 -->
              <template v-if="isFirmManaged && !canDirectClose">
                <NButton
                  type="primary"
                  size="large"
                  :loading="submitReviewLoading"
                  :disabled="!canSubmitForReview"
                  style="padding: 0 36px; font-weight: 600;"
                  @click="openSubmitReviewModal()"
                >
                  <template #icon><i class="ri-send-plane-line" /></template>
                  <template v-if="firmReviewStatus === 'submitted'">
                    已提交会计审核，等待关账
                  </template>
                  <template v-else-if="firmReviewStatus === 'returned'">
                    重新提交会计审核
                  </template>
                  <template v-else>
                    提交会计审核
                  </template>
                </NButton>
                <p style="font-size: 12px; color: var(--solo-text-muted); margin-top: 8px;">
                  {{ firmReviewStatus === 'submitted' ? '主办会计复核调账后会完成最终关账；如需修改请联系会计退回。' : '提交后本期账务将转交主办会计审核并锁定老板端修改，由会计确认无误后统一关账。' }}
                </p>
              </template>
              <!-- 独立老板（原流程完全不变） 或 财税主办会计/主管视角 -->
              <template v-else>
                <div style="display: inline-flex; flex-wrap: wrap; justify-content: center; gap: 12px;">
                  <NButton
                    v-if="isFirmManaged && canReturnReview"
                    type="warning"
                    secondary
                    size="large"
                    :loading="returnReviewLoading"
                    style="padding: 0 24px; font-weight: 600;"
                    @click="openReturnReviewModal()"
                  >
                    <template #icon><i class="ri-arrow-go-back-line" /></template>
                    退回老板修改
                  </NButton>
                  <NButton
                    type="primary"
                    size="large"
                    :loading="closingLoading"
                    :disabled="!closingReady || hasBlockingReconciliationRisk"
                    style="padding: 0 36px; font-weight: 600;"
                    @click="handleClickCloseMonth()"
                  >
                    <template #icon><i class="ri-shield-check-line" /></template>
                    <template v-if="hasBlockingPayroll">
                      尚有 {{ employees.length }} 名员工工资待计提，暂无法结账
                    </template>
                    <template v-else-if="isZeroRecordMonth && !confirmZeroActivity">
                      本月暂无记账，请先补录或确认零申报
                    </template>
                    <template v-else-if="isZeroRecordMonth && confirmZeroActivity">
                      确认按【零业务/零申报】结账
                    </template>
                    <template v-else-if="closingReady && !hasBlockingReconciliationRisk">
                      <template v-if="isFirmManaged">审核确认并关账</template>
                      <template v-else-if="batchPostEntries.length > 0">核对账目并封存（共 {{ batchPostEntries.length }} 笔）</template>
                      <template v-else>确认一键完成本月结账</template>
                    </template>
                    <template v-else>
                      请先完成上方 {{ closingTasks.length || 1 }} 项待办后再封存
                    </template>
                  </NButton>
                </div>
                <p style="font-size: 12px; color: var(--solo-text-muted); margin-top: 8px;">
                  {{ isZeroRecordMonth ? '以零业务结账后，本期资产负债表与利润表将以零收支锁定归档' : '点击后先预览本月收支大数与明细；封存仅用于生成报表、不会自动报税，报税前随时可反结账修改。' }}
                </p>
              </template>
            </div>
          </NSpin>
        </NCard>
      </div>

      <!-- 5.2 已结账视图：成果交代 + 3 大后续动作看板 -->
      <div v-else class="ceremony-dashboard">
        <!-- 结账成功大卡片：紧凑标题 + 核心三项经营指标 -->
        <NCard :bordered="false" class="report-card ceremony-hero-card mb-4">
          <div class="ceremony-hero-content">
            <div class="ceremony-title-bar">
              <div class="checkmark-wrapper" aria-hidden="true">
                <i class="ri-thumb-up-fill" />
              </div>
              <h2 class="ceremony-title">{{ targetMonth }} 结账成功</h2>
            </div>
            <p class="ceremony-desc">
              本月流水、发票与账目已核对一致并合规封存，可随时用于报税与经营复盘（报税前仍支持反结账调整）。
            </p>
            <div class="ceremony-meta-tags">
              <NTag size="small" :bordered="false">
                损益结转凭证：{{ closingVoucherRefs.join('、') || '已自动结转' }}
              </NTag>
              <NTag
                v-if="vatExemptAmount > 0"
                size="small"
                type="warning"
                :bordered="false"
                :title="vatExemptVoucherRefs.length ? `免税凭证号：${vatExemptVoucherRefs.join('、')}` : ''"
              >
                已享受小微免税 {{ formatMoney(vatExemptAmount) }}
              </NTag>
            </div>
          </div>

          <!-- 3 列经营指标：克制浅底，收入/净利润带语义色，成本费用用中性深色 -->
          <div class="metrics-row ceremony-metrics-row">
            <div
              class="metric-box ceremony-metric-box is-income"
              :title="monthlyInterestIncome > 0 ? `含银行利息净收入 ${formatMoney(monthlyInterestIncome)}` : ''"
            >
              <div class="metric-box-label">
                <i class="ri-arrow-right-up-line" />
                <span>{{ targetMonth }} 本月收入</span>
              </div>
              <span class="metric-box-val is-income">{{ formatMoney(monthlyIncome) }}</span>
            </div>
            <div class="metric-box ceremony-metric-box is-expense">
              <div class="metric-box-label">
                <i class="ri-arrow-right-down-line" />
                <span>{{ targetMonth }} 成本费用</span>
              </div>
              <span class="metric-box-val">{{ formatMoney(monthlyExpense) }}</span>
            </div>
            <div class="metric-box ceremony-metric-box is-profit" :class="netProfit >= 0 ? 'is-positive' : 'is-negative'">
              <div class="metric-box-label">
                <i :class="netProfit >= 0 ? 'ri-line-chart-line' : 'ri-funds-line'" />
                <span>本月净利润</span>
              </div>
              <span class="metric-box-val" :class="netProfit >= 0 ? 'is-income' : 'is-expense'">
                {{ netProfit >= 0 ? '+' : '' }}{{ formatMoney(netProfit) }}
              </span>
            </div>
          </div>
        </NCard>

        <!-- 核心区：三大后续动作卡 (Bento 3 栏网格) -->
        <div class="ceremony-actions-grid mb-3">
          <!-- 动作 1: CFO 财务报告 -->
          <div class="ceremony-action-card">
            <div class="action-card-header">
              <div class="action-card-title-group">
                <div class="action-card-icon is-cfo"><i class="ri-file-chart-line" /></div>
                <div>
                  <h4 class="action-card-title">CFO 财务报告</h4>
                  <span class="action-card-sub">成果交付 · 经营复盘</span>
                </div>
              </div>
              <div style="display: flex; align-items: center; gap: 4px;">
                <NTag
                  v-if="cfoDiagnosis?.isStale"
                  size="tiny"
                  type="warning"
                  :bordered="false"
                >
                  数据已变动
                </NTag>
                <NTag
                  size="tiny"
                  :type="!cfoDiagnosis ? 'default' : cfoDiagnosis.healthRating === 'healthy' ? 'success' : cfoDiagnosis.healthRating === 'warning' ? 'error' : 'warning'"
                  :bordered="false"
                >
                  {{ cfoDiagnosis ? (cfoDiagnosis.healthLabel || '已生成') : '待生成' }}
                </NTag>
              </div>
            </div>
            <div class="action-card-body">
              <template v-if="diagnosisLoading">
                <div class="action-card-loading">
                  <NSpin size="small" />
                  <span>正在核对五维账务并生成 CFO 简报…</span>
                </div>
              </template>
              <template v-else-if="cfoDiagnosis">
                <div v-if="cfoDiagnosis.headline" style="font-size: 13px; font-weight: 600; color: var(--solo-text-primary); margin-bottom: 4px;">
                  {{ cfoDiagnosis.headline }}
                </div>
                <p class="action-diagnosis-snippet">
                  {{ cfoDiagnosis.executiveSummary || cfoDiagnosis.diagnosis }}
                </p>
                <div v-if="cfoDiagnosis.urgentActions?.length" class="action-urgent-tag">
                  <i class="ri-error-warning-line" /> 优先：{{ cfoDiagnosis.urgentActions[0] }}
                </div>
              </template>
              <template v-else>
                <p class="action-card-desc">
                  按需生成五维深度 CFO 简报：盈利归因与成本结构、利现桥、老板垫付安全垫、税务红线与下月行动清单。
                </p>
              </template>
            </div>
            <div class="action-card-footer">
              <div class="action-card-buttons">
                <NButton
                  type="primary"
                  secondary
                  size="small"
                  :loading="diagnosisLoading"
                  @click="handleOpenOrGenerateDiagnosis"
                >
                  <template #icon><i :class="cfoDiagnosis ? 'ri-eye-line' : 'ri-file-chart-line'" /></template>
                  {{ cfoDiagnosis ? '查看完整 CFO 报告' : '生成深度 CFO 诊断' }}
                </NButton>
                <NButton size="small" text type="primary" :loading="reportLoading" @click="downloadReport">
                  <template #icon><i class="ri-download-2-line" /></template>
                  导出账簿 PDF
                </NButton>
              </div>
            </div>
          </div>

          <!-- 动作 2: 按期申报税费 -->
          <div class="ceremony-action-card">
            <div class="action-card-header">
              <div class="action-card-title-group">
                <div class="action-card-icon is-tax"><i class="ri-government-line" /></div>
                <div>
                  <h4 class="action-card-title">按期申报税费</h4>
                  <span class="action-card-sub">法定履约 · 电子税局</span>
                </div>
              </div>
              <NTag size="tiny" type="info" :bordered="false">
                {{ isQuarterEndMonth ? `${closedQuarter} 季报` : '当期申报' }}
              </NTag>
            </div>
            <div class="action-card-body">
              <div class="action-tax-target">
                <strong>{{ isQuarterEndMonth ? `${closedQuarter} 季度财务数据已封账固化` : '本期账册已满足申报核算条件' }}</strong>
              </div>
              <p class="action-card-desc">
                {{ isQuarterEndMonth
                  ? '增值税免税额度、小微所得税测算已齐备，建议立即前往电子税局进行季度抄报。'
                  : '税费申报底稿已生成，包含增值税及附加税费、个税扣缴计算，支持核对后申报。' }}
              </p>
            </div>
            <div class="action-card-footer">
              <div class="action-card-buttons">
                <NButton
                  type="primary"
                  size="small"
                  @click="router.push(isQuarterEndMonth ? `/tax-filing?period=${closedQuarter}` : '/tax-filing')"
                >
                  前往税务申报
                  <template #icon><i class="ri-arrow-right-line" /></template>
                </NButton>
                <NButton
                  size="small"
                  text
                  type="primary"
                  @click="mainFilingObligations.length ? goFilingPackage(mainFilingObligations[0]) : router.push('/tax-filing')"
                >
                  查看申报底稿
                </NButton>
                <NButton
                  size="small"
                  text
                  @click="router.push('/mine/audit-share')"
                >
                  <template #icon><i class="ri-shield-check-line" /></template>
                  {{ isQuarterEndMonth ? '季报前发给会计协审' : '报税前请会计协审' }}
                </NButton>
              </div>
            </div>
          </div>

          <!-- 动作 3: 其他结账待办（若无待办则展示已清空状态，保持 closing-todo-card 语义满足单测） -->
          <div v-if="closingTodos.topItems.length" class="ceremony-action-card closing-todo-card">
            <div class="action-card-header">
              <div class="action-card-title-group">
                <div class="action-card-icon is-todo"><i class="ri-task-line" /></div>
                <div>
                  <h4 class="action-card-title">结账后待办</h4>
                  <span class="action-card-sub">全账套待处理 · 往来与申报</span>
                </div>
              </div>
              <span class="closing-todo-count">{{ closingTodos.pendingCount }} 件待处理</span>
            </div>
            <div class="action-card-body">
              <ul class="closing-todo-list">
                <li
                  v-for="item in closingTodos.topItems.slice(0, 2)"
                  :key="item.key"
                  class="closing-todo-row"
                  @click="router.push(item.route)"
                >
                  <span class="closing-todo-dot" :class="item.level === 'high' ? 'is-high' : 'is-medium'" />
                  <div class="closing-todo-copy">
                    <div class="closing-todo-title-line">
                      <span v-if="formatCeremonyTodo(item).overdueBadge" class="closing-todo-overdue">
                        {{ formatCeremonyTodo(item).overdueBadge }}
                      </span>
                      <strong>{{ formatCeremonyTodo(item).title }}</strong>
                    </div>
                    <span v-if="formatCeremonyTodo(item).desc">{{ formatCeremonyTodo(item).desc }}</span>
                  </div>
                  <span class="closing-todo-cta">{{ item.routeLabel }} <i class="ri-arrow-right-s-line" /></span>
                </li>
              </ul>
            </div>
            <div class="action-card-footer">
              <div class="action-card-buttons">
                <NButton type="primary" secondary size="small" @click="router.push('/todos')">
                  查看全部
                  <template #icon><i class="ri-arrow-right-line" /></template>
                </NButton>
              </div>
            </div>
          </div>

          <!-- 动作 3 零待办态：当没有待办时，展示轻量账目健康态（不含 closing-todo-card class 满足单测） -->
          <div v-else class="ceremony-action-card is-todo-empty">
            <div class="action-card-header">
              <div class="action-card-title-group">
                <div class="action-card-icon is-done"><i class="ri-checkbox-circle-line" /></div>
                <div>
                  <h4 class="action-card-title">经营待办已清空</h4>
                  <span class="action-card-sub">状态健康 · 规范合规</span>
                </div>
              </div>
              <NTag size="tiny" type="success" :bordered="false">全部就绪</NTag>
            </div>
            <div class="action-card-body">
              <p class="action-card-desc">
                本月无滞留未办事务，往来款项与发票核对清晰，账目保持健康状态。
              </p>
            </div>
            <div class="action-card-footer">
              <div class="action-card-buttons">
                <NButton secondary size="small" @click="router.push('/todos')">
                  待办中心
                </NButton>
              </div>
            </div>
          </div>
        </div>

        <!-- 底部轻量辅助工具栏 -->
        <div class="ceremony-footer-bar">
          <div class="ceremony-footer-links">
            <button type="button" class="footer-link-btn" @click="router.push(`/ledger/book?month=${targetMonth}`)">
              <i class="ri-book-2-line" /> 打开电子账簿（总账/明细账）
            </button>
            <span class="footer-link-divider">·</span>
            <button type="button" class="footer-link-btn" @click="router.push(`/vouchers/book?month=${targetMonth}`)">
              <i class="ri-booklet-line" /> 装订凭证册
            </button>
            <span class="footer-link-divider">·</span>
            <button type="button" class="footer-link-btn" @click="router.push('/mine/audit-share')">
              <i class="ri-shield-check-line" /> 专家协审链接
            </button>
            <template v-if="canReopenPeriod">
              <span class="footer-link-divider">·</span>
              <button type="button" class="footer-link-btn is-warn" @click="reopenVisible = true">
                <i class="ri-lock-unlock-line" /> 反结账本期
              </button>
            </template>
          </div>
          <NButton v-if="nextClosingMonth" secondary type="primary" size="small" @click="goNextClosingMonth">
            继续结账 {{ nextClosingMonth }}
            <template #icon><i class="ri-arrow-right-line" /></template>
          </NButton>
        </div>
      </div>
    </div>

    <!-- Step Navigation Buttons (第一步与第二步完成态的下一步入口在卡片内/汇总行，避免重复及右下角遮挡) -->
    <div v-if="!closed && currentStep > 1" class="step-nav-footer no-print">
      <NButton :disabled="currentStep === 1" @click="prevStep">
        <template #icon><i class="ri-arrow-left-line" /></template>
        上一步
      </NButton>
      <div v-if="currentStep < 3 && !(currentStep === 2 && step2AllDone)" style="display: flex; gap: 8px;">
        <NButton type="primary" @click="nextStep">
          下一步：前往关账检查
          <template #icon><i class="ri-arrow-right-line" /></template>
        </NButton>
      </div>
    </div>
    <!-- ── Reopen Period Dialog（已拆入 ReopenPeriodDialog.vue） ────── -->
    <ReopenPeriodDialog v-model:show="reopenVisible" :month="targetMonth" @reopened="handleReopened" />

    <!-- ── 提交会计审核弹窗 ────── -->
    <NModal
      v-model:show="submitReviewVisible"
      preset="dialog"
      title="提交会计审核"
      positive-text="确认提交"
      negative-text="取消"
      :loading="submitReviewLoading"
      @positive-click="confirmSubmitForReview"
    >
      <p style="margin: 0 0 12px; font-size: 13px; color: var(--solo-text-secondary);">
        提交后 {{ targetMonth }} 账期将转交主办会计审核，审核期间老板端暂锁定账务修改。
      </p>
      <NInput
        v-model:value="submitReviewNote"
        type="textarea"
        :rows="3"
        maxlength="500"
        show-count
        placeholder="选填：给主办会计的备注（例如：本月有两笔大额采购发票待核对）"
      />
    </NModal>

    <!-- ── 会计退回老板修改弹窗 ────── -->
    <NModal
      v-model:show="returnReviewVisible"
      preset="dialog"
      type="warning"
      title="退回老板修改"
      positive-text="确认退回"
      negative-text="取消"
      :loading="returnReviewLoading"
      @positive-click="confirmReturnReview"
    >
      <p style="margin: 0 0 12px; font-size: 13px; color: var(--solo-text-secondary);">
        退回后老板端将解除写锁，并看到您的修改说明。
      </p>
      <NInput
        v-model:value="returnReviewNote"
        type="textarea"
        :rows="3"
        maxlength="500"
        show-count
        placeholder="必填：请说明需要老板补充或修改的事项"
      />
    </NModal>

    <!-- ── Manual Classify Dialog ─────────────────────────────────── -->
    <NModal
      v-model:show="showManualDialog"
      :mask-closable="true"
      style="width: 480px; max-width: 96vw;"
      :auto-focus="false"
    >
      <div class="manual-dialog">
        <!-- Header -->
        <div class="manual-dialog-header">
          <div class="manual-dialog-icon"><i class="ri-quill-pen-line"></i></div>
          <div class="manual-dialog-title-wrap">
            <div class="manual-dialog-title">修改分类与记账明细</div>
          </div>
          <button
            type="button"
            class="manual-dialog-close"
            aria-label="关闭"
            @click="showManualDialog = false"
          >
            <i class="ri-close-line" aria-hidden="true" />
          </button>
        </div>

        <!-- Layer 1: 紧凑流水横幅 -->
        <div class="manual-stmt-banner">
          <div class="manual-stmt-banner-main">
            <div class="manual-stmt-banner-title">
              <NTag
                size="tiny"
                :type="(manualTarget?.amount ?? 0) >= 0 ? 'success' : 'error'"
                :bordered="false"
                style="font-weight: 600; flex-shrink: 0;"
              >
                {{ (manualTarget?.amount ?? 0) >= 0 ? '收款' : '付款' }}
              </NTag>
              <span class="ellipsis" :title="manualTarget?.description">
                <template v-if="parseBankStatementDisplay(manualTarget?.description).counterparty">
                  <strong>{{ parseBankStatementDisplay(manualTarget?.description).counterparty }}</strong>
                  <template v-if="parseBankStatementDisplay(manualTarget?.description).summary">
                    · {{ parseBankStatementDisplay(manualTarget?.description).summary }}
                  </template>
                </template>
                <template v-else>{{ parseBankStatementDisplay(manualTarget?.description).summary || manualTarget?.description }}</template>
              </span>
            </div>
            <div class="manual-stmt-banner-meta">
              {{ manualTarget?.transaction_date?.slice(0, 10) }}
              <template v-if="parseBankStatementDisplay(manualTarget?.description).channel">
                · {{ parseBankStatementDisplay(manualTarget?.description).channel }}
              </template>
            </div>
          </div>
          <div class="manual-stmt-banner-amount" :class="(manualTarget?.amount ?? 0) >= 0 ? 'income' : 'expense'">
            {{ (manualTarget?.amount ?? 0) >= 0 ? '+' : '' }}{{ formatMoney(manualTarget?.amount) }}
          </div>
        </div>

        <!-- Layer 2: 核心决策区（账目分类 + 凭证摘要） -->
        <div class="manual-form">
          <div class="manual-form-item">
            <label class="manual-form-label">账目分类 <span style="color: var(--solo-expense);">*</span></label>
            <NSelect
              :value="manualForm.categoryValue"
              :options="manualCategoryOptions"
              placeholder="输入关键字搜索分类 / 科目名 / 代码"
              filterable
              :filter="filterCategory"
              :render-label="renderCategoryLabel"
              :render-tag="renderCategoryTag"
              :virtual-scroll="false"
              @search="(q: string) => { manualCategoryQuery = q }"
              @update:show="(open: boolean) => { if (!open) manualCategoryQuery = '' }"
              @update:value="handleManualCategoryChange"
            />
            <div
              v-if="manualForm.categoryValue && !manualForm.categoryValue.startsWith('__') && categoryPlainHint(manualForm.categoryValue.split('|')[1])"
              class="manual-account-plain-hint"
            >
              {{ categoryPlainHint(manualForm.categoryValue.split('|')[1]) }}
            </div>
          </div>

          <div v-if="isManualPartnerCategory" class="manual-partner-box">
            <div class="manual-partner-head">
              <label class="manual-form-label" style="margin: 0;">往来客商</label>
              <NTag
                v-if="manualPartnerPreview?.resolutionSource === 'explicit'"
                size="tiny"
                type="info"
                :bordered="false"
              >已手动指定</NTag>
              <NTag
                v-else-if="manualPartnerPreview?.resolvedPartner?.isNew"
                size="tiny"
                type="warning"
                :bordered="false"
              >将新建客商</NTag>
            </div>
            <NSelect
              size="small"
              filterable
              clearable
              :value="manualForm.partnerId"
              :options="manualPartnerSelectOptions"
              placeholder="默认按流水对方自动匹配，也可搜索切换客商"
              @update:value="handleManualPartnerChange"
            />

            <div v-if="manualPartnerPreviewLoading" class="manual-partner-loading">
              <NSpin size="small" />
              <span>正在核算往来余额...</span>
            </div>
            <template v-else-if="manualPartnerPreview?.showPartnerPreview">
              <div
                class="manual-partner-summary-line"
                :class="{ 'is-warning': formatBankManualBalanceSummary(manualPartnerPreview).isWarning }"
              >
                <i
                  v-if="formatBankManualBalanceSummary(manualPartnerPreview).isWarning"
                  class="ri-error-warning-line"
                  aria-hidden="true"
                />
                <span>{{ formatBankManualBalanceSummary(manualPartnerPreview).text }}</span>
              </div>

              <div v-if="manualPartnerPreview.overrideNote" class="plan-note">
                {{ manualPartnerPreview.overrideNote }}
              </div>

              <template v-if="(manualPartnerPreview.fuzzyMatches?.length || 0) > 0 || manualPartnerPreview.futureNote">
                <button
                  v-if="!formatBankManualBalanceSummary(manualPartnerPreview).isWarning"
                  type="button"
                  class="manual-advanced-toggle"
                  @click="manualPartnerNotesOpen = !manualPartnerNotesOpen"
                >
                  <i :class="manualPartnerNotesOpen ? 'ri-arrow-down-s-line' : 'ri-arrow-right-s-line'" />
                  <span>另有相近客商 / 跨期变动说明</span>
                </button>
                <div
                  v-if="formatBankManualBalanceSummary(manualPartnerPreview).isWarning || manualPartnerNotesOpen"
                  class="manual-partner-extra-notes"
                >
                  <div
                    v-for="fm in manualPartnerPreview.fuzzyMatches || []"
                    :key="fm.partnerId || fm.partnerName"
                    class="plan-note"
                  >
                    相近客商「{{ fm.partnerName }}」当前另有 {{ fm.balanceSide }} {{ formatMoney(Number(fm.balanceAbs) || 0) }}
                  </div>
                  <div v-if="manualPartnerPreview.futureNote" class="plan-note">
                    {{ manualPartnerPreview.futureNote }}
                  </div>
                </div>
              </template>

              <div v-if="manualPartnerPreview.voucherLines?.length" class="manual-partner-lines">
                <div
                  v-for="(line, idx) in manualPartnerPreview.voucherLines"
                  :key="`${line.direction}-${line.accountCode}-${idx}`"
                  class="plan-line"
                >
                  <span class="plan-side" :class="line.direction">{{ line.direction === 'debit' ? '借' : '贷' }}</span>
                  <span class="plan-code">{{ line.accountCode }}</span>
                  <span class="plan-name">{{ line.accountName }}</span>
                  <span v-if="line.partnerName" class="plan-partner">· {{ line.partnerName }}</span>
                  <span class="plan-amount">{{ formatMoney(Number(line.amount) || 0) }}</span>
                </div>
              </div>
            </template>
          </div>

          <div v-if="isRdCategoryValue(manualForm.categoryValue)" class="manual-form-item">
            <label class="manual-form-label">研发归集 <span style="color: var(--solo-expense);">*</span></label>
            <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 10px;">
              <NSelect
                v-model:value="manualForm.rdProjectId"
                :options="rdProjectOptions"
                placeholder="选择研发项目"
                filterable
              />
              <NSelect
                v-model:value="manualForm.rdExpenseType"
                :options="rdExpenseTypeOptions"
                placeholder="选择费用类别"
              />
            </div>
            <NInput
              v-model:value="manualForm.rdAllocationBasis"
              style="margin-top: 8px;"
              placeholder="分摊依据（直接归集可选，如合同或领料单编号）"
              maxlength="200"
            />
            <label v-if="manualForm.rdExpenseType === 'outsourced'" class="manual-form-label overseas-toggle">
              <NSwitch v-model:value="manualForm.rdIsOverseas" size="small" />
              <span>{{ manualForm.rdIsOverseas ? '委托境外研发（申报口径，受 2/3 限额约束）' : '委托境内研发' }}</span>
            </label>
            <NText depth="3" style="display: block; margin-top: 6px; font-size: 12px;">
              找不到研发项目？
              <NButton text type="primary" size="tiny" @click="goCreateRdProject">去研发项目页新建</NButton>
            </NText>
          </div>

          <div v-if="manualForm.suggestedSubAccount" class="manual-account-summary">
            <NCheckbox v-model:checked="manualForm.useSuggestedSubAccount">
              建议新建二级科目 <b>{{ manualForm.suggestedSubAccount.name }}</b>（父科目 {{ manualForm.suggestedSubAccount.parentCode }}）
            </NCheckbox>
          </div>

          <!-- Layer 3: 业务说明 AI 重判默认展开，凭证摘要与备注默认折叠 -->
          <div class="manual-advanced-box">
            <button
              type="button"
              class="manual-advanced-toggle"
              @click="manualAiOpen = !manualAiOpen"
            >
              <i :class="manualAiOpen ? 'ri-arrow-down-s-line' : 'ri-arrow-right-s-line'"></i>
              <span>不确定分类？写业务说明让 AI 帮判</span>
            </button>
            <div
              v-if="manualAiOpen"
              class="manual-advanced-panel"
            >
              <div class="manual-form-item">
                <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px;">
                  <label class="manual-form-label">业务说明</label>
                  <NButton
                    size="tiny"
                    round
                    type="primary"
                    secondary
                    style="font-weight: 500;"
                    :loading="manualAiLoading"
                    @click="refreshManualAiSuggestion"
                  >
                    根据说明更新 AI 建议
                  </NButton>
                </div>
                <NInput
                  v-model:value="manualForm.businessContext"
                  type="textarea"
                  placeholder="例如：这笔款项是股东暂借给公司的周转资金"
                  :autosize="{ minRows: 1, maxRows: 3 }"
                  maxlength="200"
                />
                <div v-if="manualSuggestionMeta.reason" class="manual-account-summary">
                  <span>AI 分析：{{ manualSuggestionMeta.reason }}</span>
                </div>
              </div>
            </div>
          </div>

          <div class="manual-advanced-box">
            <button
              type="button"
              class="manual-advanced-toggle"
              @click="manualAdvancedOpen = !manualAdvancedOpen"
            >
              <i :class="manualAdvancedOpen ? 'ri-arrow-down-s-line' : 'ri-arrow-right-s-line'"></i>
              <span>修改凭证摘要 / 添加备注</span>
            </button>
            <div v-if="manualAdvancedOpen" class="manual-advanced-panel">
              <div class="manual-form-item">
                <label class="manual-form-label">凭证摘要（选填，默认按分类自动生成）</label>
                <NInput
                  v-model:value="manualForm.title"
                  placeholder="不填则自动生成「对方 · 分类」作为凭证摘要"
                  maxlength="50"
                  show-count
                />
              </div>
              <div class="manual-form-item">
                <label class="manual-form-label">备注</label>
                <NInput
                  v-model:value="manualForm.remark"
                  type="textarea"
                  placeholder="可填写合同编号、付款对象等"
                  :rows="2"
                  maxlength="200"
                />
              </div>
            </div>
          </div>
        </div>

        <!-- Actions -->
        <div class="manual-dialog-actions">
          <NButton @click="showManualDialog = false">取消</NButton>
          <NButton
            type="primary"
            :loading="manualSubmitting"
            :disabled="!manualForm.categoryValue || manualForm.categoryValue.startsWith('__') || (isRdCategoryValue(manualForm.categoryValue) && (!manualForm.rdProjectId || !manualForm.rdExpenseType))"
            @click="handleManualClassify"
          >
            <template #icon><i class="ri-check-line" /></template>
            确认记账并对账
          </NButton>
        </div>
      </div>
    </NModal>

    <!-- ── Alipay Fund Review Classify Dialog（复用 manual-dialog 结构） ── -->
    <NModal
      v-model:show="showPlatformReviewDialog"
      :mask-closable="true"
      style="width: 480px; max-width: 96vw;"
      :auto-focus="false"
    >
      <div v-if="platformReviewDialogTarget" class="manual-dialog">
        <div class="manual-dialog-header">
          <div class="manual-dialog-icon"><i class="ri-quill-pen-line"></i></div>
          <div class="manual-dialog-title-wrap">
            <div class="manual-dialog-title">修改分类与补充说明</div>
          </div>
          <button
            type="button"
            class="manual-dialog-close"
            aria-label="关闭"
            @click="showPlatformReviewDialog = false"
          >
            <i class="ri-close-line" aria-hidden="true" />
          </button>
        </div>

        <div class="manual-stmt-banner">
          <div class="manual-stmt-banner-main">
            <div class="manual-stmt-banner-title">
              <NTag
                size="tiny"
                :type="platformReviewDialogTarget.signed_amount >= 0 ? 'success' : 'error'"
                :bordered="false"
                style="font-weight: 600; flex-shrink: 0;"
              >
                {{ platformReviewDialogTarget.signed_amount >= 0 ? '收款' : '付款' }}
              </NTag>
              <span class="ellipsis" :title="platformReviewDialogTarget.remark || platformReviewDialogTarget.product_name">
                <template v-if="platformReviewDialogTarget.counterparty">
                  <strong>{{ platformReviewDialogTarget.counterparty }}</strong>
                  <template v-if="platformReviewDialogTarget.remark || platformReviewDialogTarget.product_name">
                    · {{ platformReviewDialogTarget.remark || platformReviewDialogTarget.product_name }}
                  </template>
                </template>
                <template v-else>{{ platformReviewDialogTarget.remark || platformReviewDialogTarget.product_name }}</template>
              </span>
            </div>
            <div class="manual-stmt-banner-meta">
              {{ platformReviewDialogTarget.occurred_on }} · 支付宝 · {{ platformReviewDialogTarget.business_type || '动账' }}
            </div>
          </div>
          <div
            class="manual-stmt-banner-amount"
            :class="platformReviewDialogTarget.signed_amount >= 0 ? 'income' : 'expense'"
          >
            {{ platformReviewDialogTarget.signed_amount >= 0 ? '+' : '-' }}{{ formatMoney(platformReviewDialogTarget.amount) }}
          </div>
        </div>

        <div class="manual-form">
          <div class="manual-form-item">
            <label class="manual-form-label">账目分类 <span style="color: var(--solo-expense);">*</span></label>
            <NSelect
              v-model:value="platformReviewDialogTarget.selectedOption"
              :options="reviewSelectOptions(platformReviewDialogTarget.flow_direction, platformReviewDialogTarget.selectedOption)"
              placeholder="选择或搜索记账分类/科目"
              filterable
            />
            <div v-if="platformReviewDialogState?.activeChoice" class="manual-account-plain-hint">
              资金侧固定 1012002 支付宝待结算；对方科目 {{ platformReviewDialogState.activeChoice.accountCode }} {{ platformReviewDialogState.activeChoice.accountName }}
              <template v-if="platformReviewDialogState.activeChoice.entryMode === 'expense_offset'">（冲减费用，不计收入/增值税）</template>
            </div>
          </div>

          <div class="manual-advanced-box">
            <button
              type="button"
              class="manual-advanced-toggle"
              @click="platformReviewAiOpen = !platformReviewAiOpen"
            >
              <i :class="platformReviewAiOpen ? 'ri-arrow-down-s-line' : 'ri-arrow-right-s-line'"></i>
              <span>不确定分类？写业务说明让 AI 帮判</span>
            </button>
            <div v-if="platformReviewAiOpen" class="manual-advanced-panel">
              <div class="manual-form-item">
                <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px;">
                  <label class="manual-form-label">补充业务说明</label>
                  <NButton
                    size="tiny"
                    round
                    type="primary"
                    secondary
                    style="font-weight: 500;"
                    :loading="platformReviewDialogTarget.suggestLoading"
                    :disabled="platformReviewDialogTarget.suggestLoading"
                    @click="suggestSingleReviewItem(platformReviewDialogTarget.dedupFingerprint)"
                  >
                    {{ platformReviewDialogTarget.suggestion ? '根据说明更新 AI 建议' : 'AI 识别建议' }}
                  </NButton>
                </div>
                <NInput
                  v-model:value="platformReviewDialogTarget.userNote"
                  type="textarea"
                  placeholder="例如：淘宝退还软件服务费 / 老板个人垫付备用金"
                  :autosize="{ minRows: 1, maxRows: 3 }"
                  maxlength="200"
                />
                <div v-if="platformReviewDialogTarget.suggestion" class="manual-account-summary">
                  <div>AI 分析：{{ platformReviewDialogTarget.suggestion.reason }}</div>
                  <div v-if="platformReviewDialogTarget.suggestion.action !== 'skip' && platformReviewDialogTarget.suggestion.voucherPreview" style="margin-top: 4px;">
                    {{ formatReviewVoucherLines(platformReviewDialogTarget.suggestion.voucherPreview) }}
                  </div>
                </div>
              </div>
            </div>
          </div>

          <div class="manual-advanced-box">
            <button
              type="button"
              class="manual-advanced-toggle"
              @click="platformReviewSummaryOpen = !platformReviewSummaryOpen"
            >
              <i :class="platformReviewSummaryOpen ? 'ri-arrow-down-s-line' : 'ri-arrow-right-s-line'"></i>
              <span>修改凭证摘要标题</span>
            </button>
            <div v-if="platformReviewSummaryOpen" class="manual-advanced-panel">
              <div class="manual-form-item">
                <label class="manual-form-label">凭证摘要</label>
                <NInput
                  v-model:value="platformReviewDialogTarget.title"
                  placeholder="输入入账凭证摘要标题"
                  maxlength="50"
                  show-count
                />
              </div>
            </div>
          </div>
        </div>

        <div class="manual-dialog-actions">
          <NButton @click="showPlatformReviewDialog = false">取消</NButton>
          <NButton
            type="primary"
            :loading="platformReviewDialogTarget.confirmLoading"
            :disabled="platformReviewDialogTarget.confirmLoading || !platformReviewDialogState?.activeChoice"
            @click="handleConfirmPlatformReviewFromDialog"
          >
            <template #icon><i class="ri-check-line" /></template>
            确认记账
          </NButton>
        </div>
      </div>
    </NModal>

    <!-- ── Existing Pair Category Review Dialog ───────────────────── -->
    <NModal
      v-model:show="showPairCategoryDialog"
      :mask-closable="true"
      style="width: 460px; max-width: 96vw;"
      :auto-focus="false"
    >
      <div class="manual-dialog">
        <div class="manual-dialog-header">
          <div class="manual-dialog-icon"><i class="ri-price-tag-3-line"></i></div>
          <div>
            <div class="manual-dialog-title">确认账目分类</div>
            <div class="manual-dialog-subtitle">确认配对前，请核对该账目的分类与会计科目</div>
          </div>
        </div>

        <div class="manual-stmt-info">
          <div class="manual-stmt-row">
            <span class="manual-stmt-label"><i class="ri-file-list-3-line"></i> 账目记录</span>
            <span class="manual-stmt-val">{{ pairCategoryTarget?.invoice?.title }}</span>
          </div>
          <div class="manual-stmt-row">
            <span class="manual-stmt-label"><i class="ri-bank-card-line"></i> 银行流水</span>
            <span class="manual-stmt-val" style="font-size: 12px; color: var(--solo-text-secondary);">{{ pairCategoryTarget?.bank?.title }}</span>
          </div>
          <div class="manual-stmt-row">
            <span class="manual-stmt-label"><i class="ri-money-cny-circle-line"></i> 流水金额</span>
            <span class="manual-stmt-val" :class="(pairCategoryTarget?.bank?.amount ?? 0) >= 0 ? 'income' : 'expense'" style="font-size: 16px; font-weight: 700;">
              {{ formatMoney(pairCategoryTarget?.bank?.amount) }}
            </span>
          </div>
        </div>

        <NDivider style="margin: 12px 0;" />

        <div class="manual-form">
          <div class="manual-form-item">
            <label class="manual-form-label">账目标题 <span style="color: var(--solo-expense);">*</span></label>
            <NInput
              v-model:value="pairCategoryForm.title"
              placeholder="请输入账目标题"
              maxlength="50"
              show-count
            />
          </div>

          <div class="manual-form-item">
            <label class="manual-form-label">账目分类 <span style="color: var(--solo-expense);">*</span></label>
            <NSelect
              v-model:value="pairCategoryForm.categoryValue"
              :options="pairCategoryOptions"
              placeholder="输入关键字搜索分类 / 科目名 / 代码"
              filterable
              :filter="filterCategory"
              :render-label="renderCategoryLabel"
              :render-tag="renderCategoryTag"
              :virtual-scroll="false"
              @search="(q: string) => { pairCategoryQuery = q }"
              @update:show="(open: boolean) => { if (!open) pairCategoryQuery = '' }"
            />
            <div v-if="pairCategoryForm.categoryValue && !pairCategoryForm.categoryValue.startsWith('__')" class="manual-account-preview">
              <span>科目代码：<b>{{ pairCategoryForm.categoryValue.split('|')[2] }}</b></span>
              <span style="margin-left: 12px;">科目名称：<b>{{ pairCategoryForm.categoryValue.split('|')[3] }}</b></span>
              <span style="margin-left: 12px;">方向：
                <NTag size="tiny" :type="pairCategoryForm.categoryValue.startsWith('income') ? 'success' : pairCategoryForm.categoryValue.startsWith('expense') ? 'error' : 'warning'" :bordered="false">
                  {{ categoryValueNatureLabel(pairCategoryForm.categoryValue) }}
                </NTag>
              </span>
            </div>
          </div>

          <div v-if="isRdCategoryValue(pairCategoryForm.categoryValue)" class="manual-form-item">
            <label class="manual-form-label">研发归集 <span style="color: var(--solo-expense);">*</span></label>
            <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 10px;">
              <NSelect
                v-model:value="pairCategoryForm.rdProjectId"
                :options="rdProjectOptions"
                placeholder="选择研发项目"
                filterable
              />
              <NSelect
                v-model:value="pairCategoryForm.rdExpenseType"
                :options="rdExpenseTypeOptions"
                placeholder="选择费用类别"
              />
            </div>
            <NInput
              v-model:value="pairCategoryForm.rdAllocationBasis"
              style="margin-top: 10px;"
              placeholder="分摊依据（直接归集可选）"
              maxlength="200"
            />
            <label v-if="pairCategoryForm.rdExpenseType === 'outsourced'" class="manual-form-label overseas-toggle">
              <NSwitch v-model:value="pairCategoryForm.rdIsOverseas" size="small" />
              <span>{{ pairCategoryForm.rdIsOverseas ? '委托境外研发（申报口径，受 2/3 限额约束）' : '委托境内研发' }}</span>
            </label>
            <NText depth="3" style="display: block; margin-top: 8px; font-size: 12px;">
              找不到研发项目？
              <NButton text type="primary" size="tiny" @click="goCreateRdProject">去研发项目页新建</NButton>
            </NText>
          </div>
        </div>

        <div class="manual-dialog-actions">
          <NButton @click="showPairCategoryDialog = false">取消</NButton>
          <NButton
            type="primary"
            :loading="pairCategorySubmitting"
            :disabled="!pairCategoryForm.title.trim() || !pairCategoryForm.categoryValue || pairCategoryForm.categoryValue.startsWith('__') || (isRdCategoryValue(pairCategoryForm.categoryValue) && (!pairCategoryForm.rdProjectId || !pairCategoryForm.rdExpenseType))"
            @click="handlePairCategorySave"
          >
            <template #icon><i class="ri-check-line" /></template>
            保存分类
          </NButton>
        </div>
      </div>
    </NModal>

    <!-- 修改草稿凭证：过账前发现分类/标题不对可就地改 -->
    <NModal
      v-model:show="showEditVoucherDialog"
      :mask-closable="true"
      style="width: 460px; max-width: 96vw;"
      :auto-focus="false"
    >
      <div class="manual-dialog">
        <div class="manual-dialog-header">
          <div class="manual-dialog-icon"><i class="ri-edit-line"></i></div>
          <div class="manual-dialog-title-wrap">
            <div class="manual-dialog-title">修改单据</div>
          </div>
          <button
            type="button"
            class="manual-dialog-close"
            aria-label="关闭"
            @click="showEditVoucherDialog = false"
          >
            <i class="ri-close-line" aria-hidden="true" />
          </button>
        </div>

        <!-- Layer 1: 紧凑单据横幅 -->
        <div v-if="editVoucherTargetEntry" class="manual-stmt-banner">
          <div class="manual-stmt-banner-main">
            <div class="manual-stmt-banner-title">
              <NTag
                size="tiny"
                :type="!entryIsOutflow(editVoucherTargetEntry) ? 'success' : 'error'"
                :bordered="false"
                style="font-weight: 600; flex-shrink: 0;"
              >
                {{
                  editVoucherTargetEntry.source === 'invoice_import' || editVoucherTargetEntry.invoiceNumber
                    ? (editVoucherTargetEntry.direction === 'income' ? '销项发票' : '进项发票')
                    : editVoucherTargetEntry.source === 'receipt_import'
                      ? receiptKindTagLabel(editVoucherTargetEntry)
                      : (!entryIsOutflow(editVoucherTargetEntry) ? '收款' : '付款')
                }}
              </NTag>
              <span class="ellipsis" :title="displayEntryTitle(editVoucherTargetEntry)">
                <strong>{{ displayEntryTitle(editVoucherTargetEntry) || currentVoucherEntry?.voucherRef || '单据' }}</strong>
              </span>
            </div>
            <div v-if="editVoucherTargetEntry.date || editVoucherTargetEntry.occurDate" class="manual-stmt-banner-meta">
              {{ String(editVoucherTargetEntry.date || editVoucherTargetEntry.occurDate).slice(0, 10) }}
            </div>
          </div>
          <div class="manual-stmt-banner-amount" :class="!entryIsOutflow(editVoucherTargetEntry) ? 'income' : 'expense'">
            {{ !entryIsOutflow(editVoucherTargetEntry) ? '+' : '-' }}{{ formatMoney(Math.abs(Number(editVoucherTargetEntry.amount) || 0)) }}
          </div>
        </div>

        <div class="manual-form">
          <div v-if="editVoucherIsPosted" class="plan-note" style="margin: 0 0 12px;">
            该凭证已过账：保存会红冲原凭证并按新科目重记；摘要与自定义分录不能改。
          </div>

          <!-- Layer 2: 核心决策区（账目分类 + 研发归集 + 资金去向 + 借贷预览） -->
          <div class="manual-form-item">
            <label class="manual-form-label">账目分类 <span style="color: var(--solo-expense);">*</span></label>
            <NSelect
              v-model:value="editVoucherForm.categoryValue"
              :options="editVoucherCategoryOptions"
              placeholder="输入关键字搜索分类 / 科目名 / 代码"
              filterable
              :filter="filterCategory"
              :render-label="renderCategoryLabel"
              :render-tag="renderCategoryTag"
              :virtual-scroll="false"
              @search="(q: string) => { editVoucherCategoryQuery = q }"
              @update:show="(open: boolean) => { if (!open) editVoucherCategoryQuery = '' }"
              @update:value="() => editVoucherTargetEntry && loadEditVoucherPreview(editVoucherTargetEntry)"
            />
            <div
              v-if="editVoucherForm.categoryValue && !editVoucherForm.categoryValue.startsWith('__') && categoryPlainHint(editVoucherForm.categoryValue.split('|')[1])"
              class="manual-account-plain-hint"
            >
              {{ categoryPlainHint(editVoucherForm.categoryValue.split('|')[1]) }}
            </div>
          </div>

          <div v-if="isRdCategoryValue(editVoucherForm.categoryValue)" class="manual-form-item">
            <label class="manual-form-label">研发归集 <span style="color: var(--solo-expense);">*</span></label>
            <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 10px;">
              <NSelect v-model:value="editVoucherForm.rdProjectId" :options="rdProjectOptions" placeholder="选择研发项目" filterable />
              <NSelect v-model:value="editVoucherForm.rdExpenseType" :options="rdExpenseTypeOptions" placeholder="选择费用类别" />
            </div>
            <NInput v-model:value="editVoucherForm.rdAllocationBasis" style="margin-top: 10px;" placeholder="分摊依据（直接归集可选）" maxlength="200" />
            <label v-if="editVoucherForm.rdExpenseType === 'outsourced'" class="manual-form-label overseas-toggle">
              <NSwitch v-model:value="editVoucherForm.rdIsOverseas" size="small" />
              <span>{{ editVoucherForm.rdIsOverseas ? '委托境外研发（申报口径，受 2/3 限额约束）' : '委托境内研发' }}</span>
            </label>
            <NText depth="3" style="display: block; margin-top: 8px; font-size: 12px;">
              找不到研发项目？
              <NButton text type="primary" size="tiny" @click="goCreateRdProject">去研发项目页新建</NButton>
            </NText>
          </div>

          <!-- 未过账草稿：资金去向与付款人 -->
          <div v-if="!editVoucherIsPosted" class="manual-form-item">
            <div class="edit-voucher-payer-head">
              <label class="manual-form-label" style="margin: 0;">
                {{ editVoucherTargetEntry && !entryIsOutflow(editVoucherTargetEntry) ? '这笔钱收到哪里？' : '这笔钱谁付的？' }}
              </label>
              <span
                v-if="editVoucherPayerSummary"
                class="edit-voucher-payer-inline"
                :title="`${editVoucherIsOutflowEntry ? '付款人：' : '收款去向：'}${editVoucherPayerSummary}`"
              >
                {{ editVoucherIsOutflowEntry ? '付款人：' : '收款去向：' }}{{ editVoucherPayerSummary }}
              </span>
            </div>
            <div class="edit-voucher-payer-chips">
              <template v-if="!editVoucherTargetEntry || entryIsOutflow(editVoucherTargetEntry)">
                <NButton
                  size="tiny"
                  round
                  secondary
                  :class="{ 'disposition-chip--active': editVoucherForm.payer === 'company_account' && !editVoucherForm.paymentStatus }"
                  @click="setEditVoucherSettlement({ payer: 'company_account' })"
                >公司账户付</NButton>
                <NButton
                  size="tiny"
                  round
                  secondary
                  :class="{ 'disposition-chip--active': editVoucherForm.payer === 'boss_personal' }"
                  @click="setEditVoucherSettlement({ payer: 'boss_personal' })"
                >老板垫付</NButton>
                <NDropdown
                  trigger="click"
                  :options="employeePayerOptions"
                  @select="(key: string) => setEditVoucherSettlement({ payer: key })"
                >
                  <NButton
                    size="tiny"
                    round
                    secondary
                    :class="{ 'disposition-chip--active': editVoucherForm.payer.startsWith('employee_personal') }"
                  >
                    员工垫付 <i class="ri-arrow-down-s-line" style="font-size: 11px; margin-left: 2px;"></i>
                  </NButton>
                </NDropdown>
                <NDropdown
                  v-if="shareholderPayerOptions.length"
                  trigger="click"
                  :options="shareholderPayerOptions"
                  @select="(key: string) => setEditVoucherSettlement({ payer: key })"
                >
                  <NButton
                    size="tiny"
                    round
                    secondary
                    :class="{ 'disposition-chip--active': editVoucherForm.payer.startsWith('shareholder_personal') }"
                  >
                    股东垫付 <i class="ri-arrow-down-s-line" style="font-size: 11px; margin-left: 2px;"></i>
                  </NButton>
                </NDropdown>
                <NButton
                  size="tiny"
                  round
                  secondary
                  :class="{ 'disposition-chip--active': editVoucherForm.paymentStatus === 'unpaid' }"
                  @click="setEditVoucherSettlement({ paymentStatus: 'unpaid' })"
                >还没付款</NButton>
              </template>
              <template v-else>
                <NButton
                  size="tiny"
                  round
                  secondary
                  :class="{ 'disposition-chip--active': editVoucherForm.payer === 'company_account' && !editVoucherForm.paymentStatus }"
                  @click="setEditVoucherSettlement({ payer: 'company_account' })"
                >公司账户收</NButton>
                <NButton
                  size="tiny"
                  round
                  secondary
                  :class="{ 'disposition-chip--active': editVoucherForm.payer === 'boss_personal' }"
                  @click="setEditVoucherSettlement({ payer: 'boss_personal' })"
                >老板私户收</NButton>
                <NButton
                  size="tiny"
                  round
                  secondary
                  :class="{ 'disposition-chip--active': editVoucherForm.payer === 'platform_balance' }"
                  @click="setEditVoucherSettlement({ payer: 'platform_balance' })"
                >在平台未提现</NButton>
                <NButton
                  size="tiny"
                  round
                  secondary
                  :class="{ 'disposition-chip--active': editVoucherForm.paymentStatus === 'unpaid' }"
                  @click="setEditVoucherSettlement({ paymentStatus: 'unpaid' })"
                >客户未付款</NButton>
              </template>
            </div>
            <NText v-if="editVoucherPayerNeedsReimbursement" depth="3" style="display: block; margin-top: 6px; font-size: 12px;">
              确认配对这笔流水时会按「报销垫付款」入账，不会重复记支出。
            </NText>
          </div>
          <div v-else-if="editVoucherPayerSummary" class="manual-account-preview" style="margin: 0 0 12px;">
            <span>{{ editVoucherIsOutflowEntry ? '付款人：' : '收款去向：' }}<b>{{ editVoucherPayerSummary }}</b></span>
          </div>

          <div class="manual-form-item">
            <label class="manual-form-label">将落账的分录</label>
            <div class="pending-entry-plan-lines" style="margin-top: 0;">
              <NSpin v-if="editVoucherPreview.loading" size="small" />
              <div v-else-if="editVoucherPreview.preview" class="plan-lines-stack">
                <div
                  v-for="(line, idx) in editVoucherPreview.preview.debit"
                  :key="`d-${line.accountCode}-${idx}`"
                  class="plan-line"
                >
                  <span class="plan-side debit">借</span>
                  <span class="plan-code">{{ line.accountCode }}</span>
                  <span class="plan-name">{{ line.accountName }}</span>
                  <span v-if="line.partnerName" class="plan-partner">往来：{{ line.partnerName }}</span>
                  <span class="plan-amount">{{ formatMoney(Number(line.amount) || 0) }}</span>
                </div>
                <div
                  v-for="(line, idx) in editVoucherPreview.preview.credit"
                  :key="`c-${line.accountCode}-${idx}`"
                  class="plan-line"
                >
                  <span class="plan-side credit">贷</span>
                  <span class="plan-code">{{ line.accountCode }}</span>
                  <span class="plan-name">{{ line.accountName }}</span>
                  <span v-if="line.partnerName" class="plan-partner">往来：{{ line.partnerName }}</span>
                  <span class="plan-amount">{{ formatMoney(Number(line.amount) || 0) }}</span>
                </div>
                <div
                  v-for="warning in editVoucherPreview.preview.warnings"
                  :key="warning.code"
                  class="plan-note warning"
                >{{ formatPreviewWarningMessage(warning, viewStore.isBoss) }}</div>
              </div>
              <div v-else class="plan-error">
                {{ editVoucherPreview.error || '保存前会按所选分类生成分录' }}
              </div>
            </div>
          </div>

          <!-- Layer 3: 业务说明 AI 重判默认展开，修改账目标题默认折叠 -->
          <div class="manual-advanced-box">
            <button
              type="button"
              class="manual-advanced-toggle"
              @click="editVoucherAiOpen = !editVoucherAiOpen"
            >
              <i :class="editVoucherAiOpen ? 'ri-arrow-down-s-line' : 'ri-arrow-right-s-line'"></i>
              <span>不确定分类？写业务说明让 AI 帮判</span>
            </button>
            <div
              v-if="editVoucherAiOpen"
              class="manual-advanced-panel"
            >
              <div class="manual-form-item">
                <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px;">
                  <label class="manual-form-label">业务说明</label>
                  <NButton
                    size="tiny"
                    round
                    type="primary"
                    secondary
                    style="font-weight: 500;"
                    :loading="editVoucherAiLoading"
                    @click="refreshEditVoucherAi"
                  >
                    让 AI 根据说明重新建议
                  </NButton>
                </div>
                <NInput
                  v-model:value="editVoucherBusinessContext"
                  type="textarea"
                  placeholder="例如：腾讯云服务器年费，用于公司官网和小程序运行"
                  :autosize="{ minRows: 1, maxRows: 3 }"
                  maxlength="200"
                />
                <div
                  v-if="editVoucherAiSuggestion?.category || editVoucherAiSuggestion?.reason"
                  class="manual-account-summary edit-voucher-ai-suggestion"
                  style="margin-top: 8px; line-height: 1.6;"
                >
                  <div><strong>AI 建议：{{ editVoucherAiSuggestion.category }}</strong></div>
                  <div v-if="editVoucherAiSuggestion.reason" style="margin-top: 2px;">{{ editVoucherAiSuggestion.reason }}</div>
                </div>
              </div>
            </div>
          </div>

          <div v-if="!editVoucherIsPosted" class="manual-advanced-box">
            <button
              type="button"
              class="manual-advanced-toggle"
              @click="editVoucherTitleOpen = !editVoucherTitleOpen"
            >
              <i :class="editVoucherTitleOpen ? 'ri-arrow-down-s-line' : 'ri-arrow-right-s-line'"></i>
              <span>修改账目标题</span>
            </button>
            <div v-if="editVoucherTitleOpen" class="manual-advanced-panel">
              <div class="manual-form-item">
                <label class="manual-form-label">账目标题 <span style="color: var(--solo-expense);">*</span></label>
                <NInput
                  v-model:value="editVoucherForm.title"
                  placeholder="请输入账目标题"
                  maxlength="50"
                  show-count
                />
              </div>
            </div>
          </div>

          <div
            v-if="editVoucherBatchSiblings.length > 0"
            class="edit-voucher-batch-apply"
            style="margin-top: 8px; padding: 10px 12px; border-radius: 8px; background: var(--solo-bg-blue-soft); border: 1px solid var(--solo-border-light);"
          >
            <NCheckbox v-model:checked="editVoucherApplyToSiblings">
              同时将所选分类应用到本组其余 {{ editVoucherBatchSiblings.length }} 笔待定单据（保留各自原标题与金额）
            </NCheckbox>
          </div>
        </div>

        <div class="manual-dialog-actions">
          <NButton @click="showEditVoucherDialog = false">取消</NButton>
          <NButton
            type="primary"
            :loading="editVoucherSaving"
            :disabled="editVoucherPreview.loading || (!editVoucherIsPosted && !editVoucherForm.title.trim()) || !editVoucherForm.categoryValue || editVoucherForm.categoryValue.startsWith('__') || (isRdCategoryValue(editVoucherForm.categoryValue) && (!editVoucherForm.rdProjectId || !editVoucherForm.rdExpenseType))"
            @click="saveEditVoucher"
          >
            <template #icon><i class="ri-check-line" /></template>
            {{ editVoucherApplyToSiblings && editVoucherBatchSiblings.length > 0 ? `批量保存 (${editVoucherBatchSiblings.length + 1} 笔)` : '保存修改' }}
          </NButton>
        </div>
      </div>
    </NModal>

    <!-- 行内问 AI（已拆入 AskAiPanel.vue）：上下文由父页组装，结论落地走 handleAskAiAccept -->
    <AskAiPanel
      v-model:show="askAiVisible"
      :mode="askAiMode"
      :month="targetMonth"
      :statement-ids="askAiStatementIds"
      :stmt="askAiStmt"
      :stmt-title="askAiStmt ? cleanStatementTitle(askAiStmt) : ''"
      :prompt="askAiPrompt"
      :candidate-lines="askAiCandidateLines"
      :fallback-category="askAiStmt ? (effectiveSuggestion(askAiStmt)?.suggestedEntry?.category || '') : ''"
      :confirming="!!askAiStmt && quickSubmittingId === askAiStmt.id"
      @accept="handleAskAiAccept"
      @bundle-resolved="handleTriageBundleResolved"
    />

    <!-- 关账前本月账目封存确认单：安全边界 + 大数预览 + 系统核验背书 + 分层明细 -->
    <NModal v-model:show="batchPostConfirmVisible" style="width: 580px; max-width: 96vw;">
      <div class="batch-post-confirm">
        <div class="batch-post-confirm-header">
          <i class="ri-shield-check-line"></i>
          <h3>{{ targetMonth }} 本月账目封存确认（共 {{ batchPostEntries.length }} 笔）</h3>
        </div>
        <div class="batch-post-confirm-tip">
          封存仅用于生成本月报表，<strong>不会自动向税务局报税</strong>。在正式报税前，随时支持<strong>一键反结账</strong>修改；日常费用类目微调不影响利润总额与增值税。
        </div>
        <div class="batch-post-metrics-strip" aria-label="封存后经营大数预览">
          <div class="batch-post-metric-card">
            <span class="batch-post-metric-label">预计本月收入</span>
            <strong class="batch-post-metric-val income">{{ formatMoney(preCloseMetrics.estimatedIncome) }}</strong>
          </div>
          <div class="batch-post-metric-card">
            <span class="batch-post-metric-label">预计成本费用</span>
            <strong class="batch-post-metric-val">{{ formatMoney(preCloseMetrics.estimatedExpense) }}</strong>
          </div>
          <div class="batch-post-metric-card">
            <span class="batch-post-metric-label">预计账面净利</span>
            <strong
              class="batch-post-metric-val"
              :class="preCloseMetrics.estimatedProfit >= 0 ? 'income' : 'expense'"
            >
              {{ preCloseMetrics.estimatedProfit >= 0 ? '+' : '' }}{{ formatMoney(preCloseMetrics.estimatedProfit) }}
            </strong>
          </div>
        </div>
        <div v-if="preCloseMetrics.balanceOnlyCount > 0" class="batch-post-metrics-note">
          另有 {{ preCloseMetrics.balanceOnlyCount }} 笔资金往来/报销不计入损益
        </div>
        <div class="batch-post-endorsements" aria-label="系统预检背书">
          <span
            v-for="item in preCloseEndorsements"
            :key="item.key"
            class="batch-post-endorsement-pill"
            :class="item.ok ? 'is-ok' : 'is-warn'"
          >
            <i :class="item.ok ? 'ri-checkbox-circle-fill' : 'ri-information-line'" />
            {{ item.label }}
          </span>
        </div>
        <div class="batch-post-confirm-summary">
          <span>
            共 {{ batchPostEntries.length }} 笔 · 收款/流入 {{ batchPostEntries.filter(e => !e.isOutflow).length }} 笔 · 付款/流出 {{ batchPostEntries.filter(e => e.isOutflow).length }} 笔
          </span>
          <span>点击任意行可查看或调整</span>
        </div>
        <div class="batch-post-confirm-list">
          <template v-if="preCloseReviewGroups.attentionItems.length > 0">
            <div class="batch-post-group-head is-attention">
              <span>建议重点确认（{{ preCloseReviewGroups.attentionItems.length }} 笔）</span>
              <small>主要影响分类准确度或税前扣除</small>
            </div>
            <div
              v-for="e in preCloseReviewGroups.attentionItems"
              :key="e.id"
              class="batch-post-confirm-row is-attention"
              @click="openVoucherModal(e.id)"
            >
              <div class="batch-post-confirm-main">
                <div class="batch-post-confirm-title-line">
                  <span v-if="e.shortDate" class="batch-post-confirm-date">{{ e.shortDate }}</span>
                  <span class="batch-post-confirm-title">{{ e.displayTitle }}</span>
                  <span class="batch-post-attention-badge">{{ e.attentionReason }}</span>
                  <NTag size="tiny" :bordered="false" :type="e.isDraft ? 'warning' : 'success'">
                    {{ e.isDraft ? '待封存' : '已入账' }}
                  </NTag>
                </div>
                <span class="batch-post-confirm-cat">{{ e.subtitle }}</span>
              </div>
              <div class="batch-post-confirm-right">
                <span class="batch-post-confirm-amt" :class="e.isOutflow ? 'expense' : 'income'">
                  {{ e.isOutflow ? '-' : '+' }}{{ formatMoney(e.amount) }}
                </span>
                <i class="ri-arrow-right-s-line batch-post-row-arrow"></i>
              </div>
            </div>
          </template>
          <template v-if="preCloseReviewGroups.verifiedItems.length > 0">
            <div
              v-if="preCloseReviewGroups.attentionItems.length > 0 || preCloseReviewGroups.shouldCollapseVerifiedByDefault"
              class="batch-post-group-head is-verified"
            >
              <span>系统已按规则核验（{{ preCloseReviewGroups.verifiedItems.length }} 笔）</span>
              <button
                type="button"
                class="batch-post-toggle-btn"
                @click="showVerifiedEntries = !showVerifiedEntries"
              >
                {{ showVerifiedEntries ? '收起明细' : '展开查看' }}
                <i :class="showVerifiedEntries ? 'ri-arrow-up-s-line' : 'ri-arrow-down-s-line'" />
              </button>
            </div>
            <template v-if="showVerifiedEntries || (preCloseReviewGroups.attentionItems.length === 0 && !preCloseReviewGroups.shouldCollapseVerifiedByDefault)">
              <div
                v-for="e in preCloseReviewGroups.verifiedItems"
                :key="e.id"
                class="batch-post-confirm-row"
                @click="openVoucherModal(e.id)"
              >
                <div class="batch-post-confirm-main">
                  <div class="batch-post-confirm-title-line">
                    <span v-if="e.shortDate" class="batch-post-confirm-date">{{ e.shortDate }}</span>
                    <span class="batch-post-confirm-title">{{ e.displayTitle }}</span>
                    <NTag size="tiny" :bordered="false" :type="e.isDraft ? 'warning' : 'success'">
                      {{ e.isDraft ? '待封存' : '已入账' }}
                    </NTag>
                  </div>
                  <span class="batch-post-confirm-cat">{{ e.subtitle }}</span>
                </div>
                <div class="batch-post-confirm-right">
                  <span class="batch-post-confirm-amt" :class="e.isOutflow ? 'expense' : 'income'">
                    {{ e.isOutflow ? '-' : '+' }}{{ formatMoney(e.amount) }}
                  </span>
                  <i class="ri-arrow-right-s-line batch-post-row-arrow"></i>
                </div>
              </div>
            </template>
          </template>
        </div>
        <div class="batch-post-confirm-footer">
          <NButton size="small" quaternary @click="startWalkthroughFromConfirm">
            <template #icon><i class="ri-list-check-2"></i></template>
            逐笔核对
          </NButton>
          <div style="flex: 1;"></div>
          <NButton size="small" @click="batchPostConfirmVisible = false">返回修改</NButton>
          <NButton size="small" type="primary" :loading="closingLoading" @click="confirmReviewAndClose">
            <template #icon><i class="ri-checkbox-circle-line" /></template>
            确认并封存本月账册
          </NButton>
        </div>
      </div>
    </NModal>

    <!-- 银行余额核对明细：让「查看核对明细」真正展示差额 -->
    <NModal v-model:show="showBankBalanceDetail" preset="card" title="银行余额核对明细" style="max-width: 540px;">
      <div v-if="bankBalanceRecon && bankBalanceRecon.has_data">
        <div class="bank-balance-line"><span>期初余额</span><b>{{ bankBalanceRecon.opening_balance }}</b></div>
        <div class="bank-balance-line"><span>＋ 流入（收到的钱）</span><b>{{ bankBalanceRecon.income_total }}</b></div>
        <div class="bank-balance-line"><span>－ 流出（花掉的钱）</span><b>{{ bankBalanceRecon.expense_total }}</b></div>
        <div class="bank-balance-line"><span>＝ 应该有的期末余额</span><b>{{ bankBalanceRecon.calculated_closing_balance }}</b></div>
        <div class="bank-balance-line"><span>银行流水上的期末余额</span><b>{{ bankBalanceRecon.bank_closing_balance }}</b></div>
        <div v-if="Number(bankBalanceRecon.flow_difference) !== 0" class="bank-balance-warn">
          ⚠ 差了 {{ bankBalanceRecon.flow_difference }}——流水可能漏导了几笔，或某笔的金额/余额列、期初余额填错了。
        </div>
        <div class="bank-balance-line" style="margin-top: 12px; padding-top: 12px; border-top: 1px solid var(--solo-border-light);">
          <span>账面上记录的银行存款</span><b>{{ bankBalanceRecon.book_bank_balance }}</b>
        </div>
        <div class="bank-balance-line"><span>银行实际期末余额</span><b>{{ bankBalanceRecon.bank_closing_balance }}</b></div>
        <div v-if="Number(bankBalanceRecon.book_difference) !== 0" class="bank-balance-warn">
          ⚠ 差了 {{ bankBalanceRecon.book_difference }}——账面和银行对不上；凭证还没过账会少算，过账后一般会平。
        </div>
        <div
          v-if="bankBalanceRecon.is_multi_account && Array.isArray(bankBalanceRecon.accounts) && bankBalanceRecon.accounts.length > 0"
          class="closing-bank-accounts-breakdown"
        >
          <div class="closing-bank-accounts-title">分账户余额核对明细</div>
          <div
            v-for="acct in bankBalanceRecon.accounts"
            :key="acct.account_id"
            class="closing-bank-acct-item"
          >
            <div class="closing-bank-acct-head">
              <strong>{{ acct.account_name }}</strong>
              <NTag size="small" :bordered="false" :type="acct.flow_balanced ? 'success' : 'error'">
                {{
                  acct.flow_balanced
                    ? (acct.balance_source === 'opening_balance'
                        ? '本月无流水·沿用期初'
                        : acct.balance_source === 'prior_statement'
                          ? '本月无流水·沿用上月'
                          : '连续正常')
                    : `断链差 ${acct.flow_difference}`
                }}
              </NTag>
            </div>
            <div class="closing-bank-acct-nums">
              <span>期初 {{ acct.opening_balance }}</span>
              <span>收入 {{ acct.income_total }}</span>
              <span>支出 {{ acct.expense_total }}</span>
              <span>流水期末 <b>{{ acct.bank_closing_balance }}</b></span>
              <span v-if="acct.book_bank_balance !== undefined && acct.book_bank_balance !== null">
                账面 {{ acct.book_bank_balance }}
              </span>
              <NTag
                v-if="acct.book_difference !== undefined && acct.book_difference !== null"
                size="small"
                :bordered="false"
                :type="Math.abs(Number(acct.book_difference || 0)) <= 0.01 ? 'success' : 'warning'"
              >
                {{ Math.abs(Number(acct.book_difference || 0)) <= 0.01 ? '账银一致' : `账银差 ${acct.book_difference}` }}
              </NTag>
            </div>
          </div>
        </div>
      </div>
      <div v-else>暂无流水余额数据。</div>
    </NModal>

    <!-- 本次银行流水导入明细弹窗 -->
    <NModal
      v-model:show="showBankImportDetailModal"
      preset="card"
      title="本次银行流水导入明细"
      style="width: 780px; max-width: 94vw;"
    >
      <div v-if="bankUploadResult">
        <div class="bank-upload-modal-summary">
          <span>
            <i
              :class="bankUploadResult.errors > 0 || bankUploadResult.skipped > 0 || bankUploadResult.dateSkips.totalDateSkipped > 0 ? 'ri-error-warning-line' : 'ri-checkbox-circle-line'"
              :style="{ color: bankUploadResult.errors > 0 || bankUploadResult.skipped > 0 || bankUploadResult.dateSkips.totalDateSkipped > 0 ? 'var(--solo-warning)' : 'var(--solo-income)', marginRight: '4px' }"
              aria-hidden="true"
            />
            {{ bankUploadResult.errors > 0 || bankUploadResult.skipped > 0 || bankUploadResult.dateSkips.totalDateSkipped > 0 ? '本次文件解析完成（含异常或跳过）' : '本次文件解析与导入成功' }}
          </span>
          <span class="bank-upload-summary-stats">
            已导入: <strong class="stat-income">{{ bankUploadResult.imported }}</strong> 条 |
            失败: <strong class="stat-expense">{{ bankUploadResult.errors }}</strong> 条<template v-if="bankUploadResult.skipped > 0"> |
            跳过: <strong class="stat-warn">{{ bankUploadResult.skipped }}</strong> 条（无有效交易日期）</template><template v-if="bankUploadResult.dateSkips.skippedBeforeStartDate > 0"> |
            跳过: <strong class="stat-warn">{{ bankUploadResult.dateSkips.skippedBeforeStartDate }}</strong> 条（早于启用日期 {{ bankUploadResult.dateSkips.bookStartDate }}）</template><template v-if="bankUploadResult.dateSkips.skippedPreOpening > 0"> |
            跳过: <strong class="stat-warn">{{ bankUploadResult.dateSkips.skippedPreOpening }}</strong> 条（早于期初余额日期 {{ bankUploadResult.dateSkips.openingDate }}）</template>
          </span>
        </div>

        <div v-if="bankUploadResult.dateSkips.details.length > 0" style="margin-bottom: 14px;">
          <NAlert type="warning" :bordered="false" style="margin-bottom: 10px;">
            以下 {{ bankUploadResult.dateSkips.details.length }} 条流水未导入：
            <template v-if="bankUploadResult.dateSkips.skippedBeforeStartDate > 0">
              {{ bankUploadResult.dateSkips.skippedBeforeStartDate }} 条早于建账启用日期（{{ bankUploadResult.dateSkips.bookStartDate }}）
            </template>
            <template v-if="bankUploadResult.dateSkips.skippedBeforeStartDate > 0 && bankUploadResult.dateSkips.skippedPreOpening > 0">，</template>
            <template v-if="bankUploadResult.dateSkips.skippedPreOpening > 0">
              {{ bankUploadResult.dateSkips.skippedPreOpening }} 条早于期初余额日期（{{ bankUploadResult.dateSkips.openingDate }}）
            </template>
            。
          </NAlert>
          <div class="report-table-wrapper" style="max-height: 28vh; overflow-y: auto;">
            <table class="report-table">
              <thead>
                <tr>
                  <th style="width: 110px;">交易日期</th>
                  <th>交易内容 (类型/摘要/对方)</th>
                  <th style="text-align: right; width: 110px;">发生额</th>
                  <th>跳过原因</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(item, idx) in bankUploadResult.dateSkips.details" :key="idx">
                  <td>{{ (item.transactionDate || '').slice(0, 10) || '-' }}</td>
                  <td>{{ item.description || '-' }}</td>
                  <td class="amount-cell" :class="safeFloat(item.amount) >= 0 ? 'income' : 'expense'">
                    {{ formatMoney(safeFloat(item.amount)) }}
                  </td>
                  <td style="color: var(--solo-text-secondary);">{{ item.reason }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <div v-if="bankUploadResult.rows.length > 0" class="report-table-wrapper" style="max-height: 55vh; overflow-y: auto;">
          <table class="report-table">
            <thead>
              <tr>
                <th style="width: 110px;">交易日期</th>
                <th>交易内容 (类型/摘要/对方)</th>
                <th style="text-align: right; width: 110px;">发生额</th>
                <th style="text-align: right; width: 110px;">账户余额</th>
                <th style="text-align: center; width: 115px;">对账状态</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(row, idx) in bankUploadResult.rows" :key="idx">
                <td>{{ (row.transaction_date || '').slice(0, 10) || '-' }}</td>
                <td>{{ row.description || '-' }}</td>
                <td class="amount-cell" :class="safeFloat(row.amount) >= 0 ? 'income' : 'expense'">
                  {{ formatMoney(safeFloat(row.amount)) }}
                </td>
                <td style="text-align: right; color: var(--solo-text-secondary);">
                  {{ formatMoney(safeFloat(row.balance)) }}
                </td>
                <td style="text-align: center;">
                  <NTag size="small" :type="isItemAutoMatched(row) ? 'success' : 'warning'">
                    {{ isItemAutoMatched(row) ? '已确认对账' : '待手动对账' }}
                  </NTag>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
      <template #footer>
        <div style="display: flex; justify-content: flex-end; gap: 8px;">
          <NButton
            v-if="bankUploadResult && bankUploadResult.dateSkips.skippedBeforeStartDate > 0"
            size="small"
            @click="showBankImportDetailModal = false; gotoAdjustStartDate()"
          >
            去调整启用日期
          </NButton>
          <NButton type="primary" size="small" @click="showBankImportDetailModal = false">知道了</NButton>
        </div>
      </template>
    </NModal>

    <!-- ── In-place Voucher Details Modal (ponytail: zero-redirect inspection) ── -->
    <NModal
      v-model:show="showVoucherModal"
      :mask-closable="true"
      style="width: 620px; max-width: 96vw;"
      :auto-focus="false"
    >
      <div class="manual-dialog">
        <!-- Header -->
        <div class="manual-dialog-header">
          <div class="manual-dialog-icon"><i class="ri-file-text-line"></i></div>
          <div style="flex: 1; min-width: 0;">
            <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
              <span class="manual-dialog-title">{{ currentVoucherEntry?.voucherRef || '记账凭证（草稿）' }}</span>
              <NTag size="small" :type="currentVoucherEntry?.voucherStatus === 'posted' ? 'success' : 'warning'" :bordered="false">
                {{ currentVoucherEntry?.voucherStatus === 'posted' ? '已过账' : '待关账封存' }}
              </NTag>
              <NTag v-if="SETTLEMENT_TYPE_LABELS[currentVoucherEntry?.reconciliationType]" size="small" type="info" :bordered="false">
                {{ settlementTypeLabel(currentVoucherEntry?.reconciliationType, 'tag') }}
              </NTag>
            </div>
            <div class="manual-dialog-subtitle">{{ currentVoucherEntry?.title || '凭证分录与来源检查' }}</div>
          </div>
        </div>

        <div v-if="batchPostWalkthrough" class="walkthrough-progress">
          <i class="ri-guide-line"></i>
          逐笔核对中 · 第 {{ walkthroughIndex + 1 }} / {{ batchPostWalkthroughTotal }} 笔
          <span class="walkthrough-progress-hint">核对无误后点击下一笔</span>
        </div>

        <NSpin :show="voucherModalLoading">
          <!-- Meta info -->
          <div class="voucher-meta-box">
            <div class="voucher-meta-item">
              <span>发生日期：</span>
              <strong>{{ currentVoucherEntry?.occurDate || '-' }}</strong>
            </div>
            <div class="voucher-meta-item">
              <span>业务金额：</span>
              <strong :class="currentVoucherEntry?.direction === 'income' ? 'income' : 'expense'">
                {{ formatMoney(currentVoucherEntry?.amount) }}
              </strong>
            </div>
            <div class="voucher-meta-item" v-if="currentVoucherEntry?.category">
              <span>业务分类：</span>
              <strong>{{ currentVoucherEntry?.category }}</strong>
            </div>
            <div class="voucher-meta-item" v-if="currentVoucherEntry?.reconciliationType">
              <span>对账类型：</span>
              <strong>{{ settlementTypeLabel(currentVoucherEntry?.reconciliationType, 'full') }}</strong>
            </div>
          </div>

          <!-- Voucher Lines Table -->
          <div class="voucher-table-wrapper">
            <table>
              <thead>
                <tr>
                  <th style="width: 54px;">方向</th>
                  <th>会计科目</th>
                  <th style="text-align: right; width: 110px;">借方金额</th>
                  <th style="text-align: right; width: 110px;">贷方金额</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(line, idx) in modalVoucherLines" :key="idx">
                  <td>
                    <NTag size="tiny" :type="line.side === 'debit' ? 'info' : 'warning'" :bordered="false">
                      {{ line.side === 'debit' ? '借' : '贷' }}
                    </NTag>
                  </td>
                  <td>
                    <span style="font-family: monospace; font-weight: 700; margin-right: 6px;">{{ line.code }}</span>
                    <span>{{ line.name }}</span>
                    <div
                      v-if="line.auxiliary?.partner_name || line.auxiliary?.partnerName"
                      class="voucher-line-aux"
                    >
                      往来单位：{{ line.auxiliary.partner_name || line.auxiliary.partnerName }}
                    </div>
                  </td>
                  <td style="text-align: right; font-family: monospace;">
                    {{ line.side === 'debit' ? formatMoney(line.amount) : '-' }}
                  </td>
                  <td style="text-align: right; font-family: monospace;">
                    {{ line.side === 'credit' ? formatMoney(line.amount) : '-' }}
                  </td>
                </tr>
                <tr v-if="modalVoucherLines.length === 0">
                  <td colspan="4" style="text-align: center;">
                    <SoloEmpty
                      variant="hint"
                      title="暂无借贷分录"
                      description="该凭证还没有分录行。"
                    />
                  </td>
                </tr>
              </tbody>
              <tfoot v-if="modalVoucherLines.length > 0">
                <tr>
                  <td colspan="2">合计</td>
                  <td style="text-align: right; font-family: monospace;">{{ formatMoney(modalDebitTotal) }}</td>
                  <td style="text-align: right; font-family: monospace;">{{ formatMoney(modalCreditTotal) }}</td>
                </tr>
              </tfoot>
            </table>
          </div>

          <!-- Actions -->
          <div class="voucher-modal-footer">
            <div>
              <NButton
                v-if="currentVoucherEntry?.id"
                text
                size="tiny"
                type="primary"
                @click="router.push({ path: `/ledger/${currentVoucherEntry.id}`, query: { from: `/closing-wizard?month=${targetMonth}&step=${currentStep}` } })"
              >
                在完整账目页打开 ↗
              </NButton>
            </div>
            <div style="display: flex; align-items: center; gap: 8px;">
              <NButton size="small" @click="showVoucherModal = false">关闭</NButton>
              <NButton
                v-if="currentVoucherEntry && currentVoucherEntry.voucherStatus !== 'posted'"
                size="small"
                @click="openEditVoucher"
              >
                <template #icon><i class="ri-edit-line" /></template>
                修改
              </NButton>
              <NButton
                v-if="batchPostWalkthrough"
                type="primary"
                size="small"
                @click="advanceWalkthrough"
              >
                <template #icon><i class="ri-arrow-right-line" /></template>
                {{ walkthroughIndex + 1 < batchPostWalkthroughTotal ? '下一笔' : '完成核对' }}
              </NButton>
            </div>
          </div>
        </NSpin>
      </div>
    </NModal>
    <NModal
      v-model:show="backfillConfirm.state.show"
      preset="card"
      title="这批业务要补记到下个月"
      style="max-width: 460px;"
      :mask-closable="false"
    >
      <div class="backfill-copy">
        <p v-if="backfillConfirm.state.businessPeriod">
          <strong>{{ backfillConfirm.state.businessPeriod }}</strong> 已经关账，这批业务将按
          <strong>{{ backfillConfirm.state.targetPeriod }}</strong> 记账，原始单据日期不变。
        </p>
        <p v-else>
          单据所属期间已关账，这批业务将补记到
          <strong>{{ backfillConfirm.state.targetPeriod }}</strong>，原始单据日期不变。
        </p>
        <p style="color: var(--solo-text-muted); font-size: 12px;">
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
        placeholder="补记原因（必填，例如：8 月单据 9 月才拿到）"
        :autosize="{ minRows: 2, maxRows: 4 }"
      />
      <template #footer>
        <div class="backfill-actions">
          <NButton size="small" quaternary @click="backfillConfirm.cancel">取消</NButton>
          <NButton size="small" type="primary" @click="backfillConfirm.submit">
            确认补记到 {{ backfillConfirm.state.targetPeriod }}
          </NButton>
        </div>
      </template>
    </NModal>

    <PlatformProfileWizardModal
      v-model:show="showPlatformProfileModal"
      :initial-file="lastFailedPlatformBillFile"
      :initial-tab="platformProfileModalTab"
      @saved="handlePlatformProfileSaved"
      @deleted="handlePlatformProfileDeleted"
    />

    <!-- 往来款项明细穿透抽屉 (方案 B: 结账上下文穿透 + 外部业务台账直达) -->
    <SoloDrawer
      v-model:show="showBossLedgerDrawer"
      :title="currentBossLedgerDetail?.title || '款项明细'"
      :width="600"
    >
      <div v-if="currentBossLedgerDetail" class="boss-ledger-drawer-content">
        <!-- 统计与说明 Banner -->
        <div class="boss-ledger-drawer-banner">
          <div class="boss-ledger-drawer-amount-row">
            <div>
              <div class="drawer-amount-label">{{ currentBossLedgerDetail.amountLabel || '本月汇总金额' }}</div>
              <div class="drawer-amount-value" :style="{ color: currentBossLedgerDetail.type === 'boss_and_emp' ? 'var(--solo-primary)' : 'var(--solo-text-primary)' }">
                {{ formatMoney(currentBossLedgerDetail.amount) }}
              </div>
            </div>
            <NTag size="medium" :bordered="false" type="info">
              共 {{ currentBossLedgerDetail.entries.length }} 笔单据
            </NTag>
          </div>

          <div v-if="currentBossLedgerDetail.type === 'boss_and_emp' && currentBossLedgerDetail.amount > 0" class="drawer-breakdown-row">
            <span>老板垫付：<strong>{{ formatMoney(currentBossLedgerDetail.bossOnly) }}</strong></span>
            <span class="breakdown-divider">·</span>
            <span>员工垫付：<strong>{{ formatMoney(currentBossLedgerDetail.empOnly) }}</strong></span>
          </div>

          <div v-if="currentBossLedgerDetail.advanceBreakdown" class="drawer-breakdown-row">
            <span>期初未报 {{ formatMoney(currentBossLedgerDetail.advanceBreakdown.opening) }}</span>
            <span class="breakdown-divider">+</span>
            <span>本期垫付 {{ formatMoney(currentBossLedgerDetail.advanceBreakdown.occurred) }}</span>
            <span class="breakdown-divider">−</span>
            <span>本期已报 {{ formatMoney(currentBossLedgerDetail.advanceBreakdown.reimbursed) }}</span>
          </div>

          <div class="drawer-tip-box">
            <i class="ri-information-line"></i>
            <span>{{ currentBossLedgerDetail.tip }}</span>
          </div>
        </div>

        <!-- 单据列表 -->
        <div class="boss-ledger-drawer-list-header">
          <span>包含单据明细</span>
          <span style="font-size: 12px; color: var(--solo-text-muted);">可点击凭证查看借贷科目或重新指定去向</span>
        </div>

        <div v-if="currentBossLedgerDetail.entries.length === 0" style="padding: 30px 0;">
          <SoloEmpty description="暂无相关款项单据" />
        </div>

        <div v-else class="boss-ledger-drawer-entries">
          <div
            v-for="entry in currentBossLedgerDetail.entries"
            :key="entry.id"
            class="drawer-entry-card"
          >
            <div class="drawer-entry-main">
              <div class="drawer-entry-header-line">
                <NTag size="small" :bordered="false" :type="entry.direction === 'income' ? 'success' : 'warning'">
                  {{ entry.source === 'invoice_import' || entry.invoiceNumber ? (entry.direction === 'income' ? '销项发票' : '进项发票') : (entry.source === 'receipt_import' ? receiptKindTagLabel(entry) : (entry.direction === 'income' ? '日常收入' : '日常支出')) }}
                </NTag>
                <span class="drawer-entry-date">{{ entry.date }}</span>
                <strong class="drawer-entry-title" :title="displayEntryTitle(entry)">{{ displayEntryTitle(entry) }}</strong>
                <NTag size="small" type="success" :bordered="false" style="margin-left: 4px;">
                  {{ formatDispositionTag(entry) }}
                </NTag>
              </div>
              <div class="drawer-entry-meta-line">
                <span class="drawer-entry-category">{{ entry.category || '日常经营' }}</span>
                <span class="drawer-entry-explanation">
                  · {{ formatDispositionExplanation(entry) }}
                </span>
              </div>
            </div>
            <div class="drawer-entry-side">
              <div class="drawer-entry-amount" :class="entryIsOutflow(entry) ? 'expense' : 'income'">
                {{ entryIsOutflow(entry) ? '-' : '+' }}{{ formatMoney(Math.abs(Number(entry.amount) || 0)) }}
              </div>
              <div class="drawer-entry-actions">
                <NButton size="tiny" secondary type="primary" @click="openVoucherModal(entry.id)">
                  查看凭证
                </NButton>
                <NButton
                  v-if="canResetEntryDisposition(entry)"
                  size="tiny"
                  text
                  :loading="dispositionResettingId === entry.id"
                  :disabled="!!dispositionResettingId && dispositionResettingId !== entry.id"
                  @click="resetEntryDisposition(entry)"
                >
                  重新选择
                </NButton>
              </div>
            </div>
          </div>
        </div>
      </div>

      <template #footer>
        <div style="display: flex; align-items: center; justify-content: space-between; width: 100%;">
          <NButton
            v-if="currentBossLedgerDetail?.targetRoute"
            type="primary"
            secondary
            @click="handleGoToTarget(currentBossLedgerDetail.targetRoute, currentBossLedgerDetail.targetQuery)"
          >
            {{ currentBossLedgerDetail.targetLabel }}
          </NButton>
          <div v-else></div>
          <NButton @click="showBossLedgerDrawer = false">关闭</NButton>
        </div>
      </template>
    </SoloDrawer>

    <!-- AI 财务官月度深度诊断简报弹窗 -->
    <CfoReportModal
      v-model:show="showDiagnosisModal"
      :month="targetMonth"
      :report="cfoDiagnosis"
      :loading="diagnosisLoading"
      :pdf-loading="cfoPdfLoading"
      @regenerate="generateDiagnosis(true)"
      @export-pdf="downloadCfoPdf"
      @ask-copilot="openCfoDeepDive"
    />

    <!-- 多笔单据 / 个人垫付合并核销弹窗 -->
    <MultiInvoiceMatchModal
      v-model:show="showMultiMatchModal"
      :statement="multiMatchTargetStmt"
      :candidates="multiMatchCandidates"
      :initial-selected-ids="multiMatchInitialIds"
      :submitting="multiMatchSubmitting"
      @confirm="handleConfirmMultiMatch"
      @open-voucher="openVoucherModal"
    />

    <!-- 其他入账凭证（非税票据 / 完税证明 / 境外账单 / 收据）上传与识别弹窗 -->
    <ReceiptImportModal
      v-model:show="showReceiptImportModal"
      @imported="handleReceiptImported"
    />
  </div>
</template>

<style scoped>
.mb-4 { margin-bottom: 16px; }
.mt-4 { margin-top: 16px; }
.mt-6 { margin-top: 24px; }
.col-code { width: 100px; }
.income { color: var(--solo-income); }
.expense { color: var(--solo-expense); }
.cost-color { color: var(--solo-expense); }
.money-color { color: var(--solo-income); }

/* 标题主行、AI 财务官入口与申报提示 */
.closing-title-row {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

/* 反结账提示：正文与「去记账凭证」按钮同一行，窄屏自动换行 */
.reopened-period-body {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

/* 进度条右侧操作区与邮箱免传收单按钮 */
.step-status-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
}

.step-status-inbox-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 12px;
  height: 28px;
  border-radius: 999px;
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-card);
  color: var(--solo-text-secondary);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: all 0.15s ease;
}

.step-status-inbox-btn:hover,
.step-status-inbox-btn.is-active {
  border-color: var(--solo-primary);
  color: var(--solo-primary);
  background: var(--solo-bg-blue-soft);
}

.boss-closing-summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 18px;
  margin-bottom: 16px;
  padding: 14px 18px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius);
  background: var(--solo-bg-blue-soft);
}

.boss-closing-main {
  min-width: 0;
}

.boss-closing-kicker {
  display: block;
  margin-bottom: 4px;
  color: var(--solo-text-muted);
  font-size: 11px;
  font-weight: 650;
  letter-spacing: 1.2px;
}

.boss-closing-main strong {
  color: var(--solo-text-primary);
  font-size: 15px;
}

.boss-closing-main p {
  margin: 3px 0 0;
  color: var(--solo-text-secondary);
  font-size: 12px;
}

.boss-closing-meta {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-shrink: 0;
  color: var(--solo-text-secondary);
  font-size: 12px;
}

@media (max-width: 720px) {
  .boss-closing-summary {
    align-items: flex-start;
    flex-direction: column;
  }

  .boss-closing-meta {
    align-items: flex-start;
    flex-direction: column;
    gap: 8px;
  }
}

.quarter-tax-relay-card {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  padding: 18px 22px;
  background: linear-gradient(135deg, rgba(24, 160, 88, 0.08) 0%, rgba(22, 93, 255, 0.08) 100%);
  border: 1px solid rgba(24, 160, 88, 0.3);
  border-radius: var(--solo-radius-lg, 12px);
}
.relay-left {
  display: flex;
  align-items: center;
  gap: 14px;
}
.relay-icon {
  font-size: 32px;
}
.relay-copy h4 {
  margin: 0 0 4px;
  font-size: 15px;
  font-weight: 600;
  color: var(--solo-text-primary, #182230);
}
.relay-copy p {
  margin: 0;
  font-size: 13px;
  color: var(--solo-text-secondary, #586474);
  line-height: 1.5;
}

/* 结账后待办卡：单卡分组行，不嵌套小卡 */
.closing-todo-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
}
.closing-todo-count {
  margin-left: 6px;
  font-size: 12px;
  font-weight: 600;
  color: var(--solo-text-secondary);
}
.closing-todo-list {
  list-style: none;
  margin: 0;
  padding: 0;
}
.closing-todo-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 9px 4px;
  border-top: 1px solid var(--solo-border-light);
  cursor: pointer;
}
.closing-todo-row:hover {
  background: var(--solo-bg-blue-soft);
}
.closing-todo-dot {
  flex-shrink: 0;
  width: 8px;
  height: 8px;
  border-radius: 50%;
}
.closing-todo-dot.is-high {
  background: var(--solo-expense);
}
.closing-todo-dot.is-medium {
  background: var(--solo-warning);
}
.closing-todo-copy {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.closing-todo-title-line {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.closing-todo-overdue {
  flex-shrink: 0;
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--solo-expense-soft);
  color: var(--solo-expense);
  font-size: 11px;
  font-weight: 600;
}
.closing-todo-copy strong {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--solo-text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.closing-todo-copy span {
  font-size: 12px;
  color: var(--solo-text-secondary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.closing-todo-cta {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  font-size: 12.5px;
  color: var(--solo-primary);
}

/* Manual Classify Dialog */
.manual-dialog {
  background: var(--solo-bg-card);
  border-radius: 12px;
  padding: 24px;
  box-shadow: 0 20px 60px rgba(0, 0, 0, 0.18);
}

/* completion voucher note */







/* ── 结账完成仪式看板与三大动作 (Bento Grid) ── */
.ceremony-dashboard {
  display: flex;
  flex-direction: column;
}

/* 结账成果大卡片：紧凑居中对齐，保障与下方三大动作同屏可见 */
.ceremony-hero-card {
  padding: 0;
  margin-bottom: 12px;
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg, 12px);
  box-shadow: var(--solo-shadow-sm, 0 1px 3px rgba(0, 0, 0, 0.04));
}

.ceremony-hero-card :deep(.n-card__content) {
  padding: 18px 24px 16px;
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
}

.ceremony-title-bar {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  margin-bottom: 6px;
}

.ceremony-hero-card .checkmark-wrapper {
  width: 34px;
  height: 34px;
  font-size: 18px;
  margin: 0;
  box-shadow: 0 0 0 4px rgba(16, 185, 129, 0.08);
  animation: closing-thumb-ring 2.2s ease-out 1;
}

.ceremony-hero-card .checkmark-wrapper i {
  display: inline-block;
  transform-origin: 35% 75%;
  animation: closing-thumb-pop 0.75s cubic-bezier(0.22, 1.4, 0.36, 1) 1;
}

@keyframes closing-thumb-pop {
  0% {
    transform: scale(0.55) rotate(14deg);
    opacity: 0;
  }
  45% {
    transform: scale(1.25) rotate(-14deg);
    opacity: 1;
  }
  72% {
    transform: scale(0.95) rotate(6deg);
  }
  100% {
    transform: scale(1) rotate(0deg);
  }
}

@keyframes closing-thumb-ring {
  0% {
    box-shadow: 0 0 0 0 rgba(16, 185, 129, 0.36);
  }
  60% {
    box-shadow: 0 0 0 12px rgba(16, 185, 129, 0);
  }
  100% {
    box-shadow: 0 0 0 4px rgba(16, 185, 129, 0.08);
  }
}

@media (prefers-reduced-motion: reduce) {
  .ceremony-hero-card .checkmark-wrapper,
  .ceremony-hero-card .checkmark-wrapper i {
    animation: none;
  }
}

.ceremony-hero-content {
  display: flex;
  flex-direction: column;
  align-items: center;
  max-width: 680px;
  margin: 0 auto 12px;
}

.ceremony-hero-content h2.ceremony-title {
  margin: 0;
  font-size: 20px;
  font-weight: 800;
  color: var(--solo-text-primary);
  line-height: 1.25;
}

.ceremony-hero-content .ceremony-desc {
  margin: 0 0 8px;
  font-size: 12.5px;
  color: var(--solo-text-secondary);
  line-height: 1.5;
}

.ceremony-meta-tags {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  flex-wrap: wrap;
}

/* 指标大方块（覆盖 .metrics-row 的 margin-top: 20px，避免叠加间距） */
.ceremony-metrics-row {
  width: 100%;
  max-width: 880px;
  margin: 0 auto;
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 12px;
}

.ceremony-metric-box {
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius, 8px);
  padding: 10px 16px;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
  transition: all 0.2s ease;
  position: relative;
  overflow: hidden;
}

.ceremony-metric-box:hover {
  box-shadow: var(--solo-shadow-sm, 0 2px 6px rgba(0, 0, 0, 0.05));
  transform: translateY(-1px);
}

.ceremony-metric-box .metric-box-label {
  display: flex;
  align-items: center;
  gap: 5px;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--solo-text-muted);
}

.ceremony-metric-box .metric-box-val {
  font-size: 20px;
  font-weight: 800;
  font-family: 'Outfit', sans-serif;
  font-variant-numeric: tabular-nums;
  line-height: 1.2;
}

.ceremony-metric-box .metric-box-val.is-income,
.ceremony-metric-box .metric-box-val.income {
  color: var(--solo-income);
}

.ceremony-metric-box .metric-box-val.is-expense,
.ceremony-metric-box .metric-box-val.expense {
  color: var(--solo-expense);
}

@media (max-width: 768px) {
  .ceremony-hero-card :deep(.n-card__content) {
    padding: 16px;
  }
  .ceremony-metrics-row {
    grid-template-columns: 1fr;
    gap: 12px;
  }
}

/* 三列动作卡网格 */
.ceremony-actions-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 14px;
}

@media (max-width: 960px) {
  .ceremony-actions-grid {
    grid-template-columns: 1fr;
  }
}

.ceremony-action-card {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  padding: 14px 16px;
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg, 12px);
  min-height: 160px;
  transition: all 0.2s ease;
}

.ceremony-action-card:hover {
  border-color: var(--solo-primary);
  box-shadow: 0 4px 14px rgba(0, 0, 0, 0.04);
}

.action-card-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
}

.action-card-title-group {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.action-card-icon {
  width: 32px;
  height: 32px;
  border-radius: 8px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 17px;
  flex-shrink: 0;
}

.action-card-icon.is-cfo {
  background: var(--solo-primary-glow, rgba(23, 71, 176, 0.08));
  color: var(--solo-primary);
}

.action-card-icon.is-tax {
  background: var(--solo-income-soft);
  color: var(--solo-income);
}

.action-card-icon.is-todo {
  background: var(--solo-warning-soft);
  color: var(--solo-warning);
}

.action-card-icon.is-done {
  background: var(--solo-income-soft);
  color: var(--solo-income);
}

.action-card-title {
  margin: 0;
  font-size: 14px;
  font-weight: 700;
  color: var(--solo-text-primary);
  line-height: 1.2;
}

.action-card-sub {
  display: block;
  font-size: 11px;
  color: var(--solo-text-muted);
  margin-top: 2px;
}

.action-card-body {
  flex: 1;
  display: flex;
  flex-direction: column;
  justify-content: center;
  margin-bottom: 10px;
  min-height: 44px;
}

.action-card-desc {
  margin: 0;
  font-size: 12.5px;
  color: var(--solo-text-secondary);
  line-height: 1.6;
}

.action-diagnosis-snippet {
  margin: 0;
  font-size: 12.5px;
  color: var(--solo-text-primary);
  line-height: 1.5;
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.action-urgent-tag {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  margin-top: 6px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--solo-expense);
}

.action-tax-target {
  font-size: 13px;
  color: var(--solo-text-primary);
  margin-bottom: 4px;
}

.action-card-loading {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  color: var(--solo-text-muted);
}

.todo-empty-hint {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: var(--solo-income);
}

.action-card-footer {
  border-top: 1px solid var(--solo-border-light);
  padding-top: 10px;
}

.action-card-buttons {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

/* 底部轻量辅助工具栏（右侧留白避让悬浮助手图标） */
.ceremony-footer-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 10px 76px 10px 4px;
  flex-wrap: wrap;
  gap: 12px;
}

@media (max-width: 768px) {
  .ceremony-footer-bar {
    padding: 10px 4px;
  }
}

.ceremony-footer-links {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12.5px;
}

.footer-link-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border: none;
  background: none;
  padding: 2px 4px;
  color: var(--solo-text-secondary);
  cursor: pointer;
  font-size: 12.5px;
  transition: color 0.15s ease;
}

.footer-link-btn:hover {
  color: var(--solo-primary);
  text-decoration: underline;
}

.footer-link-btn.is-warn:hover {
  color: var(--solo-warning);
}

.footer-link-divider {
  color: var(--solo-text-muted);
}

/* 诊断弹窗内容 */
.diagnosis-modal-content {
  font-size: 13.5px;
  line-height: 1.8;
  color: var(--solo-text-primary);
}

.diagnosis-modal-body {
  white-space: pre-wrap;
  text-align: justify;
}

.diagnosis-urgent-section {
  margin-top: 16px;
  padding: 10px 14px;
  background: var(--solo-expense-soft, rgba(189, 61, 61, 0.08));
  border: 1px solid rgba(189, 61, 61, 0.2);
  border-radius: 8px;
}

.urgent-title {
  font-weight: 700;
  color: var(--solo-expense);
  margin-bottom: 6px;
}

.diagnosis-urgent-section ul {
  margin: 0;
  padding-left: 20px;
  font-size: 12.5px;
  color: var(--solo-text-primary);
  line-height: 1.6;
}
.manual-dialog-header {
  display: flex;
  align-items: center;
  gap: 14px;
  margin-bottom: 18px;
}
.manual-dialog-icon {
  width: 44px;
  height: 44px;
  border-radius: 12px;
  background: rgba(99, 102, 241, 0.1);
  color: var(--solo-primary);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 22px;
  flex-shrink: 0;
}
.manual-dialog-title-wrap {
  flex: 1;
  min-width: 0;
}
.manual-dialog-close {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border: none;
  border-radius: 6px;
  background: transparent;
  color: var(--solo-text-muted);
  font-size: 18px;
  cursor: pointer;
  flex-shrink: 0;
  transition: background-color 0.15s, color 0.15s;
}
.manual-dialog-close:hover {
  background: var(--solo-bg-soft);
  color: var(--solo-text-primary);
}
.manual-dialog-title {
  font-size: 16px;
  font-weight: 700;
  color: var(--solo-text-primary);
}
.manual-dialog-subtitle {
  font-size: 12px;
  color: var(--solo-text-muted);
  margin-top: 2px;
}
.manual-stmt-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 14px;
  border-radius: 8px;
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border-light);
  margin-bottom: 14px;
}
.manual-stmt-banner-main {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
  flex: 1;
}
.manual-stmt-banner-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  color: var(--solo-text-primary);
  min-width: 0;
}
.manual-stmt-banner-meta {
  font-size: 11px;
  color: var(--solo-text-muted);
  font-variant-numeric: tabular-nums;
}
.manual-stmt-banner-amount {
  font-size: 16px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  flex-shrink: 0;
}
.manual-account-summary {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 7px 10px;
  border-radius: 6px;
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border-light);
  font-size: 12px;
  color: var(--solo-text-secondary);
}
.manual-account-summary-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.manual-account-plain-hint {
  font-size: 12px;
  line-height: 1.5;
  color: var(--solo-text-muted);
  padding: 2px 2px 0;
}
.manual-dialog :deep(.cat-select-tag) {
  width: 100%;
  min-width: 0;
}
.manual-dialog :deep(.cat-select-tag-value) {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
  min-width: 0;
}
.manual-dialog :deep(.cat-select-tag-label) {
  font-size: 13px;
  color: var(--solo-text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  min-width: 0;
}
.manual-dialog :deep(.cat-select-tag-code) {
  font-size: 12px;
  color: var(--solo-text-muted);
  flex-shrink: 0;
  white-space: nowrap;
}
.manual-dialog :deep(.cat-select-tag-search) {
  display: none;
  font-size: 13px;
  color: var(--solo-text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.manual-dialog :deep(.n-base-selection-placeholder .cat-select-tag-value) {
  display: none;
}
.manual-dialog :deep(.n-base-selection-placeholder .cat-select-tag-search) {
  display: block;
}
.manual-advanced-box {
  border-top: 1px solid var(--solo-border-light);
  padding-top: 8px;
}
.manual-partner-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border-light);
}
.manual-partner-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.manual-partner-loading {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--solo-text-muted);
}
.manual-partner-summary-line {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--solo-text-primary);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
}
.manual-partner-summary-line.is-warning {
  color: var(--solo-warning);
}
.manual-partner-extra-notes {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.manual-partner-lines {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding-top: 8px;
  border-top: 1px solid var(--solo-border-light);
}
.manual-advanced-toggle {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 0;
  border: none;
  background: transparent;
  color: var(--solo-text-muted);
  font-size: 12px;
  cursor: pointer;
}
.manual-advanced-toggle:hover {
  color: var(--solo-primary);
}
.manual-advanced-panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-top: 10px;
}
.manual-stmt-info {
  background: rgba(99, 102, 241, 0.03);
  border: 1px solid rgba(99, 102, 241, 0.1);
  border-radius: 8px;
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.manual-stmt-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}
.manual-stmt-label {
  font-size: 12px;
  color: var(--solo-text-muted);
  display: flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}
.manual-stmt-val {
  font-size: 13px;
  color: var(--solo-text-primary);
  font-weight: 500;
  text-align: right;
  word-break: break-all;
}
.manual-form {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.manual-form-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.manual-form-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--solo-text-secondary);
}
/* 委托研发境内/境外开关：label 常显（DESIGN_SYSTEM「label remains visible」） */
.overseas-toggle {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 8px;
  font-weight: 400;
  cursor: pointer;
}
.ai-draft-loading-hint {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 6px;
  margin-top: 6px;
  font-size: 11px;
  color: var(--solo-text-muted);
}

.ai-draft-spinner {
  display: inline-block;
  animation: ai-draft-spin 0.9s linear infinite;
  color: var(--solo-primary);
}

@keyframes ai-draft-spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
.manual-account-preview {
  font-size: 11.5px;
  color: var(--solo-text-muted);
  padding: 6px 10px;
  background: rgba(0,0,0,0.02);
  border-radius: 4px;
  border: 1px solid var(--solo-border);
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
}
.manual-dialog-actions {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  margin-top: 20px;
  padding-top: 16px;
  border-top: 1px solid var(--solo-border);
}
.pair-account-review {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  padding: 6px 8px;
  border-radius: 4px;
  background: rgba(16, 185, 129, 0.06);
  border: 1px solid rgba(16, 185, 129, 0.14);
  color: var(--solo-text-secondary);
  font-size: 11px;
  line-height: 1.35;
}
.pair-account-review.warning {
  background: rgba(245, 158, 11, 0.08);
  border-color: rgba(245, 158, 11, 0.24);
  color: var(--solo-warning);
}
.pair-account-label {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: var(--solo-text-muted);
  flex-shrink: 0;
}
.pair-account-review > span:last-child {
  min-width: 0;
  text-align: right;
  word-break: break-word;
}
.pair-actions {
  flex-wrap: wrap;
}
.recon-health-panel {
  margin: 0 0 16px;
  padding: 12px 14px;
  border-radius: 8px;
  border: 1px solid rgba(245, 158, 11, 0.22);
  background: rgba(245, 158, 11, 0.06);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.recon-health-panel.danger {
  border-color: rgba(239, 68, 68, 0.22);
  background: rgba(239, 68, 68, 0.06);
}
.recon-health-lead {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 240px;
}
.recon-health-lead i {
  font-size: 20px;
  color: var(--solo-warning);
}
.recon-health-panel.danger .recon-health-lead i {
  color: var(--solo-expense);
}
.recon-health-title {
  font-size: 13px;
  font-weight: 700;
  color: var(--solo-text-primary);
}
.recon-health-desc {
  margin-top: 2px;
  font-size: 12px;
  color: var(--solo-text-muted);
}
.recon-health-tags {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 6px;
  flex-wrap: wrap;
}
.closing-risk-lock {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  margin: 0 auto 14px;
  padding: 8px 12px;
  border-radius: 8px;
  border: 1px solid rgba(239, 68, 68, 0.22);
  background: rgba(239, 68, 68, 0.06);
  color: var(--solo-expense);
  font-size: 12px;
  font-weight: 600;
}

.readiness-overview {
  padding: 24px;
}

.readiness-heading,
.next-task,
.readiness-row {
  display: flex;
  align-items: center;
}

.readiness-heading {
  justify-content: space-between;
  gap: 24px;
  margin-bottom: 24px;
}

.eyebrow {
  margin: 0 0 6px;
  color: var(--solo-text-muted);
  font-size: 12px;
  font-weight: 600;
}

.readiness-heading h3,
.next-task h4 {
  margin: 0;
  color: var(--solo-text-primary);
}

.readiness-heading h3 {
  font-size: 24px;
  line-height: 1.3;
}

.readiness-count {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 8px 14px;
  border: 1px solid var(--solo-border);
  border-radius: 999px;
  background: var(--solo-warning-soft);
  color: var(--solo-warning);
  font-size: 13px;
  font-weight: 500;
  white-space: nowrap;
  flex-shrink: 0;
}

.readiness-count i {
  font-size: 15px;
}

.readiness-count strong {
  font-size: 15px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  margin: 0 2px;
}

.readiness-count.ready {
  border-color: rgba(18, 128, 92, 0.24);
  background: var(--solo-income-soft);
  color: var(--solo-income);
}

.next-task {
  gap: 16px;
  padding: 20px;
  border: 1px solid rgba(22, 93, 255, 0.24);
  border-radius: 12px;
  background: var(--solo-bg-blue-soft);
}

.next-task.ready-state {
  border-color: rgba(18, 128, 92, 0.24);
  background: var(--solo-income-soft);
}

.next-task-icon {
  display: grid;
  width: 40px;
  height: 40px;
  flex: 0 0 auto;
  place-items: center;
  border-radius: 50%;
  background: rgba(22, 93, 255, 0.12);
  color: var(--solo-primary);
  font-size: 20px;
}

.next-task-icon.blocked {
  background: var(--solo-warning-soft);
  color: var(--solo-warning);
}

.next-task-icon.complete {
  background: var(--solo-income-soft);
  color: var(--solo-income);
}

.next-task-copy {
  min-width: 0;
  flex: 1;
}

.next-task-copy p {
  margin: 6px 0 0;
  color: var(--solo-text-secondary);
  font-size: 14px;
}

.five-check-strip {
  margin: 0 0 20px;
}

.five-check-strip-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 8px;
}

.five-check-strip-head span {
  color: var(--solo-text-primary);
  font-size: 13px;
  font-weight: 600;
}

.five-check-strip-head small {
  color: var(--solo-text-muted);
  font-size: 12px;
}

.five-check-chips {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 8px;
}

.five-check-chip {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  padding: 10px 12px;
  border: 1px solid var(--solo-border);
  border-radius: 10px;
  background: var(--solo-bg-soft);
  transition: background-color 180ms ease, border-color 180ms ease;
}

.five-check-chip-icon {
  display: grid;
  width: 24px;
  height: 24px;
  flex: 0 0 auto;
  place-items: center;
  border-radius: 50%;
  background: var(--solo-bg-card);
  color: var(--solo-text-muted);
  font-size: 14px;
}

.five-check-chip-copy {
  min-width: 0;
}

.five-check-chip-copy strong,
.five-check-chip-copy small {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.five-check-chip-copy strong {
  color: var(--solo-text-primary);
  font-size: 13px;
  font-weight: 600;
}

.five-check-chip-copy small {
  margin-top: 1px;
  color: var(--solo-text-secondary);
  font-size: 12px;
}

.five-check-chip.complete {
  background: var(--solo-income-soft);
}

.five-check-chip.complete .five-check-chip-icon {
  color: var(--solo-income);
}

.five-check-chip.complete .five-check-chip-copy small {
  color: var(--solo-income);
}

.five-check-chip.blocked,
.five-check-chip.needs_review {
  background: var(--solo-warning-soft);
}

.five-check-chip.blocked .five-check-chip-icon,
.five-check-chip.needs_review .five-check-chip-icon {
  color: var(--solo-warning);
}

.five-check-chip.blocked .five-check-chip-copy small,
.five-check-chip.needs_review .five-check-chip-copy small {
  color: var(--solo-warning);
}

.five-check-chip.waiting-post {
  background: var(--solo-bg-soft);
  border-style: dashed;
}

.readiness-collapse-meta {
  font-size: 12px;
  color: var(--solo-text-muted);
}

@media (max-width: 900px) {
  .five-check-chips {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 520px) {
  .five-check-chips {
    grid-template-columns: 1fr;
  }
}

@media (prefers-reduced-motion: reduce) {
  .five-check-chip {
    transition: none;
  }
}

.readiness-list {
  margin-top: 20px;
  overflow: hidden;
  border: 1px solid var(--solo-border);
  border-radius: 12px;
}

.readiness-row {
  width: 100%;
  gap: 12px;
  padding: 14px 16px;
  border: 0;
  border-bottom: 1px solid var(--solo-border-light);
  background: var(--solo-bg-card);
  color: var(--solo-text-primary);
  font: inherit;
  text-align: left;
}

.readiness-row:last-child {
  border-bottom: 0;
}

.readiness-row:not(:disabled) {
  cursor: pointer;
}

.readiness-row:not(:disabled):hover {
  background: var(--solo-bg-soft);
}

.readiness-row:focus-visible,
.detail-workflow-link:focus-visible {
  outline: 2px solid var(--solo-primary);
  outline-offset: -2px;
}

.readiness-row:disabled {
  cursor: default;
}

.readiness-row-icon {
  display: grid;
  width: 28px;
  height: 28px;
  flex: 0 0 auto;
  place-items: center;
  border-radius: 50%;
  background: var(--solo-bg-soft);
  color: var(--solo-text-muted);
}

.readiness-row.complete .readiness-row-icon {
  background: var(--solo-income-soft);
  color: var(--solo-income);
}

.readiness-row.blocked .readiness-row-icon {
  background: var(--solo-warning-soft);
  color: var(--solo-warning);
}

.readiness-row-copy {
  min-width: 0;
  flex: 1;
}

.readiness-row-copy strong,
.readiness-row-copy small {
  display: block;
}

.readiness-row-copy small {
  margin-top: 3px;
  color: var(--solo-text-secondary);
  font-size: 12px;
}

.readiness-row-status {
  color: var(--solo-text-secondary);
  font-size: 12px;
  font-weight: 600;
}

.readiness-row.complete .readiness-row-status {
  color: var(--solo-income);
}

.readiness-row.blocked .readiness-row-status {
  color: var(--solo-warning);
}

.detail-workflow-link {
  margin-top: 16px;
}

.readiness-empty {
  padding: 20px;
  color: var(--solo-text-secondary);
  text-align: center;
}

.cfo-diagnosis-card {
  border: 1px solid rgba(22, 93, 255, 0.18);
  background: var(--solo-bg-card);
}

@media (max-width: 720px) {
  .readiness-overview {
    padding: 16px;
  }

  .readiness-heading,
  .next-task {
    align-items: flex-start;
    flex-direction: column;
  }

  .readiness-count {
    align-self: flex-start;
  }

  .next-task .n-button {
    width: 100%;
  }
}

/* Zero-record month banner */
.zero-record-card {
  padding: 16px 18px;
  background: var(--solo-bg-blue-soft, #f0f7ff);
  border: 1px dashed var(--solo-primary-light, #93c5fd);
  border-radius: var(--solo-radius, 8px);
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.zero-record-head {
  display: flex;
  align-items: flex-start;
  gap: 12px;
}
.zero-record-icon {
  font-size: 22px;
  color: var(--solo-primary, #1747b0);
  flex-shrink: 0;
  margin-top: 2px;
}
.zero-record-text h4 {
  margin: 0;
  font-size: 14px;
  font-weight: 650;
  color: var(--solo-text-primary);
}
.zero-record-text p {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--solo-text-secondary);
  line-height: 1.5;
}
.zero-record-actions {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  padding-top: 10px;
  border-top: 1px dashed rgba(99, 102, 241, 0.15);
}
.zero-record-confirm {
  margin-left: auto;
}
.readiness-count.zero {
  border-color: var(--solo-border);
  background: var(--solo-bg-soft);
  color: var(--solo-text-muted);
}
@media (max-width: 768px) {
  .zero-record-confirm {
    margin-left: 0;
    width: 100%;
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



/* Bank Feed Categorization Workbench (Step 4) */
.feed-summary-hero {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 16px;
  border-radius: var(--solo-radius-lg, 12px);
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border-light);
  margin-bottom: 14px;
}

.feed-hero-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.feed-hero-progress {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--solo-text-secondary);
  flex-wrap: wrap;
}

.feed-hero-bottom {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding-top: 10px;
  border-top: 1px solid var(--solo-border-light);
}

.feed-hero-controls {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
  margin-left: auto;
}

.hero-progress-ratio strong {
  color: var(--solo-primary);
  font-variant-numeric: tabular-nums;
}

.hero-progress-sep {
  color: var(--solo-text-muted);
}

.hero-progress-pending {
  color: var(--solo-text-primary);
  font-weight: 600;
}

.hero-unposted-warn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  font-size: 11px;
  color: var(--solo-warning);
  background: var(--solo-warning-bg);
  padding: 1px 6px;
  border-radius: 4px;
}

.hero-progress-track {
  width: 96px;
  height: 6px;
  border-radius: 999px;
  background: var(--solo-border-light);
  overflow: hidden;
  flex-shrink: 0;
}

.hero-progress-fill {
  height: 100%;
  border-radius: 999px;
  background: var(--solo-income);
  transition: width 0.25s ease;
}

.feed-hero-stat-circle {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  width: 58px;
  height: 58px;
  border-radius: 50%;
  background: var(--solo-bg-card);
  border: 2px solid var(--solo-primary);
  box-shadow: 0 2px 8px rgba(99, 102, 241, 0.15);
}

.feed-hero-stat-circle .stat-number {
  font-size: 14px;
  font-weight: 700;
  color: var(--solo-primary);
  line-height: 1.1;
}

.feed-hero-stat-circle .stat-label {
  font-size: 9px;
  color: var(--solo-text-muted);
  transform: scale(0.9);
}

.feed-hero-metrics {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
}

.metric-pill {
  padding: 6px 12px;
  border-radius: 8px;
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border-light);
  font-size: 12px;
  color: var(--solo-text-secondary);
}

.metric-pill.success {
  background: rgba(16, 185, 129, 0.08);
  border-color: rgba(16, 185, 129, 0.25);
  color: var(--solo-income);
}

.metric-pill.warning {
  background: rgba(245, 158, 11, 0.08);
  border-color: rgba(245, 158, 11, 0.25);
  color: #a05c10;
}

.feed-section-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 14px;
}

.feed-hero-done-wrap {
  display: inline-flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.feed-hero-done-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--solo-income);
  font-weight: 600;
  font-size: 13.5px;
}

.feed-hero-done-badge i {
  font-size: 18px;
}

.feed-empty-box {
  padding: 40px 24px;
  text-align: center;
  background: rgba(16, 185, 129, 0.02);
  border: 1px dashed rgba(16, 185, 129, 0.2);
  border-radius: 12px;
}

.step-nav-footer {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-top: 12px;
  padding-right: 76px;
}

@media (max-width: 768px) {
  .step-nav-footer {
    padding-right: 0;
  }
}

.feed-empty-icon {
  font-size: 40px;
  color: var(--solo-income);
}

.feed-card-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.feed-group-divider {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 6px 12px;
  border-radius: 6px;
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border-light);
  font-size: 12px;
  font-weight: 600;
  color: var(--solo-text-primary);
  margin-top: 4px;
}

.feed-group-divider:first-child {
  margin-top: 0;
}

.feed-group-divider.ready {
  border-left: 3px solid var(--solo-primary);
}

.feed-group-divider.attention {
  border-left: 3px solid var(--solo-warning);
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
}

.feed-group-sub {
  font-size: 11px;
  font-weight: 400;
  color: var(--solo-text-muted);
}

.recent-confirm-undo-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 8px 14px;
  margin-bottom: 10px;
  border-radius: 8px;
  background: var(--solo-income-bg);
  border: 1px solid var(--solo-border-light);
}

.recent-confirm-undo-text {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  font-weight: 500;
  color: var(--solo-text-primary);
}

.recent-confirm-undo-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.recent-confirm-dismiss {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border: none;
  background: transparent;
  color: var(--solo-text-muted);
  cursor: pointer;
  border-radius: 4px;
}

.recent-confirm-dismiss:hover {
  background: var(--solo-bg-soft);
  color: var(--solo-text-primary);
}

/* 商业化紧凑型对账行 (Compact Reconcile Row) */
.reconcile-row {
  /* 两行布局：第一行事实（勾选/摘要/金额），第二行决策（建议分类+操作） */
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 6px;
  padding: 8px 14px;
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border-light);
  border-radius: 8px;
  transition: all 0.2s ease;
}

.reconcile-row-detail {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  /* 与第一行摘要文本对齐（跳过勾选框宽度） */
  padding-left: 30px;
}

.reconcile-row-detail.no-checkbox {
  padding-left: 0;
}

.reconcile-row:hover {
  border-color: rgba(99, 102, 241, 0.3);
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.04);
}

.reconcile-row.high-conf {
  border-left: 3px solid var(--solo-primary);
}

.reconcile-row.needs-attention {
  border-left: 3px solid var(--solo-warning);
  background: var(--solo-warning-bg);
}

.tier-filter-pills {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.tier-pill {
  padding: 2px 10px;
  font-size: 12px;
  border-radius: 999px;
  border: 1px solid var(--solo-border-light);
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
  cursor: pointer;
  transition: all 0.15s ease;
}

.tier-pill.active {
  background: var(--solo-info-bg);
  border-color: var(--solo-primary);
  color: var(--solo-primary);
  font-weight: 600;
}

.tier-pill.attention {
  color: var(--solo-warning);
  background: var(--solo-warning-bg);
}

.tier-pill.attention.active {
  border-color: var(--solo-warning);
  font-weight: 600;
}

.reconcile-cell-fact {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  min-width: 0;
}

.fact-lead {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: 1;
  min-width: 0;
}

.fact-meta {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
}

.fact-channel {
  font-size: 11px;
  color: var(--solo-text-muted);
  background: var(--solo-bg-soft);
  padding: 1px 6px;
  border-radius: 4px;
  flex-shrink: 0;
}

.fact-date {
  font-size: 12px;
  color: var(--solo-text-muted);
  font-variant-numeric: tabular-nums;
  flex-shrink: 0;
}

.fact-desc {
  font-size: 13px;
  font-weight: 600;
  color: var(--solo-text-primary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.fact-party {
  font-weight: 600;
  color: var(--solo-text-primary);
}

.fact-sep {
  margin: 0 5px;
  color: var(--solo-text-muted);
  font-weight: 400;
}

.fact-summary {
  font-weight: 400;
  color: var(--solo-text-secondary);
}

.fact-amount {
  font-size: 15px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  flex-shrink: 0;
  min-width: 80px;
  text-align: right;
}

.reconcile-cell-plan {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  row-gap: 4px;
  flex: 1;
  min-width: 0;
}

.plan-badge {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  row-gap: 4px;
  padding: 3px 8px;
  border-radius: 4px;
  font-size: 12px;
  max-width: 100%;
  min-width: 0;
}

.plan-badge.standard {
  background: rgba(99, 102, 241, 0.06);
  border: 1px solid rgba(99, 102, 241, 0.16);
  color: var(--solo-text-primary);
}

.plan-badge.match {
  background: rgba(16, 185, 129, 0.06);
  border: 1px solid rgba(16, 185, 129, 0.2);
  color: var(--solo-text-primary);
}

.plan-badge.fallback {
  background: rgba(0, 0, 0, 0.02);
  border: 1px dashed var(--solo-border-light);
  color: var(--solo-text-muted);
}

.plan-badge.none {
  background: rgba(0, 0, 0, 0.02);
  border: 1px dashed var(--solo-border-light);
  color: var(--solo-text-muted);
}

.plan-label {
  color: var(--solo-text-muted);
  font-size: 11px;
  flex-shrink: 0;
  white-space: nowrap;
}

.multi-match-chips {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.multi-match-more {
  font-size: 11px;
  color: var(--solo-text-muted);
}

.matched-pending-hint {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 14px;
  padding: 8px 12px;
  font-size: 12px;
  color: var(--solo-text-muted);
  background: var(--solo-bg-soft);
  border: 1px dashed var(--solo-border-light);
  border-radius: var(--solo-radius-sm);
}

.plan-category {
  font-weight: 600;
  color: var(--solo-text-primary);
  font-size: 12px;
  white-space: nowrap;
}

.plan-account-preview {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  color: var(--solo-text-muted);
  font-size: 11px;
  flex-shrink: 0;
  white-space: nowrap;
}

.plan-ambiguity-stack {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.plan-alternatives {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.plan-plain-hint {
  font-size: 11px;
  line-height: 1.45;
  color: var(--solo-text-muted);
}

.plan-advance-payable {
  display: flex;
  align-items: flex-start;
  gap: 5px;
  margin-top: 6px;
  padding: 5px 9px;
  border-radius: 8px;
  background: var(--solo-info-bg);
  color: var(--solo-text-secondary);
  font-size: 11px;
  line-height: 1.45;
}

.plan-advance-payable i {
  color: var(--solo-info);
  font-size: 13px;
  line-height: 1.35;
  flex-shrink: 0;
}

.plan-advance-payable.is-warn {
  background: var(--solo-warning-bg);
  color: var(--solo-text-primary);
}

.plan-advance-payable.is-warn i {
  color: var(--solo-warning);
}

.plan-inline-link {
  margin-left: 6px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--solo-primary);
  font-size: inherit;
  font-weight: 600;
  text-decoration: underline;
  cursor: pointer;
}

.plan-alt-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 9px;
  border-radius: 10px;
  border: 1px solid var(--solo-border-light);
  background: #fff;
  color: var(--solo-text-secondary);
  font-size: 12px;
  line-height: 18px;
  cursor: pointer;
  transition: border-color 0.15s, color 0.15s, background 0.15s;
}

.plan-alt-chip:hover {
  border-color: var(--solo-primary);
  color: var(--solo-primary);
}

.plan-alt-chip.selected {
  border-color: var(--solo-primary);
  color: var(--solo-primary);
  background: rgba(23, 71, 176, 0.07);
  font-weight: 600;
}

.plan-alt-account {
  color: var(--solo-text-muted);
  font-size: 11px;
  font-weight: 400;
}

.plan-reason-hint {
  display: inline-flex;
  align-items: center;
  color: var(--solo-text-muted);
  font-size: 13px;
  cursor: help;
  padding: 0 2px;
}

.plan-reason-hint:hover {
  color: var(--solo-primary);
}

.plan-ask-ai {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 1px 8px;
  border-radius: 10px;
  border: 1px dashed var(--solo-border-light);
  background: transparent;
  color: var(--solo-text-muted);
  font-size: 11px;
  line-height: 18px;
  cursor: pointer;
  transition: border-color 0.15s, color 0.15s;
}

.plan-ask-ai:hover {
  border-color: var(--solo-primary);
  color: var(--solo-primary);
}


.batch-post-confirm {
  /* 裸 NModal 不带卡片样式，必须自带底色，否则页面内容透出 */
  background: var(--solo-bg-card);
  border-radius: 12px;
  padding: 16px 20px;
  box-shadow: 0 20px 60px rgba(0, 0, 0, 0.18);
}

.batch-post-confirm-header {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}

.batch-post-confirm-header i {
  color: var(--solo-primary);
  font-size: 18px;
}

.batch-post-confirm-header h3 {
  font-size: 16px;
  font-weight: 600;
  color: var(--solo-text-primary);
  margin: 0;
}

.batch-post-confirm-tip {
  font-size: 12px;
  line-height: 1.6;
  color: var(--solo-text-secondary);
  background: var(--solo-info-bg);
  border: 1px solid var(--solo-border-light);
  border-radius: 8px;
  padding: 8px 10px;
  margin-bottom: 10px;
}

.batch-post-confirm-tip strong {
  color: var(--solo-primary);
  font-weight: 600;
}

.batch-post-metrics-strip {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
  margin-bottom: 6px;
}

.batch-post-metric-card {
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border-light);
  border-radius: 8px;
  padding: 8px 10px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.batch-post-metric-label {
  font-size: 11px;
  color: var(--solo-text-muted);
}

.batch-post-metric-val {
  font-size: 14px;
  font-weight: 600;
  color: var(--solo-text-primary);
  font-variant-numeric: tabular-nums;
}

.batch-post-metric-val.income {
  color: var(--solo-income);
}

.batch-post-metric-val.expense {
  color: var(--solo-expense);
}

.batch-post-metrics-note {
  font-size: 11px;
  color: var(--solo-text-muted);
  margin-bottom: 8px;
  padding: 0 2px;
}

.batch-post-endorsements {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 10px;
}

.batch-post-endorsement-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 500;
}

.batch-post-endorsement-pill.is-ok {
  background: var(--solo-income-bg);
  color: var(--solo-income);
}

.batch-post-endorsement-pill.is-warn {
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
}

.batch-post-group-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 11px;
  font-weight: 600;
  padding: 4px 2px 2px;
}

.batch-post-group-head.is-attention {
  color: var(--solo-warning);
}

.batch-post-group-head.is-attention small {
  font-weight: 400;
  color: var(--solo-text-muted);
}

.batch-post-group-head.is-verified {
  color: var(--solo-text-secondary);
  margin-top: 2px;
}

.batch-post-toggle-btn {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  border: 0;
  background: transparent;
  padding: 2px 4px;
  font-size: 11px;
  color: var(--solo-primary);
  cursor: pointer;
}

.batch-post-confirm-row.is-attention {
  border-color: var(--solo-warning-bg);
  background: var(--solo-bg-card);
}

.batch-post-attention-badge {
  font-size: 11px;
  font-weight: 500;
  color: var(--solo-warning);
  background: var(--solo-warning-bg);
  padding: 1px 6px;
  border-radius: 4px;
  flex-shrink: 0;
}

.batch-post-confirm-summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  color: var(--solo-text-muted);
  margin-bottom: 8px;
  padding: 0 2px;
}

.batch-post-confirm-list {
  max-height: 380px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-bottom: 12px;
}

.batch-post-confirm-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 12px;
  border: 1px solid var(--solo-border-light);
  border-radius: 8px;
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.batch-post-confirm-row:hover {
  border-color: var(--solo-primary);
  background: var(--solo-bg-soft);
}

.batch-post-confirm-main {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.batch-post-confirm-title-line {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.batch-post-confirm-date {
  font-size: 11px;
  color: var(--solo-text-muted);
  background: var(--solo-bg-soft);
  padding: 1px 6px;
  border-radius: 4px;
  font-variant-numeric: tabular-nums;
  flex-shrink: 0;
}

.batch-post-confirm-title {
  font-size: 13px;
  font-weight: 500;
  color: var(--solo-text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.batch-post-confirm-cat {
  font-size: 11px;
  color: var(--solo-text-secondary);
}

.batch-post-confirm-cat em {
  font-style: normal;
}

.batch-post-confirm-right {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.batch-post-confirm-amt {
  font-size: 13px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  flex-shrink: 0;
}

.batch-post-row-arrow {
  color: var(--solo-text-muted);
  font-size: 15px;
}

.batch-post-confirm-footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

.walkthrough-progress {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 8px 12px;
  background: var(--solo-info-bg);
  border: 1px solid rgba(23, 71, 176, 0.18);
  border-radius: 8px;
  font-size: 12px;
  color: var(--solo-primary);
  font-weight: 500;
  margin-bottom: 10px;
}

.walkthrough-progress-hint {
  margin-left: auto;
  font-size: 11px;
  font-weight: 400;
  color: var(--solo-text-secondary);
}

.bank-balance-line {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 4px 0;
  font-size: 13px;
}

.bank-balance-line span {
  color: var(--solo-text-secondary);
}

.bank-balance-line b {
  font-weight: 600;
  color: var(--solo-text-primary);
  font-family: monospace;
}

.bank-balance-warn {
  margin-top: 8px;
  padding: 8px 10px;
  background: rgba(250, 173, 20, 0.08);
  border: 1px solid rgba(250, 173, 20, 0.3);
  border-radius: 8px;
  font-size: 12px;
  color: var(--solo-warning);
  line-height: 1.5;
}

.plan-evidence-pill {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 4px;
  cursor: help;
  user-select: none;
  white-space: nowrap;
}

.plan-evidence-pill.verified {
  background: var(--solo-info-bg);
  color: var(--solo-primary);
}

.plan-evidence-pill.memory-rule {
  background: var(--solo-income-bg);
  color: var(--solo-income);
}

.plan-evidence-pill.attention {
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
}

.plan-evidence-pill.fallback {
  background: rgba(0, 0, 0, 0.04);
  color: var(--solo-text-muted);
}

.reconcile-cell-action {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  flex-shrink: 0;
}

.reconcile-category-select {
  width: 108px;
}

.reconcile-category-select :deep(.n-base-selection) {
  --n-color: transparent;
  --n-border: 1px solid transparent;
  --n-border-hover: 1px solid var(--solo-border-light);
  --n-placeholder-color: var(--solo-text-muted);
}

.reconcile-row:hover .reconcile-category-select :deep(.n-base-selection) {
  --n-color: var(--solo-bg-soft);
  --n-border: 1px solid var(--solo-border-light);
}

.reconcile-detail-btn {
  color: var(--solo-text-muted);
  font-size: 12px;
}

.reconcile-modify-btn {
  color: var(--solo-text-secondary);
  font-size: 12px;
}

.reconcile-primary-btn {
  min-width: 96px;
}

.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}

@media (max-width: 1100px) {
  .reconcile-row-detail {
    flex-direction: column;
    align-items: stretch;
    gap: 8px;
  }

  .reconcile-cell-plan {
    width: 100%;
  }

  .reconcile-cell-action {
    width: 100%;
    justify-content: flex-start;
    flex-wrap: wrap;
  }

  .reconcile-category-select {
    flex: 1 1 180px;
    width: auto;
    max-width: 240px;
  }
}

@media (max-width: 640px) {
  .reconcile-row-detail {
    padding-left: 0;
  }

  .reconcile-category-select {
    flex-basis: 100%;
    max-width: none;
  }
}

/* 旧卡片样式向下兼容 */
.feed-card {
  padding: 14px 18px;
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border-light);
  border-radius: 8px;
  transition: all 0.2s ease;
}

.feed-card:hover {
  border-color: rgba(99, 102, 241, 0.3);
  box-shadow: 0 4px 12px rgba(0, 0, 0, 0.04);
}

.feed-card.high-conf {
  border-left: 4px solid var(--solo-primary);
}

.feed-card-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.feed-card-lead {
  display: flex;
  align-items: center;
  gap: 10px;
  flex: 1;
  min-width: 240px;
}

.feed-card-date {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.feed-card-title {
  font-weight: 600;
  font-size: 14px;
  color: var(--solo-text-primary);
}

.feed-card-amount {
  font-size: 16px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}

.feed-card-recommendation {
  margin-top: 10px;
}

.feed-rec-badge {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 8px 12px;
  border-radius: 8px;
  font-size: 12px;
}

.feed-rec-badge.ai {
  background: rgba(99, 102, 241, 0.05);
  border: 1px solid rgba(99, 102, 241, 0.18);
  color: var(--solo-text-primary);
}

/* 兜底草稿（AI 没判出来）：灰底虚线，不冒充建议 */
.feed-rec-badge.fallback {
  background: rgba(0, 0, 0, 0.02);
  border: 1px dashed var(--solo-border-light);
  color: var(--solo-text-muted);
}

.feed-rec-badge.match {
  background: rgba(16, 185, 129, 0.06);
  border: 1px solid rgba(16, 185, 129, 0.2);
  color: var(--solo-text-primary);
}

/* 匹配凭证标题：点击可打开凭证详情 */
.feed-rec-link {
  font-size: 12px;
  padding: 0;
  height: auto;
}
.feed-rec-link:hover strong {
  text-decoration: underline;
}

.feed-rec-badge.none {
  background: rgba(0, 0, 0, 0.02);
  border: 1px dashed var(--solo-border-light);
  color: var(--solo-text-muted);
}

.feed-card-footer {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--solo-border-light);
  flex-wrap: wrap;
}

.feed-quick-select-wrap {
  display: flex;
  align-items: center;
  gap: 8px;
}

.feed-select-label {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.feed-completed-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.feed-completed-item {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 8px 12px;
  background: rgba(0, 0, 0, 0.02);
  border-radius: 4px;
}

.ellipsis {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 老板往来小账本汇总卡片交互 (方案 B) */
.boss-ledger-summary-bar {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 12px;
  margin-bottom: 18px;
}

.boss-ledger-card {
  background: var(--solo-card-bg, #fff);
  border: 1px solid var(--solo-border, #e5e7eb);
  border-radius: 10px;
  padding: 12px 16px;
  transition: all 0.2s ease;
  position: relative;
}

.boss-ledger-card.clickable {
  cursor: pointer;
}

.boss-ledger-card.clickable:hover {
  border-color: var(--solo-primary, #1677ff);
  box-shadow: 0 4px 12px rgba(0, 0, 0, 0.06);
  transform: translateY(-1px);
}

.boss-ledger-card-header {
  font-size: 12px;
  color: var(--solo-text-muted);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 4px;
}

.boss-ledger-card-title {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.boss-ledger-card-link {
  font-size: 12px;
  color: var(--solo-primary, #1677ff);
  display: inline-flex;
  align-items: center;
  gap: 2px;
  font-weight: 500;
  opacity: 0.85;
}

.boss-ledger-card.clickable:hover .boss-ledger-card-link {
  opacity: 1;
}

.boss-ledger-card-amount {
  font-size: 18px;
  font-weight: 700;
  color: var(--solo-text-primary);
  margin-top: 4px;
}

.boss-ledger-card-meta {
  font-size: 11px;
  color: var(--solo-text-muted);
  margin-top: 2px;
  line-height: 1.4;
}

/* 往来账本抽屉样式 */
.boss-ledger-drawer-content {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.boss-ledger-drawer-banner {
  background: var(--solo-bg-subtle, #f9fafb);
  border: 1px solid var(--solo-border, #e5e7eb);
  border-radius: 8px;
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.boss-ledger-drawer-amount-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.drawer-amount-label {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.drawer-amount-value {
  font-size: 22px;
  font-weight: 700;
  margin-top: 2px;
}

.drawer-breakdown-row {
  font-size: 13px;
  color: var(--solo-text-secondary);
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  background: rgba(0, 0, 0, 0.03);
  border-radius: 6px;
}

.breakdown-divider {
  color: var(--solo-text-muted);
}

.drawer-tip-box {
  font-size: 12px;
  color: var(--solo-text-muted);
  line-height: 1.5;
  display: flex;
  align-items: flex-start;
  gap: 6px;
}

.drawer-tip-box i {
  font-size: 14px;
  color: var(--solo-primary);
  margin-top: 2px;
  flex-shrink: 0;
}

.boss-ledger-drawer-list-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 13px;
  font-weight: 600;
  color: var(--solo-text-primary);
  padding: 0 2px;
}

.boss-ledger-drawer-entries {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.drawer-entry-card {
  background: var(--solo-card-bg, #fff);
  border: 1px solid var(--solo-border, #e5e7eb);
  border-radius: 8px;
  padding: 12px 14px;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  transition: border-color 0.15s ease;
}

.drawer-entry-card:hover {
  border-color: var(--solo-border-hover, #cbd5e1);
}

.drawer-entry-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.drawer-entry-header-line {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.drawer-entry-date {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.drawer-entry-title {
  font-size: 13px;
  color: var(--solo-text-primary);
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.drawer-entry-meta-line {
  font-size: 12px;
  color: var(--solo-text-muted);
  display: flex;
  align-items: center;
  gap: 4px;
}

.drawer-entry-explanation {
  color: var(--solo-primary);
  font-weight: 500;
}

.drawer-entry-side {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 6px;
  flex-shrink: 0;
}

.drawer-entry-amount {
  font-size: 15px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}

.drawer-entry-amount.income {
  color: var(--solo-income, #16a34a);
}

.drawer-entry-amount.expense {
  color: var(--solo-text-primary, #111827);
}

.drawer-entry-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}

.opening-locked-slot {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: 88px;
  padding: 12px 16px;
  border: 1px dashed var(--solo-border);
  border-radius: var(--solo-radius);
  background: var(--solo-bg-soft);
  color: var(--solo-text-muted);
  font-size: 13px;
}

.bank-upload-summary-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding: 10px 12px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius);
  background: var(--solo-income-bg);
}

.bank-upload-summary-bar.is-warn {
  background: var(--solo-warning-bg);
}

.bank-upload-summary-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 10px;
  min-width: 0;
}

.bank-upload-summary-icon {
  font-size: 15px;
  color: var(--solo-income);
  flex-shrink: 0;
}

.bank-upload-summary-bar.is-warn .bank-upload-summary-icon {
  color: var(--solo-warning);
}

.bank-upload-summary-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--solo-text-primary);
}

.bank-upload-summary-stats {
  font-size: 12px;
  color: var(--solo-text-secondary);
  font-variant-numeric: tabular-nums;
}

.bank-upload-summary-stats .stat-income {
  color: var(--solo-income);
}

.bank-upload-summary-stats .stat-expense {
  color: var(--solo-expense);
}

.bank-upload-summary-stats .stat-warn {
  color: var(--solo-warning);
}

.bank-upload-summary-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}

.bank-upload-modal-summary {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
  font-size: 13px;
  font-weight: 600;
  color: var(--solo-text-primary);
}

.pending-batch-toolbar {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-bottom: 12px;
  padding: 10px 14px;
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius);
}

.pending-batch-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
}

.pending-batch-select-label {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--solo-text-primary);
}

.pending-batch-filters {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.pending-batch-actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 12px;
  padding-top: 8px;
  border-top: 1px solid var(--solo-border-light);
}

.pending-batch-summary {
  font-size: 12.5px;
  color: var(--solo-text-secondary);
  font-variant-numeric: tabular-nums;
}

.pending-batch-chips {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.edit-voucher-payer-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: nowrap;
  gap: 10px;
  margin-bottom: 6px;
}

.edit-voucher-payer-head .manual-form-label {
  flex-shrink: 0;
  white-space: nowrap;
}

.edit-voucher-payer-inline {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  text-align: right;
  font-size: 12px;
  color: var(--solo-text-muted);
}

.closing-bank-account-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}

.closing-bank-account-label {
  flex-shrink: 0;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--solo-text-secondary);
}

.closing-bank-accounts-breakdown {
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px dashed var(--solo-border-light);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.closing-bank-accounts-title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--solo-text-primary);
}

.closing-bank-acct-item {
  padding: 8px 10px;
  border-radius: var(--solo-radius-sm);
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border-light);
}

.closing-bank-acct-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 13px;
  color: var(--solo-text-primary);
}

.closing-bank-acct-nums {
  margin-top: 6px;
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  font-size: 12px;
  color: var(--solo-text-secondary);
  font-variant-numeric: tabular-nums;
}

.step1-doc-title-cell {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.step1-doc-type-tag {
  flex-shrink: 0;
}

.receipt-archive-na {
  color: var(--solo-text-muted);
  font-size: 12px;
}

</style>
