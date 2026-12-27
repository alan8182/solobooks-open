/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { canAuditShare, canManageMcpTokens, type CompanyRole } from '@/utils/permissions'

export interface SettingsNavItem {
  path: string
  label: string
  icon: string
  permission?: 'auditShare' | 'mcpTokens'
}

export interface SettingsNavGroup {
  key: 'account' | 'company' | 'integration' | 'accounting'
  label: string
  scope: 'personal' | 'company'
  items: SettingsNavItem[]
}

/**
 * 设置中心二级导航单一真相（SettingsLayout、Sidebar 高亮、单测共用）。
 * 老板视图与会计视图保持一致，四组均直接展开平铺。
 */
export const SETTINGS_NAV_GROUPS: SettingsNavGroup[] = [
  {
    key: 'account',
    label: '个人账号',
    scope: 'personal',
    items: [
      { path: '/mine', label: '账号与安全', icon: 'ri-user-settings-line' },
      { path: '/mine/plan', label: '套餐与 AI 用量', icon: 'ri-vip-crown-line' },
    ],
  },
  {
    key: 'company',
    label: '企业与协作',
    scope: 'company',
    items: [
      { path: '/mine/companies', label: '企业账套', icon: 'ri-building-2-line' },
      { path: '/mine/members', label: '成员与权限', icon: 'ri-team-line' },
      { path: '/mine/audit-share', label: '专家协审', icon: 'ri-shield-check-line', permission: 'auditShare' },
    ],
  },
  {
    key: 'integration',
    label: '提醒与集成',
    scope: 'company',
    items: [
      { path: '/mine/notifications', label: '消息提醒', icon: 'ri-notification-3-line' },
      { path: '/mine/mcp', label: 'AI 连接（MCP）', icon: 'ri-plug-line', permission: 'mcpTokens' },
    ],
  },
  {
    key: 'accounting',
    label: '账务配置',
    scope: 'company',
    items: [
      { path: '/tax-registration', label: '税费种认定', icon: 'ri-government-line' },
      { path: '/mine/accounts', label: '会计科目', icon: 'ri-node-tree' },
      { path: '/mine/contacts', label: '辅助核算档案', icon: 'ri-contacts-book-line' },
      { path: '/mine/opening', label: '期初建账', icon: 'ri-calendar-check-line' },
      { path: '/mine/backup', label: '备份与归档', icon: 'ri-archive-drawer-line' },
    ],
  },
]

export const SETTINGS_PATHS: readonly string[] = SETTINGS_NAV_GROUPS.flatMap((group) =>
  group.items.map((item) => item.path),
)

export function isSettingsItemAllowed(item: SettingsNavItem, role: CompanyRole): boolean {
  if (item.permission === 'auditShare') return canAuditShare(role)
  if (item.permission === 'mcpTokens') return canManageMcpTokens(role)
  return true
}

export function filterSettingsNavGroups(role: CompanyRole): SettingsNavGroup[] {
  return SETTINGS_NAV_GROUPS.map((group) => ({
    ...group,
    items: group.items.filter((item) => isSettingsItemAllowed(item, role)),
  })).filter((group) => group.items.length > 0)
}

/**
 * 判断某路由是否归属设置中心（用于侧边栏「设置」入口高亮及 AppLayout 稳定壳判断）。
 * 注意：/mine/salary 属于「专项核算」业务页，不归属设置中心。
 */
export function isSettingsPath(path: string | null | undefined): boolean {
  if (!path) return false
  if (path === '/mine') return true
  if (path === '/tax-registration' || path.startsWith('/tax-registration/')) return true
  return SETTINGS_PATHS.some((candidate) => candidate !== '/mine' && (path === candidate || path.startsWith(`${candidate}/`)))
}
