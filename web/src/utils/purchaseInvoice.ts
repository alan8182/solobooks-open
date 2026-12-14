/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

/** 进项发票工作台的纯展示逻辑：状态标签、差额与候选匹配提示。 */

export interface PurchaseCandidateLike {
  amountInclTax: string
  difference?: string
  matchReason?: string
  recommended?: boolean
}

export function purchaseStatusLabel(status: string | null | undefined): string {
  if (status === 'draft') return '草稿'
  if (status === 'pending_review') return '待复核'
  if (status === 'posted') return '已过账'
  return status || '—'
}

/** 支出与候选发票的金额差异（单位：元，保留两位小数的字符串）。 */
export function purchaseDifference(expenseAmount: string, invoiceAmount: string): string {
  const expense = Math.round((Number(expenseAmount) || 0) * 100)
  const invoice = Math.round((Number(invoiceAmount) || 0) * 100)
  return ((invoice - expense) / 100).toFixed(2)
}

/** 候选发票与当前支出是否推荐直接关联：同供应商且金额完全一致。 */
export function purchaseCandidateRecommended(candidate: PurchaseCandidateLike | null | undefined): boolean {
  return Boolean(candidate?.recommended)
}

/** 候选匹配说明；没有语义匹配线索时给出金额对比。 */
export function purchaseCandidateHint(candidate: PurchaseCandidateLike | null | undefined): string {
  if (!candidate) return ''
  const reason = String(candidate.matchReason || '').trim()
  if (reason) return reason
  const difference = String(candidate.difference || '0.00')
  return difference === '0.00' ? '金额一致' : `差额 ${difference}`
}

/** 标记动作的中文结果，用于成功提示。 */
export function purchaseMarkLabel(status: 'no_invoice' | 'has_receipt' | 'no_document'): string {
  if (status === 'has_receipt') return '有收据'
  if (status === 'no_document') return '待收票'
  return '无票'
}

/** 支出票据跟踪状态的中文标签。 */
export function purchaseDocumentStateLabel(state: string | null | undefined): string {
  if (state === 'no_invoice') return '无票'
  if (state === 'has_receipt') return '有收据'
  return '待收票'
}
