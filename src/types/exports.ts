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
