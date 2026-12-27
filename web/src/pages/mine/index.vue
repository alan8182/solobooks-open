<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NButton, NCard, NProgress, NSpin, NTag } from 'naive-ui'
import { useAuthStore } from '@/stores/auth'
import { useUsageStore } from '@/stores/usage'
import { ROLE_LABELS, ROLE_TAG_TYPES } from '@/utils/permissions'
import { getWechatWebConfig } from '@/api/auth'
import { getCurrentCompanyBinding, type CompanyFirmBindingResponse } from '@/api/firm'
import { useLogout } from '@/composables/useLogout'
import ProfileEditModal from './components/ProfileEditModal.vue'
import PasswordModal from './components/PasswordModal.vue'
import WechatBindModal from './components/WechatBindModal.vue'

// 个人设置（账号与安全）：身份卡与凭证署名 → 账号与安全 → 套餐与额度摘要 → 退出登录。
// AI 用量趋势与场景拆分已迁入 /mine/plan，工作台视图切换由顶栏常驻承载。

const router = useRouter()
const route = useRoute()
const authStore = useAuthStore()
const usageStore = useUsageStore()
const { logout } = useLogout()

const user = computed(() => authStore.user)
const hasPassword = computed(() => !!user.value?.has_password)

const currentCompanyName = computed(() => {
  if (!authStore.currentCompanyId) return ''
  return authStore.companies.find((c) => c.company_id === authStore.currentCompanyId)?.name ?? ''
})

function maskPhone(phone?: string) {
  if (!phone) return ''
  return phone.replace(/(\d{3})\d{4}(\d{4})/, '$1****$2')
}

function formatTokens(n: number): string {
  if (!n) return '0'
  if (n >= 10000) return `${(n / 10000).toFixed(2)} 万`
  return n.toLocaleString()
}

// ── 套餐与额度轻量摘要（完整方案与用量明细见 /mine/plan）──
const usageLoading = computed(() => usageStore.loading)
const planInfo = computed(() => usageStore.summary?.quota ?? null)
const quotaInfo = computed(() => {
  const quota = usageStore.summary?.quota
  return quota && quota.limitTokens !== null ? quota : null
})
const effectiveLimitTokens = computed(() => {
  const quota = quotaInfo.value
  if (!quota || quota.limitTokens === null) return null
  return quota.limitTokens + (quota.bonusTokens || 0)
})
const quotaPercent = computed(() => {
  const quota = quotaInfo.value
  const effective = effectiveLimitTokens.value
  if (!quota || !effective) return 0
  return Math.min(100, Math.round((quota.usedTokens / effective) * 100))
})
const planRemainingTokens = computed(() => {
  const quota = quotaInfo.value
  const effective = effectiveLimitTokens.value
  if (!quota || effective === null) return null
  return Math.max(0, effective - quota.usedTokens)
})
const tokenBalance = computed(() => planInfo.value?.tokenBalance ?? 0)
const currentMonthCalls = computed(() => usageStore.summary?.currentMonth?.calls ?? 0)
const currentMonthTokens = computed(() => usageStore.summary?.currentMonth?.totalTokens ?? 0)

const planSummaryDesc = computed(() => {
  if (!authStore.canManageBilling) {
    return '当前正在协助管理他人企业，AI 用量优先消耗该企业所有者的套餐与额度'
  }
  const quota = planInfo.value
  if (!quota) {
    return '查看当前套餐权益、AI 用量明细与账套配额'
  }
  const parts: string[] = []
  if (quota.limitTokens === null) {
    parts.push('当前不限 AI 用量')
  } else {
    const periodLabel = quota.periodType === 'annual' ? '本年额度' : '本期额度'
    parts.push(`${periodLabel} ${formatTokens(quota.limitTokens + (quota.bonusTokens || 0))} tokens`)
  }
  if (quota.maxCompanies != null) {
    parts.push(`账套 ${quota.companyCount ?? authStore.companies.length} / ${quota.maxCompanies}`)
  }
  if (quota.planExpiresAt) {
    parts.push('到期后自动回落免费体验版')
  }
  return parts.join(' · ')
})

function goPlanPage(planCode?: string) {
  void router.push(planCode ? { path: '/mine/plan', query: { plan: planCode } } : '/mine/plan')
}

