/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import type { PlatformBillReviewSuggestion } from '@/api/platform-bill'

/**
 * 平台账单「解析成功但 0 笔交易」的提示文案。
 *
 * 解析成功但没有任何可入账交易 ≠ 格式错误：最常见是导出的期间里本来就没有
 * 交易（比如按日导出只导了一天，而那天没有收款）。把这种情况说成「请检查
 * 文件格式」会让人去核对一个根本没问题的文件。期间取自账单文件头的
 * 「起始日期/终止日期」，支付宝解析器已归一到 periodStart/periodEnd。
 */
export function emptyBillWarning(summary?: Record<string, any> | null): string {
  const periodStart = String(summary?.periodStart || '')
  const periodEnd = String(summary?.periodEnd || '')
  const period = periodStart && periodEnd
    ? (periodStart === periodEnd ? periodStart : `${periodStart} ~ ${periodEnd}`)
    : ''
  return period
    ? `账单解析成功，但 ${period} 期间没有任何交易记录（交易合计 0 笔），无需导入；请确认导出的日期范围是否正确`
    : '账单解析成功，但该文件里没有任何可入账的交易记录，请确认导出的账单期间是否正确'
}

export interface ReviewCategoryChoice {
  direction: 'income' | 'expense' | 'owner_transfer'
  category: string
  accountCode: string
  accountName: string
  entryMode: 'normal' | 'expense_offset'
}

export interface ReviewSelectOption {
  label: string
  value: string
  disabled?: boolean
}

export function encodeReviewOptionValue(choice: {
  direction: string
  category: string
  accountCode: string
  accountName: string
  entryMode?: string
}): string {
  return [
    choice.direction,
    choice.category,
    choice.accountCode,
    choice.accountName,
    choice.entryMode || 'normal',
  ].join('|')
}

export function parseReviewOptionValue(value: string): ReviewCategoryChoice | null {
  const raw = String(value || '').trim()
  if (!raw || raw.startsWith('__header_')) return null
  const parts = raw.split('|')
  if (parts.length < 4) return null
  const direction = parts[0] as ReviewCategoryChoice['direction']
  if (!['income', 'expense', 'owner_transfer'].includes(direction)) return null
  const entryMode = parts[4] === 'expense_offset' ? 'expense_offset' : 'normal'
  return {
    direction,
    category: parts[1] || '',
    accountCode: parts[2] || '',
    accountName: parts[3] || '',
    entryMode,
  }
}

export const ALIPAY_REVIEW_INFLOW_OPTIONS: ReviewSelectOption[] = [
  {
    label: '手续费/服务费冲减（5603002，退费不计税）',
    value: encodeReviewOptionValue({
      direction: 'expense',
      category: '银行及金融手续费',
      accountCode: '5603002',
      accountName: '财务费用-手续费',
      entryMode: 'expense_offset',
    }),
  },
  {
    label: '往来退款/退保证金（122199，不计收入）',
    value: encodeReviewOptionValue({
      direction: 'income',
      category: '往来退款',
      accountCode: '122199',
      accountName: '其他应收款-待收款项',
      entryMode: 'normal',
    }),
  },
  {
    label: '股东垫付/备用金转入（2241，不计税）',
    value: encodeReviewOptionValue({
      direction: 'owner_transfer',
      category: '股东垫付',
      accountCode: '2241',
      accountName: '其他应付款',
      entryMode: 'normal',
    }),
  },
  {
    label: '往来暂收款（2241，不计收入）',
    value: encodeReviewOptionValue({
      direction: 'owner_transfer',
      category: '其他应付款',
      accountCode: '2241',
      accountName: '其他应付款',
      entryMode: 'normal',
    }),
  },
  {
    label: '营业外收入（5301，赔款/违约金等）',
    value: encodeReviewOptionValue({
      direction: 'income',
      category: '营业外收入',
      accountCode: '5301',
      accountName: '营业外收入',
      entryMode: 'normal',
    }),
  },
  {
    label: '政府补助/财政返还（5301002）',
    value: encodeReviewOptionValue({
      direction: 'income',
      category: '政府补助',
      accountCode: '5301002',
      accountName: '营业外收入-政府补助',
      entryMode: 'normal',
    }),
  },
  {
    label: '主营业务收入（5001，自动价税分离）',
    value: encodeReviewOptionValue({
      direction: 'income',
      category: '主营业务收入',
      accountCode: '5001',
      accountName: '主营业务收入',
      entryMode: 'normal',
    }),
  },
  {
    label: '其他业务收入（5051，自动价税分离）',
    value: encodeReviewOptionValue({
      direction: 'income',
      category: '其他业务收入',
      accountCode: '5051',
      accountName: '其他业务收入',
      entryMode: 'normal',
    }),
  },
  {
    label: '股东投入/实收资本（3001）',
    value: encodeReviewOptionValue({
      direction: 'owner_transfer',
      category: '股东投入',
      accountCode: '3001',
      accountName: '实收资本',
      entryMode: 'normal',
    }),
  },
  {
    label: '对公银行充值转入（1002，注意勿与银行端重复）',
    value: encodeReviewOptionValue({
      direction: 'owner_transfer',
      category: '充值划转',
      accountCode: '1002',
      accountName: '银行存款',
      entryMode: 'normal',
    }),
  },
]

