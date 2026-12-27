<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { ref, computed, onMounted, onBeforeUnmount, watch, nextTick } from 'vue'
import { useRouter } from 'vue-router'
import { accountingErrorText } from '@/utils/errors'
import {
  NButton, NTag, NSpace, useMessage, NInput, NSpin, NSelect, NModal, NFormItem,
  NAlert, NInputNumber, NSwitch, NPopconfirm, NPopover, NDrawer, NDrawerContent,
} from 'naive-ui'
import LegacyImportTab from './legacy-import.vue'
import TrialBalanceTable from '@/components/business/TrialBalanceTable.vue'
import FileDropzone from '@/components/business/FileDropzone.vue'
import OpeningHealthBaselineWorkpaper from '@/components/business/OpeningHealthBaselineWorkpaper.vue'
import OpeningHealthBaselineDrawer, {
  type OpeningHealthBaseline,
} from '@/components/business/OpeningHealthBaselineDrawer.vue'
import * as XLSX from 'xlsx'
import apiClient from '@/api/client'
import { getAuthMe, requestStepUp, updateCompany } from '@/api/auth'
import { getSetupReadiness } from '@/api/setup'
import { useAuthStore } from '@/stores/auth'
import { useWorkspaceViewStore } from '@/stores/workspaceView'
import { copyToClipboard } from '@/utils/clipboard'
import { reportErrorToast } from '@/utils/errorPresenter'
import { maskPhone } from '@/utils/verificationCode'
import { useVerificationCodeSender } from '@/composables/useVerificationCodeSender'
import { SoloFieldHelp } from '@/components/ui'
import {
  buildAgencyRequestCopy,
  buildOpeningBaselineFingerprint,
  buildOpeningNextStepPlan,
  clearOpeningBaselineExportReceipt,
  isTaxRegistrationDone,
  loadOpeningBaselineExportReceipt,
  requiresOpeningBaselineExport,
  saveOpeningBaselineExportReceipt,
  shouldShowOpeningBalanceRow,
  summarizeOpeningBalances,
  type AgencyRequestScene,
  type OpeningAccountScope,
  type OpeningBaselineExportFormat,
  type OpeningBaselineExportReceipt,
  type OpeningCompletionMode,
  type OpeningNextStepAction,
} from '@/utils/openingView'
import {
  exportOpeningTemplate,
  parseOpeningWorkbook,
  isProfitLossCode,
  suggestMappingTarget,
  checkOpeningPeriod,
  checkYtdProfitConsistency,
  describeExpectedPeriod,
  expectedOpeningPeriod,
  type DetectedBankAccount,
  type FixedAssetImportItem,
  type OpeningPeriodCheck,
  type ParseOpeningResult,
  type StatementPeriod,
  type UnmatchedOpeningRow,
} from '@/utils/openingBalanceImport'
import { loadOpeningMapping, saveOpeningMapping, pickConfirmedMappings } from '@/utils/openingMapping'
import { readWorkbookFromFile } from '@/utils/workbookFile'
import { companyInception, openingCutoffOptions, resolveOpeningPeriod } from '@/utils/openingPeriod'
import { mergeOpeningRows, mergeYtdRows } from '@/utils/openingMerge'
import { buildOpeningReconciliation } from '@/utils/openingReconciliation'
import {
  normalizeTrialBalanceRows,
  type TrialBalanceColumns,
  type TrialBalanceRow,
} from '@/utils/trialBalance'

interface BalanceItem {
  id?: string
  company_id?: string
  account_code: string
  account_name?: string
  debit_balance: number
  credit_balance: number
  partner_name?: string
  /** 原文件科目编码（1122001 这类），仅展示核对用 */
  originalCode?: string
  fiscal_year?: number
  voucherStatus?: string | null
  voucherRef?: string | null
}

type CategoryFilter = 'all' | 'asset' | 'liability' | 'equity'
type YtdCategoryFilter = 'all' | 'revenue' | 'expense'
type ActiveSheetTab = 'balance' | 'ytd'
type AuditToolsTab = 'trial' | 'reconcile'
type WizardStep = 1 | 2 | 3

const router = useRouter()
const message = useMessage()
const authStore = useAuthStore()
const viewStore = useWorkspaceViewStore()

const loading = ref(false)
const saving = ref(false)
const lockingWithPdf = ref(false)
const currentStep = ref<WizardStep>(1)
const manualEntryExpanded = ref(false)
const bossDetailsExpanded = ref(false)
const agencyCopyExpanded = ref(false)
const periodPopoverVisible = ref(false)
const accountScope = ref<OpeningAccountScope>('common')
const items = ref<BalanceItem[]>([])
const ytdItems = ref<BalanceItem[]>([])
// 年初（1 月 1 日）余额快照：只随导入更新、随保存落库，供报表「年初余额」列使用
const yearStartItems = ref<{ account_code: string; account_name?: string; partner_name?: string; debit_balance: number; credit_balance: number }[]>([])
// 全 0 的年初快照是「已知的 0」（当年成立），不能因为数组为空就当成未知
const yearStartSnapshotKnown = ref(false)
const fixedAssets = ref<FixedAssetImportItem[]>([])
const fiscalYear = ref(new Date().getFullYear())
const startMonth = ref('01')
const voucherNo = ref<string | null>(null)
const serverLocked = ref(false)

// 旧账导入入口先隐藏，等真实导出格式补齐后再开放
const mainTab = ref<'opening' | 'legacy'>('opening')

async function onLegacyImported() {
  mainTab.value = 'opening'
  await load()
  void refreshTaxRegistrationStatus()
  await checkPendingImportFromSession()
}

// 筛选与视图状态（主表最多 2 个 Tab：资产负债期初 / 损益本年累计）
const activeTab = ref<ActiveSheetTab>('balance')
const categoryFilter = ref<CategoryFilter>('all')
const ytdCategoryFilter = ref<YtdCategoryFilter>('all')
const searchQuery = ref('')
const onlyFilled = ref(false)

// 核对工具二级抽屉（收纳原表快照与期初对账，降低主流程干扰）
const auditToolsDrawerVisible = ref(false)
const auditToolsTab = ref<AuditToolsTab>('trial')

// 短信二次验证（仅用于冲销并重设期初）
const stepUpVisible = ref(false)
const resetReason = ref('期初余额核对重设')
const phone = ref('')
const boundPhone = computed(() => String(authStore.user?.phone || phone.value || '').trim())
const code = ref('')
const bizId = ref('')
const {
  loading: sendingCode,
  countdown: codeCountdown,
  send: sendCodeRequest,
} = useVerificationCodeSender()

// 只认 posted：冲销后的凭证是审计墓碑，页面必须解锁让用户重新导入
const isLocked = computed(() =>
  serverLocked.value || items.value.some(i => (i.voucherStatus || '') === 'posted')
)

const startPeriod = computed(() => `${fiscalYear.value}-${startMonth.value}`)
const startMonthNum = computed(() => parseInt(startMonth.value, 10) || 1)
const isMidYear = computed(() => startMonthNum.value > 1)
const periodDisplayLabel = computed(() =>
  startMonthNum.value === 1
    ? `${fiscalYear.value} 年 · 1 月启用（年初建账）`
    : `${fiscalYear.value} 年 · ${startMonthNum.value} 月启用（年中迁入）`,
)

const currentCompany = computed(
  () => authStore.companies.find((item) => item.company_id === authStore.currentCompanyId) ?? null,
)
const isMigrationCompany = computed(() => currentCompany.value?.onboardingType === 'migration')
const isSmallScaleTaxpayer = computed(
  () => (currentCompany.value?.taxpayerType || '小规模纳税人') !== '一般纳税人',
)
const switchingToZeroStart = ref(false)
const taxRegistrationDone = ref(false)
const completionMode = ref<OpeningCompletionMode>('posted')
const zeroStartCompleted = ref(false)

// 期初健康基线状态（锁前步骤 3 内联展示，锁后卡片 + 抽屉回溯）
const healthBaseline = ref<OpeningHealthBaseline | null>(null)
const previewBaseline = ref<OpeningHealthBaseline | null>(null)
const previewBaselineLoading = ref(false)
const previewBaselineError = ref(false)
const previewAiLoading = ref(false)
const baselineDrawerVisible = ref(false)
const inlineWorkpaperRef = ref<InstanceType<typeof OpeningHealthBaselineWorkpaper> | null>(null)
const baselineExportReceipt = ref<OpeningBaselineExportReceipt | null>(null)
let previewTimer: ReturnType<typeof setTimeout> | null = null
let previewSeq = 0

function focusTitlesOf(baseline: OpeningHealthBaseline | null): string[] {
  if (!baseline || baseline.status !== 'ready' || !Array.isArray(baseline.items)) return []
  return baseline.items
    .filter((item) => item.tier === 'focus')
    .slice(0, 2)
    .map((item) => (viewStore.isBoss ? item.bossTitle : item.accountingTitle))
    .filter(Boolean)
}

function baselineScoreToneOf(
  baseline: OpeningHealthBaseline | null,
): 'healthy' | 'info' | 'attention' | 'high' | 'neutral' {
  const level = baseline?.healthLevel
  if (level === 'CLEAN_START' || level === 'HEALTHY') return 'healthy'
  if (level === 'HEALTHY_WITH_FOCUS') return 'info'
  if (level === 'ATTENTION') return 'attention'
  if (level === 'HIGH_ATTENTION') return 'high'
  return 'neutral'
}

function baselineFocusLineOf(baseline: OpeningHealthBaseline | null): string {
  if (!baseline) return ''
  const titles = focusTitlesOf(baseline)
  if (titles.length === 0) return ''
  const extra = baseline.counts.focus > titles.length ? `等 ${baseline.counts.focus} 项` : ''
  return `${titles.join('、')}${extra}`
}

function clearPreviewBaseline() {
  if (previewTimer) {
    clearTimeout(previewTimer)
    previewTimer = null
  }
  previewSeq += 1
  previewBaseline.value = null
  previewBaselineLoading.value = false
  previewBaselineError.value = false
  previewAiLoading.value = false
}

async function fetchPreviewBaseline() {
  if (isLocked.value || !isBalanced.value || !authStore.currentCompanyId) {
    clearPreviewBaseline()
    return
  }
  const seq = ++previewSeq
  previewBaselineLoading.value = true
  previewBaselineError.value = false
  previewAiLoading.value = false
  const payload = {
    fiscal_year: fiscalYear.value,
    start_period: startPeriod.value,
    items: balanceItems.value
      .filter((i) => (Number(i.debit_balance) || 0) !== 0 || (Number(i.credit_balance) || 0) !== 0)
      .map((i) => ({
        account_code: i.account_code,
        account_name: i.account_name,
        debit_balance: Number(i.debit_balance) || 0,
        credit_balance: Number(i.credit_balance) || 0,
        partner_name: i.partner_name?.trim() || undefined,
      })),
    ytd_items: isMidYear.value
      ? ytdItems.value
          .filter((yi) => (Number(yi.debit_balance) || 0) !== 0 || (Number(yi.credit_balance) || 0) !== 0)
          .map((yi) => ({
            account_code: yi.account_code,
            account_name: yi.account_name,
            debit_balance: Number(yi.debit_balance) || 0,
            credit_balance: Number(yi.credit_balance) || 0,
          }))
      : undefined,
  }
  try {
    const res: any = await apiClient.post('/api/opening/health-baseline/preview', payload)
    if (seq !== previewSeq) return
    const nextBaseline = (res?.health_baseline as OpeningHealthBaseline | null) || null
    previewBaseline.value = nextBaseline
    previewBaselineLoading.value = false

    // 确定性结果秒出后，异步叠加 AI 语义深度复核（不阻塞页面与锁账）
    if (nextBaseline && nextBaseline.status === 'ready' && payload.items.length >= 3) {
      previewAiLoading.value = true
      try {
        const aiRes: any = await apiClient.post('/api/opening/health-baseline/preview', {
          ...payload,
          use_ai: true,
        })
        if (seq === previewSeq && aiRes?.health_baseline?.aiReview && previewBaseline.value) {
          previewBaseline.value = {
            ...previewBaseline.value,
            aiReview: aiRes.health_baseline.aiReview,
          }
        }
      } catch {
        // AI 深度复核失败静默降级，保留确定性体检结果
      } finally {
        if (seq === previewSeq) {
          previewAiLoading.value = false
        }
      }
    }
  } catch {
    if (seq === previewSeq) {
      previewBaselineError.value = true
    }
  } finally {
    if (seq === previewSeq) {
      previewBaselineLoading.value = false
    }
  }
}

function schedulePreviewBaseline() {
  if (isLocked.value || !isBalanced.value) {
    clearPreviewBaseline()
    return
  }
  if (previewTimer) clearTimeout(previewTimer)
  previewTimer = setTimeout(() => {
    previewTimer = null
    void fetchPreviewBaseline()
  }, 350)
}

const showCompletedState = computed(() => isLocked.value || zeroStartCompleted.value)
const hasOpeningPayroll = computed(() =>
  balanceItems.value.some(
    (i) =>
      (i.account_code.startsWith('2211') || i.account_code === '2221012') &&
      ((Number(i.debit_balance) || 0) > 0 || (Number(i.credit_balance) || 0) > 0),
  ),
)
const nextStepPlan = computed(() =>
  buildOpeningNextStepPlan({
    taxRegistrationDone: taxRegistrationDone.value,
    startPeriod: startPeriod.value,
    mode: isLocked.value ? 'posted' : completionMode.value,
    voucherNo: voucherNo.value,
    isBoss: viewStore.isBoss,
    hasOpeningPayroll: hasOpeningPayroll.value,
  }),
)

function goToSalarySetup() {
  void router.push('/mine/salary')
}

async function refreshTaxRegistrationStatus() {
  try {
    const readiness = await getSetupReadiness({
      view: viewStore.isBoss ? 'boss' : 'accounting',
    })
    taxRegistrationDone.value = isTaxRegistrationDone(readiness)
  } catch {
    // 就绪度拉取失败时不阻断期初主流程，默认保留税费种认定入口
  }
}

function handleNextStepAction(action: OpeningNextStepAction) {
  void router.push(action.to)
}

async function switchToZeroStart() {
  const cid = authStore.currentCompanyId
  if (!cid || switchingToZeroStart.value) return
  switchingToZeroStart.value = true
  try {
    await updateCompany(cid, {
      onboardingType: 'new',
      onboardingChangeReason: 'zero_opening_confirmed',
    })
    await Promise.all([
      authStore.fetchProfile().catch(() => {}),
      refreshTaxRegistrationStatus(),
    ])
    completionMode.value = 'zero_start'
    zeroStartCompleted.value = true
    message.success('已转为从零起账，现在可以导入业务数据或记账')
  } catch (e: unknown) {
    reportErrorToast(message, e, '切换建账方式失败')
  } finally {
    switchingToZeroStart.value = false
  }
}

watch(startMonth, (m) => {
  if (m === '01' && activeTab.value !== 'balance') {
    activeTab.value = 'balance'
  }
})

// 往来科目前缀白名单与后端 core/chart_policy.PARTNER_ACCOUNT_PREFIXES 同口径
const partnerAccountCodes = new Set([
  '1122', '1123', '2202', '2203', '1221', '2241', '3001',
])

// 贷方余额性质科目（备抵资产 + 负债 + 权益 + 收入类）
const creditNormalCodes = new Set([
  '1407', '1602', '1622', '1702',
  '5001', '5051', '5111', '5301', '5603005',
])

function isCreditNormal(code: string): boolean {
  if (creditNormalCodes.has(code)) return true
  if (code.startsWith('2') || code.startsWith('3') || code.startsWith('5301')) return true
  return false
}

function supportsPartner(code: string): boolean {
  const text = String(code || '').trim()
  if (!text) return false
  for (const prefix of partnerAccountCodes) {
    if (text.startsWith(prefix)) return true
  }
  return false
}

function isBalanceAccount(code: string): boolean {
  return !isProfitLossCode(code)
}

function getAccountCategory(code: string): CategoryFilter {
  if (code.startsWith('1') || code.startsWith('4')) return 'asset'
  if (code.startsWith('2')) return 'liability'
  if (code.startsWith('3')) return 'equity'
  return 'asset'
}

function getAccountCategoryLabel(code: string): string {
  if (code.startsWith('1')) return '资产'
  if (code.startsWith('2')) return '负债'
  if (code.startsWith('3')) return '权益'
  if (code.startsWith('4')) return '成本'
  if (isCreditNormal(code)) return '收入'
  return '费用'
}

const balanceItems = computed(() => items.value.filter(i => isBalanceAccount(i.account_code)))

const bossSummary = computed(() => summarizeOpeningBalances(balanceItems.value))

const currentBaselineFingerprint = computed(() =>
  buildOpeningBaselineFingerprint({
    fiscalYear: fiscalYear.value,
    startPeriod: startPeriod.value,
    items: balanceItems.value,
    ytdItems: isMidYear.value ? ytdItems.value : [],
  }),
)

const baselineExportRequired = computed(
  () => !isLocked.value && requiresOpeningBaselineExport(previewBaseline.value),
)

const baselineExportedForCurrent = computed(() =>
  Boolean(
    baselineExportReceipt.value
    && baselineExportReceipt.value.fingerprint === currentBaselineFingerprint.value,
  ),
)

watch(
  [() => authStore.currentCompanyId, fiscalYear, startPeriod, currentBaselineFingerprint],
  ([companyId, year, period, fingerprint]) => {
    baselineExportReceipt.value = loadOpeningBaselineExportReceipt(
      companyId,
      year,
      period,
      fingerprint,
    )
  },
  { immediate: true },
)

