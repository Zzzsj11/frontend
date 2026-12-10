import type { ImageModelId, VideoModelId } from '../generationModels'

export type GenStatus = 'none' | 'generating' | 'done' | 'failed'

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
  /** 含有效视频 URL 的未删除版本数，包含未加载的历史记录。 */
  availableVideoCount?: number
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
