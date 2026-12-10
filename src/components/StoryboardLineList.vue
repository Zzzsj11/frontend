<script setup lang="ts">
import { computed, ref, watch, nextTick } from 'vue'
import { useProjectStore } from '../stores/project'
import ScriptLineItem from './ScriptLine.vue'
import AppIcon from './AppIcon.vue'
import { PROJECT_TASK_MAX_VIDEOS } from '../generationConstraints'
const store = useProjectStore()
const lineListRef = ref<HTMLDivElement>()
const addingSingleVideo = ref(false)
const videoLimitReached = computed(() => store.lines.length >= PROJECT_TASK_MAX_VIDEOS)

const afterBrowserLayout = () =>
  new Promise<void>((resolve) => {
    window.requestAnimationFrame(() => window.requestAnimationFrame(() => resolve()))
  })

/** 底部新增单条视频后，将已有滚动条的分镜列表滚到最底部，露出新条目。 */
const addSingleVideo = async () => {
  addingSingleVideo.value = true
  try {
    await store.addLine()
    await nextTick()
    // nextTick 只保证 DOM 已更新；再等两帧让浏览器完成 content-visibility 行的高度计算。
    await afterBrowserLayout()
    const list = lineListRef.value
    if (!list) return
    list.scrollTo({ top: list.scrollHeight, behavior: 'smooth' })
  } finally {
    addingSingleVideo.value = false
  }
}

const focusNextFailedLine = async () => {
  const failed = store.lines.filter((line) => line.generationStatus === 'failed')
  if (!failed.length) return
  const currentIndex = failed.findIndex((line) => line.id === store.selectedLineId)
  const lineId = failed[(currentIndex + 1) % failed.length].id
  store.selectLine(lineId)
  await nextTick()
  const list = lineListRef.value
  const item = list?.querySelector<HTMLElement>(`[data-line-id="${lineId}"]`)
  if (!list || !item) return
  const listRect = list.getBoundingClientRect()
  const itemRect = item.getBoundingClientRect()
  list.scrollTo({
    top: list.scrollTop + itemRect.top - listRect.top - (list.clientHeight - itemRect.height) / 2,
    behavior: 'smooth',
  })
}

/** 时间线或其他入口选中不可见分镜时，将对应卡片平滑滚动到列表中央 */
watch(
  () => store.selectedLineId,
  async (lineId) => {
    if (!lineId || addingSingleVideo.value) return
    await nextTick()
    const list = lineListRef.value
    const item = list?.querySelector<HTMLElement>(`[data-line-id="${lineId}"]`)
    if (!list || !item) return
    const listRect = list.getBoundingClientRect()
    const itemRect = item.getBoundingClientRect()
    const outsideView = itemRect.top < listRect.top || itemRect.bottom > listRect.bottom
    if (!outsideView) return
    list.scrollTo({
      top: list.scrollTop + itemRect.top - listRect.top - (list.clientHeight - itemRect.height) / 2,
      behavior: 'smooth',
    })
  },
)

// HTML5 拖拽排序
const dragIndex = ref(-1)
const overIndex = ref(-1)

const onDragStart = (index: number, e: DragEvent) => {
  dragIndex.value = index
  e.dataTransfer!.effectAllowed = 'move'
}
const onDragOver = (index: number, e: DragEvent) => {
  e.preventDefault()
  overIndex.value = index
}
const onDrop = (index: number) => {
  if (dragIndex.value >= 0) store.moveLine(dragIndex.value, index)
  dragIndex.value = -1
  overIndex.value = -1
}
const onDragEnd = () => {
  dragIndex.value = -1
  overIndex.value = -1
}
defineExpose({ focusNextFailedLine })
</script>

<template>
  <div ref="lineListRef" class="line-list">
    <div v-if="store.songSwitching" class="task-loading" role="status">
      <span class="spinner" />
      正在载入子任务…
    </div>
    <div
      v-for="(line, index) in store.lines"
      :key="line.id"
      class="line-wrapper"
      :data-line-id="line.id"
      :class="{ 'drag-over': overIndex === index && dragIndex !== index }"
      draggable="true"
      @dragstart="onDragStart(index, $event)"
      @dragover="onDragOver(index, $event)"
      @drop="onDrop(index)"
      @dragend="onDragEnd"
    >
      <ScriptLineItem :line="line" :index="index" />
    </div>

    <p v-if="!store.songSwitching && store.lines.length === 0" class="empty-tip">
      暂无视频，可点击下方【单个视频】、【创意视频】或顶部三种分镜入口开始创作
    </p>
  </div>

  <footer class="editor-footer">
    <button
      class="btn-add"
      :disabled="!store.activeTaskId || addingSingleVideo || videoLimitReached"
      @click="addSingleVideo"
    >
      <AppIcon name="plus" :size="14" />
      单个视频
    </button>
    <button class="btn-add" :disabled="videoLimitReached" @click="store.openCreative()">
      <AppIcon name="sparkles" :size="14" />
      创意视频
    </button>
    <span v-if="videoLimitReached" class="video-limit-tip" role="status">
      每个子项目最多可创建 {{ PROJECT_TASK_MAX_VIDEOS }} 条视频
    </span>
  </footer>
</template>

<style scoped>
.task-loading {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  min-height: 160px;
  color: var(--text-muted);
  font-size: var(--font-sm);
}
.line-list {
  flex: 1;
  height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-top: 14px;
  padding-right: 4px;
  min-height: 0;
}
.line-wrapper {
  /* P3a：屏外行跳过布局/绘制；auto 记住已渲染行真实高度，104px 仅是未渲染行的滚动条估算 */
  content-visibility: auto;
  contain-intrinsic-size: auto 104px;
}
.line-wrapper.drag-over {
  outline: 2px dashed var(--primary);
  outline-offset: 2px;
  border-radius: var(--radius-md);
}
.empty-tip {
  color: var(--text-secondary);
  text-align: center;
  margin-top: 60px;
  font-size: var(--font-md);
}
.editor-footer {
  display: flex;
  justify-content: center;
  align-items: center;
  gap: 10px;
  padding-top: 14px;
}
.btn-add {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border: 1px dashed var(--border-dark);
  border-radius: var(--radius-sm);
  background: var(--surface);
  color: var(--text);
  padding: 8px 28px;
  font-size: var(--font-md);
  cursor: pointer;
  transition:
    border-color 0.15s,
    color 0.15s;
}
.btn-add:hover:not(:disabled) {
  border-color: var(--primary);
  color: var(--primary);
}
.btn-add:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.video-limit-tip {
  color: var(--text-secondary);
  font-size: var(--font-sm);
}
</style>
