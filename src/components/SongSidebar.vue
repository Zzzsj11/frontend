<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useSidebarProgress } from '../composables/useSidebarProgress'
import SongProjectTree from './SongProjectTree.vue'
import { useProjectStore } from '../stores/project'
import AppIcon from './AppIcon.vue'
const store = useProjectStore()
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
    await store.createSongProject(name)
    creating.value = false
    newName.value = ''
  } catch (err) {
    createError.value = err instanceof Error ? err.message : '创建失败，请稍后重试'
  } finally {
    createBusy.value = false
  }
}
// 重命名输入框挂载时自动聚焦选中
const autoFocus = (el: unknown) => {
  if (el instanceof HTMLInputElement) {
    el.focus()
  }
}

useSidebarProgress()
onMounted(() => store.loadSongProjects())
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

      <SongProjectTree />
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
.state-btn {
  border: 1px solid var(--palette-rgba-255-90-44-0-35);
  border-radius: var(--radius-sm);
  background: var(--primary-light);
  color: var(--primary);
  padding: 5px 7px;
  font-size: 11px;
  cursor: pointer;
}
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
.create-btn:focus-visible,
.state-btn:focus-visible {
  outline: 2px solid var(--palette-rgba-255-90-44-0-45);
  outline-offset: 1px;
}
</style>