// ── 弹窗状态 ──
const profileVisible = ref(false)
const pwdVisible = ref(false)
const wechatBindVisible = ref(false)

// ── 微信桌面端扫码可用性探测 ──
const isDesktop = ref(false)
const wechatWebEnabled = ref(false)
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

// ── 当前账套财税托管状态（有托管时在身份卡底部轻提示展示）──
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

function handleLogout() {
  logout({ showToast: true })
}

onMounted(async () => {
  setupWechatViewport()

  // 兼容旧链接：支付宝回跳 ?orderNo=、旧版 ?upgrade= 与旧锚点 #ai-usage 统一转发至 /mine/plan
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
  if (route.hash === '#ai-usage') {
    void router.replace({ path: '/mine/plan', hash: '#ai-usage' })
    return
  }

  if (!authStore.user && authStore.token) {
    try {
      await authStore.fetchProfile()
    } catch {
      // ignore
    }
  }
  usageStore.ensureLoaded(true)
  void loadCompanyFirmBinding()

  try {
    const config = await getWechatWebConfig()
    wechatWebEnabled.value = Boolean(config?.enabled)
  } catch {
    wechatWebEnabled.value = false
  }
})

onUnmounted(() => {
  teardownWechatViewport()
})
</script>

<template>
  <div class="mine-page">
    <div class="page-header">
      <div class="title-section">
        <h2>账号与安全</h2>
        <p class="subtitle">个人凭证署名、登录安全方式与套餐额度概览</p>
      </div>
    </div>

    <!-- 1. 身份与凭证署名 -->
    <NCard :bordered="false" class="settings-card mb-4">
      <div class="user-info-row">
        <div class="user-avatar">{{ user?.nickname?.[0] || '?' }}</div>
        <div class="user-detail">
          <div class="user-name-line">
            <span class="user-name">{{ user?.nickname || '未设置姓名' }}</span>
            <NTag size="tiny" :bordered="false">
              {{ authStore.companies.length ? `${authStore.companies.length} 个主体账套` : '未绑定主体' }}
            </NTag>
            <NTag
              v-if="authStore.currentCompanyId"
              size="tiny"
              :type="ROLE_TAG_TYPES[authStore.currentRole]"
              :bordered="false"
            >
              {{ ROLE_LABELS[authStore.currentRole] }}
            </NTag>
          </div>
          <div class="user-meta-line">
            <span class="user-signature-hint">凭证制单与复核署名</span>
            <span class="meta-dot">·</span>
            <span class="user-phone">{{ user?.phone ? maskPhone(user.phone) : '未绑定手机' }}</span>
            <template v-if="currentCompanyName">
              <span class="meta-dot">·</span>
              <span class="user-company">{{ currentCompanyName }}</span>
            </template>
          </div>
        </div>
        <NButton
          :type="user?.nickname ? 'default' : 'primary'"
          secondary
          size="small"
          class="action-btn"
          @click="profileVisible = true"
        >
          <template #icon><i class="ri-edit-line" /></template>
          {{ user?.nickname ? '修改姓名' : '设置姓名' }}
        </NButton>
      </div>

      <!-- 财税托管轻提示条（仅当前账套已绑定财税工作室时出现） -->
      <div v-if="companyFirmBinding?.bound && companyFirmBinding.firm" class="firm-binding-strip">
        <i class="ri-building-2-line" />
        <span class="firm-binding-text">
          当前账套由 <strong>{{ companyFirmBinding.firm.name }}</strong> 托管月结审核 · 负责会计：{{
            companyFirmBinding.binding?.assignedAccountantName || '由机构统筹'
          }}
        </span>
        <NButton text size="tiny" type="primary" @click="router.push('/mine/companies')">
          管理托管
        </NButton>
      </div>
    </NCard>

    <!-- 2. 账号与安全 -->
    <NCard :bordered="false" class="settings-card mb-4">
      <div class="card-section-title">账号与安全</div>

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
        <NButton secondary size="small" class="action-btn" @click="pwdVisible = true">
          {{ hasPassword ? '修改密码' : '设置密码' }}
        </NButton>
      </div>

      <div class="item-divider" />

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
          <div class="item-desc">{{ wechatDesc }}</div>
        </div>
        <NButton
          v-if="!user?.wechat_web_bound && canBindWechatWeb"
          secondary
          size="small"
          class="action-btn"
          @click="wechatBindVisible = true"
        >
          绑定微信
        </NButton>
      </div>
    </NCard>

    <!-- 3. 套餐与额度摘要（详细趋势图与场景拆分见 /mine/plan） -->
    <NCard :bordered="false" class="settings-card mb-4">
      <div class="card-section-title">
        {{ authStore.canManageBilling ? '套餐与 AI 额度' : '当前企业套餐与 AI 额度' }}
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
          <div class="item-desc">{{ planSummaryDesc }}</div>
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

      <NSpin :show="usageLoading && !planInfo" size="small">
        <div v-if="quotaInfo" class="usage-quota">
          <div class="quota-line">
            <span class="quota-period">{{ quotaInfo.periodStart }} ~ {{ quotaInfo.periodEnd }}</span>
            <span class="quota-usage">
              已用 {{ formatTokens(quotaInfo.usedTokens) }} / {{ formatTokens(effectiveLimitTokens ?? 0) }}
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
          <div class="quota-foot">
            <span class="quota-remaining">
              <template v-if="quotaPercent >= 100">
                {{
                  (quotaInfo?.promoTokenBalance ?? 0) > 0
                    ? `套餐已用尽，优先扣减新人体验包（剩余 ${formatTokens(quotaInfo?.promoTokenBalance ?? 0)} 点）`
                    : tokenBalance > 0
                      ? `套餐已用尽，自动从 AI 点数余额扣减（剩余 ${formatTokens(tokenBalance)} 点）`
                      : '本期额度已用完，可升级套餐或等待下期恢复'
                }}
              </template>
              <template v-else>
                本期剩余 {{ formatTokens(planRemainingTokens ?? 0) }} tokens
                <template v-if="tokenBalance > 0">
                  · 点数余额 {{ formatTokens(tokenBalance) }} 点
                </template>
              </template>
            </span>
            <span class="quota-month-brief">
              本月 {{ currentMonthCalls }} 次 · {{ formatTokens(currentMonthTokens) }} tokens
            </span>
          </div>
        </div>
      </NSpin>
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

    <ProfileEditModal v-model:show="profileVisible" :initial-nickname="user?.nickname" />
    <PasswordModal v-model:show="pwdVisible" :has-password="hasPassword" />
    <WechatBindModal v-model:show="wechatBindVisible" />
  </div>
