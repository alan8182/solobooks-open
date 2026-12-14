<!--
  Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
  Licensed under the SoloBooks License v2.0.
-->
<template>
  <NModal
    :show="show"
    preset="card"
    :bordered="false"
    class="cfo-report-modal"
    style="width: min(880px, 95vw);"
    @update:show="emit('update:show', $event)"
  >
    <template #header>
      <div class="cfo-modal-header">
        <div class="cfo-modal-title-row">
          <span class="cfo-modal-icon"><i class="ri-file-chart-line" /></span>
          <div>
            <div class="cfo-modal-title">
              {{ month }} 月度 CFO 经营诊断简报
            </div>
            <div class="cfo-modal-meta">
              <span v-if="formattedGeneratedAt">生成于 {{ formattedGeneratedAt }}</span>
              <span v-if="report?.cached && !report?.isStale" class="meta-dot">已缓存 · 秒开免额度</span>
              <span v-if="report?.source === 'deterministic_fallback'" class="meta-dot">确定性事实简报</span>
            </div>
          </div>
        </div>
        <NTag
          v-if="report"
          :type="ratingTagType"
          size="small"
          round
          :bordered="false"
        >
          {{ report.healthLabel || '经营复盘' }}
        </NTag>
      </div>
    </template>

    <div v-if="loading && !report" class="cfo-loading-state">
      <NSpin size="medium" />
      <span>AI 财务官正在核对本月损益、利现桥、往来账龄与税务红线…</span>
    </div>

    <div v-else-if="report" class="cfo-report-body">
      <!-- 数据过期提示条（反结账重结或凭证变动后） -->
      <div v-if="report.isStale" class="cfo-stale-banner">
        <div class="cfo-stale-text">
          <i class="ri-history-line" />
          <span>检测到本期账务数据较上次生成时已有变动，建议重新生成以获取最新诊断。</span>
        </div>
        <NButton size="tiny" type="warning" secondary :loading="loading" @click="emit('regenerate')">
          立即更新诊断
        </NButton>
      </div>

      <!-- 一句话总评横幅 -->
      <div class="cfo-verdict-banner" :class="`is-${report.healthRating || 'attention'}`">
        <div class="cfo-verdict-headline">{{ report.headline }}</div>
        <p class="cfo-verdict-summary">{{ report.executiveSummary || report.diagnosis }}</p>
      </div>

      <!-- 4 项核心 KPI 指标卡 -->
      <div v-if="report.keyMetrics?.length" class="cfo-kpi-grid">
        <div
          v-for="(metric, idx) in report.keyMetrics.slice(0, 4)"
          :key="idx"
          class="cfo-kpi-card"
        >
          <div class="cfo-kpi-top">
            <span class="cfo-kpi-label">{{ metric.label }}</span>
            <i :class="trendIcon(metric.trend)" class="cfo-kpi-trend" :data-trend="metric.trend" />
          </div>
          <div class="cfo-kpi-value">{{ metric.value }}</div>
          <div class="cfo-kpi-comment">{{ metric.comment }}</div>
        </div>
      </div>

      <!-- 四维深度分析卡片 -->
      <div class="cfo-sections-grid">
        <!-- 1. 盈利归因与成本结构 -->
        <div v-if="report.profitAnalysis" class="cfo-section-card">
          <div class="cfo-section-header">
            <span class="cfo-sec-icon is-profit"><i class="ri-line-chart-line" /></span>
            <span>盈利归因与成本结构</span>
          </div>
          <p class="cfo-section-summary">{{ report.profitAnalysis.summary }}</p>
          <div v-if="fixedCostRatio !== null" class="cfo-inline-bar">
            <div class="cfo-bar-meta">
              <span>固定开支占比 {{ fixedCostRatio.toFixed(1) }}%（¥{{ fmtMoney(profitFacts?.fixedCost) }}）</span>
              <span v-if="profitFacts?.breakevenRevenue != null">盈亏平衡线 ¥{{ fmtMoney(profitFacts.breakevenRevenue) }}</span>
            </div>
            <NProgress
              type="line"
              :percentage="Math.min(100, Math.max(0, Math.round(fixedCostRatio)))"
              :show-indicator="false"
              :height="6"
              :status="fixedCostRatio >= 75 ? 'warning' : 'info'"
            />
          </div>
          <ul v-if="report.profitAnalysis.highlights?.length" class="cfo-highlight-list">
            <li v-for="(item, idx) in report.profitAnalysis.highlights" :key="idx">{{ item }}</li>
          </ul>
        </div>

        <!-- 2. 利润 vs 现金流（利现桥） -->
        <div v-if="report.cashFlowInsight" class="cfo-section-card">
          <div class="cfo-section-header">
            <span class="cfo-sec-icon is-cash"><i class="ri-exchange-funds-line" /></span>
            <span>利润与现金流（利现桥）</span>
          </div>
          <p class="cfo-section-summary">{{ report.cashFlowInsight.summary }}</p>
          <div v-if="bridgeSteps.length" class="cfo-bridge-chips">
            <span
              v-for="(step, idx) in bridgeSteps.slice(0, 4)"
              :key="idx"
              class="cfo-bridge-chip"
            >
              {{ step.label }}：{{ step.amount >= 0 ? '+' : '' }}¥{{ fmtMoney(step.amount) }}
            </span>
          </div>
          <ul v-if="report.cashFlowInsight.highlights?.length" class="cfo-highlight-list">
            <li v-for="(item, idx) in report.cashFlowInsight.highlights" :key="idx">{{ item }}</li>
          </ul>
        </div>

        <!-- 3. 往来账龄与老板垫付 -->
        <div v-if="report.workingCapitalAndAdvances" class="cfo-section-card">
          <div class="cfo-section-header">
            <span class="cfo-sec-icon is-wc"><i class="ri-wallet-3-line" /></span>
            <span>往来账龄与老板垫付安全垫</span>
          </div>
          <p class="cfo-section-summary">{{ report.workingCapitalAndAdvances.summary }}</p>
          <div v-if="wcFacts" class="cfo-wc-strip">
            <div class="cfo-wc-item">
              <span class="wc-lbl">应收余额</span>
              <span class="wc-val">¥{{ fmtMoney(wcFacts.ar?.total) }}</span>
            </div>
            <div class="cfo-wc-item">
              <span class="wc-lbl">应付余额</span>
              <span class="wc-val">¥{{ fmtMoney(wcFacts.ap?.total) }}</span>
            </div>
            <div class="cfo-wc-item">
              <span class="wc-lbl">可免税报销垫付</span>
              <span class="wc-val is-highlight">¥{{ fmtMoney(wcFacts.safeTaxFreeReimbursementHeadroom) }}</span>
            </div>
          </div>
          <ul v-if="report.workingCapitalAndAdvances.highlights?.length" class="cfo-highlight-list">
            <li v-for="(item, idx) in report.workingCapitalAndAdvances.highlights" :key="idx">{{ item }}</li>
          </ul>
        </div>

        <!-- 4. 税务红线与合规提醒 -->
        <div v-if="report.taxAndCompliance" class="cfo-section-card">
          <div class="cfo-section-header">
            <span class="cfo-sec-icon is-tax"><i class="ri-shield-check-line" /></span>
            <span>税务红线与合规提醒</span>
          </div>
          <p class="cfo-section-summary">{{ report.taxAndCompliance.summary }}</p>
          <div v-if="vatFacts?.taxpayerType === 'small_scale'" class="cfo-inline-bar">
            <div class="cfo-bar-meta">
              <span>{{ vatFacts.quarter }} 30万免税进度 {{ vatFacts.usedPct }}%</span>
              <span>剩余 ¥{{ fmtMoney(vatFacts.remainingQuota) }}</span>
            </div>
            <NProgress
              type="line"
              :percentage="Math.min(100, Math.max(0, Math.round(Number(vatFacts.usedPct || 0))))"
              :show-indicator="false"
              :height="6"
              :status="Number(vatFacts.usedPct || 0) >= 85 ? 'error' : Number(vatFacts.usedPct || 0) >= 65 ? 'warning' : 'success'"
            />
          </div>
          <ul v-if="report.taxAndCompliance.highlights?.length" class="cfo-highlight-list">
            <li v-for="(item, idx) in report.taxAndCompliance.highlights" :key="idx">{{ item }}</li>
          </ul>
        </div>
      </div>

      <!-- 下月优先行动清单（可一键直达站内页面） -->
      <div v-if="report.actionPlan?.length" class="cfo-action-plan">
        <div class="cfo-plan-title">
          <i class="ri-flashlight-line" />
          <span>下月优先行动清单</span>
        </div>
        <div class="cfo-plan-list">
          <div
            v-for="(act, idx) in report.actionPlan"
            :key="idx"
            class="cfo-plan-item"
          >
            <div class="cfo-plan-left">
              <NTag
                size="tiny"
                :bordered="false"
                :type="act.priority === 'P0' ? 'error' : act.priority === 'P1' ? 'warning' : 'info'"
              >
                {{ act.priority }}
              </NTag>
              <div class="cfo-plan-copy">
                <div class="cfo-plan-item-title">{{ act.title }}</div>
                <div class="cfo-plan-item-detail">{{ act.detail }}</div>
                <div v-if="act.impact" class="cfo-plan-item-impact">预期效果：{{ act.impact }}</div>
              </div>
            </div>
            <NButton
              size="tiny"
              type="primary"
              secondary
              @click="handleActionNavigate(act.route)"
            >
              {{ act.routeLabel || '去处理' }}
              <i class="ri-arrow-right-s-line" />
            </NButton>
          </div>
        </div>
      </div>

      <div class="cfo-disclaimer">{{ report.disclaimer }}</div>
    </div>

    <template #footer>
      <div class="cfo-modal-footer">
        <div class="cfo-footer-left">
          <NButton size="small" quaternary :loading="loading" @click="emit('regenerate')">
            <template #icon><i class="ri-refresh-line" /></template>
            {{ loading ? '重新生成中…' : '重新生成' }}
          </NButton>
          <NButton size="small" secondary type="primary" :loading="pdfLoading" @click="emit('export-pdf')">
            <template #icon><i class="ri-file-pdf-2-line" /></template>
            导出 CFO 简报 PDF
          </NButton>
          <NButton size="small" secondary @click="emit('ask-copilot')">
            <template #icon><i class="ri-sparkling-2-line" /></template>
            去问 AI 财务官深挖
          </NButton>
        </div>
        <NButton type="primary" size="small" @click="emit('update:show', false)">我知道了</NButton>
      </div>
    </template>
  </NModal>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import { NButton, NModal, NProgress, NSpin, NTag } from 'naive-ui'
