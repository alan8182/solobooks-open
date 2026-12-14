/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

/**
 * 期初科目余额导入与对齐工具
 * ponytail: 纯前端无依赖解析函数，基于 SheetJS，支持科目别名、客商核算及年中损益累计识别
 */
import * as XLSX from 'xlsx'
import { saveWorkbook } from '@/utils/export'
import { companyInception } from '@/utils/openingPeriod'
import type {
  TrialBalanceColumns,
  TrialBalanceRow,
  TrialBalanceRowStatus,
} from '@/utils/trialBalance'

export interface MatchedOpeningItem {
  account_code: string
  account_name: string
  debit_balance: number
  credit_balance: number
  partner_name?: string
  matched: boolean
  is_expense_revenue?: boolean
  originalCode?: string
  originalName?: string
  warning?: string
}

export interface FixedAssetImportItem {
  name: string
  category?: string
  purchase_date?: string
  cost: number
  accumulated_depreciation: number
  useful_months?: number
  salvage_rate?: number
}

export interface UnmatchedOpeningRow {
  originalCode: string
  originalName: string
  debit: number
  credit: number
  /** 是否属于资产负债类（损益类未匹配只影响累计发生额，不影响期初平衡） */
  affects_balance?: boolean
}

export interface YearStartBalanceItem {
  account_code: string
  account_name?: string
  /** 客商维度：报表按「科目 + 客商」方向重分类往来科目时要靠它 */
  partner_name?: string
  debit_balance: number
  credit_balance: number
}

export interface DetectedBankAccount {
  /** 从余额表提取的账户显示名（如「招商银行5719」） */
  name: string
  /** 提取的开户行名称（如「招商银行」），未能识别为空串 */
  bank_name: string
  /** 提取的账号/尾号（如「5719」），未能识别为空串 */
  account_no: string
  /** basic（基本户）/ general（一般户） */
  account_type: 'basic' | 'general'
  /** 期初余额净值（借方为正，人民币元） */
  opening_balance: number
  /** 原表科目编码，便于用户核对 */
  original_code: string
}

export interface ParseOpeningResult {
  items: MatchedOpeningItem[]
  ytdItems: MatchedOpeningItem[]
  fixedAssets: FixedAssetImportItem[]
  totalDebit: number
  totalCredit: number
  difference: number
  isBalanced: boolean
  matchedCount: number
  unmatchedCount: number
  warnings: string[]
  unmatchedRows?: UnmatchedOpeningRow[]
  rawRows?: Record<string, unknown>[]
  /** 表头识别出的报表期间；识别不到为 null，由调用方决定是否让用户手选 */
  period?: StatementPeriod | null
  /**
   * 年初（1 月 1 日）余额：取文件「年初余额」列，没有就用「期末 − 本年累计」推算。
   * 报表「年初余额」列用它，不能用期初余额顶替（年中建账两者不是一回事）。
   * 文件既无年初列也无本年累计列时为 undefined——宁可留空，不给错的年初数。
   */
  yearStartItems?: YearStartBalanceItem[]
  /** 年初数的来源：explicit=文件年初列，derived=期末减本年累计 */
  yearStartSource?: 'explicit' | 'derived' | null
  /**
   * 原表逐行核对快照（只读展示，不参与入账）：含被层级去重/零余额/合计行
   * 跳过的行，金额一律取原表列值，不做任何合并或冲抵。
   */
  previewRows?: TrialBalanceRow[]
  /** 实际命中的表头列，供界面说明「系统认成了哪几列」 */
  columns?: TrialBalanceColumns
  /** 从旧代账 1002* 明细行识别出的对公银行账户清单（不改变 1002 总账凭证，用于同步多户档案） */
  detectedBankAccounts?: DetectedBankAccount[]
}

/** 从旧代账 1002 子科目名称（如「银行存款-招商银行5719」）提取账户展示名、银行名、尾号与类型 */
export function parseBankAccountLabel(rawName: string): {
  name: string
  bank_name: string
  account_no: string
  is_basic_hint: boolean
} {
  const cleaned = String(rawName || '')
    .trim()
    .replace(/^银行存款[\s\-—_·/：:]*/u, '')
    .trim()
  const name = cleaned || String(rawName || '').trim()
  const bankMatch = name.match(/([\u4e00-\u9fa5]{2,12}(?:银行|信用社|农商行))/u)
  const bank_name = bankMatch ? bankMatch[1] : ''
  const noMatches = name.match(/\d{4,}/g)
  const account_no = noMatches && noMatches.length > 0 ? noMatches[noMatches.length - 1] : ''
  const is_basic_hint = /基本户|基本存款|主账户/i.test(name)
  return { name, bank_name, account_no, is_basic_hint }
}

/**
 * 损益/成本类判定——与后端 `services/account_classification.is_profit_loss_code`
 * 同口径（5xxx 全段损益；4301 费用化明细损益，4301002 资本化支出为资产）。
 *
 * 曾经这里是硬编码枚举，漏掉明细科目（5001001 咨询服务）后收入被分进资产负债
 * 期初桶，而页面 `isBalanceAccount` 又按 `startsWith('5')` 把它滤掉，金额凭空
 * 消失、试算差额对不上。枚举永远追不上 COA 新增，改用前缀判定。
 */
export function isProfitLossCode(code: string): boolean {
  const text = String(code || '').trim()
  if (!text) return false
  if (text.startsWith('4301002')) return false
  if (text === '4301' || text.startsWith('4301001')) return true
  return text.startsWith('5')
}

/**
 * 可挂客商的往来科目前缀——与后端 `core/chart_policy.PARTNER_ACCOUNT_PREFIXES` 同口径。
 * 后端用前缀匹配（1122001 也允许挂客商），前端曾经是精确 Set.has，两边漂移过。
 */
// 3001 实收资本按股东挂往来：期初导入里「实收资本-何静谷」这类子级名要能切出股东。
const PARTNER_ACCOUNT_PREFIXES = ['1122', '1123', '2202', '2203', '1221', '2241', '3001']

export function isPartnerAccountCode(code: string): boolean {
  const text = String(code || '').trim()
  if (!text) return false
  return PARTNER_ACCOUNT_PREFIXES.some(prefix => text.startsWith(prefix))
}

/**
 * 非往来单位后缀：社保费/工资/公积金这类是费用或税费明细，不是「欠谁钱」的
 * 对手方。给它们建客商档案只会让账龄表多出一堆假单位。
 */
const NON_PARTNER_SUFFIX_KEYWORDS = [
  '社保', '社会保险', '工资', '薪酬', '公积金', '个人所得税', '个税',
  '待付款', '暂估', '待认证', '待抵扣', '进项税额', '销项税额', '其他',
]

const PARENT_PARTNER_ACCOUNT_NAMES = new Set([
  '应收账款', '预付账款', '其他应收款', '应付账款', '预收账款', '其他应付款',
  '实收资本', '股东', '员工往来', '待收款项',
])

const SUB_ACCOUNT_NON_PARTNER_KEYWORDS = [
  '手续费', '押金', '保证金', '备用金', '往来', '待确认', '代扣', '代缴', '税费', '借款',
]

/**
 * 从第三方余额表的子级科目名后缀切出往来单位名。
 *
 * 第三方导出常有两种格式：
 * 1) 带分隔符拼在科目名里（「应收账款-梧桐树保险经纪有限公司」）；
 * 2) 无分隔符直接写末级单位名（「海南宏翔金属处理材料有限公司」，由子科目编码 length > 4 识别）。
 * 切不出实体（无分隔符的非子级行、或命中非往来单位关键词）时返回空串——宁可不挂，
 * 也不要把「社保费」「平台手续费」变成一张假档案（与后端 `link_opening_partners` 的克制一致）。
 */
export function partnerFromAccountName(
  name: string,
  options?: { isSubAccount?: boolean },
): string {
  const text = String(name || '').trim()
  if (!text) return ''
  // 分隔符：半角连字符 / 全角连字符 / 长破折号 / 半角与全角下划线
  const idx = text.search(/[-－—_＿]/)
  if (idx >= 0) {
    const suffix = text.slice(idx + 1).trim()
    if (!suffix) return ''
    if (NON_PARTNER_SUFFIX_KEYWORDS.some(keyword => suffix.includes(keyword))) return ''
    return suffix
  }
  if (!options?.isSubAccount) return ''
  if (PARENT_PARTNER_ACCOUNT_NAMES.has(text)) return ''
  if (NON_PARTNER_SUFFIX_KEYWORDS.some(keyword => text.includes(keyword))) return ''
  if (SUB_ACCOUNT_NON_PARTNER_KEYWORDS.some(keyword => text.includes(keyword))) return ''
  return text
}

const CODE_ALIASES = ['科目编码', '科目代码', '科目编号', '代码', '编码', 'account_code', 'code']
const NAME_ALIASES = ['科目名称', '科目', '名称', 'account_name', 'name']
// 复合表头（两层表头拼接，如「期末余额」+「借方」→「期末余额借方」）排在最前，
// 防止泛化别名「借方」先命中「本期发生额借方」等错误列。
//
// 期末列排在期初列之前：期初建账要的是「建账起点」的时点余额，而第三方导出的
// 「1 月～5 月」余额表里，期初列是 1 月 1 日、期末列才是 5 月 31 日。旧顺序取期初，
// 资产负债期初会整体少掉前几个月的变动，且年初数本身借贷平衡，试算平衡看不出来。
const DEBIT_ALIASES = ['期末余额借方', '期末借方', '借方期末', '期末借方余额', '借方余额', '期初余额借方', '期初借方', '借方期初', '期初借方余额', '借方', 'debit', 'debit_balance']
const CREDIT_ALIASES = ['期末余额贷方', '期末贷方', '贷方期末', '期末贷方余额', '贷方余额', '期初余额贷方', '期初贷方', '贷方期初', '期初贷方余额', '贷方', 'credit', 'credit_balance']
const YTD_DEBIT_ALIASES = ['本年累计发生额借方', '本年累计借方', '借方累计', '本年借方累计', '累计借方', '借方发生额', '本期借方']
const YTD_CREDIT_ALIASES = ['本年累计发生额贷方', '本年累计贷方', '贷方累计', '本年贷方累计', '累计贷方', '贷方发生额', '本期贷方']
// 「本期发生额」在余额表里是报表覆盖期间的累计发生额：起期是 1 月或公司成立月时，
// 它才等同于本年累计。只有调用方确认了起期，才把这两列并入 YTD 别名——否则
// 单月表的「本期发生额」会被误当累计，年初数也会被算成上月末。
const MOVEMENT_DEBIT_ALIASES = ['本期发生额借方']
const MOVEMENT_CREDIT_ALIASES = ['本期发生额贷方']
const YEAR_START_DEBIT_ALIASES = ['年初余额借方', '年初借方余额', '年初借方', '借方年初', '年初数借方', '上年结转借方']
const YEAR_START_CREDIT_ALIASES = ['年初余额贷方', '年初贷方余额', '年初贷方', '贷方年初', '年初数贷方', '上年结转贷方']
const DIRECTION_ALIASES = ['方向', '借贷方向', '借/贷', 'direction']
const BALANCE_ALIASES = ['期末余额', '期末', '期初余额', '年初余额', '余额', '金额', 'balance', 'amount']
const PARTNER_ALIASES = ['客商', '客商名称', '往来单位', '往来客户', '客户', '供应商', '核算项目', '辅助核算', 'partner', 'partner_name']

