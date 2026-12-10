import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useProjectStore } from '../../src/stores/project'
import * as domainApi from '../../src/api/domain'
import type { DigitalHuman } from '../../src/types'

describe('digital human generation as headshots', () => {
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('loads original images alongside thumbnails without a system template dependency', async () => {
    const store = useProjectStore()
    vi.spyOn(domainApi, 'fetchSongProjects').mockResolvedValue([])
    vi.spyOn(domainApi, 'fetchDigitalHumanStyles').mockResolvedValue([])
    vi.spyOn(domainApi, 'fetchDigitalHumans').mockResolvedValue([
      {
        id: 'dh-system-001',
        name: '系统人物',
        style: '女',
        description: '',
        avatar: 'https://tos.test/thumbnails/001.jpg',
        originalAvatar: 'https://tos.test/001.jpg',
        readOnly: true,
      },
    ])
    await store.loadSongProjects()
    expect(store.digitalHumans[0].originalAvatar).toBe('https://tos.test/001.jpg')
    expect(store.digitalHumans[0].avatar).toBe('https://tos.test/thumbnails/001.jpg')
  })

  it('keeps an uploaded character name out of the identity description', async () => {
    const imageApi = await import('../../src/api/imageGen')
    const store = useProjectStore()
    store.dhStyleIds = { 女: 'style-female' }
    store.dhStyles = ['女']
    vi.spyOn(domainApi, 'uploadDataUrl').mockResolvedValue({ url: 'https://tos.test/upload.jpg' })
    const generate = vi
      .spyOn(imageApi, 'generateImageAsset')
      .mockResolvedValue({ url: 'https://tos.test/generated.png' })
    vi.spyOn(domainApi, 'createDigitalHuman').mockResolvedValue({
      id: 'dh-uploaded',
      name: '女10',
      style: '女',
      description: '',
      avatar: 'https://tos.test/generated.png',
    })
    vi.spyOn(store, 'ensureDhStyle').mockImplementation(() => {})
    await store.addCustomDigitalHuman({
      name: '女10',
      style: '女',
      avatar: 'data:image/png;base64,AA==',
    })
    expect(generate).toHaveBeenCalledWith(
      '',
      expect.objectContaining({
        portrait: { description: '', style: '女' },
        size: '1024x1536',
        image: 'https://tos.test/upload.jpg',
      }),
      expect.any(Function),
    )
    expect(domainApi.createDigitalHuman).toHaveBeenCalledWith(
      expect.objectContaining({ name: '女10', description: '' }),
    )
  })

  it('generates without an uploaded image instead of sending an initials placeholder', async () => {
    const imageApi = await import('../../src/api/imageGen')
    const store = useProjectStore()
    store.dhStyleIds = { 女: 'style-female' }
    store.dhStyles = ['女']
    const upload = vi.spyOn(domainApi, 'uploadDataUrl')
    const generate = vi
      .spyOn(imageApi, 'generateImageAsset')
      .mockResolvedValue({ url: 'https://tos.test/new.png' })
    vi.spyOn(domainApi, 'createDigitalHuman').mockResolvedValue({
      id: 'new',
      name: '新人物',
      style: '女',
      description: '短发',
      avatar: 'https://tos.test/new.png',
    })
    await store.addCustomDigitalHuman({ name: '新人物', style: '女', description: '短发' })
    expect(upload).not.toHaveBeenCalled()
    expect(generate.mock.calls[0][1]).toEqual({
      size: '1024x1536',
      quality: 'auto',
      portrait: { description: '短发', style: '女' },
    })
    expect(store.castIds).toEqual([])
    expect(store.dhGenerating).toBe(false)
    expect(store.dhGeneratingPhase).toBe('')
  })

  it('does not generate or create a character when reference upload fails', async () => {
    const imageApi = await import('../../src/api/imageGen')
    const store = useProjectStore()
    store.dhStyleIds = { 女: 'style-female' }
    store.dhStyles = ['女']
    vi.spyOn(domainApi, 'uploadDataUrl').mockRejectedValue(new Error('上传失败'))
    const generate = vi.spyOn(imageApi, 'generateImageAsset')
    const create = vi.spyOn(domainApi, 'createDigitalHuman')
    await expect(
      store.addCustomDigitalHuman({
        name: '新人物',
        style: '女',
        avatar: 'data:image/jpeg;base64,AA==',
      }),
    ).rejects.toThrow('上传失败')
    expect(generate).not.toHaveBeenCalled()
    expect(create).not.toHaveBeenCalled()
    expect(store.dhGenerating).toBe(false)
    expect(store.dhGeneratingPhase).toBe('')
  })

  it('resumes the existing image job and only finalizes the returned headshot', async () => {
    const imageApi = await import('../../src/api/imageGen')
    const store = useProjectStore()
    localStorage.setItem(
      'mv:pending-dh:anonymous',
      JSON.stringify({
        mode: 'uploaded',
        jobId: 'job-pending',
        name: '恢复人物',
        style: '女',
        styleId: 'female',
        description: '短发',
      }),
    )
    const wait = vi.spyOn(imageApi, 'waitForImageAsset').mockResolvedValue({
      url: 'https://tos.test/headshot.png',
      thumbnailUrl: 'https://tos.test/headshot-thumb.png',
    })
    vi.spyOn(imageApi, 'fetchPortraitPrompt').mockResolvedValue('单张正面头肩大头照')
    const generate = vi.spyOn(imageApi, 'generateImageAsset')
    const create = vi.spyOn(domainApi, 'createDigitalHuman').mockResolvedValue({
      id: 'restored',
      name: '恢复人物',
      style: '女',
      description: '短发',
      avatar: 'https://tos.test/headshot-thumb.png',
    })
    store.dhStyleIds = { 女: 'female' }
    store.dhStyles = ['女']
    await store.resumePendingDigitalHuman()
    expect(wait).toHaveBeenCalledWith('job-pending')
    expect(generate).not.toHaveBeenCalled()
    expect(create).toHaveBeenCalledWith(
      expect.objectContaining({
        avatar: 'https://tos.test/headshot.png',
        thumbnail: 'https://tos.test/headshot-thumb.png',
        source: 'uploaded',
      }),
    )
    expect(store.digitalHumans.map((h) => h.id)).toEqual(['restored'])
    expect(localStorage.getItem('mv:pending-dh:anonymous')).toBeNull()
    expect(store.dhGenerating).toBe(false)
  })

  it('sends only the identity reference for a single portrait headshot', async () => {
    const store = useProjectStore()
    store.dhStyleIds = { 古风: 'style-1' }
    const calls: { url: string; body?: Record<string, unknown> }[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      const body = init?.body
        ? (JSON.parse(String(init.body)) as Record<string, unknown>)
        : undefined
      calls.push({ url, body })
      if (url === '/api/generations/images')
        return json({
          id: 'job-dh',
          status: 'queued',
          progress: 0,
          prompt: '生成单张正面头肩大头照。角色描述：青衣少女。',
        })
      if (url === '/api/generations/status')
        return json([
          {
            id: 'job-dh',
            status: 'succeeded',
            progress: 100,
            result: {
              urls: ['https://tos.test/dh.png'],
              thumbnailUrls: ['https://tos.test/dh-t.png'],
            },
          },
        ])
      if (url === '/api/generations/job-dh')
        return json({
          id: 'job-dh',
          status: 'succeeded',
          progress: 100,
          result: {
            urls: ['https://tos.test/dh.png'],
            thumbnailUrls: ['https://tos.test/dh-t.png'],
          },
        })
      // ensureDhStyle 对新风格做 fire-and-forget 登记（POST /digital-human-styles）
      if (url === '/api/digital-human-styles') return json({ id: 'style-1', name: '古风' })
      if (url === '/api/digital-humans')
        return json({
          id: 'dh-new',
          name: '小月',
          style: '古风',
          avatar: 'https://tos.test/dh-t.png',
          description: '青衣少女',
          scope: 'private',
        })
      return json({}, 404)
    })

    const dh = await store.generateDigitalHuman({
      name: '小月',
      style: '古风',
      description: '青衣少女',
      referenceImage: 'https://tos.test/user-photo.png',
    })
    expect(dh.id).toBe('dh-new')

    const creation = calls.find((call) => call.url === '/api/generations/images')
    expect(creation, '未发起生图请求').toBeDefined()
    expect(creation!.body?.images).toEqual(['https://tos.test/user-photo.png'])
    expect(creation!.body?.size).toBe('1024x1536')
    expect(creation!.body?.n).toBe(1)
    // 提示词由后端注册中心模板拼装：前端只传原始 portrait 参数，prompt 留空
    expect(creation!.body?.prompt).toBe('')
    expect(creation!.body?.portrait).toEqual({ description: '青衣少女', style: '古风' })
    // 最终生效的 prompt 来自后端响应，随数字人落库 avatar_prompt
    const dhCreation = calls.find((call) => call.url === '/api/digital-humans')
    expect(String(dhCreation!.body?.avatar_prompt)).toContain('单张正面头肩大头照')
    // 任务创建后留了恢复草稿，完成后又清理掉
    expect(localStorage.getItem('mv:pending-dh:anonymous')).toBeNull()
  })

  it('omits images without a user reference even if system humans are loaded', async () => {
    const store = useProjectStore()
    store.dhStyleIds = { 古风: 'style-1' }
    store.digitalHumans = [
      {
        id: 'dh-system-001',
        name: '系统',
        style: '女',
        description: '',
        avatar: 'https://tos.test/system.jpg',
        originalAvatar: 'https://tos.test/original-system.jpg',
        readOnly: true,
      },
    ]
    const calls: { url: string; body?: Record<string, unknown> }[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      const body = init?.body
        ? (JSON.parse(String(init.body)) as Record<string, unknown>)
        : undefined
      calls.push({ url, body })
      if (url === '/api/generations/images')
        return json({ id: 'job-dh', status: 'queued', progress: 0 })
      if (url === '/api/generations/status')
        return json([
          {
            id: 'job-dh',
            status: 'succeeded',
            progress: 100,
            result: { urls: ['https://tos.test/dh.png'] },
          },
        ])
      if (url === '/api/generations/job-dh')
        return json({
          id: 'job-dh',
          status: 'succeeded',
          progress: 100,
          result: { urls: ['https://tos.test/dh.png'] },
        })
      if (url === '/api/digital-human-styles') return json({ id: 'style-1', name: '古风' })
      if (url === '/api/digital-humans')
        return json({
          id: 'dh-new',
          name: '小月',
          style: '古风',
          avatar: 'https://tos.test/dh.png',
          description: '',
          scope: 'private',
        })
      return json({}, 404)
    })

    await store.generateDigitalHuman({ name: '小月', style: '古风', description: '青衣少女' })
    const creation = calls.find((call) => call.url === '/api/generations/images')
    expect(creation!.body).not.toHaveProperty('images')
  })
})

