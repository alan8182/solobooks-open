/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createMemoryHistory } from 'vue-router'
import { defineComponent, h } from 'vue'
import { NDialogProvider, NMessageProvider } from 'naive-ui'
import InvoiceLedger from '@/pages/invoice/ledger.vue'
import InvoiceImportDrawer from '@/pages/invoice/InvoiceImportDrawer.vue'
import router from '@/router'
import { discardInvoice, getInvoices, getInvoiceSummary, rebookInvoice } from '@/api/invoices'
import { listReceiptImports } from '@/api/receiptImport'
import { getReceivableInvoiceSummary } from '@/api/receivableInvoice'
import { getPurchaseInvoiceSummary } from '@/api/purchaseInvoice'
import { getCurrentMonth } from '@/utils/format'
import { getPreviousQuarterRange, getQuarterRange } from '@/utils/invoicePeriod'

vi.mock('@/api/invoices', () => ({
  getInvoices: vi.fn().mockResolvedValue({
    items: [
      {
        id: 'inv-1',
        invoiceNumber: '24332000000012345678',
        invoiceDate: '2026-10-15',
        buyerName: '测试购买方',
        sellerName: '测试销售方',
        itemName: '技术服务费',
        amountExclTax: '1000.00',
        taxAmount: '60.00',
        amountInclTax: '1060.00',
        voucherRef: '记-001',
        direction: 'income',
        status: 'normal',
      },
    ],
    total: 1,
    page: 1,
    page_size: 20,
  }),
  getInvoiceSummary: vi.fn().mockResolvedValue({
    month_from: '2026-10',
    month_to: '2026-10',
    totals: {
      incomeAmount: '1060.00',
      incomeTax: '60.00',
      incomeCount: 1,
      expenseAmount: '0.00',
      expenseTax: '0.00',
      expenseCount: 0,
      netTax: '60.00',
    },
  }),
  backfillInvoices: vi.fn().mockResolvedValue({
    scanned: 10,
    created: 1,
  }),
  rebookInvoice: vi.fn().mockResolvedValue({
    entryId: 'entry-rebooked',
    voucherStatus: 'draft',
    voucherRef: '记-202612-000001',
  }),
  discardInvoice: vi.fn().mockResolvedValue({ discarded: true }),
  getParkedAttachmentCount: vi.fn().mockResolvedValue({ count: 0 }),
}))

vi.mock('@/api/receivableInvoice', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/receivableInvoice')>()),
  getReceivableInvoiceSummary: vi.fn(),
}))

vi.mock('@/api/purchaseInvoice', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/purchaseInvoice')>()),
  getPurchaseInvoiceSummary: vi.fn(),
}))

vi.mock('@/api/rd', () => ({
  getRdProjects: vi.fn().mockResolvedValue([]),
  getRdExpenseTypes: vi.fn().mockResolvedValue({ items: [] }),
}))

vi.mock('@/api/receiptImport', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/receiptImport')>()),
  listReceiptImports: vi.fn().mockResolvedValue({
    items: [],
    total: 0,
    page: 1,
    pageSize: 20,
    summary: {
      totalCount: 0,
      totalAmount: '0.00',
      deductibleCount: 0,
      deductibleAmount: '0.00',
      nonDeductibleCount: 0,
      nonDeductibleAmount: '0.00',
    },
  }),
}))

function withProvider(comp: any, props: any = {}) {
  return defineComponent({
    render() {
      return h(NMessageProvider, null, {
        default: () => h(NDialogProvider, null, {
          default: () => h(comp, props),
        }),
      })
    },
  })
}

