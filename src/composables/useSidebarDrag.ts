import { ref, type Ref } from 'vue'
import { useProjectStore } from '../stores/project'
import type { SongProject, SongTask } from '../types'

export function useSidebarDrag(
  editingSongId: Ref<string | null>,
  editingTaskId: Ref<string | null>,
) {
  const store = useProjectStore()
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
  return {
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
  }
}
