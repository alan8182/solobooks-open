<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed } from 'vue'
import { SoloMonthPicker } from '@/components/ui'
import {
  assessBookStartMonth,
  currentMonthString,
  describeBookStartMonth,
  formatStartMonth,
  monthFirstDay,
  monthOf,
  monthsBetween,
  type CompanyOnboardingType,
} from '@/utils/companyOnboarding'

const props = withDefaults(
  defineProps<{
    /** 对外仍传完整日期，值始终是该月 1 日（YYYY-MM-01） */
    startDate: string | null
    onboardingType: CompanyOnboardingType
    incorporationDate?: string | null
    disabled?: boolean
    /** Copilot 卡片使用：隐藏大段预览，只保留阻断/警告 */
    compact?: boolean
    size?: 'small' | 'medium' | 'large'
  }>(),
  {
    incorporationDate: null,
    disabled: false,
    compact: false,
    size: 'medium',
  },
)

const emit = defineEmits<{
  'update:startDate': [value: string | null]
  change: [value: string | null]
}>()

const startMonth = computed(() => monthOf(props.startDate))
const currentMonth = computed(() => currentMonthString())
const incorporationMonth = computed(() => monthOf(props.incorporationDate))
const incorporationLabel = computed(() =>
  incorporationMonth.value ? formatStartMonth(incorporationMonth.value) : '',
)
const assessment = computed(() =>
  assessBookStartMonth({
    startDate: props.startDate,
    incorporationDate: props.incorporationDate,
    onboardingType: props.onboardingType,
  }),
)
const previewLines = computed(() =>
  props.compact
    ? []
    : describeBookStartMonth({
        startDate: props.startDate,
        incorporationDate: props.incorporationDate,
        onboardingType: props.onboardingType,
      }),
)
// 老执照的成立月可能早于本月很多年：不提供快捷项，避免把用户引回多年前。
const showIncorporationChip = computed(() => {
  const month = incorporationMonth.value
  if (!month) return false
  const gap = monthsBetween(month, currentMonth.value)
  return gap >= 0 && gap <= 12
})

function isFutureMonth(ts: number): boolean {
  return ts > Date.now()
}

function emitMonth(month: string | null) {
  const next = month ? monthFirstDay(month) : null
  emit('update:startDate', next)
  emit('change', next)
}

function pickIncorporationMonth() {
  if (incorporationMonth.value) emitMonth(incorporationMonth.value)
}
</script>

<template>
  <div class="book-start-field">
    <SoloMonthPicker
      :value="startMonth"
      :size="size"
      :clearable="false"
      :disabled="disabled"
      placeholder="选择开始记账月份（默认本月）"
      :is-date-disabled="isFutureMonth"
      style="width: 100%"
      @update:value="emitMonth"
    />

    <div v-if="showIncorporationChip" class="book-start-chips">
      <button
        type="button"
        class="book-start-chip"
        :class="{ active: startMonth === incorporationMonth }"
        :disabled="disabled"
        @click="pickIncorporationMonth"
      >
        公司成立月 · {{ incorporationLabel }}
      </button>
    </div>

    <div
      v-if="assessment"
      class="book-start-alert"
      :class="assessment.level === 'block' ? 'is-error' : 'is-warn'"
    >
      <i
        :class="assessment.level === 'block' ? 'ri-error-warning-line' : 'ri-alert-line'"
        aria-hidden="true"
      />
      <span>{{ assessment.message }}</span>
    </div>

    <div
      v-if="!compact && previewLines.length && assessment?.level !== 'block'"
      class="book-start-preview"
    >
      <i class="ri-information-line" aria-hidden="true" />
      <div>
        <p v-for="line in previewLines" :key="line">{{ line }}</p>
      </div>
    </div>
  </div>
</template>

<style scoped>
.book-start-field {
  display: flex;
  flex-direction: column;
  gap: 8px;
  width: 100%;
}

.book-start-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.book-start-chip {
  border: 1px solid var(--solo-border);
  border-radius: 999px;
  background: var(--solo-bg-card);
  color: var(--solo-text-secondary);
  padding: 2px 10px;
  font: inherit;
  font-size: 12px;
  line-height: 1.6;
  cursor: pointer;
  transition: border-color 160ms ease-out, color 160ms ease-out, background-color 160ms ease-out;
}

.book-start-chip:hover:not(:disabled) {
  border-color: var(--solo-primary);
  color: var(--solo-primary);
}

.book-start-chip.active {
  border-color: var(--solo-primary);
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
}

.book-start-chip:disabled {
  cursor: not-allowed;
  opacity: 0.6;
}

.book-start-alert {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  padding: 8px 10px;
  border-radius: var(--solo-radius-control);
  font-size: 12.5px;
  line-height: 1.55;
}

.book-start-alert.is-error {
  background: var(--solo-expense-bg);
  color: var(--solo-expense);
}

.book-start-alert.is-warn {
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
}

.book-start-alert i {
  margin-top: 2px;
}

.book-start-preview {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  color: var(--solo-text-muted);
  font-size: 12.5px;
  line-height: 1.6;
}

.book-start-preview i {
  margin-top: 2px;
}

.book-start-preview p {
  margin: 0;
}

.book-start-preview p + p {
  margin-top: 2px;
}
</style>
