/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { reactive } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import CopilotPage from '@/pages/copilot/index.vue'

// 回归背景：copilot 对话原先只能发文字，用户粘贴/选择单据图片无入口。
// 这条链路的关键约束：图片上传成功前不能发送；图片消息即使没有文字也要发给 agent；
// 历史记录里的图片 id 要随下一轮对话带上；超过 4 张 / 8MB / 不支持的格式要明确提示。
const harness = vi.hoisted(() => ({
  sent: [] as Array<Array<{ role: string; content: string; images?: string[] }>>,
  uploadCopilotImage: vi.fn(),
  fetchCopilotImagePreviewBlob: vi.fn(),
  deleteCopilotImages: vi.fn(async () => ({ deleted: 1 })),
  push: vi.fn(),
  replace: vi.fn(),
  warning: vi.fn(),
  error: vi.fn(),
  success: vi.fn(),
  info: vi.fn(),
  route: { query: {} as Record<string, string> },
  entryStore: null as any,
  loadCopilotChat: vi.fn(() => [] as unknown[]),
  saveCopilotChat: vi.fn(),
  clearCopilotChat: vi.fn(),
}))

vi.mock('@/api/agent', () => ({
  chatAgentStream: vi.fn(async (messages: Array<{ role: string; content: string; images?: string[] }>) => {
    harness.sent.push(messages)
  }),
  listAgentActions: vi.fn(async () => []),
  getAgentAction: vi.fn(async () => null),
}))
vi.mock('@/api/record', () => ({ recordReceipt: vi.fn(), recordSpeech: vi.fn() }))
vi.mock('@/api/usage', () => ({ fetchMyUsage: vi.fn(async () => ({ quota: { planCode: 'trial' } })) }))
vi.mock('@/api/copilotImages', () => ({
  uploadCopilotImage: harness.uploadCopilotImage,
  fetchCopilotImagePreviewBlob: harness.fetchCopilotImagePreviewBlob,
  deleteCopilotImages: harness.deleteCopilotImages,
}))
vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({ currentCompanyId: 'c_test_company', companies: [] }),
}))
vi.mock('@/stores/entry', () => ({ useEntryStore: () => harness.entryStore }))
vi.mock('vue-router', () => ({
  useRoute: () => harness.route,
  useRouter: () => ({ push: harness.push, replace: harness.replace }),
}))
vi.mock('@/utils/copilotChat', () => ({
  loadCopilotChat: harness.loadCopilotChat,
  saveCopilotChat: harness.saveCopilotChat,
  clearCopilotChat: harness.clearCopilotChat,
}))
vi.mock('naive-ui', async (importOriginal) => ({
  ...await importOriginal<typeof import('naive-ui')>(),
  useMessage: () => ({
    warning: harness.warning,
    error: harness.error,
    success: harness.success,
    info: harness.info,
  }),
}))

function mountPage() {
  return mount(CopilotPage, {
    global: {
      stubs: {
        AgentActionCard: true,
        CopilotEvidenceBoard: true,
        NTooltip: true,
      },
    },
  })
}

function imageFile(name: string, type = 'image/png', size = 10): File {
  const file = new File([new Uint8Array(10)], name, { type })
  if (size !== 10) Object.defineProperty(file, 'size', { value: size })
  return file
}

function pasteFiles(wrapper: ReturnType<typeof mountPage>, files: File[]) {
  const event = new Event('paste', { bubbles: true, cancelable: true })
  Object.defineProperty(event, 'clipboardData', {
    value: {
      items: files.map((file) => ({ kind: 'file', getAsFile: () => file })),
    },
  })
  wrapper.find('textarea').element.dispatchEvent(event)
  return event
}

function sendButton(wrapper: ReturnType<typeof mountPage>) {
  const button = wrapper.findAll('button').find((b) => b.text().includes('发送'))
  expect(button).toBeTruthy()
  return button!
}

let uploadSeq = 0

beforeEach(() => {
  uploadSeq = 0
  harness.sent = []
  harness.route.query = {}
  harness.loadCopilotChat.mockReset().mockReturnValue([])
  harness.saveCopilotChat.mockReset()
  harness.clearCopilotChat.mockReset()
  harness.warning.mockReset()
  harness.error.mockReset()
  harness.uploadCopilotImage.mockReset().mockImplementation(async (file: File) => ({
    id: `img_${++uploadSeq}`,
    name: file.name,
    width: 100,
    height: 80,
    sizeBytes: file.size,
    expiresAt: '2026-12-08T00:00:00+00:00',
  }))
  harness.fetchCopilotImagePreviewBlob.mockReset().mockResolvedValue(
    new Blob(['jpeg'], { type: 'image/jpeg' }),
  )
  harness.deleteCopilotImages.mockReset().mockResolvedValue({ deleted: 1 })
  harness.entryStore = reactive({ fetchEntries: vi.fn(async () => {}), monthlyIncome: 0, monthlyExpense: 0, netProfit: 0 })
  setActivePinia(createPinia())
  Object.defineProperty(URL, 'createObjectURL', {
    configurable: true,
    value: vi.fn(() => `blob:copilot-${Math.random().toString(36).slice(2)}`),
  })
  Object.defineProperty(URL, 'revokeObjectURL', {
    configurable: true,
    value: vi.fn(),
  })
})

afterEach(() => {
  vi.clearAllMocks()
})

