<script setup lang="ts">
defineProps<{ random: boolean; isWan30: boolean; instruction: string }>()
const extraRequirement = defineModel<string>({ required: true })
const avoidRainScenes = defineModel<boolean>('avoidRain', { required: true })
</script>

<template>
  <div class="extra-field">
    <div class="extra-field-header">
      <span>额外要求（可选）</span>
      <label v-if="isWan30" class="rain-scene-toggle">
        <input v-model="avoidRainScenes" type="checkbox" role="switch" />
        避免雨天场景
      </label>
    </div>
    <div class="extra-field-editor">
      <textarea
        v-model="extraRequirement"
        aria-label="额外要求（可选）"
        :aria-describedby="
          isWan30 && avoidRainScenes
            ? random
              ? 'random-rain-instruction'
              : 'custom-rain-instruction'
            : undefined
        "
        rows="3"
        placeholder="例如：克制情绪、避免舞蹈场面，多使用缓慢运镜…"
      />
      <p
        v-if="isWan30 && avoidRainScenes"
        :id="random ? 'random-rain-instruction' : 'custom-rain-instruction'"
        class="rain-scene-instruction"
      >
        {{ instruction }}
      </p>
    </div>
  </div>
</template>

<style scoped>
.field-grid label,
.extra-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: var(--font-sm);
  color: var(--text-secondary);
}
input,
textarea {
  width: 100%;
  border: 1px solid var(--border-dark);
  border-radius: var(--radius-sm);
  background: var(--palette-ffffff);
  padding: 9px 10px;
  font: inherit;
  color: var(--text);
  outline: none;
}
input:focus,
textarea:focus {
  border-color: var(--primary);
}
.extra-field-header,
.rain-scene-toggle {
  display: flex;
  align-items: center;
  gap: 8px;
}
.extra-field-header {
  flex-wrap: wrap;
  justify-content: space-between;
}
.rain-scene-toggle input {
  width: auto;
  accent-color: var(--primary);
}
.rain-scene-toggle input:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: 2px;
}
.extra-field-editor {
  border: 1px solid var(--border-dark);
  border-radius: var(--radius-sm);
  background: var(--palette-ffffff);
}
.extra-field-editor:focus-within {
  border-color: var(--primary);
}
.extra-field-editor textarea {
  display: block;
  border: 0;
  background: transparent;
  resize: vertical;
}
.rain-scene-instruction {
  margin: 0;
  padding: 0 10px 9px;
}
</style>
