<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, ref, watch, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  NInput,
  NButton,
  NForm,
  NFormItem,
  NAlert,
  NCheckbox,
  NModal,
  NSpin,
  useMessage,
} from 'naive-ui'
import {
  sendPhoneCode,
  loginByPhoneCode,
  loginByPassword,
  resetPassword,
  getWechatWebConfig,
  getWechatWebAuthorizeUrl,
  exchangeWechatWebTicket,
  bindWechatWebPhone,
} from '@/api/auth'
import type { AuthResponse, WechatWebExchangeResult } from '@/api/types'
import { useAuthStore } from '@/stores/auth'
import { safeRedirectTarget } from '@/router/guards'
import { apiDetail, createCountdown, isValidPhone } from '@/utils/phoneAuth'
import { readStoredAttribution } from '@/utils/attribution'

// ICP 备案号，页脚自动展示并链接工信部网站
const ICP_LICENSE = '浙ICP备2025195764号-7'
// 公安备案号，链接公安部备案查询网站
const PSB_RECORD = '浙公网安备 33011002020894号'
const PSB_RECORD_URL = 'https://beian.mps.gov.cn/#/query/webSearch?code=33011002020894'

const message = useMessage()
const authStore = useAuthStore()
const route = useRoute()
const router = useRouter()

// 官网定价区 CTA（/landing → /login?plan=xxx）：登录成功后直接进入升级流程。
// trial 为免费体验版本身，不视为购买意向。
const planIntent =
  typeof route.query.plan === 'string' && route.query.plan && route.query.plan !== 'trial'
    ? route.query.plan
    : ''

const inviteToken = computed(() => {
  if (typeof route.query.invite_token === 'string' && route.query.invite_token.trim()) {
    return route.query.invite_token.trim()
  }
  const redir = safeRedirectTarget(route.query.redirect)
  if (redir && redir.startsWith('/invite/')) {
    return decodeURIComponent(redir.slice('/invite/'.length).split('?')[0] || '').trim()
  }
  return ''
})

const authMode = ref<'default' | 'password'>('default')
const errorMsg = ref('')

// 全画布 S 形流动线纹：呼应 Logo 流畅的 S 曲线，铺满登录画布并按纵深微调振幅与透明度
const FLOW_CURVES = Array.from({ length: 20 }, (_, i) => {
  const t = (i - 9.5) / 9.5 // -1 .. +1
  const y0 = 450 + t * 620 // -170 .. +1070，覆盖全屏四角
  const dx = t * 140 // 轻微错相，形成丝带层叠流动感
  const amp = 270 - 30 * t * t // 深弯曲 S 振幅，中部最饱满
  const endSwing = Math.round(amp * 0.72)
  const opacity = +(0.88 - Math.abs(t) * 0.42).toFixed(2)
  const xStart = Math.round(-220 + dx)
  const xCp1 = Math.round(80 + dx)
  const xCp2 = Math.round(430 + dx)
  const xMid = Math.round(720 + dx)
  const xCp3 = Math.round(1010 + dx)
  const xCp4 = Math.round(1360 + dx)
  const xEnd = Math.round(1660 + dx)
  return {
    d: `M ${xStart} ${Math.round(y0 + endSwing)} C ${xCp1} ${Math.round(y0 - amp)}, ${xCp2} ${Math.round(y0 - amp)}, ${xMid} ${Math.round(y0)} C ${xCp3} ${Math.round(y0 + amp)}, ${xCp4} ${Math.round(y0 + amp)}, ${xEnd} ${Math.round(y0 - endSwing)}`,
    opacity,
  }
})

function switchAuthMode(mode: 'default' | 'password') {
  authMode.value = mode
}

watch(authMode, () => {
  errorMsg.value = ''
})

// ── 全局协议勾选（默认不勾选，勾选后解锁微信出码与提交登录） ──
const agreed = ref(false)
const consentNudged = ref(false)
let consentNudgeTimer: ReturnType<typeof setTimeout> | null = null

function nudgeConsent(showToast = true) {
  consentNudged.value = false
  if (consentNudgeTimer) clearTimeout(consentNudgeTimer)
  consentNudged.value = true
  consentNudgeTimer = setTimeout(() => {
    consentNudged.value = false
    consentNudgeTimer = null
  }, 600)
  if (showToast) {
    message.warning('请先阅读并同意《服务协议》和《隐私政策》')
  }
}

// ── 验证码登录 ──
const phone = ref('')
const code = ref('')
const loading = ref(false)

const codeCd = createCountdown()

const canSendCode = computed(() => !codeCd.sending.value && isValidPhone(phone.value))
const isCodeFormReady = computed(
  () => agreed.value && isValidPhone(phone.value) && code.value.trim().length > 0,
)

onUnmounted(() => {
  codeCd.stop()
  fpCd.stop()
  bindCd.stop()
  if (consentNudgeTimer) clearTimeout(consentNudgeTimer)
  teardownWechatViewport()
  window.removeEventListener('message', handleWechatMessage)
})

async function handleSendCode() {
  if (!isValidPhone(phone.value)) {
    message.warning('请输入正确的手机号')
    return
  }
  codeCd.sending.value = true
  try {
    await sendPhoneCode({ phone: phone.value })
    message.success('验证码已发送')
    codeCd.start()
  } catch (err: unknown) {
    message.error(apiDetail(err, '发送失败'))
    codeCd.sending.value = false
  }
}

