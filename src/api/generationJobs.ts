import type { ShotGenOptions } from '../types'
import * as mediaGen from './mediaGen'
import { DEFAULT_IMAGE_MODEL, DEFAULT_VIDEO_MODEL } from '../generationModels'
import { apiRequest } from './client'

/** GET /api/tasks/{id}/generations/active — 任务下仍在排队/执行中的媒体生成任务（刷新后恢复等待态） */
export const fetchActiveGenerations = (taskId: string) =>
  apiRequest<
    Array<{
      id: string
      kind: 'image' | 'video' | 'storyboard_line'
      storyboardLineId: string | null
      createdAt: string
      providerSubmittedAt?: string | null
      phase?: string
      error?: string | null
    }>
  >(`/tasks/${taskId}/generations/active`)

/** 按任务 ID 恢复媒体生成任务的轮询等待（页面刷新后续跑；成功时资产已由后端落库） */
export const waitGenerationJob = (
  id: string,
  signal?: AbortSignal,
  timeoutMs = 660_000,
  onUpdate?: (snapshot: import('../utils/generationPoller').GenerationJobSnapshot) => void,
) => mediaGen.waitForJob(id, timeoutMs, { signal, onUpdate })

export const getGenerationJob = (id: string) => mediaGen.getJob(id)

export const acknowledgeGenerationResults = (ids: string[]) =>
  ids.length
    ? apiRequest<{ observed: number }>('/generations/observed', {
        method: 'POST',
        headers: { 'X-Polling': '1' },
        body: JSON.stringify({ ids }),
      })
    : Promise.resolve({ observed: 0 })

/** POST /api/scene/generate — 根据场景提示词生成分镜的背景场景图 */
export async function generateSceneImage(
  scenePrompt: string,
  _index: number,
  _variant: number,
  projectTaskId?: string,
  storyboardLineId?: string,
  ratio: ShotGenOptions['ratio'] = '16:9',
  imageModel?: ShotGenOptions['imageModel'],
  resolution: NonNullable<ShotGenOptions['imageResolution']> = '1K',
  signal?: AbortSignal,
): Promise<{ imageUrl: string; thumbnailUrl?: string }> {
  return mediaGen.generateScene(
    scenePrompt,
    projectTaskId,
    storyboardLineId,
    ratio,
    imageModel,
    resolution,
    signal,
  )
}

/** POST /api/shot/generate-video — 根据场景 + 分镜提示词 + 出演角色（可空/可多人）+ 生成参数（清晰度/时长/画幅）生成分镜视频片段 */
export async function generateShotVideo(
  scenePrompt: string,
  shotPrompt: string,
  characterImageUrls: string[],
  _index: number,
  _variant: number,
  options?: ShotGenOptions,
  referenceImageUrl?: string,
  projectTaskId?: string,
  storyboardLineId?: string,
  signal?: AbortSignal,
  onSubmitted?: (submittedAt: string) => void,
  onUpdate?: (snapshot: import('../utils/generationPoller').GenerationJobSnapshot) => void,
  retryJobId?: string,
  mockVideo = false,
): Promise<{
  assetId?: string
  coverUrl: string
  coverThumbnailUrl?: string
  videoUrl: string
  duration: number
}> {
  return mediaGen.generateShotVideo(
    shotPrompt || scenePrompt,
    referenceImageUrl,
    characterImageUrls,
    options ?? {
      resolution: '720p',
      duration: 5,
      ratio: '16:9',
      imageModel: DEFAULT_IMAGE_MODEL,
      videoModel: DEFAULT_VIDEO_MODEL,
      generateAudio: false,
      watermark: false,
    },
    projectTaskId,
    storyboardLineId,
    signal,
    onSubmitted,
    onUpdate,
    retryJobId,
    mockVideo,
  )
}

export interface VideoBatchItem {
  request_id?: string
  prompt: string
  duration: number
  ratio: ShotGenOptions['ratio']
  resolution: ShotGenOptions['resolution']
  model: string
  image_urls?: string[]
  video_urls?: string[]
  audio_urls?: string[]
  generate_audio?: boolean
  watermark?: boolean
  project_task_id: string
  storyboard_line_id: string
}

export const submitVideoGenerationsBatch = (items: VideoBatchItem[]) =>
  apiRequest<{ count: number; jobs: Array<Record<string, unknown>> }>('/generations/videos/batch', {
    method: 'POST',
    body: JSON.stringify({ items }),
  })

export interface TaskVideoModelPlan {
  channel?: string | null
  generationPreferences?: import('../stores/generationPreferences').GenerationPreferences
  taskId: string
  model: string
  modelName: string
  count: number
  adjustments: string[]
  blockers: string[]
  previewToken: string
  lines: Array<{ id: string; shotOptions: ShotGenOptions }>
  applied: boolean
  task?: { storyboardConfig: Record<string, unknown> }
}

export const changeTaskVideoModel = (
  taskId: string,
  model: string,
  previewToken?: string,
  channel: string | null = null,
) =>
  apiRequest<TaskVideoModelPlan>(`/tasks/${taskId}/video-model`, {
    method: 'POST',
    body: JSON.stringify({
      model,
      channel,
      apply: Boolean(previewToken),
      preview_token: previewToken,
    }),
  })
