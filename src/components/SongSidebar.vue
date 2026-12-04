<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref, watch } from 'vue'
import { useProjectStore } from '../stores/project'
import type { SongProject, SongTask } from '../types'
import { taskStatusAlert, taskStatusLabel } from '../taskStatus'
import AppIcon from './AppIcon.vue'
import ProjectMaterialActions from './ProjectMaterialActions.vue'
import { videoProgress } from '../utils/videoProgress'
import { fetchSongProjects } from '../api/domain'
import { currentSession } from '../api/client'
import { reportApiError } from '../errorBus'
import { confirmDialog } from '../composables/useConfirmDialog'

const store = useProjectStore()

// ---------- 拖拽排序 ----------
const dragKind = ref<'song' | 'task' | null>(null)
const dragSongId = ref<string | null>(null)
const dragOverIndex = ref<number | null>(null)

const onSongDragStart = (e: DragEvent, song: SongProject) => {
  if (editingSongId.value) return
  dragKind.value = 'song'
  dragSongId.value = song.id
  e.dataTransfer!.effectAllowed = 'move'
  e.dataTransfer!.setData('text/plain', song.id)
}
const onSongDragOver = (e: DragEvent, index: number) => {
  if (dragKind.value !== 'song') return
  e.preventDefault()
  dragOverIndex.value = index
}
const onSongDrop = async (e: DragEvent) => {
  e.preventDefault()
  const targetIndex = dragOverIndex.value
  dragOverIndex.value = null
  if (targetIndex === null) return
  if (dragKind.value !== 'song' || !dragSongId.value) return
  const fromId = dragSongId.value
  const newOrder = store.songProjects.map((s) => s.id)
  const fromIdx = newOrder.indexOf(fromId)
  const toIdx = targetIndex
  if (fromIdx >= 0 && toIdx >= 0 && fromIdx !== toIdx) {
    newOrder.splice(fromIdx, 1)
    newOrder.splice(toIdx, 0, fromId)
    await store.reorderSongProjects(newOrder)
  }
  dragKind.value = null
  dragSongId.value = null
}
const onSongDragEnd = () => {
  dragOverIndex.value = null
}

const onTaskDragStart = (e: DragEvent, songId: string, task: SongTask) => {
  if (editingTaskId.value) return
  dragKind.value = 'task'
  dragSongId.value = songId
  e.dataTransfer!.effectAllowed = 'move'
  e.dataTransfer!.setData('text/plain', task.id)
}
const onTaskDragOver = (e: DragEvent, index: number) => {
  if (dragKind.value !== 'task') return
  e.preventDefault()
  dragOverIndex.value = index
}
const onTaskDrop = async (e: DragEvent, songId: string) => {
  e.preventDefault()
  const targetIndex = dragOverIndex.value
  dragOverIndex.value = null
  if (targetIndex === null) return
  if (dragKind.value !== 'task' || dragSongId.value !== songId) return
  const song = store.songProjects.find((s) => s.id === songId)
  if (!song) return
  const draggedId = e.dataTransfer!.getData('text/plain')
  const newOrder = song.tasks.map((t) => t.id)
  const fromIdx = newOrder.indexOf(draggedId)
  const toIdx = targetIndex
  if (fromIdx >= 0 && toIdx >= 0 && fromIdx !== toIdx) {
    newOrder.splice(fromIdx, 1)
    newOrder.splice(toIdx, 0, draggedId)
    await store.reorderSongTasks(songId, newOrder)
  }
  dragKind.value = null
  dragSongId.value = null
}
const onTaskDragEnd = () => {
  dragOverIndex.value = null
}

/** 折叠的歌曲目录 id 集合（默认全部展开） */
const collapsed = ref<Set<string>>(new Set())
const toggleCollapse = (songId: string) => {
  const next = new Set(collapsed.value)
  next.has(songId) ? next.delete(songId) : next.add(songId)
  collapsed.value = next
}

