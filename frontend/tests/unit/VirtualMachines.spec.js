// VirtualMachines.vue (managed tab): listing, filtering, power actions,
// typed-VMID delete confirmation and navigation to the VM detail page.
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
import VirtualMachines from '@/views/VirtualMachines.vue'

const GB = 1024 ** 3
const VMS = [
  { vmid: 102, name: 'db-1', node: 'pve2', host_id: 1, status: 'stopped', cpus: 4, maxmem: 8 * GB, maxdisk: 64 * GB },
  { vmid: 101, name: 'web-1', node: 'pve1', host_id: 1, status: 'running', cpus: 2, maxmem: 4 * GB, maxdisk: 32 * GB },
  { vmid: 103, name: 'web-2', node: 'pve1', host_id: 1, status: 'running', cpus: 2, maxmem: 4 * GB, maxdisk: 32 * GB }
]

let api, view
beforeEach(() => {
  // Power actions schedule a list refresh 1 s later; keep those timers from
  // leaking into the next test.
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] })
  installBrowserStubs()
  localStorage.clear()
  for (const fn of Object.values(toast)) fn.mockReset()
  api = apiMock.current
  api.reset()
  api.fixture('vms.list', VMS)
  api.fixture('proxmox.listHosts', [])
})
afterEach(() => { view?.wrapper.unmount(); view = null; vi.clearAllTimers(); vi.useRealTimers() })

const open = async (location = '/vms') => { view = await mountView(VirtualMachines, { location }); return view.wrapper }
const rows = (w) => w.findAll('tbody tr')
const names = (w) => rows(w).map(r => r.find('.vm-name-link').text())
const button = (el, label) => el.findAll('button').find(b => b.text() === label)

