import { randomUUID } from 'node:crypto'
import { expect, type Page, type Request } from '@playwright/test'
import type { DigitalHuman } from '../../src/types'
import { localModelCatalog, mockSession } from './localApp'

// 即使外部配置指向远程环境，本文件也只加载本机页面；所有 API 和网络图片均在浏览器侧截断。
const MEDIA = 'https://headshot.tos.test'
export const REFERENCE = `${MEDIA}/user-reference-original.svg`
export const PROMPT = '单人正面大头照，身份特征由服务端模板编译'
export const STYLE = '自定义'
const svg = (width = 1024, height = 1536) =>
  `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}"><rect width="100%" height="100%" fill="#dddddd"/><ellipse cx="${width / 2}" cy="${height / 3}" rx="${width / 5}" ry="${height / 5}" fill="#996655"/></svg>`
export const referenceFile = {
  name: 'reference.svg',
  mimeType: 'image/svg+xml',
  buffer: Buffer.from(svg()),
}

function human(id: string, name: string, system = false): DigitalHuman {
  return {
    id,
    name,
    style: system ? '男' : STYLE,
    description: '短发、青年、圆脸',
    avatar: `${MEDIA}/${id}-thumbnail.svg`,
    originalAvatar: `${MEDIA}/${id}-original.svg`,
    scope: system ? 'system' : 'private',
    readOnly: system,
  }
}

