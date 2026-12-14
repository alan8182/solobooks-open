/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'
import {
  purchaseCandidateHint,
  purchaseCandidateRecommended,
  purchaseDifference,
  purchaseDocumentStateLabel,
  purchaseMarkLabel,
  purchaseStatusLabel,
} from '@/utils/purchaseInvoice'

describe('purchaseDifference（进项金额差额）', () => {
  it('按分计算，避免浮点误差', () => {
    expect(purchaseDifference('100.10', '100.20')).toBe('0.10')
    expect(purchaseDifference('0.20', '0.10')).toBe('-0.10')
    expect(purchaseDifference('100.00', '100.00')).toBe('0.00')
  })
})

describe('状态与候选提示', () => {
  it('凭证状态中文标签', () => {
    expect(purchaseStatusLabel('draft')).toBe('草稿')
    expect(purchaseStatusLabel('posted')).toBe('已过账')
    expect(purchaseStatusLabel('')).toBe('—')
  })

  it('候选推荐优先取后端 matchReason，无理由时回落金额差额', () => {
    expect(purchaseCandidateRecommended({ recommended: true, amountInclTax: '10.00' })).toBe(true)
    expect(purchaseCandidateRecommended({ amountInclTax: '10.00' })).toBe(false)
    expect(
      purchaseCandidateHint({
        amountInclTax: '10.00',
        difference: '0.00',
        matchReason: '同一供应商；金额完全一致',
      }),
    ).toBe('同一供应商；金额完全一致')
    expect(purchaseCandidateHint({ amountInclTax: '10.00', difference: '1.00' })).toBe('差额 1.00')
  })

  it('标记动作与票据状态标签', () => {
    expect(purchaseMarkLabel('no_invoice')).toBe('无票')
    expect(purchaseMarkLabel('has_receipt')).toBe('有收据')
    expect(purchaseMarkLabel('no_document')).toBe('待收票')
    expect(purchaseDocumentStateLabel('no_invoice')).toBe('无票')
    expect(purchaseDocumentStateLabel('has_receipt')).toBe('有收据')
    expect(purchaseDocumentStateLabel('pending')).toBe('待收票')
  })
})
