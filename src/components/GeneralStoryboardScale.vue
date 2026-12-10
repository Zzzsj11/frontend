<script setup lang="ts">
import {
  GENERAL_STORYBOARD_MAX_GROUPS,
  GENERAL_STORYBOARD_MAX_SHOTS,
} from '../generationConstraints'
import type { StoryboardScale } from '../composables/useStoryboardScale'
const props = defineProps<{ scale: StoryboardScale }>()
const {
  emptyShotCount,
  characterShotCount,
  totalDuration,
  groupCount,
  totalShots,
  minimumPerShot,
  maximumPerShot,
  minimumTotalDuration,
  maximumTotalDuration,
  averageDuration,
  durationIsValid,
  scaleIsValid,
} = props.scale
</script>

<template>
  <h4>生成规模</h4>
  <div class="field-grid four">
    <label
      ><span>空镜数量</span
      ><input
        v-model.number="emptyShotCount"
        type="number"
        min="0"
        :max="GENERAL_STORYBOARD_MAX_SHOTS"
    /></label>
    <label
      ><span>人物镜数量</span
      ><input
        v-model.number="characterShotCount"
        type="number"
        min="0"
        :max="GENERAL_STORYBOARD_MAX_SHOTS"
    /></label>
    <label
      ><span>总时长（秒）</span
      ><input
        v-model.number="totalDuration"
        type="number"
        :min="minimumTotalDuration"
        :max="maximumTotalDuration"
    /></label>
    <label
      ><span>生成组数</span
      ><input
        v-model.number="groupCount"
        type="number"
        min="1"
        :max="GENERAL_STORYBOARD_MAX_GROUPS"
    /></label>
  </div>
  <p
    class="estimate"
    :class="{
      invalid: !scaleIsValid || !durationIsValid,
    }"
  >
    将创建 <strong>{{ groupCount }}</strong> 个子项目（最多
    {{ GENERAL_STORYBOARD_MAX_GROUPS }} 组），共
    <strong>{{ totalShots * groupCount }}</strong> 个片段，每组生成
    <strong>{{ totalShots }}</strong> 个视频（上限 {{ GENERAL_STORYBOARD_MAX_SHOTS }}）：{{
      emptyShotCount
    }}
    个空镜、{{ characterShotCount }} 个人物镜，平均每镜约
    <strong>{{ averageDuration }} 秒</strong>；允许总时长
    <strong>{{ minimumTotalDuration }}–{{ maximumTotalDuration }} 秒</strong>（每镜
    {{ minimumPerShot }}–{{ maximumPerShot }}
    秒）
  </p>
</template>

<style scoped>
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
.estimate {
  margin: 11px 0;
  padding: 9px 12px;
  border-radius: var(--radius-sm);
  background: var(--primary-light);
  color: var(--text-secondary);
  font-size: var(--font-sm);
}
.estimate strong {
  color: var(--primary);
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
.estimate.invalid {
  background: var(--danger-light);
  color: var(--danger);
}
.estimate.invalid strong {
  color: var(--danger);
}
h4 {
  font-size: var(--font-md);
  margin: 0 0 10px;
}
</style>
