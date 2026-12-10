import { expect, type Page, type Locator } from '@playwright/test'
import { test } from '../fixtures/localApp'
import {
  mockApp,
  referenceFile,
  REFERENCE,
  PROMPT,
  STYLE,
  type Body,
} from '../fixtures/headshotWorkspace'

async function login(page: Page, runId: string) {
  const destination = `/projects?agent_test_run_id=${runId}`
  await page.goto(`/login?agent_test_run_id=${runId}&redirect=${encodeURIComponent(destination)}`)
  await page.getByLabel('用户名').fill('headshot-user')
  await page.getByLabel('密码').fill('mock-only-password')
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await expect(page.getByRole('heading', { name: '视频编辑器' })).toBeVisible()
  await expect(page.getByRole('alertdialog')).toHaveCount(0)
}

async function openLibrary(page: Page) {
  await page.getByRole('button', { name: /^角色阵容/ }).click()
  const library = page.getByRole('dialog', { name: '数字人资产库', exact: true })
  await expect(library.locator('.dh-card')).toHaveCount(4)
  return library
}

async function fillUpload(library: Locator, name: string, description: string, withImage = true) {
  await library.getByRole('button', { name: '上传数字人', exact: true }).click()
  await library.getByPlaceholder('人物名称（必填）').fill(name)
  await library.getByPlaceholder('风格分类（必填）').fill(STYLE)
  await library.getByPlaceholder(/身份特征（可选/).fill(description)
  if (withImage) {
    await library.locator('input[type="file"][accept="image/*"]').setInputFiles(referenceFile)
    await expect(library.getByAltText('头像预览')).toBeVisible()
  }
  await expect(library.getByRole('button', { name: '添加到资产库' })).toBeEnabled()
}

function expectGeneration(body: Body, description: string, reference?: string) {
  expect(body).toMatchObject({
    prompt: '',
    size: '1024x1536',
    quality: 'auto',
    n: 1,
    purpose: 'digital_human',
    portrait: { description, style: STYLE },
  })
  expect(body).not.toHaveProperty('resolution') // The selected model supplies its portrait default.
  if (reference) expect(body.images).toEqual([reference])
  else expect(body).not.toHaveProperty('images')
}

const cardNamed = (library: Locator, name: string) =>
  library.locator('.dh-card').filter({ has: library.page().getByText(name, { exact: true }) })

async function expectPortrait(card: Locator, src: string, legacy: boolean) {
  const image = card.locator('img').first()
  await expect(image).toHaveAttribute('src', src)
  await expect
    .poll(() =>
      image.evaluate(
        (img: HTMLImageElement) =>
          img.complete && img.naturalWidth > 0 && img.currentSrc === img.src,
      ),
    )
    .toBe(true)
  const ratio = await image.evaluate(
    (img: HTMLImageElement) => img.naturalWidth / img.naturalHeight,
  )
  expect(ratio >= 1.5).toBe(legacy)
  const portrait = card.locator('.character-portrait')
  const frame = await card.locator('.dh-portrait').boundingBox()
  expect(frame).not.toBeNull()
  expect(frame!.width / frame!.height).toBeCloseTo(2 / 3, 2)
  if (legacy) await expect(portrait).toHaveClass(/\blegacy-sheet\b/)
  else await expect(portrait).not.toHaveClass(/\blegacy-sheet\b/)
}

async function confirmRegeneration(page: Page, editor: Locator) {
  await editor.getByRole('button', { name: /重新生成形象|重新生成大头照/ }).click()
  await page
    .getByRole('alertdialog', { name: /重新生成数字人/ })
    .getByRole('button', { name: '重新生成', exact: true })
    .click()
}

