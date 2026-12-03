/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

const api = vi.hoisted(() => ({
  getShareholders: vi.fn(),
  getShareholderOptions: vi.fn(),
  addShareholder: vi.fn(),
  updateShareholder: vi.fn(),
  deactivateShareholder: vi.fn(),
  deleteShareholder: vi.fn(),
  importShareholderOwners: vi.fn(),
}))

vi.mock('@/api/shareholders', () => api)
vi.mock('naive-ui', async (importOriginal) => {
  const actual = await importOriginal<typeof import('naive-ui')>()
  return { ...actual, useMessage: () => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn() }) }
})
vi.mock('@/composables/useDeleteConfirm', () => ({
  useDeleteConfirm: () => ({ confirmDelete: vi.fn() }),
}))

import ShareholderTab from '@/pages/mine/salary/components/ShareholderTab.vue'
import ShareholderModal from '@/pages/mine/salary/components/ShareholderModal.vue'

const rows = [
  {
    id: 'sh-1',
    name: '杨云飞',
    entityType: 'natural' as const,
    subscribedCapital: '500000.00',
    capitalRatio: '60%',
    taxId: '',
    isController: true,
    note: '创始人',
  },
  {
    id: 'sh-2',
    name: '李四',
    entityType: 'natural' as const,
    subscribedCapital: '200000.00',
    capitalRatio: '40%',
    taxId: '',
    isController: false,
    note: '',
  },
]

describe('股东管理', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    api.getShareholders.mockReset().mockResolvedValue({ items: rows, total: rows.length })
    api.addShareholder.mockReset().mockResolvedValue({ ...rows[1], id: 'sh-new' })
    api.updateShareholder.mockReset().mockResolvedValue(rows[0])
    api.deactivateShareholder.mockReset().mockResolvedValue({ ...rows[1], isActive: false })
    api.importShareholderOwners.mockReset().mockResolvedValue({ created: ['王五'], existed: [], total: 1 })
  })

  it('列表展示股东、老板标记与出资比例合计', async () => {
    const wrapper = mount(ShareholderTab, { attachTo: document.body })
    await flushPromises()

    const text = document.body.textContent || ''
    expect(text).toContain('杨云飞')
    expect(text).toContain('李四')
    expect(text).toContain('老板')
    expect(text).toContain('100%')
    expect(text).toContain('认缴 ¥500000.00')

    wrapper.unmount()
    document.body.innerHTML = ''
  })

  it('「从员工档案导入业主」按钮调用导入接口并刷新列表', async () => {
    const wrapper = mount(ShareholderTab, { attachTo: document.body })
    await flushPromises()

    const btn = wrapper.findAll('button').find((b) => b.text().includes('从员工档案导入业主'))
    expect(btn).toBeTruthy()
    await btn!.trigger('click')
    await flushPromises()

    expect(api.importShareholderOwners).toHaveBeenCalledTimes(1)
    // 导入后重新拉列表（首屏一次 + 导入后一次）
    expect(api.getShareholders).toHaveBeenCalledTimes(2)

    wrapper.unmount()
    document.body.innerHTML = ''
  })

  it('新增弹窗：老板标记文案说明用途，保存时带上 isController 与税务同步开关', async () => {
    const wrapper = mount(ShareholderModal, {
      attachTo: document.body,
      props: { show: true, shareholder: null, employeeNames: ['李四'] },
    })
    await flushPromises()

    const text = document.body.textContent || ''
    expect(text).toContain('是否是老板（经营者）')
    expect(text).toContain('用于识别「还给老板的垫付款」')
    expect(text).toContain('系统只认一位老板')

    const vm = wrapper.vm as any
    vm.form.name = '李四'
    // 同名在职员工存在时才出现「同步到员工档案」
    await flushPromises()

    await vm.handleSave()
    await flushPromises()
    expect(api.addShareholder).toHaveBeenCalledTimes(1)
    expect(api.addShareholder.mock.calls[0][0]).toMatchObject({
      name: '李四',
      isController: false,
      entityType: 'natural',
    })

    wrapper.unmount()
    document.body.innerHTML = ''
  })

  it('编辑已有股东走 PUT，并回填认缴与比例', async () => {
    const wrapper = mount(ShareholderModal, {
      attachTo: document.body,
      props: { show: false, shareholder: rows[0] },
    })
    await wrapper.setProps({ show: true })
    await flushPromises()

    const vm = wrapper.vm as any
    expect(vm.form.name).toBe('杨云飞')
    expect(vm.form.subscribedCapital).toBe(500000)
    expect(vm.form.capitalRatio).toBe('60%')
    expect(vm.form.isController).toBe(true)

    await vm.handleSave()
    await flushPromises()
    expect(api.updateShareholder).toHaveBeenCalledWith('sh-1', expect.objectContaining({ name: '杨云飞', isController: true }))

    wrapper.unmount()
    document.body.innerHTML = ''
  })
})
