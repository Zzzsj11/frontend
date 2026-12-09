import type {
  DigitalHuman,
  GeneralStoryboardOptions,
  GeneralStoryboardRequest,
  GeneralStoryboardResult,
  RandomGeneralStoryboardRequest,
  MaterialExport,
  OutlineFailedSegment,
  OutlinePlannedLine,
  OutlineProgress,
  ScriptLine,
  ShotGenOptions,
  SongProject,
  ProjectAudio,
  StoryBible,
} from '../types'
import * as mediaGen from './mediaGen'
import { ApiError } from '../errorBus'
import { apiRequest, openApiStream } from './client'
import { DEFAULT_IMAGE_MODEL, DEFAULT_VIDEO_MODEL } from '../generationModels'

/**
 * 领域 API 门面 —— 镜像后端 domain 路由（backend/app/domain.py）：
 *  GET  /api/projects              -> fetchSongProjects
 *  GET  /api/tasks/{id}            -> fetchSongScript
 *  GET  /api/tasks/{id}/generations/active -> fetchActiveGenerations
 *  POST /api/projects              -> createSongProject
 *  GET  /api/digital-humans        -> fetchDigitalHumans
 *  POST /api/storyboards/ass       -> generateMagicScript
 *  POST /api/scene/generate        -> generateSceneImage（经 mediaGen 轮询任务）
 *  POST /api/shot/generate-video   -> generateShotVideo（经 mediaGen 轮询任务）
 *  配音接口见 ./voice.ts（占位实现，待后端接入）
 */

/** GET /api/songs — 歌曲项目列表（侧边栏目录，一个目录处理一首歌曲） */
export async function fetchSongProjects(polling = false): Promise<SongProject[]> {
  const projects: SongProject[] = []
  const seen = new Set<string>()
  let offset = 0
  for (;;) {
    const path = offset ? `/projects?offset=${offset}` : '/projects'
    const page = await apiRequest<SongProject[]>(
      path,
      polling ? { headers: { 'X-Polling': '1' } } : {},
    )
    const before = projects.length
    for (const project of page) {
      if (!seen.has(project.id)) {
        seen.add(project.id)
        projects.push(project)
      }
    }
    if (page.length < 100 || projects.length === before) return projects
    offset += page.length
  }
}

/** GET /api/songs/{id}/script — 载入某首歌曲的分镜脚本与角色阵容。
 *  固定 history=0 裁剪响应：每行只回传当前选用资产 + 历史版本计数，
 *  完整历史在打开分镜详情弹窗时经 fetchStoryboardLine 懒加载（P2 切换路径瘦身）。 */
export async function fetchSongScript(
  taskId: string,
  polling = false,
): Promise<{
  cast: string[]
  lines: ScriptLine[]
  storyboardType: string
  storyboardConfig?: Record<string, unknown>
  projectAudio?: ProjectAudio
  storyBible?: StoryBible
  status: string
  outlineProgress?: Record<string, unknown>
}> {
  const task = await apiRequest<{
    cast: string[]
    storyboardType: string
    status: string
    storyboardConfig?: { storyBible?: StoryBible; outlineProgress?: Record<string, unknown> }
    projectAudio?: ProjectAudio
    lines: Array<Record<string, unknown>>
  }>(`/tasks/${taskId}?history=0`, polling ? { headers: { 'X-Polling': '1' } } : {})
  return {
    cast: task.cast,
    storyboardType: task.storyboardType,
    status: task.status,
    storyboardConfig: task.storyboardConfig,
    projectAudio: task.projectAudio,
    storyBible: task.storyboardConfig?.storyBible,
    outlineProgress: task.storyboardConfig?.outlineProgress,
    lines: task.lines.map(mapScriptLine),
  }
}

