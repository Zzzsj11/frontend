<script setup lang="ts">
import BaseSelect from './base/BaseSelect.vue'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { fetchServerMonitoring, type ServerMonitoringSummary } from '../api/adminServerMonitoring'
import ServerResourceMetrics from './ServerResourceMetrics.vue'
import ServerResourceDetails from './ServerResourceDetails.vue'
import ServerWorkloads from './ServerWorkloads.vue'
import ServerMaintenance from './ServerMaintenance.vue'

const data = ref<ServerMonitoringSummary | null>(null)
const loading = ref(false)
const error = ref('')
const hours = ref(24)
let timer: ReturnType<typeof setInterval> | null = null

const load = async () => {
  loading.value = true
  error.value = ''
  try {
    data.value = await fetchServerMonitoring(hours.value)
  } catch (e) {
    error.value = e instanceof Error ? e.message : '监控数据加载失败'
  } finally {
    loading.value = false
  }
}
onMounted(() => {
  void load()
  timer = setInterval(() => void load(), 30_000)
})
onBeforeUnmount(() => timer && clearInterval(timer))
const latest = computed(() => data.value?.latest)
const changeRange = () => void load()
</script>

<template>
  <div class="monitor-panel">
    <div class="monitor-toolbar">
      <div>
        <h2>服务器资源监控</h2>
        <p>
          宿主机每 30 秒采样 · 队列与模型负载按采样时点聚合 · 月流量仅统计公网出站 · 自然月 300 GiB
        </p>
      </div>
      <div class="range-actions">
        <BaseSelect v-model.number="hours" @change="changeRange">
          <option :value="1">最近 1 小时</option>
          <option :value="6">最近 6 小时</option>
          <option :value="24">最近 24 小时</option>
          <option :value="168">最近 7 天</option>
          <option :value="720">最近 30 天</option>
        </BaseSelect>
        <button type="button" :disabled="loading" @click="load">
          {{ loading ? '刷新中…' : '刷新' }}
        </button>
      </div>
    </div>
    <p v-if="error" class="monitor-error">{{ error }}</p>
    <div v-if="!latest" class="empty-state">等待宿主机采集器上报第一条数据…</div>
    <template v-else>
      <p v-if="data?.stale" class="stale-warning">
        数据已超过 5 分钟未更新，请检查宿主机采集任务。
      </p>
      <ServerResourceMetrics v-if="data" :latest="latest" :points="data.points" />
      <ServerWorkloads :latest="latest" :workers="data?.workers ?? []" />
      <ServerResourceDetails v-if="data" :latest="latest" :traffic="data.traffic" />
      <ServerMaintenance
        v-if="data"
        :alerts="data.alerts"
        :runs="data.maintenanceRuns"
        @refresh="load"
        @error="error = $event"
      />
    </template>
  </div>
</template>

<style scoped>
.monitor-panel {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.monitor-toolbar,
.section-head,
.traffic-values,
.range-actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.monitor-toolbar h2,
.section-head h3 {
  margin: 0;
}
.monitor-toolbar p {
  margin: 4px 0 0;
  color: var(--palette-667085);
  font-size: 12px;
}
.range-actions button,
.maintenance-actions button {
  height: 34px;
  border: 1px solid var(--palette-d0d5dd);
  border-radius: 7px;
  background: var(--palette-ffffff);
  padding: 0 12px;
  color: var(--palette-344054);
}
.empty-state,
.compact-empty,
.stale-warning,
.monitor-error {
  padding: 16px;
  border: 1px dashed var(--palette-d0d5dd);
  border-radius: 8px;
  color: var(--palette-667085);
  background: var(--palette-ffffff);
}
.stale-warning {
  border-color: var(--palette-fec84b);
  background: var(--palette-fffaeb);
  color: var(--palette-b54708);
}
.monitor-error {
  border-color: var(--palette-fda29b);
  background: var(--palette-fef3f2);
  color: var(--palette-b42318);
}
@media (max-width: 720px) {
  .monitor-toolbar {
    align-items: flex-start;
    flex-direction: column;
  }
}
</style>
