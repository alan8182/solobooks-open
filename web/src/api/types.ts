/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

// API transport uses fixed-point strings. The response interceptor converts
// them to numbers for display-only view models; authoritative calculations
// remain on the server.
import type { VoucherLinesLike } from '@/utils/fundsChannel'
import type { CompanyRole, PostingPolicy } from '@/utils/permissions'

export type Money = number
export type MoneyInput = string | number

// ===== Auth Types =====
export interface WechatLoginRequest {
  code: string
  privacy_accepted_at: string
  tos_version?: string
  privacy_version?: string
  invite_token?: string
  utm_source?: string
  utm_medium?: string
  utm_campaign?: string
}

export interface AuthResponse {
  access_token: string
  token_type: string
  user_id: string
  company_id: string
  /** 后端历史上以字符串返回（JWT 过期秒数），这里保持宽松，不做数值运算 */
  expires_in: string | number
  has_password?: boolean
}

// ===== 微信开放平台网站应用扫码登录 =====
// 与小程序 `wechat_bound` / `openid` 完全分离：网站应用只走 wechat_web_* 字段。

/** GET /api/auth/wechat/web/config */
export interface WechatWebConfigResponse {
  enabled: boolean
}

/** GET /api/auth/wechat/web/authorize-url */
export interface WechatWebAuthorizeUrlParams {
  redirect?: string
  privacy_accepted_at?: string
  tos_version?: string
  privacy_version?: string
}

export interface WechatWebAuthorizeUrlResponse {
  /** 归一化后的扫码地址（后端字段名为 authorize_url，API 层统一成 url） */
  url: string
}

/**
 * POST /api/auth/wechat/web/exchange 的结果：
 * - 已有可用登录态 → AuthResponse
 * - 首次登录 / 微信账号还没有手机号 → `{ phoneRequired: true }`（此时没有 JWT）
 *
 * 后端实际返回 snake_case 的 `phone_required`，由 `api/auth.ts` 归一化，
 * 页面只面对这一个契约。
 */
export type WechatWebExchangeResult = AuthResponse | { phoneRequired: true }

/** POST /api/auth/wechat/web/bind-phone */
export interface WechatWebBindPhoneRequest {
  phone: string
  code: string
  biz_id?: string
  invite_token?: string
  utm_source?: string
  utm_medium?: string
  utm_campaign?: string
}

export interface PhoneSendCodeRequest {
  phone: string
}

export interface PhoneSendCodeResponse {
  biz_id?: string
  request_id?: string
}

export interface PhoneLoginRequest {
  phone: string
  code: string
  biz_id?: string
  invite_token?: string
  utm_source?: string
  utm_medium?: string
  utm_campaign?: string
}

export interface PasswordLoginRequest {
  phone: string
  password: string
  invite_token?: string
}

export interface SetPasswordRequest {
  old_password?: string
  new_password: string
}

export interface ResetPasswordRequest {
  phone: string
  code: string
  biz_id?: string
  new_password: string
}

export interface UserProfile {
  user_id: string
  nickname: string
  avatar: string
  phone: string
  phone_bound: boolean
  /** 小程序 openid 绑定状态（语义不变，不要与网站应用混用） */
  wechat_bound: boolean
  /** 微信开放平台网站应用（PC 扫码登录）绑定状态；旧后端可能不返回 */
  wechat_web_bound?: boolean
  has_password?: boolean
  companies: CompanyInfo[]
  current_company_id: string
  current_role?: CompanyRole | null
  current_posting_policy?: PostingPolicy
  refreshed_access_token?: string | null
  /** 从其他代账转入且尚未完成期初建账时为 true，后端据此拦截业务数据导入与记账 */
  opening_balance_required?: boolean
  opening_balance_reason?: string | null
  utm_source?: string
  acquisition_source?: string
  server_time: string
}

export interface CompanyInfo {
  company_id: string
  name: string
  role?: CompanyRole
  is_owner?: boolean
  postingPolicy?: PostingPolicy
  posting_policy?: PostingPolicy
  onboardingType?: 'new' | 'migration'
  type?: string
  taxpayerType?: string
  industry?: string
  industryCode?: string
  industryTemplateVersion?: number
  industryTemplateAppliedAt?: string
  startDate?: string
  /** 营业执照成立日期；成立早于账套启用时用于期初损益累计起点 */
  incorporationDate?: string
  taxId?: string
  /** 注册地省份（如「浙江省」）；用于跳转本省电子税务局、社保费率匹配 */
  province?: string
  /** 注册地计划单列市（如「宁波市」）；省本级为空 */
  city?: string
  restrictedIndustry?: boolean
  /** 增值税申报周期（小规模可按税局核定选月报/季报） */
  vatFilingCycle?: string
  /** 经营所得 A 表预缴周期（个体户/个独按税局核定） */
  businessIncomeIitFilingCycle?: string
  /** 征收方式（个体户/个独建账前置确认：audit = 查账征收） */
  taxCollectionMethod?: string
  /** 演示账套标记：由 onboarding 生成，可一键删除，永不与真实账套混用 */
  isDemo?: boolean
  created_at: string
}

export interface UpdateProfileRequest {
  nickname?: string
  avatar?: string
  acquisition_source?: string
}

export interface CreateCompanyRequest {
  name: string
  onboardingType?: 'new' | 'migration'
  type?: string
  taxpayerType?: string
  industry?: string
  industryCode?: string
  startDate?: string
  incorporationDate?: string
  taxId?: string
  province?: string
  city?: string
  restrictedIndustry?: boolean
  vatFilingCycle?: string
  businessIncomeIitFilingCycle?: string
  taxCollectionMethod?: string
}

export interface SwitchCompanyRequest {
  company_id?: string
}

/** 营业执照识别结果：只做新建主体表单的预填，落库仍要用户核对后提交。 */
export interface LicenseOcrResult {
  /** 执照上的公司名称原文 */
  name: string
  /** 统一社会信用代码（已去空格、转大写） */
  taxId: string
  /** 校验位是否通过；不通过只提示，不丢税号 */
  taxIdValid: boolean
  /** 执照「类型」原文，如「有限责任公司(自然人独资)」 */
  entityType: string
  /** YYYY-MM-DD */
  incorporationDate: string
  address: string
  businessScope: string
  legalRepresentative: string
  /** 0~1 */
  confidence: number
  /** 后端给出的核对提示（未识别到某字段、校验位不通过等） */
  warnings: string[]
}

// ===== Record Types =====
export interface RecordTextRequest {
  text: string
  mode?: 'voice' | 'text'
  client_time?: string
  source?: string
}

