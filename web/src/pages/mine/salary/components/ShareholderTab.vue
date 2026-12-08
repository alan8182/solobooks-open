<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { NButton, NTag, useMessage } from 'naive-ui'
import {
  deactivateShareholder, getShareholders, importShareholderOwners, type Shareholder,
} from '@/api/shareholders'
import { SoloEmpty } from '@/components/ui'
import { useDeleteConfirm } from '@/composables/useDeleteConfirm'
import { useAuthStore } from '@/stores/auth'
import { getEntityTerms } from '@/utils/entityTerms'
import ShareholderModal from './ShareholderModal.vue'

const props = defineProps<{
  employeeNames?: string[]
}>()

const emit = defineEmits<{
  (e: 'changed'): void
}>()

const message = useMessage()
const { confirmDelete } = useDeleteConfirm()
const authStore = useAuthStore()
const entityTerms = computed(() => getEntityTerms(authStore.currentCompany?.type))
const ownerLabel = computed(() => entityTerms.value.ownerRole)

const loading = ref(false)
const shareholders = ref<Shareholder[]>([])
const showModal = ref(false)
const editing = ref<Shareholder | null>(null)

const controllerName = computed(
  () => shareholders.value.find((row) => row.isController)?.name || '',
)
const ratioTotal = computed(() =>
  shareholders.value.reduce((sum, row) => {
    const raw = String(row.capitalRatio || '').replace('%', '').trim()
    const num = Number(raw)
    return Number.isFinite(num) ? sum + num : sum
  }, 0),
)

async function load() {
  loading.value = true
  try {
    const res = await getShareholders()
    shareholders.value = res.items || []
  } catch (err: any) {
    message.error(err?.response?.data?.detail?.message || '加载股东列表失败')
  } finally {
    loading.value = false
  }
}

function openAdd() {
  editing.value = null
  showModal.value = true
}

function openEdit(row: Shareholder) {
  editing.value = row
  showModal.value = true
}

const importing = ref(false)

async function handleImportOwners() {
  importing.value = true
  try {
    const res = await importShareholderOwners()
    if (res.created.length) {
      message.success(`已从员工档案导入老板：${res.created.join('、')}`)
    } else if (res.total > 0) {
      message.info('员工档案里的老板都已在股东列表中，无需重复导入')
    } else {
      message.warning('员工档案里还没有勾选「是否是老板」的在职员工')
    }
    await load()
    emit('changed')
  } catch (err: any) {
    message.error(err?.response?.data?.detail?.message || '导入失败')
  } finally {
    importing.value = false
  }
}

function onSaved() {
  load()
  emit('changed')
}

function handleDeactivate(row: Shareholder) {
  if (!row.id) return
  confirmDelete({
    title: `停用${ownerLabel.value}`,
    content: `确定停用${ownerLabel.value}「${row.name}」吗？停用后不再出现在录账下拉里，历史凭证不受影响。`,
    positiveText: '确认停用',
    onConfirm: async () => {
      try {
        await deactivateShareholder(row.id!)
        message.success(`${ownerLabel.value}「${row.name}」已停用`)
        onSaved()
      } catch (err: any) {
        message.error(err?.response?.data?.detail?.message || '停用失败')
      }
    },
  })
}

onMounted(load)
defineExpose({ reload: load })
</script>

