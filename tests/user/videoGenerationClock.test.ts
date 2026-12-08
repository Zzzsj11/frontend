import { mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'
import Status from '../../src/components/VideoGenerationStatus.vue'

it('shares a single elapsed timer and releases it when timestamps disappear or rows unmount', async () => {
  vi.useFakeTimers()
  const rows = Array.from({ length: 5 }, () => mount(Status, { props: { hasAssets: false } }))
  try {
    expect(vi.getTimerCount()).toBe(0)
    const submittedAt = new Date(Date.now() - 2000).toISOString()
    await Promise.all(rows.map((row) => row.setProps({ submittedAt })))
    expect(vi.getTimerCount()).toBe(1)
    await vi.advanceTimersByTimeAsync(1000)
    expect(rows.every((row) => row.text().includes('0分03秒'))).toBe(true)
    await rows[0].setProps({ submittedAt: undefined })
    expect(vi.getTimerCount()).toBe(1)
    expect(rows[0].text()).not.toContain('已等待')
  } finally {
    rows.forEach((row) => row.unmount())
    const remaining = vi.getTimerCount()
    vi.useRealTimers()
    expect(remaining).toBe(0)
  }
})
