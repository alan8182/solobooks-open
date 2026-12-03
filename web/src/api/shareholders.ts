/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import apiClient from './client'

/** 股东档案：认缴/实缴锚点 + 单一经营者（老板）标记。 */
export interface Shareholder {
  id?: string
  name: string
  entityType: 'natural' | 'corporate'
  subscribedCapital?: string | null
  capitalRatio?: string
  taxId?: string
  isController: boolean
  partnerId?: string | null
  note?: string
  isActive?: boolean
  createdAt?: string
  updatedAt?: string
  /** 保存时若勾选同步员工档案，回执里带同步结果 */
  employeeOwnerSynced?: boolean
}

export interface ShareholderInput extends Omit<Shareholder, 'id' | 'createdAt' | 'updatedAt' | 'partnerId' | 'employeeOwnerSynced'> {
  /** 勾选后单向写入同名在职员工的 is_owner（税务域） */
  syncEmployeeOwner?: boolean
}

export interface ShareholderOption {
  id: string
  name: string
  isController: boolean
  entityType: 'natural' | 'corporate'
}

const BASE = '/api/shareholders'

export async function getShareholders(params: { keyword?: string; includeInactive?: boolean } = {}) {
  return apiClient.get(BASE, { params }) as Promise<{ items: Shareholder[]; total: number }>
}

/** 录账下拉：在职股东名单（含谁是老板） */
export async function getShareholderOptions() {
  return apiClient.get(`${BASE}/options`) as Promise<ShareholderOption[]>
}

export async function addShareholder(payload: ShareholderInput) {
  return apiClient.post(BASE, payload) as Promise<Shareholder>
}

export async function updateShareholder(id: string, payload: Partial<ShareholderInput>) {
  return apiClient.put(`${BASE}/${id}`, payload) as Promise<Shareholder>
}

/** 把员工档案里「是老板」的在职员工导入为股东档案（幂等，补存量） */
export async function importShareholderOwners() {
  return apiClient.post(`${BASE}/import-owners`) as Promise<{
    created: string[]
    existed: string[]
    total: number
  }>
}

export async function deactivateShareholder(id: string) {
  return apiClient.post(`${BASE}/${id}/deactivate`) as Promise<Shareholder>
}

export async function deleteShareholder(id: string) {
  return apiClient.delete(`${BASE}/${id}`) as Promise<{ id: string; deleted: boolean }>
}