async function finishLogin(resp: AuthResponse) {
  authStore.setSession(resp)
  await authStore.fetchProfile()
  message.success('登录成功')
  try {
    sessionStorage.removeItem('solo:setup-password-hint')
  } catch { /* ignore */ }
  // Reload the app from its authenticated entry point. This avoids a stale
  // login route or a rejected client-side navigation swallowing the jump.
  // 带套餐意向时直达独立订阅页 /mine/plan?plan=xxx；
  // 否则若有安全的站内 redirect（如 /console、/console/users）则优先回跳。
  const redirectTarget = safeRedirectTarget(route.query.redirect)
  window.location.replace(
    planIntent
      ? `/mine/plan?plan=${encodeURIComponent(planIntent)}`
      : redirectTarget || '/',
  )
}

async function handleCodeLogin() {
  if (!agreed.value) {
    nudgeConsent()
    return
  }
  if (!phone.value || !code.value) {
    message.warning('请填写手机号和验证码')
    return
  }
  loading.value = true
  errorMsg.value = ''
  try {
    await finishLogin(
      await loginByPhoneCode({
        phone: phone.value,
        code: code.value,
        invite_token: inviteToken.value || undefined,
        ...readStoredAttribution(),
      }),
    )
  } catch (err: unknown) {
    errorMsg.value = apiDetail(err, '登录失败，请重试')
  } finally {
    loading.value = false
  }
}

// ── 密码登录 ──
const pwPhone = ref('')
const pwPassword = ref('')
const showPassword = ref(false)
const pwLoading = ref(false)

const isPasswordFormReady = computed(
  () => agreed.value && isValidPhone(pwPhone.value) && pwPassword.value.length > 0,
)

async function handlePasswordLogin() {
  if (!agreed.value) {
    nudgeConsent()
    return
  }
  if (!isValidPhone(pwPhone.value)) {
    message.warning('请输入正确的手机号')
    return
  }
  if (!pwPassword.value) {
    message.warning('请输入密码')
    return
  }
  pwLoading.value = true
  errorMsg.value = ''
  try {
    await finishLogin(
      await loginByPassword({
        phone: pwPhone.value,
        password: pwPassword.value,
        invite_token: inviteToken.value || undefined,
      }),
    )
  } catch (err: unknown) {
    errorMsg.value = apiDetail(err, '登录失败，请重试')
  } finally {
    pwLoading.value = false
  }
}

// ── 微信开放平台网站应用扫码登录（仅桌面）──
// 链路：默认不勾选协议，桌面双栏展示遮罩引导勾选；勾选后即调 authorize-url 出码
// （iframe 内嵌微信扫码页）→ 后端 302 到 /wechat-login-callback → 回调页 postMessage
// 给本页（ticket 在 HttpOnly cookie 里，消息不含 ticket）→ 本页调 exchange。
// 二维码按需现做（state 10 分钟过期），提供手动刷新；微信侧报错经回调页
// 以 error 消息回传，清码后可重新出码。
const TOS_VERSION = 'v1.0'
const PRIVACY_VERSION = 'v1.0'
const WECHAT_MESSAGE_TYPE = 'solo-wechat-login'

const WECHAT_ERROR_TEXT: Record<string, string> = {
  access_denied: '你取消了微信授权，可重新扫码登录',
  state_invalid: '登录二维码已过期，请刷新二维码重新扫码',
  state_expired: '登录二维码已过期，请刷新二维码重新扫码',
  config_missing: '微信登录暂未开放，请使用手机号登录',
  code_missing: '未收到微信授权结果，请重新扫码',
  ticket_expired: '登录已超时，请重新扫码',
  ticket_invalid: '登录已失效，请重新扫码',
  identity_conflict: '该微信已绑定其他账号，请使用手机号登录或联系客服',
  account_disabled: '该账号已被停用，请联系客服',
  network: '微信服务暂时不可用，请稍后重试',
  wechat_error: '微信授权失败，请重新扫码',
}
const WECHAT_ERROR_FALLBACK = '微信登录失败，请重试或使用手机号登录'

const isDesktop = ref(false)
const wechatEnabled = ref(false)
const wechatLoading = ref(false)
const wechatQrUrl = ref('')
const wechatQrLoading = ref(false)
const wechatQrError = ref('')
const qrFrame = ref<HTMLIFrameElement | null>(null)
// 一次出码会话只允许换一次登录态，防重复 postMessage 触发重复 exchange
let wechatLoginDone = false
let desktopMq: MediaQueryList | null = null
let coarseMq: MediaQueryList | null = null

// 手机浏览器暂不支持微信登录（网站应用只能 PC 扫码），窄屏或触屏设备隐藏入口。
const wechatTabVisible = computed(() => isDesktop.value && wechatEnabled.value)

function syncWechatViewport() {
  const wide = desktopMq ? desktopMq.matches : false
  const coarse = coarseMq ? coarseMq.matches : false
  isDesktop.value = wide && !coarse
}

function setupWechatViewport() {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return
  desktopMq = window.matchMedia('(min-width: 768px)')
  coarseMq = window.matchMedia('(pointer: coarse)')
  syncWechatViewport()
  desktopMq.addEventListener?.('change', syncWechatViewport)
  coarseMq.addEventListener?.('change', syncWechatViewport)
}

function teardownWechatViewport() {
  desktopMq?.removeEventListener?.('change', syncWechatViewport)
  coarseMq?.removeEventListener?.('change', syncWechatViewport)
  desktopMq = null
  coarseMq = null
}

function wechatErrorText(code: string): string {
  return WECHAT_ERROR_TEXT[code] || WECHAT_ERROR_FALLBACK
}

function isPhoneRequired(result: WechatWebExchangeResult): result is { phoneRequired: true } {
  return Boolean((result as { phoneRequired?: boolean })?.phoneRequired)
}