function findKey(keys: string[], aliases: string[]): string | undefined {
  const normalized = keys.map(k => ({ raw: k, clean: k.trim().toLowerCase() }))
  for (const alias of aliases) {
    const target = alias.toLowerCase()
    const found = normalized.find(n => n.clean === target || n.clean.includes(target))
    if (found) return found.raw
  }
  return undefined
}

function parseNumber(val: unknown): number {
  if (val == null) return 0
  if (typeof val === 'number') return isNaN(val) ? 0 : val
  const str = String(val).replace(/[,¥\s]/g, '')
  const n = parseFloat(str)
  return isNaN(n) ? 0 : n
}

/**
 * 解析从 Excel 转换而来的行数据，匹配到系统的科目体系中
 */
export interface ParseOpeningRowOptions {
  /** 已确认源表起期是 1 月/公司成立月时，把「本期发生额」当本年累计 */
  movementAsYtd?: boolean
}

export function parseOpeningRows(
  rows: Record<string, unknown>[],
  allAccounts: { account_code: string; account_name?: string }[],
  mapping?: Record<string, string>,
  options: ParseOpeningRowOptions = {},
): ParseOpeningResult {
  if (!rows || rows.length === 0) {
    return {
      items: [],
      ytdItems: [],
      fixedAssets: [],
      totalDebit: 0,
      totalCredit: 0,
      difference: 0,
      isBalanced: false,
      matchedCount: 0,
      unmatchedCount: 0,
      warnings: ['文件为空或无有效数据行'],
    }
  }

  // 聚合所有行中的键名，防止首行键稀疏
  const allKeys = Array.from(new Set(rows.flatMap(r => Object.keys(r))))

  const codeKey = findKey(allKeys, CODE_ALIASES)
  const nameKey = findKey(allKeys, NAME_ALIASES)
  const debitKey = findKey(allKeys, DEBIT_ALIASES)
  const creditKey = findKey(allKeys, CREDIT_ALIASES)
  const ytdDebitKey = findKey(
    allKeys,
    options.movementAsYtd ? [...YTD_DEBIT_ALIASES, ...MOVEMENT_DEBIT_ALIASES] : YTD_DEBIT_ALIASES,
  )
  const ytdCreditKey = findKey(
    allKeys,
    options.movementAsYtd ? [...YTD_CREDIT_ALIASES, ...MOVEMENT_CREDIT_ALIASES] : YTD_CREDIT_ALIASES,
  )
  const directionKey = findKey(allKeys, DIRECTION_ALIASES)
  const balanceKey = findKey(allKeys, BALANCE_ALIASES)
  const partnerKey = findKey(allKeys, PARTNER_ALIASES)
  const yearStartDebitKey = findKey(allKeys, YEAR_START_DEBIT_ALIASES)
  const yearStartCreditKey = findKey(allKeys, YEAR_START_CREDIT_ALIASES)
  // 只有「期末借贷列」不是年初列时，才能用「期末 − 本年累计」推算年初；
  // 若表里只有年初列（老模板），它本身就是年初，不能再减一次累计。
  const endingIsYearStartColumn = /年初|上年/.test(debitKey || '') || /年初|上年/.test(creditKey || '')

  const columns: TrialBalanceColumns = {
    ...(codeKey ? { code: codeKey } : {}),
    ...(nameKey ? { name: nameKey } : {}),
    ...(partnerKey ? { partner: partnerKey } : {}),
    ...(yearStartDebitKey ? { yearStartDebit: yearStartDebitKey } : {}),
    ...(yearStartCreditKey ? { yearStartCredit: yearStartCreditKey } : {}),
    ...(ytdDebitKey ? { ytdDebit: ytdDebitKey } : {}),
    ...(ytdCreditKey ? { ytdCredit: ytdCreditKey } : {}),
    ...(debitKey ? { endingDebit: debitKey } : {}),
    ...(creditKey ? { endingCredit: creditKey } : {}),
    ...(balanceKey ? { balance: balanceKey } : {}),
    ...(directionKey ? { direction: directionKey } : {}),
  }

  const warnings: string[] = []
  if (!codeKey && !nameKey) {
    warnings.push('未能识别科目代码或科目名称列')
    return {
      items: [],
      ytdItems: [],
      fixedAssets: [],
      totalDebit: 0,
      totalCredit: 0,
      difference: 0,
      isBalanced: false,
      matchedCount: 0,
      unmatchedCount: rows.length,
      warnings,
    }
  }

  // 建立现有科目的快速索引
  const codeMap = new Map<string, { account_code: string; account_name: string }>()
  const nameMap = new Map<string, { account_code: string; account_name: string }>()
  for (const acc of allAccounts) {
    const code = String(acc.account_code).trim()
    const name = String(acc.account_name || '').trim()
    const item = { account_code: code, account_name: name }
    codeMap.set(code, item)
    if (name) nameMap.set(name, item)
  }

  const GENERIC_LEAF_NAMES = new Set(['其他', '其他收入', '其他支出', '其他费用', '通用', '待处理'])
  const uniqueSystemAccounts = Array.from(codeMap.values())

  /**
   * 同族末级精确同名兜底：
   * 第三方软件常用 3 位子码（如 2221001005 应交税费-应交增值税-销项税额），
   * 系统科目表是 2 位子码且名称常省去上级前缀（222100105 销项税额）。
   * 仅当「同 4 位科目前缀」内存在唯一精确同名叶子（且非「其他」等泛称、非往来）
   * 才自动落账；有歧义一律交由映射面板让用户确认。
   */
  function findUniqueFamilyLeafMatch(
    rawCode: string,
    rawName: string,
  ): { account_code: string; account_name: string } | undefined {
    const code = rawCode.trim()
    const name = rawName.trim()
    if (code.length <= 4 || !name || isPartnerAccountCode(code)) return undefined
    const leafName = name.includes('-') ? (name.split('-').pop()?.trim() || '') : name
    if (!leafName || GENERIC_LEAF_NAMES.has(leafName)) return undefined
    const family = code.slice(0, 4)
    const candidates = uniqueSystemAccounts.filter(
      acc =>
        acc.account_code.slice(0, 4) === family
        && (acc.account_name === leafName || acc.account_name.endsWith(`-${leafName}`)),
    )
    return candidates.length === 1 ? candidates[0] : undefined
  }

  // ── 文件内父子科目层级去重 ──────────────────────────────────────────
  // 第三方软件导出的余额表常是「上级科目合计行 + 下级明细行」（如 1002 银行存款
  // 与 1002004 银行存款-招商银行…）。上级行金额 = 下级行之和，两层都入账会双重
  // 计数（期初建账的金额事故）。规则：同一棵科目树下只保留一层——
  //   · 规则一：下级里有能匹配系统科目的 → 丢弃上级合计行，保留下级；
  //   · 规则二：上级自身能匹配系统科目、且无让位情形 → 保留上级，跳过全部下级；
  //   · 规则三：上级匹配不上系统、下级也没有能匹配的 → 若下级带非零金额，跳过
  //     上级聚合行、让下级明细行进映射列表逐个映射（无损拆分）；下级全为零则
  //     保留上级（聚合是唯一金额载体）。
  const rowCodes = rows.map(r => (codeKey ? String(r[codeKey] ?? '').trim() : ''))
  const rowNames = rows.map(r => (nameKey ? String(r[nameKey] ?? '').trim() : ''))
  const fileCodeSet = new Set(rowCodes.filter(Boolean))

  /** 行内借贷金额提取（主循环与层级预扫描共用同一套取数口径） */
  function rowDebitCredit(row: Record<string, unknown>, code: string): { debit: number; credit: number } {
    // 损益科目优先取「本年累计发生额」列：第三方表若不结转损益，期末余额 =
    // 年初 + 本年累计（非 0），先取期末列会把余额当成发生额。累计列存在但本行
    // 为 0 时再回退余额列（单表模板、无累计列的老格式）。
    if (isProfitLossCode(code) && (ytdDebitKey || ytdCreditKey)) {
      const ytdDebit = ytdDebitKey ? parseNumber(row[ytdDebitKey]) : 0
      const ytdCredit = ytdCreditKey ? parseNumber(row[ytdCreditKey]) : 0
      if (ytdDebit !== 0 || ytdCredit !== 0) {
        return { debit: ytdDebit, credit: ytdCredit }
      }
    }
    let debit = debitKey ? parseNumber(row[debitKey]) : 0
    let credit = creditKey ? parseNumber(row[creditKey]) : 0
    // 单列金额 + 方向模式
    if (balanceKey && directionKey && debit === 0 && credit === 0) {
      const dir = String(row[directionKey] ?? '').trim()
      const bal = parseNumber(row[balanceKey])
      if (dir.includes('借')) {
        debit = bal
      } else if (dir.includes('贷')) {
        credit = bal
      }
    }
    // 损益类科目的期初余额常为空，从「本年累计/发生额」列提取
    if (isProfitLossCode(code) && debit === 0 && credit === 0) {
      if (ytdDebitKey) debit = parseNumber(row[ytdDebitKey])
      if (ytdCreditKey) credit = parseNumber(row[ytdCreditKey])
    }
    return { debit, credit }
  }

  const round2 = (n: number) => Math.round(n * 100) / 100

  /**
   * 单行的年初（1 月 1 日）余额。损益科目年初恒为 0（年初还没结转），跳过。
   *
   * 优先文件「年初余额」列；没有就用 期末净额 − 本年累计净额 推算——这正是科目
   * 余额表的恒等式：期末 = 年初 + 本年累计。两个来源都没有时返回 null（unknown），
   * 调用方据此判定「年初数未知」，绝不能用期初余额顶替：年中建账时期初是建账
   * 前一月末的数，不是 1 月 1 日。
   */
  function rowYearStart(row: Record<string, unknown>, code: string): { debit: number; credit: number } | null {
    if (isProfitLossCode(code)) return { debit: 0, credit: 0 }
    let debit = 0
    let credit = 0
    if (yearStartDebitKey || yearStartCreditKey) {
      debit = yearStartDebitKey ? parseNumber(row[yearStartDebitKey]) : 0
      credit = yearStartCreditKey ? parseNumber(row[yearStartCreditKey]) : 0
    } else if (ytdDebitKey || ytdCreditKey) {
      // 非损益科目：rowDebitCredit 返回的就是期末借贷
      const ending = rowDebitCredit(row, code)
      const ytdDebit = ytdDebitKey ? parseNumber(row[ytdDebitKey]) : 0
      const ytdCredit = ytdCreditKey ? parseNumber(row[ytdCreditKey]) : 0
      debit = endingIsYearStartColumn ? ending.debit : ending.debit - ytdDebit
      credit = endingIsYearStartColumn ? ending.credit : ending.credit - ytdCredit
    } else {
      return null
    }
    const net = round2(debit - credit)
    return net >= 0 ? { debit: net, credit: 0 } : { debit: 0, credit: -net }
  }

  /**
   * 原表快照金额：直接读源列，不做「借贷冲抵」「损益优先累计」等入账口径处理。
   * 某一组列不存在时给 null，界面显示「—」——不能用 0 冒充「原表没有这列」。
   */
  function previewAmounts(row: Record<string, unknown>, code: string) {
    let endingDebit: number | null = null
    let endingCredit: number | null = null
    if (debitKey || creditKey) {
      endingDebit = debitKey ? parseNumber(row[debitKey]) : 0
      endingCredit = creditKey ? parseNumber(row[creditKey]) : 0
    } else if (balanceKey && directionKey) {
      const dir = String(row[directionKey] ?? '').trim()
      const bal = parseNumber(row[balanceKey])
      endingDebit = dir.includes('借') ? bal : 0
      endingCredit = dir.includes('贷') ? bal : 0
    }
    const hasYtd = Boolean(ytdDebitKey || ytdCreditKey)
    const yearStart = isProfitLossCode(code) ? null : rowYearStart(row, code)
    return {
      year_start_debit: yearStart ? yearStart.debit : null,
      year_start_credit: yearStart ? yearStart.credit : null,
      ytd_debit: hasYtd ? (ytdDebitKey ? parseNumber(row[ytdDebitKey]) : 0) : null,
      ytd_credit: hasYtd ? (ytdCreditKey ? parseNumber(row[ytdCreditKey]) : 0) : null,
      ending_debit: endingDebit,
      ending_credit: endingCredit,
    }
  }

  const previewRows: TrialBalanceRow[] = []

  function addPreviewRow(
    row: Record<string, unknown>,
    rawCode: string,
    rawName: string,
    rawPartner: string,
    status: TrialBalanceRowStatus,
    target?: { account_code: string; account_name?: string },
    note = '',
  ) {
    previewRows.push({
      row_no: previewRows.length + 1,
      original_code: rawCode,
      original_name: rawName,
      partner_name: rawPartner,
      ...previewAmounts(row, rawCode),
      target_code: target?.account_code || '',
      target_name: target?.account_name || '',
      status,
      note,
    })
  }

  const amountByCode = new Map<string, number>()
  // 净值（借 − 贷）：判断「上级合计行是否是子级的纯汇总」必须用净值。
  // 用发生额毛值会误判——2202 父级期初贷 4469 是净值，子行里有借有贷，
  // 毛值相加是 22574.32 对不上，会错判成「不平」而把父行和子行同时保留（双计）。
  const netByCode = new Map<string, number>()
  for (let i = 0; i < rows.length; i++) {
    const code = rowCodes[i]
    if (!code) continue
    const { debit, credit } = rowDebitCredit(rows[i], code)
    amountByCode.set(code, (amountByCode.get(code) || 0) + Math.abs(debit) + Math.abs(credit))
    netByCode.set(code, Math.round(((netByCode.get(code) || 0) + debit - credit) * 100) / 100)
  }

  const SEMANTIC_1221_RULES: Record<string, RegExp> = {
    '122101': /社保|社会保险|五险|公积金|代扣|代缴/,
    '122102': /股东|法人|老板|实控/,
    '122103': /员工|职员|备用金|报销|借款/,
  }

  function isSemantic1221Collision(rawName: string, targetCode: string): boolean {
    const rule = SEMANTIC_1221_RULES[targetCode]
    if (!rule) return false
    const name = rawName.trim()
    if (!name) return false
    const targetName = codeMap.get(targetCode)?.account_name || ''
    if (targetName && (targetName === name || targetName.includes(name) || name.includes(targetName))) {
      return false
    }
    return !rule.test(name)
  }

  function matchesSystem(code: string, name: string): boolean {
    if (!code && !name) return false
    const mapped = mapping?.[code] || mapping?.[name]
    if (mapped && codeMap.has(mapped)) return true
    const cleanCode = code.replace(/[.\-_]/g, '')
    const codeTarget = code ? (codeMap.get(code) || codeMap.get(cleanCode)) : undefined
    if (codeTarget && !isSemantic1221Collision(name, codeTarget.account_code)) return true
    const prefixCode = code.includes('.') ? code.split('.')[0] : code.includes('-') ? code.split('-')[0] : ''
    const prefixTarget = prefixCode ? codeMap.get(prefixCode) : undefined
    if (prefixTarget && !isSemantic1221Collision(name, prefixTarget.account_code)) return true
    if (name && nameMap.has(name)) return true
    if (findUniqueFamilyLeafMatch(code, name)) return true
    return false
  }

  /** 文件内是否存在以 code 为前缀的更长科目编码（即 code 是文件内的上级科目） */
  function hasFileChildren(code: string): boolean {
    if (!code) return false
    return rowCodes.some(c => c.length > code.length && c.startsWith(code))
  }

  /** code 的最长真前缀若存在于文件编码中，返回该上级编码 */
  function longestFileParent(code: string): string {
    for (let i = code.length - 1; i >= 1; i--) {
      const p = code.slice(0, i)
      if (fileCodeSet.has(p)) return p
    }
    return ''
  }

  // 上级科目是否因「存在匹配系统科目的下级」而让位（保留更细的下级层级）
  const parentYieldsToChildren = new Set<string>()
  const nameByCode = new Map<string, string>()
  rowCodes.forEach((c, i) => {
    if (c && !nameByCode.has(c)) nameByCode.set(c, rowNames[i])
  })
  for (const code of fileCodeSet) {
    if (!hasFileChildren(code)) continue
    const anyChildMatches = rowCodes.some(
      (c, i) => c.length > code.length && c.startsWith(code) && matchesSystem(c, rowNames[i]),
    )
    if (anyChildMatches) parentYieldsToChildren.add(code)
  }

  // 规则一补：往来科目（1122/2202 等）的上级合计行，若其文件内子级行的**净额之和**
  // 恰等于上级净额，则上级让位、保留子级——单位名只挂在子级行上，不让位就会把
  // 「欠谁钱」整段丢掉（只剩一个「未指定往来单位」的大组）。
  // 只在等式成立时才让位，金额因此不重不漏；对不上说明文件层级本身不平，
  // 仍按原规则保留上级聚合行（并由后面的对账告警兜住）。
  for (const code of fileCodeSet) {
    if (parentYieldsToChildren.has(code)) continue
    if (!isPartnerAccountCode(code)) continue
    if (!hasFileChildren(code)) continue
    const parentNet = netByCode.get(code) || 0
    const childNet = Math.round(
      rowCodes.reduce((sum, c) => {
        if (c.length <= code.length || !c.startsWith(code)) return sum
        return sum + (netByCode.get(c) || 0)
      }, 0) * 100,
    ) / 100
    if (Math.abs(parentNet - childNet) < 0.005) {
      parentYieldsToChildren.add(code)
    }
  }

  // 规则三：上级自身匹配不上系统、下级也没有能匹配系统的——若下级带非零金额，
  // 跳过上级聚合行、保留下级明细行进映射列表（下级逐个映射无损；把聚合映射到
  // 任何单一子级都失真）。下级全为零时聚合是唯一载体，保留上级。
  const skipUnmatchableParent = new Set<string>()
  for (const code of fileCodeSet) {
    if (parentYieldsToChildren.has(code)) continue // 规则一已让位
    if (matchesSystem(code, nameByCode.get(code) || '')) continue // 规则二：自身可匹配，保留
    if (!hasFileChildren(code)) continue
    const hasNonzeroChild = rowCodes.some(
      (c) => c.length > code.length && c.startsWith(code) && (amountByCode.get(c) || 0) > 0,
    )
    if (hasNonzeroChild) skipUnmatchableParent.add(code)
  }

  const isSkippedParent = (code: string) =>
    parentYieldsToChildren.has(code) || skipUnmatchableParent.has(code)

  /** 该行编码的某条上级链路仍保留合计行时，本行金额已含于上级，应跳过 */
  function isCoveredByKeptAncestor(code: string): boolean {
    // 往来科目的子级行带单位名，是「欠谁钱」的唯一来源，不能被上级合计行覆盖掉。
    // 这类行的金额由「子级之和 == 上级才让位」的等式保证不重复计入。
    if (isPartnerAccountCode(code)) return false
    let cur = code
    while (cur) {
      const parent = longestFileParent(cur)
      if (!parent) return false
      if (!isSkippedParent(parent)) return true // 该上级保留合计行
      cur = parent // 上级已被跳过（让位/由更细层级承载），继续向上检查
    }
    return false
  }

  let skippedRollupRowCount = 0
  /** 收到过「上级合计行」金额的系统科目：只有这些科目才需要和客商行对账 */
  const rollupCodes = new Set<string>()
  // 年初余额按「科目 + 客商」累计，与期末金额同一套去重口径：
  // 合计行被判为纯汇总清零时，它的年初贡献也一并清零（见下方对账式丢弃）。
  const yearStartNet = new Map<string, number>()
  let yearStartDerivable = false

  const resultMap = new Map<string, MatchedOpeningItem>()
  for (const acc of allAccounts) {
    resultMap.set(acc.account_code, {
      account_code: acc.account_code,
      account_name: acc.account_name || acc.account_code,
      debit_balance: 0,
      credit_balance: 0,
      partner_name: '',
      matched: false,
      is_expense_revenue: isProfitLossCode(acc.account_code),
    })
  }

  let matchedCount = 0
  let unmatchedCount = 0
  const unmatchedRows: UnmatchedOpeningRow[] = []

  for (const row of rows) {
    const rawCode = codeKey ? String(row[codeKey] ?? '').trim() : ''
    const rawName = nameKey ? String(row[nameKey] ?? '').trim() : ''
    let rawPartner = partnerKey ? String(row[partnerKey] ?? '').trim() : ''
    if (!rawPartner) {
      for (const k of Object.keys(row)) {
        if (PARTNER_ALIASES.some(alias => k.includes(alias))) {
          const v = String(row[k] ?? '').trim()
          if (v) {
            rawPartner = v
            break
          }
        }
      }
    }
    // 无独立客商列时（第三方科目余额表通常没有），从子级科目名切出单位名（兼容带分隔符与纯末级单位名）
    if (!rawPartner && isPartnerAccountCode(rawCode)) {
      rawPartner = partnerFromAccountName(rawName, { isSubAccount: rawCode.length > 4 })
    }

    // 过滤掉总计行/空行
    if (rawCode.includes('合计') || rawName.includes('合计') || rawName.includes('总计')) {
      addPreviewRow(row, rawCode, rawName, rawPartner, 'skipped_total', undefined, '原表合计/总计行，不入账')
      continue
    }
    if (!rawCode && !rawName) continue

    // 文件内层级去重：见上方「父子科目层级去重」说明
    if (rawCode && parentYieldsToChildren.has(rawCode)) {
      addPreviewRow(row, rawCode, rawName, rawPartner, 'skipped_rollup', undefined, '上级合计行让位给下级明细')
      continue // 上级合计行已让位给匹配系统科目的下级明细
    }
    if (rawCode && isCoveredByKeptAncestor(rawCode)) {
      skippedRollupRowCount++ // 下级明细金额已含于保留的上级合计行
      addPreviewRow(row, rawCode, rawName, rawPartner, 'skipped_rollup', undefined, '金额已含在保留的上级合计行')
      continue
    }
    if (rawCode && skipUnmatchableParent.has(rawCode)) {
      skippedRollupRowCount++ // 上级无法匹配系统科目，由其下级明细行进映射列表
      addPreviewRow(row, rawCode, rawName, rawPartner, 'skipped_rollup', undefined, '上级行无法匹配，改由下级明细行映射')
      continue
    }

    // 计算借贷数值：优先取借贷分列，单列金额+方向、损益累计列为备选口径
    let { debit, credit } = rowDebitCredit(row, rawCode)

    // 冲抵同一科目同时填写借贷或含负数余额的情况（如红字/反方向余额写为负数）：
    // 损益科目保留借贷两侧的累计发生额，不冲抵。
    if (!isProfitLossCode(rawCode) && (debit < 0 || credit < 0 || (debit > 0 && credit > 0))) {
      const net = round2(debit - credit)
      if (net >= 0) {
        debit = net
        credit = 0
      } else {
        debit = 0
        credit = -net
      }
    }

    const yearStart = rowYearStart(row, rawCode)
    const yearStartEmpty = !yearStart || (yearStart.debit === 0 && yearStart.credit === 0)
    // 期末已清零的科目仍可能有年初余额（年内收清的应收、付清的应付）：这类行
    // 期末金额为 0，但年初数不能跟着丢，否则报表年初列两侧对不平。
    if (debit === 0 && credit === 0 && yearStartEmpty) {
      addPreviewRow(row, rawCode, rawName, rawPartner, 'skipped_zero', undefined, '期末余额与年初余额均为 0')
      continue
    }

    // 匹配系统科目（映射优先 -> 精准 -> 清洗 -> 前缀 -> 撞码时同名优先 -> 1221 撞人名防护 -> 往来子码回退 -> 中文名称）
    const mappedCode = mapping?.[rawCode] || mapping?.[rawName]
    let target = mappedCode ? codeMap.get(mappedCode) : undefined
    if (!target) {
      const cleanCode = rawCode.replace(/[.\-_]/g, '')
      const prefixCode = rawCode.includes('.') ? rawCode.split('.')[0] : rawCode.includes('-') ? rawCode.split('-')[0] : ''
      target = codeMap.get(rawCode) || codeMap.get(cleanCode)
      if (!target && prefixCode) {
        target = codeMap.get(prefixCode)
      }
      // 旧账套的科目码可能与本系统撞码：源表 2221021 是「应交个人所得税」，
      // 本系统 2221021 却是「待转销项税额」（同名科目在 2221012）。同码但名称
      // 对不上时，同族的精确同名科目比科目码更可信。限定同族（前 4 位）是为了
      // 避免把「销售费用-办公费」按重名改到「管理费用-办公费」。
      if (target && rawName) {
        const targetName = target.account_name || ''
        const nameConflicts = targetName && targetName !== rawName
          && !targetName.includes(rawName) && !rawName.includes(targetName)
        const sameName = nameMap.get(rawName)
        if (nameConflicts && sameName && sameName.account_code !== target.account_code
          && sameName.account_code.slice(0, 4) === target.account_code.slice(0, 4)) {
          target = sameName
        }
      }
      // 1221* 序号子码撞人名/具体往来单位时，拒绝按编码硬映成社保/股东/员工往来容器
      let semantic1221Blocked = false
      if (target && isSemantic1221Collision(rawName, target.account_code)) {
        target = undefined
        semantic1221Blocked = true
      }
      // 往来科目子码回退到 4 位父科目：第三方导出的是 1122001（单位名在科目名里），
      // 本系统只有一级 1122。单位身份由客商承载，科目落回 1122——
      // 这正是不建二级科目也能按单位出账龄的落点。
      if (!semantic1221Blocked && !target && isPartnerAccountCode(rawCode) && rawCode.length > 4) {
        target = codeMap.get(rawCode.slice(0, 4))
      }
      if (!semantic1221Blocked && !target && rawName) {
        target = nameMap.get(rawName)
      }
      if (!semantic1221Blocked && !target) {
        target = findUniqueFamilyLeafMatch(rawCode, rawName)
      }
    }

    // 第三方余额表常把第三方支付钱包余额（如「支付宝账户」「微信支付」）编在 1122/1221 往来科目下；
    // 期初导入不静默跨一级改科目以保证与原表一致，但温和提醒建账后调入 1012 其他货币资金。
    if (
      target
      && (debit !== 0 || credit !== 0)
      && (target.account_code.startsWith('1122') || target.account_code.startsWith('1221'))
      && /支付宝|微信支付|微信商户|财付通/.test(rawName)
      && !/手续费/.test(rawName)
    ) {
      warnings.push(
        `原表科目 [${rawCode || '-'}] ${rawName} 当前归入 ${target.account_code}（${target.account_name || '往来科目'}）；若属公司平台资金余额，建议建账后在当期调整至 1012 其他货币资金（如 1012002 支付宝待结算 / 1012001 微信支付待结算）`,
      )
    }

    // 第三方余额表常将银行利息收入记在「财务费用-利息」借方红字（如 560302 利息 借 -13.78）；
    // 即使旧映射指向了 5603001/5603，也应自动落点到 5603005 财务费用-利息收入，避免被误算成利息费用。
    if (
      target
      && target.account_code.startsWith('5603')
      && target.account_code !== '5603005'
      && debit < 0
      && (target.account_code === '5603001' || target.account_code === '5603' || rawName.includes('利息'))
    ) {
      const interestIncomeAcc = codeMap.get('5603005')
      if (interestIncomeAcc) {
        target = interestIncomeAcc
        warnings.push(
          `原表科目 [${rawCode || '-'}] ${rawName || '-'} 本年累计借方为红字负数（${debit}），已按利息收入自动落点至 5603005（${interestIncomeAcc.account_name || '财务费用-利息收入'}）`,
        )
      }
    }

    if (target) {
      // 按「科目 + 客商」拆行：同一科目下多个往来单位各自成行，账龄才能按单位分开。
      // 不挂客商的行仍归并到该科目的无客商行（沿用原有单行语义）。
      const existing = resultMap.get(target.account_code)!
      const partnerName = rawPartner || ''
      if (yearStart) {
        // 损益科目恒为 0，不能拿它证明「年初数可推算」
        if (!isProfitLossCode(rawCode)) yearStartDerivable = true
        const key = `${target.account_code}\u0000${partnerName}`
        yearStartNet.set(
          key,
          round2((yearStartNet.get(key) || 0) + yearStart.debit - yearStart.credit),
        )
      }
      if (!partnerName) {
        existing.debit_balance = Math.round((existing.debit_balance + debit) * 100) / 100
        existing.credit_balance = Math.round((existing.credit_balance + credit) * 100) / 100
        existing.matched = true
        existing.originalCode = rawCode
        existing.originalName = rawName
        // 只有「本身还有下级」的合计行才需要和客商行对账；纯明细行（如 2241 下
        // 不挂单位的公积金）金额本来就该和客商行共存，拿来比较只会误报。
        if (hasFileChildren(rawCode)) rollupCodes.add(target.account_code)
      } else {
        const partnerKeyOfRow = `${target.account_code}\u0000${partnerName}`
        const samePartner = resultMap.get(partnerKeyOfRow)
        if (samePartner) {
          samePartner.debit_balance = Math.round((samePartner.debit_balance + debit) * 100) / 100
          samePartner.credit_balance = Math.round((samePartner.credit_balance + credit) * 100) / 100
          samePartner.matched = true
          samePartner.originalCode = rawCode
          samePartner.originalName = rawName
        } else {
          const row: MatchedOpeningItem = {
            account_code: target.account_code,
            account_name: target.account_name || target.account_code,
            debit_balance: debit,
            credit_balance: credit,
            partner_name: partnerName,
            matched: true,
            is_expense_revenue: isProfitLossCode(target.account_code),
            originalCode: rawCode,
            originalName: rawName,
          }
          resultMap.set(partnerKeyOfRow, row)
        }
        existing.matched = true
      }
      matchedCount++
      addPreviewRow(row, rawCode, rawName, rawPartner, 'matched', target)
    } else {
      unmatchedCount++
      warnings.push(`未匹配到系统科目：[${rawCode || '-'}] ${rawName || '-'} (借: ${debit}, 贷: ${credit})`)
      addPreviewRow(row, rawCode, rawName, rawPartner, 'unmatched', undefined, '未匹配到系统科目，需手工映射')
      unmatchedRows.push({
        originalCode: rawCode,
        originalName: rawName,
        debit,
        credit,
        affects_balance: !isProfitLossCode(rawCode),
      })
    }
  }

  if (skippedRollupRowCount > 0) {
    warnings.push(`已跳过 ${skippedRollupRowCount} 行冗余层级科目行：同组科目的上级合计与下级明细只入账一次，防止重复入账`)
  }

  const allItems = Array.from(resultMap.values())

  // 对账式丢弃：往来科目若既留下了「无客商合计行」又拆出了带客商的子行，
  // 且两者**净额**相等，说明合计行是子行的纯汇总（冗余），丢掉它避免重复计入；
  // 不相等则保留合计行并告警——宁可在界面上多一行让用户看见，也不能静默丢钱。
  for (const item of allItems) {
    if (item.partner_name) continue
    if (item.debit_balance === 0 && item.credit_balance === 0) continue
    if (!rollupCodes.has(item.account_code)) continue // 只剩明细行，没有汇总可对账
    const partnerRows = allItems.filter(
      i => i.partner_name && i.account_code === item.account_code,
    )
    if (partnerRows.length === 0) continue
    const parentNet = Math.round((item.debit_balance - item.credit_balance) * 100) / 100
    const partnerNet = Math.round(
      partnerRows.reduce((s, i) => s + (i.debit_balance || 0) - (i.credit_balance || 0), 0) * 100,
    ) / 100
    if (Math.abs(parentNet - partnerNet) < 0.005) {
      item.debit_balance = 0
      item.credit_balance = 0
      yearStartNet.delete(`${item.account_code}\u0000`)
      item.warning = '上级合计行已由带往来单位的明细行承载，本行不计入'
      for (const preview of previewRows) {
        if (
          preview.target_code === item.account_code
          && preview.status === 'matched'
          && !preview.partner_name
        ) {
          preview.status = 'skipped_partner_rollup'
          preview.note = '往来合计行已由带客商明细承载，本行不计入'
        }
      }
    } else {
      warnings.push(
        `科目 ${item.account_code} 的合计行金额与往来单位明细行之和不一致，已同时保留，请核对`,
      )
    }
  }

  const items = allItems.filter(i => !i.is_expense_revenue)
  const ytdItems = allItems.filter(i => i.is_expense_revenue)

  // 多行归并到同一资产负债科目（或同一客商）后若同时出现借贷余额（或含负数），
  // 按净额归正到单边非负，避免主表同行双边填数触发后端 OPENING_SIDE_CONFLICT。
  for (const item of items) {
    if (
      item.debit_balance < 0
      || item.credit_balance < 0
      || (item.debit_balance > 0 && item.credit_balance > 0)
    ) {
      const net = round2(item.debit_balance - item.credit_balance)
      item.debit_balance = net > 0 ? net : 0
      item.credit_balance = net < 0 ? -net : 0
    }
  }

  // 损益本年累计发生额：部分财务软件将利息收入等冲减项记为「借方负数」（红字），
  // 需翻转为对向正数（借方 -x → 贷方 +x）；若双边均非负则保留原发生额不合并。
  for (const item of ytdItems) {
    if (item.debit_balance < 0 || item.credit_balance < 0) {
      const rawDebit = item.debit_balance
      const rawCredit = item.credit_balance
      item.debit_balance = round2((rawDebit > 0 ? rawDebit : 0) + (rawCredit < 0 ? -rawCredit : 0))
      item.credit_balance = round2((rawCredit > 0 ? rawCredit : 0) + (rawDebit < 0 ? -rawDebit : 0))
      const label = item.account_name ? `${item.account_code}（${item.account_name}）` : item.account_code
      if (rawDebit < 0 && rawCredit < 0 && !item.account_code.startsWith('5603005')) {
        warnings.push(
          `损益科目 ${label} 本年累计借贷双边均为红字负数（借 ${rawDebit} / 贷 ${rawCredit}），已转为正数（借 ${item.debit_balance} / 贷 ${item.credit_balance}），请核对是否应改落至贷方冲减或收入类科目`,
        )
      } else {
        warnings.push(
          `损益科目 ${label} 本年累计存在红字负数（借 ${rawDebit} / 贷 ${rawCredit}），已自动转为对向正数（借 ${item.debit_balance} / 贷 ${item.credit_balance}）`,
        )
      }
    }
  }

  // 年初余额（只给报表「年初余额」列用，不进凭证）：按科目汇总，与期末同一套
  // 去重口径；合计行被清零的科目只保留客商行那部分。
  const yearStartItems: YearStartBalanceItem[] = []
  if (yearStartDerivable) {
    for (const [key, net] of yearStartNet) {
      if (Math.abs(net) < 0.005) continue
      const [code, partnerName] = key.split('\u0000')
      yearStartItems.push({
        account_code: code,
        account_name: resultMap.get(code)?.account_name || code,
        ...(partnerName ? { partner_name: partnerName } : {}),
        debit_balance: net > 0 ? net : 0,
        credit_balance: net < 0 ? -net : 0,
      })
    }
    yearStartItems.sort((a, b) =>
      a.account_code.localeCompare(b.account_code)
      || (a.partner_name || '').localeCompare(b.partner_name || ''))
  } else if (items.some(i => i.debit_balance !== 0 || i.credit_balance !== 0)) {
    warnings.push('文件里没有「年初余额」或「本年累计发生额」列，推不出年初数；报表「年初余额」列将留空')
  }

  // 仅资产负债科目核算期初借贷平衡
  const totalDebit = Math.round(items.reduce((s, i) => s + (i.debit_balance || 0), 0) * 100) / 100
  const totalCredit = Math.round(items.reduce((s, i) => s + (i.credit_balance || 0), 0) * 100) / 100
  const difference = Math.round(Math.abs(totalDebit - totalCredit) * 100) / 100
  const isBalanced = difference === 0 && totalDebit > 0

  // 从旧代账余额表的 1002* 末级子行提取对公银行账户档案（仅作建账辅助，不改变 1002 总账入账口径）。
  // 例：1002001 银行存款-招商银行5719 (50,000)、1002002 银行存款-工商银行8831 (30,000)。
  const bankSubCodes = Array.from(fileCodeSet).filter(c => c.length > 4 && c.startsWith('1002'))
  const leafBankSubCodes = bankSubCodes.filter(
    c => !bankSubCodes.some(other => other.length > c.length && other.startsWith(c)),
  )
  const detectedBankAccounts: DetectedBankAccount[] = []
  const seenBankNames = new Set<string>()
  for (let i = 0; i < rows.length; i++) {
    const rawCode = rowCodes[i]
    if (!rawCode || !leafBankSubCodes.includes(rawCode)) continue
    const { debit, credit } = rowDebitCredit(rows[i], rawCode)
    const net = round2(debit - credit)
    if (debit === 0 && credit === 0) continue
    const parsed = parseBankAccountLabel(rowNames[i] || rawCode)
    if (!parsed.name || parsed.name === '银行存款' || seenBankNames.has(parsed.name)) continue
    seenBankNames.add(parsed.name)
    detectedBankAccounts.push({
      name: parsed.name,
      bank_name: parsed.bank_name,
      account_no: parsed.account_no,
      account_type: parsed.is_basic_hint ? 'basic' : 'general',
      opening_balance: net,
      original_code: rawCode,
    })
  }
  if (detectedBankAccounts.length > 0 && !detectedBankAccounts.some(a => a.account_type === 'basic')) {
    detectedBankAccounts[0].account_type = 'basic'
  }

  return {
    items,
    ytdItems,
    fixedAssets: [],
    totalDebit,
    totalCredit,
    difference,
    isBalanced,
    matchedCount,
    unmatchedCount,
    warnings,
    unmatchedRows,
    rawRows: rows,
    yearStartItems: yearStartDerivable ? yearStartItems : undefined,
    yearStartSource: yearStartDerivable
      ? (yearStartDebitKey || yearStartCreditKey ? 'explicit' : 'derived')
      : null,
    previewRows,
    columns,
    ...(detectedBankAccounts.length > 0 ? { detectedBankAccounts } : {}),
  }
}

