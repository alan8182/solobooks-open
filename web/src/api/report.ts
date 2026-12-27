/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import apiClient from './client'
import type {
  MonthlyReportResponse,
  ReportDiagnosisResponse,
  HealthScoreResponse,
  ArchiveChecklistResponse,
  BalanceSheetResponse,
  CashFlowResponse,
  IncomeStatementResponse,
  IncomeStatementViewMode,
  IncomeStatementBasis,
  ComparisonResponse,
  CashForecastResponse,
  CashForecastConfig,
  BusinessAttributionResponse,
} from './types'

export function getMonthlyReport(
  period: string,
  periodType: 'month' | 'quarter' | 'year' = 'month',
  includeSummary = false,
  includeDrafts = false,
): Promise<MonthlyReportResponse> {
  const payload: Record<string, unknown> = {
    month: period,
    period,
    periodType,
  }
  if (includeSummary) {
    payload.includeSummary = true
  }
  if (includeDrafts) {
    payload.includeDrafts = true
  }
  return apiClient.post('/api/report/monthly', payload)
}

export function getReportDiagnosis(
  period: string,
  periodType: 'month' | 'quarter' | 'year' = 'month',
  includeDrafts = false,
): Promise<ReportDiagnosisResponse> {
  return apiClient.post('/api/report/diagnosis', { month: period, period, periodType, includeDrafts })
}

export function getHealthScore(month: string, includeDiagnosis = false): Promise<HealthScoreResponse> {
  return apiClient.post('/api/health-score', { month, includeDiagnosis })
}

export function getArchiveChecklist(month: string): Promise<ArchiveChecklistResponse> {
  return apiClient.post('/api/report/archive-checklist', { month })
}

export function downloadArchivePackageZip(month: string): Promise<Blob> {
  return apiClient.post(
    '/api/report/archive-package',
    { month },
    { responseType: 'blob', timeout: 120_000 },
  )
}

export function getBalanceSheet(month: string, periodType: 'month' | 'quarter' = 'month'): Promise<BalanceSheetResponse> {
  return apiClient.post('/api/report/balance-sheet', { month, periodType })
}

export function getCashFlow(month: string, periodType: 'month' | 'quarter' = 'month'): Promise<CashFlowResponse> {
  return apiClient.post('/api/report/cash-flow', { month, periodType })
}

export interface EquityChangeRow {
  key: string
  label: string
  priorYearEnd: number
  increase: number
  decrease: number
  yearEnd: number
  isRetained?: boolean
}

/** 会计视图：会企04表节次结构 × 小企业四组件，每行为「项目 × 各权益组件金额」 */
export interface EquityStandardColumn {
  key: string
  label: string
}

export interface EquityStandardRow {
  key: string
  label: string
  level?: number
  kind?: 'item' | 'section' | 'total'
  values: Record<string, number>
}

export interface EquityChangesResponse {
  year: number
  rows: EquityChangeRow[]
  netProfit: number
  totals: { priorYearEnd: number; increase: number; decrease: number; yearEnd: number }
  simplified: boolean
  standard?: { columns: EquityStandardColumn[]; rows: EquityStandardRow[] }
}

export function getEquityChanges(year: number): Promise<EquityChangesResponse> {
  return apiClient.post('/api/report/equity-changes', { year })
}

export function getIncomeStatement(
  month: string,
  viewMode: IncomeStatementViewMode = 'summary',
  basis: IncomeStatementBasis = 'posting',
): Promise<IncomeStatementResponse> {
  return apiClient.post('/api/report/income-statement', { month, viewMode, basis })
}

export function getComparison(
  base_month: string,
  compare_mode: 'mom' | 'yoy',
): Promise<ComparisonResponse> {
  return apiClient.post('/api/report/comparison', { base_month, compare_mode })
}

export interface CfoDiagnosisMetric {
  label: string
  value: string
  trend: 'up' | 'down' | 'stable' | 'warning'
  comment: string
}

export interface CfoDiagnosisSection {
  summary: string
  highlights: string[]
}

export interface CfoActionItem {
  priority: 'P0' | 'P1' | 'P2'
  title: string
  detail: string
  impact: string
  route: string
  routeLabel: string
}

export type CfoBossTone = 'good' | 'warn' | 'danger' | 'neutral'

export interface CfoBossStatus {
  periodStatus: string
  closed: boolean
  label: string
  tone: CfoBossTone
  overdueFilingCount: number
  upcomingFilingCount: number
}

export interface CfoBossHero {
  headline: string
  summary: string
  rating: string
  ratingLabel: string
}

export interface CfoBossCard {
  key: string
  label: string
  value: number | null
  valueText: string
  sub: string
  tone: CfoBossTone
  emphasis: boolean
}

