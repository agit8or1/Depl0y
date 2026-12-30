// ImportVM.vue: converting a disk on the node is a background job. The page asks for a file
// storage, polls the job, and hands the converted disk back to the import form.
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
import ImportVM from '@/views/ImportVM.vue'

const STORAGES = [
  { storage: 'local-lvm', type: 'lvmthin', content: 'images,rootdir' },
  { storage: 'isos', type: 'nfs', content: 'iso' },
  { storage: 'nas', type: 'nfs', content: 'images' },
  { storage: 'local', type: 'dir', content: 'iso,import' },
]
const job = (extra) => ({
  job_id: 'j1', status: 'converting', progress: 0, success: true, note: 'Converting...', error: null,
  target_volid: 'local:import/web.qcow2', ...extra,
})

let view, vm, convertDisk, getConversion, cancelConversion
beforeEach(async () => {
  vi.useFakeTimers()
  installBrowserStubs()
  apiMock.current.reset()
  Object.values(toast).forEach(f => f.mockClear())
  const { fn } = apiMock.current
  convertDisk = fn('vmImport.convertDisk').mockResolvedValue({ data: job() })
  getConversion = fn('vmImport.getConversion').mockResolvedValue({ data: job({ progress: 40 }) })
  cancelConversion = fn('vmImport.cancelConversion').mockResolvedValue({ data: {} })
  fn('pveNode.createVm').mockRejectedValue({ response: { data: { detail: 'unsupported format' } } })
  view = await mountView(ImportVM)
  vm = view.wrapper.vm
  vm.diskStorages = STORAGES
  Object.assign(vm.diskImport, {
    host_id: 1, node: 'pve1', target_storage: 'local-lvm', selected_volid: 'local:import/web.vmdk',
  })
  await vm.startDiskImport()
})
afterEach(() => { view?.wrapper.unmount(); view = null; vi.useRealTimers() })

const tick = async () => { await vi.advanceTimersByTimeAsync(2000); await flushPromises() }

describe('disk conversion', () => {
  it('offers only file storages and picks one that keeps the disk usable', () => {
    expect(vm.diskConvertSuggested).toBe(true)
    expect(vm.convertStorages.map(s => s.storage)).toEqual(['nas', 'local'])
    expect(vm.diskConvertStorage).toBe('local')
  })

  it('polls the job and selects the converted disk', async () => {
    await vm.startDiskConvert()
    expect(convertDisk).toHaveBeenCalledWith({
      proxmox_host_id: 1, node: 'pve1', source_volid: 'local:import/web.vmdk', target_storage: 'local', target_format: 'qcow2',
    })
    await tick()
    expect(getConversion).toHaveBeenCalledWith('j1')
    expect(vm.diskConvertTitle).toBe('Converting (40%)')
    getConversion.mockResolvedValue({ data: job({ status: 'completed', progress: 100 }) })
    await tick()
    expect(vm.diskConverting).toBe(false)
    expect(vm.diskConvertTitle).toBe('Conversion complete')
    expect(vm.diskImport.selected_volid).toBe('local:import/web.qcow2')
    const polls = getConversion.mock.calls.length
    await tick()
    expect(getConversion.mock.calls.length).toBe(polls)
  })

  it('keeps polling through a network error, and stops when the job is gone', async () => {
    await vm.startDiskConvert()
    getConversion.mockRejectedValue(new Error('network'))
    await tick()
    expect(vm.diskConverting).toBe(true)
    getConversion.mockRejectedValue({ response: { status: 404 } })
    await tick()
    expect(vm.diskConverting).toBe(false)
    expect(vm.diskConvertResult.note).toContain('restarted')
    expect(vm.diskImport.selected_volid).toBe('local:import/web.vmdk')
  })

  it('shows a refusal and validation messages', async () => {
    convertDisk.mockRejectedValue({ response: { data: { detail: 'Storage x holds block volumes' } } })
    await vm.startDiskConvert()
    expect(vm.diskConvertResult.note).toBe('Storage x holds block volumes')
    convertDisk.mockRejectedValue({ response: { data: { detail: [{ msg: 'bad name' }, { msg: 'bad node' }] } } })
    await vm.startDiskConvert()
    expect(vm.diskConvertResult.note).toBe('bad name; bad node')
    expect(vm.diskConvertTitle).toBe('Conversion failed')
    expect(vm.diskConverting).toBe(false)
  })

  it('can be cancelled, and stops polling when the page closes', async () => {
    await vm.startDiskConvert()
    await vm.cancelDiskConvert()
    expect(cancelConversion).toHaveBeenCalledWith('j1')
    view.wrapper.unmount(); view = null
    await tick()
    expect(getConversion).not.toHaveBeenCalled()
  })
})
