<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NCard, NTag, NSpin, NButton, NSelect, useMessage } from 'naive-ui'
import { useEntryStore } from '@/stores/entry'
import { useWorkspaceViewStore } from '@/stores/workspaceView'
import { getHealthScore } from '@/api/report'
import { getCurrentMonth } from '@/utils/format'
import type { HealthScoreResponse, HealthPenaltyItem } from '@/api/types'

import { use } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { GaugeChart } from 'echarts/charts'
import VChart from 'vue-echarts'
import { SoloEmpty } from '@/components/ui'

use([CanvasRenderer, GaugeChart])

const route = useRoute()
const router = useRouter()
const message = useMessage()
const entryStore = useEntryStore()
const viewStore = useWorkspaceViewStore()

const isBoss = computed(() => viewStore.isBoss)

const requestedMonth = String(route.query.month || '')
const hasRequestedMonth = /^\d{4}-(0[1-9]|1[0-2])$/.test(requestedMonth)
const month = ref(hasRequestedMonth ? requestedMonth : getCurrentMonth())

const monthOptions = computed(() => {
  const options: { label: string; value: string }[] = []
  const now = new Date()
  for (let i = 0; i < 12; i++) {
    const d = new Date(now.getFullYear(), now.getMonth() - i, 1)
    const val = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
    const label = `${d.getFullYear()}年${d.getMonth() + 1}月`
    options.push({ label, value: val })
  }
  return options
})

const loading = ref(false)
const result = ref<HealthScoreResponse | null>(null)
const selectedDimension = ref<string | null>(null)
const sourceFilter = ref<'all' | 'balance' | 'monthly'>('all')
const showPassedChecks = ref(false)

function handleMonthChange() {
  selectedDimension.value = null
  sourceFilter.value = 'all'
  router.replace({ query: { ...route.query, month: month.value } })
  load()
}

function handleBack() {
  router.push({ path: '/reports', query: { month: month.value } })
}

function toggleDimension(code: string) {
  selectedDimension.value = selectedDimension.value === code ? null : code
}

function getLevelColor(levelCode?: string, levelStr?: string) {
  if (levelCode === 'excellent' || levelStr === '优秀') return '#0f7354'
  if (levelCode === 'good' || levelStr === '良好') return '#1747b0'
  if (levelCode === 'fair' || levelStr === '一般') return '#a05c10'
  if (levelCode === 'poor' || levelStr === '需改善') return '#bd3d3d'
  return '#1747b0'
}

function getLevelLabel(res?: HealthScoreResponse | null) {
  if (!res) return '待评估'
  return res.levelLabel || res.level || '正常'
}

function getSeverityTagType(severity: string): 'error' | 'warning' | 'info' {
  if (severity === 'high') return 'error'
  if (severity === 'medium') return 'warning'
  return 'info'
}

function getSeverityText(severity: string): string {
  if (severity === 'high') return '高危'
  if (severity === 'medium') return '关注'
  return '提示'
}

function getTaxRiskMeta(level?: string | null): { text: string; type: 'success' | 'warning' | 'error' | 'default' } {
  const normalized = String(level || '').toLowerCase()
  if (normalized === 'high') return { text: '高关注', type: 'error' }
  if (normalized === 'medium') return { text: '需核查', type: 'warning' }
  if (normalized === 'low') return { text: '低风险', type: 'success' }
  return { text: '待评估', type: 'default' }
}

function getBankCreditMeta(level?: string | null): { text: string; type: 'success' | 'warning' | 'error' | 'default' } {
  const normalized = String(level || '').toLowerCase()
  if (normalized === 'high') return { text: '尽调良好', type: 'success' }
  if (normalized === 'medium') return { text: '局部承压', type: 'warning' }
  if (normalized === 'low') return { text: '易被扣分', type: 'error' }
  return { text: '待评估', type: 'default' }
}

const allPenalties = computed<HealthPenaltyItem[]>(() => result.value?.penalties || [])

const hasBalancePenalties = computed(() => allPenalties.value.some((p) => p.source === 'balance'))
const hasMonthlyPenalties = computed(() => allPenalties.value.some((p) => p.source !== 'balance'))

