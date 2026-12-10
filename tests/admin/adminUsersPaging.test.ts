import { flushPromises, mount } from '@vue/test-utils'
import { expect, it, vi } from 'vitest'

import { apiRequest } from '../../src/api/client'
import AdminUsersPanel from '../../src/components/admin-console/AdminUsersPanel.vue'

vi.mock('../../src/api/client', () => ({ apiRequest: vi.fn() }))

it('pages by cursor and restarts at the first page for a literal account search', async () => {
  const first = { items: [{ id: 'one', username: '第一位用户' }], nextCursor: '2026-01-01|one' }
  const second = { items: [{ id: 'two', username: '第二位用户' }], nextCursor: null }
  vi.mocked(apiRequest)
    .mockResolvedValueOnce(first)
    .mockResolvedValueOnce(second)
    .mockResolvedValueOnce(first)
    .mockResolvedValueOnce(second)
    .mockResolvedValueOnce({ items: [{ id: 'last', username: '精确匹配' }], nextCursor: null })
  const wrapper = mount(AdminUsersPanel, { props: { refresh: 0 } })
  const nav = wrapper.get('nav[aria-label="用户列表分页"]')
  const [previous, next] = nav.findAll('button')
  await flushPromises()
  expect(previous.element.disabled).toBe(true)
  expect(wrapper.text()).toContain('第一位用户')
  await next.trigger('click')
  await flushPromises()
  expect(apiRequest).toHaveBeenLastCalledWith(
    '/admin/users?paged=true&limit=50&cursor=2026-01-01%7Cone',
  )
  expect(nav.text()).toContain('第 2 页')
  expect(next.element.disabled).toBe(true)
  await previous.trigger('click')
  await flushPromises()
  expect(apiRequest).toHaveBeenLastCalledWith('/admin/users?paged=true&limit=50')
  await next.trigger('click')
  await flushPromises()
  const search = wrapper.get('input[aria-label="搜索用户"]')
  await search.setValue('a%_')
  await wrapper.findAll('form')[1].trigger('submit')
  await flushPromises()
  expect(apiRequest).toHaveBeenLastCalledWith('/admin/users?paged=true&limit=50&q=a%25_')
  expect(nav.text()).toContain('第 1 页')
  expect(wrapper.text()).toContain('精确匹配')
  wrapper.unmount()
})
