<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { ref, computed, watch, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  NCard,
  NButton,
  NModal,
  NForm,
  NFormItem,
  NInput,
  NTag,
  NRadioGroup,
  NRadioButton,
  NProgress,
  NSpin,
  useMessage,
} from 'naive-ui'
import { use } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { LineChart } from 'echarts/charts'
import { GridComponent, TooltipComponent } from 'echarts/components'
import VChart from 'vue-echarts'
import { useAuthStore } from '@/stores/auth'
import { useWorkspaceViewStore } from '@/stores/workspaceView'
import { useUsageStore } from '@/stores/usage'
import { aiSceneLabel } from '@/utils/constants'
import { ROLE_LABELS, ROLE_TAG_TYPES } from '@/utils/permissions'
import {
  setPassword,
  updateProfile,
  getWechatWebConfig,
  getWechatWebBindAuthorizeUrl,
  confirmWechatWebBind,
} from '@/api/auth'
import { getCurrentCompanyBinding, type CompanyFirmBindingResponse } from '@/api/firm'
import { apiDetail } from '@/utils/phoneAuth'

// 个人设置页按「身份卡 → 账号与安全 → 套餐与 AI 用量 → 偏好 → 退出登录」分组，去除冗余与无效项。

use([CanvasRenderer, LineChart, GridComponent, TooltipComponent])

const router = useRouter()
const route = useRoute()
const message = useMessage()
const authStore = useAuthStore()
const workspaceViewStore = useWorkspaceViewStore()
const usageStore = useUsageStore()

const user = ref(authStore.user)

// ── AI 用量（本人口径，跨账套聚合；数据来自 llm_usage 埋点） ──
const usageLoading = computed(() => usageStore.loading)
const currentMonth = computed(
  () =>
    usageStore.summary?.currentMonth ?? {
      calls: 0,
      promptTokens: 0,
      completionTokens: 0,
      totalTokens: 0,
    },
)
const previousMonth = computed(
  () =>
    usageStore.summary?.previousMonth ?? {
      calls: 0,
      promptTokens: 0,
      completionTokens: 0,
      totalTokens: 0,
    },
)
const usageScenes = computed(() => usageStore.summary?.byScene ?? [])
const usageDaily = computed(() => usageStore.summary?.daily ?? [])
const maxSceneTokens = computed(() =>
  Math.max(1, ...usageScenes.value.map((row) => row.totalTokens)),
)
// 配额块仅在套餐已设限时渲染（额度数值待定期间 limitTokens 恒为 null，整块隐藏）
const quotaInfo = computed(() => {
  const quota = usageStore.summary?.quota
  return quota && quota.limitTokens !== null ? quota : null
})
const quotaPercent = computed(() => {
  const quota = quotaInfo.value
  if (!quota || !quota.limitTokens) return 0
  const effective = quota.limitTokens + (quota.bonusTokens || 0)
  return Math.min(100, Math.round((quota.usedTokens / effective) * 100))
})
// 套餐本期剩余（不含充值点数）；usedTokens 含超出套餐后从点数扣减的部分
const planRemainingTokens = computed(() => {
  const quota = quotaInfo.value
  if (!quota || quota.limitTokens === null) return null
  const effective = quota.limitTokens + (quota.bonusTokens || 0)
  return Math.max(0, effective - quota.usedTokens)
})
// 购买的 AI 点数余额（永久有效，1 点 = 1 token）
const tokenBalance = computed(() => usageStore.summary?.quota?.tokenBalance ?? 0)

function formatTokens(n: number): string {
  if (!n) return '0'
  if (n >= 10000) return `${(n / 10000).toFixed(2)} 万`
  return n.toLocaleString()
}

const usageChartOption = computed(() => ({
  tooltip: { trigger: 'axis' },
  grid: { left: 48, right: 12, top: 16, bottom: 24 },
  xAxis: {
    type: 'category',
    data: usageDaily.value.map((d) => d.date.slice(5)),
    axisTick: { show: false },
    axisLabel: { interval: 9, fontSize: 10 },
  },
  yAxis: { type: 'value', axisLabel: { fontSize: 10 } },
  series: [
    {
      name: '消耗 tokens',
      type: 'line',
      smooth: true,
      data: usageDaily.value.map((d) => d.totalTokens),
      itemStyle: { color: '#1747b0' },
      areaStyle: { color: 'rgba(23, 71, 176, 0.08)' },
    },
  ],
}))

async function handleLogout() {
  authStore.logout()
  message.success('已退出登录')
  router.push('/login')
}

// ── 编辑资料（昵称） ──
const profileVisible = ref(false)
const nicknameInput = ref('')
const profileSaving = ref(false)

