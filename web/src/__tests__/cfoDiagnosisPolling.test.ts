/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { startCfoDiagnosisPolling } from '@/utils/cfoDiagnosisPolling'
import type { CfoDiagnosisReport } from '@/api/report'

function buildReport(overrides: Partial<CfoDiagnosisReport> = {}): CfoDiagnosisReport {
  return {
    month: '2026-10',
    healthRating: 'attention',
    healthLabel: '需关注',
    headline: '确定性简报',
    executiveSummary: '摘要',
    diagnosis: '摘要',
    keyMetrics: [],
    urgentActions: [],
    disclaimer: '仅供参考',
    generatedAt: '2026-12-22T00:00:00+00:00',
    source: 'deterministic_fallback',
    aiPending: true,
    ...overrides,
  }
}

describe('startCfoDiagnosisPolling', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('polls light cached endpoint until AI report is ready', async () => {
    const pending = buildReport({ aiPending: true })
    const ready = buildReport({ headline: 'AI 深度解读', source: 'llm', aiPending: false })
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce({ exists: true, report: pending })
      .mockResolvedValueOnce({ exists: true, report: ready })
    const updates: CfoDiagnosisReport[] = []

    startCfoDiagnosisPolling('2026-10', report => updates.push(report), {
      fetcher,
      intervalMs: 2000,
      maxAttempts: 5,
    })

    await vi.advanceTimersByTimeAsync(2000)
    expect(fetcher).toHaveBeenCalledWith('2026-10', true)
    expect(updates).toHaveLength(1)
    expect(updates[0].aiPending).toBe(true)

    await vi.advanceTimersByTimeAsync(2000)
    expect(fetcher).toHaveBeenCalledTimes(2)
    expect(updates).toHaveLength(2)
    expect(updates[1].source).toBe('llm')

    // 完成后不再继续轮询
    await vi.advanceTimersByTimeAsync(10000)
    expect(fetcher).toHaveBeenCalledTimes(2)
  })

  it('stops polling when cancelled or attempt budget is exhausted', async () => {
    const fetcher = vi.fn().mockResolvedValue({ exists: true, report: buildReport() })
    const updates: CfoDiagnosisReport[] = []
    const stop = startCfoDiagnosisPolling('2026-10', report => updates.push(report), {
      fetcher,
      intervalMs: 1000,
      maxAttempts: 2,
    })

    await vi.advanceTimersByTimeAsync(1000)
    stop()
    await vi.advanceTimersByTimeAsync(5000)
    expect(fetcher).toHaveBeenCalledTimes(1)

    const secondUpdates: CfoDiagnosisReport[] = []
    startCfoDiagnosisPolling('2026-10', report => secondUpdates.push(report), {
      fetcher,
      intervalMs: 1000,
      maxAttempts: 2,
    })
    await vi.advanceTimersByTimeAsync(10000)
    expect(fetcher).toHaveBeenCalledTimes(3)
  })
})
