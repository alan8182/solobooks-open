/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'
import type { Entry } from '@/api/types'
import {
  canReverseVoucher,
  collectAccountOptions,
  effectiveInvoiceStatus,
  filterAndSortVouchers,
  hasVoucherDocument,
  isAdjustmentVoucher,
  manualReversalReleasesInvoice,
  paginateVouchers,
  resolveEntryVoucherLines,
  summarizeVouchers,
  voucherDocumentStatusLabel,
  type ResolvedVoucherLines,
  type VoucherFilterState,
} from '@/utils/voucherList'

function makeEntry(overrides: Partial<Entry> = {}): Entry {
  return {
    id: 'e-1',
    user_id: 'u-1',
    company_id: 'c-1',
    direction: 'expense',
    amount: 100,
    title: '默认摘要',
    category: '办公',
    occurDate: '2026-07-10',
    period: '2026-07',
    voucherStatus: 'draft',
    ...overrides,
  }
}

function buildLinesMap(entries: Entry[]): Map<string, ResolvedVoucherLines> {
  const map = new Map<string, ResolvedVoucherLines>()
  for (const e of entries) {
    map.set(e.id, resolveEntryVoucherLines(e))
  }
  return map
}

const DEFAULT_FILTERS: VoucherFilterState = {
  month: '',
  accountCode: null,
  status: '',
  billingStatus: null,
  voucherKind: null,
  keyword: '',
  sortBy: 'date_desc',
}

describe('manualReversalReleasesInvoice', () => {
  it('flags invoice-import vouchers and legacy entries carrying an invoice number', () => {
    expect(manualReversalReleasesInvoice(makeEntry({ sourceType: 'invoice_import' }))).toBe(true)
    expect(manualReversalReleasesInvoice(makeEntry({ invoiceNumber: 'INV-2026-001' }))).toBe(true)
  })

  it('does not flag plain manual vouchers or reversal vouchers', () => {
    expect(manualReversalReleasesInvoice(makeEntry({ sourceType: 'manual' }))).toBe(false)
    expect(manualReversalReleasesInvoice(makeEntry({
      entryType: 'reversal',
      sourceType: 'invoice_import',
      invoiceNumber: 'INV-2026-001',
    }))).toBe(false)
    expect(manualReversalReleasesInvoice(null)).toBe(false)
  })
})

