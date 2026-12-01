// taskOutcome: NodeDetail's package-upgrade poll uses it to tell success from
// failure. Proxmox (and depl0y's SSH apt jobs) report status 'stopped' for every
// finished task, so the result must come from exitstatus.
import { describe, it, expect } from 'vitest'
import { taskOutcome } from '@/utils/taskOutcome'

describe('taskOutcome', () => {
  it.each([
    [{ status: 'running' }, null],
    [{ status: 'queued' }, null],
    [{}, null],
    [null, null],
    [{ status: 'stopped', exitstatus: 'OK' }, 'OK'],
    [{ status: 'stopped', exitstatus: 'apt-get exited with code 100' }, 'apt-get exited with code 100'],
    [{ upid: 'depl0y-apt:abc', status: 'stopped', exitstatus: 'OK', log: ['depl0y-apt-exit:0'] }, 'OK'],
    [{ status: 'stopped' }, 'stopped'],
  ])('taskOutcome(%j) -> %j', (data, expected) => {
    expect(taskOutcome(data)).toBe(expected)
  })
})
