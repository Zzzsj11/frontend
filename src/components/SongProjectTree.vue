<script setup lang="ts">
import { ref } from 'vue'
import { useSidebarDrag } from '../composables/useSidebarDrag'
import { useProjectStore } from '../stores/project'
import type { SongProject, SongTask } from '../types'
import { taskStatusAlert, taskStatusLabel } from '../taskStatus'
import AppIcon from './AppIcon.vue'
import ProjectMaterialActions from './ProjectMaterialActions.vue'
import { reportApiError } from '../errorBus'
import { confirmDialog } from '../composables/useConfirmDialog'

const store = useProjectStore()
/** 折叠的歌曲目录 id 集合（默认全部展开） */
const collapsed = ref<Set<string>>(new Set())
const toggleCollapse = (songId: string) => {
  const next = new Set(collapsed.value)
  next.has(songId) ? next.delete(songId) : next.add(songId)
  collapsed.value = next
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
const {
  dragKind,
  dragSongId,
  dragOverIndex,
  onSongDragStart,
  onSongDragOver,
  onSongDrop,
  onSongDragEnd,
  onTaskDragStart,
  onTaskDragOver,
  onTaskDrop,
  onTaskDragEnd,
} = useSidebarDrag(editingSongId, editingTaskId)
</script>

<template>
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
          'drag-over': dragKind === 'task' && dragSongId === song.id && dragOverIndex === tIndex,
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
</template>

<style scoped src="./SongProjectTree.css"></style>
