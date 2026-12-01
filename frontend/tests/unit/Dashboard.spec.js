// Dashboard.vue: initial data load, onboarding for admins without hosts,
// the no-hosts state for others, alerts bar, running-task badge and search.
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
import Dashboard from '@/views/Dashboard.vue'

const HOSTS = [{ id: 1, name: 'lab', api_url: 'https://pve.lab:8006', is_active: true,
  nodes: [{ node_name: 'pve1', status: 'online' }, { node_name: 'pve2', status: 'online' }] }]

let api, view
beforeEach(() => {
  installBrowserStubs()
  localStorage.clear()
  api = apiMock.current
  api.reset()
  api.fixture('proxmox.listHosts', HOSTS)
  api.fixture('dashboard.getSummary', { vm_count: 4, running_vms: 3, node_count: 2 })
  api.fixture('dashboard.getResources', {
    total_cpu_cores: 32, used_cpu_cores: 8, total_memory_gb: 256, used_memory_gb: 64, total_disk_gb: 2000, used_disk_gb: 812.34
  })
  api.fixture('dashboard.getAlerts', { count: 0, alerts: [] })
  api.fixture('dashboard.getRecentActivity', [])
  api.fixture('tasks.getRunning', [])
})
afterEach(() => { view?.wrapper.unmount(); view = null })

const open = async (opts) => { view = await mountView(Dashboard, opts); return view.wrapper }

describe('Dashboard', () => {
  it('loads summary, resources, alerts, activity, hosts and running tasks', async () => {
    const w = await open()
    expect(api.fn('dashboard.getSummary')).toHaveBeenCalled()
    expect(api.fn('dashboard.getResources')).toHaveBeenCalled()
    expect(api.fn('dashboard.getAlerts')).toHaveBeenCalled()
    expect(api.fn('dashboard.getRecentActivity')).toHaveBeenCalledWith({ limit: 10 })
    expect(api.fn('proxmox.listHosts')).toHaveBeenCalled()
    expect(api.fn('tasks.getRunning')).toHaveBeenCalled()
    expect(w.find('.dash-title').text()).toBe('Dashboard')
    expect(w.find('.onboarding-screen').exists()).toBe(false)
    expect(w.find('.no-hosts-state').exists()).toBe(false)
    expect(w.text()).toContain('812.3 GB')
    expect(view.errors).toEqual([])
  })

  it('shows the onboarding checklist to an admin with no hosts, and Skip dismisses it for good', async () => {
    api.fixture('proxmox.listHosts', [])
    const w = await open({ user: USERS.admin })
    expect(w.find('.onboarding-screen').exists()).toBe(true)
    expect(w.find('.dash-title').exists()).toBe(false)
    await w.find('.skip-link').trigger('click')
    expect(w.find('.onboarding-screen').exists()).toBe(false)
    expect(w.find('.dash-title').exists()).toBe(true)
    expect(localStorage.getItem('depl0y_onboarding_skip')).toBe('1')
  })

  it('shows a viewer the no-hosts state instead of onboarding', async () => {
    api.fixture('proxmox.listHosts', [])
    const w = await open({ user: USERS.viewer })
    expect(w.find('.onboarding-screen').exists()).toBe(false)
    const empty = w.find('.no-hosts-state')
    expect(empty.text()).toContain('No Proxmox Hosts Configured')
    expect(empty.find('a').attributes('href')).toBe('/proxmox')
  })

  it('summarises active alerts by severity and links to the alerts page', async () => {
    api.fixture('dashboard.getAlerts', {
      count: 3,
      alerts: [{ severity: 'error' }, { severity: 'warning' }, { severity: 'warning' }]
    })
    const w = await open()
    const bar = w.find('.alerts-summary-bar')
    expect(bar.find('.asb-title').text()).toBe('3 Active Alerts')
    expect(bar.find('.asb-chip-error').text()).toBe('1 Error')
    expect(bar.find('.asb-chip-warn').text()).toBe('2 Warnings')
    expect(bar.find('.asb-chip-info').exists()).toBe(false)
    await bar.trigger('click')
    await flushPromises()
    expect(view.router.currentRoute.value.path).toBe('/alerts')
  })

  it('hides the alerts bar when nothing is active', async () => {
    const w = await open()
    expect(w.find('.alerts-summary-bar').exists()).toBe(false)
  })

  it('counts running tasks in the header', async () => {
    api.fixture('tasks.getRunning', [{ upid: 'a' }, { upid: 'b' }])
    const w = await open()
    expect(w.find('.running-tasks-btn').text()).toBe('2 running')
    expect(w.find('.running-tasks-btn').classes()).toContain('has-tasks')
  })

  it('searches VMs and nodes and opens the chosen VM', async () => {
    api.fixture('pveVm.search', [{ host_id: 1, node: 'pve1', vmid: 101, name: 'pve-web', status: 'running' }])
    const w = await open()
    const input = w.find('.quick-search-input')
    await input.trigger('focus')
    await input.setValue('pve')
    await new Promise(r => setTimeout(r, 350)) // 300 ms debounce
    await flushPromises()
    expect(api.fn('pveVm.search')).toHaveBeenCalledWith({ q: 'pve', limit: 10 })
    const items = w.findAll('.qs-result-item')
    expect(items.map(i => i.find('.qs-result-name').text())).toEqual(['pve-web', 'pve1', 'pve2'])
    expect(items[0].find('.qs-result-meta').text()).toBe('pve1 · ID 101')
    await items[0].trigger('mousedown')
    await flushPromises()
    expect(view.router.currentRoute.value.path).toBe('/proxmox/1/nodes/pve1/vms/101')
  })

  it('reports no results for an unmatched query', async () => {
    const w = await open()
    const input = w.find('.quick-search-input')
    await input.trigger('focus')
    await input.setValue('zzz')
    await new Promise(r => setTimeout(r, 350))
    await flushPromises()
    expect(w.find('.qs-no-results').text()).toBe('No results for "zzz"')
  })
})
