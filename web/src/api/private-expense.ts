/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import apiClient from './client'

export type PrivateRecordType = 'expense' | 'income' | 'platform_deduction' | 'deposit'
export type PrivateSettlementStatus = 'open' | 'transferred' | 'returned' | 'archived_offbook'
export type PrivateTaxExpectation =
  | 'pending_invoice'
  | 'permanent_no_invoice'
  | 'invoiced'
  | 'not_applicable'

export interface PrivateExpense {
  id: string
  company_id: string
  user_id: string
  title: string
  amount: number
  direction?: 'income' | 'expense'
  record_type?: PrivateRecordType
  platform?: string
  category: string
  occur_date: string
  payer: string
  owner_name?: string
  private_account?: string
  is_available?: boolean | number
  memo: string
  invoice_status?: 'no_invoice' | 'has_invoice' | 'substitute'
  tax_deduct_expectation?: PrivateTaxExpectation
  settlement_status?: PrivateSettlementStatus
  linked_entry_id?: string
  linked_voucher_no?: string
  settled_at?: string
  settled_note?: string
  substitute_entry_id?: string
  substitute_memo?: string
  created_at: string
  updated_at: string
}

export interface PrivateExpenseCreateRequest {
  title: string
  amount: number
  direction?: 'income' | 'expense'
  record_type?: PrivateRecordType
  platform?: string
  category?: string
  occur_date?: string
  payer?: string
  owner_name?: string
  private_account?: string
  is_available?: boolean
  memo?: string
  invoice_status?: 'no_invoice' | 'has_invoice' | 'substitute'
  tax_deduct_expectation?: PrivateTaxExpectation
  settlement_status?: PrivateSettlementStatus
  linked_entry_id?: string
  linked_voucher_no?: string
  settled_at?: string
  settled_note?: string
  substitute_entry_id?: string
  substitute_memo?: string
}

export interface PrivateExpenseListResponse {
  items: PrivateExpense[]
  total: number
  page: number
  page_size: number
}

export interface PrivateExpenseOwnerSummary {
  owner_name: string
  count: number
  income_amount: number
  expense_amount: number
  deposit_amount: number
  available_income_amount: number
  offset_amount: number
  balance_amount: number
}

export interface PrivateExpensePlatformSummary {
  platform: string
  count: number
  income_amount: number
  deduction_amount: number
  net_income_amount: number
  expense_amount: number
  deposit_amount: number
  transferred_count: number
}

export interface PrivateExpenseSummary {
  count: number
  open_count?: number
  open_expense_amount?: number
  pending_invoice_expense_amount?: number
  permanent_no_invoice_expense_amount?: number
  open_income_gross_amount?: number
  open_platform_deduction_amount?: number
  open_net_income_amount?: number
  open_available_income_amount?: number
  open_restricted_income_amount?: number
  open_deposit_amount?: number
  returned_deposit_amount?: number
  transferred_count?: number
  transferred_amount?: number
  platforms?: PrivateExpensePlatformSummary[]
  available_owners?: string[]
  available_platforms?: string[]
  // 兼容旧字段
  total_amount: number
  income_amount: number
  expense_amount: number
  deposit_amount?: number
  available_income_amount?: number
  offset_amount: number
  balance_amount: number
  owners?: PrivateExpenseOwnerSummary[]
}

export interface PrivateExpenseFilter {
  direction?: string
  recordType?: string
  platform?: string
  settlementStatus?: string
  invoiceStatus?: string
  startDate?: string
  endDate?: string
}

export interface TransferToLedgerPayload {
  title?: string
  category?: string
  occur_date?: string
  payer?: string
  fund_destination?: 'private_account' | 'company_account'
  billing_status?: 'has_invoice' | 'no_invoice'
  invoice_number?: string
  mark_tax_adjustment?: boolean
  confirm?: boolean
  allow_backfill?: boolean
  backfill_reason?: string
  note?: string
}

export interface TransferToLedgerResponse {
  expense: PrivateExpense
  entry: Record<string, any>
}

function buildFilterParams(ownerName = '', filter?: PrivateExpenseFilter): Record<string, any> {
  const params: Record<string, any> = {}
  if (ownerName) params.owner_name = ownerName
  if (filter?.direction) params.direction = filter.direction
  if (filter?.recordType) params.record_type = filter.recordType
  if (filter?.platform) params.platform = filter.platform
  if (filter?.settlementStatus) params.settlement_status = filter.settlementStatus
  if (filter?.invoiceStatus) params.invoice_status = filter.invoiceStatus
  if (filter?.startDate) params.start_date = filter.startDate
  if (filter?.endDate) params.end_date = filter.endDate
  return params
}

export function getExpenses(
  page = 1,
  pageSize = 20,
  ownerName = '',
  filter?: PrivateExpenseFilter,
): Promise<PrivateExpenseListResponse> {
  const params: Record<string, any> = {
    page,
    page_size: pageSize,
    ...buildFilterParams(ownerName, filter),
  }
  return apiClient.get('/api/private-expenses', { params })
}

export async function getAllExpenses(
  ownerName = '',
  filter?: PrivateExpenseFilter,
): Promise<PrivateExpense[]> {
  const pageSize = 200
  const items: PrivateExpense[] = []
  let page = 1

  while (true) {
    const response = await getExpenses(page, pageSize, ownerName, filter)
    items.push(...response.items)
    if (items.length >= response.total || response.items.length === 0) break
    page += 1
  }

  return items
}

export function getExpenseSummary(
  ownerName = '',
  filter?: PrivateExpenseFilter,
): Promise<PrivateExpenseSummary> {
  return apiClient.get('/api/private-expenses/summary', {
    params: buildFilterParams(ownerName, filter),
  })
}

export function getExpense(id: string): Promise<PrivateExpense> {
  return apiClient.get(`/api/private-expenses/${id}`)
}

export function createExpense(data: PrivateExpenseCreateRequest): Promise<PrivateExpense> {
  return apiClient.post('/api/private-expenses', data)
}

export function updateExpense(
  id: string,
  data: Partial<PrivateExpenseCreateRequest>,
): Promise<PrivateExpense> {
  return apiClient.put(`/api/private-expenses/${id}`, data)
}

export function deleteExpense(id: string): Promise<{ ok: boolean }> {
  return apiClient.delete(`/api/private-expenses/${id}`)
}

export function transferExpenseToLedger(
  id: string,
  payload: TransferToLedgerPayload,
): Promise<TransferToLedgerResponse> {
  return apiClient.post(`/api/private-expenses/${id}/transfer-to-ledger`, payload)
}

export function linkExpenseToEntry(
  id: string,
  entryId: string,
  note = '',
): Promise<TransferToLedgerResponse> {
  return apiClient.post(`/api/private-expenses/${id}/link-entry`, {
    entry_id: entryId,
    note,
  })
}

export function settleExpense(
  id: string,
  status: 'returned' | 'archived_offbook' | 'open',
  note = '',
  settledAt = '',
): Promise<PrivateExpense> {
  return apiClient.post(`/api/private-expenses/${id}/settle`, {
    status,
    note,
    settled_at: settledAt,
  })
}
