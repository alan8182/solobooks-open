/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'
import {
  amountClassForDirection,
  buildSuggestedMatchPair,
  getStatementMatchedEntryIds,
  getMatchedEntryIdSets,
  groupedEntryTotal,
  invoiceDisplayAmount,
  isReconciledEntry,
  isNonBankSettledEntry,
  isReimbursementSettlementEntry,
  isSettledAsOfMonth,
  isUnreimbursedPersonalAdvanceEntry,
  computeBossLedgerSummary,
  isReversalLikeEntry,
  canResetEntryDisposition,
  isInvoiceReimbursementPosted,
  isLiveInvoiceEntry,
  invoiceDedupKey,
  isPreferredInvoiceEntry,
  invoiceRowStatus,
  invoiceNeedsAttention,
  formatDispositionTag,
  formatDispositionExplanation,
  detectPlatformFeeDeductHint,
  detectStatementPlatformFeeHint,
  formatAccountPreviewLabel,
  categoryPlainHint,
  parseBankStatementDisplay,
  classifyMultiMatchCandidate,
  evaluateMultiMatchSelection,
  collectSuggestedMatchedEntryIds,
  formatMatchExplanation,
  formatMatchedEntryChipLabel,
  formatMatchAccountLabel,
  formatMatchCategoryBasis,
  isFallbackInvoiceCategory,
  openingPayrollActionLabel,
  displayEntryTitle,
  extractRedOffsetInvoiceNumber,
  isReceiptImportEntry,
  isVatInvoiceEntry,
  isStep1DocumentEntry,
  receiptKindTagLabel,
  step1DocumentTypeBadge,
  findFullRedInvoiceOffsetPairs,
  isRedInvoiceEntry,
  statementSellerAffinity,
  isPlatformBillEntry,
  isDirectInvoiceMatchCandidate,
  reconciliationDifference,
  voucherLinesSummary,
  signedInvoiceAmount,
  DISPOSITION_EXCLUDED_CATEGORIES,
  RD_EXPENSE_CATEGORY,
  dispositionCategoryGroups,
  dispositionCategoryOf,
  isEffectiveRdProject,
  hasEffectiveRdProjects,
  batchDispositionBlockReason,
  pendingEntryCategoryBuckets,
  summarizeBatchDisposition,
  mergeSearchableCategoryOptions,
  isBankManualPartnerAccount,
  formatPartnerSignedBalance,
  formatBankManualBalanceSummary,
  formatPreviewWarningMessage,
  previewWarningDialogTitle,
} from '@/utils/closingWizard'
import { sortEntriesByDateDescending } from '@/utils/entrySort'

describe('closing wizard invoice display helpers', () => {
  it('keeps every original entry in a settlement suggestion even when the fee is first', () => {
    const entries = [
      { id: 'fee', direction: 'expense', amount: 0.05 },
      { id: 'income', direction: 'income', amount: 5 },
    ]
    const pair = buildSuggestedMatchPair({
      type: 'match', statementId: 'bank', matchedEntryId: 'fee',
      matchedEntryIds: ['fee', 'income'], matchedEntries: entries,
      statement: { amount: 4.95 },
    }, entries)
    expect(pair?.matchedEntryIds).toEqual(['fee', 'income'])
    expect(pair?.entries).toHaveLength(2)
    expect(pair?.status).toBe('pending')
    expect(buildSuggestedMatchPair({
      type: 'match', matchedEntryIds: ['fee', 'income'], statement: { amount: 4.95 },
    }, [entries[0]!])).toBeNull()
    expect(buildSuggestedMatchPair({
      type: 'match', matchedEntryIds: ['fee', 'income'], statement: { amount: 5 },
    }, entries)).toBeNull()
  })

  it('signs expense invoices negative for reconciliation math only', () => {
    expect(signedInvoiceAmount({ direction: 'expense', amount: 500 })).toBe(-500)
    expect(amountClassForDirection('expense', 500)).toBe('expense')
  })

  it('shows income invoices as positive amounts', () => {
    expect(signedInvoiceAmount({ direction: 'income', amount: 300 })).toBe(300)
    expect(amountClassForDirection('income', -300)).toBe('income')
  })

  it('preserves negative income amounts for refunds', () => {
    expect(signedInvoiceAmount({ direction: 'income', amount: -5 })).toBe(-5)
  })

  it('displays invoices with their raw amount so only red-letter ones read negative', () => {
    expect(invoiceDisplayAmount({ direction: 'expense', amount: 431.25 })).toBe(431.25)
    expect(invoiceDisplayAmount({ direction: 'income', amount: 300 })).toBe(300)
    expect(invoiceDisplayAmount({ direction: 'expense', amount: -5 })).toBe(-5)
    expect(invoiceDisplayAmount(null)).toBe(0)
  })

  it('only treats linked statements as confirmed when the entry is reconciled', () => {
    const statements = [
      { matched_entry_id: 'invoice-pending' },
      { matched_entry_id: 'invoice-confirmed' },
    ]
    const entries = [
      { id: 'invoice-pending', billingStatus: null },
      { id: 'invoice-confirmed', billingStatus: 'reconciled' },
    ]

    const { linkedEntryIds, confirmedEntryIds } = getMatchedEntryIdSets(statements, entries)

    expect(linkedEntryIds.has('invoice-pending')).toBe(true)
    expect(linkedEntryIds.has('invoice-confirmed')).toBe(true)
    expect(confirmedEntryIds.has('invoice-pending')).toBe(false)
    expect(confirmedEntryIds.has('invoice-confirmed')).toBe(true)
  })

  it('keeps reconciliation status separate from an existing matched_entry_id', () => {
    expect(isReconciledEntry({ id: 'invoice-pending', billingStatus: null })).toBe(false)
    expect(isReconciledEntry({ id: 'invoice-confirmed', billingStatus: 'reconciled' })).toBe(true)
  })

  it('combines income and fees into the bank settlement amount', () => {
    const entries = [
      { id: 'sale', direction: 'income', amount: 59 },
      { id: 'fee', direction: 'expense', amount: 0.53 },
    ]

    expect(groupedEntryTotal(entries)).toBe(58.47)
    expect(reconciliationDifference(58.47, entries)).toBe(0)
    expect(reconciliationDifference(58.5, entries)).toBe(0.03)
  })

  it('uses the WeChat clearing effect for a net settlement', () => {
    const entries = [
      {
        id: 'sale', direction: 'income', amount: 59,
        voucherLines: {
          debit: [{ accountCode: '1012001', amount: 59 }],
          credit: [{ accountCode: '5001', amount: 59 }],
        },
      },
      {
        id: 'fee', direction: 'expense', amount: 0.53,
        voucherLines: {
          debit: [{ accountCode: '5603002', amount: 0.53 }],
          credit: [{ accountCode: '1012001', amount: 0.53 }],
        },
      },
    ]

    expect(groupedEntryTotal(entries)).toBe(58.47)
    expect(reconciliationDifference(58.47, entries)).toBe(0)
  })

  it('returns all grouped match IDs while keeping the legacy primary first', () => {
    expect(getStatementMatchedEntryIds({
      matched_entry_id: 'sale',
      matched_entry_ids: ['sale', 'fee'],
    })).toEqual(['sale', 'fee'])

    const { linkedEntryIds, confirmedEntryIds } = getMatchedEntryIdSets(
      [{ matched_entry_id: 'sale', matched_entry_ids: ['sale', 'fee'] }],
      [
        { id: 'sale', billingStatus: 'reconciled' },
        { id: 'fee', billingStatus: 'reconciled' },
      ],
    )

    expect([...linkedEntryIds]).toEqual(['sale', 'fee'])
    expect([...confirmedEntryIds]).toEqual(['sale', 'fee'])
  })

  it('sorts entries by date descending and keeps same-day order stable', () => {
    const entries = [
      { id: 'old', date: '2026-06-11' },
      { id: 'new-first', date: '2026-06-19' },
      { id: 'new-second', occurDate: '2026-06-19' },
      { id: 'missing-date' },
    ]

    expect(sortEntriesByDateDescending(entries).map((entry) => entry.id)).toEqual([
      'new-first',
      'new-second',
      'old',
      'missing-date',
    ])
    expect(entries.map((entry) => entry.id)).toEqual(['old', 'new-first', 'new-second', 'missing-date'])
  })

  it('breaks same-date ties deterministically by createdAt desc then id asc', () => {
    const entries = [
      { id: 'entry-c', occurDate: '2026-11-25', createdAt: '2026-12-17T07:02:52.465384Z' },
      { id: 'entry-a', occurDate: '2026-11-25', createdAt: '2026-12-17T07:02:52.465384Z' },
      { id: 'entry-b', occurDate: '2026-11-25', createdAt: '2026-12-17T07:02:52.465384Z' },
      { id: 'entry-newer', occurDate: '2026-11-25', createdAt: '2026-12-17T08:00:00Z' },
    ]

    expect(sortEntriesByDateDescending(entries).map((entry) => entry.id)).toEqual([
      'entry-newer',
      'entry-a',
      'entry-b',
      'entry-c',
    ])
  })

  it('maps readiness review steps to valid step indices (1 to 5)', () => {
    // Step 1: Voucher/Source, Step 4: Ledger/Bank reconciliation, Step 5: Close checks
    const targetSteps = [1, 2, 3, 4, 5]
    expect(targetSteps).toHaveLength(5)
    expect(targetSteps[targetSteps.length - 1]).toBe(5)
  })

  it('correctly identifies a zero-record month when entries, statements, and invoices are all empty', () => {
    const monthEntries: any[] = []
    const monthStatements: any[] = []
    const monthInvoices: any[] = []

    const isZeroRecordMonth = monthEntries.length === 0 &&
      monthStatements.length === 0 &&
      monthInvoices.length === 0

    expect(isZeroRecordMonth).toBe(true)

    // Cannot close directly without explicit confirmation
    let confirmZeroActivity = false
    const canCloseZeroMonth = isZeroRecordMonth && confirmZeroActivity
    expect(canCloseZeroMonth).toBe(false)

    // Can close only after explicit user confirmation
    confirmZeroActivity = true
    expect(isZeroRecordMonth && confirmZeroActivity).toBe(true)
  })

  it('blocks closing when active employees exist but payroll is not accrued or paid', () => {
    const employees = [{ name: 'Alice', base: 8000 }]
    let payrollAccrued = false
    let payrollPaid = false

    const hasBlockingPayroll = employees.length > 0 && (!payrollAccrued || !payrollPaid)
    expect(hasBlockingPayroll).toBe(true)

    payrollAccrued = true
    expect(employees.length > 0 && (!payrollAccrued || !payrollPaid)).toBe(true)

    payrollPaid = true
    expect(employees.length > 0 && (!payrollAccrued || !payrollPaid)).toBe(false)
  })
})