function openProfileModal() {
  nicknameInput.value = authStore.user?.nickname || ''
  profileVisible.value = true
}

async function handleSaveProfile() {
  const nickname = nicknameInput.value.trim()
  if (nickname.length > 20) {
    message.warning('姓名不能超过 20 个字')
    return
  }
  profileSaving.value = true
  try {
    await updateProfile({ nickname })
    message.success('资料已保存')
    profileVisible.value = false
    await authStore.fetchProfile()
    user.value = authStore.user
  } catch (err: unknown) {
    const resp = err as { response?: { data?: { detail?: string } } }
    message.error(resp?.response?.data?.detail || '保存失败，请重试')
  } finally {
    profileSaving.value = false
  }
}

// ── 设置密码 ──
const pwdVisible = ref(false)
const pwdOld = ref('')
const pwdNew = ref('')
const pwdConfirm = ref('')
const pwdSaving = ref(false)
const hasPassword = computed(() => !!authStore.user?.has_password)

function openPwdModal() {
  pwdOld.value = ''
  pwdNew.value = ''
  pwdConfirm.value = ''
  pwdVisible.value = true
}

async function handleSavePassword() {
  if (hasPassword.value && !pwdOld.value) {
    message.warning('请输入当前密码')
    return
  }
  if (pwdNew.value.length < 8) {
    message.warning('密码长度至少 8 位')
    return
  }
  if (pwdNew.value !== pwdConfirm.value) {
    message.warning('两次输入的新密码不一致')
    return
  }
  pwdSaving.value = true
  try {
    await setPassword({
      old_password: hasPassword.value ? pwdOld.value : undefined,
      new_password: pwdNew.value,
    })
    message.success(hasPassword.value ? '密码已修改' : '密码已设置')
    pwdVisible.value = false
    await authStore.fetchProfile()
    user.value = authStore.user
  } catch (err: unknown) {
    const resp = err as { response?: { data?: { detail?: string } } }
    message.error(resp?.response?.data?.detail || '保存失败，请重试')
  } finally {
    pwdSaving.value = false
  }
}

// ── 当前企业名 ──
const currentCompanyName = computed(() => {
  if (!authStore.currentCompanyId) return ''
  return authStore.companies.find((c) => c.company_id === authStore.currentCompanyId)?.name ?? ''
})

// ── 工作台偏好 ──
const currentWorkspaceMode = computed({
  get: () => workspaceViewStore.mode,
  set: (val) => {
    workspaceViewStore.setMode(val)
    message.success(val === 'boss' ? '已切换至老板模式' : '已切换至会计模式')
  },
})

function maskPhone(phone?: string) {
  if (!phone) return ''
  return phone.replace(/(\d{3})\d{4}(\d{4})/, '$1****$2')
}

// ── 手动绑定微信（开放平台网站应用扫码）──
const WECHAT_MESSAGE_TYPE = 'solo-wechat-login'
const WECHAT_BIND_ERROR_TEXT: Record<string, string> = {
  access_denied: '你取消了微信授权，可重新扫码绑定',
  state_invalid: '绑定二维码已过期，请重新出码',
  state_expired: '绑定二维码已过期，请重新出码',
  code_invalid: '授权已过期，请重新扫码',
  config_missing: '当前环境暂未启用微信扫码',
  code_missing: '未收到微信授权结果，请重新扫码',
  ticket_expired: '绑定会话已失效，请重新扫码',
  ticket_invalid: '绑定会话已失效，请重新扫码',
  wechat_already_bound: '该微信已绑定其他账号，请更换微信号后重试',
  identity_conflict: '该微信已绑定其他账号，请更换微信号后重试',
  network: '微信服务暂时不可用，请稍后重试',
  wechat_error: '微信授权失败，请重新扫码',
}

const isDesktop = ref(false)
const wechatWebEnabled = ref(false)
const wechatBindVisible = ref(false)
const wechatBindQrUrl = ref('')
const wechatBindQrLoading = ref(false)
const wechatBindConfirming = ref(false)
const wechatBindError = ref('')
const wechatBindFrame = ref<HTMLIFrameElement | null>(null)
let wechatBindDone = false
let desktopMq: MediaQueryList | null = null
let coarseMq: MediaQueryList | null = null

const canBindWechatWeb = computed(() => isDesktop.value && wechatWebEnabled.value)

const wechatDesc = computed(() => {
  if (user.value?.wechat_web_bound) {
    return '已关联微信账号，可在电脑登录页直接微信扫码登录'
  }
  if (!wechatWebEnabled.value) {
    return '当前环境暂未启用微信扫码登录'
  }
  if (!isDesktop.value) {
    return '绑定后可在电脑登录页直接微信扫码登录（请在电脑浏览器中完成绑定）'
  }
  return '绑定后可在电脑登录页直接微信扫码登录'
})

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

