<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { ref, watch, computed } from 'vue'
import {
  NModal, NForm, NFormItem, NInput, NSelect, NDatePicker,
  NSwitch, NInputNumber, NSpace, NButton, useMessage,
} from 'naive-ui'
import { addEmployee, updateEmployee } from '@/api/salary'
import type { Employee, PayrollRates } from '@/api/salary'
import { formatMoney } from '@/utils/format'
import { computeEmployeeCostPreview, formatPayrollRatesBrief } from '@/utils/salaryPreview'

const props = defineProps<{
  show: boolean
  employee: Employee | null
  departmentOptions: Array<{ label: string; value: string }>
  selectedMonth?: string
  isDraftSheet?: boolean
  /** 选中月份工资表状态；null/undefined 表示该月尚未创建工资表 */
  sheetStatus?: string | null
  payrollRates?: PayrollRates | null
}>()

const emit = defineEmits<{
  (e: 'update:show', value: boolean): void
  (e: 'saved'): void
  (e: 'open-rates'): void
}>()

const message = useMessage()
const saving = ref(false)

const isEditing = computed(() => Boolean(props.employee?.id))
const ssBaseTouched = ref(false)
const syncDraftRecalc = ref(true)

const form = ref({
  name: '',
  department: '行政部',
  base_salary: 6000,
  social_security_base: 6000,
  housing_fund_base: null as number | null,
  is_owner: false,
  hire_date: null as string | null,
  special_additional_deduction: 0,
  id_card_no: '',
  bank_account_no: '',
})

// 编辑时只在用户实际改过 PII 后才提交，避免详情加载失败/脱敏场景把原值覆盖成空。
const idCardTouched = ref(false)
const bankAccountTouched = ref(false)

const costPreview = computed(() => {
  const r = props.payrollRates?.rates
  if (!r) return null
  return computeEmployeeCostPreview({
    baseSalary: Number(form.value.base_salary || 0),
    ssBase: Number(form.value.social_security_base || 0),
    hfBase: form.value.housing_fund_base,
    rates: r,
  })
})

const ratesBrief = computed(() => formatPayrollRatesBrief(props.payrollRates?.rates))
const hasNonZeroContributionBase = computed(() => {
  const ssBase = Number(form.value.social_security_base || 0)
  const hfBase = form.value.housing_fund_base != null
    ? Number(form.value.housing_fund_base || 0)
    : ssBase
  return ssBase > 0 || hfBase > 0
})
const showDefaultRatesNotice = computed(
  () => Boolean(props.payrollRates && !props.payrollRates.isCustomized && hasNonZeroContributionBase.value),
)

watch(() => props.show, (visible) => {
  if (visible) {
    syncDraftRecalc.value = true
    idCardTouched.value = false
    bankAccountTouched.value = false
    if (props.employee) {
      ssBaseTouched.value = true
      form.value = {
        name: props.employee.name,
        department: props.employee.department,
        base_salary: Number(props.employee.base_salary || 0),
        social_security_base: Number(props.employee.social_security_base || 0),
        housing_fund_base: props.employee.housing_fund_base != null
          ? Number(props.employee.housing_fund_base)
          : null,
        is_owner: Boolean(props.employee.is_owner),
        hire_date: props.employee.hire_date || null,
        special_additional_deduction: Number(props.employee.special_additional_deduction || 0),
        id_card_no: props.employee.id_card_no || '',
        bank_account_no: props.employee.bank_account_no || '',
      }
    } else {
      ssBaseTouched.value = false
      form.value = {
        name: '',
        department: props.departmentOptions[0]?.value || '行政部',
        base_salary: 6000,
        social_security_base: 6000,
        housing_fund_base: null,
        is_owner: false,
        hire_date: null,
        special_additional_deduction: 0,
        id_card_no: '',
        bank_account_no: '',
      }
    }
  }
})

function onBaseSalaryChange(val: number | null) {
  const next = Number(val || 0)
  form.value.base_salary = next
  if (!ssBaseTouched.value) {
    form.value.social_security_base = next
  }
}

function setSsPreset(val: number) {
  ssBaseTouched.value = true
  form.value.social_security_base = val
}

function setHfPreset(val: number | null) {
  form.value.housing_fund_base = val
}

function closeModal() {
  emit('update:show', false)
}

