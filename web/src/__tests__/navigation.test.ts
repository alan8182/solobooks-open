/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'
import { NAV_ITEMS } from '@/utils/constants'
import { SETTINGS_PATHS } from '@/utils/settingsNav'
import { resolveAuthRedirect } from '@/router/guards'
import { routes } from '@/router'
import router from '@/router'

describe('sidebar navigation structure', () => {
  it('keeps frequent work at the first level and removes the duplicate record action', () => {
    const topLevelPaths = NAV_ITEMS.flatMap((item) => item.path ? [item.path] : [])

    expect(topLevelPaths).toEqual([
      '/',
      '/copilot',
      '/todos',
      '/vouchers',
      '/invoices',
      '/bank',
      '/closing-wizard',
      '/tax-filing',
      '/reports',
      '/mine',
      // 工资薪金不再占顶层独立导航：老板视图由「月度结账（/closing-wizard）」核对确认，
      // 会计视图收敛于「专项核算 -> 薪酬管理」。
      // 项目利润不再占导航位：入口收敛到「经营报表」页的项目利润卡片，
      // 路由 /aggregation/report 保留（卡片跳转与旧链接不受影响）。
      // 小私账不再占顶层独立导航：老板视图下由「资金流水（/bank）」统领公户与私账双 Tab，
      // 会计视图下收敛于「专项核算 -> 老板私账」。
    ])
    expect(topLevelPaths).not.toContain('/ledger')
    expect(topLevelPaths).not.toContain('/mine/salary')
    expect(topLevelPaths).not.toContain('/aggregation/report')
    expect(topLevelPaths).not.toContain('/record/text')
  })

  it('organizes navigation into four workflow groups', () => {
    const groups = Array.from(new Set(NAV_ITEMS.map((item) => item.group)))
    expect(groups).toEqual(['日常', '账务', '周期', '工具'])
  })

  it('groups ledgers and low-frequency tools into secondary menus', () => {
    const ledgers = NAV_ITEMS.find((item) => item.label === '账簿与归档')
    const special = NAV_ITEMS.find((item) => item.label === '专项核算')
    const settings = NAV_ITEMS.find((item) => item.label === '设置')

    expect(ledgers?.children?.map((item) => item.path)).toEqual([
      '/ledger/books',
      '/ledger/book',
      '/reports/archive',
    ])
    expect(special?.children?.map((item) => item.path)).toEqual([
      '/assets',
      '/rd-expenses',
      '/mine/salary',
      '/private-expenses',
      '/aggregation',
      '/tools',
    ])
    // 设置在侧边栏收口为单一入口，全部分组由设置中心（SettingsLayout）承接
    expect(settings?.path).toBe('/mine')
    expect(settings?.children).toBeUndefined()
    expect(SETTINGS_PATHS).toEqual([
      '/mine',
      '/mine/plan',
      '/mine/companies',
      '/mine/members',
      '/mine/audit-share',
      '/mine/notifications',
      '/mine/mcp',
      '/tax-registration',
      '/mine/accounts',
      '/mine/contacts',
      '/mine/opening',
      '/mine/backup',
    ])
    expect(NAV_ITEMS.some((item) => item.label === '财务工具')).toBe(false)
  })

  it('keeps invoice management as a top-level direct navigation item in accounting group', () => {
    const invoiceItem = NAV_ITEMS.find((item) => item.path === '/invoices')
    expect(invoiceItem).toBeDefined()
    expect(invoiceItem?.label).toBe('发票管理')
    expect(invoiceItem?.group).toBe('账务')
    expect(invoiceItem?.children).toBeUndefined()
  })

  it('redirects legacy /invoices/receivables into unified /invoices with tab query preserved', () => {
    const record = router.resolve('/invoices/receivables').matched.find((r) => r.name === 'InvoiceReceivables')
    expect(record?.redirect).toBeTypeOf('function')
    expect((record?.redirect as any)({ query: {} })).toEqual({
      path: '/invoices',
      query: { tab: 'sales' },
    })
    expect((record?.redirect as any)({ query: { tab: 'purchase', month: '2026-11' } })).toEqual({
      path: '/invoices',
      query: { tab: 'purchase', month: '2026-11' },
    })
  })

  it('never exposes a navigation path that does not resolve to a route', () => {
    const paths = NAV_ITEMS.flatMap((item) => [
      item.path,
      ...(item.children?.map((child) => child.path) ?? []),
    ]).filter((path): path is string => Boolean(path))

    paths.forEach((path) => {
      expect(router.resolve(path).matched.length, `导航死链：${path}`).toBeGreaterThan(0)
    })
  })

  it('marks professional bookkeeping routes as accounting-only', () => {
    expect(router.resolve('/vouchers').meta.workspace).toEqual(['accounting'])
    expect(router.resolve('/ledger/book').meta.workspace).toEqual(['accounting'])
    expect(router.resolve('/reports/general-ledger').meta.workspace).toEqual(['accounting'])
    expect(router.resolve('/mine/accounts').meta.workspace).toEqual(['accounting'])
    expect(router.resolve('/rd-expenses').meta.workspace).toEqual(['accounting'])
  })

  it('keeps every non-primary entry reachable from the boss view 更多 menu', () => {
    // 老板视图主航只由 bossGroup 决定；其余入口全部由 Sidebar 收进「更多」
    const primary = NAV_ITEMS.filter(
      (item) => item.bossGroup && ['每月', '每天', '复盘'].includes(item.bossGroup),
    )
    expect(primary.map((item) => item.path)).toEqual([
      '/',
      '/copilot',
      '/todos',
      '/bank',
      '/closing-wizard',
      '/tax-filing',
      '/reports',
    ])

    // 设置中心入口、专项核算、账簿与归档、记账凭证与发票都在「更多」的数据源里
    const secondaryPaths = NAV_ITEMS
      .filter((item) => !item.bossGroup || item.bossGroup === '设置')
      .flatMap((item) => item.path ? [item.path] : (item.children ?? []).map((child) => child.path))
    expect(secondaryPaths).toEqual(expect.arrayContaining([
      '/vouchers',
      '/invoices',
      '/ledger/books',
      '/ledger/book',
      '/reports/archive',
      '/assets',
      '/rd-expenses',
      '/mine/salary',
      '/private-expenses',
      '/aggregation',
      '/mine',
    ]))
    // 设置中心内部全部 12 项均可通过有效路由直达
    for (const path of SETTINGS_PATHS) {
      expect(router.resolve(path).matched.length, `设置中心死链：${path}`).toBeGreaterThan(0)
    }
  })

  it('redirects legacy /ledger to /vouchers and keeps shared boss/accounting routes available in both views', () => {
    const ledgerRecord = router.resolve('/ledger').matched.find((r) => r.name === 'Ledger')
    expect(ledgerRecord?.redirect).toBeTypeOf('function')
    expect((ledgerRecord?.redirect as any)({ query: { month: '2026-07' } })).toEqual({
      path: '/vouchers',
      query: { month: '2026-07' },
    })

    expect(router.resolve('/').meta.workspace).toBeUndefined()
    expect(router.resolve('/invoices').meta.workspace).toBeUndefined()
    expect(router.resolve('/todos').meta.workspace).toBeUndefined()
    expect(router.resolve('/reports').meta.workspace).toBeUndefined()
    expect(router.resolve('/closing-wizard').meta.workspace).toBeUndefined()
    expect(router.resolve('/mine/salary').meta.workspace).toBeUndefined()
    expect(router.resolve('/tax-filing').meta.workspace).toBeUndefined()
    expect(router.resolve('/aggregation/report').meta.workspace).toBeUndefined()
    expect(router.resolve('/bank').meta.workspace).toBeUndefined()
    expect(router.resolve('/private-expenses').meta.workspace).toBeUndefined()
    expect(router.resolve('/mine/audit-share').meta.workspace).toBeUndefined()
    // 备份与归档收进老板「更多」，路由不能再拦成会计专属
    expect(router.resolve('/mine/backup').meta.workspace).toBeUndefined()
    expect(router.resolve('/mine/mcp').meta.workspace).toBeUndefined()
    expect(router.resolve('/mine/notifications').meta.workspace).toBeUndefined()
    expect(router.resolve('/reports/archive').meta.workspace).toBeUndefined()
  })

  it('exposes /bank as 资金流水 in boss view and maintains exactly 7 primary items in boss view (salary folded into closing-wizard)', () => {
    const bankItem = NAV_ITEMS.find((item) => item.path === '/bank')
    expect(bankItem).toBeDefined()
    expect(bankItem?.label).toBe('银行流水')
    expect(bankItem?.bossLabel).toBe('资金流水')
    expect(bankItem?.bossGroup).toBe('每天')

    // 工资薪金已从老板视图顶层菜单移除（操作收敛到月度结账向导），会计端仍在专项核算中
    const salaryBossItem = NAV_ITEMS.find((item) => item.path === '/mine/salary' && (!item.workspace || item.workspace.includes('boss')))
    expect(salaryBossItem).toBeUndefined()

    // 老板视图侧边栏主菜单保持 7 项（极简无负担：每月 2 + 每天 4 + 复盘 1）
    const bossVisibleItems = NAV_ITEMS.filter((item) => !item.workspace || item.workspace.includes('boss'))
    const bossMainItems = bossVisibleItems.filter((item) => item.label !== '设置' && item.bossGroup !== '设置')
    expect(bossMainItems.map((item) => item.path)).toEqual([
      '/',
      '/copilot',
      '/todos',
      '/bank',
      '/closing-wizard',
      '/tax-filing',
      '/reports',
    ])
    expect(bossMainItems).toHaveLength(7)
  })
})

