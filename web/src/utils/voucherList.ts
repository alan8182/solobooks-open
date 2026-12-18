/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import type { Entry } from '@/api/types'
import { toCents } from '@/utils/aggregation'
import { generateVoucherLines, normalizeVoucherLines, type VoucherLine } from '@/utils/accounting'
import { formatAuxiliaryLineText } from '@/utils/auxiliary'
import { entryDayKey, sortByDayDesc } from '@/utils/entryGrouping'

export interface ResolvedVoucherLines {
  lines: VoucherLine[]
  isEstimated: boolean
}

export interface VoucherFilterState {
  month: string
  accountCode: string | null
  status: string
  billingStatus: string | null
  voucherKind: string | null
  keyword: string
  sortBy: 'date_desc' | 'date_asc' | 'amount_desc'
}

export interface VoucherSummary {
  voucherCount: number
  debitTotal: number
  creditTotal: number
  pendingPostCount: number
  pendingDocCount: number
  uninvoicedCount: number
}

/**
 * 解析凭证分录行：优先读取后端权威 voucherLines（先借后贷），
 * 仅在历史老草稿无分录时用本地科目映射兜底并标记 isEstimated。
 */
export function resolveEntryVoucherLines(entry: Entry): ResolvedVoucherLines {
  const normalized = normalizeVoucherLines(entry.voucherLines)
  if (normalized.length > 0) {
    const debits = normalized.filter((line) => line.side === 'debit')
    const credits = normalized.filter((line) => line.side === 'credit')
    return { lines: [...debits, ...credits], isEstimated: false }
  }

  const direction = entry.direction
  const voucherType =
    direction === 'income' || direction === 'expense' || direction === 'owner_transfer'
      ? direction
      : 'expense'
  const fallback = generateVoucherLines({
    type: voucherType,
    amount: Number(entry.amount) || 0,
    category: entry.category || '',
    payer: entry.payer,
  })
  if (fallback.length > 0) {
    const debits = fallback.filter((line) => line.side === 'debit')
    const credits = fallback.filter((line) => line.side === 'credit')
    return { lines: [...debits, ...credits], isEstimated: true }
  }

  if (entry.accountCode || entry.accountName) {
    return {
      lines: [
        {
          code: entry.accountCode || '',
          name: entry.accountName || entry.category || '未指定科目',
          side: direction === 'income' ? 'credit' : 'debit',
          amount: Math.abs(Number(entry.amount) || 0),
        },
      ],
      isEstimated: true,
    }
  }

  return { lines: [], isEstimated: true }
}

/** 凭证所属记账期间 YYYY-MM（补记时以 period 为准，缺省回落业务日期） */
export function entryPeriodMonth(entry: Entry): string {
  const period = String(entry.period || '').slice(0, 7)
  if (period) return period
  return String(entry.occurDate || '').slice(0, 7)
}

/** 已过账 / 已冲销且带正式凭证号的凭证视为已封存 */
export function isPostedVoucher(entry: Pick<Entry, 'voucherStatus' | 'voucherRef'>): boolean {
  return ['posted', 'reversed'].includes(entry.voucherStatus || '') && Boolean(entry.voucherRef)
}

/** 期末损益结转凭证 */
export function isClosingVoucher(entry: Entry): boolean {
  return entry.entryType === 'closing' || Boolean(entry.isClosingTransfer)
}

/** 红字冲销凭证 */
export function isReversalVoucher(entry: Entry): boolean {
  const raw = entry as unknown as Record<string, unknown>
  return entry.entryType === 'reversal' || Boolean(raw.isReversal) || Boolean(raw.reversalOf)
}

/** 是否允许在记账凭证页直接发起红字冲销（仅已过账且非冲销/期初/结转凭证）。 */
export function canReverseVoucher(entry: Entry | null | undefined): boolean {
  if (!entry) return false
  if (entry.voucherStatus !== 'posted') return false
  if (isReversalVoucher(entry)) return false
  if (isClosingVoucher(entry)) return false
  if (entry.entryType === 'opening') return false
  return true
}

/** 发票凭证红冲后，后端会解除发票绑定、发票退回待重新入账的统一说明。 */
export const INVOICE_REVERSAL_RELEASE_NOTICE =
  '红冲只冲销凭证本身，发票会解除入账绑定并退回「待重新入账」列表；电子原件仍保留在发票上，可直接重新入账，无需重新导入。'