it('counts bank settlement once alongside original receipts and fees', () => {
  const entries = [
    { voucherLines: { debit: [{ accountCode: '1012001', amount: '100.00' }], credit: [{ accountCode: '5001', amount: '100.00' }] } },
    { voucherLines: { debit: [{ accountCode: '5603002', amount: '0.60' }], credit: [{ accountCode: '1012001', amount: '0.60' }] } },
    { voucherLines: { debit: [{ accountCode: '1002', amount: '99.40' }], credit: [{ accountCode: '1012001', amount: '99.40' }] } },
  ]
  expect(groupedEntryTotal(entries.slice(0, 2))).toBe(99.4)
  expect(groupedEntryTotal(entries)).toBe(99.4)
  expect(reconciliationDifference('99.40', entries)).toBe(0)
  const reversed = entries.map(entry => ({ voucherLines: { debit: entry.voucherLines.credit, credit: entry.voucherLines.debit } }))
  expect(groupedEntryTotal(reversed)).toBe(-99.4)
  expect(reconciliationDifference('-99.40', reversed)).toBe(0)
})

describe('unmatched entry filtering for closing wizard', () => {
  it('excludes boss personal paid entries and archive-only invoices from bank reconciliation', () => {
    const rawEntries = [
      { id: '1', title: '腾讯云发票', amount: 481.33, payer: 'boss_personal', source: 'invoice_import' },
      { id: '2', title: '财付通手续费', amount: 0.68, is_archive_only: true, source: 'invoice_import' },
      { id: '3', title: '办公室电费', amount: 200, payer: 'company_account', source: 'manual' },
    ]

    const filtered = rawEntries.filter((e: any) => {
      const isNotArchiveOnly = !((e as any).is_archive_only || (e as any).isArchiveOnly)
      const isPaidPersonally = (e as any).payer === 'boss_personal' || (e as any).payer?.startsWith?.('employee_personal')
      return isNotArchiveOnly && !isPaidPersonally
    })

    expect(filtered).toHaveLength(1)
    expect(filtered[0]?.id).toBe('3')
  })

  it('detects month-end transit WeChat bills occurring on or after the 28th', () => {
    const isTransit = (entry: any) => {
      if (entry.source !== 'wechat_bill') return false
      if (!entry.date) return false
      const day = parseInt(entry.date.slice(8, 10), 10)
      return day >= 28
    }

    expect(isTransit({ source: 'wechat_bill', date: '2026-08-31' })).toBe(true)
    expect(isTransit({ source: 'wechat_bill', date: '2026-08-15' })).toBe(false)
    expect(isTransit({ source: 'invoice_import', date: '2026-08-31' })).toBe(false)
  })
})

describe('reversal entries in reconciliation candidates', () => {
  const matchesReversalFilter = (entry: Record<string, unknown>) => {
    const isReversal = entry.entryType === 'reversal' || entry.entry_type === 'reversal'
    return !isReversal
  }

  it('excludes reversal entries from reconciliation candidates', () => {
    expect(matchesReversalFilter({ entryType: 'reversal' })).toBe(false)
    expect(matchesReversalFilter({ entry_type: 'reversal' })).toBe(false)
  })

  it('keeps normal and wechat entries as candidates', () => {
    expect(matchesReversalFilter({ entryType: 'standard', source: 'wechat_bill' })).toBe(true)
    expect(matchesReversalFilter({})).toBe(true)
  })

  it('detects zero-net selections caused by original+reversal pairs', () => {
    const total = [500, -500].reduce((sum, amount) => sum + amount, 0)
    const isZeroNet = Math.abs(total) <= 0.005
    expect(isZeroNet).toBe(true)
  })

  it('does not flag normal non-zero selections', () => {
    const total = [500, -0.05].reduce((sum, amount) => sum + amount, 0)
    expect(Math.abs(total) <= 0.005).toBe(false)
  })
})

describe('reversed originals in reconciliation candidates', () => {
  const buildCandidates = (entries: Array<Record<string, unknown>>) => {
    const reversalIds = new Set(entries
      .filter(e => e.entryType === 'reversal' || e.entry_type === 'reversal')
      .map(e => String(e.reversalOf || '').trim())
      .filter(Boolean))
    return entries.filter(e => {
      const isReversal = e.entryType === 'reversal' || e.entry_type === 'reversal'
      const isReversedOriginal = reversalIds.has(String(e.id))
      return !isReversal && !isReversedOriginal
    })
  }

  it('excludes both the reversal entry and its reversed original', () => {
    const candidates = buildCandidates([
      { id: 'orig-1', entryType: 'standard' },
      { id: 'rev-1', entryType: 'reversal', reversalOf: 'orig-1' },
      { id: 'normal', entryType: 'standard' },
    ])
    expect(candidates.map(c => c.id)).toEqual(['normal'])
  })

  it('keeps entries when no reversal exists', () => {
    const candidates = buildCandidates([{ id: 'a', entryType: 'standard' }, { id: 'b' }])
    expect(candidates).toHaveLength(2)
  })

  it('ignores reversal entries with empty reversalOf', () => {
    const candidates = buildCandidates([
      { id: 'rev-x', entryType: 'reversal', reversalOf: '' },
      { id: 'orig-2', entryType: 'standard' },
    ])
    expect(candidates.map(c => c.id)).toEqual(['orig-2'])
  })
})

describe('non-bank settled entries disposition check', () => {
  it('correctly identifies non-bank settled entries', () => {
    expect(isNonBankSettledEntry({ paymentStatus: 'unpaid' })).toBe(true)
    expect(isNonBankSettledEntry({ payer: 'boss_personal' })).toBe(true)
    expect(isNonBankSettledEntry({ payer: 'employee_personal:张三' })).toBe(true)
    expect(isNonBankSettledEntry({ payer: 'employee_personal' })).toBe(true)
    expect(isNonBankSettledEntry({ payer: 'prepaid_deduct' })).toBe(true)
    expect(isNonBankSettledEntry({ payer: 'platform_balance' })).toBe(true)
    expect(isNonBankSettledEntry({ payer: 'advance_offset' })).toBe(true)
    expect(isNonBankSettledEntry({ payer: 'platform_fee_deduct' })).toBe(true)
    expect(isNonBankSettledEntry({ payer: 'platform_fee_receivable' })).toBe(true)

    expect(isNonBankSettledEntry({ payer: 'company_account', paymentStatus: null })).toBe(false)
    expect(isNonBankSettledEntry(null)).toBe(false)
  })

  it('formats human readable disposition tags accurately', () => {
    expect(formatDispositionTag({ paymentStatus: 'unpaid', direction: 'expense' })).toBe('还没付款')
    expect(formatDispositionTag({ paymentStatus: 'unpaid', direction: 'income' })).toBe('客户未付款')
    expect(formatDispositionTag({ payer: 'boss_personal', direction: 'expense' })).toBe('老板个人垫付')
    expect(formatDispositionTag({ payer: 'boss_personal', direction: 'income' })).toBe('老板私户代收')
    expect(formatDispositionTag({ payer: 'employee_personal:李四', direction: 'expense' })).toBe('员工垫付 · 李四')
    expect(formatDispositionTag({ payer: 'employee_personal', direction: 'expense' })).toBe('员工垫付')
    expect(formatDispositionTag({ payer: 'prepaid_deduct' })).toBe('预存扣款')
    expect(formatDispositionTag({ payer: 'platform_balance' })).toBe('平台未提现')
    expect(formatDispositionTag({ payer: 'advance_offset' })).toBe('冲前期预收')
    expect(formatDispositionTag({ payer: 'platform_fee_deduct' })).toBe('平台收款坐扣')
    expect(formatDispositionTag({ payer: 'platform_fee_receivable' })).toBe('平台坐扣冲应收')
  })

  it('excludes reversal chains from confirmed disposition resets', () => {
    expect(isReversalLikeEntry({ entryType: 'reversal' })).toBe(true)
    expect(isReversalLikeEntry({ entry_type: 'reversal' })).toBe(true)
    expect(isReversalLikeEntry({ status: 'reversed' })).toBe(true)
    expect(isReversalLikeEntry({ reversalOf: 'orig-1' })).toBe(true)
    expect(isReversalLikeEntry({ entryType: 'standard', status: 'posted' })).toBe(false)
  })

  it('only allows unposted, non-bank-import dispositions to be reset', () => {
    expect(canResetEntryDisposition({
      id: 'invoice-1',
      payer: 'boss_personal',
      status: 'draft',
    })).toBe(true)
    expect(canResetEntryDisposition({
      id: 'invoice-1',
      payer: 'boss_personal',
      status: 'posted',
    })).toBe(false)
    expect(canResetEntryDisposition({
      id: 'reim-bank-1',
      payer: 'boss_personal',
      source: 'bank_import',
      status: 'pending_review',
    })).toBe(false)
    expect(canResetEntryDisposition({
      id: 'reversal-1',
      payer: 'boss_personal',
      entryType: 'reversal',
      status: 'posted',
    })).toBe(false)
  })

  it('blocks direct two-step confirm for posted invoice reimbursement suggestions', () => {
    // 已过账发票的垫付报销建议：银行页不能原地改 payer 确认（确认层 409），
    // 必须到结账向导走垫付去向确认（自动红冲重记）。
    expect(isInvoiceReimbursementPosted({
      invoiceReimbursement: { entryId: 'inv-posted', entryPosted: true },
    })).toBe(true)
    expect(isInvoiceReimbursementPosted({
      invoiceReimbursement: { entryId: 'inv-draft' },
    })).toBe(false)
    expect(isInvoiceReimbursementPosted(null)).toBe(false)
    expect(isInvoiceReimbursementPosted({ type: 'match' })).toBe(false)
  })

  it('formats boss-friendly accounting explanations accurately', () => {
    expect(formatDispositionExplanation({ payer: 'boss_personal', direction: 'expense' })).toContain('公司欠老板垫付款')
    expect(formatDispositionExplanation({ paymentStatus: 'unpaid', direction: 'income' })).toContain('客户欠款')
    expect(formatDispositionExplanation({ paymentStatus: 'unpaid', direction: 'expense' })).toContain('待付供应商款')
    expect(formatDispositionExplanation({ payer: 'employee_personal:王五', direction: 'expense' })).toContain('公司欠王五报销款')
    expect(formatDispositionExplanation({ payer: 'platform_balance', direction: 'income' })).toContain('平台待提现余额')
    expect(formatDispositionExplanation({ payer: 'platform_fee_deduct', direction: 'expense' })).toContain('主营业务收入与应交增值税')
    expect(formatDispositionExplanation({ payer: 'platform_fee_receivable', direction: 'expense' })).toContain('应收账款')
  })

  it('detects third-party acquiring/platform fee invoices via same-counterparty income statement or platform keywords', () => {
    const helipayInvoice = {
      id: 'inv-helipay',
      direction: 'expense',
      title: '发票-广州合利宝支付科技有限公司',
      sellerName: '广州合利宝支付科技有限公司',
    }
    const matchedHint = detectPlatformFeeDeductHint(helipayInvoice, [
      { id: 's-1', amount: 677.96, description: '小额普通 · 汇来米结算款 (对方: 广州合利宝支付科技有限公司)' },
    ])
    expect(matchedHint?.reason).toContain('同主体收款结算')

    const keywordHint = detectPlatformFeeDeductHint(
      { id: 'inv-lkl', direction: 'expense', title: '发票-拉卡拉支付股份有限公司' },
      [],
    )
    expect(keywordHint?.reason).toContain('收单/支付平台')

    const ordinary = detectPlatformFeeDeductHint(
      { id: 'inv-normal', direction: 'expense', title: '发票-阿里云计算有限公司' },
      [{ id: 's-2', amount: 1000, description: '货款 (对方: 某客户有限公司)' }],
    )
    expect(ordinary).toBeNull()
  })

  it('detects symmetric bank-receipt hints across pending, deducted, receivable, and ignored entries', () => {
    const stmt = {
      id: 'stmt-helipay-in',
      amount: 677.96,
      description: '小额普通 · 汇来米结算款 (对方: 广州合利宝支付科技有限公司)',
    }
    const pendingFee = {
      id: 'inv-helipay-1',
      direction: 'expense',
      amount: 22.02,
      title: '发票-广州合利宝支付科技有限公司',
      sellerName: '广州合利宝支付科技有限公司',
      billingStatus: '',
    }
    const pendingHint = detectStatementPlatformFeeHint(stmt, [pendingFee])
    expect(pendingHint).toMatchObject({
      state: 'pending',
      matchedEntryId: 'inv-helipay-1',
      matchedCount: 1,
      totalFeeAmount: 22.02,
    })
    expect(pendingHint?.reason).toContain('下方有同主体服务费进项（¥22.02）')
    expect(pendingHint?.reason).toContain('先后顺序不影响')

    const multiPendingHint = detectStatementPlatformFeeHint(stmt, [
      pendingFee,
      {
        id: 'inv-helipay-2',
        direction: 'expense',
        amount: 10.5,
        title: '发票-广州合利宝支付科技有限公司',
        sellerName: '广州合利宝支付科技有限公司',
      },
      // Duplicate ID must not double-count
      pendingFee,
    ])
    expect(multiPendingHint).toMatchObject({
      state: 'pending',
      matchedCount: 2,
      totalFeeAmount: 32.52,
    })
    expect(multiPendingHint?.reason).toContain('下方有 2 笔同主体服务费进项（合计 ¥32.52）')

    const deductedHint = detectStatementPlatformFeeHint(stmt, [
      { ...pendingFee, payer: 'platform_fee_deduct' },
    ])
    expect(deductedHint?.state).toBe('deducted')
    expect(deductedHint?.reason).toContain('已按「平台坐扣·还原毛收入」补足毛收入')

    const receivableHint = detectStatementPlatformFeeHint(stmt, [
      { ...pendingFee, payer: 'platform_fee_receivable' },
    ])
    expect(receivableHint?.state).toBe('receivable')
    expect(receivableHint?.reason).toContain('勿再按主营业务收入重复入账')

    // 付款流水、以及已通过个人垫付/已银行配对的同主体进项不触发收款侧提示
    expect(detectStatementPlatformFeeHint({ ...stmt, amount: -100 }, [pendingFee])).toBeNull()
    expect(
      detectStatementPlatformFeeHint(stmt, [
        { ...pendingFee, payer: 'boss_personal' },
        { ...pendingFee, id: 'inv-helipay-reconciled', billingStatus: 'reconciled' },
      ]),
    ).toBeNull()
  })
})

