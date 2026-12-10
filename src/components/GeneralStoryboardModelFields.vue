<script setup lang="ts">
import BaseSelect from './base/BaseSelect.vue'
import { computed } from 'vue'
import VideoModelSelect from './VideoModelSelect.vue'
import ImageModelSelect from './ImageModelSelect.vue'
import TextModelSelect from './TextModelSelect.vue'
import type { ShotGenOptions } from '../types'
import {
  videoResolutionChoices,
  videoResolutionLabel,
  imageResolutionChoices,
  videoRatioChoices,
} from '../generationModels'
defineProps<{ random: boolean }>()
const videoModel = defineModel<string>('videoModel', { required: true })
const imageModel = defineModel<string>('imageModel', { required: true })
const imageResolution = defineModel<NonNullable<ShotGenOptions['imageResolution']>>(
  'imageResolution',
  { required: true },
)
const ratio = defineModel<ShotGenOptions['ratio']>('ratio', { required: true })
const resolution = defineModel<ShotGenOptions['resolution']>('resolution', { required: true })
const resolutionChoices = computed(() => videoResolutionChoices(videoModel.value))
const imageResolutions = computed(() => imageResolutionChoices(imageModel.value))
const videoRatios = computed(() => videoRatioChoices(videoModel.value))
</script>

<template>
  <div class="field-grid three model-grid">
    <label
      ><span>清晰度 *</span
      ><BaseSelect v-model="resolution">
        <option v-for="item in resolutionChoices" :key="item" :value="item">
          {{ videoResolutionLabel(videoModel, item) }}
        </option>
      </BaseSelect></label
    >
    <label v-if="random"
      ><span>画幅</span
      ><BaseSelect v-model="ratio">
        <option v-for="item in videoRatios" :key="item">
          {{ item }}
        </option>
      </BaseSelect></label
    >
    <TextModelSelect label="文本模型 *" />
    <VideoModelSelect v-model="videoModel" label="视频模型 *" />
    <ImageModelSelect v-if="!random" v-model="imageModel" :ratio="ratio" label="图片模型 *" />
    <label v-if="!random"
      ><span>图片清晰度 *</span
      ><BaseSelect v-model="imageResolution" aria-label="图片清晰度">
        <option v-for="item in imageResolutions" :key="item" :value="item">
          {{ item }}
        </option>
      </BaseSelect></label
    >
  </div>
  <p class="model-hint">超出所选模型并发上限的任务会自动排队。</p>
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
.model-grid {
  margin: 12px 0 6px;
}
.model-grid > label {
  min-width: 0;
}
.model-hint {
  margin: 0 0 12px;
  color: var(--text-secondary);
  font-size: var(--font-sm);
}
</style>
