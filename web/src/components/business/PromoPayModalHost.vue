<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useMessage } from 'naive-ui'
import {
  createFirstMonthPromoOrder,
  fetchPricing,
  type PaymentChannel,
} from '@/api/billing'
import { useAuthStore } from '@/stores/auth'
import { useUsageStore } from '@/stores/usage'
import { registerPromoCheckoutHandler } from '@/utils/promoCheckout'
import WechatPayQrModal from '@/pages/mine/WechatPayQrModal.vue'

const message = useMessage()
const authStore = useAuthStore()
const usageStore = useUsageStore()

const busy = ref(false)
const modalVisible = ref(false)
const switchingAlipay = ref(false)
const alipayAvailable = ref(false)
const validDays = ref(30)

const wechatOrder = ref({
  orderNo: '',
  codeUrl: '',
  amount: '',
  planName: '',
  expiresAt: '',
})

const termsLines = computed(() => [
  `新人一次性特惠（限购 1 次），支付后立即到账，有效期 ${validDays.value} 天，到期未使用自动失效。`,
  '消耗顺序：先扣本期套餐额度，再扣体验包额度，最后扣永久充值余额。',
  '可联系客服全额退还实付金额，退款后收回剩余体验包额度且不恢复首单特惠资格。',
])

function extractErrorMessage(err: unknown, fallback: string): string {
  const resp = err as { response?: { data?: { detail?: unknown } } }
  const detail = resp?.response?.data?.detail
  if (typeof detail === 'string' && detail) return detail
  if (detail && typeof detail === 'object' && 'message' in detail) {
    const msg = (detail as { message?: unknown }).message
    if (typeof msg === 'string' && msg) return msg
  }
  return fallback
}

async function openPromoCheckout() {
  if (busy.value) return
  busy.value = true
  const loadingToast = message.loading('正在生成支付二维码…', { duration: 0 })
  try {
    const pricing = await fetchPricing().catch(() => null)
    if (pricing && !pricing.wechatEnabled && !pricing.alipayEnabled) {
      message.info('当前环境暂未开通在线收款，请联系客服办理')
      return
    }
    alipayAvailable.value = Boolean(pricing?.alipayEnabled)
    validDays.value = pricing?.firstMonthPromo?.validDays ?? 30
    const preferredChannel: PaymentChannel = (pricing ? Boolean(pricing.wechatEnabled) : true)
      ? 'wechat'
      : 'alipay'

    const order = await createFirstMonthPromoOrder(preferredChannel)
    if (preferredChannel === 'alipay') {
      message.success('订单已创建，正在跳转支付宝收银台…')
      window.location.href = order.payUrl ?? ''
      return
    }

    wechatOrder.value = {
      orderNo: order.orderNo,
      codeUrl: order.codeUrl ?? '',
      amount: order.amount,
      planName: order.planName,
      expiresAt: order.expiresAt,
    }
    modalVisible.value = true
  } catch (err: unknown) {
    message.error(extractErrorMessage(err, '创建订单失败，请重试'))
  } finally {
    loadingToast.destroy()
    busy.value = false
  }
}

async function handleSwitchToAlipay() {
  if (!alipayAvailable.value || switchingAlipay.value) return
  switchingAlipay.value = true
  try {
    const order = await createFirstMonthPromoOrder('alipay')
    modalVisible.value = false
    message.success('订单已创建，正在跳转支付宝收银台…')
    window.location.href = order.payUrl ?? ''
  } catch (err: unknown) {
    modalVisible.value = false
    message.error(extractErrorMessage(err, '切换支付宝失败，请重试'))
  } finally {
    switchingAlipay.value = false
  }
}

function handlePaySuccess() {
  modalVisible.value = false
  void Promise.allSettled([usageStore.ensureLoaded(true), authStore.fetchProfile()])
}

let unregister: (() => void) | null = null

onMounted(() => {
  unregister = registerPromoCheckoutHandler(openPromoCheckout)
})

onBeforeUnmount(() => {
  unregister?.()
  unregister = null
})
</script>

<template>
  <WechatPayQrModal
    v-model:show="modalVisible"
    :order-no="wechatOrder.orderNo"
    :code-url="wechatOrder.codeUrl"
    :amount="wechatOrder.amount"
    :plan-name="wechatOrder.planName"
    :expires-at="wechatOrder.expiresAt"
    :can-switch-alipay="alipayAvailable"
    :switching-alipay="switchingAlipay"
    terms-title="新人体验包服务条款"
    :terms-lines="termsLines"
    @switch-alipay="handleSwitchToAlipay"
    @success="handlePaySuccess"
  />
</template>
