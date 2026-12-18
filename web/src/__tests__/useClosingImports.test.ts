/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import * as XLSX from 'xlsx'
import * as invoiceApi from '@/api/invoice'
import { useClosingImports } from '@/pages/closing-wizard/composables/useClosingImports'

const mocks = vi.hoisted(() => ({
  error: vi.fn(),
  warning: vi.fn(),
  success: vi.fn(),
  post: vi.fn(),
}))

vi.mock('xlsx', () => ({
  read: vi.fn(() => ({ SheetNames: ['Sheet1'], Sheets: { Sheet1: {} } })),
  utils: {
    sheet_to_json: vi.fn(() => []),
  },
}))

vi.mock('@/api/invoice', () => ({
  parseInvoiceRows: vi.fn(),
  importInvoices: vi.fn(),
  parseInvoiceColumns: vi.fn(),
}))

vi.mock('naive-ui', async (importOriginal) => ({
  ...await importOriginal<typeof import('naive-ui')>(),
  useMessage: () => ({
    error: mocks.error,
    warning: mocks.warning,
    success: mocks.success,
    info: vi.fn(),
  }),
}))

vi.mock('@/composables/backfillConfirm', () => ({
  useBackfillConfirm: () => ({ withBackfill: (fn: any) => fn(false, null) }),
  isBackfillCancelled: () => false,
}))

vi.mock('@/api/client', () => ({
  default: { post: mocks.post, get: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}))

describe('useClosingImports processBankFile loading 复位回归', () => {
  beforeEach(() => {
    mocks.error.mockReset()
    mocks.warning.mockReset()
    mocks.success.mockReset()
    mocks.post.mockReset()
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('file.arrayBuffer() 抛错时关闭 loading 并给出错误提示', async () => {
    const loading = ref(false)
    const { processBankFile } = useClosingImports({
      month: ref('2026-10'),
      loading,
      entryStore: {} as any,
      reloadAll: vi.fn(),
    })

    const unreadableFile = {
      name: 'bank.xlsx',
      arrayBuffer: () => Promise.reject(new Error('文件不可读')),
    } as unknown as File

    await processBankFile(unreadableFile)

    expect(loading.value).toBe(false)
    expect(mocks.error).toHaveBeenCalledWith('文件不可读')
    expect(mocks.post).not.toHaveBeenCalled()
  })

  it('回退 FileReader 触发 onerror 时同样关闭 loading（防止永久转圈）', async () => {
    class FailingFileReader {
      error: Error | null = new Error('磁盘读取失败')
      onload: ((ev: ProgressEvent<FileReader>) => void) | null = null
      onerror: (() => void) | null = null
      onabort: (() => void) | null = null
      readAsArrayBuffer() {
        queueMicrotask(() => this.onerror?.())
      }
    }
    vi.stubGlobal('FileReader', FailingFileReader)

    const loading = ref(false)
    const { processBankFile } = useClosingImports({
      month: ref('2026-10'),
      loading,
      entryStore: {} as any,
      reloadAll: vi.fn(),
    })

    const legacyFile = { name: 'bank.csv' } as unknown as File

    await processBankFile(legacyFile)

    expect(loading.value).toBe(false)
    expect(mocks.error).toHaveBeenCalledWith('磁盘读取失败')
    expect(mocks.post).not.toHaveBeenCalled()
  })
})

describe('useClosingImports processInvoiceFiles 关账补记与失败透出', () => {
  beforeEach(() => {
    mocks.error.mockReset()
    mocks.warning.mockReset()
    mocks.success.mockReset()
    mocks.post.mockReset()
    vi.mocked(invoiceApi.importInvoices).mockReset()
  })

  it('已关账同年度发票补记提示、销项强提醒、跨年跳过与行失败透出', async () => {
    vi.mocked(XLSX.utils.sheet_to_json).mockReturnValueOnce([
      {
        数电发票号码: 'INV-1',
        开票日期: '2026-09-15',
        购买方名称: '客户A',
        销方名称: '我方公司',
        价税合计: 1010,
      },
      {
        数电发票号码: 'INV-CROSS',
        开票日期: '2025-12-10',
        销售方名称: '去年供应商',
        价税合计: 300,
      },
    ])
    mocks.post.mockResolvedValueOnce({
      valid: [
        {
          invoice_number: 'INV-1',
          invoice_date: '2026-09-15',
          direction: 'income',
          is_closed_period: true,
          closed_period: '2026-09',
          backfill_target_period: '2026-11',
          backfill_cross_quarter: true,
          closed_period_blocked: false,
        },
        {
          invoice_number: 'INV-CROSS',
          invoice_date: '2025-12-10',
          direction: 'expense',
          is_closed_period: true,
          closed_period: '2025-12',
          backfill_cross_year: true,
          closed_period_blocked: true,
          closed_period_block_reason: '不支持跨年自动补记',
        },
      ],
      errors: [],
    })
    vi.mocked(invoiceApi.importInvoices).mockResolvedValueOnce({
      imported: 1,
      total: 1,
      closed_period_backfilled: 1,
      closed_period_income_backfilled: 1,
      closed_period_cross_quarter_income: 1,
      closed_period_from_months: ['2026-09'],
      closed_period_to_months: ['2026-11'],
      errors: [],
      entries: [
        { id: 'e-1', title: '发票-客户A', success: true, isBackfill: true },
        { title: '发票-异常行', success: false, error: '期间锁校验失败' },
      ],
    })

    const loading = ref(false)
    const reloadAll = vi.fn().mockResolvedValue(undefined)
    const { processInvoiceFiles } = useClosingImports({
      month: ref('2026-11'),
      loading,
      entryStore: {} as any,
      reloadAll,
    })

    const file = {
      name: 'invoices.xlsx',
      arrayBuffer: () => Promise.resolve(new ArrayBuffer(8)),
    } as unknown as File

    await processInvoiceFiles([file])

    expect(vi.mocked(invoiceApi.importInvoices)).toHaveBeenCalledTimes(1)
    const [submittedRows] = vi.mocked(invoiceApi.importInvoices).mock.calls[0]
    expect(submittedRows).toHaveLength(1)
    expect(submittedRows[0].invoice_number).toBe('INV-1')

    expect(mocks.success).toHaveBeenCalledWith(expect.stringContaining('已保留原开票日期并自动补记至开放期 2026-11'))
    expect(mocks.warning).toHaveBeenCalledWith(
      expect.stringContaining('销项发票，增值税纳税义务仍属于原开票期（2026-09）'),
      expect.any(Object),
    )
    expect(mocks.warning).toHaveBeenCalledWith(
      expect.stringContaining('已跳过 1 张无法自动补记的发票：不支持跨年自动补记'),
      expect.any(Object),
    )
    expect(mocks.warning).toHaveBeenCalledWith(
      expect.stringContaining('另有 1 张发票导入失败：期间锁校验失败'),
      expect.any(Object),
    )
    expect(reloadAll).toHaveBeenCalledTimes(1)
    expect(loading.value).toBe(false)
  })
})
