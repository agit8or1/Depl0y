// @vitest-environment node
// The API client: auth header, 401 refresh-and-retry, 403 (mandatory 2FA)
// redirect, error toasts. Requests go to a fake axios adapter, not a server.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import axios, { AxiosError } from 'axios'

const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() }))
vi.mock('vue-toastification', () => ({ useToast: () => toast }))

import api, { axiosInstance, refreshAccessToken } from '@/services/api'
import { getAccessToken, setAccessToken, clearAccessToken } from '@/services/tokens'

let calls
let routes

function header (config, name) {
  const h = config.headers || {}
  return typeof h.get === 'function' ? h.get(name) : h[name]
}

// routes: { 'GET /vms/': [response, response, ...] } — consumed in order, the
// last one repeats. A response is { status, data } or { network: true }.
function adapter (config) {
  const url = config.url.startsWith('/api/') ? config.url : (config.baseURL || '') + config.url
  const key = `${config.method.toUpperCase()} ${url}`
  calls.push({ key, auth: header(config, 'Authorization') || null, data: config.data ? JSON.parse(config.data) : undefined, params: config.params })
  const queue = routes[key]
  if (!queue) return Promise.reject(new Error(`unexpected request ${key}`))
  const r = queue.length > 1 ? queue.shift() : queue[0]
  if (r.network) return Promise.reject(new AxiosError('Network Error', 'ERR_NETWORK', config, {}))
  const response = { status: r.status, statusText: String(r.status), data: r.data, headers: {}, config, request: {} }
  if (r.status >= 200 && r.status < 300) return Promise.resolve(response)
  return Promise.reject(new AxiosError(`Request failed with status code ${r.status}`, 'ERR_BAD_RESPONSE', config, {}, response))
}

beforeEach(() => {
  calls = []
  routes = {}
  axiosInstance.defaults.adapter = adapter
  axios.defaults.adapter = adapter
  clearAccessToken()
  Object.values(toast).forEach(fn => fn.mockClear())
  vi.spyOn(console, 'error').mockImplementation(() => {})
  vi.stubGlobal('window', { location: { href: '/vms', pathname: '/vms', assign: vi.fn() } })
})

describe('request interceptor', () => {
  it('sends the in-memory access token as a bearer token', async () => {
    routes['GET /api/v1/vms/'] = [{ status: 200, data: [] }]
    setAccessToken('tok-1')
    await api.vms.list()
    expect(calls[0].auth).toBe('Bearer tok-1')
  })

  it('sends no Authorization header without a token', async () => {
    routes['GET /api/v1/vms/'] = [{ status: 200, data: [] }]
    await api.vms.list()
    expect(calls[0].auth).toBeNull()
  })
})

describe('401 handling', () => {
  it('refreshes once and retries the request with the new token', async () => {
    setAccessToken('old')
    routes['GET /api/v1/vms/'] = [{ status: 401, data: {} }, { status: 200, data: ['vm'] }]
    routes['POST /api/v1/auth/refresh'] = [{ status: 200, data: { access_token: 'new' } }]
    const res = await api.vms.list()
    expect(res.data).toEqual(['vm'])
    expect(calls.map(c => [c.key, c.auth])).toEqual([
      ['GET /api/v1/vms/', 'Bearer old'],
      ['POST /api/v1/auth/refresh', null],
      ['GET /api/v1/vms/', 'Bearer new']
    ])
    expect(getAccessToken()).toBe('new')
    expect(toast.error).not.toHaveBeenCalled()
  })

  it('shares one refresh between concurrent 401s (refresh tokens rotate)', async () => {
    setAccessToken('old')
    routes['GET /api/v1/vms/'] = [{ status: 401, data: {} }, { status: 401, data: {} }, { status: 200, data: [] }]
    routes['POST /api/v1/auth/refresh'] = [{ status: 200, data: { access_token: 'new' } }]
    await Promise.all([api.vms.list(), api.vms.list()])
    expect(calls.filter(c => c.key === 'POST /api/v1/auth/refresh')).toHaveLength(1)
  })

  it('logs out and sends the user to /login when the refresh fails', async () => {
    setAccessToken('old')
    routes['GET /api/v1/vms/'] = [{ status: 401, data: {} }]
    routes['POST /api/v1/auth/refresh'] = [{ status: 401, data: { detail: 'expired' } }]
    await expect(api.vms.list()).rejects.toBeTruthy()
    expect(getAccessToken()).toBeNull()
    expect(window.location.href).toBe('/login')
    expect(toast.error).toHaveBeenCalledWith('Session expired — please log in again')
  })

  it('does not loop when the retried request is refused again', async () => {
    setAccessToken('old')
    routes['GET /api/v1/vms/'] = [{ status: 401, data: { detail: 'nope' } }]
    routes['POST /api/v1/auth/refresh'] = [{ status: 200, data: { access_token: 'new' } }]
    await expect(api.vms.list()).rejects.toBeTruthy()
    expect(calls.filter(c => c.key === 'GET /api/v1/vms/')).toHaveLength(2)
    expect(calls.filter(c => c.key === 'POST /api/v1/auth/refresh')).toHaveLength(1)
  })

  it('leaves login failures to the auth store (no refresh, no toast)', async () => {
    routes['POST /api/v1/auth/login'] = [{ status: 401, data: { detail: 'Incorrect username or password' } }]
    const err = await api.auth.login({ username: 'a', password: 'b' }).catch(e => e)
    expect(err.response.status).toBe(401)
    expect(calls.map(c => c.key)).toEqual(['POST /api/v1/auth/login'])
    expect(toast.error).not.toHaveBeenCalled()
  })

  it('refreshAccessToken exchanges a legacy refresh token once', async () => {
    routes['POST /api/v1/auth/refresh'] = [{ status: 200, data: { access_token: 'fresh' } }]
    await expect(refreshAccessToken('legacy-rt')).resolves.toBe('fresh')
    expect(calls[0].data).toEqual({ refresh_token: 'legacy-rt' })
    await refreshAccessToken()
    expect(calls[1].data).toEqual({})
  })
})