export interface RecordTextResponse {
  id: string
  direction: 'income' | 'expense' | 'owner_transfer'
  amount: Money
  title: string
  category: string
  confidence: number
  explanation: string
  accountCode?: string
  accountName?: string
  vatRate?: number
  vatAmount?: Money
  taxDeductible?: boolean
  riskTags?: string[]
  voucherHint?: Record<string, unknown>
  askFollowUp?: boolean
  followUpOptions?: string[]
  payer?: 'company_account' | 'boss_personal'
}

export interface RecordReceiptResponse {
  id: string
  merchant: string
  amount: Money
  date?: string
  direction?: string
  suggestedCategory: string
  confidence: number
  explanation: string
  rawText?: string
  invoiceType?: string
  invoiceNumber?: string
  billingStatus?: string
  accountCode?: string
  accountName?: string
  vatRate?: number
  vatAmount?: Money
  taxDeductible?: boolean
  riskTags?: string[]
  askFollowUp?: boolean
  followUpOptions?: string[]
  payer?: string
  buyerName?: string
  buyerTaxId?: string
  sellerName?: string
  sellerTaxId?: string
}

export interface BatchEntry {
  direction: string
  amount: Money
  title: string
  category: string
  accountCode?: string
  accountName?: string
  vatRate?: number
  vatAmount?: Money
  taxDeductible?: boolean
  riskTags?: string[]
  payer?: string
}

export interface RecordBatchResponse {
  entries: BatchEntry[]
}

export interface ConfirmRequest {
  id?: string
  direction: string
  amount: MoneyInput
  title: string
  category: string
  accountCode?: string
  accountName?: string
  billingStatus?: string
  invoiceType?: string
  invoiceNumber?: string
  buyerTaxId?: string
  sellerTaxId?: string
  merchant?: string
  occurDate?: string
  /** 跨期补记：业务日期所属期间已关账、用户确认补记到后续期间时为 true */
  allowBackfill?: boolean
  /** 补记原因（写进台账，结账检查与备查簿要用） */
  backfillReason?: string
  paymentDate?: string
  sourceType?: string
  dedupFingerprint?: string
  payer?: string
  partner_id?: string | null
  department_id?: string | null
  project_id?: string | null
  employee_id?: string | null
  rdProjectId?: string
  rdExpenseType?: RdExpenseType
  rdOriginalAmount?: MoneyInput
  rdAllocationMethod?: 'direct' | 'timesheet' | 'usage' | 'area' | 'quantity' | 'other'
  rdAllocationBasis?: string
  rdNotes?: string
  /** 委托研发境内/境外拆分（申报口径）；仅 rdExpenseType=outsourced 时有意义 */
  rdIsOverseas?: boolean
}

export type RdExpenseType = 'personnel' | 'direct_input' | 'depreciation_amortization' | 'design' | 'testing' | 'outsourced' | 'other'

export interface RdProject {
  id: string
  code: string
  name: string
  manager?: string
  startDate: string
  endDate?: string
  capitalizationStartDate?: string | null
  status: 'draft' | 'active' | 'completed' | 'archived'
  initiationDocumentStatus: 'missing' | 'partial' | 'complete'
  notes?: string
  createdAt: string
  updatedAt: string
}

export interface RdExpenseTypeOption {
  value: RdExpenseType
  label: string
  accountCode: string
}

export interface ConfirmResponse {
  id: string
  voucherStatus: string
  voucherRef?: string
  duplicateRisk?: Record<string, unknown>
  entry: Record<string, unknown>
}

export interface Entry {
  id: string
  user_id: string
  company_id: string
  direction: string
  amount: Money
  title: string
  category: string
  accountCode?: string
  accountName?: string
  billingStatus?: string
  /** 开票/单据结论（与银行对账 billingStatus=reconciled 解耦） */
  invoiceTrackingStatus?: string
  invoiceType?: string
  invoiceNumber?: string
  merchant?: string
  occurDate?: string
  paymentDate?: string
  payer?: string
  vatRate?: number
  vatAmount?: Money
  taxDeductible?: boolean
  mixedUsePersonalBusiness?: boolean
  riskTags?: string[]
  sourceType?: string
  voucherStatus?: string
  voucherRef?: string
  voucherLines?: VoucherLinesLike | null
  /** 分录已被会计人工调整（服务端 metadata 透出），改分类前需确认覆盖 */
  voucherManuallyAdjusted?: boolean
  voucherAdjustment?: {
    adjustedAt?: string
    adjustedBy?: string
    reason?: string
    previousLines?: { lineNo?: number; direction?: string; accountCode?: string; accountName?: string; amount?: string }[]
  }
  /** 凭证类型：closing = 期末损益结转（系统自动生成）；opening = 期初；reversal = 红字冲销 */
  entryType?: string
  /** 转销合并的原分录 id 列表（微信收付款多笔合并一凭证时由服务端透出） */
  originalEntryIds?: string[]
  /** 关联的银行流水 id（对账确认后由服务端透出） */
  linkedStatementId?: string
  /** 期末损益结转凭证标记：结账自动生成，反结账时自动红冲 */
  isClosingTransfer?: boolean
  /** 记账期间（YYYY-MM）。补记时可能与该凭证的业务日期所属月不同；法定报表按此口径 */
  period?: string
  /** 跨期补记：业务日期所属期间已关账，凭证改记到后续未关账期间 */
  isBackfill?: boolean
  backfillFromPeriod?: string
  backfillReason?: string
  /** 凭证署名（真实操作留痕）：制单人/审核人/记账人的显示名，空串表示未发生（如未复核） */
  createdByName?: string
  reviewedByName?: string
  postedByName?: string
  created_at?: string
  updated_at?: string
  remark?: string
  businessContext?: string
  business_context?: string
}

export interface EntryUpdateRequest {
  title?: string
  amount?: MoneyInput
  direction?: string
  category?: string
  billingStatus?: string
  invoiceTrackingStatus?: string
  paymentStatus?: 'paid' | 'unpaid' | null
  accountCode?: string
  accountName?: string
  payer?: string
  offsetAccountCode?: string
  offsetPartnerId?: string | null
  invoiceType?: string
  invoiceNumber?: string
  buyerTaxId?: string
  sellerTaxId?: string
  merchant?: string
  occurDate?: string
  paymentDate?: string | null
  taxDeductible?: boolean
  mixedUsePersonalBusiness?: boolean
  riskTags?: string[]
  remark?: string
  businessContext?: string
  rdProjectId?: string
  rdExpenseType?: RdExpenseType
  rdOriginalAmount?: MoneyInput
  rdAllocationMethod?: 'direct' | 'timesheet' | 'usage' | 'area' | 'quantity' | 'other'
  rdAllocationBasis?: string
  rdNotes?: string
  rdIsOverseas?: boolean
  /** 分录已被人工调整过时，改方向/分类/付款方式/金额会重算分录；确认覆盖后置 true */
  confirmRegenerateVoucher?: boolean
  /** 已过账凭证一键改付款去向时，由后端自动红冲原凭证并按新去向重记过账 */
  autoReverseRepost?: boolean
  /** 原期间已关账时，用户确认按未来适用法补记到下一个开放期间 */
  allowBackfill?: boolean
  /** 跨期补记原因（allowBackfill 为 true 时必填） */
  backfillReason?: string
}

