/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */
/**
 * 工资 6 连发流程（closing-wizard Step 3）：计提 → 发放 → 社保 → 公积金 → 个税
 * 及流水核销建议。从 closing-wizard/index.vue 拆出：状态与请求自包含；
 * 月切刷新走 loadSalarySheet/loadPayrollPaymentSuggestions，写操作后统一
 * reloadAll（父页 loadAllData，含凭证重拉与对账数据重建）。
 *
 * 口径（权责发生制）：所属月必须计提；发放/社保/公积金/个税可延到次月凭
 * 银行流水核销，均不阻断本月结账（阻断只看计提是否完成且不在待复核）。
 */
import { computed, ref, type Ref } from 'vue'
import { useMessage } from 'naive-ui'
import apiClient from '@/api/client'
import type { MissingEmployeesSignal } from '@/api/salary'
import type { useEntryStore } from '@/stores/entry'

const NO_EMP_WAIVED_PREFIX = 'solobooks:payroll_no_emp_waived:'

function readWaivedMonth(m: string): boolean {
  if (!m) return false
  try {
    return typeof localStorage !== 'undefined' && localStorage.getItem(`${NO_EMP_WAIVED_PREFIX}${m}`) === '1'
  } catch {
    return false
  }
}

function writeWaivedMonth(m: string, waived: boolean) {
  if (!m) return
  try {
    if (typeof localStorage === 'undefined') return
    const key = `${NO_EMP_WAIVED_PREFIX}${m}`
    if (waived) localStorage.setItem(key, '1')
    else localStorage.removeItem(key)
  } catch {
    // 无 localStorage 环境下仅保留内存态
  }
}

