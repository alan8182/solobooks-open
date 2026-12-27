<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks license v2.0. -->
<script setup lang="ts">
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import { NModal } from 'naive-ui'
import { SoloButton } from '@/components/ui'
import { trackOnboardingEvent } from '@/api/setup'
import { useAuthStore } from '@/stores/auth'
import { useGuideStateStore } from '@/stores/guideState'

/**
 * L0 起跑线：首次登录时的欢迎与分流引导。
 *
 * 演示账套三通道分流（每个按钮都有真实不同落点，避免「点带我逛逛却只关弹窗」）：
 * 1. 直达演示账套的银行流水智能认领（/bank），30 秒看到核心差异；
 * 2. 直接建立真实企业账套（/mine/companies?create=new）；
 * 3. 懒人通道：加创始人微信免费代配首月账 + 进会计师答疑群。
 */
const props = defineProps<{ show: boolean }>()
const emit = defineEmits<{ 'update:show': [boolean] }>()

const router = useRouter()
const authStore = useAuthStore()
const guideStore = useGuideStateStore()

const currentCompany = computed(
  () =>
    authStore.companies.find((item) => item.company_id === authStore.currentCompanyId) ?? null,
)
const isDemo = computed(() => currentCompany.value?.isDemo === true)

function markSeenAndHide() {
  guideStore.markL0Seen()
  const userId = authStore.user?.user_id || authStore.userId || ''
  if (userId) {
    try {
      localStorage.setItem(`solo:l0-seen:${userId}`, '1')
    } catch { /* ignore */ }
  }
  emit('update:show', false)
}

function dismiss() {
  trackOnboardingEvent('welcome_dismiss', 'welcome_modal')
  markSeenAndHide()
}

function onModalShowChange(visible: boolean) {
  if (!visible) {
    dismiss()
    return
  }
  emit('update:show', true)
}

function startDemoExperience() {
  trackOnboardingEvent('welcome_demo_click', 'welcome_modal')
  markSeenAndHide()
  router.push('/bank')
}

function goCreateCompany(path = '/mine/companies?create=new') {
  trackOnboardingEvent('welcome_create_click', 'welcome_modal')
  markSeenAndHide()
  router.push(path)
}

function openWechatHelp() {
  trackOnboardingEvent('welcome_wechat_click', 'welcome_modal')
  markSeenAndHide()
  window.dispatchEvent(
    new CustomEvent('solo:open-beta-contact', { detail: { source: 'welcome_modal' } }),
  )
}

function go(path: string) {
  markSeenAndHide()
  router.push(path)
}
</script>

