import type {
  ProjectAudio,
  ShotGenOptions,
  GeneralStoryboardOptions,
  GeneralStoryboardRequest,
  RandomGeneralStoryboardRequest,
  GeneralStoryboardResult,
} from '../types'
import { ApiError } from '../errorBus'
import { apiRequest } from './client'

/** ASS 上传响应：标题、阵容与时间轴拆分结果 */
export interface MagicScript {
  title: string
  cast: string[]
  /** 两阶段流程：上传仅完成时间轴拆分（parsed），大纲由独立端点生成 */
  status?: string
  projectAudio?: ProjectAudio
  lines: Array<{
    id?: string
    lyrics: string
    scenePrompt: string
    shotPrompt: string
    digitalHumanIds: string[]
    plannedDuration?: number
    shotOptions?: ShotGenOptions
    shotType?: 'empty' | 'character'
    generationStatus?: 'pending' | 'running' | 'succeeded' | 'failed'
    /** ASS 时间轴起止时间（秒） */
    start?: number
    end?: number
  }>
}

/** POST /api/script/magic 的请求参数（规划为 multipart/form-data） */
export interface MagicScriptRequest {
  projectId?: string
  /** 歌曲编号 */
  songId: string
  /** 歌词字幕 .ass 文件 */
  assFile: File
  /** 可选整首审核音轨；仅用于前端审核播放。 */
  audioFile?: File
  /** 从已有数字人角色库选择的角色 id（可空/可多选） */
  digitalHumanIds?: string[]
  /** 额外要求（可空） */
  extraRequirement?: string
  ratio: ShotGenOptions['ratio']
  resolution: ShotGenOptions['resolution']
  imageModel: ShotGenOptions['imageModel']
  imageResolution?: NonNullable<ShotGenOptions['imageResolution']>
  videoModel: ShotGenOptions['videoModel']
}

/** POST /api/script/magic — 根据歌曲编号 + ass 字幕 + 已选角色生成一套 MV 脚本 */
export async function generateMagicScript(
  req?: MagicScriptRequest,
): Promise<MagicScript & { taskId: string }> {
  if (!req) throw new Error('缺少 ASS 视频参数')
  if (!req.projectId) throw new Error('请先选择歌曲项目')
  const form = new FormData()
  form.append('song_id', req.songId)
  form.append('project_id', req.projectId)
  form.append('ass_file', req.assFile)
  if (req.audioFile) form.append('audio_file', req.audioFile)
  form.append('digital_human_ids', JSON.stringify(req.digitalHumanIds ?? []))
  form.append('extra_requirement', req.extraRequirement ?? '')
  form.append('ratio', req.ratio)
  form.append('resolution', req.resolution)
  form.append('image_model', req.imageModel)
  form.append('image_resolution', req.imageResolution ?? '1K')
  form.append('video_model', req.videoModel)
  return apiRequest<MagicScript & { taskId: string }>('/storyboards/ass', {
    method: 'POST',
    body: form,
  })
}

/** 通用分镜的可选项 —— 由后端组装（管理后台「通用分类」可配） */
export async function fetchGeneralStoryboardOptions(): Promise<GeneralStoryboardOptions> {
  return apiRequest<GeneralStoryboardOptions>('/storyboards/general/options')
}

// 用项目与请求内容区分生成意图；网络断开后重试同一表单可找回已受理批次。
async function createStoryboardBatch(
  path: string,
  payload: object,
): Promise<GeneralStoryboardResult> {
  const body = JSON.stringify(payload)
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(body))
  const fingerprint = Array.from(new Uint8Array(digest), (n) =>
    n.toString(16).padStart(2, '0'),
  ).join('')
  const storageKey = `mv:storyboard-intent:${path}:${fingerprint}`
  const key = sessionStorage.getItem(storageKey) ?? crypto.randomUUID()
  sessionStorage.setItem(storageKey, key)
  try {
    const result = await apiRequest<GeneralStoryboardResult>(`${path}?compact=true`, {
      method: 'POST',
      headers: { 'Idempotency-Key': key },
      body,
    })
    sessionStorage.removeItem(storageKey)
    return result
  } catch (error) {
    if (
      error instanceof ApiError &&
      error.status &&
      error.status >= 400 &&
      error.status < 500 &&
      error.status !== 408
    )
      sessionStorage.removeItem(storageKey)
    throw error
  }
}

export async function generateGeneralStoryboard(
  req: GeneralStoryboardRequest,
): Promise<GeneralStoryboardResult> {
  if (!req.projectId) throw new Error('请先选择歌曲项目')
  return createStoryboardBatch(`/projects/${req.projectId}/storyboards/general`, {
    genre: req.genre,
    secondary_category: req.secondaryCategory,
    tertiary_category: req.tertiaryCategory,
    season: req.season,
    gender: req.gender,
    age_group: req.ageGroup,
    visual_style: req.visualStyle,
    ratio: req.ratio,
    resolution: req.resolution,
    image_model: req.imageModel,
    image_resolution: req.imageResolution ?? '1K',
    video_model: req.videoModel,
    empty_shot_count: req.emptyShotCount,
    character_shot_count: req.characterShotCount,
    total_duration: req.totalDuration,
    group_count: req.groupCount ?? 1,
    digital_human_ids: req.digitalHumanIds ?? [],
    extra_requirement: req.extraRequirement ?? '',
    overall_prompt: req.extraRequirement ?? '',
  })
}

export async function generateRandomGeneralStoryboard(
  req: RandomGeneralStoryboardRequest,
): Promise<GeneralStoryboardResult> {
  if (!req.projectId) throw new Error('请先选择歌曲项目')
  return createStoryboardBatch(`/projects/${req.projectId}/storyboards/general/random`, {
    genre: req.genre,
    secondary_category: req.secondaryCategory,
    tertiary_category: req.tertiaryCategory,
    ratio: req.ratio,
    resolution: req.resolution,
    video_model: req.videoModel,
    empty_shot_count: req.emptyShotCount,
    character_shot_count: req.characterShotCount,
    total_duration: req.totalDuration,
    group_count: req.groupCount ?? 1,
    extra_requirement: req.extraRequirement ?? '',
  })
}
