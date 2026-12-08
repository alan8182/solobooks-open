/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import apiClient from './client'
import type { RdExpenseTypeOption, RdProject } from './types'
import { makeIdempotencyKey } from './client'

export interface RdProjectInput {
  code: string
  name: string
  manager?: string
  startDate: string
  endDate?: string
  capitalizationStartDate?: string | null
  status: 'draft' | 'active' | 'completed'
  initiationDocumentStatus: 'missing' | 'partial' | 'complete'
  notes?: string
}

export interface RdLedgerItem {
  date: string
  voucherNo?: string
  entryId: string
  summary: string
  projectCode: string
  projectName: string
  expenseTypeLabel: string
  accountCode: string
  stage?: 'expensed' | 'capitalized'
  amount: number
  allocationRate: number
  allocationMethod: string
  allocationBasis?: string
  isOverseas?: boolean
}

export interface RdUnallocatedItem {
  entryId: string
  date: string
  voucherNo?: string
  summary: string
  accountCode: string
  accountName: string
  stage?: 'expensed' | 'capitalized'
  amount: number
  reason: string
  status: 'draft' | 'pending_review' | 'posted'
}

export interface RdCorrectionAllocation {
  projectId: string
  expenseType: RdExpenseTypeOption['value']
  amount: number
  allocationMethod: 'direct' | 'timesheet' | 'usage' | 'area' | 'quantity' | 'other'
  allocationBasis?: string
  notes?: string
  /** 委托研发境内/境外拆分（申报口径）；仅 expenseType=outsourced 时有意义 */
  isOverseas?: boolean
}

export interface RdReconciliationSummary {
  policyVersion: string
  policyLabel: string
  policyDisclaimer: string
  region?: string
  programBatch?: string
  ledgerTotal: number
  generalLedgerTotal: number
  difference: number
  isReconciled: boolean
  unallocatedCount: number
  taxDeductionApplicable?: boolean
  taxDeductionNotice?: string
  /** 资本化研发支出（4301002）净额：不参与费用化归集与当期加计，仅在提示里亮边界 */
  capitalizedExpenseAmount?: string
  capitalizedAllocatedAmount?: string
  capitalizedUnallocatedAmount?: string
  transferredToIntangibleAmount?: string
  capitalizedExpenseNote?: string
  policyStatus: 'suggested' | 'waiting_review' | 'not_included'
  projectSummary: Array<{ projectId: string; projectCode: string; projectName: string; amount: number }>
  expenseTypeSummary: Array<{ value: string; label: string; accountCode: string; amount: number }>
  evidenceIssues: Array<{
    entryId: string
    voucherNo?: string
    projectId: string
    projectCode: string
    type: string
    message: string
    amount: number
  }>
  evidenceDocuments: RdEvidenceDocument[]
  policyReviewItems: Array<{
    entryId: string
    voucherNo?: string
    projectCode: string
    expenseTypeLabel: string
    amount: number
    status: 'suggested' | 'waiting_review' | 'not_included'
    reason: string
  }>
}

export interface RdEvidenceDocument {
  id: string
  projectId: string
  entryId?: string
  documentType: string
  referenceNo?: string
  fileUrl?: string
  status: 'available' | 'pending_review' | 'missing'
  notes?: string
  createdAt: string
}

export interface RdEvidenceInput {
  projectId: string
  entryId?: string
  documentType: 'initiation' | 'invoice' | 'receipt' | 'contract' | 'timesheet' | 'material_issue' | 'usage_log' | 'acceptance' | 'other'
  referenceNo?: string
  fileUrl?: string
  status: 'available' | 'pending_review' | 'missing'
  notes?: string
}

export function getRdProjects(includeArchived = false): Promise<RdProject[]> {
  return apiClient.get('/api/rd/projects', { params: { include_archived: includeArchived } })
}

export function createRdProject(data: RdProjectInput): Promise<RdProject> {
  return apiClient.post('/api/rd/projects', data)
}

export function updateRdProject(id: string, data: Partial<Omit<RdProjectInput, 'status'>> & { status?: RdProject['status'] }): Promise<RdProject> {
  return apiClient.patch(`/api/rd/projects/${id}`, data)
}

