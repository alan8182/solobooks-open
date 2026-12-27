<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed } from 'vue'
import { NCard, NProgress, NSpin, NTag } from 'naive-ui'
import { useUsageStore } from '@/stores/usage'
import AiUsageDetailPanel from './AiUsageDetailPanel.vue'
import { formatTokens } from './planHelpers'

const props = withDefaults(
  defineProps<{
    showPromoCard?: boolean
    defaultUsageExpanded?: boolean
  }>(),
  {
    showPromoCard: false,
    defaultUsageExpanded: false,
  },
)

const usageStore = useUsageStore()

const quotaInfo = computed(() => usageStore.summary?.quota ?? null)
const currentMonth = computed(() => usageStore.summary?.currentMonth ?? null)
const currentPlanCode = computed(() => quotaInfo.value?.planCode ?? 'trial')
const tokenBalance = computed(() => quotaInfo.value?.tokenBalance ?? 0)
const promoTokenBalance = computed(() => quotaInfo.value?.promoTokenBalance ?? 0)

const effectiveLimitTokens = computed(() => {
  const limit = quotaInfo.value?.limitTokens
  if (limit === null || limit === undefined) return null
  return limit + (quotaInfo.value?.bonusTokens ?? 0)
})

const quotaPercent = computed(() => {
  const limit = effectiveLimitTokens.value
  const used = quotaInfo.value?.usedTokens ?? 0
  if (!limit || limit <= 0) return 0
  return Math.min(100, Math.round((used / limit) * 100))
})

// 套餐本期剩余（不含充值点数）；usedTokens 含超出套餐后从点数扣减的部分
const planRemainingTokens = computed(() => {
  const limit = effectiveLimitTokens.value
  if (limit === null) return null
  return Math.max(0, limit - (quotaInfo.value?.usedTokens ?? 0))
})

const planTypeBadge = computed(() => {
  if (quotaInfo.value?.limitTokens === null) {
    return { label: '不限 AI 用量', type: 'success' as const }
  }
  if (quotaInfo.value?.periodType === 'annual') {
    return { label: '年付额度', type: 'primary' as const }
  }
  const label =
    currentPlanCode.value === 'trial' && (quotaInfo.value?.limitTokens ?? 0) >= 200_000
      ? '首月体验期'
      : '月度体验额度'
  return { label, type: 'default' as const }
})
</script>

