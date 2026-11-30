<script setup lang="ts">
import BaseSelect from './base/BaseSelect.vue'
import { computed, ref, watch } from 'vue'
import { useGenerationPreferences } from '../stores/generationPreferences'
import { useAuthStore } from '../stores/auth'
import type {
  GeneralGender,
  GeneralStoryboardRequest,
  RandomGeneralStoryboardRequest,
  ShotGenOptions,
} from '../types'
import { GENERAL_GENDER_OPTIONS } from '../types'
import { useProjectStore } from '../stores/project'
import { confirmDialog } from '../composables/useConfirmDialog'
import {
  estimateVideoBatchCost,
  formatVideoEstimateUnitPrice,
  videoProviderForModel,
  videoEstimateUnitPrice,
  videoBalanceCheckRequired,
} from '../utils/videoBatchCost'
import AppIcon from './AppIcon.vue'
import BaseModal from './base/BaseModal.vue'
import CharacterPortrait from './CharacterPortrait.vue'
import CharacterZoom from './CharacterZoom.vue'
import VideoModelSelect from './VideoModelSelect.vue'
import ImageModelSelect from './ImageModelSelect.vue'
import TextModelSelect from './TextModelSelect.vue'
import { MAX_VIDEO_DURATION, MIN_VIDEO_DURATION } from '../mediaConstraints'
import {
  GENERAL_STORYBOARD_MAX_GROUPS,
  GENERAL_STORYBOARD_MAX_SHOTS,
} from '../generationConstraints'
import {
  DEFAULT_IMAGE_MODEL,
  DEFAULT_VIDEO_MODEL,
  imageResolutionChoices,
  VIDEO_MODEL_OPTIONS,
  loadGenerationModels,
  videoResolutionChoices,
  videoRatioChoices,
  videoDurationChoices,
  videoResolutionLabel,
} from '../generationModels'

const props = withDefaults(defineProps<{ random?: boolean }>(), { random: false })
const store = useProjectStore()
const auth = useAuthStore()
void loadGenerationModels()
const genre = ref('')
const secondary = ref('')
const tertiary = ref('')
const season = ref('秋')
const gender = ref<GeneralGender>('女')
const ageGroup = ref('青年')
const visualStyle = ref('电影写实')
const ratio = ref<ShotGenOptions['ratio']>('16:9')
const resolution = ref<ShotGenOptions['resolution']>('720p')
const imageModel = ref(DEFAULT_IMAGE_MODEL)
const imageResolution = ref<NonNullable<ShotGenOptions['imageResolution']>>('1K')
const videoModel = ref(DEFAULT_VIDEO_MODEL)
const emptyShotCount = ref(4)
const characterShotCount = ref(13)
const totalDuration = ref(210)
const groupCount = ref(1)
const estimatingCost = ref(false)
const extraRequirement = ref('')
const rainSceneInstruction = '请勿生成下雨或雨天场景。'
const isWan30 = computed(() => videoModel.value === 'wan3.0-video-all-in-one')
const avoidRainScenes = ref(false)
const showRainSceneInstruction = computed(() => isWan30.value && avoidRainScenes.value)
const submittedExtraRequirement = computed(() => {
  const userRequirement = extraRequirement.value.trim() ? extraRequirement.value : undefined
  if (!showRainSceneInstruction.value) return userRequirement
  return userRequirement ? userRequirement + '\n' + rainSceneInstruction : rainSceneInstruction
})

watch(isWan30, (selected) => {
  avoidRainScenes.value = selected
})
const selectedHumanIds = ref<string[]>([])