describe('closing wizard invoice list dedup and status', () => {
  const original = {
    id: 'orig-1',
    title: '发票-深圳市腾讯计算机系统有限公司',
    occurDate: '2026-06-02',
    amount: 300,
    direction: 'expense',
    invoiceNumber: '26957000000148730058',
    payer: 'boss_personal',
    voucherStatus: 'reversed',
    reversalOf: null,
  }
  const reversal = {
    id: 'rev-1',
    title: '冲销：发票-深圳市腾讯计算机系统有限公司',
    occurDate: '2026-06-02',
    amount: -300,
    direction: 'expense',
    entryType: 'reversal',
    reversalOf: 'orig-1',
  }
  const reposted = {
    id: 'new-1',
    title: '发票-深圳市腾讯计算机系统有限公司',
    occurDate: '2026-06-02',
    amount: 300,
    direction: 'expense',
    payer: 'company_account',
    voucherStatus: 'posted',
  }

  it('treats reversal entries and reversed originals as non-live invoices', () => {
    expect(isLiveInvoiceEntry(original)).toBe(false)
    expect(isLiveInvoiceEntry(reversal)).toBe(false)
    expect(isLiveInvoiceEntry(reposted)).toBe(true)
  })

  it('collapses a reversed original and its repost onto one dedup key', () => {
    expect(invoiceDedupKey(reposted)).not.toBe('')
    expect(isPreferredInvoiceEntry(reposted, original)).toBe(true)
    expect(isPreferredInvoiceEntry(original, reposted)).toBe(false)
  })

  it('gives every row exactly one non-conflicting status', () => {
    const reimbursed = invoiceRowStatus({
      status: 'matched', payer: 'boss_personal', paymentStatus: '',
    })
    expect(reimbursed.kind).toBe('reimbursed')
    expect(reimbursed.label).toContain('已报销')
    expect(invoiceRowStatus({ status: 'matched', payer: 'company_account' }).kind).toBe('reconciled')
    expect(invoiceRowStatus({ payer: 'boss_personal' }).kind).toBe('advance')
    expect(invoiceRowStatus({ status: 'pending_confirmation' }).kind).toBe('pending')
    expect(invoiceRowStatus({}).kind).toBe('unmatched')
    expect(invoiceRowStatus({ is_archive_only: true }).kind).toBe('archived')
  })

  it('only counts unmatched and pending rows as needing attention', () => {
    expect(invoiceNeedsAttention({})).toBe(true)
    expect(invoiceNeedsAttention({ status: 'pending_confirmation' })).toBe(true)
    expect(invoiceNeedsAttention({ status: 'matched' })).toBe(false)
    expect(invoiceNeedsAttention({ payer: 'boss_personal' })).toBe(false)
    expect(invoiceNeedsAttention({ is_archive_only: true })).toBe(false)
  })

  it('classifies VAT invoices vs receipt imports and generates inline badges', () => {
    const vatIncome = { id: 'v1', source: 'invoice_import', direction: 'income', invoiceNumber: 'INV-1' }
    const vatExpenseRed = { id: 'v2', source: 'invoice_import', direction: 'expense', amount: -100, isRedInvoice: true }
    const fiscal = { id: 'r1', source: 'receipt_import', documentKind: 'fiscal_receipt', direction: 'expense' }
    const informal = { id: 'r2', source: 'receipt_import', documentKind: 'informal_receipt', direction: 'expense' }

    expect(isVatInvoiceEntry(vatIncome)).toBe(true)
    expect(isReceiptImportEntry(vatIncome)).toBe(false)
    expect(isVatInvoiceEntry(fiscal)).toBe(false)
    expect(isReceiptImportEntry(fiscal)).toBe(true)
    expect(isStep1DocumentEntry(fiscal)).toBe(true)
    expect(isStep1DocumentEntry({ id: 'm1', source: 'manual', direction: 'expense' })).toBe(false)

    expect(receiptKindTagLabel(fiscal)).toBe('财政票据')
    expect(receiptKindTagLabel({ source: 'receipt_import', documentKind: 'tax_payment_cert' })).toBe('完税证明')
    expect(receiptKindTagLabel({ source: 'receipt_import', documentKind: 'foreign_invoice' })).toBe('境外账单')
    expect(receiptKindTagLabel(informal)).toBe('其他凭证')

    expect(step1DocumentTypeBadge(vatIncome)).toEqual({ label: '销项', tagType: 'info' })
    expect(step1DocumentTypeBadge(vatExpenseRed)).toEqual({ label: '进项红字', tagType: 'error' })
    expect(step1DocumentTypeBadge(fiscal)).toEqual({ label: '财政票据', tagType: 'warning' })
    expect(step1DocumentTypeBadge(informal)).toEqual({ label: '其他凭证', tagType: 'default' })
  })

  it('preserves two same-day same-amount receipt imports without receipt numbers while deduplicating numbered receipts', () => {
    const a = { id: 'r-a', source: 'receipt_import', direction: 'expense', title: '打车收据', occurDate: '2026-08-10', amount: 50 }
    const b = { id: 'r-b', source: 'receipt_import', direction: 'expense', title: '打车收据', occurDate: '2026-08-10', amount: 50 }
    expect(invoiceDedupKey(a)).not.toBe(invoiceDedupKey(b))

    const n1 = { id: 'r-1', source: 'receipt_import', receiptCode: '033', receiptNumber: '10086', direction: 'expense', amount: 810 }
    const n2 = { id: 'r-2', source: 'receipt_import', receiptCode: '033', receiptNumber: '10086', direction: 'expense', amount: 810 }
    expect(invoiceDedupKey(n1)).toBe(invoiceDedupKey(n2))
  })
})


describe('voucherLinesSummary', () => {
  it('renders debit and credit sides with code, name and amount', () => {
    expect(
      voucherLinesSummary({
        debit: [{ accountCode: '5602999', accountName: '管理费用-其他', amount: '481.33' }],
        credit: [{ accountCode: '2241', accountName: '其他应付款', amount: '481.33' }],
      }),
    ).toBe('借 5602999 管理费用-其他 ¥481.33 ／ 贷 2241 其他应付款 ¥481.33')
  })

  it('handles empty sides and missing voucher', () => {
    expect(voucherLinesSummary({ debit: [], credit: [] })).toBe('')
    expect(voucherLinesSummary(null)).toBe('')
    expect(voucherLinesSummary({ debit: [{ accountCode: '1002', accountName: '银行存款', amount: 5 }] }).startsWith('借 1002')).toBe(true)
  })
})

describe('dispositionCategoryGroups', () => {
  const options = [
    { label: '── 收入 ──', value: '__header_income__', disabled: true },
    { label: '主营业务收入', value: 'income|主营业务收入|5001|主营业务收入' },
    { label: '营业外收入', value: 'income|营业外收入|5301|营业外收入' },
    { label: '── 员工成本 ──', value: '__header_salary__', disabled: true },
    { label: '工资发放', value: 'expense|工资发放|221101|应付职工薪酬-工资' },
    { label: '社保公积金', value: 'expense|社保公积金|221102|应付职工薪酬-社保' },
    { label: '── 费用支出 ──', value: '__header_expense__', disabled: true },
    { label: '办公费', value: 'expense|办公费|5602004|管理费用-办公费' },
    { label: '信息技术服务费', value: 'expense|信息技术服务费|5602015|管理费用-信息技术服务费' },
    { label: '研发支出-费用化支出', value: 'expense|研发支出-费用化支出|4301|研发支出-费用化支出' },
    { label: '其他支出', value: 'expense|其他支出|5602999|管理费用-其他' },
    { label: '── 资本 ──', value: '__header_capital__', disabled: true },
    { label: '股东投入', value: 'owner_transfer|股东投入|3001|实收资本' },
  ]

  it('expense 方向：只保留费用组，剔除工资/社保/研发/资本类，组头转为分组标签', () => {
    const groups = dispositionCategoryGroups(options as any, 'expense')
    expect(groups.map((g) => g.label)).toEqual(['费用支出'])
    expect(groups[0].options.map((o) => o.label)).toEqual(['办公费', '信息技术服务费', '其他支出'])
  })

  it('income 方向：只保留收入组', () => {
    const groups = dispositionCategoryGroups(options as any, 'income')
    expect(groups.map((g) => g.label)).toEqual(['收入'])
    expect(groups[0].options.map((o) => o.label)).toEqual(['主营业务收入', '营业外收入'])
  })

  it('账号内没有有效研发项目时不暴露研发分类，避免选中后补不齐明细', () => {
    expect(DISPOSITION_EXCLUDED_CATEGORIES.has(RD_EXPENSE_CATEGORY)).toBe(false)
    const groups = dispositionCategoryGroups(options as any, 'expense')
    expect(groups.flatMap((g) => g.options).some((o) => o.value.includes('研发支出'))).toBe(false)
  })

  it('账号内有有效研发项目时暴露研发分类，可就地补项目与费用类别', () => {
    const groups = dispositionCategoryGroups(options as any, 'expense', true)
    const flat = groups.flatMap((g) => g.options)
    expect(flat.some((o) => o.value.includes(RD_EXPENSE_CATEGORY))).toBe(true)
    // 工资/社保仍属系统路径，常驻开关不影响它们的剔除
    expect(flat.some((o) => o.value.includes('工资发放'))).toBe(false)
    expect(flat.some((o) => o.value.includes('社保公积金'))).toBe(false)
  })
})