export const ALIPAY_REVIEW_OUTFLOW_OPTIONS: ReviewSelectOption[] = [
  {
    label: '平台服务费/手续费（5603002）',
    value: encodeReviewOptionValue({
      direction: 'expense',
      category: '银行及金融手续费',
      accountCode: '5603002',
      accountName: '财务费用-手续费',
      entryMode: 'normal',
    }),
  },
  {
    label: '信息技术服务费/软件订阅（5602015）',
    value: encodeReviewOptionValue({
      direction: 'expense',
      category: '信息技术服务费',
      accountCode: '5602015',
      accountName: '管理费用-信息技术服务费',
      entryMode: 'normal',
    }),
  },
  {
    label: '推广费/广告宣传（5601016）',
    value: encodeReviewOptionValue({
      direction: 'expense',
      category: '推广费',
      accountCode: '5601016',
      accountName: '销售费用-业务宣传费',
      entryMode: 'normal',
    }),
  },
  {
    label: '运费及物流（5601011）',
    value: encodeReviewOptionValue({
      direction: 'expense',
      category: '运费及物流',
      accountCode: '5601011',
      accountName: '销售费用-运输费',
      entryMode: 'normal',
    }),
  },
  {
    label: '办公费（5602004）',
    value: encodeReviewOptionValue({
      direction: 'expense',
      category: '办公费',
      accountCode: '5602004',
      accountName: '管理费用-办公费',
      entryMode: 'normal',
    }),
  },
  {
    label: '差旅费（5602006）',
    value: encodeReviewOptionValue({
      direction: 'expense',
      category: '差旅费',
      accountCode: '5602006',
      accountName: '管理费用-差旅费',
      entryMode: 'normal',
    }),
  },
  {
    label: '商品采购（1405）',
    value: encodeReviewOptionValue({
      direction: 'expense',
      category: '商品采购',
      accountCode: '1405',
      accountName: '库存商品',
      entryMode: 'normal',
    }),
  },
  {
    label: '供应商付款（2202）',
    value: encodeReviewOptionValue({
      direction: 'expense',
      category: '供应商付款',
      accountCode: '2202',
      accountName: '应付账款',
      entryMode: 'normal',
    }),
  },
  {
    label: '支付押金/保证金/暂付款（122199）',
    value: encodeReviewOptionValue({
      direction: 'expense',
      category: '往来款',
      accountCode: '122199',
      accountName: '其他应收款-待收款项',
      entryMode: 'normal',
    }),
  },
  {
    label: '归还股东垫付款（2241）',
    value: encodeReviewOptionValue({
      direction: 'owner_transfer',
      category: '股东垫付报销',
      accountCode: '2241',
      accountName: '其他应付款',
      entryMode: 'normal',
    }),
  },
  {
    label: '股东取现（122102）',
    value: encodeReviewOptionValue({
      direction: 'owner_transfer',
      category: '股东取现',
      accountCode: '122102',
      accountName: '其他应收款-股东',
      entryMode: 'normal',
    }),
  },
  {
    label: '其他支出（5602999）',
    value: encodeReviewOptionValue({
      direction: 'expense',
      category: '其他支出',
      accountCode: '5602999',
      accountName: '管理费用-其他',
      entryMode: 'normal',
    }),
  },
]