const genreOption = computed(() =>
  store.generalStoryboardOptions?.genres.find((item) => item.value === genre.value),
)
const secondaryOptions = computed(() => genreOption.value?.children ?? [])
const secondaryOption = computed(() =>
  secondaryOptions.value.find((item) => item.value === secondary.value),
)
const tertiaryOptions = computed(() => secondaryOption.value?.children ?? [])
const tertiaryOption = computed(() =>
  tertiaryOptions.value.find((item) => item.value === tertiary.value),
)
const castPolicy = computed(
  () =>
    tertiaryOption.value?.castPolicy ??
    secondaryOption.value?.castPolicy ??
    genreOption.value?.castPolicy ??
    'optional_random',
)
const castRequired = computed(() => characterShotCount.value > 0 && castPolicy.value === 'required')
const totalShots = computed(
  () => Math.max(0, emptyShotCount.value) + Math.max(0, characterShotCount.value),
)
const videoDurations = computed(() => videoDurationChoices(videoModel.value))
const minimumPerShot = computed(() => videoDurations.value[0] ?? MIN_VIDEO_DURATION)
const maximumPerShot = computed(() => videoDurations.value.at(-1) ?? MAX_VIDEO_DURATION)
const minimumTotalDuration = computed(() => totalShots.value * minimumPerShot.value)
const maximumTotalDuration = computed(() => totalShots.value * maximumPerShot.value)
const averageDuration = computed(() =>
  totalShots.value ? Math.round((totalDuration.value / totalShots.value) * 10) / 10 : 0,
)
const resolutionChoices = computed<ShotGenOptions['resolution'][]>(() => {
  return videoResolutionChoices(videoModel.value) as ShotGenOptions['resolution'][]
})

const videoRatios = computed(() => videoRatioChoices(videoModel.value))
const imageResolutions = computed(() => imageResolutionChoices(imageModel.value))
const durationIsValid = computed(
  () =>
    totalDuration.value >= minimumTotalDuration.value &&
    totalDuration.value <= maximumTotalDuration.value,
)
const scaleIsValid = computed(
  () =>
    [emptyShotCount.value, characterShotCount.value].every(
      (count) => Number.isInteger(count) && count >= 0,
    ) &&
    totalShots.value > 0 &&
    totalShots.value <= GENERAL_STORYBOARD_MAX_SHOTS &&
    Number.isInteger(groupCount.value) &&
    groupCount.value >= 1 &&
    groupCount.value <= GENERAL_STORYBOARD_MAX_GROUPS,
)
const canSubmit = computed(
  () =>
    !!genre.value &&
    (!secondaryOptions.value.length || !!secondary.value) &&
    scaleIsValid.value &&
    durationIsValid.value &&
    (props.random || !castRequired.value || selectedHumanIds.value.length > 0),
)

const preferences = useGenerationPreferences()
const reset = () => {
  const options = store.generalStoryboardOptions
  genre.value = options?.genres[0]?.value ?? ''
  secondary.value = options?.genres[0]?.children?.[0]?.value ?? ''
  tertiary.value = options?.genres[0]?.children?.[0]?.children?.[0]?.value ?? ''
  season.value = options?.seasons.includes('秋') ? '秋' : (options?.seasons[0] ?? '')
  ageGroup.value = options?.ageGroups.includes('青年') ? '青年' : (options?.ageGroups[0] ?? '')
  visualStyle.value = options?.visualStyles.includes('电影写实')
    ? '电影写实'
    : (options?.visualStyles[0] ?? '')
  ratio.value = options?.ratios[0] ?? '16:9'
  resolution.value = '720p'
  imageModel.value = preferences.selections.image?.model || DEFAULT_IMAGE_MODEL
  imageResolution.value = '1K'
  videoModel.value = preferences.selections.video?.model || DEFAULT_VIDEO_MODEL
  gender.value = '女'
  emptyShotCount.value = props.random ? 3 : 4
  characterShotCount.value = props.random ? 14 : 13
  groupCount.value = 1
  totalDuration.value = Math.min(
    maximumTotalDuration.value,
    Math.max(minimumTotalDuration.value, 210),
  )
  extraRequirement.value = ''
  avoidRainScenes.value = isWan30.value
  selectedHumanIds.value = []
}

watch(imageModel, () => {
  if (!imageResolutions.value.includes(imageResolution.value))
    imageResolution.value = (imageResolutions.value[0] ?? '1K') as typeof imageResolution.value
})