const filteredPenalties = computed<HealthPenaltyItem[]>(() => {
  return allPenalties.value.filter((item) => {
    if (selectedDimension.value && item.dimensionCode !== selectedDimension.value) return false
    if (sourceFilter.value === 'balance' && item.source !== 'balance') return false
    if (sourceFilter.value === 'monthly' && item.source === 'balance') return false
    return true
  })
})

const selectedDimensionName = computed(() => {
  if (!selectedDimension.value) return ''
  return result.value?.dimensionDetails?.find((d) => d.code === selectedDimension.value)?.name || ''
})

function dimensionIssueCount(code: string): number {
  return allPenalties.value.filter((p) => p.dimensionCode === code).length
}

function penaltyTitle(item: HealthPenaltyItem): string {
  if (isBoss.value) return item.bossTitle || item.title
  return item.accountingTitle || item.title
}

function penaltyDesc(item: HealthPenaltyItem): string {
  if (isBoss.value) return item.bossDescription || item.description
  return item.accountingDescription || item.description
}

function penaltyRoute(item: HealthPenaltyItem): string | undefined {
  if (isBoss.value) return item.targetRoute
  return item.targetRouteAccounting || item.targetRoute
}

function handlePenaltyAction(item: HealthPenaltyItem) {
  const routeTarget = penaltyRoute(item)
  if (routeTarget) {
    router.push(routeTarget)
  }
}

const passedChecks = computed(() => result.value?.passedChecks || [])

const totalDeduction = computed(() =>
  allPenalties.value.reduce((sum, p) => sum + (Number(p.deduction) || 0), 0),
)

const gaugeOption = computed(() => {
  if (!result.value) return {}
  const score = Math.max(0, Math.min(100, Number(result.value.totalScore) || 0))
  const color = getLevelColor(result.value.levelCode, result.value.level)
  return {
    series: [{
      type: 'gauge',
      startAngle: 90,
      endAngle: -270,
      min: 0,
      max: 100,
      pointer: { show: false },
      progress: {
        show: true,
        width: 12,
        roundCap: true,
        itemStyle: { color },
      },
      axisLine: {
        lineStyle: { width: 12, color: [[1, '#f1f5f9']] },
      },
      axisTick: { show: false },
      splitLine: { show: false },
      axisLabel: { show: false },
      detail: {
        offsetCenter: [0, 0],
        valueAnimation: true,
        formatter: () => `${score}`,
        fontSize: 34,
        fontWeight: 700,
        color,
      },
      data: [{ value: score }],
    }],
  }
})

