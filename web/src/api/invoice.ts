/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import apiClient from './client'

export interface PreOpeningSummary {
  count: number
  months: string[]
  incomeCount: number
  incomeAmount: string
  incomeExclTax: string
  expenseCount: number
  expenseAmount: string
}

export function parseInvoiceRows(rows: Record<string, any>[]): Promise<{
  valid: Record<string, any>[]
  errors: { row: number; reason: string }[]
  total: number
  valid_count: number
  opening_date?: string | null
  book_start_date?: string | null
  cutoff_date?: string | null
  cutoff_kind?: 'opening_date' | 'start_date' | 'both' | null
  backfill_date?: string | null
  pre_opening_count?: number
  pre_opening_hint?: string
  pre_opening_summary?: PreOpeningSummary
}> {
  return apiClient.post('/api/invoice/parse', { rows })
}

export function importInvoices(rows: Record<string, any>[], classify = true): Promise<{
  imported: number
  total: number
  ignored_duplicates?: number
  skipped_pre_opening?: number
  backfilled_prior_period?: number
  opening_date?: string | null
  book_start_date?: string | null
  cutoff_date?: string | null
  cutoff_kind?: 'opening_date' | 'start_date' | 'both' | null
  backfill_date?: string | null
  pre_opening_summary?: PreOpeningSummary
  errors: { row: number; reason: string }[]
  entries: { id: string; title: string; success: boolean }[]
}> {
  return apiClient.post('/api/invoice/import', { rows, classify }, { timeout: 90000 })
}

export function parseInvoiceColumns(columns: string[]): Promise<{
  mappings: { column: string; mapping: string | null }[]
}> {
  return apiClient.post('/api/invoice/parse-columns', { columns })
}
