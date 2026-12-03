/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'
import {
  amountSignForDirection,
  generateVoucherLines,
  getSubAccountCodeRule,
  normalizeVoucherLines,
  validateNewAccountCode,
} from '@/utils/accounting'
import { EXPENSE_CATEGORIES, OWNER_TRANSFER_CATEGORIES } from '@/utils/constants'

describe('generateVoucherLines', () => {
  it('maps bank interest income to financial expense interest income, not main revenue', () => {
    const lines = generateVoucherLines({
      type: 'income',
      category: '利息收入',
      amount: 4.15,
      payer: 'company_account',
    })

    expect(lines).toEqual([
      { code: '1002', name: '银行存款', side: 'debit', amount: 4.15 },
      { code: '5603005', name: '财务费用-利息收入', side: 'credit', amount: 4.15 },
    ])
  })

  it('maps 税费缴纳 to the small-scale taxpayer VAT leaf account', () => {
    const lines = generateVoucherLines({
      type: 'expense',
      category: '税费缴纳',
      amount: 300,
      payer: 'company_account',
    })

    expect(lines[0]).toEqual({
      code: '2221026',
      name: '应交增值税（小规模纳税人专用）',
      side: 'debit',
      amount: 300,
    })
  })

  it('maps backend expense categories without falling back to generic other expense', () => {
    const rdLines = generateVoucherLines({
      type: 'expense',
      category: '研发支出-费用化支出',
      amount: 1200,
      payer: 'company_account',
    })
    const prepayLines = generateVoucherLines({
      type: 'expense',
      category: '预付账款',
      amount: 500,
      payer: 'company_account',
    })

    expect(rdLines[0]).toEqual({ code: '4301', name: '研发支出-费用化支出', side: 'debit', amount: 1200 })
    expect(prepayLines[0]).toEqual({ code: '1123', name: '预付账款', side: 'debit', amount: 500 })
  })

  it('credits the named employee payable when an employee paid the expense', () => {
    const lines = generateVoucherLines({
      type: 'expense',
      category: '信息技术服务费',
      amount: 300,
      payer: 'employee_personal:杨云飞',
    })

    expect(lines).toEqual([
      { code: '5602015', name: '管理费用-信息技术服务费', side: 'debit', amount: 300 },
      // 科目名只取科目表；员工身份落在往来单位（仅展示，落库由服务端回填）
      { code: '2241', name: '其他应付款', side: 'credit', amount: 300, auxiliary: { partner_name: '杨云飞' } },
    ])
  })

  it('credits the standard payable with a display-only partner for boss payments', () => {
    const lines = generateVoucherLines({
      type: 'expense',
      category: '办公费',
      amount: 100,
      payer: 'boss_personal',
    })

    expect(lines[1]).toEqual({
      code: '2241',
      name: '其他应付款',
      side: 'credit',
      amount: 100,
      auxiliary: { partner_name: '股东' },
    })
  })

  it('keeps line auxiliary when normalizing server voucher lines', () => {
    const lines = normalizeVoucherLines({
      credit: [{
        accountCode: '2241',
        accountName: '其他应付款',
        amount: '100.00',
        auxiliary: { partner_id: 'pt-1', partner_name: '张三' },
      }],
    })

    expect(lines[0].auxiliary).toEqual({ partner_id: 'pt-1', partner_name: '张三' })
  })

  it('maps 股东投入 to bank debit and paid-in capital credit', () => {
    const lines = generateVoucherLines({
      type: 'owner_transfer',
      category: '股东投入',
      amount: 50000,
      payer: 'company_account',
    })

    expect(lines).toEqual([
      { code: '1002', name: '银行存款', side: 'debit', amount: 50000 },
      { code: '3001', name: '实收资本', side: 'credit', amount: 50000 },
    ])
  })

  it('keeps 老板投入 as a legacy alias of 股东投入', () => {
    const lines = generateVoucherLines({
      type: 'owner_transfer',
      category: '老板投入',
      amount: 10000,
    })

    expect(lines[1]).toEqual({ code: '3001', name: '实收资本', side: 'credit', amount: 10000 })
  })

  it('maps 股东取现 as a bank outflow receivable from shareholder', () => {
    const lines = generateVoucherLines({
      type: 'owner_transfer',
      category: '股东取现',
      amount: 2000,
    })

    expect(lines).toEqual([
      { code: '122102', name: '其他应收款-股东', side: 'debit', amount: 2000 },
      { code: '1002', name: '银行存款', side: 'credit', amount: 2000 },
    ])
  })

  it('never emits container codes (1221/2211/2221) in reconstructed voucher lines', () => {
    const categories = ['股东取现', '老板取现', '其他应收款', '往来款', '税费缴纳']
    for (const category of categories) {
      const lines = generateVoucherLines({
        type: category === '税费缴纳' ? 'expense' : category === '其他应付款' ? 'income' : 'owner_transfer',
        category,
        amount: 100,
      } as any)
      for (const line of lines) {
        expect(['1221', '2211', '2221']).not.toContain(line.code)
      }
    }
  })
})