<template>
  <NCard id="ai-usage" :bordered="false" class="overview-card mb-4">
    <NSpin :show="usageStore.loading && !quotaInfo" size="small">
      <!-- 顶部：当前方案 + 本周期消耗 -->
      <div class="overview-head">
        <div class="overview-plan">
          <div class="plan-title-row">
            <span class="plan-name">{{ quotaInfo?.planName || '免费体验版' }}</span>
            <NTag size="small" :type="planTypeBadge.type" :bordered="false">
              {{ planTypeBadge.label }}
            </NTag>
          </div>
          <div class="plan-meta-row">
            <span v-if="quotaInfo?.planExpiresAt">
              {{ quotaInfo.planExpiresAt }} 到期
            </span>
            <span v-if="quotaInfo?.maxCompanies != null">
              账套 {{ quotaInfo.companyCount ?? 0 }} / {{ quotaInfo.maxCompanies }}
            </span>
            <span v-if="effectiveLimitTokens !== null && quotaInfo?.periodStart">
              周期 {{ quotaInfo.periodStart }} ~ {{ quotaInfo.periodEnd }}
            </span>
            <span v-if="(quotaInfo?.bonusTokens ?? 0) > 0">
              含赠送 {{ formatTokens(quotaInfo?.bonusTokens ?? 0) }}
            </span>
          </div>
          <p v-if="quotaInfo?.limitTokens === null && currentPlanCode === 'trial'" class="unlimited-desc">
            自有部署环境，使用自备模型服务，AI 用量不设限。
          </p>
          <p v-else-if="quotaInfo?.limitTokens === null" class="unlimited-desc">
            当前方案不设 AI 用量限制。
          </p>
        </div>

        <div class="overview-consumed">
          <span class="stat-label">
            {{ quotaInfo?.periodType === 'annual' ? '本年度已消耗 AI Token' : '本月已消耗 AI Token' }}
          </span>
          <strong class="stat-value">
            {{ formatTokens(quotaInfo?.usedTokens ?? currentMonth?.totalTokens ?? 0) }}<span
              v-if="effectiveLimitTokens !== null"
              class="stat-total"
            > / {{ formatTokens(effectiveLimitTokens) }}</span>
          </strong>
        </div>
      </div>

      <!-- 中部：进度条 + 三池额度资产条 -->
      <div v-if="effectiveLimitTokens !== null" class="quota-section">
        <NProgress
          type="line"
          :percentage="quotaPercent"
          :show-indicator="false"
          :height="8"
          border-radius="4px"
          :status="quotaPercent >= 100 ? 'error' : 'default'"
        />

        <div class="pools-grid" :class="{ 'has-promo': promoTokenBalance > 0 }">
          <div class="pool-cell">
            <span class="pool-label">本期套餐剩余</span>
            <strong class="pool-value">
              本期剩余 {{ formatTokens(planRemainingTokens ?? 0) }} tokens
            </strong>
          </div>
          <div v-if="promoTokenBalance > 0" class="pool-cell pool-cell--promo">
            <span class="pool-label">新人体验包剩余</span>
            <strong class="pool-value">
              {{ formatTokens(promoTokenBalance) }}
              <span v-if="quotaInfo?.promoExpiresAt" class="pool-sub">
                {{ quotaInfo.promoExpiresAt }} 到期
              </span>
            </strong>
          </div>
          <div class="pool-cell">
            <span class="pool-label">永久充值点数</span>
            <strong class="pool-value">
              {{ formatTokens(tokenBalance) }}
              <span class="pool-sub">永不过期</span>
            </strong>
          </div>
        </div>

        <div class="quota-tip">
          <template v-if="quotaPercent >= 100">
            <template v-if="promoTokenBalance > 0">
              套餐额度已用完，后续优先从新人体验包扣减（剩余 {{ formatTokens(promoTokenBalance) }} 点，{{ quotaInfo?.promoExpiresAt }} 到期）
            </template>
            <template v-else-if="tokenBalance > 0">
              套餐额度已用完，后续 AI 调用自动从点数余额扣减（当前 {{ formatTokens(tokenBalance) }} 点）
            </template>
            <template v-else-if="currentPlanCode === 'trial'">
              <template v-if="props.showPromoCard">
                本期体验额度已用完，可 ¥1 解锁 80 万新人体验包，或升级云端标准版
              </template>
              <template v-else>
                本期体验额度已用完，请升级云端标准版、充值 AI 点数或等待下个周期自动恢复
              </template>
            </template>
            <template v-else>
              本年度 AI Token 额度已用完，请充值 AI 点数、联系客服或等待下个订阅周期自动恢复
            </template>
          </template>
          <template v-else>
            消耗顺序：优先扣本期套餐额度 → 再扣新人体验包 → 最后扣永久充值点数
          </template>
        </div>
      </div>

      <!-- 底部：内嵌折叠的 30 天趋势与场景明细 -->
      <AiUsageDetailPanel
        embedded
        :default-expanded="props.defaultUsageExpanded"
      />
    </NSpin>
  </NCard>
</template>

<style scoped>
.mb-4 {
  margin-bottom: 16px;
}

.overview-card {
  border-radius: var(--solo-radius-lg);
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-card);
}

.overview-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 20px;
}

.overview-plan {
  min-width: 0;
}

.plan-title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.plan-name {
  font-size: 18px;
  font-weight: 700;
  color: var(--solo-text-primary);
}

.plan-meta-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 14px;
  margin-top: 6px;
  font-size: 12.5px;
  color: var(--solo-text-muted);
  font-variant-numeric: tabular-nums;
}

.unlimited-desc {
  margin: 6px 0 0;
  font-size: 13px;
  color: var(--solo-text-secondary);
  line-height: 1.55;
}

.overview-consumed {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  flex-shrink: 0;
}

.stat-label {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.stat-value {
  font-size: 22px;
  font-weight: 700;
  color: var(--solo-primary);
  font-variant-numeric: tabular-nums;
  line-height: 1.25;
  margin-top: 2px;
}

.stat-total {
  font-size: 13px;
  font-weight: 500;
  color: var(--solo-text-muted);
}

.quota-section {
  margin-top: 14px;
}

.pools-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  margin-top: 12px;
}

.pools-grid.has-promo {
  grid-template-columns: repeat(3, minmax(0, 1fr));
}

.pool-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 10px 12px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-soft);
}

.pool-cell--promo {
  background: var(--solo-warning-bg, #fff7e6);
}

.pool-label {
  font-size: 11.5px;
  color: var(--solo-text-muted);
}

.pool-value {
  font-size: 13.5px;
  font-weight: 650;
  color: var(--solo-text-primary);
  font-variant-numeric: tabular-nums;
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 6px;
}

.pool-sub {
  font-size: 11.5px;
  font-weight: 400;
  color: var(--solo-text-muted);
}

.quota-tip {
  margin-top: 10px;
  font-size: 12px;
  color: var(--solo-text-muted);
  line-height: 1.5;
}

@media (max-width: 768px) {
  .overview-head {
    flex-direction: column;
    gap: 10px;
  }
  .overview-consumed {
    align-items: flex-start;
  }
  .pools-grid,
  .pools-grid.has-promo {
    grid-template-columns: 1fr;
  }
}
</style>
