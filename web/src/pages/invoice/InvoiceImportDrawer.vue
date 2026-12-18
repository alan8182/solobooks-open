<!-- Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0. -->
<script setup lang="ts">
import { ref, h, computed, watch } from 'vue'
import { useRouter } from 'vue-router'
import {
  NAlert, NButton, NCheckbox, NDataTable, NSelect, NSpace, NSpin, NTag, useMessage,
} from 'naive-ui'
import * as XLSX from 'xlsx'
import { readFileAsArrayBuffer } from '@/utils/workbookFile'
import { parseInvoiceRows, importInvoices } from '@/api/invoice'
import { relinkInvoiceAttachments, uploadInvoiceAttachments } from '@/api/invoices'
import type { InvoiceImportRow } from '@/api/invoices'
import {
  formatClosedPeriodBackfillNotice,
  formatClosedPeriodVatWarning,
  formatMonthSpan,
  formatPreOpeningSummaryText,
  invoiceBackfillPayload,
  invoiceCategoryPayload,
  invoiceFileRejection,
  invoicePreviewRow,
  isInvoiceRowImportable,
  preOpeningCutoffLabel,
  preOpeningRowTagText,
  summarizePreOpeningRows,
} from '@/utils/invoiceImport'
import { formatMoney } from '@/utils/format'
import { isMatchedOrDuplicateOnly, matchedUploadNotice, summarizeUploadResults } from '@/utils/invoiceAttachments'
import { SoloDrawer } from '@/components/ui'
import FileDropzone from '@/components/business/FileDropzone.vue'
import GuideTrigger from '@/components/business/GuideTrigger.vue'
import GuideEntryLink from '@/components/business/GuideEntryLink.vue'
import MailInboxCard from '@/components/business/MailInboxCard.vue'
import OpeningGateAlert from '@/components/business/OpeningGateAlert.vue'
import { useAuthStore } from '@/stores/auth'

const props = defineProps<{
  show: boolean
}>()

const emit = defineEmits<{
  'update:show': [val: boolean]
  success: []
}>()

const message = useMessage()
const router = (() => {
  try {
    return useRouter()
  } catch {
    return null
  }
})()
const authStore = (() => {
  try {
    return useAuthStore()
  } catch {
    return null
  }
})()
const openingBlocked = computed(() => Boolean(authStore?.openingBalanceRequired))

function goToCompanySettings() {
  emit('update:show', false)
  const companyId = authStore?.currentCompanyId
  const target = { path: '/mine/companies', query: companyId ? { edit: companyId } : {} }
  if (router?.push) {
    void router.push(target)
  } else if (typeof window !== 'undefined') {
    const query = companyId ? `?edit=${encodeURIComponent(companyId)}` : ''
    window.location.assign(`/mine/companies${query}`)
  }
}

function goToOpeningSetup() {
  emit('update:show', false)
  if (router?.push) {
    void router.push('/mine/opening')
  } else if (typeof window !== 'undefined') {
    window.location.assign('/mine/opening')
  }
}

type Step = 'upload' | 'mapping' | 'preview'
const step = ref<Step>('upload')
const loading = ref(false)
const importing = ref(false)

// Excel raw data
const excelRows = ref<any[]>([])
const excelColumns = ref<string[]>([])
const columnMapping = ref<Record<string, string>>({})

// Validated rows
const classifiedRows = ref<any[]>([])
const openingDate = ref<string | null>(null)
const bookStartDate = ref<string | null>(null)
const cutoffDate = ref<string | null>(null)
const cutoffKind = ref<string | null>(null)
const backfillDate = ref<string | null>(null)
const preOpeningHint = ref('')
const previewFromMapping = ref(false)

const directionOptions = [
  { label: '进项 (支出)', value: 'expense' },
  { label: '销项 (收入)', value: 'income' },
  { label: '资本与往来', value: 'owner_transfer' },
]

const SYSTEM_FIELDS = [
  { label: '忽略', value: '' },
  { label: '发票号码', value: 'invoice_number' },
  { label: '发票代码', value: 'invoice_code' },
  { label: '开票日期', value: 'invoice_date' },
  { label: '销售方名称', value: 'seller_name' },
  { label: '销售方税号', value: 'seller_tax_id' },
  { label: '购买方名称', value: 'buyer_name' },
  { label: '购买方税号', value: 'buyer_tax_id' },
  { label: '金额 (不含税)', value: 'amount' },
  { label: '税额', value: 'tax_amount' },
  { label: '税率', value: 'tax_rate' },
  { label: '价税合计', value: 'total_amount' },
  { label: '货物或应税劳务', value: 'item_name' },
  { label: '规格型号', value: 'specification' },
  { label: '单位', value: 'unit' },
  { label: '数量', value: 'quantity' },
  { label: '单价', value: 'unit_price' },
  { label: '备注', value: 'remark' },
]

