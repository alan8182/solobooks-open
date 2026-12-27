/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import BetaContactWidget from '@/components/business/BetaContactWidget.vue'

vi.mock('@/api/setup', () => ({
  trackOnboardingEvent: vi.fn(),
}))

const wrappers: ReturnType<typeof mount>[] = []

afterEach(() => {
  wrappers.splice(0).forEach((wrapper) => wrapper.unmount())
  document.body.innerHTML = ''
})

describe('BetaContactWidget', () => {
  it('不再渲染悬浮按钮，监听全局事件打开创始人微信与公测群弹窗', async () => {
    const wrapper = mount(BetaContactWidget, { attachTo: document.body })
    wrappers.push(wrapper)

    expect(wrapper.find('.beta-contact-fab').exists()).toBe(false)

    window.dispatchEvent(new CustomEvent('solo:open-beta-contact'))
    await nextTick()

    expect(document.body.textContent).toContain('梭罗记账 · 创始人微信与公测群')
    expect(document.body.textContent).toContain('1 对 1 协助建账')
    expect(document.body.textContent).toContain('备注「记账」')
    const qr = document.body.querySelector('img[alt="微信公测群二维码"]') as HTMLImageElement | null
    expect(qr).not.toBeNull()
    expect(qr?.getAttribute('src')).toContain('wechat-beta-qr.png')
  })
})
