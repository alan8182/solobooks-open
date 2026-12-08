<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed } from 'vue'
import {
  NAlert, NButton, NCard, NDatePicker, NGrid, NGridItem, NSpace, NSpin, NTag,
} from 'naive-ui'
import dayjs from 'dayjs'
import type { RdDeductionAmounts, RdDeductionSummary } from '@/api/rd'
import { formatMoney } from '@/utils/format'
import {
  A107012_FIELD_HINTS,
  DEDUCTION_COLUMNS,
  deductionLimitHints,
  isCrossYear,
} from '@/utils/rdDeduction'
import { SoloEmpty } from '@/components/ui'

const props = defineProps<{
  summary: RdDeductionSummary | null
  loading: boolean
  errorMessage?: string
  period: [number, number]
  exportingOfficial?: boolean
}>()

const emit = defineEmits<{
  (e: 'update:period', val: [number, number]): void
  (e: 'search'): void
  (e: 'exportOfficial'): void
}>()

const startText = computed(() => dayjs(props.period[0]).format('YYYY-MM-DD'))
const endText = computed(() => dayjs(props.period[1]).format('YYYY-MM-DD'))
const crossYear = computed(() => isCrossYear(startText.value, endText.value))
const limitHints = computed(() => deductionLimitHints(props.summary))

const baseColumns = computed(() => DEDUCTION_COLUMNS.filter((c) => !c.group))
const otherColumns = computed(() => DEDUCTION_COLUMNS.filter((c) => c.group === 'other'))
const outsourcedColumns = computed(() => DEDUCTION_COLUMNS.filter((c) => c.group === 'outsourced'))

function setPreset(type: 'year' | 'q3' | 'prevYear') {
  const nowYear = dayjs().year()
  if (type === 'prevYear') {
    const y = nowYear - 1
    emit('update:period', [dayjs().year(y).startOf('year').valueOf(), dayjs().year(y).endOf('year').valueOf()])
  } else if (type === 'q3') {
    emit('update:period', [dayjs().year(nowYear).startOf('year').valueOf(), dayjs(`${nowYear}-09-30`).valueOf()])
  } else {
    emit('update:period', [dayjs().year(nowYear).startOf('year').valueOf(), dayjs().year(nowYear).endOf('year').valueOf()])
  }
  emit('search')
}

function cellText(val: string | null | undefined): string {
  if (val === null || val === undefined) return '—'
  return formatMoney(Number(val) || 0)
}

function summaryRowCells(data: RdDeductionAmounts) {
  return DEDUCTION_COLUMNS.map((col) => ({
    key: col.key,
    text: cellText(data[col.key]),
  }))
}
</script>

