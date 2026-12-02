<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import * as api from '../api/domain'
import { currentSession } from '../api/client'
import type { MaterialExport } from '../types'
import { ApiError, reportApiError } from '../errorBus'
import { confirmDialog } from '../composables/useConfirmDialog'
import { useProjectStore } from '../stores/project'
import { abortableSleep } from '../utils/generationPoller'

const props = defineProps<{ projectId: string; projectName: string; hasActiveExports?: boolean }>()

const store = useProjectStore()
const lifetime = new AbortController()
const busy = ref(false)
const status = ref('')

const isActive = (item: MaterialExport) => ['queued', 'running'].includes(item.status)

async function watchExports(items: MaterialExport[], signal: AbortSignal) {
  const ids = new Set(items.map((item) => item.id))
  while (true) {
    signal.throwIfAborted()
    for (const item of items) store._upsertMaterialExport(item)
    const completed = items.filter((item) => item.status === 'ready').length
    if (!items.some(isActive)) {
      const failed = items.find((item) => item.status !== 'ready')
      if (failed) {
        const project = store.songProjects.find((entry) => entry.id === props.projectId)
        const title =
          project?.tasks.find((task) => task.id === failed.taskId)?.title || failed.taskId
        throw new Error(`子项目「${title}」导出失败：${failed.error || '请重试'}`)
      }
      status.value = `已导出 ${completed} 个子项目`
      return
    }
    status.value = `正在导出 ${completed}/${ids.size}`
    await abortableSleep(1500, signal)
    items = (await api.fetchProjectMaterialExports(props.projectId, signal)).filter((item) =>
      ids.has(item.id),
    )
    if (items.length !== ids.size) throw new Error('导出任务已更新，请刷新后查看')
  }
}

async function waitForQueue<T>(submit: () => Promise<T>, signal: AbortSignal): Promise<T> {
  while (!signal.aborted) {
    try {
      return await submit()
    } catch (error) {
      if (!(error instanceof ApiError) || error.status !== 429) throw error
      status.value = '等待导出队列空位'
      await abortableSleep(Math.max(3000, error.retryAfterMs ?? 0), signal)
    }
  }
  signal.throwIfAborted()
  throw new Error('导出已取消')
}

async function run(action: 'export' | 'download') {
  if (busy.value) return
  busy.value = true
  status.value = ''
  const signal = AbortSignal.any([lifetime.signal, currentSession()])
  try {
    if (action === 'export') {
      const exports = await waitForQueue(
        () => api.exportProjectMaterials(props.projectId, signal),
        signal,
      )
      for (const item of exports) {
        store._upsertMaterialExport(item)
        if (store.activeTaskId === item.taskId) void store._watchMaterialExport(item)
      }
      await watchExports(exports, signal)
    } else {
      let item = await waitForQueue(
        () => api.bundleProjectMaterials(props.projectId, signal),
        signal,
      )
      while (!signal.aborted && ['queued', 'running'].includes(item.status)) {
        status.value = `正在打包 ${item.progress}%`
        await abortableSleep(3000, signal)
        signal.throwIfAborted()
        item = await api.fetchMaterialExport(item.id, signal)
      }
      if (item.status !== 'ready') throw new Error(item.error || '主项目素材包打包失败')
      signal.throwIfAborted()
      const { url } = await api.materialDownload(item.id)
      signal.throwIfAborted()
      const link = document.createElement('a')
      link.href = url
      link.download = item.metadata?.downloadFilename || ''
      link.rel = 'noopener'
      link.click()
      status.value = '素材包已就绪'
    }
  } catch (error) {
    if (signal.aborted) return
    status.value = ''
    if (error instanceof ApiError && error.status === 409) {
      void confirmDialog({ title: `「${props.projectName}」素材导出`, message: error.message })
    } else {
      reportApiError(error, action === 'export' ? '批量导出失败' : '下载全部失败')
    }
  } finally {
    busy.value = false
  }
}

onMounted(async () => {
  if (!props.hasActiveExports) return
  const signal = AbortSignal.any([lifetime.signal, currentSession()])
  let items: MaterialExport[]
  try {
    items = await api.fetchProjectMaterialExports(props.projectId, signal)
  } catch {
    return
  }
  if (signal.aborted || busy.value || !items.some(isActive)) return
  busy.value = true
  try {
    await watchExports(items, signal)
  } catch (error) {
    if (!signal.aborted) {
      status.value = ''
      reportApiError(error, '恢复导出进度失败')
    }
  } finally {
    busy.value = false
  }
})

onBeforeUnmount(() => lifetime.abort())
</script>

<template>
  <span class="project-material-actions">
    <span v-if="status" class="operation-status" role="status">{{ status }}</span>
    <button type="button" :disabled="busy" @click.stop="run('export')">导出全部</button>
    <button type="button" :disabled="busy" @click.stop="run('download')">下载全部</button>
  </span>
</template>

<style scoped>
.project-material-actions {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
button {
  border: 0;
  background: transparent;
  color: var(--text-secondary);
  font-size: var(--font-sm);
  white-space: nowrap;
  cursor: pointer;
  padding: 4px 2px;
}
button:hover:not(:disabled),
button:focus-visible {
  color: var(--primary);
}
button:disabled {
  opacity: 0.55;
  cursor: wait;
}
.operation-status {
  margin-inline-end: auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  color: var(--text-secondary);
  white-space: nowrap;
  font-size: var(--font-sm);
  padding: 2px 4px;
  pointer-events: none;
}
</style>