function handleBaselineExported(format: OpeningBaselineExportFormat) {
  if (isLocked.value) return
  const receipt: OpeningBaselineExportReceipt = {
    format,
    exportedAt: new Date().toISOString(),
    fingerprint: currentBaselineFingerprint.value,
    focusCount: previewBaseline.value?.counts?.focus || 0,
  }
  baselineExportReceipt.value = receipt
  saveOpeningBaselineExportReceipt(
    authStore.currentCompanyId,
    fiscalYear.value,
    startPeriod.value,
    receipt,
  )
}

const commonBalanceCount = computed(() =>
  balanceItems.value.filter((item) =>
    shouldShowOpeningBalanceRow(item, {
      scope: 'common',
      smallScaleTaxpayer: isSmallScaleTaxpayer.value,
      categoryResolver: getAccountCategory,
    }),
  ).length,
)

const filteredBalanceItems = computed(() => {
  return balanceItems.value.filter((item) =>
    shouldShowOpeningBalanceRow(item, {
      scope: accountScope.value,
      category: categoryFilter.value,
      onlyFilled: onlyFilled.value,
      query: searchQuery.value,
      smallScaleTaxpayer: isSmallScaleTaxpayer.value,
      categoryResolver: getAccountCategory,
    }),
  )
})

const filteredYtdItems = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  return ytdItems.value.filter(item => {
    const isRev = isCreditNormal(item.account_code)
    if (ytdCategoryFilter.value === 'revenue' && !isRev) return false
    if (ytdCategoryFilter.value === 'expense' && isRev) return false
    if (onlyFilled.value && item.debit_balance === 0 && item.credit_balance === 0) {
      return false
    }
    if (q) {
      const codeMatch = item.account_code.toLowerCase().includes(q)
      const nameMatch = (item.account_name || '').toLowerCase().includes(q)
      if (!codeMatch && !nameMatch) return false
    }
    return true
  })
})

const filledBalanceCount = computed(() =>
  balanceItems.value.filter(i => (i.debit_balance || 0) !== 0 || (i.credit_balance || 0) !== 0).length
)
const filledYtdCount = computed(() =>
  ytdItems.value.filter(i => (i.debit_balance || 0) !== 0 || (i.credit_balance || 0) !== 0).length
)

const totalDebit = computed(() =>
  Math.round(balanceItems.value.reduce((s, i) => s + (Number(i.debit_balance) || 0), 0) * 100) / 100
)
const totalCredit = computed(() =>
  Math.round(balanceItems.value.reduce((s, i) => s + (Number(i.credit_balance) || 0), 0) * 100) / 100
)
const balanceDiff = computed(() =>
  Math.round((totalDebit.value - totalCredit.value) * 100) / 100
)
const isBalanced = computed(() =>
  Math.abs(balanceDiff.value) <= 0.01 && totalDebit.value > 0
)

const ytdTotalDebit = computed(() =>
  Math.round(ytdItems.value.reduce((s, i) => s + (Number(i.debit_balance) || 0), 0) * 100) / 100
)
const ytdTotalCredit = computed(() =>
  Math.round(ytdItems.value.reduce((s, i) => s + (Number(i.credit_balance) || 0), 0) * 100) / 100
)
const ytdNetProfit = computed(() =>
  Math.round((ytdTotalCredit.value - ytdTotalDebit.value) * 100) / 100
)
const ytdProfitCheck = computed(() =>
  checkYtdProfitConsistency(balanceItems.value, ytdItems.value)
)
const hasOpeningYtdBlock = computed(() =>
  isMidYear.value
  && (
    unmatchedYtdRows.value.length > 0
    || (ytdProfitCheck.value.hasYtd && !ytdProfitCheck.value.consistent)
  )
)

// 老板模式：已平衡且无未匹配映射时，默认折叠明细表，先呈现 4 张经营汇总卡
const showBossSummaryCards = computed(() =>
  viewStore.isBoss
  && filledBalanceCount.value > 0
  && isBalanced.value
  && unmatchedRows.value.length === 0
)
const shouldShowLedgerTable = computed(() =>
  !showBossSummaryCards.value || bossDetailsExpanded.value
)

// 期初对账（只读，收纳在「核对工具」抽屉中）
const yearStartKnown = computed(() =>
  !isMidYear.value || yearStartSnapshotKnown.value || yearStartItems.value.length > 0,
)
const reconciliation = computed(() =>
  buildOpeningReconciliation(items.value, yearStartItems.value, {
    yearStartKnown: yearStartKnown.value,
  })
)
const hasAuditTools = computed(() =>
  activeTrialBalanceRows.value.length > 0
  || (reconciliation.value.rows.length > 0 && (isMidYear.value || yearStartItems.value.length > 0))
)
function openAuditTools(tab?: AuditToolsTab) {
  if (tab) {
    auditToolsTab.value = tab
  } else if (activeTrialBalanceRows.value.length > 0) {
    auditToolsTab.value = 'trial'
  } else {
    auditToolsTab.value = 'reconcile'
  }
  auditToolsDrawerVisible.value = true
}

function amountOrDash(val: number): string {
  return Math.abs(Number(val) || 0) < 0.005 ? '—' : formatCurrency(Number(val))
}

// 固定资产卡片对账监控
const fixedAssetCardCostTotal = computed(() =>
  Math.round(fixedAssets.value.reduce((s, a) => s + (Number(a.cost) || 0), 0) * 100) / 100
)
const fixedAssetCardDeprTotal = computed(() =>
  Math.round(fixedAssets.value.reduce((s, a) => s + (Number(a.accumulated_depreciation) || 0), 0) * 100) / 100
)
const acct1601Debit = computed(() => {
  const it = balanceItems.value.find(i => i.account_code === '1601')
  return Number(it?.debit_balance) || 0
})
const acct1602Credit = computed(() => {
  const it = balanceItems.value.find(i => i.account_code === '1602')
  return Number(it?.credit_balance) || 0
})
const fixedAssetCostMatched = computed(() =>
  acct1601Debit.value === 0 || Math.abs(fixedAssetCardCostTotal.value - acct1601Debit.value) <= 0.05
)
const fixedAssetDeprMatched = computed(() =>
  acct1602Credit.value === 0 || Math.abs(fixedAssetCardDeprTotal.value - acct1602Credit.value) <= 0.05
)
const hasFixedAssetNotice = computed(() =>
  fixedAssets.value.length > 0 || acct1601Debit.value > 0
)

function formatCurrency(val: number): string {
  return (Number(val) || 0).toLocaleString('zh-CN', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })
}

function handleBalanceDebitChange(item: BalanceItem, val: number | null) {
  const num = val && val > 0 ? Math.round(val * 100) / 100 : 0
  item.debit_balance = num
  if (num > 0 && item.credit_balance > 0) {
    item.credit_balance = 0
  }
}

function handleBalanceCreditChange(item: BalanceItem, val: number | null) {
  const num = val && val > 0 ? Math.round(val * 100) / 100 : 0
  item.credit_balance = num
  if (num > 0 && item.debit_balance > 0) {
    item.debit_balance = 0
  }
}

function handleYtdDebitChange(item: BalanceItem, val: number | null) {
  const num = val && val > 0 ? Math.round(val * 100) / 100 : 0
  item.debit_balance = num
  if (num > 0 && item.credit_balance > 0) {
    item.credit_balance = 0
  }
}

function handleYtdCreditChange(item: BalanceItem, val: number | null) {
  const num = val && val > 0 ? Math.round(val * 100) / 100 : 0
  item.credit_balance = num
  if (num > 0 && item.debit_balance > 0) {
    item.debit_balance = 0
  }
}

// Excel 导入与解析
const fileInputRef = ref<HTMLInputElement | null>(null)
const lastWorkbook = ref<XLSX.WorkBook | null>(null)
const unmatchedRows = ref<UnmatchedOpeningRow[]>([])
const mappingOverrides = ref<Record<string, string>>({})
const statementPeriod = ref<StatementPeriod | null>(null)
const periodCheck = ref<OpeningPeriodCheck | null>(null)
const cutoffMonth = ref('')
const appliedPeriod = ref<{ fiscalYear: number; startMonth: string } | null>(null)

const expectedPeriod = computed(() =>
  expectedOpeningPeriod(
    fiscalYear.value,
    startMonth.value,
    companyStartDate(),
    companyIncorporationDate(),
  ),
)
const expectedPeriodLabel = computed(() => describeExpectedPeriod(expectedPeriod.value))
const agencyRequestScene = ref<AgencyRequestScene>('check')
const agencyRequestText = computed(() =>
  buildAgencyRequestCopy(expectedPeriodLabel.value, currentCompany.value?.name, agencyRequestScene.value),
)

async function copyAgencyRequest() {
  const ok = await copyToClipboard(agencyRequestText.value)
  if (ok) {
    message.success('已复制发给原代账的要表话术，可直接粘贴到微信')
  } else {
    message.warning('复制失败，请手动选中话术复制')
  }
}
const zeroOpening = computed(() => expectedPeriod.value.zeroOpening)
const hasIncorporationDate = computed(() => Boolean(companyIncorporationDate()))
const inceptionDate = computed(() => companyIncorporationDate())
const inception = computed(() => companyInception(inceptionDate.value))
const inceptionLabel = computed(() =>
  inception.value
    ? `${inception.value.year}-${String(inception.value.month).padStart(2, '0')}`
    : '',
)
const zeroOpeningHint = computed(() => {
  if (hasIncorporationDate.value) {
    return `公司 ${inceptionLabel.value} 成立，${startMonthNum.value} 月启用无需期初余额；直接录入业务即可。若要迁入成立至上一月的历史账，请把启用月改到这些月份之后。`
  }
  const book = inceptionLabel.value ? `账套 ${inceptionLabel.value} 启用` : '账套未填启用日期'
  return `${book}，${startMonthNum.value} 月启用无需期初余额；直接录入业务即可。若公司成立早于启用月，请先到「主体管理」补填公司成立日期。`
})
const ytdStartMonth = computed(() =>
  isMidYear.value
    ? Math.max(1, Math.min(expectedPeriod.value.startMonth, startMonthNum.value - 1))
    : 1,
)

function defaultCutoffMonth(): string {
  if (expectedPeriod.value.zeroOpening) return ''
  return `${expectedPeriod.value.endYear}-${String(expectedPeriod.value.endMonth).padStart(2, '0')}`
}

const cutoffOptions = computed(() =>
  openingCutoffOptions(expectedPeriod.value).map(value => ({ label: value, value })),
)

const unmatchedBalanceImpact = computed(() => {
  const rows = unmatchedRows.value.filter(r => r.affects_balance !== false)
  const debit = rows.reduce((s, r) => s + (Number(r.debit) || 0), 0)
  const credit = rows.reduce((s, r) => s + (Number(r.credit) || 0), 0)
  return { count: rows.length, net: Math.round((credit - debit) * 100) / 100 }
})
const diffExplainedByUnmatched = computed(
  () =>
    !isBalanced.value &&
    unmatchedBalanceImpact.value.count > 0 &&
    Math.abs(balanceDiff.value - unmatchedBalanceImpact.value.net) <= 0.01,
)

const leafAccountOptions = computed(() => {
  const all = [...items.value, ...ytdItems.value]
  return all.map(a => ({
    label: `${a.account_code} ${a.account_name || ''}`,
    value: a.account_code,
  }))
})

const suggestedMappingKeys = ref<Record<string, string>>({})
const highlightedMappingKey = ref('')

function mappingKeyOf(row: UnmatchedOpeningRow): string {
  return row.originalCode || row.originalName
}

const unmatchedBalanceRows = computed(() =>
  unmatchedRows.value.filter(r => r.affects_balance !== false),
)
const unmatchedYtdRows = computed(() =>
  unmatchedRows.value.filter(r => r.affects_balance === false),
)

const unmatchedMappingGroups = computed(() => {
  const groups: Array<{ key: 'balance' | 'ytd'; title: string; rows: UnmatchedOpeningRow[] }> = []
  if (unmatchedBalanceRows.value.length > 0) {
    groups.push({
      key: 'balance',
      title: `影响期初试算平衡（资产 / 负债 / 权益 · ${unmatchedBalanceRows.value.length} 项）`,
      rows: unmatchedBalanceRows.value,
    })
  }
  if (unmatchedYtdRows.value.length > 0) {
    groups.push({
      key: 'ytd',
      title: `影响利润表本年累计与年底汇算（损益类 · ${unmatchedYtdRows.value.length} 项，必须完成映射，不可跳过）`,
      rows: unmatchedYtdRows.value,
    })
  }
  return groups
})

const mappedBalanceSelectedCount = computed(() =>
  unmatchedBalanceRows.value.filter(row => Boolean(mappingOverrides.value[mappingKeyOf(row)])).length,
)

const projectedDiffAfterMapping = computed(() => {
  if (!importSummary.value) return 0
  let net = importSummary.value.totalDebit - importSummary.value.totalCredit
  for (const row of unmatchedBalanceRows.value) {
    const targetCode = mappingOverrides.value[mappingKeyOf(row)]
    if (targetCode && !isProfitLossCode(targetCode)) {
      net += (Number(row.debit) || 0) - (Number(row.credit) || 0)
    }
  }
  return Math.round(net * 100) / 100
})

const nonDuplicateImportWarnings = computed(() =>
  (importSummary.value?.warnings || []).filter(
    w => !w.startsWith('未匹配到系统科目：') && !w.startsWith('已跳过 '),
  ),
)

function jumpToUnmatchedMapping(row: TrialBalanceRow) {
  highlightedMappingKey.value = row.original_code || row.original_name
  auditToolsDrawerVisible.value = false
  currentStep.value = 2
}

function mappingSourceBadge(row: UnmatchedOpeningRow): {
  label: string
  tone: 'warning' | 'info' | 'success'
} {
  const key = mappingKeyOf(row)
  const selected = mappingOverrides.value[key]
  if (!selected) return { label: '需手选', tone: 'warning' }
  if (selected === suggestedMappingKeys.value[key]) return { label: '系统建议', tone: 'info' }
  return { label: '已选定', tone: 'success' }
}

const importSummary = ref<{
  matchedCount: number
  unmatchedCount: number
  warnings: string[]
  totalDebit: number
  totalCredit: number
  isBalanced: boolean
  ytdMatchedCount: number
  fixedAssetCount: number
} | null>(null)

const importPreviewRows = ref<TrialBalanceRow[]>([])
const importColumns = ref<TrialBalanceColumns | null>(null)
const savedTrialBalanceRows = ref<TrialBalanceRow[]>([])
const savedTrialBalanceColumns = ref<TrialBalanceColumns | null>(null)
const detectedBankAccounts = ref<DetectedBankAccount[]>([])
const syncDetectedBankAccounts = ref(true)
const openingBank1002Total = computed(() =>
  Math.round(
    balanceItems.value
      .filter(i => i.account_code === '1002')
      .reduce((sum, i) => sum + (Number(i.debit_balance) || 0) - (Number(i.credit_balance) || 0), 0) * 100,
  ) / 100,
)
const detectedBankAccountsTotal = computed(() =>
  Math.round(
    detectedBankAccounts.value.reduce((sum, a) => sum + (Number(a.opening_balance) || 0), 0) * 100,
  ) / 100,
)
const detectedBankAccountsMismatch = computed(() =>
  detectedBankAccounts.value.length > 0
  && Math.abs(detectedBankAccountsTotal.value - openingBank1002Total.value) >= 0.01,
)
const activeTrialBalanceRows = computed(() =>
  importPreviewRows.value.length > 0 ? importPreviewRows.value : savedTrialBalanceRows.value,
)
const activeTrialBalanceColumns = computed(() =>
  importPreviewRows.value.length > 0 ? importColumns.value : savedTrialBalanceColumns.value,
)

function triggerUpload() {
  if (isLocked.value) {
    message.warning(
      viewStore.isBoss
        ? '初始余额已锁定；如需重新导入，请先点击「解锁并重设期初」'
        : '期初凭证已过账锁定；如需重新导入，请先点击「冲销并重设期初」',
    )
    return
  }
  fileInputRef.value?.click()
}

function handleDownloadTemplate() {
  const allAccounts = [...balanceItems.value, ...ytdItems.value]
  exportOpeningTemplate(allAccounts, fiscalYear.value, startPeriod.value)
  message.success('已下载期初科目余额导入模板')
}

function enterManualEntry() {
  manualEntryExpanded.value = true
  bossDetailsExpanded.value = true
  onlyFilled.value = false
  currentStep.value = 2
}

function applyImportResult(parseResult: any) {
  items.value = mergeOpeningRows(items.value, parseResult.items || [])

  const ytd = mergeYtdRows(ytdItems.value, parseResult.ytdItems || [])
  ytdItems.value = ytd.rows
  const ytdMatched = ytd.matchedCount

  if (parseResult.fixedAssets && parseResult.fixedAssets.length > 0) {
    fixedAssets.value = parseResult.fixedAssets
  }

  yearStartItems.value = Array.isArray(parseResult.yearStartItems) ? parseResult.yearStartItems : []
  yearStartSnapshotKnown.value = Boolean(parseResult.yearStartSource)

  unmatchedRows.value = parseResult.unmatchedRows || []
  importPreviewRows.value = parseResult.previewRows || []
  importColumns.value = parseResult.columns || null
  detectedBankAccounts.value = Array.isArray(parseResult.detectedBankAccounts)
    ? parseResult.detectedBankAccounts.map((a: DetectedBankAccount) => ({ ...a }))
    : []
  syncDetectedBankAccounts.value = detectedBankAccounts.value.length > 0
  highlightedMappingKey.value = ''

  importSummary.value = {
    matchedCount: parseResult.matchedCount,
    unmatchedCount: parseResult.unmatchedCount,
    warnings: parseResult.warnings,
    totalDebit: parseResult.totalDebit,
    totalCredit: parseResult.totalCredit,
    isBalanced: parseResult.isBalanced,
    ytdMatchedCount: ytdMatched,
    fixedAssetCount: parseResult.fixedAssets?.length || 0,
  }
  if ((parseResult.matchedCount || 0) > 0) {
    onlyFilled.value = true
  }
  bossDetailsExpanded.value = false
  currentStep.value = 2
}