function wechatBindErrorText(code: string): string {
  return WECHAT_BIND_ERROR_TEXT[code] || '微信绑定失败，请重新扫码'
}

async function mintWechatBindQr() {
  if (wechatBindQrLoading.value || wechatBindConfirming.value) return
  wechatBindQrLoading.value = true
  wechatBindError.value = ''
  try {
    const { url } = await getWechatWebBindAuthorizeUrl()
    if (!url) {
      wechatBindError.value = '微信绑定二维码获取失败，请稍后重试'
      return
    }
    wechatBindDone = false
    wechatBindQrUrl.value = url
  } catch (err: unknown) {
    wechatBindError.value = apiDetail(err, '微信绑定暂时不可用，请稍后重试')
  } finally {
    wechatBindQrLoading.value = false
  }
}

function openWechatBindModal() {
  wechatBindVisible.value = true
  void mintWechatBindQr()
}

async function completeWechatBind() {
  wechatBindConfirming.value = true
  wechatBindError.value = ''
  try {
    await confirmWechatWebBind()
    await authStore.fetchProfile()
    user.value = authStore.user
    wechatBindVisible.value = false
    message.success('微信账号已绑定')
  } catch (err: unknown) {
    wechatBindError.value = apiDetail(err, '绑定失败，请重新扫码')
    wechatBindQrUrl.value = ''
    wechatBindDone = false
  } finally {
    wechatBindConfirming.value = false
  }
}

function handleWechatBindMessage(event: MessageEvent) {
  if (event.origin !== window.location.origin) return
  if (!wechatBindVisible.value) return
  if (!wechatBindFrame.value || event.source !== wechatBindFrame.value.contentWindow) return
  const data = event.data as { type?: string; status?: string; code?: string } | null
  if (!data || data.type !== WECHAT_MESSAGE_TYPE) return
  if (data.status === 'ready') {
    if (wechatBindDone) return
    wechatBindDone = true
    void completeWechatBind()
    return
  }
  if (data.status === 'error') {
    wechatBindError.value = wechatBindErrorText(data.code || 'wechat_error')
    wechatBindQrUrl.value = ''
  }
}

watch(wechatBindVisible, (visible) => {
  if (visible) return
  wechatBindQrUrl.value = ''
  wechatBindError.value = ''
  wechatBindDone = false
  wechatBindConfirming.value = false
  wechatBindQrLoading.value = false
})

// ── 套餐订阅摘要（完整对比与下单见独立页 /mine/plan）──
const planInfo = computed(() => usageStore.summary?.quota ?? null)

function goPlanPage(planCode?: string) {
  void router.push(planCode ? { path: '/mine/plan', query: { plan: planCode } } : '/mine/plan')
}

onMounted(async () => {
  setupWechatViewport()
  window.addEventListener('message', handleWechatBindMessage)

  // 支付宝同步回跳（return_url 302 带 orderNo）或旧版 ?upgrade= 入口，统一转发至独立订阅页
  const orderNo = route.query.orderNo
  if (typeof orderNo === 'string' && orderNo) {
    void router.replace({ path: '/mine/plan', query: { orderNo } })
    return
  }
  const upgrade = route.query.upgrade
  if (typeof upgrade === 'string' && upgrade) {
    void router.replace({ path: '/mine/plan', query: { plan: upgrade } })
    return
  }

  if (!authStore.user && authStore.token) {
    try {
      await authStore.fetchProfile()
      user.value = authStore.user
    } catch {
      // ignore
    }
  } else {
    user.value = authStore.user
  }
  // 个人页强制重取，导航栏摘要的缓存可能已经旧了
  usageStore.ensureLoaded(true)
  void loadCompanyFirmBinding()

  try {
    const config = await getWechatWebConfig()
    wechatWebEnabled.value = Boolean(config?.enabled)
  } catch {
    wechatWebEnabled.value = false
  }
})

const companyFirmBinding = ref<CompanyFirmBindingResponse | null>(null)
async function loadCompanyFirmBinding() {
  if (!authStore.currentCompanyId) {
    companyFirmBinding.value = null
    return
  }
  try {
    companyFirmBinding.value = await getCurrentCompanyBinding()
  } catch {
    companyFirmBinding.value = null
  }
}

watch(
  () => authStore.currentCompanyId,
  () => {
    void loadCompanyFirmBinding()
  },
)

onUnmounted(() => {
  teardownWechatViewport()
  window.removeEventListener('message', handleWechatBindMessage)
})
</script>

