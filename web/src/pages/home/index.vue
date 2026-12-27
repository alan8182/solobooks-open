<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { usePageRefresh } from '@/composables/usePageRefresh'
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import { NButton } from 'naive-ui'
import { SoloButton } from '@/components/ui'
import { trackOnboardingEvent } from '@/api/setup'
import { useAuthStore } from '@/stores/auth'
import { useEntryStore } from '@/stores/entry'
import {
  DEMO_TOUR_STEPS,
  resolveChecklistDisplay,
  useGuideStateStore,
  type DemoTourStep,
} from '@/stores/guideState'
import { useWorkspaceViewStore } from '@/stores/workspaceView'
import { useTaskInbox } from '@/composables/useTaskInbox'
import { useSetupReadiness } from '@/composables/useSetupReadiness'
import { useClosingStatus } from '@/composables/useClosingStatus'
import TaskInbox from '@/components/business/TaskInbox.vue'
import SetupChecklist from '@/components/business/SetupChecklist.vue'
import StatsWidget from '@/components/widgets/StatsWidget.vue'
import RecentEntriesWidget from '@/components/widgets/RecentEntriesWidget.vue'

const router = useRouter()
const authStore = useAuthStore()
const viewStore = useWorkspaceViewStore()
const entryStore = useEntryStore()
const guideStore = useGuideStateStore()
// 两个看板各自持有数据，切回首页时要一起重拉，否则问候语是新的、待办还是两小时前的
const { tasks, loading, partialFailure, reload: reloadTaskInbox } = useTaskInbox()
const { readiness, loading: readinessLoading, reload: reloadReadiness } = useSetupReadiness()
const closingStatus = useClosingStatus()

function openDemoWechatHelp() {
  trackOnboardingEvent('demo_bar_wechat_click', 'demo_tip_bar')
  window.dispatchEvent(
    new CustomEvent('solo:open-beta-contact', { detail: { source: 'demo_tip_bar' } }),
  )
}

function openPricingSecurity() {
  window.dispatchEvent(new CustomEvent('solo:open-pricing-security'))
}

const proLinks = [
  { path: '/vouchers', label: '记账凭证', icon: 'ri-file-list-3-line' },
  { path: '/reports/general-ledger', label: '总账', icon: 'ri-book-3-line' },
  { path: '/closing-wizard', label: '月末结账', icon: 'ri-calendar-check-line' },
  { path: '/tax-filing', label: '税务申报', icon: 'ri-file-shield-2-line' },
]

const bossActions = computed(() => [
  {
    path: '/closing-wizard',
    label: '月度结账',
    description: closingStatus.isClosed.value
      ? `${closingStatus.badgeText.value} · 可前往税务申报`
      : '流水/发票 100% 勾稽，沉淀尽调级资产账',
    icon: 'ri-calendar-check-line',
    badge: closingStatus.badgeText.value,
    badgeType: closingStatus.badgeType.value,
  },
  {
    path: '/reports',
    label: '经营情况',
    description: '看懂真实净利、现金跑道与收支底牌',
    icon: 'ri-bar-chart-box-line',
  },
  {
    path: '/bank',
    label: '资金与垫付',
    description: '公户流水配平、老板垫资隔离，守住尽调底线',
    icon: 'ri-wallet-3-line',
  },
  {
    path: '/reports/ar-aging',
    label: '应收与应付',
    description: '客户待催收款与供应商待付账单',
    icon: 'ri-hand-coin-line',
  },
])

const currentCompany = computed(
  () => authStore.companies.find((c) => c.company_id === authStore.currentCompanyId) ?? null,
)
const isDemoCurrent = computed(() => currentCompany.value?.isDemo === true)
const prioritizeChecklist = computed(
  () =>
    resolveChecklistDisplay(
      guideStore.state,
      readiness.value,
      currentCompany.value?.created_at,
      isDemoCurrent.value,
    ) === 'expanded',
)
const visitedDemoSteps = computed(() => new Set(guideStore.state.demoTourVisited))
const demoTourDoneCount = computed(
  () => DEMO_TOUR_STEPS.filter((step) => visitedDemoSteps.value.has(step.key)).length,
)

function openDemoTourStep(step: DemoTourStep) {
  const wasVisited = visitedDemoSteps.value.has(step.key)
  guideStore.markDemoTourStep(step.key)
  if (step.autoSendPrompt && !wasVisited) {
    router.push({
      path: step.path,
      query: { q: step.autoSendPrompt, autoSend: '1' },
    })
    return
  }
  router.push(step.path)
}

