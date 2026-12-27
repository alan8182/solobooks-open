/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { ACQUISITION_SOURCE_OPTIONS } from './companyOnboarding'

export interface StoredAttribution {
  utm_source: string
  utm_medium?: string
  utm_campaign?: string
  landing_path?: string
  captured_at: string
}

export interface AttributionPayload {
  utm_source?: string
  utm_medium?: string
  utm_campaign?: string
}

export const ATTRIBUTION_STORAGE_KEY = 'solo:first_touch_attribution'
const MAX_ATTRIBUTION_LENGTH = 64

type QueryParamValue = string | null | undefined | Array<string | null | undefined>
type QueryLike = Record<string, QueryParamValue>

function extractQueryParam(query: QueryLike | null | undefined, key: string): string {
  if (!query) return ''
  const raw = query[key]
  const value = Array.isArray(raw) ? raw.find((item) => typeof item === 'string' && item.trim()) : raw
  if (typeof value !== 'string') return ''
  return value.trim().slice(0, MAX_ATTRIBUTION_LENGTH)
}

function getStorage(): Storage | null {
  if (typeof window === 'undefined') return null
  try {
    return window.localStorage
  } catch {
    return null
  }
}

function parseStoredAttribution(raw: string | null): StoredAttribution | null {
  if (!raw) return null
  try {
    const parsed = JSON.parse(raw) as Partial<StoredAttribution> | null
    if (!parsed || typeof parsed.utm_source !== 'string') return null
    const utmSource = parsed.utm_source.trim().slice(0, MAX_ATTRIBUTION_LENGTH)
    if (!utmSource) return null
    const result: StoredAttribution = {
      utm_source: utmSource,
      captured_at: typeof parsed.captured_at === 'string' ? parsed.captured_at : '',
    }
    if (typeof parsed.utm_medium === 'string' && parsed.utm_medium.trim()) {
      result.utm_medium = parsed.utm_medium.trim().slice(0, MAX_ATTRIBUTION_LENGTH)
    }
    if (typeof parsed.utm_campaign === 'string' && parsed.utm_campaign.trim()) {
      result.utm_campaign = parsed.utm_campaign.trim().slice(0, MAX_ATTRIBUTION_LENGTH)
    }
    if (typeof parsed.landing_path === 'string' && parsed.landing_path.trim()) {
      result.landing_path = parsed.landing_path.trim().slice(0, 200)
    }
    return result
  } catch {
    return null
  }
}

export function captureAttributionFromQuery(
  query: QueryLike | null | undefined,
  landingPath?: string,
): StoredAttribution | null {
  const storage = getStorage()
  const existing = storage ? parseStoredAttribution(storage.getItem(ATTRIBUTION_STORAGE_KEY)) : null
  if (existing?.utm_source) {
    return existing
  }

  const utmSource = extractQueryParam(query, 'utm_source')
  if (!utmSource) return null

  const utmMedium = extractQueryParam(query, 'utm_medium')
  const utmCampaign = extractQueryParam(query, 'utm_campaign')

  const record: StoredAttribution = {
    utm_source: utmSource,
    captured_at: new Date().toISOString(),
  }
  if (utmMedium) record.utm_medium = utmMedium
  if (utmCampaign) record.utm_campaign = utmCampaign
  if (typeof landingPath === 'string' && landingPath.trim()) {
    record.landing_path = landingPath.trim().slice(0, 200)
  }

  if (storage) {
    try {
      storage.setItem(ATTRIBUTION_STORAGE_KEY, JSON.stringify(record))
    } catch {
      // Ignore storage quota / privacy mode errors
    }
  }
  return record
}

export function readStoredAttribution(): AttributionPayload {
  const storage = getStorage()
  if (!storage) return {}
  const stored = parseStoredAttribution(storage.getItem(ATTRIBUTION_STORAGE_KEY))
  if (!stored?.utm_source) return {}
  const payload: AttributionPayload = { utm_source: stored.utm_source }
  if (stored.utm_medium) payload.utm_medium = stored.utm_medium
  if (stored.utm_campaign) payload.utm_campaign = stored.utm_campaign
  return payload
}

export function clearStoredAttribution(): void {
  const storage = getStorage()
  if (!storage) return
  try {
    storage.removeItem(ATTRIBUTION_STORAGE_KEY)
  } catch {
    // Ignore storage errors
  }
}

export interface UserAttributionSummary {
  primary: string
  secondary: string
  detailLines: string[]
  utmFull: string
  selfReported: string
  hasAny: boolean
}

const ACQUISITION_SOURCE_LABEL_MAP: Record<string, string> = Object.fromEntries(
  ACQUISITION_SOURCE_OPTIONS.map((item) => [item.value, item.label]),
)

export function acquisitionSourceLabel(code?: string): string {
  const trimmed = String(code || '').trim()
  if (!trimmed) return ''
  return ACQUISITION_SOURCE_LABEL_MAP[trimmed] || trimmed
}

export function formatUserAttribution(input: {
  utmSource?: string
  utmMedium?: string
  utmCampaign?: string
  acquisitionSource?: string
}): UserAttributionSummary {
  const utmSource = String(input.utmSource || '').trim()
  const utmMedium = String(input.utmMedium || '').trim()
  const utmCampaign = String(input.utmCampaign || '').trim()
  const selfReported = acquisitionSourceLabel(input.acquisitionSource)

  const utmFull = [utmSource, utmMedium, utmCampaign].filter(Boolean).join(' / ')
  const primary = utmSource || selfReported || ''
  const secondary = utmSource
    ? utmCampaign || utmMedium || (selfReported ? `自报：${selfReported}` : '')
    : ''

  const detailLines: string[] = []
  if (utmSource) detailLines.push(`UTM 来源：${utmSource}`)
  if (utmMedium) detailLines.push(`UTM 媒介：${utmMedium}`)
  if (utmCampaign) detailLines.push(`UTM 活动：${utmCampaign}`)
  if (selfReported) detailLines.push(`自报来源：${selfReported}`)

  return {
    primary,
    secondary,
    detailLines,
    utmFull,
    selfReported,
    hasAny: Boolean(utmFull || selfReported),
  }
}