<template>
  <div class="mine-page">
    <div class="page-header">
      <div class="title-section">
        <h2>个人设置</h2>
        <p class="subtitle">个人资料、账号安全、套餐用量与使用偏好</p>
      </div>
    </div>

    <!-- 身份卡 -->
    <NCard :bordered="false" class="settings-card mb-4">
      <div class="user-info-row">
        <div class="user-avatar">{{ user?.nickname?.[0] || '?' }}</div>
        <div class="user-detail">
          <div class="user-name-line">
            <span class="user-name">{{ user?.nickname || '未设置姓名' }}</span>
            <NTag size="tiny" :bordered="false">
              {{ authStore.companies.length ? `${authStore.companies.length} 个主体账套` : '未绑定主体' }}
            </NTag>
          </div>
          <div class="user-meta-line">
            <span class="user-phone">{{ user?.phone ? maskPhone(user.phone) : '未绑定手机' }}</span>
            <template v-if="currentCompanyName">
              <span class="meta-dot">·</span>
              <span class="user-company">{{ currentCompanyName }}</span>
            </template>
            <template v-if="authStore.currentCompanyId">
              <span class="meta-dot">·</span>
              <NTag
                size="tiny"
                :type="ROLE_TAG_TYPES[authStore.currentRole]"
                :bordered="false"
              >
                {{ ROLE_LABELS[authStore.currentRole] }}
              </NTag>
            </template>
          </div>
        </div>
        <NButton
          :type="user?.nickname ? 'default' : 'primary'"
          secondary
          size="small"
          class="action-btn"
          @click="openProfileModal"
        >
          <template #icon><i class="ri-edit-line" /></template>
          {{ user?.nickname ? '修改姓名' : '设置姓名' }}
        </NButton>
      </div>
    </NCard>

    <!-- 财税托管服务（仅已绑定财税工作室的账套展示） -->
    <NCard
      v-if="companyFirmBinding?.bound && companyFirmBinding.firm"
      :bordered="false"
      class="settings-card mb-4"
    >
      <div class="card-section-title">财税托管服务</div>
      <div class="setting-item-row">
        <div class="item-icon-box">
          <i class="ri-building-2-line" />
        </div>
        <div class="item-info">
          <div class="item-title">
            <span>{{ companyFirmBinding.firm.name }}</span>
            <NTag size="tiny" type="primary" :bordered="false">托管中</NTag>
          </div>
          <div class="item-desc">
            当前账套由该财税工作室负责月结审核关账 · 负责会计：{{ companyFirmBinding.binding?.assignedAccountantName || '暂未分配（由机构统筹）' }}
          </div>
        </div>
        <NButton secondary size="small" class="action-btn" @click="router.push('/mine/companies')">
          管理托管
        </NButton>
      </div>
    </NCard>

    <!-- 账号与安全 -->
    <NCard :bordered="false" class="settings-card mb-4">
      <div class="card-section-title">账号与安全</div>

      <!-- 登录密码 -->
      <div class="setting-item-row">
        <div class="item-icon-box">
          <i class="ri-lock-password-line" />
        </div>
        <div class="item-info">
          <div class="item-title">
            <span>登录密码</span>
            <NTag size="tiny" :type="hasPassword ? 'success' : 'warning'" :bordered="false">
              {{ hasPassword ? '已设置' : '未设置' }}
            </NTag>
          </div>
          <div class="item-desc">设置后支持使用手机号与密码直接登录系统</div>
        </div>
        <NButton secondary size="small" class="action-btn" @click="openPwdModal">
          {{ hasPassword ? '修改密码' : '设置密码' }}
        </NButton>
      </div>

      <div class="item-divider" />

      <!-- 登录手机号 -->
      <div class="setting-item-row">
        <div class="item-icon-box">
          <i class="ri-smartphone-line" />
        </div>
        <div class="item-info">
          <div class="item-title">
            <span>登录手机号</span>
            <NTag size="tiny" :type="user?.phone_bound ? 'success' : 'default'" :bordered="false">
              {{ user?.phone_bound ? '已绑定' : '未绑定' }}
            </NTag>
          </div>
          <div class="item-desc">
            {{ user?.phone ? `${maskPhone(user.phone)}（用于接收安全验证码及密码找回）` : '未绑定手机号' }}
          </div>
        </div>
      </div>

      <div class="item-divider" />

      <!-- 微信 -->
      <div class="setting-item-row">
        <div class="item-icon-box wechat-icon">
          <i class="ri-wechat-fill" />
        </div>
        <div class="item-info">
          <div class="item-title">
            <span>微信</span>
            <NTag
              size="tiny"
              :type="user?.wechat_web_bound ? 'success' : 'default'"
              :bordered="false"
            >
              {{ user?.wechat_web_bound ? '已绑定' : '未绑定' }}
            </NTag>
          </div>
          <div class="item-desc">
            {{ wechatDesc }}
          </div>
        </div>
        <NButton
          v-if="!user?.wechat_web_bound && canBindWechatWeb"
          secondary
          size="small"
          class="action-btn"
          @click="openWechatBindModal"
        >
          绑定微信
        </NButton>
      </div>
    </NCard>

    <!-- 套餐与 AI 用量 -->
    <NCard id="ai-usage" :bordered="false" class="settings-card mb-4">
      <div class="card-section-title">
        {{ authStore.canManageBilling ? '套餐与 AI 用量' : '当前企业额度与 AI 用量' }}
      </div>
      <div class="setting-item-row">
        <div class="item-icon-box">
          <i class="ri-vip-crown-line" />
        </div>
        <div class="item-info">
          <div class="item-title">
            <span>{{ planInfo?.planName || '免费体验版' }}</span>
            <NTag v-if="planInfo?.planExpiresAt" size="tiny" type="info" :bordered="false">
              {{ planInfo.planExpiresAt }} 到期
            </NTag>
          </div>
          <div class="item-desc">
            {{
              !authStore.canManageBilling
                ? '您当前正在协助管理他人企业，AI 用量优先消耗该企业所有者的套餐与额度'
                : planInfo?.planExpiresAt
                  ? '年付 1000 万 Token 额度 · 最多 3 个账套，到期后自动回落免费体验版'
                  : '免费体验版 · 首月 20 万 Token（新人可 ¥1 扩容至 100 万），次月起每月 10 万 Token、最多 3 个账套，升级标准版年享 1000 万 Token'
            }}
          </div>
        </div>
        <NButton
          v-if="authStore.canManageBilling"
          type="primary"
          secondary
          size="small"
          class="action-btn"
          @click="goPlanPage()"
        >
          套餐与订阅
        </NButton>
      </div>

      <div class="item-divider" />

      <NSpin :show="usageLoading" size="small">
        <div v-if="quotaInfo" class="usage-quota">
          <div class="quota-line">
            <span class="quota-period">{{ quotaInfo.periodStart }} ~ {{ quotaInfo.periodEnd }}</span>
            <span class="quota-usage">
              已用 {{ formatTokens(quotaInfo.usedTokens) }} / {{ formatTokens(quotaInfo.limitTokens ?? 0) }}
            </span>
          </div>
          <NProgress
            type="line"
            :percentage="quotaPercent"
            :show-indicator="false"
            :height="8"
            border-radius="4px"
            :status="quotaPercent >= 100 ? 'error' : 'default'"
          />
          <div class="quota-remaining">
            <template v-if="quotaPercent >= 100">
              {{
                (quotaInfo?.promoTokenBalance ?? 0) > 0
                  ? `套餐额度已用完，优先从新人体验包扣减（剩余 ${formatTokens(quotaInfo?.promoTokenBalance ?? 0)} 点）`
                  : tokenBalance > 0
                    ? `套餐额度已用完，后续自动从 AI 点数余额扣减（当前 ${formatTokens(tokenBalance)} 点）`
                    : '本期额度已用完，升级套餐或等待下期恢复'
              }}
            </template>
            <template v-else>
              本期套餐剩余 {{ formatTokens(planRemainingTokens ?? 0) }} tokens
            </template>
          </div>
        </div>

        <div v-if="tokenBalance !== 0" class="quota-token-balance">
          <span>
            AI 点数余额 <strong>{{ formatTokens(tokenBalance) }}</strong> 点（永久有效，套餐用尽后自动扣减）
          </span>
        </div>

        <div class="usage-summary">
          <div class="usage-stat">
            <div class="usage-stat-label">本月消耗</div>
            <div class="usage-stat-value">
              {{ formatTokens(currentMonth.totalTokens) }}
              <span class="usage-stat-unit">tokens</span>
            </div>
            <div class="usage-stat-sub">
              {{ currentMonth.calls }} 次调用 · 上月 {{ formatTokens(previousMonth.totalTokens) }}
            </div>
          </div>
          <div class="usage-chart">
            <VChart
              v-if="usageDaily.length"
              :option="usageChartOption"
              autoresize
              class="usage-chart-canvas"
            />
          </div>
        </div>

        <div v-if="usageScenes.length" class="usage-scenes">
          <div v-for="row in usageScenes" :key="row.scene" class="usage-scene-row">
            <span class="scene-name">{{ aiSceneLabel(row.scene) }}</span>
            <NProgress
              class="scene-bar"
              type="line"
              :percentage="Math.round((row.totalTokens / maxSceneTokens) * 100)"
              :show-indicator="false"
              :height="6"
              border-radius="3px"
            />
            <span class="scene-tokens">{{ formatTokens(row.totalTokens) }}</span>
          </div>
        </div>
        <div v-else class="usage-empty">本月还没有 AI 使用记录，去「AI 财务官」试试连续记账吧。</div>

        <div class="profile-tip">
          <i class="ri-information-line" />
          统计口径：当前周期内本人全部 AI 功能（AI 财务官对话、智能记账、多模态票据识别、报表洞察等）的
          token 消耗，跨账套合并计算。
        </div>
      </NSpin>
    </NCard>

    <!-- 偏好 -->
    <NCard :bordered="false" class="settings-card mb-4">
      <div class="card-section-title">偏好</div>
      <div class="setting-item-row">
        <div class="item-icon-box">
          <i class="ri-dashboard-line" />
        </div>
        <div class="item-info">
          <div class="item-title">工作台视图</div>
          <div class="item-desc">
            仅对当前账套生效：老板模式聚焦经营待办，会计模式完整展现科目分录与建账
          </div>
        </div>
        <NRadioGroup v-model:value="currentWorkspaceMode" size="small">
          <NRadioButton value="boss">老板模式</NRadioButton>
          <NRadioButton value="accounting">会计模式</NRadioButton>
        </NRadioGroup>
      </div>

      <div class="item-divider" />

      <div class="setting-item-row">
        <div class="item-icon-box">
          <i class="ri-notification-3-line" />
        </div>
        <div class="item-info">
          <div class="item-title">消息提醒</div>
          <div class="item-desc">
            配置企业微信 / 飞书 / 钉钉群机器人 Webhook 接收报税、待办提醒
          </div>
        </div>
        <NButton secondary size="small" class="action-btn" @click="router.push('/mine/notifications')">
          去配置
        </NButton>
      </div>
    </NCard>

    <!-- 财税工作室合作低调入口 -->
    <div class="firm-entry-footer">
      <span>合作财税工作室 / 代账团队？</span>
      <button type="button" class="firm-entry-link" @click="router.push('/firm')">
        进入财税工作台
        <i class="ri-arrow-right-s-line" aria-hidden="true" />
      </button>
    </div>

    <!-- 底部退出登录操作 -->
    <div class="logout-section">
      <NButton quaternary type="error" size="medium" class="logout-btn" @click="handleLogout">
        <template #icon><i class="ri-logout-box-r-line" /></template>
        退出当前账号
      </NButton>
    </div>

    <!-- 弹窗：设置/修改密码 -->
    <NModal
      v-model:show="pwdVisible"
      preset="card"
      :title="hasPassword ? '修改密码' : '设置密码'"
      style="max-width: 420px; border-radius: var(--solo-radius-lg);"
    >
      <NForm style="margin-top: 8px;">
        <NFormItem v-if="hasPassword" label="当前密码">
          <NInput
            v-model:value="pwdOld"
            type="password"
            show-password-on="click"
            placeholder="请输入当前密码"
          >
            <template #prefix>
              <i class="ri-lock-password-line input-icon" />
            </template>
          </NInput>
        </NFormItem>
        <NFormItem label="新密码">
          <NInput
            v-model:value="pwdNew"
            type="password"
            show-password-on="click"
            placeholder="至少 8 位密码"
          >
            <template #prefix>
              <i class="ri-lock-password-line input-icon" />
            </template>
          </NInput>
        </NFormItem>
        <NFormItem label="确认新密码">
          <NInput
            v-model:value="pwdConfirm"
            type="password"
            show-password-on="click"
            placeholder="请再次输入新密码"
          >
            <template #prefix>
              <i class="ri-lock-password-line input-icon" />
            </template>
          </NInput>
        </NFormItem>
      </NForm>
      <template #footer>
        <div style="display: flex; justify-content: flex-end; gap: 8px;">
          <NButton :disabled="pwdSaving" @click="pwdVisible = false">取消</NButton>
          <NButton type="primary" :loading="pwdSaving" @click="handleSavePassword">保存</NButton>
        </div>
      </template>
    </NModal>

    <!-- 弹窗：设置姓名（凭证署名） -->
    <NModal
      v-model:show="profileVisible"
      preset="card"
      title="设置姓名（凭证署名）"
      style="max-width: 400px; border-radius: var(--solo-radius-lg);"
    >
      <NForm style="margin-top: 8px;">
        <NFormItem label="真实姓名 / 凭证署名">
          <NInput
            v-model:value="nicknameInput"
            maxlength="20"
            show-count
            placeholder="建议填真实姓名，如：张明、杨会计"
          />
        </NFormItem>
      </NForm>
      <div class="profile-hint">
        <i class="ri-information-line" />
        用于记账凭证的制单、复核、记账署名（打印存档时展示）；未设置时默认显示掩码手机号。
      </div>
      <template #footer>
        <div style="display: flex; justify-content: flex-end; gap: 8px;">
          <NButton :disabled="profileSaving" @click="profileVisible = false">取消</NButton>
          <NButton type="primary" :loading="profileSaving" @click="handleSaveProfile">保存</NButton>
        </div>
      </template>
    </NModal>

    <!-- 弹窗：绑定微信账号 -->
    <NModal
      v-model:show="wechatBindVisible"
      preset="card"
      title="绑定微信账号"
      style="max-width: 380px; border-radius: var(--solo-radius-lg);"
    >
      <div class="wechat-bind-body">
        <div class="wechat-bind-qr-box">
          <div v-if="wechatBindError" class="wechat-bind-fallback">
            <p class="wechat-bind-error">{{ wechatBindError }}</p>
            <NButton size="small" secondary @click="mintWechatBindQr">重新出码</NButton>
          </div>
          <iframe
            v-else-if="wechatBindQrUrl"
            ref="wechatBindFrame"
            :src="wechatBindQrUrl"
            class="wechat-bind-frame"
            title="微信扫码绑定二维码"
            scrolling="no"
          />
          <div v-else class="wechat-bind-fallback">
            <NSpin v-if="wechatBindQrLoading || wechatBindConfirming" size="small" />
            <p class="wechat-bind-tip">
              {{ wechatBindConfirming ? '正在确认绑定…' : '正在获取二维码…' }}
            </p>
          </div>
        </div>
        <p class="wechat-bind-caption">
          <template v-if="wechatBindConfirming">正在确认绑定…</template>
          <template v-else-if="wechatBindQrUrl">
            请使用微信扫一扫 · 二维码失效？
            <a href="#" class="wechat-bind-refresh" @click.prevent="mintWechatBindQr">刷新二维码</a>
          </template>
        </p>
      </div>
    </NModal>
  </div>
