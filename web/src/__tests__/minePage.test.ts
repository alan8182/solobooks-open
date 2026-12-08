/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { ref } from 'vue'

vi.mock('vue-router', () => ({
  useRoute: () => ({ query: {} }),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}))

vi.mock('vue-echarts', () => ({
  default: { name: 'VChart', template: '<div class="vchart-stub" />' },
}))

vi.mock('@/api/auth', () => ({
  setPassword: vi.fn(),
  updateProfile: vi.fn(),
}))

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({
    token: 'test-token',
    user: {
      user_id: 'user-1234567890',
      nickname: '杨会计',
      phone: '13800138000',
      phone_bound: true,
      wechat_bound: true,
      wechat_web_bound: false,
      has_password: true,
      companies: [{ company_id: 'c1', name: '杭州梭罗科技', role: 'owner' }],
      current_company_id: 'c1',
    },
    companies: [{ company_id: 'c1', name: '杭州梭罗科技', role: 'owner' }],
    currentCompanyId: 'c1',
    currentRole: 'owner',
    canManageBilling: true,
    fetchProfile: vi.fn(),
    logout: vi.fn(),
  }),
}))

vi.mock('@/stores/workspaceView', () => ({
  useWorkspaceViewStore: () => ({
    mode: 'accounting',
    setMode: vi.fn(),
  }),
}))

vi.mock('@/stores/usage', () => ({
  useUsageStore: () => ({
    loading: false,
    summary: ref({
      quota: {
        planCode: 'trial',
        planName: '免费体验版',
        periodType: 'monthly',
        periodStart: '2026-12-01',
        periodEnd: '2026-12-31',
        limitTokens: 100000,
        bonusTokens: 0,
        usedTokens: 25000,
        remainingTokens: 75000,
        tokenBalance: 5000,
      },
      currentMonth: { calls: 3, promptTokens: 1000, completionTokens: 500, totalTokens: 1500 },
      previousMonth: { calls: 1, promptTokens: 500, completionTokens: 200, totalTokens: 700 },
      byScene: [],
      daily: [],
    }),
    ensureLoaded: vi.fn(),
  }),
}))

vi.mock('naive-ui', async (importOriginal) => {
  const actual = await importOriginal<typeof import('naive-ui')>()
  return {
    ...actual,
    useMessage: () => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() }),
  }
})

import MinePage from '@/pages/mine/index.vue'

describe('个人设置页 (/mine)', () => {
  it('移除显示密度与团队协作卡，合并套餐与用量且只保留一个订阅入口', async () => {
    const wrapper = mount(MinePage)
    await flushPromises()

    const text = wrapper.text()
    expect(text).not.toContain('显示密度')
    expect(text).not.toContain('团队协作')

    const planButtons = wrapper
      .findAll('button')
      .filter((btn) => btn.text().includes('套餐与订阅'))
    expect(planButtons).toHaveLength(1)

    expect(text).toContain('账号与安全')
    expect(text).toContain('工作台视图')
    expect(text).toContain('杭州梭罗科技')
  })
})
