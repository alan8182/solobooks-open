/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { ref } from 'vue'

const mocks = vi.hoisted(() => ({
  listMcpTokens: vi.fn(),
  createMcpToken: vi.fn(),
  revokeMcpToken: vi.fn(),
  routerPush: vi.fn(),
  message: { success: vi.fn(), warning: vi.fn(), error: vi.fn(), info: vi.fn() },
  dialog: { warning: vi.fn() },
}))

const currentCompanyIdRef = ref('c1')
const companiesRef = ref([
  { company_id: 'c1', name: '芥子星辰（杭州）智能科技', role: 'owner' },
  { company_id: 'c2', name: '海南中旗网络科技', role: 'accountant' },
  { company_id: 'c3', name: '只读演示公司', role: 'viewer' },
])

vi.mock('vue-router', () => ({
  useRouter: () => ({ push: mocks.routerPush }),
}))

vi.mock('@/api/mcpTokens', () => ({
  listMcpTokens: mocks.listMcpTokens,
  createMcpToken: mocks.createMcpToken,
  revokeMcpToken: mocks.revokeMcpToken,
}))

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({
    get currentCompanyId() {
      return currentCompanyIdRef.value
    },
    get companies() {
      return companiesRef.value
    },
    get user() {
      return { companies: companiesRef.value }
    },
  }),
}))

vi.mock('naive-ui', async (importOriginal) => {
  const actual = await importOriginal<typeof import('naive-ui')>()
  return {
    ...actual,
    useMessage: () => mocks.message,
    useDialog: () => mocks.dialog,
  }
})

import McpTokensPage from '@/pages/mine/mcp-tokens.vue'

const SAMPLE_TOKENS = [
  {
    id: 't1',
    name: 'apple workbuddy',
    companyId: 'c1',
    companyName: '芥子星辰（杭州）智能科技',
    scopes: 'read,write:draft',
    lastUsedAt: '2026-12-25T15:14:00Z',
    expiresAt: '2027-12-25T15:11:00Z',
    revokedAt: null,
    createdAt: '2026-12-25T15:11:00Z',
  },
  {
    id: 't2',
    name: '已吊销旧令牌',
    companyId: 'c1',
    companyName: '芥子星辰（杭州）智能科技',
    scopes: 'read',
    lastUsedAt: null,
    expiresAt: '2027-10-12T10:00:00Z',
    revokedAt: '2026-11-01T08:00:00Z',
    createdAt: '2026-10-12T10:00:00Z',
  },
  {
    id: 't3',
    name: '中旗工作台助手',
    companyId: 'c2',
    companyName: '海南中旗网络科技',
    scopes: 'read',
    lastUsedAt: '2026-12-20T09:00:00Z',
    expiresAt: '2027-12-20T09:00:00Z',
    revokedAt: null,
    createdAt: '2026-12-01T09:00:00Z',
  },
]

beforeEach(() => {
  vi.clearAllMocks()
  currentCompanyIdRef.value = 'c1'
  mocks.listMcpTokens.mockResolvedValue({ tokens: SAMPLE_TOKENS })
})

afterEach(() => {
  document.body.innerHTML = ''
})

describe('AI 连接（MCP）页面 (/mine/mcp)', () => {
  it('默认仅展示当前公司的有效令牌，显示绑定公司与到期时间，隐藏已吊销记录', async () => {
    const wrapper = mount(McpTokensPage, {
      global: { stubs: { 'router-link': { template: '<a><slot /></a>' } } },
    })
    await flushPromises()

    const text = wrapper.text()
    expect(text).toContain('绑定公司')
    expect(text).toContain('到期时间')
    expect(text).toContain('apple workbuddy')
    expect(text).toContain('芥子星辰（杭州）智能科技')
    expect(text).not.toContain('已吊销旧令牌')
    expect(text).not.toContain('中旗工作台助手')
    wrapper.unmount()
  })

  it('切换顶部公司后列表自动联动刷新；支持切换到「全部公司」并开启「显示已吊销」', async () => {
    const wrapper = mount(McpTokensPage, {
      global: { stubs: { 'router-link': { template: '<a><slot /></a>' } } },
    })
    await flushPromises()

    // 切换当前公司到 c2
    currentCompanyIdRef.value = 'c2'
    await flushPromises()
    expect(wrapper.text()).toContain('中旗工作台助手')
    expect(wrapper.text()).toContain('海南中旗网络科技')
    expect(wrapper.text()).not.toContain('apple workbuddy')

    // 切到「全部公司」
    const allTab = wrapper.findAll('button.scope-tab').find((b) => b.text().includes('全部公司'))
    expect(allTab).toBeDefined()
    await allTab!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('apple workbuddy')
    expect(wrapper.text()).toContain('中旗工作台助手')
    expect(wrapper.text()).not.toContain('已吊销旧令牌')

    // 勾选「显示已吊销」
    const checkbox = wrapper.find('.n-checkbox')
    await checkbox.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('已吊销旧令牌')
    wrapper.unmount()
  })

  it('新建令牌弹窗自动过滤掉仅 viewer 角色的公司', async () => {
    const wrapper = mount(McpTokensPage, {
      global: { stubs: { 'router-link': { template: '<a><slot /></a>' } } },
    })
    await flushPromises()

    const vm = wrapper.vm as unknown as {
      companyOptions: { label: string; value: string }[]
    }
    expect(vm.companyOptions.map((o) => o.value)).toEqual(['c1', 'c2'])
    expect(vm.companyOptions.some((o) => o.value === 'c3')).toBe(false)
    wrapper.unmount()
  })
})
