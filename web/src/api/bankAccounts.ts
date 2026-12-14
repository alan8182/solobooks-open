/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import apiClient from '@/api/client'
import type { CashAccountsSummary } from '@/utils/cashAccounts'

export interface BankAccountItem {
  id: string
  companyId: string
  name: string
  bankName: string
  accountNo: string
  accountNoLast4: string
  accountType: 'basic' | 'general' | 'personal_biz'
  openingBalance: number
  openingBalanceText: string
  isDefault: boolean
  isActive: boolean
  note: string
  createdAt?: string
  updatedAt?: string
}

export interface BankAccountListResponse {
  items: BankAccountItem[]
  defaultAccountId: string | null
  isMultiAccount: boolean
}

export interface BankAccountPayload {
  name: string
  bank_name?: string
  account_no?: string
  account_type?: 'basic' | 'general' | 'personal_biz'
  opening_balance?: number
  is_default?: boolean
  note?: string
}

export async function fetchBankAccounts(includeInactive = false): Promise<BankAccountListResponse> {
  return await apiClient.get('/api/bank/accounts', {
    params: includeInactive ? { include_inactive: true } : undefined,
  })
}

export async function createBankAccountApi(payload: BankAccountPayload): Promise<{ item: BankAccountItem }> {
  return await apiClient.post('/api/bank/accounts', payload)
}

export async function updateBankAccountApi(
  accountId: string,
  payload: Partial<BankAccountPayload>,
): Promise<{ item: BankAccountItem }> {
  return await apiClient.put(`/api/bank/accounts/${accountId}`, payload)
}

export async function deactivateBankAccountApi(accountId: string): Promise<{ item: BankAccountItem }> {
  return await apiClient.post(`/api/bank/accounts/${accountId}/deactivate`)
}

export async function syncOpeningBankAccountsApi(
  accounts: BankAccountPayload[],
): Promise<{ items: BankAccountItem[]; isMultiAccount: boolean }> {
  return await apiClient.post('/api/bank/accounts/sync-opening', { accounts })
}

export async function fetchCashAccountsSummary(month?: string): Promise<CashAccountsSummary> {
  return await apiClient.get('/api/bank/cash-accounts-summary', {
    params: month ? { month } : undefined,
  })
}

export interface PlatformBalanceSnapshotPayload {
  platform: 'alipay' | 'wechat'
  month: string
  closingBalance: number
  asOfDate?: string
  note?: string
}

export async function savePlatformBalanceSnapshot(
  payload: PlatformBalanceSnapshotPayload,
): Promise<{ ok: boolean; item: Record<string, any> }> {
  return await apiClient.put('/api/bank/platform-balance-snapshot', payload)
}
