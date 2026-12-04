<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as api from '../api/domain'
import { currentSession } from '../api/client'
import type { MaterialExport } from '../types'
import { ApiError, reportApiError } from '../errorBus'
import { confirmDialog } from '../composables/useConfirmDialog'
import AppIcon from './AppIcon.vue'
import { useProjectStore } from '../stores/project'
import { abortableSleep } from '../utils/generationPoller'

const props = defineProps<{
  projectId: string
  projectName: string
  shouldRestoreExports?: boolean
}>()

const store = useProjectStore()
const lifetime = new AbortController()
const busy = ref(false)
const status = ref('')
const cancellationNoticeKey = ref<string | null>(null)
const batchId = ref('')
const waitingForQueue = ref(false)
const submitting = ref(false)
const cancelling = ref(false)
const cancellationConfirmed = ref(false)
const cleanupStage = ref('')
const cleanupStartedAt = ref(0)
const clock = ref(Date.now())
const cleanupElapsed = computed(() =>
  Math.max(0, Math.floor((clock.value - cleanupStartedAt.value) / 1000)),
)
watch(cleanupStartedAt, (startedAt, _, onCleanup) => {
  if (!startedAt) return
  clock.value = Date.now()
  const timer = window.setInterval(() => {
    clock.value = Date.now()
  }, 1000)
  onCleanup(() => window.clearInterval(timer))
})
let operation: AbortController | undefined
let cancellationRequest: Promise<void> | undefined

const isActive = (item: MaterialExport) => ['queued', 'running', 'cancelling'].includes(item.status)
const canCancel = computed(
  () => busy.value && (submitting.value || waitingForQueue.value || !!batchId.value),
)

function showCancellationNotice(item?: MaterialExport, completed = 0) {
  const id = item?.metadata?.projectBatchId || item?.id
  const key = id ? `mv_project_export_cancelled_${props.projectId}_${id}` : ''
  cancellationNoticeKey.value = key
  status.value =
    key && sessionStorage.getItem(key) === 'hidden'
      ? ''
      : completed
        ? `已取消，保留 ${completed} 个已导出子项目`
        : '已取消'
}

function dismissCancellationNotice() {
  if (cancellationNoticeKey.value) sessionStorage.setItem(cancellationNoticeKey.value, 'hidden')
  cancellationNoticeKey.value = null
  status.value = ''
}

function updateChildren(items: MaterialExport[]) {
  for (const item of items) {
    if (item.kind !== 'project_materials') store._upsertMaterialExport(item)
  }
}

function updateCleanupDetails(item?: MaterialExport) {
  if (item?.status !== 'cancelling') return
  cleanupStage.value = item.stage && item.stage !== '正在取消' ? item.stage : ''
  cleanupStartedAt.value = Date.parse(item.metadata?.cancelRequestedAt || '') || 0
}

async function requestCancellation() {
  if (!operation || !batchId.value) return
  const signal = AbortSignal.any([lifetime.signal, currentSession(), operation.signal])
  cancellationRequest = api
    .cancelProjectMaterialExports(props.projectId, batchId.value, signal)
    .then((items) => {
      updateChildren(items)
      updateCleanupDetails(items.find((item) => item.status === 'cancelling'))
      cancellationConfirmed.value = items.some((item) =>
        ['cancelling', 'cancelled'].includes(item.status),
      )
    })
    .catch((error) => {
      cancelling.value = false
      if (!signal.aborted) reportApiError(error, '取消失败，请重试')
    })
  await cancellationRequest
}

function cancelOperation() {
  if (cancelling.value) return
  cancelling.value = true
  status.value = '正在取消'
  if (waitingForQueue.value) {
    showCancellationNotice()
    operation?.abort()
  } else if (batchId.value) {
    void requestCancellation()
  }
}

