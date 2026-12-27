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
              {{ month }} 月度 CFO 经营简报
            </div>
            <div class="cfo-modal-meta">
              <span v-if="formattedGeneratedAt">生成于 {{ formattedGeneratedAt }}</span>
              <span
                v-if="report?.cached && !report?.isStale"
                class="meta-dot"
                title="命中本期已过账数据快照，不消耗 AI 额度"
              >本期已过账快照</span>
              <span v-if="report?.source === 'deterministic_fallback'" class="meta-dot">确定性事实简报</span>
              <span v-if="report?.aiPending" class="meta-dot cfo-meta-pending">AI 深度解读生成中…</span>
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
      <!-- 数据过期提示条（反结账重结或凭证变动后，不进入导出图片） -->
      <div v-if="report.isStale" class="cfo-stale-banner" data-export-exclude>
        <div class="cfo-stale-text">
          <i class="ri-history-line" />
          <span>检测到本期账务数据较上次生成时已有变动，建议重新生成以获取最新诊断。</span>
        </div>
        <NButton size="tiny" type="warning" secondary :loading="loading" @click="emit('regenerate')">
          立即更新诊断
        </NButton>
      </div>

      <!-- 默认老板一页纸：图片导出只捕获此节点 -->
      <div
        ref="reportCaptureEl"
        class="cfo-report-capture"
        :class="{ 'is-capturing': isCapturingImage }"
      >
        <div class="cfo-capture-header">
          <div class="cfo-capture-brand">
            <span class="cfo-capture-logo"><i class="ri-file-chart-line" /></span>
            <div>
              <div class="cfo-capture-title">{{ month }} 月度经营简报</div>
              <div class="cfo-capture-subtitle">SoloBooks · 老板经营月报</div>
            </div>
          </div>
          <div class="cfo-capture-meta">
            <span v-if="formattedGeneratedAt">生成于 {{ formattedGeneratedAt }}</span>
          </div>
        </div>

        <div class="boss-sheet">
          <header class="boss-header">
            <div class="boss-eyebrow">SoloBooks · 经营与税负月报</div>
            <h2 class="boss-title">{{ month }} 经营与税负月报</h2>
            <div class="boss-status-bar" :class="`is-${bossView.status.tone}`">
              <span class="boss-status-dot" />
              <span>{{ bossView.status.label || '账期状态待确认' }}</span>
            </div>
          </header>

          <!-- 一句话总评 -->
          <div class="cfo-verdict-banner" :class="`is-${report.healthRating || 'attention'}`">
            <div class="cfo-verdict-headline">{{ bossView.hero.headline || report.headline }}</div>
            <p class="cfo-verdict-summary">
              {{ bossView.hero.summary || report.executiveSummary || report.diagnosis }}
            </p>
          </div>

          <!-- 01 钱真赚了多少？手头还剩多少活钱？ -->
          <section class="boss-section">
            <div class="boss-section-head">
              <h3 class="boss-section-title">
                <span class="boss-sec-num">01 /</span>钱真赚了多少？手头还剩多少活钱？
              </h3>
              <span class="boss-section-note">单位：人民币</span>
            </div>
            <div class="boss-kpi-grid">
              <div
                v-for="card in bossView.cashOverview.cards"
                :key="card.key"
                class="boss-kpi-card"
                :class="[`is-${card.tone}`, { 'is-emphasis': card.emphasis }]"
              >
                <div class="boss-kpi-label">{{ card.label }}</div>
                <div class="boss-kpi-value">{{ card.valueText }}</div>
                <div class="boss-kpi-sub">{{ card.sub }}</div>
              </div>
            </div>
            <div class="boss-plain-tip">
              <strong>一句话说明：</strong>{{ bossView.cashOverview.deltaText }}。{{ bossView.cashOverview.explanation }}
            </div>
          </section>

          <!-- 02 两笔最容易忘的钱 -->
          <section class="boss-section">
            <div class="boss-section-head">
              <h3 class="boss-section-title">
                <span class="boss-sec-num">02 /</span>两笔最容易忘的钱
              </h3>
            </div>
            <div class="boss-two-col">
              <div class="boss-info-box">
                <div class="boss-info-top">
                  <span class="boss-info-title">还没收回来的钱（应收账款）</span>
                  <span class="boss-info-amt">{{ bossView.watchItems.receivables.totalText }}</span>
                </div>
                <ul v-if="bossView.watchItems.receivables.items.length" class="boss-ar-list">
                  <li
                    v-for="(item, idx) in bossView.watchItems.receivables.items"
                    :key="`${item.name}-${idx}`"
                    class="boss-ar-item"
                  >
                    <span class="boss-ar-name">
                      {{ item.name }}
                      <span class="boss-badge" :class="`is-${item.tone}`">{{ item.badge }}</span>
                    </span>
                    <strong>{{ item.amountText }}</strong>
                  </li>
                </ul>
                <p v-else class="boss-info-desc">{{ bossView.watchItems.receivables.emptyText }}</p>
              </div>
              <div class="boss-info-box">
                <div class="boss-info-top">
                  <span class="boss-info-title">你替公司垫的钱（待报销个人垫付）</span>
                  <span class="boss-info-amt">{{ bossView.watchItems.advances.totalText }}</span>
                </div>
                <p class="boss-info-desc">{{ bossView.watchItems.advances.detailText }}</p>
                <div class="boss-value-line" :class="`is-${bossView.watchItems.advances.tone}`">
                  {{ bossView.watchItems.advances.benefitText }}
                </div>
              </div>
            </div>
          </section>

          <!-- 03 税负安全进度条 -->
          <section class="boss-section">
            <div class="boss-section-head">
              <h3 class="boss-section-title">
                <span class="boss-sec-num">03 /</span>税负安全进度条
              </h3>
            </div>
            <div class="boss-tax-list">
              <div v-for="row in bossView.taxSafety" :key="row.key" class="boss-tax-row">
                <div class="boss-tax-top">
                  <span class="boss-tax-name">
                    {{ row.label }}
                    <span v-if="row.caption" class="boss-tax-caption">{{ row.caption }}</span>
                  </span>
                  <span class="boss-tax-val">{{ row.valueText }}</span>
                </div>
                <div v-if="row.progressPct !== null" class="boss-track">
                  <div
                    class="boss-track-fill"
                    :class="`is-${row.tone}`"
                    :style="{ width: `${row.progressPct}%` }"
                  />
                </div>
                <div class="boss-tax-tip" :class="`is-${row.tone}`">{{ row.tip }}</div>
              </div>
            </div>
          </section>

          <!-- 04 本月钱主要花哪去了？（Top 3） -->
          <section class="boss-section">
            <div class="boss-section-head">
              <h3 class="boss-section-title">
                <span class="boss-sec-num">04 /</span>本月钱主要花哪去了？（Top 3）
              </h3>
              <span class="boss-section-note">经营口径</span>
            </div>
            <div v-if="bossView.topSpending.items.length" class="boss-spend-list">
              <div
                v-for="(item, idx) in bossView.topSpending.items"
                :key="`${item.category}-${idx}`"
                class="boss-spend-row"
              >
                <div class="boss-spend-top">
                  <span class="boss-spend-name">{{ item.category }}</span>
                  <span class="boss-spend-amt">{{ item.amountText }}（{{ item.shareText }}）</span>
                </div>
                <div class="boss-spend-track">
                  <div
                    class="boss-spend-fill"
                    :class="`is-bar-${idx % 3}`"
                    :style="{ width: `${item.barPct}%` }"
                  />
                </div>
              </div>
            </div>
            <p v-else class="boss-info-desc">{{ bossView.topSpending.emptyText }}</p>
          </section>

          <!-- 05 主办会计给你的 2 条下月提醒 -->
          <section class="boss-section">
            <div class="boss-section-head">
              <h3 class="boss-section-title">
                <span class="boss-sec-num">05 /</span>主办会计给你的 2 条下月提醒
              </h3>
            </div>
            <div class="boss-reminder-box">
              <div
                v-for="(item, idx) in bossView.reminders"
                :key="`${item.title}-${idx}`"
                class="boss-reminder-item"
              >
                <p class="boss-reminder-text">
                  <strong>{{ idx + 1 }}.</strong>
                  <strong>{{ item.title }}</strong><template v-if="item.detail">：{{ item.detail }}</template><template v-if="item.impact">（{{ item.impact }}）</template>
                </p>
                <span v-if="item.route" data-export-exclude class="boss-reminder-action">
                  <NButton size="tiny" secondary type="primary" @click="handleActionNavigate(item.route)">
                    {{ item.routeLabel || '去处理' }}
                    <i class="ri-arrow-right-s-line" />
                  </NButton>
                </span>
              </div>
              <p v-if="!bossView.reminders.length" class="boss-info-desc">
                本期暂无需要优先处理的下月提醒。
              </p>
            </div>
          </section>

          <div class="boss-footer-note">
            <span>数据来源：本期已过账账务（不含未过账单据）</span>
            <span>{{ report.disclaimer }}</span>
          </div>
        </div>
      </div>

      <!-- 二级深度诊断：默认收起，不进入保存图片 -->
      <div class="cfo-deep-toggle-row">
        <NButton size="small" secondary @click="showDeepReport = !showDeepReport">
          <template #icon>
            <i :class="showDeepReport ? 'ri-arrow-up-s-line' : 'ri-arrow-down-s-line'" />
          </template>
          {{ showDeepReport ? '收起深度诊断' : '展开深度诊断（利现桥 / 账龄明细 / 完整行动清单）' }}
        </NButton>
      </div>

      <div v-if="showDeepReport" class="cfo-deep-panel">
        <div class="cfo-deep-title">深度诊断（完整版）</div>

        <!-- 4 项核心 KPI 指标卡（点击直达对应明细页） -->
        <div v-if="report.keyMetrics?.length" class="cfo-kpi-grid">
          <button
            v-for="(metric, idx) in report.keyMetrics.slice(0, 4)"
            :key="idx"
            type="button"
            class="cfo-kpi-card"
            @click="handleActionNavigate(kpiRoute(metric.label))"
          >
            <div class="cfo-kpi-top">
              <span class="cfo-kpi-label">{{ metric.label }}</span>
              <i :class="trendIcon(metric.trend)" class="cfo-kpi-trend" :data-trend="metric.trend" />
            </div>
            <div class="cfo-kpi-value">{{ metric.value }}</div>
            <div class="cfo-kpi-comment">{{ metric.comment }}</div>
          </button>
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
                <span>固定开支 {{ fixedCostRatio.toFixed(1) }}%（{{ fmtMoney(profitFacts?.fixedCost) }}）</span>
                <span>变动成本 {{ variableCostRatio.toFixed(1) }}%（{{ fmtMoney(profitFacts?.variableCost) }}）</span>
              </div>
              <NProgress
                type="line"
                :percentage="Math.min(100, Math.max(0, Math.round(fixedCostRatio)))"
                :show-indicator="false"
                :height="6"
                :status="fixedCostRatio >= 75 ? 'warning' : 'info'"
              />
              <div v-if="breakevenInfo" class="cfo-breakeven-row">
                <span class="cfo-be-label">月度盈亏平衡线 {{ fmtMoney(breakevenInfo.target) }}</span>
                <span class="cfo-be-status" :class="breakevenInfo.reached ? 'is-ok' : 'is-gap'">
                  {{ breakevenInfo.reached
                    ? `已超额 ${fmtMoney(breakevenInfo.diff)}`
                    : `达成 ${breakevenInfo.progressPct}% · 差 ${fmtMoney(breakevenInfo.diff)}` }}
                </span>
              </div>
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
                v-for="(step, idx) in bridgeSteps"
                :key="idx"
                class="cfo-bridge-chip"
                :class="step.type ? `is-${step.type}` : ''"
                :title="step.explanation || ''"
              >
                {{ step.label }}：{{ fmtBridgeAmount(step) }}
              </span>
            </div>
            <ul v-if="report.cashFlowInsight.highlights?.length" class="cfo-highlight-list">
              <li v-for="(item, idx) in report.cashFlowInsight.highlights" :key="idx">{{ item }}</li>
            </ul>
          </div>

          <!-- 3. 往来账龄与老板垫付报销 -->
          <div v-if="report.workingCapitalAndAdvances" class="cfo-section-card">
            <div class="cfo-section-header">
              <span class="cfo-sec-icon is-wc"><i class="ri-wallet-3-line" /></span>
              <span>往来账龄与老板垫付报销</span>
            </div>
            <p class="cfo-section-summary">{{ report.workingCapitalAndAdvances.summary }}</p>
            <div v-if="wcFacts" class="cfo-wc-strip">
              <div class="cfo-wc-item">
                <span class="wc-lbl">应收余额</span>
                <span class="wc-val">{{ fmtMoney(wcFacts.ar?.total) }}</span>
              </div>
              <div class="cfo-wc-item">
                <span class="wc-lbl">应付余额</span>
                <span class="wc-val">{{ fmtMoney(wcFacts.ap?.total) }}</span>
              </div>
              <div class="cfo-wc-item">
                <span class="wc-lbl">{{ wcFacts.reimbursementConstrainedByCash ? '安全可报销额' : '可免税报销垫付' }}</span>
                <span
                  class="wc-val"
                  :class="Number(wcFacts.safeTaxFreeReimbursementHeadroom || 0) > 0 && !wcFacts.reimbursementConstrainedByCash ? 'is-highlight' : ''"
                >
                  {{ fmtMoney(wcFacts.safeTaxFreeReimbursementHeadroom) }}
                </span>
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
                <span>剩余 {{ fmtMoney(vatFacts.remainingQuota) }}</span>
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

        <!-- 完整优先行动清单（可一键直达站内页面） -->
        <div v-if="report.actionPlan?.length" class="cfo-action-plan">
          <div class="cfo-plan-title">
            <i class="ri-flashlight-line" />
            <span>完整优先行动清单</span>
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
      </div>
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
          <NButton
            size="small"
            secondary
            :loading="savingImage"
            :disabled="!report"
            @click="saveAsImage"
          >
            <template #icon><i class="ri-image-line" /></template>
            {{ savingImage ? '正在保存图片…' : '保存为图片' }}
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
import { computed, nextTick, ref } from 'vue'
import { useRouter } from 'vue-router'
import { NButton, NModal, NProgress, NSpin, NTag, useMessage } from 'naive-ui'
import type { CfoDiagnosisReport } from '@/api/report'
import { normalizeCfoBossView } from '@/utils/cfoBossReport'
import { formatMoney } from '@/utils/format'
import { saveElementImage } from '@/utils/workpaperImage'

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
const message = useMessage()