// immediate：弹层懒挂载（P3d）后挂载即打开，靠 immediate 完成表单初始化
watch(
  () => (props.random ? store.randomGeneralStoryboardOpen : store.generalStoryboardOpen),
  (open) => {
    if (open) reset()
  },
  { immediate: true },
)
watch(
  () => store.generalStoryboardOptions,
  (options) => {
    if (
      (props.random ? store.randomGeneralStoryboardOpen : store.generalStoryboardOpen) &&
      options &&
      !genre.value
    )
      reset()
  },
)
watch(genre, () => {
  secondary.value = secondaryOptions.value[0]?.value ?? ''
  tertiary.value = secondaryOptions.value[0]?.children?.[0]?.value ?? ''
})
watch(secondary, () => {
  tertiary.value = tertiaryOptions.value[0]?.value ?? ''
})
watch([videoModel, minimumTotalDuration, maximumTotalDuration, resolutionChoices], () => {
  if (!videoRatios.value.includes(ratio.value)) ratio.value = videoRatios.value[0] ?? '16:9'
  totalDuration.value = Math.min(
    maximumTotalDuration.value,
    Math.max(minimumTotalDuration.value, totalDuration.value),
  )
  if (!resolutionChoices.value.includes(resolution.value)) {
    resolution.value = resolutionChoices.value[0] ?? '720p'
  }
})

const toggleHuman = (id: string) => {
  const index = selectedHumanIds.value.indexOf(id)
  index >= 0 ? selectedHumanIds.value.splice(index, 1) : selectedHumanIds.value.push(id)
}

const labelOf = (value: string, options: Array<{ value: string; label: string }>) =>
  options.find((item) => item.value === value)?.label ?? value