export interface VoucherPreviewRequest {
  payer?: string
  paymentStatus?: 'paid' | 'unpaid'
  category?: string
  accountCode?: string
  accountName?: string
  offsetAccountCode?: string
  offsetPartnerId?: string | null
  /** 研发归集明细：分类为「研发支出-费用化支出」时必须一并传入，预览才不会被后端拒绝。 */
  rdProjectId?: string
  rdExpenseType?: RdExpenseType
  rdOriginalAmount?: MoneyInput
  rdAllocationMethod?: 'direct' | 'timesheet' | 'usage' | 'area' | 'quantity' | 'other'
  rdAllocationBasis?: string
  rdIsOverseas?: boolean
}

export interface VoucherPreviewLine {
  accountCode: string
  accountName: string
  amount: string
  /** 垫付类科目挂的往来单位（老板/具名员工），其他科目不返回 */
  partnerName?: string
}

export interface VoucherPreview {
  entryId: string
  status: string
  direction: string
  category: string
  payer: string
  paymentStatus: string
  amount: string
  /** rule=分类有明确科目映射；fallback=落到兜底科目 */
  source: 'rule' | 'fallback'
  /** 已过账凭证：确认入账会用红冲 + 重记，而不是原地改写 */
  willReverse: boolean
  warnings: { code: string; message: string }[]
  debit: VoucherPreviewLine[]
  credit: VoucherPreviewLine[]
}

// ===== Todo Types =====
export interface TodoItem {
  id: string
  key: string
  type: string
  /** 事项分类：filing/match/receipt/reimburse/billing/risk/other，后端派生；旧后端缺省时前端按 ruleId 兜底 */
  category?: string
  title: string
  description?: string
  desc?: string
  priority: 'high' | 'medium' | 'low'
  entryId?: string
  amount?: number
  done: boolean
  dismissed: boolean
  meta?: any
}

export interface TodoStateUpdate {
  done?: boolean
  dismissed?: boolean
}

// ===== Report Types =====
export interface MonthlyReportRequest {
  month: string
}

export interface MonthlyReportResponse {
  summary?: string
  monthIncome: Money
  monthExpense: Money
  netProfit: Money
  categoryBreakdown: Record<string, Money>
  taxSummary?: Record<string, unknown>
  availableCash?: Money
  pendingReceivables?: Money
  pendingPayables?: Money
  period?: string
  periodType?: 'month' | 'quarter' | 'year'
}

export interface ReportDiagnosisResponse {
  summary: string
}

export interface DimensionDetail {
  code: string
  name: string
  score: number
  weight: number
  rawScore?: number
  status: 'pass' | 'warning' | 'danger'
  highlight: string
  tips?: string
}

export interface HealthPenaltyItem {
  id: string
  dimensionCode: string
  title: string
  description: string
  deduction: number
  severity: 'high' | 'medium' | 'low'
  targetRoute?: string
  actionLabel?: string
  code?: string
  source?: 'monthly' | 'balance'
  amount?: string | null
  estimatedExposure?: string | null
  legalBasis?: string | null
  bossTitle?: string | null
  bossDescription?: string | null
  accountingTitle?: string | null
  accountingDescription?: string | null
  targetRouteAccounting?: string | null
}

export interface HealthPerspectiveView {
  ruleId?: string | null
  riskLevel?: string | null
  creditLevel?: string | null
  details: string
  checkChain?: string | null
}

export interface HealthPassedCheckItem {
  code: string
  name: string
  dimension: string
  observed: string
  source?: 'monthly' | 'balance'
}

export interface HealthBalanceScanSummary {
  scannedAccounts: number
  triggeredCount: number
  passedCount: number
}

export interface KeyMetricItem {
  label: string
  value: string
  status: 'pass' | 'warning' | 'danger'
}

export interface HealthScoreResponse {
  month?: string
  totalScore: number
  level: string
  levelCode?: 'excellent' | 'good' | 'fair' | 'poor'
  levelLabel?: string
  summary?: string
  dimensions: Record<string, number>
  dimensionDetails?: DimensionDetail[]
  penalties?: HealthPenaltyItem[]
  suggestions: string[]
  keyMetrics?: KeyMetricItem[]
  taxRiskScore?: number
  taxRiskLevel?: string
  riskItems?: string[]
  aiDiagnosis?: {
    overview?: string
    actionPriorities?: string[]
  }
  taxBureauView?: HealthPerspectiveView | null
  bankFunderView?: HealthPerspectiveView | null
  passedChecks?: HealthPassedCheckItem[]
  balanceScanSummary?: HealthBalanceScanSummary | null
  engineVersion?: string | null
}

export interface VatAssistResponse {
  period: string
  periodType: 'month' | 'quarter'
  periodStart: string
  periodEnd: string
  taxpayerType: string
  policyVersion: string
  threshold: Money
  isBelowThreshold: boolean
  exemptionApplied: boolean
  goodsLaborSales: Money
  serviceSales: Money
  taxableBase: Money
  vatBeforeRelief: Money
  vatReduction: Money
  vatExemption: Money
  items: VatAssistItem[]
  totalVatPayable: Money
  totalSales: Money
  cityMaintenanceTax: Money
  educationSurcharge: Money
  localEducationSurcharge: Money
  surchargeTotal: Money
  filingFields: VatFilingField[]
  warnings: string[]
  blockingIssues: string[]
  readyToFile: boolean
  sourceEntryCount: number
}

export interface VatAssistItem {
  entryId: string
  occurDate: string
  title: string
  salesCategory: 'goods_labor' | 'services'
  invoiceType: string
  invoiceNumber: string
  salesAmount: Money
}

export interface VatFilingField {
  code: string
  section: string
  label: string
  amount: Money
  editable: boolean
}

export interface CitAssistResponse {
  period: string
  periodStart: string
  periodEnd: string
  cumulativeRevenue: Money
  cumulativeOperatingCost: Money
  cumulativeProfit: Money
  actualProfit: Money
  standardTax: Money
  taxReduction: Money
  estimatedTax: Money
  smallMicroEligibility: 'eligible' | 'ineligible' | 'undetermined'
  employeeAverage: Money | null
  assetAverage: Money | null
  filingFields: CitFilingField[]
  blockingIssues: string[]
  warnings: string[]
  readyToFile: boolean
  policyVersion: string
  assetTotalStart: Money
  assetTotalEnd: Money
  operatingCostConfirmed: boolean
  totalProfitConfirmed: boolean
  assetLoss: boolean | null
  companyTaxProfileComplete: boolean
  beginnerReady: boolean
}

