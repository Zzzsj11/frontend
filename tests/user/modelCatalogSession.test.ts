import { afterEach, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { apiRequest } from '../../src/api/client'
import { replaceSession } from '../../src/api/sessionLifetime'
import {
  loadGenerationModels,
  IMAGE_MODEL_OPTIONS,
  DEFAULT_IMAGE_MODEL,
} from '../../src/generationModels'
import { useGenerationPreferences } from '../../src/stores/generationPreferences'

vi.mock('../../src/api/client', () => ({ apiRequest: vi.fn() }))
afterEach(() => {
  replaceSession()
  vi.mocked(apiRequest).mockReset()
})

it('catalog values from a previous session cannot persist or replace a new login', async () => {
  let finish!: (rows: unknown[]) => void
  vi.mocked(apiRequest).mockResolvedValueOnce([{ id: 'old', name: 'Old', modality: 'image' }])
  await loadGenerationModels()
  expect(IMAGE_MODEL_OPTIONS.map((i) => i.value)).toEqual(['old'])
  vi.mocked(apiRequest).mockReturnValueOnce(
    new Promise<unknown[]>((resolve) => {
      finish = resolve
    }),
  )
  const old = loadGenerationModels(true)
  replaceSession()
  expect(IMAGE_MODEL_OPTIONS.map((i) => i.value)).toEqual([DEFAULT_IMAGE_MODEL])
  vi.mocked(apiRequest).mockResolvedValueOnce([{ id: 'new', name: 'New', modality: 'image' }])
  await loadGenerationModels()
  finish([{ id: 'old', name: 'Old', modality: 'image' }])
  await old
  expect(IMAGE_MODEL_OPTIONS.map((i) => i.value)).toEqual(['new'])
})

it('a new session for the same user and model does not share an in-flight channel request', async () => {
  setActivePinia(createPinia())
  const store = useGenerationPreferences()
  store.ownerId = 'same'
  let finish!: (rows: unknown) => void
  vi.mocked(apiRequest).mockReturnValueOnce(
    new Promise((resolve) => {
      finish = resolve
    }),
  )
  const old = store.loadChannels('video')
  replaceSession()
  vi.mocked(apiRequest).mockResolvedValueOnce({
    channels: [{ channel: 'new', available: true, priority: 1 }],
  })
  await store.loadChannels('video')
  finish({ channels: [{ channel: 'old', available: true, priority: 1 }] })
  await old
  expect(store.channels.video?.map((ch) => ch.channel)).toEqual(['new'])
})
