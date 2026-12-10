<script setup lang="ts">
import AppIcon from './AppIcon.vue'
import CharacterPortrait from './CharacterPortrait.vue'
import CharacterZoom from './CharacterZoom.vue'
import { useProjectStore } from '../stores/project'
defineProps<{ castRequired: boolean; characterShotCount: number }>()
const selectedHumanIds = defineModel<string[]>({ required: true })
const store = useProjectStore()
const toggleHuman = (id: string) => {
  const index = selectedHumanIds.value.indexOf(id)
  index >= 0 ? selectedHumanIds.value.splice(index, 1) : selectedHumanIds.value.push(id)
}
</script>

<template>
  <section class="form-section">
    <h4>人物素材{{ castRequired ? '（必选）' : '（可选）' }}</h4>
    <div>
      <p class="field-label">
        从已有角色库选择
        <span v-if="characterShotCount <= 0">（当前没有人物镜，无需选择）</span>
        <span v-else-if="castRequired">（当前分类必须手动选择至少一位人物）</span>
        <span v-else>（未选择时，人物镜由视频模型自由生成人物）</span>
      </p>
      <div class="cast-list">
        <div v-for="human in store.digitalHumans" :key="human.id" class="cast-item-wrap">
          <button
            class="cast-item"
            :class="{ active: selectedHumanIds.includes(human.id) }"
            @click="toggleHuman(human.id)"
          >
            <CharacterPortrait :src="human.avatar" :alt="human.name" /><span>{{ human.name }}</span>
            <AppIcon v-if="selectedHumanIds.includes(human.id)" name="check" :size="12" /></button
          ><CharacterZoom :human="human" :humans="store.digitalHumans" />
        </div>
        <span v-if="!store.digitalHumans.length" class="empty-cast"
          >角色库暂无可选人物，请先到角色阵容中添加数字人</span
        >
      </div>
    </div>
  </section>
</template>

<style scoped>
.form-section {
  margin-bottom: 20px;
}
.form-section:last-child {
  margin-bottom: 0;
}
.form-section h4 {
  margin: 0 0 12px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--border);
  font-size: var(--font-md);
}
.field-label {
  margin: 0 0 8px;
  font-size: 13px;
  font-weight: 600;
}
.field-label span {
  color: var(--text-secondary);
  font-weight: 400;
}
.upload-box,
.cast-list {
  min-height: 106px;
  border: 1px dashed var(--border-dark);
  border-radius: var(--radius-sm);
  background: var(--surface-muted);
  padding: 10px;
}
.image-list,
.cast-list {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.cast-item {
  position: relative;
  width: 62px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--palette-ffffff);
  padding: 4px;
  color: var(--text-secondary);
  cursor: pointer;
}
.cast-item.active {
  border-color: var(--primary);
  color: var(--primary);
  background: var(--primary-light);
}
.cast-item img {
  width: 100%;
  height: 56px;
  object-fit: cover;
  border-radius: var(--radius-sm);
}
.cast-item span {
  display: block;
  font-size: 11px;
  overflow: hidden;
  white-space: nowrap;
}
.cast-item .app-icon {
  position: absolute;
  right: 5px;
  top: 5px;
  background: var(--primary);
  color: var(--palette-ffffff);
  border-radius: 50%;
  padding: 2px;
}
.empty-cast {
  font-size: var(--font-sm);
  color: var(--text-secondary);
}
.cast-list {
  max-height: 210px;
  overflow-y: auto;
  align-content: flex-start;
}
.cast-list {
  max-height: 240px;
  overflow-x: hidden;
  overflow-y: auto;
  flex-wrap: wrap;
}
.cast-item {
  flex: 1 1 124px;
  width: 124px;
  max-width: 160px;
}
.cast-item img {
  height: 68px;
  object-fit: contain;
  background: var(--surface-muted);
}
.cast-item .character-portrait {
  width: 100%;
  height: auto;
  aspect-ratio: 2 / 3;
  border-radius: var(--radius-sm);
}
.cast-item-wrap {
  position: relative;
}
</style>