function parsePeriodOptions() {
  const expected = expectedPeriod.value
  return {
    expectedStart: expected.zeroOpening
      ? null
      : { year: expected.startYear, month: expected.startMonth },
  }
}

function reapplyMapping() {
  if (!lastWorkbook.value) return
  loading.value = true
  try {
    const allAccounts = [...balanceItems.value, ...ytdItems.value]
    const parseResult = parseOpeningWorkbook(
      lastWorkbook.value,
      allAccounts,
      mappingOverrides.value,
      parsePeriodOptions(),
    )
    applyImportResult(parseResult)
    saveOpeningMapping(authStore.currentCompanyId, { ...mappingOverrides.value })
    if (parseResult.isBalanced && (parseResult.unmatchedRows || []).length === 0) {
      message.success(`映射已更新，成功匹配 ${parseResult.matchedCount} 个科目，借贷双方已平衡`)
    } else if (parseResult.isBalanced) {
      message.info(`映射已更新，资产负债已平衡，尚有 ${(parseResult.unmatchedRows || []).length} 项待映射`)
    } else {
      message.warning(`映射已更新，尚有借贷差额 ¥${Math.abs(parseResult.totalDebit - parseResult.totalCredit).toFixed(2)}，请核对调整`)
    }
  } catch (err) {
    message.error(accountingErrorText(err))
  } finally {
    loading.value = false
  }
}

function buildPrefilledMappings(
  parseResult: ParseOpeningResult,
  allAccounts: { account_code: string; account_name?: string }[],
): Record<string, string> {
  const persisted = loadOpeningMapping(authStore.currentCompanyId)
  const prefilled: Record<string, string> = {}
  const suggestions: Record<string, string> = {}
  for (const row of parseResult.unmatchedRows || []) {
    const key = row.originalCode || row.originalName
    if (!key) continue
    const saved = persisted[key]
    if (saved) {
      prefilled[key] = saved
      continue
    }
    const direction = row.debit > 0 ? 'debit' : (row.credit > 0 || row.debit < 0) ? 'credit' : undefined
    const suggestion = suggestMappingTarget(row.originalCode, row.originalName, allAccounts, direction)
    if (suggestion) {
      prefilled[key] = suggestion
      suggestions[key] = suggestion
    }
  }
  suggestedMappingKeys.value = suggestions
  return prefilled
}

function applyWorkbook(workbook: XLSX.WorkBook, parsed?: ParseOpeningResult) {
  const allAccounts = [...balanceItems.value, ...ytdItems.value]
  const options = parsePeriodOptions()
  const parseResult = parsed ?? parseOpeningWorkbook(workbook, allAccounts, undefined, options)
  mappingOverrides.value = buildPrefilledMappings(parseResult, allAccounts)
  const confirmed = pickConfirmedMappings(
    mappingOverrides.value,
    loadOpeningMapping(authStore.currentCompanyId),
  )
  const effective =
    Object.keys(confirmed).length > 0
      ? parseOpeningWorkbook(workbook, allAccounts, confirmed, options)
      : parseResult
  applyImportResult(effective)
  appliedPeriod.value = { fiscalYear: fiscalYear.value, startMonth: startMonth.value }

  if (effective.isBalanced && (effective.unmatchedRows || []).length === 0) {
    message.success(`成功导入 ${effective.matchedCount} 个科目，借贷双方已平衡`)
  } else if ((effective.unmatchedRows || []).length > 0) {
    message.warning(`已导入 ${effective.matchedCount} 个科目，还有 ${(effective.unmatchedRows || []).length} 项待确认映射`)
  } else {
    message.warning(`导入完成，尚有借贷差额 ¥${Math.abs(effective.totalDebit - effective.totalCredit).toFixed(2)}，请核对调整`)
  }
}

async function processOpeningFile(file: File) {
  importSummary.value = null
  importPreviewRows.value = []
  importColumns.value = null
  loading.value = true
  try {
    const workbook = await readWorkbookFromFile(file)
    lastWorkbook.value = workbook
    const allAccounts = [...balanceItems.value, ...ytdItems.value]
    const parseResult = parseOpeningWorkbook(workbook, allAccounts, undefined, parsePeriodOptions())
    const period = parseResult.period ?? null
    statementPeriod.value = period
    cutoffMonth.value = defaultCutoffMonth()
    const check = checkOpeningPeriod(
      period,
      fiscalYear.value,
      startMonth.value,
      companyStartDate(),
      companyIncorporationDate(),
    )
    periodCheck.value = check

    if (!check.ok) {
      importSummary.value = null
      unmatchedRows.value = []
      importPreviewRows.value = []
      importColumns.value = null
      currentStep.value = 1
      message.warning('这份科目余额表的期间与账套建账期间不一致，请先确认期间')
      return
    }

    applyWorkbook(workbook, parseResult)
  } catch (err) {
    message.error(accountingErrorText(err))
  } finally {
    loading.value = false
  }
}

async function onFileSelected(e: Event) {
  const target = e.target as HTMLInputElement
  const file = target.files?.[0]
  target.value = ''
  if (!file) return
  await processOpeningFile(file)
}

function applyCutoffSelection() {
  if (!lastWorkbook.value || !cutoffMonth.value || statementPeriod.value) return
  const expected = expectedPeriod.value
  if (expected.zeroOpening) return
  const [year, month] = cutoffMonth.value.split('-').map(Number)
  const assumed: StatementPeriod = {
    startYear: expected.startYear,
    startMonth: expected.startMonth,
    endYear: year,
    endMonth: month,
    label: `手动选择截止 ${cutoffMonth.value}`,
  }
  const check = checkOpeningPeriod(
    assumed,
    fiscalYear.value,
    startMonth.value,
    companyStartDate(),
    companyIncorporationDate(),
  )
  periodCheck.value = check
  if (!check.ok) return
  statementPeriod.value = assumed
  applyWorkbook(lastWorkbook.value)
}

function normalizeRowNumbers(rawList: any[]): BalanceItem[] {
  return (rawList || []).map((row: any) => ({
    ...row,
    debit_balance: parseFloat(String(row.debit_balance ?? 0)) || 0,
    credit_balance: parseFloat(String(row.credit_balance ?? 0)) || 0,
    partner_name: String(row.partner_name || ''),
  }))
}

function pendingRows(list: any[]): Array<{
  account_code: string
  account_name: string
  debit_balance: number
  credit_balance: number
  partner_name: string
}> {
  return (list || []).map((i: any) => ({
    account_code: String(i.accountCode || i.account_code || ''),
    account_name: String(i.accountName || i.account_name || ''),
    debit_balance: parseFloat(String(i.debitBalance ?? i.debit_balance ?? 0)) || 0,
    credit_balance: parseFloat(String(i.creditBalance ?? i.credit_balance ?? 0)) || 0,
    partner_name: String(i.partnerName || i.partner_name || ''),
  }))
}

async function checkPendingImportFromSession() {
  try {
    const raw = sessionStorage.getItem('solobooks:pending_opening_import')
    if (!raw) return
    sessionStorage.removeItem('solobooks:pending_opening_import')
    const parsed = JSON.parse(raw)
    if (!parsed || !Array.isArray(parsed.items)) return
    if (
      parsed.fiscalYear &&
      typeof parsed.fiscalYear === 'number' &&
      parsed.fiscalYear !== fiscalYear.value
    ) {
      fiscalYear.value = parsed.fiscalYear
      await load()
    }
    if (parsed.startPeriod && typeof parsed.startPeriod === 'string' && parsed.startPeriod.includes('-')) {
      const parts = parsed.startPeriod.split('-')
      if (parts[1]) startMonth.value = parts[1].padStart(2, '0')
    }
    items.value = mergeOpeningRows(items.value, pendingRows(parsed.items))
    if (Array.isArray(parsed.ytdItems)) {
      ytdItems.value = mergeYtdRows(ytdItems.value, pendingRows(parsed.ytdItems)).rows
    }
    if (parsed.items.length > 0) {
      onlyFilled.value = true
      currentStep.value = 2
    }
    message.success('已载入从旧账导入带入的期初余额，请核对并试算平衡')
  } catch (e) {
    console.error('Failed to load pending opening import', e)
  }
}

async function load() {
  appliedPeriod.value = null
  periodCheck.value = null
  loading.value = true
  try {
    const data: any = await apiClient.get('/api/opening/balances', {
      params: { fiscal_year: fiscalYear.value },
    })
    items.value = normalizeRowNumbers(data.items || [])
    ytdItems.value = normalizeRowNumbers(data.ytd_items || [])
    yearStartItems.value = normalizeRowNumbers(data.year_start_items || [])
    yearStartSnapshotKnown.value = Boolean(data.year_start_known)

    savedTrialBalanceRows.value = normalizeTrialBalanceRows(data.trial_balance_items)
    savedTrialBalanceColumns.value =
      data.trial_balance_columns && typeof data.trial_balance_columns === 'object'
        ? (data.trial_balance_columns as TrialBalanceColumns)
        : null
    importPreviewRows.value = savedTrialBalanceRows.value
    importColumns.value = savedTrialBalanceColumns.value
    serverLocked.value = Boolean(data.is_locked)
    const hasAnyFilled = items.value.some(i => (i.debit_balance || 0) > 0 || (i.credit_balance || 0) > 0)
    onlyFilled.value = serverLocked.value && hasAnyFilled
    voucherNo.value = data.voucher_no || items.value.find(i => i.voucherRef)?.voucherRef || null
    healthBaseline.value = (data.health_baseline as OpeningHealthBaseline | null) || null

    const savedPeriod = data.start_period_saved ? data.start_period : null
    startMonth.value = resolveOpeningPeriod(savedPeriod, companyStartDate(), fiscalYear.value).month

    if (Array.isArray(data.fixed_assets)) {
      fixedAssets.value = data.fixed_assets.map((fa: any) => ({
        name: String(fa.name || '固定资产'),
        category: String(fa.category || '电子设备'),
        purchase_date: fa.purchaseDate || fa.purchase_date,
        cost: Number(fa.cost || fa.originalValue) || 0,
        accumulated_depreciation: Number(fa.accumulatedDepreciation || fa.accumulated_depreciation) || 0,
        useful_months: Number(fa.usefulMonths || fa.useful_months) || 36,
        salvage_rate: Number(fa.salvageRate || fa.salvage_rate) || 0.05,
      }))
    } else {
      fixedAssets.value = []
    }

    if (!serverLocked.value) {
      currentStep.value = hasAnyFilled || manualEntryExpanded.value ? 2 : 1
    }
  } catch {
    message.error('加载期初余额失败')
  } finally {
    loading.value = false
  }
}

function findNegativeOpeningRow(
  rows: BalanceItem[],
): { item: BalanceItem; side: 'debit' | 'credit'; value: number } | null {
  for (const item of rows) {
    const debit = Number(item.debit_balance) || 0
    if (debit < 0) return { item, side: 'debit', value: debit }
    const credit = Number(item.credit_balance) || 0
    if (credit < 0) return { item, side: 'credit', value: credit }
  }
  return null
}

function validateBeforeStep3(): boolean {
  if (!isBalanced.value) {
    message.warning('资产负债期初借方合计与贷方合计不相等（或金额为 0），请先配平后再进入体检')
    return false
  }
  const negBalance = findNegativeOpeningRow(balanceItems.value)
  if (negBalance) {
    activeTab.value = 'balance'
    bossDetailsExpanded.value = true
    const { item, side, value } = negBalance
    const label = item.account_name ? `${item.account_code}（${item.account_name}）` : item.account_code
    const sideLabel = side === 'debit' ? '借方' : '贷方'
    const oppLabel = side === 'debit' ? '贷方' : '借方'
    message.warning(
      `资产负债期初科目 ${label} 的${sideLabel}为负数（${value.toFixed(2)}），请将该行${sideLabel}改为 0，并在${oppLabel}填入 ${Math.abs(value).toFixed(2)} 后再继续`,
    )
    return false
  }
  if (isMidYear.value) {
    const negYtd = findNegativeOpeningRow(ytdItems.value)
    if (negYtd) {
      activeTab.value = 'ytd'
      bossDetailsExpanded.value = true
      const { item, side, value } = negYtd
      const label = item.account_name ? `${item.account_code}（${item.account_name}）` : item.account_code
      const sideLabel = side === 'debit' ? '借方' : '贷方'
      const oppLabel = side === 'debit' ? '贷方' : '借方'
      message.warning(
        `损益本年累计科目 ${label} 的${sideLabel}为负数（${value.toFixed(2)}），请将该行${sideLabel}改为 0，并在${oppLabel}填入 ${Math.abs(value).toFixed(2)} 后再继续`,
      )
      return false
    }
    if (unmatchedYtdRows.value.length > 0) {
      const sample = unmatchedYtdRows.value
        .slice(0, 3)
        .map(r => `${r.originalCode || ''} ${r.originalName || ''}`.trim())
        .join('、')
      const suffix = unmatchedYtdRows.value.length > 3 ? ' 等' : ''
      message.warning(
        `还有 ${unmatchedYtdRows.value.length} 项损益科目未完成映射（${sample}${suffix}），直接确认会导致利润表漏记发生额；请先完成上方待确认映射并重算`,
      )
      return false
    }
    if (ytdProfitCheck.value.hasYtd && !ytdProfitCheck.value.consistent) {
      activeTab.value = 'ytd'
      bossDetailsExpanded.value = true
      message.warning(
        `${ytdStartMonth.value}-${Math.max(1, startMonthNum.value - 1)} 月损益累计净利润（¥${formatCurrency(ytdProfitCheck.value.ytdGrossNetProfit)}）与期初本年利润 3103（¥${formatCurrency(ytdProfitCheck.value.effective3103Net)}）相差 ¥${formatCurrency(Math.abs(ytdProfitCheck.value.diff))}，请核对损益明细与本年利润后再继续`,
      )
      return false
    }
  }
  if (
    appliedPeriod.value &&
    (appliedPeriod.value.fiscalYear !== fiscalYear.value ||
      appliedPeriod.value.startMonth !== startMonth.value)
  ) {
    message.warning('建账年月已变更，这份余额表的期间不再匹配，请返回第一步重新导入余额表')
    return false
  }
  return true
}

function proceedToStep3() {
  if (!validateBeforeStep3()) return
  currentStep.value = 3
  if (!previewBaseline.value && !previewBaselineLoading.value) {
    void fetchPreviewBaseline()
  }
  void nextTick(() => {
    window.scrollTo({ top: 0, behavior: 'smooth' })
  })
}

function goToStep(step: WizardStep) {
  if (isLocked.value || zeroStartCompleted.value) return
  if (step === currentStep.value) return
  if (step === 1) {
    currentStep.value = 1
    return
  }
  if (step === 2) {
    if (filledBalanceCount.value === 0 && filledYtdCount.value === 0) {
      manualEntryExpanded.value = true
      bossDetailsExpanded.value = true
    }
    currentStep.value = 2
    return
  }
  if (step === 3) {
    proceedToStep3()
  }
}

async function submitLockOpeningBalances(options?: { exportedWithLock?: boolean }) {
  if (saving.value) return
  if (!validateBeforeStep3()) {
    currentStep.value = 2
    return
  }
  if (isLocked.value) return

  saving.value = true
  try {
    await apiClient.put(
      '/api/opening/balances',
      {
        fiscal_year: fiscalYear.value,
        start_period: startPeriod.value,
        items: balanceItems.value.map(i => ({
          account_code: i.account_code,
          account_name: i.account_name,
          debit_balance: Number(i.debit_balance) || 0,
          credit_balance: Number(i.credit_balance) || 0,
          partner_name: i.partner_name?.trim() || undefined,
        })),
        ytd_items: isMidYear.value
          ? ytdItems.value.map(yi => ({
              account_code: yi.account_code,
              account_name: yi.account_name,
              debit_balance: Number(yi.debit_balance) || 0,
              credit_balance: Number(yi.credit_balance) || 0,
            }))
          : undefined,
        year_start_items: yearStartItems.value.length
          ? yearStartItems.value.map(yi => ({
              account_code: yi.account_code,
              account_name: yi.account_name,
              partner_name: yi.partner_name || '',
              debit_balance: Number(yi.debit_balance) || 0,
              credit_balance: Number(yi.credit_balance) || 0,
            }))
          : undefined,
        year_start_known: yearStartSnapshotKnown.value || undefined,
        trial_balance_items: importPreviewRows.value.length
          ? importPreviewRows.value
          : undefined,
        trial_balance_columns: importColumns.value || undefined,
        fixed_assets: fixedAssets.value.length > 0 ? fixedAssets.value : undefined,
        bank_accounts:
          syncDetectedBankAccounts.value && detectedBankAccounts.value.length > 0
            ? detectedBankAccounts.value.map(a => ({
                name: a.name,
                bank_name: a.bank_name,
                account_no: a.account_no,
                account_type: a.account_type,
                opening_balance: Number(a.opening_balance) || 0,
              }))
            : undefined,
        ai_review: previewBaseline.value?.aiReview || undefined,
        baseline_export_receipt: baselineExportedForCurrent.value
          ? baselineExportReceipt.value
          : undefined,
      },
      {
        headers: {
          'Idempotency-Key': `opening-${fiscalYear.value}-${startMonth.value}-${Date.now()}`,
        },
      },
    )
    baselineExportReceipt.value = null
    clearOpeningBaselineExportReceipt(authStore.currentCompanyId, fiscalYear.value, startPeriod.value)
    if (options?.exportedWithLock) {
      message.success(
        viewStore.isBoss
          ? '已下载排查底稿并锁定初始余额'
          : '已下载排查底稿并生成锁定期初凭证',
      )
    } else {
      message.success(viewStore.isBoss ? '初始余额已确认并锁定' : '期初凭证已生成并过账锁定')
    }
    await load()
    await Promise.all([
      authStore.fetchProfile().catch(() => {}),
      refreshTaxRegistrationStatus(),
    ])
    completionMode.value = 'posted'
    zeroStartCompleted.value = false
    void nextTick(() => {
      window.scrollTo({ top: 0, behavior: 'smooth' })
    })
  } catch (e: unknown) {
    reportErrorToast(message, e, '期初保存失败，请检查提示后重试')
  } finally {
    saving.value = false
  }
}

