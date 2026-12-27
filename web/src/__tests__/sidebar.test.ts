/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'
import { nextTick } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import { createPinia, setActivePinia } from 'pinia'
import Sidebar from '@/pages/layout/Sidebar.vue'
import { useTodoBadgeStore } from '@/stores/todoBadge'
import { useWorkspaceViewStore } from '@/stores/workspaceView'
import { summarizeTodoCounts } from '@/utils/todoAction'
import type { WorkspaceView } from '@/utils/workspace'

function makeRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: { template: '<div />' } },
      { path: '/todos', component: { template: '<div />' } },
      { path: '/invoices', component: { template: '<div />' } },
      { path: '/vouchers', component: { template: '<div />' } },
      { path: '/ledger/books', component: { template: '<div />' } },
      { path: '/ledger/book', component: { template: '<div />' } },
      { path: '/assets', component: { template: '<div />' } },
      { path: '/rd-expenses', component: { template: '<div />' } },
      { path: '/mine', component: { template: '<div />' } },
      { path: '/mine/accounts', component: { template: '<div />' } },
      { path: '/mine/salary', component: { template: '<div />' } },
      { path: '/tools', component: { template: '<div />' } },
    ],
  })
}

async function mountSidebar(options: { mode?: WorkspaceView; path?: string; collapsed?: boolean } = {}) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const viewStore = useWorkspaceViewStore()
  viewStore.setMode(options.mode ?? 'accounting')

  const router = makeRouter()
  router.push(options.path ?? '/')
  await router.isReady()
  const wrapper = mount(Sidebar, {
    props: { collapsed: options.collapsed ?? false },
    global: { plugins: [router, pinia] },
  })
  return { wrapper, router, viewStore }
}

function navButton(wrapper: Awaited<ReturnType<typeof mountSidebar>>['wrapper'], label: string) {
  return wrapper.findAll('button.nav-item').find((button) => button.text().includes(label))
}

describe('sidebar accordion behavior', () => {
  it('keeps only one secondary menu expanded at a time', async () => {
    const { wrapper } = await mountSidebar()

    await navButton(wrapper, '账簿与归档')!.trigger('click')
    expect(wrapper.text()).toContain('会计账簿')
    expect(wrapper.text()).toContain('电子账簿')

    await navButton(wrapper, '专项核算')!.trigger('click')
    expect(wrapper.text()).not.toContain('电子账簿')
    expect(wrapper.text()).toContain('长期资产')
    expect(wrapper.text()).toContain('研发费用')
  })

  it('auto-expands the parent that owns the current route', async () => {
    const { wrapper } = await mountSidebar({ path: '/ledger/book' })

    expect(wrapper.text()).toContain('会计账簿')
    expect(wrapper.text()).toContain('电子账簿')
  })

  it('renders vouchers and invoice management as direct top-level links in accounting view', async () => {
    const { wrapper } = await mountSidebar()

    expect(navButton(wrapper, '记账凭证')?.exists()).toBe(true)
    expect(navButton(wrapper, '发票管理')?.exists()).toBe(true)
    expect(navButton(wrapper, '经营账本')).toBeUndefined()
  })

  it('opens the settings flyout on click and closes it when clicking elsewhere', async () => {
    // 左下角图标只在老板视图存在；会计视图把设置放回导航了
    const { wrapper } = await mountSidebar({ mode: 'boss' })

    const anchor = () => wrapper.find('.settings-anchor')
    // 悬停不应再自动展开（触屏/误触会闪），只有点击才开
    await wrapper.find('button.settings-btn').trigger('click')
    expect(anchor().classes()).toContain('open')

    // 点侧边栏以外的地方收起；锚点 ref 未绑定的话这里会失败
    document.body.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    await nextTick()
    expect(anchor().classes()).not.toContain('open')

    // Esc 同样能关，且展开态要透出给读屏（aria-expanded）
    await wrapper.find('button.settings-btn').trigger('click')
    await nextTick()
    expect(wrapper.find('button.settings-btn').attributes('aria-expanded')).toBe('true')
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await nextTick()
    expect(anchor().classes()).not.toContain('open')
    expect(wrapper.find('button.settings-btn').attributes('aria-expanded')).toBe('false')
  })

  it('lays the more flyout out as one column per group', async () => {
    const { wrapper } = await mountSidebar({ mode: 'boss' })

    const flyout = wrapper.find('.settings-flyout')
    const columns = flyout.findAll('.settings-column')
    // 一组一列：设置列收口为「设置中心 + 税费种认定 + 消息提醒」3 项快捷入口
    expect(columns.map((column) => column.find('.subnav-title').text())).toEqual([
      '账务', '账簿与归档', '专项核算', '设置',
    ])
    expect(columns.map((column) => column.findAll('button.subnav-item').length)).toEqual([2, 3, 6, 3])
    expect(flyout.findAll('button.subnav-item')).toHaveLength(14)
    expect(wrapper.findAll('.settings-column + .settings-column')).toHaveLength(3)
  })

  it('does not render the desktop collapse control inside the mobile drawer', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    const router = makeRouter()
    router.push('/')
    await router.isReady()
    const wrapper = mount(Sidebar, {
      props: { collapsed: false, mobile: true },
      global: { plugins: [router, pinia] },
    })

    expect(wrapper.find('.toggle-btn').exists()).toBe(false)
    expect(wrapper.classes()).toContain('mobile')
    // 移动端抽屉没有左下角图标位，设置等入口统一收进「更多」分组
    expect(navButton(wrapper, '更多')).toBeDefined()
  })
})

