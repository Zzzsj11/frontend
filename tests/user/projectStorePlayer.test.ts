import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useProjectStore } from '../../src/stores/project'
import type { ScriptLine } from '../../src/types'

describe('playback clock driven by the registered video element', () => {
  const vidLine = (id: string, duration: number) =>
    ({
      id,
      generationStatus: 'succeeded',
      digitalHumanIds: [],
      shotOptions: {},
      voice: { status: 'none' },
      scene: { status: 'none' },
      shot: {
        status: 'done',
        assets: [{ id: `${id}-a`, videoUrl: 'https://tos.test/v.mp4', duration, isCurrent: true }],
        currentAssetId: `${id}-a`,
      },
    }) as unknown as ScriptLine

  let rafQueue: FrameRequestCallback[]

  beforeEach(() => {
    setActivePinia(createPinia())
    rafQueue = []
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
      rafQueue.push(cb)
      return rafQueue.length
    })
    vi.stubGlobal('cancelAnimationFrame', () => {})
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  const tickOnce = (now: number) => rafQueue.shift()?.(now)

  it('writes back the store clock from the video element while playing', () => {
    const store = useProjectStore()
    store.lines = [vidLine('l1', 5), vidLine('l2', 5)]
    const video = { currentTime: 2, paused: false, readyState: 2 } as HTMLVideoElement
    store.registerVideoEl(video)
    store.play()
    expect(store.isPlaying).toBe(true)

    tickOnce(performance.now())
    expect(store.currentTime).toBeCloseTo(2, 1) // clip.start(0) + video.currentTime(2)

    video.currentTime = 4.8
    tickOnce(performance.now() + 16)
    expect(store.currentTime).toBeCloseTo(4.8, 1)
    store.pause()
    store.registerVideoEl(null)
  })

  it('crosses the clip boundary on the video clock and stops at range end', () => {
    const store = useProjectStore()
    store.lines = [vidLine('l1', 5), vidLine('l2', 5)]
    const video = { currentTime: 4.9, paused: false, readyState: 2 } as HTMLVideoElement
    store.registerVideoEl(video)
    store.play()

    tickOnce(performance.now())
    expect(store.currentTime).toBeCloseTo(4.9, 1)
    // 视频播过片段末尾：下一帧换算 t=5.2，currentClip 切换到 l2
    video.currentTime = 5.2
    tickOnce(performance.now() + 16)
    expect(store.currentTime).toBeCloseTo(5.2, 1)
    // l2(start=5) 上视频时钟换算 5+5.2=10.2，越过全程末尾：停播并钳到 totalDuration
    tickOnce(performance.now() + 32)
    expect(store.isPlaying).toBe(false)
    expect(store.currentTime).toBe(10)
    store.registerVideoEl(null)
  })

  it('ignores the video clock while scrubbing so the dragged position sticks', () => {
    const store = useProjectStore()
    store.lines = [vidLine('l1', 5), vidLine('l2', 5)]
    const video = { currentTime: 2, paused: false, readyState: 2 } as HTMLVideoElement
    store.registerVideoEl(video)
    store.play()

    tickOnce(performance.now())
    expect(store.currentTime).toBeCloseTo(2, 1)

    // 拖动到第二个片段：scrubbing 期间不回写，位置不被视频弹回
    store.scrubbing = true
    store.seek(7)
    tickOnce(performance.now() + 32)
    expect(store.currentTime).toBeGreaterThan(6.9)
    expect(store.currentTime).toBeLessThan(7.5)

    // 松手后恢复视频时钟回写（当前片段 l2，start=5）
    store.scrubbing = false
    video.currentTime = 2.1
    tickOnce(performance.now() + 48)
    expect(store.currentTime).toBeCloseTo(7.1, 1)
    store.pause()
    store.registerVideoEl(null)
  })
})
