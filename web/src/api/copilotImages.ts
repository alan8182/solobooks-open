/**
 * Copyright (c) 2026 芥子星辰（杭州）智能科技有限公司
 * Licensed under the SoloBooks License v2.0.
 */

/**
 * Copilot 对话临时图片 API。
 * 图片由服务端归一化为 JPEG 副本（TTL 96 小时），这里只传附件 id。
 */
import apiClient from './client'

export interface CopilotImageMeta {
  id: string
  name: string
  width: number
  height: number
  sizeBytes: number
  expiresAt: string
}

export async function uploadCopilotImage(file: File): Promise<CopilotImageMeta> {
  const form = new FormData()
  form.append('file', file)
  const body = (await apiClient.post('/api/copilot/attachments', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 60000,
  })) as unknown as { attachment: CopilotImageMeta }
  return body.attachment
}

export function fetchCopilotImagePreviewBlob(imageId: string): Promise<Blob> {
  return apiClient.get(`/api/copilot/attachments/${encodeURIComponent(imageId)}/preview`, {
    responseType: 'blob',
  })
}

export function deleteCopilotImages(ids: string[]): Promise<{ deleted: number }> {
  const query = ids
    .filter(Boolean)
    .map((id) => `ids=${encodeURIComponent(id)}`)
    .join('&')
  return apiClient.delete(`/api/copilot/attachments${query ? `?${query}` : ''}`) as unknown as Promise<{
    deleted: number
  }>
}