describe('copilot 对话图片', () => {
  it('粘贴图片后只显示待发送缩略图，无文字也能发送并携带图片 id', async () => {
    const wrapper = mountPage()
    await flushPromises()

    pasteFiles(wrapper, [imageFile('invoice.png')])
    await flushPromises()

    expect(harness.uploadCopilotImage).toHaveBeenCalledTimes(1)
    expect(wrapper.find('.pending-image img').exists()).toBe(true)
    expect(wrapper.find('.pending-image-count').text()).toBe('1/4')
    expect(sendButton(wrapper).attributes('disabled')).toBeUndefined()

    await sendButton(wrapper).trigger('click')
    await flushPromises()

    const payload = harness.sent[0]
    const lastUser = [...payload].reverse().find((m) => m.role === 'user')
    expect(lastUser).toEqual({ role: 'user', content: '', images: ['img_1'] })
    // 图片即使没有文字也要随历史记录持久化，刷新后还能看到
    expect(harness.saveCopilotChat).toHaveBeenCalled()
    const saved = harness.saveCopilotChat.mock.calls.at(-1)?.[1] as Array<Record<string, unknown>>
    expect(saved.find((m) => m.role === 'user')?.images).toEqual([{ id: 'img_1', name: 'invoice.png' }])
    wrapper.unmount()
  })

  it('不支持的格式会明确提示，不会进入待发送列表', async () => {
    const wrapper = mountPage()
    await flushPromises()

    pasteFiles(wrapper, [imageFile('合同.pdf', 'application/pdf')])
    await flushPromises()

    expect(harness.uploadCopilotImage).not.toHaveBeenCalled()
    expect(wrapper.find('.pending-image').exists()).toBe(false)
    expect(harness.warning).toHaveBeenCalledWith(expect.stringContaining('JPG/PNG'))
    wrapper.unmount()
  })

  it('单条消息最多 4 张图片，超出的部分不发起上传', async () => {
    const wrapper = mountPage()
    await flushPromises()

    pasteFiles(wrapper, Array.from({ length: 6 }, (_, i) => imageFile(`p${i}.png`)))
    await flushPromises()

    expect(harness.uploadCopilotImage).toHaveBeenCalledTimes(4)
    expect(wrapper.findAll('.pending-image')).toHaveLength(4)
    expect(wrapper.find('.pending-image-count').text()).toBe('4/4')
    expect(harness.warning).toHaveBeenCalledWith(expect.stringContaining('4 张'))
    wrapper.unmount()
  })

  it('超过 8MB 的单张图片直接拦截，不上传', async () => {
    const wrapper = mountPage()
    await flushPromises()

    pasteFiles(wrapper, [imageFile('huge.png', 'image/png', 9 * 1024 * 1024)])
    await flushPromises()

    expect(harness.uploadCopilotImage).not.toHaveBeenCalled()
    expect(wrapper.find('.pending-image').exists()).toBe(false)
    expect(harness.error).toHaveBeenCalledWith(expect.stringContaining('8MB'))
    wrapper.unmount()
  })

  it('HEIC 以扩展名识别并上传，交给服务端归一化', async () => {
    const wrapper = mountPage()
    await flushPromises()

    pasteFiles(wrapper, [imageFile('photo.HEIC', '')])
    await flushPromises()

    expect(harness.uploadCopilotImage).toHaveBeenCalledTimes(1)
    expect(wrapper.find('.pending-image-count').text()).toBe('1/4')
    wrapper.unmount()
  })

  it('移除待发送图片会释放缩略图并删除服务端临时文件', async () => {
    const wrapper = mountPage()
    await flushPromises()

    pasteFiles(wrapper, [imageFile('invoice.png')])
    await flushPromises()
    await wrapper.find('.pending-image-remove').trigger('click')
    await flushPromises()

    expect(wrapper.find('.pending-image').exists()).toBe(false)
    expect(harness.deleteCopilotImages).toHaveBeenCalledWith(['img_1'])
    wrapper.unmount()
  })

  it('恢复历史记录时按 id 拉取预览，图片消息不渲染空气泡，下一轮仍带上历史图片', async () => {
    harness.loadCopilotChat.mockReturnValue([
      { role: 'user', content: '', images: [{ id: 'img_hist', name: '历史发票.jpg' }] },
      { role: 'assistant', content: '这张发票金额 100 元。' },
    ])
    const wrapper = mountPage()
    await flushPromises()

    expect(harness.fetchCopilotImagePreviewBlob).toHaveBeenCalledWith('img_hist')
    expect(wrapper.find('.msg-images img').exists()).toBe(true)
    // 根因回归：图片消息没有文字时不能留下空的气泡
    expect(wrapper.find('.message.user .msg-bubble').exists()).toBe(false)

    await wrapper.find('textarea').setValue('按这张发票记账')
    await sendButton(wrapper).trigger('click')
    await flushPromises()

    const payload = harness.sent[0]
    expect(payload[0]).toEqual({ role: 'user', content: '', images: ['img_hist'] })
    wrapper.unmount()
  })

  it('图片消息失败后重试，不产生第二条相同提问', async () => {
    const { chatAgentStream } = await import('@/api/agent')
    const stream = vi.mocked(chatAgentStream)
    stream.mockRejectedValueOnce(new Error('连接中断，请稍后重试。'))

    const wrapper = mountPage()
    await flushPromises()

    pasteFiles(wrapper, [imageFile('invoice.png')])
    await flushPromises()
    await sendButton(wrapper).trigger('click')
    await flushPromises()

    expect(harness.sent).toHaveLength(0)
    const retry = wrapper.find('.retry-inline-btn')
    expect(retry.exists()).toBe(true)

    await retry.trigger('click')
    await flushPromises()

    expect(harness.sent).toHaveLength(1)
    const lastUser = [...harness.sent[0]].reverse().find((m) => m.role === 'user')
    expect(lastUser).toEqual({ role: 'user', content: '', images: ['img_1'] })
    expect(wrapper.findAll('.message.user')).toHaveLength(1)
    wrapper.unmount()
  })
})