/** 服务端单行 JSON → 前端 ScriptLine（history=0 时 shotAssets 仅含当前选用） */
function mapScriptLine(item: Record<string, unknown>): ScriptLine {
  const sceneAssets =
    (item.sceneAssets as Array<{
      id: string
      imageUrl: string
      originalImageUrl?: string
      isCurrent: boolean
    }>) || []
  const shotAssets =
    (item.shotAssets as Array<{
      id: string
      coverUrl: string
      originalCoverUrl?: string
      videoUrl: string
      generationJobId?: string
      generationElapsedSeconds?: number
      duration: number
      model?: string
      isCurrent: boolean
    }>) || []
  const currentScene = sceneAssets.find((a) => a.isCurrent)
  const currentShot = shotAssets.find((a) => a.isCurrent)
  return {
    id: String(item.id),
    source: item.source as ScriptLine['source'],
    shotType: item.shotType as ScriptLine['shotType'],
    originalPrompt: item.originalPrompt as string | undefined,
    optimizedPrompt: item.optimizedPrompt as string | undefined,
    referenceMedia: item.referenceMedia as ScriptLine['referenceMedia'],
    optimizerProvider: item.optimizerProvider as ScriptLine['optimizerProvider'],
    optimizationTaskId: item.optimizationTaskId as string | undefined,
    plannedDuration: item.plannedDuration as number | undefined,
    start: item.start as number | undefined,
    end: item.end as number | undefined,
    lyrics: String(item.lyrics || ''),
    lyricsZh: item.lyricsZh as string | undefined,
    scenePrompt: String(item.scenePrompt || ''),
    shotPrompt: String(item.shotPrompt || ''),
    digitalHumanIds: item.digitalHumanIds as string[],
    shotOptions: item.shotOptions as ScriptLine['shotOptions'],
    generationStatus: item.generationStatus as ScriptLine['generationStatus'],
    generationError: item.generationError as string | undefined,
    generationErrorSummary: item.generationErrorSummary as string | undefined,
    generationJobId: item.generationJobId as string | undefined,
    generationStartedAt: item.generationStartedAt as string | undefined,
    generationFailedAt: item.generationFailedAt as string | undefined,
    generationAttempt: Number(item.generationAttempt || 0),
    manual: item.source === 'manual' || item.source === 'creative',
    voice: { status: 'none' },
    scene: {
      status: sceneAssets.length ? 'done' : 'none',
      imageUrl: currentScene?.imageUrl,
      originalImageUrl: currentScene?.originalImageUrl,
    },
    shot: {
      status: shotAssets.length ? 'done' : 'none',
      imageUrl: currentShot?.coverUrl,
      assets: shotAssets.map((a) => ({
        ...a,
        digitalHumanIds: item.digitalHumanIds as string[],
      })),
      currentAssetId: currentShot?.id,
      // 响应裁剪时服务端回传历史版本总数；未裁剪（单行端点）时即实际长度
      assetCount: Number(item.shotAssetCount ?? shotAssets.length),
    },
  }
}

/** GET /api/tasks/{taskId}/storyboard-lines/{lineId} — 单行全量（含完整资产历史）：生成落定增量合并 / 详情弹窗懒加载历史版本 */
export async function fetchStoryboardLine(taskId: string, lineId: string): Promise<ScriptLine> {
  const item = await apiRequest<Record<string, unknown>>(
    `/tasks/${taskId}/storyboard-lines/${lineId}`,
    { headers: { 'X-Polling': '1' } },
  )
  return mapScriptLine(item)
}

export const selectCurrentShot = (lineId: string, assetId: string) =>
  apiRequest<{ lineId: string; assetId: string }>(
    `/storyboard-lines/${encodeURIComponent(lineId)}/current-shot/${encodeURIComponent(assetId)}`,
    { method: 'PUT' },
  )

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

/** POST /api/songs — 新建空歌曲项目，用户随后选择 ASS 分镜或通用分镜 */
export async function createSongProject(name: string): Promise<SongProject> {
  return apiRequest<SongProject>('/projects', { method: 'POST', body: JSON.stringify({ name }) })
}

/** GET /api/assets/digital-humans — 数字人资产列表 */
export async function fetchDigitalHumans(): Promise<DigitalHuman[]> {
  return apiRequest<DigitalHuman[]>('/digital-humans')
}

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

export const updateSongProject = (id: string, name: string) =>
  apiRequest(`/projects/${id}`, { method: 'PATCH', body: JSON.stringify({ name }) })
export const deleteSongProject = (id: string) => apiRequest(`/projects/${id}`, { method: 'DELETE' })
export const reorderProjects = (order: string[]) =>
  apiRequest('/projects/reorder', { method: 'PATCH', body: JSON.stringify({ order }) })