</template>

<style scoped>
.mine-page {
  max-width: var(--page-width-narrow);
  margin: 0 auto;
  padding: 8px 16px 48px;
}
.page-header {
  margin-bottom: 24px;
}
.title-section h2 {
  margin: 0;
  font-size: 22px;
  font-weight: 700;
  color: var(--solo-text-primary);
}
.title-section .subtitle {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--solo-text-muted);
}
.mb-4 {
  margin-bottom: 16px;
}

.settings-card {
  border-radius: var(--solo-radius-lg);
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-card);
  padding: 6px;
}
.card-section-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--solo-text-secondary);
  margin-bottom: 16px;
  text-transform: uppercase;
  letter-spacing: 0.5px;
}

/* User Info Row */
.user-info-row {
  display: flex;
  align-items: center;
  gap: 16px;
}
.user-avatar {
  width: 52px;
  height: 52px;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-primary);
  color: #fff;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 20px;
  font-weight: 700;
  flex-shrink: 0;
}
.user-detail {
  flex: 1;
  min-width: 0;
}
.user-name-line {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.user-name {
  font-size: 16px;
  font-weight: 650;
  color: var(--solo-text-primary);
}
.user-meta-line {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 6px;
}
.user-phone {
  font-size: 12.5px;
  color: var(--solo-text-muted);
}
.meta-dot {
  font-size: 12px;
  color: var(--solo-text-muted);
}
.user-company {
  font-size: 12.5px;
  color: var(--solo-text-secondary);
}
.profile-tip {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 14px;
  font-size: 12px;
  color: var(--solo-text-muted);
  background: var(--solo-bg-soft);
  border-radius: var(--solo-radius);
  padding: 8px 12px;
  line-height: 1.4;
}

/* Setting Item Row */
.setting-item-row {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 4px 0;
}
.item-icon-box {
  width: 36px;
  height: 36px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-blue-soft);
  color: var(--solo-primary);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 18px;
  flex-shrink: 0;
}
.item-icon-box.wechat-icon {
  background: var(--solo-income-bg);
  color: var(--solo-income);
}
.item-info {
  flex: 1;
  min-width: 0;
}
.item-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--solo-text-primary);
  display: flex;
  align-items: center;
  gap: 8px;
}
.item-desc {
  font-size: 12.5px;
  color: var(--solo-text-muted);
  margin-top: 2px;
  line-height: 1.4;
}
.item-divider {
  height: 1px;
  background: var(--solo-border-light);
  margin: 14px 0;
}
.action-btn {
  flex-shrink: 0;
}

