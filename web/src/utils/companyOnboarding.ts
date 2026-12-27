/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import type { SupportedCompanyType } from './companyLicense'

export type CompanyOnboardingType = 'new' | 'migration'

/** 路由 `?create=` 只认这两个建账场景，脏链接一律忽略，避免弹窗被开成错误场景。 */
export function parseCompanyCreateQuery(value: unknown): CompanyOnboardingType | null {
  return value === 'new' || value === 'migration' ? value : null
}

/**
 * 建账完成后的落点：代账转入去期初建账工作台，从零建账回到工作台按上手清单推进首月记账。
 *
 * 税费种认定在报税前核对即可，不在新账套创建完成的第一秒强跳电子税务局。
 */
export function companyCreateLandingPath(
  type: CompanyOnboardingType,
  _startDate?: string | null,
): string {
  if (type === 'migration') return '/mine/opening'
  return '/'
}

/**
 * 创建成功弹窗里的账套状态说明：弹窗绝不能对「当前停在哪个账套」保持沉默。
 *
 * 2026-11-21 事故：主体管理直接新建正式账套后不自动切换，弹窗副标题渲染为空，
 * 用户带着旧账套的心智继续操作——结账向导停在旧账、税费种认定粘贴进了旧账。
 */
export function createSuccessSwitchNotice(
  switched: boolean,
  prevCompanyName: string | null,
): string {
  if (switched) return '当前账套已自动切换至该主体。'
  return `自动切换失败，当前仍停留在「${prevCompanyName || '原账套'}」，请先在主体列表手动切换再继续操作。`
}

const BOOK_START_MONTH_RE = /^(\d{4})-(\d{2})(?:-(\d{2}))?$/

/** 从 YYYY-MM-DD / YYYY-MM 中取出年月；非法值返回 null。 */
export function monthOf(value?: string | null): string | null {
  const text = String(value || '').trim()
  const match = BOOK_START_MONTH_RE.exec(text)
  if (!match) return null
  const year = Number(match[1])
  const month = Number(match[2])
  if (!Number.isInteger(year) || year < 1900 || year > 2200) return null
  if (!Number.isInteger(month) || month < 1 || month > 12) return null
  return `${match[1]}-${match[2]}`
}

/** 月份统一存为该月 1 日：2026-12 → 2026-12-01。 */
export function monthFirstDay(month: string): string {
  const normalized = monthOf(month)
  return normalized ? `${normalized}-01` : ''
}