export interface CfoBossCashOverview {
  inflow: number | null
  outflow: number | null
  netProfit: number
  netMarginPct: number | null
  endingCash: number
  runwayMonths: number | null
  netCashIncrease: number
  profitCashDiff: number
  cards: CfoBossCard[]
  deltaText: string
  explanation: string
}

export interface CfoBossReceivableItem {
  name: string
  amount: number
  amountText: string
  badge: string
  tone: CfoBossTone
}

export interface CfoBossReceivables {
  total: number
  totalText: string
  overdueTotal: number
  overdueTotalText: string
  items: CfoBossReceivableItem[]
  emptyText: string
}

export interface CfoBossAdvances {
  total: number
  totalText: string
  monthCount: number
  monthAmount: number
  monthAmountText: string
  safeReimbursable: number
  safeReimbursableText: string
  constrained: boolean
  estimatedTaxSaving: number | null
  estimatedTaxSavingText: string
  taxSavingNote: string
  detailText: string
  benefitText: string
  tone: CfoBossTone
}

export interface CfoBossTaxRow {
  key: string
  applicable: boolean
  label: string
  caption: string
  value: number | null
  threshold: number | null
  usedPct: number | null
  progressPct: number | null
  valueText: string
  tone: CfoBossTone
  tip: string
}

export interface CfoBossSpendingItem {
  category: string
  amount: number
  amountText: string
  sharePct: number
  shareText: string
  barPct: number
}

export interface CfoBossTopSpending {
  items: CfoBossSpendingItem[]
  emptyText: string
}

export interface CfoBossReminder {
  priority: string
  title: string
  detail: string
  impact: string
  route: string
  routeLabel: string
}

export interface CfoBossView {
  status: CfoBossStatus
  hero: CfoBossHero
  cashOverview: CfoBossCashOverview
  watchItems: {
    receivables: CfoBossReceivables
    advances: CfoBossAdvances
  }
  taxSafety: CfoBossTaxRow[]
  topSpending: CfoBossTopSpending
  reminders: CfoBossReminder[]
}

export interface CfoDiagnosisReport {
  month: string
  healthRating: 'healthy' | 'attention' | 'warning'
  healthLabel: string
  headline: string
  executiveSummary: string
  diagnosis: string
  keyMetrics: CfoDiagnosisMetric[]
  profitAnalysis?: CfoDiagnosisSection
  cashFlowInsight?: CfoDiagnosisSection
  workingCapitalAndAdvances?: CfoDiagnosisSection
  taxAndCompliance?: CfoDiagnosisSection
  actionPlan?: CfoActionItem[]
  urgentActions: string[]
  disclaimer: string
  facts?: Record<string, any>
  dataFingerprint?: string
  generatedAt: string
  cached?: boolean
  isStale?: boolean
  source?: string
  /** 后台 AI 深度解读仍在生成，前端轻量轮询缓存接口等待升级 */
  aiPending?: boolean
  /** 老板一页纸派生视图（由后端统一从事实包生成，不落库） */
  bossView?: CfoBossView
}

export function getCachedAIDiagnosis(
  month: string,
  light = false,
): Promise<{ exists: boolean; report: CfoDiagnosisReport | null }> {
  const params: Record<string, unknown> = { month }
  if (light) {
    params.light = true
  }
  return apiClient.get('/api/report/ai-diagnosis', { params })
}

// CFO 简报 POST 快速优先：立即返回确定性事实简报并在后台升级 AI 解读，
// 只需给事实包构建留余量，不再同步等待 LLM。
const CFO_GENERATION_TIMEOUT_MS = 60_000

export function getAIDiagnosis(
  month: string,
  forceRefresh = false,
): Promise<CfoDiagnosisReport> {
  return apiClient.post(
    '/api/report/ai-diagnosis',
    { month, forceRefresh },
    { timeout: CFO_GENERATION_TIMEOUT_MS },
  )
}

export function downloadCfoReportPdf(month: string): Promise<Blob> {
  return apiClient.post('/api/report/cfo-pdf', { month }, { responseType: 'blob' })
}

export function getCashForecast(
  as_of = '',
  horizon_days = 60,
  scenario: 'neutral' | 'optimistic' | 'pessimistic' = 'neutral',
): Promise<CashForecastResponse> {
  return apiClient.post('/api/report/cash-forecast', { as_of, horizon_days, scenario })
}

export function getCashForecastConfig(): Promise<CashForecastConfig> {
  return apiClient.get('/api/report/cash-forecast-config')
}

export function updateCashForecastConfig(config: Partial<CashForecastConfig>): Promise<CashForecastConfig> {
  return apiClient.put('/api/report/cash-forecast-config', config)
}

export function getBusinessAttribution(
  base_month: string,
  compare_mode: 'mom' | 'yoy' = 'mom',
): Promise<BusinessAttributionResponse> {
  return apiClient.post('/api/report/attribution', { base_month, compare_mode })
}