const reportCaptureEl = ref<HTMLElement | null>(null)
const isCapturingImage = ref(false)
const savingImage = ref(false)
const showDeepReport = ref(false)

const bossView = computed(() => normalizeCfoBossView(props.report?.bossView))

async function saveAsImage() {
  const node = reportCaptureEl.value
  if (!node || savingImage.value) return
  savingImage.value = true
  isCapturingImage.value = true
  try {
    await nextTick()
    await saveElementImage(node, `CFO经营简报_${props.month}.png`)
    message.success('CFO 简报图片已保存')
  } catch {
    message.error('保存图片失败，请稍后重试')
  } finally {
    isCapturingImage.value = false
    savingImage.value = false
  }
}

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

interface NormalizedBridgeStep {
  label: string
  amount: number
  type: string
  explanation: string
}

const bridgeSteps = computed<NormalizedBridgeStep[]>(() => {
  const raw = props.report?.facts?.attribution?.bridgeSteps
  if (!Array.isArray(raw)) return []
  return raw
    .map((s: any) => ({
      label: String(s?.label || s?.name || '').trim(),
      amount: Number(s?.amount ?? 0),
      type: String(s?.type || ''),
      explanation: String(s?.explanation || s?.note || ''),
    }))
    .filter(s => s.label && !Number.isNaN(s.amount))
})

