/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import type { RdDeductionAmounts, RdDeductionSummary } from '@/api/rd'
import { formatMoney } from '@/utils/format'

export interface DeductionColumnDef {
  key: keyof RdDeductionAmounts
  code: string
  label: string
  group?: 'other' | 'outsourced'
}

/** 2021版研发支出辅助账汇总表 13 个金额栏次（对应官方表第 E–Q 列）。 */
export const DEDUCTION_COLUMNS: DeductionColumnDef[] = [
  { key: 'allowedTotal', code: '合计', label: '允许加计扣除金额合计' },
  { key: 'personnel', code: '1', label: '人员人工费用' },
  { key: 'directInput', code: '2', label: '直接投入费用' },
  { key: 'depreciation', code: '3', label: '折旧费用' },
  { key: 'amortization', code: '4', label: '无形资产摊销' },
  { key: 'design', code: '5', label: '新产品设计费等' },
  { key: 'firstFiveSubtotal', code: '6', label: '前五项小计' },
  { key: 'otherRelated', code: '7.1', label: '其他相关费用合计', group: 'other' },
  { key: 'otherRelatedAdjusted', code: '7.2', label: '经限额调整后的其他相关费用', group: 'other' },
  { key: 'outsourcedDomestic', code: '8.1', label: '委托境内发生额', group: 'outsourced' },
  { key: 'outsourcedDomesticAllowed', code: '8.2', label: '允许扣除的委托境内', group: 'outsourced' },
  { key: 'outsourcedOverseas', code: '8.3', label: '委托境外发生额', group: 'outsourced' },
  { key: 'outsourcedOverseasAdjusted', code: '8.4', label: '经限额调整后的委托境外', group: 'outsourced' },
]

/** 判断两个 YYYY-MM-DD 日期是否跨年（汇总表按纳税年度计算）。 */
export function isCrossYear(startDate: string, endDate: string): boolean {
  if (!startDate || !endDate) return false
  return startDate.slice(0, 4) !== endDate.slice(0, 4)
}

/** 根据后端返回的限额比较结果生成人可读提示（不在前端重算金额）。 */
export function deductionLimitHints(summary: RdDeductionSummary | null): string[] {
  if (!summary) return []
  const hints: string[] = []
  const other = summary.limits.otherRelated
  if (other.isLimited) {
    hints.push(
      `其他相关费用实际发生 ${formatMoney(Number(other.actual))} 元，超过限额 ${formatMoney(Number(other.cap))} 元（前五项×10%/(1−10%)），按限额 ${formatMoney(Number(other.adjusted))} 元计入。`,
    )
  } else if (Number(other.actual) > 0) {
    hints.push(
      `其他相关费用实际发生 ${formatMoney(Number(other.actual))} 元，未超过合并限额 ${formatMoney(Number(other.cap))} 元，全额计入。`,
    )
  }
  const overseas = summary.limits.overseas
  if (overseas.isLimited) {
    hints.push(
      `委托境外研发费用按 80% 折算为 ${formatMoney(Number(overseas.base80))} 元，超过境内符合条件费用 2/3 限额 ${formatMoney(Number(overseas.cap))} 元，按 ${formatMoney(Number(overseas.adjusted))} 元计入。`,
    )
  } else if (Number(overseas.actual) > 0) {
    hints.push(
      `委托境外研发费用按 80% 折算为 ${formatMoney(Number(overseas.base80))} 元，未超过 2/3 限额 ${formatMoney(Number(overseas.cap))} 元，按 ${formatMoney(Number(overseas.adjusted))} 元计入。`,
    )
  }
  return hints
}

/** 2021版汇总表与《研发费用加计扣除优惠明细表》（A107012）栏次名称对照（不标行号）。 */
export const A107012_FIELD_HINTS: Array<{ summaryField: string; a107012Field: string; note: string }> = [
  {
    summaryField: '「金额合计」行 第 1–5 列、第 6 列',
    a107012Field: '自主研发人员人工、直接投入、折旧、无形资产摊销、新产品设计费等及小计',
    note: '按汇总表金额合计行对应栏次直接填列',
  },
  {
    summaryField: '「金额合计」行 第 7.2 列',
    a107012Field: '经限额调整后的其他相关费用',
    note: '已按全部项目统一计算 10% 合并限额（2021年第28号公告）',
  },
  {
    summaryField: '「金额合计」行 第 8.2 列、第 8.4 列',
    a107012Field: '委托境内研发费用（80%）、经限额调整后的委托境外研发费用',
    note: '境外部分已与境内符合条件研发费用的 2/3 取孰小',
  },
  {
    summaryField: '「费用化金额小计」行 允许加计扣除金额合计',
    a107012Field: '本年费用化支出合计',
    note: '于当年企业所得税汇算清缴（或 7 月/10 月预缴期）税前加计扣除',
  },
  {
    summaryField: '「资本化金额小计」行 允许加计扣除金额合计',
    a107012Field: '本年形成无形资产的资本化支出',
    note: '仅包含属期内已形成无形资产的资本化项目累计支出，以后年度分期摊销加计',
  },
]
