import { computed, ref, onBeforeUnmount, watch } from 'vue'
import { apiRequest } from '../../api/client'
import type { AdminRow, AdminData } from './records'

export function useAdminList(endpoint: () => string, refresh: () => number) {
  const data = ref<AdminData | AdminRow[] | null>(null)
  const error = ref('')
  const notice = ref('')
  const loading = ref(false)
  const rows = computed(() => (Array.isArray(data.value) ? data.value : data.value?.items || []))
  const total = computed(() =>
    Array.isArray(data.value) ? data.value.length : (data.value?.total ?? 0),
  )
  let version = 0
  async function load() {
    const current = ++version
    loading.value = true
    error.value = ''
    try {
      const result = await apiRequest<AdminData | AdminRow[]>(endpoint())
      if (current === version) data.value = result
    } catch (reason) {
      if (current === version) error.value = reason instanceof Error ? reason.message : '加载失败'
    } finally {
      if (current === version) loading.value = false
    }
  }
  watch(refresh, load, { immediate: true })
  onBeforeUnmount(() => {
    version++
  })
  return { data, rows, total, error, notice, loading, load }
}
