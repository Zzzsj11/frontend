import type { StoryboardBatchProgress } from '../types'
import { apiRequest } from './client'

export function fetchStoryboardBatchProgress(taskId: string, signal: AbortSignal) {
  return apiRequest<StoryboardBatchProgress>(
    `/tasks/${encodeURIComponent(taskId)}/storyboard-batch-progress`,
    { signal, headers: { 'X-Polling': '1' } },
    true,
    [403, 404],
  )
}