async function load() {
  loading.value = true
  try {
    if (entryStore.activeEntries.length === 0) {
      await entryStore.fetchEntries()
    }
    result.value = await getHealthScore(month.value)
  } catch {
    message.error('加载健康体检失败')
  } finally {
    loading.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="report-container">
    <!-- Header -->
    <div class="report-header">
      <div class="report-header-left">
        <NButton text class="report-back-btn" @click="handleBack">
          <template #icon><i class="ri-arrow-left-line" /></template>
          {{ isBoss ? '返回经营概览' : '返回报表中心' }}
        </NButton>
        <div class="report-title-section">
          <h2>{{ isBoss ? '企业健康体检' : '账套合规体检' }}</h2>
          <p class="report-subtitle">
            {{
              isBoss
                ? '融合当月动账与全账本存量科目（股东往来、库存、招待费与报税红线），一眼看清经营隐患与修复路径'
                : '基于期末结账核验与全科目余额表 R-01～R-20 确定性规则，按五维定位账税风险并下钻明细账'
            }}
          </p>
        </div>
      </div>
      <div class="report-header-right">
        <NSelect
          v-model:value="month"
          :options="monthOptions"
          size="small"
          style="width: 140px;"
          @update:value="handleMonthChange"
        />
        <NButton size="small" secondary :loading="loading" @click="load">
          <template #icon><i class="ri-refresh-line" /></template>
          重新体检
        </NButton>
      </div>
    </div>

    <NSpin :show="loading">
      <template v-if="result">
        <!-- 1. 顶部总览卡片 -->
        <NCard :bordered="false" class="report-card mb-4 hero-card">
          <div class="hero-layout">
            <div class="hero-gauge-col">
              <VChart :option="gaugeOption" autoresize style="height: 152px; width: 152px;" />
              <span class="gauge-sub">满分 100 分</span>
            </div>

            <div class="hero-info-col">
              <div class="hero-title-row">
                <span class="hero-score-val">{{ result.totalScore }}分</span>
                <NTag
                  :bordered="false"
                  size="small"
                  :color="{ textColor: '#fff', color: getLevelColor(result.levelCode, result.level) }"
                  class="hero-level-tag"
                >
                  {{ getLevelLabel(result) }}
                </NTag>
                <span
                  v-if="result.balanceScanSummary && result.balanceScanSummary.scannedAccounts > 0"
                  class="scan-coverage-pill"
                >
                  已扫描 {{ result.balanceScanSummary.scannedAccounts }} 个存量科目
                </span>
              </div>
              <p class="hero-summary">{{ result.summary || '各项财税指标评估完成，可对照下方隐患清单逐项排查。' }}</p>

              <!-- 核心指标摘要 -->
              <div v-if="result.keyMetrics && result.keyMetrics.length" class="hero-metrics-grid">
                <div v-for="(km, idx) in result.keyMetrics" :key="idx" class="hero-metric-item">
                  <span class="km-label">{{ km.label }}</span>
                  <span class="km-value" :class="'km-' + (km.status || 'pass')">{{ km.value }}</span>
                </div>
              </div>
            </div>
          </div>

          <!-- 税局稽查视角 & 银行尽调视角 -->
          <div v-if="result.taxBureauView || result.bankFunderView" class="perspectives-grid">
            <div v-if="result.taxBureauView" class="perspective-card">
              <div class="perspective-header">
                <span class="perspective-title">
                  <i class="ri-shield-keyhole-line perspective-icon tax" />
                  税局稽查视角
                </span>
                <NTag
                  size="tiny"
                  :bordered="false"
                  :type="getTaxRiskMeta(result.taxBureauView.riskLevel).type"
                >
                  {{ getTaxRiskMeta(result.taxBureauView.riskLevel).text }}
                </NTag>
              </div>
              <p class="perspective-desc">{{ result.taxBureauView.details }}</p>
              <span
                v-if="!isBoss && result.taxBureauView.checkChain"
                class="perspective-chain"
              >
                命中规则：{{ result.taxBureauView.checkChain }}
              </span>
            </div>

            <div v-if="result.bankFunderView" class="perspective-card">
              <div class="perspective-header">
                <span class="perspective-title">
                  <i class="ri-bank-line perspective-icon bank" />
                  银行 / 资方尽调视角
                </span>
                <NTag
                  size="tiny"
                  :bordered="false"
                  :type="getBankCreditMeta(result.bankFunderView.creditLevel).type"
                >
                  {{ getBankCreditMeta(result.bankFunderView.creditLevel).text }}
                </NTag>
              </div>
              <p class="perspective-desc">{{ result.bankFunderView.details }}</p>
              <span
                v-if="!isBoss && result.bankFunderView.checkChain"
                class="perspective-chain"
              >
                影响规则：{{ result.bankFunderView.checkChain }}
              </span>
            </div>
          </div>
        </NCard>

        <!-- 2. 五维健康度矩阵（可点击联动筛选下方台账） -->
        <div class="section-title-bar">
          <h3 class="report-section-title">五维健康指标</h3>
          <span class="section-tip">点击任意维度卡片，可筛选下方对应的风险与扣分项</span>
        </div>
        <div class="dims-grid mb-4">
          <NCard
            v-for="dim in (result.dimensionDetails || [])"
            :key="dim.code"
            :bordered="false"
            class="report-card dim-card"
            :class="{ 'dim-card-active': selectedDimension === dim.code }"
            @click="toggleDimension(dim.code)"
          >
            <div class="dim-header">
              <span class="dim-name">{{ dim.name }}</span>
              <div class="dim-header-right">
                <span v-if="dimensionIssueCount(dim.code) > 0" class="dim-issue-count">
                  {{ dimensionIssueCount(dim.code) }} 项待理
                </span>
                <NTag
                  size="tiny"
                  :bordered="false"
                  :type="dim.status === 'pass' ? 'success' : (dim.status === 'warning' ? 'warning' : 'error')"
                >
                  {{ dim.score }}分
                </NTag>
              </div>
            </div>
            <div class="dim-bar">
              <div
                class="dim-fill"
                :style="{
                  width: Math.max(5, Math.min(100, dim.score)) + '%',
                  backgroundColor: dim.status === 'pass' ? '#0f7354' : (dim.status === 'warning' ? '#d97706' : '#dc2626')
                }"
              />
            </div>
            <div class="dim-fact">
              <i v-if="dim.status === 'pass'" class="ri-checkbox-circle-fill dim-fact-icon" />
              <i v-else class="ri-alert-fill dim-fact-icon warn" />
              <span>{{ dim.highlight }}</span>
            </div>
            <span class="dim-tip">{{ dim.tips }}</span>
          </NCard>
        </div>

        <!-- 3. 重点风险与扣分台账 (核心处理闭环) -->
        <NCard :bordered="false" class="report-card mb-4">
          <div class="ledger-header">
            <div>
              <div class="ledger-title-row">
                <h3 class="report-section-title" style="margin-bottom: 0;">
                  {{ isBoss ? '待处理隐患清单' : '合规扣分与风险排查台账' }}
                </h3>
                <NTag
                  v-if="selectedDimension"
                  size="small"
                  closable
                  type="info"
                  :bordered="false"
                  @close="selectedDimension = null"
                >
                  维度：{{ selectedDimensionName }}
                </NTag>
              </div>
              <span class="section-tip">按严重程度排序，区分「账面存量隐患」与「本月操作遗漏」，支持一键跳转处理</span>
            </div>
            <div class="ledger-controls">
              <div v-if="hasBalancePenalties && hasMonthlyPenalties" class="source-filter-pills">
                <button
                  type="button"
                  class="filter-pill"
                  :class="{ active: sourceFilter === 'all' }"
                  @click="sourceFilter = 'all'"
                >
                  全部 ({{ allPenalties.length }})
                </button>
                <button
                  type="button"
                  class="filter-pill"
                  :class="{ active: sourceFilter === 'balance' }"
                  @click="sourceFilter = 'balance'"
                >
                  账面存量
                </button>
                <button
                  type="button"
                  class="filter-pill"
                  :class="{ active: sourceFilter === 'monthly' }"
                  @click="sourceFilter = 'monthly'"
                >
                  本月动账
                </button>
              </div>
              <NTag size="small" :bordered="false" :type="allPenalties.length > 0 ? 'warning' : 'success'">
                {{ allPenalties.length > 0 ? `共扣减 ${totalDeduction} 分` : '全项满分通过' }}
              </NTag>
            </div>
          </div>

          <div v-if="filteredPenalties.length > 0" class="penalty-list">
            <div v-for="item in filteredPenalties" :key="item.id" class="penalty-row">
              <div class="penalty-badges">
                <NTag size="small" :bordered="false" :type="getSeverityTagType(item.severity)">
                  {{ getSeverityText(item.severity) }}
                </NTag>
                <span class="deduct-pill">-{{ item.deduction }}分</span>
                <span
                  class="source-pill"
                  :class="item.source === 'balance' ? 'source-balance' : 'source-monthly'"
                >
                  {{ item.source === 'balance' ? '账面存量' : '本月动账' }}
                </span>
                <span v-if="!isBoss && item.code" class="code-pill">{{ item.code }}</span>
              </div>

              <div class="penalty-main">
                <div class="penalty-title-line">
                  <span class="penalty-title">{{ penaltyTitle(item) }}</span>
                  <span v-if="item.amount" class="penalty-amount">{{ item.amount }}</span>
                </div>
                <span class="penalty-desc">{{ penaltyDesc(item) }}</span>
                <span v-if="item.estimatedExposure" class="penalty-exposure">
                  <i class="ri-error-warning-line" /> {{ item.estimatedExposure }}
                </span>
                <span v-if="!isBoss && item.legalBasis" class="penalty-legal">
                  依据：{{ item.legalBasis }}
                </span>
              </div>

              <div class="penalty-action">
                <NButton
                  v-if="penaltyRoute(item)"
                  size="small"
                  secondary
                  type="primary"
                  @click="handlePenaltyAction(item)"
                >
                  {{ item.actionLabel || '去处理' }}
                  <template #icon><i class="ri-arrow-right-line" /></template>
                </NButton>
              </div>
            </div>
          </div>
          <div v-else-if="allPenalties.length > 0" class="clean-pass-box">
            <i class="ri-filter-off-line clean-pass-icon" />
            <div>
              <span class="clean-pass-title">当前筛选条件下暂无扣分项</span>
              <span class="clean-pass-desc">
                <NButton text type="primary" size="small" @click="selectedDimension = null; sourceFilter = 'all'">
                  重置筛选查看全部 {{ allPenalties.length }} 项
                </NButton>
              </span>
            </div>
          </div>
          <div v-else class="clean-pass-box">
            <i class="ri-shield-check-fill clean-pass-icon" />
            <div>
              <span class="clean-pass-title">太棒了！当前未发现任何合规与账面存量扣分项</span>
              <span class="clean-pass-desc">记账分录完备、发票附着规范、往来科目清晰，请继续保持。</span>
            </div>
          </div>
        </NCard>

        <!-- 4. 已通过的体检项（默认折叠，按需展开核验） -->
        <NCard v-if="passedChecks.length > 0" :bordered="false" class="report-card mb-4 passed-card">
          <button
            type="button"
            class="passed-toggle-btn"
            @click="showPassedChecks = !showPassedChecks"
          >
            <div class="passed-toggle-left">
              <i class="ri-checkbox-circle-fill passed-ok-icon" />
              <span class="passed-toggle-title">已通过的 {{ passedChecks.length }} 项健康核验</span>
              <span class="passed-toggle-sub">涵盖账面余额与本月动账基础合规规则</span>
            </div>
            <i :class="showPassedChecks ? 'ri-arrow-up-s-line' : 'ri-arrow-down-s-line'" class="passed-arrow" />
          </button>

          <div v-if="showPassedChecks" class="passed-grid">
            <div v-for="chk in passedChecks" :key="`${chk.source}-${chk.code}`" class="passed-item">
              <div class="passed-item-head">
                <span class="passed-item-name">
                  <span v-if="!isBoss" class="passed-code">{{ chk.code }}</span>
                  {{ chk.name }}
                </span>
                <span class="passed-source-tag">
                  {{ chk.source === 'balance' ? '存量科目' : '本月动账' }}
                </span>
              </div>
              <span class="passed-item-obs">{{ chk.observed }}</span>
            </div>
          </div>
        </NCard>

        <!-- 5. 底部视角切换提示条（取代重复的 AI 点评卡片） -->
        <div class="view-switch-footer">
          <span class="view-switch-hint">
            {{
              isBoss
                ? '需要按会计科目编码（1221/2221/1405）、规则代号和法规依据逐项复核？'
                : '想切换为通俗易懂的老板大白话体检视角？'
            }}
          </span>
          <NButton
            size="small"
            secondary
            @click="viewStore.setMode(isBoss ? 'accounting' : 'boss')"
          >
            {{ isBoss ? '查看会计版合规体检' : '切换回企业健康体检' }}
          </NButton>
        </div>
      </template>

      <SoloEmpty
        v-else-if="!loading"
        title="暂无健康体检数据"
        description="请确认当月是否有录入凭证或流水记录。"
        icon="ri-pulse-line"
      />
    </NSpin>
  </div>
</template>

<style scoped>
.mb-4 { margin-bottom: 16px; }

/* Hero */
.hero-card {
  padding: 16px 20px;
}
.hero-layout {
  display: flex;
  align-items: center;
  gap: 28px;
}
.hero-gauge-col {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}
.gauge-sub {
  font-size: 12px;
  color: var(--solo-text-muted);
  margin-top: -12px;
}
.hero-info-col {
  flex: 1;
}
.hero-title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}
.hero-score-val {
  font-size: 30px;
  font-weight: 800;
  color: var(--solo-text-primary);
  letter-spacing: -0.5px;
  font-variant-numeric: tabular-nums;
}
.hero-level-tag {
  font-weight: 600;
  border-radius: 4px;
}
.scan-coverage-pill {
  font-size: 11px;
  color: var(--solo-primary, #1747b0);
  background: rgba(23, 71, 176, 0.08);
  padding: 2px 8px;
  border-radius: 999px;
  font-weight: 500;
}
.hero-summary {
  font-size: 14px;
  line-height: 1.6;
  color: var(--solo-text-secondary);
  margin: 8px 0 14px;
}
.hero-metrics-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
}
.hero-metric-item {
  padding: 8px 14px;
  background: var(--solo-bg-page);
  border-radius: var(--solo-radius-sm);
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 124px;
}
.km-label {
  font-size: 11px;
  color: var(--solo-text-muted);
}
.km-value {
  font-size: 15px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}
