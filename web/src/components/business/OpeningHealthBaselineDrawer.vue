<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script lang="ts">
export interface OpeningHealthBaselineDimension {
  key: string
  name: string
  score: number | null
  status: 'HEALTHY' | 'ATTENTION' | 'HIGH_ATTENTION' | 'NA' | string
  statusLabel: string
  issueCount: number
}

export interface OpeningHealthBaselineItem {
  code: string
  tier: 'focus' | 'notice' | string
  severity: 'HIGH' | 'MEDIUM' | 'LOW' | 'INFO' | string
  dimension: string
  deduction: number
  amount: string | number | null
  bossTitle: string
  bossDesc: string
  bossSuggestion: string
  accountingTitle: string
  accountingDesc: string
  accountingSuggestion: string
  ctaLabel: string | null
  ctaRouteBoss: string | null
  ctaRouteAccounting: string | null
  legalBasis: string | null
  estimatedExposure: string | null
}

export interface OpeningHealthBaselinePassedCheck {
  code: string
  name: string
  dimension: string
  observed: string
}

export interface OpeningBaselineAiFinding {
  severity: 'HIGH' | 'MEDIUM' | 'LOW' | string
  accountCodes: string[]
  amount?: string
  bossTitle: string
  bossDesc: string
  bossSuggestion: string
  accountingTitle: string
  accountingDesc: string
  accountingSuggestion: string
}

export interface OpeningBaselineAiReview {
  status: 'ready' | 'fallback' | 'disabled' | string
  summaryBoss: string
  summaryAccounting: string
  findings: OpeningBaselineAiFinding[]
}

export interface OpeningHealthBaseline {
  schemaVersion: string
  engineVersion: string
  status: 'ready' | 'skipped' | string
  skipReason: string | null
  generatedAt: string
  startPeriod: string
  fiscalYear: number
  generation: number
  companyProfile: {
    companyType: string
    accountingStandard: string
    vatType: string
    period: string
  }
  totalScore: number | null
  healthLevel: 'CLEAN_START' | 'HEALTHY' | 'HEALTHY_WITH_FOCUS' | 'ATTENTION' | 'HIGH_ATTENTION' | string
  levelLabel: string
  summaryBoss: string
  summaryAccounting: string
  disclaimer: string
  counts: {
    focus: number
    notice: number
    passed: number
  }
  dimensions: OpeningHealthBaselineDimension[]
  items: OpeningHealthBaselineItem[]
  passedChecks: OpeningHealthBaselinePassedCheck[]
  aiReview?: OpeningBaselineAiReview | null
}
</script>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import {
  NButton,
  NCollapse,
  NCollapseItem,
  NDrawer,
  NDrawerContent,
  NSpin,
  NTag,
  useMessage,
} from 'naive-ui'
import { saveWorkpaperPdf } from '@/utils/workpaperImage'
import type { OpeningBaselineExportFormat } from '@/utils/openingView'

const props = withDefaults(
  defineProps<{
    show: boolean
    baseline: OpeningHealthBaseline | null
    isBoss?: boolean
    isPreview?: boolean
    aiLoading?: boolean
    companyName?: string
    voucherNo?: string
    exportRequired?: boolean
    exportedFormat?: OpeningBaselineExportFormat | null
    showLockAction?: boolean
    lockActionLabel?: string
    lockActionLoading?: boolean
  }>(),
  {
    isBoss: false,
    isPreview: false,
    aiLoading: false,
    companyName: '',
    voucherNo: '',
    exportRequired: false,
    exportedFormat: null,
    showLockAction: false,
    lockActionLabel: '下一步：确认并锁定期初',
    lockActionLoading: false,
  },
)

const emit = defineEmits<{
  (e: 'update:show', value: boolean): void
  (e: 'exported', format: OpeningBaselineExportFormat): void
  (e: 'proceed-lock'): void
}>()

