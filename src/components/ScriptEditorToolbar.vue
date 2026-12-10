<script setup lang="ts">
import { computed, ref } from 'vue'
import { needsBatchVideo, videoProgress } from '../utils/videoProgress'
import { DEFAULT_SHOT_OPTIONS, useProjectStore } from '../stores/project'
import TaskVideoModelPicker from './TaskVideoModelPicker.vue'
import AppIcon from './AppIcon.vue'
import { useAuthStore } from '../stores/auth'
import { confirmDialog } from '../composables/useConfirmDialog'
import { normalizeShotOptions } from '../mediaConstraints'
import {
  assertGenerationModelAvailable,
  loadGenerationModels,
  VIDEO_MODEL_OPTIONS,
  videoModelCapabilities,
} from '../generationModels'
import { estimateVideoBatchCost, estimateVideoBatchCostByProvider } from '../utils/videoBatchCost'
const emit = defineEmits<{ focusFailed: [] }>()
const store = useProjectStore()
const auth = useAuthStore()
const checkingBatchCost = ref(false)
/** 逐句提示词生成进度（ASS/通用统一） */
const storyboardPercent = computed(() => {
  const { completed, total } = store.storyboardProgress
  return total ? Math.round((completed / total) * 100) : 0
})

/** 可批量生成视频的分镜数：提示词就绪且视频「未生成/失败」（生成中的不计） */
const batchGeneratableLines = computed(() =>
  store.lines.filter((line) => needsBatchVideo(line) && line.shot.status !== 'generating'),
)
const reviewCount = computed(
  () => store.lines.filter((line) => line.shot.generationPhase === 'manual_review').length,
)
const batchGeneratableCount = computed(() => batchGeneratableLines.value.length)

const confirmBatchGenerate = async () => {
  if (!batchGeneratableCount.value || checkingBatchCost.value || store.batchShooting) return
  checkingBatchCost.value = true
  try {
    await loadGenerationModels(true, { required: true })
    const items = batchGeneratableLines.value.map((line) => {
      const options = normalizeShotOptions(line.shotOptions ?? DEFAULT_SHOT_OPTIONS)
      assertGenerationModelAvailable(options.videoModel, 'video')
      return { duration: options.duration, model: options.videoModel }
    })
    const { totalSeconds, estimatedCost } = estimateVideoBatchCost(items)
    const providerEstimates = estimateVideoBatchCostByProvider(items)
    const modelCodes = [...new Set(items.map((item) => item.model).filter(Boolean))]
    const modelText = modelCodes
      .map(
        (code) =>
          VIDEO_MODEL_OPTIONS.find((option) => option.value === code)?.label || code || 'SD2.0',
      )
      .join('、')
    const balance = Object.keys(providerEstimates).length ? await auth.loadBalance() : null
    const balanceLines: string[] = []
    let sufficient = true
    let balanceUnavailable = false
    for (const [provider, estimate] of Object.entries(providerEstimates)) {
      const providerBalance = balance!.providers?.[provider as 'yinghe'] ?? balance!
      const rawRemaining = providerBalance.key?.remaining
      const remaining =
        providerBalance.available && Number.isFinite(rawRemaining) ? Number(rawRemaining) : null
      const unlimited = Boolean(
        provider === 'yinghe' &&
        providerBalance.available &&
        providerBalance.key &&
        providerBalance.key.quotaAmt === null,
      )
      const label = '英和'
      const balanceError = providerBalance.keyError || providerBalance.message
      const unavailableReason = remaining == null && balanceError ? `（${balanceError}）` : ''
      balanceLines.push(
        `${label}预计 ¥${Number(estimate).toFixed(2)}，余额 ${unlimited ? '不限额' : remaining == null ? `暂时无法获取${unavailableReason}` : `¥${remaining.toFixed(2)}${providerBalance.key?.stale ? '（缓存）' : ''}`}`,
      )
      if (!unlimited && remaining == null) balanceUnavailable = true
      else if (!unlimited && remaining !== null && remaining + 1e-9 < Number(estimate))
        sufficient = false
    }
    const conclusion = !balance
      ? '【本次所选模型无需余额检查，可以开始批量生成任务】'
      : balanceUnavailable
        ? '【余额查询失败，请稍后重试；本次不会提交视频任务】'
        : sufficient
          ? '【余额充足，可以开始批量生成任务】'
          : '【余额不足，请联系负责人进行充值】'
    const platformPoints = items.every(
      (item) => videoModelCapabilities(item.model).billing?.billingMode === 'platform_points',
    )
    const message = platformPoints
      ? `本次将生成总计：${items.length} 条，共：${totalSeconds} 秒，${modelText || '视频模型'} 视频。将按平台积分计费，实际扣减以各模型任务最终结算为准。`
      : `本次将生成总计：${items.length} 条，共：${totalSeconds} 秒，${modelText || '视频模型'} 视频，预计总费用为：${estimatedCost.toFixed(2)} 元。\n${balanceLines.join('\n')}\n\n${conclusion}`
    const confirmed = await confirmDialog({
      title: balanceUnavailable
        ? '余额查询失败'
        : sufficient
          ? '确认批量生成视频'
          : '子账号余额不足',
      message,
      confirmText: sufficient && !balanceUnavailable ? '确定生成' : '知道了',
      cancelText: sufficient && !balanceUnavailable ? '取消' : '稍后处理',
      danger: !sufficient || balanceUnavailable,
    })
    if (sufficient && !balanceUnavailable && confirmed) void store.generateAllShots()
  } catch (error) {
    await confirmDialog({
      title: '费用预估失败',
      message: error instanceof Error ? error.message : '余额暂时无法查询，请稍后重试',
      confirmText: '知道了',
      cancelText: '关闭',
      danger: true,
    })
  } finally {
    checkingBatchCost.value = false
  }
}
</script>

