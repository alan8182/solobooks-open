<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NButton, NTag, useDialog, useMessage } from 'naive-ui'
import { resetDemoCompany } from '@/api/setup'
import { useAuthStore } from '@/stores/auth'
import {
  DEMO_TOUR_STEPS,
  useGuideStateStore,
  type DemoTourStep,
} from '@/stores/guideState'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const guideStore = useGuideStateStore()
const dialog = useDialog()
const message = useMessage()
const switching = ref(false)
const resetting = ref(false)

const currentCompany = computed(
  () => authStore.companies.find((co) => co.company_id === authStore.currentCompanyId) ?? null,
)
const isDemo = computed(() => currentCompany.value?.isDemo === true)
const firstRealCompany = computed(
  () => authStore.companies.find((co) => !co.isDemo) ?? null,
)

const isHomePage = computed(() => route.path === '/' || route.path === '/home')
const demoTourVisited = computed(() => guideStore.state.demoTourVisited)

function isStepCurrent(step: DemoTourStep): boolean {
  return route.path === step.path
}

function isStepVisited(step: DemoTourStep): boolean {
  return demoTourVisited.value.includes(step.key)
}

const currentStepIndex = computed(() =>
  DEMO_TOUR_STEPS.findIndex((step) => isStepCurrent(step)),
)

const visitedCount = computed(
  () => DEMO_TOUR_STEPS.filter((step) => isStepVisited(step)).length,
)

const allStepsVisited = computed(() => visitedCount.value >= DEMO_TOUR_STEPS.length)

/** 优先顺着当前步骤往下一步走；若不在步骤页或已在最后一步，则跳到第一个未体验步骤。 */
const nextTourStep = computed<DemoTourStep | null>(() => {
  const idx = currentStepIndex.value
  if (idx >= 0 && idx < DEMO_TOUR_STEPS.length - 1) {
    return DEMO_TOUR_STEPS[idx + 1]
  }
  return DEMO_TOUR_STEPS.find((step) => !isStepVisited(step)) ?? null
})

watch(
  [() => route.path, isDemo],
  ([, demo]) => {
    if (!demo) return
    const matched = DEMO_TOUR_STEPS.find((step) => isStepCurrent(step))
    if (matched) {
      guideStore.markDemoTourStep(matched.key)
    }
  },
  { immediate: true },
)

function goTourStep(step: DemoTourStep) {
  const wasVisited = isStepVisited(step)
  guideStore.markDemoTourStep(step.key)
  if (step.autoSendPrompt && !wasVisited) {
    router.push({
      path: step.path,
      query: { q: step.autoSendPrompt, autoSend: '1' },
    })
    return
  }
  if (!isStepCurrent(step)) {
    router.push(step.path)
  }
}

function goCreateCompany() {
  router.push('/mine/companies?create=new')
}

function openPricingSecurity() {
  window.dispatchEvent(new CustomEvent('solo:open-pricing-security'))
}

function handleResetDemo() {
  if (resetting.value) return
  dialog.warning({
    title: '重置演示数据',
    content: '将清空你在演示账套中的试记操作，并恢复全新 3 个月示例账目，不会影响真实账套。',
    positiveText: '确认重置',
    negativeText: '取消',
    onPositiveClick: async () => {
      resetting.value = true
      try {
        const res = await resetDemoCompany()
        if (res.accessToken) {
          authStore.setSession({
            access_token: res.accessToken,
            user_id: authStore.userId || authStore.user?.user_id || '',
            company_id: res.companyId,
          })
        } else {
          await authStore.switchCompanyContext(res.companyId)
        }
        await authStore.fetchProfile()
        message.success('演示账套已重置为最新样本数据')
      } catch {
        message.error('重置演示数据失败，请稍后重试')
      } finally {
        resetting.value = false
      }
    },
  })
}

async function switchToRealCompany() {
  const target = firstRealCompany.value
  if (!target || switching.value) return
  switching.value = true
  try {
    await authStore.switchCompanyContext(target.company_id)
    message.success(`已切换至「${target.name}」`)
  } catch {
    message.error('切换失败，请重试')
  } finally {
    switching.value = false
  }
}
</script>