// 税务局全量发票查询导出标准列名（精确匹配）
const TAX_BUREAU_MAP: Record<string, string> = {
  '序号': '',
  '发票代码': 'invoice_code',
  '发票号码': 'invoice_number',
  '数电发票号码': 'invoice_number',
  '销售方识别号': 'seller_tax_id',
  '销售方名称': 'seller_name',
  '购买方识别号': 'buyer_tax_id',
  '购买方名称': 'buyer_name',
  '开票日期': 'invoice_date',
  '税收分类编码': '',
  '特定业务类型': '',
  '货物或应税劳务名称': 'item_name',
  '规格型号': 'specification',
  '单位': 'unit',
  '数量': 'quantity',
  '单价': 'unit_price',
  '金额': 'amount',
  '税率': 'tax_rate',
  '税额': 'tax_amount',
  '价税合计': 'total_amount',
  '发票来源': 'invoice_source',
  '发票票种': 'invoice_type',
  '发票状态': 'invoice_status',
  '是否正数发票': '',
  '发票风险等级': '',
  '开票人': 'drawer',
  '备注': 'remark',
}

watch(() => props.show, (val) => {
  if (val) {
    reset()
  }
})

function reset() {
  step.value = 'upload'
  excelRows.value = []
  excelColumns.value = []
  columnMapping.value = {}
  classifiedRows.value = []
  openingDate.value = null
  bookStartDate.value = null
  cutoffDate.value = null
  cutoffKind.value = null
  backfillDate.value = null
  preOpeningHint.value = ''
  previewFromMapping.value = false
  loading.value = false
  importing.value = false
}

// 邮件收件箱「导入」：只接受发票类附件（卡片已按 kinds 过滤，这里是最后防线）
function handleInboxImport({ kind, file }: { kind: string; file: File }) {
  if (kind !== 'invoice') {
    message.warning('这份附件不是发票表格，请在月度结账向导里导入')
    return
  }
  // 数电票原件（电子凭证会计数据标准）：XML/ZIP 走原件归档通道
  const ext = (file.name.split('.').pop() || '').toLowerCase()
  if (ext === 'xml' || ext === 'zip' || ext === 'ofd') {
    handleXmlFile(file)
    return
  }
  handleFile(file)
}

async function handleFile(file: File) {
  loading.value = true
  try {
    const data = new Uint8Array(await readFileAsArrayBuffer(file))
    const workbook = XLSX.read(data, { type: 'array' })
    const sheet = workbook.Sheets[workbook.SheetNames[0]]
    const json = XLSX.utils.sheet_to_json(sheet, { defval: '' })
    if (json.length === 0) {
      message.warning('Excel 文件为空')
      return
    }
    const columns = Object.keys(json[0] as any)
    // 银行流水/资金明细不能走发票导入：模糊映射会把余额当金额。
    // 这里允许用户手动映射，所以只拦明确像流水的文件。
    const rejection = invoiceFileRejection(columns, { allowManualMapping: true })
    if (rejection) {
      message.error(rejection)
      return
    }
    excelColumns.value = columns
    excelRows.value = json as any[]

    const map: Record<string, string> = {}
    for (const col of excelColumns.value) {
      if (TAX_BUREAU_MAP[col] !== undefined) {
        map[col] = TAX_BUREAU_MAP[col]
      } else {
        const lc = col.toLowerCase()
        if (/数电发票号码|数电号码|发票号码|发票代码|invoice.*no|invoice.*num|发票编号/.test(lc)) map[col] = 'invoice_number'
        else if (/开票日期|发票日期|date|开票时间/.test(lc)) map[col] = 'invoice_date'
        else if (/销.*识别号|销.*税号|销.*纳税人|seller.*tax/.test(lc)) map[col] = 'seller_tax_id'
        else if (/购.*识别号|购.*税号|购.*纳税人|buyer.*tax/.test(lc)) map[col] = 'buyer_tax_id'
        else if (/销售方|销方|卖方|seller|供应商|供货方/.test(lc)) map[col] = 'seller_name'
        else if (/购买方|购方|买方|buyer|客户/.test(lc)) map[col] = 'buyer_name'
        else if (/价税合计|总金额|total.*amount|含税金额|合计/.test(lc)) map[col] = 'total_amount'
        else if (/金额|amount|不含税/.test(lc) && !/税额/.test(lc)) map[col] = 'amount'
        else if (/税额|tax/.test(lc)) map[col] = 'tax_amount'
        else if (/税率/.test(lc)) map[col] = 'tax_rate'
        else if (/名称|货物|item|商品/.test(lc)) map[col] = 'item_name'
        else map[col] = ''
      }
    }
    columnMapping.value = map
    step.value = 'mapping'
  } catch (err) {
    message.error(
      err instanceof Error && err.message.startsWith('无法读取该文件')
        ? err.message
        : '解析 Excel 文件失败',
    )
  } finally {
    loading.value = false
  }
}