<template>
  <div class="shareholder-tab">
    <div v-if="shareholders.length > 0" class="sh-summary">
      <div class="summary-item">
        <span class="summary-label">{{ ownerLabel }}</span>
        <strong class="summary-val">{{ shareholders.length }} 位</strong>
      </div>
      <div class="summary-divider" />
      <div class="summary-item">
        <span class="summary-label">老板（经营者）</span>
        <strong class="summary-val">{{ controllerName || '未指定' }}</strong>
      </div>
      <div class="summary-divider" />
      <div class="summary-item">
        <span class="summary-label">出资比例合计</span>
        <strong class="summary-val" :class="{ 'is-warn': ratioTotal > 0 && ratioTotal !== 100 }">
          {{ ratioTotal }}%
        </strong>
      </div>
    </div>

    <div class="sh-toolbar">
      <span class="sh-toolbar-hint">
        {{ entityTerms.ownerAdvance }}往来、{{ entityTerms.paidInCapital }}辅助核算都以这里为准；「是否是老板」用于识别还给老板的垫付款。
      </span>
      <div class="sh-toolbar-actions">
        <NButton size="small" secondary :loading="importing" @click="handleImportOwners">
          <template #icon><i class="ri-user-shared-line" /></template>
          从员工档案导入业主
        </NButton>
        <NButton size="small" type="primary" @click="openAdd">
          <template #icon><i class="ri-add-line" /></template>
          新增{{ ownerLabel }}
        </NButton>
      </div>
    </div>

    <div v-if="shareholders.length === 0 && !loading" class="sh-empty">
      <SoloEmpty
        :title="`还没有${entityTerms.ownerTitle}`"
        :description="`录入${ownerLabel}后，归还${ownerLabel}垫付款时会自动建议冲减本人往来，不再需要手工辨认。`"
      />
    </div>

    <div v-else class="sh-list">
      <div v-for="row in shareholders" :key="row.id" class="sh-row">
        <div class="sh-cell-name">
          <span class="sh-name">{{ row.name }}</span>
          <NTag v-if="row.isController" size="small" type="primary" :bordered="false">老板</NTag>
          <NTag v-if="row.entityType === 'corporate'" size="small" :bordered="false">法人股东</NTag>
        </div>
        <div class="sh-cell-meta">
          <span>认缴 {{ row.subscribedCapital ? `¥${row.subscribedCapital}` : '—' }}</span>
          <span>比例 {{ row.capitalRatio || '—' }}</span>
          <span v-if="row.taxId" class="sh-tax">{{ row.taxId }}</span>
        </div>
        <div class="sh-cell-note">{{ row.note || '' }}</div>
        <div class="sh-cell-action">
          <NButton size="tiny" quaternary @click="openEdit(row)">编辑</NButton>
          <NButton size="tiny" quaternary @click="handleDeactivate(row)">停用</NButton>
        </div>
      </div>
    </div>

    <ShareholderModal
      v-model:show="showModal"
      :shareholder="editing"
      :employee-names="props.employeeNames"
      @saved="onSaved"
    />
  </div>
</template>

<style scoped>
.shareholder-tab {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.sh-summary {
  display: flex;
  align-items: center;
  gap: 16px;
  padding: 12px 16px;
  background: var(--solo-surface, #fff);
  border: 1px solid var(--solo-border, #e8ecf3);
  border-radius: 10px;
}
.summary-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.summary-label {
  font-size: 12px;
  color: var(--solo-text-muted, #8a94a3);
}
.summary-val {
  font-size: 15px;
}
.summary-val.is-warn {
  color: var(--solo-warning);
}
.summary-divider {
  width: 1px;
  height: 28px;
  background: var(--solo-border, #e8ecf3);
}
.sh-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.sh-toolbar-actions {
  display: flex;
  gap: 8px;
  flex-shrink: 0;
}
.sh-toolbar-hint {
  font-size: 12px;
  color: var(--solo-text-muted, #8a94a3);
}
.sh-empty {
  padding: 32px 0;
}
.sh-list {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--solo-border, #e8ecf3);
  border-radius: 10px;
  overflow: hidden;
}
.sh-row {
  display: grid;
  grid-template-columns: minmax(160px, 1.2fr) minmax(220px, 2fr) minmax(120px, 1.4fr) auto;
  align-items: center;
  gap: 12px;
  padding: 10px 16px;
  background: var(--solo-surface, #fff);
  border-bottom: 1px solid var(--solo-border, #e8ecf3);
}
.sh-row:last-child {
  border-bottom: none;
}
.sh-cell-name {
  display: flex;
  align-items: center;
  gap: 6px;
}
.sh-name {
  font-weight: 600;
}
.sh-cell-meta {
  display: flex;
  gap: 14px;
  font-size: 12px;
  color: var(--solo-text-muted, #8a94a3);
}
.sh-cell-note {
  font-size: 12px;
  color: var(--solo-text-muted, #8a94a3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.sh-cell-action {
  display: flex;
  gap: 4px;
}
</style>
