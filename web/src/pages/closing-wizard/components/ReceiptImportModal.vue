<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  NAlert,
  NButton,
  NCheckbox,
  NInput,
  NModal,
  NSelect,
  NSpin,
  NTag,
  useMessage,
} from 'naive-ui'
import {
  buildReceiptUploadBatches,
  confirmReceiptImport,
  previewReceiptFiles,
  type ReceiptConfirmItem,
  type ReceiptDocumentKind,
  type ReceiptPreviewItem,
} from '@/api/receiptImport'
import { accountingErrorText } from '@/utils/errors'

const props = defineProps<{
  show: boolean
}>()

const emit = defineEmits<{
  (e: 'update:show', val: boolean): void
  (e: 'imported', count: number): void
}>()

const message = useMessage()
const fileInputRef = ref<HTMLInputElement | null>(null)
const uploading = ref(false)
const confirming = ref(false)
const uploadSessionId = ref(0)
const uploadProgress = ref({
  doneFiles: 0,
  totalFiles: 0,
  currentBatch: 0,
  totalBatches: 0,
})

interface EditableReceiptRow extends ReceiptPreviewItem {
  selected: boolean
  remark: string
}

const rows = ref<EditableReceiptRow[]>([])

const DOCUMENT_KIND_OPTIONS = [
  { label: '财政非税票据（可税前扣除）', value: 'fiscal_receipt' },
  { label: '完税证明（可税前扣除）', value: 'tax_payment_cert' },
  { label: '境外账单（可税前扣除）', value: 'foreign_invoice' },
  { label: '普通收据/支付截图（汇算调增）', value: 'informal_receipt' },
]


watch(
  () => props.show,
  (visible) => {
    if (!visible) {
      uploadSessionId.value += 1
      rows.value = []
      uploading.value = false
      confirming.value = false
      uploadProgress.value = { doneFiles: 0, totalFiles: 0, currentBatch: 0, totalBatches: 0 }
    }
  },
)

const vatRejectedCount = computed(
  () => rows.value.filter((r) => r.rejected && r.rejectCode === 'VAT_INVOICE_NOT_ALLOWED').length,
)

const selectedRows = computed(() => rows.value.filter((r) => !r.rejected && r.selected))

function openFilePicker() {
  if (uploading.value || confirming.value) return
  fileInputRef.value?.click()
}

function normalizeDupText(value: string): string {
  return String(value || '')
    .replace(/[\s（）()\-_—·.,，。]+/g, '')
    .toLowerCase()
}

function parsePositiveAmount(val: string | number | undefined): number {
  const num = Number(String(val ?? '').replace(/,/g, '').trim())
  return Number.isFinite(num) && num > 0 ? num : 0
}

function buildDupSets(list: EditableReceiptRow[]) {
  const receiptKeys = new Set<string>()
  const businessKeys = new Set<string>()
  for (const r of list) {
    if (r.rejected) continue
    const rCode = String(r.receiptCode || '').trim()
    const rNo = String(r.receiptNumber || '').trim()
    const rKey = rCode && rNo ? `${rCode}:${rNo}` : rNo
    if (rKey) receiptKeys.add(rKey)
    const amt = parsePositiveAmount(r.amount)
    const occurDate = String(r.occurDate || '').trim()
    const payee = normalizeDupText(r.payeeName || '')
    if (occurDate && payee && amt > 0) {
      businessKeys.add(`${occurDate}:${payee}:${amt.toFixed(2)}`)
    }
  }
  return { receiptKeys, businessKeys }
}

