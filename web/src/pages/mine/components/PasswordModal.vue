<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { ref, watch } from 'vue'
import { NButton, NForm, NFormItem, NInput, NModal, useMessage } from 'naive-ui'
import { setPassword } from '@/api/auth'
import { useAuthStore } from '@/stores/auth'

const props = defineProps<{
  show: boolean
  hasPassword: boolean
}>()

const emit = defineEmits<{
  'update:show': [value: boolean]
  saved: []
}>()

const message = useMessage()
const authStore = useAuthStore()

const pwdOld = ref('')
const pwdNew = ref('')
const pwdConfirm = ref('')
const saving = ref(false)

watch(
  () => props.show,
  (visible) => {
    if (visible) {
      pwdOld.value = ''
      pwdNew.value = ''
      pwdConfirm.value = ''
    }
  },
)

async function handleSave() {
  if (props.hasPassword && !pwdOld.value) {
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
  saving.value = true
  try {
    await setPassword({
      old_password: props.hasPassword ? pwdOld.value : undefined,
      new_password: pwdNew.value,
    })
    message.success(props.hasPassword ? '密码已修改' : '密码已设置')
    await authStore.fetchProfile()
    emit('update:show', false)
    emit('saved')
  } catch (err: unknown) {
    const resp = err as { response?: { data?: { detail?: string } } }
    message.error(resp?.response?.data?.detail || '保存失败，请重试')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <NModal
    :show="show"
    preset="card"
    :title="hasPassword ? '修改密码' : '设置密码'"
    style="max-width: 420px; border-radius: var(--solo-radius-lg);"
    @update:show="(val) => emit('update:show', val)"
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
      <div class="modal-actions">
        <NButton :disabled="saving" @click="emit('update:show', false)">取消</NButton>
        <NButton type="primary" :loading="saving" @click="handleSave">保存</NButton>
      </div>
    </template>
  </NModal>
</template>

<style scoped>
.input-icon {
  font-size: 16px;
  color: var(--solo-text-muted);
}
.modal-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
</style>
