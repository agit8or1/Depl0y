import { describe, it, expect } from 'vitest'
import { requiredX86Level, cpuTypeMeetsLevel, cpuBaselineWarning } from '@/utils/cpuBaseline'

// Same cases as backend/tests/test_cloud_image_catalogue.py.
describe('cpuBaseline', () => {
  it('knows which images need x86-64-v3', () => {
    expect(requiredX86Level({ name: 'Rocky Linux 10', filename: 'Rocky-10-GenericCloud-Base.latest.x86_64.qcow2', os_type: 'rocky' })).toBe(3)
    expect(requiredX86Level({ name: 'CentOS Stream 10', filename: 'CentOS-Stream-GenericCloud-10.qcow2', os_type: 'centos' })).toBe(3)
    expect(requiredX86Level({ name: 'AlmaLinux 10 (x86-64-v2)', filename: 'AlmaLinux-10-GenericCloud-latest.x86_64_v2.qcow2', os_type: 'alma' })).toBe(0)
    expect(requiredX86Level({ name: 'AlmaLinux 8.10', filename: 'alma8.qcow2', os_type: 'alma' })).toBe(0)
    expect(requiredX86Level({ name: 'Rocky Linux 9', filename: 'Rocky-9.qcow2', os_type: 'rocky' })).toBe(0)
    expect(requiredX86Level({ name: 'Debian 13 (Trixie)', filename: 'debian-13-generic-amd64.qcow2', os_type: 'debian' })).toBe(0)
    expect(requiredX86Level(undefined)).toBe(0)
  })

  it('checks CPU types against the level', () => {
    for (const ok of ['host', 'max', 'x86-64-v3', 'x86-64-v4', 'Haswell', 'EPYC-Rome', undefined]) expect(cpuTypeMeetsLevel(ok, 3)).toBe(true)
    for (const bad of ['x86-64-v2-AES', 'x86-64-v2', 'kvm64', 'qemu64', 'SandyBridge', 'IvyBridge']) expect(cpuTypeMeetsLevel(bad, 3)).toBe(false)
  })

  it('warns only for a v3 image on a lower CPU type', () => {
    const rocky10 = { name: 'Rocky Linux 10', filename: 'Rocky-10.qcow2', os_type: 'rocky' }
    expect(cpuBaselineWarning(rocky10, 'x86-64-v2-AES')).toMatch(/x86-64-v3/)
    expect(cpuBaselineWarning(rocky10, 'host')).toBe('')
    expect(cpuBaselineWarning({ name: 'Debian 13', filename: 'd.qcow2', os_type: 'debian' }, 'kvm64')).toBe('')
  })
})