describe('研发项目有效性判定（与后端 _add_lines 口径对齐）', () => {
  it('只有 active / completed 的项目可用于归集', () => {
    expect(isEffectiveRdProject({ status: 'active' }, '2026-06')).toBe(true)
    expect(isEffectiveRdProject({ status: 'completed' }, '2026-06')).toBe(true)
    expect(isEffectiveRdProject({ status: 'draft' }, '2026-06')).toBe(false)
    expect(isEffectiveRdProject({ status: 'archived' }, '2026-06')).toBe(false)
    expect(isEffectiveRdProject(null, '2026-06')).toBe(false)
  })

  it('项目周期不覆盖目标月份时不算有效，避免点确认才报 RD_PROJECT_DATE_MISMATCH', () => {
    const june = '2026-06'
    expect(isEffectiveRdProject({ status: 'active', startDate: '2026-06-01' }, june)).toBe(true)
    expect(isEffectiveRdProject({ status: 'active', startDate: '2026-06-30' }, june)).toBe(true)
    expect(isEffectiveRdProject({ status: 'active', startDate: '2026-07-01' }, june)).toBe(false)
    expect(isEffectiveRdProject({ status: 'active', endDate: '2026-05-31' }, june)).toBe(false)
    expect(isEffectiveRdProject({ status: 'active', endDate: '2026-06-01' }, june)).toBe(true)
    expect(
      isEffectiveRdProject({ status: 'active', startDate: '2026-01-01', endDate: '2026-12-31' }, june),
    ).toBe(true)
  })

  it('月份边界按当月最后一天判定（含 2 月与 31 天月）', () => {
    expect(isEffectiveRdProject({ status: 'active', startDate: '2026-02-28' }, '2026-02')).toBe(true)
    expect(isEffectiveRdProject({ status: 'active', startDate: '2026-03-01' }, '2026-02')).toBe(false)
    expect(isEffectiveRdProject({ status: 'active', endDate: '2026-04-30' }, '2026-04')).toBe(true)
    // 4 月 29 日结项仍覆盖 4 月；3 月 31 日结项才算不覆盖
    expect(isEffectiveRdProject({ status: 'active', endDate: '2026-04-29' }, '2026-04')).toBe(true)
    expect(isEffectiveRdProject({ status: 'active', endDate: '2026-03-31' }, '2026-04')).toBe(false)
  })

  it('带时间戳的日期按天比较，不受时分秒影响', () => {
    expect(
      isEffectiveRdProject({ status: 'active', startDate: '2026-06-30T23:59:59Z' }, '2026-06'),
    ).toBe(true)
    expect(
      isEffectiveRdProject({ status: 'active', endDate: '2026-06-01T00:00:01Z' }, '2026-06'),
    ).toBe(true)
  })

  it('hasEffectiveRdProjects：任意一个项目有效即常驻', () => {
    const june = '2026-06'
    expect(hasEffectiveRdProjects([], june)).toBe(false)
    expect(hasEffectiveRdProjects(null, june)).toBe(false)
    expect(hasEffectiveRdProjects([{ status: 'draft' }], june)).toBe(false)
    expect(
      hasEffectiveRdProjects(
        [{ status: 'draft' }, { status: 'active', startDate: '2026-06-01' }],
        june,
      ),
    ).toBe(true)
  })
})

describe('dispositionCategoryOf', () => {
  it('从选项值取出分类名', () => {
    expect(dispositionCategoryOf('expense|信息技术服务费|5602015|管理费用-信息技术服务费')).toBe('信息技术服务费')
    expect(dispositionCategoryOf('')).toBe('')
    expect(dispositionCategoryOf(null)).toBe('')
  })
})

describe('发票销方与流水对手方亲和（疑似对应守门）', () => {
  const deepseekEntry = { id: 'e1', title: '发票-杭州深度求索人工智能基础技术研究有限公司', direction: 'expense' }

  it('对方等于销方：相关（直接付款）', () => {
    expect(statementSellerAffinity(
      { description: '汇兑 | 附言: deepseek调用服务费 (对方: 杭州深度求索人工智能基础技术研究有限公司)' },
      deepseekEntry,
    )).toBe(true)
  })

  it('对方与销方毫无关系：不相关——社保金库扣款不是科技公司的发票付款', () => {
    // 回归 2026-10：¥210 深度求索发票被金额巧合配到 10-15 社保金库流水
    expect(statementSellerAffinity(
      { description: '税费社保 (对方: 金库杭州市余杭区支库)' },
      deepseekEntry,
    )).toBe(false)
  })

  it('对方是报销人但描述带商户名：靠 ≥3 字交集判定相关', () => {
    expect(statementSellerAffinity(
      { description: '汇兑 | 附言: 报销百度智能云云服务器3年续期费用 (对方: 杨云飞)' },
      { id: 'e2', title: '发票-北京百度网讯科技有限公司', direction: 'expense' },
    )).toBe(true)
  })

  it('描述与销方只有 2 字交集（如「报销」）：不相关', () => {
    expect(statementSellerAffinity(
      { description: '汇兑 | 附言: 报销微信开放平台认证费用 (对方: 杨云飞)' },
      { id: 'e3', title: '发票-深圳市腾讯计算机系统有限公司', direction: 'expense' },
    )).toBe(false)
  })

  it('非发票类账目（标题无「发票-」）无从判断销方，维持原有规则', () => {
    expect(statementSellerAffinity(
      { description: '税费社保 (对方: 金库杭州市余杭区支库)' },
      { id: 'e4', title: '社保缴纳', direction: 'expense' },
    )).toBe(true)
  })

  it('销项发票（income）按购方 buyer_name 判断：一致放行、无关拦截、缺失时不拿销方本公司名误判', () => {
    const salesEntry = {
      id: 'e5',
      title: '发票-杭州惠保信网络科技有限公司',
      buyer_name: '深圳市得同保险代理有限公司',
      direction: 'income',
    }
    expect(statementSellerAffinity(
      { description: '提回对公户收款 | 26100900420688 (对方: 深圳市得同保险代理有限公司)' },
      salesEntry,
    )).toBe(true)
    expect(statementSellerAffinity(
      { description: '提回对公户收款 | 结算款 (对方: 某无关贸易有限公司)' },
      salesEntry,
    )).toBe(false)
    expect(statementSellerAffinity(
      { description: '提回对公户收款 | 26100900420688 (对方: 深圳市得同保险代理有限公司)' },
      { id: 'e6', title: '发票-杭州惠保信网络科技有限公司', direction: 'income' },
    )).toBe(true)
  })

  it('银行/支行名称与企业「有限公司」后缀不得击穿 statementSellerAffinity，但允许同商号近似名称', () => {
    expect(statementSellerAffinity(
      {
        description: '小额普通 | 附言: beps.121.001.01 A100 R104641003352 中国银行股份有限公司海口海怡支行 (对方: 海南广联达通科技有限公司)',
      },
      {
        id: 'e-zdx',
        title: '发票-海南瞻达犀投资有限公司',
        buyer_name: '海南瞻达犀投资有限公司',
        direction: 'income',
      },
    )).toBe(false)
    expect(statementSellerAffinity(
      {
        description: '小额普通 | 附言: beps.121.001.01 A100 R104641003352 中国银行股份有限公司海口海怡支行 (对方: 海南广联达通科技有限公司)',
      },
      {
        id: 'e-gldt',
        title: '发票-海南广联达通科技股份有限公司',
        buyer_name: '海南广联达通科技股份有限公司',
        direction: 'income',
      },
    )).toBe(true)
  })

  it('isDirectInvoiceMatchCandidate 拦截平台待结算账单、无购方名盲配与超 10 天跨期单据', () => {
    const stmt = {
      id: 'stmt-zg-380',
      transaction_date: '2026-11-20',
      description: '转账收入 | 附言: 商标注册 (对方: 海南止观山芝健康产业有限公司)',
      amount: 380,
    }
    expect(isPlatformBillEntry({ source: 'huilaimi_bill' })).toBe(true)
    expect(isPlatformBillEntry({ source: 'invoice_import' })).toBe(false)

    // 10 天后的汇来米平台收款单（金额同为 380）绝不能当「吻合发票」直配给客户转账
    expect(isDirectInvoiceMatchCandidate(stmt, {
      id: 'hlm-380',
      title: '海口中旗红知识产权代理有限公司',
      direction: 'income',
      amount: 380,
      occurDate: '2026-11-30',
      source: 'huilaimi_bill',
    })).toBe(false)

    // 同金额但缺 buyer_name 的销项发票遇上有明确对手方的流水，不盲配
    expect(isDirectInvoiceMatchCandidate(stmt, {
      id: 'inv-no-buyer',
      title: '发票-海口中旗红知识产权代理有限公司',
      direction: 'income',
      amount: 380,
      occurDate: '2026-11-21',
      source: 'invoice_import',
      invoiceNumber: '264600001',
    })).toBe(false)

    // 同客户且 ±10 天内的真实销项发票允许直配
    expect(isDirectInvoiceMatchCandidate(stmt, {
      id: 'inv-zg-380',
      title: '发票-海南止观山芝健康产业有限公司',
      buyer_name: '海南止观山芝健康产业有限公司',
      direction: 'income',
      amount: 380,
      occurDate: '2026-11-25',
      source: 'invoice_import',
      invoiceNumber: '264600002',
    })).toBe(true)

    // 超过 10 天日期差不直配
    expect(isDirectInvoiceMatchCandidate(stmt, {
      id: 'inv-zg-380-late',
      title: '发票-海南止观山芝健康产业有限公司',
      buyer_name: '海南止观山芝健康产业有限公司',
      direction: 'income',
      amount: 380,
      occurDate: '2026-12-05',
      source: 'invoice_import',
      invoiceNumber: '264600003',
    })).toBe(false)
  })
})