const formattedDate = computed(() => {
  return new Date().toLocaleDateString('zh-CN', {
    year: 'numeric',
    month: 'long',
    day: 'numeric',
    weekday: 'long',
  })
})

const greetingText = computed(() => {
  const hour = new Date().getHours()
  if (hour < 6) return '夜深了，注意休息'
  if (hour < 11) return '早上好'
  if (hour < 13) return '中午好'
  if (hour < 18) return '下午好'
  return '晚上好'
})

function openCopilot() {
  router.push('/copilot')
}

// 从别的标签切回来时静默重拉，避免对着旧数字干活
usePageRefresh(() => Promise.all([reloadTaskInbox(), reloadReadiness(), entryStore.fetchEntries()]))
</script>

<template>
  <div class="home-workbench">
    <header class="workbench-header">
      <div class="header-main">
        <span class="date-label">{{ formattedDate }}</span>
        <h1 class="greeting-title">
          {{ greetingText }}，{{ authStore.user?.nickname || '主理人' }}
        </h1>
        <p class="greeting-subtitle">
          {{ viewStore.isBoss
            ? '月初上传流水发票一键结账，在日常确认中建立老板财务直觉，养出随时经得起授信与融资尽调的合规账。'
            : '专业工作台。票、流、账、税同源勾稽，凭证、账簿、结账与申报入口都在这里。' }}
        </p>
      </div>

      <NButton
        type="primary"
        :secondary="viewStore.isBoss"
        :size="viewStore.isBoss ? 'medium' : 'large'"
        class="primary-action"
        @click="openCopilot"
      >
        <template #icon><i class="ri-chat-3-line" /></template>
        {{ viewStore.isBoss ? '问 AI 财务官' : '录入凭证 / 问 AI 财务官' }}
      </NButton>
    </header>

    <!-- 真实账套尚未就绪时提权到首页第一眼位置，避免老板面对满屏 0 数据发懵 -->
    <SetupChecklist
      v-if="prioritizeChecklist"
      :readiness="readiness"
      :loading="readinessLoading"
    />

    <div v-if="viewStore.isBoss" class="boss-action-grid" aria-label="老板记账入口">
      <button
        v-for="action in bossActions"
        :key="action.path"
        type="button"
        class="boss-action-card"
        @click="router.push(action.path)"
      >
        <span class="boss-action-icon">
          <i :class="action.icon" aria-hidden="true" />
        </span>
        <span class="boss-action-copy">
          <span class="boss-action-title-row">
            <strong>{{ action.label }}</strong>
            <span v-if="action.badge" class="boss-badge" :class="action.badgeType">
              {{ action.badge }}
            </span>
          </span>
          <span>{{ action.description }}</span>
        </span>
        <i class="ri-arrow-right-line boss-action-arrow" aria-hidden="true" />
      </button>
    </div>

    <div v-if="viewStore.isAccounting" class="pro-entry-row" aria-label="专业入口">
      <button
        v-for="link in proLinks"
        :key="link.path"
        type="button"
        class="pro-entry"
        @click="router.push(link.path)"
      >
        <i :class="link.icon" aria-hidden="true" />
        <span>{{ link.label }}</span>
        <i class="ri-arrow-right-line pro-entry-arrow" aria-hidden="true" />
      </button>
    </div>

    <StatsWidget />

    <!-- 演示账套引导卡：上层单行状态与双按钮 + 下层 4 列等宽体验步骤卡 -->
    <div v-if="isDemoCurrent" class="demo-onboarding-tip">
      <div class="demo-tip-top">
        <div class="demo-tip-header">
          <div class="demo-badge">
            <i class="ri-flask-line" aria-hidden="true" />
            <span>演示沙盒</span>
          </div>
          <span class="demo-onboarding-copy">
            <template v-if="demoTourDoneCount >= DEMO_TOUR_STEPS.length">
              <strong>{{ DEMO_TOUR_STEPS.length }} 步核心流程已体验完</strong>，现在可以建立你的正式企业账套
            </template>
            <template v-else>
              当前为 3 个月演示样本，按下方 {{ DEMO_TOUR_STEPS.length }} 步快速体验
            </template>
          </span>
          <span class="demo-tour-progress">
            已体验 {{ demoTourDoneCount }}/{{ DEMO_TOUR_STEPS.length }}
          </span>
        </div>
        <div class="demo-tip-actions">
          <button type="button" class="demo-trust-link" @click="openPricingSecurity">
            <i class="ri-shield-check-line" aria-hidden="true" />
            <span>费用与安全</span>
          </button>
          <SoloButton size="small" variant="secondary" @click="openDemoWechatHelp">
            <i class="ri-wechat-line demo-wechat-icon" aria-hidden="true" />
            加微信领清单 / 协助建账
          </SoloButton>
          <SoloButton size="small" variant="primary" @click="router.push('/mine/companies?create=new')">
            <i class="ri-add-line" aria-hidden="true" />
            建立我的企业账套
          </SoloButton>
        </div>
      </div>

      <div class="demo-tour-grid">
        <button
          v-for="step in DEMO_TOUR_STEPS"
          :key="step.key"
          type="button"
          class="demo-tour-card"
          :class="{ 'is-visited': visitedDemoSteps.has(step.key) }"
          @click="openDemoTourStep(step)"
        >
          <div class="demo-tour-card-head">
            <span class="demo-tour-card-title">
              <i
                :class="visitedDemoSteps.has(step.key) ? 'ri-checkbox-circle-fill' : step.icon"
                aria-hidden="true"
              />
              <span>{{ step.label }}</span>
            </span>
            <i class="ri-arrow-right-s-line demo-tour-arrow" aria-hidden="true" />
          </div>
          <span class="demo-tour-card-hint">{{ step.hint }}</span>
        </button>
      </div>
    </div>

    <!-- 上手清单：未就绪展开时已在顶部提权展示；折叠/就绪一行版放在这里 -->
    <SetupChecklist
      v-if="!prioritizeChecklist"
      :readiness="readiness"
      :loading="readinessLoading"
    />

    <div class="dashboard-grid">
      <TaskInbox
        :tasks="tasks"
        :loading="loading"
        :partial-failure="partialFailure"
      />
      <RecentEntriesWidget />
    </div>
  </div>
