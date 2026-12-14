/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'
import {
  buildWidgetAccountPills,
  getCashAccountStatus,
  isMultiCashAccountSummary,
  sumAccountsBookBalance,
  type CashAccountItem,
  type CashAccountsSummary,
} from '@/utils/cashAccounts'

function makeAccount(overrides: Partial<CashAccountItem> = {}): CashAccountItem {
  return {
    id: 'ba-1',
    kind: 'bank',
    accountCode: '1002',
    name: '招商银行基本户',
    subLabel: '基本户 · 尾号 5719',
    bankName: '招商银行',
    accountNoLast4: '5719',
    accountType: 'basic',
    isDefault: true,
    isActive: true,
    hasStatements: true,
    bookBalance: 10000,
    bookBalanceText: '10000.00',
    actualBalance: 10000,
    actualBalanceText: '10000.00',
    actualBalanceSource: 'month_statement',
    actualBalanceDate: '2026-11-30',
    difference: 0,
    differenceText: '0.00',
    reconciled: true,
    flowBalanced: true,
    unmatchedCount: 0,
    pendingReviewCount: 0,
    ...overrides,
  }
}

describe('cashAccounts utils', () => {
  it('derives reconciled, diff, and pending statuses consistently', () => {
    expect(getCashAccountStatus(makeAccount()).status).toBe('reconciled')
    expect(getCashAccountStatus(makeAccount({ difference: -500, reconciled: false })).label).toContain('账实差')
    expect(getCashAccountStatus(makeAccount({ actualBalance: null, difference: null })).status).toBe('book_only')
    expect(getCashAccountStatus(makeAccount({ kind: 'alipay', pendingReviewCount: 2 })).status).toBe('pending')
    expect(getCashAccountStatus(makeAccount({ flowBalanced: false })).label).toBe('流水断链')
  })

  it('builds compact widget pills and verifies total book conservation', () => {
    const summary: CashAccountsSummary = {
      month: '2026-11',
      totalBookBalance: 16500,
      totalBookBalanceText: '16500.00',
      bankTotalBookBalance: 12000,
      bankTotalBookBalanceText: '12000.00',
      bankTotalActualBalance: 12000,
      bankTotalActualBalanceText: '12000.00',
      unassignedBankBookBalance: 500,
      unassignedBankBookBalanceText: '500.00',
      inTransitBalance: 1000,
      inTransitBalanceText: '1000.00',
      otherClearingBalance: 0,
      otherClearingBalanceText: '0.00',
      unmatchedBankCount: 0,
      allBankReconciled: true,
      hasBankStatements: true,
      latestBankDate: '2026-11-30',
      isMultiBankAccount: true,
      alipayConfigured: true,
      wechatConfigured: false,
      accounts: [
        makeAccount({ id: 'ba-1', name: '招行基本户', bookBalance: 8000, actualBalance: 8000 }),
        makeAccount({ id: 'ba-2', name: '工行一般户', bookBalance: 4000, actualBalance: 4000, isDefault: false }),
        makeAccount({ id: 'platform:alipay', kind: 'alipay', accountCode: '1012002', name: '企业支付宝', bookBalance: 3000, actualBalance: 3000 }),
        makeAccount({ id: 'cash:1001', kind: 'cash', accountCode: '1001', name: '库存现金', bookBalance: 0, actualBalance: null }),
      ],
    }

    expect(isMultiCashAccountSummary(summary)).toBe(true)
    const pills = buildWidgetAccountPills(summary, 3)
    expect(pills.items.map(i => i.name)).toEqual(['招行基本户', '工行一般户', '企业支付宝'])
    expect(pills.extraCount).toBe(1)
    expect(sumAccountsBookBalance(summary)).toBe(16500)
  })
})
