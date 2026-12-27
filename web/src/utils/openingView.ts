/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

export type OpeningAccountScope = 'common' | 'all'
export type OpeningCategoryFilter = 'all' | 'asset' | 'liability' | 'equity'

/** 小微企业高频资产负债期初科目白名单（默认聚焦展示，降低 110+ 行视觉噪音） */
export const COMMON_OPENING_BALANCE_CODES = new Set<string>([
  '1001',    // 库存现金
  '1002',    // 银行存款
  '1012001', // 微信支付待结算
  '1012002', // 支付宝待结算
  '1122',    // 应收账款
  '1123',    // 预付账款
  '122102',  // 其他应收款-股东
  '122103',  // 其他应收款-员工往来
  '122199',  // 其他应收款-待收款项
  '1405',    // 库存商品
  '1601',    // 固定资产
  '1602',    // 累计折旧
  '2001',    // 短期借款
  '2202',    // 应付账款
  '2203',    // 预收账款
  '221101',  // 应付职工薪酬-工资
  '221102',  // 应付职工薪酬-单位社保
  '221105',  // 应付职工薪酬-住房公积金
  '2221026', // 应交增值税（小规模纳税人专用）
  '2221006', // 应交所得税
  '2221008', // 应交城市维护建设税
  '2221012', // 应交个人所得税
  '2221013', // 教育费附加
  '2221014', // 地方教育费附加
  '2221017', // 印花税
  '2241',    // 其他应付款
  '3001',    // 实收资本
  '3002',    // 资本公积
  '3103',    // 本年利润
  '3104006', // 未分配利润
])

const GENERAL_TAXPAYER_VAT_PREFIXES = ['2221001']
const GENERAL_TAXPAYER_VAT_CODES = new Set<string>([
  '2221018', // 预交增值税
  '2221019', // 待抵扣进项税额
  '2221020', // 待认证进项税额
  '2221021', // 待转销项税额
  '2221022', // 增值税留抵税额
  '2221023', // 简易计税
  '2221024', // 转让金融商品应交增值税
  '2221025', // 代扣代交增值税
])

/** 一般纳税人专属增值税二级/三级明细科目（小规模纳税人默认隐藏，仍可在「全部科目」或导入映射中使用） */
export function isGeneralTaxpayerVatCode(code: string): boolean {
  const c = String(code || '').trim()
  if (!c) return false
  if (GENERAL_TAXPAYER_VAT_PREFIXES.some((prefix) => c.startsWith(prefix))) return true
  return GENERAL_TAXPAYER_VAT_CODES.has(c)
}

export interface OpeningRowFilterable {
  account_code: string
  account_name?: string
  partner_name?: string
  debit_balance?: number
  credit_balance?: number
}

export interface OpeningRowFilterOptions {
  scope: OpeningAccountScope
  category?: OpeningCategoryFilter
  onlyFilled?: boolean
  query?: string
  smallScaleTaxpayer?: boolean
  categoryResolver?: (code: string) => OpeningCategoryFilter
}

function defaultCategory(code: string): OpeningCategoryFilter {
  if (code.startsWith('1') || code.startsWith('4')) return 'asset'
  if (code.startsWith('2')) return 'liability'
  if (code.startsWith('3')) return 'equity'
  return 'asset'
}

/**
 * 决定期初资产负债行是否展示：
 * 1. 类目与关键词过滤始终生效；
 * 2. 已填余额或已填客商的行永远保留（避免切换「常用科目」后隐藏已有数字）；
 * 3. 搜索状态下全量检索，不受「常用科目」白名单限制；
 * 4. 其余空行在「常用科目」模式下只显示小微高频科目，并隐藏一般纳税人专属增值税科目。
 */
export function shouldShowOpeningBalanceRow(
  item: OpeningRowFilterable,
  opts: OpeningRowFilterOptions,
): boolean {
  const code = String(item.account_code || '').trim()
  const hasValue = (Number(item.debit_balance) || 0) > 0 || (Number(item.credit_balance) || 0) > 0
  const hasPartner = Boolean(String(item.partner_name || '').trim())

  if (opts.onlyFilled && !hasValue) return false

  const cat = (opts.categoryResolver ?? defaultCategory)(code)
  if (opts.category && opts.category !== 'all' && cat !== opts.category) {
    return false
  }

  const q = String(opts.query || '').trim().toLowerCase()
  if (q) {
    const codeMatch = code.toLowerCase().includes(q)
    const nameMatch = String(item.account_name || '').toLowerCase().includes(q)
    const partnerMatch = String(item.partner_name || '').toLowerCase().includes(q)
    return codeMatch || nameMatch || partnerMatch
  }

  if (hasValue || hasPartner) return true

  if (opts.scope === 'common') {
    if (opts.smallScaleTaxpayer !== false && isGeneralTaxpayerVatCode(code)) {
      return false
    }
    return COMMON_OPENING_BALANCE_CODES.has(code)
  }

  return true
}

