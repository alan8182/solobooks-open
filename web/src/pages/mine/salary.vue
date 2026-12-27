<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { usePageRefresh } from '@/composables/usePageRefresh'
import { ref, computed, onMounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NButton, NTabs, NTab, NSpin, useMessage } from 'naive-ui'
import dayjs from 'dayjs'
import { formatMoney } from '@/utils/format'
import {
  getEmployees, getEmployee, getSalarySheet, getSalaryPaymentSuggestions, getPayrollLiabilitySuggestions,
  getRdSalaryAllocations, getPayrollRates, getDepartments,
  type Employee, type SalaryRecord, type SalarySheet, type RdSalaryAllocation,
  type SalaryPaymentSuggestion, type PayrollLiabilitySuggestion, type PayrollRates, type DepartmentItem,
} from '@/api/salary'
import { useWorkspaceViewStore } from '@/stores/workspaceView'
import { useAuthStore } from '@/stores/auth'
import { getEntityTerms } from '@/utils/entityTerms'
import { getRdProjects } from '@/api/rd'
import type { RdProject } from '@/api/types'
import SalarySheetTab from './salary/components/SalarySheetTab.vue'
import AnnualBonusTab from './salary/components/AnnualBonusTab.vue'
import EmployeeRosterTab from './salary/components/EmployeeRosterTab.vue'
import ShareholderTab from './salary/components/ShareholderTab.vue'
import EmployeeModal from './salary/components/EmployeeModal.vue'
import EmployeeImportDrawer from './salary/components/EmployeeImportDrawer.vue'
import DepartmentModal from './salary/components/DepartmentModal.vue'
import PayrollRatesModal from './salary/components/PayrollRatesModal.vue'
import TaxCalcModal from './salary/components/TaxCalcModal.vue'
import RdAllocationModal from './salary/components/RdAllocationModal.vue'

const route = useRoute()
const router = useRouter()
const message = useMessage()

const returnTarget = computed(() => {
  const from = route.query.from
  if (typeof from === 'string' && from.startsWith('/') && !from.startsWith('//')) return from
  return ''
})
const returnLabel = computed(() =>
  returnTarget.value.includes('closing-wizard') ? '返回月度结账' : '返回'
)
function handleReturn() {
  if (returnTarget.value) router.push(returnTarget.value)
}
const viewStore = useWorkspaceViewStore()
const authStore = useAuthStore()
const entityTerms = computed(() => getEntityTerms(authStore.currentCompany?.type))

const activeTab = ref<'sheet' | 'annual-bonus' | 'roster' | 'shareholders'>('sheet')
const bonusTabRef = ref<InstanceType<typeof AnnualBonusTab> | null>(null)
const shareholderTabRef = ref<InstanceType<typeof ShareholderTab> | null>(null)

// 股东 / 年终奖 Tab 常驻挂载：员工或凭证变动后切回来时刷新
watch(activeTab, (tab) => {
  if (tab === 'shareholders') shareholderTabRef.value?.reload?.()
  else if (tab === 'annual-bonus') bonusTabRef.value?.reload?.()
})
const loading = ref(false)
// 本月工资要到下个月才做（发薪/计提），默认展示上月，避免一进来看到的是空的本月表。
const selectedMonth = ref(dayjs().subtract(1, 'month').format('YYYY-MM'))

// 账套启用月是工资业务的记账下限：启用前没有本账套的工资（应在期初设置里带入），
// 月份选择器不能选到更早的月份，深链带进来的更早月份也回落到启用月。
const bookStartMonth = computed(() => {
  const company = authStore.companies.find((item) => item.company_id === authStore.currentCompanyId)
  const start = String(company?.startDate || '').slice(0, 7)
  return /^\d{4}-\d{2}$/.test(start) ? start : ''
})

const employees = ref<Employee[]>([])
const departments = ref<DepartmentItem[]>([])
const payrollRates = ref<PayrollRates | null>(null)
const sheet = ref<SalarySheet | null>(null)
const records = ref<SalaryRecord[]>([])
const rdProjects = ref<RdProject[]>([])
const rdAllocations = ref<RdSalaryAllocation[]>([])
const paymentSuggestions = ref<SalaryPaymentSuggestion[]>([])
const liabilitySuggestions = ref<PayrollLiabilitySuggestion[]>([])