const fixedCostRatio = computed<number | null>(() => {
  const val = profitFacts.value?.fixedCostRatioPct
  return typeof val === 'number' && !Number.isNaN(val) ? val : null
})

const variableCostRatio = computed<number>(() => {
  if (fixedCostRatio.value === null) return 0
  return Math.max(0, 100 - fixedCostRatio.value)
})

const breakevenInfo = computed(() => {
  const target = Number(profitFacts.value?.breakevenRevenue ?? 0)
  if (!Number.isFinite(target) || target <= 0) return null
  const revenue = Number(profitFacts.value?.revenue ?? 0)
  const reached = revenue >= target
  const diff = Math.abs(revenue - target)
  const progressPct = Math.min(100, Math.max(0, Math.round((revenue / target) * 1000) / 10))
  return { target, reached, diff, progressPct }
})

function fmtMoney(val: unknown): string {
  const num = Number(val ?? 0)
  return formatMoney(Number.isNaN(num) ? 0 : num)
}

function fmtBridgeAmount(step: NormalizedBridgeStep): string {
  const num = step.amount
  if (step.type === 'profit' || step.type === 'cash') {
    return formatMoney(num)
  }
  if (num > 0) return `+${formatMoney(num)}`
  return formatMoney(num)
}

function trendIcon(trend: string): string {
  if (trend === 'up') return 'ri-arrow-up-circle-fill'
  if (trend === 'down') return 'ri-arrow-down-circle-fill'
  if (trend === 'warning') return 'ri-error-warning-fill'
  return 'ri-checkbox-circle-line'
}

