import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { useAuthStore } from '../../src/stores/auth'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import ScriptEditor from '../../src/components/ScriptEditor.vue'
import { useProjectStore } from '../../src/stores/project'
import type { ScriptLine } from '../../src/types'
import * as domain from '../../src/api/domain'
import * as apiClient from '../../src/api/client'
import * as confirmDialogModule from '../../src/composables/useConfirmDialog'

function mockBalanceApi(balance: unknown) {
  return vi.spyOn(apiClient, 'apiRequest').mockImplementation(async <T>(path: string) => {
    if (path === '/model-options') {
      return [{ id: 'doubao-seedance-2.0-all-in-one', name: 'SD2.0', modality: 'video' }] as T
    }
    if (path === '/account/balance') return balance as T
    throw new Error(`Unexpected API request: ${path}`)
  })
}

const pendingLine = (id: string): ScriptLine =>
  ({
    id,
    generationStatus: 'succeeded',
    lyrics: '测试',
    scenePrompt: '',
    shotPrompt: '视频提示词',
    digitalHumanIds: [],
    shotOptions: {
      duration: 5,
      ratio: '16:9',
      resolution: '720p',
      videoModel: 'doubao-seedance-2.0-all-in-one',
    },
    voice: { status: 'none' },
    scene: { status: 'none' },
    shot: { status: 'none', assets: [] },
  }) as ScriptLine

