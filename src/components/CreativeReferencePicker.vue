<script setup lang="ts">
import ImageZoom from './ImageZoom.vue'
import AppIcon from './AppIcon.vue'
import { ref } from 'vue'
import { uploadCreativeMedia } from '../api/creative'
import type { CreativeReferenceMedia } from '../types'
type Counts = Record<CreativeReferenceMedia['kind'], number>
const props = defineProps<{ counts: Counts; limits: Counts }>()
const emit = defineEmits<{ error: [message: string] }>()
const media = defineModel<CreativeReferenceMedia[]>({ required: true })
const uploading = defineModel<boolean>('uploading', { required: true })
const fileInput = ref<HTMLInputElement | null>(null)
const labelOf = (item: CreativeReferenceMedia, index: number) => {
  const label = item.kind === 'image' ? '图片' : item.kind === 'video' ? '视频' : '音频'
  return `${label}${media.value.slice(0, index + 1).filter((entry) => entry.kind === item.kind).length}`
}
const addFiles = async (files: File[]) => {
  uploading.value = true
  emit('error', '')
  try {
    for (const file of files) {
      const kind = file.type.startsWith('image/')
        ? 'image'
        : file.type.startsWith('video/')
          ? 'video'
          : file.type.startsWith('audio/')
            ? 'audio'
            : null
      if (!kind) throw new Error(`${file.name} 不是支持的媒体格式`)
      const limit = props.limits[kind]
      if (media.value.filter((item) => item.kind === kind).length >= limit)
        throw new Error(`${kind} 素材已达到数量上限`)
      media.value.push(await uploadCreativeMedia(file))
    }
  } catch (reason) {
    emit('error', reason instanceof Error ? reason.message : '素材上传失败')
  } finally {
    uploading.value = false
  }
}
const onFiles = async (event: Event) => {
  const input = event.target as HTMLInputElement
  await addFiles(Array.from(input.files || []))
  input.value = ''
}
</script>

<template>
  <div v-if="media.length" class="reference-tags">
    <span v-for="(item, index) in media" :key="item.url">{{ labelOf(item, index) }}</span>
  </div>
  <div class="media-head">
    <b>参考素材</b
    ><span
      >图片 {{ counts.image }}/{{ limits.image }} · 视频 {{ counts.video }}/{{ limits.video }} ·
      音频 {{ counts.audio }}/{{ limits.audio }}</span
    >
  </div>
  <input
    ref="fileInput"
    hidden
    type="file"
    multiple
    accept="image/*,video/*,audio/*"
    @change="onFiles"
  />
  <div class="media-strip">
    <button class="add" :disabled="uploading" @click="fileInput?.click()">
      <AppIcon name="plus" :size="18" />{{ uploading ? '上传中' : '添加素材' }}
    </button>
    <article v-for="(item, index) in media" :key="item.url">
      <img v-if="item.kind === 'image'" :src="item.thumbnailUrl || item.url" alt="" /><ImageZoom
        v-if="item.kind === 'image'"
        :src="item.url"
        :alt="`参考图片 ${index + 1}`"
      /><span v-if="item.kind !== 'image'">{{ item.kind === 'video' ? '视频' : '音频' }}</span
      ><button title="移除素材" @click="media.splice(index, 1)">×</button>
    </article>
  </div>
</template>

<style scoped>
button {
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--surface-subtle);
  padding: 10px;
  color: var(--text);
  cursor: pointer;
}
small,
.media-head span {
  color: var(--text-muted);
}
.reference-tags,
.media-strip,
.media-head,
.settings,
.settings > div {
  display: flex;
  align-items: center;
  gap: 10px;
}
.reference-tags {
  flex-wrap: wrap;
}
.reference-tags span {
  border-radius: var(--radius-pill);
  background: var(--primary-light);
  padding: 5px 9px;
  color: var(--primary);
}
.media-head,
.settings {
  justify-content: space-between;
}
.media-strip {
  overflow: auto;
}
.media-strip .add,
.media-strip article {
  position: relative;
  display: grid;
  flex: 0 0 108px;
  height: 82px;
  place-items: center;
}
.media-strip article {
  overflow: hidden;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
}
.media-strip img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}
.media-strip article button:not(.image-zoom-trigger) {
  position: absolute;
  top: 3px;
  left: 3px;
  right: auto;
  padding: 2px 6px;
}
</style>