function kpiRoute(label: string): string {
  if (label.includes('免税') || label.includes('增值税')) return '/tax-filing'
  if (label.includes('调增') || label.includes('税务') || label.includes('发票')) return '/todo'
  return '/reports'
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

.cfo-meta-pending {
  color: var(--solo-info);
}

.cfo-report-capture {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.cfo-report-capture.is-capturing {
  padding: 18px;
  background: var(--solo-bg-card);
}

.cfo-capture-header {
  display: none;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--solo-border);
}

.cfo-report-capture.is-capturing .cfo-capture-header {
  display: flex;
}

.cfo-capture-brand {
  display: flex;
  align-items: center;
  gap: 10px;
}

.cfo-capture-logo {
  width: 36px;
  height: 36px;
  border-radius: 10px;
  background: var(--solo-primary-glow);
  color: var(--solo-info);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 19px;
}

.cfo-capture-title {
  font-size: 17px;
  font-weight: 700;
  color: var(--solo-text-primary);
  line-height: 1.35;
}

.cfo-capture-subtitle {
  margin-top: 2px;
  font-size: 12px;
  color: var(--solo-text-muted);
}

.cfo-capture-meta {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 2px;
  font-size: 12px;
  color: var(--solo-text-muted);
  white-space: nowrap;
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
  gap: 12px;
  max-height: 72vh;
  overflow-y: auto;
  padding-right: 4px;
}

.cfo-stale-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 12px;
  border-radius: var(--solo-radius);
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

/* ── 老板一页纸 ───────────────────────────────────────────────────────────── */
.boss-sheet {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 20px 22px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg);
  background: var(--solo-bg-card);
}

