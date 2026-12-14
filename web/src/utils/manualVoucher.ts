/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { toCents } from '@/utils/aggregation'

export interface ManualVoucherLineView {
  direction: 'debit' | 'credit'
  accountCode: string
  accountName?: string
  amount: string | number
  auxiliary?: Record<string, string | null | undefined>
}

export interface ManualVoucherLineSummary {
  debitCents: number
  creditCents: number
  diffCents: number
  isBalanced: boolean
  lineCount: number
}

/** 汇总手工调账分录的借贷金额（分为单位，规避浮点累加漂移）。 */
export function summarizeManualLines(lines: ManualVoucherLineView[]): ManualVoucherLineSummary {
  let debitCents = 0
  let creditCents = 0
  let hasDebit = false
  let hasCredit = false
  let allLinesValid = lines.length >= 2

  for (const line of lines) {
    const cents = toCents(Number(line.amount) || 0)
    if (!String(line.accountCode || '').trim() || cents <= 0) {
      allLinesValid = false
    }
    if (line.direction === 'debit') {
      hasDebit = true
      debitCents += cents
    } else if (line.direction === 'credit') {
      hasCredit = true
      creditCents += cents
    } else {
      allLinesValid = false
    }
  }

  const diffCents = debitCents - creditCents
  const isBalanced = allLinesValid && hasDebit && hasCredit && debitCents > 0 && diffCents === 0
  return {
    debitCents,
    creditCents,
    diffCents,
    isBalanced,
    lineCount: lines.length,
  }
}

const AUX_LABEL_FIELDS: ReadonlyArray<readonly [string, string, string]> = [
  ['partner_name', 'partnerName', '往来'],
  ['department_name', 'departmentName', '部门'],
  ['project_name', 'projectName', '项目'],
  ['employee_name', 'employeeName', '职员'],
  ['bank_account_name', 'bankAccountName', '银行账户'],
]

/** 将单行分录上的辅助核算主数据名称格式化为紧凑芯片文案。 */
export function formatManualLineAux(
  aux: Record<string, unknown> | null | undefined,
): string[] {
  if (!aux || typeof aux !== 'object') return []
  const labels: string[] = []
  for (const [snake, camel, prefix] of AUX_LABEL_FIELDS) {
    const raw = aux[snake] ?? aux[camel]
    const text = String(raw || '').trim()
    if (text) {
      labels.push(`${prefix}：${text}`)
    }
  }
  return labels
}
