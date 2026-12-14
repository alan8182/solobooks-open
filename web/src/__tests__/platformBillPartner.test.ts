/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it, vi } from 'vitest'
import {
  BillPartnerLookupError,
  findPartnerOptionByName,
  normalizeBillPartnerName,
  resolveBillPartnerByName,
  setRowPartner,
  supportsBillPartner,
  toBillPartnerOptions,
} from '@/utils/platformBillPartner'

describe('toBillPartnerOptions（客户下拉）', () => {
  it('只保留启用中的客户/客户供应商合一/个人，过滤停用与纯供应商', () => {
    const options = toBillPartnerOptions([
      { id: 'p1', name: '杭州甲客户', type: 'customer', isActive: true },
      { id: 'p2', name: '宁波乙客户', type: 'both' },
      { id: 'p3', name: '股东张三', type: 'person', isActive: true },
      { id: 'p4', name: '上海丙供应商', type: 'supplier', isActive: true },
      { id: 'p5', name: '已停用客户', type: 'customer', isActive: false },
      { id: '', name: '无 id', type: 'customer' },
    ])
    expect(options.map((item) => item.value)).toEqual(['p1', 'p2', 'p3'])
    expect(options[0]).toMatchObject({ label: '杭州甲客户', value: 'p1', type: 'customer' })
  })

  it('空/异常输入返回空数组，不抛错', () => {
    expect(toBillPartnerOptions(null)).toEqual([])
    expect(toBillPartnerOptions(undefined)).toEqual([])
  })
})

describe('setRowPartner（逐行选择）', () => {
  const options = [{ label: '杭州甲客户', value: 'p1' }]

  it('选择客户时回填名称，清空时清空名称', () => {
    const row: { partnerId?: string; partnerName?: string } = {}
    setRowPartner(row, options, 'p1')
    expect(row).toEqual({ partnerId: 'p1', partnerName: '杭州甲客户' })
    setRowPartner(row, options, null)
    expect(row).toEqual({ partnerId: '', partnerName: '' })
  })
})

describe('supportsBillPartner（入口范围）', () => {
  it('仅汇来米逐笔明细显示客户归属', () => {
    expect(supportsBillPartner('huilaimi', 'detail')).toBe(true)
    expect(supportsBillPartner('huilaimi', 'summary')).toBe(false)
    expect(supportsBillPartner('wechat', 'detail')).toBe(false)
    expect(supportsBillPartner('alipay', 'detail')).toBe(false)
  })
})

describe('手输客户名解析/新建', () => {
  it('名称比较忽略首尾与连续空白', () => {
    expect(normalizeBillPartnerName('  杭州   甲客户 ')).toBe('杭州 甲客户')
    const options = [{ label: '杭州 甲客户', value: 'p1' }]
    expect(findPartnerOptionByName(options, ' 杭州 甲客户 ')).toEqual(options[0])
  })

  it('命中已加载选项时不查库、不新建', async () => {
    const search = vi.fn()
    const create = vi.fn()
    const resolved = await resolveBillPartnerByName('杭州甲客户', {
      options: [{ label: '杭州甲客户', value: 'p1', type: 'customer' }],
      search,
      create,
    })
    expect(resolved).toEqual({ option: { label: '杭州甲客户', value: 'p1', type: 'customer' }, created: false })
    expect(search).not.toHaveBeenCalled()
    expect(create).not.toHaveBeenCalled()
  })

  it('服务端已有同名客户时复用其 id，不新建', async () => {
    const create = vi.fn()
    const resolved = await resolveBillPartnerByName('宁波乙客户', {
      options: [],
      search: async () => [
        { id: 'p2', name: '宁波乙客户', type: 'customer', isActive: true },
      ],
      create,
    })
    expect(resolved.option).toMatchObject({ label: '宁波乙客户', value: 'p2' })
    expect(resolved.created).toBe(false)
    expect(create).not.toHaveBeenCalled()
  })

  it('同名客户已停用时拒绝，避免重复建档', async () => {
    await expect(
      resolveBillPartnerByName('已停用客户', {
        options: [],
        search: async () => [{ id: 'p3', name: '已停用客户', type: 'customer', isActive: false }],
        create: vi.fn(),
      }),
    ).rejects.toThrow(BillPartnerLookupError)
    await expect(
      resolveBillPartnerByName('已停用客户', {
        options: [],
        search: async () => [{ id: 'p3', name: '已停用客户', type: 'customer', isActive: false }],
        create: vi.fn(),
      }),
    ).rejects.toThrow('已停用')
  })

  it('同名档案是纯供应商时拒绝，提示先调整类型', async () => {
    await expect(
      resolveBillPartnerByName('上海丙供应商', {
        options: [],
        search: async () => [{ id: 'p4', name: '上海丙供应商', type: 'supplier', isActive: true }],
        create: vi.fn(),
      }),
    ).rejects.toThrow('不是客户类型')
  })

  it('没有同名档案时按客户类型新建，返回新档案', async () => {
    const create = vi.fn(async (name: string) => ({ id: 'new-1', name, type: 'customer', isActive: true }))
    const resolved = await resolveBillPartnerByName('  杭州新客户 ', {
      options: [],
      search: async () => [],
      create,
    })
    expect(create).toHaveBeenCalledWith('杭州新客户')
    expect(resolved).toEqual({
      option: { label: '杭州新客户', value: 'new-1', type: 'customer' },
      created: true,
    })
  })

  it('新建遇到并发重名时重试搜索并复用已有档案', async () => {
    const create = vi.fn(async () => {
      throw new Error('「并发客户」已存在')
    })
    const search = vi.fn()
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce([{ id: 'p9', name: '并发客户', type: 'both', isActive: true }])
    const resolved = await resolveBillPartnerByName('并发客户', {
      options: [],
      search,
      create,
    })
    expect(resolved.option.value).toBe('p9')
    expect(resolved.created).toBe(false)
  })

  it('空名称直接报错，不触发查库/新建', async () => {
    await expect(
      resolveBillPartnerByName('   ', { options: [], search: vi.fn(), create: vi.fn() }),
    ).rejects.toThrow(BillPartnerLookupError)
  })
})
