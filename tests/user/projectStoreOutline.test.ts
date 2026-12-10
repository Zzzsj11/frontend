import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useProjectStore } from '../../src/stores/project'
import * as domainApi from '../../src/api/domain'
import { taskStatusLabel } from '../../src/taskStatus'
import type { ScriptLine, StoryBible } from '../../src/types'

describe('outline segment retry polling', () => {
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

  const bible = (failedSegments: unknown[] = []): StoryBible =>
    ({
      failedSegments,
      shots: [],
      scenePlan: [],
      locations: [],
      motifs: [],
    }) as unknown as StoryBible

  const taskPayload = (config: Record<string, unknown>) => ({
    cast: [],
    storyboardType: 'ass',
    status: 'ready',
    storyboardConfig: config,
    lines: [],
  })

  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('waits for completion then refreshes the story bible', async () => {
    const store = useProjectStore()
    store.activeTaskId = 'task-1'
    store.activeStoryboardType = 'ass'
    store.activeStoryBible = bible([{ sceneIndex: 0, locationName: '街道', error: '模型超时' }])

    const refreshed = bible([])
    const taskUrls: string[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input)
      if (url.endsWith('/segments/0/regenerate'))
        return json({ taskId: 'task-1', sceneIndex: 0, status: 'segment_retrying' })
      // 轮询与最终刷新都返回「无 outlineProgress」（后台已完成）
      if (url === '/api/tasks/task-1' || url.startsWith('/api/tasks/task-1?')) {
        taskUrls.push(url)
        return json(taskPayload({ storyBible: refreshed }))
      }
      return json({}, 404)
    })

    await store.retryOutlineSegment(0)
    expect(store.segmentRetrying[0]).toBe(false)
    expect(store.activeStoryBible).toEqual(refreshed)
    // P2 响应裁剪契约：脚本拉取固定带 history=0（只回当前选用资产）
    expect(taskUrls.every((url) => url === '/api/tasks/task-1?history=0')).toBe(true)
  })

  it('tolerates a 409 (already retrying) and still waits for completion', async () => {
    vi.useFakeTimers()
    try {
      const store = useProjectStore()
      store.activeTaskId = 'task-1'
      store.activeStoryboardType = 'ass'
      store.activeStoryBible = bible([{ sceneIndex: 0, locationName: '街道', error: '模型超时' }])

      let taskReads = 0
      vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
        const url = String(input)
        if (url.endsWith('/segments/0/regenerate'))
          return json({ detail: '该场景段正在重新生成中' }, 409)
        if (url === '/api/tasks/task-1' || url.startsWith('/api/tasks/task-1?')) {
          taskReads += 1
          // 第一次轮询：后台仍在跑；第二次：进度已清空（完成）
          if (taskReads === 1)
            return json(taskPayload({ outlineProgress: { phase: 'segment_retry', sceneIndex: 0 } }))
          return json(taskPayload({ storyBible: bible([]) }))
        }
        return json({}, 404)
      })

      const promise = store.retryOutlineSegment(0)
      await vi.runAllTimersAsync()
      await promise
      expect(store.segmentRetrying[0]).toBe(false)
      expect(taskReads).toBeGreaterThanOrEqual(2)
    } finally {
      vi.useRealTimers()
    }
  })

  it('resets the retrying flag and keeps the old bible when the background retry fails', async () => {
    const store = useProjectStore()
    store.activeTaskId = 'task-1'
    store.activeStoryboardType = 'ass'
    const original = bible([{ sceneIndex: 0, locationName: '街道', error: '模型超时' }])
    store.activeStoryBible = original

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input)
      if (url.endsWith('/segments/0/regenerate'))
        return json({ taskId: 'task-1', sceneIndex: 0, status: 'segment_retrying' })
      if (url === '/api/tasks/task-1' || url.startsWith('/api/tasks/task-1?'))
        return json(
          taskPayload({
            outlineProgress: {
              phase: 'segment_retry_failed',
              sceneIndex: 0,
              error: 'LLM 持续超时',
            },
          }),
        )
      return json({}, 404)
    })

    // 失败经由 errorBus 上报，action 本身不向外抛
    await store.retryOutlineSegment(0)
    expect(store.segmentRetrying[0]).toBe(false)
    // storyBible 未被刷新（Pinia state 为 reactive 代理，用值比较）
    expect(store.activeStoryBible).toEqual(original)
  })
})