describe('ScriptEditor batch generation confirmation', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    useAuthStore().user = {
      id: 'test-user',
      username: 'test-user',
      displayName: 'Test',
      role: 'user',
      mustChangePassword: false,
    }
  })
  afterEach(() => vi.restoreAllMocks())

  it('汇总待生成条数、秒数和费用，确认后才批量生成', async () => {
    const store = useProjectStore()
    const historical = pendingLine('historical')
    historical.shot.availableVideoCount = 2
    store.lines = [pendingLine('line-1'), pendingLine('line-2'), historical]
    const generate = vi.spyOn(store, 'generateAllShots').mockResolvedValue()
    mockBalanceApi({
      available: true,
      balance: '100',
      balanceDisplay: '100.00',
      currency: 'CNY',
      updatedAt: '',
      key: { remaining: 20, remainingDisplay: '20.00' },
    })
    const confirm = vi.spyOn(confirmDialogModule, 'confirmDialog').mockResolvedValue(true)
    const wrapper = mount(ScriptEditor)

    await wrapper.get('.header-actions .btn-outline').trigger('click')
    await vi.waitFor(() => expect(confirm).toHaveBeenCalled())
    const options = confirm.mock.calls[0][0] as { title: string; message: string }
    expect(options.title).toBe('确认批量生成视频')
    expect(options.message).toContain('本次将生成总计：2 条，共：10 秒')
    expect(options.message).toContain('预计总费用为：8.30 元')
    expect(options.message).toContain('英和预计 ¥8.30，余额 ¥20.00')
    expect(options.message).toContain('【余额充足，可以开始批量生成任务】')
    expect(generate).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('平台积分模型不显示旧渠道的人民币估价', async () => {
    const store = useProjectStore()
    store.lines = [pendingLine('platform-line')]
    const generate = vi.spyOn(store, 'generateAllShots').mockResolvedValue()
    const api = vi.spyOn(apiClient, 'apiRequest').mockResolvedValue([
      {
        id: 'doubao-seedance-2.0-all-in-one',
        name: 'SD2.0',
        modality: 'video',
        capabilities: {
          billing: { provider: 'all-in-one', billingMode: 'platform_points', balanceCheck: false },
        },
      },
    ])
    const confirm = vi.spyOn(confirmDialogModule, 'confirmDialog').mockResolvedValue(true)
    const wrapper = mount(ScriptEditor)
    await wrapper.get('.header-actions .btn-outline').trigger('click')
    await vi.waitFor(() => expect(confirm).toHaveBeenCalled())
    const message = confirm.mock.calls[0][0].message
    expect(message).toContain('将按平台积分计费')
    expect(message).not.toMatch(/预计总费用|英和|RunningHub/)
    expect(api.mock.calls.some(([path]) => path === '/account/balance')).toBe(false)
    expect(generate).toHaveBeenCalledOnce()
    wrapper.unmount()
  })

  it('余额不足时提示联系负责人充值且不启动任务', async () => {
    const store = useProjectStore()
    store.lines = [pendingLine('line-1'), pendingLine('line-2')]
    const generate = vi.spyOn(store, 'generateAllShots').mockResolvedValue()
    mockBalanceApi({
      available: true,
      balance: '5',
      balanceDisplay: '5.00',
      currency: 'CNY',
      updatedAt: '',
      key: { remaining: 5, remainingDisplay: '5.00' },
    })
    const confirm = vi.spyOn(confirmDialogModule, 'confirmDialog').mockResolvedValue(false)
    const wrapper = mount(ScriptEditor)

    await wrapper.get('.header-actions .btn-outline').trigger('click')
    await vi.waitFor(() => expect(confirm).toHaveBeenCalled())
    const options = confirm.mock.calls[0][0] as { title: string; message: string }
    expect(options.title).toBe('子账号余额不足')
    expect(options.message).toContain('【余额不足，请联系负责人进行充值】')
    expect(generate).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('余额查询失败时不误报余额不足且不启动任务', async () => {
    const store = useProjectStore()
    store.lines = [pendingLine('line-1')]
    const generate = vi.spyOn(store, 'generateAllShots').mockResolvedValue()
    mockBalanceApi({
      available: true,
      balance: '100',
      balanceDisplay: '100.00',
      currency: 'CNY',
      updatedAt: '',
      key: null,
      keyError: 'Key 额度接口超时',
    })
    const confirm = vi.spyOn(confirmDialogModule, 'confirmDialog').mockResolvedValue(false)
    const wrapper = mount(ScriptEditor)

    await wrapper.get('.header-actions .btn-outline').trigger('click')
    await vi.waitFor(() => expect(confirm).toHaveBeenCalled())
    const options = confirm.mock.calls[0][0] as { title: string; message: string }
    expect(options.title).toBe('余额查询失败')
    expect(options.message).toContain('【余额查询失败，请稍后重试')
    expect(options.message).toContain('Key 额度接口超时')
    expect(options.message).not.toContain('【余额不足')
    expect(generate).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('从底部新增单个视频后将已有滚动条的列表滚到底部', async () => {
    const store = useProjectStore()
    store.activeTaskId = 'task-1'
    vi.spyOn(domain, 'createStoryboardLine').mockResolvedValue(pendingLine('persisted-id'))
    store.lines = Array.from({ length: 8 }, (_, index) => pendingLine(`line-${index}`))
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation((callback) => {
      callback(0)
      return 1
    })
    const wrapper = mount(ScriptEditor)
    const list = wrapper.get('.line-list').element as HTMLDivElement
    Object.defineProperty(list, 'clientHeight', { configurable: true, value: 240 })
    Object.defineProperty(list, 'scrollHeight', { configurable: true, value: 1200 })
    const scrollTo = vi.fn()
    list.scrollTo = scrollTo

    await wrapper.get('.editor-footer .btn-add').trigger('click')
    await vi.waitFor(() => expect(scrollTo).toHaveBeenCalled())

    expect(store.lines.at(-1)?.id).toBe('persisted-id')
    expect(store.lines).toHaveLength(9)
    expect(scrollTo).toHaveBeenCalledWith({ top: 1200, behavior: 'smooth' })
    wrapper.unmount()
  })

  it('在单个视频旁提供创意视频入口', async () => {
    const store = useProjectStore()
    const wrapper = mount(ScriptEditor)
    const buttons = wrapper.findAll('.editor-footer .btn-add')
    expect(buttons[0].attributes('disabled')).toBeDefined()
    expect(buttons.map((button) => button.text())).toEqual(['单个视频', '创意视频'])
    await buttons[1].trigger('click')
    expect(store.creativeOpen).toBe(true)
    wrapper.unmount()
  })
})