async function handleFilesSelected(fileList: FileList | File[]) {
  const files = Array.from(fileList || [])
  if (files.length === 0) return
  if (files.length > 50) {
    message.warning('单次最多选择 50 份文件，请分批上传')
    if (fileInputRef.value) fileInputRef.value.value = ''
    return
  }

  const batches = buildReceiptUploadBatches(files)
  const sessionId = uploadSessionId.value
  uploading.value = true
  uploadProgress.value = {
    doneFiles: 0,
    totalFiles: files.length,
    currentBatch: 0,
    totalBatches: batches.length,
  }

  let totalValid = 0
  let totalVatRejected = 0
  let hadError = false

  try {
    for (let i = 0; i < batches.length; i += 1) {
      if (sessionId !== uploadSessionId.value) return
      const batch = batches[i]
      uploadProgress.value.currentBatch = i + 1
      try {
        const res = await previewReceiptFiles(batch)
        if (sessionId !== uploadSessionId.value) return

        const { receiptKeys, businessKeys } = buildDupSets(rows.value)
        const nextRows: EditableReceiptRow[] = (res.items || []).map((item) => {
          let isDuplicate = Boolean(item.isDuplicate)
          let duplicateType = item.duplicateType || ''
          const warnings = [...(item.warnings || [])]
          const amt = parsePositiveAmount(item.amount)

          if (!item.rejected) {
            const rCode = String(item.receiptCode || '').trim()
            const rNo = String(item.receiptNumber || '').trim()
            const rKey = rCode && rNo ? `${rCode}:${rNo}` : rNo
            const occurDate = String(item.occurDate || '').trim()
            const payee = normalizeDupText(item.payeeName || '')
            const bKey = occurDate && payee && amt > 0 ? `${occurDate}:${payee}:${amt.toFixed(2)}` : ''

            if (!isDuplicate && ((rKey && receiptKeys.has(rKey)) || (bKey && businessKeys.has(bKey)))) {
              isDuplicate = true
              duplicateType = 'batch'
              warnings.push('本次上传列表中已存在同号或同日期金额的重复凭证，请核对是否重复')
            }
            if (rKey) receiptKeys.add(rKey)
            if (bKey) businessKeys.add(bKey)
          }

          return {
            ...item,
            isDuplicate,
            duplicateType,
            warnings,
            selected: !item.rejected && !isDuplicate && !item.closedPeriodBlocked && amt > 0,
            remark: '',
          }
        })

        rows.value = [...rows.value, ...nextRows]
        totalValid += Number(res.validCount || 0)
        totalVatRejected += Number(res.vatRejectedCount || 0)
      } catch (err) {
        if (sessionId !== uploadSessionId.value) return
        hadError = true
        message.error(accountingErrorText(err, '凭证识别失败，请稍后重试'))
      } finally {
        if (sessionId === uploadSessionId.value) {
          uploadProgress.value.doneFiles += batch.length
        }
      }
    }

    if (sessionId !== uploadSessionId.value) return
    if (totalVatRejected > 0) {
      message.warning(`已拦截 ${totalVatRejected} 张增值税发票，请使用上方「导入发票」批量导入税局 Excel`)
    } else if (totalValid > 0 && !hadError) {
      message.success(`识别完成：${totalValid} 份有效凭证，请核对后确认导入`)
    } else if (totalValid > 0) {
      message.info(`部分识别完成：${totalValid} 份有效凭证，请核对后确认导入`)
    }
  } finally {
    if (sessionId === uploadSessionId.value) {
      uploading.value = false
      uploadProgress.value = { doneFiles: 0, totalFiles: 0, currentBatch: 0, totalBatches: 0 }
    }
    if (fileInputRef.value) fileInputRef.value.value = ''
  }
}

function onInputChange(event: Event) {
  const target = event.target as HTMLInputElement
  if (target.files && target.files.length > 0) {
    void handleFilesSelected(target.files)
  }
}

function onDrop(event: DragEvent) {
  event.preventDefault()
  if (uploading.value) return
  const files = event.dataTransfer?.files
  if (files && files.length > 0) {
    void handleFilesSelected(files)
  }
}

function onDocumentKindChange(row: EditableReceiptRow, val: ReceiptDocumentKind) {
  row.documentKind = val
  row.citDeductible = val !== 'informal_receipt'
  row.billingStatus = val === 'informal_receipt' ? 'no_invoice' : 'has_receipt'
}

function onOccurDateChange(row: EditableReceiptRow, val: string) {
  row.occurDate = val
  row.closedPeriodBlocked = false
  row.closedPeriodBlockReason = ''
  row.isClosedPeriod = false
  row.crossYear = false
}

function removeRow(idx: number) {
  rows.value.splice(idx, 1)
}

