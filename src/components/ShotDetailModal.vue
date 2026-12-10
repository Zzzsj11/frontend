<script setup lang="ts">
import { updateStoryboardLine } from '../api/domain'
import ManualReviewNotice from './ManualReviewNotice.vue'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { DEFAULT_SHOT_OPTIONS, useProjectStore } from '../stores/project'
import { useShotEditorPreview } from '../composables/useShotEditorPreview'
import type { ShotGenOptions } from '../types'
import AppIcon from './AppIcon.vue'
import BaseModal from './base/BaseModal.vue'
import ShotMediaCards from './ShotMediaCards.vue'
import { confirmDialog } from '../composables/useConfirmDialog'
import { normalizeShotOptions } from '../mediaConstraints'
import { loadGenerationModels } from '../generationModels'
import { shotTypeLabel } from '../utils/shotLabel'
import ShotPromptEditor from './ShotPromptEditor.vue'
import ShotAssetHistory from './ShotAssetHistory.vue'
import ShotCastEditor from './ShotCastEditor.vue'
import ShotPreviewDialog from './ShotPreviewDialog.vue'

const store = useProjectStore()
void loadGenerationModels()

// 弹窗内的编辑草稿，保存时才写回 store
const lyricsDraft = ref('')
const originalPromptDraft = ref('')
const scenePromptDraft = ref('')
const shotPromptDraft = ref('')
// 当前展开的调整面板：默认全部折叠，只展示人物 / 分镜 / 场景三个预览
type TabKey = 'cast' | 'shot' | 'scene'
const activeTab = ref<TabKey | null>(null)

// 分镜视频生成参数草稿（清晰度 / 时长 / 画幅 / 模型），重新生成分镜时生效
const optionsDraft = ref<ShotGenOptions>({ ...DEFAULT_SHOT_OPTIONS })
const clockNow = ref(Date.now())
const clockTimer = window.setInterval(() => {
  clockNow.value = Date.now()
}, 1000)
onBeforeUnmount(() => {
  window.clearInterval(clockTimer)
})
const shotWaitingSeconds = computed(() => {
  const submittedAt = store.editingLine?.shot.generationSubmittedAt
  if (!submittedAt) return 0
  const submittedMs = Date.parse(submittedAt)
  return Number.isFinite(submittedMs)
    ? Math.max(0, Math.floor((clockNow.value - submittedMs) / 1000))
    : 0
})

// 歌词非中文（不含汉字）且存在译文时，在歌词下方展示中文翻译
const lyricsTranslation = computed(() => {
  const zh = store.editingLine?.lyricsZh?.trim()
  if (!zh || !lyricsDraft.value || /[\u4e00-\u9fff]/.test(lyricsDraft.value)) return undefined
  return zh
})
const isGeneral = computed(() => store.editingLine?.source === 'general')
const isCreative = computed(() => store.editingLine?.source === 'creative')
const nonLyricSegmentLabel = computed(() => {
  const labels: Partial<Record<NonNullable<ShotGenOptions['segmentType']>, string>> = {
    intro: '前奏',
    interlude: '间奏',
    outro: '尾奏',
  }
  const segmentType = store.editingLine?.shotOptions?.segmentType
  return segmentType ? labels[segmentType] : undefined
})

// 人物预览：当前分镜出演角色（空 = 空镜头）
const castOfLine = computed(() => {
  const line = store.editingLine
  return line ? store.lineHumans(line) : []
})
// 与视频请求的 characterUrls 判定保持一致：通用分镜只有实际解析出人物素材时才展示人物板块。
const showsCast = computed(() => !isGeneral.value || castOfLine.value.length > 0)

const {
  shotVideo,
  shotCover,
  shotAssetTotal,
  previewAsset,
  previewIndex,
  pickAsset,
  closePreview,
  previewCurrentAsset,
} = useShotEditorPreview()
const onShotPreviewClick = () => {
  if (!previewCurrentAsset()) activeTab.value = 'shot'
}
watch(
  () => [store.editingLineId, store.editingTab] as const,
  () => {
    const line = store.editingLine
    lyricsDraft.value = line?.lyrics ?? ''
    originalPromptDraft.value = line?.originalPrompt ?? ''
    scenePromptDraft.value = line?.scenePrompt ?? ''
    shotPromptDraft.value = line?.shotPrompt ?? ''
    optionsDraft.value = normalizeShotOptions(line?.shotOptions ?? DEFAULT_SHOT_OPTIONS)
    activeTab.value = !showsCast.value && store.editingTab === 'cast' ? 'shot' : store.editingTab
    previewAsset.value = null
    // 脚本载入只带当前选用资产（P2 响应裁剪），打开弹窗时懒加载完整历史版本
    if (line) void store.ensureShotHistory(line.id)
  },
  { immediate: true },
)

const regenScene = async () => {
  const line = store.editingLine
  if (!line) return
  if (
    line.scene.imageUrl &&
    !(await confirmDialog({
      title: '重新生成场景',
      message: '确定重新生成场景？当前场景图将被覆盖。',
      confirmText: '重新生成',
    }))
  )
    return
  store.generateSceneFor(line.id, scenePromptDraft.value, { ...optionsDraft.value })
}

