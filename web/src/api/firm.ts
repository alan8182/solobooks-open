/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import apiClient from './client'

export type FirmRole = 'admin' | 'accountant'

export interface FirmInfo {
  id: string
  name: string
  ownerUserId: string
  bindCode: string
  status: string
  createdAt?: string | null
}

export interface FirmMemberSelf {
  userId: string
  role: FirmRole
  displayName: string
  status: string
}

export interface FirmMeResponse {
  hasFirm: boolean
  firm: FirmInfo | null
  member: FirmMemberSelf | null
  stats: {
    activeClientCount: number
    myAssignedCount: number
    activeMemberCount: number
  } | null
}

export interface FirmMemberItem {
  userId: string
  role: FirmRole
  displayName: string
  nickname: string
  phone: string
  status: 'active' | 'disabled' | string
  assignedClientCount: number
  createdAt?: string | null
}

export interface FirmClientSummary {
  total: number
  unsubmitted: number
  pendingReview: number
  returned: number
  closed: number
  unclaimed: number
  unassigned: number
}

export interface FirmClientItem {
  id: string
  companyId: string
  companyName: string
  taxpayerType: string
  companyType: string
  onboardingSource: 'firm_created' | 'owner_bound' | string
  claimed: boolean
  claimedBy?: string | null
  claimedAt?: string | null
  claimExpiresAt?: string | null
  assignedAccountantId?: string | null
  assignedAccountantName: string
  serviceTag: string
  note: string
  period: string
  periodStatus: string
  reviewStatus: 'none' | 'submitted' | 'returned' | 'approved' | string
  submittedAt?: string | null
  closedAt?: string | null
  reviewNote?: string | null
  createdAt?: string | null
}

export interface FirmClientsResponse {
  firmId: string
  month: string
  role: FirmRole
  summary: FirmClientSummary
  items: FirmClientItem[]
}

export interface CreateFirmClientResponse {
  id: string
  firmId: string
  companyId: string
  companyName: string
  onboardingSource: string
  assignedAccountantId?: string | null
  claimToken: string
  claimExpiresAt: string
}

export interface ClaimPreviewResponse {
  companyId: string
  companyName: string
  firmId: string
  firmName: string
  expiresAt?: string | null
}

export interface ClaimClientResponse {
  accessToken: string
  companyId: string
  companyName: string
  firm: FirmInfo
  role: string
}

export interface CompanyFirmBindingResponse {
  bound: boolean
  firm: { id: string; name: string } | null
  binding: {
    id: string
    onboardingSource: string
    assignedAccountantId?: string | null
    assignedAccountantName: string
    claimed: boolean
    createdAt?: string | null
  } | null
}

export interface EnterFirmClientResponse {
  accessToken: string
  companyId: string
  companyName: string
  firm: FirmInfo
  role: string
  firmRole: FirmRole
}

export function getFirmMe(): Promise<FirmMeResponse> {
  return apiClient.get('/api/firm/me')
}

export function createFirm(payload: { name: string; displayName?: string }): Promise<FirmMeResponse> {
  return apiClient.post('/api/firm', payload)
}

export function listFirmMembers(): Promise<{ firmId: string; items: FirmMemberItem[] }> {
  return apiClient.get('/api/firm/members')
}

export function addFirmMember(payload: {
  phone?: string
  userId?: string
  role?: FirmRole
  displayName?: string
}): Promise<FirmMemberItem> {
  return apiClient.post('/api/firm/members', payload)
}

export function updateFirmMember(
  targetUserId: string,
  payload: {
    role?: FirmRole
    displayName?: string
    status?: 'active' | 'disabled'
    reassignToUserId?: string
  },
): Promise<{ userId: string; role: FirmRole; displayName: string; status: string; reassignedCount: number }> {
  return apiClient.patch(`/api/firm/members/${encodeURIComponent(targetUserId)}`, payload)
}

export function listFirmClients(params: {
  month?: string
  accountantId?: string
  reviewStatus?: string
  periodStatus?: string
  keyword?: string
} = {}): Promise<FirmClientsResponse> {
  return apiClient.get('/api/firm/clients', { params })
}

export function createFirmClient(payload: {
  name: string
  taxpayerType?: string
  companyType?: string
  startDate?: string
  assignedAccountantId?: string | null
  serviceTag?: string
  note?: string
}): Promise<CreateFirmClientResponse> {
  return apiClient.post('/api/firm/clients', payload)
}

export function regenerateClaimToken(
  companyId: string,
): Promise<{ companyId: string; claimToken: string; claimExpiresAt: string }> {
  return apiClient.post(`/api/firm/clients/${encodeURIComponent(companyId)}/claim-token`)
}

export function previewClaimToken(token: string): Promise<ClaimPreviewResponse> {
  return apiClient.get('/api/firm/claim/preview', { params: { token } })
}

export function claimFirmClient(token: string): Promise<ClaimClientResponse> {
  return apiClient.post('/api/firm/claim', { token })
}

export function bindCompanyToFirm(payload: {
  bindCode: string
  companyId?: string
  serviceTag?: string
  note?: string
}): Promise<Record<string, unknown>> {
  return apiClient.post('/api/firm/bind', payload)
}

export function getCurrentCompanyBinding(): Promise<CompanyFirmBindingResponse> {
  return apiClient.get('/api/firm/binding')
}

export function assignFirmClient(
  companyId: string,
  assignedAccountantId: string | null,
): Promise<{ companyId: string; assignedAccountantId: string | null }> {
  return apiClient.patch(`/api/firm/clients/${encodeURIComponent(companyId)}/assign`, {
    assignedAccountantId,
  })
}

export function unbindFirmClient(
  companyId: string,
  reason = '',
): Promise<{ companyId: string; firmId: string; status: string }> {
  return apiClient.post(`/api/firm/clients/${encodeURIComponent(companyId)}/unbind`, { reason })
}

export function enterFirmClient(companyId: string): Promise<EnterFirmClientResponse> {
  return apiClient.post(`/api/firm/clients/${encodeURIComponent(companyId)}/enter`)
}

export interface TeamInviteTokenResponse {
  firmId: string
  firmName: string
  inviteToken: string
  expiresAt: string
}

export interface TeamInvitePreviewResponse {
  firmId: string
  firmName: string
  role: FirmRole
  expiresAt?: string | null
}

export interface JoinFirmTeamResponse {
  alreadyMember: boolean
  firm: FirmInfo
  member: FirmMemberSelf
}

export function createTeamInviteToken(): Promise<TeamInviteTokenResponse> {
  return apiClient.post('/api/firm/members/invite-token')
}

export function previewTeamInviteToken(token: string): Promise<TeamInvitePreviewResponse> {
  return apiClient.get('/api/firm/members/invite/preview', { params: { token } })
}

export function joinFirmByInviteToken(payload: {
  token: string
  displayName?: string
}): Promise<JoinFirmTeamResponse> {
  return apiClient.post('/api/firm/members/join', payload)
}
