// LinuxVMManagement.vue: the remove-agent and remediation confirmation
// dialogs, the action allow-list in the form, and action results.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() }))
vi.mock('vue-toastification', () => ({ useToast: () => toast }))

const vmAgent = vi.hoisted(() => ({
  list: vi.fn(), getScans: vi.fn(), listActions: vi.fn(), listEnrollments: vi.fn(), delete: vi.fn(),
  setRemediation: vi.fn(), queueAction: vi.fn(), cancelAction: vi.fn(), getInstallCommand: vi.fn(),
  createEnrollment: vi.fn(), revokeEnrollment: vi.fn()
}))
const vms = vi.hoisted(() => ({ listManaged: vi.fn() }))
vi.mock('@/services/api', () => ({ default: { vmAgent, vms } }))

import LinuxVMManagement from '@/views/LinuxVMManagement.vue'

const AGENTS = [
  { id: 1, vm_id: 40, hostname: 'web-1', os_info: 'Ubuntu 24.04', agent_version: '1.2.0', enabled: true,
    last_seen: null, registered_at: '2026-11-01T00:00:00', scan_count: 3, remediation_enabled: false, last_poll_at: null },
  { id: 2, vm_id: 41, hostname: 'old-1', os_info: 'Debian 12', agent_version: '1.1.0', enabled: true,
    last_seen: null, registered_at: '2026-11-01T00:00:00', scan_count: 1, remediation_enabled: false, last_poll_at: null }
]
const ok = (data) => Promise.resolve({ data })

beforeEach(() => {
  for (const fn of [...Object.values(vmAgent), ...Object.values(vms), ...Object.values(toast)]) fn.mockReset()
  vmAgent.list.mockImplementation(() => ok(structuredClone(AGENTS)))
  vmAgent.getScans.mockImplementation(() => ok([]))
  vmAgent.listActions.mockImplementation(() => ok([]))
  vmAgent.listEnrollments.mockImplementation(() => ok([]))
  vms.listManaged.mockImplementation(() => ok([]))
})

async function mountPage () {
  const wrapper = mount(LinuxVMManagement)
  await flushPromises()
  return wrapper
}

async function expand (wrapper, index = 0) {
  await wrapper.findAll('.agent-row')[index].trigger('click')
  await flushPromises()
}

const confirmDialog = (wrapper) => wrapper.find('.confirm-modal')

describe('agents table', () => {
  it('lists agents with their remediation state', async () => {
    const wrapper = await mountPage()
    const rows = wrapper.findAll('.agent-row')
    expect(rows).toHaveLength(2)
    expect(rows[0].text()).toContain('web-1')
    expect(rows[0].text()).toContain('Off')
  })
})

describe('remove-agent confirmation', () => {
  it('Cancel closes the dialog without deleting', async () => {
    const wrapper = await mountPage()
    await wrapper.findAll('.agent-row')[0].find('.btn-danger').trigger('click')
    const modal = wrapper.findAll('.modal').at(-1)
    expect(modal.text()).toContain('Remove agent registration for web-1?')
    await modal.find('.btn-outline').trigger('click')
    expect(wrapper.find('.modal').exists()).toBe(false)
    expect(vmAgent.delete).not.toHaveBeenCalled()
  })

  it('Remove deletes the agent and drops the row', async () => {
    vmAgent.delete.mockImplementation(() => ok({ deleted: 1 }))
    const wrapper = await mountPage()
    await wrapper.findAll('.agent-row')[0].find('.btn-danger').trigger('click')
    await wrapper.findAll('.modal').at(-1).find('.modal-footer .btn-danger').trigger('click')
    await flushPromises()
    expect(vmAgent.delete).toHaveBeenCalledWith(1)
    expect(wrapper.findAll('.agent-row')).toHaveLength(1)
    expect(toast.success).toHaveBeenCalledWith('Agent removed')
  })
})