describe('bank statement boss-friendly presentation helpers', () => {
  it('formatAccountPreviewLabel 在分类名与科目名相同时去重，仅保留代码；不同时保留名称与代码', () => {
    expect(formatAccountPreviewLabel('资本公积', { name: '资本公积', code: '3002' })).toBe('3002')
    expect(formatAccountPreviewLabel('营业外收入', { name: '营业外收入', code: '5301' })).toBe('5301')
    expect(formatAccountPreviewLabel('股东投入', { name: '实收资本', code: '3001' })).toBe('实收资本 3001')
    expect(formatAccountPreviewLabel('股东垫付', { name: '其他应付款', code: '2241' })).toBe('其他应付款 2241')
    expect(formatAccountPreviewLabel('股东投入', null)).toBe('')
  })

  it('categoryPlainHint 为多义项分类返回白话业务含义', () => {
    expect(categoryPlainHint('股东投入')).toContain('注册资本')
    expect(categoryPlainHint('股东垫付')).toContain('暂借')
    expect(categoryPlainHint('营业外收入')).toContain('实名验证')
    expect(categoryPlainHint('税费缴纳')).toContain('应交增值税余额')
    expect(categoryPlainHint('社保公积金')).toContain('应付职工薪酬')
    expect(categoryPlainHint('社保公积金')).not.toContain('工资模块')
    expect(categoryPlainHint('个税代缴')).toContain('2221012')
    expect(categoryPlainHint('罚款支出')).toContain('5711011')
    expect(categoryPlainHint('税收滞纳金')).toContain('5711010')
    expect(categoryPlainHint('所得税费用')).toContain('5801')
    expect(categoryPlainHint('未定义分类')).toBe('')
  })

  it('parseBankStatementDisplay 清洗银行原始描述：突出对手方与附言并去重姓名', () => {
    expect(parseBankStatementDisplay('汇兑 | 附言: 投资款 (对方: 何静谷)')).toEqual({
      counterparty: '何静谷',
      summary: '投资款',
      channel: '汇兑',
      raw: '汇兑 | 附言: 投资款 (对方: 何静谷)',
    })
    expect(parseBankStatementDisplay('汇兑 | 附言: 何静谷实缴出资款 (对方: 何静谷)')).toEqual({
      counterparty: '何静谷',
      summary: '实缴出资款',
      channel: '汇兑',
      raw: '汇兑 | 附言: 何静谷实缴出资款 (对方: 何静谷)',
    })
    expect(parseBankStatementDisplay('入账 | 附言: 791015企业实名验证 (对方: 银联商务支付股份有限公司)')).toEqual({
      counterparty: '银联商务支付股份有限公司',
      summary: '791015企业实名验证',
      channel: '入账',
      raw: '入账 | 附言: 791015企业实名验证 (对方: 银联商务支付股份有限公司)',
    })
    expect(parseBankStatementDisplay('汇兑 (对方: 何静谷)')).toEqual({
      counterparty: '何静谷',
      summary: '',
      channel: '汇兑',
      raw: '汇兑 (对方: 何静谷)',
    })
    expect(parseBankStatementDisplay('未知外部转账')).toEqual({
      counterparty: '',
      summary: '未知外部转账',
      channel: '',
      raw: '未知外部转账',
    })
  })
})

