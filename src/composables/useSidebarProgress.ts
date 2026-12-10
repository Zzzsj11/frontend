import { onBeforeUnmount, onMounted, watch } from 'vue'
import { useProjectStore } from '../stores/project'
import { currentSession } from '../api/client'
import { fetchProjectVideoProgress } from '../api/projects'
import { videoProgress } from '../utils/videoProgress'

export function useSidebarProgress() {
  const store = useProjectStore()
  watch(
    () => [store.activeTaskId, store.songSwitching, videoProgress(store.lines)] as const,
    ([taskId, switching, progress]) => {
      if (!taskId || switching || !store.taskScripts[taskId]) return
      const song = store.songProjects.find((entry) => entry.id === store.activeSongId)
      const task = song?.tasks.find((entry) => entry.id === taskId)
      if (task) task.videoProgress = progress
    },
    { flush: 'post' },
  )

  let timer: ReturnType<typeof setInterval>
  let refreshing = false
  const lifetime = new AbortController()
  async function refresh() {
    if (
      document.hidden ||
      refreshing ||
      store.songProjectsLoading ||
      !store.songProjects.some((project) =>
        project.tasks.some((task) => task.id !== store.activeTaskId),
      )
    )
      return
    const signal = AbortSignal.any([currentSession(), lifetime.signal])
    refreshing = true
    try {
      const progress = await fetchProjectVideoProgress(signal)
      if (signal.aborted) return
      for (const project of store.songProjects) {
        for (const task of project.tasks) {
          const counts = progress.get(task.id)
          if (counts && task.id !== store.activeTaskId) task.videoProgress = counts
        }
      }
    } catch {
      // 暂时断线时继续展示上次计数，下轮可从服务端重新获取。
    } finally {
      refreshing = false
    }
  }
  onMounted(() => {
    timer = setInterval(refresh, 30_000)
    document.addEventListener('visibilitychange', refresh)
  })
  onBeforeUnmount(() => {
    clearInterval(timer)
    lifetime.abort()
    document.removeEventListener('visibilitychange', refresh)
  })
}