test('损坏的参考图提示重新选择，保留表单且不提交生成', async ({ page }) => {
  const mock = await mockApp(page)
  await login(page, mock.runId)
  const library = await openLibrary(page)
  await fillUpload(library, '重新选图人物', '黑发青年', false)
  await library.locator('input[type="file"][accept="image/*"]').setInputFiles({
    name: 'broken.png',
    mimeType: 'image/png',
    buffer: Buffer.from('not an image'),
  })
  await expect(library.getByRole('alert')).toHaveText('图片无法读取，请重新选择')
  await expect(library.getByPlaceholder('人物名称（必填）')).toHaveValue('重新选图人物')
  expect(mock.generations).toHaveLength(0)
  expect(mock.uploads).toHaveLength(0)
  await library.locator('input[type="file"][accept="image/*"]').setInputFiles(referenceFile)
  await expect(library.getByAltText('头像预览')).toBeVisible()
  await expect(library.getByRole('alert')).toHaveCount(0)
  await library.getByRole('button', { name: '添加到资产库' }).click()
  await expect(cardNamed(library, '重新选图人物')).toBeVisible()
  expectGeneration(mock.generations[0]!, '黑发青年', REFERENCE)
})

test('上传参考原图生成竖版大头照，入库成功后展示，阵容仍须手动选择', async ({ page }) => {
  const mock = await mockApp(page)
  let allowCreate!: () => void
  mock.createGate = new Promise<void>((resolve) => {
    allowCreate = resolve
  })
  await login(page, mock.runId)
  const library = await openLibrary(page)
  await fillUpload(library, '上传新人物', '黑发、圆脸、青年')
  await expect(library).not.toContainText(/三视图|多视图/)
  await expect(library.locator('.upload-tip')).toContainText('大头照')
  await library.getByRole('button', { name: '添加到资产库' }).click()
  try {
    await expect.poll(() => mock.creates.length).toBe(1)
    expect(mock.uploads).toHaveLength(1)
    expect(mock.generations).toHaveLength(1)
    expectGeneration(mock.generations[0]!, '黑发、圆脸、青年', REFERENCE)
    const job = mock.jobs[0]!
    expect(mock.creates[0]).toMatchObject({
      name: '上传新人物',
      source_job_id: job.id,
      style_id: 'style-private',
      description: '黑发、圆脸、青年',
      avatar_url: job.result.urls[0],
      avatar_thumbnail_url: job.result.thumbnailUrls[0],
      avatar_prompt: PROMPT,
      source: 'uploaded',
    })
    expect(mock.apiCalls.indexOf('POST /api/uploads')).toBeLessThan(
      mock.apiCalls.indexOf('POST /api/generations/images'),
    )
    expect(mock.apiCalls.indexOf('POST /api/generations/status')).toBeLessThan(
      mock.apiCalls.indexOf('POST /api/digital-humans'),
    )
    await expect(cardNamed(library, '上传新人物')).toHaveCount(0)
    await expect(library.locator('.cast-label')).toHaveText('当前阵容（0）：')
  } finally {
    allowCreate()
  }
  const created = cardNamed(library, '上传新人物')
  await expect(created).toBeVisible()
  await expectPortrait(created, mock.jobs[0]!.result.thumbnailUrls[0]!, false)
  await expect(library.locator('.upload-panel')).toBeHidden()
  await expect(library.locator('.cast-label')).toHaveText('当前阵容（0）：')
  await expect(created).not.toHaveClass(/\bactive\b/)
  await created.hover()
  await created.getByRole('button', { name: '大图', exact: true }).click()
  const imagePreview = page.getByRole('dialog', { name: '图片大图预览', exact: true })
  await expect(imagePreview.locator('.image-viewport img')).toHaveAttribute(
    'src',
    mock.jobs[0]!.result.urls[0]!,
  )
  await page.keyboard.press('Escape')
  await expect(imagePreview).toHaveCount(0)
  await expect(library).toBeVisible()
  await created.hover()
  await created.getByRole('button', { name: '加入阵容', exact: true }).click()
  await expect(library.locator('.cast-label')).toHaveText('当前阵容（1）：')
  await expect(library.locator('.cast-chip')).toContainText('上传新人物')
  await expect(created).toHaveClass(/\bactive\b/)
  await expect(page.getByRole('alertdialog')).toHaveCount(0)
})