function safeFloat(val: any): number {
  if (val === null || val === undefined || val === '') return 0
  if (typeof val === 'number') return val
  const cleaned = String(val).replace(/,/g, '').trim()
  const parsed = parseFloat(cleaned)
  return isNaN(parsed) ? 0 : parsed
}

async function proceedToPreview() {
  const mapped = excelRows.value.map(row => {
    const out: Record<string, any> = {}
    for (const [col, field] of Object.entries(columnMapping.value)) {
      if (field) {
        const val = (row as any)[col]
        if (val !== undefined && val !== null && String(val).trim() !== '') {
          out[field] = val
        } else if (out[field] === undefined) {
          out[field] = val
        }
      }
    }

    const isNegative = Object.entries(row as any).some(([k, v]) => {
      const key = String(k).trim()
      const val = String(v).trim()
      return (key === '是否正数发票' && val === '否') || (key === '发票状态' && val === '红冲')
    })

    if (isNegative) {
      if (out.amount !== undefined) out.amount = -Math.abs(safeFloat(out.amount))
      if (out.total_amount !== undefined) out.total_amount = -Math.abs(safeFloat(out.total_amount))
      if (out.tax_amount !== undefined) out.tax_amount = -Math.abs(safeFloat(out.tax_amount))
    }

    return out
  })

  previewFromMapping.value = true
  await enterPreview(mapped)
}

function deletePreviewRow(index: number) {
  classifiedRows.value.splice(index, 1)
  if (classifiedRows.value.length === 0) {
    message.warning('预览列表已空，已返回上传步骤')
    step.value = 'upload'
  }
}

/** 数电票 XML/ZIP：先归档原件（后端解析+判重+按发票号挂接），再把未匹配行的
 * 导入行送进预览——确认权属于用户，归档与入账解耦。 */
async function handleXmlFile(file: File) {
  loading.value = true
  try {
    const results = await uploadInvoiceAttachments([file])
    const importRows = results.flatMap(result => result.importRows || [])

    if (importRows.length === 0) {
      // 全部 matched/duplicate：台账已有同号票，本次只归档原件，不需要再走 Excel
      if (isMatchedOrDuplicateOnly(results)) {
        const notice = matchedUploadNotice(results)
        if (notice.level === 'success') {
          message.success(notice.text)
        } else {
          message.warning(notice.text)
        }
        emit('success')
        emit('update:show', false)
        return
      }

      // parked 但没有可入账行：红字、无明细或整包非 XML——把后端 warning 原样透出
      const summary = summarizeUploadResults(results)
      if (results.some(result => (result.warnings?.length || 0) > 0)) {
        message.warning(summary || '原件已归档，但这张票暂不能生成凭证草稿')
      } else {
        message.warning(
          `${summary ? `${summary}；` : ''}原件已归档，但没有可入账的发票行；请确认是数电票 XML，或改用 Excel 导入`,
        )
      }
      return
    }

    const summary = summarizeUploadResults(results)
    if (summary) message.info(summary)
    previewFromMapping.value = false
    await enterPreview(importRows)
  } catch {
    message.error('上传原件失败，请稍后重试')
  } finally {
    loading.value = false
  }
}

/** 导入行 → 后端校验 → 进预览步（Excel 管线与 XML 管线共用） */
// eslint-disable-next-line @typescript-eslint/no-explicit-any -- 预览行是动态键（Excel 映射行与 XML 导入行共用）
async function enterPreview(rows: any[]) {
  loading.value = true
  try {
    const result = await parseInvoiceRows(rows)
    classifiedRows.value = result.valid.map((r: any) => invoicePreviewRow(r))
    openingDate.value = result.opening_date ?? null
    bookStartDate.value = result.book_start_date ?? null
    cutoffDate.value = result.cutoff_date ?? result.opening_date ?? result.book_start_date ?? null
    cutoffKind.value =
      result.cutoff_kind ??
      (result.opening_date ? 'opening_date' : result.book_start_date ? 'start_date' : null)
    backfillDate.value = result.backfill_date ?? null
    preOpeningHint.value = result.pre_opening_hint ?? ''
    if (result.errors.length > 0) {
      message.warning(`${result.errors.length} 行数据无效已跳过`)
    }
    if (result.valid.length === 0) {
      const reason = Array.isArray(result.errors) ? result.errors[0]?.reason : ''
      message.error(reason || '没有有效发票数据')
      return
    }
    step.value = 'preview'
  } catch {
    message.error('解析发票数据失败')
  } finally {
    loading.value = false
  }
}