export type AgencyRequestScene = 'check' | 'handover'

export type OpeningCompletionMode = 'posted' | 'zero_start'

export interface OpeningNextStepAction {
  key: 'tax_registration' | 'closing_wizard' | 'dashboard'
  badge?: string
  icon: string
  title: string
  description: string
  buttonLabel: string
  to: {
    path: string
    query?: Record<string, string>
  }
}

export interface OpeningNextStepPlan {
  modalTitle: string
  modalSummary: string
  bannerTitle: string
  bannerDescription: string
  payrollHint?: string
  primary: OpeningNextStepAction
  secondary: OpeningNextStepAction
}

const VALID_PERIOD_RE = /^\d{4}-(0[1-9]|1[0-2])$/

/** 从 /api/setup/readiness 响应提取税费种认定是否已完成 */
export function isTaxRegistrationDone(
  readiness: { items?: Array<{ key: string; status: string }> } | null | undefined,
): boolean {
  return Boolean(
    readiness?.items?.some((item) => item.key === 'tax_registration' && item.status === 'done'),
  )
}

/**
 * 期初建账完成（过账锁定或转为从零起账）后的下一步引导方案：
 * - 未完成税费种认定：主推去 /tax-registration，备选跳过直达 /closing-wizard
 * - 已完成税费种认定：主推直达 /closing-wizard（带入启用月），备选返回工作台
 */
export function buildOpeningNextStepPlan(opts: {
  taxRegistrationDone: boolean
  startPeriod?: string | null
  mode: OpeningCompletionMode
  voucherNo?: string | null
  isBoss?: boolean
  hasOpeningPayroll?: boolean
}): OpeningNextStepPlan {
  const period = String(opts.startPeriod || '').trim()
  const validPeriod = VALID_PERIOD_RE.test(period) ? period : ''
  const closingTo: OpeningNextStepAction['to'] = validPeriod
    ? { path: '/closing-wizard', query: { step: '1', month: validPeriod } }
    : { path: '/closing-wizard', query: { step: '1' } }

  const isZero = opts.mode === 'zero_start'
  const voucherPart = opts.voucherNo?.trim() ? `（${opts.voucherNo.trim()}）` : ''
  const payrollHint = opts.hasOpeningPayroll
    ? '检测到旧账含应付职工薪酬/社保，进入月度结账前建议先录入员工与社保公积金基数。'
    : undefined

  const modalTitle = isZero
    ? '已转为从零起账'
    : opts.isBoss
      ? '初始余额已锁定'
      : '期初余额已过账锁定'
  const modalSummary = isZero
    ? '已解除原代账期初余额限制，接下来为你规划推荐操作：'
    : opts.isBoss
      ? '这组初始余额已作为记账起点正式锁定（系统已自动生成期初凭证），接下来为你规划推荐操作：'
      : `期初凭证${voucherPart}已生成并过账锁定，接下来为你规划推荐操作：`

  const bannerTitle = isZero ? '已转为从零起账 · 可开始业务记账' : '期初建账已完成'

  if (!opts.taxRegistrationDone) {
    return {
      modalTitle,
      modalSummary,
      bannerTitle,
      bannerDescription:
        '不同地区和行业核定的税种与附加税率不同，建议同步电子税务局认定表以防漏报；也可先去月度结账导入首月流水与发票，报税前再回来核对。',
      payrollHint,
      primary: {
        key: 'tax_registration',
        badge: '推荐下一步',
        icon: 'ri-government-line',
        title: '同步电子税务局税费种认定',
        description: '同步税局核定的专属报税清单（含城建税率及文化/水利等地方基金），避免漏报或算错税率，支持复制粘贴或截图识别',
        buttonLabel: '去税费种认定',
        to: { path: '/tax-registration' },
      },
      secondary: {
        key: 'closing_wizard',
        icon: 'ri-calendar-check-line',
        title: validPeriod ? `跳过，直接去 ${validPeriod} 月度结账` : '跳过，直接去月度结账',
        description: '暂不同步不影响导入当月流水与发票，系统先按小微常规周期暂估，报税前再对照税局核准',
        buttonLabel: '直接去月度结账',
        to: closingTo,
      },
    }
  }

  return {
    modalTitle,
    modalSummary,
    bannerTitle,
    bannerDescription: validPeriod
      ? `税费种认定已就绪，现在可以进入 ${validPeriod} 月度结账导入首月流水与发票。`
      : '税费种认定已就绪，现在可以前往月度结账导入首月流水与发票。',
    payrollHint,
    primary: {
      key: 'closing_wizard',
      badge: '推荐下一步',
      icon: 'ri-calendar-check-line',
      title: validPeriod ? `前往 ${validPeriod} 月度结账` : '前往月度结账',
      description: '导入首月银行流水与发票，核对分类与票流匹配后即可一键结账',
      buttonLabel: '去月度结账',
      to: closingTo,
    },
    secondary: {
      key: 'dashboard',
      icon: 'ri-dashboard-line',
      title: '返回工作台',
      description: '查看账套经营总览、待办提醒与日常快捷记账入口',
      buttonLabel: '返回工作台',
      to: { path: '/' },
    },
  }
}