import type { CfoDiagnosisReport } from '@/api/report'

const props = defineProps<{
  show: boolean
  month: string
  report: CfoDiagnosisReport | null
  loading: boolean
  pdfLoading: boolean
}>()

const emit = defineEmits<{
  (e: 'update:show', value: boolean): void
  (e: 'regenerate'): void
  (e: 'export-pdf'): void
  (e: 'ask-copilot'): void
}>()

const router = useRouter()

const ratingTagType = computed<'success' | 'warning' | 'error'>(() => {
  const r = props.report?.healthRating
  if (r === 'healthy') return 'success'
  if (r === 'warning') return 'error'
  return 'warning'
})

const formattedGeneratedAt = computed(() => {
  const raw = props.report?.generatedAt
  if (!raw) return ''
  try {
    const d = new Date(raw)
    if (Number.isNaN(d.getTime())) return raw.slice(0, 16).replace('T', ' ')
    const pad = (n: number) => String(n).padStart(2, '0')
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
  } catch {
    return raw.slice(0, 16).replace('T', ' ')
  }
})

const profitFacts = computed(() => props.report?.facts?.profitStructure || null)
const wcFacts = computed(() => props.report?.facts?.workingCapital || null)
const vatFacts = computed(() => props.report?.facts?.taxAndCompliance?.vat || null)
const bridgeSteps = computed(() => props.report?.facts?.attribution?.bridgeSteps || [])

