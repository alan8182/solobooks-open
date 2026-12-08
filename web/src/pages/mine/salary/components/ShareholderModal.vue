<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  NButton, NForm, NFormItem, NInput, NInputNumber, NModal, NSelect, NSpace, NSwitch, useMessage,
} from 'naive-ui'
import { addShareholder, updateShareholder } from '@/api/shareholders'
import type { Shareholder, ShareholderInput } from '@/api/shareholders'
import { useAuthStore } from '@/stores/auth'
import { getEntityTerms } from '@/utils/entityTerms'

const props = defineProps<{
  show: boolean
  shareholder?: Shareholder | null
  employeeNames?: string[]
}>()

const emit = defineEmits<{
  (e: 'update:show', val: boolean): void
  (e: 'saved'): void
}>()

const message = useMessage()
const authStore = useAuthStore()
const ownerLabel = computed(() => getEntityTerms(authStore.currentCompany?.type).ownerRole)
const saving = ref(false)

const form = ref({
  name: '',
  entityType: 'natural' as 'natural' | 'corporate',
  subscribedCapital: null as number | null,
  capitalRatio: '',
  taxId: '',
  isController: false,
  note: '',
  syncEmployeeOwner: false,
})

watch(
  () => props.show,
  (visible) => {
    if (!visible) return
    if (props.shareholder) {
      form.value = {
        name: props.shareholder.name || '',
        entityType: props.shareholder.entityType || 'natural',
        subscribedCapital: props.shareholder.subscribedCapital
          ? Number(props.shareholder.subscribedCapital)
          : null,
        capitalRatio: props.shareholder.capitalRatio || '',
        taxId: props.shareholder.taxId || '',
        isController: Boolean(props.shareholder.isController),
        note: props.shareholder.note || '',
        syncEmployeeOwner: false,
      }
    } else {
      form.value = {
        name: '',
        entityType: 'natural',
        subscribedCapital: null,
        capitalRatio: '',
        taxId: '',
        isController: false,
        note: '',
        syncEmployeeOwner: false,
      }
    }
  },
)

const entityOptions = [
  { label: '自然人', value: 'natural' },
  { label: '法人（企业股东）', value: 'corporate' },
]

// 员工档案里已有同名在职员工时才提示可同步
const canSyncEmployee = computed(() =>
  (props.employeeNames || []).includes(form.value.name.trim()),
)

async function handleSave() {
  const name = form.value.name.trim()
  if (!name) {
    message.warning(`请填写${ownerLabel.value}姓名`)
    return
  }
  saving.value = true
  try {
    const payload: ShareholderInput = {
      name,
      entityType: form.value.entityType,
      subscribedCapital: form.value.subscribedCapital === null ? null : String(form.value.subscribedCapital),
      capitalRatio: form.value.capitalRatio.trim(),
      taxId: form.value.taxId.trim(),
      isController: form.value.isController,
      note: form.value.note.trim(),
      syncEmployeeOwner: form.value.syncEmployeeOwner,
    }
    const saved = props.shareholder
      ? await updateShareholder(props.shareholder.id!, payload)
      : await addShareholder(payload)
    if (payload.syncEmployeeOwner) {
      message.success(
        (saved as any).employeeOwnerSynced
          ? `${ownerLabel.value}已保存，已同步员工档案的「是否是老板」`
          : `${ownerLabel.value}已保存；员工档案里没有同名在职员工，未同步税务标记`,
      )
    } else {
      message.success(`${ownerLabel.value}已保存`)
    }
    emit('update:show', false)
    emit('saved')
  } catch (err: any) {
    message.error(err?.response?.data?.detail?.message || err?.response?.data?.detail || '保存失败')
  } finally {
    saving.value = false
  }
}

// 测试接缝：表单状态与保存动作（页面侧只依赖 v-model:show 与 saved 事件）
defineExpose({ form, handleSave })
</script>

<template>
  <NModal
    :show="show"
    preset="card"
    class="shareholder-modal"
    style="width: 480px; max-width: 96vw;"
    :title="ownerLabel"
    :mask-closable="!saving"
    @update:show="(val: boolean) => emit('update:show', val)"
  >
    <NForm label-placement="top" :show-feedback="false">
      <div class="sh-form-grid">
        <NFormItem :label="`${ownerLabel}姓名`">
          <NInput v-model:value="form.name" placeholder="个人姓名或法人名称" maxlength="50" />
        </NFormItem>
        <NFormItem :label="`${ownerLabel}类型`">
          <NSelect v-model:value="form.entityType" :options="entityOptions" />
        </NFormItem>
        <NFormItem label="认缴出资（元）">
          <NInputNumber v-model:value="form.subscribedCapital" :min="0" :show-button="false" placeholder="选填" clearable />
        </NFormItem>
        <NFormItem label="出资比例">
          <NInput v-model:value="form.capitalRatio" placeholder="如 60%（选填）" maxlength="16" />
        </NFormItem>
        <NFormItem label="证件号 / 统一信用代码">
          <NInput v-model:value="form.taxId" placeholder="选填" maxlength="40" />
        </NFormItem>
      </div>

      <NFormItem label="是否是老板（经营者）">
        <div class="sh-switch-row">
          <NSwitch v-model:value="form.isController" size="small" />
          <span class="sh-switch-hint">
            用于识别「还给老板的垫付款」。系统只认一位老板，勾选后会取消其他人的老板标记。
          </span>
        </div>
      </NFormItem>

      <NFormItem v-if="canSyncEmployee" label="同步到员工档案">
        <div class="sh-switch-row">
          <NSwitch v-model:value="form.syncEmployeeOwner" size="small" />
          <span class="sh-switch-hint">
            勾选后把「是否是老板」写入同名员工的税务标记（仅影响业主工资调增，不影响垫付往来）。
          </span>
        </div>
      </NFormItem>

      <NFormItem label="备注">
        <NInput v-model:value="form.note" type="textarea" placeholder="选填" :autosize="{ minRows: 2, maxRows: 4 }" maxlength="200" />
      </NFormItem>
    </NForm>

    <template #footer>
      <NSpace justify="end">
        <NButton @click="emit('update:show', false)">取消</NButton>
        <NButton type="primary" :loading="saving" @click="handleSave">保存</NButton>
      </NSpace>
    </template>
  </NModal>
</template>

<style scoped>
.sh-form-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 0 12px;
}
.sh-switch-row {
  display: flex;
  align-items: flex-start;
  gap: 8px;
}
.sh-switch-hint {
  font-size: 12px;
  color: var(--solo-text-muted, #8a94a3);
  line-height: 1.5;
}
h3 {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
}
</style>
