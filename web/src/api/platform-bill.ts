/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import apiClient from './client'

export type PlatformBillPlatform = string

export interface PlatformBillMeta {
  key: string
  label: string
  source: string
  settlementSource: string
  clearingCode: string
  clearingName: string
  bankKeywords: string[]
  supportsPartnerDetail: boolean
  supportsSummary: boolean
  orderField?: string
}

export interface PlatformBillReviewItem {
  id?: string
  row: number
  platform: PlatformBillPlatform
  account_log_no: string
  trade_no: string
  merchant_order_no: string
  occurred_on: string
  occurred_at: string
  business_type: string
  product_name: string
  counterparty: string
  remark: string
  channel?: string
  income_amount: number
  expense_amount: number
  signed_amount: number
  amount: number
  flow_direction: 'inflow' | 'outflow'
  dedupFingerprint: string
  is_duplicate: boolean
  status?: 'pending' | 'confirmed' | 'skipped'
  userNote?: string
  suggestion?: PlatformBillReviewSuggestion | null
}

export interface PlatformBillReviewVoucherLine {
  accountCode: string
  accountName: string
  amount: number
}

export interface PlatformBillReviewSuggestion {
  dedupFingerprint: string
  action: 'record' | 'skip'
  entryMode: 'normal' | 'expense_offset'
  direction: 'income' | 'expense' | 'owner_transfer'
  category: string
  accountCode: string
  accountName: string
  title: string
  confidence: number
  reason: string
  vatAmount: number
  vatSeparated: boolean
  voucherPreview: {
    debit: PlatformBillReviewVoucherLine[]
    credit: PlatformBillReviewVoucherLine[]
  }
}

export interface PlatformBillConfirmReviewItem {
  dedupFingerprint: string
  occurred_on: string
  signed_amount: number
  direction: 'income' | 'expense' | 'owner_transfer'
  category: string
  accountCode?: string
  accountName?: string
  entryMode?: 'normal' | 'expense_offset'
  title: string
  user_note?: string
  remark?: string
  counterparty?: string
  business_type?: string
  trade_no?: string
  merchant_order_no?: string
  account_log_no?: string
}

export interface PlatformBillParseResult {
  platform: PlatformBillPlatform
  platformLabel?: string
  supportsPartnerDetail?: boolean
  valid: Record<string, any>[]
  review_items?: PlatformBillReviewItem[]
  errors: { row: number; reason: string }[]
  warnings?: { reason: string }[]
  summary: Record<string, any>
  total: number
}

export interface PlatformBillImportResult {
  imported: number
  failed: number
  ignored_duplicates: number
  staged_review?: number
  ignored_review_duplicates?: number
  results: { status: string; title: string; amount?: number; error?: string }[]
}

/** 获取当前后端已注册的全部三方平台元数据。 */
export function fetchPlatformBillPlatforms(): Promise<{ items: PlatformBillMeta[] }> {
  return apiClient.get('/api/platform-bill/platforms')
}

/** 上传平台账单，后端按文件内容自动识别已注册平台。 */
export function parsePlatformBill(file: File): Promise<PlatformBillParseResult> {
  const form = new FormData()
  form.append('file', file)
  return apiClient.post('/api/platform-bill/parse', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
  })
}

export function suggestPlatformBillReview(
  platform: PlatformBillPlatform,
  items: (PlatformBillReviewItem & { user_note?: string })[],
): Promise<{ items: PlatformBillReviewSuggestion[] }> {
  return apiClient.post('/api/platform-bill/suggest-review', { platform, items })
}

export function confirmPlatformBillReview(
  platform: PlatformBillPlatform,
  items: PlatformBillConfirmReviewItem[],
  opts: {
    allowBackfill?: boolean
    backfillReason?: string
  } = {},
): Promise<PlatformBillImportResult> {
  return apiClient.post('/api/platform-bill/confirm-review', {
    platform,
    items,
    allowBackfill: opts.allowBackfill || undefined,
    backfillReason: opts.backfillReason || undefined,
  })
}

