/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { formatMoney } from './format'
import { findPlatformBillMetaBySource, platformBillLabelBySource } from './platformBill'

export interface ClosingWizardEntryLike {
  id?: string
  direction?: string
  amount?: number | string | null
  billingStatus?: string | null
  paymentDate?: string | null
  category?: string | null
  voucherLines?: unknown
  payer?: string | null
  paymentStatus?: string | null
  source?: string | null
  sourceType?: string | null
  platform_status?: string | null
  platform_order_no?: string | null
  is_monthly_summary?: boolean | null
  status?: string | null
  voucherStatus?: string | null
  entryType?: string | null
  entry_type?: string | null
  reversalOf?: string | null
  invoiceNumber?: string | null
  documentKind?: string | null
  documentKindLabel?: string | null
  receiptCode?: string | null
  receiptNumber?: string | null
  isRedInvoice?: boolean | null
  title?: string | null
  date?: string | null
  occurDate?: string | null
  buyer_name?: string | null
  buyerName?: string | null
}

export interface AdvanceBalanceEntryLike {
  id: string
  sourceId?: string | null
  voucherNo?: string
  date: string
  period: string
  summary: string
  category: string
  amount: string
  direction: 'advance' | 'reimbursement'
  isCurrentMonth: boolean
}

export interface AdvanceBalancePersonLike {
  payer: string
  kind: 'boss' | 'employee' | 'shareholder'
  name: string
  opening: string | number
  advance: string | number
  reimbursed: string | number
  closing: string | number
  count: number
  lastDate: string
  entries?: AdvanceBalanceEntryLike[]
}

export interface AdvanceBalancesSnapshot {
  month?: string
  items: AdvanceBalancePersonLike[]
  totals?: {
    opening: string | number
    advance: string | number
    reimbursed: string | number
    closing: string | number
  }
}

export interface BossLedgerSummary {
  customerOwes: number
  customerCount: number
  companyOwesSupplier: number
  supplierCount: number
  companyOwesBossAndEmp: number
  bossOnly: number
  empOnly: number
  /** 非老板股东垫付未报销（单一老板决策后，其他股东按人拆桶） */
  shareholderOnly: number
  advanceOpening: number
  advanceMonthOccurred: number
  advanceMonthReimbursed: number
  fromAdvanceLedger: boolean
  hasAny: boolean
}

export interface ClosingWizardStatementLike {
  id?: string | null
  amount?: number | string | null
  matched_entry_id?: string | null
  matched_entry_ids?: string[] | null
  description?: string | null
  transaction_date?: string | null
}

/** 研发支出分类名：结账第二步据此决定是否就地展开研发归集。 */
export const RD_EXPENSE_CATEGORY = '研发支出-费用化支出'

/** 研发项目参与归集的最小形状（与后端 rd_projects 的字段保持一致）。 */
export interface RdProjectLike {
  status?: string | null
  startDate?: string | null
  endDate?: string | null
}

/** 与后端 _add_lines 的校验口径一致：只有 active/completed 的项目可以归集费用。 */
export const RD_PROJECT_ACTIVE_STATUSES = ['active', 'completed']

/**
 * 研发项目在指定月份是否可用于归集。

 * 后端 _add_lines 会校验记账日期落在 [start_date, end_date] 内，否则报
 * RD_PROJECT_DATE_MISMATCH。前端提前按月过滤，避免常驻入口点下去才报错；
 * 口径比后端更严的那部分（日期）必须收敛在这里，防止两处漂移。
 */
export function isEffectiveRdProject(
  project?: RdProjectLike | null,
  month?: string | null,
): boolean {
  if (!project) return false
  if (!RD_PROJECT_ACTIVE_STATUSES.includes(String(project.status || ''))) return false
  if (!month) return true
  const [yearText, monthText] = String(month).split('-')
  const year = Number(yearText)
  const monthIndex = Number(monthText)
  if (!year || !monthIndex) return true
  const monthStart = `${yearText}-${String(monthIndex).padStart(2, '0')}-01`
  const lastDay = new Date(Date.UTC(year, monthIndex, 0)).getUTCDate()
  const monthEnd = `${yearText}-${String(monthIndex).padStart(2, '0')}-${String(lastDay).padStart(2, '0')}`
  const startDate = project.startDate ? String(project.startDate).slice(0, 10) : ''
  const endDate = project.endDate ? String(project.endDate).slice(0, 10) : ''
  if (startDate && startDate > monthEnd) return false
  if (endDate && endDate < monthStart) return false
  return true
}

/** 账号内有任意可用于该月份的研发项目时，结账第二步常驻研发归集入口。 */
export function hasEffectiveRdProjects(
  projects?: RdProjectLike[] | null,
  month?: string | null,
): boolean {
  return (projects || []).some((project) => isEffectiveRdProject(project, month))
}

export function signedInvoiceAmount(invoice?: ClosingWizardEntryLike | null): number {
  if (!invoice) return 0
  const rawAmount = Number(invoice.amount) || 0
  if (rawAmount < 0) return rawAmount
  const amount = Math.abs(rawAmount)
  if (invoice.direction === 'expense') return -amount
  if (invoice.direction === 'income') return amount
  if (invoice.direction === 'owner_transfer')
    return Number(invoice.amount) || 0
  return Number(invoice.amount) || 0
}

// 展示用：发票原始金额（正常发票为正，红字发票保留负号），负号只表示真实红冲，
// 与全站金额展示口径一致。配对与差额计算仍需用 signedInvoiceAmount 的对账符号。
export function invoiceDisplayAmount(invoice?: ClosingWizardEntryLike | null): number {
  return invoice ? (Number(invoice.amount) || 0) : 0
}

export function groupedEntryTotal(entries: ClosingWizardEntryLike[]): number {
  // Match the server: prefer the group's actual bank effect. Summing each
  // entry's bank-or-clearing effect counts the same receipt twice after settlement.
  const bankCents = entries.reduce((sum, entry) => sum + Math.round(100 * (
    entry.voucherLines ? voucherAccountEffect(entry, '1002') : signedInvoiceAmount(entry)
  )), 0)
  if (bankCents !== 0) return bankCents / 100
  return entries.reduce((sum, entry) => sum + Math.round(
    100 * (voucherAccountEffect(entry, '1012001') + voucherAccountEffect(entry, '1012')),
  ), 0) / 100
}

function voucherAccountEffect(entry: ClosingWizardEntryLike, accountCode: string): number {
  const voucher = entry.voucherLines as {
    debit?: Array<{ accountCode?: string; amount?: number | string | null }>
    credit?: Array<{ accountCode?: string; amount?: number | string | null }>
  } | null | undefined
  if (!voucher || typeof voucher !== 'object') return 0
  const debitLines = Array.isArray(voucher.debit) ? voucher.debit : []
  const creditLines = Array.isArray(voucher.credit) ? voucher.credit : []
  const debit = debitLines.reduce((sum, line) => (
    line.accountCode === accountCode ? sum + (Number(line.amount) || 0) : sum
  ), 0)
  const credit = creditLines.reduce((sum, line) => (
    line.accountCode === accountCode ? sum + (Number(line.amount) || 0) : sum
  ), 0)
  return debit - credit
}

export function reconciliationEntryEffect(entry: ClosingWizardEntryLike): number {
  if (!entry.voucherLines) return signedInvoiceAmount(entry)
  const bankEffect = voucherAccountEffect(entry, '1002')
  if (Math.abs(bankEffect) > 1e-9) return bankEffect
  const settlementEffect = voucherAccountEffect(entry, '1012001') + voucherAccountEffect(entry, '1012')
  if (Math.abs(settlementEffect) > 1e-9) return settlementEffect
  return bankEffect
}

export function reconciliationDifference(
  statementAmount: number | string | null | undefined,
  entries: ClosingWizardEntryLike[],
): number {
  return Number(((Number(statementAmount) || 0) - groupedEntryTotal(entries)).toFixed(2))
}

export function getStatementMatchedEntryIds(statement?: ClosingWizardStatementLike | null): string[] {
  if (!statement) return []
  const ids: string[] = []
  for (const rawId of statement.matched_entry_ids || []) {
    const entryId = String(rawId || '').trim()
    if (entryId && !ids.includes(entryId)) ids.push(entryId)
  }
  const legacyId = String(statement.matched_entry_id || '').trim()
  if (legacyId && !ids.includes(legacyId)) ids.unshift(legacyId)
  return ids
}

// ── 发票销方 ↔ 流水对手方亲和 ────────────────────────────────────────────────
// 与后端 services/bank_service.py 的 seller_affinity 同口径：金额+日期之外的
// 第三道配对证据。「疑似对应」提示不能只靠金额巧合（社保金库 vs 科技公司发票）。

const BANK_BRANCH_NOISE_RE = /[\u4e00-\u9fa5]{2,14}银行(?:股份有限公司)?(?:[\u4e00-\u9fa5]{0,16}(?:支行|分行|营业部|分理处))?/g
const CORP_LEGAL_SUFFIX_RE = /(?:有限责任公司|股份有限公司|有限合伙企业|有限合伙|有限公司|股份公司|集团公司|分公司|公司|企业|集团)/g

function affinityClean(text: string): string {
  return String(text || '').replace(/[^\w\u4e00-\u9fa5]/g, '')
}

function affinityCore(text: string, stripBankBranch = false): string {
  let raw = String(text || '')
  if (stripBankBranch) raw = raw.replace(BANK_BRANCH_NOISE_RE, '')
  return affinityClean(raw).replace(CORP_LEGAL_SUFFIX_RE, '')
}

function hanSet(text: string): Set<string> {
  return new Set(String(text || '').match(/[\u4e00-\u9fa5]/g) || [])
}

/** 流水描述里的结构化对手方：「… (对方: xxx)」中的 xxx；无则空串。 */
export function statementCounterpartyOf(description?: string | null): string {
  const match = String(description || '').match(/[(（]对方[:：]\s*([^)）]+)[)）]/)
  return (match?.[1] || '').trim()
}

/** 发票类账目的销方名：标题「发票-」前缀之后的部分（导入即以此生成标题）。 */
export function entrySellerName(entry?: ClosingWizardEntryLike | null): string {
  const title = String(entry?.title || '')
  return title.includes('发票-') ? title.split('发票-').pop()!.trim() : ''
}

/** 发票类账目的对手方名：销项发票（income）取购方，进项发票（expense）取销方。 */
function entryInvoiceCounterpartyName(entry?: ClosingWizardEntryLike | null): string {
  if (entry?.direction === 'income') {
    return String(entry.buyer_name || entry.buyerName || '').trim()
  }
  return entrySellerName(entry)
}

/**
 * 历史已入库销项发票可能把标题落成了「发票-自己公司」，展示时兜底替换为购方客户名；
 * 进项发票、非发票条目或手工自定义非「发票-」标题一律原样返回。
 */
export function displayEntryTitle(entry?: ClosingWizardEntryLike | null): string {
  const title = String(entry?.title || '')
  if (entry?.direction !== 'income') return title
  const isInvoice = entry.source === 'invoice_import' || Boolean(entry.invoiceNumber)
  if (!isInvoice) return title
  const buyer = String(entry.buyer_name || entry.buyerName || '').trim()
  if (!buyer) return title
  const match = title.match(/^(.*?)发票-(.+)$/)
  if (!match) return title
  const [, prefix, suffix] = match
  if (suffix.trim() === buyer || suffix.includes(buyer)) return title
  return `${prefix}发票-${buyer}`
}

/**
 * 发票对手方（进项取销方、销项取购方）与流水是否相关。任一满足即相关：
 * - 流水「对方」与发票对手方互相包含（≥2 字）
 * - 去掉对方段后的描述与发票对手方有足够汉字交集：报销场景（描述含「报销/垫付」）
 *   商户名常只有 2 字品牌（百度/智谱），阈值放宽到 2；非报销场景保持 ≥3
 * - 清洗后整段互相包含（≥6 字）
 * 非发票类账目（标题无「发票-」）或缺失购方名的销项发票无从判断对手方，返回 true 走原有规则。
 */
export function statementSellerAffinity(
  statement?: ClosingWizardStatementLike | null,
  entry?: ClosingWizardEntryLike | null,
): boolean {
  const seller = affinityClean(entryInvoiceCounterpartyName(entry))
  if (!seller) return true
  const sellerCore = affinityCore(seller)
  const desc = String(statement?.description || '')
  const counterparty = affinityClean(statementCounterpartyOf(desc))
  if (counterparty.length >= 2 && (
    counterparty === seller || counterparty.includes(seller) || seller.includes(counterparty)
  )) return true
  const counterpartyCore = affinityCore(counterparty)
  if (counterpartyCore.length >= 2 && sellerCore.length >= 2 && (
    counterpartyCore === sellerCore || counterpartyCore.includes(sellerCore) || sellerCore.includes(counterpartyCore)
  )) return true
  if (!sellerCore) return false
  const descRawBody = desc.replace(/[(（]对方[:：][^)）]+[)）]/g, '')
  const descBody = affinityClean(descRawBody)
  const descCore = affinityCore(descRawBody, true)
  const isReimbursement = descBody.includes('报销') || descBody.includes('垫付')
  const threshold = isReimbursement ? 2 : 3
  const common = [...hanSet(descCore)].filter((ch) => hanSet(sellerCore).has(ch)).length
  if (common >= threshold) return true
  return descCore.length >= 6 && (descCore.includes(sellerCore) || sellerCore.includes(descCore))
}

