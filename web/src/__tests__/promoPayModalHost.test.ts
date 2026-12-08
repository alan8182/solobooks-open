/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { defineComponent, h } from 'vue'
import PromoPayModalHost from '@/components/business/PromoPayModalHost.vue'
import {
  isPromoCheckoutPath,
  PROMO_CHECKOUT_PATH,
  triggerPromoCheckout,
} from '@/utils/promoCheckout'

const mocks = vi.hoisted(() => ({
  fetchPricing: vi.fn(),
  createFirstMonthPromoOrder: vi.fn(),
  usageEnsureLoaded: vi.fn(async () => {}),
  authFetchProfile: vi.fn(async () => {}),
  loadingDestroy: vi.fn(),
  msgLoading: vi.fn(),
  msgSuccess: vi.fn(),
  msgError: vi.fn(),
  msgInfo: vi.fn(),
}))

vi.mock('@/api/billing', () => ({
  fetchPricing: mocks.fetchPricing,
  createFirstMonthPromoOrder: mocks.createFirstMonthPromoOrder,
}))

vi.mock('@/stores/usage', () => ({
  useUsageStore: () => ({
    ensureLoaded: mocks.usageEnsureLoaded,
  }),
}))

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({
    fetchProfile: mocks.authFetchProfile,
  }),
}))

vi.mock('naive-ui', async (importOriginal) => ({
  ...(await importOriginal<typeof import('naive-ui')>()),
  useMessage: () => ({
    loading: mocks.msgLoading.mockReturnValue({ destroy: mocks.loadingDestroy }),
    success: mocks.msgSuccess,
    error: mocks.msgError,
    info: mocks.msgInfo,
  }),
}))

vi.mock('@/pages/mine/WechatPayQrModal.vue', () => ({
  default: defineComponent({
    name: 'WechatPayQrModalStub',
    props: {
      show: Boolean,
      orderNo: String,
      codeUrl: String,
      amount: String,
      planName: String,
      expiresAt: String,
      termsTitle: String,
      termsLines: Array,
    },
    emits: ['update:show', 'success', 'switch-alipay'],
    setup(props, { emit }) {
      return () =>
        props.show
          ? h('div', { class: 'wechat-qr-stub', 'data-order-no': props.orderNo }, [
              h('span', { class: 'qr-plan' }, props.planName),
              h(
                'button',
                { class: 'emit-success', onClick: () => emit('success') },
                '模拟支付成功',
              ),
            ])
          : null
    },
  }),
}))

let mountedWrapper: VueWrapper | null = null

describe('PromoPayModalHost & promoCheckout', () => {
  beforeEach(() => {
    mocks.fetchPricing.mockReset()
    mocks.createFirstMonthPromoOrder.mockReset()
    mocks.usageEnsureLoaded.mockClear()
    mocks.authFetchProfile.mockClear()
    mocks.loadingDestroy.mockClear()
    mocks.msgLoading.mockClear()
    mocks.msgSuccess.mockClear()
    mocks.msgError.mockClear()
    mocks.msgInfo.mockClear()

    mocks.fetchPricing.mockResolvedValue({
      wechatEnabled: true,
      alipayEnabled: true,
      items: [],
      firstMonthPromo: {
        enabled: true,
        eligible: true,
        purchased: false,
        code: 'first_month_promo',
        name: '新人首月 AI 体验包',
        priceYuan: '1.00',
        originalPriceYuan: '80.00',
        tokens: 800000,
        validDays: 30,
      },
    })
    mocks.createFirstMonthPromoOrder.mockResolvedValue({
      orderNo: 'ORD-PROMO-001',
      planCode: 'first_month_promo',
      orderType: 'first_month_promo',
      planName: '新人首月 AI 体验包（80万Token·30天）',
      amount: '1.00',
      channel: 'wechat',
      codeUrl: 'weixin://wxpay/bizpayurl?pr=promo1',
      expiresAt: '2026-12-04T22:00:00Z',
    })
  })

  afterEach(() => {
    mountedWrapper?.unmount()
    mountedWrapper = null
  })

  it('recognizes promo checkout path and falls back to navigation when no host is mounted', () => {
    expect(isPromoCheckoutPath(PROMO_CHECKOUT_PATH)).toBe(true)
    expect(isPromoCheckoutPath('/mine/plan?plan=standard')).toBe(false)

    const fallback = vi.fn()
    expect(triggerPromoCheckout(fallback)).toBe(false)
    expect(fallback).toHaveBeenCalledWith(PROMO_CHECKOUT_PATH)
  })

  it('opens WechatPayQrModal in place when PromoPayModalHost is mounted and refreshes usage on success', async () => {
    const wrapper = mount(PromoPayModalHost)
    mountedWrapper = wrapper

    const fallback = vi.fn()
    expect(triggerPromoCheckout(fallback)).toBe(true)
    expect(fallback).not.toHaveBeenCalled()

    await flushPromises()

    expect(mocks.fetchPricing).toHaveBeenCalled()
    expect(mocks.createFirstMonthPromoOrder).toHaveBeenCalledWith('wechat')
    expect(mocks.loadingDestroy).toHaveBeenCalled()

    const qrStub = wrapper.find('.wechat-qr-stub')
    expect(qrStub.exists()).toBe(true)
    expect(qrStub.attributes('data-order-no')).toBe('ORD-PROMO-001')

    await wrapper.find('.emit-success').trigger('click')
    await flushPromises()

    expect(wrapper.find('.wechat-qr-stub').exists()).toBe(false)
    expect(mocks.usageEnsureLoaded).toHaveBeenCalledWith(true)
    expect(mocks.authFetchProfile).toHaveBeenCalled()
  })
})