test('新旧系统和私有头像混合展示；私有重生只用当前原图，PATCH 成功前不换图', async ({ page }) => {
  const mock = await mockApp(page)
  await login(page, mock.runId)
  const library = await openLibrary(page)
  for (const item of mock.humans) {
    await expectPortrait(cardNamed(library, item.name), item.avatar, item.id.includes('legacy'))
  }
  await page.screenshot({ path: test.info().outputPath('mixed-headshot-library.png') })
  for (const system of mock.humans.filter((item) => item.readOnly)) {
    const card = cardNamed(library, system.name)
    await card.hover()
    await card.getByRole('button', { name: '详情', exact: true }).click()
    const editor = page.getByRole('dialog', { name: `编辑数字人 · ${system.name}`, exact: true })
    await expect(editor.locator('.edit-portrait > img')).toHaveAttribute(
      'src',
      system.originalAvatar!,
    )
    await expect(editor.locator('.edit-form input')).toHaveCount(2)
    for (const input of await editor.locator('.edit-form input, .edit-form textarea').all())
      await expect(input).toBeDisabled()
    await expect(editor.getByRole('button', { name: /重新生成|删除数字人|保存/ })).toHaveCount(0)
    await editor.locator('.modal-header').getByRole('button', { name: '关闭' }).click()
  }
  expect(mock.generations).toHaveLength(0)
  expect(mock.patches).toHaveLength(0)

  const legacy = mock.humans.find((item) => item.id === 'private-legacy')!
  const oldAvatar = legacy.avatar
  const oldOriginal = legacy.originalAvatar!
  const card = cardNamed(library, legacy.name)
  await card.hover()
  await card.getByRole('button', { name: '详情', exact: true }).click()
  const editor = page.getByRole('dialog', { name: `编辑数字人 · ${legacy.name}`, exact: true })
  await expect(editor).not.toContainText(/三视图|多视图/)
  await editor.locator('.edit-form textarea').fill('棕发、青年、圆脸')
  let allowPatch!: () => void
  mock.patchGate = new Promise<void>((resolve) => {
    allowPatch = resolve
  })
  await confirmRegeneration(page, editor)
  try {
    await expect.poll(() => mock.patches.filter((patch) => patch.body.avatar_url).length).toBe(1)
    expectGeneration(mock.generations[0]!, '棕发、青年、圆脸', oldOriginal)
    expect(mock.patches.find((patch) => patch.body.avatar_url)).toMatchObject({
      id: legacy.id,
      body: {
        avatar_url: mock.jobs[0]!.result.urls[0],
        avatar_thumbnail_url: mock.jobs[0]!.result.thumbnailUrls[0],
      },
    })
    await expectPortrait(card, oldAvatar, true)
    await expect(editor.locator('.edit-portrait > img')).toHaveAttribute('src', oldOriginal)
    await expect(editor.locator('.edit-regen')).toBeDisabled()
  } finally {
    allowPatch()
  }
  const saved = mock.jobs[0]!.result
  await expectPortrait(card, saved.thumbnailUrls[0]!, false)
  await expect(editor.locator('.edit-portrait > img')).toHaveAttribute('src', saved.urls[0]!)
  await expect(editor.locator('.edit-regen')).toBeEnabled()

  // 第二次重生必须引用已保存的新原图；保存失败不能把生成结果提前写进列表或详情。
  mock.patchGate = null
  mock.failAvatarPatch = true
  await confirmRegeneration(page, editor)
  await expect(editor.locator('.gen-error')).toHaveText('模拟头像保存失败，请重试')
  expectGeneration(mock.generations[1]!, '棕发、青年、圆脸', saved.urls[0])
  await expectPortrait(card, saved.thumbnailUrls[0]!, false)
  await expect(editor.locator('.edit-portrait > img')).toHaveAttribute('src', saved.urls[0]!)
  await expect(editor.locator('.edit-form textarea')).toHaveValue('棕发、青年、圆脸')
  const error = page.getByRole('alertdialog')
  await expect(error).toContainText('模拟头像保存失败')
  await error.getByRole('button', { name: '我知道了' }).click()
  mock.failAvatarPatch = false
  await confirmRegeneration(page, editor)
  await expect.poll(() => mock.generations.length).toBe(3)
  expectGeneration(mock.generations[2]!, '棕发、青年、圆脸', saved.urls[0])
  await expectPortrait(card, mock.jobs[2]!.result.thumbnailUrls[0]!, false)
  await expect(editor.locator('.edit-portrait > img')).toHaveAttribute(
    'src',
    mock.jobs[2]!.result.urls[0]!,
  )
  expect(mock.uploads).toHaveLength(0)
  expect(mock.creates).toHaveLength(0)
  expect(mock.patches.every((patch) => patch.id === legacy.id)).toBe(true)
  await expect(page.getByRole('alertdialog')).toHaveCount(0)
})

