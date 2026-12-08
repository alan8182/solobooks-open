/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import apiClient from './client'

export type AnnualBonusTaxMode = 'separate' | 'combined'

export interface AnnualBonusBlindSpot {
  safeTarget: string
  currentNet: string
  safeNet: string
  extraNetGain: string
  companySaving: string
}

export interface AnnualBonusRecord {
  id: string
  sheet_id: string
  employee_id: string
  employee_name: string
  department?: string
  bonus_amount: number | string
  tax_mode: AnnualBonusTaxMode
  personal_tax: number | string
  tax_overridden: number
  net_amount: number | string
  blindSpot?: AnnualBonusBlindSpot | null
  ownerIitExempt?: boolean
  ownerIitNotice?: string
  rdProjectCount?: number
  rdAllocationRate?: string
}

export interface AnnualBonusSheet {
  id: string
  company_id: string
  fiscal_year: number
  batch_no: number
  title: string
  accrual_month: string
  status: 'draft' | 'pending_review' | 'accrued' | 'paid'
  accrual_voucher_id: string | null
  payment_voucher_id: string | null
  tax_paid_voucher_id: string | null
  tax_settlement_mode: 'separate' | 'combined_with_salary'
  tax_combined_note: string
  accrualVoucherStatus?: string | null
  paymentVoucherStatus?: string | null
  taxVoucherStatus?: string | null
  paymentStatus?: 'posted' | 'pending_review' | 'unpaid' | 'not_required'
  taxPaymentStatus?: 'posted' | 'pending_review' | 'unpaid' | 'not_required' | 'settled_combined'
  totalBonus: string
  totalTax: string
  totalNet: string
  positiveCount: number
  taxDue?: string
  netPayable?: string
  records: AnnualBonusRecord[]
}

export interface AnnualBonusTaxPreview {
  employeeId: string
  employeeName: string
  fiscalYear: number
  accrualMonth: string
  bonusAmount: string
  hireDateMissing: boolean
  monthlySpecialAdditional: string
  separateAlreadyUsed: boolean
  recommendedMode: AnnualBonusTaxMode
  taxSaving: string
  ownerIitExempt?: boolean
  ownerIitNotice?: string
  separate: {
    tax: string
    rate: string
    quickDeduction: string
    net: string
    blindSpot: AnnualBonusBlindSpot | null
  }
  combined: {
    tax: string
    rate: string
    quickDeduction: string
    net: string
    baseIncome: string
    baseTaxableIncome: string
    newTaxableIncome: string
    months: number
    startMonth: string
  }
}

export interface AnnualBonusPaymentSuggestion {
  sheetId: string
  fiscalYear: number
  batchNo: number
  title: string
  kind: 'pay' | 'tax'
  label: string
  amount: string
  payDate: string
  confidence: 'high' | 'medium'
  reason: string
  statement: {
    id: string
    date: string
    description: string
    amount: string
  }
}

export function listAnnualBonusSheets(year?: number): Promise<{ items: AnnualBonusSheet[] }> {
  return apiClient.get<{ items: AnnualBonusSheet[] }>('/api/salary/annual-bonus/sheets', {
    params: year ? { year } : undefined,
  })
}

export function createAnnualBonusSheet(payload: {
  fiscalYear: number
  accrualMonth?: string
  title?: string
}): Promise<AnnualBonusSheet> {
  return apiClient.post<AnnualBonusSheet>('/api/salary/annual-bonus/sheets', payload)
}

export function getAnnualBonusSheet(sheetId: string): Promise<AnnualBonusSheet> {
  return apiClient.get<AnnualBonusSheet>(`/api/salary/annual-bonus/sheets/${sheetId}`)
}

export function updateAnnualBonusSheet(
  sheetId: string,
  payload: {
    title?: string
    accrualMonth?: string
    records?: Array<{
      id: string
      bonus_amount: number
      tax_mode: AnnualBonusTaxMode
      personal_tax: number
      tax_overridden: boolean | number
    }>
  },
): Promise<AnnualBonusSheet> {
  return apiClient.put<AnnualBonusSheet>(`/api/salary/annual-bonus/sheets/${sheetId}`, payload)
}

export function deleteAnnualBonusSheet(sheetId: string): Promise<{ success: boolean }> {
  return apiClient.delete<{ success: boolean }>(`/api/salary/annual-bonus/sheets/${sheetId}`)
}

export function accrueAnnualBonusSheet(sheetId: string): Promise<AnnualBonusSheet> {
  return apiClient.post<AnnualBonusSheet>(`/api/salary/annual-bonus/sheets/${sheetId}/accrue`)
}

export function unaccrueAnnualBonusSheet(
  sheetId: string,
  reason: string,
  includePayments = false,
): Promise<
  AnnualBonusSheet & {
    reversalVoucherId?: string | null
    reversedVoucherIds?: string[]
    unmatchedStatementCount?: number
  }
> {
  return apiClient.post(`/api/salary/annual-bonus/sheets/${sheetId}/unaccrue`, {
    reason,
    includePayments,
  })
}

export function payAnnualBonusSheet(sheetId: string, payDate?: string): Promise<AnnualBonusSheet> {
  return apiClient.post<AnnualBonusSheet>(`/api/salary/annual-bonus/sheets/${sheetId}/pay`, {
    payDate: payDate || undefined,
  })
}

export function payAnnualBonusTax(sheetId: string, payDate?: string): Promise<AnnualBonusSheet> {
  return apiClient.post<AnnualBonusSheet>(`/api/salary/annual-bonus/sheets/${sheetId}/pay-tax`, {
    payDate: payDate || undefined,
  })
}

export function markAnnualBonusTaxCombined(
  sheetId: string,
  payload: { note?: string; undo?: boolean } = {},
): Promise<AnnualBonusSheet> {
  return apiClient.post<AnnualBonusSheet>(`/api/salary/annual-bonus/sheets/${sheetId}/tax-combined`, payload)
}

export function previewAnnualBonusTax(payload: {
  employeeId: string
  fiscalYear: number
  accrualMonth: string
  bonusAmount: number
  excludeSheetId?: string
  specialAdditional?: number | null
  otherDeduction?: number
}): Promise<AnnualBonusTaxPreview> {
  return apiClient.post<AnnualBonusTaxPreview>('/api/salary/annual-bonus/tax/preview', payload)
}

export function getAnnualBonusPaymentSuggestions(): Promise<{
  total: number
  suggestions: AnnualBonusPaymentSuggestion[]
}> {
  return apiClient.get('/api/salary/annual-bonus/payments/suggestions')
}

export function applyAnnualBonusPayment(payload: {
  sheetId: string
  kind: 'pay' | 'tax'
  statementId: string
}): Promise<AnnualBonusSheet & { statementId: string; linked: boolean; linkError?: string }> {
  return apiClient.post('/api/salary/annual-bonus/payments/apply', payload)
}

export function exportAnnualBonusSheet(sheetId: string): Promise<Blob> {
  return apiClient.get(`/api/salary/annual-bonus/sheets/${sheetId}/export`, { responseType: 'blob' })
}

export function exportAnnualBonusSlip(sheetId: string, recordId: string): Promise<Blob> {
  return apiClient.get(`/api/salary/annual-bonus/sheets/${sheetId}/slip/${recordId}`, { responseType: 'blob' })
}
