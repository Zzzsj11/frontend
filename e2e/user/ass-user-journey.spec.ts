import { selectDropdown, expectDropdownOptions } from '../select'
import videoCatalog from '../../backend/app/data/all_in_one_video_models_20261015.json' with { type: 'json' }
import { expect, test } from '@playwright/test'

const ORIGIN = 'http://127.0.0.1:4173'
test.use({ baseURL: ORIGIN, serviceWorkers: 'block' })

test('user generates an editable storyboard from ASS', async ({ page }) => {
  test.slow()
  const unexpected: string[] = []
  const pageErrors: string[] = []
  page.on('pageerror', (error) => pageErrors.push(error.message))
  await page.context().route('**/*', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    if (request.resourceType() === 'image')
      return route.fulfill({
        contentType: 'image/svg+xml',
        body: '<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="1536"><rect width="100%" height="100%" fill="#ccc"/></svg>',
      })
    if (!url.pathname.startsWith('/api/') && url.origin === ORIGIN && request.method() === 'GET')
      return route.continue()
    unexpected.push(`${request.method()} ${request.url()}`)
    return route.abort('blockedbyclient')
  })
  await page.route(/\/api\/release(?:\?|$)/, (route) =>
    route.fulfill({ contentType: 'application/json', body: JSON.stringify({ version: 'test' }) }),
  )
  await page.route('**/api/auth/refresh', (route) =>
    route.fulfill({ status: 401, contentType: 'application/json', body: '{}' }),
  )
  await page.route('**/api/auth/login', (route) =>
    route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify({
        accessToken: 'test-token',
        user: {
          id: 'user-e2e',
          username: 'admin',
          displayName: '管理员',
          role: 'admin',
          isSuperAdmin: true,
          permissions: [],
          mustChangePassword: false,
        },
      }),
    }),
  )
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
  await page.route('**/api/model-options', (route) =>
    route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify([
        {
          id: 'nano-banana-2.1-all-in-one',
          name: 'Nano Banana 2.1',
          modality: 'image',
          sortOrder: 10,
          capabilities: { ratios: ['16:9', '9:16', '4:3', '1:1'], resolutions: ['1K', '2K', '4K'] },
        },
        {
          id: 'seedream-5.0-pro-all-in-one',
          name: 'Seedream Pro',
          modality: 'image',
          capabilities: {
            ratios: ['16:9', '9:16', '4:3', '1:1'],
            resolutions: ['1K', '2K'],
            referenceImage: { max: 10 },
          },
        },
        ...videoCatalog.map((item) => ({
          id: item.code,
          name: item.name,
          modality: item.modality,
          capabilities: item.capabilities,
        })),
      ]),
    }),
  )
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
  await page.route('**/api/digital-humans', (route) =>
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

  await page.goto('/login?agent_test_run_id=browser-attribution-smoke')
  await page.getByLabel('用户名').fill('admin')
  await page.getByLabel('密码').fill('123456')
  await page.getByRole('button', { name: '登录' }).click()
  await expect(page.getByRole('heading', { name: '视频编辑器' })).toBeVisible()
  await expect(page.locator('.balance-pill.yinghe')).toHaveCount(0)
  await expect(page.locator('.balance-pill')).toHaveCount(1)
  await expect(page.locator('.balance-pill.all-in-one .balance-value')).toHaveText('100,000.00')
  await expect(page.getByRole('link', { name: '返回镜序 MV 工作台' })).toBeVisible()
  await expect(page.getByRole('button', { name: /All in one/ })).toBeVisible()
  await page.getByRole('button', { name: /管理员/ }).click()
  const workspaceUrl = page.url()
  const [adminTab] = await Promise.all([
    page.waitForEvent('popup'),
    page.getByRole('menuitem', { name: '管理后台' }).click(),
  ])
  expect(new URL(adminTab.url()).pathname).toBe('/admin')
  await adminTab.close()
  await expect(page).toHaveURL(workspaceUrl)
  await expect(page.locator('.app-header').getByLabel('文本模型', { exact: true })).toHaveCount(0)
  await page.getByRole('button', { name: 'ASS 视频' }).first().click()
  const assText = page.getByRole('dialog').getByLabel('文本模型', { exact: true })
  await assText.click()
  await page.getByRole('button', { name: 'Gemini 3.8 Flash渠道', exact: true }).click()
  await page.getByRole('button', { name: '测试渠道', exact: true }).click()
  await expect(assText).toContainText('测试渠道')
  expect(preferences.text).toEqual({ model: 'gemini-3.8-flash-all-in-one', channel: 'test-route' })
  await page.locator('input[type="file"][accept=".ass"]').setInputFiles({
    name: '10012204-journey.ass',
    mimeType: 'text/plain',
    buffer: Buffer.from('[Script Info]\n[V4+ Styles]\n[Events]\n'),
  })
  await expect(page.locator('.song-input')).toBeDisabled()
  await expect(page.locator('.song-input')).toHaveValue('10012204')
  await expect(page.getByLabel('画幅 *')).toHaveAttribute('data-value', '16:9')
  await expect(page.getByLabel('清晰度 *')).toHaveAttribute('data-value', '480p')
  await page.getByLabel('视频模型').click()
  await expect(page.locator('[data-model-option]')).toHaveCount(12)
  await expect(page.getByRole('button', { name: 'Veo 3.1', exact: true })).toHaveCount(1)
  await page.screenshot({ path: test.info().outputPath('video-model-select.png') })
  await page.getByRole('button', { name: 'H3', exact: true }).click()
  await expect(page.getByLabel('视频模型')).toContainText('H3')
  await expect(page.getByLabel('视频模型')).toBeEnabled()
  await page.getByLabel('视频模型').click()
  await page.getByRole('button', { name: 'Gemini Omni 1.1 Flash Preview', exact: true }).click()
  await expect(page.getByLabel('清晰度 *')).toHaveAttribute('data-value', '720p')
  await expectDropdownOptions(page.getByLabel('画幅 *'), 2)
  await page.getByLabel('视频模型').click()
  await page.getByRole('button', { name: 'H3', exact: true }).click()
  await expect(page.getByLabel('图片模型')).toContainText('Nano Banana 2.1')
  await expect(page.getByLabel('图片模型')).toBeEnabled()
  await page.getByLabel('图片模型').click()
  await page.getByRole('button', { name: 'Nano Banana 2.1', exact: true }).click()
  await expect(page.getByLabel('图片模型')).toContainText('Nano Banana 2.1')
  await page.getByLabel('图片模型', { exact: true }).click()
  await page.getByRole('button', { name: 'Nano Banana 2.1渠道', exact: true }).click()
  await page.getByRole('button', { name: '测试渠道', exact: true }).click()
  await expect(page.getByLabel('图片模型', { exact: true })).toContainText('测试渠道')
  expect(preferences.image).toEqual({ model: 'nano-banana-2.1-all-in-one', channel: 'test-route' })
  await page.getByLabel('图片模型', { exact: true }).click()
  await page.getByRole('button', { name: 'Nano Banana 2.1渠道', exact: true }).click()
  await page
    .locator('.channel-options')
    .getByRole('button', { name: '自动（平台推荐）', exact: true })
    .click()
  expect(preferences.image).toEqual({ model: 'nano-banana-2.1-all-in-one', channel: null })
  await selectDropdown(page.getByLabel('图片清晰度'), '2K')
  await expect(page.getByLabel('图片清晰度')).toHaveAttribute('data-value', '2K')
  await page.getByRole('button', { name: '生成', exact: true }).click()

  await expect(page.getByText('自动化测试歌词').first()).toBeVisible()
  await expect(page.getByText('镜头缓慢推进').first()).toBeVisible()
  await page.locator('.script-line .dh-chips').click()
  const detail = page.getByRole('dialog')
  await expect(detail.locator('.identity-reference-tip')).toContainText('不从头肩照推断全身比例')
  await expect(detail.locator('.pcard-avatars img')).toHaveAttribute(
    'src',
    'https://tos.test/luoli.png',
  )
  await expect(detail.locator('.pcard-avatars .character-portrait')).not.toHaveClass(/legacy-sheet/)
  await detail.getByRole('button', { name: '视频', exact: true }).click()
  await detail.getByRole('button', { name: '调整生成参数' }).click()
  await page.locator('.options-content button[aria-label="视频模型"]').click()
  await expect(page.locator('[data-model-option]')).toHaveCount(12)
  await expect(page.getByRole('button', { name: 'Veo 3.1', exact: true })).toHaveCount(1)
  await page.keyboard.press('Escape')
  const videoSettings = page.getByRole('dialog', { name: '视频生成参数' })
  await selectDropdown(videoSettings.getByLabel('视频模型'), 'H3')
  await selectDropdown(videoSettings.getByLabel('H3 生成模式'), '首尾帧 FL2VA')
  await videoSettings.getByPlaceholder('https://…/last.jpg').fill('https://tos.test/last.jpg')
  await selectDropdown(videoSettings.getByLabel('视频模型'), 'Gemini Omni 1.1 Flash Preview')
  await expect(videoSettings.getByRole('alert')).toContainText('原配置已保留')
  await expect(videoSettings.getByLabel('视频模型')).toContainText('H3')
  await expect(videoSettings.getByPlaceholder('https://…/last.jpg')).toHaveValue(
    'https://tos.test/last.jpg',
  )
  await selectDropdown(videoSettings.getByLabel('H3 生成模式'), '纯文本 T2VA')
  await selectDropdown(videoSettings.getByLabel('视频模型'), 'Gemini Omni 1.1 Flash Preview')
  await expect(videoSettings.getByRole('alert')).toHaveCount(0)
  await expect(videoSettings.getByLabel('视频模型')).toContainText('Gemini Omni')
  await page
    .getByRole('dialog', { name: '视频生成参数' })
    .getByRole('button', { name: '确定' })
    .click()
  await detail.getByRole('button', { name: '调整生成参数' }).click()
  await expect(videoSettings).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(videoSettings).toHaveCount(0)
  await expect(detail).toBeVisible()
  await page.screenshot({ path: test.info().outputPath('headshot-in-shot-detail.png') })
  await detail.locator('.modal-header').getByRole('button', { name: '关闭' }).click()
  await expect(page.getByText('10012204').last()).toBeVisible()
  await expect(page.locator('.task-item').filter({ hasText: '10012204' })).toBeVisible()
  await expect(
    page.locator('.task-item').filter({ hasText: '10012204' }).locator('.task-status'),
  ).toHaveCount(0)

  await page
    .locator('.script-editor .header-actions')
    .getByRole('button', { name: '定制通用分镜', exact: true })
    .click()
  const general = page.locator('.modal').filter({ hasText: '定制通用分镜' })
  await expect(general.getByLabel('清晰度 *')).toHaveAttribute('data-value', '720p')
  const generalText = general.getByLabel('文本模型', { exact: true })
  const dropdownRows = [
    [general.getByLabel('清晰度 *'), generalText, general.getByLabel('视频模型', { exact: true })],
    [
      general.getByLabel('图片清晰度', { exact: true }),
      general.getByLabel('图片模型', { exact: true }),
    ],
  ]
  for (const [resolution, ...models] of dropdownRows) {
    const reference = (await resolution.boundingBox())!
    expect(reference.height).toBe(44)
    for (const model of models) {
      const box = (await model.boundingBox())!
      expect(box.width).toBeCloseTo(reference.width, 1)
      expect(box.height).toBe(reference.height)
      expect(box.y).toBe(reference.y)
    }
  }
  await expect(generalText).toContainText('测试渠道')
  await generalText.click()
  await page.getByRole('button', { name: 'Gemini 3.8 Flash渠道', exact: true }).click()
  await page
    .locator('.channel-options')
    .getByRole('button', { name: '自动（平台推荐）', exact: true })
    .click()
  expect(preferences.text).toEqual({ model: 'gemini-3.8-flash-all-in-one', channel: null })
  const scaleInputs = general.locator('input[type="number"]')
  await expect(scaleInputs.nth(0)).toHaveValue('4')
  await expect(scaleInputs.nth(1)).toHaveValue('13')
  await expect(scaleInputs.nth(2)).toHaveValue('170')
  await expect(general.getByLabel('视频模型')).toContainText('Gemini Omni')
  await expect(general.getByLabel('视频模型')).toBeEnabled()
  await general.getByLabel('视频模型').click()
  await page.getByRole('button', { name: 'Gemini Omni 1.1 Flash Preview', exact: true }).click()
  await expect(general.getByLabel('总时长（秒）')).toHaveValue('170')
  await expectDropdownOptions(general.getByLabel('画幅'), 2)
  await general.getByLabel('视频模型').click()
  await page.getByRole('button', { name: 'SD2.0', exact: true }).click()
  await general.getByLabel('总时长（秒）').fill('210')
  await general.getByLabel('视频模型').click()
  await expect(page.locator('[data-model-option]')).toHaveCount(12)
  await page.keyboard.press('Escape')
  await expect(general.getByLabel('图片模型')).toContainText('Nano Banana 2.1')
  await expect(general.getByLabel('图片模型')).toBeEnabled()
  const arrowOffsets = await general.getByRole('combobox').evaluateAll((elements) =>
    elements.map((element) => {
      const control = element.getBoundingClientRect()
      const arrow = element.querySelector('.generation-model-chevron')!.getBoundingClientRect()
      return Math.abs(arrow.y + arrow.height / 2 - (control.y + control.height / 2))
    }),
  )
  expect(arrowOffsets.length).toBeGreaterThan(2)
  for (const offset of arrowOffsets) expect(offset, '下拉箭头应垂直居中').toBeLessThan(1)
  await general.getByLabel('图片模型').click()
  await expect(page.locator('[data-model-option]')).toHaveCount(2)
  await expect(page.locator('.model-channel-menu')).not.toContainText(/all in one/i)
  await page.screenshot({ path: test.info().outputPath('image-model-options.png') })
  await page.keyboard.press('Escape')
  await selectDropdown(general.getByLabel('画幅'), '1:1')
  await general.getByLabel('图片模型').click()
  await page.getByRole('button', { name: 'Seedream Pro', exact: true }).click()
  await expect(general.getByLabel('图片模型')).toContainText('Seedream Pro')
  await expectDropdownOptions(general.getByLabel('图片清晰度'), ['1K', '2K'])
  await selectDropdown(general.getByLabel('图片清晰度'), '2K')
  await expect(general.getByLabel('图片清晰度')).toHaveAttribute('data-value', '2K')
  await selectDropdown(general.getByLabel('画幅'), '16:9')
  await expect(general.getByLabel('图片模型')).toContainText('Seedream Pro')
  await page.screenshot({ path: test.info().outputPath('image-model-select.png') })
  await general.getByLabel('图片模型').click()
  await page.getByRole('button', { name: 'Nano Banana 2.1', exact: true }).click()
  await expect(general.getByLabel('图片模型')).toContainText('Nano Banana 2.1')
  await selectDropdown(general.getByLabel('图片清晰度'), '4K')
  await expect(general.getByLabel('图片清晰度')).toHaveAttribute('data-value', '4K')
  const generate = general.getByRole('button', { name: '批量生成', exact: true })
  await expect(generate).toBeDisabled()
  await selectDropdown(general.getByLabel('二级分类 *'), '通用积极')
  await expect(general.getByText('未选择时，人物镜由视频模型自由生成人物')).toBeVisible()
  await expect(generate).toBeEnabled()
  await general.getByRole('button', { name: '取消' }).click()

  await page
    .locator('.script-editor .header-actions')
    .getByRole('button', { name: '随机通用分镜', exact: true })
    .click()
  const random = page.locator('.modal').filter({ hasText: '随机通用分镜' })
  const randomText = random.getByLabel('文本模型', { exact: true })
  await expect(randomText).toContainText('自动（平台推荐）')
  await randomText.click()
  await page.getByRole('button', { name: 'Gemini 3.8 Flash渠道', exact: true }).click()
  await page.getByRole('button', { name: '测试渠道', exact: true }).click()
  await expect(randomText).toContainText('测试渠道')
  expect(preferences.text).toEqual({ model: 'gemini-3.8-flash-all-in-one', channel: 'test-route' })
  await expect(random.getByText('音乐属性')).toBeVisible()
  await expect(random.getByText('生成规模')).toBeVisible()
  await expect(random.getByText('空镜数量')).toBeVisible()
  await expect(random.getByText('人物镜数量')).toBeVisible()
  await random.getByLabel('视频模型').click()
  await expect(page.locator('[data-model-option]')).toHaveCount(12)
  await expect(page.getByText('Seedance 系列')).toBeVisible()
  await expect(page.getByText('Wan 系列')).toBeVisible()
  await expect(page.getByText('H3', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Veo 3.1', exact: true })).toHaveCount(1)
  await page.keyboard.press('Escape')
  const requirements = random.getByRole('textbox', { name: '额外要求（可选）' })
  const userRequirements = '  保留慢镜头\n请勿生成下雨或雨天场景。  '
  await requirements.fill(userRequirements)
  await random.getByLabel('视频模型').click()
  await page.getByRole('button', { name: 'Wan3.0', exact: true }).click()
  const rainSwitch = random.getByRole('switch', { name: '避免雨天场景' })
  await expect(rainSwitch).toBeChecked()
  await expect(random.locator('.rain-scene-instruction')).toHaveText('请勿生成下雨或雨天场景。')
  await rainSwitch.uncheck()
  await expect(random.locator('.rain-scene-instruction')).toHaveCount(0)
  await expect(requirements).toHaveValue(userRequirements)
  await random.getByLabel('视频模型').click()
  await page.getByRole('button', { name: 'SD2.0', exact: true }).click()
  await expect(rainSwitch).toHaveCount(0)
  await random.getByLabel('视频模型').click()
  await page.getByRole('button', { name: 'Wan3.0', exact: true }).click()
  await expect(rainSwitch).toBeChecked()
  await expect(requirements).toHaveValue(userRequirements)
  await expect(random.getByText('视觉与人物设定')).toHaveCount(0)
  await expect(random.getByText(/人物素材/)).toHaveCount(0)
  await expect(random.getByLabel('图片模型 *')).toHaveCount(0)
  await random.getByLabel('空镜数量').fill('10')
  await random.getByLabel('人物镜数量').fill('90')
  await random.getByLabel('生成组数').fill('100')
  await expect(random.locator('.estimate')).toContainText('10000 个片段')
  await expect(random.locator('.modal-footer .btn-primary')).toBeEnabled()
  await random.getByLabel('生成组数').fill('101')
  await expect(random.locator('.modal-footer .btn-primary')).toBeDisabled()
  await random.getByRole('button', { name: '取消' }).click()

  await page.locator('.editor-footer').getByRole('button', { name: '创意视频' }).click()
  const creative = page.locator('.modal').filter({ hasText: '创意视频' })
  await expect(creative).toBeVisible()
  const creativeText = creative.getByLabel('文本模型', { exact: true })
  await expect(creativeText).toContainText('测试渠道')
  await creativeText.click()
  await page.getByRole('button', { name: 'Gemini 3.8 Flash渠道', exact: true }).click()
  await page
    .locator('.channel-options')
    .getByRole('button', { name: '自动（平台推荐）', exact: true })
    .click()
  expect(preferences.text).toEqual({ model: 'gemini-3.8-flash-all-in-one', channel: null })
  await expect(creative.getByRole('button', { name: /^Gemini / })).toBeVisible()
  await expect(creative.getByRole('button', { name: /^MiniMax 官方 / })).toBeVisible()
  await expect(creative.getByRole('button', { name: '文生视频' })).toBeVisible()
  await expect(creative.getByRole('button', { name: '首帧生成' })).toBeVisible()
  await expect(creative.getByRole('button', { name: '首尾帧生成' })).toBeVisible()
  await expect(creative.getByRole('button', { name: '多参考生成' })).toBeVisible()
  expect(unexpected, '不允许未声明的请求穿透真实服务').toEqual([])
  expect(pageErrors, '页面不应产生未处理异常').toEqual([])
})