describe('voucherList utilities', () => {
  it('prefers authoritative voucherLines (debit before credit) and falls back cleanly when missing', () => {
    const authoritative = makeEntry({
      id: 'auth-1',
      voucherLines: {
        credit: [{ accountCode: '1002', accountName: '银行存款', amount: '113.00' }],
        debit: [
          { accountCode: '5602004', accountName: '管理费用-办公费', amount: '100.00' },
          { accountCode: '2221026', accountName: '应交增值税', amount: '13.00' },
        ],
      },
    })
    const resolvedAuth = resolveEntryVoucherLines(authoritative)
    expect(resolvedAuth.isEstimated).toBe(false)
    expect(resolvedAuth.lines.map((l) => `${l.side}:${l.code}:${l.amount}`)).toEqual([
      'debit:5602004:100',
      'debit:2221026:13',
      'credit:1002:113',
    ])

    const legacyDraft = makeEntry({
      id: 'legacy-1',
      direction: 'expense',
      category: '办公',
      amount: 88,
      payer: 'company_account',
      voucherLines: null,
    })
    const resolvedFallback = resolveEntryVoucherLines(legacyDraft)
    expect(resolvedFallback.isEstimated).toBe(true)
    expect(resolvedFallback.lines).toHaveLength(2)
    expect(resolvedFallback.lines[0]).toMatchObject({ side: 'debit', code: '5602004', amount: 88 })
    expect(resolvedFallback.lines[1]).toMatchObject({ side: 'credit', code: '1002', amount: 88 })
  })

  it('retains the full voucher when filtering by accountCode and filters by doc/kind/keyword', () => {
    const entries: Entry[] = [
      makeEntry({
        id: 'v-1',
        title: '采购打印纸',
        merchant: '得力办公',
        occurDate: '2026-07-05',
        period: '2026-07',
        amount: 200,
        billingStatus: 'has_invoice',
        voucherStatus: 'posted',
        voucherRef: 'VOU-202607-000001',
        voucherLines: {
          debit: [{ accountCode: '5602004', accountName: '管理费用-办公费', amount: '200.00' }],
          credit: [
            {
              accountCode: '1002',
              accountName: '银行存款',
              amount: '200.00',
              auxiliary: { department_name: '综合部' },
            },
          ],
        },
      }),
      makeEntry({
        id: 'v-2',
        direction: 'income',
        title: '未开票咨询款',
        occurDate: '2026-07-10',
        period: '2026-07',
        amount: 1000,
        billingStatus: 'no_invoice',
        voucherStatus: 'draft',
        voucherLines: {
          debit: [{ accountCode: '1002', accountName: '银行存款', amount: '1000.00' }],
          credit: [{ accountCode: '5001', accountName: '主营业务收入', amount: '1000.00' }],
        },
      }),
      makeEntry({
        id: 'v-3',
        title: '期末结转损益',
        occurDate: '2026-07-31',
        period: '2026-07',
        amount: 500,
        entryType: 'closing',
        isClosingTransfer: true,
        voucherStatus: 'posted',
        voucherRef: 'VOU-202607-000002',
        voucherLines: {
          debit: [{ accountCode: '3103', accountName: '本年利润', amount: '500.00' }],
          credit: [{ accountCode: '5602004', accountName: '管理费用-办公费', amount: '500.00' }],
        },
      }),
    ]
    const map = buildLinesMap(entries)

    expect(collectAccountOptions(entries, map).map((o) => o.value)).toEqual([
      '1002',
      '3103',
      '5001',
      '5602004',
    ])

    // 按 5602004 科目筛选应命中 v-1 与 v-3
    const byAccount = filterAndSortVouchers(entries, map, {
      ...DEFAULT_FILTERS,
      accountCode: '5602004',
    })
    expect(byAccount.map((e) => e.id)).toEqual(['v-3', 'v-1'])

    // 按单据状态筛选：未开票收入
    const byNoInvoice = filterAndSortVouchers(entries, map, {
      ...DEFAULT_FILTERS,
      billingStatus: 'no_invoice',
    })
    expect(byNoInvoice.map((e) => e.id)).toEqual(['v-2'])

    // 按凭证类型筛选：结转
    const byClosing = filterAndSortVouchers(entries, map, {
      ...DEFAULT_FILTERS,
      voucherKind: 'closing',
    })
    expect(byClosing.map((e) => e.id)).toEqual(['v-3'])

    // 关键词匹配辅助核算内容（综合部）或科目编码（5001）
    const byAuxKeyword = filterAndSortVouchers(entries, map, {
      ...DEFAULT_FILTERS,
      keyword: '综合部',
    })
    expect(byAuxKeyword.map((e) => e.id)).toEqual(['v-1'])

    const byCodeKeyword = filterAndSortVouchers(entries, map, {
      ...DEFAULT_FILTERS,
      keyword: '5001',
    })
    expect(byCodeKeyword.map((e) => e.id)).toEqual(['v-2'])
  })

  it('summarizes debit and credit totals using integer cents and skips reversed original vouchers', () => {
    const entries: Entry[] = [
      makeEntry({
        id: 'p-1',
        amount: 0.1,
        billingStatus: 'no_document',
        voucherStatus: 'posted',
        voucherRef: 'VOU-202607-000001',
        voucherLines: {
          debit: [{ accountCode: '5602004', accountName: '办公费', amount: '0.10' }],
          credit: [{ accountCode: '1002', accountName: '银行存款', amount: '0.10' }],
        },
      }),
      makeEntry({
        id: 'p-2',
        amount: 0.2,
        direction: 'income',
        billingStatus: 'no_invoice',
        voucherStatus: 'draft',
        voucherLines: {
          debit: [{ accountCode: '1002', accountName: '银行存款', amount: '0.20' }],
          credit: [{ accountCode: '5001', accountName: '主营业务收入', amount: '0.20' }],
        },
      }),
      makeEntry({
        id: 'r-orig',
        amount: 99,
        billingStatus: 'has_invoice',
        voucherStatus: 'reversed',
        voucherRef: 'VOU-202607-000002',
        voucherLines: {
          debit: [{ accountCode: '5602004', accountName: '办公费', amount: '99.00' }],
          credit: [{ accountCode: '1002', accountName: '银行存款', amount: '99.00' }],
        },
      }),
    ]
    const map = buildLinesMap(entries)
    const summary = summarizeVouchers(entries, map)

    expect(summary.voucherCount).toBe(3)
    expect(summary.debitTotal).toBe(0.3)
    expect(summary.creditTotal).toBe(0.3)
    expect(summary.pendingPostCount).toBe(1)
    expect(summary.pendingDocCount).toBe(2)
    expect(summary.uninvoicedCount).toBe(1)
  })

  it('paginates by voucher count without splitting a multi-line voucher across pages', () => {
    const items = ['v1', 'v2', 'v3', 'v4', 'v5']
    expect(paginateVouchers(items, 1, 2)).toEqual({ pageItems: ['v1', 'v2'], safePage: 1, total: 5 })
    expect(paginateVouchers(items, 3, 2)).toEqual({ pageItems: ['v5'], safePage: 3, total: 5 })
    expect(paginateVouchers(items, 9, 2)).toEqual({ pageItems: ['v5'], safePage: 3, total: 5 })
  })

  it('labels internal adjustment/reclassification vouchers and excludes them from pendingDocCount', () => {
    const entries: Entry[] = [
      makeEntry({
        id: 'adj-reclass',
        sourceType: 'reclassification',
        category: '科目重分类',
        billingStatus: undefined,
        voucherStatus: 'posted',
        voucherRef: 'VOU-202612-000001',
      }),
      makeEntry({
        id: 'adj-agent',
        sourceType: 'agent_manual_adjustment',
        category: '科目调账',
        billingStatus: undefined,
        voucherStatus: 'posted',
        voucherRef: 'VOU-202612-000002',
      }),
      makeEntry({
        id: 'adj-partner-merge',
        category: '往来客商合并结转',
        billingStatus: undefined,
        voucherStatus: 'posted',
        voucherRef: 'VOU-202612-000003',
      }),
    ]
    expect(isAdjustmentVoucher(entries[0]!)).toBe(true)
    expect(isAdjustmentVoucher(entries[1]!)).toBe(true)
    expect(isAdjustmentVoucher(entries[2]!)).toBe(true)
    expect(voucherDocumentStatusLabel(entries[0]!)).toBe('内部调账')
    expect(voucherDocumentStatusLabel(entries[1]!)).toBe('内部调账')
    expect(voucherDocumentStatusLabel(entries[2]!)).toBe('内部调账')

    const map = buildLinesMap(entries)
    const summary = summarizeVouchers(entries, map)
    expect(summary.pendingDocCount).toBe(0)
    expect(
      filterAndSortVouchers(entries, map, { ...DEFAULT_FILTERS, billingStatus: 'pending' }),
    ).toEqual([])
  })

  it('prefers invoiceTrackingStatus over reconciled billingStatus', () => {
    const bankIncome = makeEntry({
      id: 'bank-income',
      direction: 'income',
      billingStatus: 'reconciled',
      invoiceTrackingStatus: 'no_invoice',
      voucherStatus: 'posted',
      voucherRef: 'VOU-202612-000010',
    })
    const legacyBankExpense = makeEntry({
      id: 'legacy-bank-expense',
      direction: 'expense',
      billingStatus: 'reconciled',
      voucherStatus: 'posted',
      voucherRef: 'VOU-202612-000011',
    })

    expect(effectiveInvoiceStatus(bankIncome)).toBe('no_invoice')
    expect(hasVoucherDocument(bankIncome)).toBe(false)
    expect(voucherDocumentStatusLabel(bankIncome)).toBe('未开票收入')

    // 历史凭证没有新字段时保留旧语义：已对账不再显示为待补单据
    expect(effectiveInvoiceStatus(legacyBankExpense)).toBe('')
    expect(hasVoucherDocument(legacyBankExpense)).toBe(true)

    const map = buildLinesMap([bankIncome, legacyBankExpense])
    expect(
      filterAndSortVouchers([bankIncome, legacyBankExpense], map, {
        ...DEFAULT_FILTERS,
        billingStatus: 'no_invoice',
      }).map((entry) => entry.id),
    ).toEqual(['bank-income'])
  })

  it('allows red-reversal only for posted non-system, non-reversal vouchers', () => {
    expect(canReverseVoucher(makeEntry({ voucherStatus: 'posted' }))).toBe(true)
    expect(canReverseVoucher(makeEntry({ voucherStatus: 'posted', sourceType: 'reclassification' }))).toBe(true)

    expect(canReverseVoucher(null)).toBe(false)
    expect(canReverseVoucher(makeEntry({ voucherStatus: 'draft' }))).toBe(false)
    expect(canReverseVoucher(makeEntry({ voucherStatus: 'pending_review' }))).toBe(false)
    expect(canReverseVoucher(makeEntry({ voucherStatus: 'reversed' }))).toBe(false)
    expect(canReverseVoucher(makeEntry({ voucherStatus: 'posted', entryType: 'reversal' }))).toBe(false)
    expect(canReverseVoucher(makeEntry({ voucherStatus: 'posted', isReversal: true } as Partial<Entry>))).toBe(false)
    expect(canReverseVoucher(makeEntry({ voucherStatus: 'posted', reversalOf: 'e-orig' } as Partial<Entry>))).toBe(false)
    expect(canReverseVoucher(makeEntry({ voucherStatus: 'posted', entryType: 'opening' }))).toBe(false)
    expect(canReverseVoucher(makeEntry({ voucherStatus: 'posted', entryType: 'closing' }))).toBe(false)
    expect(canReverseVoucher(makeEntry({ voucherStatus: 'posted', isClosingTransfer: true }))).toBe(false)
  })
})
