<script setup lang="ts">
import { ref, watch, nextTick } from 'vue'
import type { ShotGenOptions, ScriptLine } from '../types'
import AppIcon from './AppIcon.vue'
import ShotGenerationOptionsPopover from './ShotGenerationOptionsPopover.vue'
const props = defineProps<{ mode: 'scene' | 'shot'; line: ScriptLine; waitingSeconds?: number }>()
const emit = defineEmits<{ generate: [] }>()
const prompt = defineModel<string>({ required: true })
const options = defineModel<ShotGenOptions>('options', { required: true })
const input = ref<HTMLTextAreaElement | null>(null)
const resize = async () => {
  await nextTick()
  if (input.value) {
    input.value.style.height = 'auto'
    input.value.style.height = input.value.scrollHeight + 'px'
  }
}
watch([prompt, () => props.line.id, input], resize, { flush: 'post', immediate: true })
</script>

<template>
  <div class="prompt-editor">
    <textarea
      ref="input"
      v-model="prompt"
      class="prompt-input"
      :class="'prompt-' + mode"
      rows="6"
      :placeholder="
        mode === 'shot'
          ? '描述镜头运动与角色表演，将与场景、出演角色一起生成视频片段…'
          : '描述这段视频的背景场景：环境、光线、色调、氛围…'
      "
      @input="resize"
    />
    <p v-if="line[mode].status === 'failed'" class="gen-error" :title="line[mode].error">
      上次生成{{ mode === 'shot' ? '视频' : '场景' }}失败：{{ line[mode].error || '未知原因' }}
    </p>
    <div class="prompt-toolbar">
      <ShotGenerationOptionsPopover v-model="options" :mode="mode" />
      <button
        class="btn-outline prompt-action"
        :disabled="
          line[mode].status === 'generating' ||
          (mode === 'shot' && line.shot.generationPhase === 'manual_review') ||
          !prompt.trim()
        "
        @click="emit('generate')"
      >
        <span v-if="line[mode].status === 'generating'" class="spinner" /><AppIcon
          v-else
          :name="mode === 'shot' ? 'movie' : 'scene'"
          :size="14"
        />{{
          mode === 'shot'
            ? line.shot.status === 'generating'
              ? `视频已提交生成 ${waitingSeconds} 秒`
              : line.shot.assets.length
                ? '重新生成视频'
                : '生成视频'
            : line.scene.imageUrl
              ? '重新生成场景'
              : '生成场景'
        }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.gen-error {
  margin: 0;
  padding: 8px 12px 0;
  color: var(--danger-active);
  font-size: var(--font-sm);
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
/* 展开的调整面板 */
.lyrics-input,
.prompt-input {
  width: 100%;
  border: 1px solid var(--border-dark);
  border-radius: var(--radius-sm);
  padding: 10px 12px;
  font-size: var(--font-md);
  font-family: inherit;
  color: var(--text);
  outline: none;
  transition:
    border-color 0.15s,
    box-shadow 0.15s;
}
.lyrics-input:focus,
.prompt-input:focus {
  border-color: var(--primary);
  box-shadow: 0 0 0 2px var(--palette-rgba-255-90-44-0-12);
}
.prompt-input {
  field-sizing: content;
  overflow-y: hidden;
  resize: none;
  min-height: 72px;
  display: block;
}
.prompt-editor {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--border-dark);
  border-radius: var(--radius-sm);
  background: var(--palette-ffffff);
  overflow: visible;
  transition:
    border-color 0.15s,
    box-shadow 0.15s;
}
.prompt-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 0 10px 10px;
}
.prompt-editor:focus-within {
  border-color: var(--primary);
  box-shadow: 0 0 0 2px var(--palette-rgba-255-90-44-0-12);
}
.prompt-editor .prompt-input {
  border: none;
  border-radius: 0;
  box-shadow: none;
}
.prompt-editor .prompt-input:focus {
  border-color: transparent;
  box-shadow: none;
}
.prompt-action {
  flex-shrink: 0;
  margin: 0;
  padding: 6px 12px;
  background: var(--palette-ffffff);
  box-shadow: 0 2px 7px var(--palette-rgba-0-0-0-0-06);
}
/* 分镜提示词框加大，方便编写较长的镜头描述 */
.prompt-input.prompt-shot {
  min-height: 168px;
}
.prompt-input.prompt-scene {
  min-height: 168px;
}

/* 底部 */
@media (max-width: 640px) {
  .prompt-toolbar {
    align-items: stretch;
    flex-direction: column;
  }
  .prompt-action {
    align-self: flex-end;
  }
}
</style>
