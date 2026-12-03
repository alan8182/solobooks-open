<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NAlert, NButton, NSpace, NTag, useMessage } from 'naive-ui'
import { SoloDrawer } from '@/components/ui'
import FileDropzone from '@/components/business/FileDropzone.vue'
import { readWorkbookFromFile } from '@/utils/workbookFile'
import {
  EMPLOYEE_IMPORT_MAX_ROWS,
  downloadEmployeeImportTemplate,
  parseEmployeeSheet,
} from '@/utils/employeeImport'
import {
  importEmployees,
  parseEmployeeImport,
  type EmployeeImportPreview,
  type EmployeeImportResult,
  type EmployeeImportRow,
  type EmployeeImportStatus,
} from '@/api/salary'

const props = defineProps<{ show: boolean }>()
const emit = defineEmits<{
  (e: 'update:show', value: boolean): void
  (e: 'imported'): void
}>()

const message = useMessage()
const step = ref<'upload' | 'preview' | 'done'>('upload')
const loading = ref(false)
const importing = ref(false)
const fileName = ref('')
const rows = ref<EmployeeImportRow[]>([])
const preview = ref<EmployeeImportPreview | null>(null)
const result = ref<EmployeeImportResult | null>(null)

const statusMeta: Record<EmployeeImportStatus, { label: string; type: 'default' | 'info' | 'success' | 'warning' | 'error' }> = {
  new: { label: '新增', type: 'success' },
  imported: { label: '已导入', type: 'success' },
  duplicate: { label: '跳过重复', type: 'warning' },
  error: { label: '错误', type: 'error' },
}

const previewSummary = computed(() => {
  const p = preview.value
  if (!p) return ''
  return `共 ${p.total} 行：新增 ${p.valid_count}，跳过重复 ${p.duplicate_count}，错误 ${p.error_count}`
})

const resultSummary = computed(() => {
  const r = result.value
  if (!r) return ''
  return `成功导入 ${r.imported} 人，跳过重复 ${r.duplicate_count} 行，错误 ${r.error_count} 行`
})

function reset() {
  step.value = 'upload'
  loading.value = false
  importing.value = false
  fileName.value = ''
  rows.value = []
  preview.value = null
  result.value = null
}

watch(() => props.show, (visible) => {
  if (visible) reset()
})

function close() {
  emit('update:show', false)
}

function errorText(error: any, fallback: string): string {
  return error?.response?.data?.detail || error?.message || fallback
}

async function handleFile(file: File) {
  loading.value = true
  try {
    const workbook = await readWorkbookFromFile(file)
    const sheet = workbook.Sheets[workbook.SheetNames[0]]
    if (!sheet) throw new Error('Excel 中没有可读取的工作表')
    const parsed = parseEmployeeSheet(sheet)
    if (parsed.missingRequired.length) {
      throw new Error(`模板缺少必填列：${parsed.missingRequired.join('、')}`)
    }
    const data = await parseEmployeeImport(parsed.rows)
    rows.value = parsed.rows
    preview.value = data
    fileName.value = file.name
    step.value = 'preview'
  } catch (error: any) {
    message.error(errorText(error, '解析 Excel 失败'))
  } finally {
    loading.value = false
  }
}

async function confirmImport() {
  if (!preview.value || preview.value.valid_count === 0) return
  importing.value = true
  try {
    const res = await importEmployees(rows.value)
    result.value = res
    step.value = 'done'
    message.success(`成功导入 ${res.imported} 人`)
    emit('imported')
  } catch (error: any) {
    message.error(errorText(error, '导入员工失败'))
  } finally {
    importing.value = false
  }
}
</script>

