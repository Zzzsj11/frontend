import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import * as api from '../../src/api/storyboardBatchProgress'
import BatchProgress from '../../src/components/StoryboardBatchProgress.vue'
import ScriptEditor from '../../src/components/ScriptEditor.vue'
import { useAuthStore } from '../../src/stores/auth'
import { useProjectStore } from '../../src/stores/project'
import type { StoryboardBatchProgress } from '../../src/types'

const sample: StoryboardBatchProgress = {
  batchId: 'batch',
  kind: 'video',
  groupCount: 2,
  total: 10,
  queued: 5,
  running: 3,
  succeeded: 1,
  failed: 1,
  reconciling: 1,
  needsReview: 1,
  terminal: false,
}
const terminal = {
  ...sample,
  queued: 0,
  running: 0,
  reconciling: 0,
  needsReview: 0,
  succeeded: 9,
  terminal: true,
}

describe('整批生成进度', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    setActivePinia(createPinia())
  })
  afterEach(() => {
    vi.restoreAllMocks()
    vi.useRealTimers()
  })

  it('显示互斥的执行和核对数量，所有片段结束后停止定时请求', async () => {
    const fetch = vi
      .spyOn(api, 'fetchStoryboardBatchProgress')
      .mockResolvedValueOnce(sample)
      .mockResolvedValue(terminal)
    const wrapper = mount(BatchProgress, { props: { taskId: 'first' } })
    await flushPromises()
    for (const text of [
      '本批首次视频生成',
      '2 组，共 10 条',
      '已完成 1',
      '待生成 5',
      '生成中 1',
      '自动核对中 1',
      '待人工核对 1',
      '失败或取消 1',
    ]) {
      expect(wrapper.text()).toContain(text)
    }
    await vi.advanceTimersByTimeAsync(10_000)
    expect(wrapper.text()).toContain('已完成 9')
    await vi.advanceTimersByTimeAsync(120_000)
    expect(fetch).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('失败后退避，只有待人工核对时可手动刷新', async () => {
    const fetch = vi
      .spyOn(api, 'fetchStoryboardBatchProgress')
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce({
        ...sample,
        queued: 0,
        running: 1,
        needsReview: 1,
        reconciling: 0,
        succeeded: 8,
      })
      .mockResolvedValue(terminal)
    const wrapper = mount(BatchProgress, { props: { taskId: 'first' } })
    await flushPromises()
    expect(wrapper.text()).toContain('进度更新暂时中断')
    await vi.advanceTimersByTimeAsync(19_999)
    expect(fetch).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(1)
    expect(wrapper.text()).toContain('待人工核对 1')
    await vi.advanceTimersByTimeAsync(90_000)
    expect(fetch).toHaveBeenCalledTimes(2)
    await wrapper.get('button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('已完成 9')
    wrapper.unmount()
  })

  it('在隐藏页面暂停并中止在途响应，返回页面立即读取进度', async () => {
    let hidden = false
    vi.spyOn(document, 'hidden', 'get').mockImplementation(() => hidden)
    const fetch = vi
      .spyOn(api, 'fetchStoryboardBatchProgress')
      .mockReturnValueOnce(new Promise(() => {}))
      .mockResolvedValue(terminal)
    const wrapper = mount(BatchProgress, { props: { taskId: 'first' } })
    hidden = true
    document.dispatchEvent(new Event('visibilitychange'))
    expect(fetch.mock.calls[0][1].aborted).toBe(true)
    await vi.advanceTimersByTimeAsync(120_000)
    expect(fetch).toHaveBeenCalledTimes(1)
    hidden = false
    document.dispatchEvent(new Event('visibilitychange'))
    await flushPromises()
    expect(wrapper.text()).toContain('已完成 9')
    wrapper.unmount()
  })

  it('仅为已登录的服务端批次读进度，切换子项目和退出会中止先前请求', async () => {
    const auth = useAuthStore()
    auth.user = {
      id: 'owner',
      role: 'user',
      displayName: 'Owner',
      username: 'owner',
      mustChangePassword: false,
    }
    const store = useProjectStore()
    store.activeTaskId = 'first'
    let resolveFirst!: (value: StoryboardBatchProgress) => void
    const fetch = vi
      .spyOn(api, 'fetchStoryboardBatchProgress')
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveFirst = resolve
        }),
      )
      .mockResolvedValue({ ...sample, kind: 'storyboard_line' })
    const wrapper = mount(ScriptEditor)
    expect(fetch).not.toHaveBeenCalled()
    store.activeStoryboardConfig = { serverManaged: true }
    await nextTick()
    expect(fetch.mock.calls[0][0]).toBe('first')
    store.activeTaskId = 'second'
    await flushPromises()
    expect(fetch.mock.calls[0][1].aborted).toBe(true)
    resolveFirst(sample)
    await flushPromises()
    expect(wrapper.text()).toContain('本批分镜提示词')
    expect(wrapper.text()).not.toContain('本批首次视频生成')
    auth.user = null
    await nextTick()
    await vi.advanceTimersByTimeAsync(60_000)
    expect(fetch).toHaveBeenCalledTimes(2)
    expect(wrapper.findComponent(BatchProgress).exists()).toBe(false)
    wrapper.unmount()
  })
})
