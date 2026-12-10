import { expect, type Page } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { randomUUID } from 'node:crypto'
import { agentTestHeaders, remoteCredentials } from './env'

interface Project {
  id: string
  name: string
  owned: boolean
  since: string
}
interface Task {
  id: string
  title: string
}

// Export acceptance runs on the same deployment as its fixture and its usage audit.
export async function verifyMaterialDownloads(
  page: Page,
  baseURL: string,
  capture: (page: Page, name: string) => Promise<void>,
) {
  const origin = new URL(baseURL).origin
  if (process.env.REMOTE_API_BASE_URL && new URL(process.env.REMOTE_API_BASE_URL).origin !== origin)
    throw new Error('浏览器和 API 必须指向同一环境')
  const localTarget = ['localhost', '127.0.0.1', '[::1]'].includes(new URL(origin).hostname)
  const tiers: Record<string, string> = {
    'https://mv-test.epaipix.com': 'test',
    'https://mv.epaipix.com': 'production',
  }
  const tier = localTarget ? 'local' : tiers[origin]
  if (!tier) throw new Error('请选择本地 MV、测试或正式站点')
  const host = tier === 'test' ? 'root@120.77.71.145' : 'root@120.24.38.200'
  const run = 'export-only-' + randomUUID()
  const headers = agentTestHeaders(run)
  const api = page.context().request
  const login = await api.post(origin + '/api/auth/login', { headers, data: remoteCredentials() })
  expect(login.ok()).toBeTruthy()
  const { user, accessToken } = await login.json()
  const auth = { ...headers, Authorization: 'Bearer ' + accessToken }
  const script = readFileSync('scripts/export_acceptance_fixture.py')
  function fixture(action: string, options: Record<string, string | undefined>) {
    const args = Buffer.from(
      JSON.stringify({ action, run, user: user.id, tier, ...options }),
    ).toString('base64')
    if (localTarget) {
      // Audit the same local database used by the development backend.
      const database = process.env.DATABASE_URL
      if (!database || !['127.0.0.1', 'localhost', '[::1]'].includes(new URL(database).hostname))
        throw new Error('本地验收需提供开发后端使用的本机 DATABASE_URL')
      return JSON.parse(
        execFileSync(resolve('backend/.venv/bin/python'), ['-', args], {
          input: script,
          cwd: resolve('backend'),
          env: { ...process.env, PYTHONPATH: resolve('backend') },
          timeout: 60000,
        }).toString(),
      )
    }
    return JSON.parse(
      execFileSync(
        'ssh',
        ['-oBatchMode=yes', host, 'docker exec -i mv-agent-frontend-backend-1 python - ' + args],
        { input: script, timeout: 60000 },
      ).toString(),
    )
  }
  const project: Project = fixture('prepare', { name: process.env.REAL_E2E_RESUME_GENERAL_PROJECT })
  const path = '/api/projects/' + project.id + '/material-exports'
  const blocked: string[] = []
  try {
    const get = async (path: string) => {
      const res = await api.get(origin + path, { headers: auth })
      expect(res.ok()).toBeTruthy()
      return res.json()
    }
    const projects: { id: string; tasks: Task[] }[] = await get('/api/projects')
    const tasks = projects.find((p) => p.id === project.id)?.tasks
    if (!tasks?.length) throw new Error('验收项目需要已完成的子项目')
    for (const task of tasks) {
      const detail = await get('/api/tasks/' + task.id)
      expect(detail.lines.length).toBeGreaterThan(0)
      for (const line of detail.lines) {
        expect(line.generationStatus).toBe('succeeded')
        expect(line.shotAssets.some((asset: { videoUrl?: string }) => asset.videoUrl)).toBeTruthy()
      }
    }
    const allowed = new Set([
      '/api/auth/refresh',
      '/api/generations/observed', // acknowledges already delivered results; never submits a job
      path,
      path + '/bundle',
      '/api/tasks/' + tasks[0].id + '/material-exports',
    ])
    await page.context().route('**/*', async (route) => {
      const request = route.request()
      const url = new URL(request.url())
      const ownApi = url.origin === origin && url.pathname.startsWith('/api/')
      if (
        !['GET', 'HEAD', 'OPTIONS'].includes(request.method()) &&
        !(ownApi && request.method() === 'POST' && allowed.has(url.pathname))
      ) {
        blocked.push(request.method() + ' ' + url.pathname)
        return route.abort('blockedbyclient')
      }
      return ownApi
        ? route.continue({ headers: { ...request.headers(), ...headers } })
        : route.continue()
    })
    await page.addInitScript(
      ({ id, task, user, site }) => {
        if (location.origin === site) {
          localStorage.setItem('mv_sidebar_song_' + user, id)
          localStorage.setItem('mv_sidebar_task_' + user, task)
        }
      },
      { id: project.id, task: tasks[0].id, user: user.id, site: origin },
    )
    await page.goto(origin + '/projects/' + project.id + '?agent_test_run_id=' + run)
    const folder = page.getByRole('button', { name: project.name, exact: true })
    const group = page.locator('.song-group').filter({ has: folder })
    if ((await folder.getAttribute('aria-expanded')) !== 'true') await folder.click()
    const pick = async (i: number) => {
      await group.locator('.task-main').nth(i).click()
      await expect(group.locator('.task-item.active .task-title')).toHaveText(tasks[i].title)
    }
    await pick(0)
    await page.locator('.line-wrapper .shot-thumb').first().click()
    const editor = page.locator('.modal').filter({ hasText: '编辑视频内容' })
    if (await editor.isVisible()) await editor.getByTitle('关闭').click()
    await expect(page.locator('.player-panel video')).toBeVisible()
    await capture(page, 'general-video-player-ready')
    await page.getByRole('button', { name: '导出素材', exact: true }).click()
    await expect(page.getByRole('button', { name: '下载素材', exact: true })).toBeVisible({
      timeout: 300000,
    })
    await capture(page, 'general-material-export-complete')
    await group.getByRole('button', { name: '导出全部', exact: true }).click()
    await expect(group.getByRole('status')).toHaveText('已导出 ' + tasks.length + ' 个子项目', {
      timeout: 300000,
    })
    for (let i = 0; i < tasks.length; i++) {
      await pick(i)
      await expect(page.getByRole('button', { name: '下载素材', exact: true })).toBeVisible()
    }
    const download = page.waitForEvent('download', { timeout: 300000 })
    await group.getByRole('button', { name: '下载全部', exact: true }).click()
    const file = await download
    expect(await file.failure()).toBeNull()
    const local = await file.path()
    if (!local) throw new Error('浏览器未收到总 ZIP')
    execFileSync('python3', [
      '-c',
      `
import sys, tempfile, shutil, zipfile
with zipfile.ZipFile(sys.argv[1]) as bundle:
    assert len(bundle.infolist()) == int(sys.argv[2]) and bundle.testzip() is None
    for entry in bundle.infolist():
        with bundle.open(entry) as src, tempfile.TemporaryFile() as tmp:
            shutil.copyfileobj(src,tmp,1024*1024)
            with zipfile.ZipFile(tmp) as child:
                assert child.testzip() is None and any(n.endswith(".mp4") for n in child.namelist())
`,
      local,
      String(tasks.length),
    ])
    await expect(page.getByRole('alertdialog')).toHaveCount(0)
    await capture(page, 'both-journeys-final-state')
    console.log('导出验收', run, '子 ZIP 数', tasks.length)
  } finally {
    try {
      await page.close()
      const counts = fixture('audit', { project: project.id, since: project.since })
      console.log('模型审计', run, counts, '拦截写请求', blocked)
      expect(counts).toEqual({ generation_jobs: 0, llm_call_logs: 0, token_usage_records: 0 })
      expect(blocked).toEqual([])
    } finally {
      if (project.owned)
        expect(
          (await api.delete(origin + '/api/projects/' + project.id, { headers: auth })).ok(),
        ).toBeTruthy()
    }
  }
}
