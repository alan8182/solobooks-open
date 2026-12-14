/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { platformSupportsPartnerDetail } from './platformBill'

/**
 * 平台账单导入的客户归属：把往来单位档案转成下拉选项，并整批写入预览行。
 *
 * 平台收款归属客户只用于「谁付的钱 / 谁还没开票」跟踪，不挂分录行往来辅助
 * （1012099/5001 不在往来科目白名单），由后端写入凭证 metadata / 投影。
 */

export interface PlatformBillPartnerOption {
  label: string
  value: string
  type?: string
}

/** 往来单位查询/新建返回的最小字段（与 listAuxiliary / createAuxiliary 对齐）。 */
export interface PartnerLookupItem {
  id: string
  name: string
  type?: string
  isActive?: boolean
}

const CUSTOMER_PARTNER_TYPES = new Set(['customer', 'both', 'person'])

/** 去除首尾与连续空白：手输客户名与档案名用同一口径比较。 */
export function normalizeBillPartnerName(raw: unknown): string {
  return String(raw ?? '').replace(/\s+/g, ' ').trim()
}

/** 在已加载选项里按名称精确匹配（忽略首尾空白与英文大小写）。 */
export function findPartnerOptionByName(
  options: PlatformBillPartnerOption[] | null | undefined,
  name: string,
): PlatformBillPartnerOption | null {
  const target = normalizeBillPartnerName(name).toLowerCase()
  if (!target) return null
  for (const option of Array.isArray(options) ? options : []) {
    if (!option || !option.value) continue
    if (normalizeBillPartnerName(option.label).toLowerCase() === target) return option
  }
  return null
}

export class BillPartnerLookupError extends Error {}

export interface ResolveBillPartnerDeps {
  options: PlatformBillPartnerOption[]
  /** 按关键字搜索往来单位（需包含停用项，才能识别重名停用客户）。 */
  search: (keyword: string) => Promise<PartnerLookupItem[]>
  /** 新建客户；失败后由本函数重试一次搜索，处理并发重名。 */
  create: (name: string) => Promise<PartnerLookupItem>
}

export interface ResolvedBillPartner {
  option: PlatformBillPartnerOption
  created: boolean
}

function _toOption(item: PartnerLookupItem): PlatformBillPartnerOption {
  return {
    label: normalizeBillPartnerName(item.name),
    value: String(item.id),
    type: item.type || 'both',
  }
}

function _exactMatches(items: PartnerLookupItem[], name: string): PartnerLookupItem[] {
  const target = name.toLowerCase()
  return (Array.isArray(items) ? items : []).filter(
    (item) => item && item.id && item.name
      && normalizeBillPartnerName(item.name).toLowerCase() === target,
  )
}

/**
 * 手输客户名 → 下拉选项：先查已加载选项，再查服务端档案（含停用），
 * 都没有才新建客户。重名停用/纯供应商会明确报错，避免静默建重复档案。
 */
export async function resolveBillPartnerByName(
  rawName: string,
  deps: ResolveBillPartnerDeps,
): Promise<ResolvedBillPartner> {
  const name = normalizeBillPartnerName(rawName)
  if (!name) throw new BillPartnerLookupError('客户名称不能为空')

  const local = findPartnerOptionByName(deps.options, name)
  if (local) return { option: local, created: false }

  const found = _exactMatches(await deps.search(name), name)
  if (found.length > 0) {
    const existing = found.find((item) => item.isActive !== false) || found[0]
    if (existing.isActive === false) {
      throw new BillPartnerLookupError(`客户「${normalizeBillPartnerName(existing.name)}」已停用，请先在往来单位启用`)
    }
    if (!CUSTOMER_PARTNER_TYPES.has(existing.type || 'both')) {
      throw new BillPartnerLookupError(`「${normalizeBillPartnerName(existing.name)}」在往来单位中不是客户类型，请先调整类型`)
    }
    return { option: _toOption(existing), created: false }
  }

  try {
    const created = await deps.create(name)
    return { option: _toOption(created), created: true }
  } catch (err) {
    // 并发或搜索延迟导致的重名：重试一次精确匹配，命中则直接复用档案。
    const retried = _exactMatches(await deps.search(name).catch(() => []), name)
    const existing = retried.find((item) => item.isActive !== false) || retried[0]
    if (existing && existing.isActive !== false && CUSTOMER_PARTNER_TYPES.has(existing.type || 'both')) {
      return { option: _toOption(existing), created: false }
    }
    throw err
  }
}

/** 往来单位档案 → 客户下拉选项：停用与非客户类（纯供应商）不出现。 */
export function toBillPartnerOptions(
  items: Array<{ id?: string; name?: string; type?: string; isActive?: boolean }> | null | undefined,
): PlatformBillPartnerOption[] {
  return (Array.isArray(items) ? items : [])
    .filter((item) => item && item.id && item.name)
    .filter((item) => item.isActive !== false)
    .filter((item) => CUSTOMER_PARTNER_TYPES.has(item.type || 'both'))
    .map((item) => ({
      label: String(item.name),
      value: String(item.id),
      type: item.type || 'both',
    }))
}

/** 单行选择客户：同步 id 与冗余显示名，清空时两者一起清空。 */
export function setRowPartner(
  row: { partnerId?: string; partnerName?: string },
  options: PlatformBillPartnerOption[],
  partnerId: string | null | undefined,
): void {
  const id = String(partnerId || '')
  const option = options.find((item) => item.value === id)
  row.partnerId = id
  row.partnerName = id ? option?.label || '' : ''
}

/** 仅支持按客户归属的平台在逐笔明细模式下开放客户选择；汇总凭证无法拆分客户。 */
export function supportsBillPartner(
  platform: string | undefined,
  importMode: string | undefined,
  supportsPartnerDetail?: boolean,
): boolean {
  if (!platform || importMode !== 'detail') return false
  if (typeof supportsPartnerDetail === 'boolean') return supportsPartnerDetail
  return platformSupportsPartnerDetail(platform)
}