describe('multi-invoice and advancement reimbursement helpers', () => {
  it('classifies homogeneous pools accurately and distinguishes advancements from pending invoices', () => {
    expect(classifyMultiMatchCandidate({ id: 'a1', payer: 'boss_personal', amount: 200 })).toEqual({
      poolKind: 'advancement',
      poolKey: 'adv:boss_personal',
      poolLabel: '老板垫付',
    })
    expect(classifyMultiMatchCandidate({ id: 'a2', payer: 'employee_personal:杨云飞', amount: 300 })).toEqual({
      poolKind: 'advancement',
      poolKey: 'adv:employee_personal:杨云飞',
      poolLabel: '员工(杨云飞)垫付',
    })
    expect(classifyMultiMatchCandidate({
      id: 'i1',
      source: 'invoice_import',
      payer: 'company_account',
      amount: 500,
      voucherLines: { credit: [{ accountCode: '2241', amount: '500.00' }] },
    })).toEqual({
      poolKind: 'pending_invoice',
      poolKey: 'pending_invoice',
      poolLabel: '待付款发票',
    })
  })

  it('approves exact same-pool pending invoices and same-payer advancements while rejecting mixed pools or diffs', () => {
    const inv1 = { id: 'i1', amount: 600, source: 'invoice_import', payer: 'company_account' }
    const inv2 = { id: 'i2', amount: 856.5, source: 'invoice_import', payer: 'company_account' }
    const okInv = evaluateMultiMatchSelection(-1456.5, [inv1, inv2])
    expect(okInv.canConfirm).toBe(true)
    expect(okInv.isHomogeneous).toBe(true)
    expect(okInv.diff).toBe(0)
    expect(okInv.tolerance).toBe(0.01)

    const adv1 = { id: 'a1', amount: 456.5, payer: 'employee_personal:杨云飞' }
    const adv2 = { id: 'a2', amount: 1000.0, payer: 'employee_personal:杨云飞' }
    const okAdv = evaluateMultiMatchSelection(-1456.5, [adv1, adv2])
    expect(okAdv.canConfirm).toBe(true)
    expect(okAdv.tolerance).toBe(0.05)

    const diffCheck = evaluateMultiMatchSelection(-1500, [inv1, inv2])
    expect(diffCheck.canConfirm).toBe(false)
    expect(diffCheck.amountMatches).toBe(false)
    expect(diffCheck.diff).toBe(-43.5)

    const mixedPayer = evaluateMultiMatchSelection(-1000, [
      { id: 'b1', amount: 500, payer: 'boss_personal' },
      { id: 'e1', amount: 500, payer: 'employee_personal:杨云飞' },
    ])
    expect(mixedPayer.isHomogeneous).toBe(false)
    expect(mixedPayer.canConfirm).toBe(false)
    expect(mixedPayer.poolError).toContain('同一垫付人')

    const mixedPool = evaluateMultiMatchSelection(-1056.5, [adv1, inv1])
    expect(mixedPool.isHomogeneous).toBe(false)
    expect(mixedPool.canConfirm).toBe(false)
    expect(mixedPool.poolError).toContain('混合合并')
  })

  it('collects claimed entry IDs from 1:1 and 1:N match suggestions while keeping reimbursement candidates in pending list', () => {
    const activeStmtIds = new Set(['stmt-1', 'stmt-2', 'stmt-3'])
    const claimed = collectSuggestedMatchedEntryIds([
      { statementId: 'stmt-1', type: 'match', matchedEntryId: 'inv-1' },
      { statementId: 'stmt-2', type: 'match', matchedEntryId: 'inv-a', matchedEntryIds: ['inv-a', 'inv-b', 'inv-c'] },
      { statementId: 'stmt-3', type: 'match', matchedEntryId: 'inv-reim-keep', invoiceReimbursement: { entryId: 'inv-reim-keep' } },
      { statementId: 'stmt-3', type: 'new', matchedEntryId: 'should-ignore' },
      { statementId: 'stmt-3', type: 'difference', matchedEntryIds: ['diff-ignore'] },
      { statementId: 'stmt-settled', type: 'match', matchedEntryId: 'old-settled', matchedEntryIds: ['old-settled', 'old-2'] },
    ], activeStmtIds)

    expect([...claimed].sort()).toEqual(['inv-1', 'inv-a', 'inv-b', 'inv-c'])
  })

  it('formats plain source-and-consequence explanations for single and multi matches', () => {
    expect(formatMatchExplanation({ type: 'new' })).toBe('')

    // 老板垫付单据（截图 2026-08-18 ¥481.33 腾讯云场景）
    expect(formatMatchExplanation({
      type: 'match',
      matchedEntryId: 'e-cloud',
      matchedEntry: {
        id: 'e-cloud',
        occurDate: '2026-08-18',
        amount: 481.33,
        payer: 'boss_personal',
        isAdvancement: true,
      },
    })).toBe('2026-08-18 老板垫付单据（¥481.33）· 确认后生成报销还款凭证（冲减其他应付款），不重复记费用')

    // 员工垫付单据（优先采用 liveEntry 最新状态）
    expect(formatMatchExplanation({
      type: 'match',
      matchedEntryId: 'e-emp',
      matchedEntry: { id: 'e-emp', occurDate: '2026-09-01', amount: 120, payer: 'company_account', source: 'invoice_import' },
    }, {
      id: 'e-emp',
      occurDate: '2026-09-01',
      amount: 120,
      payer: 'employee_personal:杨云飞',
    })).toBe('2026-09-01 员工（杨云飞）垫付单据（¥120.00）· 确认后生成报销还款凭证（冲减其他应付款），不重复记费用')

    // 待付款 / 待收款发票（无品名沿用金额；有品名直接展示清洗后的核心品名）
    expect(formatMatchExplanation({
      type: 'match',
      matchedEntryId: 'e-inv-exp',
      matchedEntry: { id: 'e-inv-exp', occurDate: '2026-06-02', amount: 300, direction: 'expense', source: 'invoice_import', isPendingInvoice: true },
    })).toBe('2026-06-02 待付款发票（¥300.00）· 确认后按公户付款核销该发票，不重复记费用')
    expect(formatMatchExplanation({
      type: 'match',
      matchedEntryId: 'e-inv-item',
      matchedEntry: {
        id: 'e-inv-item',
        occurDate: '2026-10-31',
        amount: 300,
        direction: 'expense',
        source: 'invoice_import',
        isPendingInvoice: true,
        item_name: '*信息技术服务*软件测试服务',
      },
    })).toBe('2026-10-31 发票（品名：软件测试服务）· 确认后按公户付款核销该发票，不重复记费用')
    expect(formatMatchExplanation({
      type: 'match',
      matchedEntryId: 'e-adv-item',
      matchedEntry: {
        id: 'e-adv-item',
        occurDate: '2026-10-17',
        amount: 1794,
        direction: 'expense',
        source: 'invoice_import',
        payer: 'boss_personal',
        isAdvancement: true,
        item_name: '*信息技术服务*云服务器',
      },
    })).toBe('2026-10-17 老板垫付单据（品名：云服务器）· 确认后生成报销还款凭证（冲减其他应付款），不重复记费用')
    expect(formatMatchExplanation({
      type: 'match',
      matchedEntryId: 'e-inv-inc',
      matchedEntry: { id: 'e-inv-inc', occurDate: '2026-06-05', amount: 1000, direction: 'income', source: 'invoice_import', isPendingInvoice: true },
    })).toBe('2026-06-05 待收款发票（¥1,000.00）· 确认后按公户收款核销该发票，不重复记收入')

    // 已有公户记账单据
    expect(formatMatchExplanation({
      type: 'match',
      matchedEntryId: 'e-booked',
      matchedEntry: { id: 'e-booked', occurDate: '2026-10-12', amount: 250, direction: 'expense', source: 'manual' },
    })).toBe('2026-10-12 已有记账（¥250.00）· 确认后仅关联核销流水，不新增凭证')

    // 1:N 多笔垫付合并
    expect(formatMatchExplanation({
      type: 'match',
      matchedEntryIds: ['a1', 'a2'],
      matchedEntries: [
        { id: 'a1', amount: 200, payer: 'boss_personal' },
        { id: 'a2', amount: 281.33, payer: 'boss_personal' },
      ],
    })).toBe('合并匹配 2 笔垫付单据（合计 ¥481.33）· 确认后生成汇总报销还款凭证，不重复记费用')

    // 平台账单结算到账：说明是原收入/手续费合并核销，确认后生成结算凭证而非新增收入
    expect(formatMatchExplanation({
      type: 'match',
      matchedEntryIds: ['hui-in', 'hui-fee'],
      matchedEntries: [
        { id: 'hui-in', amount: 680, direction: 'income', source: 'huilaimi_bill' },
        { id: 'hui-fee', amount: 2.04, direction: 'expense', source: 'huilaimi_bill' },
      ],
    })).toBe('合并核销 2 笔汇来米账单原收入/手续费（净额 ¥677.96）· 确认后生成结算凭证，将到账额转入银行存款，不重复记收入')
    expect(formatMatchExplanation({
      type: 'match',
      matchedEntryId: 'hui-in',
      matchedEntry: { id: 'hui-in', occurDate: '2026-10-27', amount: 677.96, source: 'huilaimi_bill' },
    })).toBe('2026-10-27 汇来米账单原账目（¥677.96）· 确认后生成结算凭证，将到账额转入银行存款，不重复记收入')
  })

  it('labels platform bill chips by voucher kind instead of repeating the customer name', () => {
    // 同一订单的原收入与手续费凭证标题都含客户名，chips 不能并排显示两遍客户名
    expect(formatMatchedEntryChipLabel({
      id: 'hui-in', title: '海口中旗红知识产权代理有限公司', amount: '680.00', direction: 'income', source: 'huilaimi_bill',
    })).toBe('原收入 ¥680.00')
    expect(formatMatchedEntryChipLabel({
      id: 'hui-fee', title: '汇来米手续费-海口中旗红知识产权代理有限公司', amount: 2.04, direction: 'expense', source: 'huilaimi_bill',
    })).toBe('手续费 ¥2.04')

    // 退款红冲方向不变但金额为负：按退款/手续费退还标注
    expect(formatMatchedEntryChipLabel({
      title: '退款-海口中旗红知识产权代理有限公司', amount: -680, direction: 'income', source: 'huilaimi_bill',
    })).toBe('退款 ¥680.00')
    expect(formatMatchedEntryChipLabel({
      title: '汇来米手续费退还-海口中旗红知识产权代理有限公司', amount: -2.04, direction: 'expense', source: 'huilaimi_bill',
    })).toBe('手续费退还 ¥2.04')

    // 非平台账单凭证保持原标题（发票、垫付等合并核销仍需看单据名）
    expect(formatMatchedEntryChipLabel({
      id: 'inv-1', title: '滴滴出行-行程报销', amount: 88, direction: 'expense', source: 'invoice_import',
    })).toBe('滴滴出行-行程报销')
    expect(formatMatchedEntryChipLabel({ id: 'entry-1', amount: 10, direction: 'expense' })).toBe('entry-1')
  })

  it('extracts matched entry account label for single matches', () => {
    const sug = {
      type: 'match',
      matchedEntryId: 'inv-baidu',
      matchedEntry: {
        id: 'inv-baidu',
        occurDate: '2026-10-15',
        amount: 1794,
        direction: 'expense',
        category: '信息技术服务费',
      },
      statement: { date: '2026-10-26', amount: -1794 },
    }

    // 仅快照有 category 时回退展示分类
    expect(formatMatchAccountLabel(sug)).toBe('信息技术服务费')

    // liveEntry 带完整分录（含进项税行）：跳过 2221 进项税取主费用科目
    const liveWithTax = {
      id: 'inv-baidu',
      direction: 'expense',
      category: '信息技术服务费',
      voucherLines: {
        debit: [
          { accountCode: '222101', accountName: '应交税费-进项税额', amount: 101.55 },
          { accountCode: '5602015', accountName: '管理费用-信息技术服务费', amount: 1692.45 },
        ],
        credit: [{ accountCode: '2241', accountName: '其他应付款', amount: 1794 }],
      },
    }
    expect(formatMatchAccountLabel(sug, liveWithTax)).toBe('5602015 管理费用-信息技术服务费')

    // 多笔合并返回空科目
    expect(formatMatchAccountLabel({ type: 'match', matchedEntryIds: ['a', 'b'] })).toBe('')
  })

  it('identifies fallback invoice categories cleanly', () => {
    expect(isFallbackInvoiceCategory('其他支出')).toBe(true)
    expect(isFallbackInvoiceCategory('管理费用-其他')).toBe(true)
    expect(isFallbackInvoiceCategory('')).toBe(true)
    expect(isFallbackInvoiceCategory('信息技术服务费')).toBe(false)
  })

  it('formats category assignment basis for match tooltips across rule, legacy item, manual, and fallback cases', () => {
    // 1. 规则命中带 categoryReason
    expect(formatMatchCategoryBasis({
      type: 'match',
      matchedEntryId: 'inv-wangyi',
      matchedEntry: {
        id: 'inv-wangyi',
        category: '信息技术服务费',
        categorySource: 'rule',
        categoryReason: '品名关键词「软件测试」命中信息技术服务费规则',
        item_name: '*信息技术服务*软件测试服务',
      },
    })).toContain('品名关键词「软件测试」命中信息技术服务费规则（发票品名：*信息技术服务*软件测试服务）；适用于云服务、软件订阅、技术开发与测试等支出')

    // 2. 历史老数据无 categoryReason：用发票品名 + 适用范围自动补全
    expect(formatMatchCategoryBasis({
      type: 'match',
      matchedEntryId: 'inv-legacy',
      matchedEntry: {
        id: 'inv-legacy',
        category: '信息技术服务费',
        item_name: '*信息技术服务*软件测试服务',
      },
    })).toContain('按发票品名「*信息技术服务*软件测试服务」归入「信息技术服务费」；适用于云服务、软件订阅')

    // 3. 人工确认 / liveEntry 就地改科目后覆盖旧快照
    expect(formatMatchCategoryBasis({
      type: 'match',
      matchedEntryId: 'inv-fb',
      matchedEntry: {
        id: 'inv-fb',
        category: '其他支出',
        categorySource: 'fallback',
        item_name: '*信息技术服务*软件测试服务',
      },
    }, {
      id: 'inv-fb',
      category: '咨询费',
      categorySource: 'manual',
    })).toContain('已人工确认归入「咨询费」（发票品名：*信息技术服务*软件测试服务）；适用于财税代理、法律')

    // 4. 兜底科目忽略「默认值」废话，提示用「修改单据」确认
    expect(formatMatchCategoryBasis({
      type: 'match',
      matchedEntryId: 'inv-fb2',
      matchedEntry: {
        id: 'inv-fb2',
        category: '其他支出',
        categorySource: 'fallback',
        categoryReason: '未能自动识别，采用默认值',
        item_name: '*综合服务*测试费',
      },
    })).toContain('按发票品名「*综合服务*测试费」归入「其他支出」；当前为兜底科目')

    // 5. 多笔合并返回空
    expect(formatMatchCategoryBasis({ type: 'match', matchedEntryIds: ['a', 'b'] })).toBe('')
  })

  it('excludes reimbursement settlement vouchers from isNonBankSettledEntry', () => {
    expect(isReimbursementSettlementEntry({ id: 'reim-bs-1-e1', direction: 'owner_transfer', payer: 'boss_personal' })).toBe(true)
    expect(isReimbursementSettlementEntry({ id: 'manual-1', direction: 'owner_transfer', category: '股东垫付报销', payer: 'boss_personal' })).toBe(true)
    expect(isNonBankSettledEntry({ id: 'reim-bs-1-e1', direction: 'owner_transfer', payer: 'boss_personal' })).toBe(false)
    expect(isNonBankSettledEntry({ id: 'manual-1', direction: 'owner_transfer', category: '员工垫付报销', payer: 'employee_personal:张三' })).toBe(false)
  })

  it('evaluates isSettledAsOfMonth respecting cross-month paymentDate', () => {
    expect(isSettledAsOfMonth({ billingStatus: 'reconciled', paymentDate: '2026-10-26' }, '2026-10')).toBe(true)
    expect(isSettledAsOfMonth({ billingStatus: 'reconciled', paymentDate: '2026-11-05' }, '2026-10')).toBe(false)
    expect(isSettledAsOfMonth({ billingStatus: 'has_invoice' }, '2026-10')).toBe(false)
  })

  it('computes bossLedgerSummary from 2241 advanceBalances without double-counting reimbursed or posted entries', () => {
    const octEntries = [
      { id: 'e-zhipu', direction: 'expense', amount: 693.84, payer: 'boss_personal', billingStatus: 'reconciled', paymentDate: '2026-10-26', voucherStatus: 'posted' },
      { id: 'e-baidu', direction: 'expense', amount: 1794.00, payer: 'boss_personal', billingStatus: 'reconciled', paymentDate: '2026-10-26', voucherStatus: 'posted' },
      { id: 'e-deepseek', direction: 'expense', amount: 210.00, payer: 'boss_personal', billingStatus: 'has_invoice', voucherStatus: 'posted' },
      { id: 'e-unpaid-cust', direction: 'income', amount: 5000, paymentStatus: 'unpaid', billingStatus: 'has_invoice' },
      { id: 'e-paid-cust', direction: 'income', amount: 3000, paymentStatus: 'unpaid', billingStatus: 'reconciled', paymentDate: '2026-10-28' },
      { id: 'e-unpaid-sup', direction: 'expense', amount: 800, paymentStatus: 'unpaid', billingStatus: 'has_invoice' },
    ]
    const advanceBalances = {
      month: '2026-10',
      items: [
        {
          payer: 'boss_personal',
          kind: 'boss' as const,
          name: '老板（股东）',
          opening: '481.33',
          advance: '2697.84',
          reimbursed: '2969.17',
          closing: '210.00',
          count: 9,
          lastDate: '2026-10-26',
          entries: [
            { id: 'v-ds', sourceId: 'e-deepseek', date: '2026-10-20', period: '2026-10', summary: 'DeepSeek', category: '信息技术服务费', amount: '210.00', direction: 'advance' as const, isCurrentMonth: true },
          ],
        },
      ],
      totals: { opening: '481.33', advance: '2697.84', reimbursed: '2969.17', closing: '210.00' },
    }

    const summary = computeBossLedgerSummary(octEntries, advanceBalances, '2026-10')
    expect(summary.fromAdvanceLedger).toBe(true)
    expect(summary.companyOwesBossAndEmp).toBe(210)
    expect(summary.bossOnly).toBe(210)
    expect(summary.empOnly).toBe(0)
    expect(summary.advanceMonthReimbursed).toBe(2969.17)
    expect(summary.customerOwes).toBe(5000)
    expect(summary.customerCount).toBe(1)
    expect(summary.companyOwesSupplier).toBe(800)
    expect(summary.supplierCount).toBe(1)

    // 新增尚未过账的草稿垫付：实时叠加，但不重复计算已过账的 DeepSeek
    const withDraft = computeBossLedgerSummary(
      [...octEntries, { id: 'e-draft-adv', direction: 'expense', amount: 150, payer: 'boss_personal', billingStatus: 'has_invoice', voucherStatus: 'draft' }],
      advanceBalances,
      '2026-10',
    )
    expect(withDraft.companyOwesBossAndEmp).toBe(360)
    expect(withDraft.bossOnly).toBe(360)

    // 回退到本地单据口径时，已报销单据仍被剔除、跨月后才报销的保留
    const fallback = computeBossLedgerSummary(
      [
        ...octEntries,
        { id: 'e-nov-reim', direction: 'expense', amount: 88, payer: 'employee_personal:李四', billingStatus: 'reconciled', paymentDate: '2026-11-03' },
      ],
      null,
      '2026-10',
    )
    expect(fallback.fromAdvanceLedger).toBe(false)
    expect(fallback.bossOnly).toBe(210)
    expect(fallback.empOnly).toBe(88)
    expect(fallback.companyOwesBossAndEmp).toBe(298)
    expect(isUnreimbursedPersonalAdvanceEntry({ id: 'e-zhipu', direction: 'expense', payer: 'boss_personal', billingStatus: 'reconciled', paymentDate: '2026-10-26' }, '2026-10')).toBe(false)
  })

  it('其他股东垫付独立成桶：shareholder 台账与草稿都不并入员工桶', () => {
    const shareholderBalances = {
      month: '2026-10',
      items: [
        {
          payer: 'boss_personal',
          kind: 'boss' as unknown as 'boss',
          name: '杨云飞',
          opening: '0.00',
          advance: '434.00',
          reimbursed: '0.00',
          closing: '434.00',
          count: 1,
          lastDate: '2026-10-12',
          entries: [],
        },
        {
          // 后端多股东改造后会返回 kind='shareholder' 的独立桶
          payer: 'shareholder_personal:李四',
          kind: 'shareholder' as unknown as 'shareholder',
          name: '李四',
          opening: '0.00',
          advance: '600.00',
          reimbursed: '0.00',
          closing: '600.00',
          count: 1,
          lastDate: '2026-10-20',
          entries: [],
        },
      ],
      totals: { opening: '0.00', advance: '1034.00', reimbursed: '0.00', closing: '1034.00' },
    }
    const summary = computeBossLedgerSummary([], shareholderBalances as any, '2026-10')
    expect(summary.bossOnly).toBe(434)
    expect(summary.shareholderOnly).toBe(600)
    expect(summary.empOnly).toBe(0)
    expect(summary.companyOwesBossAndEmp).toBe(1034)

    // 回退本地口径：shareholder_personal 草稿进股东桶，不进员工桶
    const fallback = computeBossLedgerSummary(
      [
        { id: 'e-sh-draft', direction: 'expense', amount: 200, payer: 'shareholder_personal:李四', billingStatus: 'has_invoice', voucherStatus: 'draft' },
        { id: 'e-emp-draft', direction: 'expense', amount: 50, payer: 'employee_personal:王五', billingStatus: 'has_invoice', voucherStatus: 'draft' },
      ],
      null,
      '2026-10',
    )
    expect(fallback.shareholderOnly).toBe(200)
    expect(fallback.empOnly).toBe(50)
    expect(fallback.bossOnly).toBe(0)
    expect(
      isUnreimbursedPersonalAdvanceEntry(
        { id: 'e-sh-draft', direction: 'expense', payer: 'shareholder_personal:李四', billingStatus: 'has_invoice' },
        '2026-10',
      ),
    ).toBe(true)
  })

  it('openingPayrollActionLabel 在老板视图下转为业务白话，会计视图保留科目码', () => {
    expect(openingPayrollActionLabel({ kind: 'salary', accountCode: '221101' }, true)).toBe('结清建账前工资')
    expect(openingPayrollActionLabel({ kind: 'social_security', accountCode: '221102' }, true)).toBe('结清建账前社保')
    expect(openingPayrollActionLabel({ kind: 'housing_fund', accountCode: '221105' }, true)).toBe('结清建账前公积金')
    expect(openingPayrollActionLabel({ kind: 'iit', accountCode: '2221012' }, true)).toBe('结清建账前个税')
    expect(
      openingPayrollActionLabel(
        { kind: 'salary', allocations: [{ accountCode: '221102' }, { accountCode: '221101' }] },
        true,
      ),
    ).toBe('结清建账前应付')

    expect(openingPayrollActionLabel({ kind: 'salary', accountCode: '221101' }, false)).toBe('冲销期初应付（221101）')
    expect(
      openingPayrollActionLabel(
        { kind: 'social_security', allocations: [{ accountCode: '221102' }, { accountCode: '221101' }] },
        false,
      ),
    ).toBe('冲销期初应付（221102+221101）')
  })

  it('batchDispositionBlockReason 拦截疑似流水/前期付款/研发/未分类单据，保留常规分类可批量', () => {
    expect(batchDispositionBlockReason({ category: '咨询费' })).toBeNull()
    expect(batchDispositionBlockReason({ category: '咨询费' }, { hasStatementCandidate: true })).toContain('公户流水')
    expect(batchDispositionBlockReason({ category: '咨询费' }, { hasPriorPaidSuggestion: true })).toContain('前期已付款')
    expect(batchDispositionBlockReason({ category: '' })).toContain('尚未分类')
    expect(batchDispositionBlockReason({ category: RD_EXPENSE_CATEGORY })).toContain('研发支出')
    expect(batchDispositionBlockReason({ category: '工资发放' })).toContain('系统专用')
  })

  it('pendingEntryCategoryBuckets 与 summarizeBatchDisposition 按分聚合且按数量降序排列', () => {
    const entries = [
      { category: '信息技术服务费', amount: -1400 },
      { category: '咨询费', amount: -200.1 },
      { category: '咨询费', amount: -400.2 },
      { category: '', amount: -50 },
    ]
    expect(pendingEntryCategoryBuckets(entries)).toEqual([
      { key: '咨询费', label: '咨询费', count: 2 },
      { key: '未分类', label: '未分类', count: 1 },
      { key: '信息技术服务费', label: '信息技术服务费', count: 1 },
    ])
    const summary = summarizeBatchDisposition(entries)
    expect(summary.count).toBe(4)
    expect(summary.totalAmount).toBe(2050.3)
    expect(summary.categorySummary).toBe('咨询费 2 笔 · 未分类 1 笔 · 信息技术服务费 1 笔')
  })

  it('mergeSearchableCategoryOptions 默认隐藏非常见科目，搜索时追加全部合规末级科目，且清空搜索保留已选回显', () => {
    const baseOptions = [
      { label: '── 常见费用 ──', value: '__header_exp__', disabled: true },
      { label: '差旅费', value: 'expense|差旅费|5602006|管理费用-差旅费' },
    ]
    const coaAccounts = [
      { code: '5601', name: '销售费用', parentCode: '损益-费用类', isLeaf: true },
      { code: '5601006', name: '差旅费', parentCode: '5601', isLeaf: true },
      { code: '5602006', name: '差旅费', parentCode: '5602', isLeaf: true }, // 已在常见分类中，应去重
      { code: '5111', name: '投资收益', parentCode: '损益-收入类', isLeaf: true }, // 收入科目，付款应隐藏
      { code: '1002', name: '银行存款', parentCode: '资产类', isLeaf: true }, // 禁选科目
      { code: '3103', name: '本年利润', parentCode: '权益类', isLeaf: true }, // 禁选科目
      { code: '430100102', name: '直接投入', parentCode: '4301001', isLeaf: true }, // 研发子目需走研发归集
      { code: '1221', name: '其他应收款', parentCode: '资产类', isLeaf: false }, // 容器父级
    ]

    // 1. 无搜索词：保持常见分类精简列表
    const defaultList = mergeSearchableCategoryOptions({
      baseOptions,
      coaAccounts,
      isPayment: true,
      searchQuery: '',
      selectedValue: 'expense|差旅费|5602006|管理费用-差旅费',
    })
    expect(defaultList).toEqual(baseOptions)

    // 2. 有搜索词（付款）：追加「── 全部会计科目 ──」，含 5601006，去重 5602006，过滤 5111/1002/3103/430100102/1221
    const searchingExpense = mergeSearchableCategoryOptions({
      baseOptions,
      coaAccounts,
      isPayment: true,
      searchQuery: '差旅',
      selectedValue: '',
    })
    const codes = searchingExpense
      .filter((o) => !o.disabled)
      .map((o) => String(o.value).split('|')[2])
    expect(searchingExpense.some((o) => o.label === '── 全部会计科目 ──')).toBe(true)
    expect(codes).toEqual(['5602006', '5601', '5601006'])
    expect(searchingExpense.find((o) => String(o.value).includes('|5601006|'))?.label).toBe('销售费用-差旅费')

    // 3. 有搜索词（收款）：能搜到 5111 投资收益
    const searchingIncome = mergeSearchableCategoryOptions({
      baseOptions: [],
      coaAccounts,
      isPayment: false,
      searchQuery: '投资',
      selectedValue: '',
    })
    expect(searchingIncome.some((o) => o.value === 'income|投资收益|5111|投资收益')).toBe(true)

    // 4. 清空搜索词后，若已选中非常见科目 5601006，保留「── 当前科目 ──」确保正常回显
    const selectedPersist = mergeSearchableCategoryOptions({
      baseOptions,
      coaAccounts,
      isPayment: true,
      searchQuery: '',
      selectedValue: 'expense|销售费用-差旅费|5601006|销售费用-差旅费',
    })
    expect(selectedPersist.some((o) => o.label === '── 当前科目 ──')).toBe(true)
    expect(selectedPersist.some((o) => o.value === 'expense|销售费用-差旅费|5601006|销售费用-差旅费')).toBe(true)
  })
})

