<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NAlert, NButton, NCard, NSpin, NTag, useMessage } from 'naive-ui'
import { useAuthStore } from '@/stores/auth'
import {
  claimFirmClient,
  previewClaimToken,
  type ClaimPreviewResponse,
} from '@/api/firm'

const route = useRoute()
const router = useRouter()
const message = useMessage()
const authStore = useAuthStore()

const token = computed(() => String(route.params.token || '').trim())
const loading = ref(true)
const claiming = ref(false)
const preview = ref<ClaimPreviewResponse | null>(null)
const errorMsg = ref('')

function apiDetail(err: unknown, fallback: string): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } } | undefined)?.response?.data?.detail
  if (typeof detail === 'string' && detail) return detail
  if (detail && typeof detail === 'object' && 'message' in detail) {
    return String((detail as { message?: string }).message || fallback)
  }
  return fallback
}

async function loadPreview() {
  if (!token.value) {
    errorMsg.value = '认领链接无效'
    loading.value = false
    return
  }
  loading.value = true
  errorMsg.value = ''
  try {
    preview.value = await previewClaimToken(token.value)
  } catch (err) {
    errorMsg.value = apiDetail(err, '认领链接不存在、已使用或已过期')
  } finally {
    loading.value = false
  }
}

onMounted(loadPreview)

function goLogin() {
  const redirect = `/firm/claim/${encodeURIComponent(token.value)}`
  router.push({
    path: '/login',
    query: { redirect },
  })
}

async function handleClaim() {
  if (!token.value) return
  claiming.value = true
  try {
    const resp = await claimFirmClient(token.value)
    authStore.setSession({
      access_token: resp.accessToken,
      user_id: authStore.user?.user_id || authStore.userId || '',
      company_id: resp.companyId,
    })
    await authStore.fetchProfile()
    message.success(`已认领「${resp.companyName}」，正在进入工作台`)
    window.location.replace('/')
  } catch (err) {
    message.error(apiDetail(err, '认领失败，请联系财税机构重新生成链接'))
  } finally {
    claiming.value = false
  }
}
</script>

<template>
  <div class="claim-page">
    <NCard class="claim-card" :bordered="false">
      <div class="brand-header">
        <img src="/solo-logo.png" alt="梭罗记账" class="brand-logo" />
        <span class="brand-name">梭罗记账 SoloBooks</span>
      </div>

      <NSpin :show="loading">
        <template v-if="errorMsg">
          <NAlert type="error" :bordered="false" style="margin: 16px 0">
            {{ errorMsg }}
          </NAlert>
          <NButton block @click="router.push('/')">返回首页</NButton>
        </template>

        <template v-else-if="preview">
          <h2 class="claim-title">{{ preview.companyName }}</h2>
          <p class="claim-subtitle">
            <strong>{{ preview.firmName }}</strong> 已为您建好企业账套，请认领接管
            <NTag size="small" type="success" :bordered="false">企业所有者（老板）</NTag>
            身份
          </p>

          <div class="role-box">
            <div class="role-box-title">认领后如何协同</div>
            <div class="role-box-desc">
              您日常可随时记账、拍照录票、查利润与现金流；月底一键「提交会计审核」，由
              <strong>{{ preview.firmName }}</strong> 的主办会计复核调账并统一关账。
            </div>
          </div>

          <p class="legal-consent-note">
            确认认领即接管企业所有权，并授权「{{ preview.firmName }}」主管及指派会计读写本账套并执行月结复核，您可随时在「主体管理」解除托管。详见
            <a href="/agreement" target="_blank" rel="noreferrer">《服务协议》</a>
            与
            <a href="/privacy" target="_blank" rel="noreferrer">《隐私政策》</a>。
          </p>

          <div v-if="!authStore.isAuthenticated" class="action-area">
            <NButton type="primary" size="large" block @click="goLogin">
              登录 / 注册并认领账套
            </NButton>
            <p class="login-tip">登录后将自动把企业所有权移交至您的账号。</p>
          </div>
          <div v-else class="action-area">
            <NButton type="primary" size="large" block :loading="claiming" @click="handleClaim">
              确认认领并接管账套
            </NButton>
            <p class="login-tip">当前登录账号：{{ authStore.user?.phone || authStore.user?.nickname || authStore.userId }}</p>
          </div>
        </template>
      </NSpin>
    </NCard>
  </div>
</template>

<style scoped>
.claim-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px 16px;
  background: var(--solo-bg-page);
}
.claim-card {
  width: 100%;
  max-width: 460px;
  border-radius: var(--solo-radius);
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-card);
  padding: 12px 8px;
}
.brand-header {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 18px;
}
.brand-logo {
  width: 28px;
  height: 28px;
  border-radius: 6px;
}
.brand-name {
  font-size: 14px;
  font-weight: 600;
  color: var(--solo-text-secondary);
}
.claim-title {
  margin: 0;
  font-size: 20px;
  font-weight: 700;
  color: var(--solo-text-primary);
}
.claim-subtitle {
  margin: 8px 0 16px;
  font-size: 14px;
  color: var(--solo-text-secondary);
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.role-box {
  padding: 12px 14px;
  border-radius: var(--solo-radius-sm);
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-soft);
}
.role-box-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--solo-text-muted);
}
.role-box-desc {
  margin-top: 4px;
  font-size: 13px;
  color: var(--solo-text-primary);
  line-height: 1.6;
}
.action-area {
  margin-top: 20px;
}
.legal-consent-note {
  margin: 12px 0 0;
  font-size: 12px;
  line-height: 1.6;
  color: var(--solo-text-muted);
}
.legal-consent-note a {
  color: var(--solo-primary);
  text-decoration: none;
}
.legal-consent-note a:hover {
  text-decoration: underline;
}
.login-tip {
  margin: 10px 0 0;
  text-align: center;
  font-size: 12px;
  color: var(--solo-text-muted);
}
</style>
