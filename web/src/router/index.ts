/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { createRouter, createWebHistory } from 'vue-router'
import type { RouteRecordRaw } from 'vue-router'
import { resolveAuthRedirect } from './guards'
import { installSeo } from './seo'
import { lazyShell } from '@/pages/layout/lazyShell'
import { captureAttributionFromQuery } from '@/utils/attribution'

export const routes: RouteRecordRaw[] = [
  {
    // 官网首页（「点一点、问一问」驻场 AI 财务官叙事），匿名根路径同屏渲染。
    path: '/landing',
    name: 'Landing',
    component: () => import('@/pages/landing/index.vue'),
    meta: { requiresAuth: false },
  },
  {
    // 旧版官网首页保留可访问，不再作为对外主入口；内容与首页重复，SEO noindex。
    path: '/landing-old',
    name: 'LandingOld',
    component: () => import('@/pages/landing/legacy.vue'),
    meta: { requiresAuth: false },
  },
  {
    // 旧对比验收地址：v2 已转正为官网首页，外链与书签统一 301 到根路径。
    path: '/landing-v2',
    redirect: '/',
  },
  {
    // 免费财务软件专题页：承接「免费财务软件 / 自托管 / 一人公司」搜索意图（SEO/GEO P0）
    path: '/free',
    name: 'FreeSoftware',
    component: () => import('@/pages/free/index.vue'),
    meta: { requiresAuth: false },
  },
  {
    // 财税机构合作专页：承接精品财税工作室「经营代账升级 + 一页纸月报交付」分流入口
    path: '/for-firms',
    name: 'ForFirms',
    component: () => import('@/pages/for-firms/index.vue'),
    meta: { requiresAuth: false },
  },
  {
    path: '/login',
    name: 'Login',
    component: () => import('@/pages/auth/login.vue'),
    meta: { requiresAuth: false },
  },
  {
    path: '/invite/:token',
    name: 'AcceptInvite',
    component: () => import('@/pages/auth/invite.vue'),
    meta: { requiresAuth: false },
  },
  {
    // 微信开放平台网站应用回调中转页：后端 callback 校验 state 后 302 到这里
    //（URL 只有 status=ready，ticket 在 HttpOnly cookie 里）。
    // 路径必须与后端 config.WECHAT_WEB_FRONTEND_CALLBACK_PATH 保持一致；
    // /auth/wechat/callback 保留为别名，方便调试与旧链接。
    // 必须是顶层公开路由：AppLayout 的 :pathMatch(.*)* 会把它吞成 404，
    // 且回调到达时用户尚未登录，不能触发登录重定向。
    path: '/wechat-login-callback',
    alias: ['/auth/wechat/callback'],
    name: 'WechatWebCallback',
    component: () => import('@/pages/auth/wechat-callback.vue'),
    meta: { requiresAuth: false },
  },
  {
    // 协议类公开页面：登录页与备案信息均可直达
    path: '/agreement',
    name: 'Agreement',
    component: () => import('@/pages/agreement/service.vue'),
    meta: { requiresAuth: false },
  },
  {
    path: '/privacy',
    name: 'Privacy',
    component: () => import('@/pages/agreement/privacy.vue'),
    meta: { requiresAuth: false },
  },
  {
    // AI 连接中心文档仅维护在官网（https://solobooks.cn/ai-connect）；
    // 开源库不含该页面源码，访问此路由时新窗口打开官网版后回到首页
    path: '/ai-connect',
    alias: ['/docs/mcp-skills'],
    name: 'McpSkillsGuide',
    beforeEnter: () => {
      window.open('https://solobooks.cn/ai-connect', '_blank', 'noopener')
      return '/'
    },
    redirect: '/',
  },
  {
    // Solo Audit Share 协审链接：CPA 免注册只读体检视图（独立布局，不进 AppLayout）
    path: '/share/:token',
    name: 'AuditShareView',
    component: () => import('@/pages/share/index.vue'),
    meta: { requiresAuth: false },
  },
  {
    // AI 账本体检器（免登录报表体检与 30 秒极速自测）
    path: '/audit-scan',
    alias: ['/health-scan'],
    name: 'AuditScan',
    component: () => import('@/pages/audit-scan/index.vue'),
    meta: { requiresAuth: false },
  },
  {
    // 独立窄窗待确认页：供 WorkBuddy 等 MCP 客户端内置浏览器同窗确认草稿（无侧边栏）
    path: '/pending-actions',
    name: 'PendingActions',
    component: () => import('@/pages/pending-actions/index.vue'),
    meta: { requiresAuth: true },
  },
  {
    // 财税机构工作台（面向合作财税工作室与主办会计；独立自记账老板完全无感）
    path: '/firm',
    name: 'FirmWorkbench',
    component: () => import('@/pages/firm/index.vue'),
    meta: { requiresAuth: true },
  },
  {
    // 老板一次性认领机构代建账套（公开预览，登录后认领接管所有权）
    path: '/firm/claim/:token',
    name: 'FirmClientClaim',
    component: () => import('@/pages/firm/claim.vue'),
    meta: { requiresAuth: false },
  },
  {
    // 会计通过主管分享的团队邀请链接自助加入财税机构
    path: '/firm/join/:token',
    name: 'FirmMemberJoin',
    component: () => import('@/pages/firm/join.vue'),
    meta: { requiresAuth: false },
  },
  {
    // 根路径按登录态分流：未登录在 / 直接呈现官网落地页（对外官网地址即根域名），
    // 已登录透传给 AppLayout 工作台。/landing 保留为兼容旧链接的公开路由。
    // 注意：AppLayout 下沉一级后所有业务子路径不变（仍是 /reports 等绝对路径）。
    path: '/',
    component: () => import('@/pages/layout/RootSwitch.vue'),
    meta: { requiresAuth: false },
    children: [
      {
        path: '',
        // 过一层 lazyShell：Vue Router 会解析匹配链上的懒加载组件，直接挂 AppLayout
        // 会让匿名访客打开官网也下载工作台（详见 pages/layout/lazyShell.ts）。
        component: lazyShell(() => import('@/pages/layout/AppLayout.vue')),
        meta: { requiresAuth: true },
        children: [
      {
        path: '',
        name: 'Home',
        // Home 同样挂在 `/` 的匹配链上，且静态引入了一堆业务模块，必须一起过壳。
        component: lazyShell(() => import('@/pages/home/index.vue')),
      },
      {
        // 上手引导总页：首页清单就绪后折叠，想再看只能从这里进。
        // 不加 meta.workspace——老板与会计两个视图都要能进。
        path: 'guide',
        name: 'Guide',
        component: () => import('@/pages/guide/index.vue'),
      },
      {
        // 图文操作指引独立页（个税代扣代缴等长文）。
        // 短指引不占路由，走页面内的 GuideTrigger 抽屉。
        path: 'guides/:id',
        name: 'GuideDetail',
        component: () => import('@/pages/guides/detail.vue'),
      },
      // ponytail: 经营账本已与记账凭证合并至 /vouchers（按科目分录展平展示），旧路径保留重定向
      {
        path: 'ledger',
        name: 'Ledger',
        redirect: (to) => ({ path: '/vouchers', query: to.query }),
      },
      {
        path: 'ledger/:id',
        name: 'LedgerDetail',
        component: () => import('@/pages/ledger/detail.vue'),
      },
      {
        // 电子账簿：封面 → 目录 → 科目余额表 → 明细账，连续排版后 window.print()
        path: 'ledger/book',
        name: 'LedgerBook',
        meta: { workspace: ['accounting'] },
        component: () => import('@/pages/ledger/book.vue'),
      },
      {
        // 账簿工作台：五本账共用一个 path，靠 ?book= 切换内容。
        // 不用子路由是因为 KeepAlive 按路由 name 缓存，子路由会让五本账各占一个缓存壳、
        // 页内标签也建不出来；单 path 单 name 才能让「会计账簿」始终是一个标签。
        path: 'ledger/books',
        name: 'LedgerBooks',
        meta: { workspace: ['accounting'] },
        component: () => import('@/pages/ledger/books.vue'),
      },
      {
        // 发票管理：整合发票台账、销项待开票与进项待收票三视角（?tab=ledger|sales|purchase）
        path: 'invoices',
        name: 'InvoiceLedger',
        component: () => import('@/pages/invoice/ledger.vue'),
      },
      {
        // 旧发票工作台路径已并入 /invoices，保留重定向与 tab 参数透传
        path: 'invoices/receivables',
        name: 'InvoiceReceivables',
        redirect: (to) => ({
          path: '/invoices',
          query: {
            ...to.query,
            tab: to.query.tab === 'purchase' ? 'purchase' : 'sales',
          },
        }),
      },
      // ponytail: consolidated scattered manual recording pages into the unified AI Agent workspace
      {
        path: 'record/text',
        name: 'RecordText',
        redirect: '/copilot',
      },
      {
        path: 'record/receipt',
        name: 'RecordReceipt',
        redirect: '/copilot?mode=receipt',
      },
      {
        path: 'record/batch',
        name: 'RecordBatch',
        redirect: '/copilot',
      },
      // ponytail: consolidated invoice import into unified invoice ledger (/invoices?import=true)
      {
        path: 'record/invoice-import',
        name: 'InvoiceImport',
        redirect: '/invoices?import=true',
      },
      {
        path: 'reports',
        name: 'Reports',
        component: () => import('@/pages/report/index.vue'),
      },
      {
        path: 'rd-expenses',
        name: 'RdExpenses',
        meta: { workspace: ['accounting'] },
        component: () => import('@/pages/rd/index.vue'),
      },
      {
        path: 'reports/health',
        name: 'HealthScore',
        component: () => import('@/pages/report/health.vue'),
      },
      // ponytail: 增值税与企业所得税申报辅助已全面并入统一税务申报工作台（/tax-filing）。
      // 旧地址保留为重定向并带上 card 参数，确保历史书签、报表中心深链与外部调用不失效。
      {
        path: 'reports/vat',
        name: 'VatAssist',
        meta: { workspace: ['accounting'] },
        redirect: (to) => ({ path: '/tax-filing', query: { ...to.query, card: 'vat' } }),
      },
      {
        path: 'reports/cit',
        name: 'CitAssist',
        meta: { workspace: ['accounting'] },
        redirect: (to) => ({ path: '/tax-filing', query: { ...to.query, card: 'cit' } }),
      },
      {
        path: 'reports/archive',
        name: 'ArchiveChecklist',
        component: () => import('@/pages/report/archive.vue'),
      },
      // 这五本账已并入账簿工作台（/ledger/books?book=...）。旧地址保留为重定向，
      // 首页快捷入口、资产负债表下钻、报表中心 chip 的链接都不必逐个改。
      // meta.workspace 要留在重定向记录上：router.resolve() 不执行 redirect，
      // 少了它任何按 meta 判断「老板视图该不该看到」的地方都会漏判。
      {
        path: 'reports/general-ledger',
        name: 'GeneralLedger',
        meta: { workspace: ['accounting'] },
        redirect: (to) => ({ path: '/ledger/books', query: { ...to.query, book: 'general-ledger' } }),
      },
      {
        path: 'reports/sub-ledger',
        name: 'SubLedger',
        meta: { workspace: ['accounting'] },
        redirect: (to) => ({ path: '/ledger/books', query: { ...to.query, book: 'sub-ledger' } }),
      },
      {
        path: 'reports/chronological',
        name: 'ChronologicalLedger',
        meta: { workspace: ['accounting'] },
        redirect: (to) => ({ path: '/ledger/books', query: { ...to.query, book: 'chronological' } }),
      },
      {
        path: 'reports/multi-column',
        name: 'MultiColumnLedger',
        meta: { workspace: ['accounting'] },
        redirect: (to) => ({ path: '/ledger/books', query: { ...to.query, book: 'multi-column' } }),
      },
      {
        path: 'reports/equity-changes',
        name: 'EquityChanges',
        meta: { workspace: ['accounting'] },
        component: () => import('@/pages/report/equity-changes.vue'),
      },
      {
        path: 'reports/ar-aging',
        name: 'ArAging',
        component: () => import('@/pages/report/ar-aging.vue'),
      },
      {
        // 核算项目余额表：支持往来单位 / 部门 / 项目 / 职员四维度，已并入账簿工作台「辅助账」
        path: 'reports/partner-balances',
        name: 'PartnerBalances',
        meta: { workspace: ['accounting'] },
        redirect: (to) => ({ path: '/ledger/books', query: { ...to.query, book: 'partner-balances' } }),
      },
      {
        path: 'reports/auxiliary-sub-ledger',
        name: 'AuxiliarySubLedger',
        meta: { workspace: ['accounting'] },
        redirect: (to) => ({ path: '/ledger/books', query: { ...to.query, book: 'auxiliary-sub-ledger' } }),
      },
      {
        path: 'reports/auxiliary-combination',
        name: 'AuxiliaryCombination',
        meta: { workspace: ['accounting'] },
        redirect: (to) => ({ path: '/ledger/books', query: { ...to.query, book: 'auxiliary-combination' } }),
      },
      {
        // 垫付台账：按付款方归集老板/员工替公司垫的钱与未报余额
        path: 'reports/advance-balances',
        name: 'AdvanceBalances',
        component: () => import('@/pages/report/advance-balances.vue'),
      },
      {
        path: 'reports/ap-aging',
        name: 'ApAging',
        component: () => import('@/pages/report/ap-aging.vue'),
      },
      {
        path: 'reports/comparison',
        name: 'Comparison',
        component: () => import('@/pages/report/comparison.vue'),
      },
      {
        path: 'reports/balance-sheet',
        name: 'BalanceSheet',
        component: () => import('@/pages/report/balance-sheet.vue'),
      },
      {
        path: 'reports/income-statement',
        name: 'IncomeStatement',
        component: () => import('@/pages/report/income-statement.vue'),
      },
      {
        path: 'reports/cash-flow',
        name: 'CashFlow',
        component: () => import('@/pages/report/cash-flow.vue'),
      },
      {
        path: 'vouchers',
        name: 'Vouchers',
        meta: { workspace: ['accounting'] },
        component: () => import('@/pages/voucher/index.vue'),
      },
      {
        // 凭证连续打印：按期间或勾选 id 生成打印视图，每张凭证一页
        path: 'vouchers/print',
        name: 'VoucherPrint',
        meta: { workspace: ['accounting'] },
        component: () => import('@/pages/voucher/print.vue'),
      },
      {
        // 凭证册装订：按月封面+连续凭证+原件目录，签发定版（Phase 2 单据整理）
        path: 'vouchers/book',
        name: 'VoucherBook',
        meta: { workspace: ['accounting'] },
        component: () => import('@/pages/voucher/book.vue'),
      },
      {
        path: 'vouchers/:id',
        name: 'VoucherDetail',
        meta: { workspace: ['accounting'] },
        component: () => import('@/pages/voucher/detail.vue'),
      },
      {
        path: 'assets',
        name: 'Assets',
        component: () => import('@/pages/asset/index.vue'),
      },
      {
        path: 'assets/create',
        name: 'AssetCreate',
        component: () => import('@/pages/asset/create.vue'),
      },
      {
        path: 'assets/:id',
        name: 'AssetDetail',
        component: () => import('@/pages/asset/detail.vue'),
      },
      // ponytail: consolidated intangible assets into unified long-term assets page (/assets?tab=intangible)
      {
        path: 'intangibles',
        name: 'Intangibles',
        redirect: (to) => ({ path: '/assets', query: { tab: 'intangible', ...to.query } }),
      },
      {
        path: 'intangibles/create',
        name: 'IntangibleCreate',
        component: () => import('@/pages/intangible/create.vue'),
      },
      {
        path: 'intangibles/:id',
        name: 'IntangibleDetail',
        component: () => import('@/pages/intangible/detail.vue'),
      },
      {
        path: 'todos',
        name: 'Todos',
        component: () => import('@/pages/todo/index.vue'),
      },
      {
        path: 'copilot',
        name: 'Copilot',
        component: () => import('@/pages/copilot/index.vue'),
      },
      {
        path: 'tax-filing',
        name: 'TaxFiling',
        component: () => import('@/pages/tax-filing/index.vue'),
      },
      {
        // 设置中心统一嵌套布局（无路径壳路由，所有历史 URL 与深链 100% 保持不变）
        path: '',
        component: () => import('@/pages/mine/SettingsLayout.vue'),
        children: [
          {
            // 税费种认定：把电子税务局的认定表搬进系统，征期日历按它生成
            path: 'tax-registration',
            name: 'TaxRegistration',
            component: () => import('@/pages/tax-registration/index.vue'),
          },
          {
            path: 'mine',
            name: 'Mine',
            component: () => import('@/pages/mine/index.vue'),
          },
          {
            path: 'mine/plan',
            name: 'PlanSubscription',
            component: () => import('@/pages/mine/plan.vue'),
          },
          {
            path: 'mine/companies',
            name: 'Companies',
            component: () => import('@/pages/mine/companies.vue'),
          },
          {
            path: 'mine/members',
            name: 'CompanyMembers',
            component: () => import('@/pages/mine/members.vue'),
          },
          {
            path: 'mine/accounts',
            name: 'Accounts',
            meta: { workspace: ['accounting'] },
            component: () => import('@/pages/mine/accounts.vue'),
          },
          {
            path: 'mine/opening',
            name: 'Opening',
            meta: { workspace: ['accounting'] },
            component: () => import('@/pages/mine/opening.vue'),
          },
          {
            // 辅助核算档案（P0 WP2 + 职员扩展）：往来单位 / 部门 / 项目 / 职员
            path: 'mine/contacts',
            name: 'AuxiliaryContacts',
            meta: { workspace: ['accounting'] },
            component: () => import('@/pages/mine/contacts.vue'),
          },
          {
            // 备份与归档（P0 WP5）：导出归档与查审计日志老板也要用，不再限会计视图
            path: 'mine/backup',
            name: 'BackupArchive',
            component: () => import('@/pages/mine/backup.vue'),
          },
          {
            // 专家协审（Solo Audit Share）：生成/撤销协审链接 + CPA 批注回流处理（老板与会计视图均直达）
            path: 'mine/audit-share',
            name: 'AuditShareManage',
            component: () => import('@/pages/mine/audit-share.vue'),
          },
          {
            // AI 连接（MCP）已收进老板与会计共享菜单，不再标成会计专属以免误弹视图提示
            path: 'mine/mcp',
            name: 'McpTokens',
            component: () => import('@/pages/mine/mcp-tokens.vue'),
          },
          {
            path: 'mine/notifications',
            name: 'Notifications',
            component: () => import('@/pages/mine/notifications.vue'),
          },
        ],
      },
      {
        path: 'mine/categories',
        name: 'Categories',
        redirect: '/mine/accounts',
      },
      {
        path: 'mine/auxiliary',
        name: 'AuxiliaryArchiveRedirect',
        meta: { workspace: ['accounting'] },
        redirect: '/mine/contacts',
      },
      {
        // 旧账导入合并至期初建账（Tab: legacy）
        path: 'mine/legacy-import',
        name: 'LegacyImport',
        redirect: '/mine/opening?tab=legacy',
      },
      {
        path: 'mine/audit-log',
        name: 'AuditLog',
        redirect: '/mine/backup?tab=audit',
      },
      {
        path: 'mine/salary',
        name: 'Salary',
        component: () => import('@/pages/mine/salary.vue'),
      },
      {
        path: 'tools',
        name: 'Tools',
        meta: { title: '财务工具箱' },
        component: () => import('@/pages/tools/index.vue'),
      },
      {
        path: 'private-expenses',
        name: 'PrivateExpenses',
        component: () => import('@/pages/private-expense/index.vue'),
      },
      {
        path: 'private-expenses/create',
        name: 'PrivateExpenseCreate',
        component: () => import('@/pages/private-expense/create.vue'),
      },
      {
        path: 'private-expenses/:id',
        name: 'PrivateExpenseEdit',
        component: () => import('@/pages/private-expense/create.vue'),
      },
      {
        // 通用归集（T01 建路由与占位页，页面实现在 T02–T05）
        path: 'aggregation',
        name: 'Aggregation',
        meta: { workspace: ['accounting'] },
        component: () => import('@/pages/aggregation/index.vue'),
      },
      {
        path: 'aggregation/dimensions',
        name: 'AggregationDimensions',
        meta: { workspace: ['accounting'] },
        component: () => import('@/pages/aggregation/dimensions.vue'),
      },
      {
        path: 'aggregation/rules',
        name: 'AggregationRules',
        meta: { workspace: ['accounting'] },
        component: () => import('@/pages/aggregation/rules.vue'),
      },
      {
        path: 'aggregation/pending',
        name: 'AggregationPending',
        meta: { workspace: ['accounting'] },
        component: () => import('@/pages/aggregation/pending.vue'),
      },
      {
        path: 'aggregation/report',
        name: 'AggregationReport',
        component: () => import('@/pages/aggregation/report.vue'),
      },
      {
        path: 'aggregation/report-line-rules',
        name: 'AggregationLineRules',
        meta: { workspace: ['accounting'] },
        component: () => import('@/pages/aggregation/report-line-rules.vue'),
      },
      {
        path: 'bank',
        name: 'Bank',
        component: () => import('@/pages/bank/index.vue'),
      },
      {
        path: 'closing-wizard',
        name: 'ClosingWizard',
        component: () => import('@/pages/closing-wizard/index.vue'),
      },
      {
        // 兜底 404：地址写错不该只剩一个空壳布局，要明确告诉用户并给一条出路
        path: ':pathMatch(.*)*',
        name: 'NotFound',
        component: () => import('@/pages/NotFound.vue'),
      },
        ],
      },
    ],
  },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
  // 官网锚点导航平滑滚动，顶部预留吸顶导航高度
  scrollBehavior(to) {
    if (to.hash) return { el: to.hash, top: 72, behavior: 'smooth' }
    return { top: 0 }
  },
})

// Navigation guard
// ponytail: unauthenticated root access directs to landing; deep protected routes to login; logged-in users go to home workbench
router.beforeEach((to, _from, next) => {
  captureAttributionFromQuery(to.query, to.path)
  const redirect = resolveAuthRedirect(to, localStorage.getItem('auth_token'))
  if (redirect) {
    next(redirect)
    return
  }
  next()
})

// 路由级 SEO：TDK / canonical / robots / OG 随导航同步（映射见 ./seo.ts）
installSeo(router)

export default router