describe('landing page routing', () => {
  it('exposes /landing as a public route alongside login and agreement pages', () => {
    const publicPaths = routes
      .filter((route) => route.meta?.requiresAuth === false)
      .map((route) => route.path)
    expect(publicPaths).toContain('/landing')
    expect(publicPaths).toContain('/free')
    expect(publicPaths).toEqual(expect.arrayContaining(['/landing', '/free', '/login', '/agreement', '/privacy']))
  })

  it('keeps the old landing at /landing-old and 301s the retired /landing-v2 to root', () => {
    const old = routes.find((route) => route.path === '/landing-old')
    expect(old?.name).toBe('LandingOld')
    expect(old?.meta?.requiresAuth).toBe(false)
    expect(routes.some((route) => route.name === 'LandingV2')).toBe(false)
    expect(routes.find((route) => route.path === '/landing-v2')?.redirect).toBe('/')
  })

  it('keeps the workbench root protected while / itself is the public landing', () => {
    // 根路径按登录态分流：/ 本身公开（匿名呈现官网），内层工作台壳仍要求登录
    const root = routes.find((route) => route.path === '/')
    expect(root?.meta?.requiresAuth).toBe(false)
    const workbenchShell = root?.children?.find((route) => route.path === '')
    expect(workbenchShell?.meta?.requiresAuth).toBe(true)
  })
})


