// Users.vue (admin-only user management): listing and filters, creating a
// user with host grants, editing role/password/host access, enabling and
// disabling, and deleting.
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

import { installBrowserStubs, mountView } from './helpers/viewHarness.js'
import appRouter from '@/router'
import Users from '@/views/Users.vue'

const USER_LIST = [
  { id: 1, username: 'admin', email: 'admin@x.test', role: 'admin', is_active: true, totp_enabled: true, last_login: null },
  { id: 2, username: 'alice', email: 'alice@x.test', role: 'operator', is_active: true, totp_enabled: false, last_login: null },
  { id: 3, username: 'bob', email: 'bob@x.test', role: 'viewer', is_active: false, totp_enabled: false, last_login: null }
]
const HOSTS = [{ id: 10, name: 'lab', hostname: 'pve.lab' }, { id: 11, name: 'prod', hostname: 'pve.prod' }]

let api, view
beforeEach(() => {
  installBrowserStubs()
  for (const fn of Object.values(toast)) fn.mockReset()
  api = apiMock.current
  api.reset()
  api.fixture('users.list', USER_LIST)
  api.fixture('proxmox.listHosts', HOSTS)
  api.fixture('users.create', { id: 4 })
  api.fixture('users.listHostPermissions', [{ host_id: 10 }])
})
afterEach(() => { view?.wrapper.unmount(); view = null; vi.unstubAllGlobals() })

const open = async () => { view = await mountView(Users, { location: '/users' }); return view.wrapper }
const usernames = (w) => w.findAll('tbody tr .username-btn').map(b => b.text())
const row = (w, name) => w.findAll('tbody tr').find(r => r.find('.username-btn').text() === name)
const btn = (el, label) => el.findAll('button').find(b => b.text() === label)

