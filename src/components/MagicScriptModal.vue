<script setup lang="ts">
import BaseSelect from './base/BaseSelect.vue'
import { computed, ref, watch } from 'vue'
import { useProjectStore } from '../stores/project'
import AppIcon from './AppIcon.vue'
import BaseModal from './base/BaseModal.vue'
import VideoModelSelect from './VideoModelSelect.vue'
import ImageModelSelect from './ImageModelSelect.vue'
import TextModelSelect from './TextModelSelect.vue'
import type { ShotGenOptions } from '../types'
import {
  DEFAULT_IMAGE_MODEL,
  DEFAULT_VIDEO_MODEL,
  imageResolutionChoices,
  loadGenerationModels,
  videoResolutionChoices,
  videoRatioChoices,
  videoResolutionLabel,
} from '../generationModels'
import AssUploadFiles from './AssUploadFiles.vue'
import AssCastPicker from './AssCastPicker.vue'

const store = useProjectStore()

// 表单草稿
const songId = ref('')
const assFile = ref<File | null>(null)
const audioFile = ref<File | null>(null)
const selectedHumanIds = ref<string[]>([])
const extraRequirement = ref('')
const ratio = ref<ShotGenOptions['ratio']>('16:9')
const resolution = ref<ShotGenOptions['resolution']>('480p')
const imageModel = ref(DEFAULT_IMAGE_MODEL)
const imageResolution = ref<NonNullable<ShotGenOptions['imageResolution']>>('1K')
const videoModel = ref(DEFAULT_VIDEO_MODEL)

const canSubmit = computed(() => songId.value.trim() !== '' && assFile.value !== null)
const resolutionChoices = computed<ShotGenOptions['resolution'][]>(() => {
  return videoResolutionChoices(videoModel.value) as ShotGenOptions['resolution'][]
})

const videoRatios = computed(() => videoRatioChoices(videoModel.value))
const imageResolutions = computed(() => imageResolutionChoices(imageModel.value))

const resetForm = () => {
  songId.value = ''
  assFile.value = null
  audioFile.value = null
  selectedHumanIds.value = []
  extraRequirement.value = ''
  ratio.value = '16:9'
  resolution.value = '480p'
  imageModel.value = DEFAULT_IMAGE_MODEL
  imageResolution.value = '1K'
  videoModel.value = DEFAULT_VIDEO_MODEL
}

// 每次打开弹窗重置表单（immediate：弹层懒挂载后，挂载即打开，靠 immediate 完成初始化）
// 注意：必须声明在 resetForm 之后——immediate 回调在 watch() 调用处同步执行，提前引用 const 会触发 TDZ
watch(
  () => store.magicOpen,
  (open) => {
    if (open) {
      resetForm()
      void loadGenerationModels()
    }
  },
  { immediate: true },
)
watch(videoModel, () => {
  if (!videoRatios.value.includes(ratio.value)) ratio.value = videoRatios.value[0] ?? '16:9'
  if (!resolutionChoices.value.includes(resolution.value)) {
    resolution.value = resolutionChoices.value[0] ?? '720p'
  }
})

watch(imageModel, () => {
  if (!imageResolutions.value.includes(imageResolution.value))
    imageResolution.value = (imageResolutions.value[0] ?? '1K') as typeof imageResolution.value
})

// ---------- 提交 ----------
const submit = () => {
  if (!canSubmit.value || store.magicLoading) return
  store.runMagicScript({
    songId: songId.value.trim(),
    assFile: assFile.value!,
    audioFile: audioFile.value ?? undefined,
    digitalHumanIds: selectedHumanIds.value.length ? [...selectedHumanIds.value] : undefined,
    extraRequirement: extraRequirement.value.trim() || undefined,
    ratio: ratio.value,
    resolution: resolution.value,
    imageModel: imageModel.value,
    imageResolution: imageResolution.value,
    videoModel: videoModel.value,
  })
}

const cancel = () => {
  if (!store.magicLoading) store.closeMagic()
}
</script>

<template>
  <BaseModal
    :open="store.magicOpen"
    width="1040px"
    :loading="store.magicLoading"
    aria-label="ASS 视频"
    @close="cancel"
  >
    <template #title><AppIcon name="sparkles" :size="17" /> ASS 视频</template>
    <div class="modal-body">
      <!-- 歌曲编号：单行弱化展示，上传 ASS 后自动提取 -->
      <div class="song-id-row">
        <span class="song-id-label">歌曲编号 <span class="required">*</span></span>
        <input
          v-model="songId"
          class="song-input"
          placeholder="上传 ASS 文件后自动提取歌曲编号"
          disabled
        />
        <span class="song-id-hint">仅从 ASS 文件名提取，不可手动修改</span>
      </div>

      <section class="generation-config">
        <p class="field-label">生成配置 <span class="required">*</span></p>
        <div class="config-grid">
          <label
            ><span>画幅 *</span
            ><BaseSelect v-model="ratio">
              <option v-for="item in videoRatios" :key="item" :value="item">{{ item }}</option>
            </BaseSelect></label
          >
          <label
            ><span>清晰度 *</span
            ><BaseSelect v-model="resolution">
              <option v-for="item in resolutionChoices" :key="item" :value="item">
                {{ videoResolutionLabel(videoModel, item) }}
              </option>
            </BaseSelect></label
          >
          <TextModelSelect label="文本模型 *" />
          <VideoModelSelect v-model="videoModel" label="视频模型 *" />
          <ImageModelSelect v-model="imageModel" :ratio="ratio" label="图片模型 *" />
          <label
            ><span>图片清晰度 *</span
            ><BaseSelect v-model="imageResolution" aria-label="图片清晰度">
              <option v-for="item in imageResolutions" :key="item" :value="item">
                {{ item }}
              </option>
            </BaseSelect></label
          >
        </div>
        <p class="model-hint">超出所选模型并发上限的任务会自动排队。</p>
      </section>
      <AssCastPicker v-model="selectedHumanIds" />
      <!-- 三栏：ASS / 审核音频 / 额外要求 -->
      <div class="upload-grid">
        <AssUploadFiles
          v-model:ass-file="assFile"
          v-model:audio-file="audioFile"
          v-model:song-id="songId"
        />
        <div class="upload-col extra-col">
          <p class="field-label">额外要求 <span class="optional">（可空）</span></p>
          <textarea
            v-model="extraRequirement"
            class="extra-input"
            placeholder="如：整体氛围偏怀旧、多用空镜头、副歌处切快节奏…"
          />
        </div>
      </div>
      <p v-if="store.magicError" class="error-tip" role="alert">{{ store.magicError }}</p>
    </div>

    <template #footer>
      <button
        class="btn-primary generate-btn"
        :disabled="!canSubmit || store.magicLoading"
        @click="submit"
      >
        <span v-if="store.magicLoading" class="spinner light" />
        <AppIcon v-else name="sparkles" :size="16" />
        {{ store.magicLoading ? '正在生成视频脚本…' : '生成' }}
      </button>
    </template>
  </BaseModal>
</template>

<style scoped src="./MagicScriptModal.css"></style>
