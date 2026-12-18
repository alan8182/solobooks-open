/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it, vi, beforeEach } from 'vitest'
import { mount } from '@vue/test-utils'
import { defineComponent, h, nextTick } from 'vue'
import { NCheckbox, NMessageProvider } from 'naive-ui'
import InvoiceImportDrawer from '@/pages/invoice/InvoiceImportDrawer.vue'
import {
  formatClosedPeriodBackfillNotice,
  formatClosedPeriodVatWarning,
  formatMonthSpan,
  formatPreOpeningSummaryText,
  invoiceBackfillPayload,
  invoicePreviewRow,
  isInvoiceRowImportable,
  mergePreOpeningSummaries,
  preOpeningCutoffLabel,
  preOpeningRowTagText,
  summarizePreOpeningRows,
} from '@/utils/invoiceImport'
import * as invoiceApi from '@/api/invoice'

vi.mock('@/api/invoice', () => ({
  parseInvoiceRows: vi.fn(),
  importInvoices: vi.fn(),
  parseInvoiceColumns: vi.fn(),
}))

vi.mock('@/api/rd', () => ({
  getRdProjects: vi.fn().mockResolvedValue([]),
  getRdExpenseTypes: vi.fn().mockResolvedValue({ items: [] }),
}))

vi.mock('@/api/salary', () => ({
  getEmployees: vi.fn().mockResolvedValue([]),
}))

vi.mock('xlsx', () => ({
  read: vi.fn(() => ({ SheetNames: ['Sheet1'], Sheets: { Sheet1: {} } })),
  utils: {
    sheet_to_json: vi.fn(() => [
      {
        发票号码: 'INV-PRE-1',
        开票日期: '2026-09-20',
        销售方名称: '历史服务商',
        价税合计: 320,
      },
      {
        发票号码: 'INV-CUR-1',
        开票日期: '2026-10-12',
        销售方名称: '当期服务商',
        价税合计: 800,
      },
    ]),
  },
}))

function withProvider() {
  return defineComponent({
    render() {
      return h(NMessageProvider, null, {
        default: () => h(InvoiceImportDrawer, { show: true }),
      })
    },
  })
}

async function flush() {
  await nextTick()
  await new Promise((resolve) => setTimeout(resolve, 30))
  await nextTick()
}