describe('InvoiceLedger and Import Merger', () => {
  it('redirects old /record/invoice-import route to /invoices?import=true', async () => {
    const routeDef = router.getRoutes().find(r => r.path === '/record/invoice-import')
    expect(routeDef?.redirect).toBe('/invoices?import=true')
  })

  it('renders invoice ledger table with summary values', async () => {
    setActivePinia(createPinia())
    const localRouter = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/invoices', component: InvoiceLedger },
        { path: '/vouchers/:id', component: { template: '<div>Voucher Detail</div>' } },
      ],
    })
    localRouter.push('/invoices')
    await localRouter.isReady()

    const wrapper = mount(withProvider(InvoiceLedger), {
      global: {
        plugins: [localRouter],
        stubs: {
          InvoiceImportDrawer: true,
          InvoiceAttachmentDrawer: true,
          SoloSkeleton: true,
          SoloFieldHelp: true,
        },
      },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('发票管理')
    expect(wrapper.text()).toContain('发票台账')
    expect(wrapper.text()).toContain('销项 · 待开票')
    expect(wrapper.text()).toContain('进项 · 待收票')
    expect(wrapper.text()).toContain('销项价税合计')
    expect(wrapper.text()).toContain('导入发票')
  })

  it('mounts InvoiceImportDrawer in upload step initially', async () => {
    const wrapper = mount(withProvider(InvoiceImportDrawer, { show: true }), {
      global: {
        stubs: {
          SoloDrawer: {
            template: '<div class="solo-drawer-stub"><slot /></div>',
          },
          FileDropzone: {
            template: '<div class="file-dropzone-stub">Upload Here</div>',
          },
        },
      },
    })

    expect(wrapper.text()).toContain('Upload Here')
    expect(wrapper.text()).toContain('导入说明')
  })

  it('offers rebook/discard on red-flushed invoices and calls the matching API', async () => {
    setActivePinia(createPinia())
    const localRouter = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/invoices', component: InvoiceLedger },
        { path: '/vouchers/:id', component: { template: '<div>Voucher Detail</div>' } },
      ],
    })
    localRouter.push('/invoices')
    await localRouter.isReady()

    const rebookRow = {
      id: 'inv-rebook',
      entryId: null,
      rebookAvailable: true,
      invoiceNumber: 'INV-REBOOK-1',
      invoiceDate: '2026-12-01',
      buyerName: '',
      sellerName: '测试销售方',
      itemName: '办公用品',
      amountExclTax: '100.00',
      taxAmount: '13.00',
      amountInclTax: '113.00',
      voucherRef: '',
      voucherStatus: '',
      direction: 'expense',
    }
    vi.mocked(getInvoices).mockImplementation(async (params: any) => {
      if (params?.posting === 'rebook') {
        return { items: [], total: 1, page: 1, pageSize: 1 } as any
      }
      return { items: [rebookRow], total: 1, page: 1, pageSize: 20 } as any
    })

    const wrapper = mount(withProvider(InvoiceLedger), {
      global: {
        plugins: [localRouter],
        stubs: {
          InvoiceImportDrawer: true,
          InvoiceAttachmentDrawer: true,
          SoloSkeleton: true,
          SoloFieldHelp: true,
        },
      },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('有 1 张红冲退回的发票待重新入账')
    expect(wrapper.text()).toContain('待重新入账')

    const rebookButton = wrapper.findAll('button').find(b => b.text().trim() === '重新入账')
    expect(rebookButton, '重新入账按钮应存在').toBeTruthy()
    await rebookButton!.trigger('click')
    await flushPromises()
    expect(rebookInvoice).toHaveBeenCalledWith('inv-rebook')

    const discardButton = wrapper.findAll('button').find(b => b.text().trim() === '不再入账')
    expect(discardButton, '不再入账按钮应存在').toBeTruthy()
    await discardButton!.trigger('click')
    await flushPromises()
    expect(document.body.textContent).toContain('电子原件会退回「未匹配暂存」')

    const dialogConfirm = Array.from(document.querySelectorAll('button'))
      .filter(b => b.textContent?.trim() === '不再入账')
      .pop()
    expect(dialogConfirm, '确认弹窗按钮应存在').toBeTruthy()
    dialogConfirm!.click()
    await flushPromises()
    expect(discardInvoice).toHaveBeenCalledWith('inv-rebook')

    wrapper.unmount()
  })

  it('renders 其他票据 tab with summary, backfill badge, deductible tags, and upload button', async () => {
    setActivePinia(createPinia())
    vi.mocked(listReceiptImports).mockResolvedValue({
      items: [
        {
          id: 'rcpt-1',
          entryId: 'rcpt-1',
          occurDate: '2026-10-16',
          receiptDate: '2026-10-16',
          period: '2026-11',
          isBackfill: true,
          backfillFromPeriod: '2026-10',
          documentKind: 'fiscal_receipt',
          documentKindLabel: '财政非税票据',
          citDeductible: true,
          billingStatus: 'has_receipt',
          receiptCode: '00010126',
          receiptNumber: '0039083610',
          merchant: '国家知识产权局商标局',
          payerName: '默认账本',
          itemName: '受理商标注册费',
          title: '补记2026-10｜商标局-受理商标注册费',
          category: '办公费',
          amount: '810.00',
          currency: 'CNY',
          voucherStatus: 'draft',
          voucherRef: '',
          remark: '',
          attachments: [
            {
              id: 'att-1',
              fileName: 'trademark.pdf',
              fileExt: 'pdf',
              sizeBytes: 12345,
              documentType: 'fiscal_receipt',
            },
          ],
        },
        {
          id: 'rcpt-2',
          entryId: 'rcpt-2',
          occurDate: '2026-11-08',
          receiptDate: '2026-11-08',
          period: '2026-11',
          isBackfill: false,
          backfillFromPeriod: '',
          documentKind: 'informal_receipt',
          documentKindLabel: '普通收据/支付截图',
          citDeductible: false,
          billingStatus: 'no_invoice',
          receiptCode: '',
          receiptNumber: '',
          merchant: '楼下打印店',
          payerName: '默认账本',
          itemName: '装订费',
          title: '打印店-装订费',
          category: '办公费',
          amount: '190.00',
          currency: 'CNY',
          voucherStatus: 'posted',
          voucherRef: '记-202611-000002',
          remark: '',
          attachments: [],
        },
      ],
      total: 2,
      page: 1,
      pageSize: 20,
      summary: {
        totalCount: 2,
        totalAmount: '1000.00',
        deductibleCount: 1,
        deductibleAmount: '810.00',
        nonDeductibleCount: 1,
        nonDeductibleAmount: '190.00',
      },
    })

    const localRouter = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/invoices', component: InvoiceLedger },
        { path: '/vouchers/:id', component: { template: '<div>Voucher Detail</div>' } },
      ],
    })
    localRouter.push('/invoices?tab=receipts')
    await localRouter.isReady()

    const wrapper = mount(withProvider(InvoiceLedger), {
      global: {
        plugins: [localRouter],
        stubs: {
          InvoiceImportDrawer: true,
          InvoiceAttachmentDrawer: true,
          ReceiptImportModal: true,
          SoloSkeleton: true,
          SoloFieldHelp: true,
        },
      },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('其他票据合计')
    expect(wrapper.text()).toContain('合规税前扣除')
    expect(wrapper.text()).toContain('无合规票据（汇算调增）')
    expect(wrapper.text()).toContain('上传其他凭证')
    expect(wrapper.text()).toContain('0039083610')
    expect(wrapper.text()).toContain('补记至 2026-11')
    expect(wrapper.text()).toContain('合规扣除')
    expect(wrapper.text()).toContain('汇算调增')
    expect(wrapper.text()).toContain('国家知识产权局商标局')
    expect(wrapper.text()).toContain('楼下打印店')

    wrapper.unmount()
  })

  it('默认显示本季；本季无数据时只回退一季到上季并提示', async () => {
    setActivePinia(createPinia())
    const zero = {
      months: [],
      totals: {
        incomeCount: 0,
        incomeAmount: 0,
        incomeTax: 0,
        expenseCount: 0,
        expenseAmount: 0,
        expenseTax: 0,
        netTax: 0,
      },
    }
    vi.mocked(getInvoiceSummary).mockResolvedValue(zero as any)
    vi.mocked(getInvoices).mockClear()
    vi.mocked(getInvoices).mockResolvedValue({ items: [], total: 0, page: 1, pageSize: 20 } as any)

    const localRouter = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/invoices', component: InvoiceLedger },
        { path: '/vouchers/:id', component: { template: '<div>Voucher Detail</div>' } },
      ],
    })
    localRouter.push('/invoices')
    await localRouter.isReady()

    const wrapper = mount(withProvider(InvoiceLedger), {
      global: {
        plugins: [localRouter],
        stubs: {
          InvoiceImportDrawer: true,
          InvoiceAttachmentDrawer: true,
          SoloTable: true,
          SoloSkeleton: true,
          SoloFieldHelp: true,
        },
      },
    })
    await flushPromises()

    const currentMonth = getCurrentMonth()
    const [qFrom, qTo] = getQuarterRange(currentMonth)
    const [prevFrom, prevTo] = getPreviousQuarterRange(currentMonth)
    // 先探测本季，再按上季拉取
    expect(getInvoiceSummary).toHaveBeenCalledWith({ month_from: qFrom, month_to: qTo })
    expect(getInvoices).toHaveBeenCalledWith(
      expect.objectContaining({ month_from: prevFrom, month_to: prevTo }),
    )
    expect(wrapper.text()).toContain('本季暂无数据，已自动显示上季')
    const lastQuarterBtn = wrapper.findAll('button').find((b) => b.text().trim() === '上季')
    expect(lastQuarterBtn?.classes()).toContain('is-active')

    wrapper.unmount()
  })

  it('本季有数据时默认停留在本季且不显示回退提示', async () => {
    setActivePinia(createPinia())
    vi.mocked(getInvoiceSummary).mockResolvedValue({
      months: [],
      totals: {
        incomeCount: 1,
        incomeAmount: 100,
        incomeTax: 6,
        expenseCount: 0,
        expenseAmount: 0,
        expenseTax: 0,
        netTax: 6,
      },
    } as any)
    vi.mocked(getInvoices).mockClear()
    vi.mocked(getInvoices).mockResolvedValue({ items: [], total: 0, page: 1, pageSize: 20 } as any)

    const localRouter = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/invoices', component: InvoiceLedger },
        { path: '/vouchers/:id', component: { template: '<div>Voucher Detail</div>' } },
      ],
    })
    localRouter.push('/invoices')
    await localRouter.isReady()

    const wrapper = mount(withProvider(InvoiceLedger), {
      global: {
        plugins: [localRouter],
        stubs: {
          InvoiceImportDrawer: true,
          InvoiceAttachmentDrawer: true,
          SoloTable: true,
          SoloSkeleton: true,
          SoloFieldHelp: true,
        },
      },
    })
    await flushPromises()

    const currentMonth = getCurrentMonth()
    const [qFrom, qTo] = getQuarterRange(currentMonth)
    expect(getInvoices).toHaveBeenCalledWith(
      expect.objectContaining({ month_from: qFrom, month_to: qTo }),
    )
    expect(wrapper.text()).not.toContain('本季暂无数据，已自动显示上季')
    const thisQuarterBtn = wrapper.findAll('button').find((b) => b.text().trim() === '本季')
    expect(thisQuarterBtn?.classes()).toContain('is-active')

    wrapper.unmount()
  })

  it('按当前页签各自口径判断本季是否有数据', async () => {
    setActivePinia(createPinia())
    const currentMonth = getCurrentMonth()
    const [qFrom, qTo] = getQuarterRange(currentMonth)
    const [prevFrom, prevTo] = getPreviousQuarterRange(currentMonth)
    vi.mocked(getReceivableInvoiceSummary).mockResolvedValue({
      monthFrom: qFrom,
      monthTo: qTo,
      source: 'all',
      platform: 'all',
      totals: {
        receiptAmount: '0.00',
        refundAmount: '0.00',
        netAmount: '0.00',
        invoicedAmount: '0.00',
        uninvoicedAmount: '0.00',
        noInvoiceAmount: '0.00',
        unassignedAmount: '0.00',
        receiptCount: 0,
        refundCount: 0,
        customerCount: 0,
        unassignedCount: 0,
        invalidLinkCount: 0,
      },
      customers: [],
    } as any)
    vi.mocked(getPurchaseInvoiceSummary).mockResolvedValue({
      monthFrom: qFrom,
      monthTo: qTo,
      status: 'pending',
      totals: {
        amount: '0.00',
        expenseCount: 2,
        supplierCount: 1,
        unassignedCount: 0,
        draftCount: 0,
        postedCount: 0,
        oldestDays: 0,
      },
      suppliers: [],
    } as any)

    const localRouter = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/invoices', component: InvoiceLedger },
        { path: '/vouchers/:id', component: { template: '<div>Voucher Detail</div>' } },
      ],
    })
    localRouter.push('/invoices?tab=sales')
    await localRouter.isReady()

    const wrapper = mount(withProvider(InvoiceLedger), {
      global: {
        plugins: [localRouter],
        stubs: {
          InvoiceImportDrawer: true,
          InvoiceAttachmentDrawer: true,
          ReceivableWorkbench: {
            props: ['monthFrom', 'monthTo'],
            template: '<div class="sales-stub">{{ monthFrom }}~{{ monthTo }}</div>',
          },
          PurchaseInvoiceWorkbench: {
            props: ['monthFrom', 'monthTo'],
            template: '<div class="purchase-stub">{{ monthFrom }}~{{ monthTo }}</div>',
          },
          OtherReceiptsWorkbench: true,
          SoloFieldHelp: true,
        },
      },
    })
    await flushPromises()

    // 销项页签按收款口径探测：本季无收款 → 回退上季
    expect(getReceivableInvoiceSummary).toHaveBeenCalledWith({ month_from: qFrom, month_to: qTo })
    expect(wrapper.find('.sales-stub').text()).toBe(`${prevFrom}~${prevTo}`)
    expect(wrapper.text()).toContain('本季暂无数据，已自动显示上季')

    // 切到进项页签：仍在自动判定状态，按待收票口径重算 → 本季有支出，停留本季
    const purchaseTab = wrapper.findAll('button').find((b) => b.text().trim() === '进项 · 待收票')
    await purchaseTab!.trigger('click')
    await flushPromises()

    expect(getPurchaseInvoiceSummary).toHaveBeenCalledWith({
      month_from: qFrom,
      month_to: qTo,
      status: 'pending',
    })
    expect(wrapper.find('.purchase-stub').text()).toBe(`${qFrom}~${qTo}`)
    expect(wrapper.text()).not.toContain('本季暂无数据，已自动显示上季')

    wrapper.unmount()
  })

  it('URL 显式指定 month 时尊重入参，不做默认期间判定', async () => {
    setActivePinia(createPinia())
    vi.mocked(getInvoiceSummary).mockClear()
    vi.mocked(getInvoices).mockClear()
    vi.mocked(getInvoices).mockResolvedValue({ items: [], total: 0, page: 1, pageSize: 20 } as any)

    const localRouter = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/invoices', component: InvoiceLedger },
        { path: '/vouchers/:id', component: { template: '<div>Voucher Detail</div>' } },
      ],
    })
    localRouter.push('/invoices?month=2026-11')
    await localRouter.isReady()

    const wrapper = mount(withProvider(InvoiceLedger), {
      global: {
        plugins: [localRouter],
        stubs: {
          InvoiceImportDrawer: true,
          InvoiceAttachmentDrawer: true,
          SoloTable: true,
          SoloSkeleton: true,
          SoloFieldHelp: true,
        },
      },
    })
    await flushPromises()

    expect(getInvoices).toHaveBeenCalledWith(
      expect.objectContaining({ month_from: '2026-11', month_to: '2026-11' }),
    )
    expect(wrapper.text()).not.toContain('本季暂无数据，已自动显示上季')

    wrapper.unmount()
  })
})
