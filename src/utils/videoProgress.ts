import type { ScriptLine, VideoProgress } from '../types'

export function hasAvailableVideo({ shot }: ScriptLine): boolean {
  return (shot.availableVideoCount ?? 0) > 0 || shot.assets.some((asset) => Boolean(asset.videoUrl))
}

export function needsBatchVideo(line: ScriptLine): boolean {
  return (
    line.generationStatus === 'succeeded' &&
    !hasAvailableVideo(line) &&
    !['manual_review', 'auto_reconciling'].includes(line.shot.generationPhase || '')
  )
}

export function videoProgress(lines: ScriptLine[]): VideoProgress {
  return { total: lines.length, completed: lines.filter(hasAvailableVideo).length }
}
