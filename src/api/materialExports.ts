import type { MaterialExport } from '../types'
import { apiRequest } from './client'
import { readJsonEvents } from './streamJson'

export const exportVideo = (taskId: string) =>
  apiRequest<MaterialExport>(`/tasks/${taskId}/video-exports`, { method: 'POST' })

export const exportMaterials = (taskId: string) =>
  apiRequest<MaterialExport>(`/tasks/${taskId}/material-exports`, { method: 'POST' })

export const exportProjectMaterials = (projectId: string, signal: AbortSignal) =>
  apiRequest<MaterialExport[]>(
    `/projects/${projectId}/material-exports`,
    { method: 'POST', signal },
    true,
    [409, 429],
  )

export const fetchProjectMaterialExports = (projectId: string, signal: AbortSignal) =>
  apiRequest<MaterialExport[]>(
    `/projects/${projectId}/material-exports?include_active_bundle=true&include_cancelled_bundle=true`,
    {
      signal,
      headers: { 'X-Polling': '1' },
    },
  )

export const cancelProjectMaterialExports = (
  projectId: string,
  batchId: string,
  signal: AbortSignal,
) =>
  apiRequest<MaterialExport[]>(
    `/projects/${projectId}/material-exports/${encodeURIComponent(batchId)}/cancel`,
    { method: 'POST', signal },
  )

export const bundleProjectMaterials = (projectId: string, signal: AbortSignal) =>
  apiRequest<MaterialExport>(
    `/projects/${projectId}/material-exports/bundle`,
    { method: 'POST', signal },
    true,
    [409, 429],
  )

export const materialDownload = (exportId: string, signal?: AbortSignal) =>
  apiRequest<{ url: string }>(`/material-exports/${encodeURIComponent(exportId)}/download`, {
    signal,
  })

export const fetchMaterialExports = (taskId: string) =>
  apiRequest<MaterialExport[]>(`/tasks/${taskId}/material-exports`)

export const fetchMaterialExport = (exportId: string, signal?: AbortSignal) =>
  apiRequest<MaterialExport>(`/material-exports/${exportId}`, {
    signal,
    headers: { 'X-Polling': '1' },
  })

export async function streamMaterialExport(
  exportId: string,
  onExport: (item: MaterialExport) => void,
  signal?: AbortSignal,
): Promise<void> {
  for await (const payload of readJsonEvents<{ type: string; export: MaterialExport }>(
    `/material-exports/${exportId}/events`,
    signal,
  )) {
    if (payload?.type === 'export' && payload.export && typeof payload.export.id === 'string')
      onExport(payload.export)
  }
}
