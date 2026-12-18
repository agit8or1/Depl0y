// IDracManagement.vue: a server whose last BMC poll failed is shown as unreachable.
// The poller keeps the previous readings (health often still "OK") and sets `error`.
// Every unreachable indicator was gated on `!srv._useSSH`, and every server on this page
// has `_useSSH: true`, so no badge, tile count, alert or health issue ever appeared.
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
vi.mock('vue-chartjs', () => ({ Bar: { render: () => null }, Doughnut: { render: () => null }, Line: { render: () => null } }))

import { installBrowserStubs, mountView } from './helpers/viewHarness.js'
import IDracManagement from '@/views/IDracManagement.vue'

const node = (id, useSsh = false) => ({
  id, name: `node${id}`, node_name: `node${id}`, host_id: 1, hostname: `node${id}.example.net`,
  idrac_hostname: `192.0.2.${10 + id}`, idrac_port: 443, idrac_username: 'root', idrac_type: 'idrac',
  idrac_use_ssh: useSsh,
})
const ok = { power_state: 'On', health: 'OK', model: 'PowerEdge', stale: false, error: null }
// What the poller stores when a poll fails: last good values, stale, and the error.
const failed = { ...ok, stale: true, error: 'No Redfish or SSH data could be collected' }

let view
beforeEach(() => {
  installBrowserStubs()
  const api = apiMock.current
  api.reset()
  api.fixture('pbs.list', [])
  api.fixture('idrac.listStandalone', [])
  api.fixture('idrac.listNodes', [node(1), node(2), node(3)])
  api.fixture('idrac.getStatus', { 'pve_node:1': ok, 'pve_node:2': failed })   // node 3: never polled
})
afterEach(() => { view?.wrapper.unmount(); view = null })

const open = async () => {
  view = await mountView(IDracManagement)
  await flushPromises()
  return view.wrapper.vm
}
const byId = (vm, id) => vm.allServers.find(s => s._stype === 'pve_node' && s.id === id)

describe('BMC page: unreachable servers', () => {
  it('counts, filters and alerts on a failed poll', async () => {
    const vm = await open()
    expect(vm.dash.unreachable).toBe(1)
    expect(vm.dash.healthy).toBe(1)
    expect(vm.alertedServers.map(s => s.id)).toEqual([2])
    expect(vm.alertReason(byId(vm, 2))).toBe('Unreachable')
    expect(vm.alertLevel(byId(vm, 2))).toBe('crit')
    expect(vm.alertReason(byId(vm, 1))).toBe('')
    vm.setTileFilter('unreachable')
    expect(vm.filteredServers.map(s => s.id)).toEqual([2])
  })

  it('lists "BMC Unreachable" even though the kept health is OK', async () => {
    const vm = await open()
    expect(vm.healthIssues(byId(vm, 2))).toEqual([
      { level: 'critical', label: 'BMC Unreachable', detail: failed.error },
    ])
    expect(vm.healthIssues(byId(vm, 1))).toEqual([])
  })

  it('shows the Unreachable badge for a failed poll, and "Pending first poll" before the first one', async () => {
    await open()
    const text = view.wrapper.text()
    expect(text.match(/⚠ Unreachable/g)?.length ?? 0).toBeGreaterThan(0)
    const cards = view.wrapper.findAll('.error-inline')
    expect(cards.every(c => c.attributes('title') !== undefined)).toBe(true)
    expect(text).toContain('Pending first poll')
  })

  it('the card of a failed server drops the kept health, dims the kept power state and shows one alert', async () => {
    await open()
    const card = view.wrapper.find('#srv-card-pve_node-2 .status-row')
    expect(card.exists()).toBe(true)
    expect(card.find('.health-badge').exists()).toBe(false)          // no stale "OK"
    const power = card.find('.power-badge')
    expect(power.classes()).toContain('badge-stale')
    expect(power.attributes('title')).toContain('Last known reading')
    expect(card.text()).toContain('⚠ Unreachable')
    expect(card.text()).not.toContain('⚠ Critical')                   // same cause, shown once
    // a healthy server is unchanged
    const healthy = view.wrapper.find('#srv-card-pve_node-1 .status-row')
    expect(healthy.find('.health-badge').text()).toBe('OK')
    expect(healthy.find('.power-badge').classes()).not.toContain('badge-stale')
  })

  it('shows the SSH pill and tile only for servers with SSH polling enabled', async () => {
    apiMock.current.fixture('idrac.listNodes', [node(1), node(2), node(3, true)])
    const vm = await open()
    const pills = view.wrapper.findAll('.status-right .type-pill--pbs').filter(p => p.text() === 'SSH')
    expect(pills).toHaveLength(1)
    expect(view.wrapper.find('#srv-card-pve_node-3 .status-right').text()).toContain('SSH')
    expect(vm.dash.sshMode).toBe(1)
    vm.setTileFilter('ssh')
    expect(vm.filteredServers.map(s => s.id)).toEqual([3])
  })

  it('shows no Unreachable badge when every poll succeeded', async () => {
    apiMock.current.fixture('idrac.getStatus', { 'pve_node:1': ok, 'pve_node:2': ok, 'pve_node:3': ok })
    const vm = await open()
    expect(view.wrapper.text()).not.toContain('⚠ Unreachable')
    expect(vm.dash.unreachable).toBe(0)
    expect(vm.alertedServers).toEqual([])
  })
})
