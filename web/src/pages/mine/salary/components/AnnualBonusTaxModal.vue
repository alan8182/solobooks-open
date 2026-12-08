<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  NButton, NInputNumber, NModal, NSpace, NSpin, NTag, useMessage,
} from 'naive-ui'
import {
  previewAnnualBonusTax,
  type AnnualBonusRecord,
  type AnnualBonusTaxMode,
  type AnnualBonusTaxPreview,
} from '@/api/annual-bonus'
import { formatMoney } from '@/utils/format'

const props = defineProps<{
  show: boolean
  target: AnnualBonusRecord | null
  sheetId: string
  fiscalYear: number
  accrualMonth: string
  readonly?: boolean
}>()

const emit = defineEmits<{
  (e: 'update:show', value: boolean): void
  (e: 'apply', payload: {
    bonusAmount: number
    taxMode: AnnualBonusTaxMode
    personalTax: number
    taxOverridden: boolean
  }): void
}>()

const message = useMessage()
const loading = ref(false)
const preview = ref<AnnualBonusTaxPreview | null>(null)
const workingBonus = ref(0)
const selectedMode = ref<AnnualBonusTaxMode>('separate')
const manualTax = ref(0)
const isManualOverride = ref(false)

const autoTaxForSelectedMode = computed(() => {
  if (!preview.value) return 0
  return selectedMode.value === 'separate'
    ? Number(preview.value.separate.tax || 0)
    : Number(preview.value.combined.tax || 0)
})

const effectiveTax = computed(() =>
  isManualOverride.value ? manualTax.value : autoTaxForSelectedMode.value,
)

const effectiveNet = computed(() =>
  Math.max(Math.round((workingBonus.value - effectiveTax.value) * 100) / 100, 0),
)

function ratesPercent(value: number) {
  return `${(value * 100).toFixed(2).replace(/\.?0+$/, '')}%`
}

async function runPreview() {
  const row = props.target
  if (!row) return
  loading.value = true
  try {
    const data = await previewAnnualBonusTax({
      employeeId: row.employee_id,
      fiscalYear: props.fiscalYear,
      accrualMonth: props.accrualMonth,
      bonusAmount: workingBonus.value,
      excludeSheetId: props.sheetId,
    })
    preview.value = data
    if (!isManualOverride.value) {
      if (data.separateAlreadyUsed && selectedMode.value === 'separate') {
        selectedMode.value = 'combined'
      }
      manualTax.value = selectedMode.value === 'separate'
        ? Number(data.separate.tax || 0)
        : Number(data.combined.tax || 0)
    }
  } catch (error: any) {
    preview.value = null
    message.error(error?.response?.data?.detail || '年终奖个税试算失败')
  } finally {
    loading.value = false
  }
}

watch(() => props.show, (visible) => {
  if (visible && props.target) {
    workingBonus.value = Number(props.target.bonus_amount || 0)
    selectedMode.value = props.target.tax_mode || 'separate'
    isManualOverride.value = Boolean(props.target.tax_overridden)
    manualTax.value = Number(props.target.personal_tax || 0)
    preview.value = null
    runPreview()
  }
})

function selectMode(mode: AnnualBonusTaxMode) {
  if (props.readonly) return
  if (mode === 'separate' && preview.value?.separateAlreadyUsed) {
    message.warning('该员工本年度已在其他年终奖批次使用过单独计税（每人每年仅限一次）')
    return
  }
  selectedMode.value = mode
  isManualOverride.value = false
  manualTax.value = autoTaxForSelectedMode.value
}

function applySafeTarget(safeTarget: string) {
  if (props.readonly) return
  workingBonus.value = Number(safeTarget || 0)
  selectedMode.value = 'separate'
  isManualOverride.value = false
  runPreview()
}

function onManualTaxChange(val: number | null) {
  manualTax.value = Math.max(Number(val || 0), 0)
  isManualOverride.value = true
}

function resetManualOverride() {
  isManualOverride.value = false
  manualTax.value = autoTaxForSelectedMode.value
}

function handleApply() {
  if (props.readonly) return
  const clampedTax = Math.min(Math.max(Number(effectiveTax.value || 0), 0), workingBonus.value)
  emit('apply', {
    bonusAmount: workingBonus.value,
    taxMode: selectedMode.value,
    personalTax: clampedTax,
    taxOverridden: isManualOverride.value,
  })
  emit('update:show', false)
}
</script>

