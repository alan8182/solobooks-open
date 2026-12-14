/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'
import type { PlatformBillReviewSuggestion } from '@/api/platform-bill'
import {
  buildReviewChoiceFromSuggestion,
  emptyBillWarning,
  encodeReviewOptionValue,
  formatReviewVoucherLines,
  getReviewSelectOptions,
  parseReviewOptionValue,
  platformBillLabel,
  resolvePlatformReviewCardState,
} from '@/utils/platformBill'

describe('platformBillLabel（平台展示名）', () => {
  it('覆盖微信/支付宝/汇来米，未知平台回退通用名', () => {
    expect(platformBillLabel('wechat')).toBe('微信支付')
    expect(platformBillLabel('alipay')).toBe('支付宝')
    expect(platformBillLabel('huilaimi')).toBe('汇来米')
    expect(platformBillLabel('')).toBe('平台账单')
    expect(platformBillLabel(undefined)).toBe('平台账单')
  })
})

describe('emptyBillWarning（空账单提示）', () => {
  it('支付宝单日账单点名具体日期，不再误导成格式错误', () => {
    // 真实案例：2026-11-10 全天空交易，旧文案提示「请检查文件格式」
    const message = emptyBillWarning({ periodStart: '2026-11-10', periodEnd: '2026-11-10' })
    expect(message).toContain('2026-11-10')
    expect(message).toContain('没有任何交易记录')
    expect(message).not.toContain('请检查文件格式')
    expect(message).toContain('无需导入')
  })

  it('跨日期间显示起止范围', () => {
    const message = emptyBillWarning({ periodStart: '2026-11-01', periodEnd: '2026-11-30' })
    expect(message).toContain('2026-11-01 ~ 2026-11-30')
  })

  it('微信等无 period 字段的账单退回通用文案', () => {
    expect(emptyBillWarning({ 总交易单数: 0 })).toContain('请确认导出的账单期间')
    expect(emptyBillWarning(undefined)).toContain('请确认导出的账单期间')
    expect(emptyBillWarning(null)).toContain('请确认导出的账单期间')
  })
})

describe('alipay fund review helpers（资金账单待确认辅助）', () => {
  it('编码/解析科目选项保留 expense_offset 语义', () => {
    const val = buildReviewChoiceFromSuggestion('inflow', {
      direction: 'expense',
      category: '银行及金融手续费',
      accountCode: '5603002',
      accountName: '财务费用-手续费',
      entryMode: 'expense_offset',
    })
    const parsed = parseReviewOptionValue(val)
    expect(parsed).toEqual({
      direction: 'expense',
      category: '银行及金融手续费',
      accountCode: '5603002',
      accountName: '财务费用-手续费',
      entryMode: 'expense_offset',
    })
  })

  it('AI 推荐非预设科目时自动注入选项列表以便回显', () => {
    const customVal = encodeReviewOptionValue({
      direction: 'expense',
      category: '罚款支出',
      accountCode: '5711011',
      accountName: '营业外支出-罚款支出',
      entryMode: 'normal',
    })
    const options = getReviewSelectOptions('outflow', customVal)
    expect(options[0].value).toBe(customVal)
    expect(options[0].label).toContain('5711011')
  })

  it('格式化借贷分录预览文案', () => {
    const text = formatReviewVoucherLines({
      debit: [{ accountCode: '1012002', accountName: '支付宝待结算', amount: 20.17 }],
      credit: [{ accountCode: '5603002', accountName: '财务费用-手续费', amount: 20.17 }],
    })
    expect(text).toBe('借：1012002 支付宝待结算 20.17 ｜ 贷：5603002 财务费用-手续费 20.17')
  })

  it('卡片派生状态正确区分未识别、高置信、低置信、建议跳过与手动改分类', () => {
    const baseSuggestion: PlatformBillReviewSuggestion = {
      dedupFingerprint: 'fp-1',
      action: 'record',
      entryMode: 'expense_offset',
      direction: 'expense',
      category: '银行及金融手续费',
      accountCode: '5603002',
      accountName: '财务费用-手续费',
      title: '淘宝软件服务费返还',
      confidence: 0.95,
      reason: '平台返还基础软件服务费，冲减财务费用-手续费',
      vatAmount: 0,
      vatSeparated: false,
      voucherPreview: {
        debit: [{ accountCode: '1012002', accountName: '支付宝待结算', amount: 20.17 }],
        credit: [{ accountCode: '5603002', accountName: '财务费用-手续费', amount: 20.17 }],
      },
    }
    const aiSelected = buildReviewChoiceFromSuggestion('inflow', baseSuggestion)

    // 1. 未识别
    expect(resolvePlatformReviewCardState({
      flow_direction: 'inflow',
      selectedOption: '',
      suggestion: null,
    })).toEqual({
      activeChoice: null,
      matchesSuggestion: false,
      isSkipSuggested: false,
      isHighConf: false,
      isNeedsAttention: true,
      badgeLabel: '',
    })

    // 2. 高置信（95%）AI 建议 -> high-conf（白底蓝条）
    const highConf = resolvePlatformReviewCardState({
      flow_direction: 'inflow',
      selectedOption: aiSelected,
      suggestion: baseSuggestion,
    })
    expect(highConf.isHighConf).toBe(true)
    expect(highConf.isNeedsAttention).toBe(false)
    expect(highConf.matchesSuggestion).toBe(true)
    expect(highConf.badgeLabel).toBe('AI 95%')

    // 3. 低置信（60%）AI 建议 -> needs-attention（黄底警告条）
    const lowConf = resolvePlatformReviewCardState({
      flow_direction: 'inflow',
      selectedOption: aiSelected,
      suggestion: { ...baseSuggestion, confidence: 0.6 },
    })
    expect(lowConf.isHighConf).toBe(false)
    expect(lowConf.isNeedsAttention).toBe(true)
    expect(lowConf.badgeLabel).toBe('AI 60%')

    // 4. AI 建议跳过 -> needs-attention + isSkipSuggested
    const skipSuggested = resolvePlatformReviewCardState({
      flow_direction: 'inflow',
      selectedOption: '',
      suggestion: { ...baseSuggestion, action: 'skip', category: '内部划转', confidence: 0.9 },
    })
    expect(skipSuggested.isSkipSuggested).toBe(true)
    expect(skipSuggested.isHighConf).toBe(false)
    expect(skipSuggested.badgeLabel).toBe('建议跳过')

    // 5. 用户手动改分类覆盖低置信或跳过建议 -> high-conf + 已手动指定
    const manualValue = encodeReviewOptionValue({
      direction: 'income',
      category: '营业外收入',
      accountCode: '5301',
      accountName: '营业外收入',
      entryMode: 'normal',
    })
    const manualOverride = resolvePlatformReviewCardState({
      flow_direction: 'inflow',
      selectedOption: manualValue,
      suggestion: { ...baseSuggestion, action: 'skip', confidence: 0.5 },
    })
    expect(manualOverride.isHighConf).toBe(true)
    expect(manualOverride.isNeedsAttention).toBe(false)
    expect(manualOverride.matchesSuggestion).toBe(false)
    expect(manualOverride.badgeLabel).toBe('已手动指定')
  })
})