export interface CitFilingField {
  line: string
  label: string
  amount: Money
  editable: boolean
  source: string
}

export interface ArchiveEvidenceSlot {
  key: string
  label: string
  required: boolean
  status: 'satisfied' | 'missing' | 'recommended'
  satisfiedBy?: string | null
  hint?: string | null
  uploadKind: 'invoice_xml' | 'bank_receipt' | 'voucher_attachment'
  suggestedDocType?: string | null
}

export interface ArchivePeriodDocument {
  key: string
  label: string
  status: 'archived' | 'missing'
  count: number
  files: Array<{ id: string; fileName: string }>
}

export interface ArchiveChecklistResponse {
  month: string
  items: ArchiveItem[]
  compliantCount: number
  missingCount: number
  questionableCount?: number
  totalCount: number
  compliantAmount?: Money
  missingAmount?: Money
  questionableAmount?: Money
  totalAmount?: Money
  missingXmlCount?: number
  missingBankReceiptCount?: number
  parkedInvoiceCount?: number
  parkedBankReceiptCount?: number
  periodDocuments?: ArchivePeriodDocument[]
  policyMeta?: {
    smallExpenseThreshold?: Money
    policyBasis?: string[]
  } | null
}

export interface ArchiveItem {
  id?: string
  voucherNo?: string
  date: string
  summary: string
  amount: Money
  direction?: string
  category?: string
  docType: string
  invoiceNumber?: string
  invoiceType?: string
  compliance: string
  complianceStatus?: 'compliant' | 'missing' | 'questionable' | string
  riskTag?: string
  attachmentCount?: number
  missingReason?: string
  note?: string
  scenarioCode?: string
  scenarioLabel?: string
  policyBasis?: string
  hasOriginalXml?: boolean
  hasBankReceipt?: boolean
  attachedDocTypes?: string[]
  evidenceSlots?: ArchiveEvidenceSlot[]
}

// ===== Balance Sheet Types =====
export interface BalanceSheetItem {
  accountCode: string
  accountName: string
  currentAmount: Money
  previousAmount?: Money
}

/** 会计视图（准则格式）单行：kind 区分节标题/小计/总计行 */
export type StandardRowKind = 'item' | 'section' | 'subtotal' | 'total'

export interface StandardStatementRow {
  rowNo: number
  name: string
  openingAmount: Money
  currentAmount: Money
  level?: number
  kind?: StandardRowKind
  accountCode?: string | null
}

/** 会小企01表格式：左资产、右负债和所有者权益；balanced=false 表示账套存在未结账月份 */
export interface BalanceSheetStandard {
  assets: StandardStatementRow[]
  rights: StandardStatementRow[]
  balanced: boolean
  /** 年初列是否有可靠来源：年中建账又没导入年初快照时为 false，年初列全 0 */
  openingKnown?: boolean
}

export interface BalanceSheetResponse {
  month: string
  periodType?: 'month' | 'quarter'
  period?: string
  assets: BalanceSheetItem[]
  liabilities: BalanceSheetItem[]
  equity: BalanceSheetItem[]
  totalAssets: Money
  totalLiabilities: Money
  totalEquity: Money
  isBalanced: boolean
  standard?: BalanceSheetStandard
}

// ===== Cash Flow Types =====
export interface CashFlowItem {
  category: string
  description: string
  inflow: Money
  outflow: Money
  netAmount: Money
}

export interface CashFlowResponse {
  month: string
  periodType?: 'month' | 'quarter'
  period?: string
  operating: CashFlowItem[]
  investing: CashFlowItem[]
  financing: CashFlowItem[]
  operatingNet: Money
  investingNet: Money
  financingNet: Money
  netIncrease: Money
  openingCash: Money
  endingCash: Money
  balanceSheetCash: Money
  classificationDifference: Money
  cashRollForwardDifference: Money
  balanceSheetCashDifference: Money
  classificationBalanced: boolean
  cashRollForwardBalanced: boolean
  balanceSheetCashBalanced: boolean
}

// ===== Income Statement Types =====
export type IncomeStatementViewMode = 'summary' | 'quarterly'

export interface IncomeStatementColumn {
  key: string
  label: string
}

export interface IncomeStatementRow {
  key: string
  label: string
  level: number
  values: Record<string, Money>
  isSubtotal: boolean
}

export interface IncomeStatementVatSummary {
  /** 不含税收入（凭证行 5001/5051 净额） */
  netSales: Money
  /** 已计提增值税（凭证行 2221026 净额） */
  vatAccrued: Money
  /** 系统测算的待纳税调增合计（补票后可转回） */
  pendingCitAdjustment: Money
  /** 待纳税调增事项笔数 */
  pendingCitItems: number
}

export type IncomeStatementBasis = 'posting' | 'business'

export interface IncomeStatementBackfillImpact {
  count: number
  amount: Money
  periods: Array<{ originalPeriod: string; count: number; amount: Money }>
}

export interface BossIncomeBreakdownItem {
  key: string
  name: string
  currentAmount: Money
  prevAmount: Money
  changePercent: number | null
  ytdAmount: Money
  sharePercent: number
  values: Record<string, Money>
  accountCode?: string | null
  accountName?: string | null
  entryCount: number
}

export interface BossIncomeBreakdownSummary {
  revenue: Money
  otherIncome: Money
  totalIncome: Money
  directCost: Money
  grossProfit: Money
  grossMarginPercent: number | null
  operatingExpense: Money
  taxExpense: Money
  nonOperatingExpense: Money
  expenseAndTax: Money
  totalExpense: Money
  netProfit: Money
  netMarginPercent: number | null
  hasDirectCost: boolean
  prevRevenue: Money
  prevDirectCost: Money
  prevGrossProfit: Money
  prevExpenseAndTax: Money
  prevTotalExpense: Money
  prevNetProfit: Money
  revenueChangePercent: number | null
  expenseChangePercent: number | null
  netProfitChangePercent: number | null
  ytdRevenue: Money
  ytdOtherIncome: Money
  ytdDirectCost: Money
  ytdGrossProfit: Money
  ytdOperatingExpense: Money
  ytdTaxExpense: Money
  ytdExpenseAndTax: Money
  ytdTotalExpense: Money
  ytdNetProfit: Money
}

export interface BossIncomeBreakdown {
  compareMonth: string
  summary: BossIncomeBreakdownSummary
  groups: {
    income: BossIncomeBreakdownItem[]
    directCost: BossIncomeBreakdownItem[]
    operatingExpense: BossIncomeBreakdownItem[]
    taxAndOther: BossIncomeBreakdownItem[]
  }
}