/** 生成 / 重新生成分镜视频片段（场景 × 分镜提示词 × 出演角色 × 生成参数）；已有片段时二次确认 */
const regenShot = async () => {
  const line = store.editingLine
  if (!line) return
  if (
    line.shot.assets.length &&
    !(await confirmDialog({
      title: '重新生成视频',
      message: '确定重新生成视频片段？将新增一个视频版本。',
      confirmText: '重新生成',
    }))
  )
    return
  // 重新生成前先持久化当前编辑中的场景提示词
  if (line.source === 'creative')
    store.updateCreativePrompts(line.id, originalPromptDraft.value, shotPromptDraft.value)
  store.updateScenePrompt(line.id, scenePromptDraft.value)
  store.generateShotFor(line.id, shotPromptDraft.value, { ...optionsDraft.value })
}

const saving = ref(false)
const save = async () => {
  const line = store.editingLine
  if (!line || saving.value) return
  const draft = {
    lyrics: lyricsDraft.value,
    scene_prompt: scenePromptDraft.value,
    shot_prompt: shotPromptDraft.value,
    shot_options: normalizeShotOptions(optionsDraft.value),
    ...(line.source === 'creative'
      ? { original_prompt: originalPromptDraft.value, optimized_prompt: shotPromptDraft.value }
      : {}),
  }
  saving.value = true
  try {
    const saved = await updateStoryboardLine(line.id, draft)
    if (store.editingLine?.id !== line.id) return
    Object.assign(store.editingLine, {
      lyrics: draft.lyrics,
      scenePrompt: draft.scene_prompt,
      shotPrompt: draft.shot_prompt,
      shotOptions: draft.shot_options,
      ...(line.source === 'creative'
        ? { originalPrompt: draft.original_prompt, optimizedPrompt: draft.optimized_prompt }
        : {}),
      ...(saved.generationStatus === 'succeeded'
        ? {
            generationStatus: 'succeeded',
            generationError: undefined,
            generationErrorSummary: undefined,
            generationFailedAt: undefined,
          }
        : {}),
    })
    store.closeEditor()
  } catch {
    // The API reports the error and the editor retains the draft.
  } finally {
    saving.value = false
  }
}

const cancel = () => store.closeEditor()
</script>

<template>
  <BaseModal
    :open="!!store.editingLine"
    :loading="saving"
    width="620px"
    max-height="90vh"
    mask-variant="emphasized"
    aria-label="编辑视频内容"
    @close="cancel"
  >
    <template #title>编辑视频内容</template>
    <template v-if="store.editingLine">
      <div class="modal-body">
        <p class="body-tip">
          {{ showsCast ? '选择人物、视频或场景，调整对应内容' : '选择视频或场景，调整对应内容' }}
        </p>

        <ShotMediaCards
          :line="store.editingLine"
          :humans="castOfLine"
          :shows-cast="showsCast"
          :active-tab="activeTab"
          :cover="shotCover"
          :video="shotVideo"
          :versions="shotAssetTotal"
          @edit="activeTab = $event"
          @video="onShotPreviewClick"
        />

        <ShotCastEditor v-if="showsCast && activeTab === 'cast'" :line="store.editingLine" />
        <!-- 分镜调整面板 -->
        <div v-if="activeTab === 'shot'" class="tab-panel">
          <template v-if="isCreative">
            <p class="panel-title">用户原始提示词</p>
            <textarea v-model="originalPromptDraft" class="prompt-input" rows="4" />
          </template>
          <template v-else-if="!isGeneral">
            <p class="panel-title">歌词（{{ nonLyricSegmentLabel || '当前视频' }}）</p>
            <input
              v-model="lyricsDraft"
              class="lyrics-input"
              :disabled="!!nonLyricSegmentLabel"
              :placeholder="
                nonLyricSegmentLabel
                  ? `${nonLyricSegmentLabel}段无歌词，不支持修改`
                  : '输入这段视频对应的歌词…'
              "
            />
            <p v-if="lyricsTranslation" class="lyrics-zh-hint">中文翻译：{{ lyricsTranslation }}</p>
          </template>
          <p v-else class="general-shot-tip">
            {{ shotTypeLabel(store.editingLine) }}
            · 规划时长 {{ store.editingLine.plannedDuration ?? 0 }} 秒
          </p>

          <ShotAssetHistory :line="store.editingLine" @pick="pickAsset" />
          <p class="panel-title mt">{{ isCreative ? '优化后的提示词' : '视频提示词' }}</p>
          <ShotPromptEditor
            v-model="shotPromptDraft"
            v-model:options="optionsDraft"
            mode="shot"
            :line="store.editingLine"
            :waiting-seconds="shotWaitingSeconds"
            @generate="regenShot"
          />
        </div>
        <div v-if="activeTab === 'scene'" class="tab-panel">
          <p class="panel-title">场景提示词</p>
          <ShotPromptEditor
            v-model="scenePromptDraft"
            v-model:options="optionsDraft"
            mode="scene"
            :line="store.editingLine"
            @generate="regenScene"
          />
        </div>
      </div>
    </template>
    <template v-if="store.editingLine" #footer>
      <ManualReviewNotice
        v-if="store.editingLine.shot.generationPhase === 'manual_review'"
        :job-id="store.editingLine.shot.generationJobId"
        :line-number="store.lines.findIndex((l) => l.id === store.editingLine?.id) + 1"
      />
      <button class="btn-cancel" :disabled="saving" @click="cancel">取消</button>
      <button class="btn-primary" :disabled="saving" @click="save">
        <AppIcon name="check" :size="14" />
        保存
      </button>
    </template>
  </BaseModal>
  <ShotPreviewDialog
    :preview-asset="previewAsset"
    :preview-index="previewIndex"
    :lyrics-draft="lyricsDraft"
    :lyrics-translation="lyricsTranslation"
    @close="closePreview"
  />
</template>

<style scoped src="./ShotDetailModal.css"></style>
