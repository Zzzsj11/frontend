import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useAuthStore } from '../../src/stores/auth'
import { useProjectStore } from '../../src/stores/project'
import type { ScriptLine, SongProject } from '../../src/types'

describe('sidebar selection persistence (per user)', () => {
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

  const song = (id: string, taskIds: string[]): SongProject => ({
    id,
    name: id,
    tasks: taskIds.map((taskId) => ({
      id: taskId,
      title: taskId,
      updatedAt: '',
      status: 'ready',
      storyboardType: 'ass',
    })),
  })

  const projects = [song('song-a', ['task-a1']), song('song-b', ['task-b1', 'task-b2'])]

  const mockShellFetch = () =>
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input)
      if (url === '/api/projects') return json(projects)
      if (url === '/api/digital-humans?summary=true') return json([])
      if (url === '/api/digital-human-styles') return json([])
      if (url.endsWith('/material-exports')) return json([])
      if (url.endsWith('/generations/active')) return json([])
      if (/^\/api\/tasks\/[^/]+$/.test(url))
        return json({
          cast: [],
          storyboardType: 'ass',
          status: 'ready',
          storyboardConfig: {},
          lines: [],
        })
      return json({}, 404)
    })

  beforeEach(() => {
    setActivePinia(createPinia())
    const auth = useAuthStore()
    auth.user = {
      id: 'u1',
      username: 'u1',
      displayName: 'U1',
      role: 'user',
      mustChangePassword: false,
    }
  })

  it('restores the persisted song and task selection for the current user', async () => {
    localStorage.setItem('mv_sidebar_song_u1', 'song-b')
    localStorage.setItem('mv_sidebar_task_u1', 'task-b2')
    mockShellFetch()
    const store = useProjectStore()

    await store.loadSongProjects()
    expect(store.activeSongId).toBe('song-b')
    expect(store.activeTaskId).toBe('task-b2')
    // 恢复后把选中态回写，保持 localStorage 与实际一致
    expect(localStorage.getItem('mv_sidebar_song_u1')).toBe('song-b')
    expect(localStorage.getItem('mv_sidebar_task_u1')).toBe('task-b2')
  })

  it('falls back to the first song and task when nothing is persisted', async () => {
    mockShellFetch()
    const store = useProjectStore()

    await store.loadSongProjects()
    expect(store.activeSongId).toBe('song-a')
    expect(store.activeTaskId).toBe('task-a1')
    expect(localStorage.getItem('mv_sidebar_song_u1')).toBe('song-a')
    expect(localStorage.getItem('mv_sidebar_task_u1')).toBe('task-a1')
  })

  it('ignores a stale persisted task id and falls back to the first task of the song', async () => {
    localStorage.setItem('mv_sidebar_song_u1', 'song-b')
    localStorage.setItem('mv_sidebar_task_u1', 'task-deleted')
    mockShellFetch()
    const store = useProjectStore()

    await store.loadSongProjects()
    expect(store.activeSongId).toBe('song-b')
    expect(store.activeTaskId).toBe('task-b1')
  })

  it("does not read another user's persisted selection", async () => {
    // 其它用户的记录不生效（key 按用户隔离）
    localStorage.setItem('mv_sidebar_song_other', 'song-b')
    localStorage.setItem('mv_sidebar_task_other', 'task-b2')
    mockShellFetch()
    const store = useProjectStore()

    await store.loadSongProjects()
    expect(store.activeSongId).toBe('song-a')
    expect(store.activeTaskId).toBe('task-a1')
  })

  it('restores persisted outline failures on reload and clears them on task switch', async () => {
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input)
      if (url.endsWith('/material-exports') || url.endsWith('/generations/active')) return json([])
      if (url.includes('/api/tasks/'))
        return json({
          cast: [],
          storyboardType: 'general',
          lines: [],
          status: url.includes('failed-task') ? 'outline_failed' : 'ready',
          storyboardConfig: url.includes('failed-task')
            ? { outlineProgress: { phase: 'failed', error: '文本模型服务繁忙，请稍后重试' } }
            : {},
        })
      return json([])
    })
    const store = useProjectStore()
    await store.selectSongTask('song-a', 'failed-task')
    expect(store.outlineError).toBe('文本模型服务繁忙，请稍后重试')
    await store.selectSongTask('song-a', 'ready-task')
    expect(store.outlineError).toBeNull()
    expect(store.outlineProgress).toBeNull()
  })

  it('invalidates the previous task before waiting for the new task payload', async () => {
    let resolveTask!: (response: Response) => void
    const pendingTask = new Promise<Response>((resolve) => {
      resolveTask = resolve
    })
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input)
      if (url === '/api/tasks/task-b1?history=0') return pendingTask
      if (url.endsWith('/material-exports') || url.endsWith('/generations/active')) return json([])
      return json({}, 404)
    })
    const store = useProjectStore()
    store.activeSongId = 'song-a'
    store.activeTaskId = 'task-a1'
    store.lines = [{ id: 'old-line' } as ScriptLine]

    const switching = store.selectSongTask('song-b', 'task-b1')

    expect(store.activeSongId).toBe('song-b')
    expect(store.activeTaskId).toBe('task-b1')
    expect(store.lines).toEqual([])
    expect(store.songSwitching).toBe(true)

    resolveTask(
      json({
        cast: [],
        storyboardType: 'ass',
        status: 'ready',
        storyboardConfig: {},
        lines: [],
      }),
    )
    await switching
    expect(store.songSwitching).toBe(false)
  })
})