describe('VirtualMachines managed list', () => {
  it('lists managed VMs sorted by VMID with resources and status', async () => {
    const w = await open()
    expect(api.fn('vms.list')).toHaveBeenCalledTimes(1)
    expect(names(w)).toEqual(['web-1', 'db-1', 'web-2'])
    expect(w.find('.filter-count').text()).toBe('Showing 3 of 3 VMs')
    const first = rows(w)[0]
    expect(first.text()).toContain('101')
    expect(first.text()).toContain('pve1')
    expect(first.text()).toContain('2 CPU / 4 GB RAM / 32 GB Disk')
    expect(first.find('.badge-success, .badge').exists()).toBe(true)
  })

  it('offers Start only for stopped VMs and Stop/Restart only for running ones', async () => {
    const w = await open()
    const [web1, db1] = rows(w)
    expect(button(web1, 'Stop')).toBeTruthy()
    expect(button(web1, 'Restart')).toBeTruthy()
    expect(button(web1, 'Start')).toBeUndefined()
    expect(button(db1, 'Start')).toBeTruthy()
    expect(button(db1, 'Stop')).toBeUndefined()
  })

  it('shows the empty state when nothing is managed', async () => {
    api.fixture('vms.list', [])
    const w = await open()
    expect(w.find('.empty-title').text()).toBe('No virtual machines found')
    expect(w.find('.empty-state a').attributes('href')).toBe('/vms/create')
    expect(w.find('table').exists()).toBe(false)
  })

  it('filters by search text, status and node', async () => {
    const w = await open()
    const [search, status, node] = [w.find('.filter-bar input'), ...w.findAll('.filter-bar select')]
    await search.setValue('web')
    expect(names(w)).toEqual(['web-1', 'web-2'])
    expect(w.find('.filter-count').text()).toBe('Showing 2 of 3 VMs')
    await search.setValue('')
    await status.setValue('stopped')
    expect(names(w)).toEqual(['db-1'])
    await status.setValue('')
    expect(node.findAll('option').map(o => o.text())).toEqual(['All nodes', 'pve1', 'pve2'])
    await node.setValue('pve1')
    expect(names(w)).toEqual(['web-1', 'web-2'])
  })

  it('says when filters match nothing and Clear Filters restores the list', async () => {
    const w = await open()
    await w.find('.filter-bar input').setValue('nope')
    expect(w.find('.empty-title').text()).toBe('No VMs match your filters')
    await button(w.find('.empty-state'), 'Clear Filters').trigger('click')
    expect(names(w)).toHaveLength(3)
  })

  it('applies ?status= from the URL', async () => {
    const w = await open('/vms?status=running')
    expect(names(w)).toEqual(['web-1', 'web-2'])
  })

  it('starts and stops a VM by VMID and node', async () => {
    const w = await open()
    await button(rows(w)[1], 'Start').trigger('click')
    await flushPromises()
    expect(api.fn('vms.startByVmid')).toHaveBeenCalledWith(102, 'pve2')
    expect(toast.success).toHaveBeenCalledWith('VM 102 started successfully')
    await button(rows(w)[0], 'Stop').trigger('click')
    await flushPromises()
    expect(api.fn('vms.stopByVmid')).toHaveBeenCalledWith(101, 'pve1')
  })

  it('reports a failed power action', async () => {
    api.fixture('vms.restartByVmid', () => new Error('boom'))
    const w = await open()
    await button(rows(w)[0], 'Restart').trigger('click')
    await flushPromises()
    expect(toast.error).toHaveBeenCalledWith('Failed to restart VM')
  })

  it('deletes only after the VMID is typed, then reloads the list', async () => {
    const w = await open()
    const row = rows(w)[0]
    await row.find('button[title="More actions"]').trigger('click')
    await button(w.find('.more-menu'), '🗑 Delete').trigger('click')
    const modal = w.find('.modal-content')
    expect(modal.text()).toContain('permanently delete VM 101 (web-1)')
    const confirm = button(modal, 'Delete VM')
    expect(confirm.element.disabled).toBe(true)
    await modal.find('input').setValue('10')
    expect(confirm.element.disabled).toBe(true)
    await modal.find('input').setValue('101')
    expect(confirm.element.disabled).toBe(false)
    await confirm.trigger('click')
    await flushPromises()
    expect(api.fn('vms.deleteByVmid')).toHaveBeenCalledWith(101, 'pve1')
    expect(toast.success).toHaveBeenCalledWith('VM 101 deleted successfully')
    expect(w.find('.modal-content').exists()).toBe(false)
    expect(api.fn('vms.list')).toHaveBeenCalledTimes(2)
  })

  it('cancelling the delete dialog deletes nothing', async () => {
    const w = await open()
    await rows(w)[0].find('button[title="More actions"]').trigger('click')
    await button(w.find('.more-menu'), '🗑 Delete').trigger('click')
    await button(w.find('.modal-content'), 'Cancel').trigger('click')
    expect(w.find('.modal-content').exists()).toBe(false)
    expect(api.fn('vms.deleteByVmid')).not.toHaveBeenCalled()
  })

  it('opens the VM detail page from the name link', async () => {
    const w = await open()
    await rows(w)[1].find('.vm-name-link').trigger('click')
    await flushPromises()
    expect(view.router.currentRoute.value.path).toBe('/proxmox/1/nodes/pve2/vms/102')
  })

  it('shows an error banner with Retry when the list cannot be loaded', async () => {
    api.fixture('vms.list', () => Object.assign(new Error('Network Error'), { response: { data: { detail: 'Backend unavailable' } } }))
    const w = await open()
    await vi.advanceTimersByTimeAsync(1000) // one retry after 1 s
    await flushPromises()
    expect(api.fn('vms.list')).toHaveBeenCalledTimes(2)
    expect(w.find('.error-banner-inline').text()).toContain('Backend unavailable')
    expect(toast.error).toHaveBeenCalledWith('Failed to load virtual machines')

    api.fixture('vms.list', VMS)
    await button(w.find('.error-banner-inline'), 'Retry').trigger('click')
    await flushPromises()
    expect(w.find('.error-banner-inline').exists()).toBe(false)
    expect(names(w)).toHaveLength(3)
    expect(view.warnings).toEqual([])
  })
})
