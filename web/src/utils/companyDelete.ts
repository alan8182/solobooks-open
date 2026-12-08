/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import type { CompanyInfo } from '@/api/types'

function fallbackPriority(co: CompanyInfo): number {
  if (co.isDemo) return 2
  return co.is_owner === false ? 1 : 0
}

/**
 * 按稳定优先级挑选可接替当前位置的另一本账套：
 * 自建正式账套 > 受邀协作正式账套 > 演示账套；同优先级保持原顺序。
 */
export function pickFallbackCompany(
  companies: CompanyInfo[],
  excludeCompanyId: string,
  options: { includeDemo?: boolean } = {},
): CompanyInfo | null {
  const includeDemo = options.includeDemo ?? true
  let best: CompanyInfo | null = null
  let bestPriority = Number.POSITIVE_INFINITY
  for (const co of companies) {
    if (co.company_id === excludeCompanyId) continue
    if (!includeDemo && co.isDemo) continue
    const priority = fallbackPriority(co)
    if (priority < bestPriority) {
      best = co
      bestPriority = priority
    }
  }
  return best
}

/**
 * 判断主体管理页上某本账套当前是否允许触发删除。
 *
 * - 演示账套无论是否当前使用、是否唯一均可直接删除（仅余演示账套时后端自动补空白正式账套）；
 * - 正式账套若为当前使用中，至少还需存在另一本可接替账套；唯一正式账套禁止删除。
 */
export function canDeleteCompany(
  co: CompanyInfo,
  companies: CompanyInfo[],
  currentCompanyId: string | null,
): { allowed: boolean; reason: string } {
  if (co.isDemo) return { allowed: true, reason: '' }
  if (co.company_id === currentCompanyId && !pickFallbackCompany(companies, co.company_id)) {
    return { allowed: false, reason: '这是您唯一的账套，请先新建其他主体后再删除' }
  }
  return { allowed: true, reason: '' }
}
