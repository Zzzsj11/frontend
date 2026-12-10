<script setup lang="ts">
import { useProjectStore } from '../stores/project'
import { shotTypeLabel } from '../utils/shotLabel'
import type { StoryBible } from '../types'
defineProps<{ bible: StoryBible }>()
const store = useProjectStore()
const roleNames = (ids: string[] = []) =>
  ids.map((id) => store.digitalHumanOf(id)?.name || id).join('、')
const roleIdsOf = (shot: NonNullable<typeof store.activeStoryBible>['shots'][number]) =>
  shot.requiredCharacterIds || shot.preferredCharacterIds || []
const shotTypeOf = (shot: NonNullable<typeof store.activeStoryBible>['shots'][number]) =>
  shot.shotType || (roleIdsOf(shot).length ? 'character' : 'empty')
const locationOf = (id?: string) =>
  store.activeStoryBible?.locations?.find((item) => item.id === id)
const motifNames = (ids: string[] = []) =>
  ids
    .map((id) => store.activeStoryBible?.motifs?.find((item) => item.id === id)?.name || id)
    .join('、')
/** 字幕分镜的历史约束文案混入了内部字段名，展示时替换为中文 */
const POLICY_TERM_ZH: Record<string, string> = {
  requiredCharacterIds: '预分配角色',
  shotType: '镜头类型',
  locationId: '地点',
  characterAction: '人物动作',
}
const displayPolicy = (text: string) =>
  text.replace(
    /requiredCharacterIds|shotType|locationId|characterAction/g,
    (term) => POLICY_TERM_ZH[term] ?? term,
  )
</script>

<template>
  <p class="outline-sub">{{ bible.logline }}</p>
  <div class="policy">
    {{
      store.activeStoryboardType === 'general'
        ? bible.characterPolicy
        : displayPolicy(bible.characterPolicy)
    }}
  </div>
  <div v-if="store.failedOutlineSegments.length" class="failed-segments">
    <div v-for="seg in store.failedOutlineSegments" :key="seg.sceneIndex" class="failed-segment">
      <span class="failed-text" :title="seg.error"
        >场景{{ seg.sceneIndex + 1 }}「{{
          seg.locationName
        }}」大纲生成失败，该段镜头已保留占位</span
      >
      <button
        :disabled="!!store.segmentRetrying[seg.sceneIndex]"
        @click="store.retryOutlineSegment(seg.sceneIndex)"
      >
        {{ store.segmentRetrying[seg.sceneIndex] ? '正在重新生成…' : '重新生成该场景段' }}
      </button>
    </div>
  </div>
  <div class="outline-list">
    <article
      v-for="shot in bible.shots"
      :key="shot.index"
      class="outline-shot"
      :class="{ 'is-failed': shot.outlineStatus === 'failed' }"
    >
      <div class="shot-index">{{ String(shot.index + 1).padStart(2, '0') }}</div>
      <div class="shot-content">
        <div class="shot-head">
          <strong>{{ shot.stage }}</strong>
          <span :class="['shot-type', shotTypeOf(shot)]">{{
            shotTypeLabel({ ...shot, shotType: shotTypeOf(shot) })
          }}</span>
          <span v-if="shot.outlineStatus === 'failed'" class="failed-tag">大纲未生成</span>
          <span v-if="shot.generationDuration" class="duration-tag"
            >生成 {{ shot.generationDuration }} 秒</span
          >
        </div>
        <p v-if="shot.lyrics || shot.timelineLabel" class="lyrics">
          {{ shot.lyrics || `【${shot.timelineLabel}】` }}
        </p>
        <p class="intent">
          {{ shot.intent || [shot.outlineScene, shot.outlineShot].filter(Boolean).join('；') }}
        </p>
        <p class="roles">
          出场人物：{{
            shotTypeOf(shot) === 'character' ? roleNames(roleIdsOf(shot)) || '尚未分配' : '无人'
          }}
        </p>
        <div v-if="shot.locationId || shot.characterAction" class="shot-contract">
          <span v-if="shot.locationId"
            ><b>场景：</b>{{ locationOf(shot.locationId)?.name || shot.locationId
            }}{{ shot.locationChange ? ' · 切换地点' : ' · 延续地点' }}</span
          >
          <span v-if="shot.characterAction"><b>动作：</b>{{ shot.characterAction }}</span>
          <span v-if="shot.emotionalFocus"><b>情绪：</b>{{ shot.emotionalFocus }}</span>
          <span v-if="shot.cameraPurpose"><b>运镜：</b>{{ shot.cameraPurpose }}</span>
          <span v-if="shot.wardrobeGroupIndex !== undefined"
            ><b>视觉组：</b>{{ shot.wardrobeGroupIndex + 1 }}</span
          >
          <span v-if="shot.wardrobeIntent"><b>视觉意境：</b>{{ shot.wardrobeIntent }}</span>
          <span v-if="shot.motifIds?.length"><b>视觉母题：</b>{{ motifNames(shot.motifIds) }}</span>
          <span v-for="(outfit, humanId) in shot.wardrobeByCharacter" :key="humanId"
            ><b>{{ roleNames([humanId]) }}服装：</b>{{ outfit }}</span
          >
          <span v-if="shot.sourceDuration !== undefined"
            ><b>歌词显示：</b>{{ shot.sourceDuration }} 秒</span
          >
          <span v-if="shot.gapBefore"><b>前间隙：</b>{{ shot.gapBefore }} 秒</span>
          <span v-if="shot.gapAfter"
            ><b>后间隙：</b>{{ shot.gapAfter }} 秒 ·
            {{
              shot.gapAfterAllocation === 'current'
                ? '归入本镜'
                : shot.gapAfterAllocation === 'next'
                  ? '归入下镜'
                  : '不合并'
            }}</span
          >
          <span v-if="shot.materialDuration !== undefined"
            ><b>时长：</b>{{ shot.materialDuration }} 秒</span
          >
        </div>
      </div>
    </article>
  </div>
  <p v-if="store.outlineError" class="outline-error">{{ store.outlineError }}</p>
</template>

<style scoped src="./StoryboardOutlineShots.css"></style>
