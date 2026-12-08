/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { reactive } from 'vue'
import SignerNameBanner from '@/components/business/SignerNameBanner.vue'

const mocks = vi.hoisted(() => ({
  authStore: null as any,
  updateProfile: vi.fn(async () => ({ message: 'ok' })),
  warning: vi.fn(),
  error: vi.fn(),
  success: vi.fn(),
}))

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => mocks.authStore,
}))

vi.mock('@/api/auth', () => ({
  updateProfile: mocks.updateProfile,
}))

vi.mock('naive-ui', async (importOriginal) => ({
  ...(await importOriginal<typeof import('naive-ui')>()),
  useMessage: () => ({
    warning: mocks.warning,
    error: mocks.error,
    success: mocks.success,
    info: vi.fn(),
  }),
}))

describe('SignerNameBanner', () => {
  beforeEach(() => {
    mocks.updateProfile.mockClear()
    mocks.warning.mockClear()
    mocks.error.mockClear()
    mocks.success.mockClear()
    mocks.authStore = reactive({
      user: {
        user_id: 'u_1',
        phone: '13800138000',
        nickname: '',
      },
      fetchProfile: vi.fn(async () => {
        mocks.authStore.user.nickname = '张明'
      }),
    })
  })

  it('renders reminder when nickname is empty and hides when nickname is set', () => {
    const emptyWrapper = mount(SignerNameBanner)
    expect(emptyWrapper.text()).toContain('尚未设置姓名')
    expect(emptyWrapper.text()).toContain('去补充姓名')

    mocks.authStore.user.nickname = '杨会计'
    const namedWrapper = mount(SignerNameBanner)
    expect(namedWrapper.find('.signer-name-banner').exists()).toBe(false)
  })

  it('dismisses reminder when clicking 暂不提醒', async () => {
    const wrapper = mount(SignerNameBanner)
    const dismissBtn = wrapper.findAll('button').find((b) => b.text().includes('暂不提醒'))
    expect(dismissBtn).toBeDefined()
    await dismissBtn!.trigger('click')
    expect(wrapper.find('.signer-name-banner').exists()).toBe(false)
  })

  it('saves entered name inline, refreshes profile, and emits saved', async () => {
    const wrapper = mount(SignerNameBanner)
    const editBtn = wrapper.findAll('button').find((b) => b.text().includes('去补充姓名'))
    await editBtn!.trigger('click')

    const input = wrapper.find('input')
    await input.setValue('张明')

    const saveBtn = wrapper.findAll('button').find((b) => b.text().trim() === '保存')
    expect(saveBtn).toBeDefined()
    await saveBtn!.trigger('click')
    await flushPromises()

    expect(mocks.updateProfile).toHaveBeenCalledWith({ nickname: '张明' })
    expect(mocks.authStore.fetchProfile).toHaveBeenCalled()
    expect(wrapper.emitted('saved')).toEqual([['张明']])
    expect(wrapper.find('.signer-name-banner').exists()).toBe(false)
  })
})
