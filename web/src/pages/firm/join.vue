<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { NAlert, NButton, NCard, NFormItem, NInput, NSpin, NTag, useMessage } from 'naive-ui'
import { useAuthStore } from '@/stores/auth'
import { useFirmStore } from '@/stores/firm'
import {
  joinFirmByInviteToken,
  previewTeamInviteToken,
  type TeamInvitePreviewResponse,
} from '@/api/firm'

const route = useRoute()
const router = useRouter()
const message = useMessage()
const authStore = useAuthStore()
const firmStore = useFirmStore()

const token = computed(() => String(route.params.token || '').trim())
const loading = ref(true)
const joining = ref(false)
const preview = ref<TeamInvitePreviewResponse | null>(null)
const displayName = ref('')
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
    errorMsg.value = '团队邀请链接无效'
    loading.value = false
    return
  }
  loading.value = true
  errorMsg.value = ''
  try {
    preview.value = await previewTeamInviteToken(token.value)
    if (authStore.isAuthenticated && !authStore.user) {
      await authStore.fetchProfile().catch(() => {})
    }
    displayName.value = authStore.user?.nickname || ''
  } catch (err) {
    errorMsg.value = apiDetail(err, '团队邀请链接不存在或已过期，请联系机构主管重新获取')
  } finally {
    loading.value = false
  }
}

onMounted(loadPreview)

function goLogin() {
  const redirect = `/firm/join/${encodeURIComponent(token.value)}`
  router.push({
    path: '/login',
    query: { redirect },
  })
}

async function handleJoin() {
  if (!token.value) return
  joining.value = true
  try {
    const resp = await joinFirmByInviteToken({
      token: token.value,
      displayName: displayName.value.trim(),
    })
    await firmStore.ensureLoaded(true)
    message.success(
      resp.alreadyMember
        ? `您已在「${resp.firm.name}」团队中，正在进入财税工作台`
        : `已加入「${resp.firm.name}」，正在进入财税工作台`,
    )
    await router.replace('/firm')
  } catch (err) {
    message.error(apiDetail(err, '加入团队失败，请联系机构主管'))
  } finally {
    joining.value = false
  }
}
</script>

<template>
  <div class="join-page">
    <NCard class="join-card" :bordered="false">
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
          <h2 class="join-title">加入「{{ preview.firmName }}」</h2>
          <p class="join-subtitle">
            受邀成为财税团队
            <NTag size="small" type="info" :bordered="false">主办会计</NTag>
          </p>

          <div class="info-box">
            <div class="info-box-title">加入后您可以</div>
            <div class="info-box-desc">
              在「财税工作台」集中查看主管分配给您的客户月结进度，一键进入客户账套复核调账、完成关账或退回补充。
            </div>
          </div>

          <div v-if="!authStore.isAuthenticated" class="action-area">
            <NButton type="primary" size="large" block @click="goLogin">
              登录 / 注册并加入团队
            </NButton>
            <p class="login-tip">首次使用手机号登录注册后，将自动返回本页确认加入。</p>
          </div>
          <div v-else class="action-area">
            <NFormItem label="您在团队内的姓名 / 称呼（选填）" style="margin-bottom: 12px;">
              <NInput v-model:value="displayName" placeholder="例如：李主办" maxlength="40" />
            </NFormItem>
            <NButton type="primary" size="large" block :loading="joining" @click="handleJoin">
              确认加入财税团队
            </NButton>
            <p class="login-tip">
              当前登录账号：{{ authStore.user?.phone || authStore.user?.nickname || authStore.userId }}
            </p>
          </div>
        </template>
      </NSpin>
    </NCard>
  </div>
</template>

<style scoped>
.join-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px 16px;
  background: var(--solo-bg-page);
}
.join-card {
  width: 100%;
  max-width: 460px;
  border-radius: 12px;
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
.join-title {
  margin: 0;
  font-size: 20px;
  font-weight: 700;
  color: var(--solo-text-primary);
}
.join-subtitle {
  margin: 8px 0 16px;
  font-size: 14px;
  color: var(--solo-text-secondary);
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.info-box {
  padding: 12px 14px;
  border-radius: 8px;
  border: 1px solid var(--solo-border);
  background: var(--solo-bg-soft);
}
.info-box-title {
  font-size: 12px;
  font-weight: 600;
  color: var(--solo-text-muted);
}
.info-box-desc {
  margin-top: 4px;
  font-size: 13px;
  color: var(--solo-text-primary);
  line-height: 1.6;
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