/** 是否为微信/支付宝/汇来米等第三方平台待结算账单（此类单据只走平台汇总净额核销，不直配普通客户银行流水）。 */
export function isPlatformBillEntry(entry?: ClosingWizardEntryLike | null): boolean {
  const source = String(entry?.source || '').trim()
  if (!source) return false
  return Boolean(findPlatformBillMetaBySource(source)) || source.endsWith('_bill')
}

export interface InTransitPlatformBillsSummary {
  count: number
  netAmount: number
  dates: string[]
  platformLabels: string[]
}

/**
 * 汇总当月已入账、挂在 1012*（平台待结算）且尚未被任何银行流水匹配/核销的逐笔平台订单。
 * 用于第二步提示用户「月底跨月 T+1 在途平台收款已入账、待次月银行到账后自动核销」，避免误以为漏导。
 */
export function summarizeInTransitPlatformBills(
  entries: ClosingWizardEntryLike[],
  suggestedMatchedEntryIds: Set<string>,
): InTransitPlatformBillsSummary | null {
  let netCents = 0
  const orderKeys = new Set<string>()
  const dateSet = new Set<string>()
  const labelSet = new Set<string>()

  for (const entry of entries) {
    if (!isPlatformBillEntry(entry)) continue
    const id = String(entry.id || '')
    if (!id || suggestedMatchedEntryIds.has(id)) continue
    const platformStatus = String(entry.platform_status || '').trim().toUpperCase()
    if (entry.is_monthly_summary || platformStatus === 'SUMMARY') continue

    const voucher = entry.voucherLines as { debit?: any[]; credit?: any[] } | null | undefined
    if (!voucher) continue
    const debitLines = Array.isArray(voucher.debit) ? voucher.debit : []
    const creditLines = Array.isArray(voucher.credit) ? voucher.credit : []

    let has1012 = false
    for (const line of debitLines) {
      if (String(line?.accountCode || '').startsWith('1012')) {
        has1012 = true
        netCents += Math.round((Number(line?.amount) || 0) * 100)
      }
    }
    for (const line of creditLines) {
      if (String(line?.accountCode || '').startsWith('1012')) {
        has1012 = true
        netCents -= Math.round((Number(line?.amount) || 0) * 100)
      }
    }
    if (!has1012) continue

    const orderNo = String(entry.platform_order_no || '').trim()
    if (orderNo) {
      orderKeys.add(`${String(entry.source || '')}:${orderNo}`)
    } else if (platformStatus !== 'FEE') {
      orderKeys.add(id)
    }

    if (platformStatus !== 'FEE') {
      const dateStr = String(entry.date || entry.occurDate || '').slice(0, 10)
      if (dateStr) dateSet.add(dateStr)
    }
    const label = findPlatformBillMetaBySource(String(entry.source || ''))?.label
    if (label) labelSet.add(label)
  }

  const count = orderKeys.size
  if (count === 0 || netCents <= 0) return null
  return {
    count,
    netAmount: netCents / 100,
    dates: [...dateSet].sort(),
    platformLabels: [...labelSet],
  }
}

/**
 * 流水与未关联单据是否满足「吻合发票」直配条件：
 * 1) 排除第三方平台待结算账单（huilaimi_bill / wechat_bill / alipay_bill 等）；
 * 2) 仅限发票/收据类单据（invoice_import / receipt_import / 含发票号 / 标题含「发票-」）；
 * 3) 方向与金额精确匹配（差额 < 0.01）；
 * 4) 双方均有有效日期时，日期差在 ±10 天以内；
 * 5) 必须通过对手方亲和校验；若流水有明确对手方而单据缺少对手方名，不盲配。
 */
export function isDirectInvoiceMatchCandidate(
  statement?: ClosingWizardStatementLike | null,
  entry?: ClosingWizardEntryLike | null,
): boolean {
  if (!statement || !entry) return false
  if (isPlatformBillEntry(entry)) return false
  const source = String(entry.source || '').trim()
  const isDocumentEntry =
    source === 'invoice_import'
    || source === 'receipt_import'
    || Boolean(entry.invoiceNumber)
    || String(entry.title || '').includes('发票-')
  if (!isDocumentEntry) return false
  const stmtAmount = Number(statement.amount) || 0
  const entryAmount = Math.abs(Number(entry.amount) || 0)
  if (Math.abs(Math.abs(stmtAmount) - entryAmount) >= 0.01) return false
  if (!isDirectionCompatible(entry.direction, stmtAmount)) return false

  const stmtDate = String(statement.transaction_date || '').slice(0, 10)
  const entryDate = String(entry.date || entry.occurDate || '').slice(0, 10)
  if (/^\d{4}-\d{2}-\d{2}$/.test(stmtDate) && /^\d{4}-\d{2}-\d{2}$/.test(entryDate)) {
    const dayDiff = Math.abs(Date.parse(entryDate) - Date.parse(stmtDate)) / 86400000
    if (Number.isFinite(dayDiff) && dayDiff > 10) return false
  }

  const stmtCounterparty = affinityClean(statementCounterpartyOf(statement.description))
  const entryCounterparty = affinityClean(entryInvoiceCounterpartyName(entry))
  if (stmtCounterparty.length >= 2 && !entryCounterparty) return false

  return statementSellerAffinity(statement, entry)
}

export interface SameCounterpartyMonthStatementsSummary {
  count: number
  totalAmount: number
  items: Array<{
    id: string
    date: string
    amount: number
    matched: boolean
    description: string
  }>
}

function stripLegalSuffixForAffinity(name: string): string {
  return affinityClean(name).replace(/(有限责任公司|股份有限公司|集团有限公司|有限公司|集团)$/, '')
}

/**
 * 扫描当月全部公户流水（含已入账/已关联与待处理），找出同客商同方向流水，
 * 用于在「无精确等额未匹配流水」时提示分笔回款或被错配的情况。
 */
export function findSameCounterpartyMonthStatements(
  entry?: ClosingWizardEntryLike | null,
  monthStatements: ClosingWizardStatementLike[] = [],
): SameCounterpartyMonthStatementsSummary | null {
  if (!entry || !monthStatements.length) return null
  const rawParty = entryInvoiceCounterpartyName(entry)
  const cleanParty = affinityClean(rawParty)
  if (cleanParty.length < 2) return null
  const coreParty = stripLegalSuffixForAffinity(rawParty)

  const items: SameCounterpartyMonthStatementsSummary['items'] = []
  let totalAmount = 0
  for (const stmt of monthStatements) {
    if (!stmt || !isDirectionCompatible(entry.direction, Number(stmt.amount) || 0)) continue
    const stmtCounterparty = statementCounterpartyOf(stmt.description)
    const stmtClean = affinityClean(stmtCounterparty)
    const stmtCore = stripLegalSuffixForAffinity(stmtCounterparty)
    const coreMatch =
      coreParty.length >= 4 &&
      stmtCore.length >= 4 &&
      (stmtCore === coreParty || stmtCore.includes(coreParty) || coreParty.includes(stmtCore))
    const exactOrContains =
      stmtClean.length >= 2 &&
      (stmtClean === cleanParty || stmtClean.includes(cleanParty) || cleanParty.includes(stmtClean))
    if (!coreMatch && !exactOrContains) {
      if (stmtClean.length >= 2 || !statementSellerAffinity(stmt, entry)) continue
    }
    const absAmt = Math.abs(Number(stmt.amount) || 0)
    totalAmount = Number((totalAmount + absAmt).toFixed(2))
    items.push({
      id: String(stmt.id || ''),
      date: String(stmt.transaction_date || '').slice(0, 10),
      amount: absAmt,
      matched: getStatementMatchedEntryIds(stmt).length > 0,
      description: String(stmt.description || ''),
    })
  }
  if (!items.length) return null
  return { count: items.length, totalAmount, items }
}

export function amountClassForDirection(direction?: string, amount?: number | string | null): 'income' | 'expense' {
  if (direction === 'income') return 'income'
  if (direction === 'expense') return 'expense'
  return (Number(amount) || 0) >= 0 ? 'income' : 'expense'
}

export function isReconciledEntry(entry?: ClosingWizardEntryLike | null): boolean {
  return entry?.billingStatus === 'reconciled'
}

export function getMatchedEntryIdSets(
  statements: ClosingWizardStatementLike[],
  entries: ClosingWizardEntryLike[],
): { linkedEntryIds: Set<string>; confirmedEntryIds: Set<string> } {
  const entriesById = new Map(entries.map((entry) => [String(entry.id || ''), entry]))
  const linkedEntryIds = new Set<string>()
  const confirmedEntryIds = new Set<string>()

  for (const statement of statements) {
    for (const entryId of getStatementMatchedEntryIds(statement)) {
      linkedEntryIds.add(entryId)
      if (isReconciledEntry(entriesById.get(entryId))) {
        confirmedEntryIds.add(entryId)
      }
    }
  }

  return { linkedEntryIds, confirmedEntryIds }
}

export function isDirectionCompatible(direction?: string | null, amount?: number | null): boolean {
  if (!direction) return true
  const amt = Number(amount) || 0
  const bankDir = amt >= 0 ? 'income' : 'expense'
  if (direction === 'owner_transfer') return true
  return direction === bankDir
}

export function buildSuggestedMatchPair(suggestion: any, entries: ClosingWizardEntryLike[]) {
  if (suggestion.type !== 'match') return null
  const ids = getStatementMatchedEntryIds({
    matched_entry_id: suggestion.matchedEntryId,
    matched_entry_ids: suggestion.matchedEntryIds,
  })
  if (ids.length === 0) return null
  const suggestedEntries = suggestion.matchedEntries || [suggestion.matchedEntry].filter(Boolean)
  const pairEntries = ids.map((id) => entries.find((entry) => entry.id === id)
    || suggestedEntries.find((entry: any) => entry.id === id))
  if (pairEntries.some((entry) => !entry)) return null
  const amount = Number(suggestion.statement?.amount) || 0
  if (ids.length > 1) {
    if (Math.abs(reconciliationDifference(amount, pairEntries)) > 0.01) return null
  } else if (!isDirectionCompatible(pairEntries[0].direction, amount)) {
    return null
  }
  return {
    id: suggestion.statementId,
    statementId: suggestion.statementId,
    matchedEntryId: ids[0],
    matchedEntryIds: ids,
    entries: pairEntries,
    invoice: pairEntries[0],
    bank: {
      id: suggestion.statementId,
      title: suggestion.statement?.description || '未命名流水',
      amount,
    },
    confidence: typeof suggestion.confidence === 'string' ? suggestion.confidence
      : `${Math.round((suggestion.confidence || 0) * 100)}%`,
    reason: suggestion.reason || '金额与日期匹配',
    persisted: false,
    status: 'pending',
  }
}

/** 判断是否为银行核销生成的垫付报销还款凭证（属于已发生的还款动作，非未报销垫付单据）。 */
export function isReimbursementSettlementEntry(entry?: ClosingWizardEntryLike | null): boolean {
  if (!entry) return false
  if (String(entry.id || '').startsWith('reim-')) return true
  const category = String(entry.category || '').trim()
  return entry.direction === 'owner_transfer' && (category === '股东垫付报销' || category === '员工垫付报销')
}

/**
 * 判断单据是否已确认为非公户银行存款结算（包括个人垫付、未付款挂账、预存扣除、平台未提现等）。
 * 此类单据不通过公司银行公户进出，无需且无法匹配公户银行流水。
 */
export function isNonBankSettledEntry(entry?: ClosingWizardEntryLike | null): boolean {
  if (!entry || isReimbursementSettlementEntry(entry)) return false
  const payer = String((entry as any).payer || '')
  const paymentStatus = String((entry as any).paymentStatus || '')
  if (paymentStatus === 'unpaid') return true
  if (payer === 'boss_personal' || payer.startsWith('employee_personal') || payer.startsWith('shareholder_personal')) return true
  if (['prepaid_deduct', 'platform_balance', 'advance_offset', 'platform_fee_deduct', 'platform_fee_receivable'].includes(payer)) return true
  return false
}

/** 截至目标月份是否已通过公户收付/报销核销结清；若在更晚月份才核销，回看目标月份时仍算未结清。 */
export function isSettledAsOfMonth(
  entry?: ClosingWizardEntryLike | null,
  targetMonth?: string | null,
): boolean {
  if (!entry) return false
  if (!isReconciledEntry(entry) && (entry as any).billing_status !== 'reconciled') return false
  const payMonth = String(entry.paymentDate || (entry as any).payment_date || '').slice(0, 7)
  if (payMonth && targetMonth && payMonth > targetMonth) return false
  return true
}