/** 步骤 3 主按钮：当存在重点关注项时，一键完成「下载 PDF 排查底稿 + 锁定期初」 */
async function handleStep3PrimaryLock() {
  if (saving.value || lockingWithPdf.value) return
  if (previewBaselineLoading.value && !previewBaseline.value) {
    message.warning('正在生成期初体检底稿，请稍候片刻')
    return
  }
  if (previewBaselineError.value && !previewBaseline.value) {
    message.warning('期初体检加载失败，请先点击重新体检')
    return
  }

  let exportedNow = false
  if (baselineExportRequired.value && !baselineExportedForCurrent.value) {
    if (!inlineWorkpaperRef.value) {
      message.error('底稿尚未渲染完成，请稍后重试')
      return
    }
    lockingWithPdf.value = true
    try {
      const ok = await inlineWorkpaperRef.value.exportPdf({ silentSuccessToast: true })
      if (!ok) return
      exportedNow = true
    } finally {
      lockingWithPdf.value = false
    }
  }

  await submitLockOpeningBalances({ exportedWithLock: exportedNow })
}

async function handleOptionalPdfExport() {
  if (!inlineWorkpaperRef.value) return
  await inlineWorkpaperRef.value.exportPdf()
}

function openResetModal() {
  stepUpVisible.value = true
}

async function sendCode() {
  const outcome = await sendCodeRequest(
    message,
    boundPhone.value,
    '当前账号尚未绑定手机号，请先前往个人设置绑定',
  )
  if (outcome.ok) bizId.value = outcome.bizId
}

async function confirmResetAction() {
  if (!boundPhone.value) {
    message.warning('当前账号尚未绑定手机号，请先前往个人设置绑定')
    return
  }
  if (!code.value.trim()) {
    message.warning('请输入短信验证码')
    return
  }
  saving.value = true
  let stepUpSucceeded = false
  try {
    const auth = await requestStepUp({
      action: 'adjust_opening_balance',
      phone: boundPhone.value,
      code: code.value.trim(),
      bizId: bizId.value || undefined,
    })
    stepUpSucceeded = true

    await apiClient.post(
      '/api/opening/reset',
      {
        fiscal_year: fiscalYear.value,
        reason: resetReason.value.trim() || '期初数据冲销重置',
      },
      {
        headers: {
          'Step-Up-Token': auth.stepUpToken,
        },
      },
    )
    stepUpVisible.value = false
    code.value = ''
    zeroStartCompleted.value = false
    baselineDrawerVisible.value = false
    healthBaseline.value = null
    baselineExportReceipt.value = null
    clearOpeningBaselineExportReceipt(authStore.currentCompanyId, fiscalYear.value, startPeriod.value)
    clearPreviewBaseline()
    message.success('原期初凭证已红字冲销，现在可以重新编辑或导入期初余额')
    await load()
    currentStep.value = 1
    await authStore.fetchProfile().catch(() => {})
  } catch (e: unknown) {
    if (stepUpSucceeded) {
      stepUpVisible.value = false
      code.value = ''
    }
    reportErrorToast(message, e, '期初重设失败，请检查提示后重试')
  } finally {
    saving.value = false
  }
}

const currentYear = new Date().getFullYear()
const yearOptions = [
  { label: `${currentYear - 2} 会计年度`, value: currentYear - 2 },
  { label: `${currentYear - 1} 会计年度`, value: currentYear - 1 },
  { label: `${currentYear} 会计年度`, value: currentYear },
  { label: `${currentYear + 1} 会计年度`, value: currentYear + 1 },
]

const monthOptions = Array.from({ length: 12 }, (_, idx) => {
  const m = String(idx + 1).padStart(2, '0')
  return {
    label: idx === 0 ? '1 月启用（年初建账）' : `${idx + 1} 月启用（年中迁入）`,
    value: m,
  }
})

function companyStartDate(): string {
  const company = authStore.companies.find(
    (item) => item.company_id === authStore.currentCompanyId,
  )
  return String(company?.startDate || '')
}

function companyIncorporationDate(): string {
  const company = authStore.companies.find(
    (item) => item.company_id === authStore.currentCompanyId,
  )
  return String(company?.incorporationDate || '')
}

async function bootstrapOpeningPage() {
  fiscalYear.value = new Date().getFullYear()
  const { year: startYear } = resolveOpeningPeriod(null, companyStartDate())
  if (startYear && yearOptions.some(o => o.value === startYear)) {
    fiscalYear.value = startYear
  }

  await load()
  void refreshTaxRegistrationStatus()
  await checkPendingImportFromSession()
}

onMounted(async () => {
  await bootstrapOpeningPage()
  try {
    const profile = await getAuthMe()
    phone.value = profile.phone || ''
  } catch {
    // 绑定手机号会在提交时由后端再次校验
  }
})

watch(
  () => authStore.currentCompanyId,
  (next, prev) => {
    if (next === prev) return
    stepUpVisible.value = false
    zeroStartCompleted.value = false
    baselineDrawerVisible.value = false
    auditToolsDrawerVisible.value = false
    healthBaseline.value = null
    baselineExportReceipt.value = null
    clearPreviewBaseline()
    taxRegistrationDone.value = false
    manualEntryExpanded.value = false
    bossDetailsExpanded.value = false
    agencyCopyExpanded.value = false
    importSummary.value = null
    onlyFilled.value = false
    currentStep.value = 1
    void bootstrapOpeningPage()
  },
)

watch(
  [
    isLocked,
    isBalanced,
    totalDebit,
    totalCredit,
    ytdTotalDebit,
    ytdTotalCredit,
    startPeriod,
    filledBalanceCount,
  ],
  () => {
    schedulePreviewBaseline()
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  clearPreviewBaseline()
})
</script>