export interface YtdProfitConsistencyResult {
  hasYtd: boolean
  ytdGrossNetProfit: number
  opening3103Net: number
  ytdUnclosedPlug: number
  effective3103Net: number
  diff: number
  consistent: boolean
}

const YTD_REVENUE_PREFIXES = ['5001', '5051', '5111', '5301']
const YTD_CONTRA_EXPENSE_PREFIXES = ['5603005']

/**
 * 核对「损益本年累计净利润」与「期初本年利润 3103」是否同源一致（分口径整数运算）。
 * 与后端 `_ytd_profit_consistency` 及 `tax_filing_export_service._profit_items_gross` 完全同口径。
 */
export function checkYtdProfitConsistency(
  balanceItems: Array<{ account_code: string; debit_balance?: number | string; credit_balance?: number | string }>,
  ytdItems: Array<{ account_code: string; debit_balance?: number | string; credit_balance?: number | string }>,
): YtdProfitConsistencyResult {
  const toCents = (v: unknown) => Math.round((Number(v) || 0) * 100)
  const fromCents = (c: number) => Math.round(c) / 100

  let hasYtd = false
  let sumYtdDebitCents = 0
  let sumYtdCreditCents = 0
  let ytdGrossNetCents = 0

  for (const yi of ytdItems || []) {
    const code = String(yi.account_code || '').trim()
    if (!code || code === '3103' || code === '3104006') continue
    const d = toCents(yi.debit_balance)
    const c = toCents(yi.credit_balance)
    if (d === 0 && c === 0) continue
    hasYtd = true
    sumYtdDebitCents += d
    sumYtdCreditCents += c
    if (
      YTD_REVENUE_PREFIXES.some(p => code.startsWith(p))
      || YTD_CONTRA_EXPENSE_PREFIXES.some(p => code.startsWith(p))
    ) {
      ytdGrossNetCents += c
    } else {
      ytdGrossNetCents -= d
    }
  }

  let opening3103NetCents = 0
  for (const item of balanceItems || []) {
    if (String(item.account_code || '').trim() !== '3103') continue
    opening3103NetCents += toCents(item.credit_balance) - toCents(item.debit_balance)
  }

  const ytdUnclosedPlugCents = sumYtdCreditCents - sumYtdDebitCents
  const effective3103NetCents = opening3103NetCents + ytdUnclosedPlugCents
  const diffCents = ytdGrossNetCents - effective3103NetCents
  return {
    hasYtd,
    ytdGrossNetProfit: fromCents(ytdGrossNetCents),
    opening3103Net: fromCents(opening3103NetCents),
    ytdUnclosedPlug: fromCents(ytdUnclosedPlugCents),
    effective3103Net: fromCents(effective3103NetCents),
    diff: fromCents(diffCents),
    consistent: !hasYtd || Math.abs(diffCents) <= 1,
  }
}

