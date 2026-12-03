<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NAlert, NButton, NCard, NSpin, NTag, useMessage } from 'naive-ui'
import { useAuthStore } from '@/stores/auth'
import {
  acceptInvitation,
  fetchInvitationPreview,
  type InvitationPreviewResponse,
} from '@/api/members'
import { ROLE_DESCRIPTIONS, ROLE_LABELS, ROLE_TAG_TYPES } from '@/utils/permissions'

const route = useRoute()
const router = useRouter()
const message = useMessage()
const authStore = useAuthStore()

const token = computed(() => String(route.params.token || '').trim())
const loading = ref(true)
const accepting = ref(false)
const preview = ref<InvitationPreviewResponse | null>(null)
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
    errorMsg.value = '邀请链接无效'
    loading.value = false
    return
  }
  loading.value = true
  errorMsg.value = ''
  try {
    preview.value = await fetchInvitationPreview(token.value)
  } catch (err) {
    errorMsg.value = apiDetail(err, '邀请链接不存在或已失效')
  } finally {
    loading.value = false
  }
}

onMounted(loadPreview)

function goLogin() {
  const redirect = `/invite/${encodeURIComponent(token.value)}`
  router.push({
    path: '/login',
    query: {
      redirect,
      invite_token: token.value,
    },
  })
}

async function handleAccept() {
  if (!token.value) return
  accepting.value = true
  try {
    const resp = await acceptInvitation(token.value)
    authStore.setSession({
      access_token: resp.access_token,
      user_id: resp.user_id,
      company_id: resp.company_id,
    })
    await authStore.fetchProfile()
    message.success(`已加入「${resp.company_name || preview.value?.companyName || '企业账套'}」`)
    window.location.replace('/')
  } catch (err) {
    message.error(apiDetail(err, '接受邀请失败，请重试'))
  } finally {
    accepting.value = false
  }
}
</script>

<template>
  <div class="invite-page">
    <NCard class="invite-card" :bordered="false">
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
          <h2 class="invite-title">{{ preview.companyName }}</h2>
          <p class="invite-subtitle">
            <strong>{{ preview.inviterName }}</strong> 邀请你以
            <NTag size="small" :type="ROLE_TAG_TYPES[preview.role]" :bordered="false">
              {{ ROLE_LABELS[preview.role] }}
            </NTag>
            身份加入协作
          </p>

          <div class="role-box">
            <div class="role-box-title">你将获得的权限</div>
            <div class="role-box-desc">{{ ROLE_DESCRIPTIONS[preview.role] }}</div>
            <div v-if="preview.requiresPhoneMatch" class="phone-hint">
              限定使用手机号：<strong>{{ preview.inviteePhoneMasked }}</strong>
            </div>
          </div>

          <NAlert v-if="preview.status !== 'pending'" type="warning" :bordered="false" style="margin: 16px 0">
            <template v-if="preview.status === 'accepted'">该邀请已被使用，请直接登录进入工作台。</template>
            <template v-else-if="preview.status === 'revoked'">该邀请已被企业所有者撤销，请联系重新发送。</template>
            <template v-else>该邀请已过期，请联系企业所有者重新发送。</template>
          </NAlert>

          <template v-else>
            <div v-if="!authStore.isAuthenticated" class="action-area">
              <NButton type="primary" size="large" block @click="goLogin">
                登录 / 注册并加入
              </NButton>
              <p class="login-tip">首次注册不会创建多余空账套，登录后自动进入受邀企业。</p>
            </div>
            <div v-else class="action-area">
              <NButton type="primary" size="large" block :loading="accepting" @click="handleAccept">
                确认加入企业账套
              </NButton>
              <p class="login-tip">当前登录账号：{{ authStore.user?.phone || authStore.user?.nickname || authStore.userId }}</p>
            </div>
          </template>
        </template>
      </NSpin>
    </NCard>
  </div>
</template>

<style scoped>
.invite-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px 16px;
  background: var(--solo-bg-page);
}

.invite-card {
  width: 100%;
  max-width: 440px;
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

.invite-title {
  margin: 0;
  font-size: 20px;
  font-weight: 700;
  color: var(--solo-text-primary);
}

.invite-subtitle {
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

.phone-hint {
  margin-top: 8px;
  font-size: 12.5px;
  color: var(--solo-primary);
}

.action-area {
  margin-top: 20px;
}

.login-tip {
  margin: 10px 0 0;
  text-align: center;
  font-size: 12px;
  color: var(--solo-text-muted);
}
</style>