const sheetTabRef = ref<InstanceType<typeof SalarySheetTab> | null>(null)

// 弹窗状态
const showEmployee = ref(false)
const showEmployeeImport = ref(false)
const editingEmployee = ref<Employee | null>(null)
const showDept = ref(false)
const showRates = ref(false)
const showTax = ref(false)
const taxTarget = ref<SalaryRecord | null>(null)
const showRd = ref(false)
const rdTarget = ref<SalaryRecord | null>(null)

const departmentOptions = computed(() => departments.value.map((d) => ({
  label: d.isRd ? `${d.name} · 研发` : d.name,
  value: d.name,
})))

const housingFund = computed(() => ({
  personal: Number(sheet.value?.personal_housing_fund_total || 0),
  company: Number(sheet.value?.company_housing_fund_total || 0),
}))

const taxInitialSpecial = computed(() =>
  Number(employees.value.find((e) => e.id === taxTarget.value?.employee_id)?.special_additional_deduction || 0))

const ratesButtonSuffix = computed(() => {
  if (!payrollRates.value) return ''
  if (payrollRates.value.isCustomized) return ' · 自定义'
  return payrollRates.value.regionDesc ? ' · 默认' : ''
})

async function fetchEmployees() {
  try {
    employees.value = (await getEmployees()) as any
  } catch {
    message.error('加载员工列表失败')
  }
}

async function fetchSalarySheet() {
  if (!selectedMonth.value) return
  loading.value = true
  try {
    const [data, allocationData, projectData, employeeData, rateData, deptData]: any = await Promise.all([
      getSalarySheet(selectedMonth.value),
      getRdSalaryAllocations(selectedMonth.value),
      getRdProjects(),
      getEmployees(),
      getPayrollRates().catch(() => null),
      getDepartments().catch(() => null),
    ])
    sheet.value = data
    records.value = data.records || []
    rdAllocations.value = allocationData.allocations || []
    rdProjects.value = projectData || []
    employees.value = employeeData || []
    if (rateData) payrollRates.value = rateData
    if (deptData) departments.value = deptData.departments || []
  } catch {
    message.error('加载月度工资表失败')
  } finally {
    loading.value = false
  }
}

async function fetchPaymentSuggestions() {
  try {
    const [salaryData, liabilityData]: any = await Promise.all([
      getSalaryPaymentSuggestions(),
      getPayrollLiabilitySuggestions(),
    ])
    paymentSuggestions.value = salaryData.suggestions || []
    liabilitySuggestions.value = liabilityData.suggestions || []
  } catch {
    paymentSuggestions.value = []
    liabilitySuggestions.value = []
  }
}

function onSheetUpdated(data: SalarySheet) {
  sheet.value = data
  records.value = data.records || []
}

async function fetchRdAllocations() {
  if (!selectedMonth.value) return
  try {
    const data: any = await getRdSalaryAllocations(selectedMonth.value)
    rdAllocations.value = data.allocations || []
  } catch {
    // ignore silent refresh failure
  }
}

function openAddEmployee() {
  editingEmployee.value = null
  showEmployee.value = true
}

async function openEditEmployee(emp: Employee) {
  // 列表接口不含 PII，编辑前先取详情；取不到就退回列表行，PII 字段留空且未触碰不会提交。
  let detail = emp
  if (emp.id) {
    try {
      detail = await getEmployee(emp.id)
    } catch {
      detail = emp
    }
  }
  editingEmployee.value = detail
  showEmployee.value = true
}

// 员工变动后，花名册、月度工资表与年终奖草稿一并刷新
async function onEmployeeChanged() {
  await Promise.all([fetchEmployees(), fetchSalarySheet()])
  bonusTabRef.value?.reload?.()
}

function onRatesSaved(rates: PayrollRates, recalculate: boolean) {
  payrollRates.value = rates
  if (recalculate) {
    fetchSalarySheet()
    message.success('比例已保存，本月草稿工资表已按新比例重算')
  } else {
    message.success('比例已保存，下次新建工资表时生效')
  }
}

