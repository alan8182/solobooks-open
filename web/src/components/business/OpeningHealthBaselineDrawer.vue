<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script lang="ts">
export type {
  OpeningHealthBaselineDimension,
  OpeningHealthBaselineItem,
  OpeningHealthBaselinePassedCheck,
  OpeningBaselineAiFinding,
  OpeningBaselineAiReview,
  OpeningHealthBaseline,
} from './OpeningHealthBaselineWorkpaper.vue'
</script>

<script setup lang="ts">
import { computed, ref } from 'vue'
import {
  NButton,
  NDrawer,
  NDrawerContent,
  NTag,
} from 'naive-ui'
import OpeningHealthBaselineWorkpaper, {
  type OpeningHealthBaseline,
} from './OpeningHealthBaselineWorkpaper.vue'
import type { OpeningBaselineExportFormat } from '@/utils/openingView'

const props = withDefaults(
  defineProps<{
    show: boolean
    baseline: OpeningHealthBaseline | null
    isBoss?: boolean
    isPreview?: boolean
    aiLoading?: boolean
    companyName?: string
    voucherNo?: string
  }>(),
  {
    isBoss: false,
    isPreview: false,
    aiLoading: false,
    companyName: '',
    voucherNo: '',
  },
)

const emit = defineEmits<{
  (e: 'update:show', value: boolean): void
  (e: 'exported', format: OpeningBaselineExportFormat): void
}>()

const workpaperCompRef = ref<InstanceType<typeof OpeningHealthBaselineWorkpaper> | null>(null)
const exportingPdf = ref(false)

const visible = computed({
  get: () => props.show,
  set: (val: boolean) => emit('update:show', val),
})

function levelTagType(level: string): 'success' | 'info' | 'warning' | 'error' | 'default' {
  if (level === 'CLEAN_START' || level === 'HEALTHY') return 'success'
  if (level === 'HEALTHY_WITH_FOCUS') return 'info'
  if (level === 'ATTENTION') return 'warning'
  if (level === 'HIGH_ATTENTION') return 'error'
  return 'default'
}

async function handleExportPdf() {
  if (!workpaperCompRef.value || exportingPdf.value) return
  exportingPdf.value = true
  try {
    await workpaperCompRef.value.exportPdf()
  } finally {
    exportingPdf.value = false
  }
}
</script>

<template>
  <NDrawer
    v-model:show="visible"
    :width="660"
    placement="right"
    :trap-focus="false"
    class="baseline-drawer"
  >
    <NDrawerContent closable :native-scrollbar="false">
      <template #header>
        <div class="drawer-header">
          <div class="drawer-header-left">
            <span class="drawer-title">{{ isPreview ? '启用前期初体检（预览）' : '期初健康基线底稿' }}</span>
            <NTag
              v-if="baseline"
              size="small"
              :bordered="false"
              :type="levelTagType(baseline.healthLevel)"
            >
              {{ baseline.levelLabel }}
            </NTag>
            <span v-if="isPreview" class="gen-pill">锁账后自动固化留痕</span>
            <span v-else-if="baseline && baseline.generation > 1" class="gen-pill">
              第 {{ baseline.generation }} 版
            </span>
          </div>
        </div>
      </template>

      <OpeningHealthBaselineWorkpaper
        v-if="baseline"
        ref="workpaperCompRef"
        :baseline="baseline"
        :is-boss="isBoss"
        :is-preview="isPreview"
        :ai-loading="aiLoading"
        :company-name="companyName"
        :voucher-no="voucherNo"
        @exported="emit('exported', $event)"
        @navigate="visible = false"
      />

      <template v-if="baseline" #footer>
        <div class="drawer-lock-footer">
          <span class="drawer-lock-status">支持导出 PDF 底稿留档</span>
          <div class="drawer-footer-actions">
            <NButton
              size="small"
              type="primary"
              :loading="exportingPdf"
              @click="handleExportPdf"
            >
              <template #icon><i class="ri-file-pdf-2-line" /></template>
              导出 PDF
            </NButton>
          </div>
        </div>
      </template>
    </NDrawerContent>
  </NDrawer>
</template>

<style scoped>
.drawer-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
  padding-right: 8px;
}

.drawer-header-left {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.drawer-title {
  font-size: 15px;
  font-weight: 650;
  color: var(--solo-text-primary);
}

.gen-pill {
  font-size: 11px;
  padding: 1px 7px;
  border-radius: var(--solo-radius-pill);
  background: var(--solo-bg-soft);
  color: var(--solo-text-secondary);
}

.drawer-lock-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  width: 100%;
  flex-wrap: wrap;
}

.drawer-footer-actions {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.drawer-lock-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: var(--solo-text-secondary);
}
</style>
