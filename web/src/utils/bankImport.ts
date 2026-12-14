/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

/**
 * 银行流水文件解析的唯一口径：文件 → 标准流水行。
 * 月度结账向导与银行对账页共用；微信账单、后端 CSV 透传不在其列。
 */

import * as XLSX from 'xlsx'
import { buildBankStatementDescription } from '@/utils/bankStatementDescription'
import { looksLikeInvoiceColumns, looksLikeStatementColumns } from '@/utils/invoiceImport'
import { readWorkbookFromBytes, trimSheetRef } from '@/utils/workbookFile'

export type BankColumnMapping = Record<string, string>

export interface BankRowDraft {
  transaction_date: string
  description: string
  amount: number
  balance: number
  /** 银行给的交易流水号（判重身份）；空串表示该行没有可用引用号 */
  transaction_reference?: string
  /** 该行在文件解析结果中的 0 基下标，仅用于同秒流水的先后顺序 */
  source_row_index?: number
}

export interface BankRowsResult {
  rows: BankRowDraft[]
  /** 解析不出合法交易日期而被跳过的行数（重复表头、纯时间值等脏行） */
  skippedInvalidDate: number
}

// Convert various date formats (including XLSX serial numbers) to YYYY-MM-DD
export function formatBankDate(val: unknown): string {
  if (val === null || val === undefined || val === '') return ''
  if (typeof val === 'number') {
    const d = XLSX.SSF.parse_date_code(val)
    if (d) {
      const date = `${d.y}-${String(d.m).padStart(2, '0')}-${String(d.d).padStart(2, '0')}`
      const hasTime = Boolean(d.H || d.M || d.S)
      return hasTime
        ? `${date} ${String(d.H ?? 0).padStart(2, '0')}:${String(d.M ?? 0).padStart(2, '0')}:${String(d.S ?? 0).padStart(2, '0')}`
        : date
    }
  }
  const s = String(val).trim()
  if (/^\d{4}-\d{2}-\d{2}/.test(s)) return s.slice(0, 19)
  const m1 = s.match(/^(\d{4})[/](\d{1,2})[/](\d{1,2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?/)
  if (m1) {
    const date = `${m1[1]}-${m1[2].padStart(2, '0')}-${m1[3].padStart(2, '0')}`
    if (m1[4] !== undefined) {
      return `${date} ${m1[4].padStart(2, '0')}:${(m1[5] || '00').padStart(2, '0')}:${(m1[6] || '00').padStart(2, '0')}`
    }
    return date
  }
  const m2 = s.match(/^(\d{4})(\d{2})(\d{2})/)
  if (m2) return `${m2[1]}-${m2[2]}-${m2[3]}`
  return s.slice(0, 19) || ''
}

export function parseMoney(val: unknown): number {
  if (val === undefined || val === null || val === '') return 0
  if (typeof val === 'number') return val
  const cleaned = String(val).replace(/,/g, '').trim()
  const num = parseFloat(cleaned)
  return isNaN(num) ? 0 : num
}

/**
 * 银行流水号归一化；返回空串表示「该行没有可用的引用号」。
 *
 * 只有能精确表示的才收：Excel 把 25 位「记录标识号」按浮点存储，读出来是
 * 259755500999999978999999978 这类垃圾值，宁可当作没有，也不能拿来判重。
 * 全零占位列（客户业务编号）同样不是身份。
 */
export function normalizeBankReference(val: unknown): string {
  if (val === null || val === undefined || typeof val === 'boolean') return ''
  let text: string
  if (typeof val === 'number') {
    // 超出 2^53 的整数在 JS 里已经丢精度，转换出来的是看似完整的假号码
    if (!Number.isSafeInteger(val)) return ''
    text = String(val)
  } else {
    text = String(val)
  }
  text = text.trim().replace(/[\s\u3000]/g, '')
  if (!text) return ''
  // 科学计数法：精度已不可逆（Excel 存大数的典型形态）
  if (/[eE][+-]?\d/.test(text)) return ''
  if (/^\d+\.0+$/.test(text)) text = text.replace(/\.0+$/, '')
  if (/^0+$/.test(text)) return ''
  if (text.length > 64) return ''
  return text
}

/**
 * 是否为「纯时间列」：表头带时间但没有日期语义。
 * 列映射与兜底探测共用，避免两处判断漂移。
 * 打印/导出/查询/生成 一类时间列是报表元数据（整份文件同一个值），
 * 当成交易时间会给每笔流水盖上错误时刻，须排除。
 */
export function isBankTimeOnlyColumn(colName: string): boolean {
  const lc = String(colName).toLowerCase()
  if (/打印|导出|生成|下载|查询|统计|创建|更新/i.test(lc)) return false
  return /时间|time/i.test(lc) && !/日期|交易日/i.test(lc)
}

/**
 * 归一化时间列为 HH:mm:ss，取不到返回空串。
 * 兼容三种形态：裸时间文本（21:46 / 21:46:46）、整点日期时间文本里取时分秒
 * （有些银行把「交易时间」列写成 2026-05-20 21:46:46）、以及 Excel 的时间序列值
 * （只占一天的小数，0.907... = 21:47）。
 */
export function formatBankTime(val: unknown): string {
  if (val === null || val === undefined || val === '') return ''
  let hour = -1
  let minute = -1
  let second = 0
  if (typeof val === 'number') {
    if (!Number.isFinite(val) || val < 0 || val >= 1) return ''
    const total = Math.round(val * 86400)
    if (total < 0 || total >= 86400) return ''
    hour = Math.floor(total / 3600)
    minute = Math.floor((total % 3600) / 60)
    second = total % 60
  } else {
    const s = String(val).trim()
    const m = s.match(/^(\d{1,2}):(\d{2})(?::(\d{2}))?$/)
      || s.match(/\d{4}-\d{2}-\d{2}[ T](\d{1,2}):(\d{2})(?::(\d{2}))?/)
    if (!m) return ''
    hour = Number(m[1])
    minute = Number(m[2])
    second = m[3] === undefined ? 0 : Number(m[3])
  }
  if (hour < 0 || hour > 23 || minute < 0 || minute > 59 || second > 59) return ''
  return `${String(hour).padStart(2, '0')}:${String(minute).padStart(2, '0')}:${String(second).padStart(2, '0')}`
}

/**
 * 未被映射（或被用户设为「忽略」）时，从原始行里兜底找时间列。
 * 只看「纯时间列」且值能解析成时间的第一列；跳过日期列本身。
 */
export function resolveBankRowTime(
  row: Record<string, unknown>,
  excludeColumn = '',
): string {
  for (const [col, val] of Object.entries(row)) {
    if (col === excludeColumn || !isBankTimeOnlyColumn(col)) continue
    const time = formatBankTime(val)
    if (time) return time
  }
  return ''
}

/**
 * 探测流水表的表头行并拆成对象数组：跳过合计/累计等汇总行与表尾，
 * 表头行之前的前置说明行一并丢弃。找不到结构化表头时退回整表对象数组。
 */
export function parseBankSheet(sheet: XLSX.WorkSheet): Record<string, unknown>[] {
  const trimmedSheet = trimSheetRef(sheet)
  if (!trimmedSheet || !trimmedSheet['!ref']) return []
  const rawRows = XLSX.utils.sheet_to_json(trimmedSheet, { header: 1, defval: '' }) as unknown[][]

  let headerIndex = -1
  for (let i = 0; i < rawRows.length; i++) {
    const row = rawRows[i]
    if (!row) continue

    let score = 0
    for (const cell of row) {
      const val = String(cell ?? '').trim()
      if (/交易日|交易日期|日期|时间|date|time/i.test(val)) score++
      else if (/交易金额|发生额|金额|借贷发生额|amount/i.test(val)) score++
      else if (/交易摘要|摘要|描述|用途|description|desc|remark/i.test(val)) score++
      else if (/账户余额|余额|balance/i.test(val)) score++
    }

    if (score >= 3) {
      headerIndex = i
      break
    }
  }

  if (headerIndex === -1) {
    return XLSX.utils.sheet_to_json(trimmedSheet, { defval: '' }) as Record<string, unknown>[]
  }

  const headers = rawRows[headerIndex].map(h => String(h ?? '').trim())

  // Find date column indices to filter out header/footer rows without date
  const dateColIndices: number[] = []
  for (let j = 0; j < headers.length; j++) {
    const h = headers[j].toLowerCase()
    if (/交易日|记账日|入账日|起息日|日期|时间|date|time/i.test(h)) {
      dateColIndices.push(j)
    }
  }

  const json: Record<string, unknown>[] = []

  // 汇总行只认「整格就是汇总标签」：合计 / 合计：18,719.77 / 累计借金额 /
  // 总记录数 12。不能见字就丢——一笔真实流水的「其它摘要」可能写成
  // 「金额是合计可开的，部分是报销收入」，按子串匹配会把整行当表尾静默丢掉
  // （2026-10 的 -104.30「报销顺丰快递费」就是这样消失的，导入回报仍是 0 跳过）。
  const SUMMARY_CELL = /^(累计|合计|总计|总记录数)[一-龥]{0,4}[:：]?[¥￥]?[\d.,]*$/
  const isSummaryCell = (cell: unknown) => SUMMARY_CELL.test(String(cell ?? '').replace(/\s+/g, ''))

  for (let i = headerIndex + 1; i < rawRows.length; i++) {
    const row = rawRows[i]
    if (!row || row.length === 0) continue

    // Skip empty or summary rows
    const hasSummaryText = row.some(cell => isSummaryCell(cell))
    if (hasSummaryText) continue

    // If a date column is defined but this row has no date, it is likely a footer or summary row
    if (dateColIndices.length > 0) {
      const hasDate = dateColIndices.some(idx => String(row[idx] ?? '').trim() !== '')
      if (!hasDate) continue
    }

    const obj: Record<string, unknown> = {}
    let hasValue = false
    for (let j = 0; j < headers.length; j++) {
      const header = headers[j]
      if (header) {
        obj[header] = row[j] !== undefined ? row[j] : ''
        if (obj[header] !== '') hasValue = true
      }
    }
    if (hasValue) {
      json.push(obj)
    }
  }

  return json
}

/** 解析上传文件的字节内容（xlsx/xls/csv 均可，支持 UTF-8/GBK/UTF-16 文本解码），取第一个工作表 */
export function parseBankWorkbookData(data: Uint8Array): Record<string, unknown>[] {
  const workbook = readWorkbookFromBytes(data)
  const sheet = workbook.Sheets[workbook.SheetNames[0]]
  return parseBankSheet(sheet)
}

/**
 * 判断表格文件能否进入银行流水导入，返回拒绝原因；null 表示可以继续。
 * 与 invoiceFileRejection 对称：拦截把数电/税务发票汇总表误传到银行流水入口。
 */
export function bankFileRejection(columns: string[]): string | null {
  if (looksLikeInvoiceColumns(columns) && !looksLikeStatementColumns(columns)) {
    return '这是发票明细表，不是银行流水。请到「发票」页面或结账向导「导入发票」上传。'
  }
  return null
}

/**
 * 自动列映射。日期列只选一个：优先 交易日期/记账日期/入账日期；与时间列并存时
 * 纯时间列不作日期源，否则起息日期会覆盖交易日期。但杭州银行等只导出「交易时间」
 * 一列，时间列就是唯一日期来源，须兜底选用（formatBankDate 会截掉时分秒），
 * 否则日期全空、后端整批拒绝。
 * 日期列已选定后，剩下的纯时间列映射为 transaction_time，由 buildBankRows 并进
 * 交易日期：网银常把日期与时间拆成两列（中国银行「20260520」+「21:46:46」），
 * 丢掉时间列会让同日流水只剩插入顺序，余额连续性与期初期末反推都失去依据。
 * 支出/收入列必须同时是金额类表头：付款人名称/名义付款人名称 等对手方列含
 * 「付款」，不限定金额列会把它们误判成金额列，导致金额全为 0。
 */
export function detectBankColumnMapping(columns: string[]): BankColumnMapping {
  const map: BankColumnMapping = {}
  for (const col of columns) map[col] = ''

  const dateCandidates = columns.filter((col) => {
    const lc = col.toLowerCase()
    return !/对方|开票|发票/.test(lc) && !isBankTimeOnlyColumn(col) && /交易日期|记账日期|入账日期|起息日期|日期|交易日|date/i.test(lc)
  })
  const timeCandidates = columns.filter((col) => {
    const lc = col.toLowerCase()
    return !/对方/.test(lc) && isBankTimeOnlyColumn(col)
  })
  const dateCol = dateCandidates.find((col) => /交易日期|记账日期|入账日期|交易日/.test(col))
    || dateCandidates[0]
    || timeCandidates[0]
    || ''

  for (const col of columns) {
    const lc = col.toLowerCase()
    if (col === dateCol) map[col] = 'transaction_date'
    else if (isBankTimeOnlyColumn(col)) map[col] = 'transaction_time'
    else if (
      // 只认「交易流水号」这类身份列；裸 reference 会撞上中行的「摘要[ Reference ]」，
      // 凭证号码/记录标识号/客户申请号都不是稳定身份（会重复或已被浮点摧毁）
      /交易流水号|银行流水号|交易参考号|交易流水|流水号|transaction\s*reference|serial\s*(?:no|number)/i.test(lc)
      && !/记录标识号|客户申请号|客户业务编号|名义|开户|摘要/.test(lc)
    ) map[col] = 'transaction_reference'
    else if (/附言|用途|备注|附加信息|备注信息|附加备注|comment|purpose/i.test(lc)) map[col] = ''
    else if (/账户余额|余额|balance/i.test(lc)) map[col] = 'balance'
    else if (/金额|发生额|amount/i.test(lc) && /支出|借方|支取|付款/i.test(lc) && !/商户支出/i.test(lc)) map[col] = 'expense_amount'
    else if (/金额|发生额|amount/i.test(lc) && /收入|贷方|存入|收款/i.test(lc) && !/商户收入/i.test(lc)) map[col] = 'income_amount'
    else if (/摘要|描述|说明|description|desc/i.test(lc)) map[col] = 'description'
    else if (/金额|amount|交易额|发生额/i.test(lc)) map[col] = 'amount'
  }
  return map
}

interface DescriptionParts {
  typeName: string
  summaryText: string
  commentText: string
  counterpartyName: string
  payeeName: string
  payerName: string
}

/**
 * 从标准化流水描述中提取对方户名（格式为 "(对方: xxx)"）
 */
export function extractStatementCounterparty(description: string): string {
  const match = String(description || '').match(/\(对方\s*[:：]\s*(.+?)\)\s*$/)
  return match ? match[1].trim() : ''
}

/**
 * 判断一列是否只描述本方/银行账户信息，不能作为交易对手户名来源。
 * 自动角色识别和手动字段映射共用这一判断，避免用户把开户行、开户名或账号
 * 显式映射为对方户名后绕过描述增强的过滤。
 */
export function isBankCounterpartySourceBlocked(colName: string): boolean {
  const name = String(colName).trim()
  if (/己方|本方|开户行|开户名|银行行号|联行号|支付系统行号/i.test(name)) return true
  return /账号|卡号/i.test(name) && !/名称|户名/i.test(name)
}

/**
 * 单列在「描述增强」里的自动角色（与 collectDescriptionParts 同一套判别，
 * 供映射界面展示「这列会被自动并入描述」。返回空串表示该列纯忽略）。
 */
export function bankColumnDescriptionRole(colName: string): string {
  const name = String(colName).trim()
  if (isBankCounterpartySourceBlocked(name)) return ''
  if (/交易类型|业务名称|业务类型|类型|type/i.test(name)) return '交易类型'

  if (/收款人|收款方|收款单位/i.test(name)) return '收款人'
  if (/付款人|付款方|付款单位/i.test(name)) return '付款人'
  if (/对手方|对方|收付方|收\(付\)方|交易对手/i.test(name)) return '对方户名'

  // 先判附言/用途/备注，再判摘要：中行双语表头「交易附言[ Remark ]」「备注[ Remarks ]」
  // 含英文 remark，放在摘要之后会被误判成摘要并被后续列覆盖。
  if (/附言|用途|备注|附加信息|备注信息|附加备注|comment|purpose|remark/i.test(name)) return '附言'
  if (/交易摘要|摘要|描述|description|desc/i.test(name)) return '摘要'
  return ''
}

function isPrimaryCommentColumn(colName: string): boolean {
  return /附言|用途|comment|purpose/i.test(colName)
}

function isTechnicalBankChannelCode(text: string): boolean {
  const normalized = text.replace(/\s+/g, ' ').trim()
  if (!normalized || /[^\x20-\x7e]/.test(normalized)) return false
  return /^(?:ibps|cnaps|hvps|beps|cips|obss|giro)(?:\d|[._-]|\s+\S*\d)/i.test(normalized)
    || /^[a-z]{2,8}[._-]\d[\w.\-\s]*$/i.test(normalized)
}

function commentSemanticKey(text: string): string {
  return text
    .replace(/^\s*(?:附言|备注|用途)\s*[:：]\s*/i, '')
    .toLowerCase()
    .replace(/[\s\p{P}\p{S}]+/gu, '')
}

/**
 * 从原始行里收集描述增强列（交易类型/摘要/附言/对手方/收款人/付款人）。独立于列映射：
 * 用户在映射弹窗里把这些列设为「忽略」也不影响描述的完整性。
 *
 * 对手方户名甄别：只有「户名/名称/单位」列（且不含开户名/开户行）才是对方
 * 账户名。账号列是号码不能并入；杭州银行把对方开户行命名为「对手方开户名」，
 * 若照单全收会把银行行名当户名（如「(对方: 中国工商银行总行清算中心)」）。
 * 没有户名列的银行退化用裸「对手方/对方」列；同类多列以后出现的为准。
 */
function collectDescriptionParts(row: Record<string, unknown>): DescriptionParts {
  const parts: DescriptionParts = {
    typeName: '',
    summaryText: '',
    commentText: '',
    counterpartyName: '',
    payeeName: '',
    payerName: '',
  }
  const summaries: string[] = []
  const primaryComments: string[] = []
  const secondaryComments: string[] = []

  for (const [col, val] of Object.entries(row)) {
    const colName = String(col).trim()
    const strVal = String(val ?? '').trim()
    if (!strVal) continue
    switch (bankColumnDescriptionRole(colName)) {
      case '交易类型': parts.typeName = strVal; break
      case '对方户名': parts.counterpartyName = strVal; break
      case '收款人': parts.payeeName = strVal; break
      case '付款人': parts.payerName = strVal; break
      case '摘要': summaries.push(strVal); break
      case '附言':
        if (isPrimaryCommentColumn(colName)) {
          primaryComments.push(strVal)
        } else {
          secondaryComments.push(strVal)
        }
        break
    }
  }

  parts.summaryText = summaries.join(' | ')

  const mergedComments: string[] = []
  const seen = new Set<string>()
  const pushUniqueComment = (text: string) => {
    const key = commentSemanticKey(text)
    if (!key || seen.has(key)) return
    seen.add(key)
    mergedComments.push(text)
  }

  for (const item of primaryComments) {
    pushUniqueComment(item)
  }
  for (const item of secondaryComments) {
    if (primaryComments.length > 0 && isTechnicalBankChannelCode(item)) continue
    pushUniqueComment(item)
  }

  parts.commentText = mergedComments.join('；')
  return parts
}

/**
 * 原始行 → 标准流水行。金额语义：存入为正、支取为负（两列并存时取非零的
 * 那列，同银行导出习惯一致）；描述统一走 buildBankStatementDescription 管道
 * 口径（类型 | 摘要 | 附言: x (对方: y)），它是后端去重键（日期+描述+金额+余额）
 * 的组成部分，所有入口必须产出同一种格式，否则同一文件重复导入会重复入账。
 * 日期带时分秒（YYYY-MM-DD HH:mm:ss）：同日同额同摘要的多笔手续费只靠余额和时间
 * 区分，后端按前 10 位比日期、按完整文本保留先后。
 * 每行带上交易流水号（判重身份）与文件行序（同秒内的时间先后依据）。
 * 解析不出合法日期的行不返回——后端对坏日期整行报错，一行脏数据会把失败数
 * 刷成 N 条且看不出原因。
 */
export function buildBankRows(
  rawRows: Record<string, unknown>[],
  mapping: BankColumnMapping,
): BankRowsResult {
  const rows: BankRowDraft[] = []
  let skippedInvalidDate = 0

  for (const [rowIndex, row] of rawRows.entries()) {
    const out: BankRowDraft = {
      transaction_date: '',
      description: '',
      amount: 0,
      balance: 0,
      transaction_reference: '',
      source_row_index: rowIndex,
    }
    let singleAmount = 0
    let incomeAmount = 0
    let expenseAmount = 0
    let hasSingleAmount = false
    let hasIncomeAmount = false
    let hasExpenseAmount = false

    let mappedCounterparty = ''
    let mappedPayee = ''
    let mappedPayer = ''
    let mappedComment = ''
    let mappedType = ''
    let mappedTime = ''
    let dateSourceColumn = ''

    for (const [col, field] of Object.entries(mapping)) {
      if (!field) continue
      if (
        ['counterparty_name', 'payee_name', 'payer_name'].includes(field)
        && isBankCounterpartySourceBlocked(col)
      ) {
        continue
      }
      const val = row[col]
      if (field === 'transaction_date') {
        out.transaction_date = formatBankDate(val)
        dateSourceColumn = col
      } else if (field === 'transaction_time') {
        mappedTime = formatBankTime(val)
      } else if (field === 'transaction_reference') {
        // 多列同时被映射时，第一个非空的有效号为准（空列不得覆盖已取到的号）
        const reference = normalizeBankReference(val)
        if (reference && !out.transaction_reference) out.transaction_reference = reference
      } else if (field === 'description') {
        const strVal = String(val ?? '').trim()
        if (strVal) out.description = out.description ? `${out.description} | ${strVal}` : strVal
      } else if (field === 'balance') {
        out.balance = parseMoney(val)
      } else if (field === 'amount') {
        singleAmount = parseMoney(val)
        hasSingleAmount = true
      } else if (field === 'income_amount') {
        incomeAmount = parseMoney(val)
        hasIncomeAmount = true
      } else if (field === 'expense_amount') {
        expenseAmount = parseMoney(val)
        hasExpenseAmount = true
      } else if (field === 'counterparty_name') {
        mappedCounterparty = String(val ?? '').trim()
      } else if (field === 'payee_name') {
        mappedPayee = String(val ?? '').trim()
      } else if (field === 'payer_name') {
        mappedPayer = String(val ?? '').trim()
      } else if (field === 'comment') {
        mappedComment = String(val ?? '').trim()
      } else if (field === 'transaction_type') {
        mappedType = String(val ?? '').trim()
      }
    }

    // 日期与时间分列的网银（中国银行「20260520」+「21:46:46」）：把时间并进交易日期，
    // 保留同日多笔的先后。仅在日期为纯日期时合并——有些银行的「交易时间」列本身就是
    // 完整日期时间，formatBankDate 已带时分秒，再拼一次会造出畸形值。
    // mappedTime 为空（用户把时间列设为忽略、或表头不规范没自动选中）时兜底扫原始行，
    // 与描述增强同一思路：映射操作不该让时间信息凭空消失。
    const rowTime = mappedTime || resolveBankRowTime(row, dateSourceColumn)
    if (rowTime && /^\d{4}-\d{2}-\d{2}$/.test(out.transaction_date)) {
      out.transaction_date = `${out.transaction_date} ${rowTime}`
    }

    if (hasIncomeAmount || hasExpenseAmount) {
      if (incomeAmount > 0) {
        out.amount = Math.abs(incomeAmount)
      } else if (expenseAmount > 0) {
        out.amount = -Math.abs(expenseAmount)
      } else {
        out.amount = 0
      }
    } else if (hasSingleAmount) {
      out.amount = singleAmount
    }

    const parts = collectDescriptionParts(row)
    const effectivePayee = mappedPayee || parts.payeeName
    const effectivePayer = mappedPayer || parts.payerName
    const effectiveCounterparty = mappedCounterparty || parts.counterpartyName

    let resolvedCounterparty = ''
    if (out.amount < 0) {
      // 支出：钱付给谁？优先取收款人，其次取通用对方户名；绝不能回退到付款人（付款人是本方账户）
      resolvedCounterparty = effectivePayee || effectiveCounterparty
    } else if (out.amount > 0) {
      // 收入：钱谁付来的？优先取付款人，其次取通用对方户名；绝不能回退到收款人（收款人是本方账户）
      resolvedCounterparty = effectivePayer || effectiveCounterparty
    } else {
      // 0 或未决方向：优先取通用对方户名，其次收款人/付款人
      resolvedCounterparty = effectiveCounterparty || effectivePayee || effectivePayer
    }

    const effectiveType = mappedType || parts.typeName
    const effectiveComment = mappedComment || parts.commentText
    const rawSummary = parts.summaryText || out.description
    const effectiveSummary = (effectiveType || effectiveComment)
      ? rawSummary
        .split(/[|｜]/)
        .map(seg => seg.trim())
        .filter(seg => seg && !isTechnicalBankChannelCode(seg))
        .join(' | ')
      : rawSummary

    out.description = buildBankStatementDescription({
      typeName: effectiveType,
      summaryText: effectiveSummary,
      commentText: effectiveComment,
      counterpartyName: resolvedCounterparty,
    })

    if (/^\d{4}-\d{2}-\d{2}/.test(out.transaction_date)) {
      rows.push(out)
    } else {
      skippedInvalidDate++
    }
  }

  return { rows, skippedInvalidDate }
}

export interface DetectedOwnBankInfo {
  accountNo: string
  bankName: string
}

/**
 * 从网银导出的原始行中提取「己方银行账号 / 己方开户行」（用于多账户导入时自动匹配目标卡并防串卡）。
 * 只认明确带「己方/本方」前缀的列，避免误把收款人/对方账号当成本方账号。
 */
export function detectOwnBankAccountFromRows(
  rawRows: Record<string, unknown>[],
): DetectedOwnBankInfo {
  if (!Array.isArray(rawRows) || rawRows.length === 0) {
    return { accountNo: '', bankName: '' }
  }
  const sample = rawRows.slice(0, 20)
  const columns = Object.keys(sample[0] || {})
  const acctCol = columns.find(c =>
    /(?:己方|本方).*(?:账号|卡号)|^(?:己方|本方)账户$/i.test(String(c).trim()),
  )
  const bankCol = columns.find(c =>
    /(?:己方|本方).*开户行|(?:己方|本方)银行(?:名称)?$/i.test(String(c).trim()),
  )

  const pickFirstValue = (col?: string): string => {
    if (!col) return ''
    for (const row of sample) {
      const val = String(row[col] ?? '').trim()
      if (val && !/^[-\u2014]+$/.test(val)) return val
    }
    return ''
  }

  const rawNo = pickFirstValue(acctCol)
  const accountNo = rawNo.replace(/[\s\-_]+/g, '').toUpperCase()
  const bankName = pickFirstValue(bankCol)
  return { accountNo, bankName }
}

export interface BankAccountMatchCandidate {
  id: string
  name: string
  bankName?: string
  accountNo?: string
  accountNoLast4?: string
  isActive?: boolean
}

/** 根据提取出的己方账号/开户行匹配启用的银行账户（与后端 match_bank_account_by_number 同口径）。 */
export function matchBankAccountOption<T extends BankAccountMatchCandidate>(
  accounts: T[],
  info: DetectedOwnBankInfo,
): T | null {
  const active = accounts.filter(a => a.isActive !== false)
  if (active.length === 0) return null
  const normNo = String(info.accountNo || '').replace(/[\s\-_]+/g, '').toUpperCase()
  const digits = normNo.replace(/\D/g, '')
  const last4 = digits.length >= 4 ? digits.slice(-4) : (normNo.length >= 4 ? normNo.slice(-4) : normNo)
  const bankName = String(info.bankName || '').trim()

  if (normNo) {
    for (const acct of active) {
      const acctNo = String(acct.accountNo || '').replace(/[\s\-_]+/g, '').toUpperCase()
      if (acctNo && (acctNo === normNo || (acctNo.length >= 6 && (acctNo.includes(normNo) || normNo.includes(acctNo))))) {
        return acct
      }
    }
  }
  if (last4.length === 4) {
    const hits = active.filter(acct => {
      const aLast4 = acct.accountNoLast4 || String(acct.accountNo || '').replace(/\D/g, '').slice(-4)
      return aLast4 === last4 || acct.name.includes(last4)
    })
    if (hits.length === 1) return hits[0]
    if (hits.length > 1 && bankName) {
      const narrowed = hits.filter(a => a.bankName && bankName.includes(a.bankName))
      if (narrowed.length === 1) return narrowed[0]
    }
  }
  if (bankName) {
    const hits = active.filter(
      a => (a.bankName && bankName.includes(a.bankName)) || (a.name && bankName.includes(a.name)),
    )
    if (hits.length === 1) return hits[0]
  }
  return null
}

export interface BankImportSkippedDetail {
  transactionDate: string
  description: string
  amount: string
  balance: string
  sourceRowIndex: number | null
  reason: string
  kind: 'pre_opening' | 'before_start_date'
}

export interface BankImportDateSkipSummary {
  skippedPreOpening: number
  openingDate: string
  skippedBeforeStartDate: number
  bookStartDate: string
  totalDateSkipped: number
  details: BankImportSkippedDetail[]
}

function normalizeDateSkipDetails(
  rawList: unknown,
  kind: BankImportSkippedDetail['kind'],
): BankImportSkippedDetail[] {
  if (!Array.isArray(rawList)) return []
  return rawList.map(item => ({
    transactionDate: String(item?.transactionDate || ''),
    description: String(item?.description || ''),
    amount: String(item?.amount || '0.00'),
    balance: String(item?.balance || '0.00'),
    sourceRowIndex: typeof item?.sourceRowIndex === 'number' ? item.sourceRowIndex : null,
    reason: String(item?.reason || ''),
    kind,
  }))
}

export function extractBankDateSkips(
  result: Record<string, any> | null | undefined,
): BankImportDateSkipSummary {
  const skippedPreOpening = Number(result?.skippedPreOpening) || 0
  const openingDate = String(result?.openingDate || '')
  const skippedBeforeStartDate = Number(result?.skippedBeforeStartDate) || 0
  const bookStartDate = String(result?.bookStartDate || '')
  const details = [
    ...normalizeDateSkipDetails(result?.skippedPreOpeningDetails, 'pre_opening'),
    ...normalizeDateSkipDetails(result?.skippedBeforeStartDateDetails, 'before_start_date'),
  ]
  return {
    skippedPreOpening,
    openingDate,
    skippedBeforeStartDate,
    bookStartDate,
    totalDateSkipped: skippedPreOpening + skippedBeforeStartDate,
    details,
  }
}

export function formatBankDateSkipHints(skips: BankImportDateSkipSummary): string[] {
  const hints: string[] = []
  if (skips.skippedPreOpening > 0) {
    hints.push(`跳过 ${skips.skippedPreOpening} 条早于期初余额日期（${skips.openingDate || ''}）的历史流水`)
  }
  if (skips.skippedBeforeStartDate > 0) {
    hints.push(`跳过 ${skips.skippedBeforeStartDate} 条早于建账启用日期（${skips.bookStartDate || ''}）的历史流水`)
  }
  return hints
}

export function filterNonDateSkippedBankRows<T extends { source_row_index?: number }>(
  rows: T[],
  skips: BankImportDateSkipSummary,
): T[] {
  const skippedIndices = new Set<number>()
  for (const item of skips.details) {
    if (typeof item.sourceRowIndex === 'number') {
      skippedIndices.add(item.sourceRowIndex)
    }
  }
  if (skippedIndices.size === 0) return rows
  return rows.filter(row => typeof row.source_row_index !== 'number' || !skippedIndices.has(row.source_row_index))
}
