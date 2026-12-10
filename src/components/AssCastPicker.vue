<script setup lang="ts">
import { useProjectStore } from '../stores/project'
import AppIcon from './AppIcon.vue'
import CharacterPortrait from './CharacterPortrait.vue'
import CharacterZoom from './CharacterZoom.vue'
const store = useProjectStore()
const selectedHumanIds = defineModel<string[]>({ required: true })
// ---------- 从已有角色库选择 ----------
const toggleHuman = (id: string) => {
  const index = selectedHumanIds.value.indexOf(id)
  index >= 0 ? selectedHumanIds.value.splice(index, 1) : selectedHumanIds.value.push(id)
}
</script>

<template>
  <!-- 完整角色库横向多选 -->
  <div class="role-section">
    <p class="field-label">
      从已有角色库选择 <span class="optional">（可不选；选择后人物镜仅使用所选角色）</span>
    </p>
    <div class="role-picker" :class="{ filled: selectedHumanIds.length }">
      <div v-for="human in store.digitalHumans" :key="human.id" class="role-card-wrap">
        <button
          class="role-card"
          :class="{ selected: selectedHumanIds.includes(human.id) }"
          :title="`${human.name} · ${human.style}`"
          @click="toggleHuman(human.id)"
        >
          <CharacterPortrait :src="human.avatar" :alt="human.name" />
          <span>{{ human.name }}</span>
          <span v-if="selectedHumanIds.includes(human.id)" class="role-check">
            <AppIcon name="check" :size="10" />
          </span></button
        ><CharacterZoom :human="human" :humans="store.digitalHumans" />
      </div>
      <p v-if="!store.digitalHumans.length" class="role-empty">角色库暂无可选人物</p>
    </div>
  </div>
</template>

<style scoped>
.field-label {
  margin: 0 0 8px;
  font-size: 13px;
  font-weight: 700;
  color: var(--text);
}
.required {
  color: var(--primary);
}
.optional {
  color: var(--text-secondary);
  font-weight: 400;
}

/* 歌曲编号：单行弱化展示 */
.role-picker {
  min-height: 120px;
  max-height: 250px;
  overflow-x: hidden;
  overflow-y: auto;
  border: 1.5px dashed var(--border-dark);
  border-radius: var(--radius-md);
  background: var(--surface-muted);
  padding: 10px;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(124px, 1fr));
  gap: 10px;
  align-items: flex-start;
}
.role-section {
  margin-top: 16px;
}
.role-picker.filled {
  border-color: var(--palette-rgba-255-90-44-0-45);
  background: var(--palette-ffffff);
}
.role-card {
  position: relative;
  flex: 1 1 124px;
  width: 124px;
  max-width: 160px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--palette-ffffff);
  padding: 3px;
  color: var(--text-secondary);
  cursor: pointer;
  transition:
    border-color 0.15s,
    background 0.15s,
    transform 0.15s;
}
.role-card:hover {
  border-color: var(--primary);
  transform: translateY(-1px);
}
.role-card.selected {
  border-color: var(--primary);
  background: var(--primary-light);
  color: var(--primary);
}
.role-card img {
  width: 100%;
  height: 70px;
  object-fit: contain;
  border-radius: var(--radius-sm);
  display: block;
}
.role-card > span:not(.role-check) {
  display: block;
  margin-top: 3px;
  font-size: 11px;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
.role-check {
  position: absolute;
  top: 5px;
  right: 5px;
  width: 18px;
  height: 18px;
  border-radius: 50%;
  background: var(--primary);
  color: var(--palette-ffffff);
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.role-empty {
  width: 100%;
  margin: auto 0;
  text-align: center;
  color: var(--text-secondary);
  font-size: var(--font-sm);
}

/* 额外要求 */
.role-card .character-portrait {
  width: 100%;
  height: auto;
  aspect-ratio: 2 / 3;
  border-radius: var(--radius-sm);
}
.role-card-wrap {
  position: relative;
  min-width: 0;
}
.role-card-wrap .role-card {
  width: 100%;
  max-width: none;
}
</style>
