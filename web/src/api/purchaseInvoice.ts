/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import apiClient from './client'

/** 进项发票工作台：待收票支出归集、关联进项发票、标记无票/有收据。 */

export interface PurchaseInvoiceTotals {
  amount: string
  expenseCount: number
  supplierCount: number
  unassignedCount: number
  draftCount: number
  postedCount: number
  oldestDays: number
}

export interface PurchaseSupplierRow extends PurchaseInvoiceTotals {
  supplierKey: string
  supplierId: string
  supplierName: string
  unassigned: boolean
  earliestDate: string
}

export type PurchaseDocumentStatusFilter = 'pending' | 'resolved' | 'all'

export interface PurchaseSummaryResponse {
  monthFrom: string
  monthTo: string
  status?: PurchaseDocumentStatusFilter
  totals: PurchaseInvoiceTotals
  suppliers: PurchaseSupplierRow[]
}

export interface PurchaseExpenseRow {
  entryId: string
  occurDate: string
  title: string
  amount: string
  category: string
  source: string
  payer: string
  counterparty: string
  merchant: string
  entryStatus: string
  voucherNo: string
  invoiceTrackingStatus?: string
  documentState?: 'pending' | 'no_invoice' | 'has_receipt'
}

export interface PurchaseCandidateRow {
  invoiceEntryId: string
  invoiceNumber: string
  invoiceType: string
  invoiceDate: string
  sellerName: string
  buyerName: string
  amountInclTax: string
  difference: string
  matchScore: number
  matchReason: string
  recommended: boolean
  entryStatus: string
  voucherNo: string
}

export interface PurchaseDetailResponse {
  supplierKey: string
  supplierName: string
  status?: PurchaseDocumentStatusFilter
  totals: PurchaseSupplierRow
  expenses: PurchaseExpenseRow[]
  candidates: PurchaseCandidateRow[]
}

export interface PurchaseCandidatesResponse {
  expenseEntryId: string
  expense: {
    entryId: string
    occurDate: string
    title: string
    amount: string
    supplierKey: string
    supplierName: string
  } | null
  candidates: PurchaseCandidateRow[]
  message?: string
}

export interface PurchaseWriteResult {
  updated: number
  skipped: number
  entryIds: string[]
}

export function getPurchaseInvoiceSummary(params: {
  month_from?: string
  month_to?: string
  supplier_key?: string
  status?: PurchaseDocumentStatusFilter
}): Promise<PurchaseSummaryResponse> {
  return apiClient.get('/api/purchase-invoice/summary', { params })
}

export function getPurchaseInvoiceDetail(params: {
  supplier_key: string
  month_from?: string
  month_to?: string
  status?: PurchaseDocumentStatusFilter
}): Promise<PurchaseDetailResponse> {
  return apiClient.get('/api/purchase-invoice/detail', { params })
}

export function getPurchaseInvoiceCandidates(
  expenseEntryId: string,
): Promise<PurchaseCandidatesResponse> {
  return apiClient.get('/api/purchase-invoice/candidates', {
    params: { expense_entry_id: expenseEntryId },
  })
}

export function linkPurchaseInvoice(payload: {
  expenseEntryId: string
  invoiceEntryId: string
}): Promise<{ status: string; amount?: string }> {
  return apiClient.post('/api/purchase-invoice/link', payload)
}

export function markPurchaseNoInvoice(payload: {
  entryIds: string[]
  status: 'no_invoice' | 'has_receipt' | 'no_document'
}): Promise<PurchaseWriteResult & { status: string }> {
  return apiClient.post('/api/purchase-invoice/mark-no-invoice', payload)
}