/** 生成一键发给原代账的要表话术（先礼后兵，避免引发抵触） */
export function buildAgencyRequestCopy(
  expectedPeriodLabel: string,
  companyName?: string,
  scene: AgencyRequestScene = 'check',
): string {
  const namePart = companyName?.trim() || '我司'
  const periodPart = expectedPeriodLabel?.trim() || '交接截止月'
  if (scene === 'handover') {
    return `老师你好，非常感谢这段时间的照顾。最近家里亲戚（本身是会计）准备顺手帮我接手公司后面的记账报税，麻烦帮忙安排交接一下，把${namePart} ${periodPart} 的 Excel 版科目余额表（带明细科目的）以及电子税务局登录信息等旧账资料发我一份，辛苦啦！`
  }
  return `老师你好，麻烦帮忙导一份${namePart} ${periodPart} 的科目余额表（Excel 版，带明细科目的），我这边内部核对一下今年的账目和往来，辛苦啦！`
}

export type OpeningBaselineExportFormat = 'image' | 'pdf'

export interface OpeningBaselineExportReceipt {
  format: OpeningBaselineExportFormat
  exportedAt: string
  fingerprint: string
  focusCount: number
}

/**
 * 判断锁定期初前是否必须先导出期初余额排查底稿：
 * - 仅在存在重点关注项（status === 'ready' 且 counts.focus > 0）时强制要求导出；
 * - 纯净开账（skipped）或无重点问题（focus === 0）时仅推荐导出，不阻断锁账。
 */
export function requiresOpeningBaselineExport(
  baseline: { status?: string | null; counts?: { focus?: number | null } | null } | null | undefined,
): boolean {
  if (!baseline || baseline.status !== 'ready') return false
  return Number(baseline.counts?.focus || 0) > 0
}

/**
 * 基于当前待锁定的期初期间、资产负债明细与年中损益累计生成稳定指纹。
 * 用于绑定排查底稿的导出状态：只要用户修改了任意金额、客商或启用期间，指纹即变化，
 * 先前的导出回执自动失效，避免拿着旧底稿锁定新数据。
 */
export function buildOpeningBaselineFingerprint(params: {
  fiscalYear: number
  startPeriod: string
  items: Array<{
    account_code: string
    debit_balance?: number | string | null
    credit_balance?: number | string | null
    partner_name?: string | null
  }>
  ytdItems?: Array<{
    account_code: string
    debit_balance?: number | string | null
    credit_balance?: number | string | null
  }>
}): string {
  const normAmt = (v: number | string | null | undefined): string => {
    const n = Number(v) || 0
    return Math.abs(n) < 0.005 ? '0.00' : n.toFixed(2)
  }

  const balanceParts = (params.items || [])
    .map((item) => {
      const code = String(item.account_code || '').trim()
      const d = normAmt(item.debit_balance)
      const c = normAmt(item.credit_balance)
      if (!code || (d === '0.00' && c === '0.00')) return ''
      const partner = String(item.partner_name || '').trim()
      return `${code}|${partner}|${d}|${c}`
    })
    .filter(Boolean)
    .sort()

  const ytdParts = (params.ytdItems || [])
    .map((item) => {
      const code = String(item.account_code || '').trim()
      const d = normAmt(item.debit_balance)
      const c = normAmt(item.credit_balance)
      if (!code || (d === '0.00' && c === '0.00')) return ''
      return `${code}|${d}|${c}`
    })
    .filter(Boolean)
    .sort()

  const canonical = `${params.fiscalYear}@${params.startPeriod}#B:${balanceParts.join(';')}#Y:${ytdParts.join(';')}`
  let hash = 0x811c9dc5
  for (let i = 0; i < canonical.length; i += 1) {
    hash ^= canonical.charCodeAt(i)
    hash = Math.imul(hash, 0x01000193)
  }
  return `ob_${(hash >>> 0).toString(16).padStart(8, '0')}_${balanceParts.length}_${ytdParts.length}`
}

