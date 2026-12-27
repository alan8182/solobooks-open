<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { ref, computed, onMounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  NCard, NTag, NSpin, useMessage, NButton, NInput, NSpace,
  NRadioGroup, NRadioButton, NTooltip, NDrawer, NDrawerContent,
  NSelect, NAlert,
} from 'naive-ui'
import { SoloEmpty, SoloMonthPicker } from '@/components/ui'
import { downloadArchivePackageZip, getArchiveChecklist } from '@/api/report'
import {
  BANK_RECEIPT_ACCEPT,
  VOUCHER_ATTACHMENT_ACCEPT,
  VOUCHER_ATTACHMENT_TYPE_OPTIONS,
  listVoucherAttachments,
  relinkBankReceipts,
  uploadBankReceipts,
  uploadVoucherAttachments,
  voucherAttachmentTypeLabel,
  type BankReceiptUploadResult,
  type VoucherAttachmentItem,
  type VoucherAttachmentType,
} from '@/api/attachments'
import {
  relinkInvoiceAttachments,
  uploadInvoiceAttachments,
  type InvoiceUploadResultItem,
} from '@/api/invoices'
import { formatMoney, formatDate, getCurrentMonth } from '@/utils/format'
import { getEvidenceTip } from '@/utils/archiveEvidence'
import type { ArchiveChecklistResponse, ArchiveEvidenceSlot, ArchiveItem } from '@/api/types'

const route = useRoute()
const router = useRouter()
const message = useMessage()

const requestedMonth = String(route.query.month || '')
const hasRequestedMonth = /^\d{4}-(0[1-9]|1[0-2])$/.test(requestedMonth)
const month = ref(hasRequestedMonth ? requestedMonth : getCurrentMonth())
const loading = ref(false)
const exportingZip = ref(false)
const failed = ref(false)
const result = ref<ArchiveChecklistResponse | null>(null)

type Filter = 'all' | 'missing' | 'questionable' | 'compliant'
type QuickGapFilter = 'none' | 'missing_xml' | 'missing_bank'
const filter = ref<Filter>('all')
const quickGap = ref<QuickGapFilter>('none')
const keyword = ref('')
const showGuide = ref(false)

// ── 批量上传发票 XML 抽屉状态 ──
const invoiceDrawerOpen = ref(false)
const invoiceUploading = ref(false)
const invoiceRelinking = ref(false)
const invoiceInputRef = ref<HTMLInputElement | null>(null)
const invoiceDragOver = ref(false)
const invoiceUploadResults = ref<InvoiceUploadResultItem[]>([])

// ── 批量上传银行回单 / 对账单抽屉状态 ──
const bankDrawerOpen = ref(false)
const bankUploading = ref(false)
const bankRelinking = ref(false)
const bankInputRef = ref<HTMLInputElement | null>(null)
const bankDragOver = ref(false)
const bankUploadResult = ref<BankReceiptUploadResult | null>(null)

// ── 单笔凭证快捷补传附件抽屉状态 ──
const entryDrawerOpen = ref(false)
const activeItem = ref<ArchiveItem | null>(null)
const entryAttachments = ref<VoucherAttachmentItem[]>([])
const entryAttachmentsLoading = ref(false)
const entryUploading = ref(false)
const entryDocType = ref<VoucherAttachmentType>('other_receipt')
const entryFileInputRef = ref<HTMLInputElement | null>(null)

function statusOf(item: ArchiveItem): Exclude<Filter, 'all'> {
  if (item.complianceStatus === 'compliant' || item.complianceStatus === 'missing' || item.complianceStatus === 'questionable') {
    return item.complianceStatus
  }
  return item.compliance === '合规' || item.compliance === '无需外部单据' ? 'compliant' : 'missing'
}

const STATUS_TAG = {
  compliant: { label: '合规', type: 'success' },
  missing: { label: '待补单据', type: 'error' },
  questionable: { label: '待完善', type: 'warning' },
} as const

function statusBadgeLabel(item: ArchiveItem): string {
  const s = statusOf(item)
  if (item.compliance === '无需外部单据') return '无需补票'
  if (s === 'questionable' && (item.compliance === '建议补原件' || item.compliance === '建议补回单')) {
    return item.compliance
  }
  return STATUS_TAG[s].label
}

const items = computed(() => result.value?.items ?? [])

const counts = computed(() => {
  const c = { all: items.value.length, missing: 0, compliant: 0, questionable: 0 }
  for (const i of items.value) c[statusOf(i)]++
  return c
})

const rate = computed(() =>
  counts.value.all ? Math.round((counts.value.compliant / counts.value.all) * 100) : 0,
)

const periodBankDoc = computed(() =>
  (result.value?.periodDocuments ?? []).find((d) => d.key === 'bank_statement_pdf') ?? null,
)

const smallThreshold = computed(() => Number(result.value?.policyMeta?.smallExpenseThreshold || 1000))

const invoiceResultSummary = computed(() => {
  const list = invoiceUploadResults.value
  return {
    total: list.length,
    matched: list.filter((r) => r.outcome === 'matched').length,
    parked: list.filter((r) => r.outcome === 'parked').length,
    stored: list.filter((r) => r.outcome === 'stored').length,
    duplicate: list.filter((r) => r.outcome === 'duplicate').length,
    rejected: list.filter((r) => r.outcome === 'rejected').length,
  }
})

const rows = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  return items.value
    .filter((i) => filter.value === 'all' || statusOf(i) === filter.value)
    .filter((i) => {
      if (quickGap.value === 'missing_xml') {
        return (i.evidenceSlots ?? []).some((s) => s.uploadKind === 'invoice_xml' && s.status !== 'satisfied')
      }
      if (quickGap.value === 'missing_bank') {
        return (i.evidenceSlots ?? []).some((s) => s.uploadKind === 'bank_receipt' && s.status !== 'satisfied')
      }
      return true
    })
    .filter((i) =>
      !kw || [i.summary, i.voucherNo, i.invoiceNumber, i.category, i.scenarioLabel].some((v) =>
        String(v || '').toLowerCase().includes(kw),
      ),
    )
    .sort((a, b) => {
      const rank = (x: ArchiveItem) => (statusOf(x) === 'missing' ? 0 : statusOf(x) === 'questionable' ? 1 : 2)
      const diff = rank(a) - rank(b)
      if (diff !== 0) return diff
      return Math.abs(Number(b.amount)) - Math.abs(Number(a.amount))
    })
})