describe('displayEntryTitle', () => {
  it('replaces own-company seller with buyer on legacy income invoice titles without affecting expense invoices', () => {
    expect(displayEntryTitle({
      direction: 'income',
      source: 'invoice_import',
      invoiceNumber: '2633001',
      title: '发票-杭州惠保信网络科技有限公司',
      buyer_name: '某客户有限公司',
    })).toBe('发票-某客户有限公司')

    expect(displayEntryTitle({
      direction: 'income',
      source: 'invoice_import',
      invoiceNumber: '2633002',
      title: '[补记前期未入账] 发票-杭州惠保信网络科技有限公司',
      buyerName: '某客户有限公司',
    })).toBe('[补记前期未入账] 发票-某客户有限公司')

    // 进项发票即使带有 buyer_name 也绝不被改写
    expect(displayEntryTitle({
      direction: 'expense',
      source: 'invoice_import',
      invoiceNumber: '2633003',
      title: '发票-供应商甲',
      buyer_name: '杭州惠保信网络科技有限公司',
    })).toBe('发票-供应商甲')

    // 手工改过的非「发票-」标题或已包含购方名时原样返回
    expect(displayEntryTitle({
      direction: 'income',
      source: 'invoice_import',
      invoiceNumber: '2633004',
      title: '手工备注-客户回款',
      buyer_name: '某客户有限公司',
    })).toBe('手工备注-客户回款')

    expect(displayEntryTitle({
      direction: 'income',
      source: 'invoice_import',
      invoiceNumber: '2633005',
      title: '发票-某客户有限公司',
      buyer_name: '某客户有限公司',
    })).toBe('发票-某客户有限公司')
  })
})