const router = useRouter()
const message = useMessage()
const workpaperRef = ref<HTMLElement | null>(null)
const exportingPdf = ref(false)

const exportSatisfied = computed(() => !props.exportRequired || Boolean(props.exportedFormat))

const visible = computed({
  get: () => props.show,
  set: (val: boolean) => emit('update:show', val),
})

const focusItems = computed(() =>
  (props.baseline?.items || []).filter((item) => item.tier === 'focus'),
)

const noticeItems = computed(() =>
  (props.baseline?.items || []).filter((item) => item.tier !== 'focus'),
)

const passedChecks = computed(() => props.baseline?.passedChecks || [])

const summaryText = computed(() => {
  if (!props.baseline) return ''
  return props.isBoss ? props.baseline.summaryBoss : props.baseline.summaryAccounting
})

const formattedGeneratedAt = computed(() => {
  const raw = props.baseline?.generatedAt
  if (!raw) return ''
  const d = new Date(raw)
  if (Number.isNaN(d.getTime())) return raw
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
})

function levelTagType(level: string): 'success' | 'info' | 'warning' | 'error' | 'default' {
  if (level === 'CLEAN_START' || level === 'HEALTHY') return 'success'
  if (level === 'HEALTHY_WITH_FOCUS') return 'info'
  if (level === 'ATTENTION') return 'warning'
  if (level === 'HIGH_ATTENTION') return 'error'
  return 'default'
}

function dimensionTone(status: string): 'healthy' | 'attention' | 'high' | 'na' {
  if (status === 'HEALTHY') return 'healthy'
  if (status === 'ATTENTION') return 'attention'
  if (status === 'HIGH_ATTENTION') return 'high'
  return 'na'
}

function severityLabel(severity: string, tier: string): string {
  if (tier !== 'focus') return '常规提示'
  if (severity === 'HIGH') return '重点关注'
  if (severity === 'MEDIUM') return '建议关注'
  return '关注事项'
}

function severityTagType(severity: string, tier: string): 'error' | 'warning' | 'info' | 'default' {
  if (tier !== 'focus') return 'info'
  if (severity === 'HIGH') return 'error'
  if (severity === 'MEDIUM') return 'warning'
  return 'info'
}

function formatAmount(val: string | number | null | undefined): string {
  if (val === null || val === undefined) return ''
  if (typeof val === 'string') {
    return val.trim()
  }
  if (!Number.isFinite(val)) return ''
  return `¥${Math.abs(val).toLocaleString('zh-CN', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`
}

function itemRoute(item: OpeningHealthBaselineItem): string | null {
  return props.isBoss ? item.ctaRouteBoss : item.ctaRouteAccounting
}

function handleNavigate(item: OpeningHealthBaselineItem) {
  const target = itemRoute(item)
  if (!target) return
  visible.value = false
  void router.push(target)
}

function buildExportSerial(): string {
  if (!props.baseline) return ''
  const periodPart = (props.baseline.startPeriod || String(props.baseline.fiscalYear)).replace(/[^0-9A-Za-z-]/g, '')
  const genPart = props.baseline.generation > 1 ? `_g${props.baseline.generation}` : ''
  return `${periodPart}${genPart}`
}

async function handleExportPdf() {
  if (!workpaperRef.value || !props.baseline || exportingPdf.value) return
  exportingPdf.value = true
  try {
    await saveWorkpaperPdf(workpaperRef.value, buildExportSerial(), 2, 'SoloBooks期初健康基线')
    emit('exported', 'pdf')
    message.success('已导出期初余额排查底稿 PDF')
  } catch {
    message.error('导出底稿 PDF 失败，请稍后重试')
  } finally {
    exportingPdf.value = false
  }
}
</script>