export type Body = Record<string, unknown>
type Job = {
  id: string
  status: 'running' | 'succeeded' | 'failed'
  progress: number
  result: { urls: string[]; thumbnailUrls: string[] }
  error?: string
}
export async function mockApp(page: Page) {
  const runId = `headshot-${randomUUID()}`
  const state = {
    runId,
    humans: [
      { ...human('system-legacy', '系统旧头像', true), assetCode: '001' },
      human('system-headshot', '系统大头照', true),
      human('private-legacy', '私有旧头像'),
      human('private-headshot', '私有大头照'),
    ],
    uploads: [] as Request[],
    generations: [] as Body[],
    creates: [] as Body[],
    patches: [] as { id: string; body: Body }[],
    polls: [] as string[][],
    apiCalls: [] as string[],
    jobs: [] as Job[],
    generationStatus: 'succeeded' as Job['status'],
    manualReview: false,
    createGate: null as Promise<void> | null,
    patchGate: null as Promise<void> | null,
    failAvatarPatch: false,
  }
  const session = mockSession(
    {
      id: 'user-headshot',
      username: 'headshot-user',
      displayName: '大头照测试用户',
      role: 'user',
      isSuperAdmin: false,
    },
    'mock-headshot-token',
  )
  const getResponses: Record<string, unknown> = {
    '/api/release': { version: 'test' },
    '/api/projects': [{ id: 'project-headshot', name: '大头照旅程', tasks: [] }],
    '/api/digital-human-styles': [
      { id: 'style-system', name: '男', scope: 'system', readOnly: true },
      { id: 'style-private', name: STYLE, scope: 'private', readOnly: false },
    ],
    '/api/account/balance': {
      available: true,
      balance: '287.391936',
      balanceDisplay: '287.39',
      currency: 'credits',
      updatedAt: '2026-09-21T00:00:00Z',
    },
    '/api/account/all-in-one-credits': {
      available: true,
      remaining: '100000.000000',
      remainingDisplay: '100,000.00',
    },
    '/api/generation-preferences': {},
    '/api/model-options': localModelCatalog,
    '/api/storyboards/general/options': {
      genres: [{ value: '流行歌曲', label: '流行歌曲' }],
      seasons: ['春', '夏', '秋', '冬', '通用'],
      ageGroups: ['青年'],
      visualStyles: ['电影写实'],
      ratios: ['16:9', '9:16', '4:3', '1:1'],
    },
    '/api/creative/status': {
      providers: {
        gemini: { configured: false, model: 'mock' },
        minimax: { configured: false, model: 'mock' },
      },
      limits: { images: 9, videos: 3, audios: 3, videoSeconds: 15, audioSeconds: 15 },
      ratios: ['16:9', '9:16'],
      durationRange: [4, 15],
    },
  }

  // 仅静态页面/模块可直通本机 Vite。API 分支绝不 continue/fallback，包括未知端点。
  await page.context().route('**/*', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname
    const method = request.method()
    const json = (body: unknown, status = 200) =>
      route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })
    if (path.startsWith('/api/')) {
      state.apiCalls.push(`${method} ${path}`)
      const headers = request.headers()
      // 不注入测试头：验证登录链接触发的真实前端归因逻辑，刷新后也须保留三头。
      expect(headers['x-agent-name'], path).toBe('code-agent')
      expect(headers['x-agent-run-id'], path).toBe(runId)
      expect(headers['x-test-run-id'], path).toBe(runId)
      if (await session.respond(route)) return
      if (method === 'GET' && path === '/api/digital-humans') return json(state.humans)
      if (method === 'GET' && path in getResponses) return json(getResponses[path])
      if (method === 'POST' && path === '/api/uploads') {
        expect(url.searchParams.get('category')).toBe('digital-humans')
        expect(headers['content-type']).toContain('multipart/form-data; boundary=')
        state.uploads.push(request)
        return json({ url: REFERENCE, thumbnailUrl: `${MEDIA}/user-reference-thumbnail.svg` })
      }
      if (method === 'POST' && path === '/api/generations/images') {
        state.generations.push(request.postDataJSON() as Body)
        const id = `job-${state.generations.length}`
        state.jobs.push({
          id,
          status: state.generationStatus,
          progress: state.generationStatus === 'running' ? 40 : 100,
          result: {
            urls: [`${MEDIA}/${id}-original.svg`],
            thumbnailUrls: [`${MEDIA}/${id}-thumbnail.svg`],
          },
          ...(state.generationStatus === 'failed' ? { error: '模拟生成失败，请重试' } : {}),
          ...(state.manualReview ? { phase: 'manual_review' } : {}),
        })
        return json({ id, status: 'queued', progress: 0, prompt: PROMPT }, 202)
      }
      if (method === 'POST' && path === '/api/generations/status') {
        const { ids } = request.postDataJSON() as { ids: string[] }
        state.polls.push(ids)
        expect(headers['x-polling']).toBe('1')
        expect(ids.every((id) => state.jobs.some((job) => job.id === id))).toBe(true)
        return json(state.jobs.filter((job) => ids.includes(job.id)))
      }
      if (method === 'POST' && path.endsWith('/check-image')) {
        const job = state.jobs.find((item) => path === `/api/generations/${item.id}/check-image`)
        expect(job).toBeDefined()
        Object.assign(job!, { status: 'succeeded', phase: 'succeeded' })
        return json(job)
      }
      if (method === 'POST' && path === '/api/generations/observed') return json({ ok: true })
      if (method === 'POST' && path === '/api/generations/images/portrait-prompt')
        return json({ prompt: PROMPT })
      if (method === 'POST' && path === '/api/digital-humans') {
        const body = request.postDataJSON() as Body
        state.creates.push(body)
        if (state.createGate) await state.createGate
        const created = {
          ...human(`created-${state.creates.length}`, String(body.name)),
          description: String(body.description),
          avatar: String(body.avatar_thumbnail_url || body.avatar_url),
          originalAvatar: String(body.avatar_url),
          avatarPrompt: String(body.avatar_prompt),
        }
        state.humans.push(created)
        return json(created, 201)
      }
      if (method === 'PATCH' && path.startsWith('/api/digital-humans/')) {
        const id = path.split('/').at(-1)!
        const body = request.postDataJSON() as Body
        state.patches.push({ id, body })
        const current = state.humans.find((item) => item.id === id)
        expect(current, '只能更新已有私人人物').toBeDefined()
        expect(current?.readOnly, '系统人物不能发出修改请求').toBe(false)
        if (body.avatar_url) {
          if (state.patchGate) await state.patchGate
          if (state.failAvatarPatch) return json({ detail: '模拟头像保存失败，请重试' }, 500)
          Object.assign(current!, {
            avatar: body.avatar_thumbnail_url || body.avatar_url,
            originalAvatar: body.avatar_url,
            avatarPrompt: body.avatar_prompt,
          })
        } else {
          if (typeof body.name === 'string') current!.name = body.name
          if (typeof body.description === 'string') current!.description = body.description
        }
        return json(current)
      }
      return route.fallback()
    }
    if (request.resourceType() === 'image' || url.origin === MEDIA) {
      // 系统旧头像恰好 1.5，私有旧头像为 3，覆盖阈值及新竖图的混合列表。
      const dimensions = path.includes('system-legacy')
        ? [1536, 1024]
        : path.includes('private-legacy')
          ? [3072, 1024]
          : [1024, 1536]
      return route.fulfill({
        contentType: 'image/svg+xml',
        headers: { 'Access-Control-Allow-Origin': '*' },
        body: svg(dimensions[0], dimensions[1]),
      })
    }
    return route.fallback()
  })
  return state
}
