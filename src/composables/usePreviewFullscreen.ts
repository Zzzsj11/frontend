import { onBeforeUnmount, onMounted, ref, useTemplateRef, watch } from 'vue'
import { useProjectStore } from '../stores/project'

export function usePreviewFullscreen() {
  const store = useProjectStore()
  const previewRef = useTemplateRef<HTMLDivElement>('previewRef')
  // 全屏状态：全屏元素是 .preview，外部控制条不可见，需在画面内叠加悬浮控制条
  const isFullscreen = ref(false)
  const fsControlsVisible = ref(true)
  let fsHideTimer: ReturnType<typeof window.setTimeout> | undefined
  let pointerInControls = false
  const clearFsHideTimer = () => {
    if (fsHideTimer !== undefined) window.clearTimeout(fsHideTimer)
    fsHideTimer = undefined
  }
  const showFsControls = () => {
    clearFsHideTimer()
    fsControlsVisible.value = true
  }
  const scheduleFsControlsHide = () => {
    clearFsHideTimer()
    if (!isFullscreen.value || store.scrubbing) return
    fsHideTimer = window.setTimeout(() => {
      fsControlsVisible.value = false
      fsHideTimer = undefined
    }, 3000)
  }
  const onControlsEnter = () => {
    pointerInControls = true
    showFsControls()
  }
  const onControlsLeave = () => {
    pointerInControls = false
    scheduleFsControlsHide()
  }
  const onControlsFocusOut = () => {
    if (!pointerInControls) scheduleFsControlsHide()
  }
  // 拖动进度条跨出底部区域时，先保留控制条，松手后再计时。
  watch(
    () => store.scrubbing,
    (scrubbing) => {
      if (!isFullscreen.value) return
      if (scrubbing) showFsControls()
      else if (!pointerInControls) scheduleFsControlsHide()
    },
  )

  // 记录进入全屏前的“单个分镜”模式，退出时还原
  let prevSingle = store.playMode.single
  const onFsChange = () => {
    const nowFs = document.fullscreenElement === previewRef.value
    if (nowFs && !isFullscreen.value) {
      // 全屏始终连续播放整个子项目，保持当前位置和播放/暂停状态。
      prevSingle = store.playMode.single
      store.setPlayMode('single', false)
    } else if (!nowFs && isFullscreen.value) {
      // 退出全屏：还原原播放模式
      store.setPlayMode('single', prevSingle)
    }
    isFullscreen.value = nowFs
    pointerInControls = false
    showFsControls()
    if (nowFs) scheduleFsControlsHide()
  }
  onMounted(() => document.addEventListener('fullscreenchange', onFsChange))
  onBeforeUnmount(() => {
    clearFsHideTimer()
    document.removeEventListener('fullscreenchange', onFsChange)
    // 若卸载时仍在全屏，恢复播放模式，避免残留全屏播放模式
    if (isFullscreen.value) store.setPlayMode('single', prevSingle)
  })

  const toggleFullscreen = () => {
    if (document.fullscreenElement) {
      document.exitFullscreen()
    } else {
      previewRef.value?.requestFullscreen()
    }
  }
  return {
    isFullscreen,
    fsControlsVisible,
    onControlsEnter,
    onControlsLeave,
    onControlsFocusOut,
    showFsControls,
    toggleFullscreen,
  }
}
