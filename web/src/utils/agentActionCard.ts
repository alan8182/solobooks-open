/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { parseBankStatementDisplay } from '@/utils/closingWizard'

export interface VoucherRowLike {
  direction?: string
  amount?: number
  title?: string
  category?: string
  occurDate?: string
  payer?: string
  merchant?: string
  note?: string
  statementId?: string
  sourceType?: string
  statementDescription?: string
}

const VALID_MONTH_RE = /^\d{4}-(0[1-9]|1[0-2])$/

export function formatBatchCardTitle(count: number, isBankStatementBatch: boolean): string {
  if (count === 1) {
    return isBankStatementBatch ? '银行流水入账确认' : '记账确认'
  }
  return isBankStatementBatch ? `银行流水批量入账（${count} 笔）` : `批量记账（${count} 笔）`
}

export function formatBatchRowHeading(row: VoucherRowLike): {
  primary: string
  secondary: string
  rawTooltip: string
} {
  const merchant = String(row.merchant || '').trim()
  const title = String(row.title || '').trim()
  const rawDesc = String(row.statementDescription || '').trim()
  const parsed = rawDesc ? parseBankStatementDisplay(rawDesc) : null

  const resolvedMerchant = merchant || parsed?.counterparty || ''
  const resolvedTitle = title || parsed?.summary || parsed?.channel || '未命名流水'

  if (resolvedMerchant) {
    const showSecondary =
      resolvedTitle && resolvedTitle !== resolvedMerchant && !resolvedTitle.includes(resolvedMerchant)
        ? resolvedTitle
        : parsed?.summary && parsed.summary !== resolvedMerchant
          ? parsed.summary
          : ''
    return {
      primary: resolvedMerchant,
      secondary: showSecondary,
      rawTooltip: rawDesc,
    }
  }

  return {
    primary: resolvedTitle,
    secondary: parsed?.channel && parsed.channel !== resolvedTitle ? parsed.channel : '',
    rawTooltip: rawDesc,
  }
}

export function buildBatchCategoryOptions(
  items: ReadonlyArray<{ category: string; direction?: string }>,
  direction?: string,
  currentCategory?: string,
): Array<{ label: string; value: string }> {
  const dir = String(direction || '').trim()
  const filtered = dir ? items.filter((item) => item.direction === dir) : items
  const source = filtered.length > 0 ? filtered : items

  const seen = new Set<string>()
  const options: Array<{ label: string; value: string }> = []
  const current = String(currentCategory || '').trim()
  if (current) {
    seen.add(current)
    options.push({ label: current, value: current })
  }
  for (const item of source) {
    const cat = String(item.category || '').trim()
    if (!cat || seen.has(cat)) continue
    seen.add(cat)
    options.push({ label: cat, value: cat })
  }
  return options
}

export function resolveBatchClosingMonth(
  rows: ReadonlyArray<VoucherRowLike>,
  closingBindingMonth?: string | null,
): string | null {
  const bound = String(closingBindingMonth || '').trim()
  if (VALID_MONTH_RE.test(bound)) return bound
  for (const row of rows) {
    const month = String(row.occurDate || '').trim().slice(0, 7)
    if (VALID_MONTH_RE.test(month)) return month
  }
  return null
}

export type ClosingBundleOp =
  | 'match_statement'
  | 'classify_statement_with_partner'
  | 'payroll_supplement_and_pay'
  | 'payroll_settle_record'

export interface ClosingBundlePreviewLine {
  direction: 'debit' | 'credit' | string
  accountCode?: string
  accountName?: string
  amount?: number | string
  partnerName?: string | null
}

export interface ClosingBundleItemLike {
  op: ClosingBundleOp | string
  statementId?: string
  statementIds?: string[]
  date?: string
  amount?: number | string
  statementAmount?: number | string
  direction?: string
  title?: string
  description?: string
  category?: string
  accountCode?: string
  partnerName?: string
  counterparty?: string
  employeeName?: string
  salaryMonth?: string
  recordId?: string
  entryIds?: string[]
  entries?: Array<{ entryId?: string; title?: string; amount?: number | string }>
  previewLines?: ClosingBundlePreviewLine[]
  balanceWarning?: string
  futureNote?: string
  reason?: string
}

export interface ClosingBundleIndexedItem {
  index: number
  item: ClosingBundleItemLike
}

export interface ClosingBundleSection {
  op: string
  label: string
  badgeText: string
  items: ClosingBundleIndexedItem[]
}

export const CLOSING_BUNDLE_OP_LABELS: Record<string, { label: string; short: string }> = {
  match_statement: { label: '流水与已有凭证匹配', short: '匹配核销' },
  classify_statement_with_partner: { label: '新建分类/往来凭证', short: '分类入账' },
  payroll_supplement_and_pay: { label: '补提并发放员工薪酬', short: '薪酬补提' },
  payroll_settle_record: { label: '按工资记录核销发放', short: '工资核销' },
}

const CANONICAL_BUNDLE_OP_ORDER: ReadonlyArray<ClosingBundleOp> = [
  'match_statement',
  'classify_statement_with_partner',
  'payroll_supplement_and_pay',
  'payroll_settle_record',
]

export function groupClosingBundleItems(
  items: ReadonlyArray<ClosingBundleItemLike>,
): ClosingBundleSection[] {
  const buckets = new Map<string, ClosingBundleIndexedItem[]>()
  items.forEach((item, index) => {
    const op = String(item.op || 'unknown')
    const list = buckets.get(op)
    if (list) list.push({ index, item })
    else buckets.set(op, [{ index, item }])
  })

  const orderedOps: string[] = []
  for (const op of CANONICAL_BUNDLE_OP_ORDER) {
    if (buckets.has(op)) orderedOps.push(op)
  }
  for (const op of buckets.keys()) {
    if (!orderedOps.includes(op)) orderedOps.push(op)
  }

  return orderedOps.map((op) => {
    const sectionItems = buckets.get(op) || []
    const meta = CLOSING_BUNDLE_OP_LABELS[op] || { label: op, short: op }
    return {
      op,
      label: meta.label,
      badgeText: `${meta.short} · ${sectionItems.length} 项`,
      items: sectionItems,
    }
  })
}

