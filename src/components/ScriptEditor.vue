<script setup lang="ts">
import { ref } from 'vue'
import { useProjectStore } from '../stores/project'
import ShotDetailModal from './ShotDetailModal.vue'
import MagicScriptModal from './MagicScriptModal.vue'
import GeneralStoryboardModal from './GeneralStoryboardModal.vue'
import CreativeVideoModal from './CreativeVideoModal.vue'
import StoryboardOutlineModal from './StoryboardOutlineModal.vue'
import StoryboardBatchProgress from './StoryboardBatchProgress.vue'
import { useAuthStore } from '../stores/auth'
import StoryboardLineList from './StoryboardLineList.vue'
import ScriptEditorToolbar from './ScriptEditorToolbar.vue'
import StoryboardOutlineProgress from './StoryboardOutlineProgress.vue'
const store = useProjectStore()
const auth = useAuthStore()
const list = ref<InstanceType<typeof StoryboardLineList> | null>(null)
</script>

<template>
  <section class="panel script-editor">
    <ScriptEditorToolbar @focus-failed="list?.focusNextFailedLine()" />
    <StoryboardBatchProgress
      v-if="auth.user && store.activeTaskId && store.activeStoryboardConfig.serverManaged === true"
      :key="`${auth.user.id}/${store.activeTaskId}`"
      :task-id="store.activeTaskId"
    />
    <StoryboardOutlineProgress /><StoryboardLineList ref="list" />
    <!-- 弹层懒挂载（P3d）：关闭时不保留组件实例/watchers；打开时的初始化由各弹窗 immediate watch 完成 -->
    <ShotDetailModal v-if="!!store.editingLine" />
    <MagicScriptModal v-if="store.magicOpen" />
    <GeneralStoryboardModal v-if="store.generalStoryboardOpen" />
    <GeneralStoryboardModal v-if="store.randomGeneralStoryboardOpen" random />
    <CreativeVideoModal v-if="store.creativeOpen" />
    <StoryboardOutlineModal v-if="store.outlineOpen && !!store.activeStoryBible" />
  </section>
</template>

<style scoped>
.script-editor {
  display: flex;
  flex-direction: column;
  min-height: 0;
}
</style>
