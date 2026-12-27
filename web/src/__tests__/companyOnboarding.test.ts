/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'
import {
  ACQUISITION_SOURCE_OPTIONS,
  ACQUISITION_SOURCE_QUESTION,
  assessBookStartMonth,
  companyCreateLandingPath,
  createSuccessSwitchNotice,
  currentMonthString,
  describeBookStartMonth,
  formatStartMonth,
  inferEntityTypeFromCompanyName,
  monthFirstDay,
  monthOf,
  monthsBetween,
  parseCompanyCreateQuery,
} from '@/utils/companyOnboarding'

describe('company onboarding entry', () => {
  it('只认 new / migration 两种建账场景，脏链接不开弹窗', () => {
    expect(parseCompanyCreateQuery('new')).toBe('new')
    expect(parseCompanyCreateQuery('migration')).toBe('migration')
    expect(parseCompanyCreateQuery('')).toBeNull()
    expect(parseCompanyCreateQuery(undefined)).toBeNull()
    expect(parseCompanyCreateQuery(['new', 'migration'])).toBeNull()
    expect(parseCompanyCreateQuery('onboarding')).toBeNull()
  })

  it('代账转入落到期初建账工作台，从零建账回到工作台按上手清单推进', () => {
    expect(companyCreateLandingPath('migration', '2026-11-01')).toBe('/mine/opening')
    expect(companyCreateLandingPath('new', '2026-11-01')).toBe('/')
    expect(companyCreateLandingPath('new')).toBe('/')
  })

  // 回归 2026-11-21 事故：建账后未自动切换且弹窗对「当前账套」保持沉默，
  // 用户带着旧账套的心智去结账/同步税费种认定，数据落错账。
  it('创建成功弹窗必须说明当前停留在哪个账套，切换失败时点名旧账套', () => {
    expect(createSuccessSwitchNotice(true, '陕西澜晞文化传媒有限责任公司')).toBe(
      '当前账套已自动切换至该主体。',
    )
    expect(createSuccessSwitchNotice(false, '陕西澜晞文化传媒有限责任公司')).toBe(
      '自动切换失败，当前仍停留在「陕西澜晞文化传媒有限责任公司」，请先在主体列表手动切换再继续操作。',
    )
    expect(createSuccessSwitchNotice(false, null)).toBe(
      '自动切换失败，当前仍停留在「原账套」，请先在主体列表手动切换再继续操作。',
    )
  })
})

describe('开始记账月份工具', () => {
  const now = new Date(2026, 11, 9) // 2026-12-09

  it('月份与月初日期互转，非法值返回 null', () => {
    expect(monthOf('2026-12-15')).toBe('2026-12')
    expect(monthOf('2026-12')).toBe('2026-12')
    expect(monthOf('2026-13')).toBeNull()
    expect(monthOf('2026/12')).toBeNull()
    expect(monthFirstDay('2026-12')).toBe('2026-12-01')
    expect(monthsBetween('2026-03', '2026-12')).toBe(9)
    expect(formatStartMonth('2026-12')).toBe('2026年12月')
    expect(currentMonthString(now)).toBe('2026-12')
  })

  it('未选月份或格式非法时阻断', () => {
    expect(
      assessBookStartMonth({
        startDate: null,
        incorporationDate: null,
        onboardingType: 'new',
        now,
      }),
    ).toMatchObject({ level: 'block', code: 'MISSING' })
    expect(
      assessBookStartMonth({
        startDate: '2026-13-01',
        incorporationDate: null,
        onboardingType: 'new',
        now,
      }),
    ).toMatchObject({ level: 'block', code: 'INVALID' })
  })

  it('成立月晚于开始月时阻断', () => {
    expect(
      assessBookStartMonth({
        startDate: '2026-02-01',
        incorporationDate: '2026-03-15',
        onboardingType: 'new',
        now,
      }),
    ).toMatchObject({ level: 'block', code: 'INCORPORATION_AFTER_START' })
  })

  it('同月成立/启用不误判：3 月 15 日成立、3 月 1 日启用合法', () => {
    expect(
      assessBookStartMonth({
        startDate: '2026-03-01',
        incorporationDate: '2026-03-15',
        onboardingType: 'new',
        now,
      }),
    ).toBeNull()
  })

  it('未来月份阻断', () => {
    expect(
      assessBookStartMonth({
        startDate: '2027-01-01',
        incorporationDate: null,
        onboardingType: 'new',
        now,
      }),
    ).toMatchObject({ level: 'block', code: 'FUTURE_MONTH' })
  })

  it('从零记账早于本月 12 个月以上给警告，接续旧账不警告', () => {
    expect(
      assessBookStartMonth({
        startDate: '2025-12-01',
        incorporationDate: null,
        onboardingType: 'new',
        now,
      }),
    ).toMatchObject({ level: 'warn', code: 'TOO_EARLY_FOR_NEW' })
    expect(
      assessBookStartMonth({
        startDate: '2025-12-01',
        incorporationDate: null,
        onboardingType: 'migration',
        now,
      }),
    ).toBeNull()
  })

  it('预览文案区分从零记账、接续旧账和早期成立日期', () => {
    expect(
      describeBookStartMonth({
        startDate: '2026-12-01',
        incorporationDate: '2019-05-20',
        onboardingType: 'new',
        now,
      }).join(' '),
    ).toContain('公司成立于 2019年5月')
    expect(
      describeBookStartMonth({
        startDate: '2026-12-01',
        incorporationDate: null,
        onboardingType: 'migration',
        now,
      }).join(' '),
    ).toContain('2026年11月 月末')
  })
})

