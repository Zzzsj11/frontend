import type { ShotGenOptions } from '../types'
import type { ImageModelId } from '../generationModels'
import { isH3VideoModel } from '../generationModels'
import { DEFAULT_H3_MODE } from '../mediaConstraints'
import { ApiError } from '../errorBus'
import { apiRequest } from './client'
import { runImageGeneration, waitForRecoverableImage } from '../utils/imageGenerationRecovery'
import { watchGenerationJob, type GenerationJobSnapshot } from '../utils/generationPoller'

interface GenerationJob<T = Record<string, unknown>> {
  id: string
  status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'
  progress: number
  result?: T
  error?: string | null
  created_at?: number
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  return apiRequest<T>(path, init)
}

export const getJob = (id: string) =>
  request<GenerationJob>(`/generations/${encodeURIComponent(id)}`)

export interface WaitForJobOptions {
  /** 切换子项目时经统一注册表 abort，轮询立即停止（后端任务照跑，切回后恢复） */
  signal?: AbortSignal
  onUpdate?: (snapshot: GenerationJobSnapshot) => void
}

/** 经统一轮询调度器等待生成任务完成（全前端共享一个 3s tick，替代独立循环） */
export async function waitForJob<T>(
  id: string,
  timeoutMs = 660_000,
  options: WaitForJobOptions = {},
): Promise<T> {
  return watchGenerationJob<T>(id, {
    signal: options.signal,
    onUpdate: options.onUpdate,
    timeoutMs,
    select: (snapshot: GenerationJobSnapshot) => snapshot.result as T,
  })
}

export async function generateScene(
  prompt: string,
  projectTaskId?: string,
  storyboardLineId?: string,
  ratio: ShotGenOptions['ratio'] = '16:9',
  model?: ImageModelId,
  resolution: NonNullable<ShotGenOptions['imageResolution']> = '1K',
  signal?: AbortSignal,
): Promise<{ imageUrl: string; thumbnailUrl?: string }> {
  const target = prompt ? `场景图 · ${prompt.slice(0, 40)}` : '场景图'
  return runImageGeneration(
    () =>
      request<GenerationJob>('/generations/images', {
        method: 'POST',
        body: JSON.stringify({
          prompt,
          size: ratio,
          resolution,
          n: 1,
          model,
          purpose: 'scene',
          project_task_id: projectTaskId,
          storyboard_line_id: storyboardLineId,
        }),
      }),
    (job) =>
      waitForRecoverableImage(
        job.id,
        (snapshot) => {
          const result = snapshot.result as
            { urls?: string[]; thumbnailUrls?: string[] } | undefined
          const imageUrl = result?.urls?.[0]
          if (!imageUrl) throw new Error('场景生成成功但没有图片')
          return { imageUrl, thumbnailUrl: result.thumbnailUrls?.[0] }
        },
        { signal, target },
      ),
    { signal, target },
  )
}

export async function generateShotVideo(
  prompt: string,
  referenceImageUrl: string | undefined,
  characterImageUrls: string[],
  options: ShotGenOptions,
  projectTaskId?: string,
  storyboardLineId?: string,
  signal?: AbortSignal,
  onSubmitted?: (submittedAt: string) => void,
  onUpdate?: (snapshot: GenerationJobSnapshot) => void,
  retryJobId?: string,
  mockVideo = false,
): Promise<{
  assetId?: string
  coverUrl: string
  coverThumbnailUrl?: string
  videoUrl: string
  duration: number
}> {
  const requestedMode = options.h3Mode ?? DEFAULT_H3_MODE
  const automaticImages = [referenceImageUrl, ...characterImageUrls].filter(Boolean) as string[]
  // 兼容曾以 Ref2VA 作为默认值保存的旧分镜：没有视觉参考时交给后端自动选择 T2VA。
  const mode =
    isH3VideoModel(options.videoModel) &&
    requestedMode === 'reference' &&
    automaticImages.length === 0 &&
    !(options.referenceImageUrls ?? []).length &&
    !(options.referenceVideoUrls ?? []).length &&
    !(options.referenceAudioUrls ?? []).length
      ? 'auto'
      : requestedMode
  const explicitFirst = options.h3FirstFrameUrl || referenceImageUrl
  const imageUrls =
    mode === 'text'
      ? []
      : mode === 'first_frame'
        ? ([explicitFirst].filter(Boolean) as string[])
        : mode === 'first_last'
          ? ([explicitFirst, options.h3LastFrameUrl].filter(Boolean) as string[])
          : Array.from(new Set([...automaticImages, ...(options.referenceImageUrls ?? [])]))
  const includeReferences = mode === 'auto' || mode === 'reference'
  const pendingKey =
    projectTaskId && storyboardLineId
      ? `video-intent:${projectTaskId}:${storyboardLineId}${retryJobId ? `:${retryJobId}` : ''}`
      : null
  const requestId = (pendingKey && localStorage.getItem(pendingKey)) || crypto.randomUUID()
  if (pendingKey) localStorage.setItem(pendingKey, requestId)
  const endpoint = retryJobId
    ? `/generations/videos/${encodeURIComponent(retryJobId)}/retry?request_id=${encodeURIComponent(requestId)}`
    : '/generations/videos'
  const job = await request<GenerationJob>(endpoint, {
    method: 'POST',
    body: retryJobId
      ? undefined
      : JSON.stringify({
          request_id: requestId,
          ...(mockVideo ? { mock: true } : {}),
          prompt,
          duration: options.duration,
          ratio: options.ratio,
          resolution: options.resolution,
          model: options.videoModel,
          image_urls: imageUrls,
          video_urls: includeReferences ? (options.referenceVideoUrls ?? []) : [],
          audio_urls: includeReferences ? (options.referenceAudioUrls ?? []) : [],
          h3_mode: mode,
          h3_audio_usage: options.h3AudioUsage ?? 'reference',
          generate_audio: options.generateAudio ?? false,
          watermark: options.watermark ?? false,
          project_task_id: projectTaskId,
          storyboard_line_id: storyboardLineId,
        }),
  }).catch((error) => {
    if (pendingKey && error instanceof ApiError && error.status === 409)
      localStorage.removeItem(pendingKey)
    throw error
  })
  if (pendingKey) localStorage.removeItem(pendingKey)
  // 以服务端工单创建时间为准；客户端只负责逐秒展示，不自行猜测起点。
  if (job.created_at) onSubmitted?.(new Date(job.created_at * 1000).toISOString())
  const result = await waitForJob<{
    assetId?: string
    coverUrl?: string
    coverThumbnailUrl?: string
    videoUrl: string
    duration: number
  }>(job.id, 7_500_000, { signal, onUpdate })
  return {
    assetId: result.assetId,
    coverUrl: result.coverUrl || referenceImageUrl || '',
    coverThumbnailUrl: result.coverThumbnailUrl,
    videoUrl: result.videoUrl,
    duration: result.duration,
  }
}
