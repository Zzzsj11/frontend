import type { ShotGenOptions } from './shots'

export interface StoryOutlineShot {
  index: number
  stage: string
  lyrics?: string
  shotType: 'empty' | 'character'
  /** 人物镜人数、年龄和性别的细分类。 */
  characterComposition?: ShotGenOptions['characterComposition']
  /** 大纲生成状态：failed = 所在场景段生成失败的占位镜头 */
  outlineStatus?: 'pending' | 'ready' | 'failed'
  /** 所属场景段序号 */
  sceneIndex?: number
  wardrobeByCharacter?: Record<string, string>
  /** 定制通用分镜每 3 镜服装组序号。 */
  wardrobeGroupIndex?: number
  /** 当前服装与场景、光线、色彩和情绪的匹配意图。 */
  wardrobeIntent?: string
  intent?: string
  outlineScene?: string
  outlineShot?: string
  requiredCharacterIds?: string[]
  preferredCharacterIds?: string[]
  locationId?: string
  locationChange?: boolean
  characterAction?: string
  emotionalFocus?: string
  cameraPurpose?: string
  motifIds?: string[]
  sourceDuration?: number
  gapBefore?: number
  gapAfter?: number
  gapAfterAllocation?: 'current' | 'next' | 'none'
  materialDuration?: number
  generationDuration?: number
  segmentType?: 'lyric' | 'intro' | 'interlude' | 'outro'
  timelineLabel?: string
}

export interface StoryBible {
  version: string
  logline: string
  characterPolicy: string
  globalVisual?: Record<string, unknown>
  locations?: Array<{ id: string; name: string; purpose: string }>
  motifs?: Array<{ id: string; name: string; meaning: string; maxAppearances: number }>
  /** 第一轮场景规划结果（ASS 两轮分段架构） */
  scenePlan?: StoryScenePlan[]
  /** 定制通用分镜按每 3 镜规划的氛围化服装组。 */
  wardrobeGroups?: StoryWardrobeGroup[]
  /** 第二轮生成失败的场景段 */
  failedSegments?: OutlineFailedSegment[]
  shots: StoryOutlineShot[]
}

export interface StoryWardrobeGroup {
  groupIndex: number
  shotStart: number
  shotEnd: number
  visualIntent: string
  wardrobeByCharacter: Record<string, string>
}

/** ASS 第一轮场景规划的一个大场景 */
export interface StoryScenePlan {
  sceneIndex: number
  locationId?: string
  lineStart?: number
  lineEnd?: number
  locationName: string
  mood?: string
  emotion?: string
  visualTone?: string
  narrativePurpose?: string
  wardrobeByCharacter?: Record<string, string>
}

/** 大纲生成失败的场景段（段级重试入口） */
export interface OutlineFailedSegment {
  sceneIndex: number
  locationName: string
  error: string
}

/** 大纲后台生成的进度（V2 ASS 为 planning/shots 两阶段；V1 ASS 保留 segments）。 */
export interface OutlineProgress {
  phase?: 'planning' | 'shots' | 'segments' | 'generating' | 'error'
  stagesDone?: number
  stagesTotal?: number
  segmentsDone?: number
  segmentsTotal?: number
  shotsDone?: number
  shotsTotal?: number
  startedAt?: string
  error?: string
  jobId?: string
}

/** 大纲回填到分镜行的规划结果（全局/段级重试端点共用） */
export interface OutlinePlannedLine {
  id: string
  shotType: 'empty' | 'character'
  plannedDuration?: number
  shotOptions?: ShotGenOptions
  digitalHumanIds: string[]
  generationStatus: 'pending'
}
