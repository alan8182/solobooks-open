<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed } from 'vue'
import type { QuotaExceededContext } from '@/api/agent'
import { quotaNoticeFor } from '@/utils/quotaNotice'

const props = withDefaults(
  defineProps<{
    context?: QuotaExceededContext | null
    /** AskAiPanel 等不能中途离开当前流程的场景可只显示说明 */
    showActions?: boolean
    compact?: boolean
    variant?: 'inline' | 'toast'
  }>(),
  {
    context: null,
    showActions: true,
    compact: false,
    variant: 'inline',
  },
)

const emit = defineEmits<{
  select: [to: string]
  close: []
}>()

const notice = computed(() => quotaNoticeFor(props.context))
</script>

<template>
  <div
    class="quota-exceeded-notice"
    :class="{ 'is-compact': compact, 'is-toast': variant === 'toast' }"
    role="status"
    aria-live="polite"
  >
    <div class="quota-exceeded-head">
      <span class="quota-exceeded-icon" aria-hidden="true">
        <i class="ri-flashlight-line" />
      </span>
      <div class="quota-exceeded-heading">
        <strong class="quota-exceeded-title">{{ notice.title }}</strong>
        <span class="quota-exceeded-badge">{{ notice.badge }}</span>
      </div>
      <button
        v-if="variant === 'toast'"
        type="button"
        class="quota-exceeded-close"
        aria-label="关闭提示"
        @click="emit('close')"
      >
        <i class="ri-close-line" aria-hidden="true" />
      </button>
    </div>

    <p class="quota-exceeded-desc">{{ notice.description }}</p>

    <div v-if="showActions && notice.actions.length" class="quota-exceeded-actions">
      <button
        v-for="action in notice.actions"
        :key="action.to"
        type="button"
        class="quota-exceeded-btn"
        :class="{ 'is-primary': action.primary }"
        @click="emit('select', action.to)"
      >
        <span>{{ action.label }}</span>
        <i v-if="action.primary" class="ri-arrow-right-line quota-exceeded-btn-arrow" aria-hidden="true" />
      </button>
    </div>
  </div>
</template>

<style scoped>
.quota-exceeded-notice {
  box-sizing: border-box;
  width: 100%;
  padding: 14px 16px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius);
  background: var(--solo-bg-card);
  color: var(--solo-text-primary);
  white-space: normal;
}

.quota-exceeded-notice.is-compact {
  padding: 12px 14px;
}

.quota-exceeded-notice.is-toast {
  /* 抵消 Naive UI .n-notification-main 默认的 margin-left: 8px，使卡片严丝合缝 */
  margin-left: -8px;
  width: calc(100% + 8px);
  padding: 16px 18px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg);
  box-shadow: var(--solo-shadow-lg);
}

.quota-exceeded-head {
  display: flex;
  align-items: center;
  gap: 10px;
}

.quota-exceeded-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  width: 32px;
  height: 32px;
  border-radius: var(--solo-radius);
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
  font-size: 16px;
}

.is-toast .quota-exceeded-icon {
  width: 34px;
  height: 34px;
}

.quota-exceeded-heading {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
  flex: 1 1 auto;
  min-width: 0;
}

.quota-exceeded-title {
  color: var(--solo-text-primary);
  font-size: 14px;
  font-weight: 600;
  line-height: 1.4;
}

.quota-exceeded-badge {
  display: inline-flex;
  align-items: center;
  padding: 1px 8px;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-warning-bg);
  color: var(--solo-warning);
  font-size: 11px;
  font-weight: 600;
  line-height: 1.5;
  white-space: nowrap;
}

.quota-exceeded-close {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  width: 26px;
  height: 26px;
  margin-right: -4px;
  padding: 0;
  border: none;
  border-radius: var(--solo-radius-sm);
  background: transparent;
  color: var(--solo-text-muted);
  font-size: 16px;
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease;
}

.quota-exceeded-close:hover,
.quota-exceeded-close:focus-visible {
  background: var(--solo-bg-soft);
  color: var(--solo-text-primary);
}

.quota-exceeded-desc {
  margin: 10px 0 0;
  color: var(--solo-text-secondary);
  font-size: 13px;
  line-height: 1.65;
  font-variant-numeric: tabular-nums;
}

.quota-exceeded-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px solid var(--solo-border-light);
}

.quota-exceeded-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  height: 32px;
  padding: 0 12px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius);
  background: var(--solo-bg-card);
  color: var(--solo-text-primary);
  font: inherit;
  font-size: 12.5px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  cursor: pointer;
  transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
}

.is-toast .quota-exceeded-btn {
  flex: 1 1 0;
}

.quota-exceeded-btn:hover,
.quota-exceeded-btn:focus-visible {
  border-color: var(--solo-primary);
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
}

.quota-exceeded-btn.is-primary {
  border-color: var(--solo-primary);
  background: var(--solo-primary);
  color: var(--solo-bg-card);
}

.quota-exceeded-btn.is-primary:hover,
.quota-exceeded-btn.is-primary:focus-visible {
  border-color: var(--solo-primary-light);
  background: var(--solo-primary-light);
  color: var(--solo-bg-card);
}

.quota-exceeded-btn.is-primary:active {
  border-color: var(--solo-primary-dark);
  background: var(--solo-primary-dark);
  color: var(--solo-bg-card);
}

.quota-exceeded-btn-arrow {
  font-size: 14px;
}
</style>