describe('outline loading lock scoped to its own task', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('does not lock the outline modal of another task while one task is generating', () => {
    const store = useProjectStore()
    // 任务 A 正在生成大纲（全局 outlineLoading=true），当前编辑区已切到任务 B
    store.activeTaskId = 'task-B'
    store.activeStoryBible = { shots: [] } as unknown as StoryBible
    store.outlineLoading = true
    store.outlineTaskId = 'task-A'
    store.outlineOpen = true

    expect(store.outlineLocked).toBe(false)
    store.closeOutline()
    expect(store.outlineOpen).toBe(false) // B 的弹窗可正常关闭
  })

  it('keeps the modal locked only while its own task is generating', () => {
    const store = useProjectStore()
    store.activeTaskId = 'task-A'
    store.outlineLoading = true
    store.outlineTaskId = 'task-A'
    store.outlineOpen = true

    expect(store.outlineLocked).toBe(true)
    store.closeOutline()
    expect(store.outlineOpen).toBe(true) // 自身生成中：维持原锁定行为

    store.outlineLoading = false
    store.outlineTaskId = null
    store.closeOutline()
    expect(store.outlineOpen).toBe(false) // 生成结束即可关闭
  })
})

describe('batch storyboard line generation', () => {
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

  const batchLine = (id: string, generationStatus: string, outlineStatus?: string) =>
    ({
      id,
      generationStatus,
      generationAttempt: 1,
      scenePrompt: '',
      shotPrompt: '',
      digitalHumanIds: [],
      shotOptions: outlineStatus ? { outlineStatus } : {},
      voice: { status: 'none' },
      scene: { status: 'none' },
      shot: { status: 'none', assets: [] },
    }) as unknown as ScriptLine

  beforeEach(() => {
    setActivePinia(createPinia())
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it.each([
    ['ready', true],
    ['partial', true],
    ['failed', true],
    ['ready', false],
    ['partial', false],
    ['failed', false],
  ] as const)('syncs batch result %s to the sidebar (active=%s)', async (status, active) => {
    const store = useProjectStore()
    store.activeTaskId = active ? 'task-1' : 'task-other'
    store.activeTaskStatus = 'generating'
    store.songProjects = [
      {
        id: 'song-1',
        name: '项目',
        tasks: [{ id: 'task-1', title: '子项目', status: 'generating' }],
      },
    ]
    store.lines = [batchLine('other-line', 'running')]
    vi.spyOn(domainApi, 'generateStoryboardLinesBatch').mockResolvedValue({
      taskId: 'task-1',
      count: 0,
      jobs: [],
    })
    vi.spyOn(domainApi, 'fetchSongScript').mockResolvedValue({
      cast: [],
      lines: [],
      storyboardType: 'general',
      status,
    })

    await store._generateStoryboardBatch('task-1', ['line-1'])

    expect(store.songProjects[0].tasks[0].status).toBe(status)
    expect(taskStatusLabel(store.songProjects[0].tasks[0].status)).toBe(
      status === 'ready' ? '' : status === 'partial' ? '部分失败' : '生成失败',
    )
    expect(store.activeTaskStatus).toBe(active ? status : 'generating')
    if (!active) expect(store.lines[0].id).toBe('other-line')
  })

  it('clears the stale sidebar badge when restored running prompts finish', async () => {
    vi.useFakeTimers()
    try {
      const store = useProjectStore()
      store.activeTaskId = 'task-restored'
      store.activeTaskStatus = 'generating'
      store.songProjects = [
        {
          id: 'song-1',
          name: '项目',
          tasks: [{ id: 'task-restored', title: '子项目', status: 'generating' }],
        },
      ]
      store.lines = [batchLine('line-restored', 'running')]
      vi.spyOn(domainApi, 'fetchSongScript').mockResolvedValue({
        cast: [],
        lines: [batchLine('line-restored', 'succeeded')],
        storyboardType: 'general',
        status: 'ready',
      })
      const watching = store._watchRunningStoryboardLines('task-restored')
      await vi.advanceTimersByTimeAsync(5000)
      await watching
      expect(store.songProjects[0].tasks[0].status).toBe('ready')
      expect(store.activeTaskStatus).toBe('ready')
    } finally {
      vi.useRealTimers()
    }
  })

  it('refreshes an existing prompt job without submitting another generation', async () => {
    const store = useProjectStore()
    store.activeTaskId = 'task-1'
    store.lines = [
      {
        ...batchLine('line-refresh', 'running'),
        generationJobId: 'job-refresh-1',
        generationStartedAt: '2026-09-07T00:00:00Z',
      },
    ]
    const calls: string[] = []
    vi.stubGlobal('fetch', async (input: RequestInfo | URL) => {
      const url = String(input)
      calls.push(url)
      if (url === '/api/generations/job-refresh-1')
        return json({
          id: 'job-refresh-1',
          status: 'succeeded',
          progress: 100,
          created_at: 1788740000,
        })
      if (url === '/api/tasks/task-1/storyboard-lines/line-refresh')
        return json({
          id: 'line-refresh',
          source: 'general_random',
          generationStatus: 'succeeded',
          generationJobId: 'job-refresh-1',
          generationStartedAt: '2026-09-07T00:00:00Z',
          scenePrompt: '刷新后的场景提示词',
          shotPrompt: '刷新后的视频提示词',
          digitalHumanIds: [],
          shotOptions: {},
          sceneAssets: [],
          shotAssets: [],
          voiceAssets: [],
        })
      return json({}, 404)
    })

    const status = await store.refreshStoryboardLineGenerationStatus('line-refresh')

    expect(status).toBe('succeeded')
    expect(store.lines[0].shotPrompt).toBe('刷新后的视频提示词')
    expect(calls).toEqual([
      '/api/generations/job-refresh-1',
      '/api/tasks/task-1/storyboard-lines/line-refresh',
    ])
    expect(calls.some((url) => url.endsWith('/generate'))).toBe(false)
  })

  it('collects pending/failed outline-ready lines and skips the rest', async () => {
    const store = useProjectStore()
    store.activeTaskId = 'task-1'
    store.lines = [
      batchLine('l-pending', 'pending'),
      batchLine('l-failed', 'failed', 'ready'),
      batchLine('l-running', 'running'),
      batchLine('l-done', 'succeeded'),
      batchLine('l-no-outline', 'pending', 'pending'),
    ]
    const requested: Array<{ url: string; body?: string }> = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      requested.push({ url, body: String(init?.body || '') })
      if (url.endsWith('/storyboard-lines/generate-batch'))
        return json({ taskId: 'task-1', count: 2, jobs: [] }, 202)
      return json({
        cast: [],
        storyboardType: 'ass',
        status: 'ready',
        storyboardConfig: {},
        lines: [
          { id: 'l-pending', generationStatus: 'succeeded', shotOptions: {} },
          { id: 'l-failed', generationStatus: 'succeeded', shotOptions: {} },
          { id: 'l-running', generationStatus: 'running', shotOptions: {} },
          { id: 'l-done', generationStatus: 'succeeded', shotOptions: {} },
          {
            id: 'l-no-outline',
            generationStatus: 'pending',
            shotOptions: { outlineStatus: 'pending' },
          },
        ],
      })
    })

    await store.generateAllPendingStoryboardLines()

    expect(requested.map((item) => item.url)).toEqual([
      '/api/tasks/task-1/storyboard-lines/generate-batch',
      '/api/tasks/task-1?history=0',
    ])
    expect(JSON.parse(requested[0]!.body || '{}').line_ids).toEqual(['l-pending', 'l-failed'])
    expect(store.lines.find((line) => line.id === 'l-pending')?.generationStatus).toBe('succeeded')
    expect(store.lines.find((line) => line.id === 'l-failed')?.generationStatus).toBe('succeeded')
    expect(store.lines.find((line) => line.id === 'l-running')?.generationStatus).toBe('running')
  })

  it('reverts lines to pending and stops dispatching on the 429 concurrency cap', async () => {
    const store = useProjectStore()
    store.activeTaskId = 'task-1'
    store.lines = ['a', 'b', 'c', 'd', 'e'].map((id) => batchLine(`l-${id}`, 'pending'))
    vi.spyOn(globalThis, 'fetch').mockImplementation(async () =>
      json({ detail: '同时进行的提示词生成已达上限（100 条），请等待部分完成后再试' }, 429),
    )

    await store.generateAllPendingStoryboardLines()

    // 未实际生成的行全部还原为 pending，不误标 failed
    expect(store.lines.every((line) => line.generationStatus === 'pending')).toBe(true)
  })
})