export function importPlatformBill(
  platform: PlatformBillPlatform,
  rows: Record<string, any>[],
  opts: {
    allowBackfill?: boolean
    backfillReason?: string
    importMode?: 'summary' | 'detail'
    summary?: Record<string, any>
    occurDate?: string
    reviewItems?: PlatformBillReviewItem[]
  } = {},
): Promise<PlatformBillImportResult> {
  return apiClient.post('/api/platform-bill/import', {
    platform,
    rows,
    reviewItems: opts.reviewItems,
    importMode: opts.importMode || 'summary',
    summary: opts.summary,
    occurDate: opts.occurDate,
    allowBackfill: opts.allowBackfill || undefined,
    backfillReason: opts.backfillReason || undefined,
  })
}

export function fetchPlatformBillReviewItems(
  month: string,
  includeResolved = false,
): Promise<{ month: string; items: PlatformBillReviewItem[] }> {
  return apiClient.get('/api/platform-bill/review-items', {
    params: { month, include_resolved: includeResolved || undefined },
  })
}

export function updatePlatformBillReviewItem(
  itemId: string,
  body: { status: 'pending' | 'skipped'; userNote?: string },
): Promise<{ item: PlatformBillReviewItem }> {
  return apiClient.patch(`/api/platform-bill/review-items/${itemId}`, body)
}

/** 已导入记录；不传 platform 时合并微信与支付宝。 */
export function fetchPlatformBillRecords(
  month: string,
  platform?: PlatformBillPlatform,
): Promise<{
  month: string
  items: Record<string, any>[]
  summary: {
    total: number
    totalOrderAmount: number
    totalFee: number
    totalSettled: number
    totalSubsidy?: number
  }
}> {
  return apiClient.get('/api/platform-bill/records', { params: { month, platform } })
}

export interface PlatformBillProfileItem {
  id?: string
  profileKey: string
  label: string
  origin: 'builtin' | 'custom'
  profile: Record<string, any>
  createdAt?: string
  updatedAt?: string
}

export interface PlatformBillProfileDryRunResult {
  ok: boolean
  error?: string
  sheetTitle: string
  headerRow: number
  dateFrom: string
  dateTo: string
  totalRows: number
  totals: {
    row_count?: number
    sale_count?: number
    refund_count?: number
    void_count?: number
    unknown_count?: number
    gross_amount?: string
    sales_amount?: string
    refund_amount?: string
    fee_amount?: string
    net_amount?: string
  }
  errors: { row: number; reason: string }[]
  warnings: string[]
  unknownStatuses: string[]
  sampleRows: {
    kind: string
    occurred_at: string
    order_no: string
    gross_amount: string
    fee_amount: string
    net_amount: string
    status_raw: string
    store: string
    channel: string
    description: string
  }[]
}

export function fetchPlatformBillProfiles(): Promise<{
  builtin: PlatformBillProfileItem[]
  custom: PlatformBillProfileItem[]
}> {
  return apiClient.get('/api/platform-bill/profiles')
}

export function generatePlatformBillProfile(
  file: File,
  opts: { hintLabel?: string; bankKeywords?: string } = {},
): Promise<{
  profile: Record<string, any>
  preview: PlatformBillProfileDryRunResult
}> {
  const form = new FormData()
  form.append('file', file)
  if (opts.hintLabel) form.append('hint_label', opts.hintLabel)
  if (opts.bankKeywords) form.append('bank_keywords', opts.bankKeywords)
  return apiClient.post('/api/platform-bill/profiles/generate', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
  })
}

export function testPlatformBillProfile(
  file: File,
  profile: Record<string, any>,
): Promise<{
  profile: Record<string, any>
  preview: PlatformBillProfileDryRunResult
}> {
  const form = new FormData()
  form.append('file', file)
  form.append('profile_json', JSON.stringify(profile))
  return apiClient.post('/api/platform-bill/profiles/test', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
  })
}

export function savePlatformBillProfile(
  profile: Record<string, any>,
): Promise<PlatformBillProfileItem> {
  return apiClient.post('/api/platform-bill/profiles', { profile })
}

export function deletePlatformBillProfile(
  profileKey: string,
): Promise<{ deleted: boolean; profileKey: string }> {
  return apiClient.delete(`/api/platform-bill/profiles/${encodeURIComponent(profileKey)}`)
}