</template>

<style scoped>
.home-workbench {
  max-width: var(--page-width);
  margin: 0 auto;
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.demo-onboarding-tip {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: 12px;
  padding: 14px 16px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg);
  background: var(--solo-bg-blue-soft);
  color: var(--solo-text-secondary);
  font-size: 13px;
  line-height: 1.5;
}

.demo-tip-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 16px;
}

.demo-tip-header {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 10px;
  min-width: 0;
}

.demo-badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 8px;
  border-radius: var(--solo-radius-control);
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  color: var(--solo-primary);
  font-size: 11.5px;
  font-weight: 600;
  white-space: nowrap;
}

.demo-onboarding-copy {
  color: var(--solo-text-primary);
  font-size: 13px;
  font-weight: 500;
}

.demo-onboarding-copy strong {
  color: var(--solo-text-primary);
  font-weight: 650;
}

.demo-tour-progress {
  color: var(--solo-text-muted);
  font-size: 12px;
  font-weight: 600;
  white-space: nowrap;
}

.demo-tip-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  white-space: nowrap;
}

.demo-trust-link {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 8px;
  border: none;
  border-radius: var(--solo-radius-control);
  background: transparent;
  color: var(--solo-text-secondary);
  font: inherit;
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition: color 150ms ease-out, background-color 150ms ease-out;
}

.demo-trust-link i {
  color: var(--solo-primary);
  font-size: 14px;
}

.demo-trust-link:hover {
  color: var(--solo-primary);
  background: var(--solo-bg-card);
}

.demo-wechat-icon {
  color: var(--solo-wechat);
}

.demo-tour-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
}

.demo-tour-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 12px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-control);
  background: var(--solo-bg-card);
  color: var(--solo-text-primary);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: border-color 160ms ease-out, background-color 160ms ease-out;
}

.demo-tour-card:hover {
  border-color: var(--solo-primary);
}

.demo-tour-card:focus-visible {
  outline: 2px solid var(--solo-primary);
  outline-offset: 1px;
}

.demo-tour-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.demo-tour-card-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  color: var(--solo-text-primary);
}

.demo-tour-card-title > i {
  color: var(--solo-primary);
  font-size: 15px;
  flex-shrink: 0;
}

