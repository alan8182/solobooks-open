/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { nextTick } from 'vue'

const harness = vi.hoisted(() => ({
  previewReceiptFiles: vi.fn(),
  confirmReceiptImport: vi.fn(),
}))

vi.mock('@/api/receiptImport', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/receiptImport')>()
  return {
    ...actual,
    previewReceiptFiles: (...args: unknown[]) => harness.previewReceiptFiles(...args),
    confirmReceiptImport: (...args: unknown[]) => harness.confirmReceiptImport(...args),
  }
})

vi.mock('naive-ui', async (importOriginal) => ({
  ...(await importOriginal<typeof import('naive-ui')>()),
  useMessage: () => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() }),
}))

import { buildReceiptUploadBatches } from '@/api/receiptImport'
import ReceiptImportModal from '@/pages/closing-wizard/components/ReceiptImportModal.vue'

function mountModal() {
  return mount(ReceiptImportModal, {
    props: { show: true },
    global: { stubs: { teleport: true } },
  })
}

async function selectFiles(wrapper: ReturnType<typeof mountModal>, files: File[]) {
  const input = wrapper.find('input[type="file"]')
  Object.defineProperty(input.element, 'files', {
    value: files,
    configurable: true,
  })
  await input.trigger('change')
}

async function selectFile(wrapper: ReturnType<typeof mountModal>) {
  await selectFiles(wrapper, [new File(['fake'], 'receipt.png', { type: 'image/png' })])
}

describe('ReceiptImportModal 上传识别加载态与批量拆页', () => {
  afterEach(() => {
    harness.previewReceiptFiles.mockReset()
    harness.confirmReceiptImport.mockReset()
    document.body.innerHTML = ''
  })

  it('识别进行中只显示加载提示，不与拖拽上传文案重叠', async () => {
    let resolvePreview: (value: unknown) => void = () => {}
    harness.previewReceiptFiles.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolvePreview = resolve
        }),
    )

    const wrapper = mountModal()
    await flushPromises()

    expect(wrapper.text()).toContain('点击选择或拖拽凭证图片 / PDF 到此处')
    expect(wrapper.text()).not.toContain('正在识别凭证内容，请稍候…')

    await selectFile(wrapper)
    await nextTick()

    expect(wrapper.text()).toContain('正在识别凭证内容，请稍候…')
    expect(wrapper.text()).not.toContain('点击选择或拖拽凭证图片 / PDF 到此处')
    expect(wrapper.find('.receipt-dropzone').classes()).toContain('is-uploading')

    resolvePreview({ items: [], total: 0, validCount: 0, rejectedCount: 0, vatRejectedCount: 0 })
    await flushPromises()

    expect(wrapper.text()).not.toContain('正在识别凭证内容，请稍候…')
    expect(wrapper.text()).toContain('点击选择或拖拽凭证图片 / PDF 到此处')
    expect(wrapper.find('.receipt-dropzone').classes()).not.toContain('is-uploading')
  })

  it('buildReceiptUploadBatches 按 3 张图片分批并隔离 PDF/ZIP 为独立请求', () => {
    const imgs = [1, 2, 3, 4, 5].map((n) => new File(['img'], `p${n}.png`, { type: 'image/png' }))
    const pdf = new File(['pdf'], 'bundle.pdf', { type: 'application/pdf' })
    const zip = new File(['zip'], 'all.zip', { type: 'application/zip' })

    const batches = buildReceiptUploadBatches([...imgs, pdf, zip])
    expect(batches).toHaveLength(4)
    expect(batches[0].map((f) => f.name)).toEqual(['p1.png', 'p2.png', 'p3.png'])
    expect(batches[1].map((f) => f.name)).toEqual(['p4.png', 'p5.png'])
    expect(batches[2].map((f) => f.name)).toEqual(['bundle.pdf'])
    expect(batches[3].map((f) => f.name)).toEqual(['all.zip'])
  })

  it('多张图片按批串行上传展示进度，且多页 PDF 展示页码标签并默认取消勾选 0 元续页', async () => {
    let resolveFirst: (value: unknown) => void = () => {}
    let resolveSecond: (value: unknown) => void = () => {}
    harness.previewReceiptFiles
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveFirst = resolve
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveSecond = resolve
          }),
      )

    const wrapper = mountModal()
    await flushPromises()

    const files = [
      new File(['a'], 'a.png', { type: 'image/png' }),
      new File(['b'], 'b.png', { type: 'image/png' }),
      new File(['c'], 'c.png', { type: 'image/png' }),
      new File(['d'], 'd.pdf', { type: 'application/pdf' }),
    ]

    await selectFiles(wrapper, files)
    await nextTick()

    expect(harness.previewReceiptFiles).toHaveBeenCalledTimes(1)
    expect(harness.previewReceiptFiles.mock.calls[0][0]).toHaveLength(3)
    expect(wrapper.text()).toContain('正在识别第 1 / 2 批（共 4 份文件）')

    resolveFirst({
      items: [
        {
          index: 0,
          fileName: 'a.png',
          rejected: false,
          documentKind: 'fiscal_receipt',
          citDeductible: true,
          amount: '120.00',
          occurDate: '2026-10-01',
          payeeName: '商标局',
          title: '商标官费',
        },
      ],
      total: 1,
      validCount: 1,
      rejectedCount: 0,
      vatRejectedCount: 0,
    })
    await flushPromises()

    expect(harness.previewReceiptFiles).toHaveBeenCalledTimes(2)
    expect(harness.previewReceiptFiles.mock.calls[1][0]).toHaveLength(1)
    expect(wrapper.text()).toContain('已处理 3 / 4 份文件')

    resolveSecond({
      items: [
        {
          index: 0,
          fileName: 'd_p1.pdf',
          sourceFileName: 'd.pdf',
          pageNumber: 1,
          pageCount: 2,
          rejected: false,
          documentKind: 'foreign_invoice',
          citDeductible: true,
          amount: '300.00',
          occurDate: '2026-10-02',
          payeeName: 'OpenAI',
          title: 'OpenAI 账单',
        },
        {
          index: 1,
          fileName: 'd_p2.pdf',
          sourceFileName: 'd.pdf',
          pageNumber: 2,
          pageCount: 2,
          rejected: false,
          documentKind: 'foreign_invoice',
          citDeductible: true,
          amount: '0.00',
          occurDate: '2026-10-02',
          payeeName: 'OpenAI',
          title: 'OpenAI 明细续页',
        },
      ],
      total: 2,
      validCount: 2,
      rejectedCount: 0,
      vatRejectedCount: 0,
    })
    await flushPromises()

    expect(wrapper.text()).toContain('第 1/2 页')
    expect(wrapper.text()).toContain('第 2/2 页')
    expect(wrapper.text()).toContain('未识别金额')
    expect(wrapper.text()).toContain('确认导入 (2)')
  })
})