describe('amountSignForDirection', () => {
  it('shows 股东投入 as an inflow and 股东取现 as an outflow', () => {
    expect(amountSignForDirection('owner_transfer', '股东投入')).toBe('+')
    expect(amountSignForDirection('owner_transfer', '股东取现')).toBe('-')
  })

  it('shows reimbursement settlements as cash outflows', () => {
    expect(amountSignForDirection('owner_transfer', '股东垫付报销')).toBe('-')
    expect(amountSignForDirection('owner_transfer', '员工垫付报销')).toBe('-')
  })
})

describe('reimbursement category direction', () => {
  it('only offers reimbursement settlement categories for owner transfers', () => {
    expect(EXPENSE_CATEGORIES).not.toContain('股东垫付报销')
    expect(EXPENSE_CATEGORIES).not.toContain('员工垫付报销')
    expect(OWNER_TRANSFER_CATEGORIES).toContain('股东垫付报销')
    expect(OWNER_TRANSFER_CATEGORIES).toContain('员工垫付报销')
  })
})

describe('sub-account code rules and validation', () => {
  it('supports 7-digit sub-accounts under 7-digit parents like 5601 and skips 999 sentinels', () => {
    const siblings5601 = [
      '5601001', '5601002', '5601003', '5601004', '5601005', '5601006',
      '5601007', '5601008', '5601009', '5601010', '5601011', '5601012',
      '5601013', '5601014', '5601015', '5601016',
    ]
    const rule5601 = getSubAccountCodeRule('5601', siblings5601)
    expect(rule5601.expectedLength).toBe(7)
    expect(rule5601.suggestedCode).toBe('5601017')
    expect(
      validateNewAccountCode({ code: '5601017', level: 2, parentCode: '5601', siblingCodes: siblings5601 }),
    ).toBeNull()
    expect(
      validateNewAccountCode({ code: '560101', level: 2, parentCode: '5601', siblingCodes: siblings5601 }),
    ).toContain('7 位数字')

    const siblings5602 = [
      '5602001', '5602002', '5602004', '5602005', '5602006', '5602007',
      '5602011', '5602013', '5602014', '5602015', '5602016', '5602017', '5602999',
    ]
    const rule5602 = getSubAccountCodeRule('5602', siblings5602)
    expect(rule5602.suggestedCode).toBe('5602003')

    const contiguous5602 = [
      '5602001', '5602002', '5602003', '5602004', '5602005', '5602006',
      '5602007', '5602008', '5602009', '5602010', '5602011', '5602012',
      '5602013', '5602014', '5602015', '5602016', '5602017', '5602999',
    ]
    expect(getSubAccountCodeRule('5602', contiguous5602).suggestedCode).toBe('5602018')
  })

  it('preserves 6-digit consistency under 6-digit parents like 1221', () => {
    const siblings1221 = ['122101', '122102', '122103', '122199']
    const rule = getSubAccountCodeRule('1221', siblings1221)
    expect(rule.expectedLength).toBe(6)
    expect(rule.suggestedCode).toBe('122104')
    expect(
      validateNewAccountCode({ code: '122104', level: 2, parentCode: '1221', siblingCodes: siblings1221 }),
    ).toBeNull()
    expect(
      validateNewAccountCode({ code: '1221004', level: 2, parentCode: '1221', siblingCodes: siblings1221 }),
    ).toContain('6 位数字')
  })

  it('defaults childless parents to 7-digit suggestion while allowing 6 or 7 digits', () => {
    const rule = getSubAccountCodeRule('1002', [])
    expect(rule.expectedLength).toBeNull()
    expect(rule.suggestedCode).toBe('1002001')
    expect(validateNewAccountCode({ code: '1002001', level: 2, parentCode: '1002', siblingCodes: [] })).toBeNull()
    expect(validateNewAccountCode({ code: '100201', level: 2, parentCode: '1002', siblingCodes: [] })).toBeNull()
    expect(validateNewAccountCode({ code: '10021', level: 2, parentCode: '1002', siblingCodes: [] })).toContain('6 或 7 位')
    expect(validateNewAccountCode({ code: '10020001', level: 2, parentCode: '1002', siblingCodes: [] })).toContain('6 或 7 位')
    expect(validateNewAccountCode({ code: '1003001', level: 2, parentCode: '1002', siblingCodes: [] })).toContain('1002 开头')
  })

  it('blocks prefix collisions across mixed legacy sibling widths and validates level-1 codes', () => {
    const mixedSiblings = ['560102', '5601015']
    expect(
      validateNewAccountCode({ code: '560101', level: 2, parentCode: '5601', siblingCodes: mixedSiblings }),
    ).toContain('前缀冲突')
    expect(
      validateNewAccountCode({ code: '5601021', level: 2, parentCode: '5601', siblingCodes: mixedSiblings }),
    ).toContain('前缀冲突')
    expect(
      validateNewAccountCode({ code: '5601017', level: 2, parentCode: '5601', siblingCodes: mixedSiblings }),
    ).toBeNull()

    expect(validateNewAccountCode({ code: '1003', level: 1 })).toBeNull()
    expect(validateNewAccountCode({ code: '100', level: 1 })).toContain('4 位数字')
    expect(validateNewAccountCode({ code: '10031', level: 1 })).toContain('4 位数字')
    expect(validateNewAccountCode({ code: '10A3', level: 1 })).toContain('纯数字')
  })
})