async function mintWechatQr() {
  // 协议是出码前置（后端 authorize-url 强制校验 privacy_accepted_at），勾选即出码
  if (!agreed.value || wechatQrLoading.value) return
  wechatQrLoading.value = true
  wechatQrError.value = ''
  try {
    const redirect = safeRedirectTarget(route.query.redirect)
    const { url } = await getWechatWebAuthorizeUrl({
      redirect: redirect || undefined,
      privacy_accepted_at: new Date().toISOString(),
      tos_version: TOS_VERSION,
      privacy_version: PRIVACY_VERSION,
    })
    if (!url) {
      wechatQrError.value = '微信登录地址获取失败，请稍后重试'
      return
    }
    wechatLoginDone = false
    wechatQrUrl.value = url
  } catch (err: unknown) {
    wechatQrError.value = apiDetail(err, '微信登录暂时不可用，请稍后重试')
  } finally {
    wechatQrLoading.value = false
  }
}

// 只接受同源、且来自本次出码 iframe 的消息；消息里没有 ticket，
// 拿到 ready 后凭 HttpOnly cookie 换登录态。
function handleWechatMessage(event: MessageEvent) {
  if (event.origin !== window.location.origin) return
  if (!qrFrame.value || event.source !== qrFrame.value.contentWindow) return
  const data = event.data as { type?: string; status?: string; code?: string } | null
  if (!data || data.type !== WECHAT_MESSAGE_TYPE) return
  if (data.status === 'ready') {
    if (wechatLoginDone) return
    wechatLoginDone = true
    void completeWechatLogin()
    return
  }
  if (data.status === 'error') {
    wechatQrError.value = wechatErrorText(data.code || 'wechat_error')
    // 清掉旧码露出重新出码入口；state 已随旧码作废，不能复用
    wechatQrUrl.value = ''
  }
}

// 仅在默认双栏视图、已勾选协议且桌面端可用时按需出码
watch([authMode, agreed, wechatTabVisible], ([mode, isAgreed, visible]) => {
  if (!isAgreed || !visible) {
    wechatQrUrl.value = ''
    wechatQrError.value = ''
    return
  }
  if (mode === 'default' && !wechatQrUrl.value) {
    void mintWechatQr()
  }
})

async function completeWechatLogin() {
  wechatLoading.value = true
  errorMsg.value = ''
  try {
    const result = await exchangeWechatWebTicket()
    if (isPhoneRequired(result)) {
      // 首次登录：还没有 JWT，先绑定手机号，不写 token
      openBindModal()
      return
    }
    await finishLogin(result)
  } catch (err: unknown) {
    errorMsg.value = apiDetail(err, WECHAT_ERROR_FALLBACK)
  } finally {
    wechatLoading.value = false
  }
}

// ── 微信首次登录：绑定手机号 ──
const bindVisible = ref(false)
const bindPhone = ref('')
const bindCode = ref('')
const bindBizId = ref('')
const bindLoading = ref(false)
const bindCd = createCountdown()

function openBindModal() {
  bindVisible.value = true
}

watch(bindVisible, (visible) => {
  if (visible) return
  // 关闭即丢弃：ticket 留在 HttpOnly cookie 里自然过期，不会创建账号
  bindCd.stop()
  bindCode.value = ''
  bindBizId.value = ''
  bindLoading.value = false
})

async function handleBindSendCode() {
  if (!isValidPhone(bindPhone.value)) {
    message.warning('请输入正确的手机号')
    return
  }
  bindCd.sending.value = true
  try {
    const resp = await sendPhoneCode({ phone: bindPhone.value.trim() })
    bindBizId.value = resp?.biz_id || ''
    message.success('验证码已发送')
    bindCd.start()
  } catch (err: unknown) {
    message.error(apiDetail(err, '发送失败'))
    bindCd.sending.value = false
  }
}

async function handleBindSubmit() {
  if (!isValidPhone(bindPhone.value)) {
    message.warning('请输入正确的手机号')
    return
  }
  if (!bindCode.value) {
    message.warning('请输入验证码')
    return
  }
  bindLoading.value = true
  try {
    const resp = await bindWechatWebPhone({
      phone: bindPhone.value.trim(),
      code: bindCode.value,
      biz_id: bindBizId.value || undefined,
      invite_token: inviteToken.value || undefined,
      ...readStoredAttribution(),
    })
    bindVisible.value = false
    await finishLogin(resp)
  } catch (err: unknown) {
    message.error(apiDetail(err, '绑定失败，请重试'))
  } finally {
    bindLoading.value = false
  }
}

onMounted(async () => {
  setupWechatViewport()
  window.addEventListener('message', handleWechatMessage)

  // 整页回退 / 后端回调失败后落回登录页的状态参数
  const upstreamError =
    (typeof route.query.wechat_error === 'string' && route.query.wechat_error) || ''
  const hasWechatState = Boolean(upstreamError || route.query.wechat_pending)
  if (route.query.wechat_pending) {
    authMode.value = 'default'
    openBindModal()
  }
  if (upstreamError) authMode.value = 'default'
  if (hasWechatState) {
    // 清掉一次性状态参数，刷新页面不再重复弹窗/报错；redirect 与 plan 意向保留
    const query = { ...route.query }
    delete query.wechat_error
    delete query.wechat_pending
    try {
      await router.replace({ path: '/login', query })
    } catch { /* 路由未就绪时忽略 */ }
  }
  // 必须放在切 mode 之后：authMode 的 watcher 会清空 errorMsg
  if (upstreamError) errorMsg.value = wechatErrorText(upstreamError)

  try {
    const config = await getWechatWebConfig()
    wechatEnabled.value = Boolean(config?.enabled)
  } catch {
    // 配置接口失败时不显示入口，不影响手机号登录
    wechatEnabled.value = false
  }
})

// ── 忘记密码 ──
const forgotVisible = ref(false)
const fpPhone = ref('')
const fpCode = ref('')
const fpNewPassword = ref('')
const fpLoading = ref(false)
const fpCd = createCountdown()

