<script setup lang="ts">
import { ref } from 'vue'
import { useProjectStore } from '../stores/project'
import AppIcon from './AppIcon.vue'
const assFile = defineModel<File | null>('assFile', { required: true })
const audioFile = defineModel<File | null>('audioFile', { required: true })
const songId = defineModel<string>('songId', { required: true })
const store = useProjectStore()
const assInputRef = ref<HTMLInputElement>()
const audioInputRef = ref<HTMLInputElement>()
// ---------- ass 文件 ----------
const pickAss = (files: FileList | null) => {
  const file = files?.[0]
  if (!file) return
  assFile.value = file
  store.magicError = null
  const codes = file.name.match(/(?<!\d)\d{5,}(?!\d)/g) ?? []
  songId.value = codes.length === 1 ? codes[0] : ''
}
const onAssChange = (e: Event) => {
  pickAss((e.target as HTMLInputElement).files)
  ;(e.target as HTMLInputElement).value = ''
}
const onAssDrop = (e: DragEvent) => pickAss(e.dataTransfer?.files ?? null)

const pickAudio = (files: FileList | null) => {
  const file = files?.[0]
  if (!file) return
  if (!file.name.toLowerCase().endsWith('.mp3')) {
    store.magicError = '审核音频仅支持 MP3 文件'
    return
  }
  audioFile.value = file
  store.magicError = null
}
const onAudioChange = (e: Event) => {
  pickAudio((e.target as HTMLInputElement).files)
  ;(e.target as HTMLInputElement).value = ''
}
</script>

<template>
  <div class="upload-col">
    <p class="field-label">上传 ass 字幕文件 <span class="required">*</span></p>
    <div
      class="dropzone"
      :class="{ filled: assFile }"
      @click="assInputRef?.click()"
      @dragover.prevent
      @drop.prevent="onAssDrop"
    >
      <template v-if="assFile">
        <span class="file-icon"><AppIcon name="file" :size="28" /></span>
        <span class="file-name">{{ assFile.name }}</span>
        <span class="file-tip">点击可重新选择</span>
      </template>
      <template v-else>
        <span class="file-icon"><AppIcon name="file" :size="28" /></span>
        <span class="drop-text">点击选择或拖入 .ass 文件</span>
        <span class="file-tip">解析歌词与时间轴生成视频脚本</span>
      </template>
    </div>
    <input ref="assInputRef" type="file" accept=".ass" hidden @change="onAssChange" />
  </div>

  <div class="upload-col">
    <p class="field-label">上传审核音频 <span class="optional">（可选，仅 MP3）</span></p>
    <div
      class="dropzone"
      :class="{ filled: audioFile }"
      @click="audioInputRef?.click()"
      @dragover.prevent
      @drop.prevent="pickAudio($event.dataTransfer?.files ?? null)"
    >
      <template v-if="audioFile">
        <span class="file-icon"><AppIcon name="volume-on" :size="28" /></span>
        <span class="file-name">{{ audioFile.name }}</span>
        <button class="file-remove" type="button" @click.stop="audioFile = null">移除</button>
      </template>
      <template v-else>
        <span class="file-icon"><AppIcon name="volume-on" :size="28" /></span>
        <span class="drop-text">点击选择或拖入 .mp3 文件</span>
        <span class="file-tip">作为视频质量审核的整首歌曲音轨</span>
      </template>
    </div>
    <input
      ref="audioInputRef"
      type="file"
      accept=".mp3,audio/mpeg"
      hidden
      @change="onAudioChange"
    />
  </div>
</template>

<style scoped>
.field-label {
  margin: 0 0 8px;
  font-size: 13px;
  font-weight: 700;
  color: var(--text);
}
.required {
  color: var(--primary);
}
.optional {
  color: var(--text-secondary);
  font-weight: 400;
}

/* 歌曲编号：单行弱化展示 */
.upload-col {
  display: flex;
  flex-direction: column;
  min-width: 0;
}
.dropzone {
  flex: 1;
  min-height: 170px;
  border: 1.5px dashed var(--border-dark);
  border-radius: var(--radius-md);
  background: var(--surface-muted);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 12px;
  text-align: center;
  cursor: pointer;
  transition:
    border-color 0.15s,
    background 0.15s;
}
.dropzone:hover {
  border-color: var(--primary);
  background: var(--primary-light);
}
.dropzone.filled {
  border-style: solid;
  border-color: var(--primary);
  background: var(--palette-ffffff);
}
.file-icon {
  display: inline-flex;
  color: var(--text-secondary);
}
.dropzone.filled .file-icon {
  color: var(--primary);
}
.drop-text {
  font-size: 13px;
  color: var(--text);
}
.file-name {
  font-size: 13px;
  font-weight: 600;
  color: var(--text);
  word-break: break-all;
}
.file-tip {
  font-size: var(--font-sm);
  color: var(--text-secondary);
}

/* 已有角色库多选 */
</style>
