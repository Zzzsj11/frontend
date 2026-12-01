import { expect, test } from '@playwright/test'

test('sidebar shows progress, blocks missing videos and downloads one project archive', async ({
  page,
}) => {
  let complete = false
  const submitted: string[] = []
  let attempts = 0
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    if (!path.startsWith('/api/')) return route.continue()
    if (path === '/api/projects') {
      return route.fulfill({
        json: [
          {
            id: 'project',
            name: '追梦',
            tasks: [
              { id: 'one', title: '分镜一', videoProgress: { completed: 19, total: 19 } },
              { id: 'two', title: '分镜二', videoProgress: { completed: 17, total: 19 } },
            ],
          },
        ],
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
    if (path.endsWith('/plan')) {
      return complete
        ? route.fulfill({ json: { taskIds: ['one', 'two'] } })
        : route.fulfill({
            status: 409,
            json: { detail: '子项目「分镜二」还有2个子任务没有完成，请完成后再进行导出' },
          })
    }
    if (path.startsWith('/api/tasks/') && path.endsWith('/material-exports')) {
      const taskId = path.split('/')[3]
      if (taskId === 'two' && ++attempts === 1) {
        return route.fulfill({ status: 429, json: { detail: '队列已满' } })
      }
      submitted.push(taskId)
      return route.fulfill({
        status: 202,
        json: { id: taskId, taskId, status: 'ready', createdAt: '2026-10-09T00:00:00Z' },
      })
    }
    if (path.endsWith('/bundle')) {
      return route.fulfill({
        status: 202,
        json: { id: 'bundle', status: 'ready', metadata: { downloadFilename: '追梦.zip' } },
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
  await page.evaluate(async () => {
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
  await expect(page.getByRole('button', { name: /分镜一.*已完成/ })).toBeVisible()
  await expect(page.getByRole('button', { name: /分镜二.*未完成：17\/19/ })).toBeVisible()
  await page.getByRole('button', { name: '导出全部' }).click()
  const modal = page.getByRole('alertdialog')
  await expect(modal).toContainText('子项目「分镜二」还有2个子任务没有完成，请完成后再进行导出')
  expect(submitted).toEqual([])
  await modal.getByRole('button', { name: '确定' }).click()

  complete = true
  await page.getByRole('button', { name: '导出全部' }).click()
  await expect(page.getByRole('status')).toHaveText('等待导出队列空位')
  await expect(page.getByRole('status')).toHaveText('已导出 2 个子项目', { timeout: 10000 })
  expect(submitted).toEqual(['one', 'two'])
  const download = page.waitForEvent('download')
  await page.getByRole('button', { name: '下载全部' }).click()
  expect((await download).suggestedFilename()).toBe('追梦.zip')
})
