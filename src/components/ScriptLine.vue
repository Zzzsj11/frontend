<script setup lang="ts">
import BaseSelect from './base/BaseSelect.vue'
import VideoGenerationStatus from './VideoGenerationStatus.vue'
import { computed } from 'vue'
import type { ScriptLine } from '../types'
import { DEFAULT_SHOT_OPTIONS, formatTime, useProjectStore } from '../stores/project'
import { VIDEO_DURATION_CHOICES } from '../mediaConstraints'
import { videoDurationChoices } from '../generationModels'
import AppIcon from './AppIcon.vue'
import CharacterPortrait from './CharacterPortrait.vue'
import { shotTypeLabel } from '../utils/shotLabel'
import StoryboardPromptStatus from './StoryboardPromptStatus.vue'
import StoryboardLineActions from './StoryboardLineActions.vue'
const props = defineProps<{
  line: ScriptLine
  index: number
}>()

const store = useProjectStore()
const selected = computed(() => store.selectedLineId === props.line.id)
/** 出演角色（可空/可多个） */
const humans = computed(() => store.lineHumans(props.line))
/** 缩略图：视频封面 > 场景底图 */
const cover = computed(() => store.coverOf(props.line))
/** 歌词非中文时的中文翻译 */
const translation = computed(() => store.translationOf(props.line))
const isGeneral = computed(
  () => props.line.source === 'general' || props.line.source === 'general_random',
)
const isCreative = computed(() => props.line.source === 'creative')
const durationChoices = computed(() => {
  const configured = videoDurationChoices(props.line.shotOptions?.videoModel)
  return configured.length ? configured : VIDEO_DURATION_CHOICES
})

/** 结构段（前奏/间奏/尾奏）徽章文案，歌词句不展示 */
const segmentBadge = computed(() => {
  const type = props.line.shotOptions?.segmentType
  return type && type !== 'lyric' ? props.line.shotOptions?.timelineLabel || '' : ''
})
/** ASS 时间轴起止时间（mm:ss–mm:ss） */
const timeRange = computed(() =>
  props.line.start != null && props.line.end != null
    ? `${formatTime(props.line.start)}–${formatTime(props.line.end)}`
    : '',
)

// 点击不同文字内容时，直接展开对应的编辑选项
const openShotDetail = () => store.openEditor(props.line.id, 'shot')
const openSceneDetail = () => store.openEditor(props.line.id, 'scene')

/** 场景图/视频生成失败摘要（缩略图角标与按钮的 hover 提示共用） */
const mediaError = computed(() => {
  const errors: string[] = []
  if (props.line.scene.status === 'failed')
    errors.push(`场景图生成失败：${props.line.scene.error || '未知原因'}`)
  if (props.line.shot.status === 'failed')
    errors.push(`视频生成失败：${props.line.shot.error || '未知原因'}`)
  return errors.join('\n')
})

/** 缩略图作为时间轴播放入口；编辑操作继续由提示词文字和右侧按钮承载。 */
const playThumbnailVideo = () => store.playLineFromStart(props.line.id)

/** 修改该行视频生成时长：写回 shotOptions 后，点击生成视频即按所选时长生成 */
const onDurationChange = (event: Event) => {
  const duration = Number((event.target as HTMLSelectElement).value)
  store.updateShotOptions(props.line.id, {
    ...(props.line.shotOptions ?? DEFAULT_SHOT_OPTIONS),
    duration,
  })
}
</script>