/** 本地时区的当前年月，YYYY-MM；不用 toISOString，避免 UTC 在东八区跨月。 */
export function currentMonthString(now: Date = new Date()): string {
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}`
}

/** 两个年月之间的月数差；非法值按 0 处理。 */
export function monthsBetween(startMonth: string, endMonth: string): number {
  const start = monthOf(startMonth)
  const end = monthOf(endMonth)
  if (!start || !end) return 0
  const [startYear, startNo] = start.split('-').map(Number)
  const [endYear, endNo] = end.split('-').map(Number)
  return (endYear - startYear) * 12 + (endNo - startNo)
}

/** 月份展示：2026-12 → 2026年12月。 */
export function formatStartMonth(month: string): string {
  const normalized = monthOf(month)
  if (!normalized) return ''
  const [year, monthNo] = normalized.split('-')
  return `${year}年${Number(monthNo)}月`
}

function previousMonth(month: string): string {
  const normalized = monthOf(month)
  if (!normalized) return ''
  const [year, monthNo] = normalized.split('-').map(Number)
  return monthNo === 1
    ? `${year - 1}-12`
    : `${year}-${String(monthNo - 1).padStart(2, '0')}`
}

/**
 * 新建账套“开始记账月份”的统一判断。
 *
 * 成立日期与开始月份必须按月比较：3 月 15 日成立、3 月 1 日启用是合法的，
 * 不能用完整日期字符串比较，否则会误拦。
 */
export interface BookStartAssessmentInput {
  startDate: string | null
  incorporationDate?: string | null
  onboardingType: CompanyOnboardingType
  now?: Date
}

export interface BookStartAssessment {
  level: 'block' | 'warn'
  code:
    | 'MISSING'
    | 'INVALID'
    | 'FUTURE_MONTH'
    | 'INCORPORATION_AFTER_START'
    | 'TOO_EARLY_FOR_NEW'
  message: string
}

/**
 * 新建账套“开始记账月份”的统一判断。
 *
 * 成立日期与开始月份必须按月比较：3 月 15 日成立、3 月 1 日启用是合法的，
 * 不能用完整日期字符串比较，否则会误拦。
 */
export function assessBookStartMonth(
  input: BookStartAssessmentInput,
): BookStartAssessment | null {
  const rawStart = String(input.startDate || '').trim()
  if (!rawStart) {
    return {
      level: 'block',
      code: 'MISSING',
      message: '请选择开始记账月份（账套从该月起记账）',
    }
  }
  const startMonth = monthOf(rawStart)
  if (!startMonth) {
    return {
      level: 'block',
      code: 'INVALID',
      message: '开始记账月份格式不正确，请重新选择',
    }
  }
  const currentMonth = currentMonthString(input.now)
  if (startMonth > currentMonth) {
    return {
      level: 'block',
      code: 'FUTURE_MONTH',
      message: `开始记账月份不能晚于本月（${formatStartMonth(currentMonth)}）`,
    }
  }
  const incorporationMonth = monthOf(input.incorporationDate)
  if (incorporationMonth && incorporationMonth > startMonth) {
    return {
      level: 'block',
      code: 'INCORPORATION_AFTER_START',
      message: `公司成立月份（${formatStartMonth(incorporationMonth)}）不能晚于开始记账月份（${formatStartMonth(startMonth)}）`,
    }
  }
  const gap = monthsBetween(startMonth, currentMonth)
  if (input.onboardingType === 'new' && gap >= 12) {
    return {
      level: 'warn',
      code: 'TOO_EARLY_FOR_NEW',
      message: `开始记账月份比本月早 ${gap} 个月，会生成大量空期间和征期待办；如果只是公司成立得早，建议改选本月或“接续旧账”。`,
    }
  }
  return null
}

/**
 * 月份字段下方的说明文案；阻断级错误由 assessBookStartMonth 单独展示。
 *
 * 新建主体弹窗靠这几行让用户当场看懂「第一笔账从哪个月开始、要补记几个月、
 * 接续旧账该按哪个月末余额导入」，删掉后只剩问题图标里的长说明，等于没有引导。
 */
export function describeBookStartMonth(input: BookStartAssessmentInput): string[] {
  const startMonth = monthOf(input.startDate)
  if (!startMonth) return []
  const currentMonth = currentMonthString(input.now)
  const label = formatStartMonth(startMonth)
  if (input.onboardingType === 'migration') {
    return [
      `从 ${label} 接账。创建后请按 ${formatStartMonth(previousMonth(startMonth))} 月末的科目余额导入期初。`,
    ]
  }
  const lines = [`第一笔账从 ${label} 开始。`]
  const gap = monthsBetween(startMonth, currentMonth)
  if (gap <= 0) {
    lines.push('此前没有账，不会产生空期间或补记待办。')
  } else {
    lines.push(`你需要补记 ${gap} 个月；这些月份会出现在结账与申报清单里。`)
  }
  const incorporationMonth = monthOf(input.incorporationDate)
  if (incorporationMonth && incorporationMonth < startMonth) {
    lines.push(
      `公司成立于 ${formatStartMonth(incorporationMonth)}，仅用于损益累计，不会影响开始记账月份。`,
    )
  }
  return lines
}

/**
 * 根据公司全称关键词推断主体类型（仅用于新建主体辅助预选）。
 *
 * 只认组织形式明确无歧义的关键词，匹配优先级由窄到宽：
 * 1. 个体工商 / 个体户 → 个体工商户
 * 2. 个人独资 → 个人独资企业
 * 3. 有限责任公司 / 有限公司（排除股份有限公司）→ 有限责任公司
 * 无法仅凭名称唯一区分的（如工作室、商行、经营部等）返回 null，保持原值由用户手动确认。
 */
export function inferEntityTypeFromCompanyName(name?: string | null): SupportedCompanyType | null {
  const text = String(name || '').trim()
  if (!text) return null
  if (/个体工商|个体户/.test(text)) return '个体工商户'
  if (/个人独资/.test(text)) return '个人独资企业'
  if (/有限责任公司|有限公司/.test(text) && !/股份有限公司/.test(text)) return '有限责任公司'
  return null
}

export type AcquisitionSourceCode =
  | 'github'
  | 'wechat_mp'
  | 'search'
  | 'ai_qa'
  | 'short_video'
  | 'xiaohongshu'
  | 'referral'
  | 'other'

export interface AcquisitionSourceOption {
  value: AcquisitionSourceCode
  label: string
}

export const ACQUISITION_SOURCE_QUESTION = '顺便问一句，你是从哪知道梭罗记账的？'

/** 首次建账引导页可跳过单选选项（GitHub 固定排第一位） */
export const ACQUISITION_SOURCE_OPTIONS: ReadonlyArray<AcquisitionSourceOption> = [
  { value: 'github', label: 'GitHub' },
  { value: 'wechat_mp', label: '公众号（梭罗账本）' },
  { value: 'search', label: '搜索' },
  { value: 'ai_qa', label: 'AI 问答' },
  { value: 'short_video', label: '短视频' },
  { value: 'xiaohongshu', label: '小红书' },
  { value: 'referral', label: '朋友或同行推荐' },
  { value: 'other', label: '其他' },
]
