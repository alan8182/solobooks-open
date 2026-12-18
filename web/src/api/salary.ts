/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import apiClient from './client'

export interface Employee {
  id?: string
  name: string
  department: string
  base_salary: number
  social_security_base: number
  /** 独立公积金缴费基数；未填/null 表示跟随社保基数，0 表示停缴公积金 */
  housing_fund_base?: number | null
  /** 业主/投资者标记：经营所得 B 表业主工资调增的自动识别来源 */
  is_owner?: number | boolean
  /** 入职日期（YYYY-MM-DD）：工资表只从入职当月起计入该员工 */
  hire_date?: string | null
  /** 月度专项附加扣除合计（子女教育/房贷/赡养老人等），个税试算用 */
  special_additional_deduction?: number
  is_active?: number
  /** 选填 PII：仅编辑详情接口返回，列表不含 */
  id_card_no?: string | null
  bank_account_no?: string | null
  created_at?: string
  updated_at?: string
}

export interface EmployeeImportRow {
  row: number
  name: string
  department: string
  hire_date?: string | number | null
  base_salary?: number | string | null
  social_security_base?: number | string | null
  housing_fund_base?: number | string | null
  special_additional_deduction?: number | string | null
  is_owner?: boolean | string | number | null
  id_card_no?: string | null
  bank_account_no?: string | null
}

export type EmployeeImportStatus = 'new' | 'duplicate' | 'error' | 'imported'

export interface EmployeeImportPreviewRow {
  row: number
  name: string
  department: string
  status: EmployeeImportStatus
  reasons: string[]
  warnings: string[]
}

export interface EmployeeImportPreview {
  total: number
  valid_count: number
  duplicate_count: number
  error_count: number
  rows: EmployeeImportPreviewRow[]
  new_departments: string[]
  owner_count: number
  archived_matches: number
}

export interface EmployeeImportResult extends EmployeeImportPreview {
  imported: number
  created: Array<{ id: string; name: string; department: string; is_owner: boolean }>
}

export interface SalaryRecord {
  id: string
  sheet_id: string
  employee_id: string
  employee_name: string
  base_salary: number
  bonus: number
  allowance: number
  deduction: number
  personal_social_security: number
  personal_tax: number
  company_social_security: number
  personal_social_insurance?: number
  personal_housing_fund?: number
  company_social_insurance?: number
  company_housing_fund?: number
  net_salary: number
  total_cost: number
  /** 补助/扣款说明：导出工资表与工资条时作为备注列 */
  remark?: string | null
  /** 按员工分笔发薪核销的凭证 ID 与状态 */
  payment_voucher_id?: string | null
  paymentVoucherStatus?: string | null
}

export interface CarryForwardMeta {
  hasPreviousSheet: boolean
  sourceMonth: string | null
  isIdenticalToPrevious: boolean
  prevHeadcount?: number
  prevTotalGross?: string
  prevTotalNet?: string
  prevTotalCost?: string
  clearedBonusTotal?: string
  clearedDeductionTotal?: string
  headcountDiff?: number
  taxDiff?: string
  changeReasons: string[]
}

export interface MissingEmployeesSignal {
  hasOpeningPayroll: boolean
  hasStatementPayroll: boolean
  openingLabels: string[]
  statementLabels: string[]
  summary: string
}

export interface SalarySheet {
  id: string
  company_id: string
  month: string
  /** pending_review：计提凭证已提交审核中心，复核通过后才流转为 accrued */
  status: 'draft' | 'pending_review' | 'accrued' | 'paid'
  accrual_voucher_id: string | null
  ss_paid_voucher_id?: string | null
  hf_paid_voucher_id?: string | null
  tax_paid_voucher_id?: string | null
  payment_voucher_id: string | null
  accrualVoucherStatus?: string | null
  paymentVoucherStatus?: string | null
  paymentStatus?: 'posted' | 'pending_review' | 'partial' | 'unpaid'
  paidSalaryTotal?: string
  unpaidSalaryTotal?: string
  recordPaymentVouchers?: Array<{
    recordId: string
    employeeName: string
    amount: string
    voucherId: string
    status: string
  }>
  ssPaymentStatus?: 'posted' | 'pending_review' | 'unpaid' | 'not_required'
  hfPaymentStatus?: 'posted' | 'pending_review' | 'unpaid' | 'not_required'
  taxPaymentStatus?: 'posted' | 'pending_review' | 'unpaid' | 'not_required'
  socialSecurityDue?: string
  housingFundDue?: string
  taxDue?: string
  /** 个人/单位公积金部分（从合并列里拆出来，用于展示「社保 X + 公积金 Y」） */
  personal_housing_fund_total?: number
  company_housing_fund_total?: number
  carryForward?: CarryForwardMeta | null
  missingEmployeesSignal?: MissingEmployeesSignal | null
  /** 草稿相对花名册的结构性陈旧（姓名/基本工资/增删行），用于提示「按花名册刷新」 */
  rosterSync?: { stale: boolean; count: number } | null
  records: SalaryRecord[]
}