<template>
  <NDrawer
    v-model:show="visible"
    :width="660"
    placement="right"
    :trap-focus="false"
    class="baseline-drawer"
  >
    <NDrawerContent closable :native-scrollbar="false">
      <template #header>
        <div class="drawer-header">
          <div class="drawer-header-left">
            <span class="drawer-title">{{ isPreview ? '启用前期初体检（预览）' : '期初健康基线底稿' }}</span>
            <NTag
              v-if="baseline"
              size="small"
              :bordered="false"
              :type="levelTagType(baseline.healthLevel)"
            >
              {{ baseline.levelLabel }}
            </NTag>
            <span v-if="isPreview" class="gen-pill">锁账后自动固化留痕</span>
            <span v-else-if="baseline && baseline.generation > 1" class="gen-pill">
              第 {{ baseline.generation }} 版
            </span>
          </div>
        </div>
      </template>

      <div v-if="baseline" ref="workpaperRef" class="workpaper-sheet">
        <!-- 底稿抬头元信息 -->
        <div class="workpaper-head">
          <div class="workpaper-head-main">
            <div class="workpaper-brand">
              <i class="ri-shield-check-line" aria-hidden="true" />
              <span>SoloBooks 梭罗记账 · 期初健康基线快照</span>
            </div>
            <h3 class="workpaper-company">{{ companyName || '当前账套' }}</h3>
          </div>
          <div class="workpaper-meta-grid">
            <div class="meta-cell">
              <span class="meta-label">启用期间</span>
              <span class="meta-val">{{ baseline.startPeriod }}</span>
            </div>
            <div v-if="voucherNo" class="meta-cell">
              <span class="meta-label">关联期初凭证</span>
              <span class="meta-val">{{ voucherNo }}</span>
            </div>
            <div class="meta-cell">
              <span class="meta-label">建账口径</span>
              <span class="meta-val">
                {{ baseline.companyProfile.vatType }} · {{ baseline.companyProfile.accountingStandard }}
              </span>
            </div>
            <div class="meta-cell">
              <span class="meta-label">快照时间</span>
              <span class="meta-val">{{ formattedGeneratedAt }}</span>
            </div>
          </div>
        </div>

        <!-- 风险边界与留痕说明 -->
        <div class="boundary-banner">
          <i class="ri-information-line" aria-hidden="true" />
          <p>{{ baseline.disclaimer }}</p>
        </div>

        <!-- 场景 A：新设/极简期初跳过态 -->
        <div v-if="baseline.status === 'skipped'" class="clean-start-card">
          <div class="clean-start-icon">
            <i class="ri-seedling-line" aria-hidden="true" />
          </div>
          <div class="clean-start-body">
            <h4>{{ baseline.levelLabel }}</h4>
            <p>{{ summaryText }}</p>
            <span class="clean-start-note">
              当前期初无历史遗留科目风险，后续业务记账将从干净基线连续起算。
            </span>
          </div>
        </div>

        <!-- 场景 B：标准基线报告 -->
        <template v-else>
          <!-- 总览评分卡 -->
          <div class="score-hero-card">
            <div class="score-left">
              <span class="score-caption">期初健康分</span>
              <div class="score-number-row">
                <strong class="score-number" :class="`level-${baseline.healthLevel.toLowerCase()}`">
                  {{ baseline.totalScore ?? '—' }}
                </strong>
                <span class="score-unit">/ 100</span>
              </div>
              <NTag size="small" :bordered="false" :type="levelTagType(baseline.healthLevel)">
                {{ baseline.levelLabel }}
              </NTag>
            </div>
            <div class="score-right">
              <p class="score-summary">{{ summaryText }}</p>
              <div class="count-stats">
                <span class="count-stat is-focus">
                  重点关注 <strong>{{ baseline.counts.focus }}</strong>
                </span>
                <span class="count-sep" aria-hidden="true">·</span>
                <span class="count-stat is-notice">
                  常规提示 <strong>{{ baseline.counts.notice }}</strong>
                </span>
                <span class="count-sep" aria-hidden="true">·</span>
                <span class="count-stat is-passed">
                  已通过核验 <strong>{{ baseline.counts.passed }}</strong>
                </span>
              </div>
            </div>
          </div>

          <!-- 四维健康分布 -->
          <div v-if="baseline.dimensions.length > 0" class="section-block">
            <div class="section-title-row">
              <h4>四维基线概览</h4>
              <span class="section-sub">基于启用前资产负债期初余额</span>
            </div>
            <div class="dimensions-grid">
              <div
                v-for="dim in baseline.dimensions"
                :key="dim.key"
                class="dimension-card"
                :class="`tone-${dimensionTone(dim.status)}`"
              >
                <div class="dim-top">
                  <span class="dim-name">{{ dim.name }}</span>
                  <span class="dim-status">{{ dim.statusLabel }}</span>
                </div>
                <div class="dim-bottom">
                  <strong class="dim-score">
                    {{ dim.score !== null && dim.score !== undefined ? `${dim.score} 分` : '—' }}
                  </strong>
                  <span class="dim-issues">
                    {{ dim.issueCount > 0 ? `${dim.issueCount} 项待关注` : '未发现异常' }}
                  </span>
                </div>
              </div>
            </div>
          </div>

          <!-- 重点关注事项 -->
          <div v-if="focusItems.length > 0" class="section-block">
            <div class="section-title-row">
              <h4>启用前重点关注（{{ focusItems.length }}）</h4>
              <span class="section-sub">建议在启用后按序核清，不改动已锁定期初</span>
            </div>
            <div class="items-list">
              <div
                v-for="item in focusItems"
                :key="item.code"
                class="finding-card is-focus"
              >
                <div class="finding-head">
                  <div class="finding-title-group">
                    <NTag
                      size="tiny"
                      :bordered="false"
                      :type="severityTagType(item.severity, item.tier)"
                    >
                      {{ severityLabel(item.severity, item.tier) }}
                    </NTag>
                    <strong class="finding-title">
                      {{ isBoss ? item.bossTitle : item.accountingTitle }}
                    </strong>
                  </div>
                  <span v-if="formatAmount(item.amount)" class="finding-amount">
                    {{ formatAmount(item.amount) }}
                  </span>
                </div>

                <p class="finding-desc">
                  {{ isBoss ? item.bossDesc : item.accountingDesc }}
                </p>

                <div class="finding-suggestion">
                  <span class="suggestion-label">后续建议</span>
                  <span class="suggestion-text">
                    {{ isBoss ? item.bossSuggestion : item.accountingSuggestion }}
                  </span>
                </div>

                <div
                  v-if="(!isBoss && (item.legalBasis || item.estimatedExposure)) || (item.ctaLabel && itemRoute(item))"
                  class="finding-footer"
                >
                  <div v-if="!isBoss && (item.legalBasis || item.estimatedExposure)" class="finding-meta">
                    <span v-if="item.estimatedExposure" class="meta-chip">
                      参考敞口：{{ item.estimatedExposure }}
                    </span>
                    <span v-if="item.legalBasis" class="meta-basis">
                      依据：{{ item.legalBasis }}
                    </span>
                  </div>
                  <NButton
                    v-if="item.ctaLabel && itemRoute(item)"
                    size="tiny"
                    type="primary"
                    secondary
                    @click="handleNavigate(item)"
                  >
                    {{ item.ctaLabel }}
                    <template #icon><i class="ri-arrow-right-line" /></template>
                  </NButton>
                </div>
              </div>
            </div>
          </div>

          <!-- 深度语义复核 -->
          <div v-if="aiLoading || baseline.aiReview" class="section-block ai-review-section">
            <div class="section-title-row">
              <h4 class="ai-section-heading">
                <i class="ri-search-eye-line" aria-hidden="true" />
                深度语义复核
              </h4>
              <span class="section-sub">基于客商明细识别串户、错挂与潜藏风险 · 不改动确定性评分</span>
            </div>

            <div v-if="aiLoading && !baseline.aiReview" data-export-exclude="true" class="ai-loading-card">
              <NSpin size="small" />
              <span>正在结合客商明细与行业习惯进行语义深度复核...</span>
            </div>

            <template v-else-if="baseline.aiReview">
              <div v-if="(isBoss ? baseline.aiReview.summaryBoss : baseline.aiReview.summaryAccounting)" class="ai-summary-card">
                <i class="ri-file-text-line" aria-hidden="true" />
                <p>{{ isBoss ? baseline.aiReview.summaryBoss : baseline.aiReview.summaryAccounting }}</p>
              </div>

              <div v-if="baseline.aiReview.findings && baseline.aiReview.findings.length > 0" class="items-list">
                <div
                  v-for="(af, idx) in baseline.aiReview.findings"
                  :key="`${af.bossTitle}-${idx}`"
                  class="finding-card is-ai"
                >
                  <div class="finding-head">
                    <div class="finding-title-group">
                      <NTag
                        size="tiny"
                        :bordered="false"
                        :type="severityTagType(af.severity, 'focus')"
                      >
                        补充识别
                      </NTag>
                      <strong class="finding-title">
                        {{ isBoss ? af.bossTitle : af.accountingTitle }}
                      </strong>
                      <span
                        v-for="ac in (af.accountCodes || [])"
                        :key="ac"
                        class="ai-code-pill"
                      >
                        {{ ac }}
                      </span>
                    </div>
                    <span v-if="formatAmount(af.amount)" class="finding-amount">
                      {{ formatAmount(af.amount) }}
                    </span>
                  </div>

                  <p class="finding-desc">
                    {{ isBoss ? af.bossDesc : af.accountingDesc }}
                  </p>

                  <div v-if="(isBoss ? af.bossSuggestion : af.accountingSuggestion)" class="finding-suggestion">
                    <span class="suggestion-label">启用后建议</span>
                    <span class="suggestion-text">
                      {{ isBoss ? af.bossSuggestion : af.accountingSuggestion }}
                    </span>
                  </div>
                </div>
              </div>
            </template>
          </div>

          <!-- 常规提示事项 -->
          <div v-if="noticeItems.length > 0" class="section-block">
            <div class="section-title-row">
              <h4>常规提示与核对项（{{ noticeItems.length }}）</h4>
              <span class="section-sub">不影响期初合规，可结合日常对账逐步完善</span>
            </div>
            <div class="items-list">
              <div
                v-for="item in noticeItems"
                :key="item.code"
                class="finding-card is-notice"
              >
                <div class="finding-head">
                  <div class="finding-title-group">
                    <NTag size="tiny" :bordered="false" type="info">
                      常规提示
                    </NTag>
                    <strong class="finding-title">
                      {{ isBoss ? item.bossTitle : item.accountingTitle }}
                    </strong>
                  </div>
                  <span v-if="formatAmount(item.amount)" class="finding-amount">
                    {{ formatAmount(item.amount) }}
                  </span>
                </div>

                <p class="finding-desc">
                  {{ isBoss ? item.bossDesc : item.accountingDesc }}
                </p>

                <div class="finding-suggestion">
                  <span class="suggestion-label">后续建议</span>
                  <span class="suggestion-text">
                    {{ isBoss ? item.bossSuggestion : item.accountingSuggestion }}
                  </span>
                </div>

                <div v-if="item.ctaLabel && itemRoute(item)" class="finding-footer is-end">
                  <NButton
                    size="tiny"
                    quaternary
                    type="primary"
                    @click="handleNavigate(item)"
                  >
                    {{ item.ctaLabel }}
                    <template #icon><i class="ri-arrow-right-line" /></template>
                  </NButton>
                </div>
              </div>
            </div>
          </div>

          <!-- 已通过核验项 -->
          <div v-if="passedChecks.length > 0" class="section-block">
            <NCollapse :default-expanded-names="focusItems.length === 0 && noticeItems.length === 0 ? ['passed'] : []">
              <NCollapseItem name="passed">
                <template #header>
                  <span class="passed-collapse-title">
                    <i class="ri-checkbox-circle-line" aria-hidden="true" />
                    已通过核验项（{{ passedChecks.length }}）
                  </span>
                </template>
                <div class="passed-list">
                  <div v-for="chk in passedChecks" :key="chk.code" class="passed-row">
                    <span class="passed-name">{{ chk.name }}</span>
                    <span class="passed-observed">{{ chk.observed }}</span>
                  </div>
                </div>
              </NCollapseItem>
            </NCollapse>
          </div>
        </template>

        <!-- 底稿页脚留痕 -->
        <div class="workpaper-footer">
          <span>引擎版本：{{ baseline.engineVersion }} · Schema v{{ baseline.schemaVersion }}</span>
          <span>{{ isPreview ? '当前为锁账前实时预览，确认锁定期初后将随期初凭证永久留痕归档' : '本底稿随期初凭证永久留痕归档，可随时回溯对照' }}</span>
        </div>
      </div>

      <template v-if="baseline" #footer>
        <div class="drawer-lock-footer">
          <div
            v-if="isPreview && showLockAction"
            class="drawer-lock-status"
            :class="{ 'is-blocked': !exportSatisfied, 'is-done': Boolean(exportedFormat) }"
          >
            <i
              :class="!exportSatisfied ? 'ri-lock-line' : (exportedFormat ? 'ri-checkbox-circle-line' : 'ri-shield-check-line')"
              aria-hidden="true"
            />
            <span v-if="!exportSatisfied">请先导出 PDF 底稿后锁定期初</span>
            <span v-else-if="exportedFormat">已导出 PDF 底稿，可锁定期初</span>
            <span v-else>无重点阻断项，可直接锁定期初</span>
          </div>
          <span v-else class="drawer-lock-status">支持导出 PDF 底稿留档</span>
          <div class="drawer-footer-actions">
            <NButton
              size="small"
              :type="!exportSatisfied || !(isPreview && showLockAction) ? 'primary' : 'default'"
              :secondary="exportSatisfied && isPreview && showLockAction"
              :loading="exportingPdf"
              @click="handleExportPdf"
            >
              <template #icon><i class="ri-file-pdf-2-line" /></template>
              导出 PDF
            </NButton>
            <NButton
              v-if="isPreview && showLockAction"
              :type="exportSatisfied ? 'primary' : 'default'"
              size="small"
              :disabled="!exportSatisfied || exportingPdf"
              :loading="lockActionLoading"
              @click="emit('proceed-lock')"
            >
              {{ lockActionLabel }}
            </NButton>
          </div>
        </div>
      </template>
    </NDrawerContent>
  </NDrawer>