/** 供台账页「未匹配原件 → 生成凭证草稿」直达预览（走同一校验管线） */
async function openWithRows(rows: InvoiceImportRow[]) {
  if (props.show) {
    reset()
  }
  emit('update:show', true)
  previewFromMapping.value = false
  await enterPreview(rows)
}

defineExpose({ openWithRows })

function formatPreviewDate(val: unknown): string {
  const raw = String(val ?? '').trim()
  if (!raw) return '—'
  const match = raw.match(/^(\d{4})[-/](\d{1,2})[-/](\d{1,2})/)
  if (match) {
    return `${match[1]}-${match[2].padStart(2, '0')}-${match[3].padStart(2, '0')}`
  }
  return raw.slice(0, 10)
}

function shortInvoiceNo(val: unknown): string {
  const s = String(val ?? '').trim()
  return s.length > 10 ? `…${s.slice(-6)}` : s
}

const previewColumns = computed(() => [
  {
    title: '开票日期',
    key: 'invoice_date',
    width: 96,
    className: 'font-mono',
    render: (row: any) => formatPreviewDate(row.invoice_date),
  },
  {
    title: '对方单位',
    key: 'counterparty',
    minWidth: 220,
    render: (row: any) => {
      const counterparty = row._direction === 'income' ? (row.buyer_name || '—') : (row.seller_name || '—')
      const mainChildren: any[] = [h('span', { class: 'counterparty-name' }, counterparty)]
      if (row.is_duplicate) {
        mainChildren.push(
          h(NTag, { size: 'tiny', type: 'warning' }, () => '已存在/重复')
        )
      } else if (row.is_pre_opening) {
        mainChildren.push(
          h(
            NTag,
            { size: 'tiny', type: row._backfillPriorPeriod ? 'info' : 'default' },
            () => preOpeningRowTagText(row),
          )
        )
      } else if (row.closed_period_blocked) {
        mainChildren.push(
          h(
            NTag,
            { size: 'tiny', type: 'error' },
            () => (row.backfill_cross_year ? '跨年不可补记' : '无可用开放期'),
          )
        )
      } else if (row.is_closed_period) {
        mainChildren.push(
          h(
            NTag,
            { size: 'tiny', type: 'warning' },
            () => `${row._direction === 'income' ? '销项补记至 ' : '补记至 '}${row.backfill_target_period || '开放期'}`,
          )
        )
      }

      const itemName = String(row.item_name ?? '').trim()
      const invoiceNo = String(row.invoice_number ?? '').trim()
      const metaChildren: any[] = []
      if (itemName) {
        metaChildren.push(h('span', { class: 'counterparty-item', title: itemName }, itemName))
      }
      if (itemName && invoiceNo) {
        metaChildren.push(h('span', { class: 'counterparty-sep' }, ' · '))
      }
      if (invoiceNo) {
        metaChildren.push(
          h('span', { class: 'counterparty-invno font-mono', title: invoiceNo }, `票号 ${shortInvoiceNo(invoiceNo)}`)
        )
      }

      const cellChildren: any[] = [h('div', { class: 'counterparty-main' }, mainChildren)]
      if (metaChildren.length > 0) {
        cellChildren.push(h('div', { class: 'counterparty-meta' }, metaChildren))
      }
      return h('div', { class: 'counterparty-cell' }, cellChildren)
    },
  },
  {
    title: '价税合计',
    key: 'total_amount',
    width: 110,
    align: 'right' as const,
    className: 'font-mono',
    render: (row: any) => formatMoney(Number(row.total_amount || row.amount || 0)),
  },
  {
    title: '方向',
    key: '_direction',
    width: 116,
    render: (row: any) => h(NSelect, {
      value: row._direction,
      'onUpdate:value': (v: string) => {
        if (v !== row._direction) {
          row._direction = v
          // 方向切换后旧方向下的品名建议可能与新方向反向，退回自动补分类
          row._categorySource = 'fallback'
        }
      },
      options: directionOptions,
      size: 'tiny',
    }),
  },
  {
    title: '操作',
    key: 'action',
    width: 100,
    align: 'center' as const,
    render: (row: any, index: number) => {
      const items: any[] = []
      if (row.is_pre_opening && !row.is_duplicate) {
        items.push(
          h(
            NCheckbox,
            {
              size: 'small',
              checked: Boolean(row._backfillPriorPeriod),
              'onUpdate:checked': (v: boolean) => { row._backfillPriorPeriod = v },
              'data-testid': 'invoice-pre-opening-backfill',
            },
            () => '补记当期',
          )
        )
      }
      items.push(
        h(NButton, {
          size: 'tiny',
          quaternary: true,
          type: 'error',
          onClick: () => deletePreviewRow(index),
        }, () => '删除')
      )
      return h('div', { class: 'action-cell' }, items)
    },
  },
])

