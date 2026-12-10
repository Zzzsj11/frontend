<script setup lang="ts">
import BaseSelect from './base/BaseSelect.vue'
import { GENERAL_GENDER_OPTIONS } from '../types'
import type { GeneralStoryboardOptions, GeneralGender, ShotGenOptions } from '../types'
defineProps<{ options: GeneralStoryboardOptions; videoRatios: readonly string[] }>()
const season = defineModel<string>('season', { required: true })
const gender = defineModel<GeneralGender>('gender', { required: true })
const ageGroup = defineModel<string>('ageGroup', { required: true })
const visualStyle = defineModel<string>('visualStyle', { required: true })
const ratio = defineModel<ShotGenOptions['ratio']>('ratio', { required: true })
</script>

<template>
  <section class="form-section">
    <h4>视觉与人物设定</h4>
    <div class="field-grid five">
      <label
        ><span>季节</span
        ><BaseSelect v-model="season">
          <option v-for="item in options.seasons" :key="item">
            {{ item }}
          </option>
        </BaseSelect></label
      >
      <label
        ><span>性别</span
        ><BaseSelect v-model="gender">
          <option v-for="item in GENERAL_GENDER_OPTIONS" :key="item" :value="item">
            {{ item }}
          </option>
        </BaseSelect></label
      >
      <label
        ><span>年龄段</span
        ><BaseSelect v-model="ageGroup">
          <option v-for="item in options.ageGroups" :key="item">
            {{ item }}
          </option>
        </BaseSelect></label
      >
      <label
        ><span>画面风格</span
        ><BaseSelect v-model="visualStyle">
          <option v-for="item in options.visualStyles" :key="item">
            {{ item }}
          </option>
        </BaseSelect></label
      >
      <label
        ><span>画幅</span
        ><BaseSelect v-model="ratio">
          <option v-for="item in videoRatios" :key="item">
            {{ item }}
          </option>
        </BaseSelect></label
      >
    </div>
  </section>
</template>

<style scoped>
.form-section {
  margin-bottom: 20px;
}
.form-section:last-child {
  margin-bottom: 0;
}
.form-section h4 {
  margin: 0 0 12px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--border);
  font-size: var(--font-md);
}
.field-grid {
  display: grid;
  gap: 12px;
}
.field-grid.three {
  grid-template-columns: repeat(3, 1fr);
}
.field-grid.four {
  grid-template-columns: repeat(4, 1fr);
}
.field-grid.five {
  grid-template-columns: repeat(5, 1fr);
}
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
@media (max-width: 760px) {
  .people-grid,
  .field-grid.three,
  .field-grid.four,
  .field-grid.five {
    grid-template-columns: 1fr 1fr;
  }
}
@media (max-width: 520px) {
  .people-grid,
  .field-grid.three,
  .field-grid.four,
  .field-grid.five {
    grid-template-columns: 1fr;
  }
}
</style>