<template>
  <SoloDrawer
    :show="show"
    title="批量导入员工"
    :width="820"
    @update:show="(value: boolean) => emit('update:show', value)"
  >
    <div v-if="step === 'upload'" class="import-upload">
      <div class="import-intro">
        <h4>按模板整理员工信息</h4>
        <p>先下载模板填写，再上传。重复员工会自动跳过，已有档案不会被覆盖。</p>
        <NSpace>
          <NButton size="small" secondary @click="downloadEmployeeImportTemplate">
            <template #icon><i class="ri-download-2-line" /></template>
            下载导入模板
          </NButton>
        </NSpace>
      </div>

      <FileDropzone
        accept=".xlsx,.xls"
        title="上传员工花名册 Excel"
        subtitle="支持 .xlsx / .xls；表头需保留「姓名」「部门」两列"
        :loading="loading"
        @file="handleFile"
        @error="(msg: string) => message.error(msg)"
      />

      <ul class="import-rules">
        <li>姓名、部门必填；部门不存在时会自动加入部门设置。</li>
        <li>公积金缴费基数留空 = 跟随社保缴费基数，填 0 = 不缴公积金。</li>
        <li>身份证号、银行卡号选填；身份证号会用于判重。</li>
        <li>单次最多 {{ EMPLOYEE_IMPORT_MAX_ROWS }} 行。</li>
      </ul>
    </div>

    <div v-else-if="step === 'preview' && preview" class="import-preview">
      <div class="preview-head">
        <div>
          <strong>{{ fileName }}</strong>
          <p>{{ previewSummary }}</p>
        </div>
      </div>

      <NAlert v-if="preview.new_departments.length" type="info" :bordered="false" class="preview-alert">
        将新增部门：{{ preview.new_departments.join('、') }}
      </NAlert>
      <NAlert v-if="preview.archived_matches" type="warning" :bordered="false" class="preview-alert">
        有 {{ preview.archived_matches }} 行与已离职员工同名/同身份证，将按新员工建档。
      </NAlert>
      <NAlert v-if="preview.owner_count" type="info" :bordered="false" class="preview-alert">
        有 {{ preview.owner_count }} 行标记为老板，导入后会同步补建同名股东档案（如缺失）。
      </NAlert>

      <div class="preview-table-wrap">
        <table class="preview-table">
          <thead>
            <tr>
              <th style="width: 56px">行号</th>
              <th>姓名</th>
              <th>部门</th>
              <th style="width: 90px">状态</th>
              <th>说明</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in preview.rows" :key="row.row">
              <td>{{ row.row }}</td>
              <td>{{ row.name || '—' }}</td>
              <td>{{ row.department || '—' }}</td>
              <td>
                <NTag size="small" :bordered="false" :type="statusMeta[row.status].type">
                  {{ statusMeta[row.status].label }}
                </NTag>
              </td>
              <td class="reason-cell">
                <span v-if="row.reasons.length" class="reason-error">{{ row.reasons.join('；') }}</span>
                <span v-if="row.warnings.length" class="reason-warning">{{ row.warnings.join('；') }}</span>
                <span v-if="!row.reasons.length && !row.warnings.length">—</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <div v-else-if="step === 'done' && result" class="import-done">
      <div class="done-summary">
        <i class="ri-checkbox-circle-fill done-icon" />
        <div>
          <h4>导入完成</h4>
          <p>{{ resultSummary }}</p>
        </div>
      </div>

      <div v-if="result.rows.some((row) => row.status !== 'imported')" class="preview-table-wrap">
        <table class="preview-table">
          <thead>
            <tr>
              <th style="width: 56px">行号</th>
              <th>姓名</th>
              <th>部门</th>
              <th style="width: 90px">状态</th>
              <th>说明</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in result.rows.filter((item) => item.status !== 'imported')" :key="row.row">
              <td>{{ row.row }}</td>
              <td>{{ row.name || '—' }}</td>
              <td>{{ row.department || '—' }}</td>
              <td>
                <NTag size="small" :bordered="false" :type="statusMeta[row.status].type">
                  {{ statusMeta[row.status].label }}
                </NTag>
              </td>
              <td class="reason-cell">
                <span v-if="row.reasons.length" class="reason-error">{{ row.reasons.join('；') }}</span>
                <span v-if="row.warnings.length" class="reason-warning">{{ row.warnings.join('；') }}</span>
                <span v-if="!row.reasons.length && !row.warnings.length">—</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <template #footer>
      <NSpace justify="end">
        <NButton v-if="step === 'upload'" @click="close">取消</NButton>
        <template v-else-if="step === 'preview'">
          <NButton :disabled="importing" @click="step = 'upload'">重新上传</NButton>
          <NButton
            type="primary"
            :loading="importing"
            :disabled="!preview || preview.valid_count === 0"
            @click="confirmImport"
          >
            确认导入{{ preview ? ` (${preview.valid_count} 人)` : '' }}
          </NButton>
        </template>
        <NButton v-else type="primary" @click="close">完成</NButton>
      </NSpace>
    </template>
  </SoloDrawer>
</template>

<style scoped>
.import-intro h4 {
  margin: 0 0 6px;
  font-size: 15px;
}
.import-intro p {
  margin: 0 0 12px;
  color: var(--solo-text-muted);
  font-size: 13px;
}
.import-rules {
  margin: 16px 0 0;
  padding-left: 18px;
  color: var(--solo-text-muted);
  font-size: 12px;
  line-height: 1.9;
}
.preview-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  margin-bottom: 12px;
}
.preview-head p {
  margin: 4px 0 0;
  color: var(--solo-text-muted);
  font-size: 13px;
}
.preview-alert {
  margin-bottom: 10px;
}
.preview-table-wrap {
  max-height: 52vh;
  overflow: auto;
  border: 1px solid var(--solo-border);
  border-radius: 8px;
}
.preview-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
.preview-table th,
.preview-table td {
  padding: 8px 10px;
  border-bottom: 1px solid var(--solo-border-light);
  text-align: left;
  vertical-align: top;
}
.preview-table th {
  position: sticky;
  top: 0;
  background: var(--solo-bg-soft);
  font-weight: 600;
}
.reason-cell {
  line-height: 1.6;
}
.reason-error {
  display: block;
  color: var(--solo-expense);
}
.reason-warning {
  display: block;
  color: var(--solo-warning);
}
.done-summary {
  display: flex;
  gap: 12px;
  align-items: flex-start;
  margin-bottom: 16px;
}
.done-summary h4 {
  margin: 0 0 4px;
}
.done-summary p {
  margin: 0;
  color: var(--solo-text-muted);
}
.done-icon {
  color: var(--solo-success);
  font-size: 28px;
}
</style>
