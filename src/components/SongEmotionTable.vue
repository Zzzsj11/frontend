<script setup lang="ts">
import { formatChinaDateTime } from '../utils/dateTime'
import type { SongEmotionProfile } from '../api/adminSongEmotions'
defineProps<{ items: SongEmotionProfile[]; busy: boolean }>()
const emit = defineEmits<{ edit: [item: SongEmotionProfile]; remove: [code: string] }>()
const confirmingCode = defineModel<string>('confirmation', { required: true })
</script>

<template>
  <div class="table-scroll">
    <table>
      <thead>
        <tr>
          <th>歌曲编号</th>
          <th>歌名</th>
          <th>歌手</th>
          <th>分类</th>
          <th>季节</th>
          <th>状态</th>
          <th>更新时间</th>
          <th>操作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="item in items" :key="item.songCode">
          <td>{{ item.songCode }}</td>
          <td>{{ item.songName }}</td>
          <td>{{ item.artists || '-' }}</td>
          <td>
            {{
              [item.primaryCategory, item.secondaryCategory, item.tertiaryCategory]
                .filter(Boolean)
                .join(' / ') || '-'
            }}
          </td>
          <td>{{ item.seasons || '-' }}</td>
          <td>{{ item.status }}</td>
          <td>{{ formatChinaDateTime(item.updatedAt) }}</td>
          <td class="actions">
            <button type="button" @click="emit('edit', item)">编辑</button>
            <template v-if="confirmingCode === item.songCode">
              <button
                class="danger"
                type="button"
                :disabled="busy"
                @click="emit('remove', item.songCode)"
              >
                确认删除
              </button>
              <button type="button" @click="confirmingCode = ''">取消</button>
            </template>
            <button class="danger" type="button" @click="confirmingCode = item.songCode">
              删除
            </button>
          </td>
        </tr>
        <tr v-if="!items.length">
          <td colspan="8" class="empty">暂无数据</td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
button {
  padding: 7px 11px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--surface);
  color: var(--text);
  cursor: pointer;
}
.danger {
  color: var(--danger);
}
.table-scroll {
  overflow-x: auto;
}
table {
  width: 100%;
  border-collapse: collapse;
}
th,
td {
  padding: 10px;
  border-bottom: 1px solid var(--border);
  text-align: left;
  white-space: nowrap;
}
.empty {
  text-align: center;
  color: var(--text-secondary);
}
</style>