async function handleConfirm() {
  const chosen = selectedRows.value
  if (chosen.length === 0 || confirming.value) return

  const payload: ReceiptConfirmItem[] = []
  for (const row of chosen) {
    const num = Number(String(row.amount || '').replace(/,/g, '').trim())
    if (!Number.isFinite(num) || num <= 0) {
      message.warning(`「${row.fileName}」金额无效，请填写大于 0 的金额`)
      return
    }
    const dateStr = String(row.occurDate || '').trim()
    if (!/^\d{4}-\d{2}-\d{2}$/.test(dateStr)) {
      message.warning(`「${row.fileName}」请填写有效日期（YYYY-MM-DD）`)
      return
    }
    const kind = (row.documentKind && row.documentKind !== 'vat_invoice'
      ? row.documentKind
      : 'informal_receipt') as Exclude<ReceiptDocumentKind, 'vat_invoice'>
    payload.push({
      fileName: row.fileName,
      stagingToken: row.stagingToken,
      documentKind: kind,
      receiptCode: row.receiptCode || '',
      receiptNumber: row.receiptNumber || '',
      checkCode: row.checkCode || '',
      payerName: row.payerName || '',
      payeeName: row.payeeName || '',
      itemName: row.itemName || '',
      amount: num,
      currency: row.currency || 'CNY',
      occurDate: dateStr,
      title: row.title || row.payeeName || row.fileName,
      remark: row.remark || '',
    })
  }

  confirming.value = true
  try {
    const res = await confirmReceiptImport(payload)
    if (res.imported > 0) {
      const notes: string[] = []
      if (res.backfilledCount && res.backfilledCount > 0) {
        notes.push(`其中 ${res.backfilledCount} 笔早于启用/期初日，已自动补记入当前开放期`)
      }
      if (res.closedPeriodBackfilledCount && res.closedPeriodBackfilledCount > 0) {
        const from =
          res.closedPeriodFromMonths && res.closedPeriodFromMonths.length > 0
            ? res.closedPeriodFromMonths.join('、')
            : '已关账期间'
        const to =
          res.closedPeriodToMonths && res.closedPeriodToMonths.length > 0
            ? res.closedPeriodToMonths.join('、')
            : '当前开放期'
        notes.push(`其中 ${res.closedPeriodBackfilledCount} 笔原属已关账期间 ${from}，已补记入 ${to} 并保留原单据日期`)
      }
      const backfillNote = notes.length > 0 ? `（${notes.join('；')}）` : ''
      message.success(`成功导入 ${res.imported} 笔其他入账凭证，已加入第二步待核对单据${backfillNote}`)
      emit('imported', res.imported)
      emit('update:show', false)
    }
    if (res.errors && res.errors.length > 0) {
      message.warning(`${res.errors.length} 笔导入失败：${res.errors[0]?.error || ''}`)
    }
  } catch (err) {
    message.error(accountingErrorText(err, '导入其他入账凭证失败'))
  } finally {
    confirming.value = false
  }
}
</script>

