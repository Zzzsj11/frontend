<script setup lang="ts">
import type { ServerMetricPoint, ServerMonitoringSummary } from '../api/adminServerMonitoring'
import { seconds } from '../utils/serverMetrics'
import { formatChinaDateTime } from '../utils/dateTime'
import { computed } from 'vue'
const props = defineProps<{
  latest: ServerMetricPoint
  workers: ServerMonitoringSummary['workers']
}>()
const workload = computed(
  () =>
    props.latest.workloads ?? {
      queues: [],
      completedLastHour: [],
      llmLastHour: { calls: 0, failed: 0, tokens: 0, avgMs: 0, p95Ms: 0 },
      configuredExecutionLimits: {},
    },
)
const workloadRows = computed(() => {
  const kinds = new Set([
    ...workload.value.queues.map((item) => item.kind),
    ...workload.value.completedLastHour.map((item) => item.kind),
  ])
  return [...kinds].sort().map(
    (kind) =>
      workload.value.queues.find((item) => item.kind === kind) ?? {
        kind,
        queued: 0,
        running: 0,
        oldestQueuedSeconds: 0,
      },
  )
})
</script>

<template>
  <section class="monitor-card">
    <div class="section-head">
      <h3>任务队列与吞吐</h3>
      <span>提交量 ≠ 同时执行量</span>
    </div>
    <div class="table-scroll">
      <table>
        <thead>
          <tr>
            <th>任务类型</th>
            <th>排队</th>
            <th>运行</th>
            <th>最久等待</th>
            <th>近 1h 成功/失败</th>
            <th>排队 P95</th>
            <th>执行 P95</th>
            <th>端到端 P95</th>
            <th>确认覆盖</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in workloadRows" :key="item.kind">
            <td>{{ item.kind }}</td>
            <td>{{ item.queued }}</td>
            <td>{{ item.running }}</td>
            <td>{{ seconds(item.oldestQueuedSeconds) }}</td>
            <td>
              {{ workload.completedLastHour.find((x) => x.kind === item.kind)?.success ?? 0 }} /
              {{ workload.completedLastHour.find((x) => x.kind === item.kind)?.failed ?? 0 }}
            </td>
            <td>
              {{
                seconds(
                  workload.completedLastHour.find((x) => x.kind === item.kind)?.queue_wait_seconds
                    .p95 ?? 0,
                )
              }}
            </td>
            <td>
              {{
                seconds(
                  workload.completedLastHour.find((x) => x.kind === item.kind)?.execution_seconds
                    .p95 ?? 0,
                )
              }}
            </td>
            <td>
              {{
                seconds(
                  workload.completedLastHour.find((x) => x.kind === item.kind)?.end_to_end_seconds
                    .p95 ?? 0,
                )
              }}
            </td>
            <td>
              {{
                (
                  workload.completedLastHour.find((x) => x.kind === item.kind)
                    ?.observationCoveragePercent ?? 0
                ).toFixed(0)
              }}%
            </td>
          </tr>
          <tr v-if="!workloadRows.length">
            <td colspan="9">当前无排队或运行任务</td>
          </tr>
        </tbody>
      </table>
    </div>
    <div class="capacity-list">
      <span v-for="(limit, name) in workload.configuredExecutionLimits" :key="name"
        ><b>{{ name }}</b> {{ limit }} 槽</span
      >
    </div>
  </section>

  <section class="monitor-card">
    <div class="section-head">
      <h3>Worker 实例与排空状态</h3>
      <span>进程心跳超过两倍租约未更新时标记离线</span>
    </div>
    <div class="table-scroll">
      <table>
        <thead>
          <tr>
            <th>任务类型</th>
            <th>状态</th>
            <th>在途任务</th>
            <th>版本</th>
            <th>最近心跳</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="worker in workers ?? []" :key="worker.id">
            <td>{{ worker.kinds.join('、') }}</td>
            <td>
              <span class="worker-status" :class="worker.status">{{ worker.status }}</span>
            </td>
            <td>{{ worker.activeJobs }}</td>
            <td>{{ worker.version.replace(/^git-/, '').slice(0, 7) }}</td>
            <td>{{ formatChinaDateTime(worker.lastHeartbeatAt) }}</td>
          </tr>
          <tr v-if="!workers?.length">
            <td colspan="5">暂无 Worker 注册信息</td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>

<style scoped>
.capacity-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 16px;
  margin-top: 12px;
  color: var(--palette-667085);
  font-size: 12px;
}
.worker-status {
  color: var(--success);
  font-weight: 650;
}
.worker-status.draining {
  color: var(--warning);
}
.worker-status.drained,
.worker-status.offline {
  color: var(--danger);
}
</style>

<style scoped src="./ServerMonitoringCards.css"></style>