<template>
  <div class="rd-deduction-tab">
    <NCard :bordered="false" class="filter-card mb-4">
      <div class="filter-wrapper">
        <div class="filter-left">
          <div class="filter-item">
            <span class="filter-label">属期范围</span>
            <NDatePicker
              :value="period"
              type="daterange"
              fast-month-select
              :clearable="false"
              style="width: 260px;"
              @update:value="emit('update:period', $event)"
            />
          </div>
          <NSpace :size="4">
            <NButton size="tiny" quaternary @click="setPreset('year')">本年全年</NButton>
            <NButton size="tiny" quaternary @click="setPreset('q3')">本年前三季度（10月预缴）</NButton>
            <NButton size="tiny" quaternary @click="setPreset('prevYear')">上年全年</NButton>
          </NSpace>
        </div>
        <div class="filter-right">
          <NSpace>
            <NButton type="primary" secondary @click="emit('search')">
              <template #icon><i class="ri-refresh-line" /></template>
              刷新计算
            </NButton>
            <NButton secondary :loading="exportingOfficial" @click="emit('exportOfficial')">
              <template #icon><i class="ri-file-excel-2-line" /></template>
              导出官方辅助账
            </NButton>
          </NSpace>
        </div>
      </div>
    </NCard>

    <NAlert v-if="crossYear" type="warning" :bordered="false" class="mb-4">
      汇总表按纳税年度计算，请选择同一年度内的期间（例如本年全年或 1 月 1 日至 9 月 30 日）。
    </NAlert>

    <NAlert v-else-if="errorMessage" type="error" :bordered="false" class="mb-4">
      {{ errorMessage }}
    </NAlert>

    <NSpin v-if="!crossYear" :show="loading">
      <template v-if="summary">
        <!-- 顶部 KPI -->
        <NGrid :cols="4" :x-gap="12" class="kpi-grid mb-4">
          <NGridItem>
            <div class="kpi-item">
              <span class="kpi-label">允许加计扣除金额合计</span>
              <span class="kpi-value font-mono">{{ formatMoney(Number(summary.total.allowedTotal)) }}</span>
              <span class="kpi-hint">费用化 {{ formatMoney(Number(summary.expensedSubtotal.allowedTotal)) }} · 资本化 {{ formatMoney(Number(summary.capitalizedSubtotal.allowedTotal)) }}</span>
            </div>
          </NGridItem>
          <NGridItem>
            <div class="kpi-item">
              <span class="kpi-label">纳入汇总行项目数</span>
              <span class="kpi-value font-mono">{{ summary.projectCount }} <span class="unit">行</span></span>
              <span class="kpi-hint">{{ summary.startDate }} 至 {{ summary.endDate }}</span>
            </div>
          </NGridItem>
          <NGridItem>
            <div class="kpi-item">
              <span class="kpi-label">其他相关费用（10% 合并限额）</span>
              <span class="kpi-value font-mono">
                {{ formatMoney(Number(summary.limits.otherRelated.adjusted)) }}
              </span>
              <span class="kpi-hint">
                实际 {{ formatMoney(Number(summary.limits.otherRelated.actual)) }} / 上限 {{ formatMoney(Number(summary.limits.otherRelated.cap)) }}
                <NTag v-if="summary.limits.otherRelated.isLimited" size="tiny" type="warning" :bordered="false">触及限额</NTag>
              </span>
            </div>
          </NGridItem>
          <NGridItem>
            <div class="kpi-item">
              <span class="kpi-label">委托境外（2/3 限额）</span>
              <span class="kpi-value font-mono">
                {{ formatMoney(Number(summary.limits.overseas.adjusted)) }}
              </span>
              <span class="kpi-hint">
                80%基数 {{ formatMoney(Number(summary.limits.overseas.base80)) }} / 上限 {{ formatMoney(Number(summary.limits.overseas.cap)) }}
                <NTag v-if="summary.limits.overseas.isLimited" size="tiny" type="warning" :bordered="false">触及限额</NTag>
              </span>
            </div>
          </NGridItem>
        </NGrid>

        <!-- 警告与限额提示 -->
        <div v-if="summary.warnings.length || limitHints.length" class="alerts-stack mb-4">
          <NAlert
            v-for="w in summary.warnings"
            :key="w.code"
            :type="w.level === 'warning' ? 'warning' : 'info'"
            :bordered="false"
          >
            {{ w.message }}
          </NAlert>
          <NAlert v-for="(hint, idx) in limitHints" :key="idx" type="info" :bordered="false">
            {{ hint }}
          </NAlert>
        </div>

        <!-- 2021版汇总表（17列两级表头） -->
        <NCard :bordered="false" class="table-card mb-4">
          <div class="sheet-meta mb-3">
            <span>纳税人识别号：<strong>{{ summary.taxId || '未填写（请到主体管理补填）' }}</strong></span>
            <span>纳税人名称：<strong>{{ summary.companyName || '-' }}</strong></span>
            <span>属期：<strong>{{ summary.startDate }} 至 {{ summary.endDate }}</strong></span>
            <span>金额单位：元</span>
          </div>

          <div class="table-wrap">
            <table class="solo-table deduction-table">
              <thead>
                <tr>
                  <th rowspan="2">项目编号</th>
                  <th rowspan="2">项目名称</th>
                  <th rowspan="2">完成情况</th>
                  <th rowspan="2">支出类型</th>
                  <th v-for="col in baseColumns" :key="col.key" rowspan="2" class="amount">
                    <div>{{ col.label }}</div>
                    <div class="col-num">{{ col.code }}</div>
                  </th>
                  <th colspan="2" class="group-th">其他相关费用及限额</th>
                  <th colspan="4" class="group-th">委托研发费用及限额</th>
                </tr>
                <tr>
                  <th v-for="col in otherColumns" :key="col.key" class="amount">
                    <div>{{ col.label }}</div>
                    <div class="col-num">{{ col.code }}</div>
                  </th>
                  <th v-for="col in outsourcedColumns" :key="col.key" class="amount">
                    <div>{{ col.label }}</div>
                    <div class="col-num">{{ col.code }}</div>
                  </th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in summary.rows" :key="`${row.projectId}-${row.expenditureType}`">
                  <td class="font-mono">{{ row.projectCode }}</td>
                  <td>{{ row.projectName }}</td>
                  <td>{{ row.completion }}</td>
                  <td>
                    <NTag size="small" :bordered="false" :type="row.expenditureType === '资本化' ? 'warning' : 'info'">
                      {{ row.expenditureType }}
                    </NTag>
                  </td>
                  <td
                    v-for="col in DEDUCTION_COLUMNS"
                    :key="col.key"
                    class="amount font-mono"
                  >
                    {{ cellText(row[col.key]) }}
                  </td>
                </tr>
                <tr class="summary-row">
                  <td colspan="4">资本化金额小计</td>
                  <td v-for="cell in summaryRowCells(summary.capitalizedSubtotal)" :key="cell.key" class="amount font-mono">
                    {{ cell.text }}
                  </td>
                </tr>
                <tr class="summary-row">
                  <td colspan="4">费用化金额小计</td>
                  <td v-for="cell in summaryRowCells(summary.expensedSubtotal)" :key="cell.key" class="amount font-mono">
                    {{ cell.text }}
                  </td>
                </tr>
                <tr class="sub-item-row">
                  <td colspan="4">　其中：其他事项</td>
                  <td v-for="cell in summaryRowCells(summary.otherItems)" :key="cell.key" class="amount font-mono">
                    {{ cell.text }}
                  </td>
                </tr>
                <tr class="grand-total-row">
                  <td colspan="4">金额合计</td>
                  <td v-for="cell in summaryRowCells(summary.total)" :key="cell.key" class="amount font-mono">
                    {{ cell.text }}
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </NCard>

        <!-- A107012 填报对照 -->
        <NCard :bordered="false" title="《研发费用加计扣除优惠明细表》（A107012）填报对照" class="table-card mb-4">
          <div class="table-wrap">
            <table class="solo-table">
              <thead>
                <tr>
                  <th style="width: 280px;">汇总表取数位置</th>
                  <th style="width: 320px;">A107012 对应栏目名称</th>
                  <th>填报说明</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="item in A107012_FIELD_HINTS" :key="item.summaryField">
                  <td><strong>{{ item.summaryField }}</strong></td>
                  <td>{{ item.a107012Field }}</td>
                  <td class="text-secondary">{{ item.note }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <p class="disclaimer">
            <i class="ri-information-line" />
            政策依据：{{ summary.policyBasis }}。本汇总表仅供申报准备与底稿核对，最终以实际纳税申报口径为准。
          </p>
        </NCard>
      </template>

      <SoloEmpty
        v-else-if="!loading"
        variant="hint"
        title="所选期间暂无可汇总的研发费用"
        description="完成研发费用归集后，系统将自动生成符合 2021 年第 28 号公告口径的汇总表。"
      />
    </NSpin>
  </div>
</template>

<style scoped>
.mb-4 {
  margin-bottom: 16px;
}
.mb-3 {
  margin-bottom: 12px;
}
.filter-card,
.table-card {
  border-radius: var(--solo-radius-lg, 12px);
  background: var(--solo-bg-card);
}
.filter-wrapper {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
}
.filter-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
}
.filter-item {
  display: flex;
  align-items: center;
  gap: 8px;
}
.filter-label {
  font-size: 13px;
  color: var(--solo-text-secondary);
  white-space: nowrap;
}
.kpi-item {
  padding: 12px 14px;
  background: var(--solo-bg-page);
  border: 1px solid var(--solo-border);
  border-radius: 8px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  height: 100%;
}
.kpi-label {
  font-size: 12px;
  color: var(--solo-text-muted);
}
.kpi-value {
  font-size: 18px;
  font-weight: 700;
  color: var(--solo-text-primary);
}
.kpi-value .unit {
  font-size: 12px;
  color: var(--solo-text-muted);
  font-weight: 500;
}
.kpi-hint {
  font-size: 11px;
  color: var(--solo-text-secondary);
  margin-top: auto;
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.alerts-stack {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.sheet-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 20px;
  font-size: 12.5px;
  color: var(--solo-text-secondary);
}
.table-wrap {
  overflow-x: auto;
}
.solo-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}
.solo-table th,
.solo-table td {
  padding: 10px 12px;
  border-bottom: 1px solid var(--solo-border-light);
  text-align: left;
  white-space: nowrap;
}
.solo-table th {
  color: var(--solo-text-secondary);
  font-weight: 600;
  background: var(--solo-bg-soft);
}
.deduction-table th.group-th {
  text-align: center;
  border-bottom: 1px solid var(--solo-border);
}
.col-num {
  font-size: 11px;
  font-weight: 500;
  color: var(--solo-text-muted);
  margin-top: 2px;
}
.amount {
  text-align: right !important;
}
.font-mono {
  font-family: 'Outfit', 'Inter', monospace;
  font-variant-numeric: tabular-nums;
}
.summary-row td {
  font-weight: 600;
  background: var(--solo-bg-page);
}
.sub-item-row td {
  color: var(--solo-text-secondary);
}
.grand-total-row td {
  font-weight: 700;
  background: var(--solo-bg-soft);
  color: var(--solo-text-primary);
}
.text-secondary {
  color: var(--solo-text-secondary);
}
.disclaimer {
  margin: 12px 0 0 0;
  font-size: 12px;
  color: var(--solo-text-muted);
  display: flex;
  align-items: center;
  gap: 6px;
}
</style>
