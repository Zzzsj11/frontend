<script setup lang="ts">
import { ref } from 'vue'
import { apiRequest } from '../api/client'
const props = defineProps<{ jobId?: string; hasPlatformTask?: boolean }>()
const emit = defineEmits<{ released: [] }>()
const open = ref(false)
const reason = ref('')
const username = ref('')
const summary = ref('')
const confirmed = ref(false)
const busy = ref(false)
const error = ref('')
const release = async () => {
  busy.value = true
  try {
    const result = await apiRequest<{ released?: number; skipped?: number }>(
      props.jobId
        ? `/admin/jobs/${props.jobId}/${props.hasPlatformTask ? 'allow-retry-with-uncertain-supplier' : 'release-review'}`
        : '/admin/jobs/release-user-video-reviews',
      {
        method: 'POST',
        body: JSON.stringify({
          reason: reason.value,
          ...(props.hasPlatformTask
            ? { acknowledge_possible_duplicate: confirmed.value }
            : { confirmed_not_accepted: confirmed.value }),
          ...(props.jobId ? {} : { username: username.value.trim() }),
        }),
      },
    )
    if (!props.jobId)
      summary.value = `已解除 ${result.released} 条，状态变化跳过 ${result.skipped} 条`
    emit('released')
    open.value = false
  } catch (e) {
    error.value = e instanceof Error ? e.message : '解除失败'
  } finally {
    busy.value = false
  }
}
</script>
<template>
  <button class="action" @click="open = !open">
    {{ props.jobId ? '处理待人工核对' : '按用户名批量解除' }}
  </button>
  <span v-if="summary" role="status">{{ summary }}</span>
  <div v-if="open">
    <p v-if="props.hasPlatformTask">
      仅用于平台显示失败且没有供应商任务 ID 的原工单。解除后仍可能重复生成，原工单费用继续核查。
    </p>
    <p v-else>仅平台确认未受理时解除。已受理的任务请同步原工单；解除不会自动生成或退款。</p>
    <label v-if="!props.jobId">用户名<input v-model="username" /></label>
    <label>核查依据<textarea v-model="reason" maxlength="2000" /></label>
    <label
      ><input v-model="confirmed" type="checkbox" />{{
        props.hasPlatformTask
          ? '我确认允许重提并接受重复生成风险'
          : '已核实平台未受理，不存在执行中的任务'
      }}</label
    >
    <button
      :disabled="
        busy || !confirmed || reason.trim().length < 5 || (!props.jobId && !username.trim())
      "
      @click="release"
    >
      解除重试限制
    </button>
    <p role="alert">{{ error }}</p>
  </div>
</template>