.boss-header {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.boss-eyebrow {
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.04em;
  color: var(--solo-primary);
}

.boss-title {
  margin: 0;
  font-size: 20px;
  font-weight: 700;
  line-height: 1.35;
  color: var(--solo-text-primary);
}

.boss-status-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 10px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius);
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
  font-size: 12px;
  font-weight: 600;
  line-height: 1.4;
}

.boss-status-bar.is-good {
  border-color: color-mix(in srgb, var(--solo-income) 28%, transparent);
  background: var(--solo-income-bg);
  color: var(--solo-income);
}

.boss-status-bar.is-warn {
  border-color: var(--solo-warning-border);
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
}

.boss-status-bar.is-danger {
  border-color: color-mix(in srgb, var(--solo-expense) 28%, transparent);
  background: var(--solo-expense-bg);
  color: var(--solo-expense);
}

.boss-status-dot {
  width: 7px;
  height: 7px;
  border-radius: var(--solo-radius-pill);
  background: currentColor;
  flex-shrink: 0;
}

.boss-section {
  display: flex;
  flex-direction: column;
  gap: 9px;
}

.boss-section-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  padding-bottom: 5px;
  border-bottom: 1px solid var(--solo-border-light);
}

.boss-section-title {
  margin: 0;
  font-size: 14px;
  font-weight: 700;
  line-height: 1.4;
  color: var(--solo-text-primary);
}

.boss-sec-num {
  margin-right: 4px;
  color: var(--solo-primary);
}

.boss-section-note {
  font-size: 11px;
  color: var(--solo-text-muted);
  white-space: nowrap;
}

.boss-kpi-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
}

.boss-kpi-card {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 10px 11px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius);
  background: var(--solo-bg-page);
  min-width: 0;
}

