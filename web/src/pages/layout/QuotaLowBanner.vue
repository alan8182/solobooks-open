<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { useUsageStore } from '@/stores/usage'
import { triggerPromoCheckout } from '@/utils/promoCheckout'

const DISMISS_KEY = 'solo:promo-banner-dismissed'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()
const usageStore = useUsageStore()
const isOwner = computed(() => authStore.canManageBilling)

function readDismissed(): boolean {
  try {
    return typeof sessionStorage !== 'undefined' && sessionStorage.getItem(DISMISS_KEY) === '1'
  } catch {
    return false
  }
}

const dismissed = ref(readDismissed())

const quota = computed(() => usageStore.summary?.quota ?? null)

const visible = computed(() => {
  if (dismissed.value) return false
  if (route.path === '/mine/plan') return false
  return quota.value?.promoLowQuota === true
})

const isExhausted = computed(() => (quota.value?.remainingTokens ?? 0) <= 0)

const headlineText = computed(() => {
  if (isOwner.value) {
    return isExhausted.value ? '本期免费体验额度已用完' : '本期免费体验额度即将用完'
  }
  return isExhausted.value ? '当前企业 AI 额度已用完' : '当前企业 AI 额度即将用完'
})

const remainingBadge = computed(() => {
  if (isExhausted.value) return '已耗尽'
  const remaining = quota.value?.remainingTokens ?? 0
  const label = remaining >= 10_000
    ? `${(remaining / 10_000).toFixed(1)} 万`
    : remaining.toLocaleString('zh-CN')
  return `仅剩 ${label} Token`
})

function dismiss() {
  dismissed.value = true
  try {
    sessionStorage.setItem(DISMISS_KEY, '1')
  } catch { /* ignore */ }
}
</script>

<template>
  <div
    v-if="visible"
    class="quota-low-banner"
    :class="{ 'is-exhausted': isExhausted }"
    role="status"
  >
    <div class="banner-copy">
      <p class="banner-title">
        <span v-if="isOwner" class="banner-badge">新人首月限时</span>
        <span class="banner-headline">{{ headlineText }}</span><span
          v-if="!isExhausted"
          class="banner-remaining"
        >（{{ remainingBadge }}）</span>
      </p>
      <p class="banner-desc">
        <template v-if="isOwner">
          ¥1 解锁 80 万 Token（30 天有效），或升级云端标准版。
        </template>
        <template v-else>
          请联系企业所有者扩容或充值，以免影响 AI 记账与分析功能。
        </template>
      </p>
    </div>
    <div class="banner-offer" :class="{ 'is-plain': !isOwner }">
      <template v-if="isOwner">
        <div class="banner-price" aria-label="新人首月 ¥1，原价 ¥80">
          <span class="banner-price-currency">¥</span>
          <span class="banner-price-amount">1</span>
          <del class="banner-price-original">原价 ¥80</del>
        </div>
        <button
          type="button"
          class="banner-button primary"
          @click="triggerPromoCheckout((to) => router.push(to))"
        >
          立即解锁
          <i class="ri-arrow-right-line" aria-hidden="true" />
        </button>
        <button
          type="button"
          class="banner-button"
          @click="router.push('/mine/plan?plan=standard')"
        >
          升级标准版 ¥598/年
        </button>
      </template>
      <button type="button" class="banner-close" aria-label="关闭提醒" @click="dismiss">
        <i class="ri-close-line" aria-hidden="true" />
      </button>
    </div>
  </div>
</template>

<style scoped>
.quota-low-banner {
  display: flex;
  align-items: stretch;
  justify-content: space-between;
  max-width: var(--page-width);
  margin: 0 auto 16px;
  overflow: hidden;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius);
  background: var(--solo-bg-blue-soft);
}

.quota-low-banner.is-exhausted {
  background: var(--solo-expense-bg);
}

.banner-copy {
  flex: 1;
  min-width: 0;
  padding: 11px 16px;
}

.banner-title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
  margin: 0;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--solo-text-primary);
  line-height: 1.45;
}

.banner-badge {
  display: inline-flex;
  align-items: center;
  padding: 1px 7px;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
  font-size: 11px;
  font-weight: 600;
  line-height: 1.5;
}

.banner-headline {
  font-weight: 600;
}

.banner-remaining {
  color: var(--solo-warning);
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.quota-low-banner.is-exhausted .banner-remaining {
  color: var(--solo-expense);
}

.banner-desc {
  margin: 2px 0 0;
  font-size: 12.5px;
  color: var(--solo-text-secondary);
  line-height: 1.5;
}

.banner-offer {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-shrink: 0;
  padding: 0 12px 0 14px;
  border-left: 1px dashed var(--solo-border);
  background: var(--solo-bg-card);
}

.banner-offer.is-plain {
  border-left: 0;
  background: transparent;
  padding-left: 0;
}

.banner-price {
  display: flex;
  align-items: baseline;
  gap: 1px;
  padding-right: 2px;
  color: var(--solo-primary);
  white-space: nowrap;
}

.banner-price-currency {
  font-size: 14px;
  font-weight: 700;
}

.banner-price-amount {
  font-size: 26px;
  font-weight: 750;
  line-height: 1;
  letter-spacing: -0.02em;
  font-variant-numeric: tabular-nums;
}

.banner-price-original {
  margin-left: 6px;
  font-size: 11px;
  font-weight: 500;
  color: var(--solo-text-muted);
}

.banner-button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 2px;
  height: 30px;
  padding: 0 8px;
  border: 0;
  border-radius: var(--solo-radius);
  background: transparent;
  color: var(--solo-text-secondary);
  font: inherit;
  font-size: 12px;
  font-weight: 600;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease;
}

.banner-button:hover,
.banner-button:focus-visible {
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
}

.banner-button.primary {
  padding: 0 12px;
  background: var(--solo-primary);
  color: var(--solo-bg-card);
}

.banner-button.primary:hover,
.banner-button.primary:focus-visible {
  background: var(--solo-primary-light);
  color: var(--solo-bg-card);
}

.banner-button.primary i {
  font-size: 14px;
}

.banner-close {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border: 0;
  border-radius: var(--solo-radius-sm);
  background: transparent;
  color: var(--solo-text-muted);
  font-size: 15px;
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease;
}

.banner-close:hover,
.banner-close:focus-visible {
  background: var(--solo-bg-soft);
  color: var(--solo-text-primary);
}

@media (max-width: 960px) {
  .quota-low-banner {
    flex-wrap: wrap;
  }

  .banner-copy {
    flex-basis: 100%;
  }

  .banner-offer {
    width: 100%;
    justify-content: flex-end;
    padding: 8px 12px;
    border-top: 1px dashed var(--solo-border);
    border-left: 0;
  }
}

@media (max-width: 560px) {
  .banner-offer {
    flex-wrap: wrap;
  }
}
</style>