<template>
  <NModal
    :show="show"
    preset="card"
    title="上传其他入账凭证（图片 / PDF）"
    :style="{ width: '860px', maxWidth: '94vw' }"
    :mask-closable="!uploading && !confirming"
    @update:show="(v) => emit('update:show', v)"
  >
    <input
      ref="fileInputRef"
      type="file"
      multiple
      accept=".pdf,.zip,.png,.jpg,.jpeg,.webp,.heic,.heif"
      style="display: none"
      @change="onInputChange"
    />

    <NAlert type="info" :bordered="false" style="margin-bottom: 14px">
      适用于<strong>财政非税票据</strong>（如商标注册费、专利费）、<strong>完税证明</strong>、<strong>境外账单</strong>（AWS/OpenAI 等 Invoice）及<strong>普通收据/支付截图</strong>。
      导入后将像发票一样进入第二步「确认收支」，由系统结合行业自动建议并确认费用/成本分类，参与公户流水核销或个人垫付报销。<strong>增值税发票不支持单张上传</strong>，请使用「导入发票」批量上传税局 Excel。
    </NAlert>

    <NAlert
      v-if="vatRejectedCount > 0"
      type="error"
      :bordered="false"
      style="margin-bottom: 14px"
    >
      已自动拦截 {{ vatRejectedCount }} 张增值税发票：此处仅支持非税票据、境外账单、收据等其他入账凭证，增值税发票请返回「1. 导入发票与凭证」批量上传税局 Excel。
    </NAlert>

    <div
      v-if="rows.length === 0"
      class="receipt-dropzone"
      :class="{ 'is-uploading': uploading }"
      :aria-busy="uploading"
      @click="openFilePicker"
      @dragover.prevent
      @drop="onDrop"
    >
      <template v-if="uploading">
        <div class="receipt-dropzone-loading">
          <NSpin size="medium" />
        </div>
        <div class="receipt-dropzone-title">正在识别凭证内容，请稍候…</div>
        <div class="receipt-dropzone-sub">
          <template v-if="uploadProgress.totalBatches > 1">
            正在识别第 {{ uploadProgress.currentBatch }} / {{ uploadProgress.totalBatches }} 批（共 {{ uploadProgress.totalFiles }} 份文件），多页 PDF 将自动逐页拆分
          </template>
          <template v-else>
            正在上传并解析文件，识别完成后将自动进入核对列表
          </template>
        </div>
      </template>
      <template v-else>
        <i class="ri-file-upload-line receipt-dropzone-icon" aria-hidden="true" />
        <div class="receipt-dropzone-title">点击选择或拖拽凭证图片 / PDF 到此处</div>
        <div class="receipt-dropzone-sub">支持多选图片、多页 PDF（自动逐页拆分）或 ZIP 压缩包；单文件不超过 20MB（ZIP 不超过 50MB）</div>
      </template>
    </div>

    <div v-else class="receipt-list-wrap">
      <div v-if="uploading" class="receipt-list-loading" role="status">
        <NSpin size="small" />
        <span v-if="uploadProgress.totalFiles > 0">
          正在识别新添加的凭证内容（已处理 {{ uploadProgress.doneFiles }} / {{ uploadProgress.totalFiles }} 份文件），请稍候…
        </span>
        <span v-else>正在识别新添加的凭证内容，请稍候…</span>
      </div>
      <div class="receipt-list">
        <div
          v-for="(row, idx) in rows"
          :key="`${row.fileName}-${idx}`"
          class="receipt-row"
          :class="{ 'is-rejected': row.rejected }"
        >
          <div class="receipt-row-head">
            <div class="receipt-row-head-left">
              <NCheckbox
                v-if="!row.rejected"
                v-model:checked="row.selected"
                :disabled="Boolean(row.closedPeriodBlocked)"
              />
              <span class="receipt-filename">{{ row.sourceFileName || row.fileName }}</span>
              <NTag
                v-if="row.pageNumber && row.pageCount && row.pageCount > 1"
                size="small"
                type="info"
                :bordered="false"
              >
                第 {{ row.pageNumber }}/{{ row.pageCount }} 页
              </NTag>
              <NTag v-if="row.sourceArchiveName" size="small" :bordered="false">
                {{ row.sourceArchiveName }}
              </NTag>
              <NTag v-if="row.rejected" size="small" type="error" :bordered="false">
                已拦截
              </NTag>
              <template v-else>
                <NTag
                  size="small"
                  :type="row.citDeductible ? 'success' : 'warning'"
                  :bordered="false"
                >
                  {{ row.citDeductible ? '合规扣除凭证' : '无合规票据（汇算调增）' }}
                </NTag>
                <NTag v-if="parsePositiveAmount(row.amount) <= 0" size="small" type="warning" :bordered="false">
                  未识别金额
                </NTag>
                <NTag v-if="row.isPreOpening" size="small" type="warning" :bordered="false">
                  早于启用/期初日 · 将补记当期
                </NTag>
                <NTag v-if="row.closedPeriodBlocked" size="small" type="error" :bordered="false">
                  {{ row.crossYear ? '跨年不可补记' : '无可用开放期' }}
                </NTag>
                <NTag v-else-if="row.isClosedPeriod" size="small" type="warning" :bordered="false">
                  已关账 · 将补记至 {{ row.backfillTargetPeriod }}
                </NTag>
                <NTag v-if="row.isDuplicate" size="small" type="warning" :bordered="false">
                  疑似重复
                </NTag>
              </template>
            </div>
            <NButton size="tiny" quaternary @click="removeRow(idx)">移除</NButton>
          </div>

          <div v-if="row.rejected" class="receipt-reject-reason">
            {{ row.rejectReason }}
          </div>

          <template v-else>
            <div v-if="row.warnings && row.warnings.length > 0" class="receipt-warnings">
              <div v-for="(w, wi) in row.warnings" :key="wi" class="receipt-warning-line">
                <i class="ri-alert-line" aria-hidden="true" /> {{ w }}
              </div>
            </div>

            <div class="receipt-grid">
              <label class="receipt-field">
                <span>单据类型</span>
                <NSelect
                  size="small"
                  :value="row.documentKind"
                  :options="DOCUMENT_KIND_OPTIONS"
                  @update:value="(v) => onDocumentKindChange(row, v)"
                />
              </label>
              <label class="receipt-field">
                <span>凭证摘要</span>
                <NInput v-model:value="row.title" size="small" placeholder="例如：商标局-受理商标注册费" />
              </label>
              <label class="receipt-field">
                <span>收款单位 / 商户</span>
                <NInput v-model:value="row.payeeName" size="small" placeholder="收款方名称" />
              </label>
              <label class="receipt-field">
                <span>金额（元）</span>
                <NInput v-model:value="row.amount" size="small" placeholder="0.00" />
              </label>
              <label class="receipt-field">
                <span>日期</span>
                <NInput
                  :value="row.occurDate"
                  size="small"
                  placeholder="YYYY-MM-DD"
                  @update:value="(v) => onOccurDateChange(row, v)"
                />
              </label>
              <label class="receipt-field">
                <span>票据号码（选填）</span>
                <NInput v-model:value="row.receiptNumber" size="small" placeholder="非税票号 / 账单号" />
              </label>
              <label class="receipt-field receipt-field-wide">
                <span>备注（选填）</span>
                <NInput v-model:value="row.remark" size="small" placeholder="补充用途或代缴说明" />
              </label>
            </div>
          </template>
        </div>
      </div>
    </div>

    <template #footer>
      <div class="receipt-modal-footer">
        <div class="receipt-modal-footer-left">
          <NButton
            v-if="rows.length > 0"
            size="small"
            secondary
            :disabled="uploading || confirming"
            @click="openFilePicker"
          >
            继续添加文件
          </NButton>
          <span v-if="rows.length > 0" class="receipt-total-count">共 {{ rows.length }} 条</span>
        </div>
        <div class="receipt-modal-footer-right">
          <NButton size="small" :disabled="confirming" @click="emit('update:show', false)">
            取消
          </NButton>
          <NButton
            size="small"
            type="primary"
            :loading="confirming"
            :disabled="selectedRows.length === 0 || uploading"
            @click="handleConfirm"
          >
            确认导入 ({{ selectedRows.length }})
          </NButton>
        </div>
      </div>
    </template>
  </NModal>
