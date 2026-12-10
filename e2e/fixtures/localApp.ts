import { expect, test as base, type Route } from '@playwright/test'
import videoCatalog from '../../backend/app/data/all_in_one_video_models_20261015.json' with { type: 'json' }

const localOrigin = 'http://127.0.0.1:4173'

export const test = base.extend<{ localNetwork: void }>({
  baseURL: localOrigin,
  serviceWorkers: 'block',
  localNetwork: [
    async ({ page }, use) => {
      const unexpected: string[] = []
      const pageErrors: string[] = []
      page.on('pageerror', (error) => pageErrors.push(error.message))
      await page.context().route('**/*', async (route) => {
        const request = route.request()
        const url = new URL(request.url())
        if (url.pathname.startsWith('/api/')) {
          unexpected.push(request.method() + ' ' + request.url())
          return route.fulfill({ status: 501, json: { detail: '未声明的 mock API' } })
        }
        if (request.resourceType() === 'image')
          return route.fulfill({
            contentType: 'image/svg+xml',
            body: '<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="1536"><rect width="100%" height="100%" fill="#ccc"/></svg>',
          })
        if (url.origin === localOrigin && request.method() === 'GET') return route.continue()
        unexpected.push(request.method() + ' ' + request.url())
        return route.abort('blockedbyclient')
      })
      await use()
      expect(unexpected, '未声明的网络请求必须失败，不能穿透真实服务').toEqual([])
      expect(pageErrors, '页面不应产生未处理异常').toEqual([])
    },
    { auto: true },
  ],
})

export const localModelCatalog = [
  {
    id: 'nano-banana-2.1-all-in-one',
    name: 'Nano Banana 2.1',
    modality: 'image',
    sortOrder: 10,
    capabilities: { ratios: ['16:9', '9:16', '4:3', '1:1'], resolutions: ['1K', '2K', '4K'] },
  },
  {
    id: 'seedream-5.0-pro-all-in-one',
    name: 'Seedream Pro',
    modality: 'image',
    capabilities: {
      ratios: ['16:9', '9:16', '4:3', '1:1'],
      resolutions: ['1K', '2K'],
      referenceImage: { max: 10 },
    },
  },
  ...videoCatalog.map((item) => ({
    id: item.code,
    name: item.name,
    modality: item.modality,
    capabilities: item.capabilities,
  })),
]

export function mockSession(
  profile: {
    id: string
    username: string
    displayName: string
    role: string
    isSuperAdmin: boolean
  },
  accessToken: string,
) {
  const user = { ...profile, permissions: [], mustChangePassword: false }
  const auth = { accessToken, user }
  let authenticated = false
  return {
    async respond(route: Route) {
      const path = new URL(route.request().url()).pathname
      const method = route.request().method()
      if (method === 'POST' && path === '/api/auth/login') authenticated = true
      else if (method === 'GET' && path === '/api/auth/me') {
        await route.fulfill({ json: user })
        return true
      } else if (!(method === 'POST' && path === '/api/auth/refresh')) return false
      await route.fulfill({ status: authenticated ? 200 : 401, json: authenticated ? auth : {} })
      return true
    },
  }
}