describe('drag ordering with optimistic update', () => {
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

  const song = (id: string, taskIds: string[]): SongProject => ({
    id,
    name: id,
    tasks: taskIds.map((taskId) => ({ id: taskId, title: taskId, updatedAt: '' })),
  })

  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('keeps the optimistic project order when the reorder API succeeds', async () => {
    const store = useProjectStore()
    store.songProjects = [song('a', []), song('b', []), song('c', [])]
    const fetchMock = vi
      .spyOn(globalThis, 'fetch')
      .mockImplementation(async () => json({ ok: true }))

    await store.reorderSongProjects(['c', 'a', 'b'])
    expect(store.songProjects.map((item) => item.id)).toEqual(['c', 'a', 'b'])
    expect(String(fetchMock.mock.calls[0][0])).toBe('/api/projects/reorder')
    expect(fetchMock.mock.calls[0][1]?.method).toBe('PATCH')
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({ order: ['c', 'a', 'b'] })
  })

  it('rolls back the project order when the reorder API fails', async () => {
    const store = useProjectStore()
    store.songProjects = [song('a', []), song('b', []), song('c', [])]
    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => json({ detail: 'boom' }, 500))

    await store.reorderSongProjects(['c', 'a', 'b'])
    expect(store.songProjects.map((item) => item.id)).toEqual(['a', 'b', 'c'])
  })

  it('rolls back the task order within a song when the reorder API fails', async () => {
    const store = useProjectStore()
    store.songProjects = [song('song-1', ['t1', 't2', 't3'])]
    const fetchMock = vi
      .spyOn(globalThis, 'fetch')
      .mockImplementation(async () => json({ detail: 'boom' }, 500))

    await store.reorderSongTasks('song-1', ['t3', 't1', 't2'])
    expect(store.songProjects[0].tasks.map((task) => task.id)).toEqual(['t1', 't2', 't3'])
    expect(String(fetchMock.mock.calls[0][0])).toBe('/api/projects/song-1/tasks/reorder')
  })
})

describe('workspace owner guard on account switch', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('clears the previous account workspace when loadSongProjects detects an account switch', async () => {
    const auth = useAuthStore()
    const store = useProjectStore()
    // 老账号遗留的工作区现场（例如登出未走清理的异常路径）
    store.ownerUserId = 'u-old'
    store.songProjects = [{ id: 'song-old', name: '老账号项目', tasks: [] } as SongProject]
    store.lines = [{ id: 'l1' } as ScriptLine]
    store.activeSongId = 'song-old'
    store.activeTaskId = 'task-old'
    auth.user = {
      id: 'u-new',
      username: 'u-new',
      displayName: 'New',
      role: 'user',
      mustChangePassword: false,
    }
    // 新账号没有任何项目/角色/分类
    vi.spyOn(globalThis, 'fetch').mockImplementation(
      async () =>
        new Response('[]', { status: 200, headers: { 'Content-Type': 'application/json' } }),
    )

    await store.loadSongProjects()

    expect(store.ownerUserId).toBe('u-new')
    expect(store.songProjects).toEqual([])
    expect(store.lines).toEqual([])
    expect(store.activeSongId).toBe('')
    expect(store.activeTaskId).toBeNull()
  })
})

describe('unnamed project auto-creation before generation', () => {
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

  beforeEach(() => {
    setActivePinia(createPinia())
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('auto-creates an unnamed project when generating without any project', async () => {
    const store = useProjectStore()
    expect(store.activeSongId).toBeFalsy() // 尚无选中项目
    const calls: { url: string; body?: Record<string, unknown> }[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      calls.push({
        url,
        body: init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : undefined,
      })
      if (url === '/api/projects')
        return json({ id: 'song-new', name: '未命名项目', tasks: [] }, 201)
      throw new Error(`unexpected request: ${url}`)
    })

    await store.ensureSongProjectForGeneration()

    expect(calls).toEqual([{ url: '/api/projects', body: { name: '未命名项目' } }])
    expect(store.activeSongId).toBe('song-new')
  })

  it('reuses the active project instead of creating a new one when one exists', async () => {
    const store = useProjectStore()
    store.activeSongId = 'song-existing'
    const spy = vi.spyOn(globalThis, 'fetch')

    await store.ensureSongProjectForGeneration()

    expect(spy).not.toHaveBeenCalled()
    expect(store.activeSongId).toBe('song-existing')
  })
})
