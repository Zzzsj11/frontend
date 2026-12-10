<script setup lang="ts">
import { ref } from 'vue'
import { useProjectStore } from '../stores/project'
import { confirmDialog } from '../composables/useConfirmDialog'
import AppIcon from './AppIcon.vue'
import BaseModal from './base/BaseModal.vue'
import StoryboardOutlineScenes from './StoryboardOutlineScenes.vue'
import StoryboardOutlineShots from './StoryboardOutlineShots.vue'
const store = useProjectStore()

const tab = ref<'scenes' | 'shots'>('shots')
const regenerate = async () => {
  if (
    !(await confirmDialog({
      title: '重新生成 MV 大纲',
      message:
        '重新生成后，每段视频的人物/空镜规划和人物分配都会更新，现有视频提示词将重新生成。是否继续？',
      confirmText: '重新生成',
    }))
  )
    return
  await store.regenerateOutline()
}
</script>

<template>
  <BaseModal
    :open="store.outlineOpen && !!store.activeStoryBible"
    :loading="store.outlineLocked"
    width="900px"
    max-height="90vh"
    aria-label="MV 大纲总览"
    @close="store.closeOutline()"
  >
    <template #title> <AppIcon name="file" :size="17" /> MV 大纲总览 </template>
    <template v-if="store.activeStoryBible">
      <!-- Tab 切换 -->
      <nav class="outline-tabs">
        <button :class="{ active: tab === 'scenes' }" @click="tab = 'scenes'">场景总览</button>
        <button :class="{ active: tab === 'shots' }" @click="tab = 'shots'">逐镜大纲</button>
      </nav>

      <StoryboardOutlineScenes
        v-if="tab === 'scenes'"
        :bible="store.activeStoryBible"
      /><StoryboardOutlineShots v-else :bible="store.activeStoryBible" />
    </template>
    <template #footer>
      <span class="outline-tip">该大纲将指导后续每条视频提示词生成，只支持查看。</span>
      <button
        v-if="store.activeStoryboardType === 'ass'"
        class="regenerate"
        :disabled="store.outlineLocked"
        @click="regenerate"
      >
        <span v-if="store.outlineLocked" class="spinner" />{{
          store.outlineLocked ? '正在重新规划…' : '不满意，重新生成'
        }}
      </button>
      <button class="close" :disabled="store.outlineLocked" @click="store.closeOutline()">
        关闭
      </button>
    </template>
  </BaseModal>
</template>

<style scoped>
/* ---------- Tabs ---------- */
.outline-tabs {
  display: flex;
  gap: 0;
  margin: 10px 20px 0;
  border-bottom: 2px solid var(--border-light, var(--border));
}
.outline-tabs button {
  border: none;
  background: transparent;
  color: var(--text-secondary);
  padding: 8px 16px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  border-bottom: 2px solid transparent;
  margin-bottom: -2px;
  transition:
    color 0.15s,
    border-color 0.15s;
}
.outline-tabs button:hover {
  color: var(--text);
}
.outline-tabs button.active {
  color: var(--primary);
  border-bottom-color: var(--primary);
}

.outline-tip {
  margin-right: auto;
  color: var(--text-secondary);
  font-size: 11px;
}
.regenerate,
.close {
  padding: 7px 13px;
  border-radius: var(--radius-sm);
  font-size: var(--font-sm);
  cursor: pointer;
}
.regenerate {
  border: 1px solid var(--primary-border);
  background: var(--primary-light);
  color: var(--palette-dc5c28);
}
.close {
  border: 0;
  background: var(--primary);
  color: var(--palette-ffffff);
}
button:disabled {
  cursor: not-allowed;
  opacity: 0.55;
}
</style>