/**
 * 手动红冲这张凭证是否会解除发票绑定。
 *
 * 仅手动冲销路由会 release 发票（reverse_journal 的 release_invoice_binding=True）：
 * 保留发票台账行、entry_id 置空并写入重记快照、来源单置 void，用户可在
 * 「发票台账」一键重新入账。历史数据可能只有 ``source`` 或发票号而没有
 * ``sourceType``，因此两个信号都认。
 */
export function manualReversalReleasesInvoice(entry: Entry | null | undefined): boolean {
  if (!entry) return false
  if (isReversalVoucher(entry)) return false
  const raw = entry as unknown as Record<string, unknown>
  const source = String(entry.sourceType || raw.source || '').trim()
  return source === 'invoice_import' || Boolean(entry.invoiceNumber)
}

/** 内部调账 / 科目重分类凭证（无外部发票或银行收支单据流转） */
export function isAdjustmentVoucher(entry: Entry): boolean {
  const raw = entry as unknown as Record<string, unknown>
  const source = String(entry.sourceType || raw.source || '').trim()
  const category = String(entry.category || '').trim()
  return (
    source === 'reclassification' ||
    source === 'manual_adjustment' ||
    source === 'agent_manual_adjustment' ||
    category === '科目重分类' ||
    category === '科目调账' ||
    category === '往来客商合并结转'
  )
}

/** 开票/单据结论：优先 invoiceTrackingStatus，缺失时回落 billingStatus 的同语义旧值。
 *  reconciled 只表示银行对账，不是开票结论。 */
const INVOICE_TRACKING_VALUES = new Set([
  'no_document',
  'no_invoice',
  'has_invoice',
  'issued',
  'has_receipt',
])

export function effectiveInvoiceStatus(entry: Entry): string {
  const raw = entry as unknown as Record<string, unknown>
  const tracking = String(raw.invoiceTrackingStatus || raw.invoice_tracking_status || '').trim()
  if (tracking) return tracking
  const legacy = String(entry.billingStatus || '').trim()
  return INVOICE_TRACKING_VALUES.has(legacy) ? legacy : ''
}

/** 是否有发票或收据等有效单据 */
export function hasVoucherDocument(entry: Entry): boolean {
  const raw = entry as unknown as Record<string, unknown>
  const tracking = String(raw.invoiceTrackingStatus || raw.invoice_tracking_status || '').trim()
  if (tracking) {
    return tracking !== 'no_document' && tracking !== 'no_invoice'
  }
  return Boolean(
    entry.billingStatus &&
    entry.billingStatus !== 'no_document' &&
    entry.billingStatus !== 'no_invoice',
  )
}

/** 单据状态中文标签 */
export function voucherDocumentStatusLabel(entry: Entry): string {
  if (isAdjustmentVoucher(entry)) {
    return '内部调账'
  }
  if (entry.direction === 'income' && effectiveInvoiceStatus(entry) === 'no_invoice') {
    return '未开票收入'
  }
  return hasVoucherDocument(entry) ? '已有单据' : '待补单据'
}

/** 收集当前列表分录中出现的会计科目下拉项（按科目编码升序去重） */
export function collectAccountOptions(
  entries: Entry[],
  linesById: Map<string, ResolvedVoucherLines>,
): { label: string; value: string }[] {
  const map = new Map<string, string>()
  for (const entry of entries) {
    const resolved = linesById.get(entry.id) ?? resolveEntryVoucherLines(entry)
    for (const line of resolved.lines) {
      const code = String(line.code || '').trim()
      if (!code) continue
      const name = String(line.name || '').trim()
      if (!map.has(code)) {
        map.set(code, name)
      }
    }
  }
  return Array.from(map.entries())
    .sort(([a], [b]) => a.localeCompare(b, 'zh-CN'))
    .map(([code, name]) => ({
      value: code,
      label: name ? `${code} ${name}` : code,
    }))
}

function matchesVoucherKeyword(
  entry: Entry,
  lines: VoucherLine[],
  keyword: string,
): boolean {
  const q = keyword.trim().toLocaleLowerCase('zh-CN')
  if (!q) return true

  const entryFields = [
    entry.title,
    entry.voucherRef,
    entry.merchant,
    entry.invoiceNumber,
    entry.category,
    entry.remark,
    entry.accountCode,
    entry.accountName,
  ]
  if (entryFields.some((v) => String(v || '').toLocaleLowerCase('zh-CN').includes(q))) {
    return true
  }

  return lines.some((line) => {
    const auxText = formatAuxiliaryLineText(line.auxiliary)
    return [line.code, line.name, auxText].some((v) =>
      String(v || '').toLocaleLowerCase('zh-CN').includes(q),
    )
  })
}

