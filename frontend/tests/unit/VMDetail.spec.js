// VMDetail.vue (/proxmox/:hostId/nodes/:node/vms/:vmid): loading, power
// actions, delete confirmation, admin-only tab, and the snapshots tab.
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
import VMDetail from '@/views/VMDetail.vue'

const AT = '/proxmox/1/nodes/pve1/vms/101'
const ARGS = ['1', 'pve1', '101'] // route params arrive as strings
const CONFIG = { name: 'web-1', cores: 2, sockets: 1, memory: 4096, ostype: 'l26', scsi0: 'local-lvm:vm-101-disk-0,size=32G', net0: 'virtio=AA:BB:CC:DD:EE:FF,bridge=vmbr0' }
const SNAPSHOTS = [
  { name: 'pre-upgrade', description: 'before apt upgrade', snaptime: 1764000000 },
  { name: 'post-upgrade', parent: 'pre-upgrade', snaptime: 1764100000, vmstate: 1 },
  { name: 'current', parent: 'post-upgrade', running: 1 }
]

let api, view
beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] })
  installBrowserStubs()
  for (const fn of Object.values(toast)) fn.mockReset()
  api = apiMock.current
  api.reset()
  api.fixture('pveVm.getConfig', CONFIG)
  api.fixture('pveVm.getStatus', { status: 'running', uptime: 3600, cpu: 0.1, mem: 1024, maxmem: 4096 * 1024 ** 2 })
  api.fixture('pveVm.getRrdData', [])
  api.fixture('pveVm.listSnapshots', SNAPSHOTS)
  api.fixture('pveVm.getGuestAgent', {})
})
afterEach(() => { view?.wrapper.unmount(); view = null; vi.clearAllTimers(); vi.useRealTimers(); vi.unstubAllGlobals() })

const open = async (user = USERS.admin) => { view = await mountView(VMDetail, { location: AT, user }); return view.wrapper }
const headerButton = (w, label) => w.findAll('.header-actions button').find(b => b.text() === label)
const tabLabels = (w) => w.findAll('.tabs .tab-btn').map(b => b.text())
const openTab = async (w, label) => { await w.findAll('.tabs .tab-btn').find(b => b.text() === label).trigger('click'); await flushPromises() }