</template>

<style scoped>
.drawer-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
  padding-right: 8px;
}

.drawer-lock-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
  flex-wrap: wrap;
}

.drawer-footer-actions {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.drawer-lock-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: var(--solo-text-secondary);
}

.drawer-lock-status.is-blocked {
  color: var(--solo-warning);
  font-weight: 500;
}

.drawer-lock-status.is-done {
  color: var(--solo-income);
  font-weight: 500;
}

.drawer-header-left {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.drawer-title {
  font-size: 15px;
  font-weight: 650;
  color: var(--solo-text-primary);
}

.gen-pill {
  font-size: 11px;
  padding: 1px 7px;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
}

.workpaper-sheet {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 4px 2px 12px;
  background: var(--solo-bg-card);
}

.workpaper-head {
  padding: 16px;
  border-radius: var(--solo-radius-lg);
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-page);
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.workpaper-head-main {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.workpaper-brand {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  font-weight: 600;
  color: var(--solo-primary);
}

.workpaper-company {
  margin: 0;
  font-size: 17px;
  font-weight: 700;
  color: var(--solo-text-primary);
}

.workpaper-meta-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px 14px;
  padding-top: 10px;
  border-top: 1px dashed var(--solo-border-light);
}

.meta-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.meta-label {
  font-size: 11px;
  color: var(--solo-text-muted);
}

.meta-val {
  font-size: 12.5px;
  font-weight: 500;
  color: var(--solo-text-primary);
  font-variant-numeric: tabular-nums;
}

.boundary-banner {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 10px 14px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-page);
  border: 1px solid var(--solo-border-light);
  color: var(--solo-text-secondary);
  font-size: 12px;
  line-height: 1.6;
}

