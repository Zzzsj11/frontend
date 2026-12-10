<script setup lang="ts">
import type { ServerMetricPoint, ServerMonitoringSummary } from '../api/adminServerMonitoring'
import { bytes } from '../utils/serverMetrics'
defineProps<{ latest: ServerMetricPoint; traffic: ServerMonitoringSummary['traffic'] }>()
</script>
<template>
  <section class="monitor-card">
    <div class="section-head">
      <h3>文件系统</h3>
      <span>同时监控容量与 inode</span>
    </div>
    <div class="table-scroll">
      <table>
        <thead>
          <tr>
            <th>挂载路径</th>
            <th>已用</th>
            <th>可用</th>
            <th>inode 已用</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="fs in latest.filesystems ?? []" :key="fs.path">
            <td>{{ fs.path }}</td>
            <td>
              {{
                (((fs.totalBytes - fs.availableBytes) / Math.max(1, fs.totalBytes)) * 100).toFixed(
                  1,
                )
              }}%
            </td>
            <td>{{ bytes(fs.availableBytes) }}</td>
            <td>
              {{
                (((fs.inodeTotal - fs.inodeFree) / Math.max(1, fs.inodeTotal)) * 100).toFixed(1)
              }}%
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>

  <section class="monitor-card traffic-card">
    <div class="section-head">
      <h3>月度公网出站流量</h3>
      <strong>{{ traffic.usedPercent.toFixed(2) }}%</strong>
    </div>
    <div class="progress">
      <i :style="{ width: `${Math.min(100, traffic.usedPercent ?? 0)}%` }"></i>
    </div>
    <div class="traffic-values">
      <span
        >已用 <b>{{ bytes(traffic.egressBytes) }}</b></span
      >
      <span
        >剩余 <b>{{ bytes(traffic.remainingBytes) }}</b></span
      >
      <span
        >配额 <b>{{ bytes(traffic.quotaBytes) }}</b></span
      >
      <span
        >周期 <b>{{ traffic.month }} 自然月</b></span
      >
    </div>
  </section>

  <section class="monitor-card">
    <div class="section-head">
      <h3>容器资源</h3>
      <span>{{ latest.containers.length }} 个容器</span>
    </div>
    <div class="table-scroll">
      <table>
        <thead>
          <tr>
            <th>容器</th>
            <th>CPU</th>
            <th>内存</th>
            <th>内存用量</th>
            <th>网络 IO</th>
            <th>磁盘 IO</th>
            <th>进程数</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in latest.containers" :key="item.name">
            <td>{{ item.name }}</td>
            <td>{{ item.cpuPercent.toFixed(2) }}%</td>
            <td>{{ item.memoryPercent.toFixed(2) }}%</td>
            <td>{{ item.memoryUsage }}</td>
            <td>{{ item.networkIO }}</td>
            <td>{{ item.blockIO }}</td>
            <td>{{ item.pids ?? 0 }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>
<style scoped src="./ServerMonitoringCards.css"></style>
<style scoped>
.progress {
  height: 10px;
  margin: 15px 0;
  border-radius: 6px;
  background: var(--palette-eaecf0);
  overflow: hidden;
}
.progress i {
  display: block;
  height: 100%;
  border-radius: 6px;
  background: linear-gradient(
    90deg,
    var(--palette-12b76a),
    var(--palette-f79009),
    var(--palette-f04438)
  );
}
.traffic-values {
  justify-content: flex-start;
  flex-wrap: wrap;
}
.traffic-values span {
  min-width: 150px;
  color: var(--palette-667085);
  font-size: 12px;
}
.traffic-values b {
  color: var(--palette-344054);
}
@media (max-width: 720px) {
  .traffic-values {
    align-items: flex-start;
    flex-direction: column;
  }
}
</style>