function openForgot() {
  fpPhone.value = pwPhone.value
  fpCode.value = ''
  fpNewPassword.value = ''
  forgotVisible.value = true
}

async function handleForgotSendCode() {
  if (!isValidPhone(fpPhone.value)) {
    message.warning('请输入正确的手机号')
    return
  }
  fpCd.sending.value = true
  try {
    await sendPhoneCode({ phone: fpPhone.value })
    message.success('验证码已发送')
    fpCd.start()
  } catch (err: unknown) {
    message.error(apiDetail(err, '发送失败'))
    fpCd.sending.value = false
  }
}

async function handleForgotReset() {
  if (!isValidPhone(fpPhone.value)) {
    message.warning('请输入正确的手机号')
    return
  }
  if (!fpCode.value) {
    message.warning('请输入验证码')
    return
  }
  if (fpNewPassword.value.length < 8) {
    message.warning('密码长度至少 8 位')
    return
  }
  fpLoading.value = true
  try {
    await resetPassword({
      phone: fpPhone.value,
      code: fpCode.value,
      new_password: fpNewPassword.value,
    })
    message.success('密码已重置，请使用新密码登录')
    forgotVisible.value = false
    authMode.value = 'password'
    pwPhone.value = fpPhone.value
    pwPassword.value = ''
  } catch (err: unknown) {
    message.error(apiDetail(err, '重置失败，请重试'))
  } finally {
    fpLoading.value = false
  }
}
</script>