const fixedCostRatio = computed<number | null>(() => {
  const val = profitFacts.value?.fixedCostRatioPct
  return typeof val === 'number' && !Number.isNaN(val) ? val : null
})

function fmtMoney(val: unknown): string {
  const num = Number(val ?? 0)
  if (Number.isNaN(num)) return '0.00'
  return num.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}

function trendIcon(trend: string): string {
  if (trend === 'up') return 'ri-arrow-up-circle-fill'
  if (trend === 'down') return 'ri-arrow-down-circle-fill'
  if (trend === 'warning') return 'ri-error-warning-fill'
  return 'ri-checkbox-blank-circle-fill'
}

function handleActionNavigate(route: string) {
  emit('update:show', false)
  if (route && route !== '/closing-wizard') {
    void router.push(route)
  }
}
</script>

<style scoped>
.cfo-modal-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
  padding-right: 16px;
}

.cfo-modal-title-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

.cfo-modal-icon {
  width: 34px;
  height: 34px;
  border-radius: 10px;
  background: var(--solo-primary-glow);
  color: var(--solo-info);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 18px;
}

.cfo-modal-title {
  font-size: 16px;
  font-weight: 700;
  color: var(--solo-text-primary);
  line-height: 1.3;
}

.cfo-modal-meta {
  font-size: 12px;
  color: var(--solo-text-muted);
  display: flex;
  align-items: center;
  gap: 8px;
}

.meta-dot::before {
  content: '·';
  margin-right: 6px;
}

.cfo-loading-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  padding: 48px 16px;
  color: var(--solo-text-secondary);
  font-size: 13px;
}

.cfo-report-body {
  display: flex;
  flex-direction: column;
  gap: 14px;
  max-height: 70vh;
  overflow-y: auto;
  padding-right: 4px;
}

.cfo-stale-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 12px;
  border-radius: 8px;
  background: var(--solo-warning-bg);
  border: 1px solid var(--solo-warning-border);
  color: var(--solo-warning);
  font-size: 12.5px;
}

