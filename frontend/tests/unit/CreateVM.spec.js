// CreateVM.vue: step validation, datacenter/node/storage/bridge selection,
// and the payload sent to POST /vms.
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
import CreateVM from '@/views/CreateVM.vue'

const HOSTS = [
  { id: 1, name: 'lab', hostname: 'pve.lab', port: 8006, is_active: true },
  { id: 2, name: 'retired', hostname: 'old.lab', port: 8006, is_active: false }
]
const NODES = [
  { id: 11, node_name: 'pve1', status: 'online', cpu_cores: 16, memory_total: 64 * 1024 ** 3, memory_free: 32 * 1024 ** 3 },
  { id: 12, node_name: 'pve2', status: 'offline', cpu_cores: 16, memory_total: 64 * 1024 ** 3 }
]
const STORAGE = { storage: [
  { storage: 'iso-store', enabled: true, active: true, content: 'iso,vztmpl', total: 100, available: 50 },
  { storage: 'local-lvm', enabled: true, active: true, content: 'images,rootdir', total: 100, available: 50 }
] }
const NETWORK = { network: [{ iface: 'eth0', type: 'eth', active: true }, { iface: 'vmbr0', type: 'bridge', active: true }] }

let api, view
beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] })
  installBrowserStubs()
  for (const fn of Object.values(toast)) fn.mockReset()
  api = apiMock.current
  api.reset()
  api.fixture('proxmox.listHosts', HOSTS)
  api.fixture('proxmox.listNodes', NODES)
  api.fixture('proxmox.getNodeStorage', STORAGE)
  api.fixture('proxmox.getNodeNetwork', NETWORK)
  api.fixture('isos.list', [{ id: 5, name: 'ubuntu-24.04', version: '24.04' }])
  api.fixture('cloudImages.list', [{ id: 7, name: 'debian-12-generic', version: '12' }])
  api.fixture('vms.create', { id: 42 })
  api.fixture('vms.getProgress', { status: 'creating', status_message: 'Cloning 40%' })
})
afterEach(() => { view?.wrapper.unmount(); view = null; vi.clearAllTimers(); vi.useRealTimers() })

// Attached to the document: since jsdom 31, getComputedStyle of a detached element is
// empty (as in browsers), so isVisible() could not see v-show's display:none.
const open = async () => { view = await mountView(CreateVM, { location: '/vms/create', attachTo: document.body }); return view.wrapper }
const next = async (w) => { await w.findAll('.tab-nav-footer button').find(b => b.text().startsWith('Next')).trigger('click'); await flushPromises() }
const step = (w) => w.find('.tab-position').text()
const toastErrors = () => toast.error.mock.calls.map(c => c[0])

async function fillGeneral (w, { name = 'web-01', hostname = 'web-01', os = 'ubuntu' } = {}) {
  await w.findAll('.datacenter-card')[0].trigger('click')
  await flushPromises()
  await w.findAll('.node-card')[0].trigger('click')
  await flushPromises()
  await w.find('input[placeholder="my-vm"]').setValue(name)
  await w.findAll('input[placeholder="my-vm"]')[1].setValue(hostname)
  await w.find('select[required]').setValue(os)
}

