// Settings.vue: admin-only sections are hidden from operators and viewers,
// viewer accounts do not trigger the operator-only SSH checks, and the
// General settings form validates and saves.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { flushPromises } from '@vue/test-utils'

const apiMock = vi.hoisted(() => ({ current: null }))
vi.mock('@/services/api', async () => {
  const { createApiProxy } = await import('./helpers/apiProxy.js')
  apiMock.current = createApiProxy()
  return { default: apiMock.current.api, axiosInstance: apiMock.current.api, refreshAccessToken: vi.fn() }
})
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() }))
vi.mock('vue-toastification', () => ({ useToast: () => toast }))

import { installBrowserStubs, mountView, USERS } from './helpers/viewHarness.js'
import Settings from '@/views/Settings.vue'

const ADMIN_SECTIONS = [
  'General Settings', 'Email / SMTP Configuration', 'Security', 'Proxmox VM Defaults', 'Backup Defaults',
  'System', 'Maintenance', 'System Health', 'Linux VM Security Agent', 'Notification Rules',
  'Email Notifications', 'Webhook Notifications', 'Advanced', 'Backend Logs'
]
const EVERYONE_SECTIONS = ['User Profile', 'Appearance', 'Proxmox Integration', 'About Depl0y']

let api, view
beforeEach(() => {
  installBrowserStubs()
  localStorage.clear()
  for (const fn of Object.values(toast)) fn.mockReset()
  api = apiMock.current
  api.reset()
  api.fixture('system.health', { status: 'ok', checks: { db: 'ok', smtp: 'ok', hosts: 'ok', encryption: 'ok', disk_free_gb: 120 } })
  api.fixture('system.getSettings', { app_name: 'Lab Depl0y', session_timeout_minutes: '480', max_login_attempts: '5', lockout_duration_minutes: '15' })
  api.fixture('cloudImages.checkSSHStatus', { configured: true })
})
afterEach(() => { view?.wrapper.unmount(); view = null })

async function open (user) {
  api.fixture('auth.getMe', { ...user })
  view = await mountView(Settings, { location: '/settings', user })
  await flushPromises()
  return view.wrapper
}
const headings = (w) => w.findAll('.card > .card-header h3').map(h => h.text())
const card = (w, title) => w.findAll('.card').find(c => c.find('.card-header h3').exists() && c.find('.card-header h3').text() === title)

describe('Settings role restrictions', () => {
  it('shows an admin every section', async () => {
    const w = await open(USERS.admin)
    const shown = headings(w)
    for (const s of [...ADMIN_SECTIONS, ...EVERYONE_SECTIONS]) expect(shown).toContain(s)
  })

  it.each([['operator', USERS.operator], ['viewer', USERS.viewer]])('hides admin sections from an %s', async (_, user) => {
    const w = await open(user)
    const shown = headings(w)
    for (const s of ADMIN_SECTIONS) expect(shown).not.toContain(s)
    for (const s of EVERYONE_SECTIONS) expect(shown).toContain(s)
    expect(w.text()).not.toContain('Restart Backend Service')
  })

  it('shows the signed-in user in the profile card', async () => {
    const w = await open(USERS.operator)
    const profile = card(w, 'User Profile')
    expect(profile.find('.profile-avatar').text()).toBe('O')
    expect(profile.find('h4').text()).toBe('oper')
  })

  it('runs the SSH status checks for operators but not for viewers', async () => {
    await open(USERS.operator)
    expect(api.fn('cloudImages.checkSSHStatus')).toHaveBeenCalled()
    view.wrapper.unmount(); view = null
    api.fn('cloudImages.checkSSHStatus').mockClear()
    await open(USERS.viewer)
    expect(api.fn('cloudImages.checkSSHStatus')).not.toHaveBeenCalled()
  })
})

describe('General settings (admin)', () => {
  it('loads the stored values into the form', async () => {
    const w = await open(USERS.admin)
    expect(api.fn('system.getSettings')).toHaveBeenCalled()
    expect(card(w, 'General Settings').find('input[placeholder="Depl0y"]').element.value).toBe('Lab Depl0y')
  })

  it('saves the form as strings', async () => {
    const w = await open(USERS.admin)
    const general = card(w, 'General Settings')
    await general.find('input[placeholder="Depl0y"]').setValue('Prod Depl0y')
    await general.find('input[placeholder="https://depl0y.example.com"]').setValue('https://depl0y.prod')
    await general.find('input[max="10080"]').setValue(60)
    await general.findAll('button').find(b => b.text() === 'Save').trigger('click')
    await flushPromises()
    expect(api.fn('system.updateSettings')).toHaveBeenCalledWith(expect.objectContaining({
      app_name: 'Prod Depl0y',
      app_url: 'https://depl0y.prod',
      session_timeout_minutes: '60',
      max_login_attempts: '5',
      lockout_duration_minutes: '15'
    }))
    expect(toast.success).toHaveBeenCalledWith('General settings saved')
  })

  it('refuses an out-of-range session timeout without calling the API', async () => {
    const w = await open(USERS.admin)
    const general = card(w, 'General Settings')
    await general.find('input[max="10080"]').setValue(1)
    await general.findAll('button').find(b => b.text() === 'Save').trigger('click')
    await flushPromises()
    expect(api.fn('system.updateSettings')).not.toHaveBeenCalled()
    expect(toast.error).toHaveBeenCalledWith('Please fix validation errors before saving')
    expect(general.text()).toContain('Must be between 5 and 10080 minutes')
  })
})
