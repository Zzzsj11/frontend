<script setup lang="ts">
import { ref, onBeforeUnmount } from 'vue'
import type { PromptOptimizerTask } from '../api/adminPromptOptimizer'
const props = defineProps<{
  current: PromptOptimizerTask | null
  tasks: PromptOptimizerTask[]
  generation: { status: string; videoUrl?: string } | null
}>()
const emit = defineEmits<{ select: [task: PromptOptimizerTask] }>()
const copied = ref(false)
let copyTimer: ReturnType<typeof setTimeout> | undefined
onBeforeUnmount(() => clearTimeout(copyTimer))
const copyOutput = async () => {
  if (!props.current?.outputPrompt) return
  await navigator.clipboard.writeText(props.current.outputPrompt)
  copied.value = true
  clearTimeout(copyTimer)
  copyTimer = setTimeout(() => (copied.value = false), 1500)
}
</script>

<template>
  <section class="result-panel">
    <header class="result-head">
      <div>
        <h3>优化结果</h3>
        <p v-if="current">{{ current.model }} · {{ current.duration }} 秒 · {{ current.ratio }}</p>
        <p v-else>提交后将在这里显示六段结构化提示词。</p>
      </div>
      <button v-if="current?.outputPrompt" type="button" class="copy-button" @click="copyOutput">
        {{ copied ? '已复制' : '复制提示词' }}
      </button>
    </header>

    <div v-if="current?.status === 'queued' || current?.status === 'running'" class="result-state">
      <span class="spinner" />
      <b>Gemini 正在理解多参考素材</b>
      <small>任务 {{ current.providerTaskId || current.id }}</small>
    </div>
    <div v-else-if="current?.error" class="result-state error-state">
      <b>优化失败</b>
      <small>{{ current.error }}</small>
    </div>
    <textarea
      v-else-if="current?.outputPrompt"
      class="result-output"
      readonly
      :value="current.outputPrompt"
      aria-label="优化后的结构化提示词"
    />
    <div v-else class="empty-result">
      <span>H3</span>
      <p>上传参考素材并点击提示词优化</p>
    </div>

    <div v-if="tasks.length" class="history-strip">
      <button
        v-for="task in tasks.slice(0, 6)"
        :key="task.id"
        type="button"
        :class="{ active: current?.id === task.id }"
        @click="emit('select', task)"
      >
        <b>{{ task.provider === 'gemini' ? 'Gemini' : 'MiniMax' }}</b>
        <span>{{ task.status }}</span>
        <small>{{ task.duration }}s · {{ task.ratio }}</small>
      </button>
    </div>

    <div v-if="generation" class="generation-result">
      <div>
        <b>H3 视频任务</b>
        <span>{{ generation.status }}</span>
        <small>平台视频生成任务</small>
      </div>
      <video v-if="generation?.videoUrl" :src="generation?.videoUrl" controls playsinline />
      <div
        v-else-if="generation.status === 'RUNNING' || generation.status === 'QUEUED'"
        class="generation-progress"
      >
        <span class="spinner" />
        平台正在生成视频
      </div>
    </div>
  </section>
</template>

<style scoped>
.control-panel,
.result-panel {
  min-width: 0;
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  background: var(--surface);
  box-shadow: var(--shadow-sm);
}
header h3,
.result-head h3 {
  margin: 0;
  color: var(--text);
  font-size: 18px;
}
header p,
.result-head p {
  margin: 6px 0 0;
  color: var(--text-muted);
  font-size: 12px;
  line-height: 1.6;
}
.result-panel {
  display: flex;
  min-height: 660px;
  flex-direction: column;
  overflow: hidden;
}
.result-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  border-bottom: 1px solid var(--border);
  padding: 18px 20px;
}
.copy-button {
  border: 1px solid var(--border);
  border-radius: var(--radius-xs);
  background: var(--surface-subtle);
  padding: 7px 10px;
  color: var(--text);
  cursor: pointer;
}
.result-output {
  flex: 1;
  resize: none;
  border: 0;
  outline: 0;
  background: var(--palette-101828);
  padding: 20px;
  color: var(--palette-e4e7ec);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
  line-height: 1.7;
}
.empty-result,
.result-state {
  display: grid;
  flex: 1;
  place-content: center;
  justify-items: center;
  color: var(--text-muted);
  text-align: center;
}
.empty-result span {
  display: grid;
  width: 72px;
  height: 72px;
  place-items: center;
  border-radius: 22px;
  background: color-mix(in srgb, var(--primary) 12%, var(--surface));
  color: var(--primary);
  font-size: 24px;
  font-weight: 800;
}
.result-state small {
  margin-top: 8px;
}
.error-state {
  color: var(--palette-b42318);
}
.spinner {
  width: 28px;
  height: 28px;
  margin-bottom: 14px;
  border: 3px solid var(--border);
  border-top-color: var(--primary);
  border-radius: 50%;
  animation: spin 0.8s linear infinite;
}
.history-strip {
  display: grid;
  grid-template-columns: repeat(6, minmax(88px, 1fr));
  gap: 8px;
  border-top: 1px solid var(--border);
  padding: 12px;
  overflow-x: auto;
}
.history-strip button {
  display: flex;
  min-width: 90px;
  flex-direction: column;
  border: 1px solid var(--border);
  border-radius: var(--radius-xs);
  background: var(--surface-subtle);
  padding: 8px;
  color: var(--text-muted);
  text-align: left;
  cursor: pointer;
}
.history-strip button.active {
  border-color: var(--primary);
}
.history-strip b {
  color: var(--text);
  font-size: 11px;
}
.history-strip span,
.history-strip small {
  font-size: 10px;
}
.generation-result {
  border-top: 1px solid var(--border);
  padding: 14px;
}
.generation-result > div:first-child {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
  color: var(--text-muted);
}
.generation-result > div:first-child b {
  color: var(--text);
}
.generation-result > div:first-child small {
  margin-left: auto;
}
.generation-result video {
  display: block;
  width: 100%;
  max-height: 440px;
  border-radius: var(--radius-sm);
  background: var(--surface-dark);
}
.generation-progress {
  display: flex;
  min-height: 180px;
  align-items: center;
  justify-content: center;
  gap: 12px;
  border-radius: var(--radius-sm);
  background: var(--surface-subtle);
  color: var(--text-muted);
}
.generation-progress .spinner {
  margin: 0;
}
@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}
@media (max-width: 1100px) {
  .result-panel {
    min-height: 600px;
  }
}
</style>