async function load() {
  loading.value = true
  failed.value = false
  try {
    result.value = await getArchiveChecklist(month.value)
  } catch {
    failed.value = true
    result.value = null
    message.error('加载归档清单失败')
  } finally {
    loading.value = false
  }
}

watch(month, (m) => {
  router.replace({ query: { ...route.query, month: m } })
  load()
})

function handleBack() {
  if (route.query.from === 'reports') {
    router.push({ path: '/reports', query: { month: month.value } })
  } else if (window.history.length > 1) {
    router.back()
  } else {
    router.push({ path: '/vouchers', query: { month: month.value } })
  }
}

function openVoucher(item: ArchiveItem) {
  if (item.id) router.push(`/vouchers/${item.id}`)
}

// ── 批量上传发票 XML / 原件 ──
function openInvoiceBatchDrawer() {
  invoiceDrawerOpen.value = true
}

async function handleInvoiceFiles(fileList: FileList | File[] | null) {
  const files = fileList ? Array.from(fileList) : []
  if (!files.length) return
  invoiceUploading.value = true
  try {
    const res = await uploadInvoiceAttachments(files)
    invoiceUploadResults.value = res
    const matched = res.filter((r) => r.outcome === 'matched').length
    const parked = res.filter((r) => r.outcome === 'parked').length
    const dup = res.filter((r) => r.outcome === 'duplicate').length
    const rej = res.filter((r) => r.outcome === 'rejected').length
    if (matched > 0) {
      message.success(`已自动挂接 ${matched} 份发票原件${parked ? `，${parked} 份待匹配暂存` : ''}`)
    } else if (parked > 0) {
      message.info(`已暂存 ${parked} 份未匹配发票原件，可在发票管理中入账或自动回挂`)
    } else if (dup > 0 && rej === 0) {
      message.info(`共 ${dup} 份文件已上传过，已自动去重`)
    } else {
      message.warning(`处理完成，请查看上传结果明细`)
    }
    await load()
  } catch (err: any) {
    message.error(err?.response?.data?.detail || err?.message || '上传发票原件失败')
  } finally {
    invoiceUploading.value = false
    if (invoiceInputRef.value) invoiceInputRef.value.value = ''
  }
}

function onInvoiceInputChange(e: Event) {
  const input = e.target as HTMLInputElement
  handleInvoiceFiles(input.files)
}

function onInvoiceDrop(e: DragEvent) {
  e.preventDefault()
  invoiceDragOver.value = false
  handleInvoiceFiles(e.dataTransfer?.files || null)
}

async function handleRelinkInvoices() {
  invoiceRelinking.value = true
  try {
    const res = await relinkInvoiceAttachments()
    if (res.relinked > 0) {
      message.success(`已自动回挂 ${res.relinked} 份暂存发票原件`)
      await load()
    } else {
      message.info(`已扫描 ${res.scanned} 份暂存发票原件，暂无新的可匹配台账记录`)
    }
  } catch (err: any) {
    message.error(err?.response?.data?.detail || '自动匹配失败')
  } finally {
    invoiceRelinking.value = false
  }
}

// ── 批量上传银行回单 / 对账单 ──
function openBankBatchDrawer() {
  bankDrawerOpen.value = true
}

async function handleBankFiles(fileList: FileList | File[] | null) {
  const files = fileList ? Array.from(fileList) : []
  if (!files.length) return
  bankUploading.value = true
  try {
    const res = await uploadBankReceipts(files, true)
    bankUploadResult.value = res
    const { matchedCount, parkedCount, statementPdfCount, duplicateCount } = res.summary
    const parts: string[] = []
    if (matchedCount) parts.push(`已匹配流水 ${matchedCount} 笔`)
    if (statementPdfCount) parts.push(`归档对账单 ${statementPdfCount} 份`)
    if (parkedCount) parts.push(`待匹配暂存 ${parkedCount} 笔`)
    if (duplicateCount) parts.push(`去重跳过 ${duplicateCount} 份`)
    if (matchedCount || statementPdfCount) {
      message.success(parts.join('，'))
    } else {
      message.info(parts.join('，') || '上传处理完成')
    }
    await load()
  } catch (err: any) {
    message.error(err?.response?.data?.detail || err?.message || '上传银行回单失败')
  } finally {
    bankUploading.value = false
    if (bankInputRef.value) bankInputRef.value.value = ''
  }
}

function onBankInputChange(e: Event) {
  const input = e.target as HTMLInputElement
  handleBankFiles(input.files)
}

function onBankDrop(e: DragEvent) {
  e.preventDefault()
  bankDragOver.value = false
  handleBankFiles(e.dataTransfer?.files || null)
}

async function handleRelinkBankReceipts() {
  bankRelinking.value = true
  try {
    const res = await relinkBankReceipts()
    if (res.relinked > 0) {
      message.success(`已自动匹配 ${res.relinked} 笔银行回单到流水`)
      await load()
    } else {
      message.info(`已扫描 ${res.scanned} 笔待挂回单，暂无新的可匹配流水`)
    }
  } catch (err: any) {
    message.error(err?.response?.data?.detail || '回单自动匹配失败')
  } finally {
    bankRelinking.value = false
  }
}

// ── 单行槽位点击与单笔附件补传抽屉 ──
async function openEntryAttachmentDrawer(item: ArchiveItem, preferredDocType?: string | null) {
  if (!item.id) return
  activeItem.value = item
  const validTypes = new Set(VOUCHER_ATTACHMENT_TYPE_OPTIONS.map((o) => o.value))
  if (preferredDocType && validTypes.has(preferredDocType as VoucherAttachmentType)) {
    entryDocType.value = preferredDocType as VoucherAttachmentType
  } else {
    const firstMissingSlot = (item.evidenceSlots ?? []).find((s) => s.status !== 'satisfied' && s.suggestedDocType)
    if (firstMissingSlot?.suggestedDocType && validTypes.has(firstMissingSlot.suggestedDocType as VoucherAttachmentType)) {
      entryDocType.value = firstMissingSlot.suggestedDocType as VoucherAttachmentType
    } else {
      entryDocType.value = 'other_receipt'
    }
  }
  entryDrawerOpen.value = true
  await loadEntryAttachments(item.id)
}