const submit = async () => {
  if (
    !canSubmit.value ||
    estimatingCost.value ||
    (props.random ? store.randomGeneralStoryboardLoading : store.generalStoryboardLoading)
  )
    return
  if (props.random) {
    const request: RandomGeneralStoryboardRequest = {
      genre: labelOf(genre.value, store.generalStoryboardOptions?.genres ?? []),
      secondaryCategory: secondary.value
        ? labelOf(secondary.value, secondaryOptions.value)
        : undefined,
      tertiaryCategory: tertiary.value ? labelOf(tertiary.value, tertiaryOptions.value) : undefined,
      ratio: ratio.value,
      resolution: resolution.value,
      videoModel: videoModel.value,
      emptyShotCount: Math.max(0, Math.round(emptyShotCount.value)),
      characterShotCount: Math.max(0, Math.round(characterShotCount.value)),
      totalDuration: Math.round(totalDuration.value),
      groupCount: Math.round(groupCount.value),
      extraRequirement: submittedExtraRequirement.value,
    }
    estimatingCost.value = true
    try {
      const seconds = request.totalDuration * (request.groupCount ?? 1)
      const unitPrice = videoEstimateUnitPrice(request.videoModel)
      const { estimatedCost } = estimateVideoBatchCost([
        { duration: seconds, model: request.videoModel },
      ])
      if (!videoBalanceCheckRequired(request.videoModel)) {
        const confirmed = await confirmDialog({
          title: '确认批量生成视频',
          message: `本次将创建 ${request.groupCount ?? 1} 组，共 ${totalShots.value * (request.groupCount ?? 1)} 个视频片段，合计 ${seconds} 秒。将按平台积分计费，实际扣减以各模型任务最终结算为准。`,
          confirmText: '确定生成',
          cancelText: '取消',
        })
        if (confirmed) void store.runRandomGeneralStoryboard(request)
        return
      }
      const balance = await auth.loadBalance()
      if (!balance) throw new Error('余额暂不可用，请重试')
      const providerCode = videoProviderForModel(request.videoModel)
      const providerBalance =
        providerCode === 'runninghub' ? balance : (balance.providers?.[providerCode] ?? balance)
      const keyRemaining = providerBalance.key?.remaining
      const keyLabel =
        providerBalance.key?.keyName || providerBalance.key?.keyMasked || '当前视频 Key'
      const unlimited = Boolean(
        providerCode === 'yinghe' &&
        providerBalance.available &&
        providerBalance.key &&
        providerBalance.key.quotaAmt === null,
      )
      const usableRemaining =
        providerBalance.available && Number.isFinite(keyRemaining) ? Number(keyRemaining) : null
      if (!unlimited && usableRemaining == null) {
        const balanceError = providerBalance.keyError || providerBalance.message
        await confirmDialog({
          title: '余额查询失败',
          message: `本次预计费用 ¥${estimatedCost.toFixed(2)}，但 ${keyLabel} 的实时剩余额度暂时无法获取。${balanceError ? `\n查询原因：${balanceError}` : ''}\n\n请稍后重试，本次不会创建项目或提交视频任务。`,
          confirmText: '知道了',
          cancelText: '稍后处理',
          danger: true,
        })
        return
      }
      if (!unlimited && usableRemaining !== null && usableRemaining + 1e-9 < estimatedCost) {
        await confirmDialog({
          title: '余额额度不足',
          message: `本次预计费用 ¥${estimatedCost.toFixed(2)}，${keyLabel} 当前剩余额度 ¥${usableRemaining.toFixed(2)}，尚缺 ¥${(estimatedCost - usableRemaining).toFixed(2)}。\n\n请先完成充值或提升子账号 Key 的余额上限后再试，本次不会创建项目或提交视频任务。`,
          confirmText: '知道了',
          cancelText: '稍后处理',
          danger: true,
        })
        return
      }
      const remainingText =
        usableRemaining == null
          ? providerBalance.key?.remainingDisplay || '暂时无法获取，提交时将再次校验'
          : `¥${usableRemaining.toFixed(2)}${providerBalance.key?.stale ? '（缓存）' : ''}`
      const confirmed = await confirmDialog({
        title: '确认批量生成视频',
        message: `将生成 ${request.groupCount ?? 1} 组随机通用分镜，共约 ${seconds} 秒视频。\n\n计费模型：${labelOf(request.videoModel, VIDEO_MODEL_OPTIONS)}\n预估单价：¥${formatVideoEstimateUnitPrice(unitPrice)}/秒\n本次预估费用：¥${estimatedCost.toFixed(2)}\n${keyLabel} 剩余额度：${remainingText}\n\n实际费用以供应商最终用量为准，确认后将立即创建子项目并提交视频任务。`,
        confirmText: '确认生成',
        cancelText: '返回修改',
      })
      if (confirmed) void store.runRandomGeneralStoryboard(request)
    } catch (error) {
      store.randomGeneralStoryboardError =
        error instanceof Error ? error.message : '费用预估失败，请稍后重试'
    } finally {
      estimatingCost.value = false
    }
    return
  }
  const request: GeneralStoryboardRequest = {
    genre: labelOf(genre.value, store.generalStoryboardOptions?.genres ?? []),
    secondaryCategory: secondary.value
      ? labelOf(secondary.value, secondaryOptions.value)
      : undefined,
    tertiaryCategory: tertiary.value ? labelOf(tertiary.value, tertiaryOptions.value) : undefined,
    season: season.value,
    gender: gender.value,
    ageGroup: ageGroup.value,
    visualStyle: visualStyle.value,
    ratio: ratio.value,
    resolution: resolution.value,
    imageModel: imageModel.value,
    imageResolution: imageResolution.value,
    videoModel: videoModel.value,
    emptyShotCount: Math.max(0, Math.round(emptyShotCount.value)),
    characterShotCount: Math.max(0, Math.round(characterShotCount.value)),
    totalDuration: Math.round(totalDuration.value),
    groupCount: Math.round(groupCount.value),
    digitalHumanIds: [...selectedHumanIds.value],
    extraRequirement: submittedExtraRequirement.value,
  }
  store.runGeneralStoryboard(request)
}
</script>