.km-pass { color: var(--solo-income, #0f7354); }
.km-warning { color: var(--solo-warning, #d97706); }
.km-danger { color: var(--solo-expense, #bd3d3d); }

/* Perspectives */
.perspectives-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
  margin-top: 18px;
  padding-top: 16px;
  border-top: 1px solid var(--solo-border-light);
}
.perspective-card {
  padding: 12px 14px;
  background: var(--solo-bg-page);
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius-sm);
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.perspective-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}
.perspective-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  color: var(--solo-text-primary);
}
.perspective-icon {
  font-size: 15px;
}
.perspective-icon.tax { color: #d97706; }
.perspective-icon.bank { color: #1747b0; }
.perspective-desc {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--solo-text-secondary);
}
.perspective-chain {
  font-size: 11px;
  color: var(--solo-text-muted);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}

/* Section Header */
.section-title-bar {
  display: flex;
  align-items: baseline;
  gap: 10px;
  margin-bottom: 12px;
}
.section-tip {
  font-size: 12px;
  color: var(--solo-text-muted);
}

/* Dimensions Grid */
.dims-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(210px, 1fr));
  gap: 12px;
}
.dim-card {
  padding: 15px;
  display: flex;
  flex-direction: column;
  gap: 9px;
  cursor: pointer;
  border: 1px solid transparent;
  transition: border-color 0.2s ease, box-shadow 0.2s ease;
}
.dim-card:hover {
  border-color: rgba(23, 71, 176, 0.28);
}
.dim-card-active {
  border-color: var(--solo-primary, #1747b0);
  box-shadow: 0 0 0 2px rgba(23, 71, 176, 0.1);
}
.dim-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 6px;
}
.dim-header-right {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.dim-issue-count {
  font-size: 11px;
  color: #b45309;
  font-weight: 500;
}
.dim-name {
  font-size: 14px;
  font-weight: 600;
  color: var(--solo-text-primary);
}
.dim-bar {
  height: 6px;
  background: #f1f5f9;
  border-radius: 999px;
  overflow: hidden;
}
.dim-fill {
  height: 100%;
  border-radius: 999px;
  transition: width 0.4s ease;
}
.dim-fact {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  font-weight: 500;
  color: var(--solo-text-primary);
}
.dim-fact-icon {
  font-size: 14px;
  color: #0f7354;
  flex-shrink: 0;
}
.dim-fact-icon.warn {
  color: #d97706;
}
.dim-tip {
  font-size: 11px;
  color: var(--solo-text-muted);
  line-height: 1.4;
}

/* Penalties Ledger */
.ledger-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: 16px;
}
.ledger-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 2px;
}
.ledger-controls {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.source-filter-pills {
  display: inline-flex;
  background: var(--solo-bg-page);
  padding: 2px;
  border-radius: 6px;
  border: 1px solid var(--solo-border-light);
}
.filter-pill {
  border: none;
  background: transparent;
  padding: 3px 10px;
  font-size: 12px;
  color: var(--solo-text-secondary);
  border-radius: 4px;
  cursor: pointer;
  transition: all 0.15s ease;
}
.filter-pill.active {
  background: #fff;
  color: var(--solo-primary, #1747b0);
  font-weight: 600;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.06);
}
.penalty-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.penalty-row {
  display: flex;
  align-items: flex-start;
  gap: 14px;
  padding: 13px 15px;
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius-sm);
}
.penalty-badges {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  flex-shrink: 0;
  padding-top: 1px;
}
.deduct-pill {
  font-size: 12px;
  font-weight: 700;
  color: #bd3d3d;
  background: rgba(189, 61, 61, 0.08);
  padding: 2px 6px;
  border-radius: 4px;
  font-variant-numeric: tabular-nums;
}
.source-pill {
  font-size: 11px;
  padding: 2px 6px;
  border-radius: 4px;
  font-weight: 500;
}
.source-balance {
  color: #1747b0;
  background: rgba(23, 71, 176, 0.08);
}
.source-monthly {
  color: #475569;
  background: #f1f5f9;
}
.code-pill {
  font-size: 11px;
  color: #64748b;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  padding: 1px 5px;
  border-radius: 4px;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}
.penalty-main {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}
.penalty-title-line {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 8px;
}
.penalty-title {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--solo-text-primary);
}
.penalty-amount {
  font-size: 12.5px;
  font-weight: 700;
  color: #bd3d3d;
  font-variant-numeric: tabular-nums;
}
.penalty-desc {
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--solo-text-secondary);
}
.penalty-exposure {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  color: #b45309;
  font-weight: 500;
}
.penalty-legal {
  font-size: 11.5px;
  color: var(--solo-text-muted);
}
.penalty-action {
  flex-shrink: 0;
  align-self: center;
}
.clean-pass-box {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 18px 20px;
  background: rgba(15, 115, 84, 0.05);
  border-radius: var(--solo-radius-sm);
  border: 1px dashed rgba(15, 115, 84, 0.25);
}
.clean-pass-icon {
  font-size: 30px;
  color: #0f7354;
}
.clean-pass-title {
  display: block;
  font-size: 14px;
  font-weight: 600;
  color: #0f7354;
}
.clean-pass-desc {
  display: block;
  font-size: 12px;
  color: var(--solo-text-muted);
  margin-top: 2px;
}

