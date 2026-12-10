<script setup lang="ts">
import { computed, ref } from 'vue'
import { useProjectStore } from '../stores/project'
import AppIcon from './AppIcon.vue'
import BaseModal from './base/BaseModal.vue'
import CharacterPortrait from './CharacterPortrait.vue'
import { openImageGallery } from '../composables/useImagePreview'
import CharacterStyleTabs from './CharacterStyleTabs.vue'
import CharacterLibraryGrid from './CharacterLibraryGrid.vue'
import CharacterUploadForm from './CharacterUploadForm.vue'
import CharacterEditDialog from './CharacterEditDialog.vue'
const store = useProjectStore()
const activeStyle = ref('全部')
const styles = computed(() => ['全部', ...store.allDhStyles])
const filtered = computed(() =>
  activeStyle.value === '全部'
    ? store.digitalHumans
    : store.digitalHumans.filter((d) => d.style === activeStyle.value),
)
const uploadOpen = ref(false)
const editId = ref<string | null>(null)
const openEdit = (id: string) => {
  editId.value = id
}
// 同一预览器展示原图，可切换当前人物列表。
const showPreview = (dh: { originalAvatar?: string; avatar: string; name: string }) => {
  const items = filtered.value.map((human) => ({
    src: human.originalAvatar || human.avatar,
    thumbnail: human.avatar,
    alt: human.name,
    editLabel: human.readOnly ? undefined : () => openEdit(human.id),
  }))
  const index = items.findIndex((item) => item.src === (dh.originalAvatar || dh.avatar))
  openImageGallery(
    index < 0 ? [{ src: dh.originalAvatar || dh.avatar, alt: dh.name }] : items,
    Math.max(0, index),
  )
}
</script>

<template>
  <BaseModal
    :open="store.libraryOpen"
    width="860px"
    max-height="90vh"
    aria-label="数字人资产库"
    @close="store.closeLibrary()"
  >
    <template #title>数字人资产库 · 角色阵容</template>
    <template #actions>
      <button class="btn-upload-dh" @click="uploadOpen = !uploadOpen">
        <AppIcon name="image" :size="14" /> 上传数字人
      </button>
    </template>
    <p class="lib-hint">
      悬停人物卡片可加入/移出阵容、看大图或查看详情；阵容为全片统一角色，
      每个视频再从阵容中挑选出演角色（可空镜头 / 可多人）
    </p>

    <!-- 风格分类候选项（生成 / 上传 / 编辑 三处共用） -->
    <datalist id="dh-style-options">
      <option v-for="s in styles.slice(1)" :key="s" :value="s" />
    </datalist>
    <CharacterUploadForm v-model="uploadOpen" @added="activeStyle = '全部'" />
    <!-- 当前阵容 -->
    <div class="cast-bar">
      <span class="cast-label">当前阵容（{{ store.castHumans.length }}）：</span>
      <template v-if="store.castHumans.length">
        <span v-for="dh in store.castHumans" :key="dh.id" class="cast-chip">
          <CharacterPortrait :src="dh.avatar" :alt="dh.name" />
          {{ dh.name }}
          <button
            class="cast-remove"
            title="移出阵容"
            :disabled="store.castSaving"
            @click="store.toggleCast(dh.id)"
          >
            <AppIcon name="close" :size="10" />
          </button>
        </span>
      </template>
      <span v-else class="cast-empty">暂无角色，所有视频将以空镜头生成</span>
    </div>
    <CharacterStyleTabs v-model="activeStyle" />
    <CharacterLibraryGrid :filtered="filtered" @edit="openEdit" @preview="showPreview" />
  </BaseModal>
  <CharacterEditDialog v-model="editId" :filtered="filtered" @preview="showPreview" />
</template>

<style scoped>
.lib-hint {
  margin: 12px 22px 0;
  font-size: var(--font-sm);
  color: var(--text-secondary);
}
.btn-upload-dh {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border: 1px solid var(--border-dark);
  background: var(--palette-ffffff);
  color: var(--text);
  border-radius: var(--radius-lg);
  padding: 6px 14px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.15s;
  white-space: nowrap;
}
.btn-upload-dh:hover {
  border-color: var(--primary);
  color: var(--primary);
}
/* 当前阵容 */
.cast-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  padding: 12px 22px 0;
}
.cast-label {
  font-size: 13px;
  font-weight: 700;
  color: var(--text);
}
.cast-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border: 1px solid var(--primary);
  background: var(--primary-light);
  color: var(--primary);
  border-radius: var(--radius-lg);
  padding: 3px 8px 3px 4px;
  font-size: 13px;
}
.cast-chip img {
  width: 22px;
  height: 28px;
  border-radius: var(--radius-sm);
  object-fit: cover;
}
.cast-remove {
  border: none;
  background: transparent;
  color: var(--primary);
  display: inline-flex;
  align-items: center;
  cursor: pointer;
  padding: 0 2px;
}
.cast-empty {
  font-size: 13px;
  color: var(--text-secondary);
}
.cast-chip .character-portrait {
  width: 22px;
  height: 28px;
  border-radius: var(--radius-sm);
}
</style>