<template>
  <div class="opening-page">
    <div v-if="mainTab === 'legacy'" class="legacy-tab-pane">
      <LegacyImportTab embedded @imported="onLegacyImported" />
    </div>

    <div v-show="mainTab === 'opening'">
      <!-- 隐式文件输入 -->
      <input
        ref="fileInputRef"
        type="file"
        accept=".xlsx,.xls"
        style="display: none"
        @change="onFileSelected"
      />

      <!-- 顶部精简抬头：只读期间胶囊 + 轻量化修改入口 -->
      <div class="page-header">
        <div class="page-header-left">
          <div class="title-section">
            <div class="title-with-badge">
              <h2>期初余额设置</h2>
              <span v-if="isLocked" class="status-pill pill-locked">
                <i class="ri-lock-2-line" />
                {{ viewStore.isBoss ? '初始余额已锁定' : `已过账锁定${voucherNo ? ` · ${voucherNo}` : ''}` }}
              </span>
              <span v-else-if="zeroStartCompleted" class="status-pill pill-locked">
                <i class="ri-seedling-line" />
                已转为从零起账
              </span>
            </div>
            <p v-if="zeroOpening" class="subtitle">
              {{ zeroOpeningHint }}
            </p>
            <p v-else-if="viewStore.isBoss" class="subtitle">
              导入原代账 {{ expectedPeriodLabel }} 末级科目余额表，系统自动配平并完成启用前体检。
            </p>
            <p v-else class="subtitle">
              导入 {{ expectedPeriodLabel }} 末级科目余额表（资产负债取期末余额，损益取本年累计），核对并体检后生成系统期初凭证。
            </p>
          </div>
        </div>

        <div class="page-header-right">
          <div class="period-chip-bar">
            <span class="period-chip">
              <i class="ri-calendar-event-line" aria-hidden="true" />
              {{ periodDisplayLabel }}
            </span>
            <NPopover
              v-model:show="periodPopoverVisible"
              trigger="click"
              placement="bottom-end"
              :style="{ width: '280px' }"
            >
              <template #trigger>
                <NButton text size="small" type="primary">
                  {{ isLocked ? '切换年度' : '修改启用月' }}
                </NButton>
              </template>
              <div class="period-popover-body">
                <div class="period-popover-field">
                  <label>会计年度</label>
                  <NSelect
                    v-model:value="fiscalYear"
                    :options="yearOptions"
                    size="small"
                    @update:value="() => { periodPopoverVisible = false; void load() }"
                  />
                </div>
                <div class="period-popover-field">
                  <label>启用月份</label>
                  <NSelect
                    v-model:value="startMonth"
                    :options="monthOptions"
                    :disabled="isLocked"
                    size="small"
                    @update:value="periodPopoverVisible = false"
                  />
                </div>
                <p v-if="!isLocked" class="period-popover-tip">
                  修改启用月后，对应需导入的余额表期间将自动更新为 {{ expectedPeriodLabel }}。
                </p>
              </div>
            </NPopover>
          </div>

          <NButton
            v-if="isLocked"
            size="medium"
            type="error"
            ghost
            @click="openResetModal"
          >
            <template #icon><i class="ri-refresh-line" /></template>
            {{ viewStore.isBoss ? '解锁并重设期初' : '冲销并重设期初' }}
          </NButton>
        </div>
      </div>

      <!-- ==================== 已锁定 / 从零起账完成态 ==================== -->
      <template v-if="showCompletedState">
        <!-- 内联下一步行动卡片（替代原重复弹窗） -->
        <div class="surface-card completion-hero-card" role="region" aria-label="期初建账已完成">
          <div class="completion-hero-head">
            <i class="ri-checkbox-circle-fill completion-hero-icon" aria-hidden="true" />
            <div class="completion-hero-copy">
              <h3>{{ nextStepPlan.modalTitle }}</h3>
              <p>{{ nextStepPlan.modalSummary }}</p>
            </div>
          </div>

          <div class="opening-next-cards">
            <div
              class="opening-next-card is-primary"
              role="button"
              tabindex="0"
              @click="handleNextStepAction(nextStepPlan.primary)"
              @keydown.enter.prevent="handleNextStepAction(nextStepPlan.primary)"
              @keydown.space.prevent="handleNextStepAction(nextStepPlan.primary)"
            >
              <div v-if="nextStepPlan.primary.badge" class="opening-next-badge">
                {{ nextStepPlan.primary.badge }}
              </div>
              <div class="opening-next-content">
                <i :class="nextStepPlan.primary.icon" class="opening-next-icon" aria-hidden="true" />
                <div class="opening-next-copy">
                  <strong>{{ nextStepPlan.primary.title }}</strong>
                  <span>{{ nextStepPlan.primary.description }}</span>
                </div>
              </div>
              <NButton
                type="primary"
                size="small"
                @click.stop="handleNextStepAction(nextStepPlan.primary)"
              >
                {{ nextStepPlan.primary.buttonLabel }}
              </NButton>
            </div>

            <div
              class="opening-next-card"
              role="button"
              tabindex="0"
              @click="handleNextStepAction(nextStepPlan.secondary)"
              @keydown.enter.prevent="handleNextStepAction(nextStepPlan.secondary)"
              @keydown.space.prevent="handleNextStepAction(nextStepPlan.secondary)"
            >
              <div class="opening-next-content">
                <i :class="nextStepPlan.secondary.icon" class="opening-next-icon" aria-hidden="true" />
                <div class="opening-next-copy">
                  <strong>{{ nextStepPlan.secondary.title }}</strong>
                  <span>{{ nextStepPlan.secondary.description }}</span>
                </div>
              </div>
              <NButton
                secondary
                size="small"
                @click.stop="handleNextStepAction(nextStepPlan.secondary)"
              >
                {{ nextStepPlan.secondary.buttonLabel }}
              </NButton>
            </div>
          </div>

          <div v-if="nextStepPlan.payrollHint" class="opening-payroll-hint">
            <i class="ri-user-star-line" aria-hidden="true" />
            <span>{{ nextStepPlan.payrollHint }}</span>
            <NButton text type="primary" size="tiny" @click="goToSalarySetup">
              去录入员工
              <template #icon><i class="ri-arrow-right-line" /></template>
            </NButton>
          </div>
        </div>

        <!-- 期初健康基线常驻卡片 -->
        <div
          v-if="isLocked && healthBaseline"
          class="opening-baseline-card"
          role="region"
          aria-label="期初健康基线快照"
        >
          <div class="baseline-card-left">
            <div class="baseline-score-col">
              <template v-if="healthBaseline.status === 'skipped'">
                <span class="baseline-score-clean">干净起点</span>
                <span class="baseline-score-label">期初健康基线</span>
              </template>
              <template v-else>
                <div class="baseline-score-row">
                  <strong class="baseline-score-num" :class="`tone-${baselineScoreToneOf(healthBaseline)}`">
                    {{ healthBaseline.totalScore ?? '—' }}
                  </strong>
                  <span class="baseline-score-unit">/ 100</span>
                </div>
                <span class="baseline-score-label">期初健康分</span>
              </template>
            </div>
            <div class="baseline-card-copy">
              <div class="baseline-head-line">
                <strong class="baseline-title">期初健康基线</strong>
                <template v-if="healthBaseline.status === 'ready'">
                  <span class="baseline-stats">
                    <strong v-if="healthBaseline.counts.focus > 0" class="stat-focus">
                      {{ healthBaseline.counts.focus }} 项待重点核对
                    </strong>
                    <span v-else class="stat-passed">未见重点风险</span>
                    <span class="stat-sep" aria-hidden="true">·</span>
                    <span>{{ healthBaseline.counts.notice }} 项常规提示</span>
                    <span class="stat-sep" aria-hidden="true">·</span>
                    <span>{{ healthBaseline.counts.passed }} 项通过</span>
                  </span>
                </template>
                <span class="baseline-meta">
                  已随期初凭证永久留痕
                  <template v-if="healthBaseline.aiReview?.findings?.length">
                    · 补充识别 {{ healthBaseline.aiReview.findings.length }} 项
                  </template>
                </span>
              </div>
              <p v-if="baselineFocusLineOf(healthBaseline)" class="baseline-detail-line">
                <span class="baseline-detail-label">主要问题：</span>{{ baselineFocusLineOf(healthBaseline) }}
              </p>
              <p v-else class="baseline-detail-line">
                {{ viewStore.isBoss ? healthBaseline.summaryBoss : healthBaseline.summaryAccounting }}
              </p>
            </div>
          </div>
          <div class="baseline-card-actions">
            <NButton size="small" @click="baselineDrawerVisible = true">
              查看底稿
              <template #icon><i class="ri-arrow-right-s-line" /></template>
            </NButton>
          </div>
        </div>
      </template>

      <!-- ==================== 未锁定：3 步线性引导条 ==================== -->
      <div
        v-else
        class="stepper-bar"
        role="navigation"
        aria-label="期初建账步骤"
      >
        <button
          type="button"
          class="stepper-item"
          :class="{
            'is-active': currentStep === 1,
            'is-done': currentStep > 1,
          }"
          @click="goToStep(1)"
        >
          <span class="stepper-index">
            <i v-if="currentStep > 1" class="ri-check-line" />
            <template v-else>1</template>
          </span>
          <span class="stepper-text">
            <strong>上传余额表</strong>
            <small>导入原代账 Excel 或手工填报</small>
          </span>
        </button>

        <span class="stepper-connector" aria-hidden="true" />

        <button
          type="button"
          class="stepper-item"
          :class="{
            'is-active': currentStep === 2,
            'is-done': currentStep > 2,
          }"
          @click="goToStep(2)"
        >
          <span class="stepper-index">
            <i v-if="currentStep > 2" class="ri-check-line" />
            <template v-else>2</template>
          </span>
          <span class="stepper-text">
            <strong>核对与配平</strong>
            <small>确认映射、借贷平衡与银行账户</small>
          </span>
        </button>

        <span class="stepper-connector" aria-hidden="true" />

        <button
          type="button"
          class="stepper-item"
          :class="{
            'is-active': currentStep === 3,
            'is-disabled': !isBalanced || hasOpeningYtdBlock,
          }"
          :disabled="!isBalanced || hasOpeningYtdBlock"
          @click="goToStep(3)"
        >
          <span class="stepper-index">3</span>
          <span class="stepper-text">
            <strong>体检确认并锁定</strong>
            <small>查看风险底稿，一键下载并锁定</small>
          </span>
        </button>
      </div>

      <!-- ==================== Step 1：上传余额表 ==================== -->
      <NSpin v-if="!showCompletedState && currentStep === 1" :show="loading">
        <div class="surface-card blank-onboarding-card">
          <div class="blank-onboarding-head">
            <div>
              <h3>
                {{ viewStore.isBoss ? '第一步：把原代账的科目余额表传进来' : `导入科目余额表（期间 ${expectedPeriodLabel}）` }}
              </h3>
              <p>
                {{
                  viewStore.isBoss
                    ? `向原代账或会计要一份 Excel 版末级科目余额表（截至 ${expectedPeriodLabel}），拖进来系统自动匹配科目与往来明细。`
                    : '支持主流代账与财务软件导出的 Excel 余额表（资产负债取期末余额，损益取本年累计发生额）。'
                }}
              </p>
            </div>
            <NButton text size="small" type="primary" @click="handleDownloadTemplate">
              <template #icon><i class="ri-download-2-line" /></template>
              下载空白模板
            </NButton>
          </div>

          <FileDropzone
            accept=".xlsx,.xls"
            icon="ri-file-excel-2-line"
            title="点击或拖拽原代账科目余额表（.xlsx / .xls）"
            subtitle="支持金蝶、用友、柠檬云、亿企赢等导出表，自动识别科目编码、名称与借贷金额"
            :loading="loading"
            @file="processOpeningFile"
            @error="message.error($event)"
          />

          <!-- 内联期间不符提示（替代弹窗阻断） -->
          <div v-if="periodCheck && !periodCheck.ok" class="import-period-gate">
            <NAlert :type="zeroOpening ? 'info' : 'error'" :bordered="false">
              {{ periodCheck.message }}
            </NAlert>
            <div class="period-meta">
              <span v-if="statementPeriod">已识别表格期间：<strong>{{ statementPeriod.label }}</strong></span>
              <span v-else>
                未能从表头识别期间，
                <NButton text size="tiny" type="primary" @click="handleDownloadTemplate">下载模板</NButton>
                整理后重导，或在下方手动指定截止月。
              </span>
            </div>
            <div v-if="!statementPeriod && cutoffOptions.length > 0" class="period-cutoff-row">
              <span>这份表截止到：</span>
              <NSelect v-model:value="cutoffMonth" :options="cutoffOptions" size="small" style="width: 130px;" />
              <NButton size="small" type="primary" secondary @click="applyCutoffSelection">
                按所选月份重新校验
              </NButton>
            </div>
            <p v-else-if="!zeroOpening" class="period-help">
              请重新导出 {{ expectedPeriodLabel }} 的科目余额表，或点击右上角「修改启用月」调整建账期间。
            </p>
          </div>

          <!-- 可折叠：向原代账要表话术 -->
          <div class="agency-request-box">
            <div class="agency-request-head">
              <button
                type="button"
                class="agency-collapse-toggle"
                :aria-expanded="agencyCopyExpanded"
                @click="agencyCopyExpanded = !agencyCopyExpanded"
              >
                <i class="ri-chat-3-line" aria-hidden="true" />
                <span>还没拿到表？一键复制向原代账要表话术</span>
                <i
                  :class="agencyCopyExpanded ? 'ri-arrow-up-s-line' : 'ri-arrow-down-s-line'"
                  class="collapse-chevron"
                  aria-hidden="true"
                />
              </button>
              <NButton size="tiny" type="primary" secondary @click="copyAgencyRequest">
                <template #icon><i class="ri-file-copy-line" /></template>
                一键复制话术
              </NButton>
            </div>

            <div v-if="agencyCopyExpanded" class="agency-request-body">
              <div class="agency-scene-switch" role="group" aria-label="选择要表沟通场景">
                <button
                  type="button"
                  class="agency-scene-btn"
                  :class="{ active: agencyRequestScene === 'check' }"
                  @click="agencyRequestScene = 'check'"
                >
                  先要表对账（推荐）
                </button>
                <button
                  type="button"
                  class="agency-scene-btn"
                  :class="{ active: agencyRequestScene === 'handover' }"
                  @click="agencyRequestScene = 'handover'"
                >
                  亲戚接手交接
                </button>
              </div>
              <p class="agency-request-preview">{{ agencyRequestText }}</p>
              <div class="agency-request-tip-row">
                <span class="agency-request-tip">
                  沟通技巧：先礼后兵，尽量别直接提「换了新代账/软件」引发拖延；拿到 Excel 直接拖入上方即可。
                </span>
                <NPopover trigger="click" placement="top-end" :style="{ maxWidth: '340px' }">
                  <template #trigger>
                    <button type="button" class="agency-help-trigger">对方拖延不给怎么办？</button>
                  </template>
                  <ul class="agency-help-popover">
                    <li><strong>优先要电子版</strong>：只要带末级明细的 Excel 科目余额表即可导入，发消息时不要附带本页面截图。</li>
                    <li><strong>依法要求移交</strong>：依据《代理记账管理办法》第 12 条，终止合作时原代账必须交接账务资料；有代理记账许可证的可向当地财政局反馈，无证代账可向市场监管（12315）投诉。</li>
                    <li><strong>交接后改权限</strong>：拿到资料后，建议尽快在电子税务局变更财务负责人及办税员。</li>
                  </ul>
                </NPopover>
              </div>
            </div>
          </div>

          <div class="blank-onboarding-footer">
            <div class="footer-left-group">
              <NButton size="small" secondary @click="enterManualEntry">
                <template #icon><i class="ri-edit-line" /></template>
                手工填写常用科目（{{ commonBalanceCount }} 项）
              </NButton>
              <NButton
                v-if="filledBalanceCount > 0 || filledYtdCount > 0"
                size="small"
                type="primary"
                secondary
                @click="currentStep = 2"
              >
                继续核对已填数据（{{ filledBalanceCount }} 项）
                <template #icon><i class="ri-arrow-right-line" /></template>
              </NButton>
            </div>
            <div class="footer-right-group">
              <NPopconfirm v-if="isMigrationCompany" @positive-click="switchToZeroStart">
                <template #trigger>
                  <NButton size="small" quaternary :loading="switchingToZeroStart">
                    无历史余额？转为从零起账
                  </NButton>
                </template>
                确认该账套无历史科目余额并转为「从零起账」？切换后将解除导入与记账限制（系统会记录本次变更审计日志）。
              </NPopconfirm>
              <NButton size="small" quaternary @click="router.push('/')">
                先去工作台看看
                <template #icon><i class="ri-arrow-right-line" /></template>
              </NButton>
            </div>
          </div>
        </div>
      </NSpin>

      <!-- ==================== Step 2：核对与配平（含已锁定只读明细展示） ==================== -->
      <template v-if="isLocked || (!showCompletedState && currentStep === 2)">
        <!-- 吸顶试算平衡监控栏 -->
        <div
          class="balance-summary-bar"
          :class="{
            'is-locked': isLocked,
            'is-balanced': !isLocked && isBalanced,
            'is-unbalanced': !isLocked && !isBalanced && (totalDebit > 0 || totalCredit > 0),
            'is-empty': !isLocked && totalDebit === 0 && totalCredit === 0,
          }"
        >
          <div class="summary-metrics">
            <div class="metric-item">
              <span class="metric-label">期初借方合计</span>
              <span class="metric-value">¥ {{ formatCurrency(totalDebit) }}</span>
            </div>
            <div class="metric-divider" />
            <div class="metric-item">
              <span class="metric-label">期初贷方合计</span>
              <span class="metric-value">¥ {{ formatCurrency(totalCredit) }}</span>
            </div>
            <div class="metric-divider" />
            <div class="metric-item">
              <span class="metric-label">{{ viewStore.isBoss ? '借贷差额' : '借贷试算差额' }}</span>
              <span
                class="metric-value"
                :class="{
                  'text-income': isBalanced,
                  'text-expense': !isBalanced && (totalDebit > 0 || totalCredit > 0),
                }"
              >
                ¥ {{ formatCurrency(Math.abs(balanceDiff)) }}
                <small v-if="!isBalanced && balanceDiff !== 0" class="diff-side-hint">
                  （{{ balanceDiff > 0 ? '借方多出' : '贷方多出' }}）
                </small>
              </span>
            </div>

            <template v-if="isMidYear">
              <div class="metric-divider" />
              <div class="metric-item">
                <template v-if="ytdProfitCheck.hasYtd">
                  <span class="metric-label">
                    {{ ytdStartMonth }}-{{ Math.max(1, startMonthNum - 1) }}月损益累计净利润
                  </span>
                  <span
                    class="metric-value"
                    :class="ytdProfitCheck.ytdGrossNetProfit >= 0 ? 'text-income' : 'text-expense'"
                  >
                    {{ ytdProfitCheck.ytdGrossNetProfit >= 0 ? '+' : '-' }}¥ {{ formatCurrency(Math.abs(ytdProfitCheck.ytdGrossNetProfit)) }}
                    <small class="metric-sub-note">
                      <template v-if="!ytdProfitCheck.consistent">
                        与 3103 相差 ¥{{ formatCurrency(Math.abs(ytdProfitCheck.diff)) }}
                      </template>
                      <template v-else-if="Math.abs(ytdNetProfit) < 0.01">
                        与期初 3103 一致
                      </template>
                      <template v-else>
                        自动转入 3103
                      </template>
                    </small>
                  </span>
                </template>
                <template v-else>
                  <span class="metric-label">
                    {{ ytdStartMonth }}-{{ Math.max(1, startMonthNum - 1) }}月损益累计
                  </span>
                  <span class="metric-value">
                    待录入
                    <small class="metric-sub-note">未导 YTD 发生额</small>
                  </span>
                </template>
              </div>
            </template>
          </div>

          <div class="summary-verdict">
            <span v-if="isLocked" class="verdict-badge badge-locked">
              <i class="ri-shield-check-line" />
              {{ viewStore.isBoss ? '初始余额已锁定' : '期初已过账锁定' }}
            </span>
            <template v-else-if="isBalanced && hasOpeningYtdBlock">
              <span class="verdict-badge badge-warning">
                <i class="ri-error-warning-line" />
                {{ unmatchedYtdRows.length > 0 ? `有 ${unmatchedYtdRows.length} 项损益待映射` : '损益累计与本年利润不平' }}
              </span>
              <NButton
                v-if="unmatchedYtdRows.length === 0"
                type="warning"
                size="small"
                @click="activeTab = 'ytd'; bossDetailsExpanded = true"
              >
                核对损益累计
              </NButton>
            </template>
            <span v-else-if="isBalanced" class="verdict-badge badge-balanced">
              <i class="ri-checkbox-circle-line" />
              {{ viewStore.isBoss ? '账已配平 · 可进入期初体检' : '借贷平衡 · 可进入期初体检' }}
            </span>
            <span v-else-if="totalDebit === 0 && totalCredit === 0" class="verdict-badge badge-empty">
              <i class="ri-information-line" />
              待录入或导入期初余额
            </span>
            <span v-else class="verdict-badge badge-unbalanced">
              <i class="ri-error-warning-line" />
              {{ viewStore.isBoss ? '尚未配平' : '借贷未平' }} · 差额 ¥{{ formatCurrency(Math.abs(balanceDiff)) }}
            </span>

            <NButton
              v-if="hasAuditTools"
              size="small"
              secondary
              @click="openAuditTools()"
            >
              <template #icon><i class="ri-table-line" /></template>
              核对工具
            </NButton>
            <NButton
              v-if="!isLocked"
              size="small"
              quaternary
              @click="triggerUpload"
            >
              <template #icon><i class="ri-upload-2-line" /></template>
              重新上传
            </NButton>
          </div>

          <div
            v-if="!isLocked && hasOpeningYtdBlock"
            class="unmatched-impact-hint is-blocking"
          >
            <i class="ri-error-warning-line" />
            <span v-if="unmatchedYtdRows.length > 0">
              还有 {{ unmatchedYtdRows.length }} 项 {{ ytdStartMonth }}-{{ Math.max(1, startMonthNum - 1) }} 月损益科目未完成映射；
              <template v-if="ytdProfitCheck.hasYtd && !ytdProfitCheck.consistent">
                已导入损益净利润（¥{{ formatCurrency(ytdProfitCheck.ytdGrossNetProfit) }}）与期初本年利润 3103（¥{{ formatCurrency(ytdProfitCheck.effective3103Net) }}）相差 ¥{{ formatCurrency(Math.abs(ytdProfitCheck.diff)) }}。
              </template>
              请在下方「待确认映射」完成指定并重算，避免利润表漏记费用。
            </span>
            <span v-else>
              {{ ytdStartMonth }}-{{ Math.max(1, startMonthNum - 1) }} 月损益累计净利润（¥{{ formatCurrency(ytdProfitCheck.ytdGrossNetProfit) }}）与期初本年利润 3103（¥{{ formatCurrency(ytdProfitCheck.effective3103Net) }}）相差 ¥{{ formatCurrency(Math.abs(ytdProfitCheck.diff)) }}，请核对损益累计与本年利润后再继续。
            </span>
          </div>

          <div
            v-if="!isLocked && !isBalanced && unmatchedBalanceImpact.count > 0"
            class="unmatched-impact-hint"
            :class="{ 'is-exact': diffExplainedByUnmatched }"
          >
            <i class="ri-links-line" />
            <span v-if="diffExplainedByUnmatched">
              差额全部来自下方 {{ unmatchedBalanceImpact.count }} 个未匹配的资产/负债科目（合计
              ¥{{ formatCurrency(Math.abs(unmatchedBalanceImpact.net)) }}）。指定映射并点击「按当前映射重新计算」后即可配平。
            </span>
            <span v-else>
              有 {{ unmatchedBalanceImpact.count }} 个未匹配的资产/负债科目（合计
              ¥{{ formatCurrency(Math.abs(unmatchedBalanceImpact.net)) }}）未计入合计，请先在下方完成映射，其余差额可手工核对。
            </span>
          </div>
        </div>

        <!-- 内联「待确认映射」卡片（替代原 1120px 巨型弹窗） -->
        <div
          v-if="!isLocked && unmatchedRows.length > 0"
          class="surface-card inline-mapping-card"
        >
          <div class="inline-mapping-head">
            <div class="inline-mapping-title-group">
              <span class="inline-mapping-badge">
                <i class="ri-links-line" />
                待确认映射（{{ unmatchedRows.length }} 项）
              </span>
              <span
                v-if="unmatchedBalanceRows.length > 0"
                class="mapping-preview-pill"
                :class="{ balanced: Math.abs(projectedDiffAfterMapping) <= 0.01 }"
              >
                已选 {{ mappedBalanceSelectedCount }} / {{ unmatchedBalanceRows.length }} 项资产负债 · 预计重算后差额 ¥{{ formatCurrency(Math.abs(projectedDiffAfterMapping)) }}
              </span>
            </div>
            <div class="inline-mapping-actions">
              <NButton
                v-if="activeTrialBalanceRows.length > 0"
                size="small"
                quaternary
                @click="openAuditTools('trial')"
              >
                对照原表
              </NButton>
              <NButton
                size="small"
                type="primary"
                :loading="loading"
                @click="reapplyMapping"
              >
                <template #icon><i class="ri-refresh-line" /></template>
                按当前映射重新计算
              </NButton>
            </div>
          </div>

          <p class="mapping-tip">
            标注「系统建议」的已按科目名称预填，核对或补选后点击「按当前映射重新计算」立即生效；支持直接搜索系统科目。
          </p>

          <div class="mapping-list">
            <div v-for="group in unmatchedMappingGroups" :key="group.key" class="mapping-group">
              <div class="mapping-group-title">{{ group.title }}</div>
              <div
                v-for="row in group.rows"
                :key="mappingKeyOf(row)"
                class="mapping-item"
                :class="{ 'mapping-item-highlighted': highlightedMappingKey === mappingKeyOf(row) }"
              >
                <div class="mapping-source">
                  <span class="source-code">{{ row.originalCode || '—' }}</span>
                  <span class="source-name" :title="row.originalName">{{ row.originalName || '—' }}</span>
                  <span class="source-amount">
                    ({{ row.debit > 0 ? `借 ¥${formatCurrency(row.debit)}` : `贷 ¥${formatCurrency(row.credit)}` }})
                  </span>
                </div>
                <span class="mapping-badge" :class="`tone-${mappingSourceBadge(row).tone}`">
                  {{ mappingSourceBadge(row).label }}
                </span>
                <i class="ri-arrow-right-line mapping-arrow" />
                <NSelect
                  v-model:value="mappingOverrides[mappingKeyOf(row)]"
                  :options="leafAccountOptions"
                  filterable
                  clearable
                  placeholder="搜索或指定本账套科目"
                  size="small"
                  style="width: 260px;"
                />
              </div>
            </div>
          </div>

          <div v-if="nonDuplicateImportWarnings.length" class="warnings-box">
            <span class="warning-title">其他导入提示（{{ nonDuplicateImportWarnings.length }}）：</span>
            <ul class="warning-list">
              <li v-for="w in nonDuplicateImportWarnings.slice(0, 4)" :key="w">{{ w }}</li>
              <li v-if="nonDuplicateImportWarnings.length > 4">...其余 {{ nonDuplicateImportWarnings.length - 4 }} 项</li>
            </ul>
          </div>
        </div>

        <!-- 内联：识别到的多对公银行账户建档卡片 -->
        <div
          v-if="!isLocked && detectedBankAccounts.length > 0"
          class="surface-card detected-bank-card"
        >
          <div class="detected-bank-header">
            <div class="detected-bank-title">
              <span>
                <i class="ri-bank-card-line" aria-hidden="true" />
                识别到 {{ detectedBankAccounts.length }} 个对公银行账户
              </span>
              <span class="detected-bank-sub">
                总账仍汇总计入 1002，锁定期初时自动建档并保留各户期初余额，便于后续按卡对账
              </span>
            </div>
            <NSwitch v-model:value="syncDetectedBankAccounts" size="small">
              <template #checked>同步建档</template>
              <template #unchecked>暂不建档</template>
            </NSwitch>
          </div>
          <div v-if="syncDetectedBankAccounts" class="detected-bank-list">
            <div v-for="acct in detectedBankAccounts" :key="acct.original_code + acct.name" class="detected-bank-row">
              <span class="detected-bank-name">{{ acct.name }}</span>
              <NTag size="small" :bordered="false" :type="acct.account_type === 'basic' ? 'info' : 'default'">
                {{ acct.account_type === 'basic' ? '基本户' : '一般户' }}
              </NTag>
              <span v-if="acct.account_no" class="detected-bank-no">尾号 {{ acct.account_no.slice(-4) }}</span>
              <span class="detected-bank-bal">¥{{ formatCurrency(Number(acct.opening_balance)) }}</span>
            </div>
            <div v-if="detectedBankAccountsMismatch" class="detected-bank-warn">
              各户期初合计（¥{{ formatCurrency(detectedBankAccountsTotal) }}）与 1002 期初余额（¥{{ formatCurrency(openingBank1002Total) }}）不一致，锁定后请在银行对账页「银行账户」核对。
            </div>
          </div>
        </div>

        <!-- 固定资产期初卡片接续与对账提示条 -->
        <div v-if="hasFixedAssetNotice" class="surface-card fixed-asset-notice-card">
          <div class="fa-notice-left">
            <i class="ri-computer-line fa-notice-icon" />
            <div class="fa-notice-content">
              <span class="fa-notice-title">
                固定资产期初卡片接续
                <NTag size="tiny" :type="fixedAssets.length > 0 ? 'success' : 'warning'" :bordered="false" style="margin-left: 6px">
                  {{ fixedAssets.length > 0 ? `已关联 ${fixedAssets.length} 张卡片` : '待接续资产卡片' }}
                </NTag>
              </span>
              <span class="fa-notice-desc">
                原值卡片合计：¥{{ formatCurrency(fixedAssetCardCostTotal) }}（1601 借方：¥{{ formatCurrency(acct1601Debit) }}）
                · 累计折旧卡片合计：¥{{ formatCurrency(fixedAssetCardDeprTotal) }}（1602 贷方：¥{{ formatCurrency(acct1602Credit) }}）
              </span>
            </div>
          </div>
          <div class="fa-notice-right">
            <span
              v-if="fixedAssetCostMatched && fixedAssetDeprMatched"
              class="fa-status-pill pill-match"
            >
              <i class="ri-checkbox-circle-line" />
              卡片与总账科目完全吻合
            </span>
            <span v-else class="fa-status-pill pill-mismatch">
              <i class="ri-error-warning-line" />
              {{ !fixedAssetCostMatched ? '原值与 1601 不一致' : '折旧与 1602 不一致' }}
            </span>
          </div>
        </div>

        <!-- 老板视角核心经营汇总卡（已平衡时默认折叠 30+ 行借贷明细表） -->
        <div v-if="showBossSummaryCards" class="surface-card boss-summary-card">
          <div class="boss-summary-head">
            <div>
              <h4>期初资产负债概览</h4>
              <p>已导入并配平 {{ bossSummary.filledCount }} 项有余额科目，核对大数无误即可进入下一步体检。</p>
            </div>
            <NButton
              size="small"
              secondary
              @click="bossDetailsExpanded = !bossDetailsExpanded"
            >
              <template #icon>
                <i :class="bossDetailsExpanded ? 'ri-eye-off-line' : 'ri-list-check-2'" />
              </template>
              {{ bossDetailsExpanded ? '收起科目明细' : `展开科目明细（${filledBalanceCount} 项）` }}
            </NButton>
          </div>
          <div class="boss-kpi-grid">
            <div class="boss-kpi-item is-highlight">
              <span class="boss-kpi-label">货币资金（现金 + 银行）</span>
              <strong class="boss-kpi-value">¥ {{ formatCurrency(bossSummary.cashTotal) }}</strong>
            </div>
            <div class="boss-kpi-item">
              <span class="boss-kpi-label">资产总计</span>
              <strong class="boss-kpi-value">¥ {{ formatCurrency(bossSummary.assetTotal) }}</strong>
            </div>
            <div class="boss-kpi-item">
              <span class="boss-kpi-label">负债总计</span>
              <strong class="boss-kpi-value">¥ {{ formatCurrency(bossSummary.liabilityTotal) }}</strong>
            </div>
            <div class="boss-kpi-item">
              <span class="boss-kpi-label">所有者权益</span>
              <strong class="boss-kpi-value">¥ {{ formatCurrency(bossSummary.equityTotal) }}</strong>
            </div>
          </div>
        </div>

        <!-- 主科目明细表（最多 2 个 Tab：资产负债期初 / 损益本年累计） -->
        <NSpin v-if="shouldShowLedgerTable" :show="loading">
          <div class="surface-card ledger-table-card">
            <div class="sheet-tabs-bar">
              <div class="sheet-tabs">
                <button
                  type="button"
                  class="sheet-tab-btn"
                  :class="{ active: activeTab === 'balance' }"
                  @click="activeTab = 'balance'"
                >
                  <i class="ri-scales-3-line" />
                  <span>资产负债期初</span>
                  <span class="tab-count">{{ filledBalanceCount }} / {{ balanceItems.length }}</span>
                </button>

                <button
                  v-if="isMidYear || filledYtdCount > 0"
                  type="button"
                  class="sheet-tab-btn"
                  :class="{ active: activeTab === 'ytd' }"
                  @click="activeTab = 'ytd'"
                >
                  <i class="ri-line-chart-line" />
                  <span>损益本年累计（{{ ytdStartMonth }}-{{ Math.max(1, startMonthNum - 1) }}月）</span>
                  <span class="tab-count">{{ filledYtdCount }} / {{ ytdItems.length }}</span>
                </button>
              </div>

              <div class="toolbar-right">
                <NInput
                  v-model:value="searchQuery"
                  placeholder="搜索科目代码、名称或客商..."
                  clearable
                  size="small"
                  style="width: 220px"
                >
                  <template #prefix><i class="ri-search-line" /></template>
                </NInput>

                <label class="only-filled-toggle">
                  <NSwitch v-model:value="onlyFilled" size="small" />
                  <span>仅看已填项</span>
                </label>
              </div>
            </div>

            <div class="sub-filter-bar">
              <template v-if="activeTab === 'balance'">
                <div class="category-pills">
                  <div class="scope-switch" role="group" aria-label="科目范围">
                    <button
                      type="button"
                      class="pill-btn"
                      :class="{ active: accountScope === 'common' }"
                      @click="accountScope = 'common'"
                    >
                      常用科目（{{ commonBalanceCount }}）
                    </button>
                    <button
                      type="button"
                      class="pill-btn"
                      :class="{ active: accountScope === 'all' }"
                      @click="accountScope = 'all'"
                    >
                      全部科目（{{ balanceItems.length }}）
                    </button>
                  </div>
                  <span class="pill-divider" />
                  <button
                    type="button"
                    class="pill-btn"
                    :class="{ active: categoryFilter === 'all' }"
                    @click="categoryFilter = 'all'"
                  >
                    全部分类
                  </button>
                  <button
                    type="button"
                    class="pill-btn"
                    :class="{ active: categoryFilter === 'asset' }"
                    @click="categoryFilter = 'asset'"
                  >
                    资产及成本类
                  </button>
                  <button
                    type="button"
                    class="pill-btn"
                    :class="{ active: categoryFilter === 'liability' }"
                    @click="categoryFilter = 'liability'"
                  >
                    负债类
                  </button>
                  <button
                    type="button"
                    class="pill-btn"
                    :class="{ active: categoryFilter === 'equity' }"
                    @click="categoryFilter = 'equity'"
                  >
                    所有者权益类
                  </button>
                </div>
                <span class="rule-hint">
                  <i class="ri-information-line" />
                  {{
                    viewStore.isBoss
                      ? '输入任意一侧金额即可；应收/应付可填写客户或供应商名称'
                      : '同行借贷自动互斥；应收/应付等往来科目可填写客商名称'
                  }}
                </span>
              </template>

              <template v-else>
                <div class="category-pills">
                  <button
                    type="button"
                    class="pill-btn"
                    :class="{ active: ytdCategoryFilter === 'all' }"
                    @click="ytdCategoryFilter = 'all'"
                  >
                    全部损益科目（{{ ytdItems.length }}）
                  </button>
                  <button
                    type="button"
                    class="pill-btn"
                    :class="{ active: ytdCategoryFilter === 'revenue' }"
                    @click="ytdCategoryFilter = 'revenue'"
                  >
                    收入收益类
                  </button>
                  <button
                    type="button"
                    class="pill-btn"
                    :class="{ active: ytdCategoryFilter === 'expense' }"
                    @click="ytdCategoryFilter = 'expense'"
                  >
                    成本费用类
                  </button>
                </div>
                <span class="rule-hint">
                  <i class="ri-information-line" />
                  年中建账保存时，系统自动将 {{ ytdStartMonth }}-{{ Math.max(1, startMonthNum - 1) }} 月累计损益差额配平至「3103 本年利润」
                </span>
              </template>
            </div>

            <!-- 表格 1：资产负债期初明细表 -->
            <div v-if="activeTab === 'balance'" class="table-container">
              <table class="balance-table">
                <thead>
                  <tr>
                    <th class="col-code">科目代码</th>
                    <th class="col-name">科目名称</th>
                    <th class="col-dir">默认方向</th>
                    <th class="col-partner">往来客商（选填）</th>
                    <th class="col-amount">
                      期初借方余额（元）
                      <SoloFieldHelp term="期初余额" />
                    </th>
                    <th class="col-amount">期初贷方余额（元）</th>
                  </tr>
                </thead>
                <tbody v-if="filteredBalanceItems.length > 0">
                  <tr
                    v-for="item in filteredBalanceItems"
                    :key="item.account_code + '|' + (item.partner_name || '')"
                    :class="{ 'row-filled': (item.debit_balance || 0) !== 0 || (item.credit_balance || 0) !== 0 }"
                  >
                    <td class="col-code">
                      <span>{{ item.account_code }}</span>
                      <span v-if="item.originalCode && item.originalCode !== item.account_code" class="col-code-orig">
                        原 {{ item.originalCode }}
                      </span>
                    </td>
                    <td class="col-name">
                      <span class="acct-name-text">{{ item.account_name || item.account_code }}</span>
                      <span class="acct-cat-tag">{{ getAccountCategoryLabel(item.account_code) }}</span>
                    </td>
                    <td class="col-dir">
                      <span
                        class="dir-badge"
                        :class="isCreditNormal(item.account_code) ? 'dir-credit' : 'dir-debit'"
                      >
                        {{ isCreditNormal(item.account_code) ? '贷' : '借' }}
                      </span>
                    </td>
                    <td class="col-partner" :title="item.partner_name || ''">
                      <NInput
                        v-if="supportsPartner(item.account_code)"
                        v-model:value="item.partner_name"
                        :disabled="isLocked"
                        :input-props="{ title: item.partner_name || '' }"
                        placeholder="客户或供应商名称"
                        size="small"
                      />
                      <span v-else class="no-partner">—</span>
                    </td>
                    <td class="col-amount">
                      <NInputNumber
                        :disabled="isLocked"
                        :value="item.debit_balance || null"
                        :min="0"
                        :precision="2"
                        :show-button="false"
                        placeholder="0.00"
                        size="small"
                        class="amount-input"
                        @update:value="(v) => handleBalanceDebitChange(item, v)"
                      />
                    </td>
                    <td class="col-amount">
                      <NInputNumber
                        :disabled="isLocked"
                        :value="item.credit_balance || null"
                        :min="0"
                        :precision="2"
                        :show-button="false"
                        placeholder="0.00"
                        size="small"
                        class="amount-input"
                        @update:value="(v) => handleBalanceCreditChange(item, v)"
                      />
                    </td>
                  </tr>
                </tbody>
                <tbody v-else>
                  <tr>
                    <td colspan="6" class="empty-table-cell">
                      <i class="ri-inbox-line" />
                      <span>当前筛选条件下暂无匹配科目</span>
                    </td>
                  </tr>
                </tbody>
                <tfoot>
                  <tr>
                    <td colspan="4" class="col-total">资产负债期初借贷合计</td>
                    <td class="col-amount total">¥ {{ formatCurrency(totalDebit) }}</td>
                    <td class="col-amount total">¥ {{ formatCurrency(totalCredit) }}</td>
                  </tr>
                </tfoot>
              </table>
            </div>

            <!-- 表格 2：损益本年累计发生额（年中建账） -->
            <div v-else class="table-container">
              <table class="balance-table">
                <thead>
                  <tr>
                    <th class="col-code">科目代码</th>
                    <th class="col-name">损益科目名称</th>
                    <th class="col-dir">科目性质</th>
                    <th class="col-amount">本年累计借方发生额（成本/费用）</th>
                    <th class="col-amount">本年累计贷方发生额（收入/收益）</th>
                  </tr>
                </thead>
                <tbody v-if="filteredYtdItems.length > 0">
                  <tr
                    v-for="item in filteredYtdItems"
                    :key="item.account_code"
                    :class="{ 'row-filled': (item.debit_balance || 0) !== 0 || (item.credit_balance || 0) !== 0 }"
                  >
                    <td class="col-code">
                      <span>{{ item.account_code }}</span>
                      <span v-if="item.originalCode && item.originalCode !== item.account_code" class="col-code-orig">
                        原 {{ item.originalCode }}
                      </span>
                    </td>
                    <td class="col-name">
                      <span class="acct-name-text">{{ item.account_name || item.account_code }}</span>
                      <span class="acct-cat-tag">{{ getAccountCategoryLabel(item.account_code) }}</span>
                    </td>
                    <td class="col-dir">
                      <span
                        class="dir-badge"
                        :class="isCreditNormal(item.account_code) ? 'dir-credit' : 'dir-debit'"
                      >
                        {{ isCreditNormal(item.account_code) ? '贷（收入）' : '借（费用）' }}
                      </span>
                    </td>
                    <td class="col-amount">
                      <NInputNumber
                        :disabled="isLocked"
                        :value="item.debit_balance || null"
                        :min="0"
                        :precision="2"
                        :show-button="false"
                        placeholder="0.00"
                        size="small"
                        class="amount-input"
                        @update:value="(v) => handleYtdDebitChange(item, v)"
                      />
                    </td>
                    <td class="col-amount">
                      <NInputNumber
                        :disabled="isLocked"
                        :value="item.credit_balance || null"
                        :min="0"
                        :precision="2"
                        :show-button="false"
                        placeholder="0.00"
                        size="small"
                        class="amount-input"
                        @update:value="(v) => handleYtdCreditChange(item, v)"
                      />
                    </td>
                  </tr>
                </tbody>
                <tbody v-else>
                  <tr>
                    <td colspan="5" class="empty-table-cell">
                      <i class="ri-inbox-line" />
                      <span>当前筛选条件下暂无匹配损益科目</span>
                    </td>
                  </tr>
                </tbody>
                <tfoot>
                  <tr>
                    <td colspan="3" class="col-total">
                      本年累计损益合计（差额 ¥{{ formatCurrency(Math.abs(ytdNetProfit)) }} 自动转入 3103 本年利润）
                    </td>
                    <td class="col-amount total">¥ {{ formatCurrency(ytdTotalDebit) }}</td>
                    <td class="col-amount total">¥ {{ formatCurrency(ytdTotalCredit) }}</td>
                  </tr>
                </tfoot>
              </table>
            </div>
          </div>
        </NSpin>

        <!-- Step 2 底部操作栏 -->
        <div v-if="!isLocked" class="step-footer-bar">
          <NButton size="medium" secondary @click="currentStep = 1">
            <template #icon><i class="ri-arrow-left-line" /></template>
            上一步：重新上传
          </NButton>
          <div class="step-footer-right">
            <span v-if="!isBalanced" class="step-footer-hint">
              请先配平期初借贷余额后再进入体检
            </span>
            <span v-else-if="hasOpeningYtdBlock" class="step-footer-hint is-warn">
              请先处理上方损益累计映射或利润差额
            </span>
            <NButton
              type="primary"
              size="medium"
              :disabled="!isBalanced || hasOpeningYtdBlock"
              @click="proceedToStep3"
            >
              下一步：期初体检与锁定
              <template #icon><i class="ri-arrow-right-line" /></template>
            </NButton>
          </div>
        </div>
      </template>

      <!-- ==================== Step 3：体检确认并锁定（单按钮合并下载 PDF + 锁账） ==================== -->
      <div v-if="!showCompletedState && currentStep === 3" class="step3-container">
        <div class="surface-card step3-workpaper-card">
          <div v-if="previewBaselineLoading && !previewBaseline" class="step3-state-box">
            <NSpin size="medium" />
            <span>正在对当前期初余额进行健康体检并生成排查底稿...</span>
          </div>

          <div v-else-if="previewBaselineError && !previewBaseline" class="step3-state-box is-error">
            <i class="ri-error-warning-line" />
            <span>期初余额体检加载失败，请重试后再锁定期初</span>
            <NButton size="small" type="primary" secondary @click="fetchPreviewBaseline">
              重新体检
            </NButton>
          </div>

          <OpeningHealthBaselineWorkpaper
            v-else-if="previewBaseline"
            ref="inlineWorkpaperRef"
            :baseline="previewBaseline"
            :is-boss="viewStore.isBoss"
            :is-preview="true"
            :ai-loading="previewAiLoading"
            :company-name="currentCompany?.name || ''"
            @exported="handleBaselineExported"
          />
        </div>

        <!-- Step 3 吸底确认与锁定操作栏 -->
        <div class="step-footer-bar is-sticky">
          <NButton
            size="medium"
            secondary
            :disabled="saving || lockingWithPdf"
            @click="currentStep = 2"
          >
            <template #icon><i class="ri-arrow-left-line" /></template>
            返回上一步修改
          </NButton>

          <div class="step-footer-right">
            <span v-if="baselineExportRequired && !baselineExportedForCurrent" class="step-footer-hint">
              <i class="ri-file-pdf-2-line" />
              点击后将自动下载排查底稿 PDF 并锁定期初，便于后续按图索骥处理遗留问题
            </span>
            <span v-else-if="previewBaseline" class="step-footer-hint is-ok">
              <i class="ri-shield-check-line" />
              确认锁定后，本底稿将随期初凭证永久留痕归档
            </span>

            <NButton
              v-if="previewBaseline && !baselineExportRequired"
              size="medium"
              secondary
              :disabled="saving || lockingWithPdf"
              @click="handleOptionalPdfExport"
            >
              <template #icon><i class="ri-file-pdf-2-line" /></template>
              导出 PDF
            </NButton>

            <NButton
              type="primary"
              size="medium"
              :loading="saving || lockingWithPdf"
              :disabled="!previewBaseline"
              @click="handleStep3PrimaryLock"
            >
              <template #icon>
                <i :class="baselineExportRequired && !baselineExportedForCurrent ? 'ri-file-download-line' : 'ri-check-double-line'" />
              </template>
              <template v-if="baselineExportRequired && !baselineExportedForCurrent">
                下载排查底稿并锁定期初
              </template>
              <template v-else>
                {{ viewStore.isBoss ? '确认并锁定期初' : '生成并锁定期初凭证' }}
              </template>
            </NButton>
          </div>
        </div>
      </div>

      <!-- ==================== 二级「核对工具」抽屉（原表快照 + 期初对账） ==================== -->
      <NDrawer
        v-model:show="auditToolsDrawerVisible"
        :width="920"
        placement="right"
        :trap-focus="false"
      >
        <NDrawerContent title="期初核对工具（只读）" closable :native-scrollbar="false">
          <div class="audit-tools-tabs">
            <button
              v-if="activeTrialBalanceRows.length > 0"
              type="button"
              class="sheet-tab-btn"
              :class="{ active: auditToolsTab === 'trial' }"
              @click="auditToolsTab = 'trial'"
            >
              <i class="ri-table-line" />
              <span>科目余额表（原表）</span>
              <span class="tab-count">{{ activeTrialBalanceRows.length }} 行</span>
            </button>
            <button
              v-if="reconciliation.rows.length > 0 && (isMidYear || yearStartItems.length > 0)"
              type="button"
              class="sheet-tab-btn"
              :class="{ active: auditToolsTab === 'reconcile' }"
              @click="auditToolsTab = 'reconcile'"
            >
              <i class="ri-search-eye-line" />
              <span>期初对账（年初 → 期初）</span>
              <span class="tab-count">{{ reconciliation.movementCount }} / {{ reconciliation.rows.length }}</span>
            </button>
          </div>

          <div v-if="auditToolsTab === 'trial' && activeTrialBalanceRows.length > 0" class="audit-tools-pane">
            <p class="audit-tools-hint">
              原表逐行核对快照（只读，不随手工调整变化，也不参与凭证与报表取数）。
            </p>
            <TrialBalanceTable
              :rows="activeTrialBalanceRows"
              :columns="activeTrialBalanceColumns"
              :actionable-unmatched="!isLocked && unmatchedRows.length > 0"
              max-height="70vh"
              @select-unmatched="jumpToUnmatchedMapping"
            />
          </div>

          <div v-else class="audit-tools-pane">
            <p class="audit-tools-hint">
              年初余额取自导入快照；本年净变动 = 期初 − 年初，可直接与原科目余额表逐行对照。
            </p>
            <div v-if="!reconciliation.yearStartKnown" class="recon-warning">
              <i class="ri-error-warning-line" />
              <span>
                年初余额未导入：年中建账且账套里没有年初快照，无法核对「年初 → 期初」的变动。
              </span>
            </div>

            <div class="recon-summary">
              <div class="recon-card">
                <span class="recon-label">年初余额合计</span>
                <span class="recon-value">
                  {{ reconciliation.yearStartKnown
                    ? `借 ¥ ${formatCurrency(reconciliation.totals.yearStartDebit)} / 贷 ¥ ${formatCurrency(reconciliation.totals.yearStartCredit)}`
                    : '—' }}
                </span>
                <span
                  v-if="reconciliation.yearStartKnown"
                  class="recon-state"
                  :class="Math.abs(reconciliation.totals.yearStartDiff) <= 0.01 ? 'ok' : 'diff'"
                >
                  {{ Math.abs(reconciliation.totals.yearStartDiff) <= 0.01
                    ? '借贷平衡'
                    : `差额 ¥ ${formatCurrency(Math.abs(reconciliation.totals.yearStartDiff))}` }}
                </span>
              </div>

              <div class="recon-card">
                <span class="recon-label">本年净变动合计（推算）</span>
                <span class="recon-value">
                  {{ reconciliation.yearStartKnown
                    ? `借 ¥ ${formatCurrency(reconciliation.totals.movementDebit)} / 贷 ¥ ${formatCurrency(reconciliation.totals.movementCredit)}`
                    : '—' }}
                </span>
              </div>

              <div class="recon-card">
                <span class="recon-label">期初余额合计</span>
                <span class="recon-value">
                  借 ¥ {{ formatCurrency(reconciliation.totals.openingDebit) }} / 贷 ¥ {{ formatCurrency(reconciliation.totals.openingCredit) }}
                </span>
              </div>
            </div>

            <div class="table-container">
              <table class="balance-table recon-table">
                <thead>
                  <tr>
                    <th class="col-code">科目代码</th>
                    <th class="col-name">科目名称</th>
                    <th class="col-amount">年初借方</th>
                    <th class="col-amount">年初贷方</th>
                    <th class="col-amount">净变动借方</th>
                    <th class="col-amount">净变动贷方</th>
                    <th class="col-amount">期初借方</th>
                    <th class="col-amount">期初贷方</th>
                  </tr>
                </thead>
                <tbody v-if="reconciliation.rows.length > 0">
                  <tr
                    v-for="row in reconciliation.rows"
                    :key="row.account_code"
                    :class="{ 'row-filled': row.hasMovement }"
                  >
                    <td class="col-code">{{ row.account_code }}</td>
                    <td class="col-name">
                      <span class="acct-name-text">{{ row.account_name }}</span>
                      <span class="acct-cat-tag">{{ getAccountCategoryLabel(row.account_code) }}</span>
                    </td>
                    <td class="col-amount recon-amount">
                      {{ reconciliation.yearStartKnown ? amountOrDash(row.yearStartDebit) : '—' }}
                    </td>
                    <td class="col-amount recon-amount">
                      {{ reconciliation.yearStartKnown ? amountOrDash(row.yearStartCredit) : '—' }}
                    </td>
                    <td class="col-amount recon-amount">
                      {{ reconciliation.yearStartKnown ? amountOrDash(row.movementDebit) : '—' }}
                    </td>
                    <td class="col-amount recon-amount">
                      {{ reconciliation.yearStartKnown ? amountOrDash(row.movementCredit) : '—' }}
                    </td>
                    <td class="col-amount recon-amount">{{ amountOrDash(row.openingDebit) }}</td>
                    <td class="col-amount recon-amount">{{ amountOrDash(row.openingCredit) }}</td>
                  </tr>
                </tbody>
                <tbody v-else>
                  <tr>
                    <td colspan="8" class="empty-table-cell">
                      <i class="ri-inbox-line" />
                      <span>暂无可核对科目</span>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>
        </NDrawerContent>
      </NDrawer>

      <!-- ==================== 短信二次认证弹窗（仅用于冲销并重设期初） ==================== -->
      <NModal
        v-model:show="stepUpVisible"
        preset="card"
        :title="viewStore.isBoss ? '短信验证：解锁并重设期初' : '短信验证：冲销并重设期初凭证'"
        style="max-width: 440px"
      >
        <NFormItem label="冲销重设原因">
          <NInput v-model:value="resetReason" placeholder="例如：补录往来期初或修正借贷余额" />
        </NFormItem>
        <NFormItem label="已绑定手机号">
          <div v-if="boundPhone" class="bound-phone-pill">
            <i class="ri-smartphone-line" aria-hidden="true" />
            <span class="bound-phone-num">{{ maskPhone(boundPhone) }}</span>
            <span class="bound-phone-tag">当前账号自动带入</span>
          </div>
          <div v-else class="bound-phone-missing">
            当前账号尚未绑定手机号，请先前往「我的」绑定手机号后再操作。
          </div>
        </NFormItem>
        <NFormItem label="短信验证码">
          <NSpace :wrap="false" style="width: 100%">
            <NInput v-model:value="code" placeholder="请输入 6 位验证码" :disabled="!boundPhone" />
            <NButton :loading="sendingCode" :disabled="!boundPhone || sendingCode || codeCountdown > 0" @click="sendCode">
              {{ codeCountdown > 0 ? `${codeCountdown}s 后重发` : '发送验证码' }}
            </NButton>
          </NSpace>
        </NFormItem>
        <p class="step-up-note">
          <template v-if="viewStore.isBoss">
            确认后将解锁当前期初余额以便重新编辑或导入，系统底层会自动保留原期初的红字冲销记录以保证账目可追溯；原期初健康基线快照也会随原凭证留痕归档，重新锁定期初后将自动生成新的健康基线。
          </template>
          <template v-else>
            确认后系统将对当前已过账的<strong>期初凭证（含年中累计损益过渡凭证）</strong>生成红字冲销分录，并解除期初锁定以便重新编辑；原期初健康基线快照也会随原凭证留痕归档，重新锁定期初后将自动生成新的健康基线。
          </template>
        </p>
        <NSpace justify="end">
          <NButton @click="stepUpVisible = false">取消</NButton>
          <NButton
            type="error"
            :loading="saving"
            :disabled="!boundPhone"
            @click="confirmResetAction"
          >
            {{ viewStore.isBoss ? '确认解锁并重设' : '确认冲销并解锁' }}
          </NButton>
        </NSpace>
      </NModal>

      <!-- 锁后回溯底稿抽屉 -->
      <OpeningHealthBaselineDrawer
        v-model:show="baselineDrawerVisible"
        :baseline="healthBaseline"
        :is-preview="false"
        :is-boss="viewStore.isBoss"
        :company-name="currentCompany?.name || ''"
        :voucher-no="voucherNo || ''"
      />
    </div>
  </div>
