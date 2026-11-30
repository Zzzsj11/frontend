import { expect, test } from '@playwright/test'
import { selectDropdown } from '../select'

test('过期图片和视频显示费用待核实，视频可按过期状态筛选', async ({ page }) => {
  const admin = {
    id: 'billing-admin',
    username: 'billing-admin',
    displayName: '管理员',
    role: 'admin',
    isSuperAdmin: true,
    permissions: [],
    mustChangePassword: false,
  }
  const row = {
    id: 'expired-job',
    billingStatus: 'expired',
    isFailed: true,
    username: admin.username,
    usageQuantity: 0,
    usageUnit: '积分',
    durationSeconds: 5,
    amount: 0,
  }
  const summary = { totalAmount: 0, failedAmount: 0, pricedRecords: 0, failedRecords: 1 }
  await page.route('**/api/**', async (route) => {
    const url = new URL(route.request().url())
    if (!url.pathname.startsWith('/api/')) return route.continue()
    const responses: Record<string, unknown> = {
      '/api/auth/refresh': { accessToken: 'mock', user: admin },
      '/api/auth/me': admin,
      '/api/release': { version: 'test' },
      '/api/admin/image-billing': [
        { jobId: 'expired-image', billingStatus: 'expired', points: null },
      ],
      '/api/admin/video-billing': { items: [row], models: [], total: 1, summary },
      '/api/admin/video-billing/expired-job': {
        ...row,
        prompts: [],
        references: [],
        result: {},
        rawUsage: {},
      },
    }
    await route.fulfill({ json: responses[url.pathname] ?? [] })
  })
  await page.goto('/admin')
  await page.getByRole('button', { name: '费用用量' }).click()
  await expect(page.getByRole('region', { name: '图片积分结算' })).toContainText('结算已过期')
  const filtered = page.waitForRequest(
    (r) => new URL(r.url()).searchParams.get('status') === 'expired',
  )
  await selectDropdown(page.getByLabel('对账状态'), '结算已过期')
  await filtered
  const video = page.locator('.billing-panel tbody tr')
  await expect(video).toContainText('金额待核实')
  await expect(video).toContainText('生成失败')
  await video.getByRole('button', { name: '详情' }).click()
  await expect(page.getByRole('dialog')).toContainText('结算已过期，金额待核实')
})