.boundary-banner i {
  font-size: 15px;
  color: var(--solo-text-muted);
  margin-top: 2px;
  flex-shrink: 0;
}

.boundary-banner p {
  margin: 0;
}

.clean-start-card {
  display: flex;
  align-items: flex-start;
  gap: 14px;
  padding: 18px;
  border-radius: var(--solo-radius-lg);
  border: 1px solid var(--solo-border);
  background: var(--solo-income-bg);
}

.clean-start-icon {
  width: 38px;
  height: 38px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-card);
  color: var(--solo-income);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 20px;
  flex-shrink: 0;
}

.clean-start-body {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.clean-start-body h4 {
  margin: 0;
  font-size: 15px;
  font-weight: 650;
  color: var(--solo-text-primary);
}

.clean-start-body p {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--solo-text-primary);
}

.clean-start-note {
  font-size: 12px;
  color: var(--solo-text-secondary);
}

.score-hero-card {
  display: flex;
  align-items: stretch;
  gap: 18px;
  padding: 16px 18px;
  border-radius: var(--solo-radius-lg);
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-card);
}

.score-left {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  justify-content: center;
  gap: 6px;
  min-width: 112px;
  padding-right: 16px;
  border-right: 1px solid var(--solo-border-light);
}

.score-caption {
  font-size: 11.5px;
  color: var(--solo-text-muted);
}

