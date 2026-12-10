import { ref, computed, watch, type Ref } from 'vue'
import { videoDurationChoices } from '../generationModels'
import { MAX_VIDEO_DURATION, MIN_VIDEO_DURATION } from '../mediaConstraints'
import {
  GENERAL_STORYBOARD_MAX_GROUPS,
  GENERAL_STORYBOARD_MAX_SHOTS,
} from '../generationConstraints'
export function useStoryboardScale(videoModel: Ref<string>) {
  const emptyShotCount = ref(4)
  const characterShotCount = ref(13)
  const totalDuration = ref(210)
  const groupCount = ref(1)
  const totalShots = computed(
    () => Math.max(0, emptyShotCount.value) + Math.max(0, characterShotCount.value),
  )
  const videoDurations = computed(() => videoDurationChoices(videoModel.value))
  const minimumPerShot = computed(() => videoDurations.value[0] ?? MIN_VIDEO_DURATION)
  const maximumPerShot = computed(() => videoDurations.value.at(-1) ?? MAX_VIDEO_DURATION)
  const minimumTotalDuration = computed(() => totalShots.value * minimumPerShot.value)
  const maximumTotalDuration = computed(() => totalShots.value * maximumPerShot.value)
  const averageDuration = computed(() =>
    totalShots.value ? Math.round((totalDuration.value / totalShots.value) * 10) / 10 : 0,
  )
  const durationIsValid = computed(
    () =>
      totalDuration.value >= minimumTotalDuration.value &&
      totalDuration.value <= maximumTotalDuration.value,
  )
  const scaleIsValid = computed(
    () =>
      [emptyShotCount.value, characterShotCount.value].every(
        (count) => Number.isInteger(count) && count >= 0,
      ) &&
      totalShots.value > 0 &&
      totalShots.value <= GENERAL_STORYBOARD_MAX_SHOTS &&
      Number.isInteger(groupCount.value) &&
      groupCount.value >= 1 &&
      groupCount.value <= GENERAL_STORYBOARD_MAX_GROUPS,
  )
  watch([minimumTotalDuration, maximumTotalDuration], () => {
    totalDuration.value = Math.min(
      maximumTotalDuration.value,
      Math.max(minimumTotalDuration.value, totalDuration.value),
    )
  })
  function reset(random: boolean) {
    emptyShotCount.value = random ? 3 : 4
    characterShotCount.value = random ? 14 : 13
    groupCount.value = 1
    totalDuration.value = Math.min(
      maximumTotalDuration.value,
      Math.max(minimumTotalDuration.value, 210),
    )
  }
  return {
    reset,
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
  }
}
export type StoryboardScale = ReturnType<typeof useStoryboardScale>
