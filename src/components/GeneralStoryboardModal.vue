<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import GeneralStoryboardVisualStyle from './GeneralStoryboardVisualStyle.vue'
import GeneralStoryboardModelFields from './GeneralStoryboardModelFields.vue'
import StoryboardExtraRequirement from './StoryboardExtraRequirement.vue'
import { useGenerationPreferences } from '../stores/generationPreferences'
import type {
  GeneralGender,
  GeneralStoryboardRequest,
  RandomGeneralStoryboardRequest,
  ShotGenOptions,
} from '../types'
import { useProjectStore } from '../stores/project'
import AppIcon from './AppIcon.vue'
import BaseModal from './base/BaseModal.vue'
import {
  DEFAULT_IMAGE_MODEL,
  DEFAULT_VIDEO_MODEL,
  imageResolutionChoices,
  loadGenerationModels,
  videoResolutionChoices,
  videoRatioChoices,
} from '../generationModels'
import GeneralStoryboardCast from './GeneralStoryboardCast.vue'
import GeneralStoryboardScale from './GeneralStoryboardScale.vue'
import GeneralStoryboardCategories from './GeneralStoryboardCategories.vue'
import { useStoryboardCategory } from '../composables/useStoryboardCategory'
import { useStoryboardScale } from '../composables/useStoryboardScale'
import { confirmRandomStoryboard } from '../composables/confirmRandomStoryboard'
const props = withDefaults(defineProps<{ random?: boolean }>(), { random: false })
const store = useProjectStore()
void loadGenerationModels()
const category = useStoryboardCategory(() => store.generalStoryboardOptions?.genres ?? [])
const season = ref('秋')
const gender = ref<GeneralGender>('女')
const ageGroup = ref('青年')
const visualStyle = ref('电影写实')
const ratio = ref<ShotGenOptions['ratio']>('16:9')
const resolution = ref<ShotGenOptions['resolution']>('720p')
const imageModel = ref(DEFAULT_IMAGE_MODEL)
const imageResolution = ref<NonNullable<ShotGenOptions['imageResolution']>>('1K')
const videoModel = ref(DEFAULT_VIDEO_MODEL)
const scale = useStoryboardScale(videoModel)
const {
  emptyShotCount,
  characterShotCount,
  totalDuration,
  groupCount,
  totalShots,
  durationIsValid,
  scaleIsValid,
} = scale
const estimatingCost = ref(false)
const extraRequirement = ref('')
const rainSceneInstruction = '请勿生成下雨或雨天场景。'
const isWan30 = computed(() => videoModel.value === 'wan3.0-video-all-in-one')
const avoidRainScenes = ref(false)
const showRainSceneInstruction = computed(() => isWan30.value && avoidRainScenes.value)
const submittedExtraRequirement = computed(() => {
  const userRequirement = extraRequirement.value.trim() ? extraRequirement.value : undefined
  if (!showRainSceneInstruction.value) return userRequirement
  return userRequirement ? userRequirement + '\n' + rainSceneInstruction : rainSceneInstruction
})

watch(isWan30, (selected) => {
  avoidRainScenes.value = selected
})
const selectedHumanIds = ref<string[]>([])

const castRequired = computed(
  () => characterShotCount.value > 0 && category.castPolicy === 'required',
)
const resolutionChoices = computed<ShotGenOptions['resolution'][]>(() => {
  return videoResolutionChoices(videoModel.value) as ShotGenOptions['resolution'][]
})

const videoRatios = computed(() => videoRatioChoices(videoModel.value))
const imageResolutions = computed(() => imageResolutionChoices(imageModel.value))
const canSubmit = computed(
  () =>
    category.complete &&
    scaleIsValid.value &&
    durationIsValid.value &&
    (props.random || !castRequired.value || selectedHumanIds.value.length > 0),
)

const preferences = useGenerationPreferences()
const reset = () => {
  const options = store.generalStoryboardOptions
  category.reset()
  season.value = options?.seasons.includes('秋') ? '秋' : (options?.seasons[0] ?? '')
  ageGroup.value = options?.ageGroups.includes('青年') ? '青年' : (options?.ageGroups[0] ?? '')
  visualStyle.value = options?.visualStyles.includes('电影写实')
    ? '电影写实'
    : (options?.visualStyles[0] ?? '')
  ratio.value = options?.ratios[0] ?? '16:9'
  resolution.value = '720p'
  imageModel.value = preferences.selections.image?.model || DEFAULT_IMAGE_MODEL
  imageResolution.value = '1K'
  videoModel.value = preferences.selections.video?.model || DEFAULT_VIDEO_MODEL
  gender.value = '女'
  scale.reset(props.random)
  extraRequirement.value = ''
  avoidRainScenes.value = isWan30.value
  selectedHumanIds.value = []
}

watch(imageModel, () => {
  if (!imageResolutions.value.includes(imageResolution.value))
    imageResolution.value = (imageResolutions.value[0] ?? '1K') as typeof imageResolution.value
})

