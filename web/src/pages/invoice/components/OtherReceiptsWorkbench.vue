<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { computed, h, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { NButton, NInput, NModal, NSelect, NSpin, NTag, useMessage } from 'naive-ui'
import type { DataTableColumns } from 'naive-ui'
import {
  listReceiptImports,
  type ReceiptAttachmentSummary,
  type ReceiptLedgerItem,
  type ReceiptLedgerSummary,
} from '@/api/receiptImport'
import { downloadAttachmentBlob, fetchAttachmentPreviewBlob } from '@/api/attachments'
import { deleteEntry } from '@/api/record'
import { useDeleteConfirm } from '@/composables/useDeleteConfirm'
import { SoloTable } from '@/components/ui'
import { accountingErrorText } from '@/utils/errors'
import { saveBlobFile } from '@/utils/download'
import { formatDate, formatMoney } from '@/utils/format'

const props = defineProps<{
  monthFrom: string
  monthTo: string
  refreshKey: number
}>()

const emit = defineEmits<{
  (e: 'upload'): void
}>()

const router = useRouter()
const message = useMessage()
const { confirmDelete } = useDeleteConfirm()

const documentKind = ref('')
const posting = ref('')
const keyword = ref('')
const loading = ref(false)
const items = ref<ReceiptLedgerItem[]>([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(20)
const summary = ref<ReceiptLedgerSummary>({
  totalCount: 0,
  totalAmount: '0.00',
  deductibleCount: 0,
  deductibleAmount: '0.00',
  nonDeductibleCount: 0,
  nonDeductibleAmount: '0.00',
})
const deletingId = ref<string | null>(null)
const downloadingId = ref<string | null>(null)

// 原件预览弹窗状态
const previewOpen = ref(false)
const previewLoading = ref(false)
const previewUrl = ref('')
const previewTitle = ref('')
const previewIsPdf = ref(false)

const kindOptions = [
  { label: '全部类型', value: '' },
  { label: '财政非税票据', value: 'fiscal_receipt' },
  { label: '完税证明', value: 'tax_payment_cert' },
  { label: '境外账单', value: 'foreign_invoice' },
  { label: '普通收据/支付截图', value: 'informal_receipt' },
]

const postingOptions = [
  { label: '全部状态', value: '' },
  { label: '待过账', value: 'pending' },
  { label: '已过账', value: 'posted' },
]

function revokePreviewUrl() {
  if (previewUrl.value) {
    URL.revokeObjectURL(previewUrl.value)
    previewUrl.value = ''
  }
}

watch(previewOpen, (val) => {
  if (!val) {
    revokePreviewUrl()
  }
})

onBeforeUnmount(() => {
  revokePreviewUrl()
})

async function load() {
  loading.value = true
  try {
    const res = await listReceiptImports({
      month_from: props.monthFrom || undefined,
      month_to: props.monthTo || undefined,
      document_kind: documentKind.value || undefined,
      posting: posting.value || undefined,
      keyword: keyword.value.trim() || undefined,
      page: page.value,
      page_size: pageSize.value,
    })
    items.value = res.items || []
    total.value = res.total || 0
    if (res.summary) {
      summary.value = res.summary
    }
  } catch {
    message.error('加载其他票据台账失败')
  } finally {
    loading.value = false
  }
}

function search() {
  page.value = 1
  void load()
}

function openEntry(row: ReceiptLedgerItem, event?: MouseEvent) {
  const target = event?.target
  if (
    target instanceof Element &&
    target.closest('button, a, .attachment-actions')
  ) {
    return
  }
  void router.push(`/vouchers/${row.entryId}`)
}

function canDeleteReceipt(row: ReceiptLedgerItem): boolean {
  return row.voucherStatus === 'draft' || row.voucherStatus === 'pending_review'
}

function confirmDeleteRow(row: ReceiptLedgerItem) {
  if (!canDeleteReceipt(row)) return
  const label = row.receiptNumber ? `${row.documentKindLabel} ${row.receiptNumber}` : (row.title || '该凭证')
  confirmDelete({
    content: `确定删除待过账的「${label}」吗？对应的未过账凭证将一并删除。`,
    onConfirm: async () => {
      deletingId.value = row.id
      try {
        await deleteEntry(row.entryId)
        message.success('已删除其他入账凭证及对应草稿')
        await load()
      } catch (err) {
        message.error(accountingErrorText(err, '删除凭证失败'))
      } finally {
        deletingId.value = null
      }
    },
  })
}

async function openPreview(att: ReceiptAttachmentSummary) {
  revokePreviewUrl()
  previewTitle.value = att.fileName || '票据原件预览'
  previewIsPdf.value = att.fileExt.toLowerCase() === 'pdf'
  previewOpen.value = true
  previewLoading.value = true
  try {
    const blob = await fetchAttachmentPreviewBlob(att.id)
    if (!previewOpen.value) return
    previewUrl.value = URL.createObjectURL(blob)
  } catch (err) {
    previewOpen.value = false
    message.error(accountingErrorText(err, '原件预览失败'))
  } finally {
    previewLoading.value = false
  }
}

async function downloadOriginal(att: ReceiptAttachmentSummary) {
  if (downloadingId.value) return
  downloadingId.value = att.id
  try {
    const blob = await downloadAttachmentBlob(att.id)
    saveBlobFile(blob, att.fileName || `receipt-${att.id}.${att.fileExt || 'bin'}`)
  } catch (err) {
    message.error(accountingErrorText(err, '下载原件失败'))
  } finally {
    downloadingId.value = null
  }
}

const columns: DataTableColumns<ReceiptLedgerItem> = [
  {
    title: '单据日期',
    key: 'occurDate',
    width: 148,
    render(row) {
      const children: ReturnType<typeof h>[] = [
        h('span', { class: 'mono' }, formatDate(row.occurDate)),
      ]
      if (row.isBackfill) {
        children.push(
          h(
            NTag,
            { size: 'tiny', type: 'warning', bordered: false },
            () => `补记至 ${row.period}`,
          ),
        )
      }
      return h('div', { class: 'date-cell' }, children)
    },
  },
  {
    title: '单据类型',
    key: 'documentKind',
    width: 130,
    render(row) {
      return h(
        NTag,
        { size: 'small', type: row.citDeductible ? 'info' : 'default', bordered: false },
        () => row.documentKindLabel,
      )
    },
  },
  {
    title: '票据号码',
    key: 'receiptNumber',
    width: 150,
    className: 'mono',
    render(row) {
      return row.receiptNumber || '—'
    },
  },
  {
    title: '收款单位 / 商户',
    key: 'merchant',
    minWidth: 160,
    ellipsis: { tooltip: true },
    render(row) {
      return row.merchant || '—'
    },
  },
  {
    title: '摘要 / 分类',
    key: 'title',
    minWidth: 200,
    ellipsis: { tooltip: true },
    render(row) {
      return h('div', { class: 'summary-cell' }, [
        h('span', { class: 'summary-title' }, row.title || '—'),
        row.category ? h('span', { class: 'summary-cat' }, row.category) : null,
      ])
    },
  },
  {
    title: '金额',
    key: 'amount',
    width: 120,
    align: 'right',
    className: 'amount-cell balance',
    render(row) {
      return formatMoney(Number(row.amount))
    },
  },
  {
    title: '扣除口径',
    key: 'citDeductible',
    width: 120,
    align: 'center',
    render(row) {
      return h(
        NTag,
        { size: 'small', type: row.citDeductible ? 'success' : 'warning', bordered: false },
        () => (row.citDeductible ? '合规扣除' : '汇算调增'),
      )
    },
  },
  {
    title: '原件',
    key: 'attachments',
    width: 130,
    render(row) {
      const att = row.attachments?.[0]
      if (!att) {
        return h('span', { class: 'muted-text' }, '无原件')
      }
      return h('div', { class: 'attachment-actions' }, [
        h(
          NButton,
          {
            size: 'tiny',
            text: true,
            type: 'primary',
            onClick: (event: MouseEvent) => {
              event.stopPropagation()
              void openPreview(att)
            },
          },
          () => '预览',
        ),
        h(
          NButton,
          {
            size: 'tiny',
            text: true,
            loading: downloadingId.value === att.id,
            onClick: (event: MouseEvent) => {
              event.stopPropagation()
              void downloadOriginal(att)
            },
          },
          () => '下载',
        ),
      ])
    },
  },
  {
    title: '凭证号',
    key: 'voucherRef',
    width: 130,
    render(row) {
      return row.voucherRef || '待过账'
    },
  },
  {
    title: '操作',
    key: 'actions',
    width: 96,
    fixed: 'right',
    render(row) {
      if (canDeleteReceipt(row)) {
        return h(
          NButton,
          {
            size: 'tiny',
            type: 'error',
            text: true,
            loading: deletingId.value === row.id,
            onClick: (event: MouseEvent) => {
              event.stopPropagation()
              confirmDeleteRow(row)
            },
          },
          () => '删除',
        )
      }
      return h(
        NButton,
        {
          size: 'tiny',
          text: true,
          onClick: (event: MouseEvent) => {
            event.stopPropagation()
            void router.push(`/vouchers/${row.entryId}`)
          },
        },
        () => '查看凭证',
      )
    },
  },
]

const pagination = computed(() => ({
  page: page.value,
  pageSize: pageSize.value,
  itemCount: total.value,
  pageSizes: [20, 50, 100],
  showSizePicker: true,
  onChange: (p: number) => {
    page.value = p
    void load()
  },
  onUpdatePageSize: (s: number) => {
    pageSize.value = s
    page.value = 1
    void load()
  },
}))

watch(
  () => [props.monthFrom, props.monthTo, props.refreshKey],
  () => {
    page.value = 1
    void load()
  },
)

onMounted(() => {
  void load()
})
</script>

<template>
  <div class="ledger-body">
    <section class="kpi-strip" aria-label="其他票据汇总">
      <div class="kpi-cell">
        <span class="kpi-label">其他票据合计</span>
        <span class="kpi-value">{{ formatMoney(Number(summary.totalAmount || 0)) }}</span>
        <span class="kpi-sub">{{ summary.totalCount }} 张（按记账期间归集）</span>
      </div>

      <div class="kpi-cell">
        <span class="kpi-label">合规税前扣除</span>
        <span class="kpi-value is-deductible">{{ formatMoney(Number(summary.deductibleAmount || 0)) }}</span>
        <span class="kpi-sub">{{ summary.deductibleCount }} 张（财政非税 / 完税 / 境外账单）</span>
      </div>

      <div class="kpi-cell">
        <span class="kpi-label">无合规票据（汇算调增）</span>
        <span class="kpi-value is-non-deductible">{{ formatMoney(Number(summary.nonDeductibleAmount || 0)) }}</span>
        <span class="kpi-sub">{{ summary.nonDeductibleCount }} 张（普通收据 / 支付截图）</span>
      </div>
    </section>

    <section class="workbench-panel">
      <div class="panel-toolbar">
        <div class="panel-filters">
          <NSelect
            v-model:value="documentKind"
            :options="kindOptions"
            size="small"
            style="width: 152px;"
            @update:value="search"
          />
          <NSelect
            v-model:value="posting"
            :options="postingOptions"
            size="small"
            style="width: 112px;"
            @update:value="search"
          />
          <NInput
            v-model:value="keyword"
            size="small"
            placeholder="收款方 / 票号 / 摘要"
            style="width: 220px;"
            clearable
            @keyup.enter="search"
          />
          <NButton size="small" type="primary" secondary @click="search">查询</NButton>
        </div>
        <div class="panel-meta">共 {{ total }} 笔凭证</div>
      </div>

      <SoloTable
        :columns="columns"
        :data="items"
        :loading="loading"
        :scroll-x="1320"
        :pagination="pagination"
        remote
        clickable
        empty-title="本期没有其他入账凭证"
        empty-description="支持财政非税票据、完税证明、境外账单及普通收据；已关账月份的未处理票据可直接补记。"
        @row-click="openEntry"
      >
        <template #empty-action>
          <NButton size="small" @click="emit('upload')">
            上传其他凭证
          </NButton>
        </template>
      </SoloTable>
    </section>

    <NModal
      v-model:show="previewOpen"
      preset="card"
      :title="previewTitle"
      :style="{ width: '820px', maxWidth: '94vw' }"
    >
      <NSpin :show="previewLoading">
        <div class="preview-stage">
          <iframe
            v-if="previewUrl && previewIsPdf"
            :src="previewUrl"
            class="preview-frame"
            title="票据原件预览"
          />
          <img
            v-else-if="previewUrl"
            :src="previewUrl"
            :alt="previewTitle"
            class="preview-image"
          />
        </div>
      </NSpin>
    </NModal>
  </div>
</template>

<style scoped>
.ledger-body {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.kpi-strip {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg);
  overflow: hidden;
}

.kpi-cell {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 16px 18px;
  border-right: 1px solid var(--solo-border-light);
  min-width: 0;
}

.kpi-cell:last-child {
  border-right: none;
}

.kpi-label {
  font-size: 12px;
  font-weight: 500;
  color: var(--solo-text-secondary);
}

.kpi-value {
  font-family: 'Inter', sans-serif;
  font-size: 22px;
  font-weight: 700;
  line-height: 1.25;
  color: var(--solo-text-primary);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.kpi-value.is-deductible {
  color: var(--solo-income);
}

.kpi-value.is-non-deductible {
  color: var(--solo-warning);
}

.kpi-sub {
  font-size: 12px;
  color: var(--solo-text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.workbench-panel {
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg);
  overflow: hidden;
}

.panel-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px 16px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--solo-border-light);
}

.panel-filters {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.panel-meta {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.date-cell {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 3px;
}

.summary-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.summary-title {
  color: var(--solo-text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.summary-cat {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.attachment-actions {
  display: inline-flex;
  align-items: center;
  gap: 10px;
}

.muted-text {
  font-size: 12px;
  color: var(--solo-text-muted);
}

.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-variant-numeric: tabular-nums;
}

.preview-stage {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 360px;
  max-height: 74vh;
  overflow: auto;
}

.preview-frame {
  width: 100%;
  height: 70vh;
  border: none;
}

.preview-image {
  max-width: 100%;
  max-height: 70vh;
  object-fit: contain;
}

@media (max-width: 900px) {
  .kpi-strip {
    grid-template-columns: 1fr;
  }

  .kpi-cell {
    border-right: none;
    border-bottom: 1px solid var(--solo-border-light);
  }

  .kpi-cell:last-child {
    border-bottom: none;
  }
}
</style>