/** 截至目标月份仍未报销的个人垫付支出单据。 */
export function isUnreimbursedPersonalAdvanceEntry(
  entry?: ClosingWizardEntryLike | null,
  targetMonth?: string | null,
): boolean {
  if (!entry) return false
  if ((entry as any).is_archive_only || (entry as any).isArchiveOnly) return false
  if (isReversalLikeEntry(entry) || isReimbursementSettlementEntry(entry)) return false
  if (entry.direction !== 'expense') return false
  if (String(entry.paymentStatus || '') === 'unpaid') return false
  const payer = String(entry.payer || '')
  if (
    payer !== 'boss_personal'
    && !payer.startsWith('employee_personal')
    && !payer.startsWith('shareholder_personal')
  ) return false
  return !isSettledAsOfMonth(entry, targetMonth)
}

/**
 * 老板往来小账本汇总（方案 A）：
 * - 客户欠款 / 待付供应商款：从当月已确认挂账且截至当期未核销的单据汇总
 * - 公司欠老板/员工垫付款：优先以 2241 垫付台账接口期末未报余额为权威真值，并叠加尚未过账的当期垫付草稿
 */
export function computeBossLedgerSummary(
  confirmedEntries: ClosingWizardEntryLike[],
  advanceBalances: AdvanceBalancesSnapshot | null,
  targetMonth?: string | null,
): BossLedgerSummary {
  let customerOwesCents = 0
  let customerCount = 0
  let supplierOwesCents = 0
  let supplierCount = 0
  let bossCents = 0
  let empCents = 0
  let shareholderCents = 0

  for (const item of confirmedEntries) {
    const amtCents = Math.round(Math.abs(Number(item.amount) || 0) * 100)
    const status = String(item.paymentStatus || '')
    if (status === 'unpaid' && !isSettledAsOfMonth(item, targetMonth)) {
      if (item.direction === 'income') {
        customerOwesCents += amtCents
        customerCount += 1
      } else if (item.direction === 'expense') {
        supplierOwesCents += amtCents
        supplierCount += 1
      }
    }
  }

  let advanceOpening = 0
  let advanceMonthOccurred = 0
  let advanceMonthReimbursed = 0
  const fromAdvanceLedger = Boolean(advanceBalances && Array.isArray(advanceBalances.items))

  if (fromAdvanceLedger && advanceBalances) {
    const postedIds = new Set<string>()
    for (const person of advanceBalances.items) {
      const closingCents = Math.max(0, Math.round((Number(person.closing) || 0) * 100))
      if (person.kind === 'boss') {
        bossCents += closingCents
      } else if (person.kind === 'shareholder') {
        shareholderCents += closingCents
      } else {
        empCents += closingCents
      }
      for (const e of person.entries || []) {
        const eid = String(e.id || '').trim()
        const sid = String(e.sourceId || '').trim()
        if (eid) postedIds.add(eid)
        if (sid) postedIds.add(sid)
      }
    }
    advanceOpening = Math.round((Number(advanceBalances.totals?.opening) || 0) * 100) / 100
    advanceMonthOccurred = Math.round((Number(advanceBalances.totals?.advance) || 0) * 100) / 100
    advanceMonthReimbursed = Math.round((Number(advanceBalances.totals?.reimbursed) || 0) * 100) / 100

    for (const item of confirmedEntries) {
      const voucherStatus = String(item.voucherStatus || item.status || '')
      const itemId = String(item.id || '').trim()
      if (
        voucherStatus !== 'posted'
        && (!itemId || !postedIds.has(itemId))
        && isUnreimbursedPersonalAdvanceEntry(item, targetMonth)
      ) {
        const amtCents = Math.round(Math.abs(Number(item.amount) || 0) * 100)
        const payerStr = String(item.payer || '')
        if (payerStr === 'boss_personal') {
          bossCents += amtCents
        } else if (payerStr.startsWith('shareholder_personal')) {
          shareholderCents += amtCents
        } else {
          empCents += amtCents
        }
      }
    }
  } else {
    for (const item of confirmedEntries) {
      if (!isUnreimbursedPersonalAdvanceEntry(item, targetMonth)) continue
      const amtCents = Math.round(Math.abs(Number(item.amount) || 0) * 100)
      const payerStr = String(item.payer || '')
      if (payerStr === 'boss_personal') {
        bossCents += amtCents
      } else if (payerStr.startsWith('shareholder_personal')) {
        shareholderCents += amtCents
      } else {
        empCents += amtCents
      }
    }
  }

  const customerOwes = customerOwesCents / 100
  const companyOwesSupplier = supplierOwesCents / 100
  const bossOnly = bossCents / 100
  const empOnly = empCents / 100
  const shareholderOnly = shareholderCents / 100
  const companyOwesBossAndEmp = (bossCents + empCents + shareholderCents) / 100

  return {
    customerOwes,
    customerCount,
    companyOwesSupplier,
    supplierCount,
    companyOwesBossAndEmp,
    bossOnly,
    empOnly,
    shareholderOnly,
    advanceOpening,
    advanceMonthOccurred,
    advanceMonthReimbursed,
    fromAdvanceLedger,
    hasAny: customerOwes > 0 || companyOwesSupplier > 0 || companyOwesBossAndEmp > 0 || advanceMonthReimbursed > 0,
  }
}

/** 冲销凭证、被冲销原凭证，以及由系统冲销后重记的凭证都不再参与人工重新选择。 */
export function isReversalLikeEntry(entry?: ClosingWizardEntryLike | null): boolean {
  if (!entry) return false
  const entryType = String(entry.entryType || entry.entry_type || '')
  const status = String(entry.voucherStatus || entry.status || '')
  return (
    entryType === 'reversal'
    || status === 'reversed'
    || Boolean(String(entry.reversalOf || '').trim())
  )
}

/**
 * 只有未过账的普通确认记录才能恢复为待确认。
 * 已过账记录必须走流水解绑或凭证冲销；银行核销生成的报销垫付款也不能在这里重复重记。
 */
export function canResetEntryDisposition(entry?: ClosingWizardEntryLike | null): boolean {
  if (!entry || isReversalLikeEntry(entry) || !isNonBankSettledEntry(entry)) return false
  const entryStatus = String(entry.voucherStatus || entry.status || '')
  if (entryStatus === 'posted') return false
  const entryId = String(entry.id || '')
  if (entryId.startsWith('reim-') || entry.source === 'bank_import') return false
  return true
}

/**
 * 已过账发票的垫付报销建议（invoiceReimbursement.entryPosted）不能在银行页
 * 直接「按垫付报销入账（两步）」确认——原地改 payer 会被确认层 409 拒绝；
 * 应到结账向导改垫付去向（自动红冲重记）后再两步入账。
 */
export function isInvoiceReimbursementPosted(sug?: unknown): boolean {
  const payload = (sug as { invoiceReimbursement?: { entryPosted?: boolean } | null } | null | undefined)
    ?.invoiceReimbursement
  return Boolean(payload?.entryPosted)
}

/** 是否为「上传其他凭证」导入的非增值税入账凭证（财政票据/完税证明/境外账单/普通收据）。 */
export function isReceiptImportEntry(entry?: ClosingWizardEntryLike | null): boolean {
  return String(entry?.source || '') === 'receipt_import'
}

/** 是否为增值税发票导入行（进项/销项 Excel 或带发票号的非 receipt_import 凭证）。 */
export function isVatInvoiceEntry(entry?: ClosingWizardEntryLike | null): boolean {
  if (!entry || isReceiptImportEntry(entry)) return false
  return entry.source === 'invoice_import' || Boolean(String(entry.invoiceNumber || '').trim())
}

/** 第一步「导入发票」卡片明细表纳入的凭证集合（增值税发票 + 其他入账凭证）。 */
export function isStep1DocumentEntry(entry?: ClosingWizardEntryLike | null): boolean {
  return isVatInvoiceEntry(entry) || isReceiptImportEntry(entry)
}

/** 其他入账凭证的短类型标签（与第二步卡片、详情抽屉同口径）。 */
export function receiptKindTagLabel(entry?: ClosingWizardEntryLike | null): string {
  const kind = String(entry?.documentKind || '')
  if (kind === 'fiscal_receipt') return '财政票据'
  if (kind === 'tax_payment_cert') return '完税证明'
  if (kind === 'foreign_invoice') return '境外账单'
  return '其他凭证'
}

export interface Step1DocumentTypeBadge {
  label: string
  tagType: 'info' | 'warning' | 'error' | 'default'
}

/** 第一步明细表「凭证名称」前的内联类型标签。 */
export function step1DocumentTypeBadge(entry?: ClosingWizardEntryLike | null): Step1DocumentTypeBadge {
  if (isReceiptImportEntry(entry)) {
    return {
      label: receiptKindTagLabel(entry),
      tagType: entry?.documentKind === 'informal_receipt' ? 'default' : 'warning',
    }
  }
  if (isRedInvoiceEntry(entry)) {
    return {
      label: entry?.direction === 'income' ? '销项红字' : '进项红字',
      tagType: 'error',
    }
  }
  if (entry?.direction === 'income') return { label: '销项', tagType: 'info' }
  if (entry?.direction === 'expense') return { label: '进项', tagType: 'warning' }
  return { label: '其他', tagType: 'default' }
}

/** 冲销凭证与被冲销原凭证都不再是「活」的发票行，只在历史链路里展示。 */
export function isLiveInvoiceEntry(entry?: ClosingWizardEntryLike | null): boolean {
  return !isReversalLikeEntry(entry)
}

/**
 * 发票/凭证去重键：
 * - 其他凭证优先用 票据代码+票据号码；无票据号时按 id 独立保留，避免同日同额多张收据被误合并；
 * - 增值税发票优先发票号；重记凭证会丢失发票号，退化为 日期+对方+金额+方向，
 *   保证同一张发票重记前后仍收敛成一行。
 */
export function invoiceDedupKey(entry?: ClosingWizardEntryLike | null): string {
  if (!entry) return ''
  if (isReceiptImportEntry(entry)) {
    const receiptNo = String(entry.receiptNumber || '').trim()
    if (receiptNo) {
      const receiptCode = String(entry.receiptCode || '').trim()
      return receiptCode ? `rcpt:${receiptCode}:${receiptNo}` : `rcpt:${receiptNo}`
    }
    if (entry.id) return `rcpt-id:${entry.id}`
  }
  const number = String(entry.invoiceNumber || '').trim()
  if (number) return `no:${number}`
  const title = String(entry.title || '').trim().replace(/^冲销：/, '')
  return [
    'fp',
    String(entry.occurDate || '').slice(0, 10),
    String(entry.direction || ''),
    title,
    String(Number(entry.amount) || 0),
  ].join('|')
}

/** 同一去重键下挑出最可信的活凭证：有发票号 > 已过账 > 非归档 > 日期更晚。 */
export function isPreferredInvoiceEntry(
  candidate?: ClosingWizardEntryLike | null,
  current?: ClosingWizardEntryLike | null,
): boolean {
  if (!current) return true
  if (!candidate) return false
  // 活凭证永远优先于冲销链里的任何记录：重记后原凭证已作废，
  // 哪怕它仍带着发票号，也不能盖过重记出来的新凭证。
  const candidateLive = isLiveInvoiceEntry(candidate)
  const currentLive = isLiveInvoiceEntry(current)
  if (candidateLive !== currentLive) return candidateLive
  const score = (entry: ClosingWizardEntryLike) => {
    let value = 0
    if (String(entry.invoiceNumber || '').trim()) value += 8
    const status = String(entry.voucherStatus || entry.status || '')
    if (status === 'posted') value += 4
    if (!(entry as any).is_archive_only && !(entry as any).isArchiveOnly) value += 2
    return value
  }
  const candidateScore = score(candidate)
  const currentScore = score(current)
  if (candidateScore !== currentScore) return candidateScore > currentScore
  return String(candidate.occurDate || '') >= String(current.occurDate || '')
}

export interface InvoiceRowStatus {
  kind: 'archived' | 'reconciled' | 'reimbursed' | 'advance' | 'pending' | 'unmatched'
  label: string
  tagType: 'default' | 'success' | 'info' | 'warning'
}

/**
 * 发票行状态。口径互斥，按「归档 → 已对公 → 垫付报销 → 垫付待报 → 待确认 → 待核对」判定，
 * 避免同一行同时挂“老板垫付”和“已和公户对上”两个互相矛盾的状态。
 */
export function invoiceRowStatus(row?: Record<string, any> | null): InvoiceRowStatus {
  if (!row) return { kind: 'unmatched', label: '还没和公户对上', tagType: 'warning' }
  if (row.is_archive_only || row.isArchiveOnly) {
    return { kind: 'archived', label: '仅归档不入账', tagType: 'default' }
  }
  const payer = String(row.payer || '')
  const paymentStatus = String(row.paymentStatus || '')
  const isAdvance = (
    paymentStatus !== 'unpaid'
    && (
      payer === 'boss_personal'
      || payer.startsWith('employee_personal')
      || payer.startsWith('shareholder_personal')
      || ['prepaid_deduct', 'platform_balance', 'advance_offset', 'platform_fee_deduct', 'platform_fee_receivable'].includes(payer)
    )
  )
  if (row.status === 'matched') {
    return isAdvance
      ? { kind: 'reimbursed', label: `${formatDispositionTag(row)} · 已报销`, tagType: 'success' }
      : { kind: 'reconciled', label: '已和公户对上', tagType: 'success' }
  }
  if (isAdvance) {
    return { kind: 'advance', label: formatDispositionTag(row), tagType: 'info' }
  }
  if (row.status === 'pending_confirmation') {
    return { kind: 'pending', label: '待确认', tagType: 'info' }
  }
  return { kind: 'unmatched', label: '还没和公户对上', tagType: 'warning' }
}