describe('auth redirect guard rules', () => {
  const protectedRoute = { path: '/vouchers', meta: { requiresAuth: true } }
  const publicRoute = { path: '/landing', meta: { requiresAuth: false } }

  it('leaves unauthenticated root visits in place so RootSwitch renders the landing inline', () => {
    expect(resolveAuthRedirect({ path: '/', meta: {} }, null)).toBeNull()
  })

  it('directs unauthenticated protected visits to login and preserves deep link redirect', () => {
    expect(resolveAuthRedirect(protectedRoute, null)).toBe('/login')
    expect(resolveAuthRedirect(protectedRoute, '')).toBe('/login')
    expect(
      resolveAuthRedirect(
        { path: '/invoices', fullPath: '/invoices?tab=1', meta: { requiresAuth: true } },
        null,
      ),
    ).toBe('/login?redirect=%2Finvoices%3Ftab%3D1')
  })

  it('lets authenticated users past protected routes and honors safe redirect on /login', () => {
    expect(resolveAuthRedirect(protectedRoute, 'token')).toBeNull()
    expect(resolveAuthRedirect({ path: '/login', meta: {} }, 'token')).toBe('/')
    expect(
      resolveAuthRedirect({ path: '/login', query: { redirect: '/invoices' }, meta: {} }, 'token'),
    ).toBe('/invoices')
    expect(
      resolveAuthRedirect({ path: '/login', query: { redirect: '//evil.com' }, meta: {} }, 'token'),
    ).toBe('/')
  })

  it('leaves public routes alone in both states', () => {
    expect(resolveAuthRedirect(publicRoute, null)).toBeNull()
    expect(resolveAuthRedirect(publicRoute, 'token')).toBeNull()
  })

  it('lets the login page handle wechat callback states even when a local token exists', () => {
    // 微信整页回退会带 wechat_pending 落回 /login：本机若残留旧登录态，
    // 守卫不能把用户直接送回工作台，否则 pending cookie 对应的绑定流程会被吞掉。
    expect(
      resolveAuthRedirect(
        { path: '/login', query: { wechat_pending: '1', redirect: '/bank' }, meta: {} },
        'token',
      ),
    ).toBeNull()
    expect(
      resolveAuthRedirect({ path: '/login', query: { wechat_error: 'state_invalid' }, meta: {} }, 'token'),
    ).toBeNull()
    // 不带微信状态参数时仍按原规则回跳
    expect(
      resolveAuthRedirect({ path: '/login', query: { redirect: '/bank' }, meta: {} }, 'token'),
    ).toBe('/bank')
  })

  it('exposes the wechat web callback as a top-level public route', () => {
    // 主路径必须与后端 config.WECHAT_WEB_FRONTEND_CALLBACK_PATH 一致
    const callback = routes.find((route) => route.path === '/wechat-login-callback')
    expect(callback?.meta?.requiresAuth).toBe(false)
    expect(callback?.alias).toContain('/auth/wechat/callback')
    // 必须挂在顶层：不能被 AppLayout 的 :pathMatch(.*)* 当成 404
    expect(router.resolve('/wechat-login-callback').name).toBe('WechatWebCallback')
    expect(router.resolve('/auth/wechat/callback').name).toBe('WechatWebCallback')
  })
})

