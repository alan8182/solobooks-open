/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import apiClient from './client'
import type {
  DemoBookDeleteResponse,
  DemoBookResponse,
  SetupReadiness,
  SetupView,
} from './types'

/**
 * 账套就绪度。`view` 只决定文案与顺序，判定逻辑全在后端。
 * 超时单独放宽：这个接口要跑 5~7 条聚合查询，跟着全局 30s 也够，但演示账套生成慢得多。
 */
export function getSetupReadiness(params: {
  view: SetupView
  waived?: string[]
}): Promise<SetupReadiness> {
  return apiClient.get('/api/setup/readiness', {
    params: {
      view: params.view,
      waived: (params.waived ?? []).join(','),
    },
    timeout: 20_000,
  })
}

/** 生成（或复用）演示账套。3 个月约 22~25 张凭证，同步执行 4~10 秒。 */
export function createDemoCompany(): Promise<DemoBookResponse> {
  return apiClient.post('/api/setup/demo', {}, { timeout: 120_000 })
}

/** 原地重置演示账套为最新样本数据（不会产生空白「我的账套」）。 */
export function resetDemoCompany(): Promise<DemoBookResponse> {
  return apiClient.post('/api/setup/demo/reset', {}, { timeout: 120_000 })
}

export function deleteDemoCompany(companyId: string): Promise<DemoBookDeleteResponse> {
  return apiClient.delete(`/api/setup/demo/${companyId}`, { timeout: 60_000 })
}

export type OnboardingEventName =
  | 'welcome_demo_click'
  | 'welcome_create_click'
  | 'welcome_wechat_click'
  | 'welcome_dismiss'
  | 'demo_bar_wechat_click'
  | 'beta_contact_open'

/** 轻量首屏漏斗埋点：静默上报，绝不阻塞页面跳转或弹出报错。 */
export function trackOnboardingEvent(event: OnboardingEventName, source = ''): void {
  void apiClient
    .post('/api/setup/events', { event, source }, { timeout: 5_000 })
    .catch(() => {})
}
