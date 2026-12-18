// IDracManagement.vue, Edit BMC form: the "Also read hardware data over SSH" box shows
// the stored setting and saves what it shows. It used to send idrac_use_ssh: true on
// every save, so editing a node's BMC address switched SSH polling back on for an
// address that serves no OS shell (each poll then waited for an SSH timeout).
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

const node = (id, useSsh) => ({
  id, name: `node${id}`, node_name: `node${id}`, host_id: 1, hostname: `node${id}.example.net`,
  idrac_hostname: `192.0.2.${10 + id}`, idrac_port: 443, idrac_username: 'root', idrac_type: 'idrac',
  idrac_use_ssh: useSsh,
})

let view
beforeEach(() => {
  installBrowserStubs()
  const api = apiMock.current
  api.reset()
  api.fixture('pbs.list', [])
  api.fixture('idrac.listStandalone', [])
  api.fixture('idrac.listNodes', [node(3, false), node(4, true)])
  api.fixture('idrac.getStatus', {})
  api.fixture('proxmox.updateNodeIdrac', { ok: true })
})
afterEach(() => { view?.wrapper.unmount(); view = null })

const open = async () => {
  view = await mountView(IDracManagement)
  await flushPromises()
  return view.wrapper.vm
}

const nodeById = (vm, id) => vm.allServers.find(s => s._stype === 'pve_node' && s.id === id)

const savedPayload = () => {
  const calls = apiMock.current.fn('proxmox.updateNodeIdrac').mock.calls
  expect(calls).toHaveLength(1)
  return calls[0]
}

describe('Edit BMC form: SSH polling setting', () => {
  it('keeps SSH off when editing a node that has it off', async () => {
    const vm = await open()
    const srv = nodeById(vm, 3)
    vm.openConfigBMC(srv)
    expect(vm.bmcForm.idrac_use_ssh).toBe(false)
    vm.bmcForm.idrac_hostname = '192.0.2.99'   // e.g. the BMC moved to a new address
    await vm.saveBMC()
    const [id, payload] = savedPayload()
    expect(id).toBe(3)
    expect(payload.idrac_use_ssh).toBe(false)
    expect(payload.idrac_hostname).toBe('192.0.2.99')
  })

  it('shows and keeps SSH on where it is on, and can switch it off', async () => {
    const vm = await open()
    const srv = nodeById(vm, 4)
    vm.openConfigBMC(srv)
    expect(vm.bmcForm.idrac_use_ssh).toBe(true)
    vm.bmcForm.idrac_use_ssh = false
    await vm.saveBMC()
    expect(savedPayload()[1].idrac_use_ssh).toBe(false)
  })

  it('renders the checkbox in the form', async () => {
    const vm = await open()
    vm.openConfigBMC(nodeById(vm, 3))
    await flushPromises()
    const box = view.wrapper.find('input[type="checkbox"]')
    expect(box.exists()).toBe(true)
    expect(view.wrapper.text()).toContain('Also read hardware data over SSH')
  })
})
