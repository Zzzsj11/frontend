import { computed, ref } from 'vue'
import { useProjectStore } from '../stores/project'
import type { ShotAsset } from '../types'
export function useShotEditorPreview() {
  const store = useProjectStore()
  // 分镜预览：当前选用片段的视频 / 封面
  const shotVideo = computed(() => {
    const line = store.editingLine
    return line ? store.videoOf(line) : undefined
  })
  const shotCover = computed(() => {
    const line = store.editingLine
    return line ? store.coverOf(line) : undefined
  })
  const currentShotAsset = computed(() => {
    const line = store.editingLine
    return (
      line?.shot.assets.find((asset) => asset.id === line.shot.currentAssetId) ||
      line?.shot.assets[0]
    )
  })
  /** 历史版本总数（含未懒加载的），用于「N 版」徽章 */
  const shotAssetTotal = computed(() => {
    const line = store.editingLine
    return line ? (line.shot.assetCount ?? line.shot.assets.length) : 0
  })

  /** 弹出预览中的视频片段（点击缩略图时选用并预览） */
  const previewAsset = ref<ShotAsset | null>(null)
  const previewIndex = ref(0)

  const pickAsset = async (asset: ShotAsset, index: number) => {
    const line = store.editingLine
    if (!line) return
    if (!(await store.selectShotAsset(line.id, asset.id)) || store.editingLine?.id !== line.id)
      return
    previewAsset.value = asset
    previewIndex.value = index
  }

  const closePreview = () => {
    previewAsset.value = null
  }

  // 当前片段只预览播放，不改变版本选择或编辑草稿。
  const previewCurrentAsset = () => {
    if (currentShotAsset.value) {
      previewAsset.value = currentShotAsset.value
      previewIndex.value = Math.max(
        0,
        store.editingLine?.shot.assets.findIndex(
          (asset) => asset.id === currentShotAsset.value?.id,
        ) ?? 0,
      )
      return true
    }
    return false
  }

  return {
    shotVideo,
    shotCover,
    shotAssetTotal,
    previewAsset,
    previewIndex,
    pickAsset,
    closePreview,
    previewCurrentAsset,
  }
}
