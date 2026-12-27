<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { NAlert, NButton, NSpin, NTag } from 'naive-ui'
import type { PricingItem } from '@/api/billing'
import { PLAN_CARDS, formatPriceDisplay } from './planHelpers'

defineProps<{
  pricingLoaded: boolean
  pricingLoading: boolean
  pricingByCode: Record<string, PricingItem>
  currentPlanCode: string
  highlightedPlan: string
  creatingPlan: string
  anyChannelAvailable: boolean
  canManageBilling: boolean
}>()

const emit = defineEmits<{
  buy: [planCode: string]
}>()
</script>

<template>
  <section class="tiers-section mb-5">
    <div class="section-head">
      <h3>选择适合您的订阅方案</h3>
      <span class="section-sub">年付开通 180 天内无理由退费（已交付人工服务按次扣减）</span>
    </div>

    <NAlert
      v-if="pricingLoaded && !anyChannelAvailable"
      type="warning"
      :bordered="false"
      class="mb-4"
    >
      当前暂未开启在线支付通道；如需开通云端标准版或人机双签版服务，请联系客服人工办理。
    </NAlert>

    <NSpin :show="pricingLoading" size="small">
      <div class="tiers-grid">
        <div
          v-for="tier in PLAN_CARDS"
          :key="tier.code"
          class="tier-card"
          :class="{
            recommended: tier.recommended,
            highlighted: highlightedPlan === tier.code,
            active: currentPlanCode === tier.code,
          }"
        >
          <div class="tier-top">
            <div class="tier-badges">
              <span class="tier-badge" :class="{ brand: tier.recommended }">
                {{ tier.badge }}
              </span>
              <NTag v-if="currentPlanCode === tier.code" size="tiny" type="success" :bordered="false">
                当前方案
              </NTag>
            </div>
            <h4 class="tier-name">{{ pricingByCode[tier.code]?.planName || tier.name }}</h4>
            <p class="tier-tagline">{{ tier.tagline }}</p>
            <div class="tier-price-row">
              <span class="tier-currency">¥</span>
              <span class="tier-price">
                {{ formatPriceDisplay(pricingByCode[tier.code]?.priceAnnual, tier.fallbackPrice) }}
              </span>
              <span class="tier-unit">{{ tier.unit }}</span>
            </div>
          </div>

          <ul class="tier-features">
            <li
              v-for="feat in tier.features"
              :key="feat.text"
              :class="{ muted: !feat.included }"
            >
              <i :class="feat.included ? 'ri-checkbox-circle-fill' : 'ri-close-circle-line'" />
              <span>{{ feat.text }}</span>
            </li>
          </ul>

          <div class="tier-footer">
            <NButton v-if="tier.code === 'trial'" block secondary disabled>
              {{ currentPlanCode === 'trial' ? '当前正在使用' : '注册默认基础方案' }}
            </NButton>
            <NButton
              v-else
              block
              :type="tier.recommended || highlightedPlan === tier.code ? 'primary' : 'default'"
              :secondary="!tier.recommended && highlightedPlan !== tier.code"
              :loading="creatingPlan === tier.code"
              :disabled="!canManageBilling || Boolean(creatingPlan) || (pricingLoaded && !anyChannelAvailable)"
              @click="emit('buy', tier.code)"
            >
              <template #icon><i class="ri-secure-payment-line" /></template>
              <template v-if="!canManageBilling">仅企业所有者可开通</template>
              <template v-else-if="pricingLoaded && !anyChannelAvailable">暂未开通在线支付</template>
              <template v-else-if="currentPlanCode === tier.code">续费顺延 1 年</template>
              <template v-else>立即开通 {{ pricingByCode[tier.code]?.planName || tier.name }}</template>
            </NButton>
          </div>
        </div>
      </div>

      <p class="terms-footnote">
        开通或续费即视为同意
        <a href="/agreement" target="_blank" rel="noreferrer">《服务协议（含付费订阅与退款规则）》</a>
        及
        <a href="/privacy" target="_blank" rel="noreferrer">《隐私政策》</a>。本平台为 AI 辅助自管账软件，不构成法定审计报告；已交付人工服务按旧账导入 100 元/次、会计师季度审账复核 500 元/次扣减后退还余款。
      </p>
    </NSpin>
  </section>
</template>

<style scoped>
.mb-4 {
  margin-bottom: 16px;
}

.mb-5 {
  margin-bottom: 20px;
}

.section-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px 12px;
  margin: 4px 0 12px;
}

.section-head h3 {
  margin: 0;
  font-size: 15.5px;
  font-weight: 650;
  color: var(--solo-text-primary);
}

.section-sub {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.tiers-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 14px;
  align-items: stretch;
}

.tier-card {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  padding: 18px;
  border-radius: var(--solo-radius-lg);
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-card);
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.tier-card.recommended,
.tier-card.highlighted {
  border-color: var(--solo-primary);
  box-shadow: 0 6px 20px rgba(23, 71, 176, 0.08);
}

.tier-badges {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-bottom: 8px;
}

.tier-badge {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
  color: var(--solo-text-secondary);
  background: var(--solo-bg-soft);
}

.tier-badge.brand {
  color: var(--solo-primary);
  background: var(--solo-bg-blue-soft, #edf3ff);
}

.tier-name {
  margin: 0;
  font-size: 17px;
  font-weight: 700;
  color: var(--solo-text-primary);
}

.tier-tagline {
  margin: 5px 0 12px;
  font-size: 12.5px;
  color: var(--solo-text-muted);
  line-height: 1.45;
  min-height: 36px;
}

.tier-price-row {
  display: flex;
  align-items: baseline;
  gap: 2px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--solo-border-light);
}

.tier-currency {
  font-size: 15px;
  font-weight: 650;
  color: var(--solo-text-primary);
}

.tier-price {
  font-size: 28px;
  font-weight: 750;
  color: var(--solo-text-primary);
  font-variant-numeric: tabular-nums;
  line-height: 1.1;
}

.tier-unit {
  font-size: 12px;
  color: var(--solo-text-muted);
  margin-left: 4px;
}

.tier-features {
  list-style: none;
  padding: 12px 0 16px;
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
  flex: 1;
}

.tier-features li {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  font-size: 12.5px;
  color: var(--solo-text-primary);
  line-height: 1.45;
}

.tier-features li i {
  margin-top: 2px;
  font-size: 14px;
  color: var(--solo-primary);
  flex-shrink: 0;
}

.tier-features li.muted {
  color: var(--solo-text-muted);
}

.tier-features li.muted i {
  color: var(--solo-text-muted);
}

.terms-footnote {
  margin: 12px 2px 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--solo-text-muted);
}

.terms-footnote a {
  color: var(--solo-primary);
  text-decoration: none;
}

.terms-footnote a:hover {
  text-decoration: underline;
}

@media (max-width: 960px) {
  .tiers-grid {
    grid-template-columns: 1fr;
  }
  .tier-tagline {
    min-height: auto;
  }
}
</style>