/**
 * 旧软件科目 → 本系统科目的名称关键词映射建议。
 *
 * 只做「预填」不做决定：建议值写进映射下拉由用户确认（PRODUCT.md 确认权）。
 * 解析按「系统科目名」而非科目码——科目表调整后规则自动跟随，不用改代码。
 * 命中不了标准名的返回 undefined，留给用户手选。
 */
export function suggestMappingTarget(
  sourceCode: string,
  sourceName: string,
  allAccounts: { account_code: string; account_name?: string }[],
  direction?: 'debit' | 'credit',
): string | undefined {
  const code = sourceCode.trim()
  const name = sourceName.trim()
  if (!name && !code) return undefined

  // 同名叶子分布在多个科目家族（如「单位社保」同时存在于 221102 与 5602016），
  // 按来源编码前缀或名称特征推断家族前缀，严禁跨家族错映（如把 560201 工资映到负债 221101）
  const familyNamePrefix = (() => {
    if (code.startsWith('2211')) return '应付职工薪酬-'
    if (/^(50|51|53|54|56|57|58|4301)/.test(code)) return '管理费用-'
    if (code.startsWith('2221')) return '应交'
    return ''
  })()

  const findInFamily = (familyCode: string, tokens: string[]): string | undefined => {
    const scoped = allAccounts.filter(a => a.account_code.startsWith(familyCode))
    if (scoped.length === 0) return undefined
    for (const token of tokens) {
      const exact = scoped.find(
        a => (a.account_name || '') === token || (a.account_name || '').endsWith(`-${token}`),
      )
      if (exact) return exact.account_code
      const partial = scoped.find(a => (a.account_name || '').includes(token))
      if (partial) return partial.account_code
    }
    return undefined
  }

  const findByNameToken = (token: string): string | undefined => {
    const hits = allAccounts.filter(a => (a.account_name || '').includes(token))
    if (hits.length === 0) return undefined
    if (hits.length === 1) return hits[0].account_code
    // 多候选时：精确同名 > 家族前缀 > 首个（子串命中可能带出「待转销项税额」
    // 这类近名叶子，精确同名必须优先）
    const exact = hits.find(a => (a.account_name || '') === token)
    if (exact) return exact.account_code
    const scoped = familyNamePrefix
      ? hits.find(a => (a.account_name || '').startsWith(familyNamePrefix))
      : undefined
    return (scoped || hits[0]).account_code
  }

  // 银行存款二级子户（如 1002001 招行、1002002 工行）：总账汇总映射至 1002，明细户由 detectedBankAccounts 建档
  if (code.replace(/[.\-_]/g, '').startsWith('1002') && allAccounts.some(a => a.account_code === '1002')) {
    return '1002'
  }

  // 增值税明细：名称带方向线索优先，其次按余额方向语义（借=进项 / 贷=销项）
  if (/进项/.test(name) && !/(转出|待抵扣|待认证|留抵)/.test(name)) return findByNameToken('进项税额')
  if (/销项/.test(name) && !/待转/.test(name)) return findByNameToken('销项税额')
  if (/增值税/.test(name)) {
    if (direction === 'debit') return findByNameToken('进项税额')
    if (direction === 'credit') return findByNameToken('销项税额')
    return undefined // 无方向线索，不猜
  }

  if (/所得税/.test(name)) return findByNameToken('应交所得税')
  if (/城市维护建设税|城建税/.test(name)) return findByNameToken('城市维护建设税')
  if (/教育费附加/.test(name)) return findByNameToken('教育费附加')
  if (/印花税/.test(name)) return findByNameToken('印花税')
  if (/房产税/.test(name)) return findByNameToken('应交房产税')
  if (/个人所得税/.test(name)) return findByNameToken('个人所得税')
  // 「营业外收入-其他」这类杂项收入在标准科目表里没有对应叶子（5301001～5301004
  // 都是具名项），兜底到一级 5301；不兜底会作为未匹配损益行被静默丢掉。
  if (/营业外收入/.test(name) && /其他/.test(name)) return findByNameToken('营业外收入')

  // ── 损益类高频二级科目按家族隔离匹配 ────────────────────────────────────
  if (code.startsWith('5603') || /财务费用/.test(name)) {
    if (/利息收入/.test(name)) return findInFamily('5603', ['利息收入'])
    if (/利息费用|利息支出/.test(name)) return findInFamily('5603', ['利息费用'])
    if (/利息/.test(name)) {
      if (direction === 'credit') return findInFamily('5603', ['利息收入'])
      if (direction === 'debit') return findInFamily('5603', ['利息费用'])
      return undefined
    }
    if (/手续费|网银|短信|年费|工本费|账户管理|提现/.test(name)) {
      return findInFamily('5603', ['手续费'])
    }
    if (/汇兑/.test(name)) return findInFamily('5603', ['汇兑损益'])
    if (/折扣/.test(name)) return findInFamily('5603', ['现金折扣'])
  }

  if (code.startsWith('5601') || /销售费用/.test(name)) {
    if (/工资|薪酬|薪资|奖金|提成|津贴/.test(name)) return findInFamily('5601', ['销售人员职工薪酬', '职工薪酬'])
    if (/招待|餐饮|礼品/.test(name)) return findInFamily('5601', ['业务招待费'])
    if (/修理|维修/.test(name)) return findInFamily('5601', ['商品维修费', '修理费'])
    if (/办公|快递|邮电|通讯|网费|话费/.test(name)) return findInFamily('5601', ['办公费'])
    if (/水电|物业/.test(name)) return findInFamily('5601', ['水电费'])
    if (/差旅|交通|打车|机票|高铁|住宿|油费|停车/.test(name)) return findInFamily('5601', ['差旅费'])
    if (/折旧/.test(name)) return findInFamily('5601', ['折旧费'])
    if (/摊销/.test(name)) return findInFamily('5601', ['摊销费'])
    if (/展览|展会/.test(name)) return findInFamily('5601', ['展览费'])
    if (/运输|运费|物流/.test(name)) return findInFamily('5601', ['运输费'])
    if (/装卸/.test(name)) return findInFamily('5601', ['装卸费'])
    if (/包装/.test(name)) return findInFamily('5601', ['包装费'])
    if (/保险/.test(name)) return findInFamily('5601', ['保险费'])
    if (/宣传/.test(name)) return findInFamily('5601', ['业务宣传费'])
    if (/广告|推广|投流|营销/.test(name)) return findInFamily('5601', ['广告费'])
  }

  if (code.startsWith('5602') || /管理费用/.test(name)) {
    if (/工资|薪酬|薪资|奖金|津贴|补贴|绩效|提成/.test(name)) {
      return findInFamily('5602', ['管理人员职工薪酬', '职工薪酬'])
    }
    if (/社保|社会保险|五险|养老|医疗|工伤|失业|生育/.test(name)) {
      return findInFamily('5602', ['单位社保'])
    }
    if (/公积金/.test(name)) return findInFamily('5602', ['住房公积金'])
    if (/福利|团建|体检|餐补/.test(name)) return findInFamily('5602', ['职工福利费', '福利费'])
    if (/招待|餐饮|礼品|应酬/.test(name)) return findInFamily('5602', ['业务招待费'])
    if (/修理|维修|维护/.test(name)) return findInFamily('5602', ['修理费'])
    if (/技术服务|信息技术|信息系统|软件|云服务|服务器|域名|saas/i.test(name)) {
      return findInFamily('5602', ['信息技术服务费'])
    }
    if (/平台提现手续费|提现手续费|支付手续费|通道手续费|银行手续费|手续费/.test(name)) {
      return findInFamily('5603', ['手续费']) ?? findInFamily('5602', ['管理费用-其他', '其他'])
    }
    if (/办公|文具|耗材|打印|快递|邮电|邮寄|通讯|电话|宽带|网费|话费/.test(name)) {
      return findInFamily('5602', ['办公费'])
    }
    if (/水电|物业|电费|水费|取暖|燃气/.test(name)) return findInFamily('5602', ['水电费'])
    if (/差旅|交通|市内交通|打车|出行|机票|火车|高铁|住宿|油费|燃油|过路|停车|车辆/.test(name)) {
      return findInFamily('5602', ['差旅费'])
    }
    if (/折旧/.test(name)) return findInFamily('5602', ['折旧费'])
    if (/长期待摊/.test(name)) return findInFamily('5602', ['长期待摊费用摊销'])
    if (/摊销/.test(name)) return findInFamily('5602', ['摊销费'])
    if (/开办/.test(name)) return findInFamily('5602', ['开办费'])
    if (/研发|研究/.test(name)) return findInFamily('5602', ['研究费用'])
    if (/租赁|房租|租金|场地|工位/.test(name)) return findInFamily('5602', ['租赁费'])
    if (/咨询|代理|顾问|审计|法律|律师|鉴证|服务费|外包|会务|会议|培训|招聘|年费|会费/.test(name)) {
      return findInFamily('5602', ['咨询费'])
    }
    if (/其他|杂费|杂项/.test(name)) return findInFamily('5602', ['管理费用-其他', '其他'])
  }

  if (code.startsWith('5401') || /主营业务成本/.test(name)) {
    if (/人力|工资|薪酬|人工/.test(name)) return findInFamily('5401', ['主营业务成本-人力', '人力'])
    if (/生产|外包|代理|材料|商品|采购|服务|项目|官费/.test(name)) {
      return findInFamily('5401', ['主营业务成本-生产', '生产'])
    }
  }

  if (code.startsWith('5711') || /营业外支出/.test(name)) {
    if (/滞纳金/.test(name)) return findInFamily('5711', ['税收滞纳金'])
    if (/罚款|违约金/.test(name)) return findInFamily('5711', ['罚款支出'])
    if (/捐赠/.test(name)) return findInFamily('5711', ['捐赠支出'])
    if (/赞助/.test(name)) return findInFamily('5711', ['赞助支出'])
    if (/坏账/.test(name)) return findInFamily('5711', ['坏账损失'])
    if (/其他/.test(name)) return findInFamily('5711', ['营业外支出'])
  }

  if (code.startsWith('1221') || /其他应收款/.test(name)) {
    if (/社保|社会保险|五险/.test(name)) return findInFamily('1221', ['代扣代缴社保', '社保'])
    if (/公积金/.test(name)) return findInFamily('1221', ['住房公积金', '待收款项', '员工往来'])
    if (/股东|法人|老板|实控/.test(name)) return findInFamily('1221', ['股东'])
    if (/员工|职员|备用金|报销/.test(name)) return findInFamily('1221', ['员工往来'])
    const suffix = partnerFromAccountName(name, { isSubAccount: code.length > 4 }) || name
    if (/^[\u4e00-\u9fa5]{2,4}$/.test(suffix) && !/^(其他|通用|待收|待付|往来|款项)$/.test(suffix)) {
      return findInFamily('1221', ['员工往来', '待收款项'])
    }
    if (suffix && !PARENT_PARTNER_ACCOUNT_NAMES.has(suffix)) {
      return findInFamily('1221', ['待收款项', '员工往来'])
    }
  }

  // 非损益前缀（如 2211 应付职工薪酬或编码不明的行）延续兜底匹配
  if (/公积金/.test(name)) return findByNameToken('住房公积金')
  if (/社保|社会保险/.test(name)) return findByNameToken('单位社保')
  if (/福利/.test(name)) return findByNameToken('福利费')
  if (/技术服务/.test(name)) return findByNameToken('信息技术服务费')
  if (/工资|薪酬/.test(name)) return findByNameToken('工资')
  if (/利息收入/.test(name)) return findByNameToken('利息收入')
  if (/利息费用|利息支出/.test(name)) return findByNameToken('利息费用')
  if (/利息/.test(name) && code.startsWith('5603')) {
    if (direction === 'credit') return findByNameToken('利息收入')
    if (direction === 'debit') return findByNameToken('利息费用')
  }
  return undefined
}