async function watchExports(items: MaterialExport[], signal: AbortSignal) {
  const ids = new Set(items.map((item) => item.id))
  while (true) {
    signal.throwIfAborted()
    await cancellationRequest
    updateChildren(items)
    const tracked = cancellationConfirmed.value
      ? items.filter((item) => item.metadata?.projectBatchId === batchId.value)
      : items
    updateCleanupDetails(tracked.find((item) => item.status === 'cancelling'))
    const completed = tracked.filter((item) => item.status === 'ready').length
    if (!tracked.some(isActive)) {
      const cancelled = tracked.find((item) => item.status === 'cancelled')
      if (cancelled) {
        showCancellationNotice(cancelled, completed)
        return
      }
      const failed = tracked.find((item) => item.status !== 'ready')
      if (failed) {
        const project = store.songProjects.find((entry) => entry.id === props.projectId)
        const title =
          project?.tasks.find((task) => task.id === failed.taskId)?.title || failed.taskId
        throw new Error(`子项目「${title}」导出失败：${failed.error || '请重试'}`)
      }
      status.value = `已导出 ${completed} 个子项目`
      return
    }
    status.value =
      cancelling.value || tracked.some((item) => item.status === 'cancelling')
        ? '正在取消'
        : `正在导出 ${completed}/${tracked.length}`
    await abortableSleep(1500, signal)
    items = (await api.fetchProjectMaterialExports(props.projectId, signal)).filter((item) =>
      ids.has(item.id),
    )
    if (items.length !== ids.size) throw new Error('导出任务已更新，请刷新后查看')
  }
}

async function waitForQueue<T>(submit: () => Promise<T>, signal: AbortSignal): Promise<T> {
  while (true) {
    signal.throwIfAborted()
    submitting.value = true
    let retryDelay = 3000
    try {
      return await submit()
    } catch (error) {
      if (!(error instanceof ApiError) || error.status !== 429) throw error
      retryDelay = Math.max(retryDelay, error.retryAfterMs ?? 0)
      if (cancelling.value) {
        showCancellationNotice()
        operation?.abort()
        signal.throwIfAborted()
      }
    } finally {
      submitting.value = false
    }
    waitingForQueue.value = true
    status.value = '等待导出队列空位'
    try {
      await abortableSleep(retryDelay, signal)
    } finally {
      waitingForQueue.value = false
    }
  }
}

async function watchBundle(item: MaterialExport, signal: AbortSignal, handOffDownload: boolean) {
  while (isActive(item)) {
    await cancellationRequest
    updateCleanupDetails(item)
    status.value =
      cancelling.value || item.status === 'cancelling' ? '正在取消' : `正在打包 ${item.progress}%`
    await abortableSleep(1000, signal)
    try {
      item = await api.fetchMaterialExport(item.id, signal)
    } catch (error) {
      signal.throwIfAborted()
      if (!cancelling.value && item.status !== 'cancelling') throw error
      if (
        error instanceof ApiError &&
        error.status !== undefined &&
        error.status > 0 &&
        error.status < 500 &&
        error.status !== 429
      )
        throw error
      status.value = '正在取消，正在重连'
      await abortableSleep(2000, signal)
    }
  }
  await cancellationRequest
  if (item.status === 'cancelled') {
    showCancellationNotice(item)
    return
  }
  if (item.status !== 'ready') throw new Error(item.error || '主项目素材包打包失败')
  if (cancelling.value || !handOffDownload) {
    status.value = '素材包已就绪'
    return
  }
  const { url } = await api.materialDownload(item.id, signal)
  signal.throwIfAborted()
  if (cancelling.value) {
    status.value = '素材包已就绪'
    return
  }
  const link = document.createElement('a')
  link.href = url
  link.download = item.metadata?.downloadFilename || ''
  link.rel = 'noopener'
  link.click()
  status.value = '已交给浏览器下载'
}