export function usePayrollFlow(options: {
  month: Ref<string>
  loading: Ref<boolean>
  entryStore: ReturnType<typeof useEntryStore>
  reloadAll: () => Promise<void>
}) {
  const { month, loading, entryStore, reloadAll } = options
  const message = useMessage()

  const payrollAccrued = ref(false)
  const payrollPaid = ref(false)
  const payrollPendingReview = ref(false)
  const payrollSsPaid = ref(false)
  const payrollHfPaid = ref(false)
  const payrollTaxPaid = ref(false)
  const payrollSsNotRequired = ref(false)
  const payrollHfNotRequired = ref(false)
  const payrollTaxNotRequired = ref(false)
  const employees = ref<any[]>([])
  const salarySheet = ref<any>(null)
  const showSalaryTable = ref(false)
  const payrollPaymentSuggestions = ref<any[]>([])
  const applyingSalaryStatementId = ref('')

  function safeFloat(val: any): number {
    if (val === null || val === undefined || val === '') return 0
    const n = Number(val)
    return Number.isFinite(n) ? n : 0
  }

  function round2(val: number): number {
    return Math.round(val * 100) / 100
  }

  // 工资按权责发生制：所属月必须计提；发放可延到次月，凭银行流水核销，
  // 社保/个税挂账同样作为负债结转，均不阻断本月结账。
  const payrollHasSocial = computed(() =>
    employees.value.some((emp) => safeFloat(emp.social) > 0 || safeFloat(emp.personalSocial) > 0),
  )
  const payrollHasTax = computed(() =>
    employees.value.some((emp) => safeFloat(emp.personalTax) > 0),
  )
  const missingEmployeesSignal = computed<MissingEmployeesSignal | null>(
    () => salarySheet.value?.missingEmployeesSignal ?? null,
  )
  const waivedMonths = ref<Record<string, boolean>>({})
  const missingEmployeesWaived = computed(() => {
    const m = month.value
    if (!m) return false
    if (m in waivedMonths.value) return Boolean(waivedMonths.value[m])
    return readWaivedMonth(m)
  })

  function waiveMissingEmployees() {
    const m = month.value
    if (!m) return
    waivedMonths.value = { ...waivedMonths.value, [m]: true }
    writeWaivedMonth(m, true)
  }

  function restoreMissingEmployees() {
    const m = month.value
    if (!m) return
    waivedMonths.value = { ...waivedMonths.value, [m]: false }
    writeWaivedMonth(m, false)
  }

  const hasBlockingPayroll = computed(() =>
    (employees.value.length === 0 && Boolean(missingEmployeesSignal.value) && !missingEmployeesWaived.value)
    || (employees.value.length > 0 && (!payrollAccrued.value || payrollPendingReview.value)),
  )

  const totalNetSalary = computed(() =>
    round2(employees.value.reduce((sum, e) => sum + safeFloat(e.net), 0)),
  )
  const totalCompanyCost = computed(() =>
    round2(employees.value.reduce((sum, e) => sum + safeFloat(e.cost), 0)),
  )

  const housingFundDue = computed(() => {
    const s = salarySheet.value
    if (s?.housingFundDue !== undefined && s?.housingFundDue !== null && s.housingFundDue !== '') {
      return round2(safeFloat(s.housingFundDue))
    }
    if (s?.personal_housing_fund_total !== undefined || s?.company_housing_fund_total !== undefined) {
      return round2(safeFloat(s.personal_housing_fund_total) + safeFloat(s.company_housing_fund_total))
    }
    return round2(
      employees.value.reduce(
        (sum, e) => sum + safeFloat(e.personalHousingFund) + safeFloat(e.companyHousingFund),
        0,
      ),
    )
  })

  const socialSecurityDue = computed(() => {
    const s = salarySheet.value
    if (s?.socialSecurityDue !== undefined && s?.socialSecurityDue !== null && s.socialSecurityDue !== '') {
      return round2(safeFloat(s.socialSecurityDue))
    }
    const hasSplit = employees.value.some(
      (e) => e.personalSocialInsurance !== undefined || e.companySocialInsurance !== undefined,
    )
    if (hasSplit) {
      return round2(
        employees.value.reduce(
          (sum, e) => sum + safeFloat(e.personalSocialInsurance) + safeFloat(e.companySocialInsurance),
          0,
        ),
      )
    }
    const combined = employees.value.reduce(
      (sum, e) => sum + safeFloat(e.personalSocial) + safeFloat(e.social),
      0,
    )
    return round2(Math.max(combined - housingFundDue.value, 0))
  })

  const taxDue = computed(() => {
    const s = salarySheet.value
    if (s?.taxDue !== undefined && s?.taxDue !== null && s.taxDue !== '') {
      return round2(safeFloat(s.taxDue))
    }
    return round2(employees.value.reduce((sum, e) => sum + safeFloat(e.personalTax), 0))
  })

  const pendingPayCount = computed(() => {
    if (!employees.value.length || !payrollAccrued.value || payrollPendingReview.value) return 0
    let count = 0
    if (!payrollPaid.value) count += 1
    if (payrollHasSocial.value && !payrollSsNotRequired.value && !payrollSsPaid.value) count += 1
    if (payrollHasSocial.value && !payrollHfNotRequired.value && !payrollHfPaid.value) count += 1
    if (payrollHasTax.value && !payrollTaxNotRequired.value && !payrollTaxPaid.value) count += 1
    return count
  })

  const payrollAllSettled = computed(() =>
    employees.value.length > 0 && payrollAccrued.value && !payrollPendingReview.value && pendingPayCount.value === 0,
  )

  const payrollCarryForward = computed(() => salarySheet.value?.carryForward ?? null)

  async function loadSalarySheet() {
    try {
      // GET /api/salary/sheets/{month} 直接返回工资表对象（扁平结构，无 sheet 包装层）
      const res: any = await apiClient.get(`/api/salary/sheets/${month.value}`)
      salarySheet.value = res
      employees.value = (res.records || []).map((r: any) => ({
        id: r.id || r.employee_id || r.employee_name,
        name: r.employee_name,
        dept: r.department,
        base: r.base_salary,
        bonus: r.bonus,
        allowance: r.allowance ?? 0,
        deduction: r.deduction ?? 0,
        social: r.company_social_security,
        personalSocial: r.personal_social_security,
        personalSocialInsurance: r.personal_social_insurance,
        personalHousingFund: r.personal_housing_fund,
        companySocialInsurance: r.company_social_insurance,
        companyHousingFund: r.company_housing_fund,
        personalTax: r.personal_tax,
        net: r.net_salary,
        cost: r.total_cost,
      }))

      if (res && res.id) {
        // accrued/paid：计提凭证已入账；pending_review：计提凭证待审核（maker_checker）
        payrollAccrued.value = res.status === 'accrued' || res.status === 'paid'
        payrollPendingReview.value = res.status === 'pending_review'
        payrollPaid.value = res.status === 'paid' || res.paymentStatus === 'posted'
        payrollSsNotRequired.value = res.ssPaymentStatus === 'not_required'
        payrollHfNotRequired.value = res.hfPaymentStatus === 'not_required'
        payrollTaxNotRequired.value = res.taxPaymentStatus === 'not_required'
        payrollSsPaid.value = ['posted', 'not_required'].includes(res.ssPaymentStatus)
        payrollHfPaid.value = ['posted', 'not_required'].includes(res.hfPaymentStatus)
        payrollTaxPaid.value = ['posted', 'not_required'].includes(res.taxPaymentStatus)
      }
    } catch (err: any) {
      console.error('[loadSalarySheet] Error occurred:', err)
      salarySheet.value = null
      employees.value = []
      payrollAccrued.value = false
      payrollPaid.value = false
      payrollPendingReview.value = false
      payrollSsPaid.value = false
      payrollHfPaid.value = false
      payrollTaxPaid.value = false
      payrollSsNotRequired.value = false
      payrollHfNotRequired.value = false
      payrollTaxNotRequired.value = false
    }
  }

  async function loadPayrollPaymentSuggestions() {
    try {
      const res: any = await apiClient.get('/api/salary/payments/suggestions')
      payrollPaymentSuggestions.value = res.suggestions || []
    } catch {
      payrollPaymentSuggestions.value = []
    }
  }

  async function handleApplySalaryPayment(item: any) {
    applyingSalaryStatementId.value = item.statement.id
    try {
      const result: any = await apiClient.post('/api/salary/payments/apply', {
        month: item.month,
        statementId: item.statement.id,
      })
      message.success(
        result.linked
          ? `${item.month} 工资已按 ${item.statement.date} 流水发放并核销`
          : `工资已发放，但流水核销失败：${result.linkError || '请到银行流水页手工关联'}`,
      )
      await entryStore.fetchEntries()
      await reloadAll()
    } catch (err: any) {
      const detail = err.response?.data?.detail
      message.error(typeof detail === 'string' ? detail : detail?.message || '工资流水核销失败')
    } finally {
      applyingSalaryStatementId.value = ''
    }
  }

  async function runPayAction(
    action: string,
    successSuffix: string,
    failMsg: string,
    payDate?: string,
  ) {
    loading.value = true
    try {
      await apiClient.post(
        `/api/salary/sheets/${month.value}/${action}`,
        payDate ? { payDate } : { payDate: null },
      )
      await entryStore.fetchEntries()
      message.success(`${month.value} ${successSuffix}`)
      await reloadAll()
    } catch (err: any) {
      const detail = err.response?.data?.detail
      message.error(typeof detail === 'string' ? detail : detail?.message || failMsg)
    } finally {
      loading.value = false
    }
  }

  const handleAccruePayroll = () =>
    runPayAction('accrue', '工资计提成功，已生成记账凭证！', '工资计提失败')

  const handlePayPayroll = (payDate?: string) =>
    runPayAction('pay', '工资发放确认成功，已生成付款凭证！', '工资发放失败', payDate)

  const handlePaySocial = (payDate?: string) =>
    runPayAction('pay-social', '社保缴纳成功，已生成付款凭证！', '社保缴纳失败', payDate)

  const handlePayHousingFund = (payDate?: string) =>
    runPayAction('pay-housing-fund', '公积金缴纳成功，已生成付款凭证！', '公积金缴纳失败', payDate)

  const handlePayTax = (payDate?: string) =>
    runPayAction('pay-tax', '个人所得税缴纳成功，已生成付款凭证！', '个税缴纳失败', payDate)

  return {
    payrollAccrued,
    payrollPaid,
    payrollPendingReview,
    payrollSsPaid,
    payrollHfPaid,
    payrollTaxPaid,
    payrollSsNotRequired,
    payrollHfNotRequired,
    payrollTaxNotRequired,
    employees,
    salarySheet,
    showSalaryTable,
    payrollPaymentSuggestions,
    applyingSalaryStatementId,
    payrollHasSocial,
    payrollHasTax,
    missingEmployeesSignal,
    missingEmployeesWaived,
    waiveMissingEmployees,
    restoreMissingEmployees,
    hasBlockingPayroll,
    totalNetSalary,
    totalCompanyCost,
    socialSecurityDue,
    housingFundDue,
    taxDue,
    pendingPayCount,
    payrollAllSettled,
    payrollCarryForward,
    loadSalarySheet,
    loadPayrollPaymentSuggestions,
    handleApplySalaryPayment,
    handleAccruePayroll,
    handlePayPayroll,
    handlePaySocial,
    handlePayHousingFund,
    handlePayTax,
  }
}
