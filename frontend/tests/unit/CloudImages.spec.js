// CloudImages.vue: only administrators may change the image list, so only they
// get the buttons for it. The API enforces the same rule.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

const apiMock = vi.hoisted(() => ({ current: null }))
vi.mock('@/services/api', async () => {
  const { createApiProxy } = await import('./helpers/apiProxy.js')
  apiMock.current = createApiProxy()
  return { default: apiMock.current.api, axiosInstance: apiMock.current.api, refreshAccessToken: vi.fn() }
})
vi.mock('vue-toastification', () => ({
  useToast: () => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() })
}))

import { installBrowserStubs, mountView } from './helpers/viewHarness.js'
import CloudImages from '@/views/CloudImages.vue'

const IMAGE = {
  id: 1, name: 'Ubuntu 24.04', filename: 'noble.img', os_type: 'ubuntu', version: '24.04',
  architecture: 'amd64', download_url: 'https://images.test/noble.img', is_downloaded: true,
  download_status: 'completed', is_available: true
}

let view
beforeEach(() => {
  installBrowserStubs()
  apiMock.current.reset()
  apiMock.current.fixture('cloudImages.list', [IMAGE])
})
afterEach(() => { view?.wrapper.unmount(); view = null; vi.unstubAllGlobals() })

const labels = async (role) => {
  view = await mountView(CloudImages, { location: '/cloud-images', user: { id: 2, username: 'someone', role } })
  expect(view.wrapper.text()).toContain(IMAGE.name)
  return view.wrapper.findAll('.card button').map(b => b.text())
}

describe('CloudImages', () => {
  it('lets an administrator add, edit and delete images', async () => {
    expect(await labels('admin')).toEqual(expect.arrayContaining(['+ Add Cloud Image', 'Edit', 'Delete']))
  })

  it.each(['operator', 'viewer'])('hides those buttons for the role %s', async (role) => {
    const shown = await labels(role)
    for (const label of ['+ Add Cloud Image', 'Edit', 'Delete']) expect(shown).not.toContain(label)
    expect(shown.some(l => l.includes('Setup Templates'))).toBe(true)
  })
})
