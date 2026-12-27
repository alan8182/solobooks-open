/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import SettingsLayout from '@/pages/mine/SettingsLayout.vue'
import { SETTINGS_PATHS, filterSettingsNavGroups, isSettingsPath } from '@/utils/settingsNav'
import type { CompanyRole } from '@/utils/permissions'

const mockState = vi.hoisted(() => ({
  currentRole: 'owner' as CompanyRole,
  currentCompanyId: 'c1',
  companies: [{ company_id: 'c1', name: '杭州梭罗科技', role: 'owner' }],
}))

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({
    get currentRole() {
      return mockState.currentRole
    },
    get currentCompanyId() {
      return mockState.currentCompanyId
    },
    get companies() {
      return mockState.companies
    },
  }),
}))

function makeRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      {
        path: '',
        component: SettingsLayout,
        children: SETTINGS_PATHS.map((fullPath) => ({
          path: fullPath.slice(1),
          component: { template: `<div class="stub-page">${fullPath}</div>` },
        })),
      },
    ],
  })
}

describe('SettingsLayout & settingsNav', () => {
  it('recognizes all 12 settings routes and excludes /mine/salary', () => {
    for (const path of SETTINGS_PATHS) {
      expect(isSettingsPath(path), `${path} 应归属设置中心`).toBe(true)
    }
    expect(isSettingsPath('/mine/salary')).toBe(false)
    expect(isSettingsPath('/')).toBe(false)
    expect(isSettingsPath('/vouchers')).toBe(false)
  })

  it('renders all 4 groups flat for owner and switches child routes cleanly', async () => {
    mockState.currentRole = 'owner'
    const router = makeRouter()
    await router.push('/mine')
    await router.isReady()

    const wrapper = mount(SettingsLayout, {
      global: { plugins: [router] },
    })

    const text = wrapper.text()
    expect(text).toContain('设置中心')
    expect(text).toContain('杭州梭罗科技')
    expect(text).toContain('个人账号')
    expect(text).toContain('企业与协作')
    expect(text).toContain('提醒与集成')
    expect(text).toContain('账务配置')
    expect(text).toContain('账号与安全')
    expect(text).toContain('套餐与 AI 用量')
    expect(text).toContain('企业账套')
    expect(text).toContain('会计科目')
    expect(text).toContain('期初建账')
    expect(text).toContain('税费种认定')

    const activeBtn = wrapper.find('button.rail-item.active')
    expect(activeBtn.text()).toContain('账号与安全')
    expect(activeBtn.attributes('aria-current')).toBe('page')

    const accountsBtn = wrapper.findAll('button.rail-item').find((b) => b.text().includes('会计科目'))
    expect(accountsBtn).toBeTruthy()
    await accountsBtn!.trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/mine/accounts')
    expect(wrapper.find('button.rail-item.active').text()).toContain('会计科目')

    wrapper.unmount()
  })

  it('filters permission-gated items (audit-share, mcp) for viewer role', () => {
    const ownerPaths = filterSettingsNavGroups('owner').flatMap((g) => g.items.map((i) => i.path))
    expect(ownerPaths).toContain('/mine/audit-share')
    expect(ownerPaths).toContain('/mine/mcp')

    const viewerPaths = filterSettingsNavGroups('viewer').flatMap((g) => g.items.map((i) => i.path))
    expect(viewerPaths).not.toContain('/mine/audit-share')
    expect(viewerPaths).not.toContain('/mine/mcp')
    expect(viewerPaths).toContain('/mine')
    expect(viewerPaths).toContain('/mine/notifications')
  })
})
