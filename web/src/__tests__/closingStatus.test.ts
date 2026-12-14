/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, nextTick } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { useAuthStore } from '@/stores/auth'

const harness = vi.hoisted(() => ({ get: vi.fn() }))
vi.mock('@/api/client', () => ({ default: { get: harness.get } }))

import { refreshClosingStatus, useClosingStatus } from '@/composables/useClosingStatus'

function prevMonth(): string {
  const d = new Date()
  d.setMonth(d.getMonth() - 1)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`
}

function prevMonthShort(): string {
  return `${parseInt(prevMonth().split('-')[1], 10)}月`
}

function mountBadge() {
  const Badge = defineComponent({
    setup() {
      return { status: useClosingStatus() }
    },
    template: '<span class="closing-badge">{{ status.badgeText.value }}</span>',
  })
  return mount(Badge)
}

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  setActivePinia(createPinia())
  useAuthStore().setSession({ access_token: 'token', user_id: 'u-1', company_id: 'co-1' })
})

describe('closing status badge', () => {
  it('updates an already-mounted sidebar badge after the period is closed', async () => {
    // 回归 2026-12 生产：11 月结账成功后侧栏仍显示「11月待结」。
    // 徽标消费者（侧栏/工作台）必须共享同一份状态，并在结账成功时主动刷新。
    const month = prevMonth()
    harness.get.mockResolvedValue({ months: [{ month, status: 'open' }] })

    const wrapper = mountBadge()
    await flushPromises()
    expect(wrapper.get('.closing-badge').text()).toBe(`${prevMonthShort()}待结`)

    harness.get.mockResolvedValue({ months: [{ month, status: 'closed' }] })
    await refreshClosingStatus()
    await nextTick()

    expect(wrapper.get('.closing-badge').text()).toBe(`${prevMonthShort()}已结`)
  })
})
