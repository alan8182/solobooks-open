/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import apiClient from './client'
import type { CompanyRole, PostingPolicy } from '@/utils/permissions'

export interface CompanyMemberItem {
  userId: string
  role: CompanyRole
  status: 'active' | 'invited' | 'disabled'
  isOwner: boolean
  nickname: string
  avatar: string
  phoneMasked: string
  joinedAt?: string | null
}

export interface CompanyMembersResponse {
  members: CompanyMemberItem[]
  postingPolicy: PostingPolicy
}

export interface CompanyInvitationItem {
  id: string
  role: Exclude<CompanyRole, 'owner'>
  inviteePhoneMasked: string
  requiresPhoneMatch: boolean
  note: string
  status: 'pending' | 'accepted' | 'revoked' | 'expired'
  expiresAt?: string | null
  acceptedBy?: string | null
  acceptedAt?: string | null
  revokedAt?: string | null
  createdAt?: string | null
}

export interface CreateInvitationRequest {
  role: Exclude<CompanyRole, 'owner'>
  inviteePhone?: string
  note?: string
  expiresInDays?: number
}

export interface CreatedInvitationResponse extends CompanyInvitationItem {
  token: string
  invitePath: string
}

export interface InvitationPreviewResponse {
  companyName: string
  role: Exclude<CompanyRole, 'owner'>
  status: 'pending' | 'accepted' | 'revoked' | 'expired'
  expiresAt?: string | null
  requiresPhoneMatch: boolean
  inviteePhoneMasked: string
  inviterName: string
  note: string
}

export interface AcceptInvitationResponse {
  access_token: string
  token_type: string
  user_id: string
  company_id: string
  company_name: string
  role: Exclude<CompanyRole, 'owner'>
  expires_in: string
}

export function fetchCompanyMembers(companyId: string): Promise<CompanyMembersResponse> {
  return apiClient.get(`/api/auth/companies/${companyId}/members`)
}

export function updateCompanyMember(
  companyId: string,
  userId: string,
  data: { role?: Exclude<CompanyRole, 'owner'>; status?: 'active' | 'disabled' },
): Promise<{ userId: string; role: CompanyRole; status: string }> {
  return apiClient.patch(`/api/auth/companies/${companyId}/members/${userId}`, data)
}

export function removeCompanyMember(
  companyId: string,
  userId: string,
): Promise<{ userId: string; role: CompanyRole; status: string; removed?: boolean }> {
  return apiClient.delete(`/api/auth/companies/${companyId}/members/${userId}`)
}

export function leaveCompany(
  companyId: string,
): Promise<{ companyId: string; userId: string; left: boolean }> {
  return apiClient.post(`/api/auth/companies/${companyId}/leave`)
}

export function fetchCompanyInvitations(
  companyId: string,
): Promise<{ invitations: CompanyInvitationItem[] }> {
  return apiClient.get(`/api/auth/companies/${companyId}/invitations`)
}

export function createCompanyInvitation(
  companyId: string,
  data: CreateInvitationRequest,
): Promise<CreatedInvitationResponse> {
  return apiClient.post(`/api/auth/companies/${companyId}/invitations`, data)
}

export function revokeCompanyInvitation(
  companyId: string,
  invitationId: string,
): Promise<CompanyInvitationItem> {
  return apiClient.post(`/api/auth/companies/${companyId}/invitations/${invitationId}/revoke`)
}

export function fetchInvitationPreview(token: string): Promise<InvitationPreviewResponse> {
  return apiClient.get(`/api/auth/invitations/${encodeURIComponent(token)}`)
}

export function acceptInvitation(token: string): Promise<AcceptInvitationResponse> {
  return apiClient.post(`/api/auth/invitations/${encodeURIComponent(token)}/accept`)
}
