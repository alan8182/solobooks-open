/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { defineStore, getActivePinia } from 'pinia'
import { computed, ref } from 'vue'
import { getTodoSummary } from '@/api/todo'
import type { TodoItem } from '@/api/types'
import { useAuthStore } from '@/stores/auth'
import { formatTodoBadgeText, summarizeTodoCounts } from '@/utils/todoAction'

/**
 * 侧栏「待办」角标计数缓存：桌面侧栏与移动端抽屉共用同一份计数，
 * 按 currentCompanyId 自动失效；在待办页、工作台任务收件箱或结账页拉取全量待办时同步回填。
 * ponytail: 其他业务页（如报税/流水页）间接消除待办后，待切回待办页、切账套或刷新时重算，暂不引入全局事件总线。
 */
export const useTodoBadgeStore = defineStore('todoBadge', () => {
  const pendingCount = ref(0)
  const highCount = ref(0)
  const loading = ref(false)
  const loaded = ref(false)
  const loadedCompanyId = ref<string | null>(null)

  const hasPending = computed(() => pendingCount.value > 0)
  const badgeText = computed(() => formatTodoBadgeText(pendingCount.value))
  const badgeType = computed<'warning' | 'neutral'>(() => (highCount.value > 0 ? 'warning' : 'neutral'))
  const badgeTitle = computed(() => {
    if (pendingCount.value <= 0) return ''
    if (highCount.value > 0) {
      return `共 ${pendingCount.value} 项待办，其中 ${highCount.value} 项需优先处理`
    }
    return `共 ${pendingCount.value} 项待办`
  })

  async function ensureLoaded(force = false) {
    const authStore = useAuthStore()
    if (!authStore.isAuthenticated) return
    if (loading.value) return
    const companyId = authStore.currentCompanyId ?? null
    if (loaded.value && !force && loadedCompanyId.value === companyId) return

    loading.value = true
    try {
      const res = await getTodoSummary()
      pendingCount.value = Math.max(0, Number(res?.pendingCount) || 0)
      highCount.value = Math.max(0, Number(res?.highCount) || 0)
      loaded.value = true
      loadedCompanyId.value = companyId
    } catch {
      // 角标属于附属提醒，请求失败时静默降级，不阻塞侧边栏渲染
    } finally {
      loading.value = false
    }
  }

  function syncFromTodos(todos: readonly Pick<TodoItem, 'done' | 'dismissed' | 'priority'>[]) {
    const counts = summarizeTodoCounts(todos)
    pendingCount.value = counts.pendingCount
    highCount.value = counts.highCount
    loaded.value = true
    const companyId = useAuthStore().currentCompanyId ?? null
    if (companyId) {
      loadedCompanyId.value = companyId
    }
  }

  function reset() {
    pendingCount.value = 0
    highCount.value = 0
    loaded.value = false
    loadedCompanyId.value = null
  }

  return {
    pendingCount,
    highCount,
    loading,
    loaded,
    loadedCompanyId,
    hasPending,
    badgeText,
    badgeType,
    badgeTitle,
    ensureLoaded,
    syncFromTodos,
    reset,
  }
})

/** 仅在 Pinia 已激活时回填角标，避免未挂载 Pinia 的 composable 单元测试报错。 */
export function syncTodoBadgeIfActive(
  todos: readonly Pick<TodoItem, 'done' | 'dismissed' | 'priority'>[],
): void {
  if (!getActivePinia()) return
  useTodoBadgeStore().syncFromTodos(todos)
}
