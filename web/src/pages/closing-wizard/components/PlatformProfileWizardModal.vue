<!--
  Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
  Licensed under the SoloBooks License v2.0.
-->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  NAlert,
  NButton,
  NCollapse,
  NCollapseItem,
  NDataTable,
  NEmpty,
  NForm,
  NFormItem,
  NInput,
  NModal,
  NPopconfirm,
  NSpace,
  NStatistic,
  NTabPane,
  NTabs,
  NTag,
  useMessage,
  type DataTableColumns,
} from 'naive-ui'
import {
  deletePlatformBillProfile,
  fetchPlatformBillProfiles,
  generatePlatformBillProfile,
  savePlatformBillProfile,
  testPlatformBillProfile,
  type PlatformBillProfileDryRunResult,
  type PlatformBillProfileItem,
} from '@/api/platform-bill'
import { accountingErrorText } from '@/utils/errors'

const props = defineProps<{
  show: boolean
  initialFile?: File | null
  initialTab?: 'wizard' | 'manage'
}>()

const emit = defineEmits<{
  (e: 'update:show', value: boolean): void
  (e: 'saved', payload: { profileKey: string; label: string; file: File | null }): void
  (e: 'deleted', profileKey: string): void
}>()

const message = useMessage()

const activeTab = ref<'wizard' | 'manage'>('wizard')
const currentFile = ref<File | null>(null)
const fileInputRef = ref<HTMLInputElement | null>(null)
const hintLabel = ref('')
const bankKeywordsInput = ref('')

const generating = ref(false)
const testing = ref(false)
const saving = ref(false)
const errorText = ref('')

const draftProfile = ref<Record<string, any> | null>(null)
const editLabel = ref('')
const editBankKeywords = ref('')
const profileJsonText = ref('')
const dryRun = ref<PlatformBillProfileDryRunResult | null>(null)

const loadingProfiles = ref(false)
const builtinProfiles = ref<PlatformBillProfileItem[]>([])
const customProfiles = ref<PlatformBillProfileItem[]>([])

const canSave = computed(() => {
  return Boolean(
    draftProfile.value &&
      dryRun.value &&
      dryRun.value.ok &&
      (dryRun.value.totalRows > 0 || dryRun.value.errors.length === 0),
  )
})

const previewColumns: DataTableColumns<PlatformBillProfileDryRunResult['sampleRows'][number]> = [
  { title: '时间', key: 'occurred_at', width: 145, ellipsis: { tooltip: true } },
  {
    title: '类型',
    key: 'kind',
    width: 72,
    render: (row) => {
      if (row.kind === 'refund') return '退款'
      if (row.kind === 'sale') return '销售'
      if (row.kind === 'void') return '忽略'
      return '未知'
    },
  },
  { title: '订单号', key: 'order_no', width: 150, ellipsis: { tooltip: true } },
  { title: '交易额', key: 'gross_amount', width: 92, align: 'right' },
  { title: '手续费', key: 'fee_amount', width: 84, align: 'right' },
  { title: '净额', key: 'net_amount', width: 92, align: 'right' },
  { title: '状态原文', key: 'status_raw', width: 90, ellipsis: { tooltip: true } },
]

watch(
  () => props.show,
  (visible) => {
    if (!visible) return
    errorText.value = ''
    activeTab.value = props.initialTab || (props.initialFile ? 'wizard' : 'manage')
    if (props.initialFile) {
      currentFile.value = props.initialFile
      draftProfile.value = null
      dryRun.value = null
      profileJsonText.value = ''
      editLabel.value = ''
      editBankKeywords.value = ''
      hintLabel.value = ''
      bankKeywordsInput.value = ''
    }
    void loadProfiles()
  },
)

async function loadProfiles() {
  loadingProfiles.value = true
  try {
    const res = await fetchPlatformBillProfiles()
    builtinProfiles.value = res.builtin || []
    customProfiles.value = res.custom || []
  } catch (e) {
    message.error(accountingErrorText(e, '加载平台模板列表失败'))
  } finally {
    loadingProfiles.value = false
  }
}

