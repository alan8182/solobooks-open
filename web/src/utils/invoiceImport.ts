/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { joinPayer, splitPayer, type PayerKind } from './fundsChannel'
import { formatMoney } from './format'
import type { PreOpeningSummary } from '@/api/invoice'

/** 发票导入确认卡片的付款方选项：默认公司账户，只有用户选垫付才改凭证对手方。 */
export const INVOICE_PAYER_OPTIONS: Array<{ label: string; value: PayerKind }> = [
  { label: '公司账户（未付款）', value: 'company_account' },
  { label: '老板垫付', value: 'boss_personal' },
  { label: '员工垫付', value: 'employee_personal' },
]

export interface InvoicePayerState {
  kind: PayerKind
  employeeName: string
}

/** 行上初始付款方：沿用后端给的 payer，缺省公司账户（与导入前行为一致）。 */
export function initialInvoicePayer(payer?: unknown): InvoicePayerState {
  const { kind, employeeName } = splitPayer(payer)
  return { kind: kind === 'receivable' ? 'company_account' : kind, employeeName }
}

/**
 * 行上选择的付款方 → 后端 payer。
 * 收入票的结算方式仍由科目（1122 应收）决定，这里固定回公司账户，
 * 避免「老板垫付」把销项票的应收账款对手方抢走。
 */
export function invoiceRowPayer(
  direction: string,
  payer?: InvoicePayerState | null,
): string {
  if (direction !== 'expense') return 'company_account'
  return joinPayer(payer?.kind || 'company_account', payer?.employeeName)
}

export interface InvoicePreviewSource {
  category?: unknown
  suggestedCategory?: unknown
  suggestedCategoryReason?: unknown
  direction?: unknown
  payer?: unknown
  is_duplicate?: unknown
  is_pre_opening?: unknown
  pre_opening_reason?: 'pre_opening' | 'before_start_date' | null
  pre_opening_days_before?: number | null
  is_closed_period?: unknown
  closed_period?: string | null
  backfill_target_period?: string | null
  backfill_cross_quarter?: unknown
  backfill_cross_year?: unknown
  closed_period_blocked?: unknown
  closed_period_block_reason?: string | null
  [key: string]: unknown
}

/**
 * 分类的来源：
 * - explicit：行上自带分类（用户确认过）
 * - suggested：后端按品名规则给出建议
 * - fallback：没有任何依据，仅按方向兜底（不能当成用户决定提交）
 */
export type InvoiceCategorySource = 'explicit' | 'suggested' | 'fallback'

export interface InvoicePreviewRow extends InvoicePreviewSource {
  _direction: string
  _category: string
  _categoryHint: string
  _categorySource: InvoiceCategorySource
  _payer: InvoicePayerState
  _backfillPriorPeriod: boolean
}

/**
 * 导入行的分类：行自带分类 > 后端按品名的确定性建议 > 方向兜底。
 *
 * 电票 XML/PDF 管线与没有分类列的 Excel 都不产出 category，以前一律兜底
 * 「其他支出」：品名写着「软件测试服务」的服务费被记进 5602999 管理费用-其他
 * （2026-10 王翼 ¥300 即此形态），销项票还会因分类与方向不同侧被收支校验拒单。
 * 发票导入预览与结账向导批量导入共用这一份判断，避免两条路径分叉。
 */
export function resolveInvoiceCategory(
  category: unknown,
  suggestedCategory: unknown,
  direction?: unknown,
): string {
  const explicit = String(category ?? '').trim()
  if (explicit) return explicit
  const suggested = String(suggestedCategory ?? '').trim()
  if (suggested) return suggested
  return String(direction || '') === 'income' ? '主营业务收入' : '其他支出'
}

/**
 * 预览行初始化：分类规则同 {@link resolveInvoiceCategory}；
 * 建议来源会带成输入框下的说明，用户手改分类后由页面清空。
 */
export function invoicePreviewRow(row: InvoicePreviewSource): InvoicePreviewRow {
  const explicit = String(row.category ?? '').trim()
  const suggested = String(row.suggestedCategory ?? '').trim()
  const usedSuggestion = !explicit && Boolean(suggested)
  const categorySource: InvoiceCategorySource = explicit
    ? 'explicit'
    : usedSuggestion
      ? 'suggested'
      : 'fallback'
  return {
    ...row,
    _direction: String(row.direction || 'expense'),
    _category: resolveInvoiceCategory(row.category, row.suggestedCategory, row.direction),
    _categoryHint: usedSuggestion
      ? String(row.suggestedCategoryReason || '').trim() || '按发票品名建议'
      : categorySource === 'fallback'
        ? '未匹配到品名规则，导入时自动补分类'
        : '',
    _categorySource: categorySource,
    _payer: initialInvoicePayer(row.payer),
    _backfillPriorPeriod: false,
  }
}

