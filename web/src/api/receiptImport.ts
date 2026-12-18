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
  sourceFileName?: string
  sourceArchiveName?: string
  pageNumber?: number | null
  pageCount?: number | null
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
  isClosedPeriod?: boolean
  closedPeriod?: string
  backfillTargetPeriod?: string
  crossQuarter?: boolean
  crossYear?: boolean
  closedPeriodBlocked?: boolean
  closedPeriodBlockReason?: string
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
  closedPeriodBackfilledCount?: number
  closedPeriodFromMonths?: string[]
  closedPeriodToMonths?: string[]
  warnings?: string[]
  entries: Record<string, any>[]
  errors: { index: number; fileName: string; error: string; errorCode?: string }[]
}

export function buildReceiptUploadBatches(files: File[], imageBatchSize = 3): File[][] {
  const safeBatchSize = Math.max(1, Math.floor(imageBatchSize))
  const batches: File[][] = []
  let imageBuffer: File[] = []

  const flushImages = () => {
    if (imageBuffer.length > 0) {
      batches.push(imageBuffer)
      imageBuffer = []
    }
  }

  for (const file of files) {
    const ext = file.name.split('.').pop()?.toLowerCase() || ''
    if (ext === 'pdf' || ext === 'zip') {
      flushImages()
      batches.push([file])
    } else {
      imageBuffer.push(file)
      if (imageBuffer.length >= safeBatchSize) {
        flushImages()
      }
    }
  }
  flushImages()
  return batches
}

export function previewReceiptFiles(files: File[]): Promise<ReceiptPreviewResponse> {
  const form = new FormData()
  for (const file of files) {
    form.append('files', file)
  }
  return apiClient.post('/api/receipt-import/preview', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 180000,
  })
}

export function confirmReceiptImport(items: ReceiptConfirmItem[]): Promise<ReceiptConfirmResponse> {
  return apiClient.post('/api/receipt-import/confirm', { items }, { timeout: 120000 })
}

export interface ReceiptAttachmentSummary {
  id: string
  fileName: string
  fileExt: string
  sizeBytes: number
  documentType: string
}

export interface ReceiptLedgerItem {
  id: string
  entryId: string
  occurDate: string
  receiptDate: string
  period: string
  isBackfill: boolean
  backfillFromPeriod: string
  documentKind: Exclude<ReceiptDocumentKind, 'vat_invoice'>
  documentKindLabel: string
  citDeductible: boolean
  billingStatus: 'has_receipt' | 'no_invoice' | string
  receiptCode: string
  receiptNumber: string
  merchant: string
  payerName: string
  itemName: string
  title: string
  category: string
  amount: string
  currency: string
  voucherStatus: 'draft' | 'pending_review' | 'posted' | 'reversed' | string
  voucherRef: string
  remark: string
  attachments: ReceiptAttachmentSummary[]
}

export interface ReceiptLedgerSummary {
  totalCount: number
  totalAmount: string
  deductibleCount: number
  deductibleAmount: string
  nonDeductibleCount: number
  nonDeductibleAmount: string
}

export interface ReceiptLedgerResponse {
  items: ReceiptLedgerItem[]
  total: number
  page: number
  pageSize: number
  summary: ReceiptLedgerSummary
}

export function listReceiptImports(params: {
  month_from?: string
  month_to?: string
  document_kind?: string
  posting?: string
  keyword?: string
  page?: number
  page_size?: number
} = {}): Promise<ReceiptLedgerResponse> {
  return apiClient.get('/api/receipt-import/list', { params })
}
