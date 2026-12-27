<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { ref, watch } from 'vue'
import { NButton, NForm, NFormItem, NInput, NModal, useMessage } from 'naive-ui'
import { updateProfile } from '@/api/auth'
import { useAuthStore } from '@/stores/auth'

const props = defineProps<{
  show: boolean
  initialNickname?: string
}>()

const emit = defineEmits<{
  'update:show': [value: boolean]
  saved: []
}>()

const message = useMessage()
const authStore = useAuthStore()

const nicknameInput = ref('')
const saving = ref(false)

watch(
  () => props.show,
  (visible) => {
    if (visible) {
      nicknameInput.value = props.initialNickname ?? authStore.user?.nickname ?? ''
    }
  },
  { immediate: true },
)

async function handleSave() {
  const nickname = nicknameInput.value.trim()
  if (nickname.length > 20) {
    message.warning('姓名不能超过 20 个字')
    return
  }
  saving.value = true
  try {
    await updateProfile({ nickname })
    message.success('资料已保存')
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
    title="设置姓名（凭证署名）"
    style="max-width: 400px; border-radius: var(--solo-radius-lg);"
    @update:show="(val) => emit('update:show', val)"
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
      <div class="modal-actions">
        <NButton :disabled="saving" @click="emit('update:show', false)">取消</NButton>
        <NButton type="primary" :loading="saving" @click="handleSave">保存</NButton>
      </div>
    </template>
  </NModal>
</template>

<style scoped>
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
.modal-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
</style>