function onTaxApply(taxDue: number) {
  const row = taxTarget.value
  if (!row) return
  // 回填到列表中对应的行；子组件监听 records 变化会重建本地副本，所以直接改源数据
  const source = records.value.find((r) => r.id === row.id)
  if (source) {
    source.personal_tax = taxDue
    const gross = Number(source.base_salary || 0) + Number(source.bonus || 0)
      + Number(source.allowance || 0) - Number(source.deduction || 0)
    source.net_salary = Math.round((gross - Number(source.personal_social_security || 0) - taxDue) * 100) / 100
    records.value = [...records.value]
  }
  sheetTabRef.value?.triggerAutoSave?.()
  message.success(`已更新本期应扣个税 ${formatMoney(taxDue)}`)
}

watch(selectedMonth, () => {
  fetchSalarySheet()
  fetchPaymentSuggestions()
})

// 支持按月深链（如结账向导「去修改」入口带 ?month=YYYY-MM）。
// 页签被 KeepAlive 缓存后再进入不会重跑 onMounted，所以 query 变化也要跟。
function applyMonthQuery(): boolean {
  const value = route.query.month
  if (typeof value === 'string' && /^\d{4}-(0[1-9]|1[0-2])$/.test(value) && value !== selectedMonth.value) {
    // 启用月之前的工资表不在本账套范围内，深链也不跳过去
    if (bookStartMonth.value && value < bookStartMonth.value) return false
    selectedMonth.value = value
    return true
  }
  return false
}
watch(() => route.query.month, applyMonthQuery)

// 登录态异步恢复后才能拿到启用日期：拿到后把越界的月份拉回启用月
watch(bookStartMonth, (start) => {
  if (start && selectedMonth.value < start) selectedMonth.value = start
}, { immediate: true })

function applyTabQuery(): void {
  const tab = route.query.tab
  if (tab === 'sheet' || tab === 'annual-bonus' || tab === 'roster' || tab === 'shareholders') {
    activeTab.value = tab
  }
}
watch(() => route.query.tab, applyTabQuery, { immediate: true })

watch(activeTab, (tab) => {
  if (tab === 'roster') fetchEmployees()
  else if (tab === 'sheet') fetchSalarySheet()
})

onMounted(() => {
  applyTabQuery()
  // 深链改了月份时由 selectedMonth 的 watch 负责加载，避免重复请求
  if (!applyMonthQuery()) {
    fetchSalarySheet()
    fetchPaymentSuggestions()
  }
})

// 从别的标签切回来时静默重拉，避免对着旧数字干活
usePageRefresh(() => Promise.all([fetchSalarySheet(), fetchPaymentSuggestions(), bonusTabRef.value?.reload?.()]))
</script>