<template>
  <NModal
    :show="show"
    preset="card"
    :title="`${target?.employee_name || ''} · ${fiscalYear} 年终奖个税比优与微调`"
    style="width: min(680px, 94vw); border-radius: var(--solo-radius-lg)"
    @update:show="(v) => emit('update:show', v)"
  >
    <p v-if="readonly" class="readonly-banner">
      <i class="ri-lock-line" />
      当前年终奖批次已锁定，仅支持查看个税测算口径
    </p>
    <p class="modal-hint">
      对比「全年一次性奖金单独计税（÷12 查月度税率表）」与「并入当年综合所得」两套口径，自动标出更省税方式；若与个税扣缴端有尾差，可直接手工填入实际应扣税额。
    </p>

    <div class="bonus-amount-bar">
      <span class="bar-label">税前年终奖金额</span>
      <strong class="bar-value">{{ formatMoney(workingBonus) }}</strong>
      <span class="bar-sub">计提归属：{{ accrualMonth }}</span>
    </div>

    <NSpin :show="loading">
      <div v-if="preview" class="preview-body">
        <div v-if="preview.ownerIitExempt" class="owner-exempt-banner">
          <i class="ri-information-line" />
          <span>{{ preview.ownerIitNotice }}</span>
        </div>
        <div v-if="preview.separate.blindSpot && !preview.ownerIitExempt" class="blind-spot-banner">
          <div class="blind-spot-copy">
            <i class="ri-alarm-warning-line" />
            <span>
              当前金额处于单独计税<strong>跳档盲区</strong>：调整为
              <strong>{{ formatMoney(Number(preview.separate.blindSpot.safeTarget)) }}</strong>，
              员工税后反而多到手 <strong>{{ formatMoney(Number(preview.separate.blindSpot.extraNetGain)) }}</strong>
              （公司少发 {{ formatMoney(Number(preview.separate.blindSpot.companySaving)) }}）。
            </span>
          </div>
          <NButton
            v-if="!readonly"
            size="tiny"
            type="warning"
            secondary
            @click="applySafeTarget(preview.separate.blindSpot.safeTarget)"
          >
            调为 {{ formatMoney(Number(preview.separate.blindSpot.safeTarget)) }}
          </NButton>
        </div>

        <div v-if="preview.separateAlreadyUsed" class="used-warn">
          <i class="ri-information-line" />
          该员工 {{ fiscalYear }} 年度已在其他已确认批次使用过「单独计税」（每人每年限用一次），本批建议选择「并入综合所得」。
        </div>

        <div class="compare-grid">
          <button
            type="button"
            class="compare-card"
            :class="{
              'is-active': selectedMode === 'separate',
              'is-disabled': preview.separateAlreadyUsed,
            }"
            @click="selectMode('separate')"
          >
            <div class="card-top">
              <span class="card-title">单独计税（÷12 算档）</span>
              <NTag
                v-if="preview.recommendedMode === 'separate' && !preview.separateAlreadyUsed"
                size="tiny"
                type="success"
                :bordered="false"
              >
                更省税{{ Number(preview.taxSaving) > 0 ? ` · 省 ${formatMoney(Number(preview.taxSaving))}` : '' }}
              </NTag>
              <NTag v-else-if="preview.separateAlreadyUsed" size="tiny" type="default" :bordered="false">
                本年已用完
              </NTag>
            </div>
            <div class="card-row">
              <span>适用税率 / 速算扣除</span>
              <strong>{{ ratesPercent(Number(preview.separate.rate)) }} / {{ formatMoney(Number(preview.separate.quickDeduction)) }}</strong>
            </div>
            <div class="card-row">
              <span>单独计税个税</span>
              <strong class="tax-num">{{ formatMoney(Number(preview.separate.tax)) }}</strong>
            </div>
            <div class="card-row net">
              <span>税后到手</span>
              <strong>{{ formatMoney(Number(preview.separate.net)) }}</strong>
            </div>
          </button>

          <button
            type="button"
            class="compare-card"
            :class="{ 'is-active': selectedMode === 'combined' }"
            @click="selectMode('combined')"
          >
            <div class="card-top">
              <span class="card-title">并入当年综合所得</span>
              <NTag
                v-if="preview.recommendedMode === 'combined'"
                size="tiny"
                type="success"
                :bordered="false"
              >
                推荐{{ Number(preview.taxSaving) > 0 ? ` · 省 ${formatMoney(Number(preview.taxSaving))}` : '' }}
              </NTag>
            </div>
            <div class="card-row">
              <span>当年工资基数（{{ preview.combined.months }} 个月）</span>
              <strong>{{ formatMoney(Number(preview.combined.baseIncome)) }}</strong>
            </div>
            <div class="card-row">
              <span>并入后边际税率 / 新增个税</span>
              <strong class="tax-num">
                {{ ratesPercent(Number(preview.combined.rate)) }} / {{ formatMoney(Number(preview.combined.tax)) }}
              </strong>
            </div>
            <div class="card-row net">
              <span>税后到手</span>
              <strong>{{ formatMoney(Number(preview.combined.net)) }}</strong>
            </div>
          </button>
        </div>

        <p v-if="preview.hireDateMissing" class="hire-warn">
          <i class="ri-error-warning-line" />
          员工未设置入职日期，并入综合所得的减除费用按 {{ preview.combined.startMonth }} 起算（{{ preview.combined.months }} 个月）。
        </p>

        <div class="override-box">
          <div class="override-head">
            <div>
              <div class="override-title">
                最终代扣个税
                <NTag v-if="isManualOverride" size="tiny" type="warning" :bordered="false">手工调整</NTag>
                <NTag v-else size="tiny" type="info" :bordered="false">自动试算</NTag>
              </div>
              <div class="override-sub">
                以自然人电子税务局（扣缴端）实际申报税额为准；手工修改后不会被自动重算覆盖。
              </div>
            </div>
            <NButton
              v-if="!readonly && isManualOverride"
              text
              size="tiny"
              type="primary"
              @click="resetManualOverride"
            >
              恢复自动试算（{{ formatMoney(autoTaxForSelectedMode) }}）
            </NButton>
          </div>
          <div class="override-controls">
            <div class="override-field">
              <span class="override-label">代扣个税</span>
              <span v-if="readonly" class="override-static">{{ formatMoney(effectiveTax) }}</span>
              <NInputNumber
                v-else
                :value="effectiveTax"
                :min="0"
                :max="workingBonus"
                :precision="2"
                :show-button="false"
                size="small"
                style="width: 170px"
                @update:value="onManualTaxChange"
              >
                <template #prefix>¥</template>
              </NInputNumber>
            </div>
            <div class="override-net">
              <span>实发到手：</span>
              <strong>{{ formatMoney(effectiveNet) }}</strong>
            </div>
          </div>
        </div>
      </div>
      <p v-else-if="!loading" class="modal-hint muted">暂无法获取试算结果，请检查员工信息。</p>
    </NSpin>

    <template #footer>
      <NSpace justify="end">
        <NButton @click="emit('update:show', false)">关闭</NButton>
        <NButton v-if="!readonly" type="primary" :disabled="!preview" @click="handleApply">
          应用到年终奖明细
        </NButton>
      </NSpace>
    </template>
  </NModal>