test('无参考图时省略 images；生成等待中刷新从 mv:pending-dh 续等并只入库一次', async ({ page }) => {
  const mock = await mockApp(page)
  mock.generationStatus = 'running'
  await login(page, mock.runId)
  const library = await openLibrary(page)
  await fillUpload(library, '刷新续等人物', '', false)
  await library.getByRole('button', { name: '添加到资产库' }).click()
  await expect.poll(() => mock.polls.length).toBeGreaterThan(0)
  expect(mock.generations).toHaveLength(1)
  expectGeneration(mock.generations[0]!, '')
  expect(mock.uploads).toHaveLength(0)
  expect(mock.creates).toHaveLength(0)
  // 不预置 localStorage：必须由刚才的 UI 提交落下真实待恢复草稿。
  const draft = await page.evaluate(() =>
    JSON.parse(localStorage.getItem('mv:pending-dh:user-headshot') || 'null'),
  )
  expect(draft).toMatchObject({
    jobId: mock.jobs[0]!.id,
    name: '刷新续等人物',
    style: STYLE,
    description: '',
  })
  await expect(library.locator('.gen-submit')).toBeDisabled()
  await expect(library.locator('.gen-submit')).toContainText('大头照')
  const pollsBeforeReload = mock.polls.length
  expect(new URL(page.url()).searchParams.get('agent_test_run_id')).toBe(mock.runId)
  await page.reload()
  await expect(page.getByRole('heading', { name: '视频编辑器' })).toBeVisible()
  await expect.poll(() => mock.polls.length).toBeGreaterThan(pollsBeforeReload)
  const restored = await openLibrary(page)
  await restored.getByRole('button', { name: '上传数字人', exact: true }).click()
  await expect(restored.locator('.gen-submit')).toBeDisabled()
  await expect(restored.locator('.gen-submit')).toContainText('大头照')
  expect(mock.generations).toHaveLength(1)
  expect(mock.creates).toHaveLength(0)
  expect(mock.polls.every((ids) => ids.length === 1 && ids[0] === draft.jobId)).toBe(true)
  mock.jobs[0]!.status = 'succeeded'
  const card = cardNamed(restored, '刷新续等人物')
  await expect(card).toBeVisible({ timeout: 10_000 })
  await expectPortrait(card, mock.jobs[0]!.result.thumbnailUrls[0]!, false)
  await expect(restored.locator('.cast-label')).toHaveText('当前阵容（0）：')
  await expect
    .poll(() => page.evaluate(() => localStorage.getItem('mv:pending-dh:user-headshot')))
    .toBeNull()
  expect(mock.creates).toHaveLength(1)
  expect(mock.creates[0]?.source_job_id).toBe(draft.jobId)
  await page.reload()
  await expect(page.getByRole('heading', { name: '视频编辑器' })).toBeVisible()
  await page.getByRole('button', { name: /^角色阵容/ }).click()
  await expect(
    cardNamed(page.getByRole('dialog', { name: '数字人资产库', exact: true }), '刷新续等人物'),
  ).toHaveCount(1)
  expect(mock.generations).toHaveLength(1)
  expect(mock.creates).toHaveLength(1)
  expect(mock.uploads).toHaveLength(0)
  await expect(page.getByRole('alertdialog')).toHaveCount(0)
})

