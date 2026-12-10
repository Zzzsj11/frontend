<script setup lang="ts">
import { useAdminList } from './useAdminList'
import { computed } from 'vue'
import { formatAdminJson } from '../../utils/dateTime'
const props = defineProps<{ refresh: number }>()
const {
  data: result,
  loading,
  error,
} = useAdminList(
  () => '/admin/dashboard',
  () => props.refresh,
)
const data = computed(() => (Array.isArray(result.value) ? null : result.value))
defineExpose({ loading })
</script>

<template>
  <p v-if="loading">加载中…</p>
  <p v-else-if="error" class="error">{{ error }}</p>
  <section v-else-if="data" class="cards">
    <article>
      <b>{{ data.users }}</b
      ><span>用户</span>
    </article>
    <article>
      <b>{{ data.projects }}</b
      ><span>项目</span>
    </article>
    <article>
      <b>{{ data.jobs }}</b
      ><span>生成任务</span>
    </article>
    <article>
      <b>{{ data.systemHumans }}</b
      ><span>系统人物</span>
    </article>
    <article>
      <b>{{ data.errors }}</b
      ><span>错误记录</span>
    </article>
    <article>
      <b>{{ data.usage?.totalTokens || 0 }}</b
      ><span>累计 Token</span>
    </article>
    <article class="wide">
      <h3>任务状态</h3>
      <pre>{{ formatAdminJson(data.jobStatuses, 2) }}</pre>
    </article>
    <article class="wide">
      <h3>Token 构成</h3>
      <p>输入 {{ data.usage?.inputTokens || 0 }} / 输出 {{ data.usage?.outputTokens || 0 }}</p>
    </article>
  </section>
</template>

<style scoped>
.cards {
  display: grid;
  grid-template-columns: repeat(3, minmax(160px, 1fr));
  gap: 16px;
}
.cards article {
  background: var(--admin-surface);
  border: 1px solid var(--admin-border);
  border-radius: 8px;
  padding: 20px 22px;
  display: flex;
  flex-direction: column;
  box-shadow: var(--shadow-card);
}
.cards b {
  font-size: 30px;
  color: var(--primary);
}
.cards span {
  color: var(--text-secondary);
  margin-top: 8px;
}
.cards .wide {
  grid-column: span 3;
}
.error {
  padding: 10px 14px;
  background: var(--danger-light);
  border-radius: var(--radius-sm);
  color: var(--danger);
  font-size: 13px;
}
@media (max-width: 640px) {
  .cards {
    grid-template-columns: 1fr;
  }
  .cards .wide {
    grid-column: auto;
  }
}
</style>
