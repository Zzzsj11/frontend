import type { DigitalHuman } from '../types'
import { apiRequest } from './client'

/** GET /api/digital-humans — 工作区首屏可请求人物摘要。 */
export async function fetchDigitalHumans(summary = false): Promise<DigitalHuman[]> {
  return apiRequest<DigitalHuman[]>(summary ? '/digital-humans?summary=true' : '/digital-humans')
}

export const createDigitalHuman = (input: {
  sourceJobId?: string
  name: string
  styleId?: string
  description: string
  avatar: string
  thumbnail?: string
  avatarPrompt?: string
  source: 'uploaded' | 'generated'
}) =>
  apiRequest<DigitalHuman>('/digital-humans', {
    method: 'POST',
    body: JSON.stringify({
      name: input.name,
      source_job_id: input.sourceJobId,
      style_id: input.styleId,
      description: input.description,
      avatar_url: input.avatar,
      avatar_thumbnail_url: input.thumbnail,
      avatar_prompt: input.avatarPrompt || '',
      source: input.source,
    }),
  })

export const updateDigitalHuman = (id: string, input: Record<string, unknown>) =>
  apiRequest<DigitalHuman>(`/digital-humans/${id}`, {
    method: 'PATCH',
    body: JSON.stringify(input),
  })

export const deleteDigitalHuman = (id: string) =>
  apiRequest(`/digital-humans/${id}`, { method: 'DELETE' })

export const fetchDigitalHumanStyles = () =>
  apiRequest<Array<{ id: string; name: string; scope: string; readOnly: boolean }>>(
    '/digital-human-styles',
  )

export const createDigitalHumanStyle = (name: string) =>
  apiRequest<{ id: string; name: string }>('/digital-human-styles', {
    method: 'POST',
    body: JSON.stringify({ name }),
  })

export const renameDigitalHumanStyle = (id: string, name: string) =>
  apiRequest<{ id: string; name: string }>(`/digital-human-styles/${id}`, {
    method: 'PATCH',
    body: JSON.stringify({ name }),
  })

export const deleteDigitalHumanStyle = (id: string) =>
  apiRequest(`/digital-human-styles/${id}`, { method: 'DELETE' })

/**
 * Data URL 是页面内存中的图片，不应通过 fetch 读取：生产 CSP 的 connect-src
 * 不允许 data:，浏览器会在上传请求发出前抛出 `Failed to fetch`。
 */
export function dataUrlToBlob(dataUrl: string): Blob {
  const comma = dataUrl.indexOf(',')
  if (comma < 0 || !dataUrl.startsWith('data:')) throw new TypeError('无效的图片数据')
  const metadata = dataUrl.slice(5, comma)
  const encoded = dataUrl.slice(comma + 1)
  const base64 = metadata.endsWith(';base64')
  const mimeType = metadata.replace(/;base64$/, '') || 'application/octet-stream'
  const binary = base64 ? atob(encoded) : decodeURIComponent(encoded)
  const bytes = Uint8Array.from(binary, (char) => char.charCodeAt(0))
  return new Blob([bytes], { type: mimeType })
}

export async function uploadDataUrl(
  dataUrl: string,
  filename: string,
): Promise<{ url: string; thumbnailUrl?: string }> {
  const blob = dataUrlToBlob(dataUrl)
  const form = new FormData()
  form.append('file', blob, filename)
  return apiRequest<{ url: string; thumbnailUrl?: string }>('/uploads?category=digital-humans', {
    method: 'POST',
    body: form,
  })
}
