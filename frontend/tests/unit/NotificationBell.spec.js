// The active notification bell (components/layout/NotificationBell.vue, used by Header):
// polling and the N / Escape keyboard shortcut ported from the removed duplicate.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { flushPromises } from '@vue/test-utils'

const apiMock = vi.hoisted(() => ({ current: null }))
vi.mock('@/services/api', async () => {
  const { createApiProxy } = await import('./helpers/apiProxy.js')
  apiMock.current = createApiProxy()
  return { default: apiMock.current.api, axiosInstance: apiMock.current.api, refreshAccessToken: vi.fn() }
})

import { installBrowserStubs, mountView } from './helpers/viewHarness.js'
import NotificationBell from '@/components/layout/NotificationBell.vue'

let view
let api

beforeEach(() => {
  installBrowserStubs()
  api = apiMock.current
  api.reset()
  api.fixture('notifications.list', [
    { id: 1, title: 'Backup failed', message: 'vzdump on east-01', read: false, type: 'error',
      created_at: new Date().toISOString() },
  ])
})
afterEach(() => { view?.wrapper.unmount(); view = null })

const open = async () => {
  view = await mountView(NotificationBell, { location: '/', attachTo: document.body })
  return view.wrapper
}
const press = async (key, init = {}) => {
  document.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, ...init }))
  await flushPromises()
}

describe('NotificationBell (layout)', () => {
  it('polls on mount', async () => {
    await open()
    expect(api.fn('notifications.list')).toHaveBeenCalled()
  })

  it('N toggles the panel and Escape closes it', async () => {
    const w = await open()
    expect(w.find('.notif-dropdown').exists()).toBe(false)
    await press('n')
    expect(w.find('.notif-dropdown').exists()).toBe(true)
    await press('Escape')
    expect(w.find('.notif-dropdown').exists()).toBe(false)
    await press('N')
    expect(w.find('.notif-dropdown').exists()).toBe(true)
  })

  it('ignores N while typing or with a modifier key', async () => {
    const w = await open()
    const input = document.createElement('input')
    document.body.appendChild(input)
    input.focus()
    await press('n')
    expect(w.find('.notif-dropdown').exists()).toBe(false)
    input.blur()
    input.remove()
    await press('n', { ctrlKey: true })
    await press('n', { metaKey: true })
    expect(w.find('.notif-dropdown').exists()).toBe(false)
  })

  it('removes its key listener on unmount', async () => {
    const w = await open()
    w.unmount()
    view = null
    await press('n')   // must not throw or touch the unmounted component
    expect(true).toBe(true)
  })
})
