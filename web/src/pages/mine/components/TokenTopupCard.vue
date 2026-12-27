<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, ref } from 'vue'
import { NAlert, NButton, NCard, NInputNumber } from 'naive-ui'
import type { TokenTopupConfig } from '@/api/billing'
import { formatTokens } from './planHelpers'

const props = defineProps<{
  config: TokenTopupConfig
  tokenBalance: number
  anyChannelAvailable: boolean
  canManageBilling: boolean
  creating: boolean
  busy: boolean
}>()

const emit = defineEmits<{
  submit: [amountYuan: number]
}>()

const TOPUP_QUICK_YUAN = [10, 30, 100, 300]
const topupYuan = ref<number | null>(10)

const topupAvailable = computed(() => props.config.enabled && props.anyChannelAvailable)
const topupTokens = computed(() => {
  const yuan = topupYuan.value
  if (!yuan || !props.config.tokensPerYuan) return 0
  return Math.round(yuan * props.config.tokensPerYuan)
})
const topupAmountValid = computed(() => {
  const yuan = topupYuan.value
  if (!yuan) return false
  return Number.isInteger(yuan) && yuan >= props.config.minYuan && yuan <= props.config.maxYuan
})

function handleSubmit() {
  if (!topupAmountValid.value || !topupYuan.value) return
  emit('submit', topupYuan.value)
}
</script>

<template>
  <NCard :bordered="false" class="topup-card mb-4">
    <div class="topup-head">
      <div class="topup-head-main">
        <h4>AI 点数充值</h4>
        <p>
          1 元 = {{ config.tokensPerYuan.toLocaleString('zh-CN') }} 点（1 点 = 1 token），永久有效；先扣套餐额度，用尽后自动扣点数。
        </p>
      </div>
      <div class="topup-balance">
        <span class="balance-label">当前点数余额</span>
        <strong class="balance-value">{{ formatTokens(tokenBalance) }}</strong>
      </div>
    </div>

    <div class="topup-body">
      <div class="topup-quick">
        <button
          v-for="yuan in TOPUP_QUICK_YUAN"
          :key="yuan"
          type="button"
          class="topup-quick-btn"
          :class="{ active: topupYuan === yuan }"
          :disabled="creating || busy || !canManageBilling"
          @click="topupYuan = yuan"
        >
          {{ yuan }} 元
        </button>
      </div>
      <NInputNumber
        v-model:value="topupYuan"
        class="topup-input"
        :min="config.minYuan"
        :max="config.maxYuan"
        :precision="0"
        :step="1"
        :show-button="false"
        :disabled="creating || busy || !canManageBilling"
        placeholder="自定义金额"
      >
        <template #prefix>¥</template>
      </NInputNumber>
      <div class="topup-preview">
        到账 <strong>{{ formatTokens(topupTokens) }}</strong> 点
      </div>
      <NButton
        type="primary"
        class="topup-submit"
        :loading="creating"
        :disabled="!canManageBilling || !topupAvailable || !topupAmountValid || busy"
        @click="handleSubmit"
      >
        <template #icon><i class="ri-add-circle-line" /></template>
        {{ canManageBilling ? '立即充值' : '仅所有者可充值' }}
      </NButton>
    </div>

    <NAlert v-if="!anyChannelAvailable" type="warning" :bordered="false" class="mt-2">
      当前暂未开启在线支付通道；如需充值 AI 点数，请联系客服人工办理。
    </NAlert>
  </NCard>
</template>

<style scoped>
.mb-4 {
  margin-bottom: 16px;
}

.mt-2 {
  margin-top: 8px;
}

.topup-card {
  border-radius: var(--solo-radius-lg);
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-card);
}

.topup-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 20px;
}

.topup-head-main h4 {
  margin: 0 0 4px;
  font-size: 15px;
  font-weight: 700;
  color: var(--solo-text-primary);
}

.topup-head-main p {
  margin: 0;
  max-width: 620px;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--solo-text-muted);
}

.topup-balance {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  flex-shrink: 0;
}

.balance-label {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.balance-value {
  font-size: 20px;
  font-weight: 700;
  color: var(--solo-primary);
  font-variant-numeric: tabular-nums;
}

.topup-body {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px 12px;
  margin-top: 14px;
}

.topup-quick {
  display: flex;
  gap: 8px;
}

.topup-quick-btn {
  min-width: 62px;
  padding: 6px 12px;
  border-radius: var(--solo-radius);
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-card);
  color: var(--solo-text-primary);
  font-size: 13px;
  cursor: pointer;
  transition: all 0.15s ease;
}

.topup-quick-btn:hover:not(:disabled) {
  border-color: var(--solo-primary);
}

.topup-quick-btn.active {
  border-color: var(--solo-primary);
  background: var(--solo-primary-soft);
  color: var(--solo-primary);
  font-weight: 600;
}

.topup-quick-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.topup-input {
  width: 124px;
}

.topup-preview {
  font-size: 13px;
  color: var(--solo-text-muted);
  margin-right: auto;
}

.topup-preview strong {
  color: var(--solo-primary);
  font-size: 14.5px;
  font-variant-numeric: tabular-nums;
}

@media (max-width: 768px) {
  .topup-head {
    flex-direction: column;
    gap: 8px;
  }
  .topup-balance {
    align-items: flex-start;
  }
  .topup-preview {
    margin-right: 0;
  }
}
</style>