describe('403 handling', () => {
  it('sends a user who must enrol in 2FA to /profile without a toast', async () => {
    routes['GET /api/v1/vms/'] = [{ status: 403, data: { detail: 'totp_enrollment_required' } }]
    await expect(api.vms.list()).rejects.toBeTruthy()
    expect(window.location.assign).toHaveBeenCalledWith('/profile')
    expect(toast.error).not.toHaveBeenCalled()
  })

  it('does not redirect again when already on /profile', async () => {
    window.location.pathname = '/profile'
    routes['GET /api/v1/vms/'] = [{ status: 403, data: { detail: 'totp_enrollment_required' } }]
    await expect(api.vms.list()).rejects.toBeTruthy()
    expect(window.location.assign).not.toHaveBeenCalled()
  })

  it('shows a permission error for other 403s', async () => {
    routes['GET /api/v1/vms/'] = [{ status: 403, data: { detail: 'No access to this Proxmox host' } }]
    await expect(api.vms.list()).rejects.toBeTruthy()
    expect(toast.error).toHaveBeenCalledWith("Permission denied — you don't have access to this resource")
    expect(window.location.assign).not.toHaveBeenCalled()
  })
})

describe('other errors', () => {
  it('lists FastAPI validation errors per field', async () => {
    routes['POST /api/v1/vm-agent/5/actions'] = [{
      status: 422,
      data: { detail: [{ loc: ['body', 'action'], msg: 'Field required' }] }
    }]
    const error = await api.vmAgent.queueAction(5, 'x').catch(e => e)
    expect(toast.error).toHaveBeenCalledWith('Validation error: action: Field required')
    // views show `detail` as text; a list rendered as an empty toast
    expect(error.response.data.detail).toBe('action: Field required')
    expect(error.response.data.errors).toHaveLength(1)
  })

  it('shows the server detail for other client errors', async () => {
    routes['POST /api/v1/vm-agent/5/actions'] = [{ status: 409, data: { detail: 'Remediation is not enabled for this agent' } }]
    await expect(api.vmAgent.queueAction(5, 'apply_all_updates')).rejects.toBeTruthy()
    expect(toast.error).toHaveBeenCalledWith('Remediation is not enabled for this agent')
  })

  it('reports network errors', async () => {
    routes['GET /api/v1/vms/'] = [{ network: true }]
    await expect(api.vms.list()).rejects.toBeTruthy()
    expect(toast.error).toHaveBeenCalledWith('Network error — check your connection')
  })

  it('stays quiet for requests marked _silent', async () => {
    routes['GET /api/v1/vms/'] = [{ status: 500, data: {} }]
    await expect(axiosInstance.get('/vms/', { _silent: true })).rejects.toBeTruthy()
    expect(toast.error).not.toHaveBeenCalled()
  })
})

describe('vm-agent remediation methods', () => {
  it('call the remediation endpoints with only the action name', async () => {
    routes['PUT /api/v1/vm-agent/5/remediation'] = [{ status: 200, data: {} }]
    routes['GET /api/v1/vm-agent/5/actions'] = [{ status: 200, data: [] }]
    routes['POST /api/v1/vm-agent/5/actions'] = [{ status: 201, data: {} }]
    routes['POST /api/v1/vm-agent/5/actions/9/cancel'] = [{ status: 200, data: {} }]
    await api.vmAgent.setRemediation(5, true)
    await api.vmAgent.listActions(5)
    await api.vmAgent.queueAction(5, 'restart_service:nginx')
    await api.vmAgent.cancelAction(5, 9)
    expect(calls.map(c => c.key)).toEqual([
      'PUT /api/v1/vm-agent/5/remediation',
      'GET /api/v1/vm-agent/5/actions',
      'POST /api/v1/vm-agent/5/actions',
      'POST /api/v1/vm-agent/5/actions/9/cancel'
    ])
    expect(calls[0].data).toEqual({ enabled: true })
    expect(calls[1].params).toEqual({ limit: 50 })
    expect(calls[2].data).toEqual({ action: 'restart_service:nginx' })
  })
})

describe('logout', () => {
  it('drops the token and asks the server to revoke the cookie session, and reports a failure to the caller', async () => {
    setAccessToken('tok')
    routes['POST /api/v1/auth/logout'] = [{ status: 500, data: {} }]
    await expect(api.auth.logout()).rejects.toBeTruthy()
    expect(getAccessToken()).toBeNull()
    expect(calls.map(c => c.key)).toEqual(['POST /api/v1/auth/logout'])
  })
})