<template>
  <NModal
    :show="props.show"
    preset="card"
    :title="isDemo ? '欢迎来到 SoloBooks' : '上手起跑线'"
    class="setup-welcome"
    :style="{ width: '540px', maxWidth: '92vw' }"
    :mask-closable="true"
    @update:show="onModalShowChange"
  >
    <!-- 演示账套：1 句话开场 + 3 条不同去向的短路径 -->
    <div v-if="isDemo" class="onboarding-sandbox-flow">
      <div class="welcome-intro-bar">
        <span class="sandbox-tag">
          <i class="ri-flask-line" aria-hidden="true" />
          <span>演示沙盒</span>
        </span>
        <p class="welcome-intro-text">
          已为你准备好 <strong>{{ currentCompany?.name || '【演示】杭州南山科技有限公司' }}</strong>（含 3 个月完整样本），选一种方式开始：
        </p>
      </div>

      <div class="start-options">
        <button type="button" class="start-option start-option-featured" @click="startDemoExperience">
          <i class="ri-sparkling-2-line" aria-hidden="true" />
          <span class="start-copy">
            <strong>30 秒体验 AI 记账与对账（推荐）</strong>
            <span>直接进入演示账套的银行流水智能认领，看 AI 如何自动配平、省掉手工 Excel</span>
          </span>
        </button>

        <button type="button" class="start-option" @click="goCreateCompany('/mine/companies?create=new')">
          <i class="ri-building-line" aria-hidden="true" />
          <span class="start-copy">
            <strong>建立我的真实企业账套</strong>
            <span>支持新公司 0 期初开记，也支持从其他代账/软件导入科目余额表转入</span>
          </span>
        </button>

        <button type="button" class="start-option start-option-wechat" @click="openWechatHelp">
          <i class="ri-wechat-line" aria-hidden="true" />
          <span class="start-copy">
            <strong>不确定怎么建账？加微信 1 对 1 帮你配好</strong>
            <span>支持新公司从零建账指导、旧账科目余额表期初核对，顺便进会计师答疑群</span>
          </span>
        </button>
      </div>
    </div>

    <!-- 非演示账套：常规公司建账引导 -->
    <div v-else class="onboarding-regular-flow">
      <div class="welcome-block">
        <p class="welcome-company">{{ currentCompany?.name || '当前账套' }}</p>
        <p class="welcome-line">
          启用日期
          <strong>{{ currentCompany?.startDate || '未填写' }}</strong>
        </p>
      </div>
      <p class="welcome-note">
        启用日期之前的钱和欠款记在「期初」，之后每一笔做到票、流、账一致与公私分明，看清真实利润与现金流。
      </p>

      <div class="start-options" style="margin-top: 14px;">
        <button type="button" class="start-option" @click="goCreateCompany('/mine/companies?create=new')">
          <i class="ri-seedling-line" aria-hidden="true" />
          <span class="start-copy">
            <strong>我是新成立的公司 · 从零建账</strong>
            <span>填一次主体信息，0 期初直接开记</span>
          </span>
        </button>
        <button type="button" class="start-option" @click="goCreateCompany('/mine/companies?create=migration')">
          <i class="ri-exchange-box-line" aria-hidden="true" />
          <span class="start-copy">
            <strong>从其他代账/软件转入 · 导入期初</strong>
            <span>导入科目余额表 Excel，把财务掌控权拿回自己手里</span>
          </span>
        </button>
        <button type="button" class="start-option start-option-wechat" @click="openWechatHelp">
          <i class="ri-wechat-line" aria-hidden="true" />
          <span class="start-copy">
            <strong>卡在建账或期初？加微信 1 对 1 协助核对</strong>
            <span>支持新公司建账指导或旧账科目余额表导入核对，顺便进会计师答疑群</span>
          </span>
        </button>
        <button type="button" class="start-option" @click="go('/guide')">
          <i class="ri-eye-line" aria-hidden="true" />
          <span class="start-copy">
            <strong>先看看上手指南</strong>
            <span>3 分钟了解完整月度记账与报税流程</span>
          </span>
        </button>
      </div>
    </div>

    <template #footer>
      <div class="welcome-footer">
        <SoloButton variant="ghost" size="small" @click="dismiss">先随便逛逛</SoloButton>
      </div>
    </template>
  </NModal>
</template>

<style scoped>
.welcome-block {
  padding: 12px 14px;
  border-radius: var(--solo-radius-control);
  background: var(--solo-bg-soft);
}

.welcome-company {
  margin: 0;
  color: var(--solo-text-primary);
  font-size: 15px;
  font-weight: 650;
}

.welcome-line {
  margin: 6px 0 0;
  color: var(--solo-text-secondary);
  font-size: 12.5px;
}

.welcome-line strong {
  color: var(--solo-text-primary);
  font-weight: 650;
}

.welcome-note {
  margin: 12px 0 0;
  color: var(--solo-text-secondary);
  font-size: 12.5px;
  line-height: 1.6;
}

.onboarding-sandbox-flow {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.welcome-intro-bar {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 14px;
  border-radius: var(--solo-radius-control);
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border-light);
}

.welcome-intro-text {
  margin: 0;
  color: var(--solo-text-secondary);
  font-size: 13px;
  line-height: 1.55;
}

.welcome-intro-text strong {
  color: var(--solo-text-primary);
  font-weight: 650;
}

.sandbox-tag {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  align-self: flex-start;
  padding: 2px 8px;
  border-radius: var(--solo-radius-control);
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border-light);
  color: var(--solo-primary);
  font-size: 11px;
  font-weight: 600;
}

.start-options {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.start-option {
  display: flex;
  align-items: center;
  gap: 14px;
  width: 100%;
  padding: 14px 16px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-control);
  background: var(--solo-bg-card);
  color: var(--solo-text-primary);
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: border-color 160ms ease-out, background-color 160ms ease-out;
}

.start-option:hover {
  border-color: var(--solo-primary);
  background: var(--solo-bg-blue-soft);
}

.start-option:focus-visible {
  outline: 2px solid var(--solo-primary);
  outline-offset: 1px;
}

.start-option > i {
  color: var(--solo-primary);
  font-size: 22px;
  flex-shrink: 0;
}

.start-option-wechat > i {
  color: var(--solo-wechat);
}

.start-copy {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.start-copy strong {
  font-size: 13.5px;
  font-weight: 650;
}

.start-copy span {
  color: var(--solo-text-secondary);
  font-size: 12px;
  line-height: 1.45;
}

.start-option-featured {
  border-color: var(--solo-primary);
  background: var(--solo-bg-blue-soft);
}

.welcome-footer {
  display: flex;
  align-items: center;
  justify-content: flex-start;
  gap: 8px;
}
</style>
