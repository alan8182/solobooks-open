/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */
/**
 * closing-wizard 三类导入流程（Step 1）：微信账单（明细/汇总双模式）、发票
 * Excel（税局格式 + 模糊列名映射双路径）、银行流水。从 index.vue 拆出。
 *
 * 共享数据（rawStatements/bankStatements/invoicesList 及对账过滤）仍由父页
 * loadAllData 统一重建；本模块只管「解析 → 预览 → 确认导入 → 提示」，
 * 写成功后统一 reloadAll。
 */
import { computed, ref, type Ref } from 'vue'
import { useMessage } from 'naive-ui'
import * as XLSX from 'xlsx'
import apiClient from '@/api/client'
import { listAuxiliary, createAuxiliary } from '@/api/auxiliary'
import { fetchBankAccounts, type BankAccountItem } from '@/api/bankAccounts'
import { importInvoices, type PreOpeningSummary } from '@/api/invoice'
import {
  confirmPlatformBillReview,
  fetchPlatformBillRecords,
  fetchPlatformBillReviewItems,
  importPlatformBill,
  parsePlatformBill,
  suggestPlatformBillReview,
  updatePlatformBillReviewItem,
  type PlatformBillPlatform,
  type PlatformBillReviewItem,
  type PlatformBillReviewSuggestion,
} from '@/api/platform-bill'
import {
  bankFileRejection,
  buildBankRows,
  detectBankColumnMapping,
  detectOwnBankAccountFromRows,
  extractBankDateSkips,
  filterNonDateSkippedBankRows,
  formatBankDateSkipHints,
  matchBankAccountOption,
  parseBankWorkbookData,
  type BankImportDateSkipSummary,
} from '@/utils/bankImport'
import { readFileAsArrayBuffer } from '@/utils/workbookFile'
import {
  formatClosedPeriodBackfillNotice,
  formatClosedPeriodVatWarning,
  formatPreOpeningSummaryText,
  invoiceFileRejection,
  mergePreOpeningSummaries,
  preOpeningCutoffLabel,
} from '@/utils/invoiceImport'
import {
  buildReviewChoiceFromSuggestion,
  emptyBillWarning,
  ensurePlatformBillMetas,
  parseReviewOptionValue,
  platformBillLabel,
  platformBillMetas,
  registerPlatformBillMeta,
  supportedPlatformsText,
} from '@/utils/platformBill'
import {
  normalizeBillPartnerName,
  resolveBillPartnerByName,
  setRowPartner,
  supportsBillPartner,
  toBillPartnerOptions,
  type PlatformBillPartnerOption,
} from '@/utils/platformBillPartner'
import { summarizeWechatImportFailures, type WechatImportFailureGroup } from '@/utils/wechatImport'
import { accountingErrorText } from '@/utils/errors'
import { useBackfillConfirm, isBackfillCancelled } from '@/composables/backfillConfirm'
import type { useEntryStore } from '@/stores/entry'

export interface ClosingBillReviewItemState extends PlatformBillReviewItem {
  userNote: string
  selectedOption: string
  title: string
  suggestion: PlatformBillReviewSuggestion | null
  suggestLoading: boolean
  confirmLoading: boolean
  uiStatus: 'pending' | 'confirmed' | 'skipped'
}

