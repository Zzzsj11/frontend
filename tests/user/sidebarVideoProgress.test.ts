import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { defineComponent, h, nextTick } from 'vue'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import * as projects from '../../src/api/projects'
import * as client from '../../src/api/client'
import { useSidebarProgress } from '../../src/composables/useSidebarProgress'
import { useProjectStore } from '../../src/stores/project'
import type { VideoProgress } from '../../src/types'

const updated = { completed: 2, total: 3 }
const previous = { completed: 0, total: 3 }
const response = (id: string) => new Map([[id, updated]])
const observeVisibility = () => document.dispatchEvent(new Event('visibilitychange'))

beforeEach(() => {
  vi.useFakeTimers()
  setActivePinia(createPinia())
})
afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

function mountSidebar() {
  const store = useProjectStore()
  store.songProjects = [
    {
      id: 'song',
      name: 'Song',
      tasks: ['a', 'b'].map((id) => ({
        id,
        title: id,
        updatedAt: '',
        videoProgress: { ...previous },
      })),
    },
  ]
  store.activeSongId = 'song'
  store.activeTaskId = 'a'
  const wrapper = mount(
    defineComponent({
      setup() {
        useSidebarProgress()
        return () => h('div')
      },
    }),
  )
  return { store, wrapper }
}

it('walks cursor pages with a cancellable polling request and returns the complete snapshot', async () => {
  const signal = new AbortController().signal
  const fetch = vi
    .spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(
      new Response(JSON.stringify({ progress: { a: previous }, nextCursor: 'a/b' })),
    )
    .mockResolvedValueOnce(
      new Response(JSON.stringify({ progress: { b: updated }, nextCursor: null })),
    )
  expect(await projects.fetchProjectVideoProgress(signal)).toEqual(
    new Map([
      ['a', previous],
      ['b', updated],
    ]),
  )
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([
    '/api/sidebar/video-progress',
    '/api/sidebar/video-progress?after=a%2Fb',
  ])
  for (const [, init] of fetch.mock.calls) {
    expect(new Headers(init?.headers).get('x-polling')).toBe('1')
    expect(init?.signal).toBeDefined()
  }
})

it('refreshes visible inactive tasks, coalesces overlapping events and preserves the active task', async () => {
  const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true)
  const snapshot = Promise.withResolvers<Map<string, VideoProgress>>()
  const fetch = vi
    .spyOn(projects, 'fetchProjectVideoProgress')
    .mockReturnValueOnce(snapshot.promise)
    .mockResolvedValue(response('a'))
  const { store, wrapper } = mountSidebar()
  try {
    await vi.advanceTimersByTimeAsync(30000)
    expect(fetch).not.toHaveBeenCalled()
    hidden.mockReturnValue(false)
    observeVisibility()
    observeVisibility()
    expect(fetch).toHaveBeenCalledTimes(1)
    // Task B opens while the server reply is in flight.
    store.activeTaskId = 'b'
    snapshot.resolve(
      new Map([
        ['a', updated],
        ['b', updated],
      ]),
    )
    await nextTick()
    const [inactive, active] = store.songProjects[0]!.tasks
    expect(inactive!.videoProgress).toEqual(updated)
    expect(active!.videoProgress).toEqual(previous)
    await vi.advanceTimersByTimeAsync(30000)
    expect(fetch).toHaveBeenCalledTimes(2)
  } finally {
    wrapper.unmount()
  }
})

it.each(['logout', 'unmount'])('ignores a late response after %s', async (stop) => {
  const session = new AbortController()
  vi.spyOn(client, 'currentSession').mockReturnValue(session.signal)
  vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
  const pending = Promise.withResolvers<Map<string, VideoProgress>>()
  const fetch = vi.spyOn(projects, 'fetchProjectVideoProgress').mockReturnValue(pending.promise)
  const { store, wrapper } = mountSidebar()
  observeVisibility()
  const signal = fetch.mock.calls[0]![0]
  if (stop === 'logout') session.abort()
  else wrapper.unmount()
  expect(signal.aborted).toBe(true)
  pending.resolve(response('b'))
  await nextTick()
  expect(store.songProjects[0]!.tasks[1]!.videoProgress).toEqual(previous)
  if (stop === 'logout') wrapper.unmount()
  observeVisibility()
  await vi.advanceTimersByTimeAsync(30000)
  expect(fetch).toHaveBeenCalledTimes(1)
})