export const reorderProjectTasks = (projectId: string, order: string[]) =>
  apiRequest(`/projects/${projectId}/tasks/reorder`, {
    method: 'PATCH',
    body: JSON.stringify({ order }),
  })
export const updateSongTask = (id: string, title: string) =>
  apiRequest(`/tasks/${id}`, { method: 'PATCH', body: JSON.stringify({ title }) })
export const deleteSongTask = (id: string) => apiRequest(`/tasks/${id}`, { method: 'DELETE' })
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
export const exportVideo = (taskId: string) =>
  apiRequest<MaterialExport>(`/tasks/${taskId}/video-exports`, { method: 'POST' })
export const exportMaterials = (taskId: string) =>
  apiRequest<MaterialExport>(`/tasks/${taskId}/material-exports`, { method: 'POST' })
export const exportProjectMaterials = (projectId: string, signal: AbortSignal) =>
  apiRequest<MaterialExport[]>(
    `/projects/${projectId}/material-exports`,
    { method: 'POST', signal },
    true,
    [409, 429],
  )
export const fetchProjectMaterialExports = (projectId: string, signal: AbortSignal) =>
  apiRequest<MaterialExport[]>(
    `/projects/${projectId}/material-exports?include_active_bundle=true&include_cancelled_bundle=true`,
    {
      signal,
      headers: { 'X-Polling': '1' },
    },
  )
export const cancelProjectMaterialExports = (
  projectId: string,
  batchId: string,
  signal: AbortSignal,
) =>
  apiRequest<MaterialExport[]>(
    `/projects/${projectId}/material-exports/${encodeURIComponent(batchId)}/cancel`,
    { method: 'POST', signal },
  )
export const bundleProjectMaterials = (projectId: string, signal: AbortSignal) =>
  apiRequest<MaterialExport>(
    `/projects/${projectId}/material-exports/bundle`,
    { method: 'POST', signal },
    true,
    [409, 429],
  )
export const materialDownload = (exportId: string, signal?: AbortSignal) =>
  apiRequest<{ url: string }>(`/material-exports/${encodeURIComponent(exportId)}/download`, {
    signal,
  })
export const fetchMaterialExports = (taskId: string) =>
  apiRequest<MaterialExport[]>(`/tasks/${taskId}/material-exports`)
export const fetchMaterialExport = (exportId: string, signal?: AbortSignal) =>
  apiRequest<MaterialExport>(`/material-exports/${exportId}`, {
    signal,
    headers: { 'X-Polling': '1' },
  })
/** GET /api/tasks/{id}/storyboard-outline/events — 大纲生成进度 SSE 流，终态（status 离开 outlining）后服务端关闭 */
export async function streamStoryboardOutline(
  taskId: string,
  onEvent: (event: { taskId: string; status: string; progress: OutlineProgress }) => void,
  signal?: AbortSignal,
): Promise<void> {
  const response = await openApiStream(
    `/tasks/${taskId}/storyboard-outline/events`,
    signal,
    true,
    // SSE 长连接：duration_ms 等于整个订阅时长，全量日志跳过
    { 'X-Polling': '1' },
  )
  if (!response.body) throw new Error('浏览器不支持实时进度流')
  const reader = response.body.getReader(),
    decoder = new TextDecoder()
  let buffer = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    const events = buffer.split('\n\n')
    buffer = events.pop() || ''
    for (const event of events) {
      const raw = event
        .split('\n')
        .find((line) => line.startsWith('data: '))
        ?.slice(6)
      if (!raw) continue
      const payload = parseStreamEvent(raw) as {
        type: string
        taskId: string
        status: string
        progress: OutlineProgress
      }
      if (
        payload?.type === 'outline' &&
        typeof payload.taskId === 'string' &&
        typeof payload.status === 'string' &&
        payload.progress &&
        typeof payload.progress === 'object'
      )
        onEvent(payload)
    }
  }
}

