/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { computed, ref } from 'vue'

export interface BeforeInstallPromptEvent extends Event {
  readonly platforms?: string[]
  prompt: () => Promise<void>
  userChoice: Promise<{ outcome: 'accepted' | 'dismissed'; platform: string }>
}

export type DesktopBrowserKind = 'edge' | 'chrome' | 'safari' | 'other'
export type DesktopOsKind = 'mac' | 'windows' | 'other'

const deferredPrompt = ref<BeforeInstallPromptEvent | null>(null)
const isStandalone = ref(false)
const isInstalled = ref(false)
let initialized = false

function detectStandalone(): boolean {
  if (typeof window === 'undefined') return false
  const byMedia =
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(display-mode: standalone)').matches
  const byNavigator = Boolean((window.navigator as Navigator & { standalone?: boolean }).standalone)
  return byMedia || byNavigator
}

export function detectBrowserKind(ua = typeof navigator !== 'undefined' ? navigator.userAgent : ''): DesktopBrowserKind {
  if (/Edg\//i.test(ua)) return 'edge'
  if (/Chrome\//i.test(ua) && !/Edg\//i.test(ua) && !/OPR\//i.test(ua)) return 'chrome'
  if (/Safari\//i.test(ua) && !/Chrome\//i.test(ua) && !/Chromium\//i.test(ua)) return 'safari'
  return 'other'
}

export function detectOsKind(
  platform = typeof navigator !== 'undefined' ? navigator.platform : '',
  ua = typeof navigator !== 'undefined' ? navigator.userAgent : '',
): DesktopOsKind {
  if (/Mac|iPhone|iPad/i.test(platform) || /Macintosh/i.test(ua)) return 'mac'
  if (/Win/i.test(platform) || /Windows/i.test(ua)) return 'windows'
  return 'other'
}

function handleBeforeInstallPrompt(event: Event) {
  event.preventDefault()
  deferredPrompt.value = event as BeforeInstallPromptEvent
}

function handleAppInstalled() {
  isInstalled.value = true
  isStandalone.value = true
  deferredPrompt.value = null
}

/**
 * 在应用启动时尽早绑定 PWA 安装事件并按需注册 Service Worker，
 * 避免 Navbar 挂载前错过浏览器派发的 beforeinstallprompt 事件。
 */
export function initPwaInstall(options?: { registerSw?: boolean }) {
  if (typeof window === 'undefined') return
  isStandalone.value = detectStandalone()

  if (!initialized) {
    initialized = true
    window.addEventListener('beforeinstallprompt', handleBeforeInstallPrompt)
    window.addEventListener('appinstalled', handleAppInstalled)
  }

  const shouldRegisterSw = options?.registerSw ?? import.meta.env.PROD
  if (shouldRegisterSw && 'serviceWorker' in navigator) {
    window.addEventListener(
      'load',
      () => {
        navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => {
          // 静默降级：不支持或受企业策略限制时不阻塞正常使用
        })
      },
      { once: true },
    )
  }
}

export function usePwaInstall() {
  const canDirectInstall = computed(() => deferredPrompt.value !== null && !isStandalone.value)
  const showDesktopInstallEntry = computed(() => !isStandalone.value && !isInstalled.value)
  const browserKind = computed(() => detectBrowserKind())
  const osKind = computed(() => detectOsKind())

  async function triggerInstall(): Promise<'accepted' | 'dismissed' | 'manual'> {
    const promptEvent = deferredPrompt.value
    if (!promptEvent) return 'manual'
    await promptEvent.prompt()
    const choice = await promptEvent.userChoice
    deferredPrompt.value = null
    if (choice.outcome === 'accepted') {
      isInstalled.value = true
    }
    return choice.outcome
  }

  return {
    isStandalone,
    isInstalled,
    canDirectInstall,
    showDesktopInstallEntry,
    browserKind,
    osKind,
    triggerInstall,
  }
}

/** 仅用于单元测试重置模块级状态 */
export function __resetPwaInstallForTest() {
  if (typeof window !== 'undefined' && initialized) {
    window.removeEventListener('beforeinstallprompt', handleBeforeInstallPrompt)
    window.removeEventListener('appinstalled', handleAppInstalled)
  }
  initialized = false
  deferredPrompt.value = null
  isStandalone.value = false
  isInstalled.value = false
}