<template>
  <div class="login-page">
    <main class="login-canvas">
      <!-- 全画布 S 形流动暗纹：呼应品牌徽标流畅笔触 -->
      <svg
        class="canvas-flow-svg"
        viewBox="0 0 1440 900"
        preserveAspectRatio="xMidYMid slice"
        fill="none"
        aria-hidden="true"
      >
        <path
          v-for="(curve, idx) in FLOW_CURVES"
          :key="idx"
          :d="curve.d"
          stroke="currentColor"
          stroke-width="1"
          :stroke-opacity="curve.opacity"
          vector-effect="non-scaling-stroke"
        />
      </svg>

      <header class="canvas-topbar">
        <RouterLink class="top-brand" to="/landing" aria-label="返回梭罗记账官网首页">
          <img src="/solo-logo.png" alt="梭罗记账" class="top-brand-logo" />
          <span class="top-brand-name">梭罗记账</span>
          <span class="top-brand-en">SoloBooks</span>
        </RouterLink>
        <RouterLink class="top-back-link" to="/landing">返回官网</RouterLink>
      </header>

      <div class="auth-stage">
        <div class="auth-header">
          <div class="hero-logo-wrap">
            <img src="/solo-logo.png" alt="梭罗记账" class="hero-logo" />
          </div>
          <h1 class="auth-title">登录梭罗记账</h1>
          <p class="auth-subtitle">告别手工账，不交冤枉税</p>
        </div>

        <NAlert v-if="errorMsg" type="error" closable class="auth-alert" @close="errorMsg = ''">
          {{ errorMsg }}
        </NAlert>

        <!-- 默认视图：桌面端「微信扫码 | 手机验证码」双栏并排；窄屏或未开启微信时单栏手机登录 -->
        <div
          v-if="authMode === 'default'"
          class="auth-columns"
          :class="{ 'is-dual': wechatTabVisible }"
        >
          <section v-if="wechatTabVisible" class="auth-col wechat-col" aria-label="微信扫码登录">
            <h2 class="col-title">微信扫码登录</h2>

            <div class="qr-box">
              <button
                v-if="!agreed"
                type="button"
                class="qr-locked"
                aria-label="请先同意下方协议以显示微信登录二维码"
                @click="nudgeConsent(false)"
              >
                <svg class="qr-placeholder-svg" viewBox="0 0 210 210" fill="none" aria-hidden="true">
                  <!-- 21×21 占位二维矩阵（仅用于未勾选协议前的底纹） -->
                  <rect x="5" y="5" width="60" height="60" rx="10" stroke="currentColor" stroke-width="10" />
                  <rect x="20" y="20" width="30" height="30" rx="4" fill="currentColor" />
                  <rect x="145" y="5" width="60" height="60" rx="10" stroke="currentColor" stroke-width="10" />
                  <rect x="160" y="20" width="30" height="30" rx="4" fill="currentColor" />
                  <rect x="5" y="145" width="60" height="60" rx="10" stroke="currentColor" stroke-width="10" />
                  <rect x="20" y="160" width="30" height="30" rx="4" fill="currentColor" />
                  <path
                    fill="currentColor"
                    d="M80 0h20v10H80zM110 0h10v20h-10zM130 10h10v10h-10zM90 20h10v20H90zM120 30h10v10h-10zM80 40h10v20H80zM100 50h20v10h-20zM130 50h10v20h-10zM0 80h10v20H0zM20 80h20v10H20zM50 80h20v10H50zM90 70h10v20H90zM110 80h20v10h-20zM150 80h10v20h-10zM170 80h20v10h-20zM200 80h10v20h-10zM10 100h20v10H10zM40 100h10v20H40zM70 90h10v20H70zM90 100h20v10H90zM120 100h20v20h-20zM160 100h10v10h-10zM180 100h20v10h-20zM0 120h20v10H0zM30 120h10v10H30zM60 120h20v10H60zM90 120h20v20H90zM130 120h10v10h-10zM150 120h20v10h-20zM190 120h20v10h-20zM80 140h10v20H80zM110 150h20v10h-20zM140 140h40v10h-40zM140 150h10v20h-10zM170 150h10v20h-10zM140 170h40v10h-40zM155 155h10v10h-10zM190 140h20v20h-20zM80 170h20v10H80zM110 170h10v20h-10zM130 180h10v20h-10zM190 170h10v20h-10zM80 190h10v20H80zM100 200h20v10h-20zM150 190h20v10h-20zM180 200h30v10h-30z"
                  />
                </svg>
                <span class="qr-lock-mask">请先同意下方协议</span>
              </button>

              <div v-else-if="wechatQrError" class="wechat-qr-fallback">
                <p class="wechat-qr-error">{{ wechatQrError }}</p>
                <NButton size="small" secondary @click="mintWechatQr">重新出码</NButton>
              </div>

              <iframe
                v-else-if="wechatQrUrl"
                ref="qrFrame"
                :src="wechatQrUrl"
                class="wechat-qr-frame"
                title="微信扫码登录二维码"
                scrolling="no"
              />

              <div v-else class="wechat-qr-fallback">
                <NSpin v-if="wechatQrLoading" size="small" />
                <p class="wechat-tip">{{ wechatQrLoading ? '正在获取二维码…' : '正在准备二维码…' }}</p>
              </div>
            </div>

            <p v-if="agreed && (wechatLoading || wechatQrUrl)" class="qr-caption">
              <template v-if="wechatLoading">正在确认登录…</template>
              <template v-else-if="wechatQrUrl">
                二维码失效？<a href="#" class="text-link" @click.prevent="mintWechatQr">刷新二维码</a>
              </template>
            </p>
          </section>

          <div v-if="wechatTabVisible" class="col-divider" aria-hidden="true" />

          <section class="auth-col phone-col" aria-label="手机号码登录">
            <h2 class="col-title">手机号码登录</h2>
            <form class="auth-form" @submit.prevent="handleCodeLogin">
              <div class="solo-field">
                <input
                  v-model="phone"
                  class="solo-input"
                  type="tel"
                  inputmode="numeric"
                  maxlength="11"
                  autocomplete="tel"
                  aria-label="手机号"
                  placeholder="请输入手机号"
                />
              </div>

              <div class="solo-field solo-field--code">
                <input
                  v-model="code"
                  class="solo-input"
                  type="text"
                  inputmode="numeric"
                  maxlength="6"
                  autocomplete="one-time-code"
                  aria-label="验证码"
                  placeholder="请输入验证码"
                  @keyup.enter="handleCodeLogin"
                />
                <span class="field-divider" aria-hidden="true" />
                <button
                  type="button"
                  class="inline-code-btn"
                  :disabled="!canSendCode"
                  @click="handleSendCode"
                >
                  {{ codeCd.sending.value ? `${codeCd.countdown.value}s` : '获取验证码' }}
                </button>
              </div>

              <button
                type="submit"
                class="submit-btn"
                :class="{ 'is-muted': !isCodeFormReady && !loading }"
                :disabled="loading"
                :aria-disabled="!isCodeFormReady || loading"
              >
                {{ loading ? '正在登录 / 注册…' : '登录 / 注册' }}
              </button>

              <p v-if="loading" class="form-hint">
                首次登录将自动生成演示账套，请稍候…
              </p>

              <div class="mode-switch-row">
                <button
                  type="button"
                  class="mode-switch-btn"
                  @click="switchAuthMode('password')"
                >
                  密码登录
                </button>
              </div>
            </form>
          </section>
        </div>

        <!-- 密码登录视图：收起双栏，居中单栏聚焦 -->
        <div v-else class="auth-columns is-single">
          <section class="auth-col password-col" aria-label="密码登录">
            <h2 class="col-title">密码登录</h2>
            <form class="auth-form" @submit.prevent="handlePasswordLogin">
              <div class="solo-field">
                <input
                  v-model="pwPhone"
                  class="solo-input"
                  type="tel"
                  inputmode="numeric"
                  maxlength="11"
                  autocomplete="tel"
                  aria-label="手机号"
                  placeholder="请输入手机号"
                />
              </div>

              <div class="solo-field solo-field--password">
                <input
                  v-model="pwPassword"
                  class="solo-input"
                  :type="showPassword ? 'text' : 'password'"
                  autocomplete="current-password"
                  aria-label="密码"
                  placeholder="请输入密码"
                  @keyup.enter="handlePasswordLogin"
                />
                <button
                  type="button"
                  class="eye-btn"
                  :aria-label="showPassword ? '隐藏密码' : '显示密码'"
                  @click="showPassword = !showPassword"
                >
                  <i :class="showPassword ? 'ri-eye-line' : 'ri-eye-off-line'" />
                </button>
              </div>

              <div class="forgot-row">
                <button type="button" class="forgot-link" @click="openForgot">忘记密码？</button>
              </div>

              <button
                type="submit"
                class="submit-btn"
                :class="{ 'is-muted': !isPasswordFormReady && !pwLoading }"
                :disabled="pwLoading"
                :aria-disabled="!isPasswordFormReady || pwLoading"
              >
                {{ pwLoading ? '正在登录…' : '登 录' }}
              </button>

              <div class="mode-switch-row">
                <button
                  type="button"
                  class="mode-switch-btn"
                  @click="switchAuthMode('default')"
                >
                  验证码登录
                </button>
                <button
                  v-if="wechatTabVisible"
                  type="button"
                  class="mode-switch-btn"
                  @click="switchAuthMode('default')"
                >
                  微信扫码登录
                </button>
              </div>
            </form>
          </section>
        </div>

        <div class="consent-row" :class="{ 'is-nudged': consentNudged }">
          <NCheckbox v-model:checked="agreed" class="consent-checkbox">
            我已阅读并同意<a href="/agreement" target="_blank" rel="noreferrer" @click.stop>《服务协议》</a>和<a href="/privacy" target="_blank" rel="noreferrer" @click.stop>《隐私政策》</a>
          </NCheckbox>
        </div>
      </div>

      <footer class="login-footer-bar">
        <span>© {{ new Date().getFullYear() }} 梭罗记账 SoloBooks</span>
        <a v-if="ICP_LICENSE" href="https://beian.miit.gov.cn" target="_blank" rel="noreferrer">{{ ICP_LICENSE }}</a>
        <a v-if="PSB_RECORD" :href="PSB_RECORD_URL" target="_blank" rel="noreferrer">{{ PSB_RECORD }}</a>
      </footer>
    </main>

    <NModal
      v-model:show="forgotVisible"
      preset="card"
      title="重置密码"
      style="max-width: 400px; border-radius: var(--solo-radius-lg);"
    >
      <NForm style="margin-top: 8px;">
        <NFormItem label="手机号">
          <NInput v-model:value="fpPhone" placeholder="请输入手机号" maxlength="11">
            <template #prefix>
              <i class="ri-phone-line input-icon" />
            </template>
          </NInput>
        </NFormItem>
        <NFormItem label="验证码">
          <div class="code-row">
            <NInput v-model:value="fpCode" placeholder="请输入验证码" maxlength="6" style="flex: 1">
              <template #prefix>
                <i class="ri-shield-keyhole-line input-icon" />
              </template>
            </NInput>
            <NButton
              :disabled="fpCd.sending.value"
              @click="handleForgotSendCode"
              class="code-btn"
              secondary
              type="primary"
            >
              {{ fpCd.sending.value ? `${fpCd.countdown.value}s` : '获取验证码' }}
            </NButton>
          </div>
        </NFormItem>
        <NFormItem label="新密码">
          <NInput
            v-model:value="fpNewPassword"
            type="password"
            show-password-on="click"
            placeholder="至少 8 位"
          >
            <template #prefix>
              <i class="ri-lock-password-line input-icon" />
            </template>
          </NInput>
        </NFormItem>
      </NForm>
      <template #footer>
        <div style="display: flex; justify-content: flex-end; gap: 8px;">
          <NButton :disabled="fpLoading" @click="forgotVisible = false">取消</NButton>
          <NButton type="primary" :loading="fpLoading" @click="handleForgotReset">
            重置密码
          </NButton>
        </div>
      </template>
    </NModal>

    <!-- 微信首次登录：绑定手机号后才发放登录态（关闭即放弃，不创建账号） -->
    <NModal
      v-model:show="bindVisible"
      preset="card"
      title="绑定手机号"
      style="max-width: 420px; border-radius: var(--solo-radius-lg);"
      :mask-closable="false"
    >
      <div class="bind-intro">
        <p>微信登录首次使用需绑定手机号，用于账号找回与合规实名。</p>
        <p>若该号码已有老账号，将登录到该账号，账套与套餐保留。</p>
      </div>
      <NForm style="margin-top: 8px;">
        <NFormItem label="手机号">
          <NInput v-model:value="bindPhone" placeholder="请输入手机号" maxlength="11">
            <template #prefix>
              <i class="ri-phone-line input-icon" />
            </template>
          </NInput>
        </NFormItem>
        <NFormItem label="验证码">
          <div class="code-row">
            <NInput
              v-model:value="bindCode"
              placeholder="请输入验证码"
              maxlength="6"
              style="flex: 1"
              @keyup.enter="handleBindSubmit"
            >
              <template #prefix>
                <i class="ri-shield-keyhole-line input-icon" />
              </template>
            </NInput>
            <NButton
              :disabled="bindCd.sending.value"
              @click="handleBindSendCode"
              class="code-btn"
              secondary
              type="primary"
            >
              {{ bindCd.sending.value ? `${bindCd.countdown.value}s` : '获取验证码' }}
            </NButton>
          </div>
        </NFormItem>
      </NForm>
      <template #footer>
        <div style="display: flex; justify-content: flex-end; gap: 8px;">
          <NButton :disabled="bindLoading" @click="bindVisible = false">取消</NButton>
          <NButton type="primary" :loading="bindLoading" @click="handleBindSubmit">
            绑定并登录
          </NButton>
        </div>
      </template>
    </NModal>
  </div>
