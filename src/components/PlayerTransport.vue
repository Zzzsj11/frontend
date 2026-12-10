<script setup lang="ts">
import { computed, onBeforeUnmount } from 'vue'
import { formatTime, useProjectStore } from '../stores/project'
import AppIcon from './AppIcon.vue'
defineProps<{ isFullscreen?: boolean }>()
defineEmits<{ 'toggle-fullscreen': [] }>()
const store = useProjectStore()
const progressPercent = computed(() =>
  store.totalDuration > 0 ? (store.currentTime / store.totalDuration) * 100 : 0,
)

// 进度条 seek（点击 + 拖动，普通 / 全屏两条进度条共用，按触发元素自身定位）
const seekByEvent = (e: MouseEvent, el: HTMLElement) => {
  if (store.totalDuration <= 0) return
  const rect = el.getBoundingClientRect()
  const ratio = Math.min(Math.max((e.clientX - rect.left) / rect.width, 0), 1)
  store.seek(ratio * store.totalDuration)
}
let releaseDrag: (() => void) | undefined
onBeforeUnmount(() => releaseDrag?.())
const onProgressDown = (e: MouseEvent) => {
  releaseDrag?.()
  const el = e.currentTarget as HTMLElement
  store.scrubbing = true
  seekByEvent(e, el)
  const onMove = (ev: MouseEvent) => seekByEvent(ev, el)
  const onUp = (ev: MouseEvent) => {
    seekByEvent(ev, el) // 松手位置精确对齐一次
    releaseDrag?.()
  }
  releaseDrag = () => {
    releaseDrag = undefined
    store.scrubbing = false
    window.removeEventListener('mousemove', onMove)
    window.removeEventListener('mouseup', onUp)
  }
  window.addEventListener('mousemove', onMove)
  window.addEventListener('mouseup', onUp)
}
</script>
<template>
  <div :class="isFullscreen ? 'fs-controls' : 'controls'">
    <button
      :class="isFullscreen ? 'fs-btn' : 'play-btn'"
      :title="store.isPlaying ? '暂停' : '播放'"
      @click="store.togglePlay()"
    >
      <AppIcon :name="store.isPlaying ? 'pause' : 'play'" :size="20" />
    </button>
    <span :class="isFullscreen ? 'fs-time' : 'time-label'"
      >{{ formatTime(store.currentTime) }} / {{ formatTime(store.totalDuration) }}</span
    >
    <div class="progress-bar" :class="{ 'fs-progress': isFullscreen }" @mousedown="onProgressDown">
      <div class="progress-fill" :style="{ width: progressPercent + '%' }" />
      <div class="progress-thumb" :style="{ left: progressPercent + '%' }" />
    </div>
    <button
      :class="isFullscreen ? 'fs-btn' : 'ctrl-icon'"
      :title="store.muted ? '取消静音' : '静音'"
      @click="store.muted = !store.muted"
    >
      <AppIcon :name="store.muted ? 'volume-off' : 'volume-on'" :size="17" />
    </button>
    <button
      :class="isFullscreen ? 'fs-btn' : 'ctrl-icon'"
      :title="isFullscreen ? '退出全屏' : '全屏'"
      @click="$emit('toggle-fullscreen')"
    >
      <AppIcon :name="isFullscreen ? 'fullscreen-exit' : 'fullscreen'" :size="17" />
    </button>
  </div>
</template>

<style scoped>
/* 全屏悬浮控制条 */
.fs-controls {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 24px 20px 16px;
  background: linear-gradient(transparent, var(--palette-rgba-0-0-0-0-7));
  z-index: var(--z-local-raised);
}
.fs-btn {
  border: none;
  background: transparent;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  color: var(--palette-ffffff);
  padding: 4px;
}
.fs-btn:hover {
  color: var(--primary);
}
.fs-time {
  font-size: 13px;
  color: var(--palette-ffffff);
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}
.fs-progress {
  background: var(--palette-rgba-255-255-255-0-3);
}
.controls {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 14px 2px 12px;
}
.play-btn {
  width: 36px;
  height: 36px;
  border: none;
  background: transparent;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  color: var(--text);
}
.play-btn:hover {
  color: var(--primary);
}
.time-label {
  font-size: 13px;
  color: var(--text-secondary);
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}
.progress-bar {
  flex: 1;
  height: 4px;
  background: var(--palette-e5e5e5);
  border-radius: var(--radius-xs);
  position: relative;
  cursor: pointer;
}
.progress-fill {
  height: 100%;
  background: var(--primary);
  border-radius: var(--radius-xs);
}
.progress-thumb {
  position: absolute;
  top: 50%;
  width: 12px;
  height: 12px;
  border-radius: 50%;
  background: var(--primary);
  transform: translate(-50%, -50%);
}
.ctrl-icon {
  border: none;
  background: transparent;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  color: var(--text-secondary);
}
.ctrl-icon:hover {
  color: var(--text);
}
</style>
