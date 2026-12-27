/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  __resetPwaInstallForTest,
  detectBrowserKind,
  detectOsKind,
  initPwaInstall,
  usePwaInstall,
  type BeforeInstallPromptEvent,
} from '@/composables/usePwaInstall'

describe('usePwaInstall & PWA static assets', () => {
  afterEach(() => {
    __resetPwaInstallForTest()
    vi.restoreAllMocks()
  })

  it('detects common desktop browsers and OS accurately', () => {
    expect(
      detectBrowserKind(
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0',
      ),
    ).toBe('edge')
    expect(
      detectBrowserKind(
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
      ),
    ).toBe('chrome')
    expect(
      detectBrowserKind(
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15',
      ),
    ).toBe('safari')

    expect(detectOsKind('MacIntel', '')).toBe('mac')
    expect(detectOsKind('Win32', '')).toBe('windows')
  })

  it('captures beforeinstallprompt and completes direct install flow', async () => {
    initPwaInstall({ registerSw: false })
    const { canDirectInstall, showDesktopInstallEntry, triggerInstall } = usePwaInstall()

    expect(canDirectInstall.value).toBe(false)
    expect(showDesktopInstallEntry.value).toBe(true)

    const promptMock = vi.fn().mockResolvedValue(undefined)
    const event = new Event('beforeinstallprompt', { cancelable: true }) as BeforeInstallPromptEvent
    event.prompt = promptMock
    event.userChoice = Promise.resolve({ outcome: 'accepted', platform: 'web' })

    window.dispatchEvent(event)
    expect(event.defaultPrevented).toBe(true)
    expect(canDirectInstall.value).toBe(true)

    const result = await triggerInstall()
    expect(promptMock).toHaveBeenCalledTimes(1)
    expect(result).toBe('accepted')
    expect(canDirectInstall.value).toBe(false)
    expect(showDesktopInstallEntry.value).toBe(false)
  })

  it('hides install entry when appinstalled fires or running in standalone mode', () => {
    initPwaInstall({ registerSw: false })
    const { showDesktopInstallEntry } = usePwaInstall()
    expect(showDesktopInstallEntry.value).toBe(true)

    window.dispatchEvent(new Event('appinstalled'))
    expect(showDesktopInstallEntry.value).toBe(false)
  })

  it('ships valid manifest.webmanifest with 192 & 512 icons and standalone display', () => {
    const manifestPath = resolve(__dirname, '../../public/manifest.webmanifest')
    const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'))
    expect(manifest.display).toBe('standalone')
    expect(manifest.start_url).toBe('/console?source=pwa')
    const sizes = manifest.icons.map((i: { sizes: string }) => i.sizes)
    expect(sizes).toContain('192x192')
    expect(sizes).toContain('512x512')
  })

  it('ships safe zero-business-cache Service Worker', () => {
    const swPath = resolve(__dirname, '../../public/sw.js')
    const sw = readFileSync(swPath, 'utf8')
    expect(sw).toContain('skipWaiting')
    expect(sw).toContain("event.request.mode !== 'navigate'")
    expect(sw).not.toContain('cache.put')
  })
})
