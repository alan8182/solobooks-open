/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司. Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'

import {
  attachmentTypeLabel,
  formatAttachmentSize,
  isMatchedOrDuplicateOnly,
  matchedUploadNotice,
  originalDocumentCellText,
  shortSha256,
  summarizeUploadResults,
  uploadOutcomeLabel,
  verifyStatusLabel,
} from '@/utils/invoiceAttachments'

describe('invoiceAttachments utils', () => {
  it('原件列文案：无附件为 —，有 XML 显示 XML✓，仅版式显示件数', () => {
    expect(originalDocumentCellText(0, false)).toBe('—')
    expect(originalDocumentCellText(undefined, undefined)).toBe('—')
    expect(originalDocumentCellText(1, true)).toBe('XML✓')
    expect(originalDocumentCellText(2, false)).toBe('2 件')
  })

  it('类型与结果标签：未知值回落 other / 原样', () => {
    expect(attachmentTypeLabel('einvoice_xml')).toBe('XML 原件')
    expect(attachmentTypeLabel('einvoice_ofd')).toBe('OFD 版式')
    expect(attachmentTypeLabel('unknown-type')).toBe('其他')
    expect(uploadOutcomeLabel('parked')).toBe('未匹配')
    expect(uploadOutcomeLabel('matched')).toBe('已挂接')
    expect(uploadOutcomeLabel('weird')).toBe('weird')
  })

  it('查验状态：只有 verified 显示已查验，空值/未查验都是未查验', () => {
    expect(verifyStatusLabel('verified')).toBe('已查验')
    expect(verifyStatusLabel('unverified')).toBe('未查验')
    expect(verifyStatusLabel(undefined)).toBe('未查验')
    expect(verifyStatusLabel('')).toBe('未查验')
  })

  it('sha256 只展示前 8 位；空串安全', () => {
    expect(shortSha256('a'.repeat(64))).toBe('a'.repeat(8))
    expect(shortSha256('')).toBe('')
  })

  it('附件大小格式化', () => {
    expect(formatAttachmentSize(0)).toBe('—')
    expect(formatAttachmentSize(512)).toBe('512 B')
    expect(formatAttachmentSize(2048)).toBe('2.0 KB')
    expect(formatAttachmentSize(5 * 1024 * 1024)).toBe('5.00 MB')
  })

  it('上传摘要带出后端警告：红字/方向判不出不能只给"未匹配"', () => {
    expect(
      summarizeUploadResults([
        {
          fileName: 'red.xml',
          outcome: 'parked',
          warnings: ['红字发票暂不支持一键生成凭证草稿，请用 Excel 导入红冲行'],
        },
      ]),
    ).toBe('原件处理完成：未匹配 1 份；「red.xml」红字发票暂不支持一键生成凭证草稿，请用 Excel 导入红冲行')
    expect(summarizeUploadResults([{ fileName: 'ok.xml', outcome: 'matched' }])).toBe(
      '原件处理完成：已挂接 1 份',
    )
  })

  it('已匹配/重复：明确告知只归档、无需再导入 Excel', () => {
    expect(isMatchedOrDuplicateOnly([
      { fileName: 'a.xml', outcome: 'matched' },
      { fileName: 'b.xml', outcome: 'duplicate' },
    ])).toBe(true)
    expect(isMatchedOrDuplicateOnly([
      { fileName: 'a.xml', outcome: 'matched' },
      { fileName: 'b.xml', outcome: 'parked' },
    ])).toBe(false)

    expect(matchedUploadNotice([{ fileName: 'a.xml', outcome: 'matched' }])).toEqual({
      level: 'success',
      text: '这 1 张发票已在台账中，原件已归档并挂接；无需再导入 Excel',
    })
    expect(matchedUploadNotice([
      { fileName: 'a.xml', outcome: 'matched' },
      { fileName: 'b.xml', outcome: 'duplicate' },
    ]).text).toBe('这 2 张发票已在台账中（1 张本次挂接、1 张此前已归档），无需再导入 Excel')
    expect(matchedUploadNotice([{ fileName: 'c.xml', outcome: 'duplicate' }])).toEqual({
      level: 'success',
      text: '这些原件此前已上传过；台账已有同号发票，无需重复导入',
    })
    expect(matchedUploadNotice([
      { fileName: 'a.xml', outcome: 'matched', warnings: ['价税合计与台账不一致'] },
    ])).toEqual({
      level: 'warning',
      text: '这 1 张发票已在台账中，原件已归档并挂接；无需再导入 Excel；「a.xml」价税合计与台账不一致',
    })
  })
})
