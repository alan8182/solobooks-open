/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { ref } from 'vue'

const mocks = vi.hoisted(() => {
  const fn = () => vi.fn()
  return {
    setPassword: fn(),
    updateProfile: fn(),
    getWechatWebConfig: fn(),
    getWechatWebBindAuthorizeUrl: fn(),
    confirmWechatWebBind: fn(),
    fetchProfile: fn(),
    logout: fn(),
    firmReset: fn(),
    usageReset: fn(),
    todoReset: fn(),
    routerPush: fn(),
    routerReplace: fn(),
    message: { success: fn(), error: fn(), info: fn(), warning: fn() },
    authUser: {
      user_id: 'user-1234567890',
      nickname: '杨会计',
      phone: '13800138000',
      phone_bound: true,
      wechat_bound: false,
      wechat_web_bound: false,
      has_password: true,
      companies: [{ company_id: 'c1', name: '杭州梭罗科技', role: 'owner' }],
      current_company_id: 'c1',
    },
  }
})

vi.mock('vue-router', () => ({
  useRoute: () => ({ query: {}, hash: '' }),
  useRouter: () => ({ push: mocks.routerPush, replace: mocks.routerReplace }),
}))

vi.mock('@/stores/firm', () => ({
  useFirmStore: () => ({ reset: mocks.firmReset }),
}))

vi.mock('@/stores/todoBadge', () => ({
  useTodoBadgeStore: () => ({ reset: mocks.todoReset }),
}))

vi.mock('@/api/firm', () => ({
  getCurrentCompanyBinding: vi.fn().mockResolvedValue({ bound: false, firm: null, binding: null }),
}))

vi.mock('@/api/auth', () => ({
  setPassword: mocks.setPassword,
  updateProfile: mocks.updateProfile,
  getWechatWebConfig: mocks.getWechatWebConfig,
  getWechatWebBindAuthorizeUrl: mocks.getWechatWebBindAuthorizeUrl,
  confirmWechatWebBind: mocks.confirmWechatWebBind,
}))

const authUserRef = ref({
  user_id: 'user-1234567890',
  nickname: '杨会计',
  phone: '13800138000',
  phone_bound: true,
  wechat_bound: false,
  wechat_web_bound: false,
  has_password: true,
  companies: [{ company_id: 'c1', name: '杭州梭罗科技', role: 'owner' }],
  current_company_id: 'c1',
})

vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({
    token: 'test-token',
    get user() {
      return authUserRef.value
    },
    companies: [{ company_id: 'c1', name: '杭州梭罗科技', role: 'owner' }],
    currentCompanyId: 'c1',
    currentRole: 'owner',
    canManageBilling: true,
    fetchProfile: mocks.fetchProfile,
    logout: mocks.logout,
  }),
}))

vi.mock('@/stores/usage', () => ({
  useUsageStore: () => ({
    loading: false,
    summary: ref({
      quota: {
        planCode: 'trial',
        planName: '免费体验版',
        periodType: 'monthly',
        periodStart: '2026-12-01',
        periodEnd: '2026-12-31',
        limitTokens: 100000,
        bonusTokens: 0,
        usedTokens: 25000,
        remainingTokens: 75000,
        tokenBalance: 5000,
      },
      currentMonth: { calls: 3, promptTokens: 1000, completionTokens: 500, totalTokens: 1500 },
      previousMonth: { calls: 1, promptTokens: 500, completionTokens: 200, totalTokens: 700 },
      byScene: [],
      daily: [],
    }),
    ensureLoaded: vi.fn(),
    reset: mocks.usageReset,
  }),
}))

vi.mock('naive-ui', async (importOriginal) => {
  const actual = await importOriginal<typeof import('naive-ui')>()
  return {
    ...actual,
    useMessage: () => mocks.message,
  }
})

import MinePage from '@/pages/mine/index.vue'