describe('wide table and report container responsive width rules', () => {
  it('ensures report-container is expanded beyond the legacy 920px bottleneck', async () => {
    // ponytail: ensures multi-column financial tables have sufficient breathing room (1200px+).
    // 宽度真值在 variables.css 的 --page-width 三档变量里（layout.css 注释有分档说明），
    // reports.css 只引用变量，所以这里同时断言变量定义与引用，防止任何一侧被改丢。
    const fs = await import('node:fs')
    const path = await import('node:path')
    const variablesCss = fs.readFileSync(
      path.resolve(__dirname, '../assets/styles/variables.css'),
      'utf-8',
    )
    const reportsCss = fs.readFileSync(
      path.resolve(__dirname, '../assets/styles/reports.css'),
      'utf-8',
    )
    const closingWizardCss = fs.readFileSync(
      path.resolve(__dirname, '../assets/styles/closing_wizard.css'),
      'utf-8',
    )

    expect(variablesCss).toContain('--page-width: 1240px;')
    expect(reportsCss).toContain('max-width: var(--page-width);')
    expect(reportsCss).not.toMatch(/\.report-container\s*\{\s*max-width:\s*920px;/)
    expect(closingWizardCss).toContain('.closing-wizard--wide')
    expect(closingWizardCss).toContain('max-width: 1240px;')
  })
})
