<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NAlert, NButton, NCard, useMessage } from 'naive-ui'
import { useUsageStore } from '@/stores/usage'
import { useAuthStore } from '@/stores/auth'
import {
  createBillingOrder,
  createFirstMonthPromoOrder,
  createTokenTopupOrder,
  fetchBillingOrder,
  fetchBillingOrders,
  fetchPricing,
  type BillingOrder,
  type PaymentChannel,
  type PricingCatalog,
  type PricingItem,
} from '@/api/billing'
import WechatPayQrModal from './WechatPayQrModal.vue'
import PlanOverviewCard from './components/PlanOverviewCard.vue'
import PlanTiersGrid from './components/PlanTiersGrid.vue'
import TokenTopupCard from './components/TokenTopupCard.vue'
import BillingOrdersDrawer from './components/BillingOrdersDrawer.vue'
import { formatPriceDisplay, formatTokens } from './components/planHelpers'

const route = useRoute()
const router = useRouter()
const message = useMessage()
const authStore = useAuthStore()
const usageStore = useUsageStore()

const pricing = ref<PricingCatalog | null>(null)
const pricingLoading = ref(false)
const orders = ref<BillingOrder[]>([])
const ordersLoading = ref(false)
const showOrdersDrawer = ref(false)
const creatingPlan = ref('')
const creatingPromo = ref(false)
const creatingTopup = ref(false)
const pollingOrderNo = ref('')

// ── 支付入口（渠道可用性以后端 pricing 为唯一真相）──
type PurchaseTarget =
  | { kind: 'plan'; planCode: string }
  | { kind: 'topup'; amountYuan: number }
  | { kind: 'promo' }

const activePurchaseTarget = ref<PurchaseTarget | null>(null)
const switchingToAlipay = ref(false)
const wechatModalVisible = ref(false)
const wechatOrder = ref<{
  orderNo: string
  codeUrl: string
  amount: string
  planName: string
  expiresAt: string
} | null>(null)

const alipayAvailable = computed(() => pricing.value?.alipayEnabled ?? false)
const wechatAvailable = computed(() => pricing.value?.wechatEnabled ?? false)
const anyChannelAvailable = computed(() => alipayAvailable.value || wechatAvailable.value)

const quotaInfo = computed(() => usageStore.summary?.quota ?? null)
const currentPlanCode = computed(() => quotaInfo.value?.planCode ?? 'trial')
const tokenBalance = computed(() => quotaInfo.value?.tokenBalance ?? 0)
const tokenTopup = computed(() => pricing.value?.tokenTopup ?? null)
const firstMonthPromo = computed(() => pricing.value?.firstMonthPromo ?? null)
const showPromoCard = computed(() =>
  Boolean(firstMonthPromo.value?.enabled && firstMonthPromo.value?.eligible),
)
const highlightedPromo = computed(() => route.query.promo === 'first_month')
const highlightedPlan = computed(() => {
  const q = route.query.plan
  return typeof q === 'string' && (q === 'standard' || q === 'pro') ? q : ''
})

const pricingByCode = computed<Record<string, PricingItem>>(() => {
  const map: Record<string, PricingItem> = {}
  for (const item of pricing.value?.items ?? []) {
    map[item.planCode] = item
  }
  return map
})

const anyPurchaseBusy = computed(
  () => Boolean(creatingPlan.value) || creatingPromo.value || creatingTopup.value,
)

const activeModalTerms = computed<{ title: string; lines: string[] }>(() => {
  const target = activePurchaseTarget.value
  if (target?.kind === 'topup') {
    return {
      title: '充值服务条款',
      lines: [
        'AI 点数为虚拟商品，支付成功后立即到账且永久有效，不随套餐到期清零。',
        '消耗顺序：先扣本期套餐额度，套餐用尽后自动扣点数余额。',
        '退款规则：仅未消耗的点数部分可联系客服原路退回，已消耗部分不予退还；充值不改变当前套餐与账套上限。',
      ],
    }
  }
  if (target?.kind === 'promo') {
    return {
      title: '新人体验包服务条款',
      lines: [
        `新人一次性特惠（限购 1 次），支付后立即到账，有效期 ${firstMonthPromo.value?.validDays ?? 30} 天，到期未使用自动失效。`,
        '消耗顺序：先扣本期套餐额度，再扣体验包额度，最后扣永久充值余额。',
        '可联系客服全额退还实付金额，退款后收回剩余体验包额度且不恢复首单特惠资格。',
      ],
    }
  }
  return {
    title: '套餐服务条款',
    lines: [
      '开通即按年订阅并激活对应权益（每年 1000 万 Token 额度及 1 对 1 旧账导入），到期可续费顺延。',
      '180 天无理由退费：软件订阅费全额退还；已交付人工服务（旧账导入 100 元/次、会计师季度审账 500 元/次）按次扣减后退还余款。',
      '本平台为 AI 辅助自管账软件，不构成法定审计报告。',
    ],
  }
})