const validImportableRows = computed(() => classifiedRows.value.filter(r => isInvoiceRowImportable(r)))
const duplicatesCount = computed(() => classifiedRows.value.filter(r => r.is_duplicate).length)
const preOpeningCount = computed(() => classifiedRows.value.filter(r => !r.is_duplicate && r.is_pre_opening).length)
const skippedPreOpeningCount = computed(() => classifiedRows.value.filter(r => !r.is_duplicate && r.is_pre_opening && !r._backfillPriorPeriod).length)
const backfillCount = computed(() => classifiedRows.value.filter(r => !r.is_duplicate && r.is_pre_opening && r._backfillPriorPeriod).length)
const cutoffLabel = computed(() => preOpeningCutoffLabel(cutoffKind.value))
const skippedPreOpeningSummary = computed(() => summarizePreOpeningRows(classifiedRows.value))
const skippedSummaryText = computed(() => formatPreOpeningSummaryText(skippedPreOpeningSummary.value))
const skippedMonthSpan = computed(() => formatMonthSpan(skippedPreOpeningSummary.value.months))

const closedPeriodBackfillRows = computed(() =>
  classifiedRows.value.filter(
    r => !r.is_duplicate && !r.is_pre_opening && r.is_closed_period && !r.closed_period_blocked,
  ),
)
const closedPeriodIncomeRows = computed(() =>
  closedPeriodBackfillRows.value.filter(r => r._direction === 'income'),
)
const closedPeriodCrossQuarterIncomeRows = computed(() =>
  closedPeriodIncomeRows.value.filter(r => Boolean(r.backfill_cross_quarter)),
)
const closedPeriodBlockedRows = computed(() =>
  classifiedRows.value.filter(
    r => !r.is_duplicate && !r.is_pre_opening && Boolean(r.closed_period_blocked),
  ),
)
const closedPeriodFromLabel = computed(() =>
  [...new Set(closedPeriodBackfillRows.value.map(r => String(r.closed_period || '')).filter(Boolean))]
    .sort()
    .join('、') || '已关账期间',
)
const closedPeriodToLabel = computed(() =>
  [...new Set(closedPeriodBackfillRows.value.map(r => String(r.backfill_target_period || '')).filter(Boolean))]
    .sort()
    .join('、') || '当前开放期',
)

/** 本批发票涉及的月份（去重升序），用于导入成功后提示去哪个账期查看 */
function importedInvoiceMonths(rows: Array<{ invoice_date?: unknown }>): string[] {
  const months = new Set<string>()
  for (const row of rows) {
    const match = String(row.invoice_date || '').match(/^(\d{4})[-/](\d{1,2})/)
    if (match) months.add(`${match[1]}-${match[2].padStart(2, '0')}`)
  }
  return [...months].sort()
}