function triggerFilePick() {
  fileInputRef.value?.click()
}

function onFileChange(evt: Event) {
  const input = evt.target as HTMLInputElement
  const picked = input.files?.[0] || null
  if (picked) {
    currentFile.value = picked
    errorText.value = ''
  }
  input.value = ''
}

function syncDraftToForm(profile: Record<string, any>) {
  draftProfile.value = profile
  editLabel.value = String(profile.label || '')
  const keywords: string[] = Array.isArray(profile.reconciliation?.bank_keywords)
    ? profile.reconciliation.bank_keywords
    : []
  editBankKeywords.value = keywords.join(', ')
  profileJsonText.value = JSON.stringify(profile, null, 2)
}

function parseKeywords(raw: string): string[] {
  return raw
    .replace(/，/g, ',')
    .replace(/\n/g, ',')
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean)
}

function buildUpdatedProfile(): Record<string, any> | null {
  let parsed: Record<string, any>
  try {
    parsed = JSON.parse(profileJsonText.value)
  } catch (e) {
    errorText.value = `模板 JSON 格式错误：${e instanceof Error ? e.message : String(e)}`
    return null
  }
  if (editLabel.value.trim()) {
    parsed.label = editLabel.value.trim()
  }
  const kw = parseKeywords(editBankKeywords.value)
  if (kw.length > 0) {
    parsed.reconciliation = {
      ...(parsed.reconciliation || {}),
      bank_keywords: kw,
    }
  }
  return parsed
}

async function handleGenerate() {
  if (!currentFile.value) {
    message.warning('请先选择需要适配的平台账单文件（CSV / Excel）')
    return
  }
  generating.value = true
  errorText.value = ''
  try {
    const res = await generatePlatformBillProfile(currentFile.value, {
      hintLabel: hintLabel.value.trim() || undefined,
      bankKeywords: bankKeywordsInput.value.trim() || undefined,
    })
    syncDraftToForm(res.profile)
    dryRun.value = res.preview
    if (res.preview.ok) {
      message.success(
        `已生成「${res.profile.label || res.profile.key}」模板并试跑 ${res.preview.totalRows} 条记录`,
      )
    } else if (res.preview.error) {
      errorText.value = res.preview.error
    }
  } catch (e) {
    errorText.value = accountingErrorText(e, 'AI 生成平台模板失败，请检查文件是否为标准账单表')
  } finally {
    generating.value = false
  }
}

async function handleRetest() {
  if (!currentFile.value) {
    message.warning('请先选择待测试的账单文件')
    return
  }
  const updated = buildUpdatedProfile()
  if (!updated) return
  testing.value = true
  errorText.value = ''
  try {
    const res = await testPlatformBillProfile(currentFile.value, updated)
    syncDraftToForm(res.profile)
    dryRun.value = res.preview
    if (res.preview.ok) {
      message.success(`重新测试完成：识别 ${res.preview.totalRows} 条记录`)
    } else if (res.preview.error) {
      errorText.value = res.preview.error
    }
  } catch (e) {
    errorText.value = accountingErrorText(e, '模板测试失败，请检查字段映射')
  } finally {
    testing.value = false
  }
}

async function handleSave() {
  const updated = buildUpdatedProfile()
  if (!updated) return
  saving.value = true
  errorText.value = ''
  try {
    const saved = await savePlatformBillProfile(updated)
    message.success(`已保存平台模板「${saved.label}」`)
    await loadProfiles()
    emit('saved', {
      profileKey: saved.profileKey,
      label: saved.label,
      file: currentFile.value,
    })
    emit('update:show', false)
  } catch (e) {
    errorText.value = accountingErrorText(e, '保存模板失败')
  } finally {
    saving.value = false
  }
}