/* Passed Checks */
.passed-card {
  padding: 4px 8px;
}
.passed-toggle-btn {
  width: 100%;
  border: none;
  background: transparent;
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 10px 8px;
  cursor: pointer;
  text-align: left;
}
.passed-toggle-left {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.passed-ok-icon {
  font-size: 16px;
  color: #0f7354;
}
.passed-toggle-title {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--solo-text-primary);
}
.passed-toggle-sub {
  font-size: 12px;
  color: var(--solo-text-muted);
}
.passed-arrow {
  font-size: 18px;
  color: var(--solo-text-muted);
}
.passed-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  padding: 8px 8px 12px;
  border-top: 1px solid var(--solo-border-light);
}
.passed-item {
  padding: 10px 12px;
  background: var(--solo-bg-page);
  border-radius: var(--solo-radius-sm);
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.passed-item-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 6px;
}
.passed-item-name {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--solo-text-primary);
}
.passed-code {
  font-size: 11px;
  color: #64748b;
  margin-right: 4px;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}
.passed-source-tag {
  font-size: 11px;
  color: #0f7354;
  background: rgba(15, 115, 84, 0.08);
  padding: 1px 6px;
  border-radius: 4px;
  flex-shrink: 0;
}
.passed-item-obs {
  font-size: 12px;
  color: var(--solo-text-secondary);
  line-height: 1.45;
}

/* Bottom View Switch Footer */
.view-switch-footer {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  padding: 14px 18px;
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius-md, 10px);
}
.view-switch-hint {
  font-size: 12.5px;
  color: var(--solo-text-muted);
}

@media (max-width: 768px) {
  .hero-layout {
    flex-direction: column;
    align-items: flex-start;
    gap: 16px;
  }
  .perspectives-grid,
  .passed-grid {
    grid-template-columns: 1fr;
  }
  .penalty-row {
    flex-direction: column;
  }
  .penalty-action {
    align-self: flex-start;
  }
  .view-switch-footer {
    flex-direction: column;
    align-items: flex-start;
  }
}
</style>
