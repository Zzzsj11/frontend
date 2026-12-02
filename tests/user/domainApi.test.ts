import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  createStoryboardLine,
  dataUrlToBlob,
  fetchSongProjects,
  generateShotVideo,
  uploadDataUrl,
} from '../../src/api/domain'

describe('digital human reference upload', () => {
  afterEach(() => vi.restoreAllMocks())

  it('decodes base64 and percent-encoded data URLs without fetching data:', () => {
    const jpeg = dataUrlToBlob('data:image/jpeg;base64,aGVsbG8=')
    const svg = dataUrlToBlob('data:image/svg+xml,%3Csvg%3E%3C%2Fsvg%3E')

    expect(jpeg.type).toBe('image/jpeg')
    expect(jpeg.size).toBe(5)
    expect(svg.type).toBe('image/svg+xml')
    expect(svg.size).toBe(11)
  })

  it('sends the decoded image directly to the upload API', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ url: 'https://tos.test/avatar.jpg' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    )

    await uploadDataUrl('data:image/jpeg;base64,aGVsbG8=', 'reference.jpg')

    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [url, init] = fetchMock.mock.calls[0]
    expect(url).toBe('/api/uploads?category=digital-humans')
    expect(init?.body).toBeInstanceOf(FormData)
    expect((init?.body as FormData).get('file')).toBeInstanceOf(Blob)
  })

  it('normalizes a newly created creative line before immediate H3 generation', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(
        JSON.stringify({
          id: 'line-creative',
          source: 'creative',
          shotType: 'creative',
          originalPrompt: '原始描述',
          optimizedPrompt: 'optimized prompt',
          shotPrompt: 'optimized prompt',
          digitalHumanIds: [],
          sceneAssets: [],
          shotAssets: [],
          voiceAssets: [],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    )

    const line = await createStoryboardLine('task-1', { source: 'creative' })

    expect(line.source).toBe('creative')
    expect(line.manual).toBe(true)
    expect(line.scene).toEqual({ status: 'none', imageUrl: undefined, originalImageUrl: undefined })
    expect(line.shot).toMatchObject({ status: 'none', assets: [] })
    expect(line.voice).toEqual({ status: 'none' })
  })
})

describe('project sidebar pagination', () => {
  afterEach(() => vi.restoreAllMocks())

  const projects = Array.from({ length: 203 }, (_, id) => ({
    id: String(id),
    name: String(id),
    tasks: [],
  }))
  const page = (items: typeof projects) =>
    new Response(JSON.stringify(items), { headers: { 'Content-Type': 'application/json' } })

  it('advances by returned rows and deduplicates overlapping pages', async () => {
    const fetch = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(page(projects.slice(0, 100)))
      .mockResolvedValueOnce(page(projects.slice(99, 199)))
      .mockResolvedValueOnce(page(projects.slice(199)))
    expect(await fetchSongProjects()).toEqual(projects)
    expect(fetch.mock.calls.map(([path]) => path)).toEqual([
      '/api/projects',
      '/api/projects?offset=100',
      '/api/projects?offset=200',
    ])
  })

  it('stops when a legacy backend ignores the offset', async () => {
    const fetch = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(page(projects))
      .mockResolvedValueOnce(page(projects))
    expect(await fetchSongProjects()).toEqual(projects)
    expect(fetch).toHaveBeenCalledTimes(2)
  })
})

describe('video generation prompt', () => {
  afterEach(() => vi.restoreAllMocks())

  it.each([
    ['  原分镜视频提示词。\n', '  原分镜视频提示词。\n'],
    ['', '场景提示词'],
  ])('uses the selected prompt verbatim', async (shotPrompt, expected) => {
    const response = (data: unknown) =>
      new Response(JSON.stringify(data), { headers: { 'Content-Type': 'application/json' } })
    const fetchMock = vi
      .spyOn(globalThis, 'fetch')
      .mockResolvedValueOnce(response({ id: 'job-video', status: 'queued' }))
      .mockResolvedValueOnce(
        response({
          id: 'job-video',
          status: 'succeeded',
          result: { videoUrl: '/media/videos/shot.mp4', duration: 5 },
        }),
      )
    await generateShotVideo('场景提示词', shotPrompt, [], 0, 0)
    expect(JSON.parse(String(fetchMock.mock.calls[0]?.[1]?.body)).prompt).toBe(expected)
  })
})