describe('根据公司名称推断主体类型', () => {
  it('含个体工商或个体户时推断为个体工商户', () => {
    expect(inferEntityTypeFromCompanyName('杭州西湖区某餐饮个体工商户')).toBe('个体工商户')
    expect(inferEntityTypeFromCompanyName('余杭个体工商')).toBe('个体工商户')
    expect(inferEntityTypeFromCompanyName('张三餐饮个体户')).toBe('个体工商户')
  })

  it('含个人独资时推断为个人独资企业', () => {
    expect(inferEntityTypeFromCompanyName('上海星辰设计个人独资企业')).toBe('个人独资企业')
    expect(inferEntityTypeFromCompanyName('杭州某某个人独资')).toBe('个人独资企业')
  })

  it('含有限责任公司或有限公司（排除股份有限公司）时推断为有限责任公司', () => {
    expect(inferEntityTypeFromCompanyName('杭州芥子星辰科技有限公司')).toBe('有限责任公司')
    expect(inferEntityTypeFromCompanyName('浙江某供应链有限责任公司')).toBe('有限责任公司')
    expect(inferEntityTypeFromCompanyName('某某股份有限公司')).toBeNull()
  })

  it('无明确组织形式关键词（工作室/商行/经营部/空值）时返回 null 不强猜', () => {
    expect(inferEntityTypeFromCompanyName('某某创意工作室')).toBeNull()
    expect(inferEntityTypeFromCompanyName('杭州城西建材商行')).toBeNull()
    expect(inferEntityTypeFromCompanyName('张记百货经营部')).toBeNull()
    expect(inferEntityTypeFromCompanyName('   ')).toBeNull()
    expect(inferEntityTypeFromCompanyName(null)).toBeNull()
  })
})

describe('首次建账来源单选选项', () => {
  it('使用指定问题文案，且 GitHub 排第一位、包含全部 8 个渠道选项', () => {
    expect(ACQUISITION_SOURCE_QUESTION).toBe('顺便问一句，你是从哪知道梭罗记账的？')
    expect(ACQUISITION_SOURCE_OPTIONS.map((o) => o.label)).toEqual([
      'GitHub',
      '公众号（梭罗账本）',
      '搜索',
      'AI 问答',
      '短视频',
      '小红书',
      '朋友或同行推荐',
      '其他',
    ])
    const values = ACQUISITION_SOURCE_OPTIONS.map((o) => o.value)
    expect(new Set(values).size).toBe(values.length)
  })
})