</template>

<style scoped>
.readonly-banner {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 0 0 10px;
  padding: 8px 12px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
  font-size: 12px;
  font-weight: 500;
}
.modal-hint {
  font-size: 12.5px;
  color: var(--solo-text-secondary);
  line-height: 1.5;
  margin: 0;
}
.modal-hint.muted {
  text-align: center;
  padding: 20px 0;
  color: var(--solo-text-muted);
}
.bonus-amount-bar {
  display: flex;
  align-items: baseline;
  gap: 12px;
  margin-top: 12px;
  padding: 10px 14px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-soft);
}
.bar-label {
  font-size: 12.5px;
  color: var(--solo-text-secondary);
}
.bar-value {
  font-size: 18px;
  font-weight: 700;
  color: var(--solo-primary);
  font-variant-numeric: tabular-nums;
}
.bar-sub {
  margin-left: auto;
  font-size: 12px;
  color: var(--solo-text-muted);
}
.preview-body {
  display: flex;
  flex-direction: column;
  gap: 12px;
  margin-top: 12px;
}
.blind-spot-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding: 10px 12px;
  border-radius: var(--solo-radius);
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
  font-size: 12.5px;
  line-height: 1.5;
}
.blind-spot-copy {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  flex: 1;
  min-width: 240px;
}
.owner-exempt-banner {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  padding: 10px 12px;
  border-radius: var(--solo-radius);
  background: var(--solo-primary-soft, rgba(37, 99, 235, 0.08));
  color: var(--solo-primary);
  font-size: 12.5px;
  line-height: 1.5;
}
.used-warn,
.hire-warn {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  margin: 0;
  font-size: 12px;
  color: var(--solo-warning);
  line-height: 1.45;
}
.compare-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
.compare-card {
  text-align: left;
  padding: 12px 14px;
  border-radius: var(--solo-radius);
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-card);
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 7px;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}
.compare-card:hover:not(.is-disabled) {
  border-color: var(--solo-primary);
}
.compare-card.is-active {
  border-color: var(--solo-primary);
  background: var(--solo-bg-blue-soft);
}
.compare-card.is-disabled {
  opacity: 0.65;
  cursor: not-allowed;
}
.card-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.card-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--solo-text-primary);
}
.card-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  color: var(--solo-text-secondary);
}
.card-row strong {
  color: var(--solo-text-primary);
  font-variant-numeric: tabular-nums;
}
.card-row .tax-num {
  color: var(--solo-warning);
}
.card-row.net {
  padding-top: 6px;
  border-top: 1px dashed var(--solo-border-light);
  font-weight: 600;
}
.card-row.net strong {
  color: var(--solo-income);
  font-size: 13.5px;
}
.override-box {
  padding: 12px 14px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border-light);
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.override-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}
.override-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  color: var(--solo-text-primary);
}
.override-sub {
  font-size: 11.5px;
  color: var(--solo-text-muted);
  margin-top: 2px;
}
.override-controls {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.override-field {
  display: flex;
  align-items: center;
  gap: 8px;
}
.override-label {
  font-size: 12.5px;
  color: var(--solo-text-secondary);
}
.override-static {
  font-size: 14px;
  font-weight: 700;
  color: var(--solo-text-primary);
  font-variant-numeric: tabular-nums;
}
.override-net {
  font-size: 13px;
  color: var(--solo-text-secondary);
}
.override-net strong {
  font-size: 15px;
  color: var(--solo-income);
  font-variant-numeric: tabular-nums;
}
@media (max-width: 640px) {
  .compare-grid {
    grid-template-columns: 1fr;
  }
}
</style>
