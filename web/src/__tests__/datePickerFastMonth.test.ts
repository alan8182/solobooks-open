/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'

const TARGET_TYPES = new Set(['date', 'daterange', 'datetime', 'datetimerange'])

describe('NDatePicker fast-month-select', () => {
  it('日期选择器选完月份自动收起年月下拉', () => {
    const modules = import.meta.glob<string>('../**/*.vue', { query: '?raw', import: 'default', eager: true })
    let matchedCount = 0

    for (const [file, source] of Object.entries(modules)) {
      const tags = source.match(/<NDatePicker\b(?:[^>"']|"[^"]*"|'[^']*')*\/?>/g) ?? []
      for (const tag of tags) {
        const typeMatch = tag.match(/\btype\s*=\s*"([^"]+)"/)
        const pickerType = typeMatch?.[1] ?? 'date'
        if (!TARGET_TYPES.has(pickerType)) continue
        matchedCount++
        expect(tag, `${file} 的 <NDatePicker type="${pickerType}"> 缺少 fast-month-select`).toContain('fast-month-select')
      }
    }

    expect(matchedCount).toBeGreaterThanOrEqual(20)
  })
})
