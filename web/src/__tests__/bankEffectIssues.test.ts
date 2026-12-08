/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'
import {
  DEFAULT_VISIBLE_MISMATCH_ROWS,
  partitionBankEffectIssues,
} from '@/utils/bankEffectIssues'

describe('partitionBankEffectIssues', () => {
  it('separates unposted_match drafts from real posted mismatches and sums nets', () => {
    const result = partitionBankEffectIssues([
      {
        type: 'unposted_match',
        statementId: 'st-1',
        difference: -25,
      },
      {
        type: 'wrong_account',
        statementId: 'st-2',
        difference: 1200.5,
      },
      {
        type: 'unposted_match',
        statementId: 'st-3',
        difference: 8794.3,
      },
      {
        type: 'amount_mismatch',
        statementId: 'st-4',
        difference: -200.25,
      },
    ])

    expect(result.unposted.map((i) => i.statementId)).toEqual(['st-1', 'st-3'])
    expect(result.mismatches.map((i) => i.statementId)).toEqual(['st-2', 'st-4'])
    expect(result.unpostedNetAmount).toBe(8769.3)
    expect(result.mismatchNetAmount).toBe(1000.25)
    expect(DEFAULT_VISIBLE_MISMATCH_ROWS).toBe(3)
  })

  it('handles empty input cleanly', () => {
    expect(partitionBankEffectIssues([])).toEqual({
      unposted: [],
      mismatches: [],
      unpostedNetAmount: 0,
      mismatchNetAmount: 0,
    })
  })
})