// immediate：弹层懒挂载（P3d）后挂载即打开，靠 immediate 完成表单初始化
watch(
  () => (props.random ? store.randomGeneralStoryboardOpen : store.generalStoryboardOpen),
  (open) => {
    if (open) reset()
  },
  { immediate: true },
)
watch(
  () => store.generalStoryboardOptions,
  (options) => {
    if (
      (props.random ? store.randomGeneralStoryboardOpen : store.generalStoryboardOpen) &&
      options &&
      !category.genre
    )
      reset()
  },
)
watch([videoModel, resolutionChoices], () => {
  if (!videoRatios.value.includes(ratio.value)) ratio.value = videoRatios.value[0] ?? '16:9'
  if (!resolutionChoices.value.includes(resolution.value)) {
    resolution.value = resolutionChoices.value[0] ?? '720p'
  }
})
const submit = async () => {
  if (
    !canSubmit.value ||
    estimatingCost.value ||
    (props.random ? store.randomGeneralStoryboardLoading : store.generalStoryboardLoading)
  )
    return
  const common: RandomGeneralStoryboardRequest = {
    ...category.labels,
    ratio: ratio.value,
    resolution: resolution.value,
    videoModel: videoModel.value,
    emptyShotCount: Math.max(0, Math.round(emptyShotCount.value)),
    characterShotCount: Math.max(0, Math.round(characterShotCount.value)),
    totalDuration: Math.round(totalDuration.value),
    groupCount: Math.round(groupCount.value),
    extraRequirement: submittedExtraRequirement.value,
  }
  if (props.random) {
    const request = common
    estimatingCost.value = true
    try {
      if (await confirmRandomStoryboard(request, totalShots.value))
        void store.runRandomGeneralStoryboard(request)
    } catch (error) {
      store.randomGeneralStoryboardError =
        error instanceof Error ? error.message : '费用预估失败，请稍后重试'
    } finally {
      estimatingCost.value = false
    }
    return
  }
  const request: GeneralStoryboardRequest = {
    ...common,
    season: season.value,
    gender: gender.value,
    ageGroup: ageGroup.value,
    visualStyle: visualStyle.value,
    imageModel: imageModel.value,
    imageResolution: imageResolution.value,
    digitalHumanIds: [...selectedHumanIds.value],
    extraRequirement: submittedExtraRequirement.value,
  }
  store.runGeneralStoryboard(request)
}
</script>

<template>
  <BaseModal
    :open="random ? store.randomGeneralStoryboardOpen : store.generalStoryboardOpen"
    width="920px"
    max-height="94vh"
    :loading="random ? store.randomGeneralStoryboardLoading : store.generalStoryboardLoading"
    :aria-label="random ? '随机通用分镜' : '定制通用分镜'"
    @close="random ? store.closeRandomGeneralStoryboard() : store.closeGeneralStoryboard()"
  >
    <template #title
      ><AppIcon name="movie" :size="18" />{{ random ? '随机通用分镜' : '定制通用分镜' }}</template
    >
    <div class="modal-body">
      <p
        v-if="random ? store.randomGeneralStoryboardError : store.generalStoryboardError"
        class="error-tip"
      >
        {{ random ? store.randomGeneralStoryboardError : store.generalStoryboardError }}
      </p>
      <p
        v-if="
          !store.generalStoryboardOptions &&
          !(random ? store.randomGeneralStoryboardError : store.generalStoryboardError)
        "
        class="loading-tip"
      >
        <span class="spinner" />正在加载生成选项…
      </p>

      <template v-if="store.generalStoryboardOptions">
        <GeneralStoryboardCategories :category="category" />
        <GeneralStoryboardVisualStyle
          v-if="!random"
          v-model:season="season"
          v-model:gender="gender"
          v-model:age-group="ageGroup"
          v-model:visual-style="visualStyle"
          v-model:ratio="ratio"
          :options="store.generalStoryboardOptions"
          :video-ratios="videoRatios"
        />
        <section class="form-section">
          <GeneralStoryboardScale :scale="scale" />
          <GeneralStoryboardModelFields
            v-model:ratio="ratio"
            v-model:resolution="resolution"
            v-model:video-model="videoModel"
            v-model:image-model="imageModel"
            v-model:image-resolution="imageResolution"
            :random="random"
          /><StoryboardExtraRequirement
            v-model="extraRequirement"
            v-model:avoid-rain="avoidRainScenes"
            :random="random"
            :is-wan30="isWan30"
            :instruction="rainSceneInstruction"
          />
        </section>
        <GeneralStoryboardCast
          v-if="!random"
          v-model="selectedHumanIds"
          :cast-required="castRequired"
          :character-shot-count="characterShotCount"
        />
      </template>
    </div>

    <template #footer>
      <button
        class="cancel-btn"
        :disabled="random ? store.randomGeneralStoryboardLoading : store.generalStoryboardLoading"
        @click="random ? store.closeRandomGeneralStoryboard() : store.closeGeneralStoryboard()"
      >
        取消
      </button>
      <button
        class="btn-primary"
        :disabled="
          !canSubmit ||
          (random ? store.randomGeneralStoryboardLoading : store.generalStoryboardLoading) ||
          (random && estimatingCost) ||
          !store.generalStoryboardOptions
        "
        @click="submit"
      >
        <span
          v-if="
            random
              ? store.randomGeneralStoryboardLoading || estimatingCost
              : store.generalStoryboardLoading
          "
          class="spinner light"
        />
        <AppIcon v-else name="sparkles" :size="15" />
        {{
          (
            random
              ? store.randomGeneralStoryboardLoading || estimatingCost
              : store.generalStoryboardLoading
          )
            ? random
              ? estimatingCost
                ? '正在核算费用…'
                : '正在提交视频…'
              : '正在生成视频脚本…'
            : '批量生成'
        }}
      </button>
    </template>
  </BaseModal>
</template>

<style scoped src="./GeneralStoryboardModal.css"></style>
