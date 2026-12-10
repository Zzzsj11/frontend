import { selectDropdown } from '../select'
import { expect, test } from '@playwright/test'
import { randomBytes } from 'node:crypto'
import { agentTestHeaders, remoteCredentials, testRunId } from '../env'
test.skip(!process.env.ADMIN_CONSOLE_E2E, 'set ADMIN_CONSOLE_E2E=1')
const { username, password } = remoteCredentials()
const runId = testRunId()
const attribution = agentTestHeaders(runId)

test.beforeEach(async ({ context }) => {
  await context.route('**/api/**', (route) => {
    const request = route.request()
    // Entering the workspace can acknowledge a previously opened job on a shared account.
    if (
      request.method() === 'POST' &&
      new URL(request.url()).pathname === '/api/generations/observed'
    ) {
      test
        .info()
        .annotations.push({ type: 'isolated-write', description: 'generation result receipt' })
      return route.fulfill({ json: { ok: true } })
    }
    return route.continue({ headers: { ...request.headers(), ...attribution } })
  })
})

test('administrator can inspect dashboard, models, errors and audit logs', async ({ page }) => {
  await page.goto('/login')
  await page.getByLabel('用户名').fill(username)
  await page.getByLabel('密码').fill(password)
  const login = page.waitForResponse(
    (r) => r.url().includes('/api/auth/login') && r.request().method() === 'POST',
  )
  await page.getByRole('button', { name: '登录' }).click()
  const loginResponse = await login
  expect(loginResponse.ok()).toBeTruthy()
  const { accessToken } = await loginResponse.json()
  await expect(page).toHaveURL(/\/projects/)
  await page.goto('/admin')
  await expect(page.locator('.app-header')).toHaveCount(0)
  await expect(page.locator('.admin-topbar')).toBeVisible()
  await expect(page.locator('[data-test="deployment-badge"]')).toContainText(
    /部署 .* · [0-9a-f]{7}/,
  )
  await expect(page.getByRole('link', { name: '返回工作台' })).toHaveAttribute('href', '/projects')
  await expect(page.getByRole('heading', { name: '仪表盘' })).toBeVisible()
  await expect(page.getByText('累计 Token')).toBeVisible()
  await page.getByRole('button', { name: '用户' }).click()
  await expect(page.getByText('Chat/日').first()).toBeVisible()
  await expect(page.getByRole('button', { name: '保存日限额' }).first()).toBeVisible()
  await page.getByRole('button', { name: '模型管理' }).click()
  await expect(
    page.locator('tbody').getByText('nano-banana-2.1-all-in-one', { exact: true }).first(),
  ).toBeVisible()
  await expect(
    page.locator('tbody').getByText('doubao-seedance-2.0-all-in-one', { exact: true }).first(),
  ).toBeVisible()
  await page.getByRole('button', { name: 'Chat 模型对比' }).click()
  await expect(page.getByRole('heading', { name: '通用 MV 大纲对比' })).toBeVisible()
  await expect(page.getByText('gemini-3.8-flash-all-in-one', { exact: true })).toBeVisible()
  await expect(page.getByText('claude-opus-4-8', { exact: true })).toHaveCount(0)
  await expect(page.locator('.model-grid button.selected')).toHaveCount(2)
  await expect(page.getByRole('button', { name: '开始业务对比' })).toBeEnabled()
  await page.getByRole('button', { name: '自由提示词' }).click()
  await expect(page.getByRole('heading', { name: '同提示词多模型对比' })).toBeVisible()
  await page.getByRole('button', { name: '多参考提示词优化' }).click()
  await expect(page.getByRole('heading', { name: '多参考提示词优化', level: 1 })).toBeVisible()
  await expect(page.getByRole('button', { name: /^Gemini/ })).toBeVisible()
  await expect(page.getByRole('button', { name: /^MiniMax 官方/ })).toHaveCount(0)
  await expect(page.getByText('优化结果')).toBeVisible()
  await page.getByRole('button', { name: '歌曲情感库' }).click()
  await expect(page.getByRole('heading', { name: '歌曲情感库' })).toBeVisible()
  await expect(page.getByLabel('搜索歌曲情感库')).toBeVisible()
  await expect(page.getByRole('button', { name: '新增歌曲' })).toBeVisible()
  await page.getByRole('button', { name: '费用用量' }).click()
  await expect(page.getByRole('heading', { name: '费用用量' })).toBeVisible()
  await page.reload()
  await expect(page.getByRole('heading', { name: '费用用量' })).toBeVisible()
  const imageBills = page.getByRole('region', { name: '图片积分结算' })
  await imageBills.getByLabel('用户名').fill(username)
  const imageRows = page.waitForResponse(
    (response) =>
      response.url().includes('/admin/image-billing?') &&
      new URL(response.url()).searchParams.get('username') === username,
  )
  await imageBills.getByRole('button', { name: '查询图片结算' }).click()
  expect((await imageRows).ok()).toBeTruthy()
  if (process.env.IMAGE_BILLING_TEST_JOB) {
    const row = imageBills.getByRole('row').filter({ hasText: process.env.IMAGE_BILLING_TEST_JOB })
    await expect(row.getByRole('cell', { name: '10.5', exact: true })).toBeVisible()
  }
  await expect(page.getByText('最终失败任务')).toBeVisible()
  await expect(page.getByText('失败任务费用')).toBeVisible()
  await expect(page.locator('.summary span', { hasText: 'Agent 开发测试' })).toBeVisible()
  await expect(page.getByLabel('生成来源', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: '重新核算全部历史' })).toBeVisible()
  await expect(
    page.locator('.billing-panel').getByRole('columnheader', { name: '来源' }),
  ).toBeVisible()
  await expect(page.getByRole('columnheader', { name: '时长' })).toBeVisible()
  await expect(
    page.getByRole('columnheader', { name: '计费用量/单价 Token / 秒 / 积分' }),
  ).toBeVisible()
  await expect(page.getByRole('columnheader', { name: '费用/每秒费用（单价毛）' })).toBeVisible()
  const catalogRun = process.env.VIDEO_CATALOG_TEST_RUN_ID
  if (catalogRun) {
    await selectDropdown(page.getByLabel('生成来源', { exact: true }), 'Agent 开发测试')
    await page.getByLabel('搜索', { exact: true }).fill(catalogRun)
    const bills = page.waitForResponse(
      (r) =>
        r.url().includes('/api/admin/video-billing?') &&
        new URL(r.url()).searchParams.get('q') === catalogRun,
    )
    await page.getByRole('button', { name: '查询', exact: true }).click()
    const records = (await (await bills).json()).items
    expect(records).toHaveLength(12)
    for (const record of records) {
      expect(record.provider).toBe('all-in-one')
      expect(record.usageUnit).toBe('积分')
      expect(['priced', 'pending', 'expired']).toContain(record.billingStatus)
    }
    await expect(page.locator('.billing-panel tbody tr')).toHaveCount(12)
    await page.screenshot({
      path: test.info().outputPath('all-in-one-video-billing.png'),
      fullPage: true,
    })
  }
  await page.locator('tbody').getByRole('button', { name: '详情' }).first().click()
  await expect(page.getByRole('dialog', { name: '视频费用与生成详情' })).toBeVisible()
  await expect(page.getByText('计价标准')).toBeVisible()
  await expect(page.getByText('生成来源')).toBeVisible()
  await expect(page.getByRole('heading', { name: '输出提示词' })).toBeVisible()
  await page.getByRole('button', { name: '关闭' }).click()
  const headers = { ...attribution, Authorization: `Bearer ${accessToken}` }
  const missing = await page.request.get(`/api/admin/api-errors/missing-${runId}`, { headers })
  expect(missing.status()).toBe(404)
  const { errorCode } = await missing.json()
  await expect
    .poll(async () => {
      const log = await page.request.get('/api/admin/api-errors?limit=50', { headers })
      const row = (await log.json()).items.find(
        (item: { errorCode: string }) => item.errorCode === errorCode,
      )
      if (row) expect(row).not.toHaveProperty('requestPayload')
      return Boolean(row)
    })
    .toBe(true)
  await page.getByRole('button', { name: '错误日志' }).click()
  await expect(page.getByRole('heading', { name: '错误日志' })).toBeVisible()
  const errorRow = page.getByRole('row').filter({ hasText: errorCode })
  await errorRow.getByRole('button', { name: '详情' }).click()
  const dialog = page.getByRole('dialog', { name: '错误详情' })
  await expect(dialog.getByText(errorCode, { exact: false })).toBeVisible()
  await expect(dialog.getByRole('heading', { name: '请求诊断' })).toBeVisible()
  await page.keyboard.press('Escape')
  await page.getByRole('button', { name: '操作审计' }).click()
  await expect(page.getByRole('heading', { name: '操作审计' })).toBeVisible()
  await page.getByRole('button', { name: '服务器监控' }).click()
  await expect(page.getByRole('heading', { name: '服务器资源监控' })).toBeVisible()
  await expect(page.getByText('月流量仅统计公网出站 · 自然月 300 GiB')).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Worker 实例与排空状态' })).toBeVisible()
  const runningRows = page.getByRole('row').filter({ has: page.locator('.worker-status.running') })
  for (const kind of ['video', 'image', 'chat', 'storyboard_line', 'mv_export']) {
    await expect(
      runningRows.getByRole('cell', { name: new RegExp(`(^|、)${kind}(、|$)`) }).first(),
    ).toBeVisible()
  }
})