describe('sidebar workspace filtering', () => {
  it('keeps only the boss workflow in the boss view and prioritizes closing & tax filing at top', async () => {
    const { wrapper } = await mountSidebar({ mode: 'boss' })

    expect(wrapper.text()).toContain('工作台')
    expect(wrapper.text()).toContain('AI 财务官')
    expect(wrapper.text()).toContain('待办')
    expect(wrapper.text()).toContain('资金流水')
    expect(wrapper.text()).toContain('月度结账')
    // 工资薪金不占老板主航，收在左下角「更多」里
    const navLabels = wrapper.findAll('button.nav-item').map((button) => button.text())
    expect(navLabels.some((label) => label.includes('工资薪金'))).toBe(false)
    expect(wrapper.text()).toContain('报税')
    expect(wrapper.text()).toContain('经营')
    expect(wrapper.text()).toContain('每天')
    expect(wrapper.text()).toContain('每月')
    expect(wrapper.text()).toContain('复盘')
    // 项目利润收进「经营报表」页卡片，不再占导航位
    expect(wrapper.text()).not.toContain('项目利润')
    // 每月 2（月度结账、报税）+ 每天 4（工作台、AI 财务官、待办、资金流水）+ 复盘 1
    const navItems = wrapper.findAll('button.nav-item')
    expect(navItems).toHaveLength(7)

    // 核心断言：首组为「每月」，首项为「月度结账」，次项为「报税」
    const groupLabels = wrapper.findAll('.group-label').map((el) => el.text())
    expect(groupLabels[0]).toBe('每月')
    expect(navItems[0].text()).toContain('月度结账')
    expect(navItems[1].text()).toContain('报税')

    // 视觉特权断言：月度结账拥有 hero 样式类及状态徽标
    expect(navItems[0].classes()).toContain('nav-item--hero')
    expect(navItems[0].find('.closing-badge').exists()).toBe(true)

    // 专业入口不占主航，全部收在左下角「更多」
    expect(navLabels.some((label) => label.includes('记账凭证'))).toBe(false)
    expect(navLabels.some((label) => label.includes('发票管理'))).toBe(false)
    expect(navLabels.some((label) => label.includes('账簿与归档'))).toBe(false)
    expect(navLabels.some((label) => label.includes('专项核算'))).toBe(false)
  })

  it('renders status dot on closing wizard item when sidebar is collapsed', async () => {
    const { wrapper } = await mountSidebar({ collapsed: true, mode: 'boss' })
    const heroItem = wrapper.find('.nav-item--hero')
    expect(heroItem.exists()).toBe(true)
    expect(heroItem.find('.closing-dot').exists()).toBe(true)
    expect(heroItem.find('.closing-badge').exists()).toBe(false)
  })

  it('moves settings into the bottom-left icon with a flyout in the boss view', async () => {
    const { wrapper } = await mountSidebar({ mode: 'boss' })

    // 导航列表里不再有设置组
    expect(navButton(wrapper, '设置')).toBeUndefined()
    expect(wrapper.find('.settings-btn').exists()).toBe(true)

    // 点击左下角图标弹出「更多」：设置列收口为设置中心与高频快捷入口
    await wrapper.find('.settings-btn').trigger('click')
    expect(wrapper.text()).not.toContain('公司信息')
    expect(wrapper.text()).toContain('设置中心')
    expect(wrapper.text()).toContain('税费种认定')
    expect(wrapper.text()).toContain('消息提醒')
    expect(wrapper.text()).toContain('工资薪金')
    expect(wrapper.text()).toContain('记账凭证')
    expect(wrapper.text()).not.toContain('经营账本')

    // 未合并的旧入口不应出现
    expect(wrapper.text()).not.toContain('旧账导入')
    expect(wrapper.text()).not.toContain('审计日志')
  })

  it('exposes the full menu through 更多 in the mobile boss drawer', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    useWorkspaceViewStore().setMode('boss')
    const router = makeRouter()
    router.push('/')
    await router.isReady()
    const wrapper = mount(Sidebar, {
      props: { collapsed: false, mobile: true },
      global: { plugins: [router, pinia] },
    })

    await navButton(wrapper, '更多')!.trigger('click')
    expect(wrapper.text()).toContain('设置中心')
    expect(wrapper.text()).toContain('税费种认定')
    expect(wrapper.text()).toContain('工资薪金')
    expect(wrapper.text()).toContain('记账凭证')
    expect(wrapper.text()).not.toContain('经营账本')
  })

  it('shows professional bookkeeping menus in the accounting view', async () => {
    const { wrapper } = await mountSidebar({ mode: 'accounting' })

    expect(wrapper.text()).toContain('日常')
    expect(wrapper.text()).toContain('周期')
    expect(wrapper.text()).toContain('记账凭证')
    expect(wrapper.text()).toContain('账簿与归档')
    expect(wrapper.text()).not.toContain('经营账本')

    await navButton(wrapper, '专项核算')!.trigger('click')
    expect(wrapper.text()).toContain('研发费用')
    expect(wrapper.text()).toContain('归集与分摊')
    // 项目利润收进「经营报表」页卡片，导航（含专项核算子项）里不再出现
    expect(navButton(wrapper, '项目利润')).toBeUndefined()
  })

  it('puts settings back into the accounting nav as a single entry and highlights across settings routes', async () => {
    const { wrapper, router } = await mountSidebar({ mode: 'accounting', path: '/mine/accounts' })

    const settingsBtn = navButton(wrapper, '设置')
    expect(settingsBtn).toBeDefined()
    expect(settingsBtn?.classes()).toContain('active')

    await settingsBtn!.trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/mine')

    // 已有导航入口，左下角图标不再重复
    expect(wrapper.find('.settings-btn').exists()).toBe(false)
  })
})

