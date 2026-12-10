import type { CreativeReferenceMedia } from '../types'

export type CreativeGenerationMode = 'text' | 'first_frame' | 'first_last' | 'reference'

export const creativeMediaCounts = (media: CreativeReferenceMedia[]) => ({
  image: media.filter((item) => item.kind === 'image').length,
  video: media.filter((item) => item.kind === 'video').length,
  audio: media.filter((item) => item.kind === 'audio').length,
})

export const creativeModeReady = (
  mode: CreativeGenerationMode,
  media: CreativeReferenceMedia[],
  limits = { image: 6, video: 1, audio: 3, total: 10, audioRequiresVisual: false },
): boolean => {
  const { image: images, video: videos, audio: audios } = creativeMediaCounts(media)
  if (mode === 'text') return true
  if (mode === 'first_frame') return images === 1 && videos === 0 && audios === 0
  if (mode === 'first_last') return images === 2 && videos === 0 && audios === 0
  return (
    media.length > 0 &&
    images <= limits.image &&
    videos <= limits.video &&
    audios <= limits.audio &&
    media.length <= limits.total &&
    (!limits.audioRequiresVisual || audios === 0 || images + videos > 0)
  )
}

export const creativeReferences = (
  mode: CreativeGenerationMode,
  media: CreativeReferenceMedia[],
) => {
  const images = media.filter((item) => item.kind === 'image').map((item) => item.url)
  return {
    firstFrameUrl: mode === 'first_frame' || mode === 'first_last' ? images[0] : undefined,
    lastFrameUrl: mode === 'first_last' ? images[1] : undefined,
    imageUrls: mode === 'reference' ? images : [],
    videoUrls:
      mode === 'reference'
        ? media.filter((item) => item.kind === 'video').map((item) => item.url)
        : [],
    audioUrls:
      mode === 'reference'
        ? media.filter((item) => item.kind === 'audio').map((item) => item.url)
        : [],
  }
}
