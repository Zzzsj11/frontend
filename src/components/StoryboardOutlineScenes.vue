<script setup lang="ts">
import { useProjectStore } from '../stores/project'
import type { StoryBible } from '../types'
defineProps<{ bible: StoryBible }>()
const store = useProjectStore()
const roleNames = (ids: string[] = []) =>
  ids.map((id) => store.digitalHumanOf(id)?.name || id).join('、')
</script>

<template>
  <div v-if="bible.scenePlan?.length" class="scene-list">
    <div v-if="bible.globalVisual" class="global-visual">
      <h4>全片视觉基调</h4>
      <dl>
        <template v-for="(v, k) in bible.globalVisual" :key="k">
          <dt>
            {{
              {
                visualStyle: '视觉风格',
                colorPalette: '调色板',
                lighting: '光线',
                weather: '天气',
                timeOfDay: '时间',
                continuityRules: '连续性规则',
              }[k] || k
            }}
          </dt>
          <dd>{{ Array.isArray(v) ? v.join('；') : v }}</dd>
        </template>
      </dl>
    </div>
    <article v-for="scene in bible.scenePlan" :key="scene.sceneIndex" class="scene-card">
      <div class="scene-index">{{ String(scene.sceneIndex + 1).padStart(2, '0') }}</div>
      <div class="scene-body">
        <div class="scene-head">
          <strong>{{ scene.locationName }}</strong>
          <span class="scene-range"
            >第 {{ (scene.lineStart ?? 0) + 1 }} – {{ (scene.lineEnd ?? 0) + 1 }} 句</span
          >
        </div>
        <div class="scene-attrs">
          <span v-if="scene.mood"><b>意境：</b>{{ scene.mood }}</span>
          <span v-if="scene.emotion"><b>情绪：</b>{{ scene.emotion }}</span>
          <span v-if="scene.visualTone"><b>视觉基调：</b>{{ scene.visualTone }}</span>
          <span v-if="scene.narrativePurpose"><b>叙事功能：</b>{{ scene.narrativePurpose }}</span>
          <span
            v-for="(outfit, humanId) in scene.wardrobeByCharacter"
            :key="humanId"
            class="wardrobe-item"
            ><b>{{ roleNames([humanId]) }}服装：</b>{{ outfit }}</span
          >
        </div>
      </div>
    </article>
  </div>
  <div v-else-if="bible.wardrobeGroups?.length" class="scene-list">
    <article v-for="group in bible.wardrobeGroups" :key="group.groupIndex" class="scene-card">
      <div class="scene-index">{{ String(group.groupIndex + 1).padStart(2, '0') }}</div>
      <div class="scene-body">
        <div class="scene-head">
          <strong>视觉组 {{ group.groupIndex + 1 }}</strong>
          <span class="scene-range">镜头 {{ group.shotStart + 1 }}–{{ group.shotEnd + 1 }}</span>
        </div>
        <div class="scene-attrs">
          <span><b>画面意境：</b>{{ group.visualIntent }}</span>
          <span
            v-for="(outfit, humanId) in group.wardrobeByCharacter"
            :key="humanId"
            class="wardrobe-item"
            ><b>{{ roleNames([humanId]) }}服装：</b>{{ outfit }}</span
          >
        </div>
      </div>
    </article>
  </div>
  <p v-else class="empty-tab">暂无场景规划数据</p>
</template>

<style scoped>
/* ---------- 场景总览 ---------- */
.scene-list {
  display: flex;
  flex: 1;
  min-height: 0;
  flex-direction: column;
  gap: 9px;
  overflow: auto;
  padding: 14px 20px;
}
.global-visual {
  margin-bottom: 6px;
  padding: 12px 14px;
  border-radius: var(--radius-md);
  background: var(--palette-f8f5f0);
}
.global-visual h4 {
  margin: 0 0 8px;
  font-size: 13px;
  color: var(--text);
}
.global-visual dl {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 4px 12px;
  margin: 0;
}
.global-visual dt {
  font-size: 11px;
  color: var(--text-secondary);
  white-space: nowrap;
}
.global-visual dd {
  margin: 0;
  font-size: 12px;
  color: var(--text);
  line-height: 1.5;
}
.scene-card {
  display: flex;
  gap: 12px;
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--palette-ffffff);
}
.scene-index {
  display: grid;
  width: 34px;
  height: 34px;
  flex: 0 0 auto;
  place-items: center;
  border-radius: var(--radius-sm);
  background: var(--primary-light);
  color: var(--primary);
  font-size: var(--font-sm);
  font-weight: 750;
}
.scene-body {
  min-width: 0;
  flex: 1;
}
.scene-head {
  display: flex;
  align-items: center;
  gap: 10px;
}
.scene-head strong {
  font-size: 13px;
}
.scene-range {
  font-size: 11px;
  color: var(--text-secondary);
}
.scene-attrs {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 4px 12px;
  margin-top: 7px;
  padding: 8px 10px;
  border-radius: var(--radius-sm);
  background: var(--palette-faf8f6);
  font-size: 11px;
  line-height: 1.5;
  color: var(--text-secondary);
}
.scene-attrs b {
  color: var(--text);
  font-weight: 650;
}
.empty-tab {
  padding: 40px 20px;
  text-align: center;
  color: var(--text-secondary);
  font-size: 13px;
}
</style>