.boss-kpi-card.is-emphasis {
  background: var(--solo-bg-card);
  border-color: color-mix(in srgb, var(--solo-primary) 22%, var(--solo-border));
}

.boss-kpi-label {
  font-size: 11.5px;
  color: var(--solo-text-muted);
}

.boss-kpi-value {
  font-size: 19px;
  font-weight: 700;
  line-height: 1.25;
  color: var(--solo-text-primary);
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}

.boss-kpi-card.is-good .boss-kpi-value {
  color: var(--solo-income);
}

.boss-kpi-card.is-danger .boss-kpi-value {
  color: var(--solo-expense);
}

.boss-kpi-card.is-warn .boss-kpi-value {
  color: var(--solo-warning);
}

.boss-kpi-card.is-emphasis.is-neutral .boss-kpi-value {
  color: var(--solo-info);
}

.boss-kpi-sub {
  font-size: 11px;
  line-height: 1.4;
  color: var(--solo-text-muted);
}

.boss-plain-tip {
  padding: 8px 10px;
  border: 1px solid color-mix(in srgb, var(--solo-info) 18%, transparent);
  border-radius: var(--solo-radius);
  background: var(--solo-info-bg);
  color: var(--solo-text-secondary);
  font-size: 12px;
  line-height: 1.6;
}

.boss-plain-tip strong {
  color: var(--solo-info);
}

.boss-two-col {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}

.boss-info-box {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding: 10px 12px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius);
  background: var(--solo-bg-page);
  min-width: 0;
}

.boss-info-top {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
}

.boss-info-title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--solo-text-primary);
}

.boss-info-amt {
  font-size: 16px;
  font-weight: 700;
  color: var(--solo-text-primary);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.boss-ar-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.boss-ar-item {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--solo-text-secondary);
}

.boss-ar-item strong {
  color: var(--solo-text-primary);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.boss-badge {
  display: inline-block;
  margin-left: 3px;
  padding: 1px 6px;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-bg-soft);
  color: var(--solo-text-muted);
  font-size: 10.5px;
  font-weight: 600;
  white-space: nowrap;
}

.boss-badge.is-warn {
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
}

.boss-badge.is-danger {
  background: var(--solo-expense-bg);
  color: var(--solo-expense);
}

.boss-info-desc {
  margin: 0;
  font-size: 12px;
  line-height: 1.55;
  color: var(--solo-text-secondary);
}

.boss-value-line {
  padding: 6px 8px;
  border: 1px solid var(--solo-border-light);
  border-radius: var(--solo-radius-sm);
  background: var(--solo-bg-card);
  color: var(--solo-text-secondary);
  font-size: 11.5px;
  line-height: 1.5;
}

.boss-value-line.is-good {
  border-color: color-mix(in srgb, var(--solo-income) 22%, transparent);
  background: var(--solo-income-bg);
  color: var(--solo-income);
}

.boss-value-line.is-warn {
  border-color: var(--solo-warning-border);
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
}

.boss-value-line.is-danger {
  border-color: color-mix(in srgb, var(--solo-expense) 22%, transparent);
  background: var(--solo-expense-bg);
  color: var(--solo-expense);
}

.boss-tax-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.boss-tax-row {
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.boss-tax-top {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.boss-tax-name {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--solo-text-primary);
}

.boss-tax-caption {
  margin-left: 4px;
  font-size: 10.5px;
  font-weight: 400;
  color: var(--solo-text-muted);
}

.boss-tax-val {
  font-size: 12px;
  color: var(--solo-text-secondary);
  font-variant-numeric: tabular-nums;
}

.boss-track {
  height: 6px;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-bg-soft);
  overflow: hidden;
}

.boss-track-fill {
  height: 100%;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-neutral);
}

.boss-track-fill.is-good {
  background: var(--solo-income);
}

.boss-track-fill.is-warn {
  background: var(--solo-warning);
}

.boss-track-fill.is-danger {
  background: var(--solo-expense);
}

.boss-tax-tip {
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--solo-text-secondary);
}

.boss-tax-tip.is-good {
  color: var(--solo-income);
}

.boss-tax-tip.is-warn {
  color: var(--solo-warning);
}