describe('outline phase unified for general storyboards', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('exposes the outline phase for general tasks, not only ASS', () => {
    const store = useProjectStore()
    store.activeStoryboardType = 'general'
    store.activeTaskStatus = 'parsed'
    expect(store.outlinePhase).toBe('pending')

    store.activeTaskStatus = 'outlining'
    expect(store.outlinePhase).toBe('outlining')

    store.activeTaskStatus = 'outline_failed'
    expect(store.outlinePhase).toBe('failed')

    store.activeTaskStatus = 'generating'
    expect(store.outlinePhase).toBe('none')
  })

  it('still returns none for unsupported storyboard types', () => {
    const store = useProjectStore()
    store.activeStoryboardType = null
    store.activeTaskStatus = 'outlining'
    expect(store.outlinePhase).toBe('none')
  })

  it('counts per-line generation progress for general lines (outline-ready only)', () => {
    const store = useProjectStore()
    store.lines = [
      { id: 'l1', generationStatus: 'succeeded', shotOptions: {} },
      { id: 'l2', generationStatus: 'failed', shotOptions: {} },
      { id: 'l3', generationStatus: 'running', shotOptions: {} },
      { id: 'l4', generationStatus: 'pending', shotOptions: { outlineStatus: 'pending' } },
    ] as unknown as ScriptLine[]
    // 大纲未就绪的 l4 不参与统计
    expect(store.storyboardProgress).toEqual({ total: 3, completed: 1, failed: 1, active: true })
  })

  it('treats leftover pending lines as inactive so the batch entry stays available', () => {
    const store = useProjectStore()
    store.lines = [
      { id: 'l1', generationStatus: 'succeeded', shotOptions: {} },
      { id: 'l2', generationStatus: 'pending', shotOptions: {} },
    ] as unknown as ScriptLine[]
    // 队列已终止（无 running）：残留 pending 行不锁死批量生成入口（429/切任务场景的手动恢复）
    expect(store.storyboardProgress.active).toBe(false)
  })
})

