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
  closed_period_count?: number
  closed_period_income_count?: number
  closed_period_cross_quarter_income_count?: number
  closed_period_blocked_count?: number
  closed_period_from_months?: string[]
  closed_period_to_months?: string[]
  closed_period_hint?: string
}> {
  return apiClient.post('/api/invoice/parse', { rows })
}

export function importInvoices(rows: Record<string, any>[], classify = true): Promise<{
  imported: number
  total: number
  ignored_duplicates?: number
  skipped_pre_opening?: number
  backfilled_prior_period?: number
  closed_period_backfilled?: number
  closed_period_income_backfilled?: number
  closed_period_cross_quarter_income?: number
  closed_period_from_months?: string[]
  closed_period_to_months?: string[]
  opening_date?: string | null
  book_start_date?: string | null
  cutoff_date?: string | null
  cutoff_kind?: 'opening_date' | 'start_date' | 'both' | null
  backfill_date?: string | null
  pre_opening_summary?: PreOpeningSummary
  errors: { row: number; reason: string }[]
  entries: {
    id?: string
    title: string
    success: boolean
    error?: string
    errorCode?: string
    isBackfill?: boolean
    backfillFromPeriod?: string
    postingPeriod?: string
  }[]
}> {
  return apiClient.post('/api/invoice/import', { rows, classify }, { timeout: 90000 })
}

export function parseInvoiceColumns(columns: string[]): Promise<{
  mappings: { column: string; mapping: string | null }[]
}> {
  return apiClient.post('/api/invoice/parse-columns', { columns })
}
