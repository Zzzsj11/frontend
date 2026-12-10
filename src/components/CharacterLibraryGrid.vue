<script setup lang="ts">
import type { DigitalHuman } from '../types'
import { useProjectStore } from '../stores/project'
import AppIcon from './AppIcon.vue'
import CharacterPortrait from './CharacterPortrait.vue'
import CharacterZoom from './CharacterZoom.vue'
defineProps<{ filtered: DigitalHuman[] }>()
const emit = defineEmits<{ preview: [human: DigitalHuman]; edit: [id: string] }>()
const openEdit = (id: string) => emit('edit', id)
const store = useProjectStore()
</script>

<template>
  <!-- 数字人卡片 -->
  <div class="dh-grid">
    <div
      v-for="dh in filtered"
      :key="dh.id"
      class="dh-card"
      :class="{ active: store.castIds.includes(dh.id) }"
    >
      <div class="dh-portrait" title="点击查看大图" @click="emit('preview', dh)">
        <CharacterPortrait :src="dh.avatar" :alt="dh.name" />
        <CharacterZoom :human="dh" :humans="filtered" :edit-label="openEdit" />
        <span v-show="store.castIds.includes(dh.id)" class="dh-check"
          ><AppIcon name="check" :size="11" /> 已入阵容</span
        >
        <!-- 底部滑入操作层：加入/移出阵容、大图、详情；点击图片其他区域 = 查看大图 -->
        <div class="dh-actions" @click.stop>
          <button
            class="dh-action"
            :class="store.castIds.includes(dh.id) ? 'danger' : 'primary'"
            :disabled="store.castSaving"
            @click.stop="store.toggleCast(dh.id)"
          >
            <AppIcon :name="store.castIds.includes(dh.id) ? 'close' : 'plus'" :size="13" />
            {{ store.castIds.includes(dh.id) ? '移出阵容' : '加入阵容' }}
          </button>
          <div class="dh-action-row">
            <button class="dh-action small" @click.stop="emit('preview', dh)">
              <AppIcon name="zoom-in" :size="12" /> 大图
            </button>
            <button class="dh-action small" @click.stop="openEdit(dh.id)">
              <AppIcon name="user" :size="12" /> 详情
            </button>
          </div>
        </div>
      </div>
      <div class="dh-info">
        <div class="dh-name-row">
          <strong>{{ dh.name }}</strong>
          <span class="dh-style">{{ dh.style }}</span>
        </div>
        <p class="dh-desc">{{ dh.description }}</p>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* 数字人卡片 */
.dh-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(160px, 1fr));
  grid-auto-rows: max-content;
  gap: 14px;
  padding: 16px 22px 22px;
  flex: 1 1 auto;
  min-height: 200px;
  overflow-x: hidden;
  overflow-y: auto;
  scrollbar-gutter: stable;
}
.dh-card {
  border: 2px solid var(--border);
  border-radius: var(--radius-md);
  overflow: hidden;
  transition:
    border-color 0.15s,
    box-shadow 0.15s;
  background: var(--palette-ffffff);
  min-height: 200px;
  display: flex;
  flex-direction: column;
}
.dh-card:hover {
  border-color: var(--palette-rgba-255-90-44-0-5);
  box-shadow: 0 6px 18px var(--palette-rgba-0-0-0-0-08);
}
.dh-card.active {
  border-color: var(--primary);
}
.dh-portrait {
  position: relative;
  flex-shrink: 0;
  width: 100%;
  aspect-ratio: 2 / 3;
  background: var(--surface-muted);
  overflow: hidden;
  cursor: pointer;
}
.dh-portrait img {
  width: 100%;
  height: 100%;
  object-fit: contain;
  display: block;
}
.dh-check {
  position: absolute;
  top: 8px;
  right: 8px;
  z-index: var(--z-local-raised);
  background: var(--primary);
  color: var(--palette-ffffff);
  font-size: 11px;
  padding: 3px 8px;
  border-radius: var(--radius-sm);
  display: inline-flex;
  align-items: center;
  gap: 3px;
}
/* 底部滑入操作层：默认滑出头像下缘（由 overflow 裁剪）；hover / 键盘聚焦（focus-within）时滑入，触屏（无 hover）常驻 */
.dh-actions {
  position: absolute;
  right: 0;
  bottom: 0;
  left: 0;
  z-index: var(--z-local);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  padding: 16px 8px 8px;
  background: linear-gradient(
    to top,
    var(--palette-rgba-12-12-15-0-82),
    var(--palette-rgba-12-12-15-0)
  );
  transform: translateY(100%);
  transition: transform 0.18s ease;
}
.dh-portrait:hover .dh-actions,
.dh-actions:focus-within {
  transform: translateY(0);
}
@media (hover: none) {
  .dh-actions {
    transform: translateY(0);
  }
}
.dh-action {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border: none;
  border-radius: var(--radius-sm);
  background: var(--palette-rgba-255-255-255-0-92);
  color: var(--text);
  font-size: var(--font-sm);
  padding: 6px 14px;
  cursor: pointer;
  font-family: inherit;
  transition:
    color 0.15s,
    background 0.15s;
}
.dh-action:hover {
  background: var(--palette-ffffff);
  color: var(--primary);
}
.dh-action.primary {
  background: var(--primary);
  color: var(--palette-ffffff);
}
.dh-action.primary:hover {
  background: var(--primary-hover);
  color: var(--palette-ffffff);
}
.dh-action.danger {
  background: var(--danger);
  color: var(--palette-ffffff);
}
.dh-action.danger:hover {
  background: var(--danger-active);
  color: var(--palette-ffffff);
}
.dh-action-row {
  display: flex;
  gap: 8px;
}
.dh-action.small {
  padding: 4px 10px;
  font-size: 11px;
}
.dh-info {
  order: -1;
  flex-shrink: 0;
  padding: 8px 10px 10px;
}
.dh-name-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.dh-name-row strong {
  font-size: var(--font-md);
}
.dh-style {
  font-size: 11px;
  color: var(--primary);
  background: var(--primary-light);
  padding: 2px 8px;
  border-radius: var(--radius-sm);
  white-space: nowrap;
}
.dh-desc {
  margin: 5px 0 0;
  font-size: var(--font-sm);
  color: var(--text-secondary);
  line-height: 1.5;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.dh-portrait .character-portrait {
  width: 100%;
  height: 100%;
  border-radius: inherit;
}
</style>
