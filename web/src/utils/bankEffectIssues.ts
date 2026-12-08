/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

export interface BankEffectIssue {
  type?: string
  statementId: string
  description?: string
  date?: string
  statementAmount?: number | string
  bankEffect?: number | string
  difference?: number | string
  entryIds?: string[]
  entryTitles?: string[]
  reason?: string
  repairable?: boolean
  repairLabel?: string
  repairDescription?: string
}

export const DEFAULT_VISIBLE_MISMATCH_ROWS = 3

export function partitionBankEffectIssues(issues: BankEffectIssue[]): {
  unposted: BankEffectIssue[]
  mismatches: BankEffectIssue[]
  unpostedNetAmount: number
  mismatchNetAmount: number
} {
  const unposted: BankEffectIssue[] = []
  const mismatches: BankEffectIssue[] = []
  let unpostedNetAmount = 0
  let mismatchNetAmount = 0

  for (const item of issues) {
    const diff = Number(item.difference || 0)
    if (item.type === 'unposted_match') {
      unposted.push(item)
      unpostedNetAmount += diff
    } else {
      mismatches.push(item)
      mismatchNetAmount += diff
    }
  }

  return {
    unposted,
    mismatches,
    unpostedNetAmount: Math.round(unpostedNetAmount * 100) / 100,
    mismatchNetAmount: Math.round(mismatchNetAmount * 100) / 100,
  }
}