describe('Users', () => {
  it('is an admin-only route', () => {
    expect(appRouter.resolve('/users').meta).toMatchObject({ requiresAuth: true, requiresAdmin: true })
  })

  it('lists users with role, 2FA and status', async () => {
    const w = await open()
    expect(api.fn('users.list')).toHaveBeenCalled()
    expect(usernames(w)).toEqual(['admin', 'alice', 'bob'])
    const bob = row(w, 'bob')
    expect(bob.text()).toContain('Viewer')
    expect(bob.text()).toContain('Disabled')
    expect(bob.classes()).toContain('row-disabled')
    expect(btn(bob, 'Enable')).toBeTruthy()
    expect(btn(row(w, 'alice'), 'Disable')).toBeTruthy()
  })

  it('filters by role and search text', async () => {
    const w = await open()
    await btn(w.find('.toolbar'), 'Operator').trigger('click')
    expect(usernames(w)).toEqual(['alice'])
    await btn(w.find('.toolbar'), 'All').trigger('click')
    await w.find('input[type="search"]').setValue('bob@')
    expect(usernames(w)).toEqual(['bob'])
    await w.find('input[type="search"]').setValue('nobody')
    expect(w.find('.empty-state').text()).toContain('No users found')
  })

  it('creates a user and grants view access to the chosen hosts', async () => {
    const w = await open()
    await btn(w, '+ Add User').trigger('click')
    await flushPromises()
    expect(api.fn('proxmox.listHosts')).toHaveBeenCalled()
    const form = w.find('form')
    const [username, email] = form.findAll('input[type="text"], input[type="email"]')
    await username.setValue('carol')
    await email.setValue('carol@x.test')
    const [pw, confirm] = form.findAll('input[type="password"]')
    await pw.setValue('longpassword')
    await confirm.setValue('longpassword')
    await form.find('input[type="radio"][value="operator"]').setValue(true)
    await form.findAll('.host-checkbox-item input')[1].setValue(true)
    await form.trigger('submit')
    await flushPromises()
    expect(api.fn('users.create')).toHaveBeenCalledWith({ username: 'carol', email: 'carol@x.test', password: 'longpassword', role: 'operator' })
    expect(api.fn('users.grantHostPermission')).toHaveBeenCalledTimes(1)
    expect(api.fn('users.grantHostPermission')).toHaveBeenCalledWith(4, { host_id: 11, can_view: true, can_manage: false, can_admin: false })
    expect(toast.success).toHaveBeenCalledWith('User created successfully')
    expect(w.find('form').exists()).toBe(false)
    expect(api.fn('users.list')).toHaveBeenCalledTimes(2)
  })

  it('does not grant host permissions to a new admin and disables the host boxes', async () => {
    const w = await open()
    await btn(w, '+ Add User').trigger('click')
    await flushPromises()
    const form = w.find('form')
    await form.find('input[type="radio"][value="admin"]').setValue(true)
    expect(form.findAll('.host-checkbox-item input').every(i => i.element.disabled)).toBe(true)
    expect(form.text()).toContain('Admin users inherit access to all hosts automatically.')
  })

  it('blocks a create with mismatched passwords', async () => {
    const w = await open()
    await btn(w, '+ Add User').trigger('click')
    const form = w.find('form')
    const [pw, confirm] = form.findAll('input[type="password"]')
    await pw.setValue('longpassword')
    await confirm.setValue('different1')
    expect(form.text()).toContain('Passwords do not match')
    expect(form.find('button[type="submit"]').element.disabled).toBe(true)
    await form.trigger('submit')
    await flushPromises()
    expect(api.fn('users.create')).not.toHaveBeenCalled()
  })

  it('edits a user: patches fields and syncs host grants by difference', async () => {
    const w = await open()
    await btn(row(w, 'alice'), 'Edit').trigger('click')
    await flushPromises()
    expect(api.fn('users.listHostPermissions')).toHaveBeenCalledWith(2)
    // Re-query each time: the modal re-renders as the form changes.
    const modal = () => w.findAll('.modal-content').find(m => m.text().includes('Edit User — alice'))
    const boxes = () => modal().findAll('.host-checkbox-item input')
    expect(boxes().map(b => b.element.checked)).toEqual([true, false])
    await modal().find('input[type="radio"][value="viewer"]').setValue(true)
    await boxes()[0].setValue(false)
    await boxes()[1].setValue(true)
    // Saving without touching the password must be possible.
    expect(btn(modal(), 'Save Changes').element.disabled).toBe(false)
    await btn(modal(), 'Save Changes').trigger('click')
    await flushPromises()
    expect(api.fn('users.patch')).toHaveBeenCalledWith(2, { email: 'alice@x.test', role: 'viewer', is_active: true })
    expect(api.fn('users.setPassword')).not.toHaveBeenCalled()
    expect(api.fn('users.grantHostPermission')).toHaveBeenCalledWith(2, { host_id: 11, can_view: true, can_manage: false, can_admin: false })
    expect(api.fn('users.revokeHostPermission')).toHaveBeenCalledWith(2, 10)
    expect(toast.success).toHaveBeenCalledWith('User updated')
  })

  it('disables a user after confirmation', async () => {
    vi.stubGlobal('confirm', vi.fn(() => true))
    const w = await open()
    await btn(row(w, 'alice'), 'Disable').trigger('click')
    await flushPromises()
    expect(window.confirm).toHaveBeenCalledWith('Disable alice?')
    expect(api.fn('users.setStatus')).toHaveBeenCalledWith(2, false)
    expect(toast.success).toHaveBeenCalledWith('User disabled')
  })

  it('leaves the user alone when the confirmation is dismissed', async () => {
    vi.stubGlobal('confirm', vi.fn(() => false))
    const w = await open()
    await btn(row(w, 'bob'), 'Enable').trigger('click')
    await flushPromises()
    expect(api.fn('users.setStatus')).not.toHaveBeenCalled()
  })

  it('deletes a user from the confirmation dialog', async () => {
    const w = await open()
    await btn(row(w, 'bob'), 'Delete').trigger('click')
    const modal = w.findAll('.modal-content').find(m => m.find('h3').text() === 'Delete User')
    expect(modal.text()).toContain('permanently delete bob?')
    await btn(modal, 'Delete').trigger('click')
    await flushPromises()
    expect(api.fn('users.delete')).toHaveBeenCalledWith(3)
    expect(toast.success).toHaveBeenCalledWith('User deleted')
  })
})
