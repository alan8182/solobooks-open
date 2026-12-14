/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'
import { formatManualLineAux, summarizeManualLines } from '@/utils/manualVoucher'

describe('manualVoucher utils', () => {
  it('summarizes balanced debit and credit lines using integer cents', () => {
    const summary = summarizeManualLines([
      { direction: 'debit', accountCode: '1012002', amount: '3724.74' },
      { direction: 'credit', accountCode: '1122', amount: 3724.74 },
    ])
    expect(summary).toEqual({
      debitCents: 372474,
      creditCents: 372474,
      diffCents: 0,
      isBalanced: true,
      lineCount: 2,
    })
  })

  it('detects unbalanced, zero-amount, or single-side lines cleanly', () => {
    const unbalanced = summarizeManualLines([
      { direction: 'debit', accountCode: '1012002', amount: 0.1 },
      { direction: 'debit', accountCode: '1012001', amount: 0.2 },
      { direction: 'credit', accountCode: '1122', amount: 0.3 },
    ])
    expect(unbalanced.isBalanced).toBe(true)
    expect(unbalanced.debitCents).toBe(30)

    const mismatch = summarizeManualLines([
      { direction: 'debit', accountCode: '1012002', amount: 100 },
      { direction: 'credit', accountCode: '1122', amount: 90 },
    ])
    expect(mismatch.isBalanced).toBe(false)
    expect(mismatch.diffCents).toBe(1000)

    const emptyAccount = summarizeManualLines([
      { direction: 'debit', accountCode: '', amount: 100 },
      { direction: 'credit', accountCode: '1122', amount: 100 },
    ])
    expect(emptyAccount.isBalanced).toBe(false)
  })

  it('formats auxiliary labels in consistent order', () => {
    expect(
      formatManualLineAux({
        partner_name: '支付宝账户',
        project_name: '项目A',
      }),
    ).toEqual(['往来：支付宝账户', '项目：项目A'])
    expect(formatManualLineAux(null)).toEqual([])
  })
})