// 新建歌曲项目：内联输入框
const creating = ref(false)
const newName = ref('')
const createBusy = ref(false)
const createError = ref('')
const submitCreate = async () => {
  const name = newName.value.trim()
  if (!name || createBusy.value || store.songProjectsLoading) return
  createBusy.value = true
  createError.value = ''
  try {
    const song = await store.createSongProject(name)
    const nextCollapsed = new Set(collapsed.value)
    nextCollapsed.delete(song.id)
    collapsed.value = nextCollapsed
    creating.value = false
    newName.value = ''
  } catch (err) {
    createError.value = err instanceof Error ? err.message : '创建失败，请稍后重试'
  } finally {
    createBusy.value = false
  }
}

const pickTask = (songId: string, taskId: string) => {
  if (store.songSwitching) return
  void store.selectSongTask(songId, taskId).catch((error) => {
    if (!(error instanceof DOMException && error.name === 'AbortError')) reportApiError(error)
  })
}

// 重命名输入框挂载时自动聚焦选中
const autoFocus = (el: unknown) => {
  if (el instanceof HTMLInputElement) {
    el.focus()
  }
}

// ---------- 歌曲项目(目录)：重命名 / 删除 ----------
const editingSongId = ref<string | null>(null)
const editingSongName = ref('')
const startRenameSong = (song: SongProject) => {
  editingSongId.value = song.id
  editingSongName.value = song.name
}
const commitRenameSong = () => {
  if (editingSongId.value) store.renameSongProject(editingSongId.value, editingSongName.value)
  editingSongId.value = null
}
const cancelRenameSong = () => {
  editingSongId.value = null
}
const removeSong = async (song: SongProject) => {
  if (
    await confirmDialog({
      title: '删除歌曲项目',
      message: `确定删除歌曲项目「${song.name}」？其下所有子项目将一并删除。`,
      confirmText: '删除',
      danger: true,
    })
  )
    await store.deleteSongProject(song.id).catch((error) => reportApiError(error))
}

// ---------- 子项目(任务)：重命名 / 删除 ----------
const editingTaskId = ref<string | null>(null)
const editingTaskName = ref('')
const startRenameTask = (task: SongTask) => {
  editingTaskId.value = task.id
  editingTaskName.value = task.title
}
const commitRenameTask = (songId: string) => {
  if (editingTaskId.value) store.renameSongTask(songId, editingTaskId.value, editingTaskName.value)
  editingTaskId.value = null
}
const cancelRenameTask = () => {
  editingTaskId.value = null
}
const removeTask = async (songId: string, task: SongTask) => {
  if (
    await confirmDialog({
      title: '删除子项目',
      message: `确定删除子项目「${task.title}」？`,
      confirmText: '删除',
      danger: true,
    })
  )
    await store.deleteSongTask(songId, task.id).catch((error) => reportApiError(error))
}

const startStoryboard = async (songId: string, type: 'ass' | 'general' | 'general_random') => {
  await store.selectSongTask(songId, null)
  if (type === 'ass') store.openMagic()
  else if (type === 'general') store.openGeneralStoryboard()
  else store.openRandomGeneralStoryboard()
}

watch(
  () => [store.activeTaskId, store.songSwitching, videoProgress(store.lines)] as const,
  ([taskId, switching, progress]) => {
    if (!taskId || switching || !store.taskScripts[taskId]) return
    const song = store.songProjects.find((entry) => entry.id === store.activeSongId)
    const task = song?.tasks.find((entry) => entry.id === taskId)
    if (task) task.videoProgress = progress
  },
  { flush: 'post' },
)

