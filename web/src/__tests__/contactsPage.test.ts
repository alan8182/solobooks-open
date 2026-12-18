/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ContactsPage from '@/pages/mine/contacts.vue'

const harness = vi.hoisted(() => ({
  listAuxiliary: vi.fn(),
  createAuxiliary: vi.fn(),
  updateAuxiliary: vi.fn(),
  deactivateAuxiliary: vi.fn(),
  deleteAuxiliary: vi.fn(),
  previewPartnerMerge: vi.fn(),
  mergePartner: vi.fn(),
  push: vi.fn(),
  success: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: harness.push }),
}))

vi.mock('@/api/auxiliary', () => ({
  listAuxiliary: harness.listAuxiliary,
  createAuxiliary: harness.createAuxiliary,
  updateAuxiliary: harness.updateAuxiliary,
  deactivateAuxiliary: harness.deactivateAuxiliary,
  deleteAuxiliary: harness.deleteAuxiliary,
  previewPartnerMerge: harness.previewPartnerMerge,
  mergePartner: harness.mergePartner,
}))

vi.mock('naive-ui', async (importOriginal) => {
  const original = await importOriginal<typeof import('naive-ui')>()
  return {
    ...original,
    NModal: {
      name: 'NModal',
      props: ['show', 'title'],
      template: '<div v-if="show" class="mock-modal"><div class="mock-modal-title">{{ title }}</div><slot /><slot name="footer" /></div>',
    },
    NSelect: {
      name: 'NSelect',
      props: ['value', 'options', 'placeholder'],
      emits: ['update:value'],
      template: '<select :value="value" @change="$emit(\'update:value\', $event.target.value)"><option v-for="o in options" :key="o.value" :value="o.value">{{ o.label }}</option></select>',
    },
    NDatePicker: {
      name: 'NDatePicker',
      props: ['formattedValue'],
      emits: ['update:formattedValue'],
      template: '<input class="mock-date-picker" :value="formattedValue" @input="$emit(\'update:formattedValue\', $event.target.value)" />',
    },
    useMessage: () => ({
      success: harness.success,
      error: harness.error,
      warning: harness.warning,
      info: vi.fn(),
    }),
  }
})

beforeEach(() => {
  vi.clearAllMocks()
  harness.listAuxiliary.mockResolvedValue({
    items: [
      {
        id: 'pt-wrong',
        companyId: 'c1',
        code: 'B0009',
        name: '海南广联达通科技股份有限公司',
        type: 'both',
        isActive: true,
        createdAt: '2026-10-01T00:00:00Z',
        updatedAt: '2026-10-01T00:00:00Z',
      },
      {
        id: 'pt-right',
        companyId: 'c1',
        code: 'C0003',
        name: '海南广联达通科技有限公司',
        type: 'customer',
        isActive: true,
        createdAt: '2026-11-25T00:00:00Z',
        updatedAt: '2026-11-25T00:00:00Z',
      },
    ],
    total: 2,
    page: 1,
    pageSize: 200,
  })
  harness.previewPartnerMerge.mockResolvedValue({
    source: {
      id: 'pt-wrong',
      companyId: 'c1',
      code: 'B0009',
      name: '海南广联达通科技股份有限公司',
      isActive: true,
      createdAt: '',
      updatedAt: '',
    },
    target: null,
    balances: [
      { accountCode: '1122', accountName: '应收账款', direction: 'credit', amount: '450.00' },
    ],
    draftCount: 1,
    drafts: [{ id: 'd1', occurredOn: '2026-11-20', summary: '草稿', status: 'draft' }],
    latestPostedDate: '2026-10-01',
    defaultOccurDate: '2026-11-30',
    boundShareholderName: null,
    agingResetWarning: false,
  })
  harness.mergePartner.mockResolvedValue({
    ok: true,
    source: { id: 'pt-wrong', isActive: false },
    target: { id: 'pt-right', isActive: true },
    entry: { id: 'e-merge-1', voucherNo: '记-202611-009' },
    transferredBalances: [{ accountCode: '1122', accountName: '应收账款', direction: 'credit', amount: '450.00' }],
    reboundDraftCount: 1,
    reboundInvoiceCount: 0,
    deactivated: true,
  })
})

describe('contacts.vue partner merge flow', () => {
  it('opens merge modal, loads balance preview, and submits mergePartner with idempotency key', async () => {
    const wrapper = mount(ContactsPage)
    await flushPromises()

    const firstRow = wrapper.find('tbody tr')
    const mergeBtn = firstRow.findAll('button').find((b) => b.text().includes('合并'))
    expect(mergeBtn).toBeDefined()
    await mergeBtn!.trigger('click')
    await flushPromises()

    expect(harness.previewPartnerMerge).toHaveBeenCalledWith('pt-wrong')
    const modalText = wrapper.find('.mock-modal').text()
    expect(modalText).toContain('合并往来单位')
    expect(modalText).toContain('海南广联达通科技股份有限公司')
    expect(modalText).toContain('1122 应收账款')
    expect(modalText).toContain('¥450.00')
    expect(modalText).toContain('1 笔未过账草稿凭证')

    // 默认已智能预选去掉“股份”的同名客商 pt-right，修改结转备注后确认提交
    const confirmBtn = wrapper.find('.mock-modal').findAll('button').find((b) => b.text().includes('确认合并并结转'))
    expect(confirmBtn).toBeDefined()
    await confirmBtn!.trigger('click')
    await flushPromises()

    expect(harness.mergePartner).toHaveBeenCalledTimes(1)
    const [sourceId, payload, idempotencyKey] = harness.mergePartner.mock.calls[0]
    expect(sourceId).toBe('pt-wrong')
    expect(payload).toMatchObject({
      targetPartnerId: 'pt-right',
      occurDate: '2026-11-30',
      rebindDrafts: true,
      deactivateSource: true,
    })
    expect(typeof idempotencyKey).toBe('string')
    expect(idempotencyKey).toContain('partner-merge-pt-wrong-')
    expect(harness.success).toHaveBeenCalledWith(expect.stringContaining('记-202611-009'))

    wrapper.unmount()
  })
})