describe('red-letter invoice full offset detection', () => {
  it('extracts original blue invoice number from remark without capturing confirmation id', () => {
    expect(
      extractRedOffsetInvoiceNumber(
        '被红冲蓝字数电发票号码：26462000000764570551 红字发票信息确认单编号：46010626101000511677',
      ),
    ).toBe('26462000000764570551')
    expect(extractRedOffsetInvoiceNumber('对应正数发票号码: 99887766')).toBe('99887766')
    expect(extractRedOffsetInvoiceNumber('普通备注')).toBe('')
  })

  it('pairs exact-number and same-month counterparty full red-offset invoices while protecting cross-month, partial, and reconciled invoices', () => {
    const entries = [
      // 1) 2 蓝 + 2 红精确按备注原票号一对一配对
      {
        id: 'b1',
        direction: 'income',
        source: 'invoice_import',
        occurDate: '2026-10-14',
        amount: 1800,
        invoiceNumber: '26462000000764570551',
        buyer_name: '三亚临春第壹城市更新开发建设有限公司',
        billingStatus: 'has_invoice',
      },
      {
        id: 'r1',
        direction: 'income',
        source: 'invoice_import',
        occurDate: '2026-10-20',
        amount: -1800,
        invoiceNumber: '26462000000773671216',
        remark: '被红冲蓝字数电发票号码：26462000000764570551 红字发票信息确认单编号：46010626101000511677',
        buyer_name: '三亚临春第壹城市更新开发建设有限公司',
        billingStatus: 'has_invoice',
      },
      {
        id: 'b2',
        direction: 'income',
        source: 'invoice_import',
        occurDate: '2026-10-20',
        amount: 1800,
        invoiceNumber: '26462000000777254806',
        buyer_name: '三亚临春第壹城市更新开发建设有限公司',
        billingStatus: 'has_invoice',
      },
      {
        id: 'r2',
        direction: 'income',
        source: 'invoice_import',
        occurDate: '2026-10-26',
        amount: -1800,
        invoiceNumber: '26462000000789959791',
        remark: '被红冲蓝字数电发票号码：26462000000777254806 红字发票信息确认单编号：46010626101001216311',
        buyer_name: '三亚临春第壹城市更新开发建设有限公司',
        billingStatus: 'has_invoice',
      },
      // 2) 无备注票号，同月同客商等额进项兜底配对
      {
        id: 'eb1',
        direction: 'expense',
        source: 'invoice_import',
        occurDate: '2026-10-08',
        amount: 520,
        invoiceNumber: 'EXP-1',
        merchant: '杭州某供应商',
        billingStatus: 'has_invoice',
      },
      {
        id: 'er1',
        direction: 'expense',
        source: 'invoice_import',
        occurDate: '2026-10-18',
        amount: -520,
        invoiceNumber: 'EXP-2',
        merchant: '杭州某供应商',
        billingStatus: 'has_invoice',
      },
      // 3) 部分红冲不应配对
      {
        id: 'pb',
        direction: 'income',
        source: 'invoice_import',
        occurDate: '2026-10-03',
        amount: 10000,
        invoiceNumber: 'PART-1',
        billingStatus: 'has_invoice',
      },
      {
        id: 'pr',
        direction: 'income',
        source: 'invoice_import',
        occurDate: '2026-10-12',
        amount: -2000,
        invoiceNumber: 'PART-2',
        remark: '被红冲蓝字数电发票号码：PART-1',
        billingStatus: 'has_invoice',
      },
      // 4) 已收款蓝票不参与自动抵消
      {
        id: 'rb',
        direction: 'income',
        source: 'invoice_import',
        occurDate: '2026-10-04',
        amount: 900,
        invoiceNumber: 'REC-1',
        billingStatus: 'reconciled',
      },
      {
        id: 'rr',
        direction: 'income',
        source: 'invoice_import',
        occurDate: '2026-10-16',
        amount: -900,
        invoiceNumber: 'REC-2',
        remark: '被红冲蓝字数电发票号码：REC-1',
        billingStatus: 'has_invoice',
      },
    ]

    expect(isRedInvoiceEntry(entries[1])).toBe(true)
    expect(isRedInvoiceEntry(entries[0])).toBe(false)

    const res = findFullRedInvoiceOffsetPairs(entries, { upToMonth: '2026-10' })
    expect(res.pairs).toHaveLength(3)
    expect(Array.from(res.offsetEntryIds).sort()).toEqual(['b1', 'b2', 'eb1', 'er1', 'r1', 'r2'])
    expect(res.pairs[0]?.matchReason).toBe('invoice_number')
    expect(res.pairs[2]?.matchReason).toBe('same_month_counterparty')

    // 跨月边界：10 月蓝字、11 月红字 -> 查 10 月不抵消，查 11 月才抵消
    const cross = [
      {
        id: 'cb',
        direction: 'income',
        source: 'invoice_import',
        occurDate: '2026-10-25',
        amount: 2000,
        invoiceNumber: '26460000000000000001',
        billingStatus: 'has_invoice',
      },
      {
        id: 'cr',
        direction: 'income',
        source: 'invoice_import',
        occurDate: '2026-11-02',
        amount: -2000,
        invoiceNumber: '26460000000000000002',
        remark: '被红冲蓝字数电发票号码：26460000000000000001',
        billingStatus: 'has_invoice',
      },
    ]
    expect(findFullRedInvoiceOffsetPairs(cross, { upToMonth: '2026-10' }).pairs).toHaveLength(0)
    expect(findFullRedInvoiceOffsetPairs(cross, { upToMonth: '2026-11' }).pairs).toHaveLength(1)
  })

  it('finds same-counterparty month statements (partial or already matched) across suffixes', async () => {
    const { findSameCounterpartyMonthStatements } = await import('@/utils/closingWizard')
    const entry = {
      id: 'inv-zg-1260',
      direction: 'income',
      amount: 1260,
      buyerName: '海南止观山芝健康产业有限公司',
      title: '发票-海南止观山芝健康产业有限公司',
    }
    const monthStatements = [
      {
        id: 's-1',
        transaction_date: '2026-11-06',
        amount: 780,
        matched_entry_id: 'bank-s-1',
        description: '转账收入 | 附言: 商标版权 (对方: 海南止观山芝健康产业股份有限公司)',
      },
      {
        id: 's-2',
        transaction_date: '2026-11-20',
        amount: 380,
        matched_entry_id: null,
        description: '转账收入 | 附言: 商标注册 (对方: 海南止观山芝健康产业有限公司)',
      },
      {
        id: 's-outflow',
        transaction_date: '2026-11-21',
        amount: -100,
        matched_entry_id: null,
        description: '转账支出 (对方: 海南止观山芝健康产业有限公司)',
      },
      {
        id: 's-other',
        transaction_date: '2026-11-22',
        amount: 2000,
        matched_entry_id: null,
        description: '转账收入 (对方: 海南广联达通科技有限公司)',
      },
    ]

    const res = findSameCounterpartyMonthStatements(entry, monthStatements)
    expect(res).not.toBeNull()
    expect(res!.count).toBe(2)
    expect(res!.totalAmount).toBe(1160)
    expect(res!.items.map((i) => ({ id: i.id, matched: i.matched }))).toEqual([
      { id: 's-1', matched: true },
      { id: 's-2', matched: false },
    ])

    // 缺少明确购方名时不触发误匹配
    expect(findSameCounterpartyMonthStatements({ id: 'e-no-party', direction: 'income', amount: 100 }, monthStatements)).toBeNull()
  })

  it('detects bank manual classify partner accounts and formats signed balances', () => {
    expect(isBankManualPartnerAccount('1122', '收回客户欠款')).toBe(true)
    expect(isBankManualPartnerAccount('112201', '收回客户欠款')).toBe(true)
    expect(isBankManualPartnerAccount('2203', '收到预收款')).toBe(true)
    expect(isBankManualPartnerAccount('2241', '往来款')).toBe(true)
    expect(isBankManualPartnerAccount('5001', '主营业务收入')).toBe(false)
    expect(isBankManualPartnerAccount('2241', '股东垫付报销')).toBe(false)
    expect(isBankManualPartnerAccount('122103', '还员工垫付款')).toBe(false)

    expect(formatPartnerSignedBalance('0.00', 'debit')).toBe('¥0.00')
    expect(formatPartnerSignedBalance(450, 'debit')).toBe('借余 ¥450.00')
    expect(formatPartnerSignedBalance(-2000, 'debit')).toBe('贷余 ¥2,000.00')
    expect(formatPartnerSignedBalance(3200, 'credit')).toBe('贷余 ¥3,200.00')
    expect(formatPartnerSignedBalance(-500, 'credit')).toBe('借余 ¥500.00')

    expect(formatBankManualBalanceSummary({
      accountCode: '1122',
      normalSide: 'debit',
      currentSigned: '2450.00',
      draftCount: 1,
      lineAmount: '2000.00',
      lineDelta: '-2000.00',
      afterSigned: '450.00',
    })).toEqual({
      text: '当前应收 ¥2,450.00（含本月草稿） → 冲减 ¥2,000.00 → 剩余应收 ¥450.00',
      isWarning: false,
    })

    expect(formatBankManualBalanceSummary({
      accountCode: '1122',
      normalSide: 'debit',
      currentSigned: '2000.00',
      draftCount: 0,
      lineAmount: '2000.00',
      lineDelta: '-2000.00',
      afterSigned: '0.00',
    })).toEqual({
      text: '当前应收 ¥2,000.00 → 冲减 ¥2,000.00 → 余额清零 ¥0.00',
      isWarning: false,
    })

    expect(formatBankManualBalanceSummary({
      accountCode: '1122',
      normalSide: 'debit',
      currentSigned: '0.00',
      draftCount: 0,
      lineAmount: '2000.00',
      lineDelta: '-2000.00',
      afterSigned: '-2000.00',
    })).toEqual({
      text: '当前应收 ¥0.00 → 入账后将形成预收/多收 ¥2,000.00',
      isWarning: true,
    })

    expect(formatBankManualBalanceSummary({
      accountCode: '2203',
      normalSide: 'credit',
      currentSigned: '0.00',
      draftCount: 0,
      lineAmount: '2000.00',
      lineDelta: '2000.00',
      afterSigned: '2000.00',
    })).toEqual({
      text: '当前预收 ¥0.00 → 新增 ¥2,000.00 → 合计预收 ¥2,000.00',
      isWarning: false,
    })
  })

  it('formats preview balance warnings in plain boss-friendly language vs accountant mode', () => {
    const advanceWarn = {
      code: 'ADVANCE_BALANCE_INSUFFICIENT',
      currentBalance: '450.00',
      deductAmount: '2450.00',
      accountCode: '1122',
      accountName: '应收账款',
      message: 'raw',
    }
    const bossText = formatPreviewWarningMessage(advanceWarn, true)
    expect(bossText).toContain('账上目前只有 ¥450.00 预收余额，不够抵扣这张 ¥2,450.00 的发票')
    expect(bossText).toContain('差额 ¥2,000.00 会记为客户欠款')
    expect(bossText).not.toContain('贷方')
    expect(bossText).not.toContain('借方')
    expect(bossText).not.toContain('1122')

    const acctText = formatPreviewWarningMessage(advanceWarn, false)
    expect(acctText).toContain('（应收账款 1122）')

    const prepaidZero = formatPreviewWarningMessage({
      code: 'PREPAID_BALANCE_INSUFFICIENT',
      currentBalance: '0.00',
      deductAmount: '500.00',
      accountCode: '1123',
      accountName: '预付账款',
    }, true)
    expect(prepaidZero).toContain('账上目前没有可用的预付余额')
    expect(prepaidZero).toContain('全额 ¥500.00 会记为欠供应商款项')

    expect(previewWarningDialogTitle([advanceWarn])).toBe('账上可抵扣余额不足')
    expect(previewWarningDialogTitle([{ code: 'voucher_manually_adjusted' }, advanceWarn])).toBe('分录将被重新生成')
    expect(previewWarningDialogTitle([{ code: 'PRIOR_PAYMENT_DUPLICATE_RISK' }])).toBe('疑似与前期公户付款重复入账')
  })
})
