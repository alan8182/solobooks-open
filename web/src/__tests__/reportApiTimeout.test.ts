/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
}))

vi.mock('@/api/client', () => ({ default: api }))

import { getAIDiagnosis, getCachedAIDiagnosis } from '@/api/report'

beforeEach(() => {
  vi.clearAllMocks()
})

describe('report API timeout budget', () => {
  it('returns fast deterministic briefing from POST without waiting for LLM', async () => {
    api.post.mockResolvedValue({})
    await getAIDiagnosis('2026-12', true)
    expect(api.post).toHaveBeenCalledWith(
      '/api/report/ai-diagnosis',
      { month: '2026-12', forceRefresh: true },
      { timeout: 60_000 },
    )
  })

  it('keeps cached diagnosis lookup on the default short timeout', async () => {
    api.get.mockResolvedValue({ exists: false, report: null })
    await getCachedAIDiagnosis('2026-12')
    expect(api.get).toHaveBeenCalledWith(
      '/api/report/ai-diagnosis',
      { params: { month: '2026-12' } },
    )
  })

  it('supports light polling without recomputing facts fingerprint', async () => {
    api.get.mockResolvedValue({ exists: false, report: null })
    await getCachedAIDiagnosis('2026-12', true)
    expect(api.get).toHaveBeenCalledWith(
      '/api/report/ai-diagnosis',
      { params: { month: '2026-12', light: true } },
    )
  })
})
