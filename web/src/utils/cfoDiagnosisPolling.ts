/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { getCachedAIDiagnosis, type CfoDiagnosisReport } from '@/api/report'

export const CFO_DIAGNOSIS_POLL_INTERVAL_MS = 2000
export const CFO_DIAGNOSIS_POLL_MAX_ATTEMPTS = 60

export function shouldPollCfoDiagnosis(report: CfoDiagnosisReport | null | undefined): boolean {
  return Boolean(report?.aiPending)
}

export interface CfoDiagnosisPollingOptions {
  intervalMs?: number
  maxAttempts?: number
  fetcher?: typeof getCachedAIDiagnosis
}

/**
 * 轻量轮询 CFO 简报的后台 AI 升级状态。
 *
 * - 使用 GET ?light=true 读缓存与内存任务状态，不重算账务指纹、绝不触发 LLM；
 * - 每拿到一次报告就回调 onUpdate，直到 aiPending=false 或超出轮询预算；
 * - 返回 stop() 用于月份切换、重新生成或组件卸载时立即取消。
 */
export function startCfoDiagnosisPolling(
  month: string,
  onUpdate: (report: CfoDiagnosisReport) => void,
  options: CfoDiagnosisPollingOptions = {},
): () => void {
  const intervalMs = options.intervalMs ?? CFO_DIAGNOSIS_POLL_INTERVAL_MS
  const maxAttempts = options.maxAttempts ?? CFO_DIAGNOSIS_POLL_MAX_ATTEMPTS
  const fetcher = options.fetcher ?? getCachedAIDiagnosis

  let stopped = false
  let attempts = 0
  let timer: ReturnType<typeof setTimeout> | null = null

  const stop = () => {
    stopped = true
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
  }

  const tick = async () => {
    if (stopped) return
    attempts += 1
    try {
      const res = await fetcher(month, true)
      if (stopped) return
      const report = res?.exists && res.report ? res.report : null
      if (report) {
        onUpdate(report)
        if (!report.aiPending) {
          stop()
          return
        }
      }
    } catch {
      // 瞬断不终止轮询，由轮询预算兜底
    }
    if (stopped) return
    if (attempts >= maxAttempts) {
      stop()
      return
    }
    timer = setTimeout(() => { void tick() }, intervalMs)
  }

  timer = setTimeout(() => { void tick() }, intervalMs)
  return stop
}
