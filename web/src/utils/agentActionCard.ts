/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { parseBankStatementDisplay } from '@/utils/closingWizard'

export interface VoucherRowLike {
  direction?: string
  amount?: number
  title?: string
  category?: string
  occurDate?: string
  payer?: string
  merchant?: string
  note?: string
  statementId?: string
  sourceType?: string
  statementDescription?: string
}

const VALID_MONTH_RE = /^\d{4}-(0[1-9]|1[0-2])$/

export function formatBatchCardTitle(count: number, isBankStatementBatch: boolean): string {
  if (count === 1) {
    return isBankStatementBatch ? '银行流水入账确认' : '记账确认'
  }
  return isBankStatementBatch ? `银行流水批量入账（${count} 笔）` : `批量记账（${count} 笔）`
}

export function formatBatchRowHeading(row: VoucherRowLike): {
  primary: string
  secondary: string
  rawTooltip: string
} {
  const merchant = String(row.merchant || '').trim()
  const title = String(row.title || '').trim()
  const rawDesc = String(row.statementDescription || '').trim()
  const parsed = rawDesc ? parseBankStatementDisplay(rawDesc) : null

  const resolvedMerchant = merchant || parsed?.counterparty || ''
  const resolvedTitle = title || parsed?.summary || parsed?.channel || '未命名流水'

  if (resolvedMerchant) {
    const showSecondary =
      resolvedTitle && resolvedTitle !== resolvedMerchant && !resolvedTitle.includes(resolvedMerchant)
        ? resolvedTitle
        : parsed?.summary && parsed.summary !== resolvedMerchant
          ? parsed.summary
          : ''
    return {
      primary: resolvedMerchant,
      secondary: showSecondary,
      rawTooltip: rawDesc,
    }
  }

  return {
    primary: resolvedTitle,
    secondary: parsed?.channel && parsed.channel !== resolvedTitle ? parsed.channel : '',
    rawTooltip: rawDesc,
  }
}

export function buildBatchCategoryOptions(
  items: ReadonlyArray<{ category: string; direction?: string }>,
  direction?: string,
  currentCategory?: string,
): Array<{ label: string; value: string }> {
  const dir = String(direction || '').trim()
  const filtered = dir ? items.filter((item) => item.direction === dir) : items
  const source = filtered.length > 0 ? filtered : items

  const seen = new Set<string>()
  const options: Array<{ label: string; value: string }> = []
  const current = String(currentCategory || '').trim()
  if (current) {
    seen.add(current)
    options.push({ label: current, value: current })
  }
  for (const item of source) {
    const cat = String(item.category || '').trim()
    if (!cat || seen.has(cat)) continue
    seen.add(cat)
    options.push({ label: cat, value: cat })
  }
  return options
}

export function resolveBatchClosingMonth(
  rows: ReadonlyArray<VoucherRowLike>,
  closingBindingMonth?: string | null,
): string | null {
  const bound = String(closingBindingMonth || '').trim()
  if (VALID_MONTH_RE.test(bound)) return bound
  for (const row of rows) {
    const month = String(row.occurDate || '').trim().slice(0, 7)
    if (VALID_MONTH_RE.test(month)) return month
  }
  return null
}
