<script setup lang="ts">
import { ref, watch } from 'vue'
import { apiRequest } from '../../api/client'
import BaseModal from '../base/BaseModal.vue'
import { formatChinaDateTime, formatAdminJson } from '../../utils/dateTime'
/** 请求详情弹窗数据 */
interface ReqDetail {
  method: string
  path: string
  statusCode: number
  durationMs: number
  createdAt: string
  runId?: string
  queryString?: string
  requestPayload?: unknown
  responseBody?: unknown
}

/** LLM 调用详情弹窗数据 */
interface LlmDetail {
  operation: string
  model: string
  status: string
  durationMs: number
  inputTokens: number
  outputTokens: number
  cachedInputTokens: number
  requestId?: string
  createdAt: string
  error?: string
  generationOrigin?: string
  agentName?: string
  agentRunId?: string
  requestMessages?: { role: string; content: string }[]
  responseText?: string
}
const props = defineProps<{ id: string; kind: 'llm' | 'requests' | 'errors' }>()
const emit = defineEmits<{ close: [] }>()
const reqDetail = ref<ReqDetail | null>(null)
interface ErrorDetail {
  errorCode: string
  method: string
  path: string
  message: string
  traceback: string
  requestPayload: unknown
  createdAt: string
}
const errorDetail = ref<ErrorDetail | null>(null)
const llmDetail = ref<LlmDetail | null>(null)
const detailLoading = ref(true)
const error = ref('')
watch(
  () => [props.id, props.kind],
  async (_new, _old, onCleanup) => {
    const abort = new AbortController()
    onCleanup(() => abort.abort())
    detailLoading.value = true
    error.value = ''
    try {
      if (props.kind === 'llm')
        llmDetail.value = await apiRequest<LlmDetail>(`/admin/llm-calls/${props.id}`, {
          signal: abort.signal,
        })
      else if (props.kind === 'errors')
        errorDetail.value = await apiRequest<ErrorDetail>(`/admin/api-errors/${props.id}`, {
          signal: abort.signal,
        })
      else
        reqDetail.value = await apiRequest<ReqDetail>(`/admin/request-logs/${props.id}`, {
          signal: abort.signal,
        })
    } catch (reason) {
      if (!abort.signal.aborted)
        error.value = reason instanceof Error ? reason.message : '详情加载失败'
    } finally {
      if (!abort.signal.aborted) detailLoading.value = false
    }
  },
  { immediate: true },
)
</script>

<template>
  <BaseModal :open="kind === 'errors'" title="错误详情" width="960px" @close="emit('close')">
    <div class="detail-body">
      <p v-if="detailLoading">加载中…</p>
      <p v-else-if="error" class="error">{{ error }}</p>
      <template v-else-if="errorDetail">
        <p class="meta">
          {{ errorDetail.errorCode }} · {{ errorDetail.method }} {{ errorDetail.path }} ·
          {{ formatChinaDateTime(errorDetail.createdAt) }}
        </p>
        <p>{{ errorDetail.message }}</p>
        <h3>请求诊断</h3>
        <pre class="payload">{{ formatAdminJson(errorDetail.requestPayload, 2) }}</pre>
        <template v-if="errorDetail.traceback">
          <h3>调用栈</h3>
          <pre class="payload">{{ errorDetail.traceback }}</pre>
        </template>
      </template>
    </div>
  </BaseModal>
  <BaseModal :open="kind === 'requests'" title="请求详情" width="960px" @close="emit('close')">
    <div class="detail-body">
      <p v-if="detailLoading">加载中…</p>
      <p v-else-if="error" class="error">{{ error }}</p>
      <template v-else-if="reqDetail">
        <p class="meta">
          {{ reqDetail.method }} {{ reqDetail.path }} · {{ reqDetail.statusCode }} · 耗时
          {{ reqDetail.durationMs }}ms · {{ formatChinaDateTime(reqDetail.createdAt) }}
        </p>
        <p class="meta">
          runId: {{ reqDetail.runId || '-' }}
          <template v-if="reqDetail.queryString"> · query: {{ reqDetail.queryString }}</template>
        </p>
        <h3>输入参数</h3>
        <pre class="payload">{{ formatAdminJson(reqDetail.requestPayload, 2) }}</pre>
        <h3>输出</h3>
        <pre class="payload">{{ formatAdminJson(reqDetail.responseBody, 2) }}</pre>
      </template>
    </div>
  </BaseModal>
  <BaseModal :open="kind === 'llm'" title="LLM 调用详情" width="960px" @close="emit('close')">
    <div class="detail-body">
      <p v-if="detailLoading">加载中…</p>
      <p v-else-if="error" class="error">{{ error }}</p>
      <template v-else-if="llmDetail">
        <p class="meta">
          {{ llmDetail.operation }} · {{ llmDetail.model }} · {{ llmDetail.status }} · 耗时
          {{ (llmDetail.durationMs / 1000).toFixed(1) }}s · token 入 {{ llmDetail.inputTokens }} /
          出 {{ llmDetail.outputTokens }} / 缓存 {{ llmDetail.cachedInputTokens }}
        </p>
        <p class="meta">
          requestId: {{ llmDetail.requestId || '-' }} ·
          {{ formatChinaDateTime(llmDetail.createdAt) }}
        </p>
        <p class="meta">
          来源：{{
            llmDetail.generationOrigin === 'agent_test'
              ? 'Agent 开发测试'
              : llmDetail.generationOrigin === 'business'
                ? '正常业务'
                : '历史来源未知'
          }}
          · {{ llmDetail.agentName || '-' }} · {{ llmDetail.agentRunId || '-' }}
        </p>
        <p v-if="llmDetail.error" class="error">{{ llmDetail.error }}</p>
        <h3>请求消息（{{ llmDetail.requestMessages?.length || 0 }} 条）</h3>
        <pre v-for="(m, i) in llmDetail.requestMessages || []" :key="i" class="payload">
[{{ m.role }}] {{ m.content }}</pre>
        <h3>模型返回原文</h3>
        <pre class="payload">{{ llmDetail.responseText || '（空）' }}</pre>
      </template>
    </div>
  </BaseModal>
</template>

<style scoped>
.error {
  padding: 10px 14px;
  background: var(--danger-light);
  border-radius: var(--radius-sm);
  color: var(--danger);
  font-size: 13px;
}
.detail-body {
  overflow: auto;
  padding: 20px 22px;
}
.detail-body h3 {
  margin: 18px 0 8px;
  font-size: 14px;
}
.meta {
  color: var(--text-secondary);
  font-size: 13px;
  margin: 4px 0;
}
.payload {
  background: var(--surface-muted);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  padding: 12px;
  font-size: 12px;
  white-space: pre-wrap;
  word-break: break-all;
  margin: 8px 0;
}
</style>
