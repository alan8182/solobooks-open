/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { useRouter } from 'vue-router'
import { useMessage } from 'naive-ui'
import { useAuthStore } from '@/stores/auth'
import { useFirmStore } from '@/stores/firm'
import { useUsageStore } from '@/stores/usage'
import { useTodoBadgeStore } from '@/stores/todoBadge'

/**
 * 统一登出：清理鉴权态与全部账号/账套维度的全局缓存，
 * 避免同浏览器切换账号后残留上一账号的用量、待办角标或财税机构状态。
 */
export function useLogout() {
  const router = useRouter()
  const message = useMessage()
  const authStore = useAuthStore()
  const firmStore = useFirmStore()
  const usageStore = useUsageStore()
  const todoBadgeStore = useTodoBadgeStore()

  function logout(options: { showToast?: boolean } = {}) {
    authStore.logout()
    firmStore.reset()
    usageStore.reset()
    todoBadgeStore.reset()
    if (options.showToast) {
      message.success('已退出登录')
    }
    void router.push('/login')
  }

  return { logout }
}
