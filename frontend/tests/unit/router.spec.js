// Router guards: unauthenticated users go to /login, role-restricted routes
// send others home, a pending mandatory-2FA enrolment pins the user to /profile.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'

const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() }))
vi.mock('vue-toastification', () => ({ useToast: () => toast }))

const apiMock = vi.hoisted(() => ({ auth: { getMe: vi.fn(), logout: vi.fn() } }))
const refreshAccessToken = vi.hoisted(() => vi.fn())
vi.mock('@/services/api', () => ({ default: apiMock, refreshAccessToken }))

// Views the tests navigate to; the guard never needs the real components.
const stub = (name) => ({ default: { name, render: () => null } })
vi.mock('@/views/Dashboard.vue', () => stub('Dashboard'))
vi.mock('@/views/Login.vue', () => stub('Login'))
vi.mock('@/views/Profile.vue', () => stub('Profile'))
vi.mock('@/views/CreateVM.vue', () => stub('CreateVM'))
vi.mock('@/views/LinuxVMManagement.vue', () => stub('LinuxVMManagement'))
vi.mock('@/views/VirtualMachines.vue', () => stub('VirtualMachines'))
vi.mock('@/views/NotFound.vue', () => stub('NotFound'))

import router from '@/router'
import { useAuthStore } from '@/store/auth'

async function go (path) {
  await router.push(path)
  return router.currentRoute.value.path
}

function loggedInAs (role, extra = {}) {
  const store = useAuthStore()
  store.initialized = true
  store.isAuthenticated = true
  store.user = { username: role, role, totp_required: false, totp_enabled: false, ...extra }
  return store
}

beforeEach(async () => {
  setActivePinia(createPinia())
  refreshAccessToken.mockReset()
  apiMock.auth.getMe.mockReset()
  // Start every test from a neutral page that needs no role.
  const store = loggedInAs('viewer')
  await router.push('/vms')
  store.$reset()
})

describe('unauthenticated users', () => {
  it('are sent to /login after one attempt to restore the session', async () => {
    refreshAccessToken.mockRejectedValue(new Error('no session'))
    expect(await go('/vms/create')).toBe('/login')
    expect(refreshAccessToken).toHaveBeenCalledTimes(1)
    expect(await go('/linux-vms')).toBe('/login')
    expect(refreshAccessToken).toHaveBeenCalledTimes(1)
  })

  it('reach a protected page when the refresh cookie restores the session', async () => {
    refreshAccessToken.mockResolvedValue('acc')
    apiMock.auth.getMe.mockResolvedValue({ data: { username: 'alice', role: 'admin' } })
    expect(await go('/linux-vms')).toBe('/linux-vms')
  })

  it('may open the login page', async () => {
    refreshAccessToken.mockRejectedValue(new Error('no session'))
    expect(await go('/login')).toBe('/login')
  })
})

describe('signed-in users', () => {
  it('are taken from /login to the dashboard', async () => {
    loggedInAs('viewer')
    expect(await go('/login')).toBe('/')
  })

  it.each([
    ['viewer', '/linux-vms', '/'],
    ['viewer', '/vms/create', '/'],
    ['operator', '/linux-vms', '/'],
    ['operator', '/vms/create', '/vms/create'],
    ['admin', '/linux-vms', '/linux-vms'],
    ['admin', '/vms/create', '/vms/create']
  ])('%s opening %s lands on %s', async (role, path, expected) => {
    loggedInAs(role)
    expect(await go(path)).toBe(expected)
  })

  it('must finish mandatory 2FA enrolment on /profile first', async () => {
    loggedInAs('admin', { totp_required: true, totp_enabled: false })
    expect(await go('/linux-vms')).toBe('/profile')
    expect(await go('/profile')).toBe('/profile')
  })

  it('are not held back once 2FA is enabled', async () => {
    loggedInAs('admin', { totp_required: true, totp_enabled: true })
    expect(await go('/linux-vms')).toBe('/linux-vms')
  })
})

describe('route table', () => {
  it('requires a login for every page except the login pages and the 404 page', () => {
    const open = router.getRoutes()
      .filter(r => r.components && !r.meta.requiresAuth)
      .map(r => r.path)
    expect(open.sort()).toEqual(['/:pathMatch(.*)*', '/login', '/login/oidc'])
  })

  it('marks the Linux VM agent page admin-only', () => {
    expect(router.resolve('/linux-vms').meta).toMatchObject({ requiresAuth: true, requiresAdmin: true })
  })
})