<template>
  <div class="salary-page">
    <div v-if="returnTarget" class="closing-return-bar">
      <div class="closing-return-info">
        <i class="ri-calendar-check-line" aria-hidden="true" />
        <span>当前从月度结账进入，调整并确认工资表后可一键返回继续结账</span>
      </div>
      <NButton size="small" type="primary" secondary @click="handleReturn">
        <template #icon><i class="ri-arrow-left-line" /></template>
        {{ returnLabel }}
      </NButton>
    </div>
    <div class="page-header">
      <div class="header-left">
        <h2>{{ viewStore.isBoss ? '工资薪金' : '薪酬与社保管理' }}</h2>
        <p class="subtitle">
          {{ viewStore.isBoss ? '核对每月员工工资与社保个税，确认后自动入账' : '管理在职员工花名册，按月核算工资、社保公积金及个税并自动生成记账凭证' }}
        </p>
      </div>
      <div class="header-actions">
        <NButton size="small" secondary @click="showRates = true">
          <template #icon><i class="ri-percent-line" /></template>
          {{ viewStore.isBoss ? '社保比例' : '社保公积金比例' }}{{ ratesButtonSuffix }}
        </NButton>
        <NButton size="small" secondary @click="showDept = true">
          <template #icon><i class="ri-team-line" /></template>部门设置
        </NButton>
      </div>
    </div>

    <div class="tabs-toolbar">
      <NTabs v-model:value="activeTab" type="segment" class="salary-tabs">
        <NTab name="sheet">月度工资表</NTab>
        <NTab name="roster">员工花名册 · {{ employees.length }}</NTab>
        <NTab name="shareholders">{{ entityTerms.ownerRole }}</NTab>
        <NTab name="annual-bonus">年终奖</NTab>
      </NTabs>
    </div>

    <NSpin :show="loading">
      <SalarySheetTab
        v-show="activeTab === 'sheet'"
        ref="sheetTabRef"
        v-model:selected-month="selectedMonth"
        :min-month="bookStartMonth"
        :sheet="sheet"
        :records="records"
        :employees="employees"
        :departments="departments"
        :rd-projects="rdProjects"
        :rd-allocations="rdAllocations"
        :payment-suggestions="paymentSuggestions"
        :liability-suggestions="liabilitySuggestions"
        :payroll-rates="payrollRates"
        :housing-fund="housingFund"
        @sheet-updated="onSheetUpdated"
        @reload-suggestions="fetchPaymentSuggestions"
        @reload-rd="fetchRdAllocations"
        @open-rd="(row) => { rdTarget = row; showRd = true }"
        @open-tax="(row) => { taxTarget = row; showTax = true }"
        @goto-roster="activeTab = 'roster'"
        @add-employee="openAddEmployee"
        @open-rates="showRates = true"
      />
      <EmployeeRosterTab
        v-show="activeTab === 'roster'"
        :employees="employees"
        :departments="departments"
        :can-import="authStore.canPost"
        :selected-month="selectedMonth"
        @add="openAddEmployee"
        @edit="openEditEmployee"
        @import="showEmployeeImport = true"
        @archived="onEmployeeChanged"
      />
      <ShareholderTab
        ref="shareholderTabRef"
        v-show="activeTab === 'shareholders'"
        :employee-names="employees.filter((e: any) => Number(e.is_active ?? 1) === 1).map((e: any) => e.name)"
        @changed="onEmployeeChanged"
      />
      <AnnualBonusTab
        v-show="activeTab === 'annual-bonus'"
        ref="bonusTabRef"
        :employees="employees"
        :departments="departments"
        :min-month="bookStartMonth"
        @goto-roster="activeTab = 'roster'"
        @add-employee="openAddEmployee"
      />
    </NSpin>

    <EmployeeImportDrawer
      v-model:show="showEmployeeImport"
      @imported="onEmployeeChanged"
    />
    <EmployeeModal
      v-model:show="showEmployee"
      :employee="editingEmployee"
      :department-options="departmentOptions"
      :selected-month="selectedMonth"
      :is-draft-sheet="sheet?.status === 'draft'"
      :sheet-status="sheet?.status ?? null"
      :payroll-rates="payrollRates"
      @saved="onEmployeeChanged"
      @open-rates="showRates = true"
    />
    <DepartmentModal v-model:show="showDept" :departments="departments" @updated="(d) => (departments = d)" />
    <PayrollRatesModal v-model:show="showRates" :selected-month="selectedMonth" :payroll-rates="payrollRates" @saved="onRatesSaved" />
    <TaxCalcModal
      v-model:show="showTax"
      :target="taxTarget"
      :selected-month="selectedMonth"
      :initial-special-additional="taxInitialSpecial"
      :readonly="sheet?.status !== 'draft'"
      @apply="onTaxApply"
    />
    <RdAllocationModal v-model:show="showRd" :employee="rdTarget" :selected-month="selectedMonth" :projects="rdProjects" :allocations="rdAllocations" @saved="(a) => (rdAllocations = a)" />
  </div>
</template>

<style scoped>
.salary-page {
  max-width: var(--page-width);
  margin: 0 auto;
  padding: 16px 0 88px;
  width: 100%;
  box-sizing: border-box;
}
.closing-return-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 8px 14px;
  margin-bottom: 12px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-blue-soft);
  border: 1px solid var(--solo-border);
}
.closing-return-info {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--solo-text-primary);
}
.closing-return-info i {
  color: var(--solo-primary);
  font-size: 16px;
}
.page-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 16px;
}
.header-left {
  flex: 1;
  min-width: 0;
}
.header-left h2 {
  margin: 0;
  font-size: 22px;
  font-weight: 650;
  line-height: 1.3;
  color: var(--solo-text-primary);
}
.subtitle {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--solo-text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
  white-space: nowrap;
}

.tabs-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 14px;
  flex-wrap: wrap;
}
.salary-tabs {
  max-width: 460px;
}

@media (max-width: 768px) {
  .page-header {
    flex-direction: column;
    align-items: stretch;
    gap: 12px;
  }
  .header-actions {
    justify-content: flex-start;
  }
}
</style>