.cfo-stale-text {
  display: flex;
  align-items: center;
  gap: 6px;
}

.cfo-verdict-banner {
  padding: 14px 16px;
  border-radius: 10px;
  border-left: 4px solid var(--solo-warning);
  background: var(--solo-warning-bg);
}

.cfo-verdict-banner.is-healthy {
  border-left-color: var(--solo-income);
  background: var(--solo-income-bg);
}

.cfo-verdict-banner.is-warning {
  border-left-color: var(--solo-expense);
  background: var(--solo-expense-bg);
}

.cfo-verdict-headline {
  font-size: 15px;
  font-weight: 700;
  color: var(--solo-text-primary);
  margin-bottom: 6px;
}

.cfo-verdict-summary {
  margin: 0;
  font-size: 13px;
  line-height: 1.65;
  color: var(--solo-text-secondary);
}

.cfo-kpi-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
}

.cfo-kpi-card {
  padding: 11px 12px;
  border-radius: 10px;
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-page);
}

.cfo-kpi-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 4px;
}

.cfo-kpi-label {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.cfo-kpi-trend {
  font-size: 14px;
  color: var(--solo-text-muted);
}

.cfo-kpi-trend[data-trend='up'] {
  color: var(--solo-income);
}

.cfo-kpi-trend[data-trend='down'] {
  color: var(--solo-expense);
}

.cfo-kpi-trend[data-trend='warning'] {
  color: var(--solo-warning);
}

.cfo-kpi-value {
  font-size: 18px;
  font-weight: 700;
  color: var(--solo-text-primary);
  font-variant-numeric: tabular-nums;
  line-height: 1.3;
}

.cfo-kpi-comment {
  margin-top: 3px;
  font-size: 11.5px;
  color: var(--solo-text-muted);
  line-height: 1.4;
}

.cfo-sections-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.cfo-section-card {
  padding: 13px 14px;
  border-radius: 10px;
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-card);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.cfo-section-header {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--solo-text-primary);
}

.cfo-sec-icon {
  width: 24px;
  height: 24px;
  border-radius: 6px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 14px;
}

.cfo-sec-icon.is-profit { background: var(--solo-info-bg); color: var(--solo-info); }
.cfo-sec-icon.is-cash { background: var(--solo-income-bg); color: var(--solo-income); }
.cfo-sec-icon.is-wc { background: var(--solo-capital-bg); color: var(--solo-capital); }
.cfo-sec-icon.is-tax { background: var(--solo-warning-bg); color: var(--solo-warning); }

.cfo-section-summary {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--solo-text-secondary);
}

.cfo-inline-bar {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 6px 8px;
  border-radius: 6px;
  background: var(--solo-bg-page);
}

.cfo-bar-meta {
  display: flex;
  justify-content: space-between;
  font-size: 11.5px;
  color: var(--solo-text-secondary);
  font-variant-numeric: tabular-nums;
}

.cfo-bridge-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.cfo-bridge-chip {
  font-size: 11.5px;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
  font-variant-numeric: tabular-nums;
}

.cfo-wc-strip {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 6px;
  padding: 6px 8px;
  border-radius: 6px;
  background: var(--solo-bg-page);
}

.cfo-wc-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.wc-lbl {
  font-size: 11px;
  color: var(--solo-text-muted);
}

.wc-val {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--solo-text-primary);
  font-variant-numeric: tabular-nums;
}

.wc-val.is-highlight {
  color: var(--solo-income);
}

.cfo-highlight-list {
  margin: 0;
  padding-left: 16px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--solo-text-secondary);
}

.cfo-action-plan {
  padding: 13px 14px;
  border-radius: 10px;
  border: 1px solid var(--solo-info-bg);
  background: var(--solo-primary-50);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.cfo-plan-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13.5px;
  font-weight: 700;
  color: var(--solo-info);
}

.cfo-plan-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.cfo-plan-item {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
}

.cfo-plan-left {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  min-width: 0;
}

.cfo-plan-copy {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.cfo-plan-item-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--solo-text-primary);
}

.cfo-plan-item-detail {
  font-size: 12px;
  color: var(--solo-text-secondary);
  line-height: 1.5;
}

.cfo-plan-item-impact {
  font-size: 11.5px;
  color: var(--solo-income);
}

.cfo-disclaimer {
  font-size: 11.5px;
  color: var(--solo-text-muted);
  line-height: 1.5;
}

.cfo-modal-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.cfo-footer-left {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

@media (max-width: 720px) {
  .cfo-kpi-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .cfo-sections-grid {
    grid-template-columns: 1fr;
  }
  .cfo-plan-item {
    flex-direction: column;
  }
}
</style>