/** 需要用户动手的发票行：未对上公户、或已关联待确认。 */
export function invoiceNeedsAttention(row?: Record<string, any> | null): boolean {
  const status = invoiceRowStatus(row)
  return status.kind === 'unmatched' || status.kind === 'pending'
}

/**
 * 格式化已确认去向单据的人性化状态标签
 */
export function formatDispositionTag(entry?: ClosingWizardEntryLike | null): string {
  if (!entry) return '已确认'
  const payer = String((entry as any).payer || '')
  const paymentStatus = String((entry as any).paymentStatus || '')
  const direction = (entry as any).direction
  if (paymentStatus === 'unpaid') {
    return direction === 'income' ? '客户未付款' : '还没付款'
  }
  if (payer === 'boss_personal') {
    return direction === 'income' ? '老板私户代收' : '老板个人垫付'
  }
  if (payer.startsWith('employee_personal')) {
    const name = payer.includes(':') ? payer.split(':')[1]?.trim() : ''
    return name ? `员工垫付 · ${name}` : '员工垫付'
  }
  if (payer === 'prepaid_deduct') return '预存扣款'
  if (payer === 'platform_balance') return '平台未提现'
  if (payer === 'advance_offset') return '冲前期预收'
  if (payer === 'platform_fee_deduct') return '平台收款坐扣'
  if (payer === 'platform_fee_receivable') return '平台坐扣冲应收'
  return '已确认'
}

/**
 * 老板视角的人话入账结果说明（消灭“点完不知道记到哪了”的糊涂账）
 */
export function formatDispositionExplanation(entry?: ClosingWizardEntryLike | null): string {
  if (!entry) return ''
  const payer = String((entry as any).payer || '')
  const paymentStatus = String((entry as any).paymentStatus || '')
  const direction = (entry as any).direction
  if (paymentStatus === 'unpaid') {
    return direction === 'income'
      ? '计入「客户欠款（应收账款）」，后续收到客户汇款时自动核销'
      : '计入「待付供应商款（应付账款）」，后续公户付款时自动核销'
  }
  if (payer === 'boss_personal') {
    return direction === 'income'
      ? '计入「老板暂存公款」，需转回公户或抵扣公司欠老板的垫付款'
      : '计入「公司欠老板垫付款」，后续公户有钱可随时免税转回老板个人卡'
  }
  if (payer.startsWith('employee_personal')) {
    const name = payer.includes(':') ? payer.split(':')[1]?.trim() : '员工'
    return `计入「公司欠${name}报销款」，后续公户打款报销时直接冲销`
  }
  if (payer === 'prepaid_deduct') return '直接冲减前期已充值的「预付账款」余额，无需再付款'
  if (payer === 'platform_balance') return '计入「微信/支付宝等平台待提现余额」，提现到公户时核销'
  if (payer === 'advance_offset') return '直接冲减前期已收到的「客户预收款」，无需客户再打款'
  if (payer === 'platform_fee_deduct') return '服务费已在平台结算打款前直接扣除，同步补足对应主营业务收入与应交增值税，避免少报销售额'
  if (payer === 'platform_fee_receivable') return '服务费已从客户回款中直接扣除，用于冲减已开全额销项票挂账的「应收账款」差额，不再重复记收入'
  return ''
}

const ACQUIRING_PLATFORM_RE = /支付科技|支付有限|银联商务|拉卡拉|合利宝|收钱吧|汇来米|富友支付|通联支付|连连银通|快钱支付|易宝支付/

function _normalizePartyName(value: unknown): string {
  return String(value || '')
    .trim()
    .replace(/[\s()（）\-_·•,，.。]/g, '')
    .toLowerCase()
}

function _extractStatementParty(description: unknown): string {
  const text = String(description || '').trim()
  const match = text.match(/[(（]对方\s*[:：]\s*(.+?)[)）]\s*$/)
  return match ? match[1].trim() : ''
}

function _extractEntrySellerName(entry?: Record<string, any> | null): string {
  if (!entry) return ''
  const rawTitle = String(entry.title || '').trim()
  return String(
    entry.sellerName
      || entry.seller_name
      || entry.counterparty
      || (rawTitle.startsWith('发票-') ? rawTitle.slice(3) : ''),
  ).trim()
}

export interface StatementPlatformFeeHint {
  state: 'pending' | 'deducted' | 'receivable'
  matchedEntryId: string
  matchedEntryTitle: string
  matchedCount: number
  totalFeeAmount: number
  reason: string
}

/**
 * 识别第三方收单/支付平台服务费进项发票：
 * 1. 当月公户收款流水存在同主体结算款 → 强提示「平台坐扣」
 * 2. 销方为常见支付/收单机构 → 提示可选「平台坐扣」
 */
export function detectPlatformFeeDeductHint(
  entry?: Record<string, any> | null,
  statements: Array<Record<string, any>> = [],
): { matchedStatementTitle?: string; reason: string } | null {
  if (!entry || entry.direction !== 'expense') return null
  const rawSeller = _extractEntrySellerName(entry)
  const sellerNorm = _normalizePartyName(rawSeller)
  if (sellerNorm.length >= 4) {
    for (const stmt of statements || []) {
      if (Number(stmt?.amount || 0) <= 0) continue
      const desc = String(stmt?.description || '').trim()
      if (!desc) continue
      const stmtPartyNorm = _normalizePartyName(_extractStatementParty(desc))
      const descNorm = _normalizePartyName(desc)
      if (
        (stmtPartyNorm && stmtPartyNorm === sellerNorm)
        || descNorm.includes(sellerNorm)
      ) {
        return {
          matchedStatementTitle: desc,
          reason: '检测到公户有同主体收款结算，这笔服务费可能已在打款前直接坐扣，建议选「平台坐扣」',
        }
      }
    }
  }
  if (rawSeller && ACQUIRING_PLATFORM_RE.test(rawSeller)) {
    return {
      reason: '销方为收单/支付平台，若公户仅收到扣费后净额，可选「平台坐扣」',
    }
  }
  return null
}

/**
 * 银行收款流水侧的对称提示：当月存在同主体服务费进项发票时，
 * 在流水卡片上提醒用户如何配合下方发票处置（含未开票/已开票两种情况与顺序说明）。
 */
export function detectStatementPlatformFeeHint(
  statement?: Record<string, any> | null,
  entries: Array<Record<string, any>> = [],
): StatementPlatformFeeHint | null {
  if (!statement || Number(statement.amount || 0) <= 0) return null
  const desc = String(statement.description || '').trim()
  if (!desc) return null
  const stmtPartyNorm = _normalizePartyName(_extractStatementParty(desc))
  const descNorm = _normalizePartyName(desc)

  const seenIds = new Set<string>()
  const receivableMatches: Array<Record<string, any>> = []
  const deductedMatches: Array<Record<string, any>> = []
  const pendingMatches: Array<Record<string, any>> = []

  for (const entry of entries || []) {
    if (!entry || entry.direction !== 'expense' || isReversalLikeEntry(entry)) continue
    const entryId = String(entry.id || '')
    if (entryId) {
      if (seenIds.has(entryId)) continue
      seenIds.add(entryId)
    }
    const sellerNorm = _normalizePartyName(_extractEntrySellerName(entry))
    if (sellerNorm.length < 4) continue
    const isSameParty = (stmtPartyNorm && stmtPartyNorm === sellerNorm) || descNorm.includes(sellerNorm)
    if (!isSameParty) continue

    const payer = String(entry.payer || '')
    if (payer === 'platform_fee_receivable') {
      receivableMatches.push(entry)
    } else if (payer === 'platform_fee_deduct') {
      deductedMatches.push(entry)
    } else if (
      !isNonBankSettledEntry(entry)
      && entry.billingStatus !== 'reconciled'
      && !entry.matchedStatementId
    ) {
      pendingMatches.push(entry)
    }
  }

  const summarize = (list: Array<Record<string, any>>) => {
    const totalFeeAmount = Math.round(
      list.reduce((sum, item) => sum + Math.abs(Number(item?.amount || 0)), 0) * 100,
    ) / 100
    const first = list[0]
    return {
      matchedEntryId: String(first?.id || ''),
      matchedEntryTitle: String(first?.title || _extractEntrySellerName(first) || '服务费发票'),
      matchedCount: list.length,
      totalFeeAmount,
      feeStr: totalFeeAmount.toFixed(2),
    }
  }

  if (pendingMatches.length > 0) {
    const info = summarize(pendingMatches)
    const lead = info.matchedCount === 1
      ? `下方有同主体服务费进项（¥${info.feeStr}）`
      : `下方有 ${info.matchedCount} 笔同主体服务费进项（合计 ¥${info.feeStr}）`
    return {
      state: 'pending',
      matchedEntryId: info.matchedEntryId,
      matchedEntryTitle: info.matchedEntryTitle,
      matchedCount: info.matchedCount,
      totalFeeAmount: info.totalFeeAmount,
      reason: `${lead}，疑似扣费后净额结算：未开全额销项票可直接按「主营业务收入」入账，再对下方发票选「平台坐扣 → 还原毛收入」（先后顺序不影响）；若已开全额销项票，请先「关联多票 / 改分类」核销应收，避免重复记收入。`,
    }
  }

  if (receivableMatches.length > 0) {
    const info = summarize(receivableMatches)
    return {
      state: 'receivable',
      matchedEntryId: info.matchedEntryId,
      matchedEntryTitle: info.matchedEntryTitle,
      matchedCount: info.matchedCount,
      totalFeeAmount: info.totalFeeAmount,
      reason: `同主体服务费（¥${info.feeStr}）已按「平台坐扣·冲减应收差额」处理，请通过「关联多票 / 改分类」核销对应应收账款，勿再按主营业务收入重复入账。`,
    }
  }

  if (deductedMatches.length > 0) {
    const info = summarize(deductedMatches)
    return {
      state: 'deducted',
      matchedEntryId: info.matchedEntryId,
      matchedEntryTitle: info.matchedEntryTitle,
      matchedCount: info.matchedCount,
      totalFeeAmount: info.totalFeeAmount,
      reason: `同主体服务费（¥${info.feeStr}）已按「平台坐扣·还原毛收入」补足毛收入，本笔若未开全额销项票可直接按「主营业务收入」入账。`,
    }
  }

  return null
}

/** 凭证行摘要（toast 用）：「借 5602999 管理费用-其他 ¥481.33 ／ 贷 2241 其他应付款 ¥481.33」 */
export function voucherLinesSummary(
  voucherLines: { debit?: any[]; credit?: any[] } | null | undefined,
): string {
  if (!voucherLines) return ''
  const fmt = (lines: any[]) =>
    (lines || [])
      .map((l: any) => `${l.accountCode} ${l.accountName || ''} ¥${l.amount}`)
      .join(' + ')
  const debit = fmt(voucherLines.debit || [])
  const credit = fmt(voucherLines.credit || [])
  if (!debit && !credit) return ''
  return `借 ${debit || '-'} ／ 贷 ${credit || '-'}`
}

/**
 * 去向确认第二步不出现的分类：工资/社保/平台结算是系统路径，不是费用科目选择项。
 * 研发支出不在此列——账号内有生效项目时可在卡片内就地补项目+类别，
 * 由 dispositionCategoryGroups 的 rdCategoryEnabled 开关控制。
 */
export const DISPOSITION_EXCLUDED_CATEGORIES = new Set([
  '工资发放',
  '社保公积金',
  '个税代缴',
  '微信支付结算',
  '支付宝结算',
  '其他平台结算',
  '平台提现结算',
])

/**
 * 去向确认第二步的科目分组：按流水方向过滤、剔除系统路径分类、
 * 保留 CATEGORY_OPTIONS 的语义组头（"── 费用支出 ──"等）。
 * 财务小白只看到"这笔算什么支出/收入"的语义选项，不见底层方向轴。

 * ``rdCategoryEnabled`` 为 false（账号内没有覆盖本月的有效研发项目）时，
 * 研发分类仍然隐藏——避免用户选中后卡在「请先建项目」。
 */
export function dispositionCategoryGroups(
  options: { label: string; value: string; disabled?: boolean }[],
  direction: 'income' | 'expense',
  rdCategoryEnabled = false,
): { label: string; options: { label: string; value: string }[] }[] {
  const groups: { label: string; options: { label: string; value: string }[] }[] = []
  let current: { label: string; options: { label: string; value: string }[] } | null = null
  for (const opt of options) {
    if (opt.disabled || !opt.value || String(opt.value).startsWith('__')) {
      current = opt.label && opt.label.includes('──') ? { label: opt.label.replace(/──/g, '').trim(), options: [] } : null
      if (current) groups.push(current)
      continue
    }
    if (!String(opt.value).startsWith(`${direction}|`)) continue
    const category = String(opt.value).split('|')[1]
    if (DISPOSITION_EXCLUDED_CATEGORIES.has(category)) continue
    if (category === RD_EXPENSE_CATEGORY && !rdCategoryEnabled) continue
    if (!current) current = { label: '其他', options: [] }
    current.options.push({ label: opt.label, value: String(opt.value) })
  }
  return groups.filter((group) => group.options.length > 0)
}