let timer: ReturnType<typeof setInterval>
let refreshing = false
async function refreshVideoProgress() {
  if (document.hidden || refreshing || store.songProjectsLoading || !store.songProjects.length)
    return
  const session = currentSession()
  refreshing = true
  try {
    const projects = await fetchSongProjects(true)
    if (session.aborted) return
    const progress = new Map(
      projects.flatMap((song) => song.tasks.map((task) => [task.id, task.videoProgress] as const)),
    )
    for (const song of store.songProjects) {
      for (const task of song.tasks) {
        if (task.id !== store.activeTaskId && progress.has(task.id))
          task.videoProgress = progress.get(task.id)
      }
    }
  } catch {
    // 保留上一次进度，下轮刷新继续更新。
  } finally {
    refreshing = false
  }
}

onMounted(() => {
  store.loadSongProjects()
  timer = setInterval(refreshVideoProgress, 30000)
})
onBeforeUnmount(() => clearInterval(timer))
</script>

<template>
  <aside class="panel song-sidebar">
    <div class="sidebar-top">
      <button
        class="create-btn"
        :disabled="store.songProjectsLoading"
        @click="creating = !creating"
      >
        <AppIcon name="plus" :size="14" />
        创建歌曲项目
      </button>

      <div v-if="creating" class="create-form">
        <input
          :ref="autoFocus"
          v-model="newName"
          class="create-input"
          placeholder="歌曲名称，回车创建"
          :disabled="createBusy"
          @keyup.enter="submitCreate"
          @keyup.esc="creating = false"
        />
        <button
          class="create-ok"
          :disabled="!newName.trim() || createBusy || store.songProjectsLoading"
          @click="submitCreate"
        >
          <span v-if="createBusy" class="spinner light" />
          <template v-else>创建</template>
        </button>
      </div>
      <p v-if="creating && createError" class="create-error">{{ createError }}</p>

      <div class="section-title">
        歌曲项目
        <span v-if="store.songSwitching" class="spinner side-spinner" />
      </div>
    </div>

    <div class="song-list">
      <div
        v-if="store.songProjectsLoading"
        class="sidebar-state skeleton-list"
        aria-label="正在加载歌曲项目"
      >
        <span v-for="i in 4" :key="i" class="skeleton-row" />
      </div>

      <div v-else-if="store.songProjectsError" class="sidebar-state">
        <AppIcon name="folder" :size="24" />
        <p>{{ store.songProjectsError }}</p>
        <button class="state-btn" @click="store.loadSongProjects()">重新加载</button>
      </div>

      <div v-else-if="!store.songProjects.length" class="sidebar-state">
        <AppIcon name="folder" :size="26" />
        <p>还没有歌曲项目</p>
        <button class="state-btn" @click="creating = true">创建第一个项目</button>
      </div>

      <div
        v-for="(song, index) in store.songProjects"
        v-show="!store.songProjectsLoading && !store.songProjectsError"
        :key="song.id"
        class="song-group"
      >
        <div
          class="song-folder"
          :class="{
            current: song.id === store.activeSongId,
            'drag-over': dragKind === 'song' && dragOverIndex === index,
          }"
          draggable="true"
          @dragstart="onSongDragStart($event, song)"
          @dragover="onSongDragOver($event, index)"
          @drop="onSongDrop($event)"
          @dragend="onSongDragEnd"
        >
          <input
            v-if="editingSongId === song.id"
            :ref="autoFocus"
            v-model="editingSongName"
            class="rename-input"
            @keyup.enter="commitRenameSong"
            @keyup.esc="cancelRenameSong"
            @blur="commitRenameSong"
            @click.stop
          />
          <template v-else>
            <button
              class="folder-main"
              :aria-expanded="!collapsed.has(song.id)"
              @click="toggleCollapse(song.id)"
            >
              <AppIcon
                name="chevron-right"
                :size="13"
                class="folder-chevron"
                :class="{ expanded: !collapsed.has(song.id) }"
              />
              <AppIcon name="folder" :size="14" />
              <span class="song-name">{{ song.name }}</span>
              <span v-if="song.artist" class="song-artist">{{ song.artist }}</span>
            </button>
            <span class="row-actions">
              <button class="row-act" title="重命名" @click.stop="startRenameSong(song)">
                <AppIcon name="edit" :size="12" />
              </button>
              <button class="row-act danger" title="删除" @click.stop="removeSong(song)">
                <AppIcon name="trash" :size="12" />
              </button>
            </span>
            <ProjectMaterialActions
              :project-id="song.id"
              :project-name="song.name"
              :should-restore-exports="
                song.hasActiveMaterialExports || song.hasCancelledMaterialExports
              "
            />
          </template>
        </div>

        <template v-if="!collapsed.has(song.id)">
          <div
            v-for="(task, tIndex) in song.tasks"
            :key="task.id"
            class="task-item"
            :class="{
              active: song.id === store.activeSongId && task.id === store.activeTaskId,
              'drag-over':
                dragKind === 'task' && dragSongId === song.id && dragOverIndex === tIndex,
            }"
            draggable="true"
            @dragstart="onTaskDragStart($event, song.id, task)"
            @dragover="onTaskDragOver($event, tIndex)"
            @drop="onTaskDrop($event, song.id)"
            @dragend="onTaskDragEnd"
          >
            <input
              v-if="editingTaskId === task.id"
              :ref="autoFocus"
              v-model="editingTaskName"
              class="rename-input task-rename"
              @keyup.enter="commitRenameTask(song.id)"
              @keyup.esc="cancelRenameTask"
              @blur="commitRenameTask(song.id)"
              @click.stop
            />
            <template v-else>
              <button
                class="task-main"
                :disabled="store.songSwitching"
                @click="pickTask(song.id, task.id)"
              >
                <span class="task-dot" />
                <span class="task-title" :title="task.title">{{ task.title }}</span>
                <span
                  v-if="task.videoProgress"
                  class="task-video-progress"
                  :class="{
                    completed:
                      task.videoProgress.total > 0 &&
                      task.videoProgress.completed === task.videoProgress.total,
                  }"
                >
                  {{
                    task.videoProgress.total > 0 &&
                    task.videoProgress.completed === task.videoProgress.total
                      ? '已完成'
                      : `未完成：${task.videoProgress.completed}/${task.videoProgress.total}`
                  }}
                </span>
                <span
                  v-if="taskStatusLabel(task.status)"
                  class="task-status"
                  :class="{ alert: taskStatusAlert(task.status) }"
                  >{{ taskStatusLabel(task.status) }}</span
                >
              </button>
              <span class="row-actions">
                <button class="row-act" title="重命名" @click.stop="startRenameTask(task)">
                  <AppIcon name="edit" :size="12" />
                </button>
                <button class="row-act danger" title="删除" @click.stop="removeTask(song.id, task)">
                  <AppIcon name="trash" :size="12" />
                </button>
              </span>
            </template>
          </div>
          <div v-if="!song.tasks.length" class="task-empty">
            <span>暂无视频任务</span>
            <div class="empty-actions">
              <button @click="startStoryboard(song.id, 'ass')">ASS 视频</button>
              <button @click="startStoryboard(song.id, 'general')">定制通用分镜</button>
              <button @click="startStoryboard(song.id, 'general_random')">随机通用分镜</button>
            </div>
          </div>
        </template>
      </div>
    </div>
  </aside>
