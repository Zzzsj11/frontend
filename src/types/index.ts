/** 生成状态 */
import type { ImageModelId, VideoModelId } from '../generationModels'

export type GenStatus = 'none' | 'generating' | 'done' | 'failed'

export interface VideoProgress {
  total: number
  completed: number
}

/** 歌曲目录下的处理任务（一个任务 = 一次 MV 制作会话） */
export interface SongTask {
  id: string
  title: string
  /** 相对时间标注，如「刚刚」「3天」 */
  updatedAt: string
  /** 任务状态：parsed/outlining/outline_failed/generating/ready/partial/failed */
  status?: string
  storyboardType?: string
  videoProgress?: VideoProgress
}

/** 歌曲项目（侧边栏一个目录处理一首歌曲） */
export interface SongProject {
  hasActiveMaterialExports?: boolean
  hasCancelledMaterialExports?: boolean
  id: string
  /** 歌曲名 / 目录名 */
  name: string
  artist?: string
  tasks: SongTask[]
}

/** 项目级歌曲音轨，用于试听和成片导出。 */
export interface ProjectAudio {
  id: string
  projectId: string
  filename: string
  url: string
  mimeType: string
  fileSize: number
  duration: number
}

/** 数字人资产 */
export interface DigitalHuman {
  id: string
  name: string
  /** 风格（国风 / 赛博朋克 / 二次元 …） */
  style: string
  avatar: string
  /** TOS 原图；avatar 默认是列表缩略图。 */
  originalAvatar?: string
  /** 英合账号下的兼容旧字段。 */
  assetAvatarUrl?: string
  /** 人物在英合供应商账号下的虚拟资产引用。 */
  providerAssetAvatarUrls?: { yinghe?: string }
  description: string
  /** 生成形象时使用的完整提示词（可在编辑界面查看 / 修改后重新生成） */
  avatarPrompt?: string
  scope?: 'system' | 'private'
  readOnly?: boolean
  styleId?: string
  assetCode?: string
  gender?: string
  ageDescription?: string
  appearanceStyle?: string
  clothingDescription?: string
  suitableMusicStyles?: string
  systemPrompt?: string
}

/** 配音信息 */
export interface VoiceInfo {
  status: GenStatus
  url?: string
  /** 时长（秒） */
  duration?: number
}

/** 分镜视频片段资产（一次生成的产物） */
export interface ShotAsset {
  id: string
  /** 生成该视频资产的内部工单 ID，供业务与管理后台联查。 */
  generationJobId?: string
  /** 从任务开始执行到最终完成的耗时（秒）。 */
  generationElapsedSeconds?: number
  /** 视频封面图 */
  coverUrl: string
  /** 视频封面原图，仅在放大预览时加载 */
  originalCoverUrl?: string
  /** 视频地址（mock） */
  videoUrl: string
  /** 片段时长（秒） */
  duration: number
  /** 实际生成该片段的模型代码；H3 片段据此展示徽标。 */
  model?: string
  resolution?: string
  requestedResolution?: string
  providerResolution?: string
  actualWidth?: number
  actualHeight?: number
  fps?: number
  codec?: string
  actualDuration?: number
  fileSize?: number
  /** 生成时出演的数字人（可为空 = 空镜头） */
  digitalHumanIds: string[]
}

/** 场景信息（分镜的背景底图，由场景提示词生成） */
export interface SceneInfo {
  status: GenStatus
  /** 场景图 */
  imageUrl?: string
  /** 场景原图，仅在放大预览时加载 */
  originalImageUrl?: string
  /** 最近一次生成失败的原因（status === 'failed' 时展示） */
  error?: string
}

/** 分镜信息 */
export interface ShotInfo {
  status: GenStatus
  /** 视频生成工单在服务端的提交时间；生成中按钮据此显示已等待秒数。 */
  generationSubmittedAt?: string
  generationJobId?: string
  generationPhase?: string
  /** 当前选用资产的封面（冗余字段，方便列表/时间轴/播放器直接展示） */
  imageUrl?: string
  /** 当前选用的资产 id */
  currentAssetId?: string
  /** 已加载的视频片段资产（脚本载入时仅含当前选用；打开详情弹窗时懒加载全量历史） */
  assets: ShotAsset[]
  /** 历史版本总数（含未懒加载的）；缺省等同于 assets.length */
  assetCount?: number
  /** 最近一次生成失败的原因（status === 'failed' 时展示） */
  error?: string
}

