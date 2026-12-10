import { computed, ref, onBeforeUnmount, type Ref } from 'vue'
import { generateShotVideo } from '../api/mediaGen'
import type {
  PromptOptimizerMedia,
  PromptOptimizerStatus,
  PromptOptimizerTask,
} from '../api/adminPromptOptimizer'
import type { ShotGenOptions } from '../types'
import { useGenerationPreferences } from '../stores/generationPreferences'
import { videoRatioChoices, DEFAULT_IMAGE_MODEL } from '../generationModels'
export type GenerationMode = 'text' | 'first_frame' | 'first_last' | 'reference'
export function useOptimizerVideo(
  status: Ref<PromptOptimizerStatus | null>,
  current: Readonly<Ref<PromptOptimizerTask | null>>,
  prompt: Ref<string>,
  duration: Ref<number>,
  ratio: Ref<string>,
  media: Ref<PromptOptimizerMedia[]>,
) {
  const preferences = useGenerationPreferences()
  const videoModel = ref('minimax-h3-all-in-one')
  const selectedVideoModel = computed(() => preferences.selections.video?.model || videoModel.value)
  const generationMode = ref<GenerationMode>('reference')
  const generation = ref<{ status: string; videoUrl?: string } | null>(null)
  const generationLoading = ref(false)
  const generationError = ref('')
  const generationImages = computed(() => media.value.filter((item) => item.kind === 'image'))
  const generationVideos = computed(() => media.value.filter((item) => item.kind === 'video'))
  const generationAudios = computed(() => media.value.filter((item) => item.kind === 'audio'))
  const generationPrompt = computed(
    () => current.value?.outputPrompt?.trim() || prompt.value.trim(),
  )
  const canGenerate = computed(() => {
    if (
      selectedVideoModel.value !== 'minimax-h3-all-in-one' ||
      !status.value?.providers.gemini.configured ||
      generationLoading.value ||
      !generationPrompt.value
    )
      return false
    if (
      !(videoRatioChoices('minimax-h3-all-in-one') as readonly string[]).includes(
        ratio.value === 'adaptive' ? '16:9' : ratio.value,
      )
    )
      return false
    if (generationMode.value === 'text') return true
    if (generationMode.value === 'first_frame') return generationImages.value.length >= 1
    if (generationMode.value === 'first_last') return generationImages.value.length >= 2
    return (
      generationImages.value.length + generationVideos.value.length > 0 &&
      generationImages.value.length <= 6 &&
      generationVideos.value.length <= 1 &&
      generationAudios.value.length <= 3 &&
      media.value.length <= 10
    )
  })
  const generationHint = computed(() => {
    if (generationMode.value === 'text') return '无需参考素材，直接根据提示词生成。'
    if (generationMode.value === 'first_frame') return '使用第 1 张图片作为视频首帧。'
    if (generationMode.value === 'first_last') return '依次使用第 1、2 张图片作为首帧和尾帧。'
    return '最多使用 6 张图片、1 段视频和 3 段音频，合计不超过 10 个素材。'
  })
  const generationAbort = new AbortController()
  const generateVideo = async () => {
    if (!canGenerate.value) return
    generationLoading.value = true
    generationError.value = ''
    generation.value = { status: 'RUNNING' }
    try {
      const mode = generationMode.value
      const imageUrls =
        mode === 'text'
          ? []
          : generationImages.value
              .slice(0, mode === 'first_frame' ? 1 : mode === 'first_last' ? 2 : 6)
              .map((item) => item.url)
      const result = await generateShotVideo(
        generationPrompt.value,
        undefined,
        [],
        {
          videoModel: selectedVideoModel.value,
          imageModel: DEFAULT_IMAGE_MODEL,
          ratio: (ratio.value === 'adaptive' ? '16:9' : ratio.value) as ShotGenOptions['ratio'],
          resolution: '720p',
          duration: duration.value,
          h3Mode: mode,
          referenceImageUrls: imageUrls,
          referenceVideoUrls:
            mode === 'reference' ? generationVideos.value.map((item) => item.url) : [],
          referenceAudioUrls:
            mode === 'reference' ? generationAudios.value.map((item) => item.url) : [],
          generateAudio: true,
          watermark: false,
        },
        undefined,
        undefined,
        generationAbort.signal,
      )
      generation.value = { status: 'SUCCESS', videoUrl: result.videoUrl }
    } catch (reason) {
      generationError.value = reason instanceof Error ? reason.message : 'H3 视频任务失败'
      generation.value = { status: 'FAILED' }
    } finally {
      generationLoading.value = false
    }
  }
  onBeforeUnmount(() => generationAbort.abort())
  return {
    videoModel,
    selectedVideoModel,
    generationMode,
    generation,
    generationLoading,
    generationError,
    canGenerate,
    generationHint,
    generateVideo,
  }
}
