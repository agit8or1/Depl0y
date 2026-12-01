// Backup.vue (/backup): PBS server list, backup schedules (list, create,
// enable/disable, delete, run now) and the manual "Run Backup Now" form.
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
import Backup from '@/views/Backup.vue'

const SCHEDULES = [
  { id: 'backup-nightly', enabled: 1, schedule: '0 2 * * *', storage: 'backup-nfs', mode: 'snapshot', compress: 'zstd', 'keep-last': 7, mailnotification: 'failure' },
  { id: 'backup-db', enabled: 0, schedule: '0 4 * * *', vmid: '101,102', storage: 'backup-nfs', mode: 'stop' }
]

let api, view
beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] })
  installBrowserStubs()
  for (const fn of Object.values(toast)) fn.mockReset()
  api = apiMock.current
  api.reset()
  api.fixture('proxmox.listHosts', [{ id: 1, name: 'lab', hostname: 'pve.lab' }])
  api.fixture('pbs.list', [{ id: 3, name: 'pbs-main', hostname: 'pbs.lab' }])
  api.fixture('pveNode.listBackupSchedules', SCHEDULES)
  // /proxmox/:id/nodes returns ProxmoxNodeResponse records (node_name, not node).
  api.fixture('proxmox.listNodes', [{ id: 11, host_id: 1, node_name: 'pve1', status: 'online' }])
  api.fixture('pveNode.listStorage', [
    { storage: 'local-lvm', content: 'images,rootdir' },
    { storage: 'backup-nfs', content: 'backup,iso' }
  ])
  api.fixture('pveNode.nodeVms', [{ vmid: 101, name: 'web-1' }])
  api.fixture('pveNode.listContainers', [{ vmid: 200, name: 'dns' }])
  api.fixture('pveNode.runBackup', { upid: 'UPID:pve1:0001:vzdump:101:root@pam:' })
  api.fixture('pveNode.runBackupScheduleNow', { upid: 'UPID:pve1:0002:vzdump::root@pam:' })
})
afterEach(() => { view?.wrapper.unmount(); view = null; vi.clearAllTimers(); vi.useRealTimers(); vi.unstubAllGlobals() })

const open = async () => { view = await mountView(Backup, { location: '/backup' }); return view.wrapper }
const btn = (el, label) => el.findAll('button').find(b => b.text() === label)
const openTab = async (w, label) => { await btn(w.find('.tabs'), label).trigger('click'); await flushPromises() }
async function chooseHost (w) {
  await w.find('.card-body select').setValue(1)
  await flushPromises()
}

