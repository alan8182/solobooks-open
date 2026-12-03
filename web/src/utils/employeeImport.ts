/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 *
 * 员工花名册批量导入：模板生成、表头识别与单元格归一化。
 * 业务校验（必填、判重、格式）以服务端为准，这里只做「Excel → 规范 JSON」的搬运。
 */
import * as XLSX from 'xlsx'
import type { EmployeeImportRow } from '@/api/salary'
import { saveWorkbook } from './export'

export const EMPLOYEE_IMPORT_MAX_ROWS = 500

export const EMPLOYEE_IMPORT_HEADERS = [
  '姓名', '部门', '入职日期', '基本工资', '社保缴费基数（元/月）',
  '公积金缴费基数（元/月）', '专项附加扣除（元/月）', '是否老板',
  '身份证号', '银行卡号',
] as const

type EmployeeField =
  | 'name' | 'department' | 'hire_date' | 'base_salary' | 'social_security_base'
  | 'housing_fund_base' | 'special_additional_deduction' | 'is_owner'
  | 'id_card_no' | 'bank_account_no'

const HEADER_ALIASES: Record<EmployeeField, string[]> = {
  name: ['姓名', '员工姓名', '名字', '职工姓名'],
  department: ['部门', '所属部门', '部门名称'],
  hire_date: ['入职日期', '入职时间', '入司日期'],
  base_salary: ['基本工资', '月工资', '工资', '基本薪资', '应发工资'],
  social_security_base: ['社保基数', '社保缴费基数', '社保基数元'],
  housing_fund_base: ['公积金基数', '公积金缴费基数', '公积金基数元'],
  special_additional_deduction: ['专项附加扣除', '专项附加扣除元', '专项扣除', '专项附加扣除合计'],
  is_owner: ['是否老板', '老板', '是否业主'],
  id_card_no: ['身份证号', '身份证号码', '身份证'],
  bank_account_no: ['银行卡号', '银行账号', '工资卡号', '银行卡'],
}

export const REQUIRED_EMPLOYEE_FIELDS: EmployeeField[] = ['name', 'department']
export const REQUIRED_EMPLOYEE_HEADERS = ['姓名', '部门']

function normalizeHeader(value: string): string {
  return String(value || '')
    .replace(/\s/g, '')
    .replace(/[（(][^）)]*[）)]/g, '')
    .toLowerCase()
}

/** 表头 → 字段；未识别的列返回空串（忽略）。 */
export function mapEmployeeHeaders(headers: string[]): Record<string, EmployeeField | ''> {
  const map: Record<string, EmployeeField | ''> = {}
  for (const header of headers) {
    const normalized = normalizeHeader(header)
    const field = (Object.keys(HEADER_ALIASES) as EmployeeField[]).find((key) =>
      HEADER_ALIASES[key].some((alias) => normalizeHeader(alias) === normalized),
    )
    map[header] = field || ''
  }
  return map
}

