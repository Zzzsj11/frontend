import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import StoryboardOutlineModal from '../../src/components/StoryboardOutlineModal.vue'
import { useProjectStore } from '../../src/stores/project'

describe('StoryboardOutlineModal wardrobe groups', () => {
  beforeEach(() => setActivePinia(createPinia()))

  afterEach(() => {
    document.body.innerHTML = ''
  })

  it.each([
    '空镜严禁人物出镜。\n\n服装每三镜一组，同组穿同一套。',
    '历史规则按 shotType 选择镜头。',
  ])('renders the saved general policy verbatim', async (characterPolicy) => {
    const store = useProjectStore()
    store.activeStoryboardType = 'general'
    store.activeStoryBible = {
      version: 'story-bible-v6',
      logline: '雨夜重逢',
      characterPolicy,
      shots: [],
    }
    store.outlineOpen = true

    mount(StoryboardOutlineModal, { attachTo: document.body })
    await nextTick()

    expect(document.body.querySelector('.policy')?.textContent).toBe(characterPolicy)
  })

  it('shows visual group labels in the scene and shot tabs', async () => {
    const store = useProjectStore()
    store.activeStoryboardType = 'general'
    store.activeStoryBible = {
      version: 'story-bible-v6',
      logline: '雨夜重逢',
      characterPolicy: '同组服装一致，切换组时换装',
      wardrobeGroups: [
        {
          groupIndex: 0,
          shotStart: 0,
          shotEnd: 2,
          visualIntent: '冷蓝雨夜、克制疏离',
          wardrobeByCharacter: {
            'human-1': '深蓝防水风衣、灰色针织衫、黑色长裤与皮靴',
          },
        },
      ],
      shots: [
        {
          index: 0,
          stage: '开场',
          shotType: 'character',
          characterAction: '撑伞走过街口',
          cameraPurpose: '缓慢推近',
          wardrobeGroupIndex: 0,
          wardrobeIntent: '风衣融入冷蓝雨夜',
          materialDuration: 6,
        },
      ],
    }
    store.outlineOpen = true

    mount(StoryboardOutlineModal, { attachTo: document.body })
    await nextTick()

    const shot = document.body.querySelector('.shot-contract')
    expect(shot?.textContent).toContain('视觉组：1')
    expect(shot?.textContent).toContain('视觉意境：风衣融入冷蓝雨夜')
    expect(shot?.textContent).toContain('运镜：缓慢推近')
    expect(shot?.textContent).toContain('时长：6 秒')

    const scenesButton = [...document.body.querySelectorAll('button')].find(
      (button) => button.textContent === '场景总览',
    )
    expect(scenesButton).toBeTruthy()
    scenesButton?.click()
    await nextTick()

    expect(document.body.textContent).toContain('视觉组 1')
    expect(document.body.textContent).toContain('镜头 1–3')
    expect(document.body.textContent).toContain('冷蓝雨夜、克制疏离')
    expect(document.body.textContent).toContain('深蓝防水风衣')
  })
})
