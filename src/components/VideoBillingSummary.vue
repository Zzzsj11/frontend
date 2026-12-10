<script setup lang="ts">
import type { VideoBillingResponse } from '../api/adminVideoBilling'
defineProps<{ summary: VideoBillingResponse['summary'] }>()
const money = (value: number) => `¥${value.toFixed(6)}`
</script>

<template>
  <div class="summary">
    <article>
      <b>{{ money(summary.totalAmount) }}</b
      ><span>统计费用</span>
    </article>
    <article>
      <b>{{ summary.pricedRecords }}</b
      ><span>已计费视频</span>
    </article>
    <article class="failed">
      <b>{{ summary.failedRecords }}</b
      ><span>最终失败任务</span>
    </article>
    <article class="failed">
      <b>{{ money(summary.failedAmount) }}</b
      ><span>失败任务费用</span>
    </article>
    <article>
      <b>{{ summary.excludedRecords }}</b
      ><span>RunningHub 暂不计费</span>
    </article>
    <article class="agent-test">
      <b>{{ summary.agentTestRecords }}</b
      ><span>Agent 开发测试</span>
    </article>
  </div>
</template>

<style scoped>
.summary {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}
.summary article {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 16px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
}
.summary b {
  font-size: 20px;
}
.summary span,
small {
  color: var(--text-secondary);
  font-size: var(--font-sm);
}
.summary .failed {
  background: var(--danger-light);
  border-color: var(--danger);
}
.summary .failed b {
  color: var(--danger);
}
.summary .agent-test {
  background: var(--primary-light);
  border-color: var(--primary);
}
@media (max-width: 900px) {
  .summary {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
