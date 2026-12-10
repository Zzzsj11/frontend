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

/** 时间轴片段 */
export interface TimelineClip {
  lineId: string
  index: number
  start: number
  duration: number
}