<template>
  <header class="panel-header">
    <div class="title-group">
      <h2>视频编辑器</h2>
      <span v-if="store.storyboardProgress.total" class="generation-progress">
        <span class="generation-progress-track">
          <span class="generation-progress-fill" :style="{ width: `${storyboardPercent}%` }" />
        </span>
        分镜已就绪 {{ store.storyboardProgress.completed }}/{{ store.storyboardProgress.total }} ·
        视频已完成 {{ videoProgress(store.lines).completed }}/{{ store.lines.length }}
        <template v-if="store.storyboardProgress.failed">
          <button class="retry-all" title="跳转到下一条失败分镜" @click="emit('focusFailed')">
            {{ store.storyboardProgress.failed }} 条失败
          </button>
          <button class="retry-all" @click="store.retryFailedStoryboardLines()">重试全部</button>
        </template>
      </span>
    </div>
    <div class="header-actions">
      <div class="action-row">
        <TaskVideoModelPicker :disabled="checkingBatchCost" />
        <button
          class="btn-outline"
          :disabled="
            !batchGeneratableCount ||
            store.batchShooting ||
            store.taskVideoModelEditing ||
            store.songSwitching ||
            checkingBatchCost
          "
          title="批量生成全部「提示词就绪但视频未生成/失败」分镜的视频片段，按所选模型并发上限自动排队"
          @click="confirmBatchGenerate"
        >
          <span v-if="store.batchShooting || checkingBatchCost" class="spinner" />
          <AppIcon v-else name="sparkles" :size="15" />
          {{ checkingBatchCost ? '正在核算费用…' : '批量生成'
          }}{{ batchGeneratableCount ? `（${batchGeneratableCount}）` : '' }}
        </button>
        <span v-if="reviewCount" role="status"
          >{{ reviewCount }} 个镜头待人工核对，已排除，请联系开发人员</span
        >
        <button class="btn-outline" @click="store.openLibrary()">
          <AppIcon name="users" :size="15" />
          角色阵容
          <span v-if="store.castHumans.length" class="cast-count">{{
            store.castHumans.length
          }}</span>
        </button>
        <button
          class="btn-outline"
          :disabled="!store.activeStoryBible"
          @click="store.openOutline()"
        >
          <AppIcon name="file" :size="13" />
          查看大纲
        </button>
      </div>
      <div class="action-row">
        <button
          class="btn-primary"
          :disabled="store.magicLoading || store.songSwitching"
          @click="store.openMagic()"
        >
          <span v-if="store.magicLoading" class="spinner light" />
          <AppIcon v-else name="sparkles" :size="15" />
          ASS 视频
        </button>
        <button
          class="btn-primary"
          :disabled="store.generalStoryboardLoading || store.songSwitching"
          @click="store.openGeneralStoryboard()"
        >
          <span v-if="store.generalStoryboardLoading" class="spinner light" />
          <AppIcon v-else name="movie" :size="15" />
          定制通用分镜
        </button>
        <button
          class="btn-primary"
          :disabled="store.randomGeneralStoryboardLoading || store.songSwitching"
          @click="store.openRandomGeneralStoryboard()"
        >
          <span v-if="store.randomGeneralStoryboardLoading" class="spinner light" />
          <AppIcon v-else name="movie" :size="15" />
          随机通用分镜
        </button>
      </div>
    </div>
  </header>
</template>

<style scoped>
.panel-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.generation-progress {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-left: 10px;
  color: var(--text-muted);
  font-size: var(--font-sm);
}
.generation-progress-track {
  display: inline-block;
  width: 72px;
  height: 6px;
  border-radius: 3px;
  background: var(--palette-dbe7f8);
  overflow: hidden;
}
.generation-progress-fill {
  display: block;
  height: 100%;
  border-radius: 3px;
  background: var(--primary);
  transition: width 0.4s ease;
}
.retry-all {
  border: 0;
  background: transparent;
  color: var(--primary);
  cursor: pointer;
  padding: 0 4px;
}
.title-group {
  display: flex;
  align-items: baseline;
  gap: 10px;
}
.header-actions {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  flex: 1 1 100%;
  gap: 6px;
}
.action-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.header-actions button {
  min-height: 30px;
  padding: 5px 11px;
  border-radius: var(--radius-sm);
  font-size: var(--font-sm);
}
.cast-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 18px;
  height: 18px;
  border-radius: var(--radius-sm);
  background: var(--primary);
  color: var(--palette-ffffff);
  font-size: 11px;
  padding: 0 5px;
}
</style>
