<script setup lang="ts">
import AppIcon from './AppIcon.vue'
import { computed, ref, watch } from 'vue'
import {
  useProjectMaterialExports,
  type ProjectMaterialOptions,
} from '../composables/useProjectMaterialExports'
const props = defineProps<ProjectMaterialOptions>()
const {
  busy,
  canCancel,
  cancelling,
  status,
  cancellationNoticeKey,
  cleanupStage,
  cleanupStartedAt,
  dismissCancellationNotice,
  cancelOperation,
  run,
} = useProjectMaterialExports(props)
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
    <small class="version-hint">各子项目开始打包时确定视频版本，排队期间仍可改选。</small>
  </div>
</template>

<style scoped>
.project-material-actions {
  min-width: 0;
}
.version-hint {
  display: block;
  color: var(--text-secondary);
  font-size: var(--font-sm);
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
