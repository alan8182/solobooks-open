<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import { NButton, NTag, useMessage } from 'naive-ui'
import { useAuthStore } from '@/stores/auth'

const router = useRouter()
const authStore = useAuthStore()
const message = useMessage()
const switching = ref(false)

const currentCompany = computed(
  () => authStore.companies.find((co) => co.company_id === authStore.currentCompanyId) ?? null,
)
const isDemo = computed(() => currentCompany.value?.isDemo === true)
const firstRealCompany = computed(
  () => authStore.companies.find((co) => !co.isDemo) ?? null,
)

function goCreateCompany() {
  router.push('/mine/companies?create=new')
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
    <div class="banner-left">
      <i class="ri-flask-line banner-icon" aria-hidden="true" />
      <NTag size="tiny" type="warning" :bordered="false">演示账套</NTag>
      <span class="banner-text">
        当前正在浏览示例数据（<strong>{{ currentCompany?.name || '演示公司' }}</strong>），放心体验不会影响真实账目。
      </span>
    </div>
    <div class="banner-actions">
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
</template>

<style scoped>
.demo-sandbox-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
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
@media (max-width: 760px) {
  .demo-sandbox-banner {
    flex-wrap: wrap;
  }
  .banner-left {
    flex-wrap: wrap;
  }
  .banner-actions {
    width: 100%;
    justify-content: flex-end;
    flex-wrap: wrap;
  }
}
</style>