describe('VMDetail', () => {
  it('loads the VM by host, node and VMID and shows its name and state', async () => {
    const w = await open()
    expect(api.fn('pveVm.getConfig')).toHaveBeenCalledWith(...ARGS)
    expect(api.fn('pveVm.getStatus')).toHaveBeenCalledWith(...ARGS)
    const title = w.find('.vm-title').text()
    expect(title).toContain('web-1')
    expect(title).toContain('101')
    expect(title).toContain('running')
    expect(w.find('.back-link').attributes('href')).toBe('/proxmox/1/nodes/pve1')
  })

  it('enables only the power actions that fit a running VM', async () => {
    const w = await open()
    expect(headerButton(w, 'Start').element.disabled).toBe(true)
    expect(headerButton(w, 'Stop').element.disabled).toBe(false)
    expect(headerButton(w, 'Reboot').element.disabled).toBe(false)
  })

  it('sends a graceful shutdown for Stop and refreshes the status', async () => {
    const w = await open()
    const statusCalls = api.fn('pveVm.getStatus').mock.calls.length
    await headerButton(w, 'Stop').trigger('click')
    await flushPromises()
    expect(api.fn('pveVm.shutdown')).toHaveBeenCalledWith(...ARGS)
    expect(api.fn('pveVm.stop')).not.toHaveBeenCalled()
    expect(toast.success).toHaveBeenCalledWith('VM shutdown initiated')
    await vi.advanceTimersByTimeAsync(2000)
    expect(api.fn('pveVm.getStatus').mock.calls.length).toBeGreaterThan(statusCalls)
  })

  it('deletes the VM only from the confirmation dialog and returns to the node', async () => {
    const w = await open()
    await headerButton(w, 'Delete').trigger('click')
    const modal = w.findAll('.modal').find(m => m.text().includes('Delete VM 101?'))
    expect(modal).toBeTruthy()
    expect(api.fn('pveVm.deleteVm')).not.toHaveBeenCalled()
    await modal.findAll('button').find(b => b.text() === 'Delete VM').trigger('click')
    await flushPromises()
    expect(api.fn('pveVm.deleteVm')).toHaveBeenCalledWith(...ARGS)
    expect(toast.success).toHaveBeenCalledWith('VM deletion started')
    expect(view.router.currentRoute.value.path).toBe('/proxmox/1/nodes/pve1')
  })

  it('shows a retry screen when the configuration cannot be loaded', async () => {
    api.fixture('pveVm.getConfig', () => new Error('500'))
    const w = await open()
    expect(w.text()).toContain('Failed to load VM configuration.')
    api.fixture('pveVm.getConfig', CONFIG)
    await w.findAll('button').find(b => b.text() === 'Retry').trigger('click')
    await flushPromises()
    expect(w.find('.vm-title').text()).toContain('web-1')
  })

  it('shows the Access (ACL) tab and Failover link to admins only', async () => {
    let w = await open(USERS.admin)
    expect(tabLabels(w)).toContain('Access')
    expect(w.find('.header-actions').text()).toContain('Failover')
    w.unmount()
    view = null
    w = await open(USERS.viewer)
    expect(tabLabels(w)).not.toContain('Access')
    expect(tabLabels(w)).toContain('Snapshots')
    expect(w.find('.header-actions').text()).not.toContain('Failover')
  })

  describe('snapshots tab', () => {
    it('lists the snapshot tree without the "current" pseudo-snapshot', async () => {
      const w = await open()
      await openTab(w, 'Snapshots')
      expect(api.fn('pveVm.listSnapshots')).toHaveBeenCalledWith(...ARGS)
      expect(w.findAll('.snap-detail-snapname').map(s => s.text())).toEqual(['pre-upgrade', 'post-upgrade'])
      expect(w.find('.snap-detail-desc').text()).toBe('before apt upgrade')
      // A parent with children cannot be deleted.
      const parentDelete = w.findAll('.snap-detail-node')[0].findAll('button').find(b => b.text() === 'Delete')
      expect(parentDelete.element.disabled).toBe(true)
    })

    it('shows the empty state when there are no snapshots', async () => {
      api.fixture('pveVm.listSnapshots', [{ name: 'current' }])
      const w = await open()
      await openTab(w, 'Snapshots')
      expect(w.find('.empty-state').text()).toContain('No snapshots found for this VM.')
    })

    it('creates a snapshot with name, description and RAM flag, then reloads', async () => {
      const w = await open()
      await openTab(w, 'Snapshots')
      await w.findAll('button').find(b => b.text() === '+ Create Snapshot').trigger('click')
      const modal = w.findAll('.modal').find(m => m.find('h3').text() === 'Create Snapshot')
      const create = modal.findAll('button').find(b => b.text() === 'Create Snapshot')
      expect(create.element.disabled).toBe(true)
      await modal.find('input[placeholder="snap1"]').setValue('before-change')
      await modal.find('input[placeholder="Optional description"]').setValue('safety')
      await modal.find('input[type="checkbox"]').setValue(true)
      await create.trigger('click')
      await flushPromises()
      expect(api.fn('pveVm.createSnapshot')).toHaveBeenCalledWith(...ARGS, { snapname: 'before-change', description: 'safety', vmstate: true })
      expect(toast.success).toHaveBeenCalledWith('Snapshot creation started')
      expect(api.fn('pveVm.listSnapshots')).toHaveBeenCalledTimes(2)
    })

    it('rolls back only after the browser confirmation', async () => {
      const confirm = vi.fn(() => false)
      vi.stubGlobal('confirm', confirm)
      const w = await open()
      await openTab(w, 'Snapshots')
      const leaf = w.findAll('.snap-detail-node').find(n => n.find('.snap-detail-snapname').text() === 'post-upgrade')
      const rollback = leaf.findAll('button').find(b => b.text() === 'Rollback')
      await rollback.trigger('click')
      await flushPromises()
      expect(confirm).toHaveBeenCalled()
      expect(api.fn('pveVm.rollbackSnapshot')).not.toHaveBeenCalled()

      confirm.mockReturnValue(true)
      await rollback.trigger('click')
      await flushPromises()
      expect(api.fn('pveVm.rollbackSnapshot')).toHaveBeenCalledWith(...ARGS, 'post-upgrade')
      expect(toast.success).toHaveBeenCalledWith('Rollback task started')
    })

    it('deletes a leaf snapshot after confirmation', async () => {
      vi.stubGlobal('confirm', vi.fn(() => true))
      const w = await open()
      await openTab(w, 'Snapshots')
      const leaf = w.findAll('.snap-detail-node').find(n => n.find('.snap-detail-snapname').text() === 'post-upgrade')
      await leaf.findAll('button').find(b => b.text() === 'Delete').trigger('click')
      await flushPromises()
      expect(api.fn('pveVm.deleteSnapshot')).toHaveBeenCalledWith(...ARGS, 'post-upgrade')
      expect(toast.success).toHaveBeenCalledWith('Snapshot deleted')
    })
  })
})