export interface IncomeStatementResponse {
  month: string
  viewMode: IncomeStatementViewMode
  companyName?: string
  columns: IncomeStatementColumn[]
  rows: IncomeStatementRow[]
  totals: Record<string, Record<string, Money>>
  vatSummary?: IncomeStatementVatSummary
  /** posting=法定口径（按记账期间）；business=管理口径（按业务日期） */
  basis?: IncomeStatementBasis
  /** 本期补记：有多少笔业务的归属月份不是本期 */
  backfillImpact?: IncomeStatementBackfillImpact
  /** 老板视图「赚亏明细」结构化拆解数据 */
  bossBreakdown?: BossIncomeBreakdown
}

// ===== Voucher Types =====
export interface VoucherEntry {
  accountCode: string
  accountName: string
  amount: Money
}

export interface VoucherDraft {
  voucherDate: string
  voucherNumber?: string
  summary: string
  debitEntries: VoucherEntry[]
  creditEntries: VoucherEntry[]
  attachmentCount: number
}

export interface VoucherGenerateResponse {
  vouchers: VoucherDraft[]
}

// ===== Fixed Asset Types（P1 WP-B 现代化：卡片-凭证外键 + 状态机）=====
export interface FixedAssetCategory {
  code: string
  name: string
  defaultLifeMonths: number
  lifeBasis: string
  lifeMinMonths: number
  lifeMaxMonths: number
  oneTimeAllowed: boolean
  expenseAccount: { code: string; name: string }
}

export interface FixedAsset {
  id: string
  code: string
  name: string
  category: string
  categoryName: string
  acquisitionType: 'purchase' | 'self_built' | 'investor_contribution' | 'donation'
  acquisitionDate: string
  availableForUseDate: string
  originalValue: Money
  residualValue: Money
  usefulLifeMonths: number
  depreciationMethod: 'straight_line' | 'one_time'
  monthlyDepreciation: Money
  accumulatedDepreciation: Money
  netValue: Money
  remainingMonths: number
  lastDepreciatedPeriod?: string
  depreciationEndPeriod?: string
  status: string
  sourceEntryId?: string
  departmentId?: string
  custodian?: string
  location?: string
  rdProjectId?: string
  rdUseRate?: number
  rdAllocationBasis?: string
  disposedOn?: string
  disposalType?: string
  createdAt: string
  updatedAt: string
}

export interface FixedAssetListResponse {
  items: FixedAsset[]
  total: number
  page: number
  pageSize: number
}

export interface FixedAssetCreateRequest {
  name: string
  category: string
  acquisitionType?: 'purchase' | 'self_built' | 'investor_contribution' | 'donation'
  acquisitionDate: string
  availableForUseDate: string
  originalValue: number
  residualValue?: number
  residualRate?: number
  usefulLifeMonths: number
  depreciationMethod?: 'straight_line' | 'one_time'
  departmentId?: string
  custodian?: string
  location?: string
  paymentMethod?: 'company_account' | 'account_payable' | 'personal_advance'
  rdProjectId?: string
  rdUseRate?: number
  rdAllocationBasis?: string
}

export interface FixedAssetFromEntryRequest extends FixedAssetCreateRequest {
  sourceEntryId: string
}

export interface FixedAssetEntryPrefill {
  sourceEntryId: string
  existingAssetId?: string
  name: string
  acquisitionDate: string
  availableForUseDate: string
  originalValue: number
  suggestedCategory: string
  voucherNo?: string
  summary?: string
  sourceAccount?: string
}

export interface FixedAssetDepreciationDuePeriod {
  period: string
  amount: number
  count: number
}

export interface FixedAssetFromEntryResponse {
  asset: FixedAsset
  duePeriods: FixedAssetDepreciationDuePeriod[]
  dueTotalAmount: number
}

export interface FixedAssetUpdateRequest {
  name?: string
  category?: string
  depreciationMethod?: 'straight_line' | 'one_time'
  usefulLifeMonths?: number
  residualValue?: number
  departmentId?: string
  custodian?: string
  location?: string
  rdProjectId?: string
  rdUseRate?: number
  rdAllocationBasis?: string
}

export interface FixedAssetDisposal {
  id: string
  assetId: string
  assetCode: string
  assetName: string
  disposalType: 'sale' | 'scrap' | 'donate' | 'transfer_out'
  disposalDate: string
  proceedsAmount: Money
  outputVatAmount: Money
  accumulatedDepreciationSnapshot: Money
  netBookValueSnapshot: Money
  gainLossAmount: Money
  status: string
  reason?: string
  journalEntryId?: string
  initiatedBy: string
  approvedBy?: string
  createdAt: string
}

export interface FixedAssetDisposalCreateRequest {
  assetId: string
  disposalType: 'sale' | 'scrap' | 'donate' | 'transfer_out'
  disposalDate: string
  proceedsAmount?: number
  outputVatAmount?: number
  reason?: string
}

export interface FixedAssetReconciliation {
  applicable: boolean
  balanced: boolean
  cardCostTotal: Money
  cardDepreciationTotal: Money
  ledger1601: Money
  ledger1602: Money
  schedulePostedTotal: Money
  costDiff: Money
  depreciationDiff: Money
  scheduleDiff: Money
  cardCount: number
  details: {
    assetId: string
    assetCode: string
    assetName: string
    status: string
    originalValue: Money
    accumulatedDepreciation: Money
    sourceEntryId?: string
  }[]
}

// ===== Copilot Types =====
export interface CopilotChatRequest {
  messages: { role: string; content: string }[]
  context?: Record<string, unknown>
  mode?: 'agent' | 'tax_advisor' | 'secretary' | 'coach'
}

export interface CopilotChatResponse {
  reply: string
  bookPayload?: Record<string, unknown>
  disclaimer?: string
}

// ===== Comparison Types =====
export interface ComparisonItem {
  category: string
  base_amount: Money
  compare_amount: Money
  change_percent: Money | null
}

export interface ComparisonResponse {
  base_month: string
  compare_month: string
  base_income: Money
  base_expense: Money
  base_profit: Money
  compare_income: Money
  compare_expense: Money
  compare_profit: Money
  income_change_percent: Money | null
  expense_change_percent: Money | null
  profit_change_percent: Money | null
  category_breakdown: ComparisonItem[]
}

// ── 现金流滚动预测与业务归因 ──
export interface ManualCashEvent {
  id: string
  name: string
  type: 'inflow' | 'outflow'
  amount: number | string
  date?: string
  repeat?: 'none' | 'monthly' | 'quarterly' | 'yearly'
  repeatDay?: number | null
  confidence?: 'high' | 'medium' | 'low'
  enabled: boolean
}