.boss-tax-tip.is-danger {
  color: var(--solo-expense);
}

.boss-spend-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.boss-spend-row {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.boss-spend-top {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
}

.boss-spend-name {
  color: var(--solo-text-primary);
  font-weight: 500;
}

.boss-spend-amt {
  color: var(--solo-text-secondary);
  font-variant-numeric: tabular-nums;
}

.boss-spend-track {
  height: 6px;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-bg-soft);
  overflow: hidden;
}

.boss-spend-fill {
  height: 100%;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-primary);
}

.boss-spend-fill.is-bar-1 {
  opacity: 0.78;
}

.boss-spend-fill.is-bar-2 {
  opacity: 0.58;
}

.boss-reminder-box {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 11px 12px;
  border: 1px solid color-mix(in srgb, var(--solo-info) 18%, transparent);
  border-radius: var(--solo-radius);
  background: var(--solo-info-bg);
}

.boss-reminder-item {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.boss-reminder-text {
  margin: 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--solo-text-secondary);
}

.boss-reminder-text strong {
  color: var(--solo-text-primary);
}

.boss-reminder-action {
  flex-shrink: 0;
  margin-top: 1px;
}

.boss-footer-note {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding-top: 8px;
  border-top: 1px solid var(--solo-border-light);
  font-size: 10.5px;
  line-height: 1.5;
  color: var(--solo-text-muted);
}

/* ── 二级深度诊断（沿用原报告视图） ──────────────────────────────────────── */
.cfo-verdict-banner {
  padding: 12px 14px;
  border-radius: var(--solo-radius);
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
  margin-bottom: 5px;
  font-size: 14.5px;
  font-weight: 700;
  color: var(--solo-text-primary);
}

.cfo-verdict-summary {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.65;
  color: var(--solo-text-secondary);
}

.cfo-deep-toggle-row {
  display: flex;
  justify-content: center;
}

.cfo-deep-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding-top: 8px;
  border-top: 1px dashed var(--solo-border);
}

.cfo-deep-title {
  font-size: 13px;
  font-weight: 700;
  color: var(--solo-text-primary);
}

.cfo-kpi-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
}

.cfo-kpi-card {
  padding: 11px 12px;
  border-radius: var(--solo-radius);
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-page);
  text-align: left;
  cursor: pointer;
  transition: border-color 0.16s ease, background-color 0.16s ease;
}

.cfo-kpi-card:hover {
  border-color: var(--solo-info);
  background: var(--solo-bg-card);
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
  border-radius: var(--solo-radius);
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
  border-radius: var(--solo-radius-sm);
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
  border-radius: var(--solo-radius-sm);
  background: var(--solo-bg-page);
}

.cfo-bar-meta {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: 11.5px;
  color: var(--solo-text-secondary);
  font-variant-numeric: tabular-nums;
}

.cfo-breakeven-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-top: 2px;
  padding-top: 4px;
  border-top: 1px dashed var(--solo-border);
  font-size: 11.5px;
  font-variant-numeric: tabular-nums;
}

.cfo-be-label {
  color: var(--solo-text-muted);
}

.cfo-be-status.is-ok {
  color: var(--solo-income);
  font-weight: 600;
}

.cfo-be-status.is-gap {
  color: var(--solo-warning);
  font-weight: 600;
}

.cfo-bridge-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.cfo-bridge-chip {
  font-size: 11.5px;
  padding: 2px 8px;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
  font-variant-numeric: tabular-nums;
}

.cfo-bridge-chip.is-add {
  background: var(--solo-income-bg);
  color: var(--solo-income);
}

.cfo-bridge-chip.is-sub {
  background: var(--solo-expense-bg);
  color: var(--solo-expense);
}

.cfo-bridge-chip.is-cash {
  background: var(--solo-info-bg);
  color: var(--solo-info);
  font-weight: 600;
}

.cfo-wc-strip {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 6px;
  padding: 6px 8px;
  border-radius: var(--solo-radius-sm);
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
  border-radius: var(--solo-radius);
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
  border-radius: var(--solo-radius);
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
  .boss-sheet {
    padding: 16px;
  }
  .boss-kpi-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .boss-two-col {
    grid-template-columns: 1fr;
  }
  .boss-reminder-item {
    flex-direction: column;
  }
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