export async function streamMaterialExport(
  exportId: string,
  onExport: (item: MaterialExport) => void,
  signal?: AbortSignal,
): Promise<void> {
  const response = await openApiStream(
    `/material-exports/${exportId}/events`,
    signal,
    true,
    // SSE 长连接：duration_ms 等于整个订阅时长，全量日志跳过
    { 'X-Polling': '1' },
  )
  if (!response.body) throw new Error('浏览器不支持实时进度流')
  const reader = response.body.getReader(),
    decoder = new TextDecoder()
  let buffer = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    const events = buffer.split('\n\n')
    buffer = events.pop() || ''
    for (const event of events) {
      const raw = event
        .split('\n')
        .find((line) => line.startsWith('data: '))
        ?.slice(6)
      if (!raw) continue
      const payload = parseStreamEvent(raw) as { type: string; export: MaterialExport }
      if (payload?.type === 'export' && payload.export && typeof payload.export.id === 'string')
        onExport(payload.export)
    }
  }
}
export const createStoryboardLine = async (taskId: string, input: Record<string, unknown>) =>
  mapScriptLine(
    await apiRequest<Record<string, unknown>>(`/tasks/${taskId}/storyboard/lines`, {
      method: 'POST',
      body: JSON.stringify(input),
    }),
  )
export const updateStoryboardLine = (id: string, input: Record<string, unknown>) =>
  apiRequest<Record<string, unknown>>(`/storyboard-lines/${id}`, {
    method: 'PATCH',
    body: JSON.stringify(input),
  })
export const deleteStoryboardLine = (id: string) =>
  apiRequest(`/storyboard-lines/${id}`, { method: 'DELETE' })
export const reorderStoryboardLines = (taskId: string, lineIds: string[]) =>
  apiRequest(`/tasks/${taskId}/storyboard/reorder`, {
    method: 'POST',
    body: JSON.stringify({ line_ids: lineIds }),
  })
export const updateTaskCast = (taskId: string, ids: string[]) =>
  apiRequest(`/tasks/${taskId}/cast`, {
    method: 'PUT',
    body: JSON.stringify({ digital_human_ids: ids }),
  })
export const saveAudioTrack = (
  id: string,
  audioTrackVisible: boolean,
  audioOffsetSeconds: number,
) =>
  apiRequest(`/tasks/${id}/audio-track`, {
    method: 'PATCH',
    body: JSON.stringify({ audioTrackVisible, audioOffsetSeconds }),
  })
export const updateTask = (taskId: string, input: Record<string, unknown>) =>
  apiRequest(`/tasks/${taskId}`, { method: 'PATCH', body: JSON.stringify(input) })
export const generateStoryboardLine = (taskId: string, lineId: string, force = false) =>
  apiRequest<Record<string, unknown>>(`/tasks/${taskId}/storyboard-lines/${lineId}/generate`, {
    method: 'POST',
    body: JSON.stringify({ force }),
  })
export const generateStoryboardLinesBatch = (taskId: string, lineIds: string[], force = false) =>
  apiRequest<{ taskId: string; count: number; jobs: Array<Record<string, unknown>> }>(
    `/tasks/${taskId}/storyboard-lines/generate-batch`,
    {
      method: 'POST',
      body: JSON.stringify({ line_ids: lineIds, force }),
    },
  )
export const resetFailedStoryboardLines = (taskId: string) =>
  apiRequest<{ lineIds: string[] }>(`/tasks/${taskId}/storyboard/retry-failed`, { method: 'POST' })
export const regenerateStoryboardOutline = (taskId: string) =>
  apiRequest<{
    taskId: string
    status: string
    progress: OutlineProgress
  }>(`/tasks/${taskId}/storyboard-outline/regenerate`, { method: 'POST' }, true, [409])
export const regenerateStoryboardOutlineSegment = (taskId: string, sceneIndex: number) =>
  apiRequest<{
    sceneIndex: number
    failedSegments: OutlineFailedSegment[]
    lines: OutlinePlannedLine[]
  }>(`/tasks/${taskId}/storyboard-outline/segments/${sceneIndex}/regenerate`, { method: 'POST' })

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

// 单条畸形 SSE 不应丢掉后续已完成事件。
function parseStreamEvent(raw: string): unknown {
  try {
    return JSON.parse(raw)
  } catch {
    return null
  }
}
