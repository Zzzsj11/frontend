<script setup lang="ts">
import { computed } from 'vue'
import { formatAdminCell } from '../../utils/dateTime'
import type { AdminRow } from './records'
const props = defineProps<{ rows: AdminRow[]; slowRequests?: boolean }>()
defineSlots<{ actions?(props: { row: AdminRow }): unknown }>()
const columns = computed(() =>
  props.rows.length
    ? Object.keys(props.rows[0]).filter(
        (k) =>
          ![
            'capabilities',
            'traceback',
            'requestPayload',
            'stale',
            'mustChangePassword',
            'dailyChatLimit',
            'dailyImageLimit',
            'dailyVideoLimit',
            'adminRoleCodes',
            'permissions',
            'isSuperAdmin',
          ].includes(k),
      )
    : [],
)
</script>

<template>
  <section class="table-wrap">
    <table>
      <thead>
        <tr>
          <th v-for="c in columns" :key="c">{{ c }}</th>
          <th v-if="$slots.actions">操作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="row.id || row.model">
          <td v-for="c in columns" :key="c">
            <span
              :class="{
                status: c === 'status',
                slow: slowRequests && c === 'durationMs' && Number(row[c]) >= 1000,
              }"
              >{{ formatAdminCell(row[c]) }}</span
            ><span v-if="c === 'status' && row.stale" class="stale-flag">（疑似中断）</span>
          </td>
          <td v-if="$slots.actions"><slot name="actions" :row="row" /></td>
        </tr>
      </tbody>
    </table>
    <p v-if="!rows.length" class="empty">暂无数据</p>
  </section>
</template>

<style scoped src="./adminLists.css"></style>
