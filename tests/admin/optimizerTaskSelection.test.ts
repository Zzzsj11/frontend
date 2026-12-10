import { mount, flushPromises } from '@vue/test-utils'
import { defineComponent, h } from 'vue'
import { afterEach, expect, it, vi } from 'vitest'
import * as api from '../../src/api/adminPromptOptimizer'
import { usePromptOptimizerTasks } from '../../src/composables/usePromptOptimizerTasks'

afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
})
function task(id: string, status: string): api.PromptOptimizerTask {
  return {
    id,
    status,
    provider: 'gemini',
    model: 'test',
    duration: 1,
    inputPrompt: '',
    outputPrompt: '',
    ratio: '16:9',
    media: [],
    usage: {},
    error: '',
    createdAt: '',
  }
}
it.each(['select', 'unmount'])('discards a late optimizer response after %s', async (action) => {
  vi.useFakeTimers()
  let finish!: (value: api.PromptOptimizerTask) => void
  const query = vi.spyOn(api, 'queryPromptOptimizerTask').mockImplementation(
    () =>
      new Promise((resolve) => {
        finish = resolve
      }),
  )
  let observed!: ReturnType<typeof usePromptOptimizerTasks>
  const wrapper = mount(
    defineComponent({
      setup() {
        observed = usePromptOptimizerTasks(() => {})
        return () => h('span', observed.current.value?.id)
      },
    }),
  )
  observed.selectTask(task('A', 'running'))
  await vi.advanceTimersByTimeAsync(1500)
  expect(query).toHaveBeenCalledTimes(1)
  if (action === 'select') observed.selectTask(task('B', 'succeeded'))
  else wrapper.unmount()
  finish(task('A', 'running'))
  await flushPromises()
  if (action === 'select') expect(wrapper.text()).toBe('B')
  await vi.advanceTimersByTimeAsync(5000)
  expect(query).toHaveBeenCalledTimes(1)
  if (action === 'select') wrapper.unmount()
})