/**
 * 预览行是否允许进入本次入账：
 * - 重复发票永远跳过；
 * - 早于已过账期初日期的发票默认跳过，仅当用户显式勾选「补记到当期」才允许入账。
 */
export function isInvoiceRowImportable(row: {
  is_duplicate?: unknown
  is_pre_opening?: unknown
  _backfillPriorPeriod?: unknown
  closed_period_blocked?: unknown
}): boolean {
  if (row.is_duplicate) return false
  if (row.is_pre_opening && !row._backfillPriorPeriod) return false
  if (row.closed_period_blocked) return false
  return true
}

export function formatClosedPeriodBackfillNotice(opts: {
  count: number
  fromMonths?: string[]
  toMonths?: string[]
}): string {
  if (!opts.count || opts.count <= 0) return ''
  const from = opts.fromMonths && opts.fromMonths.length > 0 ? opts.fromMonths.join('、') : '已关账期间'
  const to = opts.toMonths && opts.toMonths.length > 0 ? opts.toMonths.join('、') : '当前开放期'
  return `其中 ${opts.count} 张原属已关账期间（${from}）的发票，已保留原开票日期并自动补记至开放期 ${to}`
}

export function formatClosedPeriodVatWarning(opts: {
  incomeCount: number
  crossQuarterCount?: number
  fromMonths?: string[]
}): string {
  if (!opts.incomeCount || opts.incomeCount <= 0) return ''
  const from = opts.fromMonths && opts.fromMonths.length > 0 ? opts.fromMonths.join('、') : '原开票期间'
  const quarterTip =
    opts.crossQuarterCount && opts.crossQuarterCount > 0
      ? '其中含跨季度销项，可能影响小规模纳税人按季 30 万免税起征点判断，'
      : ''
  return (
    `提示：本次补记含 ${opts.incomeCount} 张销项发票，增值税纳税义务仍属于原开票期（${from}）。` +
    `${quarterTip}请在结账前核对「跨期补记台账 / 增值税申报所属期差异」清单。`
  )
}

/**
 * 发给后端的补记标记：仅当早于期初日且用户显式勾选时携带 backfillPriorPeriod=true。
 */
export function invoiceBackfillPayload(row: {
  is_pre_opening?: unknown
  _backfillPriorPeriod?: unknown
}): { backfillPriorPeriod?: boolean } {
  return row.is_pre_opening && row._backfillPriorPeriod
    ? { backfillPriorPeriod: true }
    : {}
}

export function preOpeningCutoffLabel(kind?: string | null): string {
  if (kind === 'start_date') return '账套启用日期'
  if (kind === 'both') return '期初/启用日期'
  return '期初余额日期'
}

export function preOpeningRowTagText(row: {
  pre_opening_reason?: unknown
  _backfillPriorPeriod?: unknown
}): string {
  if (row._backfillPriorPeriod) return '补记到当期'
  if (row.pre_opening_reason === 'before_start_date') return '早于启用日·默认跳过'
  return '早于期初·默认跳过'
}

function toCents(val: unknown): number {
  if (val === null || val === undefined || val === '') return 0
  const cleaned = typeof val === 'number' ? val : Number(String(val).replace(/,/g, '').trim())
  if (!Number.isFinite(cleaned)) return 0
  return Math.round(cleaned * 100)
}

function centsToText(cents: number): string {
  return (cents / 100).toFixed(2)
}

/**
 * 实时汇总预览中将被默认跳过的历史发票（排除重复行与已勾选补记的行）。
 * 使用整数分累加避免 JS 浮点漂移，与后端 pre_opening_summary 保持同构。
 */
export function summarizePreOpeningRows(
  rows: Array<{
    is_duplicate?: unknown
    is_pre_opening?: unknown
    _backfillPriorPeriod?: unknown
    _direction?: unknown
    direction?: unknown
    invoice_date?: unknown
    total_amount?: unknown
    amount?: unknown
    tax_amount?: unknown
  }>,
): PreOpeningSummary {
  const months = new Set<string>()
  let count = 0
  let incomeCount = 0
  let incomeCents = 0
  let incomeExclCents = 0
  let expenseCount = 0
  let expenseCents = 0

  for (const row of rows) {
    if (row.is_duplicate || !row.is_pre_opening || row._backfillPriorPeriod) continue
    count += 1
    const match = String(row.invoice_date ?? '').trim().match(/^(\d{4})[-/](\d{1,2})/)
    if (match) {
      months.add(`${match[1]}-${match[2].padStart(2, '0')}`)
    }
    const direction = String(row._direction || row.direction || 'expense').trim()
    const rawAmount =
      row.total_amount !== undefined && row.total_amount !== null && String(row.total_amount).trim() !== ''
        ? row.total_amount
        : row.amount
    const amountCents = toCents(rawAmount)
    const taxCents = toCents(row.tax_amount)
    const exclCents = Math.abs(taxCents) <= Math.abs(amountCents) ? amountCents - taxCents : amountCents

    if (direction === 'income') {
      incomeCount += 1
      incomeCents += amountCents
      incomeExclCents += exclCents
    } else if (direction === 'expense') {
      expenseCount += 1
      expenseCents += amountCents
    }
  }

  return {
    count,
    months: [...months].sort(),
    incomeCount,
    incomeAmount: centsToText(incomeCents),
    incomeExclTax: centsToText(incomeExclCents),
    expenseCount,
    expenseAmount: centsToText(expenseCents),
  }
}

