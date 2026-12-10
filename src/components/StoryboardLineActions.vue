<script setup lang="ts">
import ManualReviewNotice from './ManualReviewNotice.vue'
import { computed } from 'vue'
import type { ScriptLine } from '../types'
import { useProjectStore } from '../stores/project'
import AppIcon from './AppIcon.vue'
import BaseIconButton from './base/BaseIconButton.vue'
import { confirmDialog } from '../composables/useConfirmDialog'
const props = defineProps<{
  line: ScriptLine
  index: number
}>()

const store = useProjectStore()
/** 当前可播放视频地址（仅供行内下载按钮；缩略图用封面图，不挂 video 元素，避免媒体元素风暴） */
const video = computed(() => store.videoOf(props.line))
// 生成 / 重新生成分镜视频片段：已有片段时二次确认，避免误触
const onGenerateShot = async () => {
  if (
    props.line.shot.status === 'done' &&
    !(await confirmDialog({
      title: '重新生成视频',
      message: '确定重新生成该视频片段？将新增一个视频版本。',
      confirmText: '重新生成',
    }))
  )
    return
  store.generateShotFor(props.line.id)
}
</script>

<template>
  <ManualReviewNotice
    v-if="line.shot.generationPhase === 'manual_review'"
    :job-id="line.shot.generationJobId"
    :line-number="index + 1"
  />
  <div class="line-actions" @click.stop>
    <!-- 生成分镜视频片段 -->
    <BaseIconButton
      v-if="line.shot.generationPhase !== 'manual_review'"
      name="movie"
      :size="15"
      :class="{ 'gen-failed': line.shot.status === 'failed' }"
      :active="line.shot.status === 'done'"
      :loading="line.shot.status === 'generating'"
      :title="
        line.shot.status === 'failed'
          ? `视频生成失败：${line.shot.error || '未知原因'}，点击重新生成`
          : line.shot.status === 'done'
            ? '重新生成视频片段'
            : '生成视频片段（场景 × 视频提示词 × 角色）'
      "
      @click="onGenerateShot"
    />
    <!-- 下载视频 -->
    <a
      v-if="line.shot.status === 'done' && video"
      class="base-icon-btn download-btn"
      :href="video"
      download
      title="下载视频"
      :aria-label="'下载视频'"
    >
      <AppIcon name="download" :size="15" />
    </a>
    <!-- 删除（仅手动添加的分镜可删，脚本生成的分镜不显示） -->
    <BaseIconButton
      v-if="line.manual"
      name="trash"
      :size="15"
      danger
      title="删除"
      @click="store.removeLine(line.id)"
    />
  </div>
</template>

<style scoped>
.line-actions .gen-failed {
  border-color: var(--danger);
  color: var(--danger);
}
.line-actions {
  display: flex;
  gap: 6px;
  flex-shrink: 0;
}
.download-btn {
  display: inline-flex;
  width: 32px;
  height: 32px;
  align-items: center;
  justify-content: center;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--surface);
  color: var(--primary);
  cursor: pointer;
  text-decoration: none;
  transition:
    color 0.15s,
    border-color 0.15s,
    background 0.15s,
    transform 0.15s;
}
.download-btn:hover {
  border-color: var(--primary);
  background: var(--primary-light);
  transform: translateY(-2px) scale(1.05);
}
</style>