/** 第二步分类选项值 → 分类名（"expense|业务招待费|5602002|..."） */
export function dispositionCategoryOf(value?: string | null): string {
  const parts = String(value || '').split('|')
  return parts.length > 1 ? parts[1] : ''
}

/**
 * 轻视觉科目副标签：分类名与会计科目名完全相同时去重（如「资本公积」→「3002」），
 * 不同时保留「科目名 + 科目代码」（如「股东投入」→「实收资本 3001」），
 * 兼顾老板可读性与伴随式财务专业感。
 */
export function formatAccountPreviewLabel(
  category?: string | null,
  account?: { name?: string | null; code?: string | null } | null,
): string {
  if (!account) return ''
  const cat = String(category || '').trim()
  const name = String(account.name || '').trim()
  const code = String(account.code || '').trim()
  if (name && name === cat) return code
  return [name, code].filter(Boolean).join(' ')
}

/** 多义项分类的白话经营含义（面向非财务老板，按业务后果区分） */
export const AMBIGUITY_CATEGORY_HINTS: Record<string, string> = {
  股东投入: '计入公司实缴注册资本（工商登记出资，不能随意原路退回）',
  资本公积: '超过注册资本的溢价投入（归属公司权益，不改注册资本）',
  股东垫付: '算股东暂借给公司，日后公司有钱时可免税原路还回个人',
  主营业务收入: '公司日常主营业务收款（计入营业收入与应税所得）',
  其他业务收入: '非主营但与经营相关的附带收入（如转租、材料转让等）',
  营业外收入: '偶发进账（如实名验证打款、政府补助、违约金等）',
  往来款: '暂付/暂收押金、保证金或验证退款，不计入利润或费用',
  其他支出: '无法归入专项的零星日常费用（直接计入当期管理费用）',
  税费缴纳: '正常缴纳税款（冲减应交增值税余额；不含罚款滞纳金）。社保/公积金、代扣个税请选下面各自的选项，按应付职工薪酬核销',
  社保公积金: '社保/公积金缴纳（企+个一并冲减已计提的应付职工薪酬；建账前的遗留会冲销期初应付）',
  个税代缴: '代扣代缴员工个税（冲减应交个人所得税 2221012，不计入公司所得税费用）',
  罚款支出: '税务或行政罚款（计入营业外支出 5711011，企业所得税不得税前扣除）',
  税收滞纳金: '逾期缴税滞纳金（计入营业外支出 5711010，企业所得税不得税前扣除）',
  所得税费用: '缴纳企业所得税（计入所得税费用 5801）',
}

export function categoryPlainHint(category?: string | null): string {
  return AMBIGUITY_CATEGORY_HINTS[String(category || '').trim()] || ''
}

const BANK_CHANNEL_WORDS = new Set([
  '汇兑',
  '入账',
  '转账',
  '网银转账',
  '跨行汇款',
  '网上银行',
  '代付',
  '代收',
  '银联',
  '收款',
  '付款',
])

export interface ParsedBankStatementDisplay {
  counterparty: string
  summary: string
  channel: string
  raw: string
}

/**
 * 清洗银行流水原始描述（如「汇兑 | 附言: 投资款 (对方: 何静谷)」）用于卡片展示：
 * 把对手方和附言前置，通道词（汇兑/入账）退为次要元信息；原始描述保留在 raw 供悬停查看。
 */
export function parseBankStatementDisplay(description?: string | null): ParsedBankStatementDisplay {
  const raw = String(description || '').trim()
  if (!raw) return { counterparty: '', summary: '', channel: '', raw: '' }

  let body = raw
  let counterparty = ''
  const partyMatch = body.match(/(?:\(|（)对方\s*[:：]\s*(.+?)(?:\)|）)\s*$/)
  if (partyMatch) {
    counterparty = partyMatch[1].trim()
    body = body.slice(0, partyMatch.index).trim()
  }

  const rawParts = body
    .split('|')
    .map((part) => part.trim())
    .filter(Boolean)

  let channel = ''
  if (rawParts.length > 1 && BANK_CHANNEL_WORDS.has(rawParts[0])) {
    channel = rawParts.shift()!
  }

  let summary = rawParts
    .map((part) => part.replace(/^附言\s*[:：]\s*/, '').trim())
    .filter(Boolean)
    .join(' · ')

  // 避免「何静谷 · 何静谷实缴出资款」重复出现对手方姓名
  if (counterparty && summary.startsWith(counterparty) && summary.length > counterparty.length) {
    const trimmed = summary.slice(counterparty.length).replace(/^[\s·\-—:：]+/, '').trim()
    if (trimmed) summary = trimmed
  }

  // 若只剩通道词且有对手方，把通道词移入 channel（如「汇兑 (对方: 何静谷)」）
  if (!channel && counterparty && BANK_CHANNEL_WORDS.has(summary)) {
    channel = summary
    summary = ''
  }

  return { counterparty, summary, channel, raw }
}

export interface MultiMatchPoolInfo {
  poolKind: 'advancement' | 'pending_invoice' | 'other'
  poolKey: string
  poolLabel: string
}

export interface MultiMatchEvaluation {
  selectedCount: number
  selectedTotal: number
  statementAbs: number
  diff: number
  isHomogeneous: boolean
  poolError: string
  amountMatches: boolean
  canConfirm: boolean
  tolerance: number
}

/**
 * 归类合并报销/多票核销候选项所属资金池，与后端 `confirm_suggestion_flow` /
 * `_try_multi_invoice_match` 保持同一口径：个人垫付不可与非垫付混选，不同垫付人不可混选。
 */
export function classifyMultiMatchCandidate(entry?: ClosingWizardEntryLike | null): MultiMatchPoolInfo | null {
  if (!entry) return null
  const payer = String(entry.payer || '').trim()
  const isPersonal = payer === 'boss_personal'
    || payer === 'employee_personal'
    || payer.startsWith('employee_personal:')
  if (isPersonal) {
    const bankEffect = entry.voucherLines ? voucherAccountEffect(entry, '1002') : 0
    if (Math.abs(bankEffect) >= 0.01) {
      return { poolKind: 'other', poolKey: 'company_bank', poolLabel: '公户账目' }
    }
    let poolLabel = '员工垫付'
    if (payer === 'boss_personal') {
      poolLabel = '老板垫付'
    } else if (payer.startsWith('employee_personal:')) {
      const empName = payer.slice('employee_personal:'.length).trim()
      poolLabel = empName ? `员工(${empName})垫付` : '员工垫付'
    }
    return {
      poolKind: 'advancement',
      poolKey: `adv:${payer}`,
      poolLabel,
    }
  }
  const voucher = entry.voucherLines as {
    debit?: Array<{ accountCode?: string }>
    credit?: Array<{ accountCode?: string }>
  } | null | undefined
  const isPendingInvoice = Boolean(voucher) && (
    (Array.isArray(voucher?.credit) && voucher.credit.some((l) => String(l.accountCode) === '2241'))
    || (Array.isArray(voucher?.debit) && voucher.debit.some((l) => String(l.accountCode) === '1122'))
  )
  if (isPendingInvoice || String(entry.source || '') === 'invoice_import') {
    return {
      poolKind: 'pending_invoice',
      poolKey: 'pending_invoice',
      poolLabel: '待付款发票',
    }
  }
  return { poolKind: 'other', poolKey: 'company_bank', poolLabel: '公户账目' }
}

/** 实时计算多票合并核销勾选的合计数、资金池一致性与差额可提交状态。 */
export function evaluateMultiMatchSelection(
  statementAmount: number | string | null | undefined,
  selectedEntries: ClosingWizardEntryLike[],
): MultiMatchEvaluation {
  const statementCents = Math.round(Math.abs(Number(statementAmount) || 0) * 100)
  const selectedCents = selectedEntries.reduce(
    (sum, item) => sum + Math.round(Math.abs(Number(item?.amount) || 0) * 100),
    0,
  )
  const diffCents = selectedCents - statementCents
  const selectedCount = selectedEntries.length
  const classified = selectedEntries
    .map((item) => classifyMultiMatchCandidate(item))
    .filter((item): item is MultiMatchPoolInfo => item !== null)
  const hasAdv = classified.some((item) => item.poolKind === 'advancement')
  const hasNonAdv = classified.some((item) => item.poolKind !== 'advancement')
  const advKeys = new Set(
    classified.filter((item) => item.poolKind === 'advancement').map((item) => item.poolKey),
  )

  let isHomogeneous = true
  let poolError = ''
  if (hasAdv && hasNonAdv) {
    isHomogeneous = false
    poolError = '个人垫付报销暂不支持与待付款发票或公户账目混合合并，请分开核销'
  } else if (advKeys.size > 1) {
    isHomogeneous = false
    poolError = '多笔垫付合并报销仅支持同一垫付人，请按垫付人分别核销'
  }

  const tolerance = hasAdv && !hasNonAdv ? 0.05 : 0.01
  const toleranceCents = Math.round(tolerance * 100)
  const amountMatches = selectedCount > 0 && Math.abs(diffCents) <= toleranceCents
  return {
    selectedCount,
    selectedTotal: selectedCents / 100,
    statementAbs: statementCents / 100,
    diff: diffCents / 100,
    isHomogeneous,
    poolError,
    amountMatches,
    canConfirm: selectedCount > 0 && isHomogeneous && amountMatches,
    tolerance,
  }
}

export interface MatchSuggestionLike {
  statementId?: string | null
  type?: string | null
  matchedEntryId?: string | null
  matchedEntryIds?: string[] | null
  invoiceReimbursement?: unknown
}

/**
 * 收集已被银行流水 `match` 建议认领的单据 ID（同时兼容 1:1 matchedEntryId 与 1:N matchedEntryIds）。
 * 供「待确认款项的单据」列表剔除重复展示，避免同一张发票在上方流水与兜底列表同时出现、诱导误操作。
 * 注意：带有 `invoiceReimbursement`（疑似个人垫付报销、尚未确认垫付人与科目）的建议不屏蔽下方发票，
 * 让老板先在下方按全站统一流程确认垫付人与用途分类，再回到上方确认报销配对。
 */
export function collectSuggestedMatchedEntryIds(
  suggestions: MatchSuggestionLike[],
  activeStatementIds?: Set<string>,
): Set<string> {
  const claimed = new Set<string>()
  for (const sug of suggestions) {
    if (!sug || sug.type !== 'match') continue
    if (sug.invoiceReimbursement) continue
    if (activeStatementIds && sug.statementId != null && !activeStatementIds.has(String(sug.statementId))) {
      continue
    }
    const ids = Array.isArray(sug.matchedEntryIds) && sug.matchedEntryIds.length > 0
      ? sug.matchedEntryIds
      : [sug.matchedEntryId]
    for (const rawId of ids) {
      const id = String(rawId || '').trim()
      if (id) claimed.add(id)
    }
  }
  return claimed
}

/** 清洗发票品名：去掉「*信息技术服务*」这类税目星号前缀，超长时截断保留核心商品/服务名。 */
function cleanInvoiceItemName(raw?: string | null): string {
  const text = String(raw || '').trim()
  if (!text) return ''
  const stripped = text.replace(/(?:^|(?<=[,，;；、\s]))\*[^*]+\*\s*/g, '').trim()
  const core = (stripped || text.replace(/\*/g, '').trim())
  if (core.length <= 20) return core
  return `${core.slice(0, 20)}…`
}

function platformBillSourceLabel(entry: any): string {
  return platformBillLabelBySource(entry?.source)
}

/** 平台账单凭证的 chips 标签：标题都带同一个客户/商品名，并排展示会看着像重复。 */
export function formatMatchedEntryChipLabel(entry: any): string {
  const fallback = String(entry?.title || entry?.id || '')
  const source = String(entry?.source || '').trim()
  const isPlatformBill = source.endsWith('_bill') || Boolean(platformBillLabelBySource(source))
  if (!isPlatformBill) return fallback
  const amount = Number(entry?.amount) || 0
  const amountText = formatMoney(Math.abs(amount))
  const direction = String(entry?.direction || '')
  if (direction === 'income') return `${amount < 0 ? '退款' : '原收入'} ${amountText}`
  if (direction === 'expense') return `${amount < 0 ? '手续费退还' : '手续费'} ${amountText}`
  return fallback
}

/**
 * 为第二步「匹配单据（match）」卡片生成「来源 + 确认后果」白话说明，
 * 让用户在点「确认配对」前看懂原单日期、性质/品名以及点击后是否会新增报销凭证。
 */