export function formatMonthSpan(months: string[]): string {
  if (!Array.isArray(months) || months.length === 0) return ''
  if (months.length === 1) return months[0]
  return `${months[0]} ~ ${months[months.length - 1]}`
}

export function mergePreOpeningSummaries(
  summaries: Array<PreOpeningSummary | null | undefined>,
): PreOpeningSummary | null {
  const valid = summaries.filter((s): s is PreOpeningSummary => Boolean(s && s.count > 0))
  if (valid.length === 0) return null
  const months = new Set<string>()
  let count = 0
  let incomeCount = 0
  let incomeCents = 0
  let incomeExclCents = 0
  let expenseCount = 0
  let expenseCents = 0
  for (const item of valid) {
    count += item.count
    incomeCount += item.incomeCount
    incomeCents += toCents(item.incomeAmount)
    incomeExclCents += toCents(item.incomeExclTax)
    expenseCount += item.expenseCount
    expenseCents += toCents(item.expenseAmount)
    for (const m of item.months || []) months.add(m)
  }
  return {
    count,
    months: [...months].sort(),
    incomeCount,
    incomeAmount: centsToText(incomeCents),
    incomeExclTax: centsToText(incomeExclCents),
    expenseCount,
    expenseAmount: centsToText(expenseCents),
  }
}

export function formatPreOpeningSummaryText(summary: PreOpeningSummary | null | undefined): string {
  if (!summary || summary.count <= 0) return ''
  const parts: string[] = []
  if (summary.incomeCount > 0) {
    const inclText = formatMoney(Number(summary.incomeAmount) || 0)
    const exclDiffers =
      summary.incomeExclTax !== undefined &&
      summary.incomeExclTax !== '' &&
      summary.incomeExclTax !== summary.incomeAmount
    const exclPart = exclDiffers ? `（不含税 ${formatMoney(Number(summary.incomeExclTax) || 0)}）` : ''
    parts.push(`销项 ${summary.incomeCount} 张 ${inclText}${exclPart}`)
  }
  if (summary.expenseCount > 0) {
    parts.push(`进项 ${summary.expenseCount} 张 ${formatMoney(Number(summary.expenseAmount) || 0)}`)
  }
  return parts.length > 0 ? parts.join(' · ') : `共 ${summary.count} 张`
}

/**
 * 发给后端的分类字段：只有用户确认/规则建议过的分类才提交。
 *
 * 兜底值（其他支出 / 主营业务收入）是展示用的占位，不是用户决定。把它当
 * category 发过去会让后端误以为「用户已确认」，从而跳过补分类——2026-06
 * 「微信平台服务」300 元就是这样静默进了 5602999 管理费用-其他。
 */
export function invoiceCategoryPayload(
  row: Pick<InvoicePreviewRow, '_category' | '_categorySource'>,
): { category?: string } {
  return row._categorySource === 'fallback' ? {} : { category: row._category }
}

/** 员工垫付必须选到人：裸 employee_personal 不会建个人往来，2241 会两头落空。 */
export function hasUnnamedEmployeePayer(
  rows: Array<{ direction: string; payer?: InvoicePayerState | null }>,
): boolean {
  return rows.some(
    (row) =>
      row.direction === 'expense' &&
      row.payer?.kind === 'employee_personal' &&
      !String(row.payer.employeeName || '').trim(),
  )
}

// ─────────────────────────────────────────────────────────────────────────────
// 发票导入文件识别
//
// 结账向导和发票台账都允许从 Excel 导入发票，但两条路径都有"模糊列名映射"：
// 只要表头里出现「金额」就当成发票金额。银行流水恰好有「支出金额/收入金额/
// 账户余额」，被映射后能通过后端旧校验，批量生成无号码、无开票日期的草稿
// 发票（2026-11 真实发生）。文件级拦截是第一道闸，后端 parse 的发票要素校验
// 是第二道，两道都要有。
// ─────────────────────────────────────────────────────────────────────────────