export interface TimelineCashEvent {
  id: string
  date: string
  name: string
  type: 'inflow' | 'outflow'
  amount: number
  confidence: string
  repeat: string
  source: 'manual' | 'system_tax'
  enabled: boolean
}

export interface CashForecastConfig {
  defaultArDays: number
  defaultApDays: number
  partnerCreditDays: Record<string, number>
  safetyCashThreshold: number | null
  manualCashEvents?: ManualCashEvent[]
}

export interface DailyCashPoint {
  date: string
  inflow: number
  outflow: number
  net: number
  balance: number
}

export interface OverdueReceivableItem {
  partnerId: string
  partnerName: string
  amount: number
  daysOverdue: number
  oldestDate: string
}

export interface CashForecastResponse {
  asOf: string
  horizonDays: number
  scenario: 'neutral' | 'optimistic' | 'pessimistic' | string
  currentCash: number
  endingCash: number
  minBalance: number
  minBalanceDate: string
  safetyThreshold: number
  runwayMonths: number | null
  isDeficitProjected: boolean
  deficitDate: string | null
  dailyPoints: DailyCashPoint[]
  overdueReceivables: OverdueReceivableItem[]
  timelineEvents?: TimelineCashEvent[]
  monthlyBurnRate: number
  scenarioSummary: string
}

export interface DriverItem {
  key: string
  name: string
  baseAmount: number
  compareAmount: number
  deltaAmount: number
  changePercent: number | null
  tag: string
}

export interface AnomalyItem {
  category: string
  title: string
  amount: number
  historyAvgAmount: number
  growthRate: number | null
  reason: string
}

export interface BridgeStep {
  name: string
  amount: number
  type: 'profit' | 'add' | 'sub' | 'cash'
  note: string
}

export interface BusinessAttributionResponse {
  baseMonth: string
  compareMonth: string
  baseProfit: number
  compareProfit: number
  profitDelta: number
  topIncomeDrivers: DriverItem[]
  topExpenseDrivers: DriverItem[]
  anomalies: AnomalyItem[]
  netProfit: number
  netCashFlow: number
  profitToCashDiscrepancy: number
  bridgeSteps: BridgeStep[]
  plainSummary: string
}

// ===== Ledger Types =====

// ===== 通用归集（aggregation）=====
// 权威来源：backend/models/schemas.py:880-1007、backend/services/aggregation_service.py。
// 金额字段到达本层时已由 apiClient 响应拦截器（client.ts MONEY_KEY）转为 number；
// 唯独 report-line-rules compare 的 baseline/configured/delta 不命中该正则，
// 由 api/aggregation.ts::compareReportLineRules 集中 Number() 一次，组件层直接用。

/** 后端 AccountingError.detail() 的形状（core/errors.py:20-29） */
export interface AccountingErrorDetailShape {
  code: string
  message: string
  context?: Record<string, unknown>
  err_sig?: string
  trace_domain?: string
}

/**
 * 后端 GET /meta 下发的标签对（{value,label}[]），前端禁止硬编码这些中文。
 *
 * ⚠️ 教训记录（2026-03，曾加过 `[key: string]: unknown`，已移除）：
 * 当时以为「加索引签名就能让 `LabelOption[]` 直传 NSelect、免去页面侧到处
 * `.map(o => ({label, value}))`。实测（vue-tsc 3.2.8 / naive-ui 2.44）该假设**不成立**：
 * `SelectMixedOption = SelectBaseOption | SelectGroupOption | SelectIgnoredOption`，
 * `SelectIgnoredOption` 要求 `type: 'ignored' | 'render'`，而 `unknown` 与 `string` 不兼容，
 * 所以**签名加了照样报 TS2322**，页面侧仍必须做 `.map()` 收敛。
 *
 * 即便利为零，代价却是真的：宽索引签名会让本类型的**对象字面量多余属性检查失效**
 * ——`{ value, label, lable }` 这类拼写笔误不再被TS2353 拦住，且该类型会静默兼容
 * 任意形参类型。故按「不加无收益、只增风险」的原则移除，恢复严格检查。
 *
 * 页面侧统一用局部 `toSelectOptions(options: LabelOption[]): SelectOption[]` 收敛
 * （参考 `pages/aggregation/rules.vue` 的同名函数），不要把索引签名加回来。
 */
export interface LabelOption {
  value: string
  label: string
}

export interface AggregationMeta {
  kinds: LabelOption[]
  methods: LabelOption[]
  memberStatuses: LabelOption[]
}

/** 维度类型，对应 AggregationDimensionCreate.kind */
export type AggregationDimensionKind = 'project' | 'department' | 'customer' | 'supplier' | 'custom'
/** 归集对象状态，MEMBER_STATUSES 有 4 个值 */
export type AggregationMemberStatus = 'draft' | 'active' | 'completed' | 'archived'
/** 维度状态：维度只有 active/archived 两态（无 draft/completed） */
export type AggregationDimensionStatus = 'active' | 'archived'
/** 分摊方法，ALLOCATION_METHODS 有 8 个值 */
export type AllocationMethod =
  | 'direct' | 'timesheet' | 'usage' | 'area' | 'quantity' | 'revenue' | 'headcount' | 'other'
/** 凭证行方向，ck_journal_line_direction 约束为 debit/credit */
export type JournalDirection = 'debit' | 'credit'
/** 凭证状态：待归集清单含这三种（aggregation_service.PENDING_STATUSES） */
export type VoucherStatus = 'draft' | 'pending_review' | 'posted'
/** 归集三态，_line_state() 的返回值 */
export type AggregationLineState = 'unallocated' | 'partial' | 'allocated'
/** GET /pending 的 state 入参：all 之外与三态同名 */
export type AggregationPendingStateParam = 'all' | AggregationLineState
/** 归集口径：期间 / 业务日期 */
export type AggregationBasis = 'period' | 'occurDate'
/** 规则的方向过滤条件；空表示不限 */
export type AggregationRuleDirection = JournalDirection

/** GET/POST/PATCH /dimensions 的单对象 */
export interface AggregationDimension {
  id: string
  code: string
  name: string
  /** 后端 schema 声明为 str（Literal 仅在入参收紧），故此处用 string */
  kind: string
  status: string
  createdAt: string
  updatedAt: string
}

// ===== Intangible Asset Types =====
export interface IntangibleCategory {
  code: string
  name: string
  defaultLifeMonths: number
  lifeBasis: string
  expenseAccount: { code: string; name: string }
  remindExpiry: boolean
  certLabel: string
  lifeMinMonths: number
  lifeMaxMonths: number
}

