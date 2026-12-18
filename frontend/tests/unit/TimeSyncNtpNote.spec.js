// TimeSync.vue: why a PVE node's NTP state is unknown (ntp_note from the backend) is shown
// on the row, without turning the row into an error.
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
import TimeSync from '@/views/TimeSync.vue'

const NOTE = "Could not read NTP state over SSH: depl0y's SSH key was not accepted for root on the node"
const target = (id, extra) => ({
  kind: 'pve_node', id, label: `pve${id}`, address: `192.0.2.${50 + id}`,
  reported_time_utc: '2026-12-01T12:00:00+00:00', drift_seconds: 0.4, ntp_enabled: null,
  ntp_servers: null, timezone: 'Etc/UTC', error: null, ntp_note: null, ...extra,
})

let view
beforeEach(() => {
  installBrowserStubs()
  const api = apiMock.current
  api.reset()
  api.fixture('get', (url) => url === '/time-sync/status'
    ? { targets: [target(1, { ntp_note: NOTE }), target(2, { ntp_enabled: true })],
        summary: { total: 2 }, generated_at: '2026-12-01T12:00:00Z', drift_threshold_seconds: 300 }
    : { ntp_server: 'pool.ntp.org', drift_threshold_seconds: 300 })
})
afterEach(() => { view?.wrapper.unmount(); view = null })

describe('Time sync: NTP note', () => {
  it('shows why NTP is unknown on that row only, not as an error', async () => {
    view = await mountView(TimeSync)
    await flushPromises()
    const rows = view.wrapper.findAll('tbody tr')
    expect(rows).toHaveLength(2)
    const chip = rows[0].find('.ntp-chip--unknown')
    expect(chip.attributes('title')).toBe(NOTE)
    expect(rows[0].find('.ntp-note').text()).toBe(NOTE)
    expect(rows[0].find('.error-inline').exists()).toBe(false)
    expect(rows[1].find('.ntp-note').exists()).toBe(false)
    expect(rows[1].find('.ntp-chip--ok').exists()).toBe(true)
    expect(rows[1].find('.ntp-chip--unknown').exists()).toBe(false)
  })
})