async function loadEntryAttachments(entryId: string) {
  entryAttachmentsLoading.value = true
  try {
    const res = await listVoucherAttachments(entryId, false)
    entryAttachments.value = res.items || []
  } catch {
    entryAttachments.value = []
  } finally {
    entryAttachmentsLoading.value = false
  }
}

function onSlotClick(item: ArchiveItem, slot: ArchiveEvidenceSlot) {
  if (slot.status === 'satisfied') {
    openEntryAttachmentDrawer(item)
    return
  }
  if (slot.uploadKind === 'invoice_xml') {
    openInvoiceBatchDrawer()
    return
  }
  if (slot.uploadKind === 'bank_receipt') {
    openBankBatchDrawer()
    return
  }
  openEntryAttachmentDrawer(item, slot.suggestedDocType)
}

async function onEntryFileChange(e: Event) {
  const input = e.target as HTMLInputElement
  const files = input.files ? Array.from(input.files) : []
  if (!files.length || !activeItem.value?.id) return
  entryUploading.value = true
  try {
    const res = await uploadVoucherAttachments(activeItem.value.id, entryDocType.value, files)
    const stored = res.storedCount ?? res.items.filter((i) => i.outcome === 'stored').length
    const dup = res.duplicateCount ?? res.items.filter((i) => i.outcome === 'duplicate').length
    if (stored > 0) {
      message.success(`已上传 ${stored} 份凭证附件`)
    } else if (dup > 0) {
      message.info('该附件已上传过，无需重复归档')
    } else {
      message.warning(res.items[0]?.error || '上传未成功，请检查文件格式')
    }
    await Promise.all([loadEntryAttachments(activeItem.value.id), load()])
  } catch (err: any) {
    message.error(err?.response?.data?.detail || '上传附件失败')
  } finally {
    entryUploading.value = false
    input.value = ''
  }
}

function slotSummaryText(item: ArchiveItem): string {
  const slots = item.evidenceSlots ?? []
  if (!slots.length) return '无需外部单据'
  return slots
    .map((s) => `${s.status === 'satisfied' ? '✓' : s.status === 'missing' ? '✕' : '○'}${s.label}`)
    .join(' / ')
}

function exportCsv() {
  const esc = (v: unknown) => `"${String(v ?? '').replace(/"/g, '""')}"`
  const head = ['凭证号', '日期', '摘要', '业务场景', '金额', '发票号', '单据槽位', '合规状态', '政策依据', '归档说明']
  const body = rows.value.map((i) => {
    const tip = getEvidenceTip(i)
    return [
      i.voucherNo, i.date, i.summary, i.scenarioLabel || i.category, i.amount,
      i.invoiceNumber, slotSummaryText(i), statusBadgeLabel(i), i.policyBasis || '',
      i.missingReason || tip?.tip || '',
    ].map(esc).join(',')
  })
  const blob = new Blob(['\uFEFF' + [head.map(esc).join(','), ...body].join('\n')], { type: 'text/csv;charset=utf-8' })
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = `单据归档清单_${month.value}.csv`
  a.click()
  URL.revokeObjectURL(a.href)
}

async function exportZip() {
  if (exportingZip.value) return
  exportingZip.value = true
  try {
    const blob = await downloadArchivePackageZip(month.value)
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `单据归档包_${month.value}.zip`
    a.click()
    URL.revokeObjectURL(url)
    message.success(`已导出 ${month.value} 归档包（含清单与全部已归档原件）`)
  } catch (err: any) {
    message.error(err?.response?.data?.detail || err?.message || '导出归档包失败')
  } finally {
    exportingZip.value = false
  }
}

const printList = () => window.print()

function outcomeLabel(outcome: string): string {
  const map: Record<string, string> = {
    matched: '已自动挂接',
    parked: '待匹配暂存',
    stored: '已留存',
    stored_statement: '已归档对账单',
    split: '已切分识别',
    duplicate: '重复跳过',
    rejected: '已拒收',
  }
  return map[outcome] || outcome
}

function outcomeTagType(outcome: string): 'success' | 'warning' | 'error' | 'info' | 'default' {
  if (outcome === 'matched' || outcome === 'stored' || outcome === 'stored_statement' || outcome === 'split') return 'success'
  if (outcome === 'parked') return 'warning'
  if (outcome === 'rejected') return 'error'
  return 'default'
}

onMounted(load)
</script>