.score-number-row {
  display: flex;
  align-items: baseline;
  gap: 3px;
  font-variant-numeric: tabular-nums;
}

.score-number {
  font-size: 32px;
  line-height: 1;
  font-weight: 750;
  color: var(--solo-text-primary);
}

.score-number.level-healthy,
.score-number.level-clean_start {
  color: var(--solo-income);
}

.score-number.level-healthy_with_focus {
  color: var(--solo-primary);
}

.score-number.level-attention {
  color: var(--solo-warning);
}

.score-number.level-high_attention {
  color: var(--solo-expense);
}

.score-unit {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.score-right {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 10px;
}

.score-summary {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--solo-text-primary);
}

.count-stats {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 12px;
  color: var(--solo-text-secondary);
  font-variant-numeric: tabular-nums;
}

.count-stat strong {
  font-weight: 650;
  margin-left: 2px;
}

.count-stat.is-focus strong {
  color: var(--solo-warning);
}

.count-stat.is-notice strong {
  color: var(--solo-text-primary);
}

.count-stat.is-passed strong {
  color: var(--solo-income);
}

.count-sep {
  color: var(--solo-border);
}

.section-block {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.section-title-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.section-title-row h4 {
  margin: 0;
  font-size: 14px;
  font-weight: 650;
  color: var(--solo-text-primary);
}

.section-sub {
  font-size: 11.5px;
  color: var(--solo-text-muted);
}

.dimensions-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.dimension-card {
  padding: 12px 14px;
  border-radius: var(--solo-radius);
  border: 1px solid var(--solo-border-light);
  background: var(--solo-bg-page);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.dim-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.dim-name {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--solo-text-primary);
}

.dim-status {
  font-size: 11px;
  font-weight: 600;
  padding: 1px 7px;
  border-radius: var(--solo-radius-pill);
}

.dimension-card.tone-healthy .dim-status {
  background: var(--solo-income-bg);
  color: var(--solo-income);
}

.dimension-card.tone-attention .dim-status {
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
}

.dimension-card.tone-high .dim-status {
  background: var(--solo-expense-bg);
  color: var(--solo-expense);
}

.dimension-card.tone-na .dim-status {
  background: var(--solo-bg-soft);
  color: var(--solo-text-muted);
}

.dim-bottom {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
}

.dim-score {
  font-size: 15px;
  font-weight: 700;
  color: var(--solo-text-primary);
  font-variant-numeric: tabular-nums;
}

.dim-issues {
  font-size: 11.5px;
  color: var(--solo-text-muted);
}

.items-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.finding-card {
  padding: 14px 15px;
  border-radius: var(--solo-radius);
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-card);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.finding-card.is-focus {
  background: var(--solo-bg-card);
}

.finding-card.is-notice {
  background: var(--solo-bg-page);
}

.finding-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.finding-title-group {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.finding-title {
  font-size: 13.5px;
  font-weight: 650;
  color: var(--solo-text-primary);
}

.finding-amount {
  font-size: 13px;
  font-weight: 700;
  color: var(--solo-text-primary);
  font-variant-numeric: tabular-nums;
}

.finding-desc {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--solo-text-secondary);
}

.finding-suggestion {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 8px 10px;
  border-radius: var(--solo-radius-sm);
  background: var(--solo-bg-soft);
  font-size: 12px;
  line-height: 1.55;
}

.suggestion-label {
  font-weight: 650;
  color: var(--solo-primary);
  white-space: nowrap;
  flex-shrink: 0;
}

.suggestion-text {
  color: var(--solo-text-primary);
}

.finding-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding-top: 4px;
}

