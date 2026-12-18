<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { getActivePinia } from 'pinia'
import { useWorkspaceViewStore } from '@/stores/workspaceView'

const route = useRoute()
const router = useRouter()

const isBoss = computed(() => {
  if (!getActivePinia()) return true
  try {
    return useWorkspaceViewStore().isBoss
  } catch {
    return true
  }
})

const tabs = [
  {
    path: '/bank',
    label: '公户流水',
    desc: '银行收支明细与对账',
    icon: 'ri-bank-line',
    group: 'funds',
  },
  {
    path: '/private-expenses',
    label: '老板私账',
    desc: '无票支出、平台收支与转公账',
    icon: 'ri-wallet-3-line',
    group: 'funds',
  },
  {
    path: '/reports/advance-balances',
    label: '垫付未报销',
    desc: '老板与员工账内待报余额',
    icon: 'ri-hand-coin-line',
    group: 'advance',
  },
  {
    path: '/reports/ar-aging',
    label: '客户欠款',
    desc: '待收回的客户款项与账龄',
    icon: 'ri-arrow-left-down-line',
    group: 'aging',
  },
  {
    path: '/reports/ap-aging',
    label: '待付账款',
    desc: '待支付给供应商的款项',
    icon: 'ri-arrow-right-up-line',
    group: 'aging',
  },
] as const

const currentPath = computed(() => route?.path || '')

function isActive(path: string) {
  return currentPath.value.startsWith(path)
}

function go(path: string) {
  if (isActive(path)) return
  const month = route?.query?.month
  router?.push({
    path,
    query: month ? { month: String(month) } : {},
  })
}
</script>

<template>
  <nav
    v-if="isBoss"
    class="boss-track-nav no-print"
    aria-label="资金与往来切换"
  >
    <div class="track-tabs" role="tablist">
      <button
        v-for="tab in tabs"
        :key="tab.path"
        type="button"
        role="tab"
        class="track-tab"
        :class="{ active: isActive(tab.path) }"
        :aria-selected="isActive(tab.path)"
        :title="tab.desc"
        @click="go(tab.path)"
      >
        <i :class="tab.icon" aria-hidden="true" />
        <span>{{ tab.label }}</span>
      </button>
    </div>
  </nav>
</template>

<style scoped>
.boss-track-nav {
  margin-bottom: 14px;
  border-bottom: 1px solid var(--solo-border-light);
}

.track-tabs {
  display: flex;
  align-items: center;
  gap: 4px;
  overflow-x: auto;
  scrollbar-width: none;
}

.track-tabs::-webkit-scrollbar {
  display: none;
}

.track-tab {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 8px 12px;
  margin-bottom: -1px;
  border: 0;
  border-bottom: 2px solid transparent;
  border-radius: var(--solo-radius-sm) var(--solo-radius-sm) 0 0;
  background: transparent;
  color: var(--solo-text-secondary);
  font: inherit;
  font-size: 13.5px;
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
  transition: color 160ms ease-out, background-color 160ms ease-out, border-color 160ms ease-out;
}

.track-tab i {
  font-size: 15px;
}

.track-tab:hover {
  color: var(--solo-text-primary);
  background: var(--solo-bg-soft);
}

.track-tab:focus-visible {
  outline: 2px solid var(--solo-primary);
  outline-offset: -2px;
}

.track-tab.active {
  color: var(--solo-primary);
  font-weight: 600;
  border-bottom-color: var(--solo-primary);
}
</style>
