/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

export type CompanyRole = 'owner' | 'accountant' | 'preparer' | 'viewer'
export type PostingPolicy = 'owner_self_post' | 'maker_checker'

export const ROLE_LABELS: Record<CompanyRole, string> = {
  owner: '所有者',
  accountant: '会计',
  preparer: '制单员',
  viewer: '只读查看',
}

export const ROLE_DESCRIPTIONS: Record<CompanyRole, string> = {
  owner: '拥有企业账套全部财务、成员管理、双人复核配置与套餐计费权限',
  accountant: '可完成全套记账、凭证审核过账、银行对账、结账/反结账、期初建账与年度结转',
  preparer: '可上传发票、导入并认领银行流水、录入费用与生成草稿凭证，不可过账或结账',
  viewer: '可查看经营仪表盘、财务报表、凭证与流水明细并导出底稿，不可修改任何账务数据',
}

export const ROLE_TAG_TYPES: Record<CompanyRole, 'info' | 'success' | 'warning' | 'default'> = {
  owner: 'info',
  accountant: 'success',
  preparer: 'warning',
  viewer: 'default',
}

export function normalizeRole(raw?: string | null): CompanyRole {
  if (raw === 'owner' || raw === 'accountant' || raw === 'preparer' || raw === 'viewer') {
    return raw
  }
  return 'owner'
}

export function canWrite(role?: string | null): boolean {
  const r = normalizeRole(role)
  return r === 'owner' || r === 'accountant' || r === 'preparer'
}

export function canPost(role?: string | null): boolean {
  const r = normalizeRole(role)
  return r === 'owner' || r === 'accountant'
}

export function canManageMembers(role?: string | null): boolean {
  return normalizeRole(role) === 'owner'
}

export function canManageCompany(role?: string | null): boolean {
  return normalizeRole(role) === 'owner'
}

export function canManageBilling(role?: string | null): boolean {
  return normalizeRole(role) === 'owner'
}

export function canAuditShare(role?: string | null): boolean {
  const r = normalizeRole(role)
  return r === 'owner' || r === 'accountant'
}

export function canManageMcpTokens(role?: string | null): boolean {
  const r = normalizeRole(role)
  return r === 'owner' || r === 'accountant'
}

export function isReadOnly(role?: string | null): boolean {
  return normalizeRole(role) === 'viewer'
}