test('content administrator only sees and operates content configuration', async ({
  page,
  request,
}) => {
  const adminLogin = await request.post('/api/auth/login', {
    headers: attribution,
    data: { username, password },
  })
  expect(adminLogin.ok()).toBeTruthy()
  const adminHeaders = {
    ...attribution,
    Authorization: `Bearer ${(await adminLogin.json()).accessToken}`,
  }
  const assUsername = process.env.REMOTE_E2E_CONTENT_USERNAME || `ass-admin-${Date.now()}`
  const assPassword = randomBytes(20).toString('hex')
  const assChangedPassword = randomBytes(20).toString('hex')
  const created = await request.post('/api/admin/users', {
    headers: adminHeaders,
    data: { username: assUsername, password: assPassword },
  })
  expect(created.status()).toBe(201)
  const assUser = await created.json()
  try {
    const assigned = await request.put(`/api/admin/users/${assUser.id}/admin-role`, {
      headers: adminHeaders,
      data: { admin_role_code: 'ass_admin' },
    })
    expect(assigned.ok()).toBeTruthy()
    await page.goto('/login')
    await page.getByLabel('用户名').fill(assUsername)
    await page.getByLabel('密码').fill(assPassword)
    await page.getByRole('button', { name: '登录' }).click()
    await expect(page).toHaveURL(/\/account\/password/)
    await page.getByLabel('当前密码').fill(assPassword)
    await page.getByLabel('新密码', { exact: true }).fill(assChangedPassword)
    await page.getByLabel('确认新密码').fill(assChangedPassword)
    await page.getByRole('button', { name: '保存新密码' }).click()
    await expect(page).toHaveURL(/\/projects/)
    await page.locator('.user-trigger').click()
    await expect(page.getByRole('menuitem', { name: '管理后台' })).toBeVisible()
    const [adminPage] = await Promise.all([
      page.context().waitForEvent('page'),
      page.getByRole('menuitem', { name: '管理后台' }).click(),
    ])
    await expect(page).toHaveURL(/\/projects/)
    await expect(adminPage).toHaveURL(/\/admin/)
    await expect(adminPage.getByRole('heading', { name: '歌曲情感库' })).toBeVisible()
    await expect(adminPage.getByRole('button', { name: '通用分类' })).toBeVisible()
    await expect(adminPage.getByRole('button', { name: '歌曲情感库' })).toBeVisible()
    await expect(adminPage.getByRole('button', { name: '仪表盘' })).toHaveCount(0)
    await expect(adminPage.getByRole('button', { name: '用户' })).toHaveCount(0)
    await expect(adminPage.getByRole('button', { name: '新增歌曲' })).toBeVisible()
    const assLogin = await request.post('/api/auth/login', {
      headers: attribution,
      data: { username: assUsername, password: assChangedPassword },
    })
    expect(assLogin.ok()).toBeTruthy()
    const assHeaders = {
      ...attribution,
      Authorization: `Bearer ${(await assLogin.json()).accessToken}`,
    }
    expect((await request.get('/api/admin/dashboard', { headers: assHeaders })).status()).toBe(403)
  } finally {
    const deleted = await request.delete(`/api/admin/users/${assUser.id}`, {
      headers: adminHeaders,
    })
    expect(deleted.ok()).toBeTruthy()
  }
})