</template>

<style scoped>
/* ── 外框与画布外壳 ── */
.login-page {
  min-height: 100vh;
  min-height: 100dvh;
  padding: 8px;
  background: var(--solo-bg-soft);
  box-sizing: border-box;
  display: flex;
}

.login-canvas {
  flex: 1;
  min-height: calc(100dvh - 16px);
  background: var(--solo-bg-page);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg);
  position: relative;
  overflow-x: hidden;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
}

/* ── 顶部品牌与返回导航 ── */
.canvas-topbar {
  position: relative;
  z-index: 10;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 24px 28px 0;
}

.top-brand {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  text-decoration: none;
  color: var(--solo-text-primary);
}

.top-brand-logo {
  width: 24px;
  height: 24px;
  border-radius: var(--solo-radius-sm);
  display: block;
}

.top-brand-name {
  font-size: 15px;
  font-weight: 700;
  letter-spacing: 0.4px;
  color: var(--solo-text-primary);
}

.top-brand-en {
  font-size: 12px;
  font-weight: 500;
  color: var(--solo-text-muted);
  padding-left: 6px;
  border-left: 1px solid var(--solo-border);
}

.top-back-link {
  font-size: 12.5px;
  font-weight: 500;
  color: var(--solo-text-muted);
  text-decoration: none;
  transition: color 0.15s ease;
}

.top-back-link:hover {
  color: var(--solo-primary);
}

/* ── 居中登录主舞台 ── */
.auth-stage {
  position: relative;
  z-index: 10;
  width: 100%;
  max-width: 700px;
  margin: 0 auto;
  padding: clamp(28px, 6.5dvh, 72px) 24px 32px;
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  align-items: center;
}