<template>
  <div class="report-container archive-page">
    <div class="report-header">
      <div class="report-header-left">
        <NButton text class="report-back-btn no-print" @click="handleBack">
          <template #icon><i class="ri-arrow-left-line" /></template>
          {{ route.query.from === 'reports' ? '返回报表中心' : '返回' }}
        </NButton>
        <div class="report-title-section">
          <h2>单据归档清单</h2>
          <p class="report-subtitle">按业务场景逐笔核验发票 XML 原件、银行回单与税前扣除证据链，支持批量上传自动归档</p>
        </div>
      </div>
      <div class="report-header-right no-print">
        <SoloMonthPicker v-model:value="month" :clearable="false" style="width: 150px;" />
        <NButton size="small" :disabled="!rows.length" @click="exportCsv">导出 CSV</NButton>
        <NButton size="small" type="primary" :loading="exportingZip" :disabled="!items.length" @click="exportZip">
          <template #icon><i class="ri-folder-zip-line" /></template>
          一键导出归档包 (ZIP)
        </NButton>
        <NButton size="small" :disabled="!rows.length" @click="printList">打印装订清单</NButton>
      </div>
    </div>

    <NSpin :show="loading">
      <template v-if="result">
        <!-- 统计指标看板 -->
        <NCard :bordered="false" class="report-card">
          <div class="report-summary-row">
            <div class="report-summary-item">
              <span class="report-summary-label">完备归档率</span>
              <span class="report-summary-val" :class="rate === 100 ? 'income' : ''">{{ rate }}%</span>
            </div>
            <button
              type="button"
              class="report-summary-item summary-filter-btn"
              :class="{ 'is-active': filter === 'compliant' }"
              @click="filter = filter === 'compliant' ? 'all' : 'compliant'"
            >
              <span class="report-summary-label">完全合规</span>
              <span class="report-summary-val income">{{ counts.compliant }} 笔</span>
            </button>
            <button
              type="button"
              class="report-summary-item summary-filter-btn"
              :class="{ 'is-active': filter === 'questionable' }"
              @click="filter = filter === 'questionable' ? 'all' : 'questionable'"
            >
              <span class="report-summary-label">建议补原件/回单</span>
              <span class="report-summary-val warning-val">{{ counts.questionable }} 笔</span>
            </button>
            <button
              type="button"
              class="report-summary-item summary-filter-btn"
              :class="{ 'is-active': filter === 'missing' }"
              @click="filter = filter === 'missing' ? 'all' : 'missing'"
            >
              <span class="report-summary-label">待补必传单据</span>
              <span class="report-summary-val expense">{{ counts.missing }} 笔</span>
            </button>
            <div v-if="result.missingAmount !== undefined" class="report-summary-item">
              <span class="report-summary-label">待补票金额</span>
              <span class="report-summary-val expense">{{ formatMoney(result.missingAmount) }}</span>
            </div>
            <button
              type="button"
              class="report-summary-item summary-filter-btn"
              :class="{ 'is-active': filter === 'all' }"
              @click="filter = 'all'; quickGap = 'none'"
            >
              <span class="report-summary-label">本期凭证</span>
              <span class="report-summary-val">{{ counts.all }} 笔</span>
            </button>
          </div>
        </NCard>

        <!-- 批量上传入口 + 期间公共档案条 -->
        <div class="batch-action-bar no-print">
          <div class="batch-upload-group">
            <NButton type="primary" size="small" @click="openInvoiceBatchDrawer">
              <template #icon><i class="ri-file-code-line" /></template>
              批量上传发票 XML / 原件
              <span v-if="result.missingXmlCount" class="btn-count-pill">{{ result.missingXmlCount }} 待补</span>
            </NButton>
            <NButton size="small" @click="openBankBatchDrawer">
              <template #icon><i class="ri-bank-card-line" /></template>
              批量上传银行回单 / 对账单
              <span v-if="result.missingBankReceiptCount" class="btn-count-pill muted">{{ result.missingBankReceiptCount }} 建议补</span>
            </NButton>
          </div>

          <div class="period-archive-group">
            <button
              v-if="periodBankDoc"
              type="button"
              class="period-doc-pill"
              :class="periodBankDoc.status === 'archived' ? 'is-done' : 'is-pending'"
              @click="openBankBatchDrawer"
            >
              <i :class="periodBankDoc.status === 'archived' ? 'ri-checkbox-circle-fill' : 'ri-error-warning-line'" />
              <span>{{ month }} 银行对账单：{{ periodBankDoc.status === 'archived' ? `已归档 ${periodBankDoc.count} 份` : '未上传' }}</span>
            </button>

            <NTooltip v-if="result.parkedInvoiceCount" trigger="hover">
              <template #trigger>
                <NButton size="tiny" quaternary type="warning" :loading="invoiceRelinking" @click="handleRelinkInvoices">
                  暂存发票原件 {{ result.parkedInvoiceCount }} 份 · 重试匹配
                </NButton>
              </template>
              已上传但尚未匹配到发票台账的 XML 原件，点击可重新按发票号自动挂接
            </NTooltip>

            <NTooltip v-if="result.parkedBankReceiptCount" trigger="hover">
              <template #trigger>
                <NButton size="tiny" quaternary type="warning" :loading="bankRelinking" @click="handleRelinkBankReceipts">
                  暂存银行回单 {{ result.parkedBankReceiptCount }} 笔 · 重试匹配
                </NButton>
              </template>
              已切分识别但尚未匹配到银行流水的电子回单，导入流水后点击可自动回挂
            </NTooltip>
          </div>
        </div>

        <!-- 2026 归档政策与证据链指引（默认收起） -->
        <div class="guide-banner no-print">
          <div class="guide-header" @click="showGuide = !showGuide">
            <div class="guide-title">
              <i class="ri-shield-check-line guide-icon" />
              <span>2026 归档政策依据与常见业务避坑指引</span>
              <span class="policy-tags-inline">财会〔2025〕9号 · 国税公告2018年第28号 · 财税公告2026年第10号 · 财政部令第79号</span>
            </div>
            <NButton text size="tiny" class="guide-toggle">
              {{ showGuide ? '收起指南' : '展开指南' }}
              <i :class="showGuide ? 'ri-arrow-up-s-line' : 'ri-arrow-down-s-line'" />
            </NButton>
          </div>
          <div v-show="showGuide" class="guide-content">
            <div class="guide-grid">
              <div class="guide-item">
                <div class="guide-item-title">
                  <span class="badge xml">数电票原件</span>
                  <strong>发票 XML 原件归档（财会〔2025〕9号）</strong>
                </div>
                <p class="guide-item-rule"><strong>归档要件：</strong>含税务机关数字签名的数电票 XML 文件（PDF/OFD 仅作版式阅读件）。</p>
                <p class="guide-item-tip">可直接从电子税务局批量下载 `dzfp_*.zip` 压缩包，点击上方「批量上传发票 XML」一键自动匹配挂接。</p>
              </div>

              <div class="guide-item">
                <div class="guide-item-title">
                  <span class="badge small">小额起征点</span>
                  <strong>个人零星支出 ≤ {{ smallThreshold }} 元（财税公告2026年第10号）</strong>
                </div>
                <p class="guide-item-rule"><strong>归档要件：</strong>2026 年起向个人按次零星采购 {{ smallThreshold }} 元以下，可凭收款凭据（写明姓名、身份证号、项目、金额）+ 付款记录扣除。</p>
                <p class="guide-item-tip">注意：向企业/单位采购无论金额大小均须取得发票；超限额无票支出汇算清缴前须纳税调增。</p>
              </div>

              <div class="guide-item">
                <div class="guide-item-title">
                  <span class="badge boss">老板垫资 &amp; 报销</span>
                  <strong>公私隔离与资金流证据链（28号公告第7条）</strong>
                </div>
                <p class="guide-item-rule"><strong>归档要件：</strong>公司抬头合规发票 + 个人支付截图/报销单 + 公户还款或发薪回单。</p>
                <p class="guide-item-tip">公司归还老板垫付时附公转私回单与原发票对应，防范被税局认定为个人分红补缴 20% 个税。</p>
              </div>

              <div class="guide-item">
                <div class="guide-item-title">
                  <span class="badge purchase">银行回单 &amp; 保管期限</span>
                  <strong>对公回单 + 月度对账单（财政部令第79号）</strong>
                </div>
                <p class="guide-item-rule"><strong>归档要件：</strong>原始凭证与记账凭证保管 30 年，月度银行对账单保管 10 年；大额技术/咨询外包（≥5000元）另附合同与交付物。</p>
                <p class="guide-item-tip">网银下载的多联回单 PDF 或 ZIP 可直接批量上传，系统自动切图、识别并匹配对应银行流水。</p>
              </div>
            </div>
          </div>
        </div>

        <!-- 单据列表卡片 -->
        <template v-if="items.length">
          <NCard :bordered="false" class="report-card">
            <div class="toolbar no-print">
              <div class="toolbar-left">
                <NRadioGroup v-model:value="filter" size="small">
                  <NRadioButton value="all">全部 ({{ counts.all }})</NRadioButton>
                  <NRadioButton value="missing">待补 ({{ counts.missing }})</NRadioButton>
                  <NRadioButton value="questionable">建议完善 ({{ counts.questionable }})</NRadioButton>
                  <NRadioButton value="compliant">合规 ({{ counts.compliant }})</NRadioButton>
                </NRadioGroup>
                <NButton
                  size="small"
                  :type="quickGap === 'missing_xml' ? 'primary' : 'default'"
                  :secondary="quickGap === 'missing_xml'"
                  @click="quickGap = quickGap === 'missing_xml' ? 'none' : 'missing_xml'"
                >
                  缺发票/XML ({{ result.missingXmlCount || 0 }})
                </NButton>
                <NButton
                  size="small"
                  :type="quickGap === 'missing_bank' ? 'primary' : 'default'"
                  :secondary="quickGap === 'missing_bank'"
                  @click="quickGap = quickGap === 'missing_bank' ? 'none' : 'missing_bank'"
                >
                  缺银行回单 ({{ result.missingBankReceiptCount || 0 }})
                </NButton>
              </div>
              <NInput v-model:value="keyword" size="small" clearable placeholder="搜索凭证号 / 摘要 / 场景 / 发票号" style="width: 260px;" />
            </div>

            <div class="report-table-wrapper">
              <table class="report-table archive-table">
                <thead>
                  <tr>
                    <th style="width: 138px;">凭证 / 日期</th>
                    <th style="min-width: 200px;">摘要与业务场景</th>
                    <th style="text-align: right; width: 96px;">金额</th>
                    <th style="min-width: 210px;">单据槽位（点击可补传）</th>
                    <th style="min-width: 200px;">归档状态与说明</th>
                    <th class="no-print" style="width: 108px;">操作</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="(item, i) in rows" :key="item.id || i">
                    <td>
                      <div class="voucher-no-cell">{{ item.voucherNo || '—' }}</div>
                      <div class="sub">{{ formatDate(item.date) }}</div>
                    </td>
                    <td class="summary-cell">
                      <div>{{ item.summary }}</div>
                      <div class="meta-row">
                        <span v-if="item.scenarioLabel" class="scenario-pill">{{ item.scenarioLabel }}</span>
                        <span v-if="item.invoiceNumber" class="sub mono-sub">票号 {{ item.invoiceNumber }}</span>
                      </div>
                    </td>
                    <td class="amount-cell">{{ formatMoney(item.amount) }}</td>
                    <td>
                      <div v-if="(item.evidenceSlots || []).length" class="slots-wrap">
                        <NTooltip v-for="slot in item.evidenceSlots" :key="slot.key" trigger="hover">
                          <template #trigger>
                            <button
                              type="button"
                              class="slot-chip"
                              :class="`is-${slot.status}`"
                              @click="onSlotClick(item, slot)"
                            >
                              <i
                                :class="
                                  slot.status === 'satisfied'
                                    ? 'ri-check-line'
                                    : slot.status === 'missing'
                                      ? 'ri-close-line'
                                      : 'ri-add-line'
                                "
                              />
                              <span>{{ slot.label }}</span>
                            </button>
                          </template>
                          <div class="tip-popover-content">
                            {{ slot.hint || (slot.status === 'satisfied' ? `已归档：${slot.satisfiedBy || slot.label}` : `点击上传${slot.label}`) }}
                          </div>
                        </NTooltip>
                      </div>
                      <span v-else class="sub">内部自制凭证，无需外部原件</span>
                    </td>
                    <td>
                      <NSpace align="center" size="small">
                        <NTag size="small" :type="STATUS_TAG[statusOf(item)].type" :bordered="false" round>
                          {{ statusBadgeLabel(item) }}
                        </NTag>
                        <NTag v-if="item.riskTag" size="small" type="error" :bordered="false" round>{{ item.riskTag }}</NTag>
                        <NTooltip v-if="statusOf(item) !== 'compliant' && getEvidenceTip(item)" trigger="hover">
                          <template #trigger>
                            <span class="evidence-pill" :class="getEvidenceTip(item)?.level">
                              <i class="ri-lightbulb-line" />
                              {{ getEvidenceTip(item)?.tag }}
                            </span>
                          </template>
                          <div class="tip-popover-content">{{ getEvidenceTip(item)?.tip }}</div>
                        </NTooltip>
                      </NSpace>
                      <div v-if="item.missingReason" class="reason-sub" :class="{ 'is-missing': statusOf(item) === 'missing' }">
                        {{ item.missingReason }}
                      </div>
                      <div v-if="item.policyBasis" class="policy-sub">{{ item.policyBasis }}</div>
                    </td>
                    <td class="no-print">
                      <NSpace size="small">
                        <NButton v-if="item.id" text type="primary" size="small" @click="openEntryAttachmentDrawer(item)">
                          {{ item.attachmentCount ? `附件(${item.attachmentCount})` : '补传' }}
                        </NButton>
                        <NButton v-if="item.id" text size="small" @click="openVoucher(item)">凭证</NButton>
                      </NSpace>
                    </td>
                  </tr>
                  <tr v-if="!rows.length">
                    <td colspan="6" class="sub" style="text-align: center; padding: 24px;">没有符合条件的单据</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </NCard>

          <!-- 打印装订专用核对栏 -->
          <div class="print-binding-checklist only-print">
            <div class="print-checklist-title">记账凭证装订自查与签核表（财会〔2020〕6号 / 财政部令第79号）</div>
            <div class="print-checklist-grid">
              <div class="print-checklist-item">□ 数电票 XML 原件已归档校验，发票抬头与税号核验无误</div>
              <div class="print-checklist-item">□ 费用报销与老板垫付已附转账回单/支付截图及业务说明</div>
              <div class="print-checklist-item">□ 大额技术服务、外包采购已归档银行回单、合同与交付成果</div>
              <div class="print-checklist-item">□ 银行电子回单与当月标准对账单已核对归档（保管 10 年）</div>
            </div>
            <div class="print-signature-row">
              <span>装订经手人：____________</span>
              <span>财务复核人：____________</span>
              <span>档案归档日期：____年__月__日</span>
            </div>
          </div>
        </template>

        <div v-else class="empty-section">
          <SoloEmpty
            title="该月份没有记账数据"
            description="没有已过账凭证就无需归档自查。换一个有凭证的月份，或先完成记账与过账。"
            icon="ri-archive-line"
          />
        </div>
      </template>
      <div v-else-if="failed" class="empty-section">
        <SoloEmpty title="归档清单加载失败" description="请检查网络后重试。" icon="ri-error-warning-line">
          <template #action><NButton size="small" @click="load">重试</NButton></template>
        </SoloEmpty>
      </div>
    </NSpin>

    <!-- 抽屉 1：批量上传发票 XML / 原件 -->
    <NDrawer v-model:show="invoiceDrawerOpen" :width="520" placement="right">
      <NDrawerContent title="批量上传发票 XML / 电子原件" closable>
        <NAlert type="info" :bordered="false" style="margin-bottom: 14px;">
          支持直接拖入电子税务局导出的 <strong>ZIP 压缩包</strong>（如 <code>dzfp_*.zip</code>）或多份 <strong>XML / OFD / PDF</strong> 文件。系统会按发票号自动匹配台账并挂接到对应凭证，原件不可篡改归档（财会〔2025〕9号）。
        </NAlert>

        <div
          class="dropzone"
          :class="{ 'is-over': invoiceDragOver }"
          @click="invoiceInputRef?.click()"
          @dragover.prevent="invoiceDragOver = true"
          @dragleave="invoiceDragOver = false"
          @drop="onInvoiceDrop"
        >
          <input
            ref="invoiceInputRef"
            type="file"
            multiple
            accept=".xml,.zip,.ofd,.pdf"
            style="display: none;"
            @change="onInvoiceInputChange"
          />
          <i class="ri-file-code-line dropzone-icon" />
          <div class="dropzone-title">{{ invoiceUploading ? '正在解析并自动匹配发票原件…' : '点击选择或拖入发票 XML / ZIP / OFD / PDF' }}</div>
          <div class="dropzone-sub">支持一次多选，单文件上限 20MB，自动 SHA-256 防重</div>
        </div>

        <div v-if="invoiceUploadResults.length" class="upload-result-box">
          <div class="result-summary-line">
            <span>本次处理 <strong>{{ invoiceResultSummary.total }}</strong> 份：</span>
            <NTag size="small" type="success" :bordered="false">已挂接 {{ invoiceResultSummary.matched }}</NTag>
            <NTag v-if="invoiceResultSummary.parked" size="small" type="warning" :bordered="false">暂存待匹配 {{ invoiceResultSummary.parked }}</NTag>
            <NTag v-if="invoiceResultSummary.duplicate" size="small" :bordered="false">重复跳过 {{ invoiceResultSummary.duplicate }}</NTag>
            <NTag v-if="invoiceResultSummary.rejected" size="small" type="error" :bordered="false">拒收 {{ invoiceResultSummary.rejected }}</NTag>
          </div>

          <div class="result-list">
            <div v-for="(item, idx) in invoiceUploadResults" :key="idx" class="result-row">
              <div class="result-row-main">
                <span class="result-fname">{{ item.fileName }}</span>
                <NTag size="tiny" :type="outcomeTagType(item.outcome)" :bordered="false">
                  {{ outcomeLabel(item.outcome) }}
                </NTag>
              </div>
              <div v-if="item.invoiceNumber" class="sub mono-sub">发票号：{{ item.invoiceNumber }}</div>
              <div v-if="item.error" class="result-err">{{ item.error }}</div>
              <div v-for="(w, wi) in item.warnings" :key="wi" class="result-warn">{{ w }}</div>
            </div>
          </div>
        </div>

        <div class="drawer-footer-actions">
          <NButton size="small" :loading="invoiceRelinking" @click="handleRelinkInvoices">
            重新自动匹配暂存原件
          </NButton>
          <NButton size="small" text type="primary" @click="router.push('/invoices/receivables')">
            前往发票管理 →
          </NButton>
        </div>
      </NDrawerContent>
    </NDrawer>

    <!-- 抽屉 2：批量上传银行回单 / 标准对账单 -->
    <NDrawer v-model:show="bankDrawerOpen" :width="520" placement="right">
      <NDrawerContent title="批量上传银行回单 / 月度对账单" closable>
        <NAlert type="info" :bordered="false" style="margin-bottom: 14px;">
          支持网银导出的 <strong>ZIP 压缩包、多联回单 PDF、月度标准对账单 PDF 或单张回单图片</strong>。系统自动切分多联回单、提取要素并匹配对应银行流水；月度对账单自动归入期间档案目录。
        </NAlert>

        <div
          class="dropzone"
          :class="{ 'is-over': bankDragOver }"
          @click="bankInputRef?.click()"
          @dragover.prevent="bankDragOver = true"
          @dragleave="bankDragOver = false"
          @drop="onBankDrop"
        >
          <input
            ref="bankInputRef"
            type="file"
            multiple
            :accept="BANK_RECEIPT_ACCEPT"
            style="display: none;"
            @change="onBankInputChange"
          />
          <i class="ri-bank-card-line dropzone-icon" />
          <div class="dropzone-title">{{ bankUploading ? '正在切图识别并自动匹配银行流水…' : '点击选择或拖入银行回单 / 对账单（ZIP / PDF / 图片）' }}</div>
          <div class="dropzone-sub">多联 PDF 自动保留原始母件并逐笔切分，自动防重</div>
        </div>

        <div v-if="bankUploadResult" class="upload-result-box">
          <div class="result-summary-line">
            <NTag size="small" type="success" :bordered="false">已匹配流水 {{ bankUploadResult.summary.matchedCount }} 笔</NTag>
            <NTag v-if="bankUploadResult.summary.statementPdfCount" size="small" type="info" :bordered="false">
              期间对账单 {{ bankUploadResult.summary.statementPdfCount }} 份
            </NTag>
            <NTag v-if="bankUploadResult.summary.parkedCount" size="small" type="warning" :bordered="false">
              待匹配暂存 {{ bankUploadResult.summary.parkedCount }} 笔
            </NTag>
            <NTag v-if="bankUploadResult.summary.duplicateCount" size="small" :bordered="false">
              重复跳过 {{ bankUploadResult.summary.duplicateCount }}
            </NTag>
            <NTag v-if="bankUploadResult.summary.rejectedCount" size="small" type="error" :bordered="false">
              拒收 {{ bankUploadResult.summary.rejectedCount }}
            </NTag>
          </div>

          <div class="result-list">
            <div v-for="(f, idx) in bankUploadResult.files" :key="idx" class="result-row">
              <div class="result-row-main">
                <span class="result-fname">{{ f.fileName }}</span>
                <NTag size="tiny" :type="outcomeTagType(f.outcome)" :bordered="false">
                  {{ outcomeLabel(f.outcome) }}
                </NTag>
              </div>
              <div v-if="f.sliceCount" class="sub">切分 {{ f.sliceCount }} 笔，新建 {{ f.createdCount ?? 0 }} 笔回单</div>
              <div v-if="f.periods?.length" class="sub">覆盖期间：{{ f.periods.join('、') }}</div>
              <div v-if="f.error" class="result-err">{{ f.error }}</div>
            </div>
          </div>
        </div>

        <div class="drawer-footer-actions">
          <NButton size="small" :loading="bankRelinking" @click="handleRelinkBankReceipts">
            重新自动匹配待挂回单
          </NButton>
          <NButton size="small" text type="primary" @click="router.push('/bank')">
            前往银行流水手动绑定 →
          </NButton>
        </div>
      </NDrawerContent>
    </NDrawer>

    <!-- 抽屉 3：单笔凭证快捷补传附件 -->
    <NDrawer v-model:show="entryDrawerOpen" :width="480" placement="right">
      <NDrawerContent :title="activeItem ? `补传附件 · ${activeItem.voucherNo || activeItem.summary}` : '凭证附件'" closable>
        <template v-if="activeItem">
          <div class="entry-drawer-meta">
            <div class="entry-drawer-title">{{ activeItem.summary }}</div>
            <div class="sub">{{ formatDate(activeItem.date) }} · {{ formatMoney(activeItem.amount) }} · {{ activeItem.scenarioLabel || activeItem.category }}</div>
          </div>

          <div class="entry-upload-box">
            <div class="entry-upload-row">
              <NSelect
                v-model:value="entryDocType"
                size="small"
                :options="VOUCHER_ATTACHMENT_TYPE_OPTIONS"
                style="flex: 1;"
              />
              <NButton size="small" type="primary" :loading="entryUploading" @click="entryFileInputRef?.click()">
                选择文件上传
              </NButton>
              <input
                ref="entryFileInputRef"
                type="file"
                multiple
                :accept="VOUCHER_ATTACHMENT_ACCEPT"
                style="display: none;"
                @change="onEntryFileChange"
              />
            </div>
            <div class="sub" style="margin-top: 6px;">
              支持 PDF / OFD / PNG / JPG / WEBP（如需上传数电票 XML 或批量回单，请使用页面顶部批量入口）
            </div>
          </div>

          <div class="entry-att-section">
            <div class="entry-att-header">已关联原件（{{ entryAttachments.length }}）</div>
            <NSpin :show="entryAttachmentsLoading">
              <div v-if="entryAttachments.length" class="result-list">
                <div v-for="att in entryAttachments" :key="att.id" class="result-row">
                  <div class="result-row-main">
                    <span class="result-fname">{{ att.fileName }}</span>
                    <NTag size="tiny" type="success" :bordered="false">
                      {{ voucherAttachmentTypeLabel(att.documentType) }}
                    </NTag>
                  </div>
                  <div class="sub">
                    来源：{{ att.relation === 'invoice' ? '关联发票' : att.relation === 'bank_statement' ? '关联银行流水' : '凭证直传' }}
                  </div>
                </div>
              </div>
              <div v-else class="sub" style="padding: 16px 0;">暂未关联任何原件</div>
            </NSpin>
          </div>

          <div class="drawer-footer-actions">
            <NButton size="small" text type="primary" @click="openVoucher(activeItem)">
              打开完整凭证详情 →
            </NButton>
          </div>
        </template>
      </NDrawerContent>
    </NDrawer>
  </div>
