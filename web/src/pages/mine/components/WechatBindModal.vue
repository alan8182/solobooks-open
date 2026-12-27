<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from 'vue'
import { NButton, NModal, NSpin, useMessage } from 'naive-ui'
import { confirmWechatWebBind, getWechatWebBindAuthorizeUrl } from '@/api/auth'
import { useAuthStore } from '@/stores/auth'
import { apiDetail } from '@/utils/phoneAuth'

const props = defineProps<{
  show: boolean
}>()

const emit = defineEmits<{
  'update:show': [value: boolean]
  bound: []
}>()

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

const message = useMessage()
const authStore = useAuthStore()

const qrUrl = ref('')
const qrLoading = ref(false)
const confirming = ref(false)
const errorText = ref('')
const frameRef = ref<HTMLIFrameElement | null>(null)
let bindDone = false

function resolveErrorText(code: string): string {
  return WECHAT_BIND_ERROR_TEXT[code] || '微信绑定失败，请重新扫码'
}

async function mintQr() {
  if (qrLoading.value || confirming.value) return
  qrLoading.value = true
  errorText.value = ''
  try {
    const { url } = await getWechatWebBindAuthorizeUrl()
    if (!url) {
      errorText.value = '微信绑定二维码获取失败，请稍后重试'
      return
    }
    bindDone = false
    qrUrl.value = url
  } catch (err: unknown) {
    errorText.value = apiDetail(err, '微信绑定暂时不可用，请稍后重试')
  } finally {
    qrLoading.value = false
  }
}

async function completeBind() {
  confirming.value = true
  errorText.value = ''
  try {
    await confirmWechatWebBind()
    await authStore.fetchProfile()
    emit('update:show', false)
    emit('bound')
    message.success('微信账号已绑定')
  } catch (err: unknown) {
    errorText.value = apiDetail(err, '绑定失败，请重新扫码')
    qrUrl.value = ''
    bindDone = false
  } finally {
    confirming.value = false
  }
}

function handleMessage(event: MessageEvent) {
  if (event.origin !== window.location.origin) return
  if (!props.show) return
  if (!frameRef.value || event.source !== frameRef.value.contentWindow) return
  const data = event.data as { type?: string; status?: string; code?: string } | null
  if (!data || data.type !== WECHAT_MESSAGE_TYPE) return
  if (data.status === 'ready') {
    if (bindDone) return
    bindDone = true
    void completeBind()
    return
  }
  if (data.status === 'error') {
    errorText.value = resolveErrorText(data.code || 'wechat_error')
    qrUrl.value = ''
  }
}

watch(
  () => props.show,
  (visible) => {
    if (visible) {
      void mintQr()
      return
    }
    qrUrl.value = ''
    errorText.value = ''
    bindDone = false
    confirming.value = false
    qrLoading.value = false
  },
)

onMounted(() => {
  window.addEventListener('message', handleMessage)
})

onUnmounted(() => {
  window.removeEventListener('message', handleMessage)
})
</script>

<template>
  <NModal
    :show="show"
    preset="card"
    title="绑定微信账号"
    style="max-width: 380px; border-radius: var(--solo-radius-lg);"
    @update:show="(val) => emit('update:show', val)"
  >
    <div class="wechat-bind-body">
      <div class="wechat-bind-qr-box">
        <div v-if="errorText" class="wechat-bind-fallback">
          <p class="wechat-bind-error">{{ errorText }}</p>
          <NButton size="small" secondary @click="mintQr">重新出码</NButton>
        </div>
        <iframe
          v-else-if="qrUrl"
          ref="frameRef"
          :src="qrUrl"
          class="wechat-bind-frame"
          title="微信扫码绑定二维码"
          scrolling="no"
        />
        <div v-else class="wechat-bind-fallback">
          <NSpin v-if="qrLoading || confirming" size="small" />
          <p class="wechat-bind-tip">
            {{ confirming ? '正在确认绑定…' : '正在获取二维码…' }}
          </p>
        </div>
      </div>
      <p class="wechat-bind-caption">
        <template v-if="confirming">正在确认绑定…</template>
        <template v-else-if="qrUrl">
          请使用微信扫一扫 · 二维码失效？
          <a href="#" class="wechat-bind-refresh" @click.prevent="mintQr">刷新二维码</a>
        </template>
      </p>
    </div>
  </NModal>
</template>

<style scoped>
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
