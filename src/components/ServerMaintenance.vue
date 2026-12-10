<script setup lang="ts">
import type { ServerMonitoringSummary } from '../api/adminServerMonitoring'
import { formatChinaDateTime } from '../utils/dateTime'
import { computed, ref } from 'vue'
import { dryRunServerMaintenance } from '../api/adminServerMonitoring'
const props = defineProps<{
  alerts: ServerMonitoringSummary['alerts']
  runs: ServerMonitoringSummary['maintenanceRuns']
}>()
const emit = defineEmits<{ refresh: []; error: [message: string] }>()
const maintenanceBusy = ref('')
const runDry = async (action: string) => {
  maintenanceBusy.value = action
  try {
    await dryRunServerMaintenance(action)
    emit('refresh')
  } catch (e) {
    emit('error', e instanceof Error ? e.message : '分析失败')
  } finally {
    maintenanceBusy.value = ''
  }
}
const activeAlerts = computed(() => props.alerts.filter((item) => item.status === 'active') ?? [])
</script>

<template>
  <section class="two-columns">
    <article class="monitor-card">
      <div class="section-head">
        <h3>告警记录</h3>
        <span>{{ activeAlerts.length }} 条活动告警</span>
      </div>
      <div v-if="!alerts.length" class="compact-empty">暂无告警</div>
      <div v-for="alert in alerts" :key="alert.id" class="alert-row" :class="alert.severity">
        <b>{{ alert.title }}</b
        ><span>{{ alert.message }}</span
        ><small>{{ alert.status }} · {{ formatChinaDateTime(alert.lastObservedAt) }}</small>
      </div>
    </article>
    <article class="monitor-card">
      <div class="section-head">
        <h3>安全维护分析</h3>
        <span>第一阶段仅 dry-run，不执行删除</span>
      </div>
      <div class="maintenance-actions">
        <button type="button" :disabled="!!maintenanceBusy" @click="runDry('cleanup_temp_files')">
          分析临时文件
        </button>
        <button
          type="button"
          :disabled="!!maintenanceBusy"
          @click="runDry('cleanup_dangling_images')"
        >
          分析无用镜像
        </button>
        <button type="button" :disabled="!!maintenanceBusy" @click="runDry('rotate_logs')">
          分析日志轮转
        </button>
      </div>
      <div v-for="run in runs" :key="run.id" class="maintenance-row">
        <b>{{ run.action }}</b
        ><span>{{ run.summary }}</span
        ><small>{{ formatChinaDateTime(run.createdAt) }}</small>
      </div>
    </article>
  </section>
</template>

<style scoped>
.range-actions button,
.maintenance-actions button {
  height: 34px;
  border: 1px solid var(--palette-d0d5dd);
  border-radius: 7px;
  background: var(--palette-ffffff);
  padding: 0 12px;
  color: var(--palette-344054);
}
.two-columns {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 16px;
}
.alert-row,
.maintenance-row {
  display: grid;
  gap: 3px;
  margin-top: 10px;
  padding: 10px;
  border-left: 3px solid var(--palette-f79009);
  background: var(--palette-fffaeb);
}
.alert-row.critical {
  border-color: var(--palette-f04438);
  background: var(--palette-fef3f2);
}
.alert-row span,
.maintenance-row span {
  font-size: 12px;
  color: var(--palette-475467);
}
.alert-row small,
.maintenance-row small {
  font-size: 10px;
  color: var(--palette-98a2b3);
}
.maintenance-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 12px;
}
.maintenance-actions button {
  cursor: pointer;
}
.maintenance-row {
  border-left-color: var(--palette-667085);
  background: var(--palette-f9fafb);
}
@media (max-width: 720px) {
  .two-columns {
    grid-template-columns: 1fr;
  }
}
</style>

<style scoped src="./ServerMonitoringCards.css"></style>
