<script setup lang="ts">
import { computed, ref } from 'vue'
import { apiRequest } from '../../api/client'
import type { AdminRow } from './records'
import AdminPagination from '../base/AdminPagination.vue'
import BaseSelect from '../base/BaseSelect.vue'
import AdminJobRelease from '../AdminJobRelease.vue'
import AdminRecordTable from './AdminRecordTable.vue'
import { useAdminList } from './useAdminList'
const props = defineProps<{ refresh: number }>()
const jobFilters = ref({ kind: '', status: '', q: '' })
const jobPage = ref(1)
const jobPageSize = 50
const syncing = ref('')
const jobsEndpoint = computed(() => {
  const query = new URLSearchParams()
  if (jobFilters.value.kind) query.set('kind', jobFilters.value.kind)
  if (jobFilters.value.status) query.set('status', jobFilters.value.status)
  if (jobFilters.value.q.trim()) query.set('q', jobFilters.value.q.trim())
  query.set('page', String(jobPage.value))
  query.set('page_size', String(jobPageSize))
  return `/admin/jobs?${query.toString()}`
})
const { error, notice, loading, rows, total, load } = useAdminList(
  () => jobsEndpoint.value,
  () => props.refresh,
)
const changePage = (page: number) => {
  jobPage.value = page
  void load()
}
const searchJobs = () => {
  jobPage.value = 1
  void load()
}
const syncJob = async (row: AdminRow) => {
  syncing.value = row.id ?? ''
  notice.value = ''
  error.value = ''
  try {
    const result = await apiRequest<{ providerStatus?: string; action?: string }>(
      `/admin/jobs/${row.id}/sync`,
      { method: 'POST' },
    )
    const actionText: Record<string, string> = {
      recovered: '已挽回结果并落库',
      billing_refreshed: '已刷新平台积分结算',
      failed: '已同步失败原因',
      resumed: '已重新挂起轮询',
      unchanged: '状态一致无需处理',
      skipped: '任务正在执行中',
    }
    notice.value = `同步完成：供应商状态 ${result.providerStatus ?? '-'} · ${actionText[result.action ?? ''] || result.action}`
    await load()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '同步失败'
  } finally {
    syncing.value = ''
  }
}
defineExpose({ loading })
</script>

<template>
  <p v-if="error" class="error">{{ error }}</p>
  <p v-if="notice" class="notice">{{ notice }}</p>
  <p v-if="loading">加载中…</p>
  <div class="filters">
    <BaseSelect v-model="jobFilters.kind" @change="searchJobs">
      <option value="">全部类型</option>
      <option value="image">图片</option>
      <option value="video">视频</option>
    </BaseSelect>
    <BaseSelect v-model="jobFilters.status" @change="searchJobs">
      <option value="">全部状态</option>
      <option value="queued">queued</option>
      <option value="running">running</option>
      <option value="succeeded">succeeded</option>
      <option value="failed">failed</option>
      <option value="manual_review">待人工核对</option>
      <option value="auto_reconciling">自动恢复原视频</option>
      <option value="cancelled">cancelled</option>
    </BaseSelect>
    <input v-model="jobFilters.q" placeholder="任务ID / 供应商任务ID" @keyup.enter="searchJobs" />
    <button class="refresh" @click="searchJobs">查询</button>
    <AdminJobRelease
      v-if="['auto_reconciling', 'manual_review'].includes(jobFilters.status)"
      @released="load"
    />
  </div>
  <AdminPagination
    :page="jobPage"
    :total="total"
    :page-size="jobPageSize"
    position="顶部"
    class="pager-bar"
    @change="changePage"
  />
  <AdminRecordTable :rows="rows"
    ><template #actions="{ row }">
      <AdminJobRelease
        v-if="['manual_review', 'auto_reconciling'].includes(String(row.phase)) && row.id"
        :job-id="row.id"
        :has-platform-task="Boolean(row.providerTaskId)"
        @released="load"
      />
      <button
        v-if="row.providerTaskId"
        class="action"
        :disabled="syncing === row.id"
        @click="syncJob(row)"
      >
        {{ syncing === row.id ? '同步中…' : '同步' }}
      </button>
    </template></AdminRecordTable
  >
  <AdminPagination
    :page="jobPage"
    :total="total"
    :page-size="jobPageSize"
    position="底部"
    class="pager-bar"
    @change="changePage"
  />
</template>

<style scoped src="./adminLists.css"></style>