.finding-footer.is-end {
  justify-content: flex-end;
}

.finding-meta {
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 11.5px;
  color: var(--solo-text-muted);
}

.meta-chip {
  color: var(--solo-text-secondary);
  font-weight: 500;
}

.passed-collapse-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  color: var(--solo-income);
}

.passed-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.passed-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 6px 10px;
  border-radius: var(--solo-radius-sm);
  background: var(--solo-bg-page);
  font-size: 12px;
}

.passed-name {
  font-weight: 500;
  color: var(--solo-text-primary);
}

.passed-observed {
  color: var(--solo-text-secondary);
  font-variant-numeric: tabular-nums;
}

.ai-section-heading {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.ai-section-heading i {
  color: var(--solo-text-secondary);
  font-size: 15px;
}

.ai-loading-card {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 12px 14px;
  border-radius: var(--solo-radius);
  border: 1px dashed var(--solo-border);
  background: var(--solo-bg-page);
  font-size: 12.5px;
  color: var(--solo-text-secondary);
}

.ai-summary-card {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 10px 14px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-page);
  border: 1px solid var(--solo-border-light);
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--solo-text-primary);
}

.ai-summary-card i {
  color: var(--solo-text-muted);
  font-size: 15px;
  margin-top: 2px;
  flex-shrink: 0;
}

.ai-summary-card p {
  margin: 0;
}

.finding-card.is-ai {
  background: var(--solo-bg-card);
}

.ai-code-pill {
  font-size: 11px;
  font-family: var(--solo-font-mono);
  padding: 1px 6px;
  border-radius: var(--solo-radius-sm);
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
}

.workpaper-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding-top: 10px;
  border-top: 1px dashed var(--solo-border-light);
  font-size: 11px;
  color: var(--solo-text-muted);
}

@media (max-width: 640px) {
  .score-hero-card {
    flex-direction: column;
  }

  .score-left {
    border-right: none;
    border-bottom: 1px solid var(--solo-border-light);
    padding-right: 0;
    padding-bottom: 12px;
  }

  .dimensions-grid,
  .workpaper-meta-grid {
    grid-template-columns: 1fr;
  }
}
</style>