.demo-tour-arrow {
  color: var(--solo-text-muted);
  font-size: 16px;
  flex-shrink: 0;
  transition: transform 160ms ease-out, color 160ms ease-out;
}

.demo-tour-card:hover .demo-tour-arrow {
  color: var(--solo-primary);
  transform: translateX(2px);
}

.demo-tour-card-hint {
  font-size: 12px;
  color: var(--solo-text-secondary);
  line-height: 1.4;
}

.demo-tour-card.is-visited {
  border-color: var(--solo-income);
  background: var(--solo-income-bg);
}

.demo-tour-card.is-visited .demo-tour-card-title,
.demo-tour-card.is-visited .demo-tour-card-title > i {
  color: var(--solo-income);
}

@media (max-width: 1080px) {
  .demo-tour-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 640px) {
  .demo-tour-grid {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 640px) {
  .demo-tip-top {
    align-items: flex-start;
  }

  .demo-tour-bar {
    flex-direction: column;
    align-items: flex-start;
  }
}

.workbench-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 20px;
  padding: 4px 0 2px;
}

.date-label {
  display: block;
  margin-bottom: 6px;
  color: var(--solo-text-muted);
  font-size: 12px;
  font-weight: 550;
}

.greeting-title {
  margin: 0;
  color: var(--solo-text-primary);
  font-size: 26px;
  font-weight: 700;
  letter-spacing: -0.4px;
}

.greeting-subtitle {
  margin: 6px 0 0;
  color: var(--solo-text-secondary);
  font-size: 13px;
}

.primary-action {
  flex-shrink: 0;
  border-radius: 8px;
  font-weight: 650;
}

.boss-action-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}

@media (max-width: 960px) {
  .boss-action-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 520px) {
  .boss-action-grid {
    grid-template-columns: 1fr;
  }
}

.boss-action-card {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 14px 16px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg);
  background: var(--solo-bg-card);
  color: var(--solo-text-primary);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: border-color 160ms ease-out, background-color 160ms ease-out;
}

.boss-action-card:hover {
  border-color: var(--solo-primary);
  background: var(--solo-bg-blue-soft);
}

.boss-action-card:focus-visible {
  outline: 2px solid var(--solo-primary);
  outline-offset: 1px;
}

.boss-action-icon {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  width: 38px;
  height: 38px;
  border-radius: 8px;
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
  font-size: 19px;
}

.boss-action-copy {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
  flex: 1;
}

.boss-action-title-row {
  display: flex;
  align-items: center;
  gap: 6px;
}

.boss-badge {
  display: inline-flex;
  align-items: center;
  padding: 1px 6px;
  font-size: 11px;
  font-weight: 600;
  border-radius: var(--solo-radius-sm, 4px);
  line-height: 1.4;
}

.boss-badge.warning {
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
}

.boss-badge.success {
  background: var(--solo-income-bg);
  color: var(--solo-income);
}

.boss-action-copy strong {
  font-size: 14px;
  font-weight: 650;
}

.boss-action-copy span {
  overflow: hidden;
  color: var(--solo-text-secondary);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.boss-action-arrow {
  color: var(--solo-text-muted);
  font-size: 15px;
}

.dashboard-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.5fr) minmax(380px, 0.9fr);
  gap: 18px;
  align-items: start;
}

.pro-entry-row {
  display: flex;
  gap: 8px;
  overflow-x: auto;
  padding: 2px 0;
}

.pro-entry {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  flex-shrink: 0;
  padding: 8px 12px;
  border: 1px solid var(--solo-border);
  border-radius: 8px;
  background: var(--solo-bg-card);
  color: var(--solo-text-secondary);
  font: inherit;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  transition: border-color 160ms ease-out, color 160ms ease-out;
}

.pro-entry:hover {
  border-color: var(--solo-primary);
  color: var(--solo-primary);
}

.pro-entry:focus-visible {
  outline: 2px solid var(--solo-primary);
  outline-offset: 1px;
}

.pro-entry-arrow {
  color: var(--solo-text-muted);
  font-size: 12px;
}

@media (max-width: 1100px) {
  .dashboard-grid {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 768px) {
  .workbench-header {
    flex-direction: column;
    align-items: stretch;
  }

  .primary-action {
    align-self: flex-start;
  }

  .boss-action-grid {
    grid-template-columns: 1fr;
  }
}
</style>
