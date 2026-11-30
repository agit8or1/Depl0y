// QuickStatsBar.vue: the dashboard KPI grid.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

const dashboard = vi.hoisted(() => ({ getSummary: vi.fn(), getResources: vi.fn() }))
const proxmox = vi.hoisted(() => ({ listHosts: vi.fn() }))
const pveNode = vi.hoisted(() => ({ clusterResources: vi.fn() }))
vi.mock('@/services/api', () => ({ default: { dashboard, proxmox, pveNode } }))

import QuickStatsBar from '@/components/widgets/QuickStatsBar.vue'

const ok = (data) => Promise.resolve({ data })

function kpis (wrapper) {
  return Object.fromEntries(wrapper.findAll('.qs-kpi').map(k => [
    k.find('.qs-label').text(), k.find('.qs-value').text().replace(/\s+/g, ' ')
  ]))
}

let wrapper
beforeEach(() => {
  vi.useFakeTimers()
  for (const fn of [...Object.values(dashboard), ...Object.values(proxmox), ...Object.values(pveNode)]) fn.mockReset()
  dashboard.getSummary.mockImplementation(() => ok({ vm_count: 12, running_vms: 7, node_count: 3 }))
  dashboard.getResources.mockImplementation(() => ok({
    total_cpu_cores: 96, total_memory_gb: 1536, total_disk_gb: 0, used_memory_gb: 0, used_disk_gb: 800
  }))
  proxmox.listHosts.mockImplementation(() => ok([{ id: 1, is_active: true }, { id: 2, is_active: false }]))
  pveNode.clusterResources.mockImplementation(() => ok([{ type: 'lxc' }, { type: 'lxc' }, { type: 'qemu' }]))
})
afterEach(() => {
  wrapper?.unmount()
  vi.useRealTimers()
})

describe('QuickStatsBar', () => {
  it('shows skeletons, then the six KPIs', async () => {
    wrapper = mount(QuickStatsBar)
    expect(wrapper.findAll('.qs-skeleton')).toHaveLength(6)
    await flushPromises()
    expect(wrapper.find('.qs-loading').exists()).toBe(false)
    expect(kpis(wrapper)).toEqual({
      'Total VMs': '12',
      'Running VMs': '7',
      Containers: '2',
      'CPU Cores': '96',
      'Total RAM': '1.5 TB',
      'Storage Used': '800 GB'
    })
  })

  it('counts containers on active hosts only', async () => {
    wrapper = mount(QuickStatsBar)
    await flushPromises()
    expect(pveNode.clusterResources).toHaveBeenCalledTimes(1)
    expect(pveNode.clusterResources).toHaveBeenCalledWith(1)
  })

  it('still renders when an endpoint fails', async () => {
    dashboard.getResources.mockRejectedValue(new Error('down'))
    proxmox.listHosts.mockRejectedValue(new Error('down'))
    wrapper = mount(QuickStatsBar)
    await flushPromises()
    const values = kpis(wrapper)
    expect(values['Total VMs']).toBe('12')
    expect(values['CPU Cores']).toBe('0')
    expect(values.Containers).toBe('0')
  })

  it('refreshes every 30 seconds and stops when unmounted', async () => {
    wrapper = mount(QuickStatsBar)
    await flushPromises()
    expect(dashboard.getSummary).toHaveBeenCalledTimes(1)
    dashboard.getSummary.mockImplementation(() => ok({ vm_count: 13, running_vms: 8 }))
    await vi.advanceTimersByTimeAsync(30000)
    await flushPromises()
    expect(dashboard.getSummary).toHaveBeenCalledTimes(2)
    expect(kpis(wrapper)['Total VMs']).toBe('13')
    wrapper.unmount()
    wrapper = null
    await vi.advanceTimersByTimeAsync(60000)
    expect(dashboard.getSummary).toHaveBeenCalledTimes(2)
  })
})