describe('sidebar todo badge', () => {
  it('hides the badge when there are no pending todos', async () => {
    const { wrapper } = await mountSidebar({ mode: 'boss' })
    const store = useTodoBadgeStore()
    store.pendingCount = 0
    store.highCount = 0
    await nextTick()

    const todoBtn = navButton(wrapper, '待办')!
    expect(todoBtn.find('.todo-badge').exists()).toBe(false)
    expect(todoBtn.find('.todo-dot').exists()).toBe(false)
  })

  it('renders a neutral pill for normal pending todos and caps display at 99+', async () => {
    const { wrapper } = await mountSidebar({ mode: 'boss' })
    const store = useTodoBadgeStore()
    store.pendingCount = 7
    store.highCount = 0
    await nextTick()

    const todoBtn = navButton(wrapper, '待办')!
    const badge = todoBtn.find('.todo-badge')
    expect(badge.exists()).toBe(true)
    expect(badge.classes()).toContain('neutral')
    expect(badge.text()).toBe('7')
    expect(todoBtn.attributes('title')).toBe('共 7 项待办')

    store.pendingCount = 128
    await nextTick()
    expect(todoBtn.find('.todo-badge').text()).toBe('99+')
  })

  it('switches to warning style when high-priority todos exist', async () => {
    const { wrapper } = await mountSidebar({ mode: 'boss' })
    const store = useTodoBadgeStore()
    store.pendingCount = 5
    store.highCount = 2
    await nextTick()

    const todoBtn = navButton(wrapper, '待办')!
    const badge = todoBtn.find('.todo-badge')
    expect(badge.classes()).toContain('warning')
    expect(badge.text()).toBe('5')
    expect(todoBtn.attributes('title')).toContain('其中 2 项需优先处理')
  })

  it('renders a status dot instead of a pill when the sidebar is collapsed', async () => {
    const { wrapper } = await mountSidebar({ collapsed: true, mode: 'boss' })
    const store = useTodoBadgeStore()
    store.pendingCount = 3
    store.highCount = 1
    await nextTick()

    const todoBtn = wrapper
      .findAll('button.nav-item')
      .find((btn) => (btn.attributes('title') || '').includes('待办'))!
    expect(todoBtn.find('.todo-badge').exists()).toBe(false)
    const dot = todoBtn.find('.todo-dot')
    expect(dot.exists()).toBe(true)
    expect(dot.classes()).toContain('warning')
  })

  it('keeps syncFromTodos aligned with summarizeTodoCounts', async () => {
    await mountSidebar({ mode: 'boss' })
    const store = useTodoBadgeStore()
    const items = [
      { done: false, dismissed: false, priority: 'high' as const },
      { done: false, dismissed: false, priority: 'medium' as const },
      { done: true, dismissed: false, priority: 'high' as const },
      { done: false, dismissed: true, priority: 'high' as const },
    ]
    store.syncFromTodos(items)
    const counts = summarizeTodoCounts(items)
    expect(store.pendingCount).toBe(counts.pendingCount)
    expect(store.highCount).toBe(counts.highCount)
    expect(store.pendingCount).toBe(2)
    expect(store.highCount).toBe(1)
  })
})