.auth-header {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  margin-bottom: 40px;
  overflow: visible;
}

.hero-logo-wrap {
  position: relative;
  width: 48px;
  height: 48px;
  margin-bottom: 16px;
  display: flex;
  align-items: center;
  justify-content: center;
}

.canvas-flow-svg {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  color: rgba(23, 71, 176, 0.085);
  pointer-events: none;
  z-index: 1;
  -webkit-mask-image: radial-gradient(ellipse 88% 85% at 50% 48%, rgba(0, 0, 0, 1) 55%, rgba(0, 0, 0, 0.35) 100%);
  mask-image: radial-gradient(ellipse 88% 85% at 50% 48%, rgba(0, 0, 0, 1) 55%, rgba(0, 0, 0, 0.35) 100%);
}

.hero-logo {
  position: relative;
  z-index: 1;
  width: 48px;
  height: 48px;
  border-radius: var(--solo-radius-lg);
  display: block;
  box-shadow: var(--solo-shadow-sm);
}

.auth-title {
  position: relative;
  z-index: 1;
  margin: 0;
  font-size: 22px;
  font-weight: 700;
  line-height: 1.3;
  letter-spacing: -0.2px;
  color: var(--solo-text-primary);
}

.auth-subtitle {
  position: relative;
  z-index: 1;
  margin: 6px 0 0;
  font-size: 13.5px;
  line-height: 1.6;
  color: var(--solo-text-muted);
}

.auth-alert {
  width: 100%;
  max-width: 560px;
  margin-bottom: 20px;
}

/* ── 双栏与单栏容器 ── */
.auth-columns {
  position: relative;
  z-index: 2;
  width: 100%;
  display: flex;
  flex-direction: column;
  align-items: center;
}

.auth-columns.is-dual {
  display: grid;
  grid-template-columns: 176px 1px 280px;
  align-items: start;
  justify-content: center;
  gap: 0 44px;
}

.auth-col {
  width: 100%;
  max-width: 280px;
  display: flex;
  flex-direction: column;
  align-items: center;
}

.wechat-col {
  max-width: 176px;
}

.phone-col,
.password-col {
  max-width: 280px;
}

.col-title {
  margin: 0 0 20px;
  font-size: 15px;
  font-weight: 600;
  line-height: 1.4;
  color: var(--solo-text-primary);
  text-align: center;
}

.col-divider {
  width: 1px;
  height: 204px;
  margin-top: 2px;
  background: var(--solo-border);
}

/* ── 微信扫码区域 ── */
.qr-box {
  width: 164px;
  height: 164px;
  border-radius: var(--solo-radius-lg);
  border: 1px solid var(--solo-border-light);
  background: var(--solo-bg-card);
  box-shadow: 0 1px 2px rgba(24, 34, 48, 0.04);
  overflow: hidden;
  display: flex;
  align-items: center;
  justify-content: center;
  box-sizing: border-box;
}

.qr-locked {
  position: relative;
  width: 100%;
  height: 100%;
  padding: 0;
  border: none;
  background: var(--solo-bg-card);
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
}

.qr-placeholder-svg {
  width: 144px;
  height: 144px;
  color: var(--solo-text-primary);
  opacity: 0.42;
  filter: blur(0.4px);
}

.qr-lock-mask {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 0 12px;
  text-align: center;
  font-size: 13px;
  font-weight: 500;
  letter-spacing: 0.2px;
  color: var(--solo-bg-card);
  background: rgba(24, 34, 48, 0.56);
  backdrop-filter: blur(1px);
  transition: background-color 0.15s ease;
}

.qr-locked:hover .qr-lock-mask {
  background: rgba(24, 34, 48, 0.64);
}

.wechat-qr-frame {
  width: 100%;
  height: 100%;
  border: none;
  display: block;
  background: var(--solo-bg-card);
}

.wechat-qr-fallback {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  width: 100%;
  height: 100%;
  padding: 20px 16px;
  box-sizing: border-box;
  background: var(--solo-bg-soft);
}

.wechat-qr-error {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--solo-expense);
  text-align: center;
}

.wechat-tip {
  margin: 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--solo-text-muted);
  text-align: center;
}

.qr-caption {
  min-height: 20px;
  margin: 14px 0 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--solo-text-muted);
  text-align: center;
}

.text-link {
  color: var(--solo-primary);
  text-decoration: none;
  font-weight: 500;
}

.text-link:hover {
  color: var(--solo-primary-light);
  text-decoration: underline;
}

/* ── 纯白表单控件（浅灰画布 + 白框层次，总高 44+14+44+18+44=164px 与左侧扫码框等高对齐） ── */
.auth-form {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 0;
}

.solo-field {
  height: 44px;
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border-light);
  box-shadow: 0 1px 2px rgba(24, 34, 48, 0.03);
  border-radius: var(--solo-radius);
  display: flex;
  align-items: center;
  padding: 0 14px;
  box-sizing: border-box;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.solo-field + .solo-field {
  margin-top: 14px;
}

.solo-field:focus-within {
  border-color: var(--solo-primary);
  box-shadow: 0 0 0 3px var(--solo-primary-glow);
}

.solo-field--code {
  padding-right: 6px;
}

.solo-field--password {
  padding-right: 8px;
}

.solo-input {
  flex: 1;
  min-width: 0;
  width: 100%;
  height: 100%;
  border: none;
  outline: none;
  background: transparent;
  font-size: 14px;
  color: var(--solo-text-primary);
}

.solo-input::placeholder {
  color: rgba(99, 110, 124, 0.72);
}

.field-divider {
  width: 1px;
  height: 16px;
  background: var(--solo-border-light);
  margin: 0 4px 0 8px;
  flex-shrink: 0;
}

