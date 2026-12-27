/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import {
  ATTRIBUTION_STORAGE_KEY,
  acquisitionSourceLabel,
  captureAttributionFromQuery,
  clearStoredAttribution,
  formatUserAttribution,
  readStoredAttribution,
} from '@/utils/attribution'

function createMemoryStorage(): Storage {
  const store = new Map<string, string>()
  return {
    get length() {
      return store.size
    },
    clear() {
      store.clear()
    },
    getItem(key: string) {
      return store.has(key) ? store.get(key)! : null
    },
    key(index: number) {
      return Array.from(store.keys())[index] ?? null
    },
    removeItem(key: string) {
      store.delete(key)
    },
    setItem(key: string, value: string) {
      store.set(key, String(value))
    },
  }
}

describe('attribution first-touch UTM helpers', () => {
  beforeEach(() => {
    Object.defineProperty(globalThis, 'window', {
      value: { localStorage: createMemoryStorage() },
      configurable: true,
      writable: true,
    })
    clearStoredAttribution()
  })

  afterEach(() => {
    clearStoredAttribution()
  })

  it('captures utm_source, utm_medium, and utm_campaign on first landing', () => {
    const record = captureAttributionFromQuery(
      {
        utm_source: 'github_readme',
        utm_medium: 'referral',
        utm_campaign: 'oss_launch',
      },
      '/landing',
    )

    expect(record?.utm_source).toBe('github_readme')
    expect(record?.utm_medium).toBe('referral')
    expect(record?.utm_campaign).toBe('oss_launch')
    expect(record?.landing_path).toBe('/landing')
    expect(readStoredAttribution()).toEqual({
      utm_source: 'github_readme',
      utm_medium: 'referral',
      utm_campaign: 'oss_launch',
    })
  })

  it('preserves first-touch attribution when navigating to /login without UTM or with another UTM', () => {
    captureAttributionFromQuery({ utm_source: 'github' }, '/')
    captureAttributionFromQuery({}, '/login')
    captureAttributionFromQuery({ utm_source: 'wechat_mp', utm_campaign: 'later' }, '/free')

    expect(readStoredAttribution()).toEqual({
      utm_source: 'github',
    })
  })

  it('ignores empty queries and handles array query params & truncation safely', () => {
    expect(captureAttributionFromQuery({}, '/')).toBeNull()
    expect(readStoredAttribution()).toEqual({})

    const longSource = `  ${'g'.repeat(80)}  `
    captureAttributionFromQuery({ utm_source: ['', longSource] }, '/login')
    expect(readStoredAttribution()).toEqual({
      utm_source: 'g'.repeat(64),
    })

    window.localStorage.setItem(ATTRIBUTION_STORAGE_KEY, 'not-json')
    expect(readStoredAttribution()).toEqual({})
  })

  it('formats acquisition labels and admin attribution summaries', () => {
    expect(acquisitionSourceLabel('wechat_mp')).toBe('公众号（梭罗账本）')
    expect(acquisitionSourceLabel('custom_code')).toBe('custom_code')
    expect(acquisitionSourceLabel('')).toBe('')

    expect(formatUserAttribution({})).toEqual({
      primary: '',
      secondary: '',
      detailLines: [],
      utmFull: '',
      selfReported: '',
      hasAny: false,
    })

    expect(
      formatUserAttribution({
        utmSource: 'wechat_mp',
        utmMedium: 'article',
        utmCampaign: '24-tax-compliance',
        acquisitionSource: 'wechat_mp',
      }),
    ).toEqual({
      primary: 'wechat_mp',
      secondary: '24-tax-compliance',
      utmFull: 'wechat_mp / article / 24-tax-compliance',
      selfReported: '公众号（梭罗账本）',
      detailLines: [
        'UTM 来源：wechat_mp',
        'UTM 媒介：article',
        'UTM 活动：24-tax-compliance',
        '自报来源：公众号（梭罗账本）',
      ],
      hasAny: true,
    })

    expect(
      formatUserAttribution({
        acquisitionSource: 'github',
      }),
    ).toMatchObject({
      primary: 'GitHub',
      secondary: '',
      utmFull: '',
      selfReported: 'GitHub',
      hasAny: true,
    })
  })
})