</template>

<style scoped>
.mine-page {
  max-width: var(--page-width-narrow);
  margin: 0 auto;
  padding: 0 0 48px;
}

.page-header {
  margin-bottom: 20px;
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
  margin-bottom: 14px;
  letter-spacing: 0.3px;
}

/* 身份卡 */
.user-info-row {
  display: flex;
  align-items: center;
  gap: 16px;
}

.user-avatar {
  width: 48px;
  height: 48px;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-primary);
  color: #fff;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 19px;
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
  margin-top: 5px;
  font-size: 12.5px;
  color: var(--solo-text-muted);
}

.user-signature-hint {
  color: var(--solo-text-secondary);
}

.meta-dot {
  color: var(--solo-text-muted);
}

.user-company {
  color: var(--solo-text-secondary);
}

.firm-binding-strip {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 14px;
  padding: 9px 12px;
  border-radius: var(--solo-radius);
  background: var(--solo-bg-blue-soft);
  font-size: 12.5px;
  color: var(--solo-text-secondary);
}

.firm-binding-strip i {
  font-size: 15px;
  color: var(--solo-primary);
  flex-shrink: 0;
}

.firm-binding-text {
  flex: 1;
  min-width: 0;
  line-height: 1.45;
}

.firm-binding-text strong {
  color: var(--solo-text-primary);
}

/* 设置列表项 */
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
  color: var(--solo-wechat);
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
  line-height: 1.45;
}

.item-divider {
  height: 1px;
  background: var(--solo-border-light);
  margin: 12px 0;
}

.action-btn {
  flex-shrink: 0;
}

/* 套餐额度轻量摘要 */
.usage-quota {
  margin-top: 14px;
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

.quota-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 8px;
  font-size: 12px;
  color: var(--solo-text-muted);
}

.quota-month-brief {
  font-variant-numeric: tabular-nums;
  color: var(--solo-text-secondary);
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

.logout-section {
  display: flex;
  justify-content: center;
  margin-top: 20px;
}

.logout-btn {
  color: var(--solo-expense);
}
</style>