</template>

<style scoped>
.opening-page {
  max-width: var(--page-width);
  margin: 0 auto;
  padding-bottom: 48px;
  width: 100%;
  box-sizing: border-box;
}

.legacy-tab-pane {
  animation: fadeIn 0.15s ease-in-out;
}
@keyframes fadeIn {
  from { opacity: 0; transform: translateY(4px); }
  to { opacity: 1; transform: translateY(0); }
}

.page-header {
  flex-wrap: wrap;
}
.title-section {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.title-with-badge {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.status-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 500;
}
.pill-locked {
  background: var(--solo-income-bg);
  color: var(--solo-income);
}
.page-header-right {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.period-chip-bar {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  padding: 6px 12px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
}
.period-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  color: var(--solo-text-primary);
  font-variant-numeric: tabular-nums;
}
.period-chip i {
  color: var(--solo-primary);
}
.period-popover-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.period-popover-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.period-popover-field label {
  font-size: 12px;
  font-weight: 600;
  color: var(--solo-text-secondary);
}
.period-popover-tip {
  margin: 0;
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--solo-text-muted);
}

/* 3 步线性 Stepper */
.stepper-bar {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 16px;
  margin-bottom: 16px;
  border-radius: var(--solo-radius-lg);
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
}
.stepper-item {
  flex: 1;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 12px;
  border-radius: var(--solo-radius);
  border: 1px solid transparent;
  background: transparent;
  text-align: left;
  cursor: pointer;
  transition: background-color 0.15s ease, border-color 0.15s ease;
}
.stepper-item:hover:not(:disabled) {
  background: var(--solo-bg-page);
}
.stepper-item.is-active {
  background: var(--solo-bg-blue-soft);
  border-color: var(--solo-primary);
}
.stepper-item.is-disabled {
  opacity: 0.52;
  cursor: not-allowed;
}
.stepper-index {
  width: 26px;
  height: 26px;
  border-radius: 999px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 12.5px;
  font-weight: 700;
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
  flex-shrink: 0;
}
.stepper-item.is-active .stepper-index {
  background: var(--solo-primary);
  color: #fff;
}
.stepper-item.is-done .stepper-index {
  background: var(--solo-income-bg);
  color: var(--solo-income);
}
.stepper-text {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}
.stepper-text strong {
  font-size: 13.5px;
  font-weight: 650;
  color: var(--solo-text-primary);
}
.stepper-text small {
  font-size: 11.5px;
  color: var(--solo-text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.stepper-connector {
  width: 24px;
  height: 1px;
  background: var(--solo-border);
  flex-shrink: 0;
}

/* 通用平面卡片 */
.surface-card {
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg);
  margin-bottom: 16px;
}

/* Step 1 上传卡 */
.blank-onboarding-card {
  padding: 20px 24px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.blank-onboarding-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}
.blank-onboarding-head h3 {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
  color: var(--solo-text-primary);
}
.blank-onboarding-head p {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--solo-text-secondary);
  line-height: 1.5;
}
.import-period-gate {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 14px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-page);
  border: 1px solid var(--solo-border);
  font-size: 13px;
}
.period-meta {
  color: var(--solo-text-secondary);
}
.period-cutoff-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.period-help {
  margin: 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--solo-text-muted);
}

