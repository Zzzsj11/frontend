import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import * as api from '../../src/api/domain'
import { useProjectStore } from '../../src/stores/project'

beforeEach(() => {
  setActivePinia(createPinia())
})
afterEach(() => vi.restoreAllMocks())
const human = { id: 'human', name: '清', style: '古风', avatar: '', description: '' }

it('saves the new style ID on the character and reuses it on a later edit', async () => {
  const store = useProjectStore()
  store.digitalHumans = [{ ...human }]
  const create = vi
    .spyOn(api, 'createDigitalHumanStyle')
    .mockResolvedValue({ id: 'new-style', name: '新风格' })
  const update = vi.spyOn(api, 'updateDigitalHuman').mockResolvedValue({})
  await store.updateDigitalHuman(human.id, { style: '新风格' })
  expect(update).toHaveBeenCalledWith(human.id, expect.objectContaining({ style_id: 'new-style' }))
  expect(store.digitalHumans[0]?.style).toBe('新风格')
  await store.updateDigitalHuman(human.id, { style: '新风格', name: '秋' })
  expect(create).toHaveBeenCalledTimes(1)
})

it('keeps the character and cast after a failed delete and removes them after a successful retry', async () => {
  const store = useProjectStore()
  store.digitalHumans = [{ ...human }]
  store.castIds = [human.id]
  const remove = vi
    .spyOn(api, 'deleteDigitalHuman')
    .mockRejectedValueOnce(new Error('暂不可用'))
    .mockResolvedValue({})
  await expect(store.deleteDigitalHuman(human.id)).rejects.toThrow('暂不可用')
  expect(store.digitalHumans).toHaveLength(1)
  expect(store.castIds).toEqual([human.id])
  await store.deleteDigitalHuman(human.id)
  expect(store.digitalHumans).toHaveLength(0)
  expect(store.castIds).toEqual([])
  expect(remove).toHaveBeenCalledTimes(2)
})
