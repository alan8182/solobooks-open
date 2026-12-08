/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { describe, expect, it } from 'vitest'
import {
  channelLabel,
  detectWebhookProvider,
  eventTypeLabel,
  formatRemindDays,
  isValidNotificationEmail,
  logStatusLabel,
  parseRemindDays,
} from '@/utils/notification'

describe('notification utils', () => {
  describe('detectWebhookProvider', () => {
    it('treats empty input as optional none', () => {
      expect(detectWebhookProvider('')).toEqual({
        valid: true,
        provider: 'none',
        label: '未填写',
      })
      expect(detectWebhookProvider('   ')).toEqual({
        valid: true,
        provider: 'none',
        label: '未填写',
      })
    })

    it('accepts official HTTPS webhook URLs for WeCom, Feishu, Lark, and DingTalk', () => {
      expect(
        detectWebhookProvider('https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc'),
      ).toEqual({
        valid: true,
        provider: 'wecom',
        label: '企业微信机器人',
      })
      expect(
        detectWebhookProvider('https://open.feishu.cn/open-apis/bot/v2/hook/xyz'),
      ).toEqual({
        valid: true,
        provider: 'feishu',
        label: '飞书机器人',
      })
      expect(
        detectWebhookProvider('https://open.larksuite.com/open-apis/bot/v2/hook/xyz'),
      ).toEqual({
        valid: true,
        provider: 'feishu',
        label: 'Lark 机器人',
      })
      expect(
        detectWebhookProvider('https://oapi.dingtalk.com/robot/send?access_token=123'),
      ).toEqual({
        valid: true,
        provider: 'dingtalk',
        label: '钉钉机器人',
      })
    })

    it('rejects non-HTTPS, userinfo, empty paths, and non-whitelist hosts (SSRF protection)', () => {
      const invalidCases = [
        'not-a-url',
        'http://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=123',
        'https://user:pass@qyapi.weixin.qq.com/cgi-bin/webhook/send?key=123',
        'https://qyapi.weixin.qq.com/',
        'https://qyapi.weixin.qq.com',
        'https://127.0.0.1:8001/internal',
        'https://evil.example.com/webhook',
      ]
      for (const badUrl of invalidCases) {
        const res = detectWebhookProvider(badUrl)
        expect(res.valid, `should reject ${badUrl}`).toBe(false)
        expect(res.provider).toBe('invalid')
      }
    })
  })

  describe('isValidNotificationEmail', () => {
    it('allows empty value and valid emails', () => {
      expect(isValidNotificationEmail('')).toBe(true)
      expect(isValidNotificationEmail('   ')).toBe(true)
      expect(isValidNotificationEmail('boss@solobooks.cn')).toBe(true)
      expect(isValidNotificationEmail('finance.team+1@company.co')).toBe(true)
    })

    it('rejects malformed or overlong emails', () => {
      expect(isValidNotificationEmail('not-an-email')).toBe(false)
      expect(isValidNotificationEmail('boss@localhost')).toBe(false)
      expect(isValidNotificationEmail(`${'a'.repeat(251)}@b.cn`)).toBe(false)
    })
  })

  describe('parseRemindDays and formatRemindDays', () => {
    it('deduplicates, filters out-of-range values, and sorts descending', () => {
      expect(parseRemindDays('1, 7, 1, 99, -1, 0, abc')).toEqual([7, 1, 0])
      expect(parseRemindDays('')).toEqual([7, 3, 1])
      expect(parseRemindDays('99, -5')).toEqual([7, 3, 1])
      expect(formatRemindDays([0, 7, 3, 7, 99])).toBe('7,3,0')
      expect(formatRemindDays([])).toBe('7,3,1')
    })
  })

  describe('labels', () => {
    it('maps channel, status, and eventType labels cleanly', () => {
      expect(channelLabel('wecom')).toBe('企业微信')
      expect(channelLabel('feishu')).toBe('飞书群')
      expect(channelLabel('dingtalk')).toBe('钉钉群')
      expect(channelLabel('email')).toBe('邮箱')
      expect(channelLabel('wechat_subscribe')).toBe('微信订阅')

      expect(logStatusLabel('sent')).toBe('已发送')
      expect(logStatusLabel('failed')).toBe('发送失败')
      expect(logStatusLabel('skipped')).toBe('已去重')

      expect(eventTypeLabel('tax_deadline')).toBe('报税征期')
      expect(eventTypeLabel('todo_digest')).toBe('待办摘要')
      expect(eventTypeLabel('test')).toBe('测试通知')
    })
  })
})