const FA_NAME_ALIASES = ['资产名称', '设备名称', '固定资产名称', '固定资产', '名称', 'name', 'asset_name']
const FA_CATEGORY_ALIASES = ['资产类别', '类别', '分类', '资产分类', 'category']
const FA_DATE_ALIASES = ['购入日期', '购置日期', '购买日期', '入账日期', '日期', 'purchase_date', 'date']
const FA_COST_ALIASES = ['原值', '资产原值', '固定资产原值', '金额', '原价', 'cost', 'original_value']
const FA_DEPR_ALIASES = ['累计折旧', '已提折旧', '期初累计折旧', '折旧', '已提金额', 'accumulated_depreciation']
const FA_MONTHS_ALIASES = ['预计使用月数', '使用月数', '折旧期数', '年限(月)', '月份', 'useful_months', 'months']
const FA_SALVAGE_ALIASES = ['预计净残值率', '残值率', '净残值率', '残值率(%)', 'salvage_rate']

/**
 * 解析固定资产卡片行数据
 */
export function parseFixedAssetRows(rows: Record<string, unknown>[]): FixedAssetImportItem[] {
  if (!rows || rows.length === 0) return []
  const allKeys = Array.from(new Set(rows.flatMap(r => Object.keys(r))))
  const nameKey = findKey(allKeys, FA_NAME_ALIASES)
  const catKey = findKey(allKeys, FA_CATEGORY_ALIASES)
  const dateKey = findKey(allKeys, FA_DATE_ALIASES)
  const costKey = findKey(allKeys, FA_COST_ALIASES)
  const deprKey = findKey(allKeys, FA_DEPR_ALIASES)
  const monthsKey = findKey(allKeys, FA_MONTHS_ALIASES)
  const salvageKey = findKey(allKeys, FA_SALVAGE_ALIASES)

  if (!nameKey && !costKey) return []

  const assets: FixedAssetImportItem[] = []
  for (const row of rows) {
    const name = nameKey ? String(row[nameKey] ?? '').trim() : ''
    if (!name || name.includes('合计') || name.includes('总计')) continue

    const cost = costKey ? parseNumber(row[costKey]) : 0
    if (cost <= 0) continue

    const depr = deprKey ? parseNumber(row[deprKey]) : 0
    const cat = catKey ? String(row[catKey] ?? '').trim() : '电子设备'
    let pDate = dateKey ? String(row[dateKey] ?? '').trim() : ''
    // 兼容 Excel 日期数字或标准字符串
    if (/^\d{4}-\d{2}-\d{2}$/.test(pDate)) {
      // 保持原有格式
    } else if (pDate.includes('/')) {
      pDate = pDate.replace(/\//g, '-')
    }

    let months = monthsKey ? parseInt(String(row[monthsKey] ?? '36'), 10) : 36
    if (isNaN(months) || months <= 0) months = 36

    let salvage = salvageKey ? parseNumber(row[salvageKey]) : 5
    if (salvage > 1) salvage = salvage / 100 // 如用户填 5 视为 5%
    if (salvage < 0 || salvage >= 1) salvage = 0.05

    assets.push({
      name,
      category: cat || '电子设备',
      purchase_date: pDate || undefined,
      cost,
      accumulated_depreciation: depr,
      useful_months: months,
      salvage_rate: salvage,
    })
  }
  return assets
}

const SUB_HEADER_CELLS = new Set(['借方', '贷方'])

/**
 * 读取 Sheet 为行对象数组，带表头行探测与两层表头拼接。
 *
 * 第三方软件（自记账 / 用友 / 金蝶等）导出的科目余额表顶部常有标题、期间、
 * 核算单位行，真实表头在第 4-5 行，且往往是两层结构：上层「期初余额 / 本年
 * 累计发生额 / 期末余额」合并跨列，下层才是「借方 / 贷方」。sheet_to_json
 * 默认把第 1 行当表头，所有列名会变成 __EMPTY_*，导致 0 匹配。
 *
 * 探测规则：前 10 行内找同时含科目编码类与科目名称类单元格的行作为表头；
 * 其下一行若全是「借方/贷方」则视为第二层表头，列名拼接为「期初余额借方」
 * 这类复合名（别名表已相应前置）。探测不到时回退 sheet_to_json 默认行为，
 * 兼容模板文件（第 1 行即表头）。
 */
export function sheetToRows(
  ws: XLSX.WorkSheet,
  options: { raw?: boolean } = {},
): Record<string, unknown>[] {
  const raw = options.raw ?? true
  const grid = XLSX.utils.sheet_to_json(ws, { header: 1, defval: '', blankrows: false, raw }) as unknown[][]
  if (grid.length === 0) return []

  const cell = (v: unknown) => String(v ?? '').trim()
  const aliasHit = (v: unknown, aliases: string[]) => {
    const s = cell(v)
    return !!s && aliases.some(a => s.includes(a))
  }

  let headerIdx = -1
  for (let i = 0; i < Math.min(10, grid.length); i++) {
    const row = grid[i] || []
    if (row.some(v => aliasHit(v, CODE_ALIASES)) && row.some(v => aliasHit(v, NAME_ALIASES))) {
      headerIdx = i
      break
    }
  }

  if (headerIdx === -1) {
    return XLSX.utils.sheet_to_json(ws, { defval: '', raw }) as Record<string, unknown>[]
  }

  const headerRow = grid[headerIdx] || []
  const subRow = headerIdx + 1 < grid.length ? grid[headerIdx + 1] || [] : []
  const subRowNonEmpty = subRow.filter(v => cell(v))
  const twoTier = subRowNonEmpty.length > 0 && subRowNonEmpty.every(v => SUB_HEADER_CELLS.has(cell(v)))

  // 上层表头的合并单元格只在左上角有值（如「期初余额」跨借/贷两列），
  // 必须向后补齐，否则拼出来的列名是孤立的「贷方」，多列同名会在行对象里
  // 互相覆盖（最后一次赋值是「期末余额贷方」，导致期初被读成期末）。
  let lastTop = ''
  const headers = headerRow.map((h, col) => {
    const top = cell(h)
    if (top) lastTop = top
    if (twoTier) {
      const sub = cell(subRow[col])
      if (sub) return `${lastTop}${sub}`
    }
    return top
  })

  const bodyStart = twoTier ? headerIdx + 2 : headerIdx + 1
  const out: Record<string, unknown>[] = []
  for (let r = bodyStart; r < grid.length; r++) {
    const row = grid[r] || []
    if (row.every(v => !cell(v))) continue
    const obj: Record<string, unknown> = {}
    headers.forEach((h, col) => {
      if (h) obj[h] = row[col] ?? ''
    })
    out.push(obj)
  }
  return out
}

// ── 报表期间识别与建账期间校验 ─────────────────────────────────────────
//
// 期初建账只接受一种输入形态：资产负债取「建账前一月末」的时点余额（期末列），
// 损益取「当年 1 月至建账前一月」的本年累计发生额。第三方导出的余额表若期间
// 不符，金额再平衡也不能用——期初会整体错位。这里识别表头里的期间并校验。

export interface StatementPeriod {
  startYear: number
  startMonth: number
  endYear: number
  endMonth: number
  /** 命中的原始文本，用于在界面上告诉用户「我认成了什么」 */
  label: string
}

export interface ExpectedPeriod {
  startYear: number
  startMonth: number
  endYear: number
  endMonth: number
  /** 年中建账要求从 1 月/公司成立月起（损益累计完整性）；年初建账只要求终点是上年 12 月 */
  requiresFullYear: boolean
  /** 公司成立月不早于启用月：成立前没有账务，期初恒为 0，无需导入源表 */
  zeroOpening: boolean
}

export type OpeningPeriodCheck =
  | { ok: true; period: StatementPeriod }
  | {
      ok: false
      reason: 'unknown' | 'end_mismatch' | 'start_mismatch' | 'zero_opening'
      message: string
      expected: ExpectedPeriod
    }

const PERIOD_DATE_PATTERN =
  '(20\\d{2})\\s*[年\\-/.]\\s*(\\d{1,2})(?:\\s*月|[/\\-.]\\s*\\d{1,2}(?!\\d)\\s*日?)?'
const PERIOD_RANGE_RE = new RegExp(
  `${PERIOD_DATE_PATTERN}\\s*(?:[~～至到]|--?|—|－)\\s*(?:(20\\d{2})\\s*[年\\-/.]\\s*)?(\\d{1,2})(?:\\s*月|[/\\-.]\\s*\\d{1,2}(?!\\d)\\s*日?)?`,
)
const PERIOD_SINGLE_RE = new RegExp(`(?:期间|会计期间|所属期)\\s*[:：]\\s*${PERIOD_DATE_PATTERN}`)

function validYearMonth(year: number, month: number): boolean {
  return Number.isFinite(year) && year >= 2000 && year <= 2100 && month >= 1 && month <= 12
}

/**
 * 从 sheet 前 10 行（表头及其上方的标题/期间/单位行）识别报表期间。
 *
 * 覆盖：`2026年1月-2026年5月`、`2026-01至2026-05`、`2026/01/01-2026/05/31`、
 * `2026年9月~9月`（结束年省略）、`期间：2026年9月`（单月）。识别不到返回 null，
 * 由页面让用户手选截止月，不猜。
 */
export function detectStatementPeriod(ws: XLSX.WorkSheet): StatementPeriod | null {
  const grid = XLSX.utils.sheet_to_json(ws, { header: 1, defval: '', blankrows: false, raw: false }) as unknown[][]
  const text = grid
    .slice(0, 10)
    .flat()
    .map(v => String(v ?? '').trim())
    .filter(Boolean)
    .join(' ')
  if (!text) return null

  const range = text.match(PERIOD_RANGE_RE)
  if (range) {
    const startYear = Number(range[1])
    const startMonth = Number(range[2])
    const endYear = Number(range[3] || range[1])
    const endMonth = Number(range[4])
    if (validYearMonth(startYear, startMonth) && validYearMonth(endYear, endMonth)) {
      return {
        startYear,
        startMonth,
        endYear,
        endMonth,
        label: range[0].replace(/\s+/g, ' ').trim(),
      }
    }
  }

  const single = text.match(PERIOD_SINGLE_RE)
  if (single) {
    const year = Number(single[1])
    const month = Number(single[2])
    if (validYearMonth(year, month)) {
      return {
        startYear: year,
        startMonth: month,
        endYear: year,
        endMonth: month,
        label: single[0].replace(/\s+/g, ' ').trim(),
      }
    }
  }
  return null
}

function formatYearMonth(year: number, month: number): string {
  return `${year}-${String(month).padStart(2, '0')}`
}

/**
 * 建账期间对应的应有报表期间。
 *
 * 年中建账要求源表覆盖「本年起（或公司成立起）～ 启用前一月」，保证损益累计
 * 完整；当年成立的公司，起期是成立月而不是 1 月。只有明确填写了公司成立日期且
 * 启用月不晚于成立月时，才判定公司成立前没有账务、期初恒为 0（zeroOpening）；
 * 未填成立日期时，年中启用默认按 1 月 ～ 启用前一月校验。
 */
export function expectedOpeningPeriod(
  fiscalYear: number,
  startMonth: string,
  _companyStartDate?: string | null,
  incorporationDate?: string | null,
): ExpectedPeriod {
  const month = parseInt(startMonth, 10) || 1
  const inception = companyInception(incorporationDate)

  if (month > 1) {
    if (inception && inception.year > fiscalYear) {
      return {
        startYear: fiscalYear,
        startMonth: month,
        endYear: fiscalYear,
        endMonth: month,
        requiresFullYear: true,
        zeroOpening: true,
      }
    }
    const inceptionMonth = inception && inception.year === fiscalYear ? inception.month : 1
    const zeroOpening = Boolean(inception && inception.year === fiscalYear && month <= inceptionMonth)
    return {
      startYear: fiscalYear,
      startMonth: zeroOpening ? month : inceptionMonth,
      endYear: fiscalYear,
      endMonth: zeroOpening ? month : month - 1,
      requiresFullYear: true,
      zeroOpening,
    }
  }

  // 年初建账：公司当年或之后才成立时，上年 12 月还没有这家公司，期初恒为 0。
  if (inception && inception.year >= fiscalYear) {
    return {
      startYear: fiscalYear,
      startMonth: month,
      endYear: fiscalYear,
      endMonth: month,
      requiresFullYear: false,
      zeroOpening: true,
    }
  }

  // 上年已成立（或未填成立日期）：截止上年 12 月；起期给成立月，让兜底下拉不出现成立前的月份。
  return {
    startYear: fiscalYear - 1,
    startMonth: inception && inception.year === fiscalYear - 1 ? inception.month : 1,
    endYear: fiscalYear - 1,
    endMonth: 12,
    requiresFullYear: false,
    zeroOpening: false,
  }
}

/** 期望期间的可读文案，如「2026-01 ～ 2026-05」或「2025-12 月末」 */
export function describeExpectedPeriod(expected: ExpectedPeriod): string {
  if (expected.zeroOpening) return '无需期初余额（启用前无账务）'
  if (expected.requiresFullYear) {
    return `${formatYearMonth(expected.startYear, expected.startMonth)} ～ ${formatYearMonth(expected.endYear, expected.endMonth)}`
  }
  return `${formatYearMonth(expected.endYear, expected.endMonth)} 月末`
}

/**
 * 校验导入表期间是否与建账期间匹配。
 *
 * 年初建账（1 月）只校验终点为上一年 12 月：资产负债要上年末余额，损益不生成
 * YTD，起点不重要。年中建账额外要求起点为当年 1 月或公司成立月，否则损益
 * 累计会缺月份。启用月不晚于成立月时，成立前没有账务，期初恒为 0。
 */
export function checkOpeningPeriod(
  period: StatementPeriod | null,
  fiscalYear: number,
  startMonth: string,
  companyStartDate?: string | null,
  incorporationDate?: string | null,
): OpeningPeriodCheck {
  const expected = expectedOpeningPeriod(fiscalYear, startMonth, companyStartDate, incorporationDate)
  const wanted = describeExpectedPeriod(expected)
  const month = parseInt(startMonth, 10) || 1

  if (expected.zeroOpening) {
    const inception = companyInception(incorporationDate)
    const monthText = inception ? formatYearMonth(inception.year, inception.month) : ''
    const subject = monthText ? `公司 ${monthText} 成立` : '账套'
    let message = `${subject}，${month} 月启用无需期初余额；直接录入业务即可。`
    if (period) {
      const gotEnd = formatYearMonth(period.endYear, period.endMonth)
      const next = period.endMonth === 12
        ? `${period.endYear + 1}-01`
        : `${period.endYear}-${String(period.endMonth + 1).padStart(2, '0')}`
      const currentStart = formatYearMonth(fiscalYear, month)
      const endsBeforeInception = Boolean(
        inception && (period.endYear < inception.year || (period.endYear === inception.year && period.endMonth < inception.month)),
      )
      if (endsBeforeInception || next === currentStart) {
        message = `${subject}，${month} 月启用无需期初余额；这份表截止 ${gotEnd}，早于公司成立月。若公司实际更早成立，请先到「主体管理」修正公司成立日期。`
      } else {
        message = `${subject}，${month} 月启用无需期初余额；这份表截止 ${gotEnd}，如需作为期初，请把启用月改为 ${next}。`
      }
    }
    return { ok: false, reason: 'zero_opening', expected, message }
  }

  if (!period) {
    return {
      ok: false,
      reason: 'unknown',
      expected,
      message: `未能识别这份表的期间。请确认表内有「期间：${wanted}」这类文字，或在下方手动选择截止月份。`,
    }
  }

  const gotEnd = formatYearMonth(period.endYear, period.endMonth)
  const endOrder = (period.endYear - expected.endYear) * 12 + (period.endMonth - expected.endMonth)

  if (endOrder !== 0) {
    const hitsStartMonth =
      month > 1 && period.endYear === fiscalYear && period.endMonth === month
    let reason: string
    if (hitsStartMonth) {
      reason = `这份表截止 ${gotEnd}，账套从 ${month} 月开始记账，${month} 月会被算两遍。`
    } else if (month === 1 && endOrder > 0) {
      reason = `年初建账需要上年 12 月末的余额，这份表截止 ${gotEnd}。`
    } else if (endOrder > 0) {
      reason = `这份表截止 ${gotEnd}，超出了建账范围。`
    } else {
      reason = `这份表只到 ${gotEnd}，还缺后序月份。`
    }
    return {
      ok: false,
      reason: 'end_mismatch',
      expected,
      message: `${reason}请重新导出 ${wanted} 的科目余额表。`,
    }
  }

  if (expected.requiresFullYear) {
    const startOrder =
      (period.startYear - expected.startYear) * 12 + (period.startMonth - expected.startMonth)
    if (startOrder !== 0) {
      const gotStart = formatYearMonth(period.startYear, period.startMonth)
      const reason =
        startOrder > 0
          ? `这份表从 ${gotStart} 开始，缺前序月份，损益本年累计会少算。`
          : expected.startMonth > 1
            ? `这份表从 ${gotStart} 开始，早于公司成立月 ${formatYearMonth(expected.startYear, expected.startMonth)}，请从成立月起导出。`
            : `这份表从 ${gotStart} 开始，含了建账年度之前的月份，损益本年累计会多算。`
      return {
        ok: false,
        reason: 'start_mismatch',
        expected,
        message: `${reason}请重新导出 ${wanted} 的科目余额表。`,
      }
    }
  }

  return { ok: true, period }
}

export interface ParseOpeningWorkbookOptions {
  /**
   * 期望的源表起期。只有表头期间起于这个月时，才把「本期发生额」当本年累计；
   * 起期未确认（或表头无期间）时保持原来的「本年累计」口径。
   */
  expectedStart?: { year: number; month: number } | null
}

/**
 * 解析完整 Excel 工作簿（支持多 Sheet：资产负债、损益累计、固定资产卡片）
 */
export function parseOpeningWorkbook(
  workbook: XLSX.WorkBook,
  allAccounts: { account_code: string; account_name?: string }[],
  mapping?: Record<string, string>,
  options: ParseOpeningWorkbookOptions = {},
): ParseOpeningResult {
  const sheetNames = workbook.SheetNames
  if (!sheetNames || sheetNames.length === 0) {
    return parseOpeningRows([], allAccounts, mapping)
  }

  // 1. 定位各个 Sheet
  const balanceSheetName = sheetNames.find(n => n.includes('资产负债') || n.includes('科目余额') || n.includes('期初余额')) || sheetNames[0]
  const ytdSheetName = sheetNames.find(n => n.includes('损益') || n.includes('累计发生'))
  const faSheetName = sheetNames.find(n => n.includes('固定资产') || n.includes('资产卡片') || n.includes('卡片'))

  // 解析资产负债 Sheet。起期必须先确认，才能决定「本期发生额」是不是本年累计。
  const balanceSheet = workbook.Sheets[balanceSheetName]
  const balanceRows = sheetToRows(balanceSheet)
  const period = balanceSheet ? detectStatementPeriod(balanceSheet) : null
  const movementAsYtd = Boolean(
    options.expectedStart &&
    period &&
    period.startYear === options.expectedStart.year &&
    period.startMonth === options.expectedStart.month,
  )
  const baseResult = parseOpeningRows(balanceRows, allAccounts, mapping, { movementAsYtd })
  baseResult.period = period

  // 如果有独立的损益 Sheet，合并损益科目数据
  if (ytdSheetName && ytdSheetName !== balanceSheetName) {
    const ytdRows = sheetToRows(workbook.Sheets[ytdSheetName])
    const ytdParsed = parseOpeningRows(ytdRows, allAccounts, mapping)
    if (ytdParsed.ytdItems && ytdParsed.ytdItems.length > 0) {
      const existingYtdMap = new Map(baseResult.ytdItems.map(y => [y.account_code, y]))
      for (const yi of ytdParsed.ytdItems) {
        if (yi.debit_balance > 0 || yi.credit_balance > 0) {
          existingYtdMap.set(yi.account_code, yi)
        }
      }
      baseResult.ytdItems = Array.from(existingYtdMap.values())
    }
  }

  // 解析固定资产 Sheet
  let fixedAssets: FixedAssetImportItem[] = []
  if (faSheetName) {
    const faRows = sheetToRows(workbook.Sheets[faSheetName])
    fixedAssets = parseFixedAssetRows(faRows)
  }
  baseResult.fixedAssets = fixedAssets

  return baseResult
}

/**
 * 构造标准期初科目余额导入模板工作簿。
 *
 * 资产负债列名用「期末余额」：模板要填的是建账前一月末的时点余额，与第三方
 * 导出的「1 月至建账前一月」余额表口径一致。拆出来是为了单测能直接检查列名，
 * 不触发浏览器下载。
 */
export function buildOpeningTemplateWorkbook(
  accounts: { account_code: string; account_name?: string }[],
  fiscalYear: number,
  startPeriod?: string,
): XLSX.WorkBook {
  const isMidYear = Boolean(startPeriod && !startPeriod.endsWith('-01'))

  const balanceAccounts = accounts.filter(a => !isProfitLossCode(a.account_code))
  const expenseAccounts = accounts.filter(a => isProfitLossCode(a.account_code))

  const balanceData = balanceAccounts.map(a => ({
    '科目代码': a.account_code,
    '科目名称': a.account_name || a.account_code,
    '期末余额借方': '',
    '期末余额贷方': '',
    '往来客商名称(可选)': '',
    '填写指引': '填写建账前一月末的余额（新账套的起点）：资产类通常在借方，负债/权益类通常在贷方，应收应付可填客商',
  }))

  const ytdData = expenseAccounts.map(a => ({
    '科目代码': a.account_code,
    '科目名称': a.account_name || a.account_code,
    '本年累计借方发生额': '',
    '本年累计贷方发生额': '',
    '填写指引': '成本费用在借方，收入在贷方；填当年 1 月至建账前一月的累计发生额',
  }))

  const faData = [
    {
      '资产名称': '办公电脑 (示例)',
      '资产类别': '电子设备',
      '购入日期': `${fiscalYear - 1}-06-15`,
      '原值(元)': 12000,
      '已提累计折旧(元)': 4000,
      '预计使用月数': 36,
      '预计净残值率(%)': 5,
      '填写指引': '原值合计应与1601科目借方一致，折旧合计应与1602科目贷方一致',
    },
  ]

  const wb = XLSX.utils.book_new()
  const ws1 = XLSX.utils.json_to_sheet(balanceData)
  ws1['!cols'] = [{ wch: 14 }, { wch: 22 }, { wch: 16 }, { wch: 16 }, { wch: 20 }, { wch: 45 }]
  XLSX.utils.book_append_sheet(wb, ws1, '资产负债期初余额')

  if (isMidYear) {
    const ws2 = XLSX.utils.json_to_sheet(ytdData)
    ws2['!cols'] = [{ wch: 14 }, { wch: 22 }, { wch: 20 }, { wch: 20 }, { wch: 45 }]
    XLSX.utils.book_append_sheet(wb, ws2, '损益本年累计发生额')
  }

  const ws3 = XLSX.utils.json_to_sheet(faData)
  ws3['!cols'] = [{ wch: 22 }, { wch: 16 }, { wch: 16 }, { wch: 16 }, { wch: 18 }, { wch: 14 }, { wch: 16 }, { wch: 45 }]
  XLSX.utils.book_append_sheet(wb, ws3, '固定资产期初卡片')

  return wb
}

/**
 * 导出标准期初科目余额导入模板 Excel
 */
export function exportOpeningTemplate(
  accounts: { account_code: string; account_name?: string }[],
  fiscalYear: number,
  startPeriod?: string,
) {
  const pName = startPeriod || `${fiscalYear}-01`
  saveWorkbook(buildOpeningTemplateWorkbook(accounts, fiscalYear, startPeriod), `梭罗记账_期初建账导入模板_${pName}.xlsx`)
}
