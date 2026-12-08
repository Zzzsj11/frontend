import { ref, watch, type Ref } from 'vue'

const now = ref(Date.now())
let subscribers = 0
let timer: ReturnType<typeof setInterval> | undefined

export function useElapsedClock(submittedAt: Readonly<Ref<string | undefined>>) {
  watch(
    submittedAt,
    (value, _, onCleanup) => {
      if (!Number.isFinite(Date.parse(value || ''))) return
      if (subscribers++ === 0) {
        now.value = Date.now()
        timer = setInterval(() => {
          now.value = Date.now()
        }, 1000)
      }
      onCleanup(() => {
        if (--subscribers === 0) clearInterval(timer)
      })
    },
    { immediate: true },
  )
  return now
}
