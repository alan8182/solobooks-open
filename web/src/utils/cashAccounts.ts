/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

export type CashAccountKind = 'bank' | 'alipay' | 'wechat' | 'cash'

export interface CashAccountItem {
  id: string
  kind: CashAccountKind
  accountCode: string
  name: string
  subLabel: string
  bankName: string
  accountNoLast4: string
  accountType: string
  isDefault: boolean
  isActive: boolean
  hasStatements: boolean
  bookBalance: number
  bookBalanceText: string
  actualBalance: number | null
  actualBalanceText: string | null
  actualBalanceSource: string
  actualBalanceDate: string
  actualBalanceMonth?: string
  isPriorMonthSnapshot?: boolean
  difference: number | null
  differenceText: string | null
  reconciled: boolean
  flowBalanced: boolean
  unmatchedCount: number
  pendingReviewCount: number
}

export interface CashAccountsSummary {
  month: string
  totalBookBalance: number
  totalBookBalanceText: string
  bankTotalBookBalance: number
  bankTotalBookBalanceText: string
  bankTotalActualBalance: number
  bankTotalActualBalanceText: string
  unassignedBankBookBalance: number
  unassignedBankBookBalanceText: string
  inTransitBalance: number
  inTransitBalanceText: string
  otherClearingBalance: number
  otherClearingBalanceText: string
  unmatchedBankCount: number
  allBankReconciled: boolean
  hasBankStatements: boolean
  latestBankDate: string
  isMultiBankAccount: boolean
  alipayConfigured: boolean
  wechatConfigured: boolean
  accounts: CashAccountItem[]
}

export interface CashAccountStatusInfo {
  status: 'reconciled' | 'diff' | 'pending' | 'book_only'
  tagType: 'success' | 'error' | 'warning' | 'default'
  label: string
}

const AMOUNT_TOLERANCE = 0.01

/** 统一派生单个资金账户的对账状态与标签，严禁在页面里各自重写判断。 */
export function getCashAccountStatus(item: CashAccountItem): CashAccountStatusInfo {
  if (item.kind === 'cash') {
    return {
      status: 'book_only',
      tagType: 'default',
      label: '账面结余',
    }
  }
  if (item.actualBalance === null || item.actualBalance === undefined) {
    if (item.pendingReviewCount > 0) {
      return {
        status: 'pending',
        tagType: 'warning',
        label: `${item.pendingReviewCount} 笔待确认`,
      }
    }
    return {
      status: 'book_only',
      tagType: 'default',
      label: item.kind === 'bank' ? '待导流水' : '待校准余额',
    }
  }
  if (!item.flowBalanced) {
    return {
      status: 'diff',
      tagType: 'error',
      label: '流水断链',
    }
  }
  const diff = Number(item.difference ?? 0)
  if (Math.abs(diff) > AMOUNT_TOLERANCE) {
    return {
      status: 'diff',
      tagType: 'error',
      label: `账实差 ${formatCompactSigned(diff)}`,
    }
  }
  if (item.unmatchedCount > 0) {
    return {
      status: 'pending',
      tagType: 'warning',
      label: `待核对 ${item.unmatchedCount} 笔`,
    }
  }
  if (item.pendingReviewCount > 0) {
    return {
      status: 'pending',
      tagType: 'warning',
      label: `待确认 ${item.pendingReviewCount} 笔`,
    }
  }
  if (item.isPriorMonthSnapshot) {
    return {
      status: 'pending',
      tagType: 'warning',
      label: `沿用 ${item.actualBalanceMonth || '前期'} 余额`,
    }
  }
  return {
    status: 'reconciled',
    tagType: 'success',
    label: '账实已平',
  }
}

function formatCompactSigned(value: number): string {
  const absText = Math.abs(value).toLocaleString('zh-CN', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })
  return value >= 0 ? `+¥${absText}` : `-¥${absText}`
}

export interface WidgetAccountPill {
  id: string
  name: string
  amount: number
  kind: CashAccountKind
}

/** 为首页卡片生成紧凑分户摘要列表，优先展示实有余额（未导入时展示账面余额）。 */
export function buildWidgetAccountPills(
  summary: CashAccountsSummary | null | undefined,
  maxCount = 3,
): { items: WidgetAccountPill[]; extraCount: number } {
  if (!summary || !Array.isArray(summary.accounts)) {
    return { items: [], extraCount: 0 }
  }
  const visible = summary.accounts.filter(
    acct => acct.isActive || Math.abs(acct.bookBalance) > AMOUNT_TOLERANCE,
  )
  const pills: WidgetAccountPill[] = visible.slice(0, maxCount).map(acct => ({
    id: acct.id,
    name: acct.name,
    amount: acct.actualBalance !== null && acct.actualBalance !== undefined
      ? acct.actualBalance
      : acct.bookBalance,
    kind: acct.kind,
  }))
  return {
    items: pills,
    extraCount: Math.max(0, visible.length - pills.length),
  }
}

/** 计算账户列表中各户账面余额加总（用于勾稽校验展示）。 */
export function sumAccountsBookBalance(summary: CashAccountsSummary | null | undefined): number {
  if (!summary) return 0
  const accountsSum = (summary.accounts || []).reduce(
    (sum, item) => sum + Number(item.bookBalance || 0),
    0,
  )
  return Number(
    (
      accountsSum
      + Number(summary.unassignedBankBookBalance || 0)
      + Number(summary.inTransitBalance || 0)
      + Number(summary.otherClearingBalance || 0)
    ).toFixed(2),
  )
}

/** 供首页等模块判断是否应展示多账户视图（多张银行卡，或含企业支付宝/微信/现金）。 */
export function isMultiCashAccountSummary(summary: CashAccountsSummary | null | undefined): boolean {
  if (!summary) return false
  if (summary.isMultiBankAccount) return true
  const nonBank = (summary.accounts || []).some(a => a.kind !== 'bank')
  return nonBank || (summary.accounts || []).length >= 2
}