</template>

<style scoped>
.song-sidebar {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px 10px;
  overflow: hidden;
}
.sidebar-top {
  display: flex;
  flex-direction: column;
  gap: 10px;
  flex-shrink: 0;
}
.create-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  width: 100%;
  border: 1px solid var(--border-dark);
  background: var(--palette-ffffff);
  color: var(--text);
  border-radius: var(--radius-sm);
  padding: 9px 12px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.15s;
}
.create-btn:hover {
  border-color: var(--primary);
  color: var(--primary);
}
.create-form {
  display: flex;
  gap: 6px;
}
.create-error {
  margin: -5px 4px 0;
  color: var(--danger);
  font-size: 11px;
}
.create-input {
  flex: 1;
  min-width: 0;
  border: 1px solid var(--border-dark);
  border-radius: var(--radius-sm);
  padding: 7px 10px;
  font-size: 13px;
  font-family: inherit;
  color: var(--text);
  outline: none;
}
.create-input:focus {
  border-color: var(--primary);
}
.create-ok {
  border: none;
  background: var(--primary);
  color: var(--palette-ffffff);
  border-radius: var(--radius-sm);
  padding: 0 14px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}
.create-ok:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.section-title {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: var(--font-sm);
  font-weight: 700;
  color: var(--text-secondary);
  padding: 2px 6px 0;
}
.side-spinner {
  width: 12px;
  height: 12px;
}
.song-list {
  container-type: inline-size;
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding-right: 2px;
}
.song-group {
  display: flex;
  flex-direction: column;
}
.song-folder {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto auto;
  align-items: center;
  color: var(--text-secondary);
  border-radius: var(--radius-sm);
  transition: background 0.12s;
  position: relative;
}
.folder-main {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 7px;
  border: none;
  background: transparent;
  color: inherit;
  border-radius: var(--radius-sm);
  padding: 7px 8px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  text-align: left;
  font-family: inherit;
}
.song-folder > .project-material-actions {
  grid-column: 2;
  grid-row: 1;
}
.song-folder > .row-actions {
  grid-column: 3;
  grid-row: 1;
}
.song-folder > .rename-input {
  grid-column: 1 / -1;
}
.song-folder:hover {
  background: var(--palette-rgba-0-0-0-0-045);
}
.song-folder.current {
  color: var(--text);
  background: var(--palette-rgba-255-90-44-0-055);
  box-shadow: inset 3px 0 0 var(--primary);
}
.folder-chevron {
  color: var(--text-secondary);
  transition:
    transform 0.15s,
    color 0.15s;
}
.folder-chevron.expanded {
  transform: rotate(90deg);
}
.song-folder.current .folder-chevron {
  color: var(--primary);
}
.song-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.song-artist {
  font-size: 11px;
  font-weight: 400;
  color: var(--text-secondary);
  white-space: nowrap;
  max-width: 62px;
  overflow: hidden;
  text-overflow: ellipsis;
}
.task-item {
  display: flex;
  align-items: center;
  color: var(--text);
  border-radius: var(--radius-sm);
  transition: background 0.12s;
}
.song-folder + .task-item,
.song-folder + .task-empty {
  margin-top: 6px;
}
.task-item + .task-item {
  margin-top: 3px;
}
.task-main {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 8px;
  border: none;
  background: transparent;
  color: inherit;
  border-radius: var(--radius-sm);
  padding: 7px 8px 7px 14px;
  font-size: 13px;
  font-weight: inherit;
  cursor: pointer;
  text-align: left;
  font-family: inherit;
}
.task-item:hover {
  background: var(--palette-rgba-0-0-0-0-045);
}
.task-item.active {
  background: var(--primary-light);
  color: var(--primary);
  font-weight: 600;
}
.task-main:disabled {
  cursor: wait;
  opacity: 0.7;
}
.task-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--border-dark);
  flex-shrink: 0;
}
.task-item.active .task-dot {
  background: var(--primary);
}
.task-title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.task-time {
  font-size: 11px;
  color: var(--text-secondary);
  white-space: nowrap;
}
.task-status,
.task-video-progress {
  flex-shrink: 0;
  padding: 1px 6px;
  border-radius: var(--radius-xs);
  background: var(--info-light);
  color: var(--info);
  font-size: 10px;
  white-space: nowrap;
}
.task-video-progress.completed {
  background: var(--success-light);
  color: var(--success);
}
.task-status.alert {
  background: var(--danger-light);
  color: var(--danger-active);
}
.task-item.active .task-time {
  color: var(--primary);
}
.task-empty {
  margin: 4px 6px 8px 14px;
  padding: 8px;
  border: 1px dashed var(--border-dark);
  border-radius: var(--radius-sm);
  font-size: var(--font-sm);
  color: var(--text-secondary);
}
.empty-actions {
  display: flex;
  gap: 5px;
  margin-top: 7px;
}
.empty-actions button,
.state-btn {
  border: 1px solid var(--palette-rgba-255-90-44-0-35);
  border-radius: var(--radius-sm);
  background: var(--primary-light);
  color: var(--primary);
  padding: 5px 7px;
  font-size: 11px;
  cursor: pointer;
}
.empty-actions button:hover,
.state-btn:hover {
  border-color: var(--primary);
  background: var(--palette-rgba-255-90-44-0-14);
}
.sidebar-state {
  min-height: 150px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 18px 10px;
  color: var(--text-secondary);
  text-align: center;
}
.sidebar-state p {
  margin: 0;
  font-size: var(--font-sm);
  line-height: 1.5;
}
.skeleton-list {
  align-items: stretch;
  justify-content: flex-start;
  gap: 10px;
}
.skeleton-row {
  display: block;
  height: 34px;
  border-radius: var(--radius-sm);
  background: linear-gradient(
    90deg,
    var(--surface-muted) 25%,
    var(--surface-muted) 50%,
    var(--surface-muted) 75%
  );
  background-size: 200% 100%;
  animation: sidebar-shimmer 1.2s infinite linear;
}
@keyframes sidebar-shimmer {
  to {
    background-position: -200% 0;
  }
}
.row-actions {
  display: flex;
  align-items: center;
  gap: 2px;
  padding-right: 6px;
  opacity: 0;
  transition: opacity 0.12s;
}
.song-folder:hover .row-actions,
.task-item:hover .row-actions,
.song-folder:focus-within .row-actions,
.task-item:focus-within .row-actions {
  opacity: 1;
}
.row-act {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border: none;
  background: transparent;
  color: var(--text-secondary);
  border-radius: var(--radius-sm);
  cursor: pointer;
  transition:
    background 0.12s,
    color 0.12s;
}
.row-act:hover {
  background: var(--palette-rgba-0-0-0-0-08);
  color: var(--text);
}
.row-act.danger:hover {
  background: var(--palette-rgba-229-57-53-0-12);
  color: var(--danger);
}
.row-act:focus-visible,
.folder-main:focus-visible,
.task-main:focus-visible,
.create-btn:focus-visible,
.empty-actions button:focus-visible,
.state-btn:focus-visible {
  outline: 2px solid var(--palette-rgba-255-90-44-0-45);
  outline-offset: 1px;
}
.rename-input {
  flex: 1;
  min-width: 0;
  margin: 3px 6px;
  border: 1px solid var(--primary);
  border-radius: var(--radius-sm);
  padding: 5px 8px;
  font-size: 13px;
  font-family: inherit;
  color: var(--text);
  background: var(--palette-ffffff);
  outline: none;
}
.rename-input.task-rename {
  margin-left: 14px;
}

/* 拖拽排序 */
.song-folder[draggable='true'],
.task-item[draggable='true'] {
  cursor: grab;
}
.song-folder.drag-over,
.task-item.drag-over {
  outline: 2px dashed var(--primary);
  outline-offset: -2px;
  background: var(--palette-rgba-255-90-44-0-06);
}

@container (max-width: 310px) {
  .song-folder {
    grid-template-columns: minmax(0, 1fr) auto;
  }
  .song-folder > .row-actions {
    grid-column: 2;
  }
  .song-folder > .project-material-actions {
    grid-column: 1 / -1;
    grid-row: 2;
    justify-content: flex-end;
    padding-inline: 8px;
  }
  .task-main {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr) auto;
    row-gap: 3px;
  }
  .task-title {
    grid-column: 2 / -1;
  }
  .task-status,
  .task-video-progress {
    grid-row: 2;
  }
  .task-title + .task-status,
  .task-video-progress {
    grid-column: 2;
    justify-self: start;
  }
}
</style>
