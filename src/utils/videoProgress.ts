import type { ScriptLine, VideoProgress } from '../types'

export function videoProgress(lines: ScriptLine[]): VideoProgress {
  return {
    total: lines.length,
    completed: lines.filter(
      ({ shot }) => shot.assets.some((asset) => asset.videoUrl) || (shot.assetCount ?? 0) > 0,
    ).length,
  }
}
