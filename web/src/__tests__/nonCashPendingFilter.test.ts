/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */
import { describe, expect, it } from 'vitest'
import { isNonCashInternalEntry } from '@/utils/closingWizard'

describe('isNonCashInternalEntry', () => {
  it('excludes fixed-asset depreciation vouchers by category, title, or 1602 credit line', () => {
    expect(
      isNonCashInternalEntry({
        id: 'dep-1',
        title: '计提折旧—MacBook Pro 及 4K 研发显示器组 2026-11',
        category: '折旧',
        direction: 'expense',
        amount: '443.33',
      }),
    ).toBe(true)

    expect(
      isNonCashInternalEntry({
        id: 'dep-2',
        title: '资产月度折旧',
        category: '日常经营',
        voucherLines: {
          debit: [{ accountCode: '5602010', accountName: '管理费用-折旧费', amount: 443.33 }],
          credit: [{ accountCode: '1602', accountName: '累计折旧', amount: 443.33 }],
        },
      }),
    ).toBe(true)

    expect(
      isNonCashInternalEntry({
        id: 'amort-1',
        title: '无形资产摊销 2026-11',
        entryType: 'amortization',
      }),
    ).toBe(true)
  })

  it('keeps normal unpaid expense invoices and manual expenses eligible for payment confirmation', () => {
    expect(
      isNonCashInternalEntry({
        id: 'inv-1',
        title: '办公宽带及软件订阅费-杭州电信',
        category: '信息技术服务费',
        source: 'invoice_import',
        direction: 'expense',
        amount: '380.00',
        voucherLines: {
          debit: [{ accountCode: '5602015', accountName: '管理费用-信息技术服务费', amount: 380 }],
          credit: [{ accountCode: '2241', accountName: '其他应付款', amount: 380 }],
        },
      }),
    ).toBe(false)
  })
})
