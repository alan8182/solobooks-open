/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { findPlatformBillMeta, platformBillLabelBySource } from './platformBill'

/**
 * 平台收款待开票工作台的纯展示逻辑：状态标签、勾选合计与发票金额匹配。
 *
 * 金额比较一律走「分」的整数运算，禁止浮点直接判等——后端按 Decimal 两位小数
 * 精确匹配，前端若用 Number 相加会出现 0.1 + 0.2 的假差额。
 */

export type ReceivableInvoiceState = 'invoiced' | 'uninvoiced' | 'no_invoice'

export interface ReceivableEntryLike {
  entryId: string
  amount: string
  isRefund: boolean
  invoiceState: ReceivableInvoiceState
}

export interface ReceivableCandidateLike {
  entryStatus: string
  amountInclTax: string
  linkedReceiptAmount: string
  remainingAmount: string
}

export function receivableStateLabel(state: ReceivableInvoiceState | string): string {
  if (state === 'invoiced') return '已开票'
  if (state === 'no_invoice') return '不开票'
  return '待确认'
}

/** 收款来源中文标签：平台逐笔、银行导入与手工/其他分开显示。 */
export function receivableSourceLabel(
  sourceKey: string,
  source?: string,
  platform?: string,
): string {
  const byKey = findPlatformBillMeta(platform)
  if (byKey) return byKey.label
  const bySource = platformBillLabelBySource(source)
  if (bySource) return bySource
  if (sourceKey === 'bank' || source === 'bank_import') return '银行收款'
  if (sourceKey === 'platform') return '平台收款'
  return '手工/其他'
}

export function receivableStateTagType(
  state: ReceivableInvoiceState | string,
): 'success' | 'warning' | 'default' {
  if (state === 'invoiced') return 'success'
  if (state === 'no_invoice') return 'default'
  return 'warning'
}

/** 字符串金额（两位小数）→ 分；解析失败返回 0，避免 NaN 污染合计。 */
export function amountToCents(value: string | number | null | undefined): number {
  const text = String(value ?? '').trim()
  if (!text) return 0
  const match = text.match(/^(-?)(\d+)(?:\.(\d{0,2}))?$/)
  if (!match) {
    const fallback = Number(text)
    return Number.isFinite(fallback) ? Math.round(fallback * 100) : 0
  }
  const sign = match[1] === '-' ? -1 : 1
  const yuan = Number(match[2])
  const cents = Number((match[3] || '').padEnd(2, '0'))
  return sign * (yuan * 100 + cents)
}

export function entriesTotalCents(
  entries: ReceivableEntryLike[] | null | undefined,
  entryIds: string[] | null | undefined,
): number {
  if (!Array.isArray(entries) || !Array.isArray(entryIds)) return 0
  const selected = new Set(entryIds)
  return entries
    .filter((entry) => selected.has(entry.entryId) && !entry.isRefund)
    .reduce((sum, entry) => sum + amountToCents(entry.amount), 0)
}

export type CandidateMatch = 'match' | 'mismatch' | 'empty'

/** 勾选的收款合计是否正好等于候选发票的剩余可关联金额。 */
export function candidateMatch(
  candidate: ReceivableCandidateLike | null | undefined,
  entries: ReceivableEntryLike[] | null | undefined,
  entryIds: string[] | null | undefined,
): CandidateMatch {
  if (!candidate) return 'empty'
  const selected = entriesTotalCents(entries, entryIds)
  if (selected <= 0) return 'empty'
  return selected === amountToCents(candidate.remainingAmount) ? 'match' : 'mismatch'
}

/** 退款行不参与发票关联/不开票操作，勾选列直接禁用。 */
export function isEntrySelectable(entry: { isRefund: boolean } | null | undefined): boolean {
  return Boolean(entry) && !entry!.isRefund
}

/** 发票凭证已过账：收款已确认收入，再关联发票可能重复确认，需要提示。 */
export function postedInvoiceRisk(
  candidate: { entryStatus: string } | null | undefined,
): boolean {
  return candidate?.entryStatus === 'posted'
}