export function useClosingImports(options: {
  month: Ref<string>
  loading: Ref<boolean>
  entryStore: ReturnType<typeof useEntryStore>
  reloadAll: () => Promise<void>
}) {
  const { month, loading, entryStore, reloadAll } = options
  const message = useMessage()
  const backfillConfirm = useBackfillConfirm()

  // 平台账单（微信 / 支付宝 / 通用收单平台）
  const platformBillPlatform = ref<PlatformBillPlatform | ''>('')
  const lastFailedPlatformBillFile = ref<File | null>(null)
  const platformBillSupportsPartner = ref(false)
  const supportedPlatformsHint = computed(() =>
    platformBillMetas.value.map((item) => item.label).join(' / '),
  )
  void ensurePlatformBillMetas()
  const wechatBillRows = ref<any[]>([])

  // 多对公银行账户支持（仅活跃账户 >= 2 时在 Step 1 展示选卡下拉）
  const closingBankAccounts = ref<BankAccountItem[]>([])
  const selectedClosingBankAccountId = ref<string>('')
  const isMultiBankAccount = computed(() =>
    closingBankAccounts.value.filter(a => a.isActive).length >= 2,
  )
  const closingBankAccountOptions = computed(() =>
    closingBankAccounts.value
      .filter(a => a.isActive)
      .map(a => ({
        label: a.accountNoLast4 ? `${a.name}（尾号 ${a.accountNoLast4}）` : a.name,
        value: a.id,
      })),
  )

  async function loadClosingBankAccounts() {
    try {
      const res = await fetchBankAccounts(false)
      closingBankAccounts.value = res.items || []
      const active = closingBankAccounts.value.filter(a => a.isActive)
      if (!selectedClosingBankAccountId.value || !active.some(a => a.id === selectedClosingBankAccountId.value)) {
        selectedClosingBankAccountId.value = res.defaultAccountId || active[0]?.id || ''
      }
    } catch {
      // 账户列表读取失败不影响单户上传
    }
  }
  const wechatBillSummary = ref<Record<string, any>>({})
  const wechatBillImported = ref(false)
  const wechatBillImporting = ref(false)
  const wechatImportMode = ref<'summary' | 'detail'>('summary')
  // 汇来米逐笔明细的客户归属（可选）：只为工作台按客户统计「谁还没开票」，
  // 不选时导入行为与旧版完全一致。
  const billPartnerOptions = ref<PlatformBillPartnerOption[]>([])
  const billPartnerOptionsLoading = ref(false)
  const billPartnerOptionsLoaded = ref(false)
  const wechatBillParseError = ref<string>('')
  const wechatBillParseWarnings = ref<string[]>([])
  const wechatBillParseErrors = ref<{ row: number; reason: string }[]>([])
  // Step 1 上传后的待暂存资金动账预览（点导入后持久化写入后端，第二步加载处理）
  const wechatBillStagedReviewPreview = ref<PlatformBillReviewItem[]>([])
  // Step 2 从后端持久化的当月待确认/已跳过资金动账列表
  const platformBillReviewItems = ref<ClosingBillReviewItemState[]>([])
  const wechatBillReviewSuggestingAll = ref(false)
  const wechatBillFailures = ref<WechatImportFailureGroup[]>([])
  const wechatBillRecords = ref<any[]>([])
  const wechatBillRecordsSummary = ref<Record<string, any>>({})
  // 银行上传结果
  const bankUploadResult = ref<{
    imported: number
    errors: number
    skipped: number
    rows: any[]
    dateSkips: BankImportDateSkipSummary
  } | null>(null)

  function safeFloat(val: any): number {
    if (val === null || val === undefined || val === '') return 0
    const n = Number(val)
    return Number.isFinite(n) ? n : 0
  }

  function toReviewState(raw: PlatformBillReviewItem): ClosingBillReviewItemState {
    const sug = raw.suggestion || null
    return {
      ...raw,
      userNote: raw.userNote || '',
      selectedOption: sug ? buildReviewChoiceFromSuggestion(raw.flow_direction, sug) : '',
      title: sug?.title || raw.product_name || raw.business_type || '支付宝资金动账',
      suggestion: sug,
      suggestLoading: false,
      confirmLoading: false,
      uiStatus: raw.status === 'skipped' ? 'skipped' : (raw.status === 'confirmed' || raw.is_duplicate ? 'confirmed' : 'pending'),
    }
  }

  async function loadPlatformBillReviewItems() {
    if (!month.value) {
      platformBillReviewItems.value = []
      return
    }
    try {
      const res = await fetchPlatformBillReviewItems(month.value)
      const existingByFp = new Map(
        platformBillReviewItems.value.map((r) => [r.dedupFingerprint, r]),
      )
      platformBillReviewItems.value = (Array.isArray(res.items) ? res.items : []).map((raw) => {
        const next = toReviewState(raw)
        const prev = existingByFp.get(next.dedupFingerprint)
        if (prev) {
          if (prev.userNote && !next.userNote) next.userNote = prev.userNote
          if (prev.selectedOption && !next.selectedOption) next.selectedOption = prev.selectedOption
          if (prev.title && !next.suggestion) next.title = prev.title
        }
        return next
      })
    } catch {
      platformBillReviewItems.value = []
    }
  }

  // Parse platform bill CSV (WeChat / Alipay, auto-detected; preview only)
  async function processWechatBillFile(file: File) {
    // 直接拖入新文件时也要退出上一份账单的「已导入」态，否则成功提示会盖住新文件
    wechatBillImported.value = false
    wechatBillFailures.value = []
    wechatBillParseError.value = ''
    wechatBillParseWarnings.value = []
    wechatBillParseErrors.value = []
    wechatBillStagedReviewPreview.value = []
    lastFailedPlatformBillFile.value = null
    loading.value = true
    try {
      const res = await parsePlatformBill(file)
      const parsedWarnings = (res.warnings || []).map((item) => item.reason).filter(Boolean)
      const parsedErrors = Array.isArray(res.errors) ? res.errors : []
      const reviewList = Array.isArray(res.review_items) ? res.review_items : []
      wechatBillStagedReviewPreview.value = reviewList
      if (!res.valid || res.valid.length === 0) {
        wechatBillParseWarnings.value = parsedWarnings
        wechatBillParseErrors.value = parsedErrors
        if (reviewList.length > 0) {
          platformBillPlatform.value = res.platform
          wechatBillSummary.value = res.summary || {}
          message.success(`已解析出 ${reviewList.length} 条待确认资金动账，请点击导入并前往第二步确认`)
        } else if (parsedErrors.length > 0) {
          wechatBillParseError.value = '文件中仅包含暂不支持自动入账的业务类型或异常记录，详见下方列表'
          message.error('账单文件无法自动导入，详见下方提示', { duration: 4000 })
        } else {
          // 解析成功但 0 行 ≠ 格式错误：最常见是导出的期间里本来就没有交易，
          // 说「请检查文件格式」会让人去核对一个没问题的文件。文案收敛在 utils。
          message.warning(emptyBillWarning(res.summary), { duration: 6000, closable: true })
        }
        return
      }
      if (res.platformLabel) {
        registerPlatformBillMeta({
          key: res.platform,
          label: res.platformLabel,
          supportsPartnerDetail: res.supportsPartnerDetail,
        })
      }
      platformBillPlatform.value = res.platform
      platformBillSupportsPartner.value = supportsBillPartner(
        res.platform,
        'detail',
        res.supportsPartnerDetail,
      )
      wechatBillRows.value = res.valid
      wechatBillSummary.value = res.summary || {}
      wechatBillImported.value = false
      wechatBillFailures.value = []
      wechatBillParseWarnings.value = parsedWarnings
      wechatBillParseErrors.value = parsedErrors
      if (platformBillSupportsPartner.value) void loadBillPartnerOptions()
      const label = res.platformLabel || platformBillLabel(res.platform)
      const hints: string[] = []
      if (reviewList.length > 0) hints.push(`${reviewList.length} 条待确认资金动账`)
      if (parsedErrors.length > 0) hints.push(`${parsedErrors.length} 条异常记录`)
      const extraHint = hints.length > 0 ? `（另有 ${hints.join('、')}，导入后在第二步处理）` : ''
      message.success(`已解析 ${res.valid.length} 条${label}交易记录，请确认后点击导入${extraHint}`)
    } catch (e) {
      const errText = accountingErrorText(
        e,
        `平台账单文件解析失败，请确认为 ${supportedPlatformsText('、')} 商家后台导出的账单文件（CSV / Excel）`,
      )
      wechatBillParseError.value = errText
      lastFailedPlatformBillFile.value = file
      message.error('账单文件无法导入，详见下方提示', { duration: 4000 })
    } finally {
      loading.value = false
    }
  }

  function applySuggestionToReviewRow(
    row: ClosingBillReviewItemState,
    suggestion: PlatformBillReviewSuggestion,
  ) {
    row.suggestion = suggestion
    row.selectedOption = buildReviewChoiceFromSuggestion(row.flow_direction, suggestion)
    if (suggestion.title) row.title = suggestion.title
  }

  async function suggestAllReviewItems() {
    const targets = platformBillReviewItems.value.filter(
      (r) => r.uiStatus === 'pending' && !r.is_duplicate,
    )
    if (targets.length === 0 || wechatBillReviewSuggestingAll.value) return
    const platform = targets[0]?.platform || 'alipay'
    wechatBillReviewSuggestingAll.value = true
    try {
      for (let i = 0; i < targets.length; i += 30) {
        const batch = targets.slice(i, i + 30)
        const res = await suggestPlatformBillReview(
          platform,
          batch.map((r) => ({ ...r, user_note: r.userNote })),
        )
        const byKey = new Map(
          (res.items || []).map((item) => [item.dedupFingerprint, item]),
        )
        for (const row of batch) {
          const sug = byKey.get(row.dedupFingerprint)
          if (sug) applySuggestionToReviewRow(row, sug)
        }
      }
      message.success(`已完成 ${targets.length} 条资金动账的 AI 识别建议`)
    } catch (e) {
      message.error(accountingErrorText(e, 'AI 识别失败，请稍后重试或手动选择科目'))
    } finally {
      wechatBillReviewSuggestingAll.value = false
    }
  }

  async function suggestSingleReviewItem(dedupFingerprint: string) {
    const row = platformBillReviewItems.value.find((r) => r.dedupFingerprint === dedupFingerprint)
    if (!row || row.suggestLoading || row.uiStatus === 'confirmed') return
    const platform = row.platform || 'alipay'
    row.suggestLoading = true
    try {
      const res = await suggestPlatformBillReview(platform, [{ ...row, user_note: row.userNote }])
      const sug = res.items?.[0]
      if (sug) {
        applySuggestionToReviewRow(row, sug)
        message.success('已按补充说明更新 AI 建议')
      }
    } catch (e) {
      message.error(accountingErrorText(e, '重新识别失败，请稍后重试或手动选择科目'))
    } finally {
      row.suggestLoading = false
    }
  }

  async function confirmSingleReviewItem(dedupFingerprint: string) {
    const row = platformBillReviewItems.value.find((r) => r.dedupFingerprint === dedupFingerprint)
    if (!row || row.confirmLoading || row.uiStatus === 'confirmed') return
    const choice = parseReviewOptionValue(row.selectedOption)
    if (!choice) {
      message.warning('请先选择记账科目，或点击「AI 识别」自动推荐')
      return
    }
    const platform = row.platform || 'alipay'
    row.confirmLoading = true
    try {
      const res = await backfillConfirm.withBackfill((allowBackfill, backfillReason) =>
        confirmPlatformBillReview(
          platform,
          [
            {
              dedupFingerprint: row.dedupFingerprint,
              occurred_on: row.occurred_on,
              signed_amount: row.signed_amount,
              direction: choice.direction,
              category: choice.category,
              accountCode: choice.accountCode,
              accountName: choice.accountName,
              entryMode: choice.entryMode,
              title: row.title || row.product_name,
              user_note: row.userNote,
              remark: row.remark,
              counterparty: row.counterparty,
              business_type: row.business_type,
              trade_no: row.trade_no,
              merchant_order_no: row.merchant_order_no,
              account_log_no: row.account_log_no,
            },
          ],
          { allowBackfill, backfillReason },
        ),
      )
      if (res.imported > 0 || res.ignored_duplicates > 0) {
        row.uiStatus = 'confirmed'
        message.success(
          res.imported > 0
            ? `「${row.title}」已确认入账`
            : '该资金动账在系统中已存在',
        )
        await reloadAll()
      } else {
        message.error(res.results?.[0]?.error || '确认入账失败')
      }
    } catch (e) {
      if (!isBackfillCancelled(e)) {
        message.error(accountingErrorText(e, '确认入账失败，请重试'))
      }
    } finally {
      row.confirmLoading = false
    }
  }

  async function toggleSkipReviewItem(dedupFingerprint: string) {
    const row = platformBillReviewItems.value.find((r) => r.dedupFingerprint === dedupFingerprint)
    if (!row || row.uiStatus === 'confirmed') return
    const nextStatus: 'pending' | 'skipped' = row.uiStatus === 'skipped' ? 'pending' : 'skipped'
    if (row.id) {
      try {
        await updatePlatformBillReviewItem(row.id, {
          status: nextStatus,
          userNote: row.userNote,
        })
      } catch (e) {
        message.error(accountingErrorText(e, '更新状态失败，请重试'))
        return
      }
    }
    row.uiStatus = nextStatus
  }

  // Remove a single row from wechat bill preview
  function removeWechatRow(index: number) {
    wechatBillRows.value.splice(index, 1)
  }

  async function loadBillPartnerOptions() {
    if (billPartnerOptionsLoaded.value || billPartnerOptionsLoading.value) return
    billPartnerOptionsLoading.value = true
    try {
      const res = await listAuxiliary('partner', { includeInactive: false, pageSize: 200 })
      billPartnerOptions.value = toBillPartnerOptions(res.items || [])
      billPartnerOptionsLoaded.value = true
    } catch {
      // 客户档案读取失败不影响账单导入；用户可稍后重新上传触发重试
    } finally {
      billPartnerOptionsLoading.value = false
    }
  }

  /** 手输客户名：先复用档案，找不到再新建客户（重名停用/纯供应商会明确报错）。 */
  async function resolveTypedBillPartner(raw: string): Promise<{ option: PlatformBillPartnerOption; created: boolean } | null> {
    const name = normalizeBillPartnerName(raw)
    if (!name) return null
    const resolved = await resolveBillPartnerByName(name, {
      options: billPartnerOptions.value,
      search: async (keyword) => {
        const res = await listAuxiliary('partner', { keyword, includeInactive: true, pageSize: 50 })
        return res.items || []
      },
      create: async (customerName) => createAuxiliary('partner', { name: customerName, type: 'customer' }),
    })
    if (!billPartnerOptions.value.some((item) => item.value === resolved.option.value)) {
      billPartnerOptions.value = [...billPartnerOptions.value, resolved.option]
        .sort((a, b) => a.label.localeCompare(b.label, 'zh-Hans-CN'))
    }
    return resolved
  }

  async function applyRowBillPartner(row: any, value: string | null) {
    const raw = String(value || '')
    if (!raw) {
      setRowPartner(row, billPartnerOptions.value, '')
      return
    }
    const existing = billPartnerOptions.value.find((item) => item.value === raw)
    if (existing) {
      setRowPartner(row, billPartnerOptions.value, existing.value)
      return
    }
    try {
      const resolved = await resolveTypedBillPartner(raw)
      if (!resolved) {
        setRowPartner(row, billPartnerOptions.value, '')
        return
      }
      setRowPartner(row, billPartnerOptions.value, resolved.option.value)
      if (resolved.created) message.success(`已新建客户「${resolved.option.label}」`)
    } catch (e) {
      message.error(accountingErrorText(e, '客户创建失败'))
    }
  }

  // Confirm import of previewed wechat bill rows (and stage any fund review items for Step 2)
  async function confirmWechatBillImport() {
    const hasSalesRows = wechatBillRows.value.length > 0
    const hasReviewItems = wechatBillStagedReviewPreview.value.length > 0
    const isSummaryMode = wechatImportMode.value === 'summary'
    const importableRows = wechatBillRows.value.filter((row) => !row.is_duplicate)
    if (wechatBillImporting.value) return
    if (!hasSalesRows && !hasReviewItems) return
    if (hasSalesRows && !isSummaryMode && importableRows.length === 0 && !hasReviewItems) return

    // 计算发生日期：取账单最晚一条日期或目标月份最后一天
    let latestDate = ''
    for (const r of wechatBillRows.value) {
      if (r.date && (!latestDate || r.date > latestDate)) latestDate = r.date
    }
    const occurDate = latestDate || (month.value ? `${month.value}-28` : '')
    const reviewMonth =
      wechatBillStagedReviewPreview.value.find((r) => r.occurred_on)?.occurred_on?.slice(0, 7) || ''

    const platform = platformBillPlatform.value || 'wechat'
    const platformLabel = platformBillLabel(platform)
    loading.value = true
    wechatBillImporting.value = true
    try {
      const res: any = await backfillConfirm.withBackfill((allowBackfill, backfillReason) =>
        importPlatformBill(platform, isSummaryMode ? [] : importableRows, {
          allowBackfill,
          backfillReason,
          importMode: wechatImportMode.value,
          summary: wechatBillSummary.value,
          occurDate,
          reviewItems: hasReviewItems ? wechatBillStagedReviewPreview.value : undefined,
        }),
      )
      wechatBillFailures.value = summarizeWechatImportFailures(res.results || [])
      wechatBillImported.value = true
      wechatBillRows.value = []
      wechatBillStagedReviewPreview.value = []
      wechatBillParseWarnings.value = []
      wechatBillParseErrors.value = []

      const stagedCount = Number(res.staged_review || 0)
      const ignoredReviewCount = Number(res.ignored_review_duplicates || 0)
      let msg = ''
      if (hasSalesRows) {
        msg = isSummaryMode
          ? `${platformLabel}账单汇总完成：已生成 1 张账单期间综合凭证（收入已价税分离计提增值税）。`
          : `${platformLabel}账单导入完成：${res.imported} 条交易已入账（收入已价税分离计提增值税）。`
        if (res.ignored_duplicates > 0) {
          msg += `（已过滤 ${res.ignored_duplicates} 条已存在账目）`
        }
        if (stagedCount > 0) {
          msg += `；另有 ${stagedCount} 条非销售资金动账已转入第二步待确认`
        }
      } else {
        msg = stagedCount > 0
          ? `已暂存 ${stagedCount} 条待确认资金动账，请在「第二步 · 对账与确认」识别并确认入账`
          : `该批资金动账已存在或已在待确认列表中（跳过 ${ignoredReviewCount} 条）`
      }
      if (stagedCount > 0 && reviewMonth && month.value && reviewMonth !== month.value) {
        msg += `（所属月份为 ${reviewMonth}，请切换到 ${reviewMonth} 查看）`
      }
      if (res.failed > 0) {
        msg += `，${res.failed} 条失败（原因见下方提示）`
      }
      if (res.imported > 0 || stagedCount > 0) {
        message.success(msg)
      } else {
        message.warning(msg)
      }
      await reloadAll()
    } catch (e) {
      if (!isBackfillCancelled(e)) message.error(accountingErrorText(e, '导入失败，请重试'))
    } finally {
      wechatBillImporting.value = false
      loading.value = false
    }
  }

  // Load previously imported platform bill records for the target month (merged)
  async function loadWechatBillRecords() {
    try {
      const res: any = await fetchPlatformBillRecords(month.value)
      wechatBillRecords.value = Array.isArray(res.items) ? res.items : []
      wechatBillRecordsSummary.value = res.summary || {}
    } catch {
      wechatBillRecords.value = []
      wechatBillRecordsSummary.value = {}
    }
  }

  async function importSingleInvoiceFile(file: File): Promise<{
    ok: boolean
    imported: number
    ignored: number
    skippedPreOpening: number
    closedPeriodBackfilled: number
    closedPeriodIncomeBackfilled: number
    closedPeriodCrossQuarterIncome: number
    closedPeriodFromMonths: string[]
    closedPeriodToMonths: string[]
    closedPeriodBlockedCount: number
    closedPeriodBlockedReason: string
    failedCount: number
    firstFailedError: string
    cutoffDate: string
    cutoffKind: string
    preOpeningSummary: PreOpeningSummary | null
    offsets: any[]
  }> {
    const emptyResult = {
      ok: false,
      imported: 0,
      ignored: 0,
      skippedPreOpening: 0,
      closedPeriodBackfilled: 0,
      closedPeriodIncomeBackfilled: 0,
      closedPeriodCrossQuarterIncome: 0,
      closedPeriodFromMonths: [] as string[],
      closedPeriodToMonths: [] as string[],
      closedPeriodBlockedCount: 0,
      closedPeriodBlockedReason: '',
      failedCount: 0,
      firstFailedError: '',
      cutoffDate: '',
      cutoffKind: '',
      preOpeningSummary: null as PreOpeningSummary | null,
      offsets: [] as any[],
    }
    try {
      const data = new Uint8Array(await readFileAsArrayBuffer(file))
      const workbook = XLSX.read(data, { type: 'array' })
      const sheet = workbook.Sheets[workbook.SheetNames[0]]
      const json = XLSX.utils.sheet_to_json(sheet, { defval: '' })
      if (json.length === 0) {
        message.warning(`${file.name}：Excel 文件为空`)
        return emptyResult
      }

      const columns = Object.keys(json[0] as any)
      // 文件级闸门：银行流水/资金明细不能进发票导入。模糊映射会把「账户余额」
      // 当成金额，后端若只看金额就会整批入账（2026-11 真实事故）。
      const rejection = invoiceFileRejection(columns)
      if (rejection) {
        message.error(`${file.name}：${rejection}`)
        return emptyResult
      }
      const isTaxBureauFormat = columns.includes('数电发票号码') || columns.includes('销方名称') || columns.includes('购买方名称')

      let mapped: any[] = []
      if (isTaxBureauFormat) {
        mapped = json.map((row: any) => {
          const invoiceNum = String(row['数电发票号码'] || row['发票号码'] || row['发票代码'] || '').trim()

          const isNegative = String(row['是否正数发票'] || '').trim() === '否' || String(row['发票状态'] || '').trim() === '红冲'

          let amountVal = safeFloat(row['金额'] || row['不含税金额'] || 0)
          let totalAmountVal = safeFloat(row['价税合计'] || row['含税金额'] || row['总金额'] || 0)
          let taxAmountVal = safeFloat(row['税额'] || 0)

          if (isNegative) {
            amountVal = -Math.abs(amountVal)
            totalAmountVal = -Math.abs(totalAmountVal)
            taxAmountVal = -Math.abs(taxAmountVal)
          }

          return {
            invoice_number: invoiceNum,
            invoice_code: String(row['发票代码'] || '').trim(),
            invoice_date: String(row['开票日期'] || row['开票时间'] || row['发票日期'] || '').trim(),
            seller_name: String(row['销方名称'] || '').trim(),
            buyer_name: String(row['购买方名称'] || '').trim(),
            seller_tax_id: String(row['销方识别号'] || '').trim(),
            buyer_tax_id: String(row['购方识别号'] || '').trim(),
            total_amount: totalAmountVal,
            amount: amountVal || (totalAmountVal - taxAmountVal),
            tax_amount: taxAmountVal || (totalAmountVal - amountVal),
            tax_rate: String(row['税率'] || '').trim(),
            item_name: String(row['货物或应税劳务名称'] || '').trim(),
            specification: String(row['规格型号'] || '').trim(),
            unit: String(row['单位'] || '').trim(),
            quantity: row['数量'] ? safeFloat(row['数量']) : null,
            unit_price: row['单价'] ? safeFloat(row['单价']) : null,
            invoice_source: String(row['发票来源'] || '').trim(),
            invoice_type: String(row['发票票种'] || '').trim(),
            invoice_status: String(row['发票状态'] || '').trim(),
            drawer: String(row['开票人'] || '').trim(),
            remark: String(row['备注'] || '').trim(),
          }
        })
      } else {
        // Fallback to fuzzy regex mapping
        const map: Record<string, string> = {}
        for (const col of columns) {
          const lc = col.toLowerCase()
          if (/发票号码|发票代码|invoice.*no|invoice.*num|发票编号/.test(lc)) map[col] = 'invoice_number'
          else if (/开票日期|发票日期|date|开票时间/.test(lc)) map[col] = 'invoice_date'
          else if (/销售方|卖方|seller|供应商|供货方/.test(lc)) map[col] = 'seller_name'
          else if (/购买方|买方|buyer|客户/.test(lc)) map[col] = 'buyer_name'
          else if (/价税合计|总金额|total.*amount|含税金额|合计/.test(lc)) map[col] = 'total_amount'
          else if (/金额|amount|不含税/.test(lc) && !/税额/.test(lc)) map[col] = 'amount'
          else if (/税额|tax/.test(lc)) map[col] = 'tax_amount'
          else if (/名称|货物|item|商品/.test(lc)) map[col] = 'item_name'
        }

        mapped = json.map((row: any) => {
          const out: Record<string, any> = {}
          for (const [col, field] of Object.entries(map)) {
            if (field) out[field] = row[col]
          }

          const isNegative = Object.entries(row).some(([k, v]) => {
            const key = String(k).trim()
            const val = String(v).trim()
            return (key === '是否正数发票' && val === '否') || (key === '发票状态' && val === '红冲')
          })

          if (isNegative) {
            if (out.amount !== undefined) out.amount = -Math.abs(safeFloat(out.amount))
            if (out.total_amount !== undefined) out.total_amount = -Math.abs(safeFloat(out.total_amount))
            if (out.tax_amount !== undefined) out.tax_amount = -Math.abs(safeFloat(out.tax_amount))
          }

          return out
        })
      }

      const parseRes: any = await apiClient.post('/api/invoice/parse', { rows: mapped })
      if (parseRes.valid.length === 0) {
        const reason = Array.isArray(parseRes.errors) ? parseRes.errors[0]?.reason : ''
        message.error(`${file.name}：${reason || '未在文件中解析到有效发票行'}`)
        return emptyResult
      }

      const blockedRows = parseRes.valid.filter(
        (r: any) => !r.is_duplicate && !r.is_pre_opening && r.closed_period_blocked,
      )
      const rows = parseRes.valid
        .filter((r: any) => !r.closed_period_blocked)
        .map((r: any) => {
          const direction = r.direction || 'expense'
          // 只有明确分类或品名规则建议过的分类才提交；两者都没有时不要兜底成
          // 「其他支出」——交给后端按品名规则/LLM 补分类（classify=true）。
          const category = String(r.category ?? '').trim() || String(r.suggestedCategory ?? '').trim()
          return {
            ...r,
            direction,
            ...(category ? { category } : {}),
          }
        })

      if (rows.length === 0 && blockedRows.length > 0) {
        return {
          ...emptyResult,
          ok: true,
          closedPeriodBlockedCount: blockedRows.length,
          closedPeriodBlockedReason: String(blockedRows[0]?.closed_period_block_reason || ''),
        }
      }

      const importRes: any = await importInvoices(rows, true)
      const resolvedCutoffKind = String(
        importRes.cutoff_kind ||
          (importRes.opening_date ? 'opening_date' : importRes.book_start_date ? 'start_date' : ''),
      )
      const failedEntries = Array.isArray(importRes.entries)
        ? importRes.entries.filter((e: any) => e?.success === false)
        : []
      return {
        ok: true,
        imported: Number(importRes.imported) || 0,
        ignored: Number(importRes.ignored_duplicates) || 0,
        skippedPreOpening: Number(importRes.skipped_pre_opening) || 0,
        closedPeriodBackfilled: Number(importRes.closed_period_backfilled) || 0,
        closedPeriodIncomeBackfilled: Number(importRes.closed_period_income_backfilled) || 0,
        closedPeriodCrossQuarterIncome: Number(importRes.closed_period_cross_quarter_income) || 0,
        closedPeriodFromMonths: Array.isArray(importRes.closed_period_from_months)
          ? importRes.closed_period_from_months
          : [],
        closedPeriodToMonths: Array.isArray(importRes.closed_period_to_months)
          ? importRes.closed_period_to_months
          : [],
        closedPeriodBlockedCount: blockedRows.length,
        closedPeriodBlockedReason: String(blockedRows[0]?.closed_period_block_reason || ''),
        failedCount: failedEntries.length,
        firstFailedError: String(failedEntries.find((e: any) => e?.error)?.error || ''),
        cutoffDate: String(importRes.cutoff_date || importRes.opening_date || importRes.book_start_date || ''),
        cutoffKind: resolvedCutoffKind,
        preOpeningSummary: (importRes.pre_opening_summary || null) as PreOpeningSummary | null,
        offsets: Array.isArray(importRes.offsets) ? importRes.offsets : [],
      }
    } catch (err) {
      message.error(accountingErrorText(err, `${file.name} 导入解析失败`))
      return emptyResult
    }
  }

  // Parse and upload one or multiple invoice files (开票表 / 收票表可一次或分批导入)
  async function processInvoiceFiles(files: File[]) {
    if (!Array.isArray(files) || files.length === 0) return
    loading.value = true
    try {
      let okCount = 0
      let totalImported = 0
      let totalIgnored = 0
      let totalSkippedPreOpening = 0
      let totalClosedPeriodBackfilled = 0
      let totalClosedPeriodIncomeBackfilled = 0
      let totalClosedPeriodCrossQuarterIncome = 0
      const closedFromMonths = new Set<string>()
      const closedToMonths = new Set<string>()
      let totalClosedPeriodBlocked = 0
      let firstBlockedReason = ''
      let totalFailed = 0
      let firstFailedError = ''
      let cutoffDateHint = ''
      let cutoffKindHint = ''
      const skippedSummaries: Array<PreOpeningSummary | null> = []
      const allOffsets: any[] = []

      for (const file of files) {
        const res = await importSingleInvoiceFile(file)
        if (!res.ok) continue
        okCount++
        totalImported += res.imported
        totalIgnored += res.ignored
        totalSkippedPreOpening += res.skippedPreOpening
        totalClosedPeriodBackfilled += res.closedPeriodBackfilled
        totalClosedPeriodIncomeBackfilled += res.closedPeriodIncomeBackfilled
        totalClosedPeriodCrossQuarterIncome += res.closedPeriodCrossQuarterIncome
        for (const m of res.closedPeriodFromMonths) closedFromMonths.add(m)
        for (const m of res.closedPeriodToMonths) closedToMonths.add(m)
        totalClosedPeriodBlocked += res.closedPeriodBlockedCount
        if (!firstBlockedReason && res.closedPeriodBlockedReason) {
          firstBlockedReason = res.closedPeriodBlockedReason
        }
        totalFailed += res.failedCount
        if (!firstFailedError && res.firstFailedError) {
          firstFailedError = res.firstFailedError
        }
        if (!cutoffDateHint && res.cutoffDate) cutoffDateHint = res.cutoffDate
        if (!cutoffKindHint && res.cutoffKind) cutoffKindHint = res.cutoffKind
        if (res.preOpeningSummary) skippedSummaries.push(res.preOpeningSummary)
        if (res.offsets.length > 0) allOffsets.push(...res.offsets)
      }

      if (okCount > 0) {
        const fromList = [...closedFromMonths].sort()
        const toList = [...closedToMonths].sort()
        const cutoffLabel = preOpeningCutoffLabel(cutoffKindHint)
        const cutoffText = cutoffDateHint ? `（${cutoffDateHint}）` : ''
        const mergedSummary = mergePreOpeningSummaries(skippedSummaries)
        const summaryText = formatPreOpeningSummaryText(mergedSummary)
        const summarySuffix = summaryText ? `（${summaryText}）` : ''
        if (totalImported === 0 && totalSkippedPreOpening > 0) {
          message.info(
            `已自动跳过 ${totalSkippedPreOpening} 张早于${cutoffLabel}${cutoffText}的历史发票${summarySuffix}，避免重复记账；若确有原账漏记或需前移启用日期，请在「发票台账 → 导入」中处理。`,
          )
        } else if (totalImported > 0 || (totalFailed === 0 && totalClosedPeriodBlocked === 0)) {
          let msg =
            files.length === 1
              ? `成功导入 ${totalImported} 张新发票！请在对账步骤查看候选建议并手动确认。`
              : `已处理 ${okCount}/${files.length} 个文件，共导入 ${totalImported} 张新发票！请在对账步骤查看候选建议并手动确认。`
          if (totalIgnored > 0) {
            msg += `（系统已自动过滤 ${totalIgnored} 张已存在的发票记录）`
          }
          if (totalSkippedPreOpening > 0) {
            msg += `；已自动跳过 ${totalSkippedPreOpening} 张早于${cutoffLabel}${cutoffText}的历史发票${summarySuffix}，避免重复记账`
          }
          const closedNotice = formatClosedPeriodBackfillNotice({
            count: totalClosedPeriodBackfilled,
            fromMonths: fromList,
            toMonths: toList,
          })
          if (closedNotice) {
            msg += `；${closedNotice}`
          }
          if (allOffsets.length > 0) {
            msg += `；已自动冲抵 ${allOffsets.length} 笔历史往来暂付款（${allOffsets.map((o: any) => `¥${o.amount}`).join('、')}），凭证往来侧已直接对冲`
          }
          message.success(msg)
        }
        const vatWarning = formatClosedPeriodVatWarning({
          incomeCount: totalClosedPeriodIncomeBackfilled,
          crossQuarterCount: totalClosedPeriodCrossQuarterIncome,
          fromMonths: fromList,
        })
        if (vatWarning) {
          message.warning(vatWarning, { duration: 8000, closable: true })
        }
        if (totalClosedPeriodBlocked > 0) {
          message.warning(
            `已跳过 ${totalClosedPeriodBlocked} 张无法自动补记的发票：${firstBlockedReason || '跨年或无可用未关账期间，请专项处理'}`,
            { duration: 7000, closable: true },
          )
        }
        if (totalFailed > 0) {
          message.warning(`另有 ${totalFailed} 张发票导入失败：${firstFailedError || '请检查期间锁或凭证科目'}`, {
            duration: 7000,
            closable: true,
          })
        }
        await reloadAll()
      }
    } finally {
      loading.value = false
    }
  }

  async function processInvoiceFile(file: File) {
    await processInvoiceFiles([file])
  }

  // Parse and upload bank statements CSV/Excel
  async function processBankFile(file: File) {
    loading.value = true
    try {
      const data = new Uint8Array(await readFileAsArrayBuffer(file))
      const json = parseBankWorkbookData(data)
      if (json.length === 0) {
        message.warning('流水文件为空')
        return
      }

      const columns = Object.keys(json[0] as any)
      const rejection = bankFileRejection(columns)
      if (rejection) {
        message.error(rejection)
        return
      }

      const { rows: importable, skippedInvalidDate } = buildBankRows(json, detectBankColumnMapping(columns))
      if (importable.length === 0) {
        message.error('未在文件中解析到带有效交易日期的流水行')
        return
      }

      if (closingBankAccounts.value.length === 0) {
        await loadClosingBankAccounts()
      }
      const ownInfo = detectOwnBankAccountFromRows(json as Record<string, unknown>[])
      const autoMatched = matchBankAccountOption(closingBankAccounts.value, ownInfo)
      const targetAccountId = autoMatched?.id || selectedClosingBankAccountId.value || ''
      const targetAccountName =
        autoMatched?.name
        || closingBankAccounts.value.find(a => a.id === targetAccountId)?.name
        || ''

      const importRes: any = await apiClient.post('/api/bank/import-json', {
        rows: importable,
        statement_id: `bs-upload-${Date.now()}`,
        bank_account_id: targetAccountId,
      })

      const dateSkips = extractBankDateSkips(importRes)
      bankUploadResult.value = {
        imported: importRes.imported,
        errors: importRes.errors,
        skipped: skippedInvalidDate,
        rows: filterNonDateSkippedBankRows(importable, dateSkips),
        dateSkips,
      }

      const acctHint = isMultiBankAccount.value && targetAccountName ? `（已归入「${targetAccountName}」）` : ''
      const skipHints = formatBankDateSkipHints(dateSkips)
      if (Number(importRes.imported) === 0 && dateSkips.totalDateSkipped > 0) {
        message.info(`已${skipHints.join('，')}，详情可点击查看明细。`)
      } else {
        const preHint = skipHints.length ? `；已${skipHints.join('，')}` : ''
        message.success(`成功导入 ${importRes.imported} 条银行流水${acctHint}${preHint}！请在对账步骤手动确认匹配或分类。`)
      }
      await reloadAll()
    } catch (err) {
      message.error(accountingErrorText(err, '银行流水文件解析导入失败'))
    } finally {
      loading.value = false
    }
  }

  async function handleDeleteInvoice(id: string, isReceipt = false) {
    loading.value = true
    try {
      await entryStore.removeEntry(id)
      message.success(isReceipt ? '已删除该凭证及对应草稿' : '已成功删除该发票，不予入账')
      await reloadAll()
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
      const reason = typeof detail === 'string' ? detail : (detail as { message?: string } | undefined)?.message
      message.error(reason || (isReceipt ? '删除凭证失败' : '删除发票失败'))
    } finally {
      loading.value = false
    }
  }

  async function toggleArchiveMode(id: string, isArchive: boolean) {
    loading.value = true
    try {
      await apiClient.patch(`/api/record/entries/${id}`, {
        is_archive_only: isArchive,
        isArchiveOnly: isArchive,
      })
      message.success(isArchive ? '已将该发票设为“仅归档不记账”，不再影响科目余额' : '已将该发票设为“参与记账”')
      await reloadAll()
    } catch (err) {
      message.error(accountingErrorText(err, '切换记账模式失败'))
    } finally {
      loading.value = false
    }
  }

  return {
    // 平台账单（微信 / 支付宝）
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
    loadBillPartnerOptions,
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
    // 发票
    processInvoiceFile,
    processInvoiceFiles,
    handleDeleteInvoice,
    toggleArchiveMode,
    // 银行
    bankUploadResult,
    processBankFile,
    closingBankAccounts,
    selectedClosingBankAccountId,
    isMultiBankAccount,
    closingBankAccountOptions,
    loadClosingBankAccounts,
  }
}