async function handleImport() {
  if (validImportableRows.value.length === 0) {
    if (skippedPreOpeningCount.value > 0 && duplicatesCount.value === 0) {
      message.warning(`预览中的发票均早于${cutoffLabel.value}，已默认跳过；若确有原账漏记，请勾选对应行的「补记当期」`)
    } else if (skippedPreOpeningCount.value > 0) {
      message.warning('预览中的发票均已存在或早于期初/启用日默认跳过，无需导入')
    } else {
      message.warning('预览中的发票均已存在于系统中，无需重复导入')
    }
    return
  }

  importing.value = true
  try {
    const rows = validImportableRows.value.map(r => {
      const { category: _ignoredCat, suggestedCategory: _ignoredSuggested, ...rest } = r
      const base = r._categorySource === 'fallback' ? rest : r
      return {
        ...base,
        direction: r._direction,
        // 兜底分类不提交：交给后端按品名规则/LLM 补分类，避免把「其他支出」
        // 当成用户确认值写进凭证。
        ...invoiceCategoryPayload(r),
        ...invoiceBackfillPayload(r),
      }
    })
    const result = await importInvoices(rows, true)
    if (result.imported > 0) {
      let successText = `成功导入 ${result.imported} 张发票`
      if (duplicatesCount.value > 0) {
        successText += `，已自动剔除 ${duplicatesCount.value} 张重复发票`
      }
      const skippedPre = Number(result.skipped_pre_opening ?? skippedPreOpeningCount.value) || 0
      if (skippedPre > 0) {
        successText += `，已跳过 ${skippedPre} 张早于${cutoffLabel.value}的历史发票`
      }
      const backfilled = Number(result.backfilled_prior_period ?? backfillCount.value) || 0
      if (backfilled > 0) {
        const targetPeriod = (result.backfill_date || backfillDate.value || '').slice(0, 7)
        successText += `（其中 ${backfilled} 张已补记至开放期${targetPeriod ? ` ${targetPeriod}` : ''}）`
      }
      const closedPeriodNotice = formatClosedPeriodBackfillNotice({
        count: Number(result.closed_period_backfilled) || 0,
        fromMonths: result.closed_period_from_months,
        toMonths: result.closed_period_to_months,
      })
      if (closedPeriodNotice) {
        successText += `；${closedPeriodNotice}`
      }
      const offsets = (result as any).offsets || []
      if (offsets.length > 0) {
        successText += `；已自动冲抵 ${offsets.length} 笔历史往来暂付款（${offsets.map((o: any) => `¥${o.amount}`).join('、')}）`
      }
      const months = importedInvoiceMonths(rows)
      if (months.length > 0) {
        successText += `；发票月份 ${months.join('、')}，如台账当前筛选不在此月份，切换月份即可查看`
      }
      message.success(successText)
      const vatWarning = formatClosedPeriodVatWarning({
        incomeCount: Number(result.closed_period_income_backfilled) || 0,
        crossQuarterCount: Number(result.closed_period_cross_quarter_income) || 0,
        fromMonths: result.closed_period_from_months,
      })
      if (vatWarning) {
        message.warning(vatWarning, { duration: 8000, closable: true })
      }
      const failedEntries = ((result as any).entries || []).filter((r: any) => r?.success === false)
      if (failedEntries.length > 0) {
        const firstErr = failedEntries.find((r: any) => r?.error)?.error || '请检查凭证科目或金额'
        message.warning(`另有 ${failedEntries.length} 张发票导入失败：${firstErr}`)
      }
      // 未匹配原件按发票号幂等回挂（本次导入可能正好补上了它们的发票）
      try {
        const relink = await relinkInvoiceAttachments()
        if (relink.relinked > 0) {
          message.success(`已自动挂接 ${relink.relinked} 份此前未匹配的发票原件`)
        }
      } catch {
        // 回挂失败不影响导入结果；台账页可手动「重新匹配」
      }
      emit('success')
      emit('update:show', false)
    } else {
      // 后端逐行失败时 errors 里是"缺少发票号码"这类解析错误，真正让凭证落库
      // 失败的原因在 entries[].error（如来源已入账）。只报笼统提示会让用户
      // 误以为是文件格式问题，这里把第一条真实原因带出来。
      const rowError = (result as any).entries?.find((r: any) => r?.success === false && r?.error)?.error
      message.warning(rowError ? `未能导入发票：${rowError}` : '未能成功导入发票，请检查文件格式或重试')
    }
  } catch {
    message.error('导入发票失败')
  } finally {
    importing.value = false
  }
}
</script>

