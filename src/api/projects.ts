import type { SongProject, VideoProgress } from '../types'
import { apiRequest } from './client'

/** GET /api/projects — 歌曲项目列表（侧边栏目录，一个目录处理一首歌曲） */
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

/** POST /api/songs — 新建空歌曲项目，用户随后选择 ASS 分镜或通用分镜 */
export async function createSongProject(name: string): Promise<SongProject> {
  return apiRequest<SongProject>('/projects', { method: 'POST', body: JSON.stringify({ name }) })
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

/** 后台刷新只传镜头计数，游标与项目目录的分页独立。 */
export async function fetchProjectVideoProgress(signal: AbortSignal) {
  const progress = new Map<string, VideoProgress>()
  let cursor: string | null = null
  do {
    const path: string =
      '/sidebar/video-progress' + (cursor ? '?after=' + encodeURIComponent(cursor) : '')
    const page: { progress: Record<string, VideoProgress>; nextCursor: string | null } =
      await apiRequest(path, { signal, headers: { 'X-Polling': '1' } })
    for (const [id, counts] of Object.entries(page.progress)) progress.set(id, counts)
    cursor = page.nextCursor
  } while (cursor)
  return progress
}
