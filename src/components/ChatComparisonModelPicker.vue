<script setup lang="ts">
import { computed } from 'vue'
import type { ChatComparisonModel } from '../api/adminChatComparison'
const props = defineProps<{ models: ChatComparisonModel[]; disabled: boolean }>()
const emit = defineEmits<{ error: [message: string] }>()
const selectedModels = defineModel<string[]>({ required: true })
const protocols = ['openai', 'anthropic'] as const
const groupedModels = computed(() => ({
  openai: props.models.filter((item) => item.protocol === 'openai'),
  anthropic: props.models.filter((item) => item.protocol === 'anthropic'),
}))
const toggleModel = (code: string) => {
  if (selectedModels.value.includes(code)) {
    selectedModels.value = selectedModels.value.filter((item) => item !== code)
    return
  }
  if (selectedModels.value.length >= 6) {
    emit('error', '单次最多选择 6 个模型')
    return
  }
  emit('error', '')
  selectedModels.value = [...selectedModels.value, code]
}
</script>

<template>
  <fieldset class="model-picker" :disabled="disabled">
    <legend>选择模型</legend>
    <div v-for="protocol in protocols" :key="protocol" class="model-group">
      <b>{{ protocol === 'openai' ? 'OpenAI 兼容协议' : 'Anthropic Messages 协议' }}</b>
      <div class="model-grid">
        <button
          v-for="model in groupedModels[protocol]"
          :key="model.code"
          type="button"
          class="model-option"
          :class="{ selected: selectedModels.includes(model.code) }"
          :aria-pressed="selectedModels.includes(model.code)"
          @click="toggleModel(model.code)"
        >
          <span>{{ model.name }}</span
          ><small>{{ model.code }}</small>
        </button>
      </div>
    </div>
  </fieldset>
</template>

<style scoped>
.model-picker {
  margin-top: 16px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  padding: 14px;
}
.model-group + .model-group {
  margin-top: 14px;
}
.model-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(180px, 1fr));
  gap: 8px;
  margin-top: 8px;
}
.model-option {
  display: grid;
  gap: 3px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg);
  padding: 10px;
  color: var(--text);
  text-align: left;
  cursor: pointer;
}
.model-option:hover {
  border-color: var(--primary);
}
.model-option.selected {
  border-color: var(--primary);
  background: var(--primary-light);
}
small {
  color: var(--text-secondary);
  font-size: var(--font-sm);
}
</style>
