<script setup lang="ts">
import VideoModelSelect from './VideoModelSelect.vue'
import TextModelSelect from './TextModelSelect.vue'
import { computed, ref, onMounted } from 'vue'
import { usePromptOptimizerTasks } from '../composables/usePromptOptimizerTasks'
import { useOptimizerVideo, type GenerationMode } from '../composables/useOptimizerVideo'
import { loadGenerationModels } from '../generationModels'
import {
  createPromptOptimizerTask,
  fetchPromptOptimizerStatus,
  fetchPromptOptimizerTasks,
  type PromptOptimizerProvider,
  type PromptOptimizerStatus,
  type PromptOptimizerMedia,
} from '../api/adminPromptOptimizer'
import PromptOptimizerInput from './PromptOptimizerInput.vue'
import PromptOptimizerResults from './PromptOptimizerResults.vue'
const status = ref<PromptOptimizerStatus | null>(null)
const provider = ref<PromptOptimizerProvider>('gemini')
const prompt = ref('')
const duration = ref(15)
const ratio = ref('16:9')
const media = ref<PromptOptimizerMedia[]>([])
const loading = ref(false)
const uploading = ref(false)
const error = ref('')
const { tasks, current, selectTask, stopPoll } = usePromptOptimizerTasks((message) => {
  error.value = message
})
const {
  videoModel,
  selectedVideoModel,
  generationMode,
  generation,
  generationLoading,
  generationError,
  canGenerate,
  generationHint,
  generateVideo,
} = useOptimizerVideo(status, current, prompt, duration, ratio, media)
const providerInfo = computed(() => status.value?.providers[provider.value])
const canSubmit = computed(
  () =>
    !!providerInfo.value?.configured &&
    !!prompt.value.trim() &&
    media.value.length > 0 &&
    !loading.value &&
    !uploading.value,
)
const submit = async () => {
  if (!canSubmit.value) return
  loading.value = true
  error.value = ''
  stopPoll()
  try {
    const task = await createPromptOptimizerTask({
      provider: provider.value,
      prompt: prompt.value.trim(),
      duration: duration.value,
      ratio: ratio.value,
      media: media.value,
    })
    selectTask(task)
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : '提示词优化失败'
  } finally {
    loading.value = false
  }
}
onMounted(async () => {
  try {
    const [nextStatus, history] = await Promise.all([
      fetchPromptOptimizerStatus(),
      fetchPromptOptimizerTasks(),
      loadGenerationModels(),
    ])
    status.value = nextStatus
    tasks.value = history.items
    if (history.items[0]) selectTask(history.items[0])
    if (!nextStatus.providers.minimax.configured && nextStatus.providers.gemini.configured)
      provider.value = 'gemini'
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : '提示词优化配置加载失败'
  }
})
</script>

<template>
  <div class="optimizer-shell">
    <section class="control-panel">
      <header>
        <div>
          <h3>多参考提示词优化</h3>
          <p>混合上传图片、视频和音频，生成可直接用于 H3 Ref2VA 的结构化提示词。</p>
        </div>
      </header>

      <div class="provider-switch" role="group" aria-label="提示词优化模型">
        <button
          v-for="key in [
            'gemini',
            ...(status?.providers.minimax.configured ? ['minimax'] : []),
          ] as PromptOptimizerProvider[]"
          :key="key"
          type="button"
          :class="{ active: provider === key }"
          @click="provider = key"
        >
          <span>{{ key === 'gemini' ? 'Gemini' : 'MiniMax 官方' }}</span>
          <small>{{ status?.providers[key].model || '未配置' }}</small>
        </button>
      </div>

      <p class="hint">视频参考按首、中、尾画面及音轨分析，视频和音频参考最长 15 秒。</p>
      <p v-if="providerInfo && !providerInfo.configured" class="config-warning">
        平台服务暂不可用，请联系管理员检查平台配置。
      </p>

      <TextModelSelect v-if="provider === 'gemini'" label="文本模型 / 渠道" />
      <VideoModelSelect v-model="videoModel" label="视频模型 / 渠道" />
      <p v-if="selectedVideoModel !== 'minimax-h3-all-in-one'" role="status">
        本实验页仅支持 H3 的生成参数，请主动选择 H3 后生成。
      </p>
      <div class="generation-mode" role="group" aria-label="H3 生成模式">
        <button
          v-for="item in [
            { value: 'text', label: '文生视频' },
            { value: 'first_frame', label: '首帧生成' },
            { value: 'first_last', label: '首尾帧生成' },
            { value: 'reference', label: '多参考生成' },
          ] as Array<{ value: GenerationMode; label: string }>"
          :key="item.value"
          type="button"
          :class="{ active: generationMode === item.value }"
          @click="generationMode = item.value"
        >
          {{ item.label }}
        </button>
      </div>
      <p class="generation-hint">{{ generationHint }}</p>

      <PromptOptimizerInput
        v-model:prompt="prompt"
        v-model:media="media"
        v-model:uploading="uploading"
        :status="status"
        @error="error = $event"
      />
      <div class="settings-row">
        <label>
          <span>时长</span>
          <input v-model.number="duration" type="range" min="4" max="15" step="1" />
          <b>{{ duration }} 秒</b>
        </label>
      </div>

      <div class="ratio-row" role="group" aria-label="画面比例">
        <span>画面比例</span>
        <button
          v-for="value in status?.ratios || ['adaptive', '16:9', '9:16']"
          :key="value"
          type="button"
          :class="{ active: ratio === value }"
          @click="ratio = value"
        >
          {{ value === 'adaptive' ? '自动' : value }}
        </button>
      </div>

      <p v-if="error" class="form-error">{{ error }}</p>
      <button class="optimize-button" type="button" :disabled="!canSubmit" @click="submit">
        {{
          loading
            ? '正在提交…'
            : provider === 'gemini'
              ? '使用 Gemini 优化提示词'
              : '使用 MiniMax 官方优化提示词'
        }}
      </button>
      <button class="generate-button" type="button" :disabled="!canGenerate" @click="generateVideo">
        {{ generationLoading ? '正在提交 H3…' : '使用 H3 生成视频' }}
      </button>
      <p v-if="generationError" class="form-error">{{ generationError }}</p>
    </section>
    <PromptOptimizerResults
      :tasks="tasks"
      :current="current"
      :generation="generation"
      @select="selectTask"
    />
  </div>
</template>

<style scoped src="./AdminPromptOptimizerPanel.css"></style>
