<script setup lang="ts">
import { useProjectStore } from '../stores/project'
import { usePreviewMedia } from '../composables/usePreviewMedia'
import { usePreviewFullscreen } from '../composables/usePreviewFullscreen'
import ExportActions from './ExportActions.vue'
import PlayerTransport from './PlayerTransport.vue'
import ImageZoom from './ImageZoom.vue'

const store = useProjectStore()
const { currentVideoUrl, currentImage, syncVideo, onVideoEnded } = usePreviewMedia()
const {
  isFullscreen,
  fsControlsVisible,
  onControlsEnter,
  onControlsLeave,
  onControlsFocusOut,
  showFsControls,
  toggleFullscreen,
} = usePreviewFullscreen()
</script>

<template>
  <section class="panel player-panel">
    <header class="panel-header">
      <div class="title-group">
        <h2>播放器</h2>
        <span class="badge-success">已同步</span>
      </div>
    </header>

    <div ref="previewRef" class="preview">
      <video
        v-if="currentVideoUrl"
        ref="videoRef"
        :src="currentVideoUrl"
        class="preview-img"
        playsinline
        muted
        @loadeddata="syncVideo()"
        @ended="onVideoEnded"
      />
      <img v-else-if="currentImage" :src="currentImage" alt="视频预览" class="preview-img" />
      <p v-else class="preview-placeholder">生成视频后在此查看预览</p>
      <ImageZoom
        v-if="!currentVideoUrl && currentImage"
        :src="store.currentLine?.scene.originalImageUrl || currentImage"
        alt="当前场景原图"
      />
      <!-- MV 歌词字幕（非中文歌词附中文翻译） -->
      <div
        v-if="store.currentLine?.lyrics"
        class="preview-lyrics"
        :class="{ 'fs-lift': isFullscreen && fsControlsVisible }"
      >
        <p class="lyric-line">{{ store.currentLine.lyrics }}</p>
        <p v-if="store.translationOf(store.currentLine)" class="lyric-zh">
          {{ store.translationOf(store.currentLine) }}
        </p>
      </div>
      <!-- 全屏时的悬浮控制条 -->
      <div
        v-if="isFullscreen"
        class="fs-control-zone"
        tabindex="0"
        aria-label="显示播放控制栏"
        @pointerenter="onControlsEnter"
        @pointerleave="onControlsLeave"
        @focusin="showFsControls"
        @focusout="onControlsFocusOut"
        @pointerdown="showFsControls"
      >
        <PlayerTransport
          v-show="fsControlsVisible"
          is-fullscreen
          @toggle-fullscreen="toggleFullscreen"
        />
      </div>
      <audio ref="audioRef" />
    </div>

    <PlayerTransport @toggle-fullscreen="toggleFullscreen" />

    <footer class="player-footer">
      <label class="check-item">
        <input
          type="checkbox"
          :checked="store.playMode.single"
          @change="store.setPlayMode('single', ($event.target as HTMLInputElement).checked)"
        />
        <span class="check-text">
          <strong>单个视频</strong>
          <small>仅播放当前选中的视频</small>
        </span>
      </label>
      <label class="check-item">
        <input
          type="checkbox"
          :checked="store.playMode.loop"
          @change="store.setPlayMode('loop', ($event.target as HTMLInputElement).checked)"
        />
        <span class="check-text">
          <strong>循环播放</strong>
          <small>到达末尾后自动重新开始</small>
        </span>
      </label>
      <ExportActions />
    </footer>
  </section>
</template>

<style scoped>
.player-panel {
  display: flex;
  flex-direction: column;
  min-height: 0;
  overflow-y: auto;
}
.panel-header {
  margin-bottom: 12px;
}
.title-group {
  display: flex;
  align-items: center;
  gap: 10px;
}
.preview {
  flex: 1;
  min-height: 220px;
  background: var(--surface-dark);
  border-radius: var(--radius-sm);
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
  position: relative;
}
.preview-img {
  width: 100%;
  height: 100%;
  object-fit: contain;
}
.preview-placeholder {
  color: var(--text-regular);
  font-size: var(--font-md);
}
.preview-lyrics {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 8px;
  margin: 0;
  padding: 20px 16px 8px;
  text-align: center;
  color: var(--palette-ffffff);
  font-size: 15px;
  text-shadow: 0 1px 4px var(--palette-rgba-0-0-0-0-85);
  background: linear-gradient(transparent, var(--palette-rgba-0-0-0-0-45));
  pointer-events: none;
}
.preview-lyrics .lyric-line {
  margin: 0;
}
/* 非中文歌词的中文翻译 */
.preview-lyrics .lyric-zh {
  margin: 4px 0 0;
  font-size: 13px;
  opacity: 0.85;
}
/* 全屏时字幕上移，避免被底部悬浮控制条遮挡 */
.preview-lyrics.fs-lift {
  bottom: 76px;
}
/* 隐藏后保留底部感应区，鼠标返回或键盘聚焦即可重新显示。 */
.fs-control-zone {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  height: 100px;
  z-index: var(--z-local-raised);
}
.player-footer {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 24px;
  border-top: 1px solid var(--border);
  padding-top: 12px;
}
.check-item {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  cursor: pointer;
}
.check-item input {
  margin-top: 3px;
  accent-color: var(--primary);
  width: 16px;
  height: 16px;
}
.check-text {
  display: flex;
  flex-direction: column;
}
.check-text strong {
  font-size: var(--font-md);
  color: var(--text);
}
.check-text small {
  font-size: var(--font-sm);
  color: var(--text-secondary);
}
</style>
