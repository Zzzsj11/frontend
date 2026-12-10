<script setup lang="ts">
import { computed, ref, onBeforeUnmount } from 'vue'
import type { ScriptLine, ShotAsset } from '../types'
import { VIDEO_MODEL_OPTIONS } from '../generationModels'
import { formatElapsedSeconds } from '../utils/duration'
import AppIcon from './AppIcon.vue'
import ImageZoom from './ImageZoom.vue'
const props = defineProps<{ line: ScriptLine }>()
const emit = defineEmits<{ pick: [asset: ShotAsset, index: number] }>()
const copiedJobId = ref('')
const assetModelLabel = (model?: string) =>
  VIDEO_MODEL_OPTIONS.find((option) => option.value === model)?.label || model || '模型未知'
let copyFeedbackTimer: number | undefined
onBeforeUnmount(() => window.clearTimeout(copyFeedbackTimer))
const copyJobId = async (jobId: string) => {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(jobId)
    } else {
      const textarea = document.createElement('textarea')
      textarea.value = jobId
      textarea.style.position = 'fixed'
      textarea.style.opacity = '0'
      document.body.appendChild(textarea)
      textarea.select()
      document.execCommand('copy')
      textarea.remove()
    }
    copiedJobId.value = jobId
    if (copyFeedbackTimer) window.clearTimeout(copyFeedbackTimer)
    copyFeedbackTimer = window.setTimeout(() => (copiedJobId.value = ''), 1600)
  } catch {
    copiedJobId.value = ''
  }
}
const historyCoverImages = computed(() =>
  props.line.shot.assets
    .filter((asset) => asset.originalCoverUrl || asset.coverUrl)
    .map((asset) => ({
      src: asset.originalCoverUrl || asset.coverUrl!,
      thumbnail: asset.coverUrl,
      alt: `视频版本 ${props.line.shot.assets.indexOf(asset) + 1} · 封面原图`,
    })),
)
const isH3Asset = (asset?: ShotAsset) => Boolean(asset?.model?.startsWith('minimax-h3'))
</script>

<template>
  <template v-if="line.shot.assets.length">
    <p class="panel-title mt">已生成片段 <span class="field-tip">点击选用并预览</span></p>
    <div class="asset-list">
      <div v-for="(asset, i) in line.shot.assets" :key="asset.id" class="asset-item">
        <div
          class="asset-thumb"
          :class="{ active: asset.id === line.shot.currentAssetId }"
          :title="`片段 v${i + 1} · ${asset.duration}s，点击选用并预览`"
          @click="emit('pick', asset, i)"
        >
          <video v-if="!asset.coverUrl" :src="asset.videoUrl" preload="metadata" muted />
          <img v-else :src="asset.coverUrl" alt="" />
          <span class="asset-play"><AppIcon name="play" :size="12" /></span>
          <span class="asset-duration">{{ asset.duration }}s</span>
          <span v-if="isH3Asset(asset)" class="asset-model-badge">H3</span>
          <ImageZoom
            :src="asset.originalCoverUrl || asset.coverUrl"
            :alt="`片段 v${i + 1} 原图预览`"
            :items="historyCoverImages"
            :index="
              historyCoverImages.findIndex(
                (item) => item.src === (asset.originalCoverUrl || asset.coverUrl),
              )
            "
          />
        </div>
        <div class="asset-meta">
          <span :title="asset.model">{{ assetModelLabel(asset.model) }}</span>
          <span>耗时 {{ formatElapsedSeconds(asset.generationElapsedSeconds) }}</span>
        </div>
        <div v-if="asset.generationJobId" class="asset-job">
          <span :title="asset.generationJobId">工单 {{ asset.generationJobId }}</span>
          <button
            type="button"
            class="copy-job-id"
            :aria-label="`复制工单ID ${asset.generationJobId}`"
            @click="copyJobId(asset.generationJobId)"
          >
            {{ copiedJobId === asset.generationJobId ? '已复制' : '复制' }}
          </button>
        </div>
        <div v-else class="asset-job unavailable"><span>工单 ID 暂无</span></div>
      </div>
    </div>
  </template>
</template>

<style scoped>
.panel-title {
  margin: 0 0 8px;
  font-size: 13px;
  font-weight: 700;
  color: var(--text);
}
.panel-title.mt {
  margin-top: 10px;
}
.field-tip {
  font-weight: 400;
  font-size: var(--font-sm);
  color: var(--text-secondary);
  margin-left: 6px;
}

/* 出演角色行 */
.asset-list {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
}
.asset-item {
  min-width: 0;
}
.asset-meta {
  display: flex;
  min-width: 0;
  justify-content: space-between;
  gap: 4px;
  margin-top: 4px;
  color: var(--text-secondary);
  font-size: 10px;
}
.asset-meta span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.asset-thumb {
  position: relative;
  width: 100%;
  aspect-ratio: 16 / 9;
  border-radius: var(--radius-sm);
  border: 2px solid transparent;
  overflow: hidden;
  cursor: pointer;
  transition: border-color 0.15s;
}
.asset-job {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 4px;
  margin-top: 4px;
  color: var(--text-secondary);
  font-size: 10px;
}
.asset-job span {
  min-width: 0;
  flex: 1;
  overflow: hidden;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.asset-job.unavailable {
  color: var(--text-secondary);
  opacity: 0.7;
}
.copy-job-id {
  flex: 0 0 auto;
  border: 0;
  background: transparent;
  color: var(--primary);
  padding: 2px;
  font-size: 10px;
  cursor: pointer;
}
.asset-thumb img,
.asset-thumb video {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}
.asset-duration {
  position: absolute;
  right: 3px;
  bottom: 3px;
  background: var(--palette-rgba-0-0-0-0-65);
  color: var(--palette-ffffff);
  font-size: 10px;
  padding: 1px 5px;
  border-radius: var(--radius-sm);
}
.asset-play {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--palette-ffffff);
  background: var(--palette-rgba-0-0-0-0-35);
  opacity: 0;
  transition: opacity 0.15s;
}
.asset-thumb:hover .asset-play {
  opacity: 1;
}
.asset-thumb:hover {
  border-color: var(--palette-rgba-255-90-44-0-4);
}
.asset-thumb.active {
  border-color: var(--primary);
}

/* 输入框 */
.asset-model-badge {
  position: absolute;
  left: 3px;
  top: 3px;
  padding: 2px 5px;
  border-radius: var(--radius-sm);
  background: var(--primary);
  color: var(--preview-text);
  font-size: var(--font-sm);
}
</style>
