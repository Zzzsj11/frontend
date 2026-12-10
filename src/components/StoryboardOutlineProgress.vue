<script setup lang="ts">
import { computed, ref, watch, onBeforeUnmount } from 'vue'
import { useProjectStore } from '../stores/project'
const store = useProjectStore()
/** 大纲生成等待：正向计时器 + 百分比估算（阶段进度与时间爬升取大，保证递增不停滞） */
const outlineElapsed = ref(0)
let outlineTimer = 0
watch(
  () => store.outlineLocked,
  (loading) => {
    window.clearInterval(outlineTimer)
    if (loading) {
      outlineElapsed.value = 0
      outlineTimer = window.setInterval(() => {
        outlineElapsed.value = Math.max(0, Date.now() - store.outlineStartedAt)
      }, 1000)
    }
  },
  { immediate: true },
)
onBeforeUnmount(() => window.clearInterval(outlineTimer))

/** 线上 V2 实测：通用约 24 秒，ASS 两阶段约 75 秒。 */
const isGeneralOutline = computed(() => store.activeStoryboardType === 'general')

const outlinePercent = computed(() => {
  const progress = store.outlineProgress
  // 时间爬升：按预估总时长估算，封顶 95%，无进度事件期间也保持缓慢递增
  const estimateSec = isGeneralOutline.value ? 30 : 90
  const timeBased = Math.min(95, (outlineElapsed.value / 1000 / estimateSec) * 100)
  let stageBased = 5
  if (progress?.phase === 'segments' && progress.segmentsTotal)
    stageBased = 15 + 75 * ((progress.segmentsDone ?? 0) / progress.segmentsTotal)
  else if (progress?.phase === 'shots' && progress.stagesTotal)
    stageBased = 10 + 80 * ((progress.stagesDone ?? 0) / progress.stagesTotal)
  else if (progress?.phase === 'planning' || progress?.phase === 'generating') stageBased = 10
  return Math.round(Math.max(timeBased, stageBased))
})

const outlineElapsedText = computed(() => {
  const totalSeconds = Math.floor(outlineElapsed.value / 1000)
  return `${Math.floor(totalSeconds / 60)}:${String(totalSeconds % 60).padStart(2, '0')}`
})

const outlineStageText = computed(() => {
  const progress = store.outlineProgress
  if (isGeneralOutline.value)
    return progress?.shotsTotal ? `共 ${progress.shotsTotal} 个镜头` : '整体规划中'
  if (progress?.phase === 'shots') return '全曲镜头大纲生成中（第 2/2 阶段）'
  if (progress?.phase === 'segments' && progress.segmentsTotal)
    return `分段大纲生成中 ${progress.segmentsDone ?? 0}/${progress.segmentsTotal}`
  return '大场景规划中（第 1/2 阶段）'
})
</script>

<template>
  <!-- ASS 两阶段流程：大纲阶段状态横幅 -->
  <div
    v-if="store.outlinePhase === 'pending' || store.outlinePhase === 'outlining'"
    class="outline-banner"
  >
    <template v-if="store.outlinePhase === 'outlining'">
      <span class="spinner" />
      <span class="banner-text">
        {{ isGeneralOutline ? '正在规划 MV 大纲' : '正在生成 MV 大纲' }}（{{
          outlineStageText
        }}），本轮约需 {{ isGeneralOutline ? '1' : '2' }} 分钟，请稍候 · 已等待
        <span class="outline-elapsed">{{ outlineElapsedText }}</span>
      </span>
      <div class="outline-progress-track">
        <div class="outline-progress-fill" :style="{ width: `${outlinePercent}%` }" />
      </div>
      <span class="outline-progress-value">{{ outlinePercent }}%</span>
    </template>
    <template v-else>{{
      isGeneralOutline ? '分镜清单已就绪，准备生成 MV 大纲' : '歌词时间轴拆分完成，准备生成大纲'
    }}</template>
  </div>
  <div v-else-if="store.outlinePhase === 'failed'" class="outline-banner error">
    <span class="banner-text"
      >MV 大纲生成失败{{
        store.outlineError ? `：${store.outlineError}` : ''
      }}，已拆分的分镜列表已保留</span
    >
    <button class="banner-btn" :disabled="store.outlineLocked" @click="store.regenerateOutline()">
      重新生成大纲
    </button>
  </div>
  <div v-if="store.failedOutlineSegments.length" class="outline-banner warning">
    <span class="banner-text"
      >{{ store.failedOutlineSegments.length }} 个场景段大纲未生成，其余段落不受影响：</span
    >
    <span
      v-for="seg in store.failedOutlineSegments"
      :key="seg.sceneIndex"
      class="segment-failure"
      :title="seg.error"
    >
      场景{{ seg.sceneIndex + 1 }}·{{ seg.locationName }}
      <button
        class="banner-btn"
        :disabled="!!store.segmentRetrying[seg.sceneIndex]"
        @click="store.retryOutlineSegment(seg.sceneIndex)"
      >
        {{ store.segmentRetrying[seg.sceneIndex] ? '生成中…' : '重新生成' }}
      </button>
    </span>
  </div>
</template>

<style scoped>
.outline-banner {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 12px;
  padding: 9px 12px;
  border-radius: var(--radius-sm);
  background: var(--palette-f2f7ff);
  border: 1px solid var(--palette-d4e3fb);
  color: var(--palette-35608f);
  font-size: var(--font-sm);
}
.outline-banner.error {
  background: var(--danger-light);
  border-color: var(--danger-border);
  color: var(--danger-active);
}
.outline-banner.warning {
  background: var(--warning-light);
  border-color: var(--warning-border);
  color: var(--palette-96621a);
}
.banner-text {
  min-width: 0;
  word-break: break-all;
}
.banner-btn {
  border: 1px solid currentColor;
  border-radius: var(--radius-sm);
  background: transparent;
  color: inherit;
  padding: 2px 9px;
  font-size: var(--font-sm);
  cursor: pointer;
}
.banner-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.outline-progress-track {
  flex-basis: 100%;
  height: 6px;
  border-radius: 3px;
  background: var(--palette-dbe7f8);
  overflow: hidden;
}
.outline-progress-fill {
  height: 100%;
  border-radius: 3px;
  background: var(--primary);
  transition: width 0.6s ease;
}
.outline-progress-value,
.outline-elapsed {
  font-variant-numeric: tabular-nums;
}
.segment-failure {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
</style>