test('生成失败保留名称、分类、身份特征和参考预览，可原表单重试', async ({ page }) => {
  const mock = await mockApp(page)
  mock.generationStatus = 'failed'
  await login(page, mock.runId)
  const library = await openLibrary(page)
  await fillUpload(library, '失败重试人物', '银发、椭圆脸')
  const preview = await library.getByAltText('头像预览').getAttribute('src')
  await library.getByRole('button', { name: '添加到资产库' }).click()
  await page
    .getByRole('complementary', { name: '图片生成状态' })
    .getByRole('button', { name: '取消' })
    .click()
  await expect(library.getByRole('alert')).toHaveText('模拟生成失败，请重试')
  await expect(library.getByPlaceholder('人物名称（必填）')).toHaveValue('失败重试人物')
  await expect(library.getByPlaceholder('风格分类（必填）')).toHaveValue(STYLE)
  await expect(library.getByPlaceholder(/身份特征（可选/)).toHaveValue('银发、椭圆脸')
  await expect(library.getByAltText('头像预览')).toHaveAttribute('src', preview!)
  await expect(library.getByRole('button', { name: '添加到资产库' })).toBeEnabled()
  await expect(cardNamed(library, '失败重试人物')).toHaveCount(0)
  await expect(library.locator('.cast-label')).toHaveText('当前阵容（0）：')
  await expect
    .poll(() => page.evaluate(() => localStorage.getItem('mv:pending-dh:user-headshot')))
    .toBeNull()
  expect(mock.creates).toHaveLength(0)
  expect(mock.generations).toHaveLength(1)
  expectGeneration(mock.generations[0]!, '银发、椭圆脸', REFERENCE)
  mock.generationStatus = 'succeeded'
  await library.getByRole('button', { name: '添加到资产库' }).click()
  const card = cardNamed(library, '失败重试人物')
  await expect(card).toBeVisible()
  await expectPortrait(card, mock.jobs[1]!.result.thumbnailUrls[0]!, false)
  expect(mock.generations).toHaveLength(2)
  expectGeneration(mock.generations[1]!, '银发、椭圆脸', REFERENCE)
  expect(mock.creates).toHaveLength(1)
  await expect(library.locator('.cast-label')).toHaveText('当前阵容（0）：')
  await expect(page.getByRole('alertdialog')).toHaveCount(0)
})

test('图片结果待核对时查原任务，恢复同一张大头照', async ({ page }) => {
  const mock = await mockApp(page)
  mock.generationStatus = 'failed'
  mock.manualReview = true
  await login(page, mock.runId)
  const library = await openLibrary(page)
  await fillUpload(library, '恢复原图', '青年，黑发')
  await library.getByRole('button', { name: '添加到资产库' }).click()
  const status = page.getByRole('complementary', { name: '图片生成状态' })
  await expect(status.getByRole('button', { name: '重新生成' })).toHaveCount(0)
  await status.getByRole('button', { name: '查询原任务' }).click()
  await expect(cardNamed(library, '恢复原图')).toBeVisible()
  expect(mock.generations).toHaveLength(1)
  expect(mock.creates[0]).toMatchObject({ source_job_id: mock.jobs[0]!.id })
})