describe('remediation', () => {
  it('is off by default and enabling it needs confirmation', async () => {
    vmAgent.setRemediation.mockImplementation(() => ok({}))
    const wrapper = await mountPage()
    await expand(wrapper)
    expect(wrapper.find('.remediation-form').exists()).toBe(false)
    await wrapper.find('.remediation-toggle').trigger('click')
    expect(confirmDialog(wrapper).text()).toContain('Enable remediation')
    expect(vmAgent.setRemediation).not.toHaveBeenCalled()

    await confirmDialog(wrapper).find('.confirm-ok').trigger('click')
    await flushPromises()
    expect(vmAgent.setRemediation).toHaveBeenCalledWith(1, true)
    expect(confirmDialog(wrapper).exists()).toBe(false)
    expect(wrapper.find('.remediation-form').exists()).toBe(true)
  })

  it('cancelling the confirmation changes nothing', async () => {
    const wrapper = await mountPage()
    await expand(wrapper)
    await wrapper.find('.remediation-toggle').trigger('click')
    await confirmDialog(wrapper).find('.confirm-cancel').trigger('click')
    expect(confirmDialog(wrapper).exists()).toBe(false)
    expect(vmAgent.setRemediation).not.toHaveBeenCalled()
  })

  it('tells the admin to reinstall agents that predate remediation', async () => {
    const wrapper = await mountPage()
    await expand(wrapper, 1)
    expect(wrapper.find('.remediation-note').text()).toContain('1.1.0')
    await expand(wrapper, 0)
    expect(wrapper.find('.remediation-note').exists()).toBe(false)
  })

  async function enabledPage () {
    vmAgent.list.mockImplementation(() => ok(AGENTS.map(a => ({ ...a, remediation_enabled: true }))))
    const wrapper = await mountPage()
    await expand(wrapper)
    return wrapper
  }

  it('offers only the allow-listed actions', async () => {
    const wrapper = await enabledPage()
    const values = wrapper.findAll('.action-kind option').map(o => o.element.value)
    expect(values).toEqual(['apply_security_updates', 'apply_all_updates', 'reboot_if_required', 'restart_service'])
  })

  it('queues an action only after confirmation', async () => {
    vmAgent.queueAction.mockImplementation(() => ok({}))
    const wrapper = await enabledPage()
    await wrapper.find('.action-kind').setValue('apply_all_updates')
    await wrapper.find('.queue-action').trigger('click')
    expect(confirmDialog(wrapper).find('.confirm-message').text()).toBe('Apply all updates on web-1?')
    expect(vmAgent.queueAction).not.toHaveBeenCalled()
    await confirmDialog(wrapper).find('.confirm-ok').trigger('click')
    await flushPromises()
    expect(vmAgent.queueAction).toHaveBeenCalledWith(1, 'apply_all_updates')
    expect(vmAgent.listActions).toHaveBeenCalledTimes(2)
  })

  it('builds restart_service:<name> from a valid service name', async () => {
    vmAgent.queueAction.mockImplementation(() => ok({}))
    const wrapper = await enabledPage()
    await wrapper.find('.action-kind').setValue('restart_service')
    await wrapper.find('.service-name').setValue('nginx.service')
    await wrapper.find('.queue-action').trigger('click')
    await confirmDialog(wrapper).find('.confirm-ok').trigger('click')
    await flushPromises()
    expect(vmAgent.queueAction).toHaveBeenCalledWith(1, 'restart_service:nginx.service')
  })

  it.each(['nginx; reboot', '$(id)', '-H host', '../etc', 'sshd.socket', 'a b'])(
    'refuses the service name %j before anything is sent', async (name) => {
      const wrapper = await enabledPage()
      await wrapper.find('.action-kind').setValue('restart_service')
      await wrapper.find('.service-name').setValue(name)
      expect(wrapper.find('.queue-action').element.disabled).toBe(true)
      expect(wrapper.find('.action-error').exists()).toBe(true)
      await wrapper.find('.queue-action').trigger('click')
      expect(confirmDialog(wrapper).exists()).toBe(false)
      expect(vmAgent.queueAction).not.toHaveBeenCalled()
    })

  it('shows the server refusal and keeps the dialog open', async () => {
    vmAgent.queueAction.mockRejectedValue({ response: { data: { detail: 'Remediation is not enabled for this agent' } } })
    const wrapper = await enabledPage()
    await wrapper.find('.queue-action').trigger('click')
    await confirmDialog(wrapper).find('.confirm-ok').trigger('click')
    await flushPromises()
    expect(toast.error).toHaveBeenCalledWith('Remediation is not enabled for this agent')
    expect(confirmDialog(wrapper).exists()).toBe(true)
  })

  it('shows action results and lets queued actions be cancelled', async () => {
    vmAgent.listActions.mockImplementation(() => ok([
      { id: 8, agent_id: 1, action: 'restart_service:nginx', status: 'failed', created_by_username: 'admin',
        created_at: '2026-11-30T10:00:00', expires_at: '2026-12-01T10:00:00', dispatched_at: '2026-11-30T10:04:00',
        completed_at: '2026-11-30T10:04:05', exit_code: 1, output: 'Job for nginx.service failed' },
      { id: 9, agent_id: 1, action: 'apply_security_updates', status: 'queued', created_by_username: 'admin',
        created_at: '2026-11-30T11:00:00', expires_at: '2026-12-01T11:00:00', dispatched_at: null,
        completed_at: null, exit_code: null, output: null }
    ]))
    vmAgent.cancelAction.mockImplementation(() => ok({}))
    const wrapper = await enabledPage()
    const rows = wrapper.findAll('.action-row')
    expect(rows).toHaveLength(2)
    expect(rows[0].text()).toContain('Restart service nginx')
    expect(rows[0].text()).toContain('failed')
    expect(rows[0].text()).toContain('exit 1')
    expect(rows[0].find('.action-output').text()).toBe('Job for nginx.service failed')
    expect(rows[0].find('.cancel-action').exists()).toBe(false)
    await rows[1].find('.cancel-action').trigger('click')
    await flushPromises()
    expect(vmAgent.cancelAction).toHaveBeenCalledWith(1, 9)
  })
})
