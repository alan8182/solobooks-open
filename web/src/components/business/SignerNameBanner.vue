<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, ref } from 'vue'
import { NButton, NInput, useMessage } from 'naive-ui'
import { useAuthStore } from '@/stores/auth'
import { updateProfile } from '@/api/auth'

const emit = defineEmits<{
  saved: [name: string]
}>()

const authStore = useAuthStore()
const message = useMessage()

const dismissed = ref(false)
const editing = ref(false)
const saving = ref(false)
const nameInput = ref('')

const visible = computed(
  () => Boolean(authStore.user) && !String(authStore.user?.nickname || '').trim() && !dismissed.value,
)

function startEdit() {
  nameInput.value = String(authStore.user?.nickname || '').trim()
  editing.value = true
}

async function save() {
  const trimmed = nameInput.value.trim()
  if (!trimmed) {
    message.warning('请输入姓名')
    return
  }
  if (trimmed.length > 20) {
    message.warning('姓名不能超过 20 个字')
    return
  }
  saving.value = true
  try {
    await updateProfile({ nickname: trimmed })
    await authStore.fetchProfile()
    message.success('姓名已保存，凭证署名已同步更新')
    editing.value = false
    emit('saved', trimmed)
  } catch (err: unknown) {
    const resp = err as { response?: { data?: { detail?: string } } }
    message.error(resp?.response?.data?.detail || '保存失败，请重试')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <div v-if="visible" class="signer-name-banner no-print">
    <template v-if="!editing">
      <div class="banner-info">
        <i class="ri-edit-box-line banner-icon" />
        <span>你尚未设置姓名，记账凭证底栏的制单/记账署名将显示为手机号。</span>
      </div>
      <div class="banner-actions">
        <NButton type="primary" secondary size="small" @click="startEdit">
          去补充姓名
        </NButton>
        <NButton quaternary size="small" @click="dismissed = true">
          暂不提醒
        </NButton>
      </div>
    </template>

    <template v-else>
      <div class="banner-edit-row">
        <NInput
          v-model:value="nameInput"
          size="small"
          maxlength="20"
          placeholder="填真实姓名，如：张明、杨会计"
          class="banner-input"
          @keyup.enter="save"
        />
        <div class="banner-actions">
          <NButton type="primary" size="small" :loading="saving" @click="save">
            保存
          </NButton>
          <NButton size="small" :disabled="saving" @click="editing = false">
            取消
          </NButton>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.signer-name-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 12px;
  padding: 10px 14px;
  margin-bottom: 12px;
  background: var(--solo-bg-soft);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-md, 8px);
  font-size: 13px;
  color: var(--solo-text-secondary);
}

.banner-info {
  display: flex;
  align-items: center;
  gap: 8px;
}

.banner-icon {
  color: var(--solo-primary);
  font-size: 15px;
  flex-shrink: 0;
}

.banner-edit-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  width: 100%;
}

.banner-input {
  flex: 1 1 220px;
  max-width: 320px;
}

.banner-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}
</style>
