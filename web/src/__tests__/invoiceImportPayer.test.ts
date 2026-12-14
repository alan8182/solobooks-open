/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it, vi, beforeEach } from 'vitest'
import { mount } from '@vue/test-utils'
import { defineComponent, h, nextTick } from 'vue'
import { NMessageProvider, NSelect } from 'naive-ui'
import InvoiceImportDrawer from '@/pages/invoice/InvoiceImportDrawer.vue'
import {
  hasUnnamedEmployeePayer,
  initialInvoicePayer,
  invoiceCategoryPayload,
  invoicePreviewRow,
  invoiceRowPayer,
  resolveInvoiceCategory,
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
  getEmployees: vi.fn().mockResolvedValue([
    { id: 'e-1', name: '张三', department: '运营', is_active: 1, is_owner: 0 },
    { id: 'e-2', name: '老板', department: '', is_active: 1, is_owner: 1 },
  ]),
}))

// Excel 解析不是本测试的重点：固定返回一行腾讯云发票
vi.mock('xlsx', () => ({
  read: vi.fn(() => ({ SheetNames: ['Sheet1'], Sheets: { Sheet1: {} } })),
  utils: {
    sheet_to_json: vi.fn(() => [
      {
        发票号码: 'INV-TENCENT-1',
        开票日期: '2026-10-08',
        销售方名称: '腾讯云计算（北京）有限责任公司',
        价税合计: 431.25,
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

const TENCENT_ROW = {
  invoice_number: 'INV-TENCENT-1',
  invoice_date: '2026-10-08',
  seller_name: '腾讯云计算（北京）有限责任公司',
  amount: 431.25,
  direction: 'expense',
  category: '信息技术服务费',
}

async function mountAtPreview(validRows: Array<Record<string, unknown>> = [TENCENT_ROW]) {
  vi.mocked(invoiceApi.parseInvoiceRows).mockResolvedValue({
    valid: validRows,
    errors: [],
    total: validRows.length,
    valid_count: validRows.length,
  })
  vi.mocked(invoiceApi.importInvoices).mockResolvedValue({
    imported: 1,
    total: 1,
    errors: [],
    entries: [{ id: 'entry-1', title: '发票-腾讯云', success: true }],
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

  const drawer = wrapper.findComponent(InvoiceImportDrawer)
  await (drawer.vm as any).handleFile(new File(['xlsx'], 'invoice.xlsx'))
  await flush()
  await (drawer.vm as any).proceedToPreview()
  await flush()
  return { wrapper, drawer }
}

async function clickImport(wrapper: any) {
  const button = wrapper.findAll('button').find((item: any) => item.text().includes('确认导入'))
  expect(button).toBeTruthy()
  await button.trigger('click')
  await flush()
}

describe('invoice import payer helpers', () => {
  it('defaults to company account and only rewrites expense rows', () => {
    expect(initialInvoicePayer(undefined)).toEqual({ kind: 'company_account', employeeName: '' })
    expect(invoiceRowPayer('expense', initialInvoicePayer(undefined))).toBe('company_account')
    expect(invoiceRowPayer('expense', { kind: 'boss_personal', employeeName: '' })).toBe('boss_personal')
    expect(invoiceRowPayer('expense', { kind: 'employee_personal', employeeName: '张三' })).toBe(
      'employee_personal:张三',
    )
    // 销项票的结算方式由应收科目决定，付款方选择不参与
    expect(invoiceRowPayer('income', { kind: 'boss_personal', employeeName: '' })).toBe(
      'company_account',
    )
  })

  it('flags employee advances without a chosen person', () => {
    expect(
      hasUnnamedEmployeePayer([{ direction: 'expense', payer: { kind: 'employee_personal', employeeName: '' } }]),
    ).toBe(true)
    expect(
      hasUnnamedEmployeePayer([{ direction: 'expense', payer: { kind: 'employee_personal', employeeName: '张三' } }]),
    ).toBe(false)
  })
})

describe('InvoiceImportDrawer 预览精简与导航', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('hides category and payer columns, formats date, and tucks invoice number under counterparty', async () => {
    const { wrapper } = await mountAtPreview([
      {
        invoice_number: '26332000008563139806',
        invoice_date: '2026-10-06 22:52:23',
        seller_name: '深圳市得同保险代理有限公司',
        item_name: '*经纪代理服务*保险代理服务',
        total_amount: 8794.3,
        amount: 8296.51,
        direction: 'expense',
        suggestedCategory: '',
        suggestedCategoryReason: '',
      },
    ])

    const headers = wrapper.findAll('th').map((th) => th.text())
    expect(headers).toEqual(['开票日期', '对方单位', '价税合计', '方向', '操作'])
    expect(wrapper.text()).not.toContain('付款方')
    expect(wrapper.text()).not.toContain('未匹配到品名规则')
    expect(wrapper.findAll('input')).toHaveLength(0)

    expect(wrapper.text()).toContain('2026-10-06')
    expect(wrapper.text()).not.toContain('22:52:23')
    expect(wrapper.text()).toContain('深圳市得同保险代理有限公司')
    expect(wrapper.text()).toContain('*经纪代理服务*保险代理服务')
    expect(wrapper.text()).toContain('票号 …139806')
    expect(wrapper.find('[title="26332000008563139806"]').exists()).toBe(true)

    await clickImport(wrapper)
    expect(invoiceApi.importInvoices).toHaveBeenCalledTimes(1)
    const [rows, classify] = vi.mocked(invoiceApi.importInvoices).mock.calls[0]
    expect('category' in rows[0]).toBe(false)
    expect(classify).toBe(true)
  })

  it('drops prior category suggestion when direction changes in preview', async () => {
    const { wrapper, drawer } = await mountAtPreview([
      {
        ...TENCENT_ROW,
        category: '',
        suggestedCategory: '信息技术服务费',
        suggestedCategoryReason: '按品名建议',
        direction: 'expense',
      },
    ])

    const directionSelect = drawer.findAllComponents(NSelect).find((select: any) =>
      Array.isArray(select.props('options')) &&
      select.props('options').some((opt: any) => opt.value === 'income'),
    )
    expect(directionSelect).toBeTruthy()
    directionSelect!.vm.$emit('update:value', 'income')
    await flush()

    await clickImport(wrapper)
    const [rows] = vi.mocked(invoiceApi.importInvoices).mock.calls[0]
    expect(rows[0].direction).toBe('income')
    expect('category' in rows[0]).toBe(false)
  })

  it('returns to upload from openWithRows preview and to mapping from excel preview', async () => {
    const excel = await mountAtPreview()
    const backFromExcel = excel.wrapper.findAll('button').find((btn) => btn.text().includes('返回上一步'))
    expect(backFromExcel).toBeTruthy()
    await backFromExcel!.trigger('click')
    await flush()
    expect(excel.wrapper.text()).toContain('确认数据列映射')

    vi.mocked(invoiceApi.parseInvoiceRows).mockResolvedValue({
      valid: [TENCENT_ROW],
      errors: [],
      total: 1,
      valid_count: 1,
    })
    const xmlWrapper = mount(withProvider(), {
      global: {
        stubs: {
          SoloDrawer: { template: '<div class="solo-drawer-stub"><slot /></div>' },
          FileDropzone: { template: '<div class="file-dropzone-stub" />' },
        },
      },
    })
    await flush()
    const drawer = xmlWrapper.findComponent(InvoiceImportDrawer)
    await (drawer.vm as any).openWithRows([TENCENT_ROW])
    await flush()

    const backFromXml = xmlWrapper.findAll('button').find((btn) => btn.text().includes('返回上一步'))
    expect(backFromXml).toBeTruthy()
    await backFromXml!.trigger('click')
    await flush()
    expect(xmlWrapper.text()).toContain('导入说明')
  })
})

describe('invoice import category suggestion', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  // 电票 XML 管线不产出分类列：行上没有 category 时才用后端的品名建议
  const XML_ROW = {
    invoice_number: '26332000009419088091',
    invoice_date: '2026-10-31',
    seller_name: '王翼',
    amount: 300,
    direction: 'expense',
  }

  it('prefills the backend item-name suggestion with its reason', () => {
    const row = invoicePreviewRow({
      ...XML_ROW,
      suggestedCategory: '信息技术服务费',
      suggestedCategoryReason: '按发票品名「*生产生活服务*软件测试服务」建议',
    })
    expect(row._category).toBe('信息技术服务费')
    expect(row._categoryHint).toContain('软件测试服务')
    expect(row._categorySource).toBe('suggested')
    expect(invoiceCategoryPayload(row)).toEqual({ category: '信息技术服务费' })
    expect(row._payer).toEqual({ kind: 'company_account', employeeName: '' })
  })

  it('keeps an explicit category and drops the suggestion hint', () => {
    const row = invoicePreviewRow({
      ...XML_ROW,
      category: '办公费',
      suggestedCategory: '信息技术服务费',
      suggestedCategoryReason: '按发票品名建议',
    })
    expect(row._category).toBe('办公费')
    expect(row._categoryHint).toBe('')
    expect(row._categorySource).toBe('explicit')
    expect(invoiceCategoryPayload(row)).toEqual({ category: '办公费' })
  })

  it('falls back by direction only when there is no suggestion at all', () => {
    const row = invoicePreviewRow({ ...XML_ROW, suggestedCategory: '', suggestedCategoryReason: '' })
    expect(row._category).toBe('其他支出')
    expect(row._categoryHint).toContain('自动补分类')
    expect(row._categorySource).toBe('fallback')
    // 兜底值只是展示占位，不能当成用户确认的分类提交
    expect(invoiceCategoryPayload(row)).toEqual({})
    // 销项票不能兜底「其他支出」，否则挂账凭证过不了收支校验
    expect(resolveInvoiceCategory('', '', 'income')).toBe('主营业务收入')
  })

  it('does not submit a fallback category and asks the backend to classify', async () => {
    const { wrapper } = await mountAtPreview([
      { ...XML_ROW, suggestedCategory: '', suggestedCategoryReason: '' },
    ])

    await clickImport(wrapper)

    const [rows, classify] = vi.mocked(invoiceApi.importInvoices).mock.calls[0]
    expect('category' in rows[0]).toBe(false)
    expect(classify).toBe(true)
  })

  it('shares one category rule between preview and closing-wizard batch import', () => {
    expect(resolveInvoiceCategory(undefined, '信息技术服务费', 'expense')).toBe('信息技术服务费')
    expect(resolveInvoiceCategory('办公费', '信息技术服务费', 'expense')).toBe('办公费')
  })

  it('imports the suggested category into the voucher row', async () => {
    const { wrapper } = await mountAtPreview([
      {
        ...XML_ROW,
        suggestedCategory: '信息技术服务费',
        suggestedCategoryReason: '按发票品名「*生产生活服务*软件测试服务」建议',
      },
    ])

    await clickImport(wrapper)

    const [rows] = vi.mocked(invoiceApi.importInvoices).mock.calls[0]
    expect(rows[0].category).toBe('信息技术服务费')
  })
})