/* AI 用量 */
.usage-summary {
  display: flex;
  align-items: stretch;
  gap: 20px;
  margin-top: 14px;
}
.usage-stat {
  flex-shrink: 0;
  min-width: 150px;
}
.usage-stat-label {
  font-size: 12px;
  color: var(--solo-text-muted);
}
.usage-stat-value {
  font-size: 26px;
  font-weight: 700;
  color: var(--solo-text-primary);
  line-height: 1.3;
}
.usage-stat-unit {
  font-size: 12px;
  font-weight: 500;
  color: var(--solo-text-muted);
  margin-left: 4px;
}
.usage-stat-sub {
  font-size: 12px;
  color: var(--solo-text-muted);
  margin-top: 2px;
}
.usage-chart {
  flex: 1;
  min-width: 0;
}
.usage-chart-canvas {
  width: 100%;
  height: 110px;
}
.usage-scenes {
  margin-top: 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.usage-scene-row {
  display: flex;
  align-items: center;
  gap: 10px;
}
.scene-name {
  width: 96px;
  flex-shrink: 0;
  font-size: 12.5px;
  color: var(--solo-text-secondary);
}
.scene-bar {
  flex: 1;
  min-width: 0;
}
.scene-tokens {
  width: 88px;
  flex-shrink: 0;
  text-align: right;
  font-size: 12px;
  color: var(--solo-text-muted);
  font-variant-numeric: tabular-nums;
}
.usage-empty {
  margin-top: 12px;
  font-size: 12.5px;
  color: var(--solo-text-muted);
  background: var(--solo-bg-soft);
  border-radius: var(--solo-radius);
  padding: 10px 12px;
}

/* 配额块：套餐设限后才出现（额度数值待定期间整块隐藏） */
.usage-quota {
  padding: 12px;
  background: var(--solo-bg-soft);
  border-radius: var(--solo-radius);
}
.quota-line {
  display: flex;
  align-items: baseline;
  gap: 10px;
  margin-bottom: 8px;
  flex-wrap: wrap;
}
.quota-period {
  font-size: 11.5px;
  color: var(--solo-text-muted);
}
.quota-usage {
  margin-left: auto;
  font-size: 12px;
  color: var(--solo-text-secondary);
  font-variant-numeric: tabular-nums;
}
.quota-remaining {
  margin-top: 6px;
  font-size: 12px;
  color: var(--solo-text-muted);
}
.quota-token-balance {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 8px;
  padding: 8px 12px;
  border-radius: 8px;
  background: var(--solo-bg-soft);
  font-size: 12.5px;
  color: var(--solo-text-secondary);
}
.quota-token-balance strong {
  color: var(--solo-primary);
  font-variant-numeric: tabular-nums;
}
@media (max-width: 640px) {
  .usage-summary {
    flex-direction: column;
    gap: 8px;
  }
  .usage-chart {
    width: 100%;
  }
}

/* 财税工作室合作低调入口 */
.firm-entry-footer {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  margin-top: 18px;
  font-size: 12.5px;
  color: var(--solo-text-muted);
}
.firm-entry-link {
  display: inline-flex;
  align-items: center;
  gap: 1px;
  padding: 0;
  border: none;
  background: transparent;
  color: var(--solo-text-secondary);
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition: color 0.15s ease;
}
.firm-entry-link:hover {
  color: var(--solo-primary);
}

/* Logout Section */
.logout-section {
  display: flex;
  justify-content: center;
  margin-top: 24px;
}
.logout-btn {
  color: var(--solo-expense);
}

.profile-hint {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 4px;
  font-size: 12.5px;
  color: var(--solo-text-muted);
  background: var(--solo-bg-soft);
  border-radius: var(--solo-radius);
  padding: 8px 10px;
  line-height: 1.5;
}
.input-icon {
  font-size: 16px;
  color: var(--solo-text-muted);
}

/* 微信绑定扫码弹窗 */
.wechat-bind-body {
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 8px 0 4px;
}
.wechat-bind-qr-box {
  width: 168px;
  height: 168px;
  border-radius: var(--solo-radius-lg);
  border: 1px solid var(--solo-border-light);
  background: var(--solo-bg-card);
  overflow: hidden;
  display: flex;
  align-items: center;
  justify-content: center;
  box-sizing: border-box;
}
.wechat-bind-frame {
  width: 100%;
  height: 100%;
  border: none;
  display: block;
  background: var(--solo-bg-card);
}
.wechat-bind-fallback {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 10px;
  width: 100%;
  height: 100%;
  padding: 16px;
  box-sizing: border-box;
  background: var(--solo-bg-soft);
}
.wechat-bind-error {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--solo-expense);
  text-align: center;
}
.wechat-bind-tip {
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--solo-text-muted);
  text-align: center;
}
.wechat-bind-caption {
  min-height: 20px;
  margin: 12px 0 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--solo-text-muted);
  text-align: center;
}
.wechat-bind-refresh {
  color: var(--solo-primary);
  text-decoration: none;
  font-weight: 500;
}
.wechat-bind-refresh:hover {
  text-decoration: underline;
}
</style>
