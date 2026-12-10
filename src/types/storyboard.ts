import type { ShotGenOptions, ScriptLine } from './shots'
import type { ImageModelId, VideoModelId } from '../generationModels'

export interface StoryboardCategoryOption {
  value: string
  label: string
  castPolicy?: 'required' | 'optional_random'
  children?: StoryboardCategoryOption[]
}

export interface GeneralStoryboardOptions {
  genres: StoryboardCategoryOption[]
  seasons: string[]
  ageGroups: string[]
  visualStyles: string[]
  ratios: ShotGenOptions['ratio'][]
}

/** 通用分镜：出镜人物性别构成选项（与后端 GeneralStoryboardCreate.gender 保持一致） */
export const GENERAL_GENDER_OPTIONS = [
  '女',
  '男',
  '男女',
  '女女',
  '男男',
  '多女（三人以上）',
  '多男（三人以上）',
  '多人有男有女（三人以上）',
] as const

export type GeneralGender = (typeof GENERAL_GENDER_OPTIONS)[number]

export interface GeneralStoryboardRequest {
  projectId?: string
  genre: string
  /** 二级分类：部分曲风（戏曲、中文喊麦）无下级分类，可为空 */
  secondaryCategory?: string
  tertiaryCategory?: string
  season: string
  gender: GeneralGender
  ageGroup: string
  visualStyle: string
  ratio: ShotGenOptions['ratio']
  resolution: ShotGenOptions['resolution']
  imageModel: ImageModelId
  imageResolution?: NonNullable<ShotGenOptions['imageResolution']>
  videoModel: VideoModelId
  emptyShotCount: number
  characterShotCount: number
  totalDuration: number
  groupCount?: number
  digitalHumanIds?: string[]
  extraRequirement?: string
}

export interface RandomGeneralStoryboardRequest {
  projectId?: string
  genre: string
  secondaryCategory?: string
  tertiaryCategory?: string
  ratio: ShotGenOptions['ratio']
  resolution: ShotGenOptions['resolution']
  videoModel: VideoModelId
  emptyShotCount: number
  characterShotCount: number
  totalDuration: number
  groupCount?: number
  extraRequirement?: string
}

export interface GeneralStoryboardResult {
  serverManaged?: boolean
  status?: string
  taskId: string
  title: string
  cast: string[]
  totalDuration: number
  lines: Array<{
    id?: string
    shotType: 'empty' | 'character' | 'random'
    plannedDuration: number
    scenePrompt: string
    shotPrompt: string
    digitalHumanIds: string[]
    shotOptions?: ShotGenOptions
    generationStatus?: ScriptLine['generationStatus']
  }>
  /** 批量创建时包含全部子项目；顶层字段兼容表示第一组。 */
  tasks?: GeneralStoryboardResult[]
}

export interface StoryboardBatchProgress {
  batchId: string
  kind: 'video' | 'storyboard_line'
  groupCount: number
  total: number
  queued: number
  running: number
  succeeded: number
  failed: number
  reconciling: number
  needsReview: number
  terminal: boolean
}
