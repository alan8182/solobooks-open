/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

/**
 * 上传文件 → SheetJS 工作簿的统一入口（编码感知）。
 *
 * 背景：体检与旧账导入原本直接 `file.arrayBuffer()` + `XLSX.read({type:'array'})`。
 * 实测 SheetJS 对 CSV 字节输入按 latin1 逐字节解码——GBK 无 BOM（财务软件导出常态）
 * 与 UTF-8 无 BOM 的中文表头全部变成乱码，「识别表头」第一步即失败。
 * 见 balanceFileParse.test.ts 编码矩阵用例。
 *
 * 策略：
 * · xlsx/xls（ZIP `PK`、OLE 复合文档 `\xD0\xCF\x11\xE0` 签名）→ 原字节交给 SheetJS；
 * · 其余按文本（CSV 等）处理：BOM 判码 → 无 BOM 先严格 UTF-8（fatal），失败转 GBK。
 *   顺序不能反：GBK 序列几乎全部合法，先试 GBK 会把合法 UTF-8 错解。
 */
import * as XLSX from 'xlsx'

/** OLE 复合文档（.xls）的 8 字节魔数前缀。 */
const OLE_SIGNATURE = [0xd0, 0xcf, 0x11, 0xe0] as const

function hasBinarySignature(bytes: Uint8Array): boolean {
  // ZIP（xlsx / xlsm / ods）：PK\x03\x04
  if (bytes[0] === 0x50 && bytes[1] === 0x4b && (bytes[2] === 0x03 || bytes[2] === 0x05 || bytes[2] === 0x07)) return true
  // OLE2（xls）
  if (OLE_SIGNATURE.every((b, i) => bytes[i] === b)) return true
  return false
}

function decodeText(bytes: Uint8Array): string {
  // UTF-16LE / UTF-16BE BOM
  if (bytes[0] === 0xff && bytes[1] === 0xfe) return new TextDecoder('utf-16le').decode(bytes)
  if (bytes[0] === 0xfe && bytes[1] === 0xff) return new TextDecoder('utf-16be').decode(bytes)
  // UTF-8 BOM
  if (bytes[0] === 0xef && bytes[1] === 0xbb && bytes[2] === 0xbf) return new TextDecoder('utf-8').decode(bytes.subarray(3))
  // 无 BOM：先严格 UTF-8，失败转 GBK（含 GB2312/GBK 子集与多数 GB18030 文本）
  try {
    return new TextDecoder('utf-8', { fatal: true }).decode(bytes)
  } catch {
    return new TextDecoder('gbk').decode(bytes)
  }
}

function normalizeFileReadError(err: unknown): Error {
  const name = (err as { name?: string } | undefined)?.name
  const msg = String((err as { message?: unknown } | undefined)?.message ?? '')
  if (name === 'NotReadableError' || msg.includes('The requested file could not be read')) {
    return new Error(
      '无法读取该文件（可能被 Excel/WPS 占用、云盘文件未下载到本地，或当前浏览器无读取权限），请保存到本地并关闭占用程序后重新点击选择。',
    )
  }
  return err instanceof Error ? err : new Error('文件读取失败')
}

export async function readFileAsArrayBuffer(file: File): Promise<ArrayBuffer> {
  if (typeof file.arrayBuffer === 'function') {
    try {
      return await file.arrayBuffer()
    } catch (err) {
      throw normalizeFileReadError(err)
    }
  }
  return await new Promise<ArrayBuffer>((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = (ev) => resolve(ev.target?.result as ArrayBuffer)
    reader.onerror = () => reject(normalizeFileReadError(reader.error))
    reader.onabort = () => reject(new Error('文件读取已取消'))
    try {
      reader.readAsArrayBuffer(file)
    } catch (err) {
      reject(normalizeFileReadError(err))
    }
  })
}

/**
 * 裁剪工作表的 `!ref` 到真实有值单元格范围：
 * 某些银行导出或 WPS 保存的 Excel 会给整列设样式导致 `!ref` 膨胀到 `A1:Z1048576`，
 * 直接 `sheet_to_json` 会把 JS 主线程卡死。
 */
export function trimSheetRef(sheet: XLSX.WorkSheet | undefined): XLSX.WorkSheet | undefined {
  if (!sheet || !sheet['!ref']) return sheet

  let minR = Infinity
  let maxR = -1
  let minC = Infinity
  let maxC = -1

  for (const key of Object.keys(sheet)) {
    if (!/^[A-Z]+\d+$/.test(key)) continue
    const cell = sheet[key] as XLSX.CellObject | undefined
    if (!cell || cell.t === 'z' || cell.v === undefined || cell.v === null || cell.v === '') continue
    const pos = XLSX.utils.decode_cell(key)
    if (pos.r < minR) minR = pos.r
    if (pos.r > maxR) maxR = pos.r
    if (pos.c < minC) minC = pos.c
    if (pos.c > maxC) maxC = pos.c
  }

  const cloned: XLSX.WorkSheet = { ...sheet }
  if (maxR < 0 || maxC < 0) {
    delete cloned['!ref']
    return cloned
  }
  cloned['!ref'] = XLSX.utils.encode_range({ s: { r: minR, c: minC }, e: { r: maxR, c: maxC } })
  return cloned
}

export function readWorkbookFromBytes(bytes: Uint8Array): XLSX.WorkBook {
  if (hasBinarySignature(bytes)) {
    return XLSX.read(bytes, { type: 'array' })
  }
  return XLSX.read(decodeText(bytes), { type: 'string' })
}

export async function readWorkbookFromFile(file: File): Promise<XLSX.WorkBook> {
  return readWorkbookFromBytes(new Uint8Array(await readFileAsArrayBuffer(file)))
}
