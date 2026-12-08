<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
/**
 * 独立窄窗待确认页（/pending-actions）：
 * 供 WorkBuddy 等外部 MCP 客户端的内置浏览器同窗确认草稿。
 * 无左侧导航栏，专为 400–600px 侧栏宽度排版，核心确认交互完全复用 AgentActionCard。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NButton, NSpin, NTag } from 'naive-ui'
import AgentActionCard from '@/components/business/AgentActionCard.vue'
import { getAgentAction, listAgentActions, type AgentActionItem } from '@/api/agent'
import { useAuthStore } from '@/stores/auth'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()

const focusActionId = computed(() => String(route.query.actionId || '').trim())
const targetCompanyId = computed(() => String(route.query.companyId || '').trim())

const loading = ref(true)
const loadError = ref('')
const companyMismatch = ref(false)
const focusMissingHint = ref(false)
const pendingActions = ref<AgentActionItem[]>([])
const focusedResolvedAction = ref<AgentActionItem | null>(null)
const resolvedInSession = ref(0)

const currentCompanyName = computed(() => authStore.currentCompany?.name || '当前账套')

const displayActions = computed<AgentActionItem[]>(() => {
  const list: AgentActionItem[] = []
  if (focusedResolvedAction.value) {
    list.push(focusedResolvedAction.value)
  }
  for (const item of pendingActions.value) {
    if (!focusedResolvedAction.value || item.id !== focusedResolvedAction.value.id) {
      list.push(item)
    }
  }
  return list
})

async function redirectToLogin() {
  await router.replace(`/login?redirect=${encodeURIComponent(route.fullPath)}`)
}

async function reloginForCompany() {
  authStore.logout()
  await redirectToLogin()
}

async function loadActions() {
  loading.value = true
  loadError.value = ''
  companyMismatch.value = false
  focusMissingHint.value = false
  focusedResolvedAction.value = null

  try {
    await authStore.fetchProfile()
  } catch {
    loading.value = false
    await redirectToLogin()
    return
  }

  try {
    const targetCompany = targetCompanyId.value
    if (targetCompany && authStore.currentCompanyId !== targetCompany) {
      const hasMembership = authStore.companies.some((c) => c.company_id === targetCompany)
      if (!hasMembership) {
        companyMismatch.value = true
        pendingActions.value = []
        return
      }
      await authStore.switchCompanyContext(targetCompany)
    }

    const pending = await listAgentActions('pending')
    const targetActionId = focusActionId.value

    if (targetActionId) {
      const idx = pending.findIndex((item) => item.id === targetActionId)
      if (idx >= 0) {
        const focused = pending[idx]
        pendingActions.value = [focused, ...pending.slice(0, idx), ...pending.slice(idx + 1)]
      } else {
        pendingActions.value = pending
        try {
          focusedResolvedAction.value = await getAgentAction(targetActionId)
        } catch {
          focusMissingHint.value = true
        }
      }
    } else {
      pendingActions.value = pending
    }
  } catch {
    loadError.value = '待确认草稿加载失败，请稍后重试。'
  } finally {
    loading.value = false
  }
}

async function handleResolved() {
  resolvedInSession.value += 1
  try {
    const pending = await listAgentActions('pending')
    const targetActionId = focusActionId.value
    if (targetActionId) {
      const idx = pending.findIndex((item) => item.id === targetActionId)
      if (idx >= 0) {
        const focused = pending[idx]
        pendingActions.value = [focused, ...pending.slice(0, idx), ...pending.slice(idx + 1)]
        focusedResolvedAction.value = null
      } else {
        pendingActions.value = pending
        try {
          focusedResolvedAction.value = await getAgentAction(targetActionId)
        } catch {
          focusedResolvedAction.value = null
        }
      }
    } else {
      pendingActions.value = pending
      focusedResolvedAction.value = null
    }
  } catch {
    loadError.value = '刷新待确认列表失败，请点击刷新重试。'
  }
}

function goWorkbench() {
  router.push('/')
}

onMounted(() => {
  void loadActions()
})

watch([focusActionId, targetCompanyId], () => {
  void loadActions()
})
</script>

<template>
  <div class="pending-page">
    <header class="pending-topbar">
      <div class="topbar-inner">
        <div class="topbar-title-group">
          <h1 class="topbar-title">待确认草稿</h1>
          <NTag size="small" :bordered="false" class="company-tag">{{ currentCompanyName }}</NTag>
          <span v-if="pendingActions.length > 0" class="pending-count-pill">
            {{ pendingActions.length }} 项待确认
          </span>
        </div>
        <div class="topbar-actions">
          <NButton size="small" quaternary :loading="loading" @click="loadActions">
            刷新
          </NButton>
          <NButton size="small" text type="primary" @click="goWorkbench">
            打开工作台
          </NButton>
        </div>
      </div>
    </header>

    <main class="pending-main">
      <div v-if="loading" class="state-box">
        <NSpin size="medium" />
        <p class="state-desc">正在加载待确认草稿...</p>
      </div>

      <section v-else-if="companyMismatch" class="notice-card notice-warning">
        <h2 class="notice-title">账套账号不匹配</h2>
        <p class="notice-desc">
          当前登录账号不属于该草稿所在公司，请切换对应账号后继续。
        </p>
        <div class="notice-actions">
          <NButton type="primary" size="small" @click="reloginForCompany">
            切换账号登录
          </NButton>
          <NButton size="small" @click="goWorkbench">打开工作台</NButton>
        </div>
      </section>

      <section v-else-if="loadError" class="notice-card">
        <h2 class="notice-title">加载未完成</h2>
        <p class="notice-desc">{{ loadError }}</p>
        <div class="notice-actions">
          <NButton type="primary" size="small" @click="loadActions">重试</NButton>
        </div>
      </section>

      <template v-else>
        <div v-if="focusMissingHint" class="inline-hint">
          指定的草稿已不存在或无权查看，以下为当前账套其余待确认事项。
        </div>

        <div v-if="displayActions.length > 0" class="cards-stack">
          <div
            v-for="item in displayActions"
            :key="item.id"
            class="card-slot"
            :class="{ 'card-slot-focused': focusActionId && item.id === focusActionId }"
          >
            <div v-if="focusActionId && item.id === focusActionId" class="focused-badge">
              当前草稿
            </div>
            <AgentActionCard :action="item" @resolved="handleResolved" />
          </div>
        </div>

        <section v-else class="empty-card">
          <div class="empty-icon">
            <i class="ri-checkbox-circle-line" aria-hidden="true" />
          </div>
          <h2 class="empty-title">
            {{ resolvedInSession > 0 ? '本轮草稿已全部确认完成' : '当前没有待确认草稿' }}
          </h2>
          <p class="empty-desc">
            {{
              resolvedInSession > 0
                ? '你可以回到对话继续查账、起草下一批单据，或运行结账检查。'
                : 'AI 起草的凭证、对账建议和计提草稿都会集中出现在这里等待你确认。'
            }}
          </p>
          <div class="empty-actions">
            <NButton size="small" @click="loadActions">刷新列表</NButton>
            <NButton type="primary" size="small" @click="goWorkbench">打开完整工作台</NButton>
          </div>
        </section>
      </template>
    </main>
  </div>
</template>

<style scoped>
.pending-page {
  min-height: 100vh;
  background: var(--solo-bg-page);
  color: var(--solo-text-primary);
}

.pending-topbar {
  position: sticky;
  top: 0;
  z-index: 20;
  background: var(--solo-bg-nav);
  border-bottom: 1px solid var(--solo-border-light);
  backdrop-filter: blur(8px);
}

.topbar-inner {
  max-width: 640px;
  margin: 0 auto;
  padding: 12px 16px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.topbar-title-group {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  min-width: 0;
}

.topbar-title {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
  color: var(--solo-text-primary);
  line-height: 1.3;
}

.company-tag {
  max-width: 180px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.pending-count-pill {
  display: inline-flex;
  align-items: center;
  padding: 2px 8px;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
  font-size: 12px;
  font-weight: 500;
}

.topbar-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}

.pending-main {
  max-width: 640px;
  margin: 0 auto;
  padding: 16px;
}

.state-box {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  padding: 56px 16px;
}

.state-desc {
  margin: 0;
  font-size: 13px;
  color: var(--solo-text-muted);
}

.inline-hint {
  margin-bottom: 12px;
  padding: 10px 12px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border-light);
  font-size: 12px;
  color: var(--solo-text-secondary);
}

.cards-stack {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.card-slot {
  position: relative;
}

.card-slot-focused {
  padding: 10px;
  border-radius: var(--solo-radius-lg);
  background: var(--solo-bg-blue-soft);
  border: 1px solid var(--solo-border);
}

.focused-badge {
  display: inline-flex;
  align-items: center;
  margin-bottom: 8px;
  padding: 2px 8px;
  border-radius: var(--solo-radius-sm);
  background: var(--solo-bg-card);
  color: var(--solo-primary);
  font-size: 11px;
  font-weight: 600;
}

.notice-card,
.empty-card {
  padding: 24px 20px;
  border-radius: var(--solo-radius-lg);
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border-light);
  box-shadow: var(--solo-shadow-sm);
}

.notice-warning {
  background: var(--solo-warning-bg);
  border-color: var(--solo-border);
}

.notice-title,
.empty-title {
  margin: 0 0 8px;
  font-size: 15px;
  font-weight: 600;
  color: var(--solo-text-primary);
}

.notice-desc,
.empty-desc {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--solo-text-secondary);
}

.notice-actions,
.empty-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 16px;
}

.empty-card {
  text-align: center;
}

.empty-icon {
  margin-bottom: 10px;
  font-size: 28px;
  color: var(--solo-income);
}

.empty-actions {
  justify-content: center;
}
</style>
