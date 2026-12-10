<script setup lang="ts">
import type { ServerHistoryPoint, ServerMetricPoint } from '../api/adminServerMonitoring'
import { bytes, mbps, seconds } from '../utils/serverMetrics'

const props = defineProps<{ latest: ServerMetricPoint; points: ServerHistoryPoint[] }>()
const graphPoints = (field: 'cpu' | 'memory' | 'disk' | 'network') => {
  const rows = props.points
  if (!rows.length) return ''
  const values = rows.map((item) => {
    if (field === 'cpu') return item.cpuPercent
    if (field === 'memory') return item.memoryUsedPercent
    if (field === 'disk') return item.diskUsedPercent
    return Math.max(item.networkTxBps, item.networkRxBps)
  })
  const max = field === 'network' ? Math.max(1, ...values) : 100
  return values
    .map(
      (value, index) =>
        `${(index / Math.max(1, values.length - 1)) * 100},${40 - (value / max) * 38}`,
    )
    .join(' ')
}

const cardTone = (value: number, warning: number, critical: number) =>
  value >= critical ? 'critical' : value >= warning ? 'warning' : 'healthy'
</script>

<template>
  <section class="metric-grid">
    <article :class="cardTone(latest.cpuPercent, 80, 95)">
      <span>CPU</span><b>{{ latest.cpuPercent.toFixed(1) }}%</b>
      <small>负载 {{ latest.load.map((x) => x.toFixed(2)).join(' / ') }}</small>
      <svg viewBox="0 0 100 40" preserveAspectRatio="none">
        <polyline :points="graphPoints('cpu')" />
      </svg>
    </article>
    <article :class="cardTone(latest.memoryUsedPercent, 80, 90)">
      <span>内存</span><b>{{ latest.memoryUsedPercent.toFixed(1) }}%</b>
      <small
        >可用 {{ bytes(latest.memoryAvailableBytes) }} / {{ bytes(latest.memoryTotalBytes) }}</small
      >
      <svg viewBox="0 0 100 40" preserveAspectRatio="none">
        <polyline :points="graphPoints('memory')" />
      </svg>
    </article>
    <article :class="cardTone(latest.diskUsedPercent, 75, 90)">
      <span>磁盘</span><b>{{ latest.diskUsedPercent.toFixed(1) }}%</b>
      <small
        >可用 {{ bytes(latest.diskAvailableBytes) }} / {{ bytes(latest.diskTotalBytes) }}</small
      >
      <svg viewBox="0 0 100 40" preserveAspectRatio="none">
        <polyline :points="graphPoints('disk')" />
      </svg>
    </article>
    <article class="healthy">
      <span>实时带宽 · {{ latest.interface }}</span
      ><b>{{ mbps(latest.networkTxBps) }}</b>
      <small>出站 ↑ {{ mbps(latest.networkTxBps) }} · 入站 ↓ {{ mbps(latest.networkRxBps) }}</small>
      <svg viewBox="0 0 100 40" preserveAspectRatio="none">
        <polyline :points="graphPoints('network')" />
      </svg>
    </article>
  </section>

  <section class="metric-grid operational-grid">
    <article :class="cardTone(latest.cpuIowaitPercent ?? 0, 15, 30)">
      <span>CPU I/O 等待</span><b>{{ (latest.cpuIowaitPercent ?? 0).toFixed(1) }}%</b>
      <small>持续超过 15% 表示磁盘正在拖慢任务</small>
    </article>
    <article
      :class="
        cardTone(
          latest.swapTotalBytes
            ? (((latest.swapTotalBytes ?? 0) - (latest.swapFreeBytes ?? 0)) /
                latest.swapTotalBytes) *
                100
            : 0,
          50,
          80,
        )
      "
    >
      <span>Swap</span
      ><b>{{ bytes((latest.swapTotalBytes ?? 0) - (latest.swapFreeBytes ?? 0)) }}</b>
      <small>总计 {{ bytes(latest.swapTotalBytes ?? 0) }}</small>
    </article>
    <article class="healthy">
      <span>磁盘吞吐</span><b>写 {{ bytes(latest.diskWriteBps ?? 0) }}/s</b>
      <small
        >读 {{ bytes(latest.diskReadBps ?? 0) }}/s · {{ (latest.diskReadIops ?? 0).toFixed(1) }}/{{
          (latest.diskWriteIops ?? 0).toFixed(1)
        }}
        IOPS</small
      >
    </article>
    <article class="healthy">
      <span>LLM · 最近 1 小时</span><b>{{ latest.workloads?.llmLastHour?.calls ?? 0 }} 次</b>
      <small
        >P95 {{ seconds((latest.workloads?.llmLastHour?.p95Ms ?? 0) / 1000) }} ·
        {{ latest.workloads?.llmLastHour?.tokens ?? 0 }} tokens</small
      >
    </article>
  </section>
</template>

<style scoped src="./ServerResourceMetrics.css"></style>

<style scoped src="./ServerMonitoringCards.css"></style>
