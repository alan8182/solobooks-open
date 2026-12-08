/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'
import { isQuotaExceededCode, quotaNoticeFor } from '@/utils/quotaNotice'

describe('额度耗尽展示文案', () => {
  it('只把结构化 QUOTA_EXCEEDED 识别为额度错误', () => {
    expect(isQuotaExceededCode('QUOTA_EXCEEDED')).toBe(true)
    expect(isQuotaExceededCode('OTHER')).toBe(false)
    expect(isQuotaExceededCode(undefined)).toBe(false)
  })

  it('企业成员优先于套餐/资格判断：只提示联系所有者，没有购买按钮', () => {
    const notice = quotaNoticeFor({
      planCode: 'trial',
      promoEligible: true,
      isCompanyOwner: false,
    })

    expect(notice.title).toBe('当前企业 AI 额度已用完')
    expect(notice.description).toContain('企业所有者')
    expect(notice.actions).toEqual([])
  })

  it('体验版所有者有首月资格：给 ¥1 解锁和升级两个入口', () => {
    const notice = quotaNoticeFor({
      planCode: 'trial',
      promoEligible: true,
      isCompanyOwner: true,
    })

    expect(notice.badge).toBe('额度已用完')
    expect(notice.title).toBe('本期体验额度已用完')
    expect(notice.description).toContain('80 万')
    expect(notice.actions).toEqual([
      { label: '¥1 解锁 80 万', to: '/mine/plan?promo=first_month', primary: true },
      { label: '升级标准版 ¥598/年', to: '/mine/plan?plan=standard' },
    ])
  })

  it('体验版所有者无首月资格：只给升级入口', () => {
    const notice = quotaNoticeFor({
      planCode: 'trial',
      promoEligible: false,
      isCompanyOwner: true,
    })

    expect(notice.title).toBe('本期体验额度已用完')
    expect(notice.description).toContain('免费体验版')
    expect(notice.actions).toEqual([
      { label: '去升级套餐', to: '/mine/plan?plan=standard', primary: true },
    ])
  })

  it('付费套餐：标题不再误用「体验额度」，动作落到套餐页', () => {
    const notice = quotaNoticeFor({ planCode: 'standard', isCompanyOwner: true })

    expect(notice.title).toBe('本期 AI 额度已用完')
    expect(notice.description).toContain('云端标准版')
    expect(notice.actions[0]).toMatchObject({ to: '/mine/plan?plan=standard', primary: true })
  })

  it('缺少 context 或 planCode 时给通用提示，不抛错', () => {
    for (const context of [undefined, null, {}, { planCode: '' }]) {
      const notice = quotaNoticeFor(context)
      expect(notice.title).toBe('本期 AI 额度已用完')
      expect(notice.actions).toEqual([{ label: '查看套餐', to: '/mine/plan', primary: true }])
    }
  })
})