function formatExcelDate(serial: number): string {
  const parsed = XLSX.SSF.parse_date_code(serial)
  if (!parsed || !parsed.y) return String(serial)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${parsed.y}-${pad(parsed.m)}-${pad(parsed.d)}`
}

function normalizeDateCell(value: unknown): string | number | null {
  if (value === '' || value == null) return null
  if (value instanceof Date) {
    const pad = (n: number) => String(n).padStart(2, '0')
    return `${value.getFullYear()}-${pad(value.getMonth() + 1)}-${pad(value.getDate())}`
  }
  if (typeof value === 'number') return formatExcelDate(value)
  return String(value).trim()
}

function normalizeMoneyCell(value: unknown): number | string | null {
  if (value === '' || value == null) return null
  if (typeof value === 'number') return Number.isFinite(value) ? value : String(value)
  const cleaned = String(value).replace(/[,，¥￥\s]/g, '')
  if (!cleaned) return null
  const parsed = Number(cleaned)
  return Number.isFinite(parsed) ? parsed : String(value).trim()
}

function normalizeOwnerCell(value: unknown): boolean | string | null {
  if (value === '' || value == null) return null
  if (typeof value === 'boolean') return value
  const text = String(value).trim().toLowerCase()
  if (['是', 'y', 'yes', 'true', '1'].includes(text)) return true
  if (['否', 'n', 'no', 'false', '0'].includes(text)) return false
  return String(value).trim()
}

function cellText(value: unknown): string {
  return value == null ? '' : String(value).trim()
}

/** 读取首个工作表并归一化为后端导入行；行号对齐 Excel（表头第 1 行，数据从第 2 行起）。 */
export function parseEmployeeSheet(sheet: XLSX.WorkSheet): {
  rows: EmployeeImportRow[]
  headers: string[]
  missingRequired: string[]
} {
  const records = XLSX.utils.sheet_to_json<Record<string, unknown>>(sheet, { defval: '' })
  if (records.length === 0) {
    throw new Error('Excel 中没有数据行')
  }
  if (records.length > EMPLOYEE_IMPORT_MAX_ROWS) {
    throw new Error(`单次最多导入 ${EMPLOYEE_IMPORT_MAX_ROWS} 行，请拆分文件后再试`)
  }

  const headers = Object.keys(records[0] || {})
  const mapping = mapEmployeeHeaders(headers)
  const mappedFields = new Set(Object.values(mapping).filter(Boolean))
  const missingRequired = REQUIRED_EMPLOYEE_HEADERS.filter(
    (_, index) => !mappedFields.has(REQUIRED_EMPLOYEE_FIELDS[index]),
  )

  const rows = records.map((record, index) => {
    const out: EmployeeImportRow = {
      row: index + 2,
      name: '',
      department: '',
    }
    for (const [header, field] of Object.entries(mapping)) {
      if (!field) continue
      const value = record[header]
      switch (field) {
        case 'name':
        case 'department':
          out[field] = cellText(value)
          break
        case 'hire_date':
          out.hire_date = normalizeDateCell(value)
          break
        case 'base_salary':
        case 'social_security_base':
        case 'housing_fund_base':
        case 'special_additional_deduction':
          out[field] = normalizeMoneyCell(value)
          break
        case 'is_owner':
          out.is_owner = normalizeOwnerCell(value)
          break
        case 'id_card_no':
        case 'bank_account_no':
          out[field] = cellText(value) || null
          break
      }
    }
    return out
  })

  return { rows, headers, missingRequired }
}

/** 生成下载用模板：首个 Sheet 只有表头，第二个 Sheet 是填写说明。 */
export function buildEmployeeTemplateWorkbook(): XLSX.WorkBook {
  const sheet = XLSX.utils.aoa_to_sheet([[...EMPLOYEE_IMPORT_HEADERS]])
  sheet['!cols'] = [
    { wch: 12 }, { wch: 12 }, { wch: 14 }, { wch: 12 }, { wch: 22 },
    { wch: 22 }, { wch: 22 }, { wch: 10 }, { wch: 22 }, { wch: 24 },
  ]

  const notes = XLSX.utils.aoa_to_sheet([
    ['填写说明'],
    ['1. 姓名、部门必填；部门不存在时会自动加入账套部门设置。'],
    ['2. 入职日期格式 YYYY-MM-DD，可留空（留空表示从最早工资月起计入）。'],
    ['3. 金额列填数字，留空按 0 处理。'],
    ['4. 社保缴费基数：按当地社保局核定（或实际工资）填写的缴费基数，用于计算公司和个人各缴多少社保。'],
    ['5. 公积金缴费基数：按当地公积金中心核定填写；留空 = 跟随社保缴费基数；填 0 = 不缴公积金。'],
    ['6. 专项附加扣除：员工在「个人所得税 App」填报的子女教育、房贷/房租、赡养老人等月度合计，只用于估算个税。'],
    ['7. 是否老板：填 是/否（也支持 Y/N、true/false、1/0），留空按「否」处理。'],
    ['8. 身份证号、银行卡号为选填；身份证号用于判重，请尽量填写。'],
    ['9. 单次最多 500 行；重复员工会自动跳过，不会覆盖已有档案。'],
  ])
  notes['!cols'] = [{ wch: 80 }]

  const workbook = XLSX.utils.book_new()
  XLSX.utils.book_append_sheet(workbook, sheet, '员工花名册')
  XLSX.utils.book_append_sheet(workbook, notes, '填写说明')
  return workbook
}

export function downloadEmployeeImportTemplate(): void {
  saveWorkbook(buildEmployeeTemplateWorkbook(), '员工花名册导入模板.xlsx')
}
