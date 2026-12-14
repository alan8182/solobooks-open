/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import BookStartMonthField from '@/components/business/BookStartMonthField.vue'
import { SoloMonthPicker } from '@/components/ui'
import type { CompanyOnboardingType } from '@/utils/companyOnboarding'

const NOW = new Date(2026, 11, 9) // 2026-12-09

function mountField(
  props: {
    startDate?: string | null
    onboardingType?: CompanyOnboardingType
    incorporationDate?: string | null
    compact?: boolean
    disabled?: boolean
  } = {},
) {
  return mount(BookStartMonthField, {
    props: {
      startDate: '2026-12-01',
      onboardingType: 'new' as CompanyOnboardingType,
      ...props,
    },
    global: { stubs: { teleport: true } },
  })
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.setSystemTime(NOW)
})

afterEach(() => {
  vi.useRealTimers()
})

describe('BookStartMonthField', () => {
  it('选择月份后对外 emit 该月 1 日', async () => {
    const wrapper = mountField()

    wrapper.findComponent(SoloMonthPicker).vm.$emit('update:value', '2026-03')
    await flushPromises()

    expect(wrapper.emitted('update:startDate')?.at(-1)).toEqual(['2026-03-01'])
    expect(wrapper.emitted('change')?.at(-1)).toEqual(['2026-03-01'])
  })

  it('未来月份禁用，当月可用', () => {
    const wrapper = mountField()
    const isDisabled = wrapper.findComponent(SoloMonthPicker).props('isDateDisabled') as (
      ts: number,
    ) => boolean

    expect(isDisabled(new Date(2026, 11, 1).getTime())).toBe(false)
    expect(isDisabled(new Date(2027, 0, 1).getTime())).toBe(true)
  })

  it('近一年成立月才出现快捷项，本月不再单独给按钮', async () => {
    const recent = mountField({ incorporationDate: '2026-11-15' })
    expect(recent.findAll('button').some((button) => button.text() === '本月')).toBe(false)
    const chip = recent.findAll('button').find((button) => button.text().includes('公司成立月'))
    expect(chip).toBeTruthy()
    expect(chip!.text()).toContain('2026年11月')

    await chip!.trigger('click')
    expect(recent.emitted('update:startDate')?.at(-1)).toEqual(['2026-11-01'])

    const old = mountField({ incorporationDate: '2019-05-20' })
    expect(old.findAll('button').some((button) => button.text().includes('公司成立月'))).toBe(false)
  })

  it('成立月晚于开始月时只显示阻断错误，不显示预览', () => {
    const wrapper = mountField({
      startDate: '2026-02-01',
      incorporationDate: '2026-03-15',
    })

    const alert = wrapper.find('.book-start-alert')
    expect(alert.classes()).toContain('is-error')
    expect(alert.text()).toContain('不能晚于开始记账月份')
    expect(wrapper.find('.book-start-preview').exists()).toBe(false)
  })

  it('从零记账显示补记预览，接续旧账提示上月末余额', () => {
    const backfill = mountField({ startDate: '2026-03-01' })
    expect(backfill.text()).toContain('第一笔账从 2026年3月 开始')
    expect(backfill.text()).toContain('你需要补记 9 个月')

    const migration = mountField({
      startDate: '2026-12-01',
      onboardingType: 'migration',
    })
    expect(migration.text()).toContain('从 2026年12月 接账')
    expect(migration.text()).toContain('2026年11月 月末')
  })

  it('开始月过早时显示警告但保留可提交的预览，compact 下不显示预览', () => {
    const wrapper = mountField({ startDate: '2025-12-01' })

    const alert = wrapper.find('.book-start-alert')
    expect(alert.classes()).toContain('is-warn')
    expect(alert.text()).toContain('大量空期间')
    expect(wrapper.find('.book-start-preview').exists()).toBe(true)

    const compact = mountField({ startDate: '2025-12-01', compact: true })
    expect(compact.find('.book-start-alert').classes()).toContain('is-warn')
    expect(compact.find('.book-start-preview').exists()).toBe(false)
  })
})
