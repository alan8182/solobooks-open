/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import apiClient from './client'

export interface NotificationPreferences {
  user_id: string
  company_id: string
  enabled: boolean
  tax_remind_days: string
  remind_pending_actions: boolean
  remind_high_todos: boolean
  webhook_url: string
  webhook_type: string
  email: string
  wx_subscribe_credits: number
  wechat_bound: boolean
  wechat_templates: string[]
  smtp_configured: boolean
}

export interface NotificationPreferenceUpdatePayload {
  enabled: boolean
  tax_remind_days: string
  remind_pending_actions: boolean
  remind_high_todos: boolean
  webhook_url: string
  webhook_type: string
  email: string
}

export interface NotificationLogItem {
  id: string
  channel: string
  event_type: string
  title: string
  status: string
  error_message: string
  created_at: string
}

export interface TestNotificationResponse {
  ok: boolean
  message: string
  results: Array<{
    channel: string
    status: string
    reason?: string
  }>
}

export function fetchNotificationPreferences(): Promise<NotificationPreferences> {
  return apiClient.get('/api/notifications/preferences')
}

export function saveNotificationPreferences(
  payload: NotificationPreferenceUpdatePayload,
): Promise<NotificationPreferences> {
  return apiClient.put('/api/notifications/preferences', payload)
}

export function sendTestNotification(): Promise<TestNotificationResponse> {
  return apiClient.post('/api/notifications/test', {})
}

export function fetchNotificationLogs(
  limit = 20,
): Promise<{ items: NotificationLogItem[] }> {
  return apiClient.get('/api/notifications/logs', { params: { limit } })
}