export function formatMatchExplanation(sug: any, liveEntry?: any): string {
  if (!sug || sug.type !== 'match') return ''

  const ids = Array.isArray(sug.matchedEntryIds) && sug.matchedEntryIds.length > 0
    ? sug.matchedEntryIds
    : [sug.matchedEntryId].filter(Boolean)

  if (ids.length > 1) {
    const entries = Array.isArray(sug.matchedEntries) ? sug.matchedEntries : []
    const total = entries.length > 0
      ? entries.reduce((sum: number, item: any) => sum + Math.abs(Number(item?.amount) || 0), 0)
      : Math.abs(Number(sug.statement?.amount) || 0)
    const platformLabels = entries.map(platformBillSourceLabel)
    const allPlatformBill = entries.length > 0 && platformLabels.every(Boolean)
    const allAdv = entries.length > 0 && entries.every((item: any) => {
      const p = String(item?.payer || '').trim()
      return Boolean(item?.isAdvancement) || p === 'boss_personal' || p === 'employee_personal' || p.startsWith('employee_personal:')
    })
    const totalText = formatMoney(total)
    if (allPlatformBill) {
      // 平台账单组按清算净额到账：收入记正、手续费记负（退款手续费为负费用，取反后回加）。
      const net = entries.reduce((sum: number, item: any) => {
        const amount = Number(item?.amount) || 0
        return sum + (String(item?.direction || '') === 'expense' ? -amount : amount)
      }, 0)
      return `合并核销 ${ids.length} 笔${platformLabels[0]}账单原收入/手续费（净额 ${formatMoney(Math.abs(net))}）· 确认后生成结算凭证，将到账额转入银行存款，不重复记收入`
    }
    return allAdv
      ? `合并匹配 ${ids.length} 笔垫付单据（合计 ${totalText}）· 确认后生成汇总报销还款凭证，不重复记费用`
      : `合并匹配 ${ids.length} 笔单据（合计 ${totalText}）· 确认后统一核销对应垫付/待付单据`
  }

  const snapshot = sug.matchedEntry || {}
  const entry = liveEntry ? { ...snapshot, ...liveEntry } : snapshot
  if (!entry || (!entry.id && entry.amount == null && !entry.occurDate && !entry.payer && !entry.source)) {
    return ''
  }

  const dateText = String(entry.occurDate || '').slice(0, 10)
  const datePrefix = dateText ? `${dateText} ` : ''
  const amountText = formatMoney(Math.abs(Number(entry.amount ?? sug.statement?.amount) || 0))
  const cleanItem = cleanInvoiceItemName(entry.item_name ?? entry.itemName)
  const platformBillLabel = platformBillSourceLabel(entry)
  if (platformBillLabel) {
    return `${datePrefix}${platformBillLabel}账单原账目（${amountText}）· 确认后生成结算凭证，将到账额转入银行存款，不重复记收入`
  }

  const payer = String(entry.payer || '').trim()
  const isPersonal = Boolean(entry.isAdvancement)
    || payer === 'boss_personal'
    || payer === 'employee_personal'
    || payer.startsWith('employee_personal:')

  if (isPersonal) {
    let label = '个人垫付单据'
    if (payer === 'boss_personal') {
      label = '老板垫付单据'
    } else if (payer.startsWith('employee_personal:')) {
      const empName = payer.slice('employee_personal:'.length).trim()
      label = empName ? `员工（${empName}）垫付单据` : '员工垫付单据'
    }
    const detailText = cleanItem ? `（品名：${cleanItem}）` : `（${amountText}）`
    return `${datePrefix}${label}${detailText}· 确认后生成报销还款凭证（冲减其他应付款），不重复记费用`
  }

  if (entry.isPendingInvoice || String(entry.source || '') === 'invoice_import') {
    const isIncome = String(entry.direction || '') === 'income'
    const label = cleanItem ? '发票' : (isIncome ? '待收款发票' : '待付款发票')
    const detailText = cleanItem ? `（品名：${cleanItem}）` : `（${amountText}）`
    const consequence = isIncome
      ? '确认后按公户收款核销该发票，不重复记收入'
      : '确认后按公户付款核销该发票，不重复记费用'
    return `${datePrefix}${label}${detailText}· ${consequence}`
  }

  return `${datePrefix}已有记账（${amountText}）· 确认后仅关联核销流水，不新增凭证`
}

const MATCH_CATEGORY_SCOPE_HINTS: Record<string, string> = {
  信息技术服务费: '适用于云服务、软件订阅、技术开发与测试等支出；如属在研研发项目，可点「修改单据」改挂研发支出',
  办公费: '适用于日常办公用品、平台认证年费、打印耗材等支出',
  咨询费: '适用于财税代理、法律、管理及专项咨询服务',
  '广告费/推广费': '适用于投放推广、宣传物料与品牌营销支出',
  差旅费: '适用于因公出差的交通、住宿与差旅补贴',
  业务招待费: '适用于商务宴请、客户礼品等招待支出',
  房租物业费: '适用于办公场地租金、物业费与基础水电支出',
  物流快递费: '适用于快递邮寄与货物运输费用',
  银行及金融手续费: '适用于银行转账手续费、支付通道服务费等',
  '研发支出-费用化支出': '用于已立项研发项目的研发阶段费用归集',
  其他支出: '当前为兜底科目，建议点「修改单据」按真实业务用途确认具体科目',
  主营业务收入: '日常主营业务开票收入，计入营业收入',
}

/**
 * 为第二步「匹配单据（match）」卡片的 [i] 提示生成简明「科目归类依据」，
 * 说清该单据为什么落在当前科目（人工确认 / 规则或 AI 依据 / 发票品名）以及该科目的适用范围。
 */
export function formatMatchCategoryBasis(sug: any, liveEntry?: any): string {
  if (!sug || sug.type !== 'match') return ''
  const ids = Array.isArray(sug.matchedEntryIds) && sug.matchedEntryIds.length > 0
    ? sug.matchedEntryIds
    : [sug.matchedEntryId].filter(Boolean)
  if (ids.length > 1) return ''

  const snapshot = sug.matchedEntry || {}
  const entry = liveEntry ? { ...snapshot, ...liveEntry } : snapshot
  if (!entry || typeof entry !== 'object') return ''

  const cat = String(entry.category || '').trim()
  const rawItem = String(entry.item_name ?? entry.itemName ?? '').trim()
  const cleanItem = cleanInvoiceItemName(rawItem)
  const source = String(entry.categorySource || '').trim()
  const reason = String(entry.categoryReason || '').trim()
  if (!cat && !rawItem && !reason) return ''

  const snapshotCat = String(snapshot.category || '').trim()
  const categoryChangedLive = Boolean(liveEntry?.category && snapshotCat && String(liveEntry.category).trim() !== snapshotCat)
  const isFallbackReason = reason.includes('默认值') || reason.includes('主营业务收入兜底')

  let basis = ''
  if (source === 'manual' || categoryChangedLive) {
    basis = `已人工确认归入「${cat || '当前科目'}」${rawItem ? `（发票品名：${rawItem}）` : ''}`
  } else if (reason && !isFallbackReason) {
    const hasItemInReason = Boolean(rawItem && (reason.includes(rawItem) || (cleanItem && reason.includes(cleanItem))))
    basis = rawItem && !hasItemInReason ? `${reason}（发票品名：${rawItem}）` : reason
  } else if (rawItem) {
    basis = cat ? `按发票品名「${rawItem}」归入「${cat}」` : `发票品名「${rawItem}」`
  } else {
    basis = `当前归入「${cat}」`
  }

  const scopeHint = cat ? MATCH_CATEGORY_SCOPE_HINTS[cat] : ''
  return scopeHint ? `${basis.replace(/[；;。]+$/, '')}；${scopeHint}` : basis
}

/**
 * 提取单笔匹配单据当前的分类与会计科目文本（如「5602015 管理费用-信息技术服务费」），
 * 让用户在点「确认配对」前先一眼看到原单据将落进哪个科目。
 */
export function formatMatchAccountLabel(sug: any, liveEntry?: any): string {
  if (!sug || sug.type !== 'match') return ''
  const ids = Array.isArray(sug.matchedEntryIds) && sug.matchedEntryIds.length > 0
    ? sug.matchedEntryIds
    : [sug.matchedEntryId].filter(Boolean)
  if (ids.length > 1) return ''

  const snapshot = sug.matchedEntry || {}
  const entry = liveEntry ? { ...snapshot, ...liveEntry } : snapshot
  if (!entry || typeof entry !== 'object') return ''

  const voucher = entry.voucherLines as { debit?: any[]; credit?: any[] } | undefined
  let code = String(entry.accountCode || '').trim()
  let name = String(entry.accountName || '').trim()

  if (voucher && (Array.isArray(voucher.debit) || Array.isArray(voucher.credit))) {
    const primarySide = String(entry.direction || '') === 'income' ? (voucher.credit || []) : (voucher.debit || [])
    const mainLine = primarySide.find((line) => !String(line?.accountCode || '').startsWith('2221')) || primarySide[0]
    if (mainLine) {
      code = String(mainLine.accountCode || code).trim()
      name = String(mainLine.accountName || name).trim()
    }
  }

  const cat = String(entry.category || '').trim()
  if (code && name) {
    return cat && !name.includes(cat) ? `${cat} · ${code} ${name}` : `${code} ${name}`
  }
  if (name) return name
  if (cat) return cat
  return ''
}

/** 发票支出类兜底科目：未识别出具体业务用途时落到其他支出，对账确认前需由用户拍板。 */
export function isFallbackInvoiceCategory(category?: string | null): boolean {
  const normalized = String(category || '').trim()
  return !normalized || normalized === '其他支出' || normalized === '管理费用-其他'
}

export interface OpeningPayrollSettlementLike {
  kind?: string
  accountCode?: string
  allocations?: Array<{ accountCode?: string }>
}

/**
 * 建账前期初薪酬/社保/个税应付结清按钮文案：
 * - 会计视图：保留「冲销期初应付（科目码）」便于核对分录科目
 * - 老板视图：隐藏科目码，按业务项显示「结清建账前工资 / 社保 / 公积金 / 个税 / 应付」
 */
export function openingPayrollActionLabel(
  payroll: OpeningPayrollSettlementLike | null | undefined,
  isBoss: boolean,
): string {
  if (!payroll) return isBoss ? '结清建账前应付' : '冲销期初应付'
  if (!isBoss) {
    const codes =
      payroll.allocations && payroll.allocations.length > 1
        ? payroll.allocations.map((a) => a.accountCode || '').filter(Boolean).join('+')
        : (payroll.accountCode || '')
    return codes ? `冲销期初应付（${codes}）` : '冲销期初应付'
  }
  const kind = String(payroll.kind || '').trim()
  const code = String(payroll.accountCode || '').trim()
  if (kind === 'social_security' || code === '221102') return '结清建账前社保'
  if (kind === 'housing_fund' || code === '221105') return '结清建账前公积金'
  if (kind === 'iit' || kind === 'individual_income_tax' || code === '2221012') return '结清建账前个税'
  if (payroll.allocations && payroll.allocations.length > 1) return '结清建账前应付'
  if (kind === 'salary' || code === '221101') return '结清建账前工资'
  return '结清建账前应付'
}

/**
 * 待确认款项单据是否被禁止参与「批量确认去向」，返回原因；null 表示可批量。
 * 疑似流水匹配、前期已付款、研发费用、系统专用或未分类单据需要单独核对，不得被全选扫走。
 */
export function batchDispositionBlockReason(
  entry: { category?: string | null; source?: string | null; categorySource?: string | null },
  opts: { hasStatementCandidate?: boolean; hasPriorPaidSuggestion?: boolean } = {},
): string | null {
  if (opts.hasStatementCandidate) return '疑似匹配当月公户流水，请单独核对'
  if (opts.hasPriorPaidSuggestion) return '疑似前期已付款，请单独核对挂接'
  const category = String(entry?.category || '').trim()
  if (!category) return '尚未分类，请单独选择用途'
  if (
    String(entry?.source || '') === 'receipt_import'
    && (String(entry?.categorySource || '') === 'fallback' || isFallbackInvoiceCategory(category))
  ) {
    return '其他入账凭证尚未确认费用/成本分类，请单独核对'
  }
  if (category === RD_EXPENSE_CATEGORY) return '研发支出需单独指定项目与类别'
  if (DISPOSITION_EXCLUDED_CATEGORIES.has(category)) return '系统专用分类需单独处理'
  return null
}

/** 按单据用途分类统计待确认单据数量，数量多者靠前，供筛选胶囊与批量确认汇总共用。 */
export function pendingEntryCategoryBuckets(
  entries: Array<{ category?: string | null }>,
): Array<{ key: string; label: string; count: number }> {
  const counts = new Map<string, number>()
  for (const entry of entries) {
    const key = String(entry?.category || '').trim() || '未分类'
    counts.set(key, (counts.get(key) || 0) + 1)
  }
  return Array.from(counts.entries())
    .map(([key, count]) => ({ key, label: key, count }))
    .sort((a, b) => b.count - a.count || a.label.localeCompare(b.label, 'zh-CN'))
}

/** 汇总批量待确认单据的笔数、合计金额（按分整数累加）与分类分布文案。 */
export function summarizeBatchDisposition(
  entries: Array<{ amount?: number | string | null; category?: string | null }>,
): { count: number; totalAmount: number; categorySummary: string } {
  let cents = 0
  for (const entry of entries) {
    cents += Math.round(Math.abs(Number(entry?.amount) || 0) * 100)
  }
  const categorySummary = pendingEntryCategoryBuckets(entries)
    .map((bucket) => `${bucket.label} ${bucket.count} 笔`)
    .join(' · ')
  return {
    count: entries.length,
    totalAmount: cents / 100,
    categorySummary,
  }
}

