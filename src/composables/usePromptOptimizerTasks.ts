import { computed, onBeforeUnmount, ref } from 'vue'
import { queryPromptOptimizerTask, type PromptOptimizerTask } from '../api/adminPromptOptimizer'

export function usePromptOptimizerTasks(onError: (message: string) => void) {
  const tasks = ref<PromptOptimizerTask[]>([])
  const selectedId = ref('')
  const current = computed(() => tasks.value.find((task) => task.id === selectedId.value) ?? null)
  let pollTimer: ReturnType<typeof setTimeout> | undefined
  let controller: AbortController | undefined
  let disposed = false
  function stopPoll() {
    clearTimeout(pollTimer)
    controller?.abort()
  }
  function remember(task: PromptOptimizerTask) {
    const index = tasks.value.findIndex((item) => item.id === task.id)
    if (index < 0) tasks.value.unshift(task)
    else tasks.value[index] = task
  }
  function selectTask(task: PromptOptimizerTask) {
    if (disposed) return
    stopPoll()
    remember(task)
    selectedId.value = task.id
    if (!['queued', 'running'].includes(task.status)) return
    const observation = new AbortController()
    controller = observation
    async function tick() {
      try {
        const item = await queryPromptOptimizerTask(task.id, observation.signal)
        if (observation.signal.aborted) return
        remember(item)
        if (['queued', 'running'].includes(item.status)) pollTimer = setTimeout(tick, 4000)
      } catch (reason) {
        if (!observation.signal.aborted)
          onError(reason instanceof Error ? reason.message : '查询优化任务失败')
      }
    }
    pollTimer = setTimeout(tick, 1500)
  }
  onBeforeUnmount(() => {
    disposed = true
    stopPoll()
  })
  return { tasks, current, selectTask, stopPoll }
}