export function getReviewSelectOptions(
  flowDirection: 'inflow' | 'outflow',
  currentValue?: string,
): ReviewSelectOption[] {
  const base = flowDirection === 'inflow'
    ? ALIPAY_REVIEW_INFLOW_OPTIONS
    : ALIPAY_REVIEW_OUTFLOW_OPTIONS
  if (!currentValue || base.some((o) => o.value === currentValue)) {
    return base
  }
  const parsed = parseReviewOptionValue(currentValue)
  if (!parsed) return base
  const suffix = parsed.entryMode === 'expense_offset' ? '，冲减费用' : ''
  return [
    {
      label: `${parsed.category}（${parsed.accountCode} ${parsed.accountName}${suffix}）`,
      value: currentValue,
    },
    ...base,
  ]
}

export function buildReviewChoiceFromSuggestion(
  flowDirection: 'inflow' | 'outflow',
  suggestion: Pick<
    PlatformBillReviewSuggestion,
    'direction' | 'category' | 'accountCode' | 'accountName' | 'entryMode'
  >,
): string {
  const options = flowDirection === 'inflow'
    ? ALIPAY_REVIEW_INFLOW_OPTIONS
    : ALIPAY_REVIEW_OUTFLOW_OPTIONS
  const exact = encodeReviewOptionValue(suggestion)
  if (options.some((o) => o.value === exact)) return exact
  const byCodeAndMode = options.find((o) => {
    const parsed = parseReviewOptionValue(o.value)
    return parsed
      && parsed.accountCode === suggestion.accountCode
      && parsed.entryMode === (suggestion.entryMode || 'normal')
  })
  return byCodeAndMode ? byCodeAndMode.value : exact
}

export function formatReviewVoucherLines(
  preview?: PlatformBillReviewSuggestion['voucherPreview'] | null,
): string {
  if (!preview) return ''
  const fmt = (side: string, lines: { accountCode: string; accountName: string; amount: number }[]) =>
    lines
      .map((l) => `${side}：${l.accountCode} ${l.accountName} ${Number(l.amount).toFixed(2)}`)
      .join('、')
  const parts = [
    preview.debit?.length ? fmt('借', preview.debit) : '',
    preview.credit?.length ? fmt('贷', preview.credit) : '',
  ].filter(Boolean)
  return parts.join(' ｜ ')
}

export interface PlatformReviewCardState {
  activeChoice: ReviewCategoryChoice | null
  matchesSuggestion: boolean
  isSkipSuggested: boolean
  isHighConf: boolean
  isNeedsAttention: boolean
  badgeLabel: string
}

export function resolvePlatformReviewCardState(item: {
  flow_direction: 'inflow' | 'outflow'
  selectedOption: string
  suggestion: PlatformBillReviewSuggestion | null
}): PlatformReviewCardState {
  const activeChoice = parseReviewOptionValue(item.selectedOption)
  const suggestion = item.suggestion
  const suggestedValue = suggestion && suggestion.action !== 'skip'
    ? buildReviewChoiceFromSuggestion(item.flow_direction, suggestion)
    : ''
  const matchesSuggestion = Boolean(
    activeChoice
      && suggestion
      && suggestion.action !== 'skip'
      && item.selectedOption === suggestedValue,
  )
  const isSkipSuggested = !activeChoice && suggestion?.action === 'skip'
  const isHighConf = Boolean(
    activeChoice
      && !(matchesSuggestion && (suggestion?.confidence ?? 1) < 0.75),
  )
  const isNeedsAttention = !isHighConf

  let badgeLabel = ''
  if (isSkipSuggested) {
    badgeLabel = '建议跳过'
  } else if (matchesSuggestion && suggestion) {
    badgeLabel = `AI ${Math.round(suggestion.confidence * 100)}%`
  } else if (activeChoice) {
    badgeLabel = '已手动指定'
  }

  return {
    activeChoice,
    matchesSuggestion,
    isSkipSuggested,
    isHighConf,
    isNeedsAttention,
    badgeLabel,
  }
}