const activeSuccessMessage = computed(() => {
  const target = activePurchaseTarget.value
  if (target?.kind === 'topup') return '支付成功，AI 点数已到账'
  if (target?.kind === 'promo') return '支付成功，新人体验包 80 万 Token 已到账'
  return '支付成功，套餐已生效'
})

function extractErrorMessage(err: unknown, fallback: string): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
  if (typeof detail === 'string' && detail) return detail
  if (detail && typeof detail === 'object' && 'message' in detail) {
    const msg = (detail as { message?: unknown }).message
    if (typeof msg === 'string' && msg) return msg
  }
  return fallback
}

async function loadPricing() {
  pricingLoading.value = true
  try {
    pricing.value = await fetchPricing()
  } catch (err: unknown) {
    message.error(extractErrorMessage(err, '获取套餐价格目录失败，请稍后重试'))
  } finally {
    pricingLoading.value = false
  }
}

async function loadOrders() {
  ordersLoading.value = true
  try {
    const res = await fetchBillingOrders(20)
    orders.value = res.items ?? []
  } catch {
    // 订单列表为附属信息，静默降级不阻塞主界面
  } finally {
    ordersLoading.value = false
  }
}

function openOrdersDrawer() {
  showOrdersDrawer.value = true
  void loadOrders()
}

async function createOrderForTarget(target: PurchaseTarget, channel: PaymentChannel) {
  if (target.kind === 'plan') return createBillingOrder(target.planCode, channel)
  if (target.kind === 'promo') return createFirstMonthPromoOrder(channel)
  return createTokenTopupOrder(target.amountYuan, channel)
}

function setTargetBusy(target: PurchaseTarget, busy: boolean) {
  if (target.kind === 'plan') creatingPlan.value = busy ? target.planCode : ''
  else if (target.kind === 'promo') creatingPromo.value = busy
  else creatingTopup.value = busy
}

async function startPurchase(target: PurchaseTarget) {
  if (!authStore.canManageBilling) {
    message.info('仅企业所有者可购买或升级套餐')
    return
  }
  if (anyPurchaseBusy.value) return
  if (pricing.value && !anyChannelAvailable.value) {
    message.info('当前环境暂未开通在线收款，请联系客服办理')
    return
  }
  const preferredChannel: PaymentChannel = wechatAvailable.value ? 'wechat' : 'alipay'
  setTargetBusy(target, true)
  try {
    const order = await createOrderForTarget(target, preferredChannel)
    if (preferredChannel === 'alipay') {
      message.success('订单已创建，正在跳转支付宝收银台…')
      window.location.href = order.payUrl ?? ''
      return
    }
    activePurchaseTarget.value = target
    wechatOrder.value = {
      orderNo: order.orderNo,
      codeUrl: order.codeUrl ?? '',
      amount: order.amount,
      planName: order.planName,
      expiresAt: order.expiresAt,
    }
    wechatModalVisible.value = true
  } catch (err: unknown) {
    message.error(extractErrorMessage(err, '创建订单失败，请重试'))
  } finally {
    setTargetBusy(target, false)
  }
}

async function handleSwitchToAlipay() {
  const target = activePurchaseTarget.value
  if (!target || !alipayAvailable.value || switchingToAlipay.value) return
  switchingToAlipay.value = true
  try {
    const order = await createOrderForTarget(target, 'alipay')
    wechatModalVisible.value = false
    message.success('订单已创建，正在跳转支付宝收银台…')
    window.location.href = order.payUrl ?? ''
  } catch (err: unknown) {
    wechatModalVisible.value = false
    message.error(extractErrorMessage(err, '切换支付宝失败，请重试'))
  } finally {
    switchingToAlipay.value = false
  }
}

async function handleBuy(planCode: string) {
  if (planCode === 'trial') return
  await startPurchase({ kind: 'plan', planCode })
}

async function handleBuyPromo() {
  if (!showPromoCard.value) return
  await startPurchase({ kind: 'promo' })
}