<template>
  <div class="script-line" :class="{ selected }" @click="store.selectLine(line.id)">
    <span class="drag-handle" title="拖拽排序">⠿</span>
    <span class="line-index">{{ index + 1 }}</span>

    <!-- 分镜缩略图 -->
    <div class="shot-thumb" title="选中对应时间轴片段并从头播放" @click.stop="playThumbnailVideo">
      <!-- 缩略图固定用封面图，不为每行挂载 video 元素 -->
      <img v-if="cover" :src="cover" alt="视频缩略图" />
      <span v-else class="thumb-placeholder"><AppIcon name="image" :size="18" /></span>
      <div
        v-if="line.shot.status === 'generating' || line.scene.status === 'generating'"
        class="thumb-loading"
      >
        <span class="spinner light" />
      </div>
      <span
        v-else-if="mediaError"
        class="thumb-failed"
        :title="`${mediaError}\n点击查看原因并重新生成`"
        ><AppIcon name="alert" :size="11"
      /></span>
    </div>

    <!-- 出演角色（叠放展示，空 = 空镜头） -->
    <div
      v-if="!isGeneral && humans.length"
      class="dh-chips"
      :title="`编辑人物 · 出演：${humans.map((h) => h.name).join(' / ')}`"
      @click.stop="store.openEditor(line.id, 'cast')"
    >
      <CharacterPortrait
        v-for="dh in humans"
        :key="dh.id"
        class="dh-chip"
        :src="dh.avatar"
        :alt="dh.name"
      />
    </div>

    <!-- 歌词 + 提示词摘要 -->
    <div class="line-info">
      <StoryboardPromptStatus :line="line" :index="index" />
      <div v-if="isGeneral || isCreative" class="general-meta">
        <span v-if="line.shotType !== 'random'" class="shot-type" :class="line.shotType">{{
          shotTypeLabel(line)
        }}</span>
        <span
          v-if="line.plannedDuration && line.generationStatus !== 'succeeded'"
          class="planned-duration"
          >预计 {{ line.plannedDuration }} 秒</span
        >
        <label v-if="line.generationStatus === 'succeeded'" class="duration-select" @click.stop>
          <span>时长</span>
          <BaseSelect
            :value="line.shotOptions?.duration ?? DEFAULT_SHOT_OPTIONS.duration"
            @change="onDurationChange"
          >
            <option v-for="d in durationChoices" :key="d" :value="d">{{ d }} 秒</option>
          </BaseSelect>
        </label>
      </div>
      <template v-else-if="!isCreative">
        <div v-if="segmentBadge || timeRange" class="ass-meta">
          <span v-if="segmentBadge" class="segment-tag">{{ segmentBadge }}</span>
          <span v-if="timeRange" class="time-range">{{ timeRange }}</span>
          <span v-if="line.plannedDuration" class="planned-duration"
            >预计 {{ line.plannedDuration }} 秒</span
          >
        </div>
        <p class="lyrics editable-text" @click.stop="openShotDetail">
          {{ line.lyrics || line.shotOptions?.timelineLabel || '（未填写歌词）' }}
        </p>
      </template>
      <p
        v-if="!isGeneral && translation"
        class="lyrics-zh editable-text"
        @click.stop="openShotDetail"
      >
        <span class="zh-tag">译</span>{{ translation }}
      </p>
      <template v-if="isCreative">
        <p class="scene-summary editable-text" @click.stop="openShotDetail">
          原始：{{ line.originalPrompt || '未保存原始提示词' }}
        </p>
        <p class="prompt editable-text" @click.stop="openShotDetail">
          优化：{{ line.optimizedPrompt || line.shotPrompt || '暂无优化提示词' }}
        </p>
      </template>
      <p v-else-if="isGeneral" class="scene-summary editable-text" @click.stop="openSceneDetail">
        {{ line.scenePrompt || '暂无场景提示词' }}
      </p>
      <p v-if="!isCreative" class="prompt editable-text" @click.stop="openShotDetail">
        {{ line.shotPrompt || line.scenePrompt || '暂无提示词，点击编辑场景与视频' }}
      </p>
      <VideoGenerationStatus
        v-if="line.shot.status === 'generating'"
        :phase="line.shot.generationPhase"
        :submitted-at="line.shot.generationSubmittedAt"
        :has-assets="line.shot.assets.length > 0"
      />
    </div>
    <StoryboardLineActions :line="line" :index="index" />
  </div>
</template>

<style scoped src="./ScriptLine.css"></style>
