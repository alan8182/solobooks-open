/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import {
  enterFirmClient,
  getFirmMe,
  type FirmInfo,
  type FirmMemberSelf,
  type FirmRole,
} from '@/api/firm'
import { useAuthStore } from './auth'
import { useTabsStore } from './tabs'

const CLIENT_CTX_STORAGE_KEY = 'solo:firm-client-context'

export interface ActiveFirmClientContext {
  firmId: string
  firmName: string
  companyId: string
  companyName: string
  firmRole: FirmRole
}

function loadStoredContext(): ActiveFirmClientContext | null {
  try {
    const raw = sessionStorage.getItem(CLIENT_CTX_STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw)
    if (parsed && typeof parsed.companyId === 'string' && typeof parsed.firmId === 'string') {
      return parsed as ActiveFirmClientContext
    }
  } catch {
    // ignore storage errors
  }
  return null
}

function saveStoredContext(ctx: ActiveFirmClientContext | null) {
  try {
    if (ctx) {
      sessionStorage.setItem(CLIENT_CTX_STORAGE_KEY, JSON.stringify(ctx))
    } else {
      sessionStorage.removeItem(CLIENT_CTX_STORAGE_KEY)
    }
  } catch {
    // ignore storage errors
  }
}

export const useFirmStore = defineStore('firm', () => {
  const loaded = ref(false)
  const loading = ref(false)
  const hasFirm = ref(false)
  const firm = ref<FirmInfo | null>(null)
  const member = ref<FirmMemberSelf | null>(null)
  const stats = ref<{
    activeClientCount: number
    myAssignedCount: number
    activeMemberCount: number
  } | null>(null)
  const activeClientContext = ref<ActiveFirmClientContext | null>(loadStoredContext())

  const isAdmin = computed(() => member.value?.role === 'admin')

  async function ensureLoaded(force = false) {
    if (loaded.value && !force) return
    if (loading.value) return
    loading.value = true
    try {
      const resp = await getFirmMe()
      hasFirm.value = Boolean(resp.hasFirm)
      firm.value = resp.firm ?? null
      member.value = resp.member ?? null
      stats.value = resp.stats ?? null
      loaded.value = true
      if (!hasFirm.value) {
        clearClientContext()
      }
    } catch {
      // 静默兜底：不影响独立老板或主应用初始化
      hasFirm.value = false
      firm.value = null
      member.value = null
      stats.value = null
    } finally {
      loading.value = false
    }
  }

  async function enterClient(companyId: string) {
    const authStore = useAuthStore()
    const tabsStore = useTabsStore()
    const resp = await enterFirmClient(companyId)
    authStore.setSession({
      access_token: resp.accessToken,
      user_id: authStore.user?.user_id || authStore.userId || '',
      company_id: resp.companyId,
    })
    const ctx: ActiveFirmClientContext = {
      firmId: resp.firm.id,
      firmName: resp.firm.name,
      companyId: resp.companyId,
      companyName: resp.companyName,
      firmRole: resp.firmRole,
    }
    activeClientContext.value = ctx
    saveStoredContext(ctx)
    await authStore.fetchProfile()
    tabsStore.reset()
    return resp
  }

  function clearClientContext() {
    activeClientContext.value = null
    saveStoredContext(null)
  }

  function reset() {
    loaded.value = false
    loading.value = false
    hasFirm.value = false
    firm.value = null
    member.value = null
    stats.value = null
    clearClientContext()
  }

  return {
    loaded,
    loading,
    hasFirm,
    firm,
    member,
    stats,
    isAdmin,
    activeClientContext,
    ensureLoaded,
    enterClient,
    clearClientContext,
    reset,
  }
})