describe('pre-opening invoice guard in utils & drawer', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('defaults pre-opening rows to skipped and emits backfillPriorPeriod only when checked', () => {
    const preRow = invoicePreviewRow({
      invoice_number: 'INV-PRE-1',
      is_pre_opening: true,
      direction: 'expense',
      category: '办公费',
    })
    const curRow = invoicePreviewRow({
      invoice_number: 'INV-CUR-1',
      is_pre_opening: false,
      direction: 'expense',
      category: '办公费',
    })

    expect(preRow._backfillPriorPeriod).toBe(false)
    expect(isInvoiceRowImportable(preRow)).toBe(false)
    expect(isInvoiceRowImportable(curRow)).toBe(true)
    expect(invoiceBackfillPayload(preRow)).toEqual({})

    preRow._backfillPriorPeriod = true
    expect(isInvoiceRowImportable(preRow)).toBe(true)
    expect(invoiceBackfillPayload(preRow)).toEqual({ backfillPriorPeriod: true })
    expect(invoiceBackfillPayload({ is_pre_opening: false, _backfillPriorPeriod: true })).toEqual({})
  })

  it('skips pre-opening row by default and submits backfillPriorPeriod=true when checked', async () => {
    const validRows = [
      {
        invoice_number: 'INV-PRE-1',
        invoice_date: '2026-09-20',
        seller_name: '历史服务商',
        amount: 320,
        direction: 'expense',
        category: '办公费',
        is_pre_opening: true,
        pre_opening_days_before: 11,
      },
      {
        invoice_number: 'INV-CUR-1',
        invoice_date: '2026-10-12',
        seller_name: '当期服务商',
        amount: 800,
        direction: 'expense',
        category: '信息技术服务费',
        is_pre_opening: false,
      },
    ]

    vi.mocked(invoiceApi.parseInvoiceRows).mockResolvedValue({
      valid: validRows,
      errors: [],
      total: 2,
      valid_count: 2,
      opening_date: '2026-10-01',
      backfill_date: '2026-10-01',
      pre_opening_count: 1,
      pre_opening_hint: '检测到 1 张贴近期初切换日（2026-10-01）的发票，已默认跳过。',
    })
    vi.mocked(invoiceApi.importInvoices).mockResolvedValue({
      imported: 1,
      total: 1,
      skipped_pre_opening: 0,
      backfilled_prior_period: 0,
      errors: [],
      entries: [{ id: 'e-1', title: '发票-当期服务商', success: true }],
    })

    const wrapper = mount(withProvider(), {
      global: {
        stubs: {
          SoloDrawer: { template: '<div class="solo-drawer-stub"><slot /></div>' },
          FileDropzone: { template: '<div class="file-dropzone-stub" />' },
        },
      },
    })
    await flush()

    const vm = wrapper.findComponent(InvoiceImportDrawer).vm as any
    await vm.openWithRows(validRows)
    await flush()

    expect(wrapper.text()).toContain('早于期初·默认跳过')
    expect(wrapper.text()).toContain('确认导入 (1 张)')

    // 默认提交只包含当期那 1 张
    await vm.handleImport()
    await flush()
    expect(invoiceApi.importInvoices).toHaveBeenCalledTimes(1)
    const [firstBatch] = vi.mocked(invoiceApi.importInvoices).mock.calls[0]
    expect(firstBatch).toHaveLength(1)
    expect(firstBatch[0].invoice_number).toBe('INV-CUR-1')

    // 勾选「补记当期」后，期初前发票进入待导入列表并带 backfillPriorPeriod=true
    const checkbox = wrapper.findComponent(NCheckbox)
    expect(checkbox.exists()).toBe(true)
    checkbox.vm.$emit('update:checked', true)
    await flush()

    expect(wrapper.text()).toContain('确认导入 (2 张)')
    await vm.handleImport()
    await flush()
    expect(invoiceApi.importInvoices).toHaveBeenCalledTimes(2)
    const [secondBatch] = vi.mocked(invoiceApi.importInvoices).mock.calls[1]
    expect(secondBatch).toHaveLength(2)
    const preSubmitted = secondBatch.find((r: any) => r.invoice_number === 'INV-PRE-1')
    expect(preSubmitted?.backfillPriorPeriod).toBe(true)
    const curSubmitted = secondBatch.find((r: any) => r.invoice_number === 'INV-CUR-1')
    expect(curSubmitted?.backfillPriorPeriod).toBeUndefined()
  })

  it('summarizes skipped pre-opening rows accurately without float drift', () => {
    const rows = [
      invoicePreviewRow({
        invoice_number: 'INV-1',
        invoice_date: '2026-01-15',
        direction: 'income',
        amount: '101.10',
        tax_amount: '1.00',
        is_pre_opening: true,
        pre_opening_reason: 'before_start_date',
      }),
      invoicePreviewRow({
        invoice_number: 'INV-2',
        invoice_date: '2026-09-12',
        direction: 'income',
        amount: '202.20',
        tax_amount: '2.00',
        is_pre_opening: true,
        pre_opening_reason: 'before_start_date',
      }),
      invoicePreviewRow({
        invoice_number: 'INV-3',
        invoice_date: '2026-05-08',
        direction: 'expense',
        amount: '300.30',
        is_pre_opening: true,
        pre_opening_reason: 'before_start_date',
      }),
      invoicePreviewRow({
        invoice_number: 'INV-DUP',
        invoice_date: '2026-06-01',
        direction: 'expense',
        amount: '999.00',
        is_duplicate: true,
        is_pre_opening: true,
      }),
      invoicePreviewRow({
        invoice_number: 'INV-BACKFILL',
        invoice_date: '2026-07-01',
        direction: 'expense',
        amount: '50.00',
        is_pre_opening: true,
      }),
    ]
    rows[4]._backfillPriorPeriod = true

    const summary = summarizePreOpeningRows(rows)
    expect(summary).toEqual({
      count: 3,
      months: ['2026-01', '2026-05', '2026-09'],
      incomeCount: 2,
      incomeAmount: '303.30',
      incomeExclTax: '300.30',
      expenseCount: 1,
      expenseAmount: '300.30',
    })
    expect(formatMonthSpan(summary.months)).toBe('2026-01 ~ 2026-09')
    expect(formatPreOpeningSummaryText(summary)).toContain('销项 2 张 ¥303.30（不含税 ¥300.30）')
    expect(formatPreOpeningSummaryText(summary)).toContain('进项 1 张 ¥300.30')
    expect(preOpeningCutoffLabel('start_date')).toBe('账套启用日期')
    expect(preOpeningCutoffLabel('both')).toBe('期初/启用日期')
    expect(preOpeningCutoffLabel('opening_date')).toBe('期初余额日期')
    expect(preOpeningRowTagText({ pre_opening_reason: 'before_start_date' })).toBe('早于启用日·默认跳过')
    expect(preOpeningRowTagText({ pre_opening_reason: 'before_start_date', _backfillPriorPeriod: true })).toBe('补记到当期')

    const merged = mergePreOpeningSummaries([
      summary,
      {
        count: 1,
        months: ['2026-02'],
        incomeCount: 0,
        incomeAmount: '0.00',
        incomeExclTax: '0.00',
        expenseCount: 1,
        expenseAmount: '99.70',
      },
    ])
    expect(merged).toEqual({
      count: 4,
      months: ['2026-01', '2026-02', '2026-05', '2026-09'],
      incomeCount: 2,
      incomeAmount: '303.30',
      incomeExclTax: '300.30',
      expenseCount: 2,
      expenseAmount: '400.00',
    })
  })

  it('shows start-date skip tag, live summary, and 3-way guidance when book start date is set without opening', async () => {
    const validRows = [
      {
        invoice_number: 'INV-JAN-1',
        invoice_date: '2026-01-18',
        seller_name: '我方公司',
        buyer_name: '客户甲',
        amount: 10100,
        tax_amount: 100,
        direction: 'income',
        category: '主营业务收入',
        is_pre_opening: true,
        pre_opening_reason: 'before_start_date',
      },
      {
        invoice_number: 'INV-SEP-2',
        invoice_date: '2026-09-05',
        seller_name: '供应商乙',
        buyer_name: '我方公司',
        amount: 600,
        direction: 'expense',
        category: '办公费',
        is_pre_opening: true,
        pre_opening_reason: 'before_start_date',
      },
      {
        invoice_number: 'INV-OCT-3',
        invoice_date: '2026-10-12',
        seller_name: '当期服务商',
        buyer_name: '我方公司',
        amount: 800,
        direction: 'expense',
        category: '信息技术服务费',
        is_pre_opening: false,
      },
    ]

    vi.mocked(invoiceApi.parseInvoiceRows).mockResolvedValue({
      valid: validRows,
      errors: [],
      total: 3,
      valid_count: 3,
      opening_date: null,
      book_start_date: '2026-10-01',
      cutoff_date: '2026-10-01',
      cutoff_kind: 'start_date',
      backfill_date: '2026-10-01',
      pre_opening_count: 2,
      pre_opening_hint: '检测到 2 张早于账套启用日期（2026-10-01）的历史发票，已默认跳过。',
    })

    const wrapper = mount(withProvider(), {
      global: {
        stubs: {
          SoloDrawer: { template: '<div class="solo-drawer-stub"><slot /></div>' },
          FileDropzone: { template: '<div class="file-dropzone-stub" />' },
        },
      },
    })
    await flush()

    const vm = wrapper.findComponent(InvoiceImportDrawer).vm as any
    await vm.openWithRows(validRows)
    await flush()

    expect(wrapper.text()).toContain('早于启用日·默认跳过')
    expect(wrapper.text()).toContain('已默认跳过 2 张早于账套启用日期的发票')
    const summaryEl = wrapper.find('[data-testid="pre-opening-summary"]')
    expect(summaryEl.exists()).toBe(true)
    expect(summaryEl.text()).toContain('2026-01 ~ 2026-09')
    expect(summaryEl.text()).toContain('销项 1 张 ¥10,100.00（不含税 ¥10,000.00）')
    expect(summaryEl.text()).toContain('进项 1 张 ¥600.00')
    expect(wrapper.find('[data-testid="go-company-start-date"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="go-opening-setup"]').exists()).toBe(true)

    // 勾选其中一张「补记当期」后，跳过汇总实时扣减为剩余 1 张
    const checkboxes = wrapper.findAllComponents(NCheckbox)
    expect(checkboxes).toHaveLength(2)
    checkboxes[0].vm.$emit('update:checked', true)
    await flush()

    expect(wrapper.text()).toContain('确认导入 (2 张)')
    const updatedSummary = wrapper.find('[data-testid="pre-opening-summary"]')
    expect(updatedSummary.text()).toContain('共 1 张')
    expect(updatedSummary.text()).toContain('进项 1 张 ¥600.00')
    expect(updatedSummary.text()).not.toContain('销项 1 张')
  })

  it('allows same-year closed-period invoices with warnings and blocks cross-year rows', async () => {
    const sameYearClosed = invoicePreviewRow({
      invoice_number: 'INV-CLOSED-1',
      is_closed_period: true,
      closed_period: '2026-10',
      backfill_target_period: '2026-11',
      closed_period_blocked: false,
      direction: 'expense',
    })
    const crossYearBlocked = invoicePreviewRow({
      invoice_number: 'INV-CROSS-1',
      is_closed_period: true,
      closed_period: '2025-12',
      backfill_cross_year: true,
      closed_period_blocked: true,
      closed_period_block_reason: '系统不支持跨年自动补记',
      direction: 'expense',
    })
    expect(isInvoiceRowImportable(sameYearClosed)).toBe(true)
    expect(isInvoiceRowImportable(crossYearBlocked)).toBe(false)
    expect(
      formatClosedPeriodBackfillNotice({ count: 2, fromMonths: ['2026-10'], toMonths: ['2026-11'] }),
    ).toContain('2026-10')
    expect(
      formatClosedPeriodVatWarning({ incomeCount: 1, crossQuarterCount: 1, fromMonths: ['2026-09'] }),
    ).toContain('30 万免税起征点')

    const validRows = [
      {
        invoice_number: 'INV-CLOSED-INC',
        invoice_date: '2026-09-18',
        buyer_name: '测试客户',
        amount: 1010,
        direction: 'income',
        category: '主营业务收入',
        is_closed_period: true,
        closed_period: '2026-09',
        backfill_target_period: '2026-11',
        backfill_cross_quarter: true,
        closed_period_blocked: false,
      },
      {
        invoice_number: 'INV-CROSS-YEAR',
        invoice_date: '2025-12-10',
        seller_name: '去年供应商',
        amount: 500,
        direction: 'expense',
        category: '办公费',
        is_closed_period: true,
        closed_period: '2025-12',
        backfill_cross_year: true,
        closed_period_blocked: true,
        closed_period_block_reason: '单据日期 2025-12-10 属于 2025 年，系统不支持跨年自动补记',
      },
    ]

    vi.mocked(invoiceApi.parseInvoiceRows).mockResolvedValue({
      valid: validRows,
      errors: [],
      total: 2,
      valid_count: 2,
      closed_period_count: 1,
      closed_period_income_count: 1,
      closed_period_cross_quarter_income_count: 1,
      closed_period_blocked_count: 1,
      closed_period_from_months: ['2026-09'],
      closed_period_to_months: ['2026-11'],
    })

    const wrapper = mount(withProvider(), {
      global: {
        stubs: {
          SoloDrawer: { template: '<div class="solo-drawer-stub"><slot /></div>' },
          FileDropzone: { template: '<div class="file-dropzone-stub" />' },
        },
      },
    })
    await flush()

    const vm = wrapper.findComponent(InvoiceImportDrawer).vm as any
    await vm.openWithRows(validRows)
    await flush()

    expect(wrapper.find('[data-testid="closed-period-backfill-alert"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="closed-period-vat-warning"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="closed-period-blocked-alert"]').exists()).toBe(true)
    expect(wrapper.text()).toContain('确认导入 (1 张)')
  })
})
