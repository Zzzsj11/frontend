<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { fetchStoryboardBatchProgress } from '../api/storyboardBatchProgress'
import type { StoryboardBatchProgress } from '../types'
import { ApiError } from '../errorBus'

const props = defineProps<{ taskId: string }>()
const progress = ref<StoryboardBatchProgress | null>(null)
const loading = ref(false)
const delayed = ref(false)
const reviewOnly = computed(() => {
  const value = progress.value
  return value && value.queued === 0 && value.needsReview > 0 && value.running === value.needsReview
})
const pollInterval = 10_000
let retryDelay = pollInterval
let timer: number | undefined
let request: AbortController | null = null

function pause() {
  window.clearTimeout(timer)
  request?.abort()
  request = null
  loading.value = false
}

async function refresh() {
  if (document.hidden || request) return
  window.clearTimeout(timer)
  const controller = new AbortController()
  request = controller
  loading.value = true
  let nextDelay = pollInterval
  try {
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(30_000)])
    const value = await fetchStoryboardBatchProgress(props.taskId, signal)
    if (controller.signal.aborted) return
    progress.value = value
    delayed.value = false
    retryDelay = pollInterval
    if (value.terminal || reviewOnly.value) nextDelay = 0
  } catch (error) {
    if (controller.signal.aborted) return
    delayed.value = true
    retryDelay = Math.min(retryDelay * 2, 60_000)
    nextDelay = Math.max(retryDelay, error instanceof ApiError ? (error.retryAfterMs ?? 0) : 0)
  } finally {
    if (request === controller) {
      request = null
      loading.value = false
      if (nextDelay && !document.hidden) timer = window.setTimeout(refresh, nextDelay)
    }
  }
}

function visibilityChanged() {
  if (document.hidden) pause()
  else void refresh()
}
onMounted(() => {
  void refresh()
  document.addEventListener('visibilitychange', visibilityChanged)
})
onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', visibilityChanged)
  pause()
})
</script>

<template>
  <section class="batch-progress" aria-label="整批生成进度">
    <template v-if="progress">
      <strong>{{ progress.kind === 'video' ? '本批首次视频生成' : '本批分镜提示词' }}</strong>
      <span
        >{{ progress.groupCount.toLocaleString() }} 组，共
        {{ progress.total.toLocaleString() }} 条</span
      >
      <span>已完成 {{ progress.succeeded.toLocaleString() }}</span>
      <span v-if="progress.queued">待生成 {{ progress.queued.toLocaleString() }}</span>
      <span v-if="progress.running > progress.needsReview + progress.reconciling">
        生成中
        {{ (progress.running - progress.needsReview - progress.reconciling).toLocaleString() }}
      </span>
      <span v-if="progress.reconciling"
        >自动核对中 {{ progress.reconciling.toLocaleString() }}</span
      >
      <span v-if="progress.needsReview" class="warning"
        >待人工核对 {{ progress.needsReview.toLocaleString() }}</span
      >
      <span v-if="progress.failed" class="failure"
        >失败或取消 {{ progress.failed.toLocaleString() }}</span
      >
    </template>
    <span v-else-if="!delayed">正在读取整批进度…</span>
    <span v-if="delayed">进度更新暂时中断，正在重试</span>
    <button
      v-if="reviewOnly || delayed || progress?.terminal"
      class="refresh"
      type="button"
      :disabled="loading"
      @click="refresh"
    >
      刷新进度
    </button>
  </section>
</template>

<style scoped>
.batch-progress {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 4px 12px;
  padding: 8px 16px;
  border-bottom: 1px solid var(--border);
  color: var(--text-secondary);
  font-size: var(--font-sm);
  font-variant-numeric: tabular-nums;
}
.batch-progress strong {
  color: var(--text);
}
.warning {
  color: var(--warning);
}
.failure {
  color: var(--danger);
}
.refresh {
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--primary);
  cursor: pointer;
}
</style>
