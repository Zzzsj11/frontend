/** Archived media and generated content visible to the job owner. Old records may omit optional fields. */
interface ImageResult {
  urls?: string[]
  thumbnailUrls?: string[] | null
}
interface VideoResult {
  assetId?: string
  videoUrl: string
  coverUrl?: string | null
  coverThumbnailUrl?: string | null
  duration: number
  actualWidth?: number
  actualHeight?: number
  actualDuration?: number
  fps?: number
  codec?: string
  fileSize?: number
}
interface OutlineResult {
  taskId: string
  storyBibleVersion?: string
}
interface ExportResult {
  exportId: string
  archiveUrl?: string
  archiveSize?: number
}
export interface GenerationResults {
  image: ImageResult
  video: VideoResult
  storyboard_line: { scenePrompt: string; shotPrompt: string; digitalHumanIds?: string[] }
  ass_outline: OutlineResult
  general_outline: OutlineResult
  ass_segment_retry: { taskId: string; sceneIndex: number; shotStart: number; shotCount: number }
  chat: { sessionId: string }
  prompt_optimization: { optimizationTaskId: string }
  export: ExportResult
  mv_export: ExportResult
  billing_reconcile: {
    processed: number
    priced: number
    failed: number
    total?: number
    excluded?: number
    unpriced?: number
    expired?: number
    noUsage?: number
    platformRefreshed?: number
    platformDeferred?: number
  }
}
