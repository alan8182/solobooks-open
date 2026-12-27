/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { reactive } from 'vue'
import { describe, expect, it, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

const harness = vi.hoisted(() => ({
  route: { query: {} as Record<string, any> },
  push: vi.fn(),
  error: vi.fn(),
  success: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRoute: () => harness.route,
  useRouter: () => ({ push: harness.push }),
}))

vi.mock('naive-ui', async () => {
  const { defineComponent, h } = await import('vue')
  const slot = (name: string) => defineComponent({
    name,
    setup: (_, { slots }) => () => h('div', slots.default?.()),
  })
  return {
    NButton: defineComponent({
      name: 'NButton',
      emits: ['click'],
      setup: (_, { slots, emit, attrs }) => () =>
        h('button', { ...attrs, onClick: (e: Event) => emit('click', e) }, [
          slots.icon?.(),
          slots.default?.(),
        ]),
    }),
    NTabs: slot('NTabs'),
    NTab: slot('NTab'),
    NSpin: slot('NSpin'),
    useMessage: () => ({ error: harness.error, success: harness.success, warning: vi.fn(), info: vi.fn() }),
  }
})

vi.mock('@/composables/usePageRefresh', () => ({
  usePageRefresh: () => {},
}))

vi.mock('@/api/salary', () => ({
  getEmployees: vi.fn(async () => []),
  getEmployee: vi.fn(async () => null),
  getSalarySheet: vi.fn(async () => ({ records: [] })),
  getSalaryPaymentSuggestions: vi.fn(async () => ({ suggestions: [] })),
  getPayrollLiabilitySuggestions: vi.fn(async () => ({ suggestions: [] })),
  getRdSalaryAllocations: vi.fn(async () => ({ allocations: [] })),
  getPayrollRates: vi.fn(async () => null),
  getDepartments: vi.fn(async () => ({ departments: [] })),
}))

vi.mock('@/api/rd', () => ({
  getRdProjects: vi.fn(async () => []),
}))

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => reactive({
    currentCompanyId: 'c1',
    currentCompany: { company_id: 'c1', type: 'company', startDate: '2026-01-01' },
    companies: [{ company_id: 'c1', type: 'company', startDate: '2026-01-01' }],
    canPost: true,
  }),
}))

import SalaryPage from '@/pages/mine/salary.vue'

function mountSalary() {
  return mount(SalaryPage, {
    global: {
      stubs: {
        SalarySheetTab: true,
        AnnualBonusTab: true,
        EmployeeRosterTab: true,
        ShareholderTab: true,
        EmployeeModal: true,
        EmployeeImportDrawer: true,
        DepartmentModal: true,
        PayrollRatesModal: true,
        TaxCalcModal: true,
        RdAllocationModal: true,
      },
    },
  })
}

describe('salary page contextual return bar', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    harness.route = reactive({ query: {} })
    harness.push.mockReset()
  })

  it('renders return bar when from is a safe internal closing-wizard path and navigates back on click', async () => {
    harness.route.query = { month: '2026-11', from: '/closing-wizard?month=2026-11&step=2' }
    const wrapper = mountSalary()
    await flushPromises()

    const bar = wrapper.find('.closing-return-bar')
    expect(bar.exists()).toBe(true)
    expect(bar.text()).toContain('返回月度结账')

    const backBtn = bar.find('button')
    await backBtn.trigger('click')
    expect(harness.push).toHaveBeenCalledWith('/closing-wizard?month=2026-11&step=2')
    wrapper.unmount()
  })

  it('hides return bar when from is missing or unsafe', async () => {
    for (const query of [{}, { from: 'https://evil.com' }, { from: '//evil.com/path' }]) {
      harness.route.query = query
      const wrapper = mountSalary()
      await flushPromises()
      expect(wrapper.find('.closing-return-bar').exists()).toBe(false)
      wrapper.unmount()
    }
  })
})