/** 分镜视频生成参数（清晰度 / 时长 / 画幅） */
export interface ShotGenOptions {
  resolution: '480p' | '540p' | '720p' | '1080p' | '4k'
  imageResolution?: '1K' | '1.5K' | '2K' | '4K'
  /** 时长（秒） */
  duration: number
  ratio: '16:9' | '9:16' | '4:3' | '1:1'
  imageModel: ImageModelId
  videoModel: VideoModelId
  /** 视频是否生成背景音。 */
  generateAudio?: boolean
  /** 视频是否添加供应商水印。 */
  watermark?: boolean
  /** H3 生成模式；当前产品不开放尾帧模式。 */
  h3Mode?: 'auto' | 'text' | 'first_frame' | 'first_last' | 'reference'
  /** H3 I2VA/FL2VA 显式首帧；留空时使用当前场景图。 */
  h3FirstFrameUrl?: string
  /** H3 FL2VA 显式尾帧。 */
  h3LastFrameUrl?: string
  /** H3 Ref2VA 额外参考图片（与场景、人物图片合计最多6张）。 */
  referenceImageUrls?: string[]
  /** H3 Ref2VA 可选参考视频（最多1段，时长2–15秒）。 */
  referenceVideoUrls?: string[]
  /** H3 Ref2VA 可选参考音频（最多3段，同类型总时长≤15秒）。 */
  referenceAudioUrls?: string[]
  h3AudioUsage?: 'reference' | 'reuse' | 'generated' | 'mute'
  /** 人物镜的结构化构成；shotType 仍保持粗粒度以兼容历史数据。 */
  characterComposition?: {
    count: number
    countLabel: string
    demographicLabel: string
    label: string
    protagonists?: string[]
  }
  segmentType?: 'lyric' | 'intro' | 'interlude' | 'outro'
  timelineLabel?: string
  /** 时间轴原始时长（秒，未归一化） */
  sourceDuration?: number
  gapBefore?: number
  gapAfter?: number
  gapAfterAllocation?: 'current' | 'next' | 'none'
  /** 时间轴素材时长（秒） */
  materialDuration?: number
  /** ASS 大纲状态：pending=待生成 / ready=已生成 / failed=所在场景段生成失败 */
  outlineStatus?: 'pending' | 'ready' | 'failed'
  /** 所属场景段序号（第一轮场景规划结果） */
  sceneIndex?: number
  /** ASS 大场景为各角色规划的本场服装；切换大场景时必须换装。 */
  wardrobeByCharacter?: Record<string, string>
}

/** 脚本行（每一条 = 一个分镜） */
export interface ScriptLine {
  id: string
  /** 脚本来源；通用分镜不包含歌词与翻译 */
  source?: 'ass' | 'general' | 'general_random' | 'manual' | 'creative'
  /** 通用分镜的镜头类型 */
  shotType?: 'empty' | 'character' | 'random' | 'creative'
  /** 脚本规划时长（秒），不等同于单次视频生成时长 */
  plannedDuration?: number
  /** ASS 时间轴起止时间（秒） */
  start?: number
  end?: number
  /** 当前分镜歌词 */
  lyrics: string
  /** 歌词中文翻译（歌词非中文时展示在歌词下方） */
  lyricsZh?: string
  /** 场景提示词（生成分镜的背景场景） */
  scenePrompt: string
  /** 分镜提示词（镜头运动、角色表演等，与场景、角色一起生成视频片段） */
  shotPrompt: string
  /** 创意分镜中用户最初提交的目标描述。 */
  originalPrompt?: string
  /** 经模型优化且允许用户继续编辑的当前提示词。 */
  optimizedPrompt?: string
  /** 已持久化到 TOS 的创意参考素材。 */
  referenceMedia?: CreativeReferenceMedia[]
  optimizerProvider?: 'gemini' | 'minimax' | ''
  optimizationTaskId?: string
  /** 出演该分镜的数字人（从全局角色阵容中挑选，可为空 = 空镜头，也可多个） */
  digitalHumanIds: string[]
  voice: VoiceInfo
  scene: SceneInfo
  shot: ShotInfo
  /** 分镜视频生成参数（未设置时使用默认值） */
  shotOptions?: ShotGenOptions
  /** 是否手动添加的分镜（仅手动添加的分镜允许删除，脚本生成的分镜不可删） */
  manual?: boolean
  generationStatus?: 'pending' | 'running' | 'succeeded' | 'failed'
  generationError?: string
  /** 面向用户的简短错误分类；完整脱敏异常保留在 generationError。 */
  generationErrorSummary?: string
  /** 最近一次提示词生成工单，便于用户复制后排障。 */
  generationJobId?: string
  /** 最近一次提示词工单创建时间，用于长任务状态刷新入口。 */
  generationStartedAt?: string
  generationFailedAt?: string
  generationAttempt?: number
}

export interface CreativeReferenceMedia {
  kind: 'image' | 'video' | 'audio'
  url: string
  thumbnailUrl?: string
  name: string
  mimeType: string
  role?: string
}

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

/** 时间轴片段 */
export interface TimelineClip {
  lineId: string
  index: number
  start: number
  duration: number
}

/** 合成状态 */
export interface SynthesisState {
  status: 'idle' | MaterialExport['status']
  progress: number
  stage?: string
  videoUrl?: string
  error?: string
}

export interface MaterialExport {
  kind?: 'materials' | 'video' | 'project_materials'
  metadata?: {
    downloadFilename?: string
    projectBatchId?: string
    cancelRequestedAt?: string
    width?: number
    height?: number
    duration?: number
    fps?: number
    thumbnailUrl?: string
  }
  id: string
  taskId: string
  jobId?: string
  status: 'queued' | 'running' | 'cancelling' | 'ready' | 'failed' | 'cancelled'
  progress: number
  stage: string
  totalAssets: number
  processedAssets: number
  totalBytes: number
  processedBytes: number
  archiveSize?: number
  archiveUrl?: string
  error?: string
  createdAt: string
  updatedAt: string
}

/** 管理后台侧边导航菜单项 */
export interface AdminNavItem {
  key: string
  label: string
}

/** 管理后台侧边导航分组（两级结构：组 → 菜单项） */
export interface AdminNavGroup {
  key: string
  label: string
  items: AdminNavItem[]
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