async function handleDeleteCustom(profileKey: string) {
  try {
    await deletePlatformBillProfile(profileKey)
    message.success('已删除自定义模板')
    await loadProfiles()
    emit('deleted', profileKey)
  } catch (e) {
    message.error(accountingErrorText(e, '删除模板失败'))
  }
}
</script>

<template>
  <NModal
    :show="show"
    preset="card"
    title="导入其他平台账单 · AI 自动识别"
    style="width: 820px; max-width: 94vw;"
    :mask-closable="false"
    @update:show="(val) => emit('update:show', val)"
  >
    <NTabs v-model:value="activeTab" type="line" animated>
      <NTabPane name="wizard" tab="识别新平台账单">
        <div style="display: flex; flex-direction: column; gap: 12px;">
          <NAlert type="info" :bordered="false">
            用美团、抖音小店、收钱吧、有赞等其他平台收款？上传一次对账单（CSV / Excel），AI 会自动识别表头含义并试算校验；保存后，以后直接上传同类账单即可自动记账，无需重复配置。
          </NAlert>

          <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap;">
            <input
              ref="fileInputRef"
              type="file"
              accept=".csv,.xlsx,.xls"
              style="display: none;"
              @change="onFileChange"
            />
            <NButton size="small" secondary @click="triggerFilePick">
              {{ currentFile ? '更换账单文件' : '选择账单文件（CSV / Excel）' }}
            </NButton>
            <span v-if="currentFile" style="font-size: 13px; color: var(--n-text-color-2);">
              已选文件：<strong>{{ currentFile.name }}</strong>
            </span>
          </div>

          <NForm label-placement="left" label-width="116" size="small">
            <NFormItem label="平台名称（可选）">
              <NInput
                v-model:value="hintLabel"
                placeholder="如：美团外卖、收钱吧、抖音小店、有赞（留空由 AI 推断）"
              />
            </NFormItem>
            <NFormItem label="银行摘要关键词">
              <NInput
                v-model:value="bankKeywordsInput"
                placeholder="可选，银行回款流水摘要中出现的关键词，逗号分隔（如：美团,三快）"
              />
            </NFormItem>
          </NForm>

          <div>
            <NButton
              type="primary"
              size="small"
              :loading="generating"
              :disabled="!currentFile"
              @click="handleGenerate"
            >
              AI 识别表头并试算预览
            </NButton>
          </div>

          <NAlert v-if="errorText" type="error" :bordered="false">
            {{ errorText }}
          </NAlert>

          <template v-if="draftProfile && dryRun">
            <div
              v-if="dryRun.ok"
              style="display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; padding: 12px; border-radius: 8px; background: var(--n-color-embedded);"
            >
              <NStatistic label="识别记录数" :value="dryRun.totalRows" />
              <NStatistic label="销售总额" :value="`¥${dryRun.totals.sales_amount || '0.00'}`" />
              <NStatistic label="手续费合计" :value="`¥${dryRun.totals.fee_amount || '0.00'}`" />
              <NStatistic label="结算净额" :value="`¥${dryRun.totals.net_amount || '0.00'}`" />
            </div>

            <div v-if="dryRun.ok" style="font-size: 12px; color: var(--n-text-color-3); display: flex; gap: 14px; flex-wrap: wrap;">
              <span>工作表：{{ dryRun.sheetTitle }}（第 {{ dryRun.headerRow }} 行表头）</span>
              <span v-if="dryRun.dateFrom">期间：{{ dryRun.dateFrom }} ~ {{ dryRun.dateTo }}</span>
              <span>销售 {{ dryRun.totals.sale_count || 0 }} 笔 / 退款 {{ dryRun.totals.refund_count || 0 }} 笔</span>
              <span v-if="dryRun.errors.length > 0" style="color: var(--n-error-color);">
                解析异常 {{ dryRun.errors.length }} 行
              </span>
            </div>

            <NForm label-placement="left" label-width="116" size="small">
              <NFormItem label="模板显示名称">
                <NInput v-model:value="editLabel" placeholder="显示在上传与对账列表中的平台名称" />
              </NFormItem>
              <NFormItem label="银行对账关键词">
                <NInput
                  v-model:value="editBankKeywords"
                  placeholder="逗号分隔，用于银行流水自动识别该平台结算回款"
                />
              </NFormItem>
            </NForm>

            <NDataTable
              v-if="dryRun.ok"
              size="small"
              :columns="previewColumns"
              :data="dryRun.sampleRows"
              :bordered="false"
              :max-height="210"
              :scroll-x="680"
            />

            <NAlert v-if="dryRun.errors.length > 0" type="warning" title="部分行解析异常（前 10 条）">
              <ul style="margin: 0; padding-left: 18px; font-size: 12px;">
                <li v-for="err in dryRun.errors.slice(0, 10)" :key="`${err.row}-${err.reason}`">
                  第 {{ err.row }} 行：{{ err.reason }}
                </li>
              </ul>
            </NAlert>

            <NCollapse>
              <NCollapseItem title="高级：查看或微调模板 JSON" name="json">
                <NInput
                  v-model:value="profileJsonText"
                  type="textarea"
                  :autosize="{ minRows: 8, maxRows: 16 }"
                  style="font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px;"
                />
              </NCollapseItem>
            </NCollapse>

            <div style="display: flex; justify-content: flex-end; gap: 8px; margin-top: 4px;">
              <NButton size="small" secondary :loading="testing" @click="handleRetest">
                重新测试解析
              </NButton>
              <NButton
                size="small"
                type="primary"
                :loading="saving"
                :disabled="!canSave"
                @click="handleSave"
              >
                保存并解析当前账单
              </NButton>
            </div>
          </template>
        </div>
      </NTabPane>

      <NTabPane name="manage" tab="已支持的平台">
        <div style="display: flex; flex-direction: column; gap: 16px;">
          <div>
            <div style="font-size: 13px; font-weight: 600; margin-bottom: 8px;">本公司已添加的平台</div>
            <NEmpty
              v-if="!loadingProfiles && customProfiles.length === 0"
              description="暂无自定义平台，可在「识别新平台账单」上传一次账单自动添加"
              size="small"
            />
            <div v-else style="display: flex; flex-direction: column; gap: 8px;">
              <div
                v-for="item in customProfiles"
                :key="item.profileKey"
                style="display: flex; align-items: center; justify-content: space-between; padding: 10px 12px; border: 1px solid var(--n-border-color); border-radius: 8px;"
              >
                <div>
                  <NSpace align="center" :size="8">
                    <strong>{{ item.label }}</strong>
                    <NTag size="small" :bordered="false" type="success">{{ item.profileKey }}</NTag>
                  </NSpace>
                  <div style="font-size: 12px; color: var(--n-text-color-3); margin-top: 4px;">
                    银行对账关键词：{{ (item.profile?.reconciliation?.bank_keywords || []).join('、') || '未配置' }}
                  </div>
                </div>
                <NPopconfirm @positive-click="handleDeleteCustom(item.profileKey)">
                  <template #trigger>
                    <NButton size="tiny" quaternary type="error">删除</NButton>
                  </template>
                  确定删除自定义模板「{{ item.label }}」？不影响已导入的凭证。
                </NPopconfirm>
              </div>
            </div>
          </div>

          <div>
            <div style="font-size: 13px; font-weight: 600; margin-bottom: 8px;">系统默认支持的平台</div>
            <NSpace :size="8" wrap>
              <NTag v-for="item in builtinProfiles" :key="item.profileKey" :bordered="false">
                {{ item.label }}（{{ item.profileKey }}）
              </NTag>
            </NSpace>
          </div>
        </div>
      </NTabPane>
    </NTabs>
  </NModal>
</template>
