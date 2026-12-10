/** 管理后台列表行：各 tab 返回列不一致，未建模的列由 columns 动态渲染 */
export interface AdminRow {
  id?: string
  model?: string
  status?: string
  stale?: boolean
  providerTaskId?: string
  dailyChatLimit?: number
  dailyImageLimit?: number
  dailyVideoLimit?: number
  adminRoleCodes?: string[]
  isSuperAdmin?: boolean
  [key: string]: unknown
}
/** 仪表盘与分页响应（users/models 等 tab 直接返回数组，见 rows） */
export interface AdminData {
  total?: number
  items?: AdminRow[]
  nextCursor?: string | null
  users?: number
  projects?: number
  jobs?: number
  systemHumans?: number
  errors?: number
  usage?: { totalTokens?: number; inputTokens?: number; outputTokens?: number }
  jobStatuses?: unknown
}

export type ListTab =
  'users' | 'projects' | 'jobs' | 'models' | 'errors' | 'audit' | 'llm' | 'requests'