describe('Backup', () => {
  it('loads hosts and PBS servers on open', async () => {
    const w = await open()
    expect(api.fn('proxmox.listHosts')).toHaveBeenCalled()
    expect(api.fn('pbs.list')).toHaveBeenCalled()
    expect(w.find('.card-body select').findAll('option').map(o => o.text())).toEqual(['— Select a host —', 'lab (pve.lab)'])
    expect(w.find('.pbs-card').text()).toContain('pbs-main')
  })

  it('asks for a host before showing schedules', async () => {
    const w = await open()
    await openTab(w, 'Schedules')
    expect(w.text()).toContain('Select a Proxmox host above to manage backup schedules.')
    expect(api.fn('pveNode.listBackupSchedules')).not.toHaveBeenCalled()
  })

  it('loads schedules, nodes and backup-capable storages for the chosen host', async () => {
    const w = await open()
    await chooseHost(w)
    expect(api.fn('pveNode.listBackupSchedules')).toHaveBeenCalledWith(1)
    expect(api.fn('proxmox.listNodes')).toHaveBeenCalledWith(1)
    expect(api.fn('pveNode.listStorage')).toHaveBeenCalledWith(1, 'pve1')

    await openTab(w, 'Schedules')
    const rows = w.findAll('tbody tr')
    expect(rows).toHaveLength(2)
    expect(rows[0].text()).toContain('All VMs')
    expect(rows[0].text()).toContain('backup-nfs')
    expect(btn(rows[0], 'Enabled')).toBeTruthy()
    expect(btn(rows[1], 'Disabled')).toBeTruthy()
  })

  it('creates a schedule for selected VMs with retention', async () => {
    const w = await open()
    await chooseHost(w)
    await openTab(w, 'Schedules')
    await btn(w, '+ Add Schedule').trigger('click')
    await flushPromises()
    const form = w.find('form.modal-body')
    await form.find('input[type="radio"][value="include"]').setValue(true)
    const vmBoxes = form.findAll('.vm-selector-item input[type="checkbox"]')
    expect(vmBoxes).toHaveLength(2) // the VM and the container on pve1
    await vmBoxes[0].setValue(true)
    const storage = form.findAll('select').find(s => s.text().includes('— Select storage —'))
    expect(storage.findAll('option').map(o => o.text())).toEqual(['— Select storage —', 'backup-nfs'])
    await storage.setValue('backup-nfs')
    await form.find('input[placeholder="e.g. 3 (0=unlimited)"]').setValue(3)
    await form.trigger('submit')
    await flushPromises()
    expect(api.fn('pveNode.createBackupSchedule')).toHaveBeenCalledWith(1, {
      storage: 'backup-nfs',
      schedule: '0 2 * * *',
      mode: 'snapshot',
      compress: 'zstd',
      vmid: '101',
      'keep-last': 3,
      mailnotification: 'never',
      enabled: 1
    })
    expect(toast.success).toHaveBeenCalledWith('Schedule created')
    expect(w.find('form.modal-body').exists()).toBe(false)
  })

  it('toggles a schedule on and off', async () => {
    const w = await open()
    await chooseHost(w)
    await openTab(w, 'Schedules')
    await btn(w.findAll('tbody tr')[0], 'Enabled').trigger('click')
    await flushPromises()
    expect(api.fn('pveNode.updateBackupSchedule')).toHaveBeenCalledWith(1, 'backup-nightly', { enabled: 0 })
    expect(toast.success).toHaveBeenCalledWith('Schedule disabled')
    expect(btn(w.findAll('tbody tr')[0], 'Disabled')).toBeTruthy()
  })

  it('deletes a schedule only when confirmed', async () => {
    const confirm = vi.fn(() => false)
    vi.stubGlobal('confirm', confirm)
    const w = await open()
    await chooseHost(w)
    await openTab(w, 'Schedules')
    await btn(w.findAll('tbody tr')[1], 'Delete').trigger('click')
    expect(confirm).toHaveBeenCalledWith('Delete backup schedule "backup-db"?')
    expect(api.fn('pveNode.deleteBackupSchedule')).not.toHaveBeenCalled()
    confirm.mockReturnValue(true)
    await btn(w.findAll('tbody tr')[1], 'Delete').trigger('click')
    await flushPromises()
    expect(api.fn('pveNode.deleteBackupSchedule')).toHaveBeenCalledWith(1, 'backup-db')
  })

  it('runs a schedule now on the only node', async () => {
    const w = await open()
    await chooseHost(w)
    await openTab(w, 'Schedules')
    await btn(w.findAll('tbody tr')[0], 'Run Now').trigger('click')
    const modal = w.findAll('.modal-content').find(m => m.text().includes('Run Backup Now'))
    expect(modal.find('select').element.value).toBe('pve1')
    await btn(modal, 'Run Now').trigger('click')
    await flushPromises()
    expect(api.fn('pveNode.runBackupScheduleNow')).toHaveBeenCalledWith(1, 'backup-nightly', { node: 'pve1' })
  })

  it('starts a manual backup of one VM and follows the task', async () => {
    api.fixture('pveNode.taskStatus', { status: 'stopped', exitstatus: 'OK' })
    api.fixture('pveNode.taskLog', { lines: ['INFO: starting new backup job', 'INFO: Finished Backup of VM 101'] })
    const w = await open()
    await chooseHost(w)
    await openTab(w, 'Run Backup Now')
    const form = w.find('.backup-form')
    const start = btn(form, 'Start Backup')
    expect(start.element.disabled).toBe(true)
    const [nodeSel, vmSel, storageSel] = form.findAll('select')
    await nodeSel.setValue('pve1')
    await flushPromises()
    expect(api.fn('pveNode.nodeVms')).toHaveBeenCalledWith(1, 'pve1')
    expect(vmSel.findAll('option').map(o => o.text())).toEqual(['— Select VM —', '101 — web-1 (vm)', '200 — dns (ct)'])
    await vmSel.setValue(101)
    await storageSel.setValue('backup-nfs')
    expect(start.element.disabled).toBe(false)
    await start.trigger('click')
    await flushPromises()
    expect(api.fn('pveNode.runBackup')).toHaveBeenCalledWith(1, 'pve1', { vmid: 101, storage: 'backup-nfs', mode: 'snapshot', compress: 'zstd' })
    expect(toast.success).toHaveBeenCalledWith('Backup started')
    expect(w.find('.task-upid code').text()).toBe('UPID:pve1:0001:vzdump:101:root@pam:')

    await vi.advanceTimersByTimeAsync(3000)
    await flushPromises()
    expect(api.fn('pveNode.taskStatus')).toHaveBeenCalledWith(1, 'pve1', encodeURIComponent('UPID:pve1:0001:vzdump:101:root@pam:'))
    expect(w.find('.task-exit').text()).toContain('OK')
    expect(w.find('.task-log pre').text()).toBe('INFO: starting new backup job\nINFO: Finished Backup of VM 101')
  })
})
