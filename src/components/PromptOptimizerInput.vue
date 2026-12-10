<script setup lang="ts">
import { computed, ref } from 'vue'
import ImageZoom from './ImageZoom.vue'
import {
  uploadPromptOptimizerMedia,
  type PromptOptimizerMedia,
  type PromptOptimizerMediaKind,
  type PromptOptimizerStatus,
} from '../api/adminPromptOptimizer'
const props = defineProps<{ status: PromptOptimizerStatus | null }>()
const emit = defineEmits<{ error: [message: string] }>()
const media = defineModel<PromptOptimizerMedia[]>('media', { required: true })
const prompt = defineModel<string>('prompt', { required: true })
const uploading = defineModel<boolean>('uploading', { required: true })
const dragging = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)
const promptInput = ref<HTMLTextAreaElement | null>(null)
const counts = computed(() => ({
  image: media.value.filter((item) => item.kind === 'image').length,
  video: media.value.filter((item) => item.kind === 'video').length,
  audio: media.value.filter((item) => item.kind === 'audio').length,
}))
const limitFor = (kind: PromptOptimizerMediaKind) =>
  kind === 'image'
    ? props.status?.limits.images || 9
    : kind === 'video'
      ? props.status?.limits.videos || 3
      : props.status?.limits.audios || 3

const addFiles = async (files: File[]) => {
  if (!files.length) return
  emit('error', '')
  uploading.value = true
  try {
    for (const file of files) {
      const kind = file.type.startsWith('image/')
        ? 'image'
        : file.type.startsWith('video/')
          ? 'video'
          : file.type.startsWith('audio/')
            ? 'audio'
            : null
      if (!kind) throw new Error(`${file.name} 不是支持的图片、视频或音频`)
      if (counts.value[kind] >= limitFor(kind)) throw new Error(`${kind} 素材已达到数量上限`)
      const uploaded = await uploadPromptOptimizerMedia(file)
      media.value.push({ ...uploaded, role: 'reference' })
    }
  } catch (reason) {
    emit('error', reason instanceof Error ? reason.message : '素材上传失败')
  } finally {
    uploading.value = false
  }
}

const onFileChange = async (event: Event) => {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files || [])
  input.value = ''
  await addFiles(files)
}

const onDrop = async (event: DragEvent) => {
  dragging.value = false
  await addFiles(Array.from(event.dataTransfer?.files || []))
}

const removeMedia = (index: number) => media.value.splice(index, 1)

const referenceLabel = (item: PromptOptimizerMedia, index: number) => {
  const kindLabel = item.kind === 'image' ? '图片' : item.kind === 'video' ? '视频' : '音频'
  const kindIndex = media.value
    .slice(0, index + 1)
    .filter((entry) => entry.kind === item.kind).length
  return `${kindLabel}${kindIndex}`
}

const insertReference = async (item: PromptOptimizerMedia, index: number) => {
  const input = promptInput.value
  const token = `@${referenceLabel(item, index)}`
  if (!input) {
    prompt.value = `${prompt.value}${prompt.value ? ' ' : ''}${token} `
    return
  }
  const start = input.selectionStart
  const end = input.selectionEnd
  const prefix = prompt.value.slice(0, start)
  const suffix = prompt.value.slice(end)
  const leadingSpace = prefix && !prefix.endsWith(' ') ? ' ' : ''
  prompt.value = `${prefix}${leadingSpace}${token} ${suffix}`.slice(0, 7000)
  await Promise.resolve()
  const cursor = Math.min(prefix.length + leadingSpace.length + token.length + 1, 7000)
  input.focus()
  input.setSelectionRange(cursor, cursor)
}
</script>

<template>
  <div class="prompt-title">
    <label class="field-label" for="optimizer-prompt">目标描述</label>
    <button v-if="prompt" type="button" @click="prompt = ''">一键清空</button>
  </div>
  <div class="prompt-box">
    <div v-if="media.length" class="prompt-references" aria-label="已上传素材引用">
      <button
        v-for="(item, index) in media"
        :key="`reference-${item.url}-${index}`"
        type="button"
        :class="`kind-${item.kind}`"
        :title="`插入 @${referenceLabel(item, index)}`"
        @click="insertReference(item, index)"
      >
        <img v-if="item.kind !== 'audio'" :src="item.thumbnailUrl || item.url" :alt="item.name" />
        <span v-else class="reference-audio-icon">♪</span>
        {{ referenceLabel(item, index) }}
      </button>
    </div>
    <textarea
      id="optimizer-prompt"
      ref="promptInput"
      v-model="prompt"
      maxlength="7000"
      placeholder="描述目标视频，并用图片1、视频1、音频1等自然语言说明各素材用途…"
    />
    <span>{{ prompt.length }}/7000</span>
  </div>

  <div class="media-title">
    <span class="field-label">参考素材</span>
    <div class="media-counts">
      <span>图片 {{ counts.image }}/{{ status?.limits.images || 9 }}</span>
      <span>视频 {{ counts.video }}/{{ status?.limits.videos || 3 }}</span>
      <span>音频 {{ counts.audio }}/{{ status?.limits.audios || 3 }}</span>
    </div>
  </div>

  <input
    ref="fileInput"
    class="file-input"
    type="file"
    multiple
    accept="image/*,video/mp4,video/quicktime,audio/wav,audio/mpeg"
    @change="onFileChange"
  />

  <div
    class="media-strip"
    :class="{ dragging }"
    @dragenter.prevent="dragging = true"
    @dragover.prevent
    @dragleave.prevent="dragging = false"
    @drop.prevent="onDrop"
  >
    <button
      type="button"
      class="add-media-card"
      :disabled="uploading"
      aria-label="上传参考素材"
      @click="fileInput?.click()"
    >
      <b>＋</b>
      <span>{{ uploading ? '上传中' : '添加素材' }}</span>
    </button>
    <article v-for="(item, index) in media" :key="`${item.url}-${index}`" class="media-card">
      <span class="media-order">{{ index + 1 }}</span>
      <img v-if="item.kind === 'image'" :src="item.thumbnailUrl || item.url" :alt="item.name" />
      <video v-else-if="item.kind === 'video'" :src="item.url" muted preload="metadata" />
      <div v-else class="audio-preview">♫</div>
      <ImageZoom v-if="item.kind === 'image'" :src="item.url" :alt="item.name" />
      <div class="media-info">
        <b>{{ item.name }}</b>
        <small>{{ referenceLabel(item, index) }}</small>
      </div>
      <button type="button" title="移除素材" aria-label="移除素材" @click="removeMedia(index)">
        ×
      </button>
    </article>
  </div>
</template>

<style scoped src="./PromptOptimizerInput.css"></style>
