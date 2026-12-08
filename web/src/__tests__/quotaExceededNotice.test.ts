/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import QuotaExceededNotice from '@/components/business/QuotaExceededNotice.vue'

describe('QuotaExceededNotice component', () => {
  const trialPromoContext = {
    planCode: 'trial',
    promoEligible: true,
    isCompanyOwner: true,
  }

  it('renders toast variant with close button, badge, title, and actions', async () => {
    const wrapper = mount(QuotaExceededNotice, {
      props: {
        context: trialPromoContext,
        variant: 'toast',
      },
    })

    const root = wrapper.find('.quota-exceeded-notice')
    expect(root.classes()).toContain('is-toast')
    expect(wrapper.find('.quota-exceeded-title').text()).toBe('本期体验额度已用完')
    expect(wrapper.find('.quota-exceeded-badge').text()).toBe('额度已用完')

    const closeBtn = wrapper.find('.quota-exceeded-close')
    expect(closeBtn.exists()).toBe(true)
    await closeBtn.trigger('click')
    expect(wrapper.emitted('close')).toEqual([[]])

    const buttons = wrapper.findAll('.quota-exceeded-btn')
    expect(buttons).toHaveLength(2)
    await buttons[0].trigger('click')
    expect(wrapper.emitted('select')).toEqual([['/mine/plan?promo=first_month']])
  })

  it('omits close button in default inline variant and respects showActions=false', () => {
    const wrapper = mount(QuotaExceededNotice, {
      props: {
        context: trialPromoContext,
        showActions: false,
      },
    })

    expect(wrapper.find('.quota-exceeded-notice').classes()).not.toContain('is-toast')
    expect(wrapper.find('.quota-exceeded-close').exists()).toBe(false)
    expect(wrapper.find('.quota-exceeded-actions').exists()).toBe(false)
  })
})
