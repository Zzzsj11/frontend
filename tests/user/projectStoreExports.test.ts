import { beforeEach, describe, expect, it } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useProjectStore } from '../../src/stores/project'
import type { MaterialExport } from '../../src/types'

describe('material export progress display', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('keeps the persisted progress while the backend is stalled', () => {
    const store = useProjectStore()
    store.activeTaskId = 'task-1'
    store._upsertMaterialExport({
      id: 'exp-1',
      taskId: 'task-1',
      jobId: 'job-exp-1',
      status: 'running',
      progress: 40,
      stage: '正在下载素材',
      totalAssets: 2,
      processedAssets: 1,
      totalBytes: 20,
      processedBytes: 10,
      createdAt: new Date(Date.now() - 30_000).toISOString(),
      // 即使 25 秒未收到后端推送，也不虚构进度，避免下一次真实快照到达时数字倒退。
      updatedAt: new Date(Date.now() - 25_000).toISOString(),
    })
    expect(store.synthesis.progress).toBe(40)
  })

  it('does not move backwards when an older or lower progress snapshot arrives', () => {
    const store = useProjectStore()
    store.activeTaskId = 'task-1'
    const snapshot = (progress: number, updatedAt: string): MaterialExport => ({
      id: 'exp-monotonic',
      taskId: 'task-1',
      jobId: 'job-exp-monotonic',
      status: 'running',
      progress,
      stage: '正在下载素材',
      totalAssets: 19,
      processedAssets: 8,
      totalBytes: 74_000_000,
      processedBytes: 32_000_000,
      createdAt: '2026-08-17T09:13:34Z',
      updatedAt,
    })

    store._upsertMaterialExport(snapshot(58, '2026-08-17T09:14:10Z'))
    store._upsertMaterialExport(snapshot(42, '2026-08-17T09:14:09Z'))
    expect(store.synthesis.progress).toBe(58)

    store._upsertMaterialExport(snapshot(45, '2026-08-17T09:14:11Z'))
    expect(store.synthesis.progress).toBe(58)
  })

  it('does not creep a finished export', () => {
    const store = useProjectStore()
    store.activeTaskId = 'task-1'
    store._upsertMaterialExport({
      id: 'exp-2',
      taskId: 'task-1',
      jobId: 'job-exp-2',
      status: 'ready',
      progress: 100,
      stage: '导出完成',
      totalAssets: 2,
      processedAssets: 2,
      totalBytes: 20,
      processedBytes: 20,
      createdAt: new Date(Date.now() - 60_000).toISOString(),
      updatedAt: new Date(Date.now() - 60_000).toISOString(),
      archiveUrl: 'https://tos.test/export.zip',
    })
    expect(store.synthesis.progress).toBe(100)
    expect(store.synthesis.videoUrl).toBe('https://tos.test/export.zip')
  })
})
