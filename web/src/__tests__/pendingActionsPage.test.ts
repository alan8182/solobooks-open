/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { defineComponent, reactive } from 'vue'
import PendingActionsPage from '@/pages/pending-actions/index.vue'
import { resolveAuthRedirect } from '@/router/guards'

const harness = vi.hoisted(() => ({
  route: {
    path: '/pending-actions',
    fullPath: '/pending-actions?actionId=a1&companyId=c1',
    query: {} as Record<string, string>,
  },
  routerReplace: vi.fn(async () => undefined),
  routerPush: vi.fn(async () => undefined),
  listAgentActions: vi.fn(),
  getAgentAction: vi.fn(),
  fetchProfile: vi.fn(),
  switchCompanyContext: vi.fn(),
  logout: vi.fn(),
  setAuthState: null as null | ((companyId: string, companies: Array<{ company_id: string; name: string }>) => void),
}))

vi.mock('vue-router', () => ({
  useRoute: () => harness.route,
  useRouter: () => ({
    replace: harness.routerReplace,
    push: harness.routerPush,
  }),
}))

vi.mock('@/api/agent', () => ({
  listAgentActions: harness.listAgentActions,
  getAgentAction: harness.getAgentAction,
}))

vi.mock('@/stores/auth', async () => {
  const { reactive } = await import('vue')
  const authState = reactive({
    currentCompanyId: 'c1',
    companies: [{ company_id: 'c1', name: '甲公司' }],
  })
  harness.setAuthState = (companyId, companies) => {
    authState.currentCompanyId = companyId
    authState.companies = companies
  }
  return {
    useAuthStore: () => ({
      get currentCompanyId() {
        return authState.currentCompanyId
      },
      get companies() {
        return authState.companies
      },
      get currentCompany() {
        return authState.companies.find((c) => c.company_id === authState.currentCompanyId) ?? null
      },
      fetchProfile: harness.fetchProfile,
      switchCompanyContext: async (companyId: string) => {
        await harness.switchCompanyContext(companyId)
        authState.currentCompanyId = companyId
      },
      logout: harness.logout,
    }),
  }
})

vi.mock('@/components/business/AgentActionCard.vue', () => ({
  default: defineComponent({
    name: 'AgentActionCard',
    props: {
      action: { type: Object, required: true },
    },
    emits: ['resolved'],
    template: '<div class="stub-action-card" :data-id="action.id">{{ action.title }} ({{ action.status }})</div>',
  }),
}))

function makeAction(id: string, title: string, status = 'pending') {
  return {
    id,
    actionType: 'propose_voucher',
    status,
    title,
    payload: {},
    evidence: {},
    createdAt: '2026-12-04T10:00:00Z',
  }
}

describe('PendingActions route guard & page', () => {
  beforeEach(() => {
    harness.route.query = reactive({})
    harness.route.fullPath = '/pending-actions'
    harness.routerReplace.mockClear()
    harness.routerPush.mockClear()
    harness.listAgentActions.mockReset()
    harness.getAgentAction.mockReset()
    harness.fetchProfile.mockReset()
    harness.switchCompanyContext.mockReset()
    harness.logout.mockClear()
    harness.setAuthState?.('c1', [{ company_id: 'c1', name: '甲公司' }])
    harness.fetchProfile.mockResolvedValue({ user_id: 'u1' })
  })

  it('redirects unauthenticated /pending-actions with query to /login?redirect=...', () => {
    const redirect = resolveAuthRedirect(
      {
        path: '/pending-actions',
        fullPath: '/pending-actions?actionId=a1&companyId=c1',
        meta: { requiresAuth: true },
      },
      null,
    )
    expect(redirect).toBe(
      '/login?redirect=%2Fpending-actions%3FactionId%3Da1%26companyId%3Dc1',
    )
  })

  it('switches company when user is a member and prioritizes target actionId', async () => {
    harness.setAuthState?.('c1', [
      { company_id: 'c1', name: '甲公司' },
      { company_id: 'c2', name: '乙公司' },
    ])
    harness.switchCompanyContext.mockResolvedValue(undefined)
    harness.route.query = reactive({ actionId: 'a2', companyId: 'c2' })
    harness.route.fullPath = '/pending-actions?actionId=a2&companyId=c2'
    harness.listAgentActions.mockResolvedValue([
      makeAction('a1', '第一条草稿'),
      makeAction('a2', '目标草稿'),
    ])

    const wrapper = mount(PendingActionsPage)
    await flushPromises()

    expect(harness.fetchProfile).toHaveBeenCalledTimes(1)
    expect(harness.switchCompanyContext).toHaveBeenCalledWith('c2')
    expect(harness.listAgentActions).toHaveBeenCalledWith('pending')
    const cards = wrapper.findAll('.stub-action-card')
    expect(cards.map((c) => c.attributes('data-id'))).toEqual(['a2', 'a1'])
    expect(wrapper.text()).toContain('乙公司')
    expect(wrapper.text()).toContain('当前草稿')
  })

  it('shows mismatch notice and skips listAgentActions when companyId is not accessible', async () => {
    harness.route.query = reactive({ actionId: 'a9', companyId: 'c_foreign' })
    harness.route.fullPath = '/pending-actions?actionId=a9&companyId=c_foreign'

    const wrapper = mount(PendingActionsPage)
    await flushPromises()

    expect(harness.switchCompanyContext).not.toHaveBeenCalled()
    expect(harness.listAgentActions).not.toHaveBeenCalled()
    expect(wrapper.text()).toContain('账套账号不匹配')
  })

  it('fetches getAgentAction when focus actionId is already resolved', async () => {
    harness.route.query = reactive({ actionId: 'a_done', companyId: 'c1' })
    harness.route.fullPath = '/pending-actions?actionId=a_done&companyId=c1'
    harness.listAgentActions.mockResolvedValue([makeAction('a_other', '其余草稿')])
    harness.getAgentAction.mockResolvedValue(makeAction('a_done', '已确认凭证', 'approved'))

    const wrapper = mount(PendingActionsPage)
    await flushPromises()

    expect(harness.getAgentAction).toHaveBeenCalledWith('a_done')
    const cards = wrapper.findAll('.stub-action-card')
    expect(cards.map((c) => c.attributes('data-id'))).toEqual(['a_done', 'a_other'])
    expect(wrapper.text()).toContain('已确认凭证 (approved)')
  })
})