<template>
  <BaseModal
    :open="random ? store.randomGeneralStoryboardOpen : store.generalStoryboardOpen"
    width="920px"
    max-height="94vh"
    :loading="random ? store.randomGeneralStoryboardLoading : store.generalStoryboardLoading"
    :aria-label="random ? '随机通用分镜' : '定制通用分镜'"
    @close="random ? store.closeRandomGeneralStoryboard() : store.closeGeneralStoryboard()"
  >
    <template #title
      ><AppIcon name="movie" :size="18" />{{ random ? '随机通用分镜' : '定制通用分镜' }}</template
    >
    <div class="modal-body">
      <p
        v-if="random ? store.randomGeneralStoryboardError : store.generalStoryboardError"
        class="error-tip"
      >
        {{ random ? store.randomGeneralStoryboardError : store.generalStoryboardError }}
      </p>
      <p
        v-if="
          !store.generalStoryboardOptions &&
          !(random ? store.randomGeneralStoryboardError : store.generalStoryboardError)
        "
        class="loading-tip"
      >
        <span class="spinner" />正在加载生成选项…
      </p>

      <template v-if="store.generalStoryboardOptions">
        <section class="form-section">
          <h4>音乐属性</h4>
          <div class="field-grid three">
            <label
              ><span>曲风 *</span
              ><BaseSelect v-model="genre">
                <option
                  v-for="item in store.generalStoryboardOptions.genres"
                  :key="item.value"
                  :value="item.value"
                >
                  {{ item.label }}
                </option>
              </BaseSelect></label
            >
            <label
              ><span>二级分类{{ secondaryOptions.length ? ' *' : '' }}</span
              ><BaseSelect v-model="secondary" :disabled="!secondaryOptions.length">
                <option v-if="!secondaryOptions.length" value="">无下级分类</option>
                <option v-for="item in secondaryOptions" :key="item.value" :value="item.value">
                  {{ item.label }}
                </option>
              </BaseSelect></label
            >
            <label
              ><span>三级分类</span
              ><BaseSelect v-model="tertiary">
                <option value="">不指定</option>
                <option v-for="item in tertiaryOptions" :key="item.value" :value="item.value">
                  {{ item.label }}
                </option>
              </BaseSelect></label
            >
          </div>
        </section>

        <section v-if="!random" class="form-section">
          <h4>视觉与人物设定</h4>
          <div class="field-grid five">
            <label
              ><span>季节</span
              ><BaseSelect v-model="season">
                <option v-for="item in store.generalStoryboardOptions.seasons" :key="item">
                  {{ item }}
                </option>
              </BaseSelect></label
            >
            <label
              ><span>性别</span
              ><BaseSelect v-model="gender">
                <option v-for="item in GENERAL_GENDER_OPTIONS" :key="item" :value="item">
                  {{ item }}
                </option>
              </BaseSelect></label
            >
            <label
              ><span>年龄段</span
              ><BaseSelect v-model="ageGroup">
                <option v-for="item in store.generalStoryboardOptions.ageGroups" :key="item">
                  {{ item }}
                </option>
              </BaseSelect></label
            >
            <label
              ><span>画面风格</span
              ><BaseSelect v-model="visualStyle">
                <option v-for="item in store.generalStoryboardOptions.visualStyles" :key="item">
                  {{ item }}
                </option>
              </BaseSelect></label
            >
            <label
              ><span>画幅</span
              ><BaseSelect v-model="ratio">
                <option v-for="item in videoRatios" :key="item">
                  {{ item }}
                </option>
              </BaseSelect></label
            >
          </div>
        </section>

        <section class="form-section">
          <h4>生成规模</h4>
          <div class="field-grid four">
            <label
              ><span>空镜数量</span
              ><input
                v-model.number="emptyShotCount"
                type="number"
                min="0"
                :max="GENERAL_STORYBOARD_MAX_SHOTS"
            /></label>
            <label
              ><span>人物镜数量</span
              ><input
                v-model.number="characterShotCount"
                type="number"
                min="0"
                :max="GENERAL_STORYBOARD_MAX_SHOTS"
            /></label>
            <label
              ><span>总时长（秒）</span
              ><input
                v-model.number="totalDuration"
                type="number"
                :min="minimumTotalDuration"
                :max="maximumTotalDuration"
            /></label>
            <label
              ><span>生成组数</span
              ><input
                v-model.number="groupCount"
                type="number"
                min="1"
                :max="GENERAL_STORYBOARD_MAX_GROUPS"
            /></label>
          </div>
          <p
            class="estimate"
            :class="{
              invalid: !scaleIsValid || !durationIsValid,
            }"
          >
            将创建 <strong>{{ groupCount }}</strong> 个子项目（最多
            {{ GENERAL_STORYBOARD_MAX_GROUPS }} 组），共
            <strong>{{ totalShots * groupCount }}</strong> 个片段，每组生成
            <strong>{{ totalShots }}</strong> 个视频（上限 {{ GENERAL_STORYBOARD_MAX_SHOTS }}）：{{
              emptyShotCount
            }}
            个空镜、{{ characterShotCount }} 个人物镜，平均每镜约
            <strong>{{ averageDuration }} 秒</strong>；允许总时长
            <strong>{{ minimumTotalDuration }}–{{ maximumTotalDuration }} 秒</strong>（每镜
            {{ minimumPerShot }}–{{ maximumPerShot }}
            秒）
          </p>
          <div class="field-grid three model-grid">
            <label
              ><span>清晰度 *</span
              ><BaseSelect v-model="resolution">
                <option v-for="item in resolutionChoices" :key="item" :value="item">
                  {{ videoResolutionLabel(videoModel, item) }}
                </option>
              </BaseSelect></label
            >
            <label v-if="random"
              ><span>画幅</span
              ><BaseSelect v-model="ratio">
                <option v-for="item in videoRatios" :key="item">
                  {{ item }}
                </option>
              </BaseSelect></label
            >
            <TextModelSelect label="文本模型 *" />
            <VideoModelSelect v-model="videoModel" label="视频模型 *" />
            <ImageModelSelect
              v-if="!random"
              v-model="imageModel"
              :ratio="ratio"
              label="图片模型 *"
            />
            <label v-if="!random"
              ><span>图片清晰度 *</span
              ><BaseSelect v-model="imageResolution" aria-label="图片清晰度">
                <option v-for="item in imageResolutions" :key="item" :value="item">
                  {{ item }}
                </option>
              </BaseSelect></label
            >
          </div>
          <p class="model-hint">超出所选模型并发上限的任务会自动排队。</p>
          <div class="extra-field">
            <div class="extra-field-header">
              <span>额外要求（可选）</span>
              <label v-if="isWan30" class="rain-scene-toggle">
                <input v-model="avoidRainScenes" type="checkbox" role="switch" />
                避免雨天场景
              </label>
            </div>
            <div class="extra-field-editor">
              <textarea
                v-model="extraRequirement"
                aria-label="额外要求（可选）"
                :aria-describedby="
                  showRainSceneInstruction
                    ? random
                      ? 'random-rain-instruction'
                      : 'custom-rain-instruction'
                    : undefined
                "
                rows="3"
                placeholder="例如：克制情绪、避免舞蹈场面，多使用缓慢运镜…"
              />
              <p
                v-if="showRainSceneInstruction"
                :id="random ? 'random-rain-instruction' : 'custom-rain-instruction'"
                class="rain-scene-instruction"
              >
                {{ rainSceneInstruction }}
              </p>
            </div>
          </div>
        </section>
        <section v-if="!random" class="form-section">
          <h4>人物素材{{ castRequired ? '（必选）' : '（可选）' }}</h4>
          <div>
            <p class="field-label">
              从已有角色库选择
              <span v-if="characterShotCount <= 0">（当前没有人物镜，无需选择）</span>
              <span v-else-if="castRequired">（当前分类必须手动选择至少一位人物）</span>
              <span v-else>（未选择时，人物镜由视频模型自由生成人物）</span>
            </p>
            <div class="cast-list">
              <div v-for="human in store.digitalHumans" :key="human.id" class="cast-item-wrap">
                <button
                  class="cast-item"
                  :class="{ active: selectedHumanIds.includes(human.id) }"
                  @click="toggleHuman(human.id)"
                >
                  <CharacterPortrait :src="human.avatar" :alt="human.name" /><span>{{
                    human.name
                  }}</span>
                  <AppIcon
                    v-if="selectedHumanIds.includes(human.id)"
                    name="check"
                    :size="12"
                  /></button
                ><CharacterZoom :human="human" :humans="store.digitalHumans" />
              </div>
              <span v-if="!store.digitalHumans.length" class="empty-cast"
                >角色库暂无可选人物，请先到角色阵容中添加数字人</span
              >
            </div>
          </div>
        </section>
      </template>
    </div>

    <template #footer>
      <button
        class="cancel-btn"
        :disabled="random ? store.randomGeneralStoryboardLoading : store.generalStoryboardLoading"
        @click="random ? store.closeRandomGeneralStoryboard() : store.closeGeneralStoryboard()"
      >
        取消
      </button>
      <button
        class="btn-primary"
        :disabled="
          !canSubmit ||
          (random ? store.randomGeneralStoryboardLoading : store.generalStoryboardLoading) ||
          (random && estimatingCost) ||
          !store.generalStoryboardOptions
        "
        @click="submit"
      >
        <span
          v-if="
            random
              ? store.randomGeneralStoryboardLoading || estimatingCost
              : store.generalStoryboardLoading
          "
          class="spinner light"
        />
        <AppIcon v-else name="sparkles" :size="15" />
        {{
          (
            random
              ? store.randomGeneralStoryboardLoading || estimatingCost
              : store.generalStoryboardLoading
          )
            ? random
              ? estimatingCost
                ? '正在核算费用…'
                : '正在提交视频…'
              : '正在生成视频脚本…'
            : '批量生成'
        }}
      </button>
    </template>
  </BaseModal>
