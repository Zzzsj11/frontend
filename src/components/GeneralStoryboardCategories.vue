<script setup lang="ts">
import BaseSelect from './base/BaseSelect.vue'
import type { StoryboardCategorySelection } from '../composables/useStoryboardCategory'
const selection = defineModel<StoryboardCategorySelection>('category', { required: true })
</script>

<template>
  <section class="form-section">
    <h4>音乐属性</h4>
    <div class="field-grid three">
      <label
        ><span>曲风 *</span
        ><BaseSelect v-model="selection.genre">
          <option v-for="item in selection.genres" :key="item.value" :value="item.value">
            {{ item.label }}
          </option>
        </BaseSelect></label
      >
      <label
        ><span>二级分类{{ selection.secondaryOptions.length ? ' *' : '' }}</span
        ><BaseSelect v-model="selection.secondary" :disabled="!selection.secondaryOptions.length">
          <option v-if="!selection.secondaryOptions.length" value="">无下级分类</option>
          <option v-for="item in selection.secondaryOptions" :key="item.value" :value="item.value">
            {{ item.label }}
          </option>
        </BaseSelect></label
      >
      <label
        ><span>三级分类</span
        ><BaseSelect v-model="selection.tertiary">
          <option value="">不指定</option>
          <option v-for="item in selection.tertiaryOptions" :key="item.value" :value="item.value">
            {{ item.label }}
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
