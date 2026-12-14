/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import apiClient from './client'

/** 销项发票工作台：只写开票跟踪字段，不创建/过账/冲销发票凭证。 */

export type ReceivableSourceFilter = string

export interface ReceivableInvoiceTotals {
  receiptAmount: string
  refundAmount: string
  netAmount: string
  invoicedAmount: string
  uninvoicedAmount: string
  noInvoiceAmount: string
  unassignedAmount: string
  receiptCount: number
  refundCount: number
  customerCount: number
  unassignedCount: number
  invalidLinkCount: number
}

export interface ReceivableCustomerRow {
  customerId: string
  customerName: string
  unassigned: boolean
  receiptCount: number
  refundCount: number
  invalidLinkCount: number
  receiptAmount: string
  refundAmount: string
  netAmount: string
  invoicedAmount: string
  uninvoicedAmount: string
  noInvoiceAmount: string
}

export interface ReceivableSummaryResponse {
  monthFrom: string
  monthTo: string
  source: string
  /** 兼容旧接口：与 source 同值 */
  platform: string
  totals: ReceivableInvoiceTotals
  customers: ReceivableCustomerRow[]
}

export interface ReceivableEntry {
  entryId: string
  occurredOn: string
  title: string
  amount: string
  isRefund: boolean
  source: string
  sourceKey: 'platform' | 'bank' | 'other'
  platform: string
  counterparty: string
  orderNo: string
  merchantOrderNo: string
  entryStatus: string
  billingStatus: string
  invoiceTrackingStatus: string
  invoiceState: 'invoiced' | 'uninvoiced' | 'no_invoice'
  invoiceNumber: string
  invoiceType: string
  linkedInvoiceEntryId: string
  linkStatus: 'valid' | 'invalid' | ''
}

export interface ReceivableInvoiceCandidate {
  invoiceEntryId: string
  invoiceNumber: string
  invoiceType: string
  invoiceDate: string
  buyerName: string
  amountInclTax: string
  linkedReceiptAmount: string
  remainingAmount: string
  entryStatus: string
  voucherNo: string
}

export interface ReceivableDetailResponse {
  customerId: string
  customerName: string
  unassigned: boolean
  source: string
  totals: ReceivableCustomerRow
  entries: ReceivableEntry[]
  candidates: ReceivableInvoiceCandidate[]
}

export interface ReceivableWriteResult {
  updated: number
  skipped: number
  entryIds: string[]
}

export interface ReceivableLinkResult extends ReceivableWriteResult {
  invoiceEntryId: string
  invoiceNumber: string
  invoiceType: string
}

export function getReceivableInvoiceSummary(params: {
  month_from?: string
  month_to?: string
  source?: ReceivableSourceFilter
}): Promise<ReceivableSummaryResponse> {
  return apiClient.get('/api/receivable-invoice/summary', { params })
}

export function getReceivableInvoiceDetail(params: {
  customer_id: string
  month_from?: string
  month_to?: string
  source?: ReceivableSourceFilter
}): Promise<ReceivableDetailResponse> {
  return apiClient.get('/api/receivable-invoice/detail', { params })
}

export function assignReceivableCustomer(payload: {
  entryIds: string[]
  customerId?: string
}): Promise<ReceivableWriteResult & { customerId: string; customerName: string }> {
  return apiClient.post('/api/receivable-invoice/assign-customer', payload)
}

export function linkReceivableInvoice(payload: {
  entryIds: string[]
  invoiceEntryId?: string
  invoiceNumber?: string
  invoiceType?: string
}): Promise<ReceivableLinkResult> {
  return apiClient.post('/api/receivable-invoice/link-invoice', payload)
}

export function unlinkReceivableInvoice(entryIds: string[]): Promise<ReceivableWriteResult> {
  return apiClient.post('/api/receivable-invoice/unlink-invoice', { entryIds })
}

export function markReceivableNoInvoice(entryIds: string[]): Promise<ReceivableWriteResult> {
  return apiClient.post('/api/receivable-invoice/mark-no-invoice', { entryIds })
}
