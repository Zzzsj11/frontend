<script setup lang="ts">
import AppIcon from './AppIcon.vue'
import BaseModal from './base/BaseModal.vue'
import { computed } from 'vue'
import type { ShotAsset } from '../types'
const props = defineProps<{
  previewAsset: ShotAsset | null
  previewIndex: number
  lyricsDraft: string
  lyricsTranslation?: string
}>()
const emit = defineEmits<{ close: [] }>()
const previewVideo = computed(() =>
  props.previewAsset && /^(\/|https?:)/.test(props.previewAsset.videoUrl)
    ? props.previewAsset.videoUrl
    : undefined,
)
</script>

<template>
  <BaseModal
    :open="!!previewAsset"
    level="nested"
    width="720px"
    aria-label="片段预览"
    @close="emit('close')"
  >
    <template #title>
      <AppIcon name="play" :size="13" />
      片段 v{{ previewIndex + 1 }} · {{ previewAsset?.duration }}s
    </template>
    <template v-if="previewAsset">
      <div class="preview-body">
        <video
          v-if="previewVideo"
          :src="previewVideo"
          class="preview-media"
          controls
          autoplay
          playsinline
        />
        <img
          v-else-if="previewAsset?.coverUrl"
          :src="previewAsset.coverUrl"
          alt="片段预览"
          class="preview-media"
        />
        <p v-else class="preview-placeholder">该片段暂无可播放视频（mock 假数据）</p>
        <!-- 预览最下面：当前分镜歌词（非中文歌词附中文翻译；真实视频播放时不遮挡控制条） -->
        <div v-if="lyricsDraft && !previewVideo" class="lyric-caption">
          <p class="cap-line">{{ lyricsDraft }}</p>
          <p v-if="lyricsTranslation" class="cap-zh">{{ lyricsTranslation }}</p>
        </div>
      </div>
    </template>
  </BaseModal>
</template>

<style scoped>
.preview-body {
  position: relative;
  aspect-ratio: 16 / 9;
  background: var(--surface-dark);
  display: flex;
  align-items: center;
  justify-content: center;
}
.preview-media {
  width: 100%;
  height: 100%;
  object-fit: contain;
}
img.preview-media {
  object-fit: cover;
}
.preview-placeholder {
  color: var(--palette-666666);
  font-size: 13px;
  padding: 0 24px;
  text-align: center;
}
.lyric-caption {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  margin: 0;
  padding: 18px 16px 10px;
  text-align: center;
  color: var(--palette-ffffff);
  font-size: 15px;
  text-shadow: 0 1px 4px var(--palette-rgba-0-0-0-0-8);
  background: linear-gradient(transparent, var(--palette-rgba-0-0-0-0-55));
}
.lyric-caption .cap-line {
  margin: 0;
}
.lyric-caption .cap-zh {
  margin: 4px 0 0;
  font-size: 13px;
  opacity: 0.85;
}
</style>
