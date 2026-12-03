/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */
import { describe, expect, it } from 'vitest'
import * as XLSX from 'xlsx'
import {
  EMPLOYEE_IMPORT_HEADERS,
  EMPLOYEE_IMPORT_MAX_ROWS,
  buildEmployeeTemplateWorkbook,
  mapEmployeeHeaders,
  parseEmployeeSheet,
} from '@/utils/employeeImport'

function sheetFromRows(rows: unknown[][]): XLSX.WorkSheet {
  return XLSX.utils.aoa_to_sheet(rows)
}

describe('employeeImport', () => {
  it('maps template and common header aliases to employee fields', () => {
    const mapping = mapEmployeeHeaders([
      '员工姓名', '所属部门', '入职时间', '月工资', '社保缴费基数',
      '公积金缴费基数', '专项扣除', '是否业主', '身份证号码', '工资卡号', '备注',
    ])
    expect(mapping['员工姓名']).toBe('name')
    expect(mapping['所属部门']).toBe('department')
    expect(mapping['入职时间']).toBe('hire_date')
    expect(mapping['月工资']).toBe('base_salary')
    expect(mapping['社保缴费基数']).toBe('social_security_base')
    expect(mapping['公积金缴费基数']).toBe('housing_fund_base')
    expect(mapping['专项扣除']).toBe('special_additional_deduction')
    expect(mapping['是否业主']).toBe('is_owner')
    expect(mapping['身份证号码']).toBe('id_card_no')
    expect(mapping['工资卡号']).toBe('bank_account_no')
    expect(mapping['备注']).toBe('')
  })

  it('normalizes text, Excel date serial, money text and booleans', () => {
    const sheet = sheetFromRows([
      [...EMPLOYEE_IMPORT_HEADERS],
      [' 张三 ', '研发部', 46270, '12,000.50', '12000', '', '2,000', '是', '33010219900101123x', '6222 0212 3456 7890'],
    ])
    const { rows, missingRequired } = parseEmployeeSheet(sheet)

    expect(missingRequired).toEqual([])
    expect(rows).toHaveLength(1)
    expect(rows[0]).toMatchObject({
      row: 2,
      name: '张三',
      department: '研发部',
      hire_date: '2026-09-05',
      base_salary: 12000.5,
      social_security_base: 12000,
      housing_fund_base: null,
      special_additional_deduction: 2000,
      is_owner: true,
      id_card_no: '33010219900101123x',
      bank_account_no: '6222 0212 3456 7890',
    })
  })

  it('reports missing required headers instead of silently importing', () => {
    const sheet = sheetFromRows([
      ['员工姓名', '基本工资'],
      ['张三', 10000],
    ])
    const { missingRequired } = parseEmployeeSheet(sheet)
    expect(missingRequired).toEqual(['部门'])
  })

  it('throws for empty files and more than the row cap', () => {
    expect(() => parseEmployeeSheet(sheetFromRows([[...EMPLOYEE_IMPORT_HEADERS]]))).toThrow('没有数据行')

    const tooMany = [
      [...EMPLOYEE_IMPORT_HEADERS],
      ...Array.from({ length: EMPLOYEE_IMPORT_MAX_ROWS + 1 }, (_, i) => [`员工${i}`, '研发部']),
    ]
    expect(() => parseEmployeeSheet(sheetFromRows(tooMany))).toThrow('单次最多导入')
  })

  it('builds a template with headers and a separate instruction sheet', () => {
    const workbook = buildEmployeeTemplateWorkbook()
    expect(workbook.SheetNames).toEqual(['员工花名册', '填写说明'])

    const headerSheet = workbook.Sheets['员工花名册']
    const headerRow = XLSX.utils.sheet_to_json<string[]>(headerSheet, { header: 1 })[0]
    expect(headerRow).toEqual([...EMPLOYEE_IMPORT_HEADERS])
  })
})