<template>
  <SoloDrawer
    :show="show"
    title="导入发票"
    :width="760"
    @update:show="emit('update:show', $event)"
  >
    <div class="import-container">
      <!-- Step 1: Upload -->
      <div v-if="step === 'upload'" class="step-upload">
        <OpeningGateAlert v-if="openingBlocked" />
        <template v-else>
          <MailInboxCard collapsible :kinds="['invoice']" @import="handleInboxImport" @error="message.error($event)" />
          <FileDropzone
            accept=".xml,.zip"
            title="电子发票 XML / 打包 ZIP（可直接入账）"
            subtitle="从电子税务局「发票批量下载」获取：未入账的发票会进入预览，确认后写入台账；已在台账的只归档原件，不会重复。无需再准备 Excel。"
            :loading="loading"
            @file="handleXmlFile"
            @error="message.error($event)"
          />
          <FileDropzone
            accept=".xlsx,.xls"
            title="税务局导出的发票 Excel"
            subtitle="从电子税务局「全量发票查询」导出（.xlsx / .xls），适合批量补录历史发票，自动识别进销项与税额。"
            :loading="loading"
            @file="handleFile"
            @error="message.error($event)"
          />
        </template>
        <div class="upload-tip">
          <h4>💡 导入说明</h4>
          <ul>
            <li>XML / ZIP 来自「发票批量下载」，Excel 来自「全量发票查询」导出，两种都能入账。</li>
            <li>系统按发票号自动防重：已在台账的发票不会重复写入，只归档原件。</li>
            <li>导入后先预览确认，确认前不会写入台账。</li>
          </ul>
          <p class="upload-tip-guide">
            还没导出过发票？
            <GuideTrigger guide="invoice-list" label="看电子税务局导出步骤" />
            <GuideEntryLink guide="invoice-list" />
          </p>
        </div>
      </div>

      <!-- Step 2: Mapping -->
      <div v-else-if="step === 'mapping'" class="step-mapping">
        <div class="step-header">
          <div>
            <h3>确认数据列映射</h3>
            <p class="step-sub">已自动匹配常见税务局字段，可根据需要调整映射关系</p>
          </div>
          <NSpace>
            <NButton @click="step = 'upload'">重新选择</NButton>
            <NButton type="primary" :loading="loading" @click="proceedToPreview">
              下一步：预览与验证
            </NButton>
          </NSpace>
        </div>

        <div class="mapping-table-wrap">
          <table class="mapping-table">
            <thead>
              <tr>
                <th style="width: 45%;">Excel 列名</th>
                <th style="width: 10%;"></th>
                <th style="width: 45%;">系统对应字段</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="col in excelColumns" :key="col">
                <td class="col-name font-mono">{{ col }}</td>
                <td class="arrow">→</td>
                <td>
                  <NSelect
                    :value="columnMapping[col]"
                    :options="SYSTEM_FIELDS"
                    size="small"
                    filterable
                    @update:value="(v: string) => columnMapping[col] = v"
                  />
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- Step 3: Preview -->
      <div v-else-if="step === 'preview'" class="step-preview">
        <div class="step-header">
          <div>
            <h3>发票导入预览</h3>
            <p class="step-sub">
              共 {{ classifiedRows.length }} 张发票
              <span v-if="duplicatesCount > 0" class="dup-text">
                （含 {{ duplicatesCount }} 张重复发票，入账时自动剔除）
              </span>
              <span v-if="skippedPreOpeningCount > 0" class="dup-text">
                （已默认跳过 {{ skippedPreOpeningCount }} 张早于{{ cutoffLabel }}的发票）
              </span>
              <span v-if="closedPeriodBlockedRows.length > 0" class="dup-text">
                （{{ closedPeriodBlockedRows.length }} 张跨年/无开放期发票已跳过）
              </span>
            </p>
          </div>
          <NSpace>
            <NButton @click="step = previewFromMapping ? 'mapping' : 'upload'">返回上一步</NButton>
            <NButton
              type="primary"
              :loading="importing"
              :disabled="validImportableRows.length === 0"
              @click="handleImport"
            >
              确认导入 ({{ validImportableRows.length }} 张)
            </NButton>
          </NSpace>
        </div>

        <NAlert
          v-if="preOpeningCount > 0"
          type="info"
          :bordered="false"
          style="margin-bottom: 12px;"
        >
          <div class="pre-opening-banner">
            <p class="pre-opening-banner-main">
              {{ preOpeningHint || `检测到 ${preOpeningCount} 张早于${cutoffLabel}（${cutoffDate || ''}）的历史发票，已默认跳过以避免重复记账；若确有原账漏记，可勾选对应行的「补记当期」。` }}
            </p>
            <p
              v-if="skippedPreOpeningSummary.count > 0 && skippedSummaryText"
              class="pre-opening-banner-summary"
              data-testid="pre-opening-summary"
            >
              本次跳过汇总（{{ skippedMonthSpan ? `${skippedMonthSpan}，` : '' }}共 {{ skippedPreOpeningSummary.count }} 张）：
              <span class="font-mono">{{ skippedSummaryText }}</span>
            </p>
            <p
              v-else-if="skippedPreOpeningSummary.count === 0 && backfillCount > 0"
              class="pre-opening-banner-summary"
              data-testid="pre-opening-summary"
            >
              以上 {{ backfillCount }} 张历史发票均已勾选补记至开放期{{ backfillDate ? ` ${backfillDate.slice(0, 7)}` : '' }}。
            </p>
            <ul class="pre-opening-guidance" data-testid="pre-opening-guidance">
              <li>仅录启用后业务：直接点击右上角「确认导入」，历史票会自动忽略不入账；</li>
              <li>个别原账漏记：勾选对应行「补记当期」{{ backfillDate ? `（记入 ${backfillDate.slice(0, 7)}）` : '' }}；</li>
              <li class="pre-opening-guidance-links">
                需调整账期或核算全年税负：
                <NButton
                  text
                  size="tiny"
                  type="primary"
                  data-testid="go-company-start-date"
                  @click="goToCompanySettings"
                >
                  去主体管理前移启用日期
                </NButton>
                <span class="pre-opening-guidance-sep">·</span>
                <NButton
                  text
                  size="tiny"
                  type="primary"
                  data-testid="go-opening-setup"
                  @click="goToOpeningSetup"
                >
                  去期初设置填全年累计
                </NButton>
              </li>
            </ul>
          </div>
        </NAlert>

        <NAlert
          v-if="closedPeriodBackfillRows.length > 0"
          type="warning"
          :bordered="false"
          style="margin-bottom: 12px;"
          data-testid="closed-period-backfill-alert"
        >
          <div class="pre-opening-banner">
            <p class="pre-opening-banner-main">
              检测到 <strong>{{ closedPeriodBackfillRows.length }}</strong> 张发票原属已关账期间（<strong>{{ closedPeriodFromLabel }}</strong>），确认导入后将保留原开票日期并自动补记至开放期 <strong>{{ closedPeriodToLabel }}</strong>（写入补记台账）；若原期间尚未报税，也可取消后先去反结账再导入。
            </p>
            <p
              v-if="closedPeriodIncomeRows.length > 0"
              class="pre-opening-banner-summary"
              data-testid="closed-period-vat-warning"
            >
              销项强提醒：其中含 {{ closedPeriodIncomeRows.length }} 张销项发票，增值税纳税义务仍属原开票期（{{ closedPeriodFromLabel }}）{{ closedPeriodCrossQuarterIncomeRows.length > 0 ? '，且涉及跨季度补记，可能影响小规模纳税人按季 30 万免税起征点判断' : '' }}，请在结账前核对「增值税申报所属期差异」清单。
            </p>
          </div>
        </NAlert>

        <NAlert
          v-if="closedPeriodBlockedRows.length > 0"
          type="error"
          :bordered="false"
          style="margin-bottom: 12px;"
          data-testid="closed-period-blocked-alert"
        >
          已跳过 {{ closedPeriodBlockedRows.length }} 张无法自动补记的发票：{{ closedPeriodBlockedRows[0]?.closed_period_block_reason || '跨年或无可用未关账期间，请先专项处理后再导入。' }}
        </NAlert>

        <NSpin :show="loading">
          <NDataTable
            :columns="previewColumns"
            :data="classifiedRows"
            :bordered="false"
            :single-line="true"
            :scroll-x="640"
            :row-class-name="(row: any) => (row.is_duplicate ? 'preview-row-dup' : '')"
            size="small"
            :max-height="480"
          />
        </NSpin>
        <p class="step-sub import-preview-hint">
          导入后生成待过账草稿并自动按品名归类，分类与垫付方式可在对账或凭证中核对修改。
        </p>
      </div>
    </div>
  </SoloDrawer>