</template>

<style scoped>
.modal-body {
  padding: 18px 22px;
  overflow-y: auto;
}
.form-section {
  margin-bottom: 20px;
}
.form-section:last-child {
  margin-bottom: 0;
}
.form-section h4 {
  margin: 0 0 12px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--border);
  font-size: var(--font-md);
}
.field-label {
  margin: 0 0 8px;
  font-size: 13px;
  font-weight: 600;
}
.field-label span {
  color: var(--text-secondary);
  font-weight: 400;
}
.people-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 16px;
}
.upload-box,
.cast-list {
  min-height: 106px;
  border: 1px dashed var(--border-dark);
  border-radius: var(--radius-sm);
  background: var(--surface-muted);
  padding: 10px;
}
.upload-box {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-direction: column;
  gap: 7px;
  color: var(--text-secondary);
  cursor: pointer;
}
.upload-box:hover {
  border-color: var(--primary);
  background: var(--primary-light);
}
.image-list,
.cast-list {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.image-list {
  width: 100%;
  border: 0;
  padding: 0;
  background: transparent;
}
.image-thumb {
  width: 58px;
  height: 72px;
  position: relative;
  border-radius: var(--radius-sm);
  overflow: hidden;
}
.image-thumb img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}
.image-thumb button {
  position: absolute;
  right: 3px;
  top: 3px;
  width: 18px;
  height: 18px;
  border: 0;
  border-radius: 50%;
  background: var(--palette-rgba-0-0-0-0-6);
  color: var(--palette-ffffff);
}
.image-add {
  width: 58px;
  height: 72px;
  border: 1px dashed var(--border-dark);
  border-radius: var(--radius-sm);
  background: var(--palette-ffffff);
  color: var(--text-secondary);
}
.cast-item {
  position: relative;
  width: 62px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--palette-ffffff);
  padding: 4px;
  color: var(--text-secondary);
  cursor: pointer;
}
.cast-item.active {
  border-color: var(--primary);
  color: var(--primary);
  background: var(--primary-light);
}
.cast-item img {
  width: 100%;
  height: 56px;
  object-fit: cover;
  border-radius: var(--radius-sm);
}
.cast-item span {
  display: block;
  font-size: 11px;
  overflow: hidden;
  white-space: nowrap;
}
.cast-item .app-icon {
  position: absolute;
  right: 5px;
  top: 5px;
  background: var(--primary);
  color: var(--palette-ffffff);
  border-radius: 50%;
  padding: 2px;
}
.empty-cast {
  font-size: var(--font-sm);
  color: var(--text-secondary);
}
.field-grid {
  display: grid;
  gap: 12px;
}
.field-grid.three {
  grid-template-columns: repeat(3, 1fr);
}
.field-grid.four {
  grid-template-columns: repeat(4, 1fr);
}
.field-grid.five {
  grid-template-columns: repeat(5, 1fr);
}
.field-grid label,
.extra-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: var(--font-sm);
  color: var(--text-secondary);
}
input,
textarea {
  width: 100%;
  border: 1px solid var(--border-dark);
  border-radius: var(--radius-sm);
  background: var(--palette-ffffff);
  padding: 9px 10px;
  font: inherit;
  color: var(--text);
  outline: none;
}
input:focus,
textarea:focus {
  border-color: var(--primary);
}
.extra-field-header,
.rain-scene-toggle {
  display: flex;
  align-items: center;
  gap: 8px;
}
.extra-field-header {
  flex-wrap: wrap;
  justify-content: space-between;
}
.rain-scene-toggle input {
  width: auto;
  accent-color: var(--primary);
}
.rain-scene-toggle input:focus-visible {
  outline: 2px solid var(--primary);
  outline-offset: 2px;
}
.extra-field-editor {
  border: 1px solid var(--border-dark);
  border-radius: var(--radius-sm);
  background: var(--palette-ffffff);
}
.extra-field-editor:focus-within {
  border-color: var(--primary);
}
.extra-field-editor textarea {
  display: block;
  border: 0;
  background: transparent;
  resize: vertical;
}
.rain-scene-instruction {
  margin: 0;
  padding: 0 10px 9px;
}
.estimate {
  margin: 11px 0;
  padding: 9px 12px;
  border-radius: var(--radius-sm);
  background: var(--primary-light);
  color: var(--text-secondary);
  font-size: var(--font-sm);
}
.estimate strong {
  color: var(--primary);
}
.cancel-btn {
  border: 1px solid var(--border-dark);
  border-radius: var(--radius-pill);
  background: var(--palette-ffffff);
  padding: 9px 20px;
  cursor: pointer;
}
.error-tip {
  padding: 10px 12px;
  border-radius: var(--radius-sm);
  background: var(--danger-light);
  color: var(--danger);
}
.loading-tip {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 40px;
  color: var(--text-secondary);
}
@media (max-width: 760px) {
  .people-grid,
  .field-grid.three,
  .field-grid.four,
  .field-grid.five {
    grid-template-columns: 1fr 1fr;
  }
}
@media (max-width: 520px) {
  .people-grid,
  .field-grid.three,
  .field-grid.four,
  .field-grid.five {
    grid-template-columns: 1fr;
  }
}
.cast-list {
  max-height: 210px;
  overflow-y: auto;
  align-content: flex-start;
}
.estimate.invalid {
  background: var(--danger-light);
  color: var(--danger);
}
.estimate.invalid strong {
  color: var(--danger);
}
.model-grid {
  margin: 12px 0 6px;
}
.model-grid > label {
  min-width: 0;
}
.model-hint {
  margin: 0 0 12px;
  color: var(--text-secondary);
  font-size: var(--font-sm);
}
.cast-list {
  max-height: 240px;
  overflow-x: hidden;
  overflow-y: auto;
  flex-wrap: wrap;
}
.cast-item {
  flex: 1 1 124px;
  width: 124px;
  max-width: 160px;
}
.cast-item img {
  height: 68px;
  object-fit: contain;
  background: var(--surface-muted);
}
.cast-item .character-portrait {
  width: 100%;
  height: auto;
  aspect-ratio: 2 / 3;
  border-radius: var(--radius-sm);
}
.cast-item-wrap {
  position: relative;
}
</style>