export interface RosterSyncFieldChange {
  key: 'employee_name' | 'base_salary' | 'personal_social_security' | 'company_social_security' | string
  label: string
  from: string
  to: string
}

export interface RosterSyncChange {
  employeeId: string
  employeeName: string
  fields: RosterSyncFieldChange[]
}

export interface RosterSyncAddition {
  employeeId: string
  employeeName: string
}

export interface RosterSyncRemoval {
  employeeId: string
  employeeName: string
  reason: string
}

export interface RosterSyncPreview {
  canSync: boolean
  status: string
  reason?: string
  changes: RosterSyncChange[]
  additions: RosterSyncAddition[]
  removals: RosterSyncRemoval[]
  total: number
}

export interface EmployeeSheetSyncResult {
  success: boolean
  /** removed=已从本月草稿移除；not_draft=本月已计提未改动；read_only=早于启用月未改动；其余无需联动 */
  sheetSync?: 'removed' | 'not_draft' | 'read_only' | 'no_sheet' | 'not_in_sheet' | 'no_month'
}

export interface PayrollLiabilitySuggestion {
  sheetId: string
  month: string
  kind: 'social_security' | 'housing_fund' | 'tax'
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

export interface SalaryPaymentSuggestion {
  sheetId: string
  recordId?: string | null
  employeeId?: string | null
  employeeName?: string | null
  scope?: 'sheet' | 'employee'
  month: string
  netSalary: string
  payDate: string
  confidence: 'high' | 'medium'
  reason: string
  statement: {
    id: string
    date: string
    description: string
    amount: string
  }
  statements?: Array<{
    id: string
    date: string
    description: string
    amount: string
  }>
  statementIds?: string[]
}

export interface SalaryPaymentApplyResult extends SalarySheet {
  statementId: string
  statementIds?: string[]
  paymentVoucherIds?: string[]
  linked: boolean
  linkError?: string
}

export interface SalarySupplementResult {
  accrualVoucherId?: string | null
  paymentVoucherId: string
  statementId: string
  amount: string
  occurDate: string
  linked: boolean
}

export interface RdSalaryAllocation {
  id?: string
  month?: string
  employeeId: string
  projectId: string
  allocationRate: number
  allocationBasis: string
}

export function getEmployees(): Promise<Employee[]> {
  return apiClient.get<Employee[]>('/api/salary/employees')
}

/** 编辑弹窗专用详情：含完整身份证号/银行卡号（仅记账角色可调） */
export function getEmployee(id: string): Promise<Employee> {
  return apiClient.get<Employee>(`/api/salary/employees/${id}`)
}

export function parseEmployeeImport(rows: EmployeeImportRow[]): Promise<EmployeeImportPreview> {
  return apiClient.post<EmployeeImportPreview>('/api/salary/employees/import/parse', { rows })
}

export function importEmployees(rows: EmployeeImportRow[]): Promise<EmployeeImportResult> {
  return apiClient.post<EmployeeImportResult>('/api/salary/employees/import', { rows })
}

export function addEmployee(
  data: Employee,
  opts?: { month?: string; recalculate?: boolean },
): Promise<Employee> {
  const params = opts?.recalculate && opts?.month
    ? { month: opts.month, recalculate: true }
    : undefined
  return apiClient.post<Employee>('/api/salary/employees', data, { params })
}

export function updateEmployee(
  id: string,
  data: Partial<Employee>,
  opts?: { month?: string; recalculate?: boolean },
): Promise<Employee> {
  const params = opts?.recalculate && opts?.month
    ? { month: opts.month, recalculate: true }
    : undefined
  return apiClient.put<Employee>(`/api/salary/employees/${id}`, data, { params })
}

export function deleteEmployee(id: string, opts?: { month?: string }): Promise<EmployeeSheetSyncResult> {
  const params = opts?.month ? { month: opts.month } : undefined
  return apiClient.delete<EmployeeSheetSyncResult>(`/api/salary/employees/${id}`, { params })
}

export function getSalarySheet(month: string): Promise<SalarySheet> {
  return apiClient.get<SalarySheet>(`/api/salary/sheets/${month}`)
}

export function syncSalarySheetFromPrevious(month: string): Promise<SalarySheet> {
  return apiClient.post<SalarySheet>(`/api/salary/sheets/${month}/sync-previous`)
}

/** 只读预览：草稿工资表按最新花名册刷新会改动哪些人。 */
export function previewSalaryRosterSync(month: string): Promise<RosterSyncPreview> {
  return apiClient.get<RosterSyncPreview>(`/api/salary/sheets/${month}/roster-diff`)
}

/** 按最新花名册刷新草稿工资表（只动草稿；已计提/已发放月份不受影响）。 */
export function syncSalarySheetRoster(month: string): Promise<SalarySheet> {
  return apiClient.post<SalarySheet>(`/api/salary/sheets/${month}/sync-roster`)
}

export function updateSalaryRecords(month: string, records: Partial<SalaryRecord>[]): Promise<SalarySheet> {
  return apiClient.put<SalarySheet>(`/api/salary/sheets/${month}/records`, { records })
}

export function accrueSalarySheet(month: string): Promise<SalarySheet> {
  return apiClient.post<SalarySheet>(`/api/salary/sheets/${month}/accrue`)
}

export interface UnaccrueSalarySheetResult extends SalarySheet {
  reversalVoucherId?: string | null
  reversedVoucherIds?: string[]
  unmatchedStatementCount?: number
  alreadyDraft?: boolean
}

export function unaccrueSalarySheet(
  month: string,
  reason: string,
  includePayments = false,
): Promise<UnaccrueSalarySheetResult> {
  return apiClient.post<UnaccrueSalarySheetResult>(`/api/salary/sheets/${month}/unaccrue`, {
    reason,
    includePayments,
  })
}

export function getSalaryPaymentSuggestions(): Promise<{ total: number; suggestions: SalaryPaymentSuggestion[] }> {
  return apiClient.get<{ total: number; suggestions: SalaryPaymentSuggestion[] }>('/api/salary/payments/suggestions')
}

export function applySalaryPayment(
  month: string,
  statementId: string,
  recordId?: string | null,
  statementIds?: string[] | null,
): Promise<SalaryPaymentApplyResult> {
  return apiClient.post<SalaryPaymentApplyResult>('/api/salary/payments/apply', {
    month,
    statementId,
    ...(recordId ? { recordId } : {}),
    ...(statementIds && statementIds.length > 1 ? { statementIds } : {}),
  })
}

export function supplementSalaryFromStatement(payload: {
  statementId: string
  employeeName?: string | null
  reason?: string | null
  allowBackfill?: boolean
}): Promise<SalarySupplementResult> {
  return apiClient.post<SalarySupplementResult>('/api/salary/payments/supplement', payload)
}

export function paySalarySheet(month: string, payDate?: string): Promise<SalarySheet> {
  // payDate：实际发薪日（YYYY-MM-DD）。真实发薪多在工资所属期次月，
  // 缺省由后端取操作当天；传入后作为发放凭证的发生日期。
  return apiClient.post<SalarySheet>(`/api/salary/sheets/${month}/pay`, { payDate: payDate || null })
}

export function paySalarySocial(month: string, payDate?: string): Promise<SalarySheet> {
  return apiClient.post<SalarySheet>(`/api/salary/sheets/${month}/pay-social`, { payDate: payDate || null })
}

export function paySalaryHousingFund(month: string, payDate?: string): Promise<SalarySheet> {
  return apiClient.post<SalarySheet>(`/api/salary/sheets/${month}/pay-housing-fund`, { payDate: payDate || null })
}

export function paySalaryTax(month: string, payDate?: string): Promise<SalarySheet> {
  return apiClient.post<SalarySheet>(`/api/salary/sheets/${month}/pay-tax`, { payDate: payDate || null })
}

export function getPayrollLiabilitySuggestions(): Promise<{ total: number; suggestions: PayrollLiabilitySuggestion[] }> {
  return apiClient.get<{ total: number; suggestions: PayrollLiabilitySuggestion[] }>('/api/salary/liabilities/suggestions')
}

export function applyPayrollLiability(month: string, kind: string, statementId: string): Promise<SalaryPaymentApplyResult> {
  return apiClient.post('/api/salary/liabilities/apply', { month, kind, statementId })
}

export function getRdSalaryAllocations(month: string): Promise<{ allocations: RdSalaryAllocation[] }> {
  return apiClient.get(`/api/salary/sheets/${month}/rd-allocations`)
}

export function updateRdSalaryAllocations(month: string, allocations: RdSalaryAllocation[]): Promise<{ allocations: RdSalaryAllocation[] }> {
  return apiClient.put(`/api/salary/sheets/${month}/rd-allocations`, { allocations })
}

/** 账套级社保公积金比例（0~1 的小数）。 */
export interface PayrollRates {
  rates: Record<'socialPersonal' | 'socialCompany' | 'housingPersonal' | 'housingCompany', string>
  defaults: Record<'socialPersonal' | 'socialCompany' | 'housingPersonal' | 'housingCompany', string>
  isCustomized: boolean
  region?: string
  regionDesc?: string
}

export function getPayrollRates(): Promise<PayrollRates> {
  return apiClient.get<PayrollRates>('/api/salary/rates')
}

export function updatePayrollRates(
  rates: Partial<Record<keyof PayrollRates['rates'], number>>,
  options?: { month?: string; recalculate?: boolean },
): Promise<PayrollRates> {
  const params = new URLSearchParams()
  if (options?.month) params.set('month', options.month)
  if (options?.recalculate) params.set('recalculate', 'true')
  const query = params.toString()
  return apiClient.put<PayrollRates>(`/api/salary/rates${query ? `?${query}` : ''}`, rates)
}

export interface ParsedTaxRatesItem {
  name: string
  payer: 'company' | 'personal'
  rate: number
  ratePercent?: string
}

export interface ParsedTaxRatesResult {
  success: boolean
  province: string
  socialCompany: number
  socialPersonal: number
  housingCompany: number
  housingPersonal: number
  summary: string
  items: ParsedTaxRatesItem[]
}

export function parsePayrollRatesScreenshot(file: File | Blob): Promise<ParsedTaxRatesResult> {
  const formData = new FormData()
  formData.append('file', file, (file as File).name || 'screenshot.png')
  return apiClient.post<ParsedTaxRatesResult>('/api/salary/rates/parse-screenshot', formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
  })
}