async function run(action: 'export' | 'download', restored?: MaterialExport[]) {
  if (busy.value) return
  busy.value = true
  status.value = ''
  cancellationNoticeKey.value = null
  operation = new AbortController()
  const signal = AbortSignal.any([lifetime.signal, currentSession(), operation.signal])
  try {
    if (restored?.some((item) => item.status === 'cancelling')) {
      cancelling.value = true
      cancellationConfirmed.value = true
    }
    if (action === 'export') {
      const exports =
        restored ??
        (await waitForQueue(() => api.exportProjectMaterials(props.projectId, signal), signal))
      batchId.value =
        exports.find((item) => isActive(item) && item.metadata?.projectBatchId)?.metadata
          ?.projectBatchId || ''
      if (cancelling.value && !restored) await requestCancellation()
      for (const item of exports) {
        store._upsertMaterialExport(item)
        if (store.activeTaskId === item.taskId) void store._watchMaterialExport(item)
      }
      await watchExports(exports, signal)
    } else {
      const item =
        restored?.[0] ??
        (await waitForQueue(() => api.bundleProjectMaterials(props.projectId, signal), signal))
      batchId.value = isActive(item) ? item.metadata?.projectBatchId || '' : ''
      if (cancelling.value && !restored) await requestCancellation()
      await watchBundle(item, signal, !restored)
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
    operation?.abort()
    operation = undefined
    cancellationRequest = undefined
    cancellationConfirmed.value = false
    cleanupStartedAt.value = 0
    cleanupStage.value = ''
    batchId.value = ''
    cancelling.value = false
    busy.value = false
  }
}

onMounted(async () => {
  if (!props.shouldRestoreExports) return
  const signal = AbortSignal.any([lifetime.signal, currentSession()])
  try {
    const items = await api.fetchProjectMaterialExports(props.projectId, signal)
    if (signal.aborted || busy.value) return
    const bundle = items.find((item) => item.kind === 'project_materials' && isActive(item))
    const children = items.filter((item) => item.kind !== 'project_materials')
    if (bundle) await run('download', [bundle])
    else if (children.some(isActive)) await run('export', children)
    else {
      const latestCancelled = items
        .filter((item) => item.status === 'cancelled')
        .sort(
          (left, right) => (Date.parse(right.updatedAt) || 0) - (Date.parse(left.updatedAt) || 0),
        )[0]
      if (latestCancelled) showCancellationNotice(latestCancelled)
    }
  } catch (error) {
    if (!signal.aborted) reportApiError(error, '恢复导出进度失败')
  }
})

onBeforeUnmount(() => lifetime.abort())
</script>

<template>
  <div class="project-material-actions">
    <div v-if="status || cleanupStage || cleanupStartedAt" class="operation-details">
      <div v-if="status" class="operation-message">
        <span role="status">{{ status }}</span>
        <button
          v-if="cancellationNoticeKey !== null"
          class="dismiss-notice"
          type="button"
          aria-label="关闭取消提示"
          title="关闭取消提示"
          @click.stop="dismissCancellationNotice"
        >
          <AppIcon name="close" :size="12" />
        </button>
      </div>
      <small v-if="cleanupStage || cleanupStartedAt" class="cleanup-detail">
        {{ cleanupStage }}
        <span v-if="cleanupStartedAt">
          {{ cleanupStage ? ' · ' : '' }}已等待 {{ cleanupElapsed }} 秒
        </span>
      </small>
    </div>
    <div class="operation-buttons">
      <button
        v-if="canCancel"
        type="button"
        class="cancel-action"
        :disabled="cancelling"
        @click.stop="cancelOperation"
      >
        取消
      </button>
      <button type="button" :disabled="busy" @click.stop="run('export')">导出全部</button>
      <button type="button" :disabled="busy" @click.stop="run('download')">下载全部</button>
    </div>
  </div>
</template>

<style scoped>
.project-material-actions {
  min-width: 0;
}
.operation-details {
  display: grid;
  gap: 2px;
  padding-block: 2px;
  color: var(--text-secondary);
  font-size: var(--font-sm);
  overflow-wrap: anywhere;
}
.operation-message {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 4px;
}
button.dismiss-notice {
  flex: none;
  display: grid;
  place-items: center;
  width: 24px;
  height: 24px;
  padding: 0;
}
.cleanup-detail {
  font-size: inherit;
}
.operation-buttons {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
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
.cancel-action {
  color: var(--primary);
}
button:hover:not(:disabled),
button:focus-visible {
  color: var(--primary);
}
button:disabled {
  opacity: 0.55;
  cursor: wait;
}
</style>
