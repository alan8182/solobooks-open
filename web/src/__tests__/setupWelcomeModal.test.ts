/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import SetupWelcomeModal from '@/components/business/SetupWelcomeModal.vue'
import { useAuthStore } from '@/stores/auth'

const h = vi.hoisted(() => ({
  push: vi.fn(),
  trackOnboardingEvent: vi.fn(),
}))
vi.mock('vue-router', () => ({ useRouter: () => ({ push: h.push }) }))
vi.mock('@/api/setup', () => ({
  trackOnboardingEvent: h.trackOnboardingEvent,
}))
vi.mock('naive-ui', async (importOriginal) => {
  const actual = await importOriginal<typeof import('naive-ui')>()
  return {
    ...actual,
    useMessage: () => ({ success: vi.fn(), warning: vi.fn(), error: vi.fn() }),
  }
})

describe('SetupWelcomeModal 新用户三通道分流引导与埋点', () => {
  let wrapper: any = null

  beforeEach(() => {
    setActivePinia(createPinia())
    h.push.mockReset()
    h.trackOnboardingEvent.mockReset()
  })

  afterEach(() => {
    if (wrapper) {
      wrapper.unmount()
      wrapper = null
    }
    document.body.innerHTML = ''
  })

  function setDemoUser(isDemo = true) {
    const auth = useAuthStore()
    auth.user = {
      user_id: 'u1',
      nickname: '测试用户',
      has_password: true,
      current_company_id: 'c_demo',
      companies: [
        {
          company_id: 'c_demo',
          name: isDemo ? '【演示】杭州南山科技有限公司' : '我的正式公司',
          isDemo,
          startDate: '2026-01-01',
        },
      ],
    } as any
  }

  it('处于演示账套时，第一屏展示精简开场与三条不同去向的入口', () => {
    setDemoUser(true)
    wrapper = mount(SetupWelcomeModal, {
      props: { show: true },
      attachTo: document.body,
    })

    expect(document.body.textContent).toContain('演示沙盒')
    expect(document.body.textContent).toContain('【演示】杭州南山科技有限公司')
    expect(document.body.textContent).toContain('30 秒体验 AI 记账与对账（推荐）')
    expect(document.body.textContent).toContain('建立我的真实企业账套')
    expect(document.body.textContent).toContain('不确定怎么建账？加微信 1 对 1 帮你配好')
  })

  it('点击体验 AI 记账与对账，记录埋点并直接跳转 /bank 演示页', async () => {
    setDemoUser(true)
    wrapper = mount(SetupWelcomeModal, {
      props: { show: true },
      attachTo: document.body,
    })

    const buttons = Array.from(document.body.querySelectorAll('button'))
    const demoBtn = buttons.find((b) => b.textContent?.includes('30 秒体验 AI 记账与对账'))
    expect(demoBtn).toBeDefined()
    demoBtn!.click()
    await wrapper.vm.$nextTick()

    expect(h.trackOnboardingEvent).toHaveBeenCalledWith('welcome_demo_click', 'welcome_modal')
    expect(h.push).toHaveBeenCalledWith('/bank')
    expect(wrapper.emitted('update:show')?.[0]).toEqual([false])
  })

  it('点击创建真实账套，记录埋点并深链跳转到 /mine/companies?create=new', async () => {
    setDemoUser(true)
    wrapper = mount(SetupWelcomeModal, {
      props: { show: true },
      attachTo: document.body,
    })

    const buttons = Array.from(document.body.querySelectorAll('button'))
    const createBtn = buttons.find((b) => b.textContent?.includes('建立我的真实企业账套'))
    expect(createBtn).toBeDefined()
    createBtn!.click()
    await wrapper.vm.$nextTick()

    expect(h.trackOnboardingEvent).toHaveBeenCalledWith('welcome_create_click', 'welcome_modal')
    expect(h.push).toHaveBeenCalledWith('/mine/companies?create=new')
    expect(wrapper.emitted('update:show')?.[0]).toEqual([false])
  })

  it('点击微信懒人通道，记录埋点、关闭弹窗并拉起微信联系弹窗', async () => {
    setDemoUser(true)
    const onContact = vi.fn()
    window.addEventListener('solo:open-beta-contact', onContact)

    wrapper = mount(SetupWelcomeModal, {
      props: { show: true },
      attachTo: document.body,
    })

    const buttons = Array.from(document.body.querySelectorAll('button'))
    const wechatBtn = buttons.find((b) => b.textContent?.includes('加微信 1 对 1 帮你配好'))
    expect(wechatBtn).toBeDefined()
    wechatBtn!.click()
    await wrapper.vm.$nextTick()

    window.removeEventListener('solo:open-beta-contact', onContact)

    expect(h.trackOnboardingEvent).toHaveBeenCalledWith('welcome_wechat_click', 'welcome_modal')
    expect(onContact).toHaveBeenCalledTimes(1)
    expect(wrapper.emitted('update:show')?.[0]).toEqual([false])
  })

  it('点击先随便逛逛，记录 welcome_dismiss 埋点并关闭弹窗', async () => {
    setDemoUser(true)
    wrapper = mount(SetupWelcomeModal, {
      props: { show: true },
      attachTo: document.body,
    })

    const buttons = Array.from(document.body.querySelectorAll('button'))
    const skipBtn = buttons.find((b) => b.textContent?.includes('先随便逛逛'))
    expect(skipBtn).toBeDefined()
    skipBtn!.click()
    await wrapper.vm.$nextTick()

    expect(h.trackOnboardingEvent).toHaveBeenCalledWith('welcome_dismiss', 'welcome_modal')
    expect(wrapper.emitted('update:show')?.[0]).toEqual([false])
  })
})