/** 个税累计预扣试算结果（金额均为两位小数字符串）。 */
export interface TaxPreview {
  employeeId: string
  employeeName: string
  month: string
  months: number
  startMonth: string
  /** 员工没填入职日期时为 true：累计起算月靠工资数据兜底，口径可能偏低 */
  hireDateMissing: boolean
  currentGross: string
  currentWithheld: string
  priorGross: string
  priorWithheld: string
  priorTax: string
  cumulativeIncome: string
  cumulativeBasicDeduction: string
  cumulativeSpecialDeduction: string
  cumulativeAdditionalDeduction: string
  cumulativeOtherDeduction: string
  taxableIncome: string
  taxRate: string
  quickDeduction: string
  cumulativeTax: string
  prepaidTax: string
  taxDue: string
  monthlySpecialAdditional: string
  ownerIitExempt?: boolean
  ownerIitNotice?: string
}

export function previewSalaryTax(payload: {
  month: string
  employeeId: string
  gross: number
  withheld: number
  specialAdditional?: number | null
  otherDeduction?: number
}): Promise<TaxPreview> {
  return apiClient.post<TaxPreview>('/api/salary/tax/preview', payload)
}

export interface TaxPreviewBatchResult {
  items: TaxPreview[]
  totalTaxDue: string
}

