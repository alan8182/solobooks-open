/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ArAging from '@/pages/report/ar-aging.vue'
import ApAging from '@/pages/report/ap-aging.vue'

const harness = vi.hoisted(() => ({
  get: vi.fn(),
  push: vi.fn(),
  error: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({ query: {} }),
  useRouter: () => ({ push: harness.push }),
}))

vi.mock('@/api/client', () => ({
  default: { get: harness.get },
}))

vi.mock('naive-ui', async (importOriginal) => ({
  ...(await importOriginal<typeof import('naive-ui')>()),
  useMessage: () => ({ error: harness.error, warning: vi.fn(), success: vi.fn(), info: vi.fn() }),
}))

vi.mock('@/components/business/BossTrackNav.vue', () => ({
  default: { name: 'BossTrackNav', template: '<div />' },
}))

beforeEach(() => {
  vi.clearAllMocks()
  setActivePinia(createPinia())
})

describe('AR & AP aging pages opposite balance separation', () => {
  it('ar-aging 独立展示应收贷方预收余额，不计入上方未收总额', async () => {
    harness.get.mockResolvedValue({
      account_code: '1122',
      as_of: '2026-12-17',
      group_by: 'partner',
      groups: [
        {
          partnerId: 'p-1',
          partnerName: '海南华世通科技有限公司',
          unassigned: false,
          total: '1140.00',
          count: 1,
          buckets: [{ label: '61-90天', total: '1140.00', count: 1 }],
        },
      ],
      unassigned: null,
      total: '1140.00',
      count: 1,
      oppositeGroups: [
        {
          partnerId: 'p-hx',
          partnerName: '海南宏翔金属处理材料有限公司',
          unassigned: false,
          total: '5900.00',
          count: 1,
          buckets: [{ label: '61-90天', total: '5900.00', count: 1 }],
        },
      ],
      oppositeUnassigned: null,
      oppositeTotal: '5900.00',
      oppositeCount: 1,
    })

    const wrapper = mount(ArAging)
    await flushPromises()

    expect(wrapper.text()).toContain('未收总额')
    expect(wrapper.text()).toContain('¥1,140.00')
    expect(wrapper.text()).toContain('应收贷方余额（预收）')
    expect(wrapper.text()).toContain('应收账款贷方余额（实质为前期预收 / 多收款）')
    expect(wrapper.find('.opposite-card').text()).toContain('海南宏翔金属处理材料有限公司')
    expect(wrapper.find('.opposite-card').text()).toContain('¥5,900.00')

    wrapper.unmount()
  })

  it('ap-aging 独立展示应付借方预付余额，不计入上方未结总额', async () => {
    harness.get.mockResolvedValue({
      account_code: '2202',
      as_of: '2026-12-17',
      group_by: 'partner',
      groups: [
        {
          partnerId: 's-1',
          partnerName: '测试供应商',
          unassigned: false,
          total: '3000.00',
          count: 1,
          buckets: [{ label: '30天内', total: '3000.00', count: 1 }],
        },
      ],
      unassigned: null,
      total: '3000.00',
      count: 1,
      oppositeGroups: [
        {
          partnerId: 's-pre',
          partnerName: '东方信联（北京）国际信用评价有限公司',
          unassigned: false,
          total: '2400.00',
          count: 1,
          buckets: [{ label: '61-90天', total: '2400.00', count: 1 }],
        },
      ],
      oppositeUnassigned: null,
      oppositeTotal: '2400.00',
      oppositeCount: 1,
    })

    const wrapper = mount(ApAging)
    await flushPromises()

    expect(wrapper.text()).toContain('未结总额')
    expect(wrapper.text()).toContain('¥3,000.00')
    expect(wrapper.text()).toContain('应付借方余额（预付）')
    expect(wrapper.text()).toContain('应付账款借方余额（实质为前期预付 / 多付款）')
    expect(wrapper.find('.opposite-card').text()).toContain('东方信联（北京）国际信用评价有限公司')
    expect(wrapper.find('.opposite-card').text()).toContain('¥2,400.00')

    wrapper.unmount()
  })
})