.agency-request-box {
  padding: 10px 14px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border-light);
}
.agency-request-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.agency-collapse-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border: none;
  background: transparent;
  padding: 2px 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--solo-text-primary);
  cursor: pointer;
}
.agency-collapse-toggle i:first-child {
  color: var(--solo-primary);
}
.collapse-chevron {
  color: var(--solo-text-muted);
  font-size: 16px;
}
.agency-request-body {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--solo-border-light);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.agency-scene-switch {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px;
  width: fit-content;
  border-radius: var(--solo-radius-sm);
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border-light);
}
.agency-scene-btn {
  border: none;
  background: transparent;
  padding: 3px 9px;
  border-radius: calc(var(--solo-radius-sm) - 2px);
  font-size: 12px;
  line-height: 1.3;
  color: var(--solo-text-secondary);
  cursor: pointer;
}
.agency-scene-btn.active {
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
  font-weight: 600;
}
.agency-request-preview {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--solo-text-secondary);
  white-space: pre-line;
}
.agency-request-tip-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.agency-request-tip {
  font-size: 12px;
  color: var(--solo-text-muted);
}
.agency-help-trigger {
  border: none;
  background: transparent;
  padding: 0;
  font-size: 12px;
  color: var(--solo-primary);
  cursor: pointer;
  white-space: nowrap;
}
.agency-help-trigger:hover {
  text-decoration: underline;
}
.agency-help-popover {
  margin: 0;
  padding-left: 16px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--solo-text-secondary);
}
.agency-help-popover strong {
  color: var(--solo-text-primary);
}
.blank-onboarding-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding-top: 10px;
  border-top: 1px solid var(--solo-border-light);
}
.footer-left-group,
.footer-right-group {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

/* 吸顶试算平衡监控栏 */
.balance-summary-bar {
  position: sticky;
  top: 12px;
  z-index: 20;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  flex-wrap: wrap;
  padding: 14px 20px;
  border-radius: var(--solo-radius-lg);
  margin-bottom: 16px;
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  box-shadow: var(--solo-shadow-sm);
}
.balance-summary-bar.is-balanced,
.balance-summary-bar.is-locked {
  border-color: var(--solo-income);
  background: var(--solo-income-bg);
}
.balance-summary-bar.is-unbalanced {
  border-color: var(--solo-expense);
  background: var(--solo-expense-bg);
}
.summary-metrics {
  display: flex;
  align-items: center;
  gap: 20px;
  flex-wrap: wrap;
}
.metric-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.metric-label {
  font-size: 12px;
  color: var(--solo-text-secondary);
}
.metric-value {
  font-size: 18px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  color: var(--solo-text-primary);
}
.diff-side-hint {
  font-size: 12px;
  font-weight: 500;
}
.metric-sub-note {
  margin-left: 6px;
  font-size: 12px;
  font-weight: 500;
  color: var(--solo-text-secondary);
}
.metric-divider {
  width: 1px;
  height: 28px;
  background: var(--solo-border-light);
}
.summary-verdict {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.text-income {
  color: var(--solo-income) !important;
}
.text-expense {
  color: var(--solo-expense) !important;
}
.verdict-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 12px;
  border-radius: var(--solo-radius-pill);
  font-size: 12px;
  font-weight: 600;
}
.badge-balanced,
.badge-locked {
  background: var(--solo-income-bg);
  color: var(--solo-income);
}
.badge-unbalanced {
  background: var(--solo-expense-bg);
  color: var(--solo-expense);
}
.badge-warning {
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
}
.badge-empty {
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
}
.unmatched-impact-hint {
  flex-basis: 100%;
  display: flex;
  align-items: flex-start;
  gap: 6px;
  padding: 8px 12px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-page);
  color: var(--solo-text-secondary);
  font-size: 12px;
  line-height: 1.5;
}
.unmatched-impact-hint.is-exact {
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
}
.unmatched-impact-hint.is-blocking {
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
}