</template>

<style scoped>
.empty-section {
  margin-top: 16px;
  padding: 48px;
  background: var(--solo-bg-card);
  border: 1px dashed var(--solo-border);
  border-radius: var(--solo-radius-lg);
  display: flex;
  justify-content: center;
}
.toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 12px;
}
.toolbar-left {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.sub { font-size: 12px; color: var(--solo-text-muted); }
.warning-val { color: var(--solo-warning, #d97706); }

.batch-action-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
  padding: 12px 16px;
  margin-bottom: 16px;
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg);
}
.batch-upload-group {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.btn-count-pill {
  margin-left: 6px;
  padding: 0 6px;
  border-radius: 10px;
  font-size: 11px;
  background: rgba(255, 255, 255, 0.22);
}
.btn-count-pill.muted {
  background: var(--solo-bg-elevated);
  color: var(--solo-warning, #d97706);
}
.period-archive-group {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.period-doc-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 12px;
  border: 1px solid transparent;
  cursor: pointer;
  background: var(--solo-bg-elevated);
}
.period-doc-pill.is-done {
  color: #15803d;
  background: #f0fdf4;
  border-color: #bbf7d0;
}
.period-doc-pill.is-pending {
  color: #b45309;
  background: #fffbeb;
  border-color: #fde68a;
}

.voucher-no-cell {
  font-family: var(--solo-font-mono);
  font-size: 12.5px;
  font-weight: 500;
  color: var(--solo-text-primary);
  white-space: nowrap;
}
.archive-table .summary-cell {
  min-width: 200px;
  line-height: 1.45;
  word-break: break-word;
}
.meta-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 4px;
}
.scenario-pill {
  display: inline-block;
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--solo-bg-elevated);
  color: var(--solo-text-secondary);
}
.mono-sub {
  font-family: var(--solo-font-mono);
  word-break: break-all;
}

/* 单据槽位胶囊 */
.slots-wrap {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.slot-chip {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  font-size: 11.5px;
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid transparent;
  cursor: pointer;
  transition: opacity 0.15s ease;
}
.slot-chip:hover { opacity: 0.85; }
.slot-chip.is-satisfied {
  background: #f0fdf4;
  color: #15803d;
  border-color: #bbf7d0;
}
.slot-chip.is-missing {
  background: #fef2f2;
  color: #dc2626;
  border-color: #fecaca;
}
.slot-chip.is-recommended {
  background: #fffbeb;
  color: #b45309;
  border-color: #fde68a;
}

.reason-sub {
  margin-top: 4px;
  font-size: 12px;
  line-height: 1.4;
  color: var(--solo-text-muted);
}
.reason-sub.is-missing {
  color: var(--solo-expense);
}
.policy-sub {
  margin-top: 2px;
  font-size: 11px;
  color: var(--solo-text-muted);
  opacity: 0.85;
}
.summary-filter-btn {
  border: 1px solid transparent;
  background: transparent;
  border-radius: var(--solo-radius-sm);
  padding: 6px 10px;
  cursor: pointer;
  text-align: left;
  transition: background-color 0.15s ease, border-color 0.15s ease;
}
.summary-filter-btn:hover {
  background: var(--solo-bg-hover, var(--solo-bg-elevated));
}
.summary-filter-btn.is-active {
  background: var(--solo-bg-blue-soft);
  border-color: rgba(23, 71, 176, 0.22);
}

/* 指南卡片样式 */
.guide-banner {
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-lg);
  margin-bottom: 16px;
  overflow: hidden;
}
.guide-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 12px 16px;
  cursor: pointer;
  background: var(--solo-bg-elevated);
  gap: 8px;
}
.guide-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  font-weight: 600;
  color: var(--solo-text-primary);
  flex-wrap: wrap;
}
.policy-tags-inline {
  font-size: 11.5px;
  font-weight: 400;
  color: var(--solo-text-muted);
}
.guide-icon {
  font-size: 16px;
  color: var(--solo-primary);
}
.guide-toggle {
  font-size: 12px;
  color: var(--solo-text-secondary);
}
.guide-content {
  padding: 14px 16px 16px 16px;
  border-top: 1px solid var(--solo-border);
}
.guide-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}
@media (max-width: 720px) {
  .guide-grid { grid-template-columns: 1fr; }
}
.guide-item {
  background: var(--solo-bg);
  border: 1px solid var(--solo-border-subtle, var(--solo-border));
  border-radius: var(--solo-radius-md);
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.guide-item-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
}
.badge {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 4px;
  font-weight: 500;
}
.badge.xml { background: #eff6ff; color: #1d4ed8; }
.badge.boss { background: #e0f2fe; color: #0284c7; }
.badge.purchase { background: #fef3c7; color: #d97706; }
.badge.small { background: #f0fdf4; color: #15803d; }

.guide-item-rule {
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--solo-text-primary);
}
.guide-item-tip {
  margin: 0;
  font-size: 11px;
  line-height: 1.5;
  color: var(--solo-text-muted);
}

/* 抽屉上传区 */
.dropzone {
  border: 1.5px dashed var(--solo-border);
  border-radius: var(--solo-radius-lg);
  padding: 28px 16px;
  text-align: center;
  cursor: pointer;
  background: var(--solo-bg-elevated);
  transition: border-color 0.15s ease, background-color 0.15s ease;
}
.dropzone:hover,
.dropzone.is-over {
  border-color: var(--solo-primary);
  background: var(--solo-bg-blue-soft, #eff6ff);
}
.dropzone-icon {
  font-size: 28px;
  color: var(--solo-primary);
  display: block;
  margin-bottom: 8px;
}
.dropzone-title {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--solo-text-primary);
}
.dropzone-sub {
  margin-top: 4px;
  font-size: 12px;
  color: var(--solo-text-muted);
}
.upload-result-box {
  margin-top: 16px;
  padding: 12px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-md);
  background: var(--solo-bg);
}
.result-summary-line {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 12.5px;
  margin-bottom: 10px;
}
.result-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 300px;
  overflow-y: auto;
}
.result-row {
  padding: 8px 10px;
  border-radius: var(--solo-radius-sm);
  background: var(--solo-bg-card);
  border: 1px solid var(--solo-border-subtle, var(--solo-border));
}
.result-row-main {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}
.result-fname {
  font-size: 12.5px;
  font-weight: 500;
  word-break: break-all;
}
.result-err { font-size: 11.5px; color: #dc2626; margin-top: 2px; }
.result-warn { font-size: 11.5px; color: #b45309; margin-top: 2px; }
.drawer-footer-actions {
  margin-top: 16px;
  padding-top: 12px;
  border-top: 1px solid var(--solo-border);
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.entry-drawer-meta {
  padding: 10px 12px;
  background: var(--solo-bg-elevated);
  border-radius: var(--solo-radius-md);
  margin-bottom: 14px;
}
.entry-drawer-title {
  font-size: 13.5px;
  font-weight: 600;
  margin-bottom: 2px;
}
.entry-upload-box {
  padding: 12px;
  border: 1px solid var(--solo-border);
  border-radius: var(--solo-radius-md);
  margin-bottom: 16px;
}
.entry-upload-row {
  display: flex;
  gap: 8px;
  align-items: center;
}
.entry-att-header {
  font-size: 13px;
  font-weight: 600;
  margin-bottom: 8px;
}

.evidence-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 12px;
  cursor: help;
}
.evidence-pill.warning { background: #fef3c7; color: var(--solo-warning); }
.evidence-pill.info { background: #eff6ff; color: #1d4ed8; }
.tip-popover-content { max-width: 260px; font-size: 12px; line-height: 1.5; }

.only-print { display: none; }
@media print {
  .no-print { display: none !important; }
  .only-print { display: block !important; }
  .print-binding-checklist {
    margin-top: 24px;
    padding-top: 16px;
    border-top: 1px solid #333;
    page-break-inside: avoid;
  }
  .print-checklist-title { font-size: 14px; font-weight: bold; margin-bottom: 8px; }
  .print-checklist-grid {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 6px;
    font-size: 12px;
    margin-bottom: 16px;
  }
  .print-signature-row {
    display: flex;
    justify-content: space-between;
    font-size: 12px;
    margin-top: 12px;
  }
}
</style>
