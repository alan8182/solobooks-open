/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { reactive } from 'vue'
import TodoPage from '@/pages/todo/index.vue'

const harness = vi.hoisted(() => ({
  route: { query: {} as Record<string, string> },
  routerPush: vi.fn(async () => undefined),
  routerReplace: vi.fn(async () => undefined),
  getTodos: vi.fn(),
  updateTodoState: vi.fn(),
  requestTodoAiAdvice: vi.fn(),
  linkInvoiceToExpense: vi.fn(),
  updateEntry: vi.fn(),
  markDeadlineFiled: vi.fn(),
  success: vi.fn(),
  error: vi.fn(),
  warning: vi.fn(),
  info: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRoute: () => harness.route,
  useRouter: () => ({
    push: harness.routerPush,
    replace: harness.routerReplace,
  }),
}))

vi.mock('@/api/todo', () => ({
  getTodos: harness.getTodos,
  updateTodoState: harness.updateTodoState,
  requestTodoAiAdvice: harness.requestTodoAiAdvice,
  linkInvoiceToExpense: harness.linkInvoiceToExpense,
}))

vi.mock('@/api/record', () => ({
  updateEntry: harness.updateEntry,
}))

vi.mock('@/api/tax-filing', () => ({
  markDeadlineFiled: harness.markDeadlineFiled,
}))

vi.mock('@/stores/todoBadge', () => ({
  syncTodoBadgeIfActive: vi.fn(),
}))

vi.mock('@/composables/usePageRefresh', () => ({
  usePageRefresh: vi.fn(),
}))

vi.mock('naive-ui', async (importOriginal) => {
  const { defineComponent } = await import('vue')
  const actual = await importOriginal<typeof import('naive-ui')>()
  return {
    ...actual,
    NModal: defineComponent({
      name: 'NModal',
      props: {
        show: { type: Boolean, default: false },
        title: { type: String, default: '' },
      },
      emits: ['update:show', 'close'],
      template: `
        <div v-if="show" class="n-modal-stub" data-testid="backfill-modal">
          <div class="modal-title">{{ title }}</div>
          <slot />
          <div class="modal-footer"><slot name="footer" /></div>
        </div>
      `,
    }),
    useMessage: () => ({
      success: harness.success,
      error: harness.error,
      warning: harness.warning,
      info: harness.info,
    }),
  }
})

function makeInvoiceUnpaidTodo(entryId = 'entry-closed-1') {
  return {
    id: `entry:${entryId}:invoice_unpaid`,
    key: `entry:${entryId}:invoice_unpaid`,
    todoKey: `entry:${entryId}:invoice_unpaid`,
    type: 'task',
    category: 'reimburse',
    level: 'high',
    priority: 'high',
    title: '发票-浙江长龙航空股份有限公司 - 发票待付款/报销',
    desc: '¥710，此发票在流水中未找到对应支出。请确认是否已付款，或将其与银行流水匹配。',
    done: false,
    dismissed: false,
    amount: '710.00',
    meta: {
      entryId,
      ruleId: 'invoice_unpaid',
      entryStatus: 'posted',
    },
  }
}

function periodClosedError() {
  return {
    response: {
      status: 409,
      data: {
        detail: {
          code: 'PERIOD_CLOSED',
          message: '该会计期间 2026-11 已锁账，不能修改账务',
          context: {
            period: '2026-11',
            canBackfill: true,
            suggestedPostingPeriod: '2026-12',
            crossQuarter: false,
            crossYear: false,
          },
        },
      },
    },
  }
}

function mountTodoPage() {
  return mount(TodoPage, {
    global: {
      stubs: {
        NTooltip: { template: '<div><slot name="trigger" /><slot /></div>' },
        NDropdown: { template: '<div><slot /></div>' },
        NPopconfirm: { template: '<div><slot name="trigger" /><slot /></div>' },
        GuideTrigger: { template: '<span />' },
      },
    },
  })
}

