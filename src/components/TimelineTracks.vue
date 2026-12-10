<script setup lang="ts">
import { computed } from 'vue'
import { useProjectStore } from '../stores/project'
import AppIcon from './AppIcon.vue'

const props = defineProps<{ pxPerSec: number }>()
const store = useProjectStore()

const onClipClick = (lineId: string, e: MouseEvent) => {
  e.stopPropagation()
  store.selectLine(lineId)
  // 点选片段卡片同时把游标对齐到片段起点（selectLine 仅在单镜模式下才 seek，这里无条件对齐）
  const clip = store.timelineClips.find((c) => c.lineId === lineId)
  if (clip) store.seek(clip.start)
}

const clips = computed(() => {
  const lines = new Map(store.lines.map((line) => [line.id, line]))
  return store.timelineClips.map((clip) => {
    const line = lines.get(clip.lineId)
    return {
      ...clip,
      cover: line && store.coverOf(line),
      review: line?.shot.generationPhase === 'manual_review',
    }
  })
})
const onAudioTrackDown = (event: MouseEvent) => {
  event.stopPropagation()
  const originX = event.clientX
  const originOffset = store.audioOffsetSeconds
  store.scrubbing = true
  const onMove = (move: MouseEvent) => {
    store.setAudioOffset(originOffset + (move.clientX - originX) / props.pxPerSec)
  }
  const onUp = () => {
    store.scrubbing = false
    void store.persistAudioTrackConfig()
    window.removeEventListener('mousemove', onMove)
    window.removeEventListener('mouseup', onUp)
  }
  window.addEventListener('mousemove', onMove)
  window.addEventListener('mouseup', onUp)
}
</script>
<template>
  <!-- 分镜轨道 -->
  <div class="track">
    <div
      v-for="clip in clips"
      :key="'shot-' + clip.lineId"
      class="clip shot-clip"
      :class="{ selected: clip.lineId === store.selectedLineId }"
      :style="{
        left: clip.start * pxPerSec + 'px',
        width: clip.duration * pxPerSec - 4 + 'px',
      }"
      @mousedown.stop
      @click="onClipClick(clip.lineId, $event)"
    >
      <!-- 片段缩略图固定用封面图，避免每个 clip 挂载 video 元素（媒体元素风暴） -->
      <img v-if="clip.cover" :src="clip.cover" class="clip-thumb" alt="" />
      <span v-else class="clip-icon"><AppIcon name="image" :size="16" /></span>
      <span v-if="clip.review" title="待人工核对，不能重新生成，请联系开发人员">待核对</span>
      <span class="clip-index">{{ String(clip.index + 1).padStart(2, '0') }}</span>
    </div>
  </div>

  <div v-if="store.audioTrackVisible && store.projectAudio" class="track audio-track">
    <div
      class="clip audio-clip"
      :style="{
        left: store.audioOffsetSeconds * pxPerSec + 'px',
        width: store.projectAudio.duration * pxPerSec + 'px',
      }"
      :title="`${store.projectAudio.filename} · 偏移 ${store.audioOffsetSeconds >= 0 ? '+' : ''}${store.audioOffsetSeconds.toFixed(1)} 秒`"
      @mousedown="onAudioTrackDown"
    >
      <AppIcon name="volume-on" :size="14" />
      <span>{{ store.projectAudio.filename }}</span>
      <strong
        >{{ store.audioOffsetSeconds >= 0 ? '+' : ''
        }}{{ store.audioOffsetSeconds.toFixed(1) }}s</strong
      >
    </div>
  </div>
</template>
<style scoped>
.track {
  position: relative;
  height: var(--timeline-row-height);
}
.clip {
  position: absolute;
  top: 0;
  height: 100%;
  border: 1px solid var(--border-dark);
  border-radius: var(--radius-sm);
  background: var(--surface-muted);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 2px;
  overflow: hidden;
  cursor: pointer;
  transition:
    border-color 0.15s,
    box-shadow 0.15s;
}
.clip.selected {
  border-color: var(--primary);
  box-shadow: 0 0 0 1px var(--primary);
}
.clip-thumb {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  object-fit: cover;
  opacity: 0.85;
}
.clip-icon {
  display: inline-flex;
  color: var(--text-secondary);
  z-index: var(--z-local);
}
.clip-index {
  font-size: 11px;
  color: var(--text-secondary);
  z-index: var(--z-local);
}
.shot-clip .clip-thumb + .clip-index,
.shot-clip .clip-thumb ~ .clip-index {
  color: var(--palette-ffffff);
  text-shadow: 0 1px 2px var(--palette-rgba-0-0-0-0-6);
}
.audio-clip {
  flex-direction: row;
  justify-content: flex-start;
  padding: 0 12px;
  background: linear-gradient(90deg, var(--palette-dff3eb), var(--palette-c5e8da));
  border-color: var(--palette-63a989);
  color: var(--palette-28634f);
  cursor: grab;
  white-space: nowrap;
}
.audio-clip:active {
  cursor: grabbing;
}
.audio-clip strong {
  margin-left: auto;
}
</style>
