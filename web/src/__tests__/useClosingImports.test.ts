/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import { useClosingImports } from '@/pages/closing-wizard/composables/useClosingImports'

const mocks = vi.hoisted(() => ({
  error: vi.fn(),
  warning: vi.fn(),
  success: vi.fn(),
  post: vi.fn(),
}))

vi.mock('naive-ui', async (importOriginal) => ({
  ...await importOriginal<typeof import('naive-ui')>(),
  useMessage: () => ({
    error: mocks.error,
    warning: mocks.warning,
    success: mocks.success,
    info: vi.fn(),
  }),
}))

vi.mock('@/composables/backfillConfirm', () => ({
  useBackfillConfirm: () => ({ withBackfill: (fn: any) => fn(false, null) }),
  isBackfillCancelled: () => false,
}))

vi.mock('@/api/client', () => ({
  default: { post: mocks.post, get: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}))

describe('useClosingImports processBankFile loading 复位回归', () => {
  beforeEach(() => {
    mocks.error.mockReset()
    mocks.warning.mockReset()
    mocks.success.mockReset()
    mocks.post.mockReset()
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('file.arrayBuffer() 抛错时关闭 loading 并给出错误提示', async () => {
    const loading = ref(false)
    const { processBankFile } = useClosingImports({
      month: ref('2026-10'),
      loading,
      entryStore: {} as any,
      reloadAll: vi.fn(),
    })

    const unreadableFile = {
      name: 'bank.xlsx',
      arrayBuffer: () => Promise.reject(new Error('文件不可读')),
    } as unknown as File

    await processBankFile(unreadableFile)

    expect(loading.value).toBe(false)
    expect(mocks.error).toHaveBeenCalledWith('文件不可读')
    expect(mocks.post).not.toHaveBeenCalled()
  })

  it('回退 FileReader 触发 onerror 时同样关闭 loading（防止永久转圈）', async () => {
    class FailingFileReader {
      error: Error | null = new Error('磁盘读取失败')
      onload: ((ev: ProgressEvent<FileReader>) => void) | null = null
      onerror: (() => void) | null = null
      onabort: (() => void) | null = null
      readAsArrayBuffer() {
        queueMicrotask(() => this.onerror?.())
      }
    }
    vi.stubGlobal('FileReader', FailingFileReader)

    const loading = ref(false)
    const { processBankFile } = useClosingImports({
      month: ref('2026-10'),
      loading,
      entryStore: {} as any,
      reloadAll: vi.fn(),
    })

    const legacyFile = { name: 'bank.csv' } as unknown as File

    await processBankFile(legacyFile)

    expect(loading.value).toBe(false)
    expect(mocks.error).toHaveBeenCalledWith('磁盘读取失败')
    expect(mocks.post).not.toHaveBeenCalled()
  })
})
