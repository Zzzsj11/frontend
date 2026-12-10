<script setup lang="ts">
import AppIcon from './AppIcon.vue'
import CharacterPortrait from './CharacterPortrait.vue'
import CharacterZoom from './CharacterZoom.vue'
import type { ScriptLine } from '../types'
import { useProjectStore } from '../stores/project'
defineProps<{ line: ScriptLine }>()
const store = useProjectStore()
</script>

<template>
  <div class="tab-panel">
    <p class="identity-reference-tip">
      人物身份参考图仅锁定五官、脸型、肤色和年龄感，不从头肩照推断全身比例；白色 T
      恤、灰背景及历史身份卡的服装不会带入剧情镜头。
    </p>
    <div class="panel-head">
      <span class="panel-title">出演角色</span>
      <button class="btn-outline regen-btn" @click="store.openLibrary()">
        <AppIcon name="users" :size="14" />
        管理阵容
      </button>
    </div>
    <div class="cast-row">
      <template v-if="store.castHumans.length">
        <div v-for="dh in store.castHumans" :key="dh.id" class="cast-pick-wrap">
          <button
            class="cast-pick"
            :class="{ active: line.digitalHumanIds.includes(dh.id) }"
            title="点击切换该角色的出演状态"
            @click="store.toggleLineHuman(line.id, dh.id)"
          >
            <CharacterPortrait :src="dh.avatar" :alt="dh.name" />
            <span>{{ dh.name }}</span>
            <span v-if="line.digitalHumanIds.includes(dh.id)" class="pick-mark"
              ><AppIcon name="check" :size="12"
            /></span></button
          ><CharacterZoom :human="dh" :humans="store.castHumans" />
        </div>
      </template>
      <span v-else class="cast-none">角色阵容为空，请先到资产库挑选本 MV 的统一角色</span>
    </div>
  </div>
</template>

<style scoped>
.tab-panel {
  margin-top: 10px;
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  padding: 12px 14px;
  background: var(--surface-muted);
  animation: panelIn 0.18s ease;
}
@keyframes panelIn {
  from {
    opacity: 0;
    transform: translateY(-4px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}
.panel-title {
  margin: 0 0 8px;
  font-size: 13px;
  font-weight: 700;
  color: var(--text);
}
.panel-title.mt {
  margin-top: 10px;
}
.panel-head {
  display: flex;
  align-items: center;
  gap: 8px;
  justify-content: flex-end;
}
.panel-head .panel-title {
  margin: 0 auto 0 0;
}
.panel-head.mt {
  margin-top: 14px;
}
.regen-btn {
  padding: 5px 12px;
}
.cast-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.cast-pick {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border: 1px solid var(--border-dark);
  border-radius: var(--radius-pill);
  background: var(--palette-ffffff);
  color: var(--text);
  font-size: 13px;
  padding: 3px 10px 3px 4px;
  cursor: pointer;
  transition: all 0.15s;
}
.cast-pick img {
  width: 24px;
  height: 32px;
  border-radius: var(--radius-sm);
  object-fit: cover;
}
.cast-pick:hover {
  border-color: var(--primary);
}
.cast-pick.active {
  border-color: var(--primary);
  background: var(--primary-light);
  color: var(--primary);
}
.pick-mark {
  display: inline-flex;
  align-items: center;
  color: var(--primary);
}
.cast-none {
  font-size: 13px;
  color: var(--text-secondary);
}

/* 已生成片段缩略图列表 */
.cast-pick .character-portrait {
  width: 24px;
  height: 32px;
  border-radius: var(--radius-sm);
}
.cast-pick-wrap {
  position: relative;
}
</style>