async function handleTopup(amountYuan: number) {
  await startPurchase({ kind: 'topup', amountYuan })
}

function handleWechatPaySuccess() {
  wechatModalVisible.value = false
  void Promise.all([usageStore.ensureLoaded(true), loadOrders(), loadPricing()])
}

async function pollOrderStatus(orderNo: string) {
  pollingOrderNo.value = orderNo
  try {
    for (let i = 0; i < 40; i++) {
      try {
        const order = await fetchBillingOrder(orderNo)
        if (order.status === 'activated') {
          message.success(
            order.orderType === 'token_topup'
              ? '支付成功，AI 点数已到账'
              : order.orderType === 'first_month_promo'
                ? '支付成功，新人体验包 80 万 Token 已到账'
                : '支付成功，套餐已生效',
          )
          await Promise.all([usageStore.ensureLoaded(true), loadOrders(), loadPricing()])
          return
        }
        if (order.status === 'closed' || order.status === 'failed') {
          message.warning('订单未完成支付；如已付款请联系客服核实')
          await loadOrders()
          return
        }
      } catch {
        // 网络抖动继续轮询
      }
      await new Promise((resolve) => setTimeout(resolve, 2500))
    }
    message.info('订单状态确认中，稍后可点击刷新订单状态')
    await loadOrders()
  } finally {
    pollingOrderNo.value = ''
  }
}

onMounted(() => {
  usageStore.ensureLoaded(true)
  void loadPricing()

  const orderNo = route.query.orderNo
  if (typeof orderNo === 'string' && orderNo) {
    const nextQuery = { ...route.query }
    delete nextQuery.orderNo
    void router.replace({ path: '/mine/plan', query: nextQuery })
    void pollOrderStatus(orderNo)
  }
})
</script>

<template>
  <div class="plan-page">
    <div class="plan-header">
      <div class="plan-header-left">
        <h2>套餐与 AI 用量</h2>
        <p class="plan-subtitle">统一查看当前套餐、三池 AI 额度与订阅充值</p>
      </div>
      <NButton size="small" secondary @click="openOrdersDrawer">
        <template #icon><i class="ri-file-list-3-line" /></template>
        我的订单
      </NButton>
    </div>

    <NAlert
      v-if="!authStore.canManageBilling"
      type="info"
      :bordered="false"
      class="mb-4"
    >
      您当前所在的企业账套为受邀协作身份，该企业的 AI 额度由企业所有者账户承担，仅企业所有者可购买或升级企业套餐。
    </NAlert>

    <NAlert v-if="pollingOrderNo" type="info" :bordered="false" class="mb-4">
      正在确认订单 <strong>{{ pollingOrderNo }}</strong> 的支付结果，请稍候…
    </NAlert>

    <!-- 1. 当前套餐、三池额度与可展开 AI 用量趋势一体卡 -->
    <PlanOverviewCard
      :show-promo-card="showPromoCard"
      :default-usage-expanded="route.hash === '#ai-usage'"
    />

    <!-- 2. 新人首月 AI 体验包（仅限未买过、未订阅年付的 trial 用户展示，紧凑横幅） -->
    <NCard
      v-if="showPromoCard"
      :bordered="false"
      class="promo-card mb-4"
      :class="{ highlighted: highlightedPromo }"
    >
      <div class="promo-row">
        <div class="promo-main">
          <div class="promo-title-line">
            <span class="promo-badge">新人首月限时 · 限购 1 次</span>
            <h4 class="promo-title">{{ firstMonthPromo?.name || '新人首月 AI 体验包' }}</h4>
          </div>
          <p class="promo-desc">
            立享 <strong>{{ formatTokens(firstMonthPromo?.tokens ?? 800_000) }}</strong> Token（80 万额外额度），自支付日起
            <strong>{{ firstMonthPromo?.validDays ?? 30 }} 天有效</strong>，先用套餐额度、再用体验包。长期记账推荐下方 ¥598/年 云端标准版。
          </p>
        </div>
        <div class="promo-action">
          <div class="promo-price-box">
            <span class="promo-currency">¥</span>
            <span class="promo-price">{{ formatPriceDisplay(firstMonthPromo?.priceYuan, '1') }}</span>
            <del class="promo-original">原价 ¥{{ formatPriceDisplay(firstMonthPromo?.originalPriceYuan, '80') }}</del>
          </div>
          <NButton
            type="primary"
            class="promo-submit"
            :loading="creatingPromo"
            :disabled="!authStore.canManageBilling || anyPurchaseBusy || Boolean(pricing && !anyChannelAvailable)"
            @click="handleBuyPromo"
          >
            <template #icon><i class="ri-flashlight-line" /></template>
            <template v-if="!authStore.canManageBilling">仅所有者可购买</template>
            <template v-else-if="pricing && !anyChannelAvailable">暂未开通在线支付</template>
            <template v-else>¥{{ formatPriceDisplay(firstMonthPromo?.priceYuan, '1') }} 立即解锁 80 万</template>
          </NButton>
        </div>
      </div>
    </NCard>

    <!-- 3. 订阅方案对比与下单 -->
    <PlanTiersGrid
      :pricing-loaded="Boolean(pricing)"
      :pricing-loading="pricingLoading"
      :pricing-by-code="pricingByCode"
      :current-plan-code="currentPlanCode"
      :highlighted-plan="highlightedPlan"
      :creating-plan="creatingPlan"
      :any-channel-available="anyChannelAvailable"
      :can-manage-billing="authStore.canManageBilling"
      @buy="handleBuy"
    />

    <!-- 4. AI 点数充值（上下平铺，紧凑横向条） -->
    <TokenTopupCard
      v-if="tokenTopup?.enabled"
      :config="tokenTopup"
      :token-balance="tokenBalance"
      :any-channel-available="anyChannelAvailable"
      :can-manage-billing="authStore.canManageBilling"
      :creating="creatingTopup"
      :busy="anyPurchaseBusy"
      @submit="handleTopup"
    />

    <!-- 5. 我的订单右侧抽屉 -->
    <BillingOrdersDrawer
      v-model:show="showOrdersDrawer"
      :orders="orders"
      :loading="ordersLoading"
      @refresh="loadOrders"
    />

    <WechatPayQrModal
      v-if="wechatOrder"
      v-model:show="wechatModalVisible"
      :order-no="wechatOrder.orderNo"
      :code-url="wechatOrder.codeUrl"
      :amount="wechatOrder.amount"
      :plan-name="wechatOrder.planName"
      :expires-at="wechatOrder.expiresAt"
      :can-switch-alipay="alipayAvailable"
      :switching-alipay="switchingToAlipay"
      :terms-title="activeModalTerms.title"
      :terms-lines="activeModalTerms.lines"
      :success-message="activeSuccessMessage"
      @switch-alipay="handleSwitchToAlipay"
      @success="handleWechatPaySuccess"
    />
  </div>
