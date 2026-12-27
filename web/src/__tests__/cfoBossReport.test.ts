/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'
import {
  clampBossProgress,
  normalizeBossTone,
  normalizeCfoBossView,
} from '@/utils/cfoBossReport'

describe('cfoBossReport display helpers', () => {
  it('normalizes tone and clamps progress for display safety', () => {
    expect(normalizeBossTone('good')).toBe('good')
    expect(normalizeBossTone('danger')).toBe('danger')
    expect(normalizeBossTone('unknown')).toBe('neutral')
    expect(normalizeBossTone(undefined)).toBe('neutral')

    expect(clampBossProgress(150)).toBe(100)
    expect(clampBossProgress(-3)).toBe(0)
    expect(clampBossProgress(42.6)).toBe(43)
    expect(clampBossProgress('abc')).toBe(0)
    expect(clampBossProgress(null)).toBe(0)
  })

  it('returns an empty safe view when bossView is missing', () => {
    const view = normalizeCfoBossView(undefined)
    expect(view.status.tone).toBe('neutral')
    expect(view.cashOverview.cards).toEqual([])
    expect(view.watchItems.receivables.items).toEqual([])
    expect(view.watchItems.advances.tone).toBe('neutral')
    expect(view.taxSafety).toEqual([])
    expect(view.topSpending.items).toEqual([])
    expect(view.reminders).toEqual([])
  })

  it('normalizes partial payloads without leaking invalid values', () => {
    const view = normalizeCfoBossView({
      status: { tone: 'weird', label: '账期未关账' },
      cashOverview: {
        cards: [
          { key: 'inflow', label: '本月实收现金', value: 'not-a-number', valueText: '—', tone: 'bad' },
        ],
      },
      taxSafety: [
        { key: 'vat', label: '免税线', progressPct: 180, tone: 'danger' },
      ],
      topSpending: {
        items: [{ category: '人力', barPct: -20 }],
      },
      reminders: [{ title: '' }],
    })
    expect(view.status.tone).toBe('neutral')
    expect(view.status.label).toBe('账期未关账')
    expect(view.cashOverview.cards[0].value).toBeNull()
    expect(view.cashOverview.cards[0].tone).toBe('neutral')
    expect(view.taxSafety[0].progressPct).toBe(100)
    expect(view.taxSafety[0].tone).toBe('danger')
    expect(view.topSpending.items[0].barPct).toBe(0)
    expect(view.reminders[0].title).toBe('提醒 1')
    expect(view.reminders[0].routeLabel).toBe('去处理')
  })
})
