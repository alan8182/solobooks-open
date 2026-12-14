/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'
import {
  amountToCents,
  candidateMatch,
  entriesTotalCents,
  isEntrySelectable,
  postedInvoiceRisk,
  receivableSourceLabel,
  receivableStateLabel,
  receivableStateTagType,
} from '@/utils/receivableInvoice'

const entries = [
  { entryId: 'e1', amount: '100.10', isRefund: false, invoiceState: 'uninvoiced' as const },
  { entryId: 'e2', amount: '0.20', isRefund: false, invoiceState: 'uninvoiced' as const },
  { entryId: 'e3', amount: '-20.00', isRefund: true, invoiceState: 'uninvoiced' as const },
]

describe('amountToCents（金额转分）', () => {
  it('按十进制字面量精确换算，不走浮点', () => {
    expect(amountToCents('100.10')).toBe(10010)
    expect(amountToCents('0.20')).toBe(20)
    expect(amountToCents('-20.00')).toBe(-2000)
    expect(amountToCents(0.1)).toBe(10)
    expect(amountToCents('')).toBe(0)
    expect(amountToCents(null)).toBe(0)
  })
})

describe('entriesTotalCents（勾选合计）', () => {
  it('只统计勾选的非退款行，0.1+0.2 不产生浮点误差', () => {
    expect(entriesTotalCents(entries, ['e1', 'e2'])).toBe(10030)
  })

  it('退款行即使被勾选也不计入', () => {
    expect(entriesTotalCents(entries, ['e1', 'e3'])).toBe(10010)
  })

  it('空选择为 0', () => {
    expect(entriesTotalCents(entries, [])).toBe(0)
  })
})

describe('candidateMatch（发票金额匹配）', () => {
  const candidate = {
    entryStatus: 'posted',
    amountInclTax: '100.30',
    linkedReceiptAmount: '0.00',
    remainingAmount: '100.30',
  }

  it('勾选合计正好等于剩余金额返回 match', () => {
    expect(candidateMatch(candidate, entries, ['e1', 'e2'])).toBe('match')
  })

  it('有差额返回 mismatch，由后端给出精确差额', () => {
    expect(candidateMatch(candidate, entries, ['e1'])).toBe('mismatch')
  })

  it('未勾选返回 empty', () => {
    expect(candidateMatch(candidate, entries, [])).toBe('empty')
  })
})

describe('状态与风险提示', () => {
  it('状态标签映射', () => {
    expect(receivableStateLabel('invoiced')).toBe('已开票')
    expect(receivableStateLabel('uninvoiced')).toBe('待确认')
    expect(receivableStateLabel('no_invoice')).toBe('不开票')
    expect(receivableStateTagType('invoiced')).toBe('success')
    expect(receivableStateTagType('uninvoiced')).toBe('warning')
  })

  it('退款行不可勾选；发票凭证已过账提示重复确认风险', () => {
    expect(isEntrySelectable(entries[0])).toBe(true)
    expect(isEntrySelectable(entries[2])).toBe(false)
    expect(postedInvoiceRisk({ entryStatus: 'posted' })).toBe(true)
    expect(postedInvoiceRisk({ entryStatus: 'draft' })).toBe(false)
  })

  it('区分平台、银行与手工来源，避免把银行收款显示成平台收款', () => {
    expect(receivableSourceLabel('platform', 'huilaimi_bill', 'huilaimi')).toBe('汇来米')
    expect(receivableSourceLabel('platform', 'wechat_bill', 'wechat')).toBe('微信支付')
    expect(receivableSourceLabel('bank', 'bank_import')).toBe('银行收款')
    expect(receivableSourceLabel('other', 'manual')).toBe('手工/其他')
  })
})