/** 按期间、科目、过账状态、单据状态、凭证类型与关键词过滤并排序 */
export function filterAndSortVouchers(
  entries: Entry[],
  linesById: Map<string, ResolvedVoucherLines>,
  filters: VoucherFilterState,
): Entry[] {
  const filtered = entries.filter((entry) => {
    if (filters.month && entryPeriodMonth(entry) !== filters.month) {
      return false
    }

    const resolved = linesById.get(entry.id) ?? resolveEntryVoucherLines(entry)

    if (filters.accountCode) {
      const hasAccount = resolved.lines.some((line) => line.code === filters.accountCode)
      if (!hasAccount) return false
    }

    if (filters.status) {
      if (filters.status === 'posted' || filters.status === 'reversed') {
        if (!isPostedVoucher(entry) || entry.voucherStatus !== filters.status) return false
      } else if (entry.voucherStatus !== filters.status) {
        return false
      }
    }

    if (filters.billingStatus === 'no_invoice') {
      if (entry.direction !== 'income' || effectiveInvoiceStatus(entry) !== 'no_invoice') return false
    } else if (filters.billingStatus === 'pending') {
      if (hasVoucherDocument(entry) || isAdjustmentVoucher(entry)) return false
    } else if (filters.billingStatus === 'complete') {
      if (!hasVoucherDocument(entry)) return false
    }

    if (filters.voucherKind === 'closing') {
      if (!isClosingVoucher(entry)) return false
    } else if (filters.voucherKind === 'reversal') {
      if (!isReversalVoucher(entry)) return false
    } else if (filters.voucherKind === 'business') {
      if (isClosingVoucher(entry) || isReversalVoucher(entry)) return false
    }

    if (!matchesVoucherKeyword(entry, resolved.lines, filters.keyword)) {
      return false
    }

    return true
  })

  if (filters.sortBy === 'date_asc') {
    return [...filtered].sort((a, b) => {
      const ka = entryDayKey(a)
      const kb = entryDayKey(b)
      if (!ka && !kb) return 0
      if (!ka) return 1
      if (!kb) return -1
      return ka.localeCompare(kb)
    })
  }

  if (filters.sortBy === 'amount_desc') {
    return [...filtered].sort(
      (a, b) => Math.abs(Number(b.amount) || 0) - Math.abs(Number(a.amount) || 0),
    )
  }

  return sortByDayDesc(filtered)
}

/** 汇总筛选后的凭证张数、有效借贷合计（跳过已冲销原凭证）及待处理数 */
export function summarizeVouchers(
  entries: Entry[],
  linesById: Map<string, ResolvedVoucherLines>,
): VoucherSummary {
  let debitCents = 0
  let creditCents = 0
  let pendingPostCount = 0
  let pendingDocCount = 0
  let uninvoicedCount = 0

  for (const entry of entries) {
    if (!isPostedVoucher(entry)) pendingPostCount += 1
    if (!hasVoucherDocument(entry) && !isAdjustmentVoucher(entry)) pendingDocCount += 1
    if (entry.direction === 'income' && effectiveInvoiceStatus(entry) === 'no_invoice') {
      uninvoicedCount += 1
    }

    if (entry.voucherStatus === 'reversed') continue

    const resolved = linesById.get(entry.id) ?? resolveEntryVoucherLines(entry)
    for (const line of resolved.lines) {
      const cents = toCents(Number(line.amount) || 0)
      if (line.side === 'debit') debitCents += cents
      else if (line.side === 'credit') creditCents += cents
    }
  }

  return {
    voucherCount: entries.length,
    debitTotal: debitCents / 100,
    creditTotal: creditCents / 100,
    pendingPostCount,
    pendingDocCount,
    uninvoicedCount,
  }
}

/** 按凭证张数分页，保证同一张凭证的所有分录行不被跨页截断 */
export function paginateVouchers<T>(
  items: T[],
  page: number,
  pageSize: number,
): { pageItems: T[]; safePage: number; total: number } {
  const total = items.length
  const size = Math.max(1, Math.floor(pageSize) || 20)
  const maxPage = Math.max(1, Math.ceil(total / size))
  const safePage = Math.min(Math.max(1, Math.floor(page) || 1), maxPage)
  const start = (safePage - 1) * size
  return {
    pageItems: items.slice(start, start + size),
    safePage,
    total,
  }
}