describe('CreateVM', () => {
  it('offers only active datacenters and loads ISOs and cloud images', async () => {
    const w = await open()
    expect(w.findAll('.datacenter-card').map(c => c.find('h5').text())).toEqual(['lab'])
    expect(api.fn('isos.list')).toHaveBeenCalled()
    expect(api.fn('cloudImages.list')).toHaveBeenCalled()
    expect(step(w)).toBe('Step 1 of 6')
  })

  it('blocks Next on an empty General step and says why', async () => {
    const w = await open()
    await w.find('input[placeholder="my-vm"]').setValue('')
    await next(w)
    expect(step(w)).toBe('Step 1 of 6')
    expect(toastErrors()).toEqual([
      'Please select a Proxmox datacenter',
      'Please select a node',
      'VM Name: This field is required',
      'Hostname: This field is required',
      'Operating system must be selected'
    ])
    expect(w.text()).toContain('Please select a Proxmox datacenter')
    expect(w.find('.step-item.step-active .step-label').text()).toBe('General')
  })

  it('validates the VM name on blur', async () => {
    const w = await open()
    const name = w.find('input[placeholder="my-vm"]')
    await name.setValue('bad name')
    await name.trigger('blur')
    expect(w.find('.form-error-text').text()).toBe('Name cannot contain spaces')
    await name.setValue('good-name')
    await name.trigger('blur')
    expect(w.find('.form-error-text').exists()).toBe(false)
  })

  it('loads nodes for the chosen datacenter, refuses offline nodes and preselects storage and bridge', async () => {
    const w = await open()
    await w.findAll('.datacenter-card')[0].trigger('click')
    await flushPromises()
    expect(api.fn('proxmox.listNodes')).toHaveBeenCalledWith(1)
    const cards = w.findAll('.node-card')
    expect(cards.map(c => c.find('h6').text())).toEqual(['pve1', 'pve2'])
    expect(cards[1].classes()).toContain('disabled')

    await cards[1].trigger('click')
    await flushPromises()
    expect(toast.warning).toHaveBeenCalledWith('Cannot select pve2 — it is offline')
    expect(api.fn('proxmox.getNodeStorage')).not.toHaveBeenCalled()

    await cards[0].trigger('click')
    await flushPromises()
    expect(w.findAll('.node-card')[0].classes()).toContain('selected')
    expect(api.fn('proxmox.getNodeStorage')).toHaveBeenCalledWith(11)
    expect(api.fn('proxmox.getNodeNetwork')).toHaveBeenCalledWith(11)
  })

  it('walks the steps and sends the full payload', async () => {
    const w = await open()
    await fillGeneral(w)
    await next(w)
    expect(step(w)).toBe('Step 2 of 6')
    await next(w) // hardware defaults: 1 socket, 2 cores, 2048 MB
    await next(w) // storage: local-lvm preselected, 20 GB
    await next(w) // network: vmbr0 preselected
    expect(step(w)).toBe('Step 5 of 6')
    await w.find('input[type="password"]').setValue('s3cretpass')
    await next(w)
    expect(step(w)).toBe('Step 6 of 6')

    await w.find('form').trigger('submit')
    await flushPromises()
    expect(api.fn('vms.create')).toHaveBeenCalledTimes(1)
    expect(api.fn('vms.create').mock.calls[0][0]).toEqual(expect.objectContaining({
      name: 'web-01',
      hostname: 'web-01',
      proxmox_host_id: 1,
      node_id: 11,
      os_type: 'ubuntu',
      iso_id: null,
      cloud_image_id: null,
      cpu_sockets: 1,
      cpu_cores: 2,
      memory: 2048,
      disk_size: 20,
      storage: 'local-lvm',
      iso_storage: 'iso-store',
      network_bridge: 'vmbr0',
      username: 'administrator',
      password: 's3cretpass',
      ip_address: null,
      gateway: null,
      netmask: null,
      dns_servers: null
    }))
    expect(toast.success).toHaveBeenCalledWith('VM creation started!')
    expect(w.find('.progress-modal').isVisible()).toBe(true)
    expect(w.find('.progress-vm-name').text()).toBe('web-01')

    await vi.advanceTimersByTimeAsync(1000)
    expect(api.fn('vms.getProgress')).toHaveBeenCalledWith(42)
    expect(w.find('.current-step').text()).toBe('Cloning 40%')
  })

  it('sends the static IP settings and the chosen cloud image', async () => {
    const w = await open()
    await fillGeneral(w)
    await w.find('input[type="radio"][value="cloud_image"]').setValue(true)
    const imageSelect = w.findAll('select').find(s => s.text().includes('Select Cloud Image'))
    await imageSelect.setValue(7)
    await w.find('input[type="password"]').setValue('s3cretpass')
    const dhcp = w.findAll('input[type="checkbox"]').find(c => c.element.parentElement.textContent.includes('Use DHCP'))
    await dhcp.setValue(false)
    await w.find('input[placeholder="192.168.1.100"]').setValue('10.0.0.5')
    await w.find('input[placeholder="192.168.1.1"]').setValue('10.0.0.1')

    await w.find('form').trigger('submit')
    await flushPromises()
    const payload = api.fn('vms.create').mock.calls[0][0]
    expect(payload).toEqual(expect.objectContaining({
      cloud_image_id: 7, iso_id: null, ip_address: '10.0.0.5', gateway: '10.0.0.1', netmask: '24', dns_servers: '8.8.8.8,8.8.4.4'
    }))
  })

  it('sends the search domain and the first-boot upgrade choice', async () => {
    let w = await open()
    await fillGeneral(w)
    await w.find('input[type="password"]').setValue('s3cretpass')
    await w.find('form').trigger('submit')
    await flushPromises()
    // Defaults match what the backend did before these fields were wired: upgrade, no domain.
    expect(api.fn('vms.create').mock.calls[0][0]).toEqual(expect.objectContaining({
      searchdomain: null, upgrade_packages: true
    }))
    view.wrapper.unmount()

    api.fn('vms.create').mockClear()
    w = await open()
    await fillGeneral(w)
    await w.find('input[type="password"]').setValue('s3cretpass')
    const dhcp = w.findAll('input[type="checkbox"]').find(c => c.element.parentElement.textContent.includes('Use DHCP'))
    await dhcp.setValue(false)
    await w.find('input[placeholder="192.168.1.100"]').setValue('10.0.0.5')
    await w.find('input[placeholder="192.168.1.1"]').setValue('10.0.0.1')
    await w.find('input[placeholder="example.com"]').setValue('  lab.example.com ')
    const upgrade = w.findAll('input[type="checkbox"]').find(c => c.element.parentElement.textContent.includes('Upgrade packages on first boot'))
    await upgrade.setValue(false)
    await w.find('form').trigger('submit')
    await flushPromises()
    expect(api.fn('vms.create').mock.calls[0][0]).toEqual(expect.objectContaining({
      searchdomain: 'lab.example.com', upgrade_packages: false
    }))
  })

  it('warns when an x86-64-v3 cloud image meets a lower CPU type', async () => {
    api.fixture('cloudImages.list', [{ id: 9, name: 'Rocky Linux 10', filename: 'Rocky-10-GenericCloud-Base.latest.x86_64.qcow2', os_type: 'rocky', version: '10' }])
    const w = await open()
    await w.find('input[type="radio"][value="cloud_image"]').setValue(true)
    const imageSelect = w.findAll('select').find(s => s.text().includes('Select Cloud Image'))
    await imageSelect.setValue(9)
    expect(w.find('.cpu-baseline-warning').exists()).toBe(true)   // default x86-64-v2-AES
    const cpu = w.findAll('select').find(s => s.html().includes('value="x86-64-v3"'))
    await cpu.setValue('host')
    expect(w.find('.cpu-baseline-warning').exists()).toBe(false)
  })

  it('does not submit with a short password and marks the step', async () => {
    const w = await open()
    await fillGeneral(w)
    await w.find('input[type="password"]').setValue('short')
    await w.find('form').trigger('submit')
    await flushPromises()
    expect(api.fn('vms.create')).not.toHaveBeenCalled()
    expect(toastErrors()).toEqual(['Password: Password must be at least 8 characters'])
    const cloudInit = w.findAll('.step-item').find(s => s.find('.step-label').text() === 'Cloud-Init')
    expect(cloudInit.classes()).toContain('step-error')
  })

  it('shows field errors returned by the server', async () => {
    api.fixture('vms.create', () => Object.assign(new Error('422'), {
      response: { data: { detail: [{ loc: ['body', 'name'], msg: 'name already exists' }] } }
    }))
    const w = await open()
    await fillGeneral(w)
    await w.find('input[type="password"]').setValue('s3cretpass')
    await w.find('form').trigger('submit')
    await flushPromises()
    expect(toastErrors()).toEqual(['name: name already exists'])
    expect(w.find('.progress-modal').isVisible()).toBe(false)
  })
})