function baselineExportStorageKey(companyId: string, fiscalYear: number, startPeriod: string): string {
  return `solobooks:opening_baseline_export:${companyId}:${fiscalYear}:${startPeriod}`
}

export function loadOpeningBaselineExportReceipt(
  companyId: string | null | undefined,
  fiscalYear: number,
  startPeriod: string,
  expectedFingerprint: string,
): OpeningBaselineExportReceipt | null {
  if (!companyId || !expectedFingerprint || typeof sessionStorage === 'undefined') return null
  try {
    const raw = sessionStorage.getItem(baselineExportStorageKey(companyId, fiscalYear, startPeriod))
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<OpeningBaselineExportReceipt>
    if (
      !parsed ||
      parsed.fingerprint !== expectedFingerprint ||
      (parsed.format !== 'image' && parsed.format !== 'pdf') ||
      typeof parsed.exportedAt !== 'string'
    ) {
      return null
    }
    return {
      format: parsed.format,
      exportedAt: parsed.exportedAt,
      fingerprint: parsed.fingerprint,
      focusCount: Number(parsed.focusCount) || 0,
    }
  } catch {
    return null
  }
}

export function saveOpeningBaselineExportReceipt(
  companyId: string | null | undefined,
  fiscalYear: number,
  startPeriod: string,
  receipt: OpeningBaselineExportReceipt,
): void {
  if (!companyId || typeof sessionStorage === 'undefined') return
  try {
    sessionStorage.setItem(
      baselineExportStorageKey(companyId, fiscalYear, startPeriod),
      JSON.stringify(receipt),
    )
  } catch {
    // 隐私模式或存储满时静默降级为内存态
  }
}

export function clearOpeningBaselineExportReceipt(
  companyId: string | null | undefined,
  fiscalYear: number,
  startPeriod: string,
): void {
  if (!companyId || typeof sessionStorage === 'undefined') return
  try {
    sessionStorage.removeItem(baselineExportStorageKey(companyId, fiscalYear, startPeriod))
  } catch {
    // ignore
  }
}

export interface OpeningBalanceBossSummary {
  /** 货币资金净额（1001 + 1002 + 1012*） */
  cashTotal: number
  /** 资产总计（1xxx / 4xxx 净借方，已自动扣减 1602 累计折旧等备抵科目贷方） */
  assetTotal: number
  /** 负债总计（2xxx 净贷方） */
  liabilityTotal: number
  /** 所有者权益总计（3xxx 净贷方） */
  equityTotal: number
  /** 已填有金额科目数 */
  filledCount: number
}

function round2(val: number): number {
  return Math.round((Number(val) || 0) * 100) / 100
}

/**
 * 老板视角期初概览汇总：把资产负债试算表折叠为「货币资金 / 资产总计 / 负债总计 / 所有者权益」四张核心卡片。
 * 当借贷平衡时满足 资产总计 = 负债总计 + 所有者权益。
 */
export function summarizeOpeningBalances(
  items: Array<{
    account_code: string
    debit_balance?: number | string | null
    credit_balance?: number | string | null
  }>,
): OpeningBalanceBossSummary {
  let cash = 0
  let asset = 0
  let liability = 0
  let equity = 0
  let filledCount = 0

  for (const item of items || []) {
    const code = String(item.account_code || '').trim()
    if (!code) continue
    const debit = Number(item.debit_balance) || 0
    const credit = Number(item.credit_balance) || 0
    if (Math.abs(debit) < 0.005 && Math.abs(credit) < 0.005) continue
    filledCount += 1

    if (code.startsWith('1001') || code.startsWith('1002') || code.startsWith('1012')) {
      cash += debit - credit
    }
    if (code.startsWith('1') || code.startsWith('4')) {
      asset += debit - credit
    } else if (code.startsWith('2')) {
      liability += credit - debit
    } else if (code.startsWith('3')) {
      equity += credit - debit
    }
  }

  return {
    cashTotal: round2(cash),
    assetTotal: round2(asset),
    liabilityTotal: round2(liability),
    equityTotal: round2(equity),
    filledCount,
  }
}