export interface ChartAccountOptionInput {
  code: string
  name: string
  type?: string
  parentCode?: string | null
  isLeaf?: boolean
}

const CONTAINER_CHART_CODES = new Set(['1221', '2211', '2221'])
const NON_SELECTABLE_CHART_CODES = new Set(['1002', '3103'])

/** 与后端 _display_account_name 同口径：子科目自带父级前缀时不重复拼接。 */
export function formatChartAccountFullName(
  account: ChartAccountOptionInput,
  byCode: ReadonlyMap<string, ChartAccountOptionInput>,
): string {
  const name = String(account?.name || '').trim()
  const parentCode = String(account?.parentCode || '').trim()
  const parent = parentCode ? byCode.get(parentCode) : undefined
  const parentName = String(parent?.name || '').trim()
  if (parentName && !name.startsWith(`${parentName}-`)) {
    return `${parentName}-${name}`
  }
  return name || account.code
}

/** 判断会计科目是否允许在第二步收支分类弹窗中被用户直接选中。 */
export function isSelectableChartAccountForEntry(account: ChartAccountOptionInput): boolean {
  const code = String(account?.code || '').trim()
  if (!code || account.isLeaf === false) return false
  if (CONTAINER_CHART_CODES.has(code) || NON_SELECTABLE_CHART_CODES.has(code)) return false
  return !code.startsWith('3104') && !code.startsWith('4301001')
}

/** 校验全部科目搜索时的收支方向兼容性（与后端 account_allowed_for_direction 同口径）。 */
export function isChartAccountAllowedForDirection(code: string, isPayment: boolean): boolean {
  const value = String(code || '').trim()
  if (!value) return false
  if (isPayment) {
    return !/^(50|51|53|30|31)/.test(value)
  }
  if (value === '5603005') return true
  return !/^(54|56|57|58|40|41|43|44)/.test(value)
}

/**
 * 常见分类优先 + 搜索全科目：
 * - 无搜索词：保持精简常见分类；若当前已选中非常见科目，仅在末尾附「── 当前科目 ──」保证回显。
 * - 有搜索词：在常见分类下方追加去重且方向兼容的「── 全部会计科目 ──」。
 */
export function mergeSearchableCategoryOptions(params: {
  baseOptions: any[]
  coaAccounts: ChartAccountOptionInput[]
  isPayment: boolean | null
  searchQuery: string
  selectedValue?: string
}): any[] {
  const { baseOptions, coaAccounts, isPayment, searchQuery, selectedValue } = params
  const baseCodes = new Set<string>()
  const baseValues = new Set<string>()
  for (const opt of baseOptions) {
    if (opt?.disabled) continue
    const val = String(opt?.value || '')
    if (val) baseValues.add(val)
    const code = val.split('|')[2]
    if (code) baseCodes.add(code)
  }

  const byCode = new Map<string, ChartAccountOptionInput>()
  for (const acct of coaAccounts || []) {
    if (acct?.code) byCode.set(String(acct.code), acct)
  }

  const extraOptions: any[] = []
  for (const acct of coaAccounts || []) {
    if (!isSelectableChartAccountForEntry(acct)) continue
    if (baseCodes.has(acct.code)) continue
    if (isPayment !== null && !isChartAccountAllowedForDirection(acct.code, isPayment)) continue
    const fullName = formatChartAccountFullName(acct, byCode)
    const dir = isPayment === true
      ? 'expense'
      : isPayment === false
        ? 'income'
        : (/^(50|51|53)/.test(acct.code) || acct.code === '5603005') ? 'income' : 'expense'
    extraOptions.push({
      label: fullName,
      value: `${dir}|${fullName}|${acct.code}|${fullName}`,
    })
  }

  const hasQuery = Boolean(String(searchQuery || '').trim())
  if (hasQuery) {
    if (!extraOptions.length) return baseOptions
    return [
      ...baseOptions,
      { label: '── 全部会计科目 ──', value: '__header_all_coa__', disabled: true },
      ...extraOptions,
    ]
  }

  const selected = String(selectedValue || '').trim()
  if (selected && !selected.startsWith('__') && !baseValues.has(selected)) {
    const parts = selected.split('|')
    const selectedCode = parts[2] || ''
    const matchedExtra = extraOptions.find((opt) => opt.value === selected)
      || (selectedCode ? extraOptions.find((opt) => String(opt.value).split('|')[2] === selectedCode) : undefined)
    const fallbackLabel = parts[1] || parts[3] || selectedCode || selected
    const selectedOpt = matchedExtra
      ? { ...matchedExtra, value: selected }
      : { label: fallbackLabel, value: selected }
    return [
      ...baseOptions,
      { label: '── 当前科目 ──', value: '__header_selected_coa__', disabled: true },
      selectedOpt,
    ]
  }

  return baseOptions
}

const RED_OFFSET_INVOICE_NO_PATTERNS: RegExp[] = [
  /被红冲蓝字(?:数电)?发票号码[：:\s]*(\d{8,20})/,
  /对应正数发票(?:代码[：:\s]*\d+[，,\s]*)?号码[：:\s]*(\d{8,20})/,
  /(?:原|蓝字|正数)(?:数电)?发票号码[：:\s]*(\d{8,20})/,
]

/** 从红字发票备注中提取被红冲的原蓝字发票号码（未命中返回空串）。 */
export function extractRedOffsetInvoiceNumber(remark?: string | null): string {
  const text = String(remark || '').trim()
  if (!text) return ''
  for (const pattern of RED_OFFSET_INVOICE_NO_PATTERNS) {
    const match = pattern.exec(text)
    if (match?.[1]) return match[1]
  }
  return ''
}

/** 是否为红字发票（负金额或带 isRedInvoice 标记的进项/销项发票）。 */
export function isRedInvoiceEntry(entry?: ClosingWizardEntryLike | null): boolean {
  if (!entry) return false
  const raw = entry as Record<string, any>
  const source = String(raw.source || raw.sourceType || '').trim()
  const isInvoice = source === 'invoice_import' || Boolean(raw.invoiceNumber || raw.invoice_number)
  if (!isInvoice) return false
  if (entry.direction !== 'income' && entry.direction !== 'expense') return false
  return Number(entry.amount) < 0 || Boolean(raw.isRedInvoice)
}

export interface RedInvoiceOffsetPair<T = any> {
  blue: T
  red: T
  direction: 'income' | 'expense'
  amountAbs: number
  refInvoiceNumber: string
  matchReason: 'invoice_number' | 'same_month_counterparty'
}

function normalizeRedOffsetCounterparty(entry: Record<string, any>): string {
  const raw = entry.direction === 'income'
    ? (entry.buyer_tax_id || entry.buyerTaxId || entry.buyer_name || entry.buyerName || '')
    : (entry.seller_tax_id || entry.sellerTaxId || entry.merchant || entry.seller_name || entry.sellerName || '')
  return String(raw || '')
    .trim()
    .replace(/（/g, '(')
    .replace(/）/g, ')')
    .replace(/\s+/g, '')
    .toLowerCase()
}

function entryDateStr(entry: Record<string, any>): string {
  return String(entry.occurDate || entry.date || '').slice(0, 10)
}

/**
 * 识别未关联公户资金流水的「蓝字发票 + 全额红字发票」对。
 * - 第一优先级：精确匹配备注或 redOffsetInvoiceNumber 中的原蓝字票号；
 * - 第二优先级：无备注票号时，按同月 + 同方向 + 同客商 + 等额一对一兜底。
 */
export function findFullRedInvoiceOffsetPairs<T extends ClosingWizardEntryLike>(
  entries: T[],
  options?: { upToMonth?: string; matchedIds?: Set<string> },
): { pairs: RedInvoiceOffsetPair<T>[]; offsetEntryIds: Set<string> } {
  const matchedIds = options?.matchedIds ?? new Set<string>()
  const cleanMonth = String(options?.upToMonth || '').trim().slice(0, 7)

  const redEntries: T[] = []
  const blueEntries: T[] = []

  for (const entry of entries || []) {
    const raw = entry as Record<string, any>
    const id = String(raw.id || '').trim()
    if (!id || matchedIds.has(id)) continue
    const source = String(raw.source || raw.sourceType || '').trim()
    const invoiceNo = String(raw.invoiceNumber || raw.invoice_number || '').trim()
    if (source !== 'invoice_import' && !invoiceNo) continue
    if (raw.direction !== 'income' && raw.direction !== 'expense') continue
    const entryType = String(raw.entryType || raw.entry_type || '').trim()
    if (entryType === 'reversal' || entryType === 'opening' || entryType === 'closing') continue
    if (String(raw.voucherStatus || '').trim() === 'reversed') continue
    if (raw.is_archive_only || raw.isArchiveOnly) continue
    const billingStatus = String(raw.billingStatus || raw.billing_status || '').trim()
    if (billingStatus === 'reconciled') continue
    const payer = String(raw.payer || '').trim()
    if (
      payer === 'boss_personal'
      || payer === 'platform_balance'
      || payer.startsWith('employee_personal')
      || payer.startsWith('shareholder_personal')
    ) continue
    const occurMonth = entryDateStr(raw).slice(0, 7)
    if (cleanMonth && occurMonth && occurMonth > cleanMonth) continue

    const amtCents = Math.round(Number(raw.amount) * 100)
    if (!Number.isFinite(amtCents) || amtCents === 0) continue
    if (amtCents < 0) redEntries.push(entry)
    else blueEntries.push(entry)
  }

  const pairs: RedInvoiceOffsetPair<T>[] = []
  const offsetEntryIds = new Set<string>()
  if (redEntries.length === 0 || blueEntries.length === 0) {
    return { pairs, offsetEntryIds }
  }

  const usedBlueIds = new Set<string>()
  const pairedRedIds = new Set<string>()

  // 第一优先级：按原蓝字发票号码精确匹配
  for (const red of redEntries) {
    const redRaw = red as Record<string, any>
    const redId = String(redRaw.id || '').trim()
    const refNo = String(redRaw.redOffsetInvoiceNumber || '').trim()
      || extractRedOffsetInvoiceNumber(redRaw.remark)
    if (!refNo) continue
    const redCents = Math.abs(Math.round(Number(redRaw.amount) * 100))
    const redDate = entryDateStr(redRaw)
    const hitBlue = blueEntries.find((blue) => {
      const blueRaw = blue as Record<string, any>
      const blueId = String(blueRaw.id || '').trim()
      if (usedBlueIds.has(blueId)) return false
      const blueNo = String(blueRaw.invoiceNumber || blueRaw.invoice_number || '').trim()
      if (blueNo !== refNo || blueRaw.direction !== redRaw.direction) return false
      if (Math.abs(Math.round(Number(blueRaw.amount) * 100)) !== redCents) return false
      const blueDate = entryDateStr(blueRaw)
      return !redDate || !blueDate || blueDate <= redDate
    })
    if (hitBlue) {
      const blueId = String((hitBlue as Record<string, any>).id || '').trim()
      usedBlueIds.add(blueId)
      pairedRedIds.add(redId)
      offsetEntryIds.add(blueId)
      offsetEntryIds.add(redId)
      pairs.push({
        blue: hitBlue,
        red,
        direction: redRaw.direction,
        amountAbs: Number((redCents / 100).toFixed(2)),
        refInvoiceNumber: refNo,
        matchReason: 'invoice_number',
      })
    }
  }

  // 第二优先级：无备注票号时，按同月 + 同方向 + 同客商 + 等额一对一兜底
  for (const red of redEntries) {
    const redRaw = red as Record<string, any>
    const redId = String(redRaw.id || '').trim()
    if (pairedRedIds.has(redId)) continue
    const refNo = String(redRaw.redOffsetInvoiceNumber || '').trim()
      || extractRedOffsetInvoiceNumber(redRaw.remark)
    if (refNo) continue
    const redCents = Math.abs(Math.round(Number(redRaw.amount) * 100))
    const redDate = entryDateStr(redRaw)
    const redMonth = redDate.slice(0, 7)
    const redCp = normalizeRedOffsetCounterparty(redRaw)
    if (!redMonth || !redCp) continue
    const candidates = blueEntries
      .filter((blue) => {
        const blueRaw = blue as Record<string, any>
        const blueId = String(blueRaw.id || '').trim()
        if (usedBlueIds.has(blueId)) return false
        if (blueRaw.direction !== redRaw.direction) return false
        if (Math.abs(Math.round(Number(blueRaw.amount) * 100)) !== redCents) return false
        if (normalizeRedOffsetCounterparty(blueRaw) !== redCp) return false
        const blueDate = entryDateStr(blueRaw)
        return blueDate.slice(0, 7) === redMonth && blueDate <= redDate
      })
      .sort((a, b) => entryDateStr(b as Record<string, any>).localeCompare(entryDateStr(a as Record<string, any>)))

    if (candidates.length > 0) {
      const hitBlue = candidates[0]!
      const blueRaw = hitBlue as Record<string, any>
      const blueId = String(blueRaw.id || '').trim()
      usedBlueIds.add(blueId)
      pairedRedIds.add(redId)
      offsetEntryIds.add(blueId)
      offsetEntryIds.add(redId)
      pairs.push({
        blue: hitBlue,
        red,
        direction: redRaw.direction,
        amountAbs: Number((redCents / 100).toFixed(2)),
        refInvoiceNumber: String(blueRaw.invoiceNumber || blueRaw.invoice_number || '').trim(),
        matchReason: 'same_month_counterparty',
      })
    }
  }

  return { pairs, offsetEntryIds }
}