</template>

<style scoped>
.import-container {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.step-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 12px;
}
.step-header h3 {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
  color: var(--solo-text, #1f2937);
}
.step-sub {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--solo-text-muted, #6b7280);
}
.import-preview-hint {
  margin-top: 10px;
  line-height: 1.6;
}
.dup-text {
  color: var(--solo-warning, #f59e0b);
}
.pre-opening-banner {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 13px;
  line-height: 1.5;
}
.pre-opening-banner-main {
  margin: 0;
  color: var(--solo-text-primary);
}
.pre-opening-banner-summary {
  margin: 0;
  font-weight: 600;
  color: var(--solo-text-primary);
}
.pre-opening-guidance {
  margin: 2px 0 0;
  padding-left: 18px;
  font-size: 12px;
  line-height: 1.6;
  color: var(--solo-text-secondary);
}
.pre-opening-guidance-links {
  display: list-item;
}
.pre-opening-guidance-sep {
  margin: 0 4px;
  color: var(--solo-text-muted);
}
.counterparty-cell {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}
.counterparty-main {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.counterparty-name {
  font-weight: 500;
  color: var(--solo-text, #1f2937);
  word-break: break-word;
}
.counterparty-meta {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  line-height: 1.4;
  color: var(--solo-text-muted, #6b7280);
  min-width: 0;
}
.counterparty-item {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 180px;
}
.counterparty-sep,
.counterparty-invno {
  flex-shrink: 0;
}
.action-cell {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 2px;
}
:deep(.preview-row-dup td) {
  opacity: 0.6;
}
.upload-tip {
  margin-top: 16px;
  padding: 14px 16px;
  background: #f9fafb;
  border-radius: 8px;
  border: 1px solid #e5e7eb;
}
.upload-tip h4 {
  margin: 0 0 8px;
  font-size: 13px;
  font-weight: 600;
  color: var(--solo-text, #374151);
}
.upload-tip ul {
  margin: 0;
  padding-left: 20px;
  font-size: 12px;
  color: var(--solo-text-muted, #4b5563);
  line-height: 1.8;
}
.upload-tip-guide {
  margin: 8px 0 0;
  font-size: 12px;
  color: var(--solo-text-muted, #4b5563);
}
.mapping-table-wrap {
  max-height: 480px;
  overflow-y: auto;
  border: 1px solid #e5e7eb;
  border-radius: 6px;
}
.mapping-table {
  width: 100%;
  border-collapse: collapse;
}
.mapping-table th {
  position: sticky;
  top: 0;
  background: #f9fafb;
  padding: 8px 12px;
  font-size: 12px;
  font-weight: 600;
  text-align: left;
  border-bottom: 1px solid #e5e7eb;
  z-index: 1;
}
.mapping-table td {
  padding: 6px 12px;
  border-bottom: 1px solid #f3f4f6;
  font-size: 13px;
}
.col-name {
  color: var(--solo-text, #374151);
}
.arrow {
  text-align: center;
  color: var(--solo-text-muted, #9ca3af);
}
.font-mono {
  font-variant-numeric: tabular-nums;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
</style>
