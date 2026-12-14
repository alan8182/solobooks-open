/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import apiClient from './client'

export type ReceiptDocumentKind =
  | 'fiscal_receipt'
  | 'tax_payment_cert'
  | 'foreign_invoice'
  | 'informal_receipt'
  | 'vat_invoice'

export interface ReceiptPreviewItem {
  index: number
  fileName: string
  stagingToken?: string
  rejected: boolean
  rejectCode?: string
  rejectReason?: string
  documentKind?: ReceiptDocumentKind
  documentKindLabel?: string
  billingStatus?: 'has_receipt' | 'no_invoice'
  citDeductible?: boolean
  receiptCode?: string
  receiptNumber?: string
  checkCode?: string
  payerName?: string
  payeeName?: string
  itemName?: string
  amount?: string
  currency?: string
  occurDate?: string
  category?: string
  categorySource?: string
  title?: string
  confidence?: number
  explanation?: string
  isDuplicate?: boolean
  duplicateType?: string
  isPreOpening?: boolean
  cutoffDate?: string
  backfillDate?: string
  cutoffKind?: 'opening_date' | 'start_date' | ''
  warnings?: string[]
}

export interface ReceiptPreviewResponse {
  items: ReceiptPreviewItem[]
  total: number
  validCount: number
  rejectedCount: number
  vatRejectedCount: number
}

export interface ReceiptConfirmItem {
  fileName?: string
  stagingToken?: string
  documentKind: Exclude<ReceiptDocumentKind, 'vat_invoice'>
  receiptCode?: string
  receiptNumber?: string
  checkCode?: string
  payerName?: string
  payeeName?: string
  itemName?: string
  amount: string | number
  currency?: string
  occurDate: string
  category?: string
  title: string
  remark?: string
}

export interface ReceiptConfirmResponse {
  imported: number
  total: number
  backfilledCount?: number
  warnings?: string[]
  entries: Record<string, any>[]
  errors: { index: number; fileName: string; error: string }[]
}

export function previewReceiptFiles(files: File[]): Promise<ReceiptPreviewResponse> {
  const form = new FormData()
  for (const file of files) {
    form.append('files', file)
  }
  return apiClient.post('/api/receipt-import/preview', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 120000,
  })
}

export function confirmReceiptImport(items: ReceiptConfirmItem[]): Promise<ReceiptConfirmResponse> {
  return apiClient.post('/api/receipt-import/confirm', { items }, { timeout: 60000 })
}
