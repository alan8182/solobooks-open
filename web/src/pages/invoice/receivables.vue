<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NButton } from 'naive-ui'
import { SoloMonthPicker } from '@/components/ui'
import { usePageRefresh } from '@/composables/usePageRefresh'
import { getCurrentMonth } from '@/utils/format'
import ReceivableWorkbench from './components/ReceivableWorkbench.vue'
import PurchaseInvoiceWorkbench from './components/PurchaseInvoiceWorkbench.vue'

const route = useRoute()
const router = useRouter()

const currentMonth = getCurrentMonth()
const monthFrom = ref<string>(currentMonth)
const monthTo = ref<string>(currentMonth)
const refreshKey = ref(0)
const activeTab = ref<'sales' | 'purchase'>(route.query.tab === 'purchase' ? 'purchase' : 'sales')

watch(
  () => route.query.tab,
  (value) => {
    activeTab.value = value === 'purchase' ? 'purchase' : 'sales'
  },
)

function changeTab(tab: 'sales' | 'purchase') {
  if (activeTab.value === tab) return
  activeTab.value = tab
  void router.replace({ query: { ...route.query, tab } })
}

function getPreviousMonth(ym: string): string {
  const [yStr, mStr] = ym.split('-')
  const year = Number(yStr)
  const month = Number(mStr)
  if (!year || !month) return ym
  if (month === 1) return `${year - 1}-12`
  return `${year}-${String(month - 1).padStart(2, '0')}`
}

function getCurrentQuarterRange(ym: string): [string, string] {
  const [yStr, mStr] = ym.split('-')
  const year = Number(yStr)
  const month = Number(mStr)
  if (!year || !month) return [ym, ym]
  const startMonth = Math.floor((month - 1) / 3) * 3 + 1
  const endMonth = startMonth + 2
  return [
    `${year}-${String(startMonth).padStart(2, '0')}`,
    `${year}-${String(endMonth).padStart(2, '0')}`,
  ]
}

const prevMonth = getPreviousMonth(currentMonth)
const [quarterStart, quarterEnd] = getCurrentQuarterRange(currentMonth)

const activePreset = computed<'thisMonth' | 'lastMonth' | 'thisQuarter' | 'custom'>(() => {
  if (monthFrom.value === currentMonth && monthTo.value === currentMonth) return 'thisMonth'
  if (monthFrom.value === prevMonth && monthTo.value === prevMonth) return 'lastMonth'
  if (monthFrom.value === quarterStart && monthTo.value === quarterEnd) return 'thisQuarter'
  return 'custom'
})

function applyPreset(preset: 'thisMonth' | 'lastMonth' | 'thisQuarter') {
  if (preset === 'thisMonth') {
    monthFrom.value = currentMonth
    monthTo.value = currentMonth
  } else if (preset === 'lastMonth') {
    monthFrom.value = prevMonth
    monthTo.value = prevMonth
  } else {
    monthFrom.value = quarterStart
    monthTo.value = quarterEnd
  }
}

function updateMonthFrom(val: string | null) {
  monthFrom.value = val || ''
}

function updateMonthTo(val: string | null) {
  monthTo.value = val || ''
}

function refreshAll() {
  refreshKey.value += 1
}

usePageRefresh(() => {
  refreshKey.value += 1
})
</script>

