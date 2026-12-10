<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import type { ScriptLine } from '../types'
import { useProjectStore } from '../stores/project'
import AppIcon from './AppIcon.vue'
import GenerationErrorDetailModal from './GenerationErrorDetailModal.vue'
import { STORYBOARD_LINE_REFRESH_AFTER_MS } from '../generationConstraints'

const props = defineProps<{
  line: ScriptLine
  index: number
}>()

const store = useProjectStore()
const errorDetailOpen = ref(false)
const refreshAvailable = ref(false)
const refreshingStatus = ref(false)
const refreshCooldown = ref(false)
const refreshFeedback = ref('')
let refreshTimer: number | undefined
let cooldownTimer: number | undefined
/** ASS 大纲状态：pending=待生成 / failed=所在场景段生成失败 */
const outlineStatus = computed(() => props.line.shotOptions?.outlineStatus)
const outlining = computed(() => store.outlinePhase === 'outlining')
const retryPromptGeneration = () => {
  errorDetailOpen.value = false
  store.retryStoryboardLine(props.line.id)
}

function scheduleStatusRefreshButton() {
  if (refreshTimer) window.clearTimeout(refreshTimer)
  refreshTimer = undefined
  refreshAvailable.value = false
  if (!['pending', 'running'].includes(props.line.generationStatus || '')) return
  const startedAt = props.line.generationStartedAt
    ? new Date(props.line.generationStartedAt).getTime()
    : Date.now()
  const remaining = Math.max(0, STORYBOARD_LINE_REFRESH_AFTER_MS - (Date.now() - startedAt))
  if (remaining === 0) refreshAvailable.value = true
  else
    refreshTimer = window.setTimeout(() => {
      refreshAvailable.value = true
    }, remaining)
}

async function refreshGenerationStatus() {
  if (refreshingStatus.value || refreshCooldown.value) return
  refreshingStatus.value = true
  refreshFeedback.value = ''
  try {
    const status = await store.refreshStoryboardLineGenerationStatus(props.line.id)
    refreshFeedback.value =
      status === 'queued'
        ? '仍在排队'
        : status === 'running'
          ? '仍在生成'
          : status === 'succeeded'
            ? '已完成'
            : '已失败'
  } catch {
    refreshFeedback.value = '刷新失败，请稍后重试'
  } finally {
    refreshingStatus.value = false
    refreshCooldown.value = true
    if (cooldownTimer) window.clearTimeout(cooldownTimer)
    cooldownTimer = window.setTimeout(() => {
      refreshCooldown.value = false
    }, 5_000)
  }
}

watch(
  () => [props.line.generationStatus, props.line.generationStartedAt],
  scheduleStatusRefreshButton,
  { immediate: true },
)
onBeforeUnmount(() => {
  if (refreshTimer) window.clearTimeout(refreshTimer)
  if (cooldownTimer) window.clearTimeout(cooldownTimer)
})
</script>

<template>
  <div v-if="outlineStatus === 'pending'" class="prompt-generation-state">
    <span v-if="outlining" class="spinner" />{{ outlining ? '正在生成大纲' : '待生成大纲' }}
  </div>
  <div v-else-if="outlineStatus === 'failed'" class="prompt-generation-state failed">
    所在场景段大纲未生成，可在上方横幅中重试
  </div>
  <div
    v-else-if="line.generationStatus === 'pending' || line.generationStatus === 'running'"
    class="prompt-generation-state"
  >
    <span class="spinner" />
    {{ line.generationStatus === 'pending' ? '等待生成提示词' : '正在生成提示词' }}
    <button
      v-if="refreshAvailable && line.generationJobId"
      type="button"
      class="refresh-generation-status"
      :disabled="refreshingStatus || refreshCooldown"
      title="只查询原工单，不会重新生成或产生额外费用"
      @click.stop="refreshGenerationStatus"
    >
      {{ refreshingStatus ? '刷新中…' : refreshCooldown ? '请稍后' : '刷新任务状态' }}
    </button>
    <small v-if="refreshFeedback" class="refresh-feedback">{{ refreshFeedback }}</small>
  </div>
  <div v-else-if="line.generationStatus === 'failed'" class="prompt-generation-state failed">
    <button
      type="button"
      class="error-detail-trigger"
      title="点击查看并复制完整错误信息"
      @click.stop="errorDetailOpen = true"
    >
      <AppIcon name="alert" :size="13" />
      {{ line.generationErrorSummary || '提示词生成失败，请查看详情' }}
      <span>查看详情</span>
    </button>
    <button @click.stop="retryPromptGeneration">重新生成</button>
  </div>
  <GenerationErrorDetailModal
    :open="errorDetailOpen"
    :line="line"
    :index="index"
    @close="errorDetailOpen = false"
    @retry="retryPromptGeneration"
  />
</template>

<style scoped>
.prompt-generation-state {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--text-muted);
  font-size: var(--font-sm);
  margin-bottom: 4px;
}
.prompt-generation-state.failed {
  color: var(--danger-active);
}
.prompt-generation-state button {
  border: 0;
  background: transparent;
  color: var(--primary);
  cursor: pointer;
  padding: 0;
}
.prompt-generation-state .refresh-generation-status {
  margin-left: 8px;
}
.prompt-generation-state .refresh-generation-status:disabled {
  cursor: not-allowed;
  opacity: 0.55;
}
.refresh-feedback {
  margin-left: 6px;
  color: var(--text-secondary);
}
.prompt-generation-state .error-detail-trigger {
  display: inline-flex;
  min-width: 0;
  align-items: center;
  gap: 5px;
  color: var(--danger-active);
  font: inherit;
}
.error-detail-trigger > span {
  flex: 0 0 auto;
  color: var(--primary);
  text-decoration: underline;
  text-underline-offset: 2px;
}
.prompt-generation-state .error-text {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
</style>