export function getRdExpenseTypes(): Promise<{ items: RdExpenseTypeOption[] }> {
  return apiClient.get('/api/rd/expense-types')
}

export function getRdLedger(params: { startDate: string; endDate: string; projectId?: string }): Promise<{ items: RdLedgerItem[]; total: number }> {
  return apiClient.get('/api/rd/ledger', { params })
}

export function getRdUnallocated(): Promise<{ items: RdUnallocatedItem[]; count: number }> {
  return apiClient.get('/api/rd/unallocated')
}

export function correctRdUnallocated(
  entryId: string,
  data: { correctionDate: string; reason: string; allocations: RdCorrectionAllocation[] },
): Promise<{ originalEntryId: string; reversalEntryId?: string; correctedEntry: Record<string, unknown> }> {
  return apiClient.post(`/api/rd/unallocated/${entryId}/correct`, data, {
    headers: { 'Idempotency-Key': makeIdempotencyKey() },
  })
}

export function getRdReconciliationSummary(params: {
  startDate: string
  endDate: string
  policyVersion?: string
  region?: string
  programBatch?: string
}): Promise<RdReconciliationSummary> {
  return apiClient.get('/api/rd/reconciliation-summary', { params })
}

export function getRdEvidenceTypes(): Promise<{ items: Array<{ value: string; label: string }> }> {
  return apiClient.get('/api/rd/evidence-types')
}

export function getRdEvidence(params: { projectId?: string; entryId?: string } = {}): Promise<{ items: RdEvidenceDocument[] }> {
  return apiClient.get('/api/rd/evidence', { params })
}

export function createRdEvidence(data: RdEvidenceInput): Promise<RdEvidenceDocument> {
  return apiClient.post('/api/rd/evidence', data)
}

export interface RdDeductionAmounts {
  personnel: string
  directInput: string
  depreciation: string
  amortization: string
  design: string
  firstFiveSubtotal: string
  otherRelated: string
  otherRelatedAdjusted: string | null
  outsourcedDomestic: string
  outsourcedDomesticAllowed: string
  outsourcedOverseas: string
  outsourcedOverseasAdjusted: string | null
  allowedTotal: string
}

export interface RdDeductionRow extends RdDeductionAmounts {
  projectId: string
  projectCode: string
  projectName: string
  completion: '未结束' | '已结束'
  expenditureType: '费用化' | '资本化'
}

export interface RdDeductionSummary {
  year: number
  startDate: string
  endDate: string
  taxId: string
  companyName: string
  policyBasis: string
  warnings: Array<{ code: string; level: 'info' | 'warning' | 'error'; message: string }>
  rows: RdDeductionRow[]
  capitalizedSubtotal: RdDeductionAmounts
  expensedSubtotal: RdDeductionAmounts
  otherItems: RdDeductionAmounts
  total: RdDeductionAmounts
  limits: {
    otherRelated: { actual: string; cap: string; adjusted: string; isLimited: boolean }
    overseas: { actual: string; base80: string; cap: string; adjusted: string; isLimited: boolean }
  }
  projectCount: number
  taxDeductionApplicable?: boolean
  taxDeductionNotice?: string
}

export function getRdDeductionSummary(params: {
  startDate: string
  endDate: string
}): Promise<RdDeductionSummary> {
  return apiClient.get('/api/rd/deduction-summary', { params })
}

/** 官方 12/14 列研发支出辅助账（含 17 列汇总表）。后端生成 xlsx。 */
export function exportRdOfficialAuxiliary(params: {
  startDate: string
  endDate: string
  projectId?: string
}): Promise<Blob> {
  return apiClient.get('/api/rd/export/auxiliary', {
    params,
    responseType: 'blob',
    timeout: 120000,
  }) as unknown as Promise<Blob>
}

/** 研发费用审计底稿（汇总审定表 + 按费用类别审定表/科目检查表）。 */
export function exportRdAuditPapers(params: {
  startDate: string
  endDate: string
}): Promise<Blob> {
  return apiClient.get('/api/rd/export/audit-papers', {
    params,
    responseType: 'blob',
    timeout: 120000,
  }) as unknown as Promise<Blob>
}