export interface IntangibleAsset {
  id: string
  code: string
  name: string
  category: string
  categoryName: string
  acquisitionType: 'purchase' | 'self_developed' | 'investor_contribution' | 'donation'
  acquisitionDate: string
  availableForUseDate: string
  originalValue: Money
  residualValue: Money
  usefulLifeMonths: number
  amortizationMethod: string
  accumulatedAmortization: Money
  netValue: Money
  remainingMonths: number
  lastAmortizedPeriod?: string
  amortizationEndPeriod?: string
  status: string
  sourceEntryId?: string
  legalCertNo?: string
  grantOrg?: string
  expiryDate?: string
  rdProjectId?: string
  rdUseRate?: number
  rdAllocationBasis?: string
  departmentId?: string
  custodian?: string
  disposedOn?: string
  disposalType?: string
  createdAt: string
  updatedAt: string
}

export interface AggregationDimensionInput {
  code: string
  name: string
  kind: AggregationDimensionKind
}

export interface AggregationDimensionUpdate {
  name?: string
  status?: AggregationDimensionStatus
}

/** GET/POST/PATCH /dimensions/{id}/members 的单对象 */
export interface AggregationMember {
  id: string
  dimensionId: string
  code: string
  name: string
  startDate: string
  endDate?: string | null
  status: string
  metadata: Record<string, unknown>
  createdAt: string
  updatedAt: string
}

/** POST members 必填 startDate；status 默认 active */
export interface AggregationMemberInput {
  code: string
  name: string
  startDate: string
  endDate?: string | null
  status?: AggregationMemberStatus
  metadata?: Record<string, unknown>
}

export interface AggregationMemberUpdate {
  name?: string
  endDate?: string | null
  status?: AggregationMemberStatus
}

/** serialize_allocation() 的返回（金额恒为正：row.amount） */
export interface AggregationAllocation {
  id: string
  journalLineId: string
  dimensionId: string
  memberId: string
  amount: number
  allocationRate: number
  allocationMethod: string
  allocationBasis?: string | null
  /** manual=人工归集，rule=规则命中。apply_rules 绝不覆盖 manual */
  source: string
  ruleId?: string | null
}

/** PUT /lines/{id}/allocations 的入参。字段名是 allocationMethod/allocationBasis，不是 method/basis */
export interface AggregationAllocationInput {
  memberId: string
  amount: number
  allocationMethod: AllocationMethod
  allocationBasis?: string | null
}

/** serialize_rule() 的返回。注意有 status 字段（list_rules 只返回 active） */
export interface AggregationRule {
  id: string
  dimensionId: string
  memberId: string
  priority: number
  accountPrefix?: string | null
  direction?: string | null
  keyword?: string | null
  counterparty?: string | null
  rate: number
  method: string
  basis?: string | null
  status: string
}

/** AggregationRuleInput：入参**没有** status（后端强制写 active） */
export interface AggregationRuleInput {
  memberId: string
  priority?: number
  accountPrefix?: string | null
  direction?: AggregationRuleDirection | null
  keyword?: string | null
  counterparty?: string | null
  rate?: number | string
  method?: AllocationMethod
  basis?: string | null
}

/** 待归集清单的单行。amount/allocatedAmount/remainingAmount 是**带符号**的（贷行为负） */
export interface AggregationPendingItem {
  entryId: string
  lineId: string
  voucherNo?: string | null
  summary: string
  status: string
  occurredOn: string
  periodStart: string
  accountCode: string
  accountName: string
  direction: JournalDirection
  amount: number
  allocatedAmount: number
  remainingAmount: number
  state: AggregationLineState
  allocations: AggregationAllocation[]
}

/** 归集报表的成员维度行（aggregation_report 的 buckets） */
export interface AggregationReportItem {
  memberId: string
  code: string
  name: string
  status: string
  allocatedAmount: number
  allocatedLineCount: number
  /** 业务口径：收入（贷方为正）、支出（借方为正）、净贡献 = 收入 - 支出 */
  revenue?: number
  cost?: number
  profit?: number
  marginPercent?: number | null
  incomeCount?: number
  costCount?: number
}

/** 单个项目（归集对象）的已过账收支明细行（GET /api/aggregation/report/member-lines） */
export interface MemberReportLineItem {
  entryId: string
  lineId: string
  voucherNo?: string | null
  occurredOn: string
  periodStart: string
  summary: string
  accountCode: string
  accountName: string
  nature: 'income' | 'cost'
  amount: number
  allocationRate: string | number
  allocationMethod: string
  allocationBasis?: string | null
}

export interface MemberReportLinesResponse {
  member: {
    id: string
    code: string
    name: string
    status: string
  }
  summary: {
    revenue: number
    cost: number
    profit: number
    marginPercent: number | null
    incomeCount: number
    costCount: number
  }
  items: MemberReportLineItem[]
}

/** 报表口径规则的两种报表 */
export type ReportKind = 'profit' | 'balance'
/** 规则级方向语义（debit/credit/net），与 pattern.sign 的 ±1 不是一回事 */
export type ReportLineSign = 'debit' | 'credit' | 'net'
export type ReportLinePatternMode = 'prefix' | 'exact' | 'range'
export type ReportLineRuleStatus = 'active' | 'archived'

/** 声明式科目匹配。mode='prefix' 时 value 不得短于 4 位（后端强校验） */
export interface ReportLinePattern {
  mode: ReportLinePatternMode
  value: string
  sign: 1 | -1
}

export interface ReportLinePatternInput {
  mode: ReportLinePatternMode
  value: string
  sign?: 1 | -1
}

export interface ReportLineRule {
  id: string
  report: string
  lineCode: string
  lineName: string
  patterns: ReportLinePattern[]
  sign: string
  status: string
  effectiveFrom?: string | null
  effectiveTo?: string | null
  createdBy?: string | null
  createdAt?: string | null
  updatedAt?: string | null
}

export interface ReportLineRuleInput {
  lineCode: string
  lineName?: string | null
  patterns: ReportLinePatternInput[]
  sign?: ReportLineSign
  status?: ReportLineRuleStatus
  /** 必填，后端 _parse_date(required=True) */
  effectiveFrom: string
  effectiveTo?: string | null
}

/**
 * 双轨对比的单行差异。
 * ⚠️ baseline/configured/delta 后端是 money_text() 字符串且**不命中** client.ts 的
 * MONEY_KEY 正则，api/aggregation.ts 已统一 Number()，此处声明为 number。
 */
export interface ReportLineDiff {
  lineCode: string
  lineName: string
  baseline: number
  configured: number
  delta: number
  hasRule: boolean
  /** true = 配置了但现有报表没有此行（仅 orphan 分支带该字段） */
  orphan?: boolean
}