export function previewSalaryTaxBatch(payload: {
  month: string
  items: Array<{
    employeeId: string
    gross: number
    withheld: number
    specialAdditional?: number | null
    otherDeduction?: number
  }>
}): Promise<TaxPreviewBatchResult> {
  return apiClient.post<TaxPreviewBatchResult>('/api/salary/tax/preview-batch', payload)
}

/** 账套部门字典项：isRd 决定该部门工资走研发支出还是管理费用。 */
export interface DepartmentItem {
  name: string
  isRd: boolean
  /** 名册里在用但没登记的历史部门，后端会自动并入选项 */
  implicit?: boolean
  headcount?: number
}

export interface DepartmentsPayload {
  departments: DepartmentItem[]
  unregistered: Array<{ name: string; headcount: number }>
  customized: boolean
}

export function getDepartments(): Promise<DepartmentsPayload> {
  return apiClient.get<DepartmentsPayload>('/api/salary/departments')
}

export function updateDepartments(departments: Array<{ name: string; isRd: boolean }>): Promise<DepartmentsPayload> {
  return apiClient.put<DepartmentsPayload>('/api/salary/departments', { departments })
}

export function exportSalarySheet(month: string): Promise<Blob> {
  return apiClient.get(`/api/salary/sheets/${month}/export`, { responseType: 'blob' })
}

export function exportSalaryPayslip(month: string, recordId: string): Promise<Blob> {
  return apiClient.get(`/api/salary/sheets/${month}/payslip/${recordId}`, { responseType: 'blob' })
}
