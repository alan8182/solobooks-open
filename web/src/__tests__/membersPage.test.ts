/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { NPopconfirm } from 'naive-ui'
import MembersPage from '@/pages/mine/members.vue'

const harness = vi.hoisted(() => ({
  push: vi.fn(),
  success: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
  info: vi.fn(),
  auth: null as any,
  fetchCompanyMembers: vi.fn(),
  fetchCompanyInvitations: vi.fn(),
  removeCompanyMember: vi.fn(),
  leaveCompany: vi.fn(),
  revokeCompanyInvitation: vi.fn(),
  updateCompanyMember: vi.fn(),
  createCompanyInvitation: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: harness.push }),
}))

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => harness.auth,
}))

vi.mock('@/api/auth', () => ({
  updateCompany: vi.fn(),
}))

vi.mock('@/api/members', () => ({
  fetchCompanyMembers: (...args: unknown[]) => harness.fetchCompanyMembers(...args),
  fetchCompanyInvitations: (...args: unknown[]) => harness.fetchCompanyInvitations(...args),
  removeCompanyMember: (...args: unknown[]) => harness.removeCompanyMember(...args),
  leaveCompany: (...args: unknown[]) => harness.leaveCompany(...args),
  revokeCompanyInvitation: (...args: unknown[]) => harness.revokeCompanyInvitation(...args),
  updateCompanyMember: (...args: unknown[]) => harness.updateCompanyMember(...args),
  createCompanyInvitation: (...args: unknown[]) => harness.createCompanyInvitation(...args),
}))

vi.mock('naive-ui', async (importOriginal) => ({
  ...await importOriginal<typeof import('naive-ui')>(),
  useMessage: () => ({
    success: harness.success,
    error: harness.error,
    warning: harness.warning,
    info: harness.info,
  }),
}))

describe('mine/members.vue 取消授权与退出协作', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    harness.fetchCompanyInvitations.mockResolvedValue({ invitations: [] })
    harness.removeCompanyMember.mockResolvedValue({
      userId: 'u-acc',
      role: 'accountant',
      status: 'removed',
      removed: true,
    })
    harness.leaveCompany.mockResolvedValue({
      companyId: 'c-1',
      userId: 'u-acc',
      left: true,
    })
  })

  it('所有者点击「取消授权」确认后调用 removeCompanyMember 并刷新成员列表', async () => {
    harness.auth = {
      currentCompanyId: 'c-1',
      currentCompany: { name: '星辰科技' },
      canManageMembers: true,
      fetchProfile: vi.fn(),
    }
    harness.fetchCompanyMembers
      .mockResolvedValueOnce({
        members: [
          {
            userId: 'u-owner',
            role: 'owner',
            status: 'active',
            isOwner: true,
            nickname: '周老板',
            avatar: '',
            phoneMasked: '139****0001',
          },
          {
            userId: 'u-acc',
            role: 'accountant',
            status: 'active',
            isOwner: false,
            nickname: '陈会计',
            avatar: '',
            phoneMasked: '139****0002',
          },
        ],
        postingPolicy: 'owner_self_post',
      })
      .mockResolvedValueOnce({
        members: [
          {
            userId: 'u-owner',
            role: 'owner',
            status: 'active',
            isOwner: true,
            nickname: '周老板',
            avatar: '',
            phoneMasked: '139****0001',
          },
        ],
        postingPolicy: 'owner_self_post',
      })

    const wrapper = mount(MembersPage, { global: { stubs: { teleport: true } } })
    await flushPromises()

    expect(wrapper.text()).toContain('取消授权')
    expect(wrapper.text()).toContain('陈会计')

    const removeConfirm = wrapper
      .findAllComponents(NPopconfirm)
      .find((p) => p.props('positiveText') === '确认取消授权')
    expect(removeConfirm).toBeTruthy()
    removeConfirm!.vm.$emit('positive-click')
    await flushPromises()

    expect(harness.removeCompanyMember).toHaveBeenCalledWith('c-1', 'u-acc')
    expect(harness.success).toHaveBeenCalledWith('已取消该成员授权')
    expect(harness.fetchCompanyMembers).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).not.toContain('陈会计')
  })

  it('非所有者看到「退出该企业」并确认后调用 leaveCompany、刷新 profile 并跳 /mine/companies', async () => {
    harness.auth = {
      currentCompanyId: 'c-1',
      currentCompany: { name: '星辰科技' },
      canManageMembers: false,
      fetchProfile: vi.fn(async () => undefined),
    }
    harness.fetchCompanyMembers.mockResolvedValue({
      members: [
        {
          userId: 'u-owner',
          role: 'owner',
          status: 'active',
          isOwner: true,
          nickname: '周老板',
          avatar: '',
          phoneMasked: '139****0001',
        },
        {
          userId: 'u-acc',
          role: 'accountant',
          status: 'active',
          isOwner: false,
          nickname: '陈会计',
          avatar: '',
          phoneMasked: '139****0002',
        },
      ],
      postingPolicy: 'owner_self_post',
    })

    const wrapper = mount(MembersPage, { global: { stubs: { teleport: true } } })
    await flushPromises()

    expect(wrapper.text()).toContain('退出该企业')

    const leaveConfirm = wrapper
      .findAllComponents(NPopconfirm)
      .find((p) => p.props('positiveText') === '确认退出')
    expect(leaveConfirm).toBeTruthy()
    leaveConfirm!.vm.$emit('positive-click')
    await flushPromises()

    expect(harness.leaveCompany).toHaveBeenCalledWith('c-1')
    expect(harness.auth.fetchProfile).toHaveBeenCalledTimes(1)
    expect(harness.success).toHaveBeenCalledWith('已退出该企业')
    expect(harness.push).toHaveBeenCalledWith('/mine/companies')
  })
})