async function handleSave() {
  if (!form.value.name.trim()) {
    message.warning('请输入员工姓名')
    return
  }
  saving.value = true
  try {
    const { id_card_no, bank_account_no, ...baseForm } = form.value
    const payload = {
      ...baseForm,
      hire_date: form.value.hire_date || null,
    } as Employee
    // 编辑时未触碰的 PII 字段不提交，保留服务端原值；清空后提交 null 才是显式清除。
    if (!isEditing.value || idCardTouched.value) {
      payload.id_card_no = id_card_no.trim() || null
    }
    if (!isEditing.value || bankAccountTouched.value) {
      payload.bank_account_no = bank_account_no.trim() || null
    }
    const syncDraft = Boolean(props.isDraftSheet && props.selectedMonth && syncDraftRecalc.value)
    const syncOpts = props.isDraftSheet && props.selectedMonth
      ? { month: props.selectedMonth, recalculate: syncDraftRecalc.value }
      : undefined
    if (isEditing.value && props.employee?.id) {
      await updateEmployee(props.employee.id, payload, syncOpts)
      message.success(
        syncDraft
          ? `员工信息已更新，已同步到 ${props.selectedMonth} 草稿工资表`
          : '员工信息已更新',
      )
    } else {
      await addEmployee(payload, syncOpts)
      message.success(
        syncDraft
          ? `新增员工成功，已同步到 ${props.selectedMonth} 草稿工资表`
          : '新增员工成功',
      )
    }
    emit('saved')
    closeModal()
  } catch (error: any) {
    message.error(error.response?.data?.detail || '保存员工失败')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <NModal
    :show="show"
    preset="card"
    :title="isEditing ? '编辑员工信息' : '录入新员工'"
    style="width: min(680px, 94vw); border-radius: var(--solo-radius-lg)"
    @update:show="closeModal"
  >
    <div v-if="showDefaultRatesNotice" class="default-rates-notice">
      <div class="default-rates-copy">
        <div class="default-rates-head">
          <i class="ri-information-line" aria-hidden="true" />
          <strong>当前使用系统默认社保/公积金比例</strong>
        </div>
        <div class="default-rates-brief">{{ ratesBrief }}</div>
        <div class="default-rates-tip">
          不同地区、公司公积金比例（如 5%–12%）差异较大，建议对照历史申报表或银行扣款回单核对。
        </div>
      </div>
      <NButton size="tiny" type="primary" secondary @click="emit('open-rates')">
        调整比例
      </NButton>
    </div>

    <NForm label-placement="top" style="margin-top: 10px">
      <div class="emp-form-grid">
        <NFormItem label="员工姓名">
          <NInput v-model:value="form.name" placeholder="请输入员工姓名" />
        </NFormItem>
        <NFormItem
          label="所属部门"
          feedback="可直接输入新部门名（如 总经办）后回车，保存时自动加入部门列表"
          feedback-style="font-size: 11.5px; opacity: 0.68; line-height: 1.45;"
        >
          <NSelect
            v-model:value="form.department"
            :options="departmentOptions"
            filterable
            tag
            placeholder="选择或直接输入部门名"
            :consistent-menu-width="false"
          />
        </NFormItem>
        <NFormItem
          label="入职日期"
          feedback="影响个税累计减除费用的起算月份；不填按首个工资月计算"
          feedback-style="font-size: 11.5px; opacity: 0.68; line-height: 1.45;"
        >
          <NDatePicker
            v-model:formatted-value="form.hire_date"
            value-format="yyyy-MM-dd"
            type="date"
            fast-month-select
            clearable
            size="medium"
            style="width: 100%"
            placeholder="不填则默认当月在职"
          />
        </NFormItem>
        <NFormItem label="基本工资">
          <NInputNumber
            :value="form.base_salary"
            :min="0"
            :precision="2"
            :step="500"
            style="width: 100%"
            @update:value="onBaseSalaryChange"
          >
            <template #prefix>¥</template>
          </NInputNumber>
        </NFormItem>
        <NFormItem label="社保基数">
          <div class="ss-field-wrap">
            <NInputNumber
              v-model:value="form.social_security_base"
              :min="0"
              :precision="2"
              :step="500"
              style="width: 100%"
              @update:value="ssBaseTouched = true"
            >
              <template #prefix>¥</template>
            </NInputNumber>
            <div class="ss-presets">
              <button type="button" class="preset-chip" :class="{ active: form.social_security_base === form.base_salary }" @click="setSsPreset(form.base_salary)">按全额工资</button>
              <button type="button" class="preset-chip" :class="{ active: form.social_security_base === 0 }" @click="setSsPreset(0)">不交社保 (0)</button>
            </div>
            <p class="ss-hint">最低缴费基数各地不同，按当地社保局公布的标准填写。</p>
          </div>
        </NFormItem>
        <NFormItem label="公积金基数">
          <div class="ss-field-wrap">
            <NInputNumber
              v-model:value="form.housing_fund_base"
              :min="0"
              :precision="2"
              :step="500"
              clearable
              style="width: 100%"
              :placeholder="`留空则同社保基数（¥${formatMoney(form.social_security_base)}）`"
            >
              <template #prefix>¥</template>
            </NInputNumber>
            <div class="ss-presets">
              <button type="button" class="preset-chip" :class="{ active: form.housing_fund_base === null }" @click="setHfPreset(null)">同社保基数</button>
              <button type="button" class="preset-chip" :class="{ active: form.housing_fund_base === form.base_salary }" @click="setHfPreset(form.base_salary)">按全额工资</button>
              <button type="button" class="preset-chip" :class="{ active: form.housing_fund_base === 0 }" @click="setHfPreset(0)">不交公积金 (0)</button>
            </div>
            <p class="ss-hint">公积金下限通常按当地最低工资标准，可与社保基数不同；留空默认跟随社保基数。</p>
          </div>
        </NFormItem>
        <NFormItem
          label="专项附加扣除（元/月）"
          feedback="员工在「个人所得税 App」填报的子女教育、房贷/房租、赡养老人等月度合计，用于估算个税；没有留 0，申报以税务系统为准。"
          feedback-style="font-size: 11.5px; opacity: 0.68; line-height: 1.45;"
        >
          <NInputNumber
            v-model:value="form.special_additional_deduction"
            :min="0"
            :precision="2"
            :step="500"
            style="width: 100%"
          >
            <template #prefix>¥</template>
          </NInputNumber>
        </NFormItem>
        <NFormItem
          label="身份证号（选填）"
          feedback="仅用于批次导入判重与档案核对；列表页不展示，只有本编辑页可见。"
          feedback-style="font-size: 11.5px; opacity: 0.68; line-height: 1.45;"
        >
          <NInput
            v-model:value="form.id_card_no"
            :maxlength="18"
            clearable
            placeholder="18 位身份证号，可留空"
            @update:value="idCardTouched = true"
          />
        </NFormItem>
        <NFormItem
          label="银行卡号（选填）"
          feedback="工资代发卡号，可留空；列表页不展示，仅编辑页可见。"
          feedback-style="font-size: 11.5px; opacity: 0.68; line-height: 1.45;"
        >
          <NInput
            v-model:value="form.bank_account_no"
            :maxlength="30"
            clearable
            placeholder="工资卡号，支持空格分隔"
            @update:value="bankAccountTouched = true"
          />
        </NFormItem>
        <NFormItem label="是否是老板">
          <div class="owner-flag-card">
            <NSwitch v-model:value="form.is_owner" size="small" />
            <span class="owner-flag-hint">
              个体户/个独业主本人的工资不得税前扣除，汇算清缴时自动调增；
              垫付往来识别的老板在「股东」页维护
            </span>
          </div>
        </NFormItem>
      </div>

      <div v-if="isDraftSheet && selectedMonth" class="draft-sync-row">
        <NSwitch v-model:value="syncDraftRecalc" size="small" />
        <span class="draft-sync-hint">
          {{ isEditing ? '保存后同步更新' : '保存后同步加入' }} {{ selectedMonth }} 草稿工资表（基本工资、社保公积金与个税）
        </span>
      </div>
      <div v-else-if="selectedMonth && sheetStatus" class="draft-sync-row draft-sync-locked">
        <i class="ri-lock-line" />
        <span class="draft-sync-hint">
          {{ selectedMonth }} 工资表已计提或已发放，花名册变更不会改动该月；未计提月份可在工资表点「按花名册刷新」同步。
        </span>
      </div>
      <div v-else-if="selectedMonth" class="draft-sync-row draft-sync-locked">
        <i class="ri-information-line" />
        <span class="draft-sync-hint">
          {{ selectedMonth }} 尚未创建工资表，保存的员工会在创建该月工资表时按花名册带入。
        </span>
      </div>

      <div v-if="costPreview" class="cost-preview-bar">
        <div class="cost-preview-head">
          <span>按当前比例预估（可直接核对申报表/银行回单）</span>
          <button type="button" class="cost-rates-link" @click="emit('open-rates')">
            比例不对？去调整
          </button>
        </div>
        <div class="cost-preview-grid">
          <div class="cost-preview-item">
            <span class="cost-item-label">社保合计（企+个）</span>
            <strong class="cost-item-val">{{ formatMoney(costPreview.socialTotal) }}</strong>
            <span v-if="costPreview.socialTotal > 0" class="cost-item-sub">
              单位 {{ formatMoney(costPreview.companySocial) }} + 个人 {{ formatMoney(costPreview.personalSocial) }}
            </span>
          </div>
          <div class="cost-preview-item">
            <span class="cost-item-label">公积金合计（企+个）</span>
            <strong class="cost-item-val">{{ formatMoney(costPreview.housingTotal) }}</strong>
            <span v-if="costPreview.housingTotal > 0" class="cost-item-sub">
              单位 {{ formatMoney(costPreview.companyHousing) }} + 个人 {{ formatMoney(costPreview.personalHousing) }}
            </span>
          </div>
        </div>
        <div class="cost-preview-summary">
          个人代扣五险一金 {{ formatMoney(costPreview.personalTotal) }} · 税前实发 {{ formatMoney(costPreview.preTaxNet) }} · 企业总成本 {{ formatMoney(costPreview.totalCost) }}
        </div>
      </div>
    </NForm>
    <template #footer>
      <NSpace justify="end">
        <NButton @click="closeModal">取消</NButton>
        <NButton type="primary" :loading="saving" @click="handleSave">保存</NButton>
      </NSpace>
    </template>
  </NModal>
</template>

<style scoped>
.ss-field-wrap {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.ss-presets {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.preset-chip {
  border: 1px solid var(--solo-border-light);
  background: var(--solo-bg-card);
  color: var(--solo-text-secondary);
  border-radius: 999px;
  padding: 2px 10px;
  font-size: 11.5px;
  cursor: pointer;
  transition: all 0.15s ease;
}
.preset-chip:hover {
  border-color: var(--solo-primary);
  color: var(--solo-primary);
}
.preset-chip.active {
  background: var(--solo-bg-blue-soft);
  border-color: var(--solo-primary);
  color: var(--solo-primary);
  font-weight: 600;
}
.ss-hint {
  margin: 0;
  font-size: 11px;
  line-height: 1.45;
  color: var(--solo-text-muted);
}
.emp-form-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  column-gap: 16px;
  row-gap: 2px;
  align-items: start;
}
.owner-flag-card {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 34px;
  padding: 6px 10px;
  border-radius: var(--solo-radius-sm);
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border-light);
}
.owner-flag-hint {
  font-size: 11.5px;
  color: var(--solo-text-secondary);
  line-height: 1.4;
}
@media (max-width: 640px) {
  .emp-form-grid {
    grid-template-columns: minmax(0, 1fr);
    row-gap: 0;
  }
}
.cost-preview-bar {
  margin-bottom: 10px;
  padding: 10px 12px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-blue-soft);
  color: var(--solo-text-primary);
  font-size: 12px;
  line-height: 1.45;
  font-variant-numeric: tabular-nums;
}
.cost-preview-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
  font-size: 11.5px;
  color: var(--solo-text-secondary);
}
.cost-rates-link {
  border: none;
  background: transparent;
  padding: 0;
  color: var(--solo-primary);
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
}
.cost-rates-link:hover {
  text-decoration: underline;
}
.cost-preview-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  margin-bottom: 8px;
}
.cost-preview-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 6px 8px;
  border-radius: var(--solo-radius-sm);
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border-light);
}
.cost-item-label {
  font-size: 11px;
  color: var(--solo-text-muted);
}
.cost-item-val {
  font-size: 13.5px;
  font-weight: 650;
  color: var(--solo-text-primary);
}
.cost-item-sub {
  font-size: 11px;
  color: var(--solo-text-secondary);
}
.cost-preview-summary {
  padding-top: 6px;
  border-top: 1px solid var(--solo-border-light);
  font-size: 11.5px;
  color: var(--solo-text-secondary);
}
.default-rates-notice {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px;
  margin-bottom: 8px;
  border-radius: var(--solo-radius);
  border: 1px solid var(--solo-border);
  border-left: 3px solid var(--solo-warning);
  background: var(--solo-warning-bg);
}
.default-rates-copy {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}
.default-rates-head {
  display: flex;
  align-items: center;
  gap: 5px;
  font-size: 12.5px;
  color: var(--solo-text-primary);
}
.default-rates-head i {
  color: var(--solo-warning);
  font-size: 14px;
}
.default-rates-brief {
  font-size: 12px;
  font-weight: 600;
  color: var(--solo-text-primary);
  font-variant-numeric: tabular-nums;
}
.default-rates-tip {
  font-size: 11.5px;
  line-height: 1.45;
  color: var(--solo-text-secondary);
}
.draft-sync-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
  padding: 8px 10px;
  background: var(--solo-bg-soft);
  border-radius: var(--solo-radius-sm);
}
.draft-sync-locked {
  color: var(--solo-text-muted);
  border: 1px dashed var(--solo-border-light);
  background: transparent;
}
.draft-sync-locked i { color: var(--solo-text-muted); }
.draft-sync-hint {
  font-size: 12px;
  color: var(--solo-text-secondary);
  line-height: 1.4;
}
</style>
