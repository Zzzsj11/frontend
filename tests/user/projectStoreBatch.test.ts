import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useAuthStore } from '../../src/stores/auth'
import { useProjectStore } from '../../src/stores/project'
import { VIDEO_MODEL_OPTIONS } from '../../src/generationModels'
import { fetchSongScript, fetchStoryboardLine } from '../../src/api/storyboardLines'
import { videoProgress } from '../../src/utils/videoProgress'
import type { ScriptLine } from '../../src/types'

describe('batch shot video generation', () => {
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

  const shotLine = (id: string, generationStatus: string, shotStatus: string) =>
    ({
      id,
      generationStatus,
      scenePrompt: 's',
      shotPrompt: 'p',
      digitalHumanIds: [],
      shotOptions: {},
      voice: { status: 'none' },
      scene: { status: 'none' },
      shot:
        shotStatus === 'done'
          ? {
              status: 'done',
              assets: [{ id: `${id}-a`, videoUrl: '/v.mp4', duration: 5 }],
              currentAssetId: `${id}-a`,
            }
          : { status: shotStatus, assets: [] },
    }) as unknown as ScriptLine

  const succeededJob = () =>
    json({
      id: 'job-poll',
      status: 'succeeded',
      progress: 100,
      result: { coverUrl: '/c.png', videoUrl: '/v.mp4', duration: 5 },
    })

  beforeEach(() => {
    setActivePinia(createPinia())
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('dispatches videos only for prompt-ready lines whose shot is not done', async () => {
    const store = useProjectStore()
    store.activeTaskId = 'task-1'
    store.lines = [
      shotLine('l-new', 'succeeded', 'none'),
      shotLine('l-failed', 'succeeded', 'failed'),
      shotLine('l-done', 'succeeded', 'done'),
      shotLine('l-draft', 'pending', 'none'),
    ]
    const posted: string[] = []
    let jobSeq = 0
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input) === '/api/generations/videos') {
        posted.push(String(JSON.parse(String(init?.body)).storyboard_line_id))
        jobSeq += 1
        return json({ id: `job-${jobSeq}`, status: 'queued', progress: 0 })
      }
      return succeededJob()
    })

    await store.generateAllShots()

    // l-done 已有视频、l-draft 提示词未就绪：均跳过
    expect(posted).toEqual(['l-new', 'l-failed'])
    expect(store.lines.find((line) => line.id === 'l-new')?.shot.status).toBe('done')
    expect(store.lines.find((line) => line.id === 'l-failed')?.shot.status).toBe('done')
    expect(store.lines.find((line) => line.id === 'l-draft')?.shot.status).toBe('none')
  })

  it('uses available URLs consistently before and after history is loaded', async () => {
    const store = useProjectStore()
    store.activeTaskId = 'task'
    const raw = (id: string, urls: string[], full: boolean) => ({
      id,
      generationStatus: 'succeeded',
      availableVideoCount: urls.filter(Boolean).length,
      ...(full
        ? {}
        : { shotVersionCount: urls.length, shotAssetCount: urls.filter(Boolean).length }),
      shotAssets: urls
        .map((videoUrl, i) => ({
          id: id + i,
          videoUrl,
          isCurrent: id === 'empty' && i === 0,
        }))
        .filter((asset) => full || asset.isCurrent),
    })
    const urls = { history: ['/one.mp4', '/two.mp4'], empty: ['', ''] }
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const path = String(input)
      if (path === '/api/tasks/task?history=0')
        return json({ lines: Object.entries(urls).map(([id, items]) => raw(id, items, false)) })
      const id = path.split('/').at(-1) as keyof typeof urls
      return json(raw(id, urls[id], true))
    })
    store.lines = (await fetchSongScript('task')).lines
    const generate = vi.spyOn(store, 'generateShotFor').mockResolvedValue()
    expect(store.lines.map((line) => line.shot.status)).toEqual(['done', 'none'])
    expect(store.lines[0]!.shot.currentAssetId).toBeUndefined()
    expect(videoProgress(store.lines)).toEqual({ total: 2, completed: 1 })
    await store.generateAllShots()
    expect(generate.mock.calls.map(([id]) => id)).toEqual(['empty'])
    generate.mockClear()
    await Promise.all(store.lines.map((line) => store.ensureShotHistory(line.id)))
    expect(store.lines.map((line) => line.shot.assets.length)).toEqual([2, 2])
    expect(videoProgress(store.lines)).toEqual({ total: 2, completed: 1 })
    await store.generateAllShots()
    expect(generate.mock.calls.map(([id]) => id)).toEqual(['empty'])
    expect((await fetchStoryboardLine('task', 'empty')).shot.status).toBe('none')
  })

  it('submits manually selected digital-human reference images for customized general shots', async () => {
    const store = useProjectStore()
    store.activeTaskId = 'task-general'
    store.activeStoryboardType = 'general'
    store.digitalHumans = [
      {
        id: 'dh-1',
        name: '人物一',
        avatar: '/media/human.png',
        originalAvatar: '/media/human-original.png',
        source: 'system',
        scope: 'system',
      },
    ]
    const line = shotLine('general-line', 'succeeded', 'none')
    line.source = 'general'
    line.digitalHumanIds = ['dh-1']
    line.scene = {
      status: 'done',
      imageUrl: '/media/scene.png',
      originalImageUrl: '/media/scene-original.png',
    }
    store.lines = [line]
    let submittedImages: string[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input) === '/api/generations/videos') {
        submittedImages = JSON.parse(String(init?.body)).image_urls
        return json({ id: 'general-video-job', status: 'queued', progress: 0 })
      }
      return succeededJob()
    })

    await store.generateShotFor(line.id)

    expect(submittedImages).toEqual(['/media/scene-original.png', '/media/human-original.png'])
  })

  it('does not submit a character reference when a customized general shot has no selected human', async () => {
    const store = useProjectStore()
    store.activeTaskId = 'task-general-free'
    const line = shotLine('general-free-line', 'succeeded', 'none')
    line.source = 'general'
    line.digitalHumanIds = []
    line.scene = { status: 'done', imageUrl: '/media/scene.png' }
    store.lines = [line]
    let submittedImages: string[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input) === '/api/generations/videos') {
        submittedImages = JSON.parse(String(init?.body)).image_urls
        return json({ id: 'general-free-job', status: 'queued', progress: 0 })
      }
      return succeededJob()
    })

    await store.generateShotFor(line.id)

    expect(submittedImages).toEqual(['/media/scene.png'])
  })

  it('runs up to two hundred video generations concurrently', async () => {
    const store = useProjectStore()
    store.activeTaskId = 'task-1'
    store.lines = Array.from({ length: 201 }, (_, index) =>
      shotLine(`l-${index + 1}`, 'succeeded', 'none'),
    )
    let active = 0
    let peak = 0
    const releases: Array<() => void> = []
    vi.spyOn(store, 'generateShotFor').mockImplementation(async () => {
      active += 1
      peak = Math.max(peak, active)
      await new Promise<void>((resolve) => releases.push(resolve))
      active -= 1
    })

    const run = store.generateAllShots()
    await vi.waitFor(() => expect(active).toBe(200))
    expect(peak).toBe(200)
    expect(releases).toHaveLength(200)

    releases.shift()?.()
    await vi.waitFor(() => expect(releases).toHaveLength(200))
    expect(peak).toBe(200)
    releases.splice(0).forEach((release) => release())
    await run
    expect(store.batchShooting).toBe(false)
  })

  it('limits H3 batch dispatch to its registered model concurrency', async () => {
    const previous = [...VIDEO_MODEL_OPTIONS]
    VIDEO_MODEL_OPTIONS.splice(0, VIDEO_MODEL_OPTIONS.length, {
      value: 'minimax-h3-runninghub',
      label: 'MiniMax H3',
      capabilities: { executionConcurrency: 2 },
    })
    try {
      const store = useProjectStore()
      store.activeTaskId = 'task-1'
      store.lines = Array.from({ length: 3 }, (_, index) => ({
        ...shotLine(`h3-${index + 1}`, 'succeeded', 'none'),
        shotOptions: {
          resolution: '720p' as const,
          duration: 5,
          ratio: '16:9' as const,
          imageModel: 'gemini-nano-banana-2.1',
          videoModel: 'minimax-h3-runninghub',
        },
      }))
      let active = 0
      let peak = 0
      const releases: Array<() => void> = []
      vi.spyOn(store, 'generateShotFor').mockImplementation(async () => {
        active += 1
        peak = Math.max(peak, active)
        await new Promise<void>((resolve) => releases.push(resolve))
        active -= 1
      })

      const run = store.generateAllShots()
      await vi.waitFor(() => expect(active).toBe(2))
      expect(peak).toBe(2)
      releases.shift()?.()
      await vi.waitFor(() => expect(releases).toHaveLength(2))
      releases.splice(0).forEach((release) => release())
      await run
    } finally {
      VIDEO_MODEL_OPTIONS.splice(0, VIDEO_MODEL_OPTIONS.length, ...previous)
    }
  })

  it('keeps dispatching after a line hits the 429 concurrency cap', async () => {
    const store = useProjectStore()
    store.activeTaskId = 'task-1'
    store.lines = [shotLine('l-a', 'succeeded', 'none'), shotLine('l-b', 'succeeded', 'none')]
    const posted: string[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input) === '/api/generations/videos') {
        const lineId = String(JSON.parse(String(init?.body)).storyboard_line_id)
        posted.push(lineId)
        if (lineId === 'l-a') return json({ detail: '单账号视频生成上限' }, 429)
        return json({ id: 'job-1', status: 'queued', progress: 0 })
      }
      return succeededJob()
    })

    await store.generateAllShots()

    // 429 行标失败入错误状态，不中断后续行派发
    expect(posted).toEqual(['l-a', 'l-b'])
    expect(store.lines.find((line) => line.id === 'l-a')?.shot.status).toBe('failed')
    expect(store.lines.find((line) => line.id === 'l-b')?.shot.status).toBe('done')
  })

  it('clears the persisted batch flag after the batch finishes naturally', async () => {
    const auth = useAuthStore()
    auth.user = {
      id: 'u-1',
      username: 'u-1',
      displayName: 'U',
      role: 'user',
      mustChangePassword: false,
    }
    const store = useProjectStore()
    store.activeTaskId = 'task-1'
    store.lines = [shotLine('l-a', 'succeeded', 'none')]
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      if (String(input) === '/api/generations/videos')
        return json({ id: 'job-1', status: 'queued', progress: 0 })
      return succeededJob()
    })

    await store.generateAllShots()

    // 自然跑完：标记清除，刷新后不会误续跑
    expect(localStorage.getItem('mv_batch_shot_u-1_task-1')).toBeNull()
    expect(store.batchShooting).toBe(false)
  })

  it('keeps the persisted batch flag when switching tasks interrupts the batch', async () => {
    const auth = useAuthStore()
    auth.user = {
      id: 'u-1',
      username: 'u-1',
      displayName: 'U',
      role: 'user',
      mustChangePassword: false,
    }
    const store = useProjectStore()
    store.activeTaskId = 'task-1'
    store.lines = [shotLine('l-a', 'succeeded', 'none'), shotLine('l-b', 'succeeded', 'none')]
    const posted: string[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      if (String(input) === '/api/generations/videos') {
        const lineId = String(JSON.parse(String(init?.body)).storyboard_line_id)
        posted.push(lineId)
        // 模拟派发第一行期间用户切走子任务：批量循环应在第二行前中断
        if (lineId === 'l-a') store.activeTaskId = 'task-2'
        return json({ id: 'job-1', status: 'queued', progress: 0 })
      }
      return succeededJob()
    })

    await store.generateAllShots()

    expect(posted).toEqual(['l-a'])
    // 中断不清标记：切回/刷新后由 _loadTask 检测标记续跑
    expect(localStorage.getItem('mv_batch_shot_u-1_task-1')).toBe('1')
    expect(store.batchShooting).toBe(false)
  })

  it('resume waits for a restored generating line to settle before dispatching the next', async () => {
    vi.useFakeTimers()
    try {
      const auth = useAuthStore()
      auth.user = {
        id: 'u-1',
        username: 'u-1',
        displayName: 'U',
        role: 'user',
        mustChangePassword: false,
      }
      const store = useProjectStore()
      store.activeTaskId = 'task-1'
      const generating = shotLine('l-busy', 'succeeded', 'generating')
      const idle = shotLine('l-idle', 'succeeded', 'none')
      store.lines = [generating, idle]
      // 模拟刷新前已点批量：标记仍在，由 _loadTask 触发续跑
      localStorage.setItem('mv_batch_shot_u-1_task-1', '1')
      const posted: string[] = []
      vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
        if (String(input) === '/api/generations/videos') {
          posted.push(String(JSON.parse(String(init?.body)).storyboard_line_id))
          return json({ id: 'job-1', status: 'queued', progress: 0 })
        }
        return succeededJob()
      })

      const run = store.generateAllShots()
      await vi.advanceTimersByTimeAsync(2000)
      // 恢复中的行占用一个 worker，空闲 worker 立即派发下一行。
      expect(posted).toEqual(['l-idle'])
      expect(store.batchShooting).toBe(true)
      // 等待态 watcher 把在途行更新为完成后，整个批次才结束。
      generating.shot.availableVideoCount = 1
      generating.shot.status = 'done'
      await vi.advanceTimersByTimeAsync(30000)
      await run

      expect(posted).toEqual(['l-idle'])
      expect(localStorage.getItem('mv_batch_shot_u-1_task-1')).toBeNull()
      expect(store.batchShooting).toBe(false)
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('random general storyboard', () => {
  beforeEach(() => setActivePinia(createPinia()))
  afterEach(() => vi.restoreAllMocks())

  it('recovers a managed batch with the same key after a lost response and opens only the first group', async () => {
    const store = useProjectStore()
    store.activeSongId = 'managed-project'
    store.songProjects = [{ id: store.activeSongId, name: '项目', tasks: [] }]
    const load = vi.spyOn(store, '_loadTask').mockResolvedValue()
    const submit = vi.spyOn(store, '_generateRandomShotsBatch').mockResolvedValue()
    const items = Array.from({ length: 100 }, (_, index) => ({
      taskId: `group-${index}`,
      title: String(index),
      status: 'ready',
      cast: [],
      lines: [],
    }))
    const response = { ...items[0], serverManaged: true, tasks: items, totalDuration: 600 }
    const network = vi
      .spyOn(globalThis, 'fetch')
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValueOnce(Response.json(response))
    const form = {
      genre: '流行',
      ratio: '16:9',
      resolution: '720p',
      videoModel: 'doubao-seedance-2.0-all-in-one',
      emptyShotCount: 30,
      characterShotCount: 70,
      groupCount: 100,
      totalDuration: 600,
    } as const
    await store.runRandomGeneralStoryboard(form)
    expect(store.songProjects[0].tasks).toHaveLength(0)
    await store.runRandomGeneralStoryboard(form)
    const keys = network.mock.calls.map((call) =>
      new Headers(call[1]?.headers).get('Idempotency-Key'),
    )
    expect(keys[0]).toBeTruthy()
    expect(keys).toEqual([keys[0], keys[0]])
    expect(store.songProjects[0].tasks).toHaveLength(100)
    expect(load).toHaveBeenCalledWith('managed-project', 'group-0')
    expect(submit).not.toHaveBeenCalled()
  })

  it('creates ready same-prompt lines and starts video generation without an outline', async () => {
    const store = useProjectStore()
    store.activeSongId = 'song-random'
    store.songProjects = [{ id: 'song-random', name: '随机项目', tasks: [] }]
    const generateRandomShots = vi.spyOn(store, '_generateRandomShotsBatch').mockResolvedValue()
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(
        JSON.stringify({
          taskId: 'task-random',
          title: '随机通用分镜-test',
          cast: [],
          totalDuration: 10,
          lines: [
            {
              id: 'line-random-1',
              shotType: 'random',
              plannedDuration: 5,
              scenePrompt: '',
              shotPrompt: '完全相同的提示词',
              digitalHumanIds: [],
              shotOptions: {
                ratio: '16:9',
                resolution: '480p',
                videoModel: 'doubao-seedance-2.0',
                duration: 5,
              },
              generationStatus: 'succeeded',
            },
          ],
          tasks: Array.from({ length: 10 }, (_, index) => ({
            taskId: `task-random-${index + 1}`,
            title: `随机通用分镜-${index + 1}`,
            cast: [],
            totalDuration: 5,
            lines: [
              {
                id: `line-random-${index + 1}`,
                shotType: 'random',
                plannedDuration: 5,
                scenePrompt: '',
                shotPrompt: `随机提示词-${index + 1}`,
                digitalHumanIds: [],
                shotOptions: {
                  ratio: '16:9',
                  resolution: '480p',
                  videoModel: 'doubao-seedance-2.0',
                  duration: 5,
                },
                generationStatus: 'succeeded',
              },
            ],
          })),
        }),
        { status: 201, headers: { 'Content-Type': 'application/json' } },
      ),
    )

    await store.runRandomGeneralStoryboard({
      genre: '流行歌曲',
      ratio: '16:9',
      resolution: '480p',
      videoModel: 'doubao-seedance-2.0',
      emptyShotCount: 0,
      characterShotCount: 1,
      totalDuration: 5,
    })

    expect(store.activeStoryboardType).toBe('general_random')
    expect(store.activeTaskStatus).toBe('ready')
    expect(store.outlinePhase).toBe('none')
    expect(store.lines[0]).toMatchObject({
      source: 'general_random',
      shotType: 'random',
      scenePrompt: '',
      shotPrompt: '随机提示词-1',
      generationStatus: 'succeeded',
    })
    expect(generateRandomShots).toHaveBeenCalledTimes(10)
    expect(store.songProjects[0].tasks).toHaveLength(10)
  })
})