describe('digital human avatar regeneration as headshots', () => {
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

  const dhFixture = (overrides: Record<string, unknown>) =>
    ({
      id: 'dh-1',
      name: '小月',
      style: '古风',
      description: '青衣少女',
      avatar: 'https://tos.test/old.png',
      avatarPrompt: '',
      scope: 'private',
      readOnly: false,
      ...overrides,
    }) as unknown as DigitalHuman

  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('sends the current original avatar as the only reference and persists private humans', async () => {
    const store = useProjectStore()
    store.digitalHumans = [
      dhFixture({ name: '女10', description: '', originalAvatar: 'https://tos.test/original.png' }),
    ]
    const calls: { url: string; method?: string; body?: Record<string, unknown> }[] = []
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input)
      const body = init?.body
        ? (JSON.parse(String(init.body)) as Record<string, unknown>)
        : undefined
      calls.push({ url, method: init?.method, body })
      if (url === '/api/generations/images')
        return json({ id: 'job-re', status: 'queued', progress: 0 })
      if (url === '/api/generations/status')
        return json([
          {
            id: 'job-re',
            status: 'succeeded',
            progress: 100,
            result: {
              urls: ['https://tos.test/new.png'],
              thumbnailUrls: ['https://tos.test/new-t.png'],
            },
          },
        ])
      if (url === '/api/generations/job-re')
        return json({
          id: 'job-re',
          status: 'succeeded',
          progress: 100,
          result: {
            urls: ['https://tos.test/new.png'],
            thumbnailUrls: ['https://tos.test/new-t.png'],
          },
        })
      if (url === '/api/digital-humans/dh-1') return json({})
      return json({}, 404)
    })

    await store.regenerateDigitalHumanAvatar('dh-1')

    const creation = calls.find((call) => call.url === '/api/generations/images')
    expect(creation!.body?.images).toEqual(['https://tos.test/original.png'])
    expect(creation!.body?.size).toBe('1024x1536')
    expect(creation!.body?.portrait).toEqual({ description: '', style: '古风' })
    const patch = calls.find((call) => call.url === '/api/digital-humans/dh-1')
    expect(patch?.method).toBe('PATCH')
    expect(patch?.body?.avatar_url).toBe('https://tos.test/new.png')
    // 本地状态同步：头像用缩略图，originalAvatar 用原图
    expect(store.digitalHumans[0].avatar).toBe('https://tos.test/new-t.png')
    expect(store.digitalHumans[0].originalAvatar).toBe('https://tos.test/new.png')
  })

  it('does not generate or change read-only system humans', async () => {
    const store = useProjectStore()
    store.digitalHumans = [dhFixture({ id: 'dh-system-001', scope: 'system', readOnly: true })]
    const fetchMock = vi.spyOn(globalThis, 'fetch')
    await store.regenerateDigitalHumanAvatar('dh-system-001')
    expect(store.digitalHumans[0].avatar).toBe('https://tos.test/old.png')
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('keeps the previous avatar when persisting the replacement fails', async () => {
    const imageApi = await import('../../src/api/imageGen')
    const store = useProjectStore()
    store.digitalHumans = [dhFixture({})]
    vi.spyOn(imageApi, 'generateImageAsset').mockResolvedValue({ url: 'https://tos.test/new.png' })
    vi.spyOn(domainApi, 'updateDigitalHuman').mockRejectedValue(new Error('保存失败'))
    await expect(store.regenerateDigitalHumanAvatar('dh-1')).rejects.toThrow('保存失败')
    expect(store.digitalHumans[0].avatar).toBe('https://tos.test/old.png')
    expect(store.dhRegeneratingId).toBeNull()
  })
})