</template>

<style scoped>
.plan-page {
  width: 100%;
  padding-bottom: 36px;
}

.plan-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-end;
  gap: 12px;
  margin-bottom: 18px;
}

.plan-header h2 {
  margin: 0;
  font-size: 20px;
  font-weight: 700;
  color: var(--solo-text-primary);
}

.plan-subtitle {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--solo-text-muted);
}

.mb-4 {
  margin-bottom: 16px;
}

/* ── 新人首月体验包紧凑横幅 ── */
.promo-card {
  border-radius: var(--solo-radius-lg);
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-blue-soft);
}

.promo-card.highlighted {
  border-color: var(--solo-primary);
  box-shadow: var(--solo-shadow);
}

.promo-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 20px;
}

.promo-main {
  flex: 1;
  min-width: 0;
}

.promo-title-line {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 5px;
}

.promo-badge {
  display: inline-block;
  padding: 2px 8px;
  border-radius: var(--solo-radius-pill);
  font-size: 11px;
  font-weight: 600;
  color: var(--solo-warning);
  background: var(--solo-warning-bg);
}

.promo-title {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
  color: var(--solo-text-primary);
}

.promo-desc {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--solo-text-secondary);
}

.promo-action {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-shrink: 0;
}

.promo-price-box {
  display: flex;
  align-items: baseline;
  gap: 3px;
}

.promo-currency {
  font-size: 14px;
  font-weight: 700;
  color: var(--solo-primary);
}

.promo-price {
  font-size: 26px;
  font-weight: 750;
  color: var(--solo-primary);
  line-height: 1.1;
  font-variant-numeric: tabular-nums;
}

.promo-original {
  margin-left: 4px;
  font-size: 12px;
  color: var(--solo-text-muted);
}

@media (max-width: 768px) {
  .promo-row {
    flex-direction: column;
    align-items: flex-start;
  }
  .promo-action {
    width: 100%;
    justify-content: space-between;
  }
}
</style>
