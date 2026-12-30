// @vitest-environment node
// Auth store: login (incl. the 2FA challenge), logout, page-load refresh.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'

const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() }))
vi.mock('vue-toastification', () => ({ useToast: () => toast }))

const apiMock = vi.hoisted(() => ({
  auth: { login: vi.fn(), login2fa: vi.fn(), getMe: vi.fn(), logout: vi.fn() }
}))
const refreshAccessToken = vi.hoisted(() => vi.fn())
vi.mock('@/services/api', () => ({ default: apiMock, refreshAccessToken }))

const tokens = vi.hoisted(() => ({ setAccessToken: vi.fn(), takeLegacyRefreshToken: vi.fn(() => null) }))
vi.mock('@/services/tokens', () => tokens)

import { useAuthStore } from '@/store/auth'

const ADMIN = { username: 'alice', role: 'admin' }

beforeEach(() => {
  setActivePinia(createPinia())
  for (const fn of [...Object.values(apiMock.auth), refreshAccessToken, ...Object.values(tokens), ...Object.values(toast)]) {
    fn.mockReset()
  }
  tokens.takeLegacyRefreshToken.mockReturnValue(null)
})

describe('getters', () => {
  it.each([
    ['admin', true, true],
    ['operator', false, true],
    ['viewer', false, false],
    [undefined, false, false]
  ])('role %s → isAdmin %s, isOperator %s', (role, isAdmin, isOperator) => {
    const store = useAuthStore()
    store.user = role ? { username: 'u', role } : null
    expect(store.isAdmin).toBe(isAdmin)
    expect(store.isOperator).toBe(isOperator)
    expect(store.userRole).toBe(role || 'viewer')
  })
})

describe('login', () => {
  it('keeps the access token in memory and loads the user', async () => {
    apiMock.auth.login.mockResolvedValue({ data: { access_token: 'acc' } })
    apiMock.auth.getMe.mockResolvedValue({ data: ADMIN })
    const store = useAuthStore()
    await expect(store.login({ username: 'alice', password: 'pw' })).resolves.toEqual({ success: true })
    expect(tokens.setAccessToken).toHaveBeenCalledWith('acc')
    expect(store.isAuthenticated).toBe(true)
    expect(store.username).toBe('alice')
    expect(store.loading).toBe(false)
  })

  it('returns the 2FA challenge without logging in', async () => {
    apiMock.auth.login.mockResolvedValue({ data: { requires_2fa: true, temp_token: 'tmp' } })
    const store = useAuthStore()
    const result = await store.login({ username: 'alice', password: 'pw' })
    expect(result).toEqual({ success: false, requires_2fa: true, temp_token: 'tmp' })
    expect(tokens.setAccessToken).not.toHaveBeenCalled()
    expect(apiMock.auth.getMe).not.toHaveBeenCalled()
    expect(store.isAuthenticated).toBe(false)
  })

  it('reports the server error', async () => {
    apiMock.auth.login.mockRejectedValue({ response: { data: { detail: 'Incorrect username or password' } } })
    const store = useAuthStore()
    const result = await store.login({ username: 'alice', password: 'bad' })
    expect(result).toEqual({ success: false, error: 'Incorrect username or password' })
    expect(toast.error).toHaveBeenCalledWith('Incorrect username or password')
    expect(store.isAuthenticated).toBe(false)
    expect(store.loading).toBe(false)
  })

  it('completes the 2FA step with the temp token and code', async () => {
    apiMock.auth.login2fa.mockResolvedValue({ data: { access_token: 'acc2' } })
    apiMock.auth.getMe.mockResolvedValue({ data: ADMIN })
    const store = useAuthStore()
    await expect(store.login2fa('tmp', '123456')).resolves.toEqual({ success: true })
    expect(apiMock.auth.login2fa).toHaveBeenCalledWith({ temp_token: 'tmp', totp_code: '123456' })
    expect(tokens.setAccessToken).toHaveBeenCalledWith('acc2')
    expect(store.isAuthenticated).toBe(true)
  })

  it('reports a wrong 2FA code', async () => {
    apiMock.auth.login2fa.mockRejectedValue({ response: { data: { detail: 'Invalid 2FA code' } } })
    const store = useAuthStore()
    expect(await store.login2fa('tmp', '000000')).toEqual({ success: false, error: 'Invalid 2FA code' })
    expect(store.isAuthenticated).toBe(false)
  })
})

describe('logout and fetchUser', () => {
  it('logout clears the session', () => {
    const store = useAuthStore()
    store.user = ADMIN
    store.isAuthenticated = true
    store.logout()
    expect(apiMock.auth.logout).toHaveBeenCalled()
    expect(store.user).toBeNull()
    expect(store.isAuthenticated).toBe(false)
  })

  it('says so when the server could not end the session', async () => {
    apiMock.auth.logout.mockRejectedValueOnce(new Error('network'))
    toast.info.mockClear()
    toast.error.mockClear()
    const store = useAuthStore()
    store.isAuthenticated = true
    await store.logout()
    expect(store.isAuthenticated).toBe(false)
    expect(toast.info).not.toHaveBeenCalled()
    expect(toast.error).toHaveBeenCalled()
  })

  it('a failing /auth/me logs the user out', async () => {
    apiMock.auth.getMe.mockRejectedValue(new Error('401'))
    const store = useAuthStore()
    store.isAuthenticated = true
    await store.fetchUser()
    expect(store.isAuthenticated).toBe(false)
    expect(apiMock.auth.logout).toHaveBeenCalled()
  })
})

describe('initializeAuth (page load)', () => {
  it('restores the session from the refresh cookie', async () => {
    refreshAccessToken.mockResolvedValue('acc')
    apiMock.auth.getMe.mockResolvedValue({ data: ADMIN })
    const store = useAuthStore()
    await store.initializeAuth()
    expect(refreshAccessToken).toHaveBeenCalledWith(null)
    expect(store.isAuthenticated).toBe(true)
    expect(store.initialized).toBe(true)
  })

  it('stays logged out without a session and only tries once', async () => {
    refreshAccessToken.mockRejectedValue(new Error('no cookie'))
    const store = useAuthStore()
    await store.initializeAuth()
    await store.initializeAuth()
    expect(refreshAccessToken).toHaveBeenCalledTimes(1)
    expect(apiMock.auth.getMe).not.toHaveBeenCalled()
    expect(store.isAuthenticated).toBe(false)
  })

  it('hands a pre-2.2.111 stored refresh token to the refresh call', async () => {
    tokens.takeLegacyRefreshToken.mockReturnValue('legacy')
    refreshAccessToken.mockResolvedValue('acc')
    apiMock.auth.getMe.mockResolvedValue({ data: ADMIN })
    await useAuthStore().initializeAuth()
    expect(refreshAccessToken).toHaveBeenCalledWith('legacy')
  })
})