.inline-code-btn {
  flex-shrink: 0;
  height: 32px;
  padding: 0 10px;
  border: none;
  border-radius: var(--solo-radius-sm);
  background: transparent;
  font-size: 13px;
  font-weight: 500;
  color: var(--solo-primary);
  cursor: pointer;
  white-space: nowrap;
  transition: color 0.15s ease, background-color 0.15s ease;
}

.inline-code-btn:hover:not(:disabled) {
  color: var(--solo-primary-light);
  background: var(--solo-bg-blue-soft);
}

.inline-code-btn:disabled {
  color: var(--solo-text-muted);
  cursor: not-allowed;
}

.eye-btn {
  flex-shrink: 0;
  width: 32px;
  height: 32px;
  border: none;
  border-radius: var(--solo-radius-sm);
  background: transparent;
  color: var(--solo-text-muted);
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 16px;
  transition: color 0.15s ease;
}

.eye-btn:hover {
  color: var(--solo-text-primary);
}

.forgot-row {
  display: flex;
  justify-content: flex-end;
  margin-top: 8px;
  margin-bottom: -6px;
}

.forgot-link {
  padding: 0;
  border: none;
  background: transparent;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--solo-text-muted);
  cursor: pointer;
  transition: color 0.15s ease;
}

.forgot-link:hover {
  color: var(--solo-primary);
}

.submit-btn {
  width: 100%;
  height: 44px;
  margin-top: 18px;
  border: none;
  border-radius: var(--solo-radius);
  background: var(--solo-primary);
  color: var(--solo-bg-card);
  font-size: 14.5px;
  font-weight: 600;
  cursor: pointer;
  transition: background-color 0.15s ease, color 0.15s ease, transform 0.12s ease;
}

.submit-btn:hover:not(:disabled):not(.is-muted) {
  background: var(--solo-primary-light);
}

.submit-btn:active:not(:disabled) {
  transform: translateY(1px);
}

.submit-btn.is-muted {
  background: rgba(24, 34, 48, 0.07);
  color: var(--solo-text-muted);
}

.submit-btn.is-muted:hover {
  color: var(--solo-text-secondary);
}

.submit-btn:disabled {
  opacity: 0.75;
  cursor: wait;
}

.form-hint {
  margin: 10px 0 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--solo-text-muted);
  text-align: center;
}

.mode-switch-row {
  margin-top: 20px;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 20px;
}

.mode-switch-btn {
  padding: 2px 4px;
  border: none;
  background: transparent;
  font-size: 13px;
  font-weight: 500;
  color: var(--solo-text-primary);
  cursor: pointer;
  transition: color 0.15s ease;
}

.mode-switch-btn:hover {
  color: var(--solo-primary);
}

/* ── 底部统一协议勾选 ── */
.consent-row {
  margin-top: 44px;
  padding: 6px 12px;
  border-radius: var(--solo-radius);
  display: flex;
  align-items: center;
  justify-content: center;
  transition: box-shadow 0.2s ease, background-color 0.2s ease;
}

.consent-row.is-nudged {
  background: var(--solo-bg-blue-soft);
  box-shadow: 0 0 0 2px rgba(23, 71, 176, 0.2);
  animation: consent-shake 0.36s ease;
}

@keyframes consent-shake {
  0%,
  100% {
    transform: translateX(0);
  }
  25% {
    transform: translateX(-4px);
  }
  75% {
    transform: translateX(4px);
  }
}

.consent-checkbox {
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--solo-text-muted);
}

.consent-checkbox a {
  color: var(--solo-primary);
  text-decoration: none;
  font-weight: 500;
}

.consent-checkbox a:hover {
  color: var(--solo-primary-light);
  text-decoration: underline;
}

/* ── 页脚备案栏 ── */
.login-footer-bar {
  position: relative;
  z-index: 10;
  margin-top: auto;
  display: flex;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  gap: 8px 18px;
  padding: 16px 20px 20px;
  font-size: 12px;
  color: var(--solo-text-muted);
}

.login-footer-bar a {
  color: var(--solo-text-muted);
  text-decoration: none;
}

.login-footer-bar a:hover {
  color: var(--solo-primary);
}

/* ── 弹窗内表单样式（忘记密码 / 微信首次绑定手机号） ── */
.input-icon {
  font-size: 18px;
  color: var(--solo-text-muted);
}

.code-row {
  display: flex;
  gap: 12px;
  align-items: center;
  width: 100%;
}

.code-btn {
  white-space: nowrap;
  min-width: 110px;
  height: 40px;
  font-weight: 600;
  border-radius: var(--solo-radius);
}

.bind-intro {
  margin-bottom: 8px;
}

.bind-intro p {
  margin: 0 0 6px;
  font-size: 13px;
  line-height: 1.7;
  color: var(--solo-text-secondary);
}

.bind-intro p:last-child {
  margin-bottom: 0;
}

:deep(.n-form-item-label) {
  font-weight: 600 !important;
  color: var(--solo-text-secondary) !important;
  font-size: 13px !important;
  padding-bottom: 6px !important;
}

/* ── 移动端适配（≤767px：wechatTabVisible 已隐藏扫码列，保持单屏聚焦手机登录） ── */
@media (max-width: 767px) {
  .login-page {
    padding: 0;
  }

  .login-canvas {
    min-height: 100dvh;
    border: none;
    border-radius: 0;
  }

  .canvas-topbar {
    padding: 18px 20px 0;
  }

  .top-brand-en {
    display: none;
  }

  .auth-stage {
    padding: 24px 20px 20px;
  }

  .auth-header {
    margin-bottom: 24px;
  }

  .consent-row {
    margin-top: 24px;
  }
}
</style>
