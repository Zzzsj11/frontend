import { expect, type Page } from '@playwright/test'
import { localModelCatalog, mockSession } from './localApp'

export async function mockAssWorkspace(page: Page) {
  await page.route(/\/api\/release(?:\?|$)/, (route) =>
    route.fulfill({ contentType: 'application/json', body: JSON.stringify({ version: 'test' }) }),
  )
  const session = mockSession(
    { id: 'user-e2e', username: 'admin', displayName: '管理员', role: 'admin', isSuperAdmin: true },
    'test-token',
  )
  await page.route('**/api/auth/*', async (route) => {
    if (!(await session.respond(route))) await route.fallback()
  })
  await page.route('**/api/account/balance*', (route) =>
    route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify({
        available: true,
        balance: '287.391936',
        balanceDisplay: '287.39',
        currency: 'credits',
        updatedAt: '2026-08-07T00:00:00Z',
      }),
    }),
  )
  await page.route('**/api/account/all-in-one-credits*', (route) =>
    route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify({
        available: true,
        remaining: '100000.000000',
        remainingDisplay: '100,000.00',
      }),
    }),
  )
  await page.route('**/api/model-options?modality=chat', (route) =>
    route.fulfill({
      json: [{ id: 'gemini-3.8-flash-all-in-one', name: 'Gemini 3.8 Flash', modality: 'chat' }],
    }),
  )
  const preferences: Record<string, unknown> = {}
  await page.route('**/api/generation-preferences**', async (route) => {
    if (route.request().method() === 'PUT')
      preferences[new URL(route.request().url()).pathname.split('/').pop()!] = route
        .request()
        .postDataJSON()
    return route.fulfill({ json: preferences })
  })
  await page.route('**/api/model-options/*/channels', (route) =>
    route.fulfill({
      json: {
        selection_parameter: 'channel',
        channels: [{ channel: 'test-route', name: '测试渠道', priority: 0, available: true }],
      },
    }),
  )
  await page.route('**/api/model-options', (route) => route.fulfill({ json: localModelCatalog }))
  await page.route('**/api/creative/status', (route) =>
    route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify({
        providers: {
          gemini: { configured: true, model: 'gemini-3.7-flash' },
          minimax: { configured: true, model: 'MiniMax-H3' },
        },
        limits: { images: 9, videos: 3, audios: 3, videoSeconds: 15, audioSeconds: 15 },
        ratios: ['16:9', '4:3', '1:1', '9:16'],
        durationRange: [4, 15],
      }),
    }),
  )
  // 通用分镜选项（需求 7 起由后端组装，e2e 全 mock 环境按种子口径补齐）
  await page.route('**/api/storyboards/general/options', (route) =>
    route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify({
        genres: [
          {
            value: '流行歌曲',
            label: '流行歌曲',
            children: [
              {
                value: '爱情消极',
                label: '爱情消极',
                castPolicy: 'required',
                children: [{ value: '失恋', label: '失恋' }],
              },
              {
                value: '通用积极',
                label: '通用积极',
                children: [{ value: '生活', label: '生活' }],
              },
            ],
          },
          { value: '戏曲', label: '戏曲' },
        ],
        seasons: ['春', '夏', '秋', '冬', '通用'],
        ageGroups: ['少儿', '青少年', '青年', '中年', '老年'],
        visualStyles: ['电影写实', '动漫', '国风', '复古', '赛博朋克'],
        ratios: ['16:9', '9:16', '4:3', '1:1'],
      }),
    }),
  )
  await page.route('**/api/projects', async (route) => {
    if (route.request().method() === 'GET')
      await route.fulfill({
        contentType: 'application/json',
        body: JSON.stringify([{ id: 'project-e2e', name: 'E2E 项目', tasks: [] }]),
      })
    else await route.fallback()
  })
  await page.route('**/api/digital-humans?summary=true', (route) =>
    route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify([
        {
          id: 'dh-luoli',
          name: '洛璃',
          style: '国风',
          avatar: 'https://tos.test/luoli.png',
          description: '系统角色',
          scope: 'system',
          readOnly: true,
        },
      ]),
    }),
  )
  await page.route('**/api/digital-human-styles', (route) =>
    route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify([
        { id: 'style-system-1', name: '国风', scope: 'system', readOnly: true },
      ]),
    }),
  )
  await page.route('**/api/storyboards/ass', async (route) => {
    const headers = route.request().headers()
    expect(headers['x-agent-name']).toBe('code-agent')
    expect(headers['x-agent-run-id']).toBe('browser-attribution-smoke')
    expect(headers['x-test-run-id']).toBe('browser-attribution-smoke')
    await route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify({
        taskId: 'task-e2e',
        title: '10012204',
        status: 'parsed',
        cast: ['dh-luoli'],
        lines: [
          {
            lyrics: '自动化测试歌词',
            start: 1,
            end: 5,
            id: 'line-e2e',
            shotType: 'empty',
            plannedDuration: 4,
            scenePrompt: '',
            shotPrompt: '',
            digitalHumanIds: [],
            generationStatus: 'pending',
            shotOptions: {
              resolution: '720p',
              duration: 4,
              ratio: '16:9',
              imageModel: 'nano-banana-2.1-all-in-one',
              videoModel: 'minimax-h3-all-in-one',
              segmentType: 'lyric',
              timelineLabel: '自动化测试歌词',
              outlineStatus: 'pending',
            },
          },
        ],
        meta: { encoding: 'utf-8', dialogues: 1, segments: 1 },
      }),
    })
  })
  // 大纲端点已异步化：POST 受理返回 202，进度经 SSE 推送，终态后前端重新拉取任务全量
  await page.route('**/api/tasks/task-e2e/storyboard-outline/regenerate', (route) =>
    route.fulfill({
      status: 202,
      contentType: 'application/json',
      body: JSON.stringify({
        taskId: 'task-e2e',
        status: 'outlining',
        progress: { phase: 'planning', segmentsDone: 0, segmentsTotal: 0 },
      }),
    }),
  )
  await page.route('**/api/tasks/task-e2e/storyboard-outline/events', (route) =>
    route.fulfill({
      contentType: 'text/event-stream',
      body: `data: ${JSON.stringify({ type: 'outline', taskId: 'task-e2e', status: 'generating', progress: {} })}\n\n`,
    }),
  )
  // 注意尾部的 *：fetchSongScript 会带 ?history=0 查询串，不带 * 的 glob 匹配不到会穿透到真实后端
  let lineGenerated = false
  await page.route('**/api/tasks/task-e2e*', (route) => {
    if (route.request().method() !== 'GET') return route.fallback()
    return route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify({
        id: 'task-e2e',
        title: '10012204',
        status: lineGenerated ? 'ready' : 'generating',
        storyboardType: 'ass',
        cast: ['dh-luoli'],
        storyboardConfig: {
          storyBible: {
            version: '1',
            logline: '测试大纲',
            characterPolicy: '',
            failedSegments: [],
            shots: [{ index: 0, stage: '场景一', shotType: 'character', outlineStatus: 'ready' }],
          },
        },
        lines: [
          {
            id: 'line-e2e',
            lyrics: '自动化测试歌词',
            start: 1,
            end: 5,
            shotType: 'character',
            plannedDuration: 4,
            scenePrompt: lineGenerated ? '清晨的房间' : '',
            shotPrompt: lineGenerated ? '镜头缓慢推进' : '',
            digitalHumanIds: ['dh-luoli'],
            generationStatus: lineGenerated ? 'succeeded' : 'pending',
            generationAttempt: lineGenerated ? 1 : 0,
            shotOptions: {
              resolution: '720p',
              duration: 4,
              ratio: '16:9',
              imageModel: 'nano-banana-2.1-all-in-one',
              videoModel: 'minimax-h3-all-in-one',
              segmentType: 'lyric',
              timelineLabel: '自动化测试歌词',
              outlineStatus: 'ready',
            },
          },
        ],
      }),
    })
  })
  await page.route('**/api/tasks/task-e2e/storyboard-lines/generate-batch', (route) => {
    lineGenerated = true
    return route.fulfill({
      status: 202,
      contentType: 'application/json',
      body: JSON.stringify({ count: 1, jobs: [] }),
    })
  })
  await page.route('**/api/tasks/task-e2e/storyboard-lines/line-e2e/generate', (route) =>
    route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify({
        id: 'line-e2e',
        scenePrompt: '清晨的房间',
        shotPrompt: '镜头缓慢推进',
        digitalHumanIds: ['dh-luoli'],
        generationStatus: 'succeeded',
        generationAttempt: 1,
      }),
    }),
  )

  return { preferences }
}
