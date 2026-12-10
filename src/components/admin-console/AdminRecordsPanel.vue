<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { apiRequest } from '../../api/client'
import type { AdminRow } from './records'
import AdminPagination from '../base/AdminPagination.vue'
import BaseSelect from '../base/BaseSelect.vue'
import AdminRecordTable from './AdminRecordTable.vue'
import { useAdminList } from './useAdminList'
import AdminLogDetail from './AdminLogDetail.vue'
/** 接口耗时页：批次选项 */
interface ReqRun {
  runId: string
  requests: number
  avgMs: number
  maxMs: number
  errors: number
}
const props = defineProps<{
  tab: 'projects' | 'models' | 'errors' | 'audit' | 'llm' | 'requests'
  refresh: number
}>()
const detailId = ref('')
const llmFilters = ref({ projectTaskId: '', operation: '', status: '', origin: '', agentRunId: '' })
const reqFilters = ref({ runId: '', path: '' })
const reqRuns = ref<ReqRun[]>([])
const pageOffset = ref(0)
const pageSize = 50
const currentPage = computed(() => Math.floor(pageOffset.value / pageSize) + 1)
const searchPaged = () => {
  pageOffset.value = 0
  void load()
}
const llmEndpoint = computed(() => {
  const query = new URLSearchParams()
  if (llmFilters.value.projectTaskId.trim())
    query.set('projectTaskId', llmFilters.value.projectTaskId.trim())
  if (llmFilters.value.operation.trim()) query.set('operation', llmFilters.value.operation.trim())
  if (llmFilters.value.status) query.set('status', llmFilters.value.status)
  if (llmFilters.value.origin) query.set('origin', llmFilters.value.origin)
  if (llmFilters.value.agentRunId.trim())
    query.set('agentRunId', llmFilters.value.agentRunId.trim())
  query.set('limit', String(pageSize))
  query.set('offset', String(pageOffset.value))
  return `/admin/llm-calls?${query.toString()}`
})
const reqEndpoint = computed(() => {
  const query = new URLSearchParams()
  if (reqFilters.value.runId) query.set('runId', reqFilters.value.runId)
  if (reqFilters.value.path.trim()) query.set('path', reqFilters.value.path.trim())
  query.set('limit', String(pageSize))
  query.set('offset', String(pageOffset.value))
  return `/admin/request-logs?${query.toString()}`
})
const loadReqRuns = async () => {
  try {
    reqRuns.value = await apiRequest<ReqRun[]>('/admin/request-logs/runs')
  } catch {
    reqRuns.value = []
  }
}
const endpoint = computed(
  () =>
    ({
      projects: `/admin/projects?limit=${pageSize}&offset=${pageOffset.value}`,
      models: '/admin/models',
      errors: `/admin/api-errors?limit=${pageSize}&offset=${pageOffset.value}`,
      audit: `/admin/audit-logs?limit=${pageSize}&offset=${pageOffset.value}`,
      llm: llmEndpoint.value,
      requests: reqEndpoint.value,
    })[props.tab],
)
const { rows, total, loading, load, error, notice } = useAdminList(
  () => endpoint.value,
  () => props.refresh,
)
watch(
  () => props.tab,
  (tab) => {
    if (tab === 'requests') void loadReqRuns()
  },
  { immediate: true },
)
const changePage = (page: number) => {
  pageOffset.value = (page - 1) * pageSize
  void load()
}
const toggleModel = async (row: AdminRow) => {
  await apiRequest(`/admin/models/${row.id}`, {
    method: 'PATCH',
    body: JSON.stringify({ status: row.status === 'active' ? 'disabled' : 'active' }),
  })
  await load()
}
defineExpose({ loading })
</script>

<template>
  <p v-if="error" class="error">{{ error }}</p>
  <p v-if="notice" class="notice">{{ notice }}</p>
  <p v-if="loading">加载中…</p>
  <div v-if="tab === 'requests'" class="filters">
    <BaseSelect v-model="reqFilters.runId" @change="searchPaged">
      <option value="">全部批次</option>
      <option v-for="r in reqRuns" :key="r.runId" :value="r.runId">
        {{ r.runId }}（{{ r.requests }} 次 · 均 {{ r.avgMs }}ms · 峰 {{ r.maxMs }}ms · 错
        {{ r.errors }}）
      </option>
    </BaseSelect>
    <input
      v-model="reqFilters.path"
      placeholder="路径过滤 如 /api/auth"
      @keyup.enter="searchPaged"
    />
    <button class="refresh" @click="searchPaged">查询</button>
  </div>
  <div v-if="tab === 'llm'" class="filters">
    <input v-model="llmFilters.projectTaskId" placeholder="projectTaskId 过滤" />
    <input v-model="llmFilters.operation" placeholder="operation 如 ass_scene_plan" />
    <BaseSelect v-model="llmFilters.origin" aria-label="调用来源">
      <option value="">全部来源</option>
      <option value="business">正常业务</option>
      <option value="agent_test">Agent 开发测试</option>
      <option value="legacy_unknown">历史来源未知</option>
    </BaseSelect>
    <input v-model="llmFilters.agentRunId" placeholder="Agent 批次" />
    <BaseSelect v-model="llmFilters.status">
      <option value="">全部状态</option>
      <option value="ok">ok</option>
      <option value="error">error</option>
    </BaseSelect>
    <button class="refresh" @click="searchPaged">查询</button>
  </div>
  <AdminPagination
    v-if="tab !== 'models'"
    :page="currentPage"
    :total="total"
    :page-size="pageSize"
    position="顶部"
    class="pager-bar"
    @change="changePage"
  />
  <AdminRecordTable :rows="rows" :slow-requests="tab === 'requests'">
    <template v-if="['models', 'llm', 'requests', 'errors'].includes(tab)" #actions="{ row }">
      <button v-if="tab === 'models'" class="action" @click="toggleModel(row)">
        {{ row.status === 'active' ? '停用' : '启用' }}
      </button>
      <button v-else class="action" @click="detailId = row.id || ''">详情</button></template
    ></AdminRecordTable
  >
  <AdminPagination
    v-if="tab !== 'models'"
    :page="currentPage"
    :total="total"
    :page-size="pageSize"
    position="底部"
    class="pager-bar"
    @change="changePage"
  />
  <AdminLogDetail
    v-if="detailId && (tab === 'llm' || tab === 'requests' || tab === 'errors')"
    :id="detailId"
    :kind="tab"
    @close="detailId = ''"
  />
</template>

<style scoped src="./adminLists.css"></style>
