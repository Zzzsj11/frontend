import type {
  ProjectAudio,
  ScriptLine,
  StoryBible,
  OutlineFailedSegment,
  OutlineProgress,
  OutlinePlannedLine,
} from '../types'
import { apiRequest } from './client'
import { readJsonEvents } from './streamJson'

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
  // Older compact responses counted playable versions in shotAssetCount. Full history carries all URLs.
  const availableVideoCount = Number(
    item.availableVideoCount ??
      item.shotAssetCount ??
      shotAssets.filter((asset) => asset.videoUrl).length,
  )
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
      status: availableVideoCount > 0 ? 'done' : 'none',
      imageUrl: currentShot?.coverUrl,
      assets: shotAssets.map((a) => ({
        ...a,
        digitalHumanIds: item.digitalHumanIds as string[],
      })),
      currentAssetId: currentShot?.id,
      // 响应裁剪时服务端回传历史版本总数；未裁剪（单行端点）时即实际长度
      assetCount: Number(item.shotVersionCount ?? item.shotAssetCount ?? shotAssets.length),
      availableVideoCount,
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

/** GET /api/tasks/{id}/storyboard-outline/events — 大纲生成进度 SSE 流，终态（status 离开 outlining）后服务端关闭 */
export async function streamStoryboardOutline(
  taskId: string,
  onEvent: (event: { taskId: string; status: string; progress: OutlineProgress }) => void,
  signal?: AbortSignal,
): Promise<void> {
  for await (const payload of readJsonEvents<{
    type: string
    taskId: string
    status: string
    progress: OutlineProgress
  }>(`/tasks/${taskId}/storyboard-outline/events`, signal)) {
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