export interface IntangibleAssetCreateRequest {
  name: string
  category: string
  acquisitionType: 'purchase' | 'self_developed' | 'investor_contribution' | 'donation'
  acquisitionDate: string
  availableForUseDate: string
  originalValue: number
  residualValue?: number
  residualRate?: number
  usefulLifeMonths: number
  legalCertNo?: string
  grantOrg?: string
  expiryDate?: string
  departmentId?: string
  custodian?: string
  paymentMethod?: 'company_account' | 'account_payable' | 'personal_advance'
  rdProjectId?: string
  rdUseRate?: number
  rdAllocationBasis?: string
  taxLifeMonths?: number
}

export interface IntangibleAssetFromEntryRequest extends IntangibleAssetCreateRequest {
  sourceEntryId: string
}

export interface IntangibleAssetEntryPrefill {
  sourceEntryId: string
  existingAssetId?: string
  name: string
  acquisitionDate: string
  availableForUseDate: string
  originalValue: number
  suggestedCategory: string
  voucherNo?: string
  summary?: string
  sourceAccount?: string
}

export interface IntangibleAmortizationDuePeriod {
  period: string
  amount: number
  count: number
}

export interface IntangibleAssetFromEntryResponse {
  asset: IntangibleAsset
  duePeriods: IntangibleAmortizationDuePeriod[]
  dueTotalAmount: number
}

export interface IntangibleAssetUpdateRequest {
  name?: string
  usefulLifeMonths?: number
  residualValue?: number
  legalCertNo?: string
  grantOrg?: string
  expiryDate?: string
  departmentId?: string
  custodian?: string
  rdProjectId?: string
  rdUseRate?: number
  rdAllocationBasis?: string
  taxLifeMonths?: number
}

export interface IntangibleAssetListResponse {
  items: IntangibleAsset[]
  total: number
  page: number
  pageSize: number
}

export interface AmortizationScheduleRow {
  id: string
  assetId: string
  assetName: string
  periodStart: string
  sequenceNo: number
  amount: Money
  accumulatedBefore: Money
  accumulatedAfter: Money
  status: 'planned' | 'posted' | 'reversed' | 'skipped'
  journalEntryId?: string
  planVersion: number
}

export interface AmortizationRunResult {
  period: string
  dryRun: boolean
  totalAmount: Money
  processedCount: number
  skippedCount: number
  postedCount: number
  pendingReviewCount: number
  items: {
    assetId: string
    assetName: string
    periodStart: string
    sequenceNo: number
    amount: Money
    status: string
    journalEntryId?: string
  }[]
}

export interface DepreciationCatchUpResult {
  throughPeriod: string
  dryRun: boolean
  periods: {
    period: string
    totalAmount: Money
    processedCount: number
    skippedCount: number
    postedCount: number
    pendingReviewCount: number
  }[]
  totalAmount: Money
  processedCount: number
  skippedCount: number
  postedCount: number
  pendingReviewCount: number
  items: AmortizationRunResult['items']
}

export type AmortizationCatchUpResult = DepreciationCatchUpResult

export interface IntangibleDisposal {
  id: string
  assetId: string
  assetCode: string
  assetName: string
  disposalType: 'sale' | 'scrap' | 'expire' | 'donate' | 'transfer_out'
  disposalDate: string
  proceedsAmount: Money
  outputVatAmount: Money
  accumulatedAmortizationSnapshot: Money
  netBookValueSnapshot: Money
  gainLossAmount: Money
  status: string
  reason?: string
  journalEntryId?: string
  initiatedBy: string
  approvedBy?: string
  createdAt: string
}

export interface IntangibleDisposalCreateRequest {
  assetId: string
  disposalType: 'sale' | 'scrap' | 'expire' | 'donate' | 'transfer_out'
  disposalDate: string
  proceedsAmount?: number
  outputVatAmount?: number
  reason?: string
}

export interface IntangibleImpairmentTest {
  id: string
  assetId: string
  assetCode: string
  assetName: string
  testPeriod: string
  testDate: string
  triggerType: string
  triggerLabel: string
  indicatorDescription: string
  carryingAmount: Money
  recoverableAmount: Money
  conclusion: 'no_impairment' | 'impairment_noted'
  provisionAmount: Money
  evidenceRef?: string
  assessedBy: string
  reviewedBy?: string
  reviewedAt?: string
  createdAt: string
  suggestion?: string
}

export interface IntangibleImpairmentTestCreateRequest {
  assetId: string
  testPeriod: string
  testDate: string
  triggerType: 'tech_obsolete' | 'legal_invalid' | 'market_decline' | 'idle_long' | 'other'
  indicatorDescription: string
  recoverableAmount: number
  evidenceRef?: string
}

export interface IntangibleAssetChangeResult {
  asset: IntangibleAsset
  effectivePeriod: string
  planVersion: number
  remainingMonths: number
  monthlyAmount: string
}

export interface A105080PreviewItem {
  assetId: string
  assetCode: string
  assetName: string
  category: string
  originalValue: Money
  amortizationThisYear: Money
  amortizedMonthsThisYear: number
  accumulatedAmortization: Money
  netBookValue: Money
  taxLifeMonths: number
  taxAmortizationThisYear: Money
  adjustmentAmount: Money
}

export interface A105080Preview {
  year: number
  items: A105080PreviewItem[]
  totals: {
    amortizationThisYear: Money
    taxAmortizationThisYear: Money
    adjustmentAmount: Money
  }
  assumptions: string[]
}

// ===== Setup / Onboarding Types =====

export type SetupView = 'boss' | 'accounting'

/** 就绪度的五种状态：locked 表示被前置项挡住，不是「没做」 */
export type SetupStepStatus = 'todo' | 'doing' | 'done' | 'waived' | 'locked'

export interface SetupStepProgress {
  current: number
  target: number
  unit: string
}

export interface SetupStep {
  key: string
  title: string
  hint: string
  status: SetupStepStatus
  blockedBy: string | null
  detail: string | null
  deepLink: string
  /** 信息项（如系统预置的科目表）不进分母 */
  informational: boolean
  progress: SetupStepProgress | null
  waivedReason?: string | null
}

export interface SetupReadiness {
  companyId: string
  view: SetupView
  fiscalYear: number
  completed: number
  total: number
  ready: boolean
  generatedAt: string
  items: SetupStep[]
}

export interface DemoBookResponse {
  companyId: string
  name: string
  entries: number
  statements: number
  durationMs: number
  /** true 表示复用了已存在的演示账套，没有重新生成 */
  reused: boolean
  /** 重置当前演示账套时后端返回指向新账套的令牌 */
  accessToken?: string | null
}

export interface DemoBookDeleteResponse {
  deleted: boolean
  companyId: string
  /** 删除当前账套时后端会先切到这本，前端需要跟着换 token */
  nextCompanyId: string | null
  accessToken?: string | null
}