export interface OffsetSuggestionCandidateLike {
  accountCode: string
  accountName: string
  partnerName: string
  availableBalance: string | number
  coversFullAmount: boolean
  fuzzyPartnerMatch?: boolean
}

export function formatOffsetSuggestionNotice(
  kind: 'advance' | 'prepaid',
  candidate: OffsetSuggestionCandidateLike,
  entryAmount: number | string | null | undefined,
  isBoss: boolean,
): { text: string; buttonLabel: string } {
  const balance = Number(candidate.availableBalance) || 0
  const shortfall = Math.max(0, Math.abs(Number(entryAmount) || 0) - balance)
  const balText = formatMoney(balance)
  const shortfallText = formatMoney(shortfall)
  const partnerName = String(candidate.partnerName || '').trim() || (kind === 'advance' ? '该客户' : '该供应商')
  const acctSuffix = !isBoss && candidate.accountCode
    ? `（科目 ${candidate.accountCode} ${candidate.accountName}）`
    : ''

  if (kind === 'advance') {
    const prefix = candidate.fuzzyPartnerMatch
      ? `账上名称相近的客户「${partnerName}」之前有多付/预付余额 ${balText}${acctSuffix}`
      : `客户「${partnerName}」之前有多付/预付余额 ${balText}${acctSuffix}`
    const tail = !candidate.coversFullAmount
      ? (candidate.fuzzyPartnerMatch
        ? `还不够抵扣这张发票的全部金额（还差 ${shortfallText}）。请先确认是否同一家客户，再点下方「客户未付款」记入欠款，后续收到尾款后再分笔核销。`
        : `还不够抵扣这张发票的全部金额（还差 ${shortfallText}）。建议先点下方「客户未付款」记入欠款，后续收到尾款后再分笔核销。`)
      : (candidate.fuzzyPartnerMatch
        ? '请确认是否同一家客户后再抵扣。'
        : '可直接抵扣这张发票，无需再收款。')
    return {
      text: `${prefix}，${tail}`,
      buttonLabel: candidate.fuzzyPartnerMatch ? '确认同一客户并抵扣' : '用这笔预收抵扣',
    }
  }

  const prefix = candidate.fuzzyPartnerMatch
    ? `账上名称相近的供应商「${partnerName}」还有我们之前的预付余额 ${balText}${acctSuffix}`
    : `之前已预付给「${partnerName}」的余额还有 ${balText}${acctSuffix}`
  const tail = !candidate.coversFullAmount
    ? (candidate.fuzzyPartnerMatch
      ? `还不够抵扣这张发票的全部金额（还差 ${shortfallText}）。请先确认是否同一家供应商，再点下方「还没付款」记入欠款，后续付清尾款后再分笔核销。`
      : `还不够抵扣这张发票的全部金额（还差 ${shortfallText}）。建议先点下方「还没付款」记入欠款，后续付清尾款后再分笔核销。`)
    : (candidate.fuzzyPartnerMatch
      ? '请确认是否同一家供应商后再抵扣。'
      : '可直接抵扣这张发票，无需再付款。')
  return {
    text: `${prefix}，${tail}`,
    buttonLabel: candidate.fuzzyPartnerMatch ? '确认同一供应商并抵扣' : '用这笔预付抵扣',
  }
}

const BANK_MANUAL_PARTNER_PREFIXES = ['1122', '1123', '2202', '2203', '1221', '2241', '3001']
const BANK_MANUAL_PERSON_ADVANCE_CATEGORIES = new Set([
  '股东垫付报销',
  '员工垫付报销',
  '老板垫付报销',
  '还老板垫付款',
  '还员工垫付款',
])

export function isBankManualPartnerAccount(
  accountCode: string | null | undefined,
  category?: string | null,
): boolean {
  const cleanCategory = String(category || '').trim()
  if (cleanCategory && BANK_MANUAL_PERSON_ADVANCE_CATEGORIES.has(cleanCategory)) {
    return false
  }
  const code = String(accountCode || '').trim()
  if (!code) return false
  return BANK_MANUAL_PARTNER_PREFIXES.some((prefix) => code.startsWith(prefix))
}

export function formatPartnerSignedBalance(
  signed: string | number | null | undefined,
  normalSide: 'debit' | 'credit',
): string {
  const val = Number(signed || 0)
  if (!Number.isFinite(val) || Math.abs(val) <= 0.005) {
    return '¥0.00'
  }
  const side = val > 0
    ? (normalSide === 'debit' ? '借余' : '贷余')
    : (normalSide === 'debit' ? '贷余' : '借余')
  return `${side} ${formatMoney(Math.abs(val))}`
}

export interface BankManualBalanceSummaryInput {
  accountCode?: string
  normalSide?: 'debit' | 'credit'
  currentSigned?: string | number
  draftCount?: number
  lineAmount?: string | number
  lineDelta?: string | number
  afterSigned?: string | number
}

function partnerAccountRoleLabels(accountCode: string, normalSide: 'debit' | 'credit'): {
  normal: string
  reverse: string
} {
  if (accountCode.startsWith('1122')) return { normal: '应收', reverse: '预收/多收' }
  if (accountCode.startsWith('2202')) return { normal: '应付', reverse: '预付/多付' }
  if (accountCode.startsWith('2203')) return { normal: '预收', reverse: '超冲应收' }
  if (accountCode.startsWith('1123')) return { normal: '预付', reverse: '超冲应付' }
  return normalSide === 'debit'
    ? { normal: '借余', reverse: '贷余' }
    : { normal: '贷余', reverse: '借余' }
}

export function formatBankManualBalanceSummary(
  preview: BankManualBalanceSummaryInput | null | undefined,
): { text: string; isWarning: boolean } {
  if (!preview) return { text: '', isWarning: false }
  const code = String(preview.accountCode || '')
  const normalSide = preview.normalSide || 'debit'
  const labels = partnerAccountRoleLabels(code, normalSide)
  const current = Number(preview.currentSigned || 0)
  const delta = Number(preview.lineDelta || 0)
  const lineAmt = Math.abs(Number(preview.lineAmount || 0))
  const after = Number(preview.afterSigned || 0)
  const draftSuffix = (preview.draftCount || 0) > 0 ? '（含本月草稿）' : ''
  const eps = 0.005

  const currentLabel = Math.abs(current) <= eps
    ? `当前${labels.normal} ¥0.00`
    : (current > 0
      ? `当前${labels.normal} ${formatMoney(current)}${draftSuffix}`
      : `当前${labels.reverse} ${formatMoney(Math.abs(current))}${draftSuffix}`)

  if (delta < -eps) {
    if (after < -eps) {
      return {
        text: `${currentLabel} → 入账后将形成${labels.reverse} ${formatMoney(Math.abs(after))}`,
        isWarning: true,
      }
    }
    const afterText = Math.abs(after) <= eps
      ? '余额清零 ¥0.00'
      : `剩余${labels.normal} ${formatMoney(after)}`
    return {
      text: `${currentLabel} → 冲减 ${formatMoney(lineAmt)} → ${afterText}`,
      isWarning: false,
    }
  }

  const afterLabel = Math.abs(after) <= eps
    ? '余额清零 ¥0.00'
    : (after > 0
      ? `合计${labels.normal} ${formatMoney(after)}`
      : `剩余${labels.reverse} ${formatMoney(Math.abs(after))}`)
  return {
    text: `${currentLabel} → 新增 ${formatMoney(lineAmt)} → ${afterLabel}`,
    isWarning: false,
  }
}

export interface PreviewWarningLike {
  code?: string
  message?: string
  currentBalance?: string | number
  deductAmount?: string | number
  accountCode?: string
  accountName?: string
}

const BALANCE_INSUFFICIENT_CODES = new Set([
  'ADVANCE_BALANCE_INSUFFICIENT',
  'PREPAID_BALANCE_INSUFFICIENT',
  'RECEIVABLE_BALANCE_INSUFFICIENT',
])

export function formatPreviewWarningMessage(
  warning: PreviewWarningLike | null | undefined,
  isBoss: boolean,
): string {
  if (!warning) return ''
  const code = String(warning.code || '')
  if (!BALANCE_INSUFFICIENT_CODES.has(code)) {
    return String(warning.message || '')
  }
  const hasNumericAmounts = warning.currentBalance !== undefined && warning.deductAmount !== undefined
  if (!hasNumericAmounts) {
    return String(warning.message || '')
  }
  const bal = Number(warning.currentBalance || 0)
  const deduct = Number(warning.deductAmount || 0)
  const shortfall = Math.max(0, deduct - Math.max(0, bal))
  const balText = formatMoney(Math.max(0, bal))
  const deductText = formatMoney(deduct)
  const shortfallText = formatMoney(shortfall)
  const acctTag = !isBoss && warning.accountCode
    ? `（${warning.accountName ? `${warning.accountName} ` : ''}${warning.accountCode}）`
    : ''

  if (code === 'PREPAID_BALANCE_INSUFFICIENT') {
    const head = bal > 0.005
      ? `账上目前只有 ${balText} 预付余额${acctTag}，不够抵扣这张 ${deductText} 的发票；确认后差额 ${shortfallText} 会记为欠供应商款项。`
      : `账上目前没有可用的预付余额${acctTag}，无法抵扣这张 ${deductText} 的发票；确认后全额 ${deductText} 会记为欠供应商款项。`
    return `${head}如果这笔钱之前已经直接记成费用，请改用「前期已付款」关联原记录。`
  }

  if (code === 'ADVANCE_BALANCE_INSUFFICIENT') {
    const head = bal > 0.005
      ? `账上目前只有 ${balText} 预收余额${acctTag}，不够抵扣这张 ${deductText} 的发票；确认后差额 ${shortfallText} 会记为客户欠款。`
      : `账上目前没有可用的预收余额${acctTag}，无法抵扣这张 ${deductText} 的发票；确认后全额 ${deductText} 会记为客户欠款。`
    return `${head}如果之前收的钱记在别的科目或客商名下，请在上方「冲减科目」或「冲减客商」里切换。`
  }

  const head = bal > 0.005
    ? `账上目前只有 ${balText} 待核销的客户应收余额${acctTag}，不够抵扣这笔 ${deductText} 手续费；`
    : `账上目前没有待核销的客户应收余额${acctTag}，无法抵扣这笔 ${deductText} 手续费；`
  return `${head}如果此前没开过全额销项发票，请改选「平台坐扣 · 还原毛收入」。`
}

export function previewWarningDialogTitle(warnings: Array<{ code?: string }>): string {
  if (warnings.some((w) => w.code === 'voucher_manually_adjusted')) {
    return '分录将被重新生成'
  }
  if (warnings.length > 0 && warnings.every((w) => w.code === 'PRIOR_PAYMENT_DUPLICATE_RISK')) {
    return '疑似与前期公户付款重复入账'
  }
  if (warnings.length > 0 && warnings.every((w) => BALANCE_INSUFFICIENT_CODES.has(String(w.code || '')))) {
    return '账上可抵扣余额不足'
  }
  return '请确认后继续入账'
}

const NON_CASH_INTERNAL_TYPES = new Set([
  'depreciation',
  'amortization',
  'closing',
  'vat_exempt_transfer',
  'income_tax_accrual',
])

const NON_CASH_INTERNAL_CATEGORIES = new Set([
  '折旧',
  '摊销',
  '固定资产折旧',
  '无形资产摊销',
  '长期待摊费用摊销',
  '计提折旧',
  '计提摊销',
  '折旧与摊销',
])

const NON_CASH_CONTRA_PREFIXES = ['1602', '1702', '1801']

/**
 * 判断凭证是否属于「非付现内部计提/摊销/结转」凭证（如固定资产折旧、无形资产摊销等）。
 * 这类凭证不涉及银行资金收付或个人垫付，绝不应进入月度结账「待确认款项的单据」列表追问谁付的钱。
 */
export function isNonCashInternalEntry(entry: any): boolean {
  if (!entry || typeof entry !== 'object') return false
  const entryType = String(entry.entryType || entry.entry_type || '').trim().toLowerCase()
  if (NON_CASH_INTERNAL_TYPES.has(entryType) || Boolean(entry.isClosingTransfer)) {
    return true
  }
  const category = String(entry.category || '').trim()
  if (NON_CASH_INTERNAL_CATEGORIES.has(category)) {
    return true
  }
  const title = String(entry.title || '').trim()
  if (/^(计提折旧|计提摊销|长期待摊费用摊销|无形资产摊销)/.test(title)) {
    return true
  }
  const creditLines: any[] = entry.voucherLines?.credit || entry.credit || []
  if (Array.isArray(creditLines) && creditLines.length > 0) {
    const allNonCashContra = creditLines.every((line) => {
      const code = String(line?.accountCode || '').trim()
      return NON_CASH_CONTRA_PREFIXES.some((prefix) => code.startsWith(prefix))
    })
    if (allNonCashContra) return true
  }
  return false
}

