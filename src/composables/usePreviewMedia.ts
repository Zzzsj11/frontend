import { computed, nextTick, onBeforeUnmount, useTemplateRef, watch } from 'vue'
import { useProjectStore } from '../stores/project'

export function usePreviewMedia() {
  const store = useProjectStore()
  const audioRef = useTemplateRef<HTMLAudioElement>('audioRef')
  const videoRef = useTemplateRef<HTMLVideoElement>('videoRef')
  /** 当前分镜的真实视频（有则直接播视频） */
  const currentVideoUrl = computed(() => {
    const line = store.currentLine
    return line ? store.videoOf(line) : undefined
  })

  /** 当前应展示的分镜图（视频封面 > 场景底图） */
  const currentImage = computed(() => {
    const line = store.currentLine
    return line ? store.coverOf(line) : undefined
  })

  /** 拖动期间 video.currentTime 回设的节流时间戳（~120ms） */
  let lastScrubSeekAt = 0

  /** 同步视频元素：播放状态/切片时对齐片段内偏移并播放或暂停；force 用于拖动松手后的精确对齐 */
  const syncVideo = (force = false) => {
    const video = videoRef.value
    if (!video) return
    const clip = store.currentClip
    if (clip) {
      const timed = store.activeStoryboardType === 'ass' && store.projectAudio
      const rate =
        timed && video.duration > 0 && Number.isFinite(video.duration) && clip.duration > 0
          ? Math.max(2 / 3, Math.min(1, video.duration / clip.duration))
          : 1
      video.playbackRate = rate
      const offset = Math.max(0, store.currentTime - clip.start) * rate
      if (Math.abs(video.currentTime - offset) > 0.15) {
        const now = performance.now()
        // 拖动中连续 seek 会触发解码风暴：~120ms 节流；松手（force）或正常播放立即对齐
        if (!store.scrubbing || force || now - lastScrubSeekAt >= 120) {
          video.currentTime = offset
          lastScrubSeekAt = now
        }
      }
    }
    // 生成视频按产品约定始终作为无声视频审核，避免供应商意外音轨与歌曲叠加。
    video.muted = true
    if (store.isPlaying) {
      video.play().catch(() => {})
    } else {
      video.pause()
    }
  }

  // 视频元素挂载/卸载（v-if 切换）时向 store 登记：播放中主时钟以视频真实进度回写
  watch(videoRef, (el) => store.registerVideoEl(el ?? null), { flush: 'post' })

  // 拖动松手后精确对齐一次视频画面帧
  watch(
    () => store.scrubbing,
    (scrubbing, was) => {
      if (was && !scrubbing) syncVideo(true)
    },
  )

  watch(
    () => [store.isPlaying, store.currentClip?.lineId, currentVideoUrl.value] as const,
    () => syncVideo(),
    { flush: 'post' },
  )

  // 暂停状态下拖动进度/时间轴时，同步视频画面帧
  watch(
    () => store.currentTime,
    () => {
      if (!store.isPlaying) syncVideo()
    },
  )

  const currentVoiceUrl = computed(() => {
    const line = store.currentLine
    return line?.voice.status === 'done' ? line.voice.url : undefined
  })

  /** 项目级审核音轨优先；未启用时保留原有逐镜配音播放能力。 */
  const syncReviewAudio = () => {
    const audio = audioRef.value
    const asset = store.projectAudio
    if (!audio) return
    const useReviewAudio = Boolean(asset && store.audioTrackVisible)
    const voiceUrl = currentVoiceUrl.value
    if (!useReviewAudio && !voiceUrl) {
      audio.pause()
      return
    }
    const url = useReviewAudio ? asset!.url : voiceUrl!
    if (audio.getAttribute('src') !== url) audio.src = url
    const clip = store.currentClip
    const audioTime = useReviewAudio
      ? store.currentTime - store.audioOffsetSeconds
      : Math.max(0, store.currentTime - (clip?.start ?? 0))
    const duration = useReviewAudio ? asset!.duration : (store.currentLine?.voice.duration ?? 0)
    const inRange = audioTime >= 0 && (duration <= 0 || audioTime < duration)
    audio.volume = store.muted ? 0 : store.volume
    if (inRange && Math.abs(audio.currentTime - audioTime) > (store.scrubbing ? 0.05 : 0.3)) {
      audio.currentTime = audioTime
    }
    if (store.isPlaying && inRange) audio.play().catch(() => {})
    else audio.pause()
  }

  watch(
    () =>
      [
        store.isPlaying,
        store.projectAudio?.url,
        store.audioTrackVisible,
        store.audioOffsetSeconds,
        currentVoiceUrl.value,
      ] as const,
    syncReviewAudio,
    { flush: 'post' },
  )

  watch(() => store.currentTime, syncReviewAudio)

  watch(
    () => [store.volume, store.muted] as const,
    ([v, m]) => {
      if (audioRef.value) audioRef.value.volume = m ? 0 : v
      if (videoRef.value) videoRef.value.muted = true
    },
  )

  // 真实视频播完时按统一时间轴接续下一镜；末尾遵循循环播放设置。
  const onVideoEnded = () => {
    const video = videoRef.value
    const clip = store.currentClip
    if (!video || !clip || !store.isPlaying || store.scrubbing || !currentVideoUrl.value) return
    // 切换 src 时迟到的旧片段事件不能跳过新片段。
    if (video.currentSrc !== new URL(currentVideoUrl.value, window.location.href).href) return
    const end = clip.start + clip.duration
    const range = store.playRange
    if (end >= range.end) {
      if (store.playMode.loop) store.seek(range.start)
      else {
        store.seek(range.end)
        store.pause()
      }
    } else store.seek(end)
    void nextTick(() => syncVideo(true))
  }

  onBeforeUnmount(() => store.registerVideoEl(null))
  return { currentVideoUrl, currentImage, syncVideo, onVideoEnded }
}