describe('manual prompt recovery', () => {
  afterEach(() => vi.restoreAllMocks())

  it('clears a failed prompt only after the server accepts the manual replacement', async () => {
    setActivePinia(createPinia())
    const store = useProjectStore()
    store.lines = [
      {
        id: 'manual-recovery',
        generationStatus: 'failed',
        generationError: '审核拒绝',
        generationErrorSummary: '失败',
      },
    ] as ScriptLine[]
    const save = vi
      .spyOn(domainApi, 'updateStoryboardLine')
      .mockResolvedValue({ generationStatus: 'succeeded' })
    await store.persistManualPrompt('manual-recovery', { shot_prompt: '成年朋友交谈' })
    expect(save).toHaveBeenCalledWith('manual-recovery', { shot_prompt: '成年朋友交谈' })
    expect(store.lines[0].generationStatus).toBe('succeeded')
    expect(store.lines[0].generationError).toBeUndefined()
    store.lines[0].generationStatus = 'running'
    await store.persistManualPrompt('manual-recovery', { scene_prompt: '街景' })
    expect(store.lines[0].generationStatus).toBe('running')
  })
})

describe('outline connection recovery', () => {
  beforeEach(() => setActivePinia(createPinia()))
  afterEach(() => vi.restoreAllMocks())

  it('keeps the persisted running status when observation fails', async () => {
    const store = useProjectStore()
    store.activeTaskId = 'running-outline'
    store.activeStoryboardType = 'general'
    store.activeTaskStatus = 'outlining'
    const submit = vi.spyOn(domainApi, 'regenerateStoryboardOutline')
    vi.spyOn(store, '_watchOutline').mockRejectedValue(new Error('connection lost'))
    vi.spyOn(domainApi, 'fetchSongScript').mockResolvedValue({ status: 'outlining' } as never)
    await store.runOutlineGeneration()
    expect(submit).not.toHaveBeenCalled()
    expect(store.activeTaskStatus).toBe('outlining')
  })
})