/** 资金流水/对账单的特征表头：命中两条以上就认定不是发票明细。 */
const STATEMENT_HEADER_PATTERNS: RegExp[] = [
  /交易时间|交易日期|记账日期|入账日期/,
  /交易金额|支出金额|收入金额|发生额|借方金额|贷方金额/,
  /账户余额|余额（元）|余额\(元\)|^余额$/,
  /对方账号|对手方.*账号|己方.*账号|收付款方账号/,
  /对方户名|对手方.*户名|己方.*户名|收款方户名|付款方户名/,
  /摘要|附言|用途|交易类型/,
]

/** 发票明细表头：税务发票导出、代账软件发票清单至少会命中一条。 */
const INVOICE_HEADER_PATTERNS: RegExp[] = [
  /发票号码|发票代码|发票编号|数电(发票)?号码|数电号码/,
  /开票日期|开票时间|发票日期/,
  /销方名称|销售方名称|销方识别号|销售方识别号/,
  /购买方名称|购方名称|购方识别号|购买方识别号/,
  /价税合计|不含税金额|税额|税率/,
  /税收分类编码|货物或应税劳务|发票票种|发票状态/,
  /invoice.*(no|num|date|amount)|seller|buyer/i,
]

function normalizeColumns(columns: string[]): string[] {
  return columns.map((column) => String(column ?? '').trim()).filter(Boolean)
}

/** 表头像银行/支付流水（至少两条特征）。 */
export function looksLikeStatementColumns(columns: string[]): boolean {
  const cols = normalizeColumns(columns)
  return STATEMENT_HEADER_PATTERNS.filter((pattern) => cols.some((column) => pattern.test(column))).length >= 2
}

/** 表头像发票明细（至少命中两条不同特征，避免银行流水偶含单个词误伤）。 */
export function looksLikeInvoiceColumns(columns: string[]): boolean {
  const cols = normalizeColumns(columns)
  return INVOICE_HEADER_PATTERNS.filter((pattern) => cols.some((column) => pattern.test(column))).length >= 2
}

/** 表头里是否至少有一个发票字段。 */
export function hasInvoiceColumns(columns: string[]): boolean {
  const cols = normalizeColumns(columns)
  return INVOICE_HEADER_PATTERNS.some((pattern) => cols.some((column) => pattern.test(column)))
}

/**
 * 判断文件能否进入发票导入，返回拒绝原因；null 表示可以继续。
 *
 * @param allowManualMapping 发票台账的映射向导允许用户手动指定列，此时只拦
 *   明确是流水的文件；结账向导没有映射步骤，还要求表头确实像发票。
 */
export function invoiceFileRejection(
  columns: string[],
  opts: { allowManualMapping?: boolean } = {},
): string | null {
  if (looksLikeStatementColumns(columns)) {
    return '这是银行流水/资金明细，不是发票明细。请到「银行流水」上传，系统会按流水自动对账。'
  }
  if (!opts.allowManualMapping && !hasInvoiceColumns(columns)) {
    return '表头里没有发票号码、开票日期、购销方等发票字段，这不像税务发票明细导出文件。'
  }
  return null
}

/**
 * 发票台账行是否允许直接删除：
 * 只有关联凭证仍处于待过账（draft / pending_review）时可删；
 * 已过账凭证不可变，只能红冲。
 */
export function canDeleteInvoiceLedgerRow(row: {
  entryId?: string | null
  voucherStatus?: string | null
  voucherRef?: string | null
}): boolean {
  if (!row.entryId) return false
  const status = String(row.voucherStatus || '').trim()
  if (status) {
    return status === 'draft' || status === 'pending_review'
  }
  return !String(row.voucherRef || '').trim()
}

/**
 * 手动红冲退回台账、等待重新入账的发票：
 * 已解除凭证绑定（entryId 为空）且后端保留了原凭证重记快照。
 */
export function isInvoiceAwaitingRebook(row: {
  entryId?: string | null
  rebookAvailable?: boolean | null
}): boolean {
  return !row.entryId && Boolean(row.rebookAvailable)
}

/** 可一键重新入账（生成草稿，不会静默过账） */
export function canRebookInvoiceLedgerRow(row: {
  entryId?: string | null
  rebookAvailable?: boolean | null
}): boolean {
  return isInvoiceAwaitingRebook(row)
}

/** 可确认不再入账（删除退回的台账行，原件退回暂存） */
export function canDiscardInvoiceLedgerRow(row: {
  entryId?: string | null
  rebookAvailable?: boolean | null
}): boolean {
  return isInvoiceAwaitingRebook(row)
}