</template>

<style scoped>
.receipt-dropzone {
  border: 1.5px dashed var(--n-border-color, #d9d9d9);
  border-radius: 10px;
  padding: 36px 20px;
  text-align: center;
  cursor: pointer;
  transition: border-color 0.2s, background-color 0.2s;
}
.receipt-dropzone:hover {
  border-color: var(--n-primary-color, #18a058);
  background-color: rgba(24, 160, 88, 0.03);
}
.receipt-dropzone.is-uploading,
.receipt-dropzone.is-uploading:hover {
  border-color: var(--n-border-color, #d9d9d9);
  background-color: var(--solo-bg-soft, #f1f4f8);
  cursor: progress;
}
.receipt-dropzone-loading {
  display: flex;
  justify-content: center;
  margin-bottom: 12px;
}
.receipt-list-wrap {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.receipt-list-loading {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 8px 12px;
  border: 1px solid var(--solo-border-light, #edf0f4);
  border-radius: var(--solo-radius, 8px);
  background-color: var(--solo-bg-soft, #f1f4f8);
  color: var(--solo-text-secondary, #586474);
  font-size: 13px;
}
.receipt-dropzone-icon {
  font-size: 32px;
  color: var(--n-primary-color, #18a058);
  display: block;
  margin-bottom: 8px;
}
.receipt-dropzone-title {
  font-size: 14px;
  font-weight: 600;
  margin-bottom: 4px;
}
.receipt-dropzone-sub {
  font-size: 12px;
  color: #888;
}
.receipt-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
  max-height: 58vh;
  overflow-y: auto;
  padding-right: 4px;
}
.receipt-row {
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  padding: 12px;
  background: #fff;
}
.receipt-row.is-rejected {
  border-color: #fca5a5;
  background: #fef2f2;
}
.receipt-row-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
}
.receipt-row-head-left {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.receipt-filename {
  font-weight: 600;
  font-size: 13px;
}
.receipt-reject-reason {
  font-size: 12.5px;
  color: #b91c1c;
  line-height: 1.5;
}
.receipt-warnings {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-bottom: 10px;
  padding: 8px 10px;
  border-radius: 6px;
  background: #fffbeb;
  border: 1px solid #fde68a;
}
.receipt-warning-line {
  font-size: 12px;
  color: #92400e;
  line-height: 1.45;
}
.receipt-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px 10px;
}
.receipt-field {
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.receipt-field-wide {
  grid-column: span 2;
}
.receipt-field > span {
  font-size: 11.5px;
  color: #6b7280;
}
.receipt-modal-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.receipt-modal-footer-left {
  display: flex;
  align-items: center;
  gap: 10px;
}
.receipt-total-count {
  font-size: 12px;
  color: var(--solo-text-secondary);
}
.receipt-modal-footer-right {
  display: flex;
  align-items: center;
  gap: 8px;
}
@media (max-width: 720px) {
  .receipt-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
