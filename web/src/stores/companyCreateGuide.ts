/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

/**
 * 新建主体成功后的「下一步引导」托管。
 *
 * 建账成功会自动切换账套；PageTabs 监听 `currentCompanyId` 变化后推进
 * `scopeEpoch`，AppLayout 用这个代际换 key 重挂当前页（见 `pages/layout/PageTabs.vue`）。
 * 引导卡片原本只是页面内的局部状态，重挂时会被一起冲掉——用户只看到弹窗消失、
 * 回到主体列表，没有任何下一步提示。
 *
 * 因此创建成功时先把引导托管到页面外，重挂后的新实例在 onMounted 取回并重新打开。
 * 托管只用于「自动切换账套」这一跳，带短时效，避免用户离开后再次进入时弹出旧结果。
 */

import { defineStore } from 'pinia'
import { ref } from 'vue'
import type { CompanyOnboardingType } from '@/utils/companyOnboarding'

export interface CreateCompanySuccessGuide {
  companyId: string
  name: string
  onboardingType: CompanyOnboardingType
  /** 创建时选定的开始记账月份（该月 1 日） */
  startDate: string | null
  switched: boolean
  /** 创建前停留的账套名：切换失败时要说清「还停在哪个账套」 */
  prevCompanyName: string | null
}

/** 托管只在重挂载的瞬间有效；超过这个时间说明用户已经离开，不该再弹旧结果 */
export const CREATE_GUIDE_HOLD_MS = 60_000

export const useCompanyCreateGuideStore = defineStore('companyCreateGuide', () => {
  const pending = ref<CreateCompanySuccessGuide | null>(null)
  const heldAt = ref(0)

  function hold(guide: CreateCompanySuccessGuide) {
    pending.value = guide
    heldAt.value = Date.now()
  }

  /** 取走并清空托管结果；过期结果直接丢弃。 */
  function take(): CreateCompanySuccessGuide | null {
    const guide = pending.value
    const at = heldAt.value
    pending.value = null
    heldAt.value = 0
    if (!guide) return null
    if (Date.now() - at > CREATE_GUIDE_HOLD_MS) return null
    return guide
  }

  function clear() {
    pending.value = null
    heldAt.value = 0
  }

  return { pending, hold, take, clear }
})