/* 内联待确认映射卡 */
.inline-mapping-card {
  padding: 16px 20px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  border-color: var(--solo-warning);
}
.inline-mapping-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.inline-mapping-title-group {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.inline-mapping-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 14px;
  font-weight: 650;
  color: var(--solo-text-primary);
}
.inline-mapping-badge i {
  color: var(--solo-warning);
}
.inline-mapping-actions {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}
.mapping-tip {
  margin: 0;
  font-size: 12px;
  color: var(--solo-text-muted);
}
.mapping-preview-pill {
  padding: 3px 10px;
  border-radius: var(--solo-radius-pill);
  font-size: 11.5px;
  font-weight: 600;
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
  font-variant-numeric: tabular-nums;
}
.mapping-preview-pill.balanced {
  background: var(--solo-income-bg);
  color: var(--solo-income);
}
.mapping-list {
  max-height: 36vh;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding-right: 4px;
}
.mapping-group {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.mapping-group-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--solo-text-secondary);
  padding-bottom: 4px;
  border-bottom: 1px dashed var(--solo-border-light);
}
.mapping-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  border-radius: var(--solo-radius-sm);
  background: var(--solo-bg-page);
  border: 1px solid var(--solo-border-light);
  font-size: 12px;
}
.mapping-item-highlighted {
  border-color: var(--solo-primary);
  background: var(--solo-bg-blue-soft);
}
.mapping-source {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 6px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.source-code {
  font-family: var(--solo-font-mono);
  font-weight: 600;
  color: var(--solo-text-primary);
}
.source-name {
  color: var(--solo-text-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
}
.source-amount {
  color: var(--solo-text-muted);
  font-size: 11px;
  flex-shrink: 0;
}
.mapping-badge {
  padding: 1px 6px;
  border-radius: 4px;
  font-size: 11px;
  white-space: nowrap;
  flex-shrink: 0;
}
.mapping-badge.tone-info {
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
}
.mapping-badge.tone-warning {
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
}
.mapping-badge.tone-success {
  background: var(--solo-income-bg);
  color: var(--solo-income);
}
.mapping-arrow {
  color: var(--solo-text-muted);
  font-size: 14px;
  flex-shrink: 0;
}
.warnings-box {
  font-size: 12px;
  padding: 8px 12px;
  border-radius: var(--solo-radius);
  background: var(--solo-warning-bg);
}
.warning-title {
  color: var(--solo-text-secondary);
  font-weight: 600;
}
.warning-list {
  margin: 6px 0 0;
  padding-left: 18px;
  color: var(--solo-text-muted);
  line-height: 1.6;
}

/* 对公银行账户识别卡 */
.detected-bank-card {
  padding: 14px 18px;
}
.detected-bank-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.detected-bank-title {
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--solo-text-primary);
}
.detected-bank-title > span:first-child {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.detected-bank-title i {
  color: var(--solo-primary);
}
.detected-bank-sub {
  font-size: 12px;
  font-weight: 400;
  color: var(--solo-text-muted);
}
.detected-bank-list {
  margin-top: 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.detected-bank-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12.5px;
  color: var(--solo-text-primary);
}
.detected-bank-name {
  font-weight: 500;
}
.detected-bank-no {
  font-size: 12px;
  color: var(--solo-text-muted);
}
.detected-bank-bal {
  margin-left: auto;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.detected-bank-warn {
  margin-top: 4px;
  font-size: 12px;
  color: var(--solo-expense);
}

/* 老板视角 4 卡片汇总 */
.boss-summary-card {
  padding: 18px 20px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.boss-summary-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.boss-summary-head h4 {
  margin: 0;
  font-size: 15px;
  font-weight: 650;
  color: var(--solo-text-primary);
}
.boss-summary-head p {
  margin: 3px 0 0;
  font-size: 12.5px;
  color: var(--solo-text-secondary);
}
.boss-kpi-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}
.boss-kpi-item {
  padding: 14px 16px;
  border-radius: var(--solo-radius);
  border: 1px solid var(--solo-border-light);
  background: var(--solo-bg-page);
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.boss-kpi-item.is-highlight {
  background: var(--solo-bg-blue-soft);
  border-color: var(--solo-border);
}
.boss-kpi-label {
  font-size: 12px;
  color: var(--solo-text-secondary);
}
.boss-kpi-value {
  font-size: 18px;
  font-weight: 700;
  color: var(--solo-text-primary);
  font-variant-numeric: tabular-nums;
}

/* 固定资产卡片对账提示条 */
.fixed-asset-notice-card {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  padding: 12px 20px;
}
.fa-notice-left {
  display: flex;
  align-items: center;
  gap: 12px;
}
.fa-notice-icon {
  font-size: 18px;
  color: var(--solo-primary);
  background: var(--solo-bg-blue-soft);
  width: 32px;
  height: 32px;
  border-radius: var(--solo-radius);
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.fa-notice-content {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.fa-notice-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--solo-text-primary);
  display: flex;
  align-items: center;
}
.fa-notice-desc {
  font-size: 12px;
  color: var(--solo-text-secondary);
}
.fa-status-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border-radius: var(--solo-radius-pill);
  font-size: 12px;
  font-weight: 500;
}
.fa-status-pill.pill-match {
  background: var(--solo-income-bg);
  color: var(--solo-income);
}
.fa-status-pill.pill-mismatch {
  background: var(--solo-expense-bg);
  color: var(--solo-expense);
}

/* 主表工具栏与表格 */
.ledger-table-card {
  overflow: hidden;
}
.sheet-tabs-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  padding: 14px 20px;
  border-bottom: 1px solid var(--solo-border-light);
  flex-wrap: wrap;
}
.sheet-tabs {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.sheet-tab-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 7px 12px;
  border-radius: var(--solo-radius);
  border: 1px solid transparent;
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
  font-size: 13px;
  font-weight: 600;
  white-space: nowrap;
  flex-shrink: 0;
  cursor: pointer;
}
.sheet-tab-btn.active {
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
  border-color: var(--solo-border);
}
.tab-count {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-bg-card);
  font-variant-numeric: tabular-nums;
}
.sheet-tab-btn.active .tab-count {
  background: var(--solo-primary-glow);
  color: var(--solo-primary);
}
.toolbar-right {
  display: flex;
  align-items: center;
  gap: 14px;
}
.only-filled-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  color: var(--solo-text-secondary);
  cursor: pointer;
  user-select: none;
}
.sub-filter-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  padding: 10px 20px;
  background: var(--solo-bg-page);
  border-bottom: 1px solid var(--solo-border-light);
  flex-wrap: wrap;
}
.category-pills {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.scope-switch {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border);
}
.pill-divider {
  width: 1px;
  height: 16px;
  background: var(--solo-border);
  margin: 0 4px;
}
.pill-btn {
  padding: 4px 12px;
  border-radius: var(--solo-radius-pill);
  border: 1px solid transparent;
  background: transparent;
  color: var(--solo-text-secondary);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
}
.pill-btn:hover {
  background: var(--solo-bg-card);
  color: var(--solo-text-primary);
}
.pill-btn.active {
  background: var(--solo-bg-card);
  color: var(--solo-primary);
  border-color: var(--solo-border);
  font-weight: 600;
}
.rule-hint {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  color: var(--solo-text-muted);
}

.table-container {
  overflow-x: auto;
}
.balance-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
.balance-table th {
  text-align: left;
  padding: 10px 16px;
  font-weight: 600;
  color: var(--solo-text-secondary);
  background: var(--solo-bg-card);
  border-bottom: 1px solid var(--solo-border);
  white-space: nowrap;
}
.balance-table td {
  padding: 7px 16px;
  border-bottom: 1px solid var(--solo-border-light);
  vertical-align: middle;
}
.balance-table tbody tr:hover {
  background: var(--solo-bg-page);
}
.balance-table tbody tr.row-filled {
  background: var(--solo-bg-blue-soft);
}
.balance-table tbody tr.row-filled .acct-name-text {
  font-weight: 600;
}
.balance-table tbody tr.row-filled .amount-input :deep(.n-input__input-el) {
  font-weight: 600;
  color: var(--solo-text-primary);
}
.balance-table tfoot td {
  border-top: 2px solid var(--solo-border);
  font-weight: 600;
  padding: 12px 16px;
  background: var(--solo-bg-page);
}
.col-code {
  width: 110px;
  font-variant-numeric: tabular-nums;
  font-weight: 500;
  color: var(--solo-text-secondary);
}
.col-code-orig {
  display: block;
  margin-top: 2px;
  font-size: 11px;
  font-weight: 400;
  color: var(--solo-text-muted);
}
.col-name {
  min-width: 200px;
}
.acct-name-text {
  color: var(--solo-text-primary);
  font-weight: 500;
}
.acct-cat-tag {
  margin-left: 8px;
  font-size: 11px;
  padding: 1px 6px;
  border-radius: var(--solo-radius-sm);
  background: var(--solo-bg-soft);
  color: var(--solo-text-muted);
}
.col-dir {
  width: 112px;
  white-space: nowrap;
}
.dir-badge {
  display: inline-block;
  padding: 2px 8px;
  border-radius: var(--solo-radius-pill);
  font-size: 11px;
  font-weight: 600;
  white-space: nowrap;
}
.dir-debit {
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
}
.dir-credit {
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
}
.col-partner {
  width: 240px;
}
.no-partner {
  color: var(--solo-text-muted);
  font-size: 12px;
}
.col-amount {
  width: 175px;
  text-align: right !important;
}
.col-total {
  text-align: right;
  padding-right: 16px;
  font-size: 13px;
  color: var(--solo-text-secondary);
}
.total {
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  color: var(--solo-text-primary);
}
.amount-input {
  width: 100%;
}
.amount-input :deep(.n-input__input-el) {
  text-align: right !important;
  font-variant-numeric: tabular-nums;
}
.amount-input :deep(.n-input__placeholder) {
  text-align: right;
  color: var(--solo-text-muted);
  opacity: 0.55;
}
.empty-table-cell {
  text-align: center;
  padding: 36px 16px !important;
  color: var(--solo-text-muted);
  font-size: 13px;
}
.empty-table-cell i {
  font-size: 20px;
  vertical-align: middle;
  margin-right: 6px;
}

/* Step 2 / Step 3 底部操作栏 */
.step-footer-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 14px 20px;
  border-radius: var(--solo-radius-lg);
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  margin-top: 4px;
}
.step-footer-bar.is-sticky {
  position: sticky;
  bottom: 12px;
  z-index: 20;
  box-shadow: var(--solo-shadow-sm);
}
.step-footer-right {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.step-footer-hint {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12.5px;
  color: var(--solo-text-secondary);
}
.step-footer-hint.is-warn {
  color: var(--solo-warning);
}
.step-footer-hint.is-ok {
  color: var(--solo-income);
}

/* Step 3 内联体检底稿容器 */
.step3-container {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.step3-workpaper-card {
  padding: 20px 24px;
  margin-bottom: 0;
}
.step3-state-box {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 12px;
  padding: 48px 20px;
  color: var(--solo-text-secondary);
  font-size: 13.5px;
}
.step3-state-box.is-error {
  color: var(--solo-expense);
}

/* 已锁定内联完成态卡片 */
.completion-hero-card {
  padding: 18px 20px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.completion-hero-head {
  display: flex;
  align-items: flex-start;
  gap: 12px;
}
.completion-hero-icon {
  font-size: 24px;
  color: var(--solo-income);
  flex-shrink: 0;
  margin-top: 1px;
}
.completion-hero-copy h3 {
  margin: 0;
  font-size: 16px;
  font-weight: 650;
  color: var(--solo-text-primary);
}
.completion-hero-copy p {
  margin: 3px 0 0;
  font-size: 13px;
  color: var(--solo-text-secondary);
}
.opening-next-cards {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}
.opening-next-card {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  padding: 14px 16px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-control);
  background: var(--solo-bg-card);
  cursor: pointer;
  transition: border-color 160ms ease-out, background-color 160ms ease-out;
}
.opening-next-card:hover {
  border-color: var(--solo-primary);
  background: var(--solo-bg-blue-soft);
}
.opening-next-card.is-primary {
  border-color: var(--solo-primary);
}
.opening-next-badge {
  position: absolute;
  top: -10px;
  left: 14px;
  background: var(--solo-primary);
  color: var(--solo-bg-card);
  font-size: 11px;
  font-weight: 600;
  padding: 1px 8px;
  border-radius: 9999px;
}
.opening-next-content {
  display: flex;
  align-items: center;
  gap: 12px;
  flex: 1;
  min-width: 0;
}
.opening-next-icon {
  font-size: 22px;
  color: var(--solo-primary);
  flex-shrink: 0;
}
.opening-next-copy {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.opening-next-copy strong {
  font-size: 13.5px;
  font-weight: 650;
  color: var(--solo-text-primary);
}
.opening-next-copy span {
  font-size: 12px;
  line-height: 1.45;
  color: var(--solo-text-secondary);
}
.opening-payroll-hint {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 8px;
  padding: 8px 12px;
  border-radius: var(--solo-radius-sm);
  background: var(--solo-warning-bg);
  color: var(--solo-text-primary);
  font-size: 12.5px;
}
.opening-payroll-hint i {
  color: var(--solo-warning);
  font-size: 14px;
}

/* 锁后健康基线卡片 */
.opening-baseline-card {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px 18px;
  padding: 14px 18px;
  margin-bottom: 16px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg);
  background: var(--solo-bg-card);
}
.baseline-card-left {
  display: flex;
  align-items: center;
  gap: 18px;
  flex: 1;
  min-width: 260px;
}
.baseline-score-col {
  min-width: 84px;
  padding-right: 18px;
  border-right: 1px solid var(--solo-border-light);
  display: flex;
  flex-direction: column;
  gap: 2px;
  flex-shrink: 0;
}
.baseline-score-row {
  display: flex;
  align-items: baseline;
  gap: 3px;
  font-variant-numeric: tabular-nums;
}
.baseline-score-num {
  font-size: 26px;
  line-height: 1.05;
  font-weight: 700;
}
.baseline-score-unit {
  font-size: 11.5px;
  color: var(--solo-text-muted);
}
.baseline-score-clean {
  font-size: 15px;
  font-weight: 650;
  color: var(--solo-income);
}
.baseline-score-label {
  font-size: 11px;
  color: var(--solo-text-muted);
}
.tone-healthy { color: var(--solo-income); }
.tone-info { color: var(--solo-primary); }
.tone-attention { color: var(--solo-warning); }
.tone-high { color: var(--solo-expense); }
.tone-neutral { color: var(--solo-text-primary); }
.baseline-card-copy {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
  flex: 1;
}
.baseline-head-line {
  display: flex;
  align-items: baseline;
  gap: 8px 10px;
  flex-wrap: wrap;
}
.baseline-title {
  font-size: 14px;
  font-weight: 650;
  color: var(--solo-text-primary);
}
.baseline-stats {
  display: inline-flex;
  align-items: baseline;
  gap: 6px;
  font-size: 12.5px;
  color: var(--solo-text-secondary);
}
.baseline-stats .stat-focus {
  font-weight: 600;
  color: var(--solo-expense);
}
.baseline-stats .stat-passed {
  font-weight: 500;
  color: var(--solo-income);
}
.stat-sep {
  color: var(--solo-border);
}
.baseline-meta {
  font-size: 11.5px;
  color: var(--solo-text-muted);
}
.baseline-detail-line {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--solo-text-secondary);
}
.baseline-detail-label {
  color: var(--solo-text-muted);
}
.baseline-card-actions {
  flex-shrink: 0;
}

/* 核对工具抽屉 */
.audit-tools-tabs {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 14px;
}
.audit-tools-pane {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.audit-tools-hint {
  margin: 0;
  font-size: 12px;
  color: var(--solo-text-muted);
}
.recon-warning {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 10px 12px;
  border-radius: var(--solo-radius);
  border: 1px solid var(--solo-border);
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
  font-size: 13px;
}
.recon-summary {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
}
.recon-card {
  flex: 1 1 200px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 14px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius);
  background: var(--solo-bg-soft);
}
.recon-label {
  font-size: 12px;
  color: var(--solo-text-muted);
}
.recon-value {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--solo-text-primary);
  font-variant-numeric: tabular-nums;
}
.recon-state {
  font-size: 12px;
  font-weight: 500;
}
.recon-state.ok { color: var(--solo-income); }
.recon-state.diff { color: var(--solo-expense); }
.recon-amount {
  font-variant-numeric: tabular-nums;
}
.recon-table .col-amount {
  width: 108px;
}
.recon-table .col-name {
  min-width: 150px;
}

/* 短信重设弹窗 */
.bound-phone-pill {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  width: 100%;
  padding: 7px 12px;
  border-radius: var(--solo-radius-control);
  border: 1px solid var(--solo-border-light);
  background: var(--solo-bg-soft);
  font-size: 13.5px;
}
.bound-phone-pill i {
  color: var(--solo-primary);
}
.bound-phone-num {
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.bound-phone-tag {
  margin-left: auto;
  font-size: 11.5px;
  color: var(--solo-text-muted);
}
.bound-phone-missing {
  font-size: 12.5px;
  color: var(--solo-expense);
}
.step-up-note {
  color: var(--solo-text-secondary);
  font-size: 12px;
  line-height: 1.6;
  margin: 4px 0 16px;
}

@media (max-width: 900px) {
  .boss-kpi-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .opening-next-cards {
    grid-template-columns: 1fr;
  }
  .stepper-bar {
    flex-direction: column;
    align-items: stretch;
  }
  .stepper-connector {
    display: none;
  }
}
</style>