<template>
  <div v-if="isDemo" class="demo-sandbox-banner no-print" role="region" aria-label="演示账套提示">
    <div class="banner-main-row">
      <div class="banner-left">
        <i class="ri-flask-line banner-icon" aria-hidden="true" />
        <NTag size="tiny" type="warning" :bordered="false">演示账套</NTag>
        <span class="banner-text">
          当前正在浏览示例数据（<strong>{{ currentCompany?.name || '演示公司' }}</strong>），放心体验不会影响真实账目。
        </span>
      </div>
      <div class="banner-actions">
        <NButton
          size="tiny"
          quaternary
          @click="openPricingSecurity"
        >
          <template #icon><i class="ri-shield-check-line" /></template>
          费用与安全
        </NButton>
        <NButton
          size="tiny"
          quaternary
          :loading="resetting"
          @click="handleResetDemo"
        >
          <template #icon><i class="ri-refresh-line" /></template>
          重置演示数据
        </NButton>
        <NButton
          v-if="firstRealCompany"
          size="tiny"
          quaternary
          :loading="switching"
          @click="switchToRealCompany"
        >
          切回「{{ firstRealCompany.name }}」
        </NButton>
        <NButton size="tiny" type="primary" secondary @click="goCreateCompany">
          {{ firstRealCompany ? '新建正式账套' : '立即创建我的真实账套' }}
          <template #icon><i class="ri-arrow-right-line" /></template>
        </NButton>
      </div>
    </div>

    <!-- 4 步体验路线快捷条：在子页面提供即时反馈与下一步直达，避免跳出工作台后体验断档 -->
    <div v-if="!isHomePage" class="banner-tour-row" aria-label="演示账套体验路线">
      <div class="tour-steps">
        <span class="tour-progress-label">
          体验路线 {{ visitedCount }}/{{ DEMO_TOUR_STEPS.length }}
        </span>
        <button
          v-for="step in DEMO_TOUR_STEPS"
          :key="step.key"
          type="button"
          class="tour-step-pill"
          :class="{
            'is-current': isStepCurrent(step),
            'is-visited': isStepVisited(step) && !isStepCurrent(step),
          }"
          :aria-current="isStepCurrent(step) ? 'step' : undefined"
          @click="goTourStep(step)"
        >
          <i
            :class="isStepVisited(step) ? 'ri-checkbox-circle-fill' : step.icon"
            aria-hidden="true"
          />
          <span>{{ step.label }}</span>
        </button>
      </div>
      <div class="tour-next-action">
        <NButton
          v-if="nextTourStep"
          size="tiny"
          type="primary"
          @click="goTourStep(nextTourStep)"
        >
          {{ currentStepIndex >= 0 ? `下一步：${nextTourStep.label.replace(/^\d+\.\s*/, '')}` : `继续体验：${nextTourStep.label.replace(/^\d+\.\s*/, '')}` }}
          <template #icon><i class="ri-arrow-right-line" /></template>
        </NButton>
        <NButton
          v-else-if="allStepsVisited"
          size="tiny"
          type="success"
          secondary
          @click="goCreateCompany"
        >
          {{ DEMO_TOUR_STEPS.length }} 步已体验完 · 创建真实账套
          <template #icon><i class="ri-arrow-right-line" /></template>
        </NButton>
      </div>
    </div>
  </div>
</template>

<style scoped>
.demo-sandbox-banner {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-width: var(--page-width);
  margin: 12px auto 8px;
  padding: 9px 14px;
  border-radius: var(--solo-radius-control, 8px);
  border: 1px solid var(--solo-warning-border);
  background: var(--solo-warning-bg);
  font-size: 13px;
  line-height: 1.5;
  color: var(--solo-text-primary);
}
.banner-main-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.banner-left {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex: 1 1 auto;
}
.banner-icon {
  flex: none;
  color: var(--solo-warning);
  font-size: 15px;
}
.banner-left :deep(.n-tag) {
  flex: none;
}
.banner-text {
  min-width: 0;
  color: var(--solo-text-secondary);
}
.banner-text strong {
  color: var(--solo-text-primary);
  font-weight: 600;
}
.banner-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}
.banner-tour-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding-top: 8px;
  border-top: 1px dashed var(--solo-warning-border);
}
.tour-steps {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  min-width: 0;
}
.tour-progress-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--solo-text-secondary);
  margin-right: 4px;
  white-space: nowrap;
}
.tour-step-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 9px;
  border-radius: 999px;
  border: 1px solid var(--solo-warning-border);
  background: rgba(255, 255, 255, 0.72);
  color: var(--solo-text-secondary);
  font-size: 12px;
  line-height: 1.6;
  cursor: pointer;
  transition: all 0.15s ease;
}
.tour-step-pill:hover {
  border-color: var(--solo-primary);
  color: var(--solo-primary);
  background: var(--solo-bg-card);
}
.tour-step-pill.is-current {
  border-color: var(--solo-primary);
  background: var(--solo-primary-soft);
  color: var(--solo-primary);
  font-weight: 600;
}
.tour-step-pill.is-visited {
  border-color: rgba(22, 163, 74, 0.35);
  color: var(--solo-income);
  background: rgba(255, 255, 255, 0.9);
}
.tour-step-pill.is-visited i {
  color: var(--solo-income);
}
.tour-step-pill.is-current i {
  color: var(--solo-primary);
}
.tour-next-action {
  flex: none;
}
@media (max-width: 760px) {
  .banner-main-row,
  .banner-tour-row {
    flex-wrap: wrap;
  }
  .banner-left {
    flex-wrap: wrap;
  }
  .banner-actions,
  .tour-next-action {
    width: 100%;
    justify-content: flex-end;
    flex-wrap: wrap;
  }
}
</style>