function installMatchMedia(wide: boolean, coarse: boolean) {
  Object.defineProperty(window, 'matchMedia', {
    configurable: true,
    writable: true,
    value: vi.fn((query: string) => ({
      matches: query.includes('min-width') ? wide : coarse,
      media: query,
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  })
}

function dispatchWechatMessage(
  payload: unknown,
  options: { origin?: string; source?: unknown } = {},
) {
  const event = new MessageEvent('message', { data: payload })
  Object.defineProperty(event, 'origin', {
    value: options.origin ?? window.location.origin,
    configurable: true,
  })
  Object.defineProperty(event, 'source', {
    value: options.source ?? null,
    configurable: true,
  })
  window.dispatchEvent(event)
}

function findButton(wrapper: VueWrapper, label: string) {
  return wrapper.findAll('button').find((btn) => btn.text().includes(label))
}

async function mountMine(options: {
  wide?: boolean
  coarse?: boolean
  enabled?: boolean
  wechatWebBound?: boolean
} = {}) {
  installMatchMedia(options.wide !== false, options.coarse === true)
  authUserRef.value = {
    ...authUserRef.value,
    wechat_bound: false,
    wechat_web_bound: Boolean(options.wechatWebBound),
  }
  mocks.getWechatWebConfig.mockResolvedValue({ enabled: options.enabled !== false })
  const wrapper = mount(MinePage, {
    global: { stubs: { teleport: true } },
  })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.clearAllMocks()
  mocks.getWechatWebConfig.mockResolvedValue({ enabled: true })
  mocks.getWechatWebBindAuthorizeUrl.mockResolvedValue({
    url: 'https://open.weixin.qq.com/connect/qrconnect?state=bind-1',
  })
  mocks.confirmWechatWebBind.mockResolvedValue({ success: true, wechat_web_bound: true })
  mocks.fetchProfile.mockImplementation(async () => {
    authUserRef.value = { ...authUserRef.value, wechat_web_bound: true }
  })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('个人设置页 (/mine)', () => {
  it('收口为账号与安全轻量页，移除重复的工作台视图与消息提醒入口，只保留一个订阅入口并统一清理退出状态', async () => {
    const wrapper = await mountMine()

    const text = wrapper.text()
    expect(text).not.toContain('显示密度')
    expect(text).not.toContain('团队协作')
    expect(text).not.toContain('工作台视图')
    expect(text).not.toContain('消息提醒')
    expect(text).not.toContain('小程序')
    expect(text).not.toContain('网页扫码')

    const planButtons = wrapper
      .findAll('button')
      .filter((btn) => btn.text().includes('套餐与订阅'))
    expect(planButtons).toHaveLength(1)

    expect(text).toContain('账号与安全')
    expect(text).toContain('凭证制单与复核署名')
    expect(text).toContain('杭州梭罗科技')

    const logoutBtn = findButton(wrapper, '退出当前账号')
    expect(logoutBtn).toBeTruthy()
    await logoutBtn!.trigger('click')
    expect(mocks.logout).toHaveBeenCalledTimes(1)
    expect(mocks.firmReset).toHaveBeenCalledTimes(1)
    expect(mocks.usageReset).toHaveBeenCalledTimes(1)
    expect(mocks.todoReset).toHaveBeenCalledTimes(1)
    expect(mocks.routerPush).toHaveBeenCalledWith('/login')
    wrapper.unmount()
  })

  it('未绑定且桌面端开启微信扫码时显示「绑定微信」，支持弹窗扫码并完成绑定', async () => {
    const wrapper = await mountMine({ wechatWebBound: false, enabled: true, wide: true })

    expect(wrapper.text()).toContain('未绑定')
    const bindBtn = findButton(wrapper, '绑定微信')
    expect(bindBtn).toBeTruthy()

    await bindBtn!.trigger('click')
    await flushPromises()

    expect(mocks.getWechatWebBindAuthorizeUrl).toHaveBeenCalledTimes(1)
    const frame = wrapper.find('iframe.wechat-bind-frame')
    expect(frame.exists()).toBe(true)
    expect(frame.attributes('src')).toBe('https://open.weixin.qq.com/connect/qrconnect?state=bind-1')

    const frameWin = (frame.element as HTMLIFrameElement).contentWindow

    // 1) 非同源消息必须忽略
    dispatchWechatMessage(
      { type: 'solo-wechat-login', status: 'ready' },
      { origin: 'https://evil.example', source: frameWin },
    )
    // 2) 非当前 iframe 来源消息必须忽略
    dispatchWechatMessage(
      { type: 'solo-wechat-login', status: 'ready' },
      { origin: window.location.origin, source: window },
    )
    await flushPromises()
    expect(mocks.confirmWechatWebBind).not.toHaveBeenCalled()

    // 3) 同源且来自当前 iframe 的 ready 消息完成绑定并刷新资料
    dispatchWechatMessage(
      { type: 'solo-wechat-login', status: 'ready' },
      { origin: window.location.origin, source: frameWin },
    )
    await flushPromises()

    expect(mocks.confirmWechatWebBind).toHaveBeenCalledTimes(1)
    expect(mocks.fetchProfile).toHaveBeenCalledTimes(1)
    expect(mocks.message.success).toHaveBeenCalledWith('微信账号已绑定')
    expect(wrapper.text()).toContain('已绑定')
    expect(findButton(wrapper, '绑定微信')).toBeUndefined()
    wrapper.unmount()
  })

  it('弹窗收到 error 消息时清码展示错误并支持重新出码', async () => {
    mocks.getWechatWebBindAuthorizeUrl
      .mockResolvedValueOnce({ url: 'https://open.weixin.qq.com/connect/qrconnect?state=old' })
      .mockResolvedValueOnce({ url: 'https://open.weixin.qq.com/connect/qrconnect?state=new' })

    const wrapper = await mountMine({ wechatWebBound: false, enabled: true, wide: true })
    await findButton(wrapper, '绑定微信')!.trigger('click')
    await flushPromises()

    const frameWin = (wrapper.find('iframe.wechat-bind-frame').element as HTMLIFrameElement)
      .contentWindow
    dispatchWechatMessage(
      { type: 'solo-wechat-login', status: 'error', code: 'wechat_already_bound' },
      { origin: window.location.origin, source: frameWin },
    )
    await flushPromises()

    expect(wrapper.find('iframe.wechat-bind-frame').exists()).toBe(false)
    expect(wrapper.text()).toContain('该微信已绑定其他账号')

    const retryBtn = findButton(wrapper, '重新出码')
    expect(retryBtn).toBeTruthy()
    await retryBtn!.trigger('click')
    await flushPromises()

    expect(mocks.getWechatWebBindAuthorizeUrl).toHaveBeenCalledTimes(2)
    expect(wrapper.find('iframe.wechat-bind-frame').attributes('src')).toBe(
      'https://open.weixin.qq.com/connect/qrconnect?state=new',
    )
    wrapper.unmount()
  })

  it('已绑定状态只展示「已绑定」，不渲染绑定或解绑按钮', async () => {
    const wrapper = await mountMine({ wechatWebBound: true, enabled: true, wide: true })

    expect(wrapper.text()).toContain('已绑定')
    expect(findButton(wrapper, '绑定微信')).toBeUndefined()
    expect(findButton(wrapper, '解绑')).toBeUndefined()
    wrapper.unmount()
  })

  it('后端未开启微信扫码或非桌面端时不展示「绑定微信」按钮', async () => {
    const disabledWrapper = await mountMine({ wechatWebBound: false, enabled: false, wide: true })
    expect(findButton(disabledWrapper, '绑定微信')).toBeUndefined()
    expect(disabledWrapper.text()).toContain('当前环境暂未启用微信扫码登录')
    disabledWrapper.unmount()

    const mobileWrapper = await mountMine({
      wechatWebBound: false,
      enabled: true,
      wide: false,
      coarse: true,
    })
    expect(findButton(mobileWrapper, '绑定微信')).toBeUndefined()
    expect(mobileWrapper.text()).toContain('请在电脑浏览器中完成绑定')
    mobileWrapper.unmount()
  })
})