function formatBundleAmount(raw: number | string | undefined | null): string {
  if (raw === undefined || raw === null || raw === '') return ''
  const num = Number(raw)
  if (!Number.isFinite(num)) return String(raw)
  return `¥${Math.abs(num).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
}

export function formatClosingBundleRowHeadline(item: ClosingBundleItemLike): {
  primary: string
  secondary: string
  amountText: string
} {
  const amountText = formatBundleAmount(item.amount ?? item.statementAmount)
  const op = String(item.op || '')

  if (op === 'match_statement') {
    const entryTitles = (item.entries || [])
      .map((e) => String(e.title || '').trim())
      .filter(Boolean)
    const primary =
      entryTitles.length > 0
        ? `匹配：${entryTitles.join(' / ')}`
        : String(item.title || item.description || item.counterparty || item.statementId || '流水匹配')
    const secondary = [item.counterparty, item.description]
      .map((s) => String(s || '').trim())
      .filter((s) => s && s !== primary)
      .slice(0, 1)
      .join(' · ')
    return { primary, secondary, amountText }
  }

  if (op === 'classify_statement_with_partner') {
    const category = String(item.category || '').trim()
    const partner = String(item.partnerName || item.counterparty || '').trim()
    const primary = category
      ? partner
        ? `${category} · ${partner}`
        : category
      : String(item.title || item.description || partner || '分类入账')
    const secondary = [item.description, item.title]
      .map((s) => String(s || '').trim())
      .filter((s) => s && !primary.includes(s))
      .slice(0, 1)
      .join(' · ')
    return { primary, secondary, amountText }
  }

  if (op === 'payroll_supplement_and_pay' || op === 'payroll_settle_record') {
    const emp = String(item.employeeName || '').trim()
    const month = String(item.salaryMonth || '').trim()
    const opMeta = CLOSING_BUNDLE_OP_LABELS[op]?.short || '薪酬核销'
    const primary = emp ? `${emp} · ${opMeta}` : String(item.title || opMeta)
    const secondaryParts = [month ? `${month} 工资` : '', item.description || '']
      .map((s) => String(s).trim())
      .filter(Boolean)
    return { primary, secondary: secondaryParts.join(' · '), amountText }
  }

  return {
    primary: String(item.title || item.category || item.description || '修复项'),
    secondary: String(item.partnerName || item.counterparty || ''),
    amountText,
  }
}

export function formatClosingBundlePreviewLine(
  line: ClosingBundlePreviewLine,
  isBossView: boolean,
): string {
  const dir = line.direction === 'debit' ? '借' : line.direction === 'credit' ? '贷' : String(line.direction || '')
  const code = String(line.accountCode || '').trim()
  const name = String(line.accountName || '').trim()
  const amtText = formatBundleAmount(line.amount)
  const partner = String(line.partnerName || '').trim()

  const acct = isBossView
    ? name || code
    : [code, name].filter(Boolean).join(' ')
  const base = [dir, acct, amtText].filter(Boolean).join(' ')
  return partner ? `${base}（${partner}）` : base
}

export function summarizeClosingBundleResult(
  result: Record<string, unknown> | null | undefined,
): { appliedCount: number; excludedCount: number; failedCount: number; text: string } {
  const items = Array.isArray(result?.items) ? (result!.items as Array<Record<string, unknown>>) : []
  const countFromField = (field: string, status: string) => {
    const raw = result?.[field]
    if (typeof raw === 'number' && Number.isFinite(raw)) return raw
    return items.filter((it) => it?.status === status).length
  }

  const appliedCount = countFromField('appliedCount', 'applied')
  const excludedCount = countFromField('excludedCount', 'excluded')
  const failedCount = countFromField('failedCount', 'failed')

  const parts = [`已执行 ${appliedCount} 项`]
  if (excludedCount > 0) parts.push(`跳过 ${excludedCount} 项`)
  if (failedCount > 0) parts.push(`失败 ${failedCount} 项`)

  return {
    appliedCount,
    excludedCount,
    failedCount,
    text: parts.join('、'),
  }
}

export function buildReconciliationTriagePrompt(
  month: string,
  statementIds: ReadonlyArray<string>,
): string {
  const uniqueIds: string[] = []
  for (const raw of statementIds) {
    const id = String(raw || '').trim()
    if (id && !uniqueIds.includes(id)) {
      uniqueIds.push(id)
      if (uniqueIds.length >= 15) break
    }
  }
  const cleanMonth = String(month || '').trim()
  return [
    `我在月度结账 Step 2 需要你集中会诊 ${cleanMonth} 的 ${uniqueIds.length} 笔疑难未平流水。`,
    `请立即调用 inspect_reconciliation_exceptions（month="${cleanMonth}"${uniqueIds.length ? `, statement_ids=${JSON.stringify(uniqueIds)}` : ''}）调取完整档案。`,
    '',
    '会诊要求：',
    '1) 用老板听得懂的大白话逐笔说明疑点，不要堆砌借/贷或会计科目代码；',
    '2) 对每笔需要拍板的事实向我确认，不要替我猜测业务事实；',
    '3) 等我确认清楚后，一次性调用 propose_closing_bundle 传入同一个 snapshotHash 和 findingId 生成分节修复确认包。',
  ].join('\n')
}