<template>
  <div class="report-container workbench-page">
    <div class="report-header">
      <div class="report-header-left">
        <div class="report-title-section">
          <h2>发票工作台</h2>
          <p class="report-subtitle">
            销项核对谁还没开票，进项核对谁还没给票；只维护开票与单据跟踪状态，不替代发票台账的会计处理。
          </p>
        </div>
      </div>
      <div class="report-header-right">
        <NButton secondary @click="router.push('/invoices')">发票台账</NButton>
        <NButton type="primary" @click="router.push('/invoices?import=true')">导入发票</NButton>
      </div>
    </div>

    <div class="workbench-toolbar">
      <div class="workbench-tabs" role="tablist" aria-label="发票工作台视角">
        <button
          type="button"
          role="tab"
          :aria-selected="activeTab === 'sales'"
          class="workbench-tab"
          :class="{ 'is-active': activeTab === 'sales' }"
          @click="changeTab('sales')"
        >
          <span class="tab-label">销项 · 待开票</span>
        </button>
        <button
          type="button"
          role="tab"
          :aria-selected="activeTab === 'purchase'"
          class="workbench-tab"
          :class="{ 'is-active': activeTab === 'purchase' }"
          @click="changeTab('purchase')"
        >
          <span class="tab-label">进项 · 待收票</span>
        </button>
      </div>

      <div class="period-controls">
        <div class="period-presets" role="group" aria-label="快捷期间">
          <button
            type="button"
            class="preset-btn"
            :class="{ 'is-active': activePreset === 'thisMonth' }"
            @click="applyPreset('thisMonth')"
          >
            本月
          </button>
          <button
            type="button"
            class="preset-btn"
            :class="{ 'is-active': activePreset === 'lastMonth' }"
            @click="applyPreset('lastMonth')"
          >
            上月
          </button>
          <button
            type="button"
            class="preset-btn"
            :class="{ 'is-active': activePreset === 'thisQuarter' }"
            @click="applyPreset('thisQuarter')"
          >
            本季
          </button>
        </div>

        <div class="period-range">
          <SoloMonthPicker
            :value="monthFrom || null"
            size="small"
            clearable
            placeholder="起始月份"
            style="width: 118px;"
            @update:value="updateMonthFrom"
          />
          <span class="range-sep">至</span>
          <SoloMonthPicker
            :value="monthTo || null"
            size="small"
            clearable
            placeholder="截止月份"
            style="width: 118px;"
            @update:value="updateMonthTo"
          />
        </div>

        <NButton size="small" secondary @click="refreshAll">刷新</NButton>
      </div>
    </div>

    <ReceivableWorkbench
      v-if="activeTab === 'sales'"
      :month-from="monthFrom"
      :month-to="monthTo"
      :refresh-key="refreshKey"
    />
    <PurchaseInvoiceWorkbench
      v-else
      :month-from="monthFrom"
      :month-to="monthTo"
      :refresh-key="refreshKey"
    />
  </div>
</template>

<style scoped>
.workbench-page .report-header {
  align-items: flex-start;
  margin-bottom: 16px;
}

.workbench-page .report-header-right {
  display: flex;
  align-items: center;
  gap: 8px;
}

.workbench-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px 16px;
  padding: 10px 14px;
  margin-bottom: 16px;
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg);
}

.workbench-tabs {
  display: inline-flex;
  align-items: center;
  padding: 3px;
  background: var(--solo-bg-soft);
  border-radius: var(--solo-radius);
  gap: 2px;
}

.workbench-tab {
  appearance: none;
  border: none;
  background: transparent;
  padding: 6px 14px;
  border-radius: var(--solo-radius-sm);
  font-size: 13px;
  font-weight: 500;
  color: var(--solo-text-secondary);
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease;
  white-space: nowrap;
}

.workbench-tab:hover:not(.is-active) {
  color: var(--solo-text-primary);
}

.workbench-tab.is-active {
  background: var(--solo-bg-card);
  color: var(--solo-primary);
  font-weight: 600;
  box-shadow: var(--solo-shadow-sm);
}

.period-controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.period-presets {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px;
  background: var(--solo-bg-soft);
  border-radius: var(--solo-radius);
}

.preset-btn {
  appearance: none;
  border: none;
  background: transparent;
  padding: 4px 10px;
  border-radius: var(--solo-radius-sm);
  font-size: 12px;
  font-weight: 500;
  color: var(--solo-text-secondary);
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease;
}

.preset-btn:hover:not(.is-active) {
  color: var(--solo-text-primary);
}

.preset-btn.is-active {
  background: var(--solo-bg-card);
  color: var(--solo-primary);
  font-weight: 600;
  box-shadow: var(--solo-shadow-sm);
}

.period-range {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.range-sep {
  font-size: 12px;
  color: var(--solo-text-muted);
}

@media (max-width: 768px) {
  .workbench-toolbar {
    padding: 10px 12px;
  }

  .workbench-tabs {
    width: 100%;
  }

  .workbench-tab {
    flex: 1;
    text-align: center;
  }

  .period-controls {
    width: 100%;
    justify-content: space-between;
  }
}
</style>
