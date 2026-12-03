/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'
import {
  ROLE_LABELS,
  canAuditShare,
  canManageBilling,
  canManageCompany,
  canManageMcpTokens,
  canManageMembers,
  canPost,
  canWrite,
  isReadOnly,
  normalizeRole,
} from '@/utils/permissions'

describe('permissions matrix', () => {
  it('defaults unknown/missing roles to owner for backward compatibility', () => {
    expect(normalizeRole(undefined)).toBe('owner')
    expect(normalizeRole(null)).toBe('owner')
    expect(normalizeRole('unknown')).toBe('owner')
  })

  it('grants full permissions to owner', () => {
    expect(canWrite('owner')).toBe(true)
    expect(canPost('owner')).toBe(true)
    expect(canManageMembers('owner')).toBe(true)
    expect(canManageCompany('owner')).toBe(true)
    expect(canManageBilling('owner')).toBe(true)
    expect(canAuditShare('owner')).toBe(true)
    expect(canManageMcpTokens('owner')).toBe(true)
    expect(isReadOnly('owner')).toBe(false)
  })

  it('grants full accounting/posting/audit-share but blocks owner-only management for accountant', () => {
    expect(canWrite('accountant')).toBe(true)
    expect(canPost('accountant')).toBe(true)
    expect(canAuditShare('accountant')).toBe(true)
    expect(canManageMcpTokens('accountant')).toBe(true)
    expect(canManageMembers('accountant')).toBe(false)
    expect(canManageCompany('accountant')).toBe(false)
    expect(canManageBilling('accountant')).toBe(false)
    expect(isReadOnly('accountant')).toBe(false)
  })

  it('grants draft write only to preparer', () => {
    expect(canWrite('preparer')).toBe(true)
    expect(canPost('preparer')).toBe(false)
    expect(canAuditShare('preparer')).toBe(false)
    expect(canManageMcpTokens('preparer')).toBe(false)
    expect(canManageMembers('preparer')).toBe(false)
    expect(canManageCompany('preparer')).toBe(false)
    expect(canManageBilling('preparer')).toBe(false)
    expect(isReadOnly('preparer')).toBe(false)
  })

  it('restricts viewer to read-only across all actions', () => {
    expect(canWrite('viewer')).toBe(false)
    expect(canPost('viewer')).toBe(false)
    expect(canAuditShare('viewer')).toBe(false)
    expect(canManageMcpTokens('viewer')).toBe(false)
    expect(canManageMembers('viewer')).toBe(false)
    expect(canManageCompany('viewer')).toBe(false)
    expect(canManageBilling('viewer')).toBe(false)
    expect(isReadOnly('viewer')).toBe(true)
  })

  it('has readable labels for all four roles', () => {
    expect(Object.keys(ROLE_LABELS)).toEqual(['owner', 'accountant', 'preparer', 'viewer'])
  })
})
