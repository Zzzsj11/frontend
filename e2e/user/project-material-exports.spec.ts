import { expect, test } from '@playwright/test'

test('sidebar shows progress, blocks missing videos and downloads one project archive', async ({
  page,
}) => {
  let complete = false
  const submitted: string[] = []
  let directoryRequests = 0
  let inactiveCompleted = 17
  let attempts = 0
  let activeExports = false
  let firstReady = false
  let cancelBatch = false
  let bundleStatus = 'ready'
  let cleanupStage = '停止素材传输'
  let cancelRequestedAt = ''
  const bundleItem = () => ({
    id: 'bundle',
    kind: 'project_materials',
    status: bundleStatus,
    stage: cleanupStage,
    progress: 18,
    metadata: { downloadFilename: '追梦.zip', projectBatchId: 'bundle-test', cancelRequestedAt },
  })
  const exportStatuses = () =>
    ['one', 'two'].map((taskId) => ({
      id: taskId,
      taskId,
      status:
        taskId === 'two' ? 'ready' : cancelBatch ? 'cancelled' : firstReady ? 'ready' : 'running',
      metadata: { projectBatchId: 'batch-test' },
      createdAt: '2026-10-09T00:00:00Z',
    }))
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    if (!path.startsWith('/api/')) return route.continue()
    if (path.endsWith('/batch-test/cancel')) {
      cancelBatch = true
      return route.fulfill({ json: exportStatuses() })
    }
    if (path.endsWith('/bundle-test/cancel')) {
      bundleStatus = 'cancelling'
      cancelRequestedAt = new Date(Date.now() - 5000).toISOString()
      return route.fulfill({ json: [bundleItem()] })
    }
    if (path === '/api/material-exports/bundle') {
      return route.fulfill({ json: bundleItem() })
    }
    if (path === '/api/sidebar/video-progress') {
      expect(route.request().headers()['x-polling']).toBe('1')
      return route.fulfill({
        json: {
          progress: {
            one: { completed: 0, total: 19 },
            two: { completed: inactiveCompleted, total: 19 },
          },
          nextCursor: null,
        },
      })
    }
    if (path === '/api/projects') {
      directoryRequests++
      return route.fulfill({
        json: [
          {
            id: 'project',
            name: '追梦',
            hasActiveMaterialExports:
              (activeExports && !firstReady) || ['running', 'cancelling'].includes(bundleStatus),
            hasCancelledMaterialExports: bundleStatus === 'cancelled',
            tasks: [
              { id: 'one', title: '分镜一', videoProgress: { completed: 19, total: 19 } },
              { id: 'two', title: '分镜二', videoProgress: { completed: 17, total: 19 } },
            ],
          },
        ],
      })
    }
    if (path === '/api/projects/project/material-exports' && route.request().method() === 'GET') {
      return route.fulfill({
        json: ['running', 'cancelling', 'cancelled'].includes(bundleStatus)
          ? [...exportStatuses(), bundleItem()]
          : exportStatuses(),
      })
    }
    if (
      path.startsWith('/api/digital-human') ||
      (path.endsWith('/material-exports') && route.request().method() === 'GET')
    ) {
      return route.fulfill({ json: [] })
    }
    if (path === '/api/tasks/one') {
      return route.fulfill({
        json: {
          cast: [],
          status: 'ready',
          lines: Array.from({ length: 19 }, (_, index) => ({
            id: `line-${index}`,
            generationStatus: 'succeeded',
            shotAssets: [{ id: `asset-${index}`, videoUrl: '/shot.mp4', isCurrent: true }],
          })),
        },
      })
    }
    if (path.startsWith('/api/projects/') && path.endsWith('/material-exports')) {
      if (!complete) {
        return route.fulfill({
          status: 409,
          json: { detail: '子项目「分镜二」还有2个子任务没有完成，请完成后再进行导出' },
        })
      }
      if (++attempts === 1) {
        return route.fulfill({ status: 429, json: { detail: '队列已满' } })
      }
      const taskIds = ['one', 'two']
      submitted.push(...taskIds)
      activeExports = true
      return route.fulfill({
        status: 202,
        json: exportStatuses(),
      })
    }
    if (path.endsWith('/bundle')) {
      return route.fulfill({
        status: 202,
        json: {
          id: 'bundle',
          status: bundleStatus,
          progress: 18,
          metadata: { downloadFilename: '追梦.zip', projectBatchId: 'bundle-test' },
        },
      })
    }
    if (path.endsWith('/bundle/download')) {
      return route.fulfill({ json: { url: '/project-materials-fixture.zip' } })
    }
    return route.fulfill({ json: {} })
  })
  await page.route('**/project-materials-fixture.zip', (route) =>
    route.fulfill({
      contentType: 'application/zip',
      headers: { 'Content-Disposition': "attachment; filename*=UTF-8''%E8%BF%BD%E6%A2%A6.zip" },
      body: 'fixture zip',
    }),
  )
  await page.route('**/project-materials-fixture', (route) =>
    route.fulfill({
      contentType: 'text/html',
      body: '<html><body><div id="fixture"></div></body></html>',
    }),
  )
  await page.goto('/project-materials-fixture')
  const mount = () =>
    page.evaluate(async () => {
      const load = (path: string) => import(/* @vite-ignore */ path)
      const { createApp, h } = await load('/node_modules/.vite/deps/vue.js')
      const { createPinia } = await load('/node_modules/.vite/deps/pinia.js')
      const { useProjectStore } = await load('/src/stores/project.ts')
      const { default: Sidebar } = await load('/src/components/SongSidebar.vue')
      const { default: Dialog } = await load('/src/components/ConfirmDialog.vue')
      await load('/src/style.css')
      const pinia = createPinia()
      useProjectStore(pinia)
      createApp({ render: () => h('div', [h(Sidebar), h(Dialog)]) })
        .use(pinia)
        .mount('#fixture')
    })
  const expectSeparateRows = async () => {
    const folder = page.locator('.song-folder').filter({ hasText: '追梦' })
    for (const width of [232, 392]) {
      await page.locator('#fixture').evaluate((element, size) => {
        element.style.width = `${size}px`
      }, width)
      await expect
        .poll(() =>
          folder.evaluate((element) => {
            const heading = element.querySelector('.folder-main')!.getBoundingClientRect()
            const status = element.querySelector('[role="status"]')!.getBoundingClientRect()
            const buttons = [...element.querySelectorAll('.operation-buttons button')].map(
              (button) => button.getBoundingClientRect(),
            )
            return (
              heading.bottom <= status.top &&
              buttons.length >= 2 &&
              buttons.every(
                (button) => status.bottom <= button.top && button.top === buttons[0].top,
              )
            )
          }),
        )
        .toBe(true)
    }
  }
  await mount()
  await expect(page.getByText('各子项目开始打包时确定视频版本，排队期间仍可改选。')).toBeVisible()
  await expect(page.getByRole('button', { name: /分镜一.*已完成/ })).toBeVisible()
  await expect(page.getByRole('button', { name: /分镜二.*未完成：17\/19/ })).toBeVisible()
  await page.getByRole('button', { name: '导出全部' }).click()
  const modal = page.getByRole('alertdialog')
  await expect(modal).toContainText('子项目「分镜二」还有2个子任务没有完成，请完成后再进行导出')
  expect(submitted).toEqual([])
  await modal.getByRole('button', { name: '确定' }).click()

  const directoriesBeforeRefresh = directoryRequests
  inactiveCompleted = 18
  await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
  await expect(page.getByRole('button', { name: /分镜二.*未完成：18\/19/ })).toBeVisible()
  await expect(page.getByRole('button', { name: /分镜一.*已完成/ })).toBeVisible()
  expect(directoryRequests).toBe(directoriesBeforeRefresh)
  complete = true
  await page.getByRole('button', { name: '导出全部' }).click()
  await expect(page.getByRole('status')).toHaveText('等待导出队列空位')
  await expect(page.getByRole('status')).toHaveText('正在导出 1/2', { timeout: 10000 })
  await page.reload()
  await mount()
  await expect(page.getByRole('status')).toHaveText('正在导出 1/2')
  await expect(page.getByRole('button', { name: '导出全部' })).toBeDisabled()
  firstReady = true
  await expect(page.getByRole('status')).toHaveText('已导出 2 个子项目', { timeout: 10000 })
  expect(submitted).toEqual(['one', 'two'])
  const download = page.waitForEvent('download')
  await page.getByRole('button', { name: '下载全部' }).click()
  expect((await download).suggestedFilename()).toBe('追梦.zip')

  bundleStatus = 'running'
  await page.getByRole('button', { name: '下载全部' }).click()
  await expect(page.getByRole('status')).toHaveText('正在打包 18%')
  const cancellation = page.waitForResponse((response) =>
    response.url().endsWith('/bundle-test/cancel'),
  )
  await page.getByRole('button', { name: '取消', exact: true }).click()
  expect((await cancellation).ok()).toBe(true)
  await expect(page.getByRole('status')).toHaveText('正在取消')
  await expect(page.getByText(/停止素材传输.*已等待 (?:[5-9]|\d{2,}) 秒/)).toBeVisible()
  await expectSeparateRows()
  cleanupStage = '清理 OSS 上传分片'
  await page.reload()
  await mount()
  await expect(page.getByRole('status')).toHaveText('正在取消')
  await expect(page.getByText(/清理 OSS 上传分片.*已等待 (?:[5-9]|\d{2,}) 秒/)).toBeVisible()
  await expect(page.getByRole('button', { name: '下载全部' })).toBeDisabled()
  bundleStatus = 'cancelled'
  await expect(page.getByRole('status')).toHaveText('已取消')
  await page.reload()
  await mount()
  await expect(page.getByRole('status')).toHaveText('已取消')
  await expect(page.getByRole('button', { name: '下载全部' })).toBeEnabled()

  await page.getByRole('button', { name: '关闭取消提示' }).click()
  await expect(page.getByRole('status')).toHaveCount(0)
  await expect(page.locator('.operation-buttons button')).toHaveText(['导出全部', '下载全部'])
  await page.reload()
  await mount()
  await expect(page.getByRole('status')).toHaveCount(0)
  await expect(page.getByRole('button', { name: '下载全部' })).toBeEnabled()

  firstReady = false
  await page.getByRole('button', { name: '导出全部' }).click()
  await expect(page.getByRole('status')).toHaveText('正在导出 1/2')
  await page.getByRole('button', { name: '取消', exact: true }).click()
  await expect(page.getByRole('status')).toHaveText('已取消，保留 1 个已导出子项目')
  await expectSeparateRows()
  await page.getByRole('button', { name: '关闭取消提示' }).click()
  await expect(page.getByRole('status')).toHaveCount(0)
  await expect(page.locator('.operation-buttons button')).toHaveText(['导出全部', '下载全部'])
  await expect(page.getByRole('button', { name: '导出全部' })).toBeEnabled()
})
