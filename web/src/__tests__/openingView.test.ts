/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'
import {
  buildAgencyRequestCopy,
  buildOpeningBaselineFingerprint,
  buildOpeningNextStepPlan,
  clearOpeningBaselineExportReceipt,
  isGeneralTaxpayerVatCode,
  isTaxRegistrationDone,
  loadOpeningBaselineExportReceipt,
  requiresOpeningBaselineExport,
  saveOpeningBaselineExportReceipt,
  shouldShowOpeningBalanceRow,
  summarizeOpeningBalances,
} from '@/utils/openingView'

describe('openingView helpers', () => {
  it('identifies general taxpayer VAT sub-accounts separately from small-scale VAT account', () => {
    expect(isGeneralTaxpayerVatCode('222100101')).toBe(true)
    expect(isGeneralTaxpayerVatCode('222100110')).toBe(true)
    expect(isGeneralTaxpayerVatCode('2221019')).toBe(true)
    expect(isGeneralTaxpayerVatCode('2221025')).toBe(true)
    expect(isGeneralTaxpayerVatCode('2221026')).toBe(false)
    expect(isGeneralTaxpayerVatCode('1002')).toBe(false)
  })

  it('filters out rare and general-taxpayer VAT accounts in common scope while preserving filled rows', () => {
    const commonCash = { account_code: '1002', account_name: '银行存款', debit_balance: 0, credit_balance: 0 }
    const rareBio = { account_code: '1421', account_name: '消耗性生物资产', debit_balance: 0, credit_balance: 0 }
    const filledBio = { account_code: '1421', account_name: '消耗性生物资产', debit_balance: 1200, credit_balance: 0 }
    const partnerBio = { account_code: '122199', account_name: '其他应收款-待收款项', partner_name: '张三', debit_balance: 0, credit_balance: 0 }
    const genVat = { account_code: '222100101', account_name: '进项税额', debit_balance: 0, credit_balance: 0 }

    expect(shouldShowOpeningBalanceRow(commonCash, { scope: 'common' })).toBe(true)
    expect(shouldShowOpeningBalanceRow(rareBio, { scope: 'common' })).toBe(false)
    expect(shouldShowOpeningBalanceRow(genVat, { scope: 'common', smallScaleTaxpayer: true })).toBe(false)
    expect(shouldShowOpeningBalanceRow(filledBio, { scope: 'common' })).toBe(true)
    expect(shouldShowOpeningBalanceRow(partnerBio, { scope: 'common' })).toBe(true)
    // 搜索全量透出冷门科目
    expect(shouldShowOpeningBalanceRow(rareBio, { scope: 'common', query: '生物' })).toBe(true)
    // 全部模式下全部可见
    expect(shouldShowOpeningBalanceRow(rareBio, { scope: 'all' })).toBe(true)
    expect(shouldShowOpeningBalanceRow(genVat, { scope: 'all' })).toBe(true)
  })

  it('builds natural agency request copy for check and handover scenes without blunt jargon', () => {
    const checkCopy = buildAgencyRequestCopy('2026-01 ～ 2026-09', '杭州惠保信网络科技有限公司')
    expect(checkCopy).toContain('杭州惠保信网络科技有限公司')
    expect(checkCopy).toContain('2026-01 ～ 2026-09')
    expect(checkCopy).toContain('科目余额表')
    expect(checkCopy).toContain('明细')
    expect(checkCopy).not.toContain('用于接账')

    const handoverCopy = buildAgencyRequestCopy('2026-01 ～ 2026-09', '杭州惠保信网络科技有限公司', 'handover')
    expect(handoverCopy).toContain('亲戚')
    expect(handoverCopy).toContain('杭州惠保信网络科技有限公司')
    expect(handoverCopy).toContain('2026-01 ～ 2026-09')
    expect(handoverCopy).toContain('科目余额表')
    expect(handoverCopy).toContain('电子税务局')
  })

  it('detects tax registration completion from setup readiness payload', () => {
    expect(isTaxRegistrationDone(null)).toBe(false)
    expect(isTaxRegistrationDone({ items: [{ key: 'tax_registration', status: 'todo' }] })).toBe(false)
    expect(isTaxRegistrationDone({ items: [{ key: 'tax_registration', status: 'done' }] })).toBe(true)
  })

  it('guides to tax registration first with monthly closing fallback when tax registration is not done', () => {
    const plan = buildOpeningNextStepPlan({
      taxRegistrationDone: false,
      startPeriod: '2026-06',
      mode: 'posted',
      voucherNo: '记-0001',
    })
    expect(plan.modalTitle).toContain('过账锁定')
    expect(plan.modalSummary).toContain('记-0001')
    expect(plan.primary.key).toBe('tax_registration')
    expect(plan.primary.description).toContain('报税清单')
    expect(plan.primary.to).toEqual({ path: '/tax-registration' })
    expect(plan.secondary.key).toBe('closing_wizard')
    expect(plan.secondary.description).toContain('暂估')
    expect(plan.secondary.to).toEqual({
      path: '/closing-wizard',
      query: { step: '1', month: '2026-06' },
    })
  })

  it('guides directly to monthly closing with startPeriod when tax registration is already done', () => {
    const plan = buildOpeningNextStepPlan({
      taxRegistrationDone: true,
      startPeriod: '2026-06',
      mode: 'zero_start',
    })
    expect(plan.modalTitle).toContain('从零起账')
    expect(plan.primary.key).toBe('closing_wizard')
    expect(plan.primary.to).toEqual({
      path: '/closing-wizard',
      query: { step: '1', month: '2026-06' },
    })
    expect(plan.secondary.key).toBe('dashboard')
    expect(plan.secondary.to).toEqual({ path: '/' })
  })

  it('omits month query when startPeriod is invalid', () => {
    const plan = buildOpeningNextStepPlan({
      taxRegistrationDone: true,
      startPeriod: '2026-13',
      mode: 'posted',
    })
    expect(plan.primary.to).toEqual({
      path: '/closing-wizard',
      query: { step: '1' },
    })
  })

  it('uses plain business wording in boss view while keeping accounting wording in accounting view', () => {
    const bossPlan = buildOpeningNextStepPlan({
      taxRegistrationDone: false,
      startPeriod: '2026-06',
      mode: 'posted',
      voucherNo: '记-0001',
      isBoss: true,
    })
    expect(bossPlan.modalTitle).toBe('初始余额已锁定')
    expect(bossPlan.modalSummary).toContain('记账起点')

    const accPlan = buildOpeningNextStepPlan({
      taxRegistrationDone: false,
      startPeriod: '2026-06',
      mode: 'posted',
      voucherNo: '记-0001',
      isBoss: false,
    })
    expect(accPlan.modalTitle).toBe('期初余额已过账锁定')
    expect(accPlan.modalSummary).toContain('记-0001')
    expect(accPlan.payrollHint).toBeUndefined()
  })

  it('adds payroll setup hint when opening balances contain 2211* or 2221012', () => {
    const plan = buildOpeningNextStepPlan({
      taxRegistrationDone: false,
      startPeriod: '2026-10',
      mode: 'posted',
      hasOpeningPayroll: true,
    })
    expect(plan.payrollHint).toContain('录入员工与社保公积金基数')
  })

  it('requires baseline export only when preview baseline is ready with focus > 0', () => {
    expect(requiresOpeningBaselineExport(null)).toBe(false)
    expect(requiresOpeningBaselineExport({ status: 'skipped', counts: { focus: 0 } })).toBe(false)
    expect(requiresOpeningBaselineExport({ status: 'ready', counts: { focus: 0 } })).toBe(false)
    expect(requiresOpeningBaselineExport({ status: 'ready', counts: { focus: 2 } })).toBe(true)
  })

  it('builds deterministic order-independent fingerprint ignoring zero rows and reacting to data changes', () => {
    const base = buildOpeningBaselineFingerprint({
      fiscalYear: 2026,
      startPeriod: '2026-06',
      items: [
        { account_code: '1002', debit_balance: 10000, credit_balance: 0 },
        { account_code: '3001', debit_balance: 0, credit_balance: 10000 },
        { account_code: '1001', debit_balance: 0, credit_balance: 0 },
      ],
      ytdItems: [
        { account_code: '5001', debit_balance: 0, credit_balance: 5000 },
      ],
    })
    const reordered = buildOpeningBaselineFingerprint({
      fiscalYear: 2026,
      startPeriod: '2026-06',
      items: [
        { account_code: '3001', debit_balance: 0, credit_balance: 10000 },
        { account_code: '1002', debit_balance: 10000, credit_balance: 0 },
      ],
      ytdItems: [
        { account_code: '5001', debit_balance: 0, credit_balance: 5000 },
        { account_code: '5401', debit_balance: 0, credit_balance: 0 },
      ],
    })
    const changedAmount = buildOpeningBaselineFingerprint({
      fiscalYear: 2026,
      startPeriod: '2026-06',
      items: [
        { account_code: '1002', debit_balance: 10001, credit_balance: 0 },
        { account_code: '3001', debit_balance: 0, credit_balance: 10001 },
      ],
      ytdItems: [
        { account_code: '5001', debit_balance: 0, credit_balance: 5000 },
      ],
    })
    const changedPeriod = buildOpeningBaselineFingerprint({
      fiscalYear: 2026,
      startPeriod: '2026-07',
      items: [
        { account_code: '1002', debit_balance: 10000, credit_balance: 0 },
        { account_code: '3001', debit_balance: 0, credit_balance: 10000 },
      ],
      ytdItems: [
        { account_code: '5001', debit_balance: 0, credit_balance: 5000 },
      ],
    })
    expect(reordered).toBe(base)
    expect(changedAmount).not.toBe(base)
    expect(changedPeriod).not.toBe(base)
  })

  it('persists, validates fingerprint match, and clears opening baseline export receipt', () => {
    const receipt = {
      format: 'pdf' as const,
      exportedAt: '2026-12-15T10:00:00.000Z',
      fingerprint: 'fp-abc',
      focusCount: 2,
    }
    saveOpeningBaselineExportReceipt('c_42', 2026, '2026-06', receipt)
    expect(loadOpeningBaselineExportReceipt('c_42', 2026, '2026-06', 'fp-abc')).toEqual(receipt)
    expect(loadOpeningBaselineExportReceipt('c_42', 2026, '2026-06', 'fp-changed')).toBeNull()
    clearOpeningBaselineExportReceipt('c_42', 2026, '2026-06')
    expect(loadOpeningBaselineExportReceipt('c_42', 2026, '2026-06', 'fp-abc')).toBeNull()
  })

  it('summarizes boss-view opening balances with contra-assets deducted and accounting equation preserved', () => {
    const summary = summarizeOpeningBalances([
      { account_code: '1001', debit_balance: 500, credit_balance: 0 },
      { account_code: '1002', debit_balance: 85000, credit_balance: 0 },
      { account_code: '1012001', debit_balance: 1500, credit_balance: 0 },
      { account_code: '1601', debit_balance: 20000, credit_balance: 0 },
      { account_code: '1602', debit_balance: 0, credit_balance: 4000 }, // 累计折旧备抵
      { account_code: '2202', debit_balance: 0, credit_balance: 30000 },
      { account_code: '3001', debit_balance: 0, credit_balance: 80000 },
      { account_code: '3104006', debit_balance: 7000, credit_balance: 0 }, // 累计亏损借方
      { account_code: '1122', debit_balance: 0, credit_balance: 0 },
    ])
    expect(summary.cashTotal).toBe(87000)
    expect(summary.assetTotal).toBe(103000) // 500 + 85000 + 1500 + 20000 - 4000
    expect(summary.liabilityTotal).toBe(30000)
    expect(summary.equityTotal).toBe(73000) // 80000 - 7000
    expect(summary.assetTotal).toBe(summary.liabilityTotal + summary.equityTotal)
    expect(summary.filledCount).toBe(8)
  })
})
