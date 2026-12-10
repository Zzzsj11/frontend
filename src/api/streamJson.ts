import { openApiStream } from './client'

/** 只交付完整的 JSON 事件；重连与终态判定由各业务订阅决定。 */
export async function* readJsonEvents<T>(path: string, signal?: AbortSignal): AsyncGenerator<T> {
  const response = await openApiStream(path, signal, true, { 'X-Polling': '1' })
  if (!response.body) throw new Error('浏览器不支持实时进度流')
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) return
      buffer += decoder.decode(value, { stream: true })
      const frames = buffer.split(/\r?\n\r?\n/)
      buffer = frames.pop() ?? ''
      for (const frame of frames) {
        const data = frame
          .split(/\r?\n/)
          .filter((line) => line.startsWith('data:'))
          .map((line) => line.slice(5).replace(/^ /, ''))
          .join('\n')
        if (!data) continue
        let payload: T
        try {
          payload = JSON.parse(data) as T
        } catch {
          continue
        }
        yield payload
      }
    }
  } finally {
    try {
      await reader.cancel()
    } finally {
      reader.releaseLock()
    }
  }
}
