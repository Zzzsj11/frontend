<script setup lang="ts">
import { formatChinaDateTime } from '../utils/dateTime'
import type { PromptDetail } from '../api/adminPrompts'
defineProps<{ detail: PromptDetail; busy: boolean }>()
const emit = defineEmits<{
  view: [content: string]
  publish: [id: string, version: number]
  remove: [id: string, version: number]
}>()
const statusText: Record<string, string> = {
  draft: '草稿',
  published: '已发布',
  archived: '已归档',
}
</script>

<template>
  <section>
    <h3>版本历史（回滚 = 发布旧版本）</h3>
    <table>
      <thead>
        <tr>
          <th>版本</th>
          <th>状态</th>
          <th>说明</th>
          <th>创建</th>
          <th>操作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="v in detail.versions" :key="v.id">
          <td>v{{ v.version }}</td>
          <td>
            <span class="badge" :class="v.status">{{ statusText[v.status] || v.status }}</span>
            <span v-if="v.id === detail.currentVersionId" class="muted">（当前）</span>
          </td>
          <td>{{ v.changeNote || '-' }}</td>
          <td class="muted">
            {{ v.createdBy }} · {{ v.createdAt ? formatChinaDateTime(v.createdAt) : '-' }}
          </td>
          <td class="ops">
            <button :disabled="busy" @click="emit('view', v.content)">查看</button>
            <button
              v-if="v.status !== 'published'"
              :disabled="busy"
              @click="emit('publish', v.id, v.version)"
            >
              发布
            </button>
            <button
              v-if="v.status === 'draft'"
              class="danger"
              :disabled="busy"
              @click="emit('remove', v.id, v.version)"
            >
              删除
            </button>
          </td>
        </tr>
      </tbody>
    </table>
  </section>
</template>

<style scoped>
.muted {
  color: var(--text-secondary);
  font-weight: 400;
  font-size: var(--font-sm);
}
button {
  border: 1px solid var(--border-dark);
  background: var(--surface);
  border-radius: var(--radius-sm);
  padding: 7px 12px;
  cursor: pointer;
  transition:
    border-color 0.15s,
    color 0.15s,
    background 0.15s;
}
button:hover:not(:disabled):not(.primary):not(.danger) {
  color: var(--primary);
  border-color: var(--primary);
  background: var(--primary-light);
}
button:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
button.danger {
  color: var(--danger);
  border-color: var(--danger-border);
}
button.danger:hover:not(:disabled) {
  background: var(--danger-light);
}
table {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--font-sm);
}
th,
td {
  text-align: left;
  padding: 8px 10px;
  border-bottom: 1px solid var(--border);
}
th {
  color: var(--text-secondary);
  font-weight: 600;
}
.badge {
  display: inline-block;
  padding: 2px 8px;
  border-radius: var(--radius-pill);
}
.badge.published {
  background: var(--success-light);
  color: var(--success);
}
.badge.draft {
  background: var(--warning-light);
  color: var(--warning);
}
.badge.archived {
  background: var(--surface-muted);
  color: var(--text-secondary);
}
.ops {
  white-space: nowrap;
}
.ops button {
  margin-right: 6px;
  padding: 4px 10px;
}
</style>