describe('TodoPage closed-period backfill & error reporting', () => {
  beforeEach(() => {
    harness.route.query = reactive({})
    harness.routerPush.mockClear()
    harness.routerReplace.mockClear()
    harness.getTodos.mockReset()
    harness.updateTodoState.mockReset()
    harness.requestTodoAiAdvice.mockReset()
    harness.linkInvoiceToExpense.mockReset()
    harness.updateEntry.mockReset()
    harness.markDeadlineFiled.mockReset()
    harness.success.mockClear()
    harness.error.mockClear()
    harness.warning.mockClear()
    harness.info.mockClear()

    harness.getTodos.mockResolvedValue({
      todos: [makeInvoiceUnpaidTodo()],
      autoResolved: [],
    })
  })

  it('opens backfill confirm modal on 409 PERIOD_CLOSED and retries with allowBackfill + backfillReason', async () => {
    harness.updateEntry
      .mockRejectedValueOnce(periodClosedError())
      .mockResolvedValueOnce({ entry: { id: 'reposted-1' } })

    const wrapper = mountTodoPage()
    await flushPromises()

    const bossBtn = wrapper.findAll('button').find((b) => b.text().includes('记为老板垫付'))
    expect(bossBtn).toBeTruthy()
    await bossBtn!.trigger('click')
    await flushPromises()

    expect(harness.updateEntry).toHaveBeenNthCalledWith(1, 'entry-closed-1', {
      payer: 'boss_personal',
      paymentStatus: 'paid',
      billingStatus: 'reconciled',
      autoReverseRepost: true,
    })

    const modal = wrapper.find('[data-testid="backfill-modal"]')
    expect(modal.exists()).toBe(true)
    expect(modal.text()).toContain('2026-11')
    expect(modal.text()).toContain('2026-12')

    const textarea = modal.find('textarea')
    await textarea.setValue('11 月已结账，12 月确认由老板个人垫付')
    await flushPromises()

    const confirmBtn = modal.findAll('button').find((b) => b.text().includes('确认补记到 2026-12'))
    expect(confirmBtn).toBeTruthy()
    await confirmBtn!.trigger('click')
    await flushPromises()

    expect(harness.updateEntry).toHaveBeenNthCalledWith(2, 'entry-closed-1', {
      payer: 'boss_personal',
      paymentStatus: 'paid',
      billingStatus: 'reconciled',
      autoReverseRepost: true,
      allowBackfill: true,
      backfillReason: '11 月已结账，12 月确认由老板个人垫付',
    })
    expect(harness.success).toHaveBeenCalledWith('已记为老板垫付并核销，待办已自动完成')
    expect(harness.error).not.toHaveBeenCalled()
    expect(harness.getTodos).toHaveBeenCalledTimes(2)
  })

  it('stays quiet when user cancels backfill confirm modal', async () => {
    harness.updateEntry.mockRejectedValueOnce(periodClosedError())

    const wrapper = mountTodoPage()
    await flushPromises()

    const bossBtn = wrapper.findAll('button').find((b) => b.text().includes('记为老板垫付'))
    await bossBtn!.trigger('click')
    await flushPromises()

    const modal = wrapper.find('[data-testid="backfill-modal"]')
    expect(modal.exists()).toBe(true)

    const cancelBtn = modal.findAll('button').find((b) => b.text().trim() === '取消')
    expect(cancelBtn).toBeTruthy()
    await cancelBtn!.trigger('click')
    await flushPromises()

    expect(wrapper.find('[data-testid="backfill-modal"]').exists()).toBe(false)
    expect(harness.updateEntry).toHaveBeenCalledTimes(1)
    expect(harness.error).not.toHaveBeenCalled()
  })

  it('surfaces backend error message instead of generic 操作失败，请重试', async () => {
    harness.updateEntry.mockRejectedValueOnce({
      response: {
        status: 409,
        data: {
          detail: {
            code: 'CUSTOM_CONFLICT',
            message: '该期间已有跨年限制，不能直接重记',
          },
        },
      },
    })

    const wrapper = mountTodoPage()
    await flushPromises()

    const bossBtn = wrapper.findAll('button').find((b) => b.text().includes('记为老板垫付'))
    await bossBtn!.trigger('click')
    await flushPromises()

    expect(harness.error).toHaveBeenCalledWith('该期间已有跨年限制，不能直接重记')
  })
})
