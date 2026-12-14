<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import { NButton, NTag } from 'naive-ui'
import { useAuthStore } from '@/stores/auth'
import { useFirmStore } from '@/stores/firm'

const router = useRouter()
const authStore = useAuthStore()
const firmStore = useFirmStore()

const showBanner = computed(() => {
  if (!firmStore.hasFirm || !firmStore.activeClientContext) return false
  return firmStore.activeClientContext.companyId === authStore.currentCompanyId
})

const ctx = computed(() => firmStore.activeClientContext)

function goBackToFirm() {
  router.push('/firm')
}

function goClosingWizard() {
  router.push('/closing-wizard?step=3')
}
</script>

<template>
  <div v-if="showBanner && ctx" class="firm-client-banner no-print" role="region" aria-label="财税代账客户上下文">
    <div class="banner-left">
      <i class="ri-briefcase-4-line banner-icon" aria-hidden="true" />
      <span class="firm-name">{{ ctx.firmName }}</span>
      <span class="sep">/</span>
      <span class="client-label">当前代账客户：<strong>{{ ctx.companyName }}</strong></span>
      <NTag size="tiny" type="info" :bordered="false">
        {{ ctx.firmRole === 'admin' ? '机构主管 · 穿透审核' : '主办会计' }}
      </NTag>
    </div>
    <div class="banner-actions">
      <NButton size="tiny" secondary type="primary" @click="goClosingWizard">
        月结审核关账
      </NButton>
      <NButton size="tiny" quaternary @click="goBackToFirm">
        <template #icon><i class="ri-arrow-left-line" /></template>
        返回机构工作台
      </NButton>
    </div>
  </div>
</template>

<style scoped>
.firm-client-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin: 12px 0 4px;
  padding: 8px 14px;
  border-radius: var(--solo-radius-control, 8px);
  border: 1px solid rgba(22, 93, 255, 0.2);
  background: var(--solo-bg-blue-soft, #f0f6ff);
  font-size: 13px;
  color: var(--solo-text-primary);
}
.banner-left {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.banner-icon {
  color: var(--solo-primary);
  font-size: 15px;
}
.firm-name {
  font-weight: 600;
  color: var(--solo-primary);
}
.sep {
  color: var(--solo-text-muted);
}
.client-label {
  color: var(--solo-text-secondary);
}
.client-label strong {
  color: var(--solo-text-primary);
}
.banner-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
</style>
