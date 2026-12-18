/**
 * Copyright (c) 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { getCurrentInstance, onUnmounted, ref, type Ref } from 'vue'
import type { MessageApi } from 'naive-ui'
import { sendVerificationCode, type VerificationCodeOutcome } from '@/utils/verificationCode'

export interface VerificationCodeSender {
  /** 请求进行中（按钮 loading） */
  loading: Ref<boolean>
  /** 发送成功后剩余重发冷却秒数 */
  countdown: Ref<number>
  /** 发送验证码；倒计时或请求进行中时直接忽略重复点击 */
  send: (message: MessageApi, phone: string, emptyHint: string) => Promise<VerificationCodeOutcome>
  /** 停止并重置倒计时（组件卸载时自动调用） */
  stop: () => void
}

/**
 * 带 60 秒重发倒计时的验证码发送器。
 *
 * 四处二次验证弹窗（删除主体、反结账、期初确认、历史导入）原先只用一个
 * 请求期 loading 开关，成功返回后按钮立刻恢复原样，用户看不出是否已发送，
 * 重复点击还会撞上后端 429。这里统一提供冷却状态，由弹窗按钮展示剩余秒数并禁用。
 */
export function useVerificationCodeSender(seconds = 60): VerificationCodeSender {
  const loading = ref(false)
  const countdown = ref(0)
  let timer: ReturnType<typeof setInterval> | null = null

  function clearTimer() {
    if (timer) clearInterval(timer)
    timer = null
  }

  function stop() {
    clearTimer()
    loading.value = false
    countdown.value = 0
  }

  function startCountdown() {
    clearTimer()
    countdown.value = seconds
    timer = setInterval(() => {
      countdown.value -= 1
      if (countdown.value <= 0) {
        countdown.value = 0
        clearTimer()
      }
    }, 1000)
  }

  async function send(
    message: MessageApi,
    phone: string,
    emptyHint: string,
  ): Promise<VerificationCodeOutcome> {
    if (loading.value || countdown.value > 0) {
      return { ok: false, bizId: '' }
    }
    loading.value = true
    try {
      const outcome = await sendVerificationCode(message, phone, emptyHint)
      if (outcome.ok) startCountdown()
      return outcome
    } finally {
      loading.value = false
    }
  }

  if (getCurrentInstance()) onUnmounted(stop)

  return { loading, countdown, send, stop }
}
