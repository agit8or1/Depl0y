// Utilities in src/utils: form validation, Proxmox parsing/formatting,
// OS detection, tag colours, clipboard.
import { describe, it, expect, vi, afterEach } from 'vitest'
import { rules, validate, validateAll } from '@/utils/formValidation'
import { parseProxmoxDisk, parseProxmoxNIC, formatBytes, formatUptime, formatTaskType, cpuPercent } from '@/utils/proxmox'
import { detectOs, parseTemplateVersion, templateDisplayName, formatTemplateSize } from '@/utils/osIcons'
import { tagColor, tagTextColor } from '@/utils/tagColors'
import { copyToClipboard } from '@/utils/clipboard'

describe('formValidation', () => {
  it.each([
    ['web-01', true], ['db.prod', true], ['a', true],
    ['', 'Required'], ['has space', 'Name cannot contain spaces'], ['-lead', expect.stringContaining('must start')],
    ['trail.', expect.stringContaining('must start')], ['x'.repeat(64), 'Maximum 63 characters']
  ])('vmName(%j)', (value, expected) => {
    expect(rules.vmName(value)).toEqual(expected)
  })

  it('hostname rejects dots that vmName allows', () => {
    expect(rules.vmName('a.b')).toBe(true)
    expect(rules.hostname('a.b')).toMatch(/hyphens/)
  })

  it.each([
    ['', true], ['99', 'VM ID must be at least 100'], ['100', true], ['abc', 'Must be a number'],
    ['1000000000', 'VM ID is too large (max 999999999)']
  ])('vmId(%j)', (value, expected) => {
    expect(rules.vmId(value)).toBe(expected)
  })

  it('checks IPv4 addresses and CIDRs', () => {
    expect(rules.ipAddress('192.168.1.10')).toBe(true)
    expect(rules.ipAddress('192.168.1.256')).toBe('Each octet must be 0–255')
    expect(rules.ipAddress('10.0.0')).toBe('Invalid IPv4 address')
    expect(rules.cidr('10.0.0.0/24')).toBe(true)
    expect(rules.cidr('10.0.0.0/33')).toBe('Prefix must be 0–32')
    expect(rules.ipOrCidr('10.0.0.1')).toBe(true)
    expect(rules.ipOrCidr('10.0.0.1/40')).toBe('Prefix must be 0–32')
  })

  it('checks MACs, ports, e-mail, tokens and URLs', () => {
    expect(rules.macAddress('AA:bb:CC:dd:EE:ff')).toBe(true)
    expect(rules.macAddress('AA:BB:CC:DD:EE')).toMatch(/Invalid MAC/)
    expect(rules.port('0')).toBe('Port must be 1–65535')
    expect(rules.port('65535')).toBe(true)
    expect(rules.portRequired('')).toBe('This field is required')
    expect(rules.email('a@b.co')).toBe(true)
    expect(rules.email('a@b')).toBe('Invalid email address')
    expect(rules.proxmoxToken('root@pam!depl0y')).toBe(true)
    expect(rules.proxmoxToken('root!depl0y')).toMatch(/user@realm!tokenname/)
    expect(rules.url('pve.example.com:8006')).toBe(true)
    expect(rules.url('')).toBe('Required')
  })

  it('checks disk sizes and resize deltas', () => {
    expect(rules.diskSize('32')).toBe(true)
    expect(rules.diskSize('512M')).toBe(true)
    expect(rules.diskSize('0')).toBe('Disk size must be greater than 0')
    expect(rules.diskSize('32GB')).toMatch(/Invalid disk size/)
    expect(rules.diskResize('+10G')).toBe(true)
    expect(rules.diskResize('-10G')).toMatch(/Use format/)
  })

  it('factories and composite helpers return the first error', () => {
    expect(rules.maxLength(3)('abcd')).toBe('Maximum 3 characters')
    expect(rules.minLength(3)('ab')).toBe('Minimum 3 characters')
    expect(rules.password()('short')).toBe('Password must be at least 8 characters')
    expect(rules.intRange(1, 4)('5')).toBe('Must be at most 4')
    expect(validate('', [rules.required, rules.vmName])).toBe('This field is required')
    expect(validate('ok-name', [rules.required, rules.vmName])).toBe(true)
    expect(validateAll({ name: 'bad name', ip: '10.0.0.1' }, { name: [rules.vmName], ip: [rules.ipAddress] }))
      .toEqual({ name: 'Name cannot contain spaces' })
  })
})

describe('proxmox', () => {
  it('parses disk strings', () => {
    expect(parseProxmoxDisk('local-lvm:vm-100-disk-0,size=32G,format=qcow2,ssd=1,backup=0,discard=on,iothread=1'))
      .toMatchObject({ storage: 'local-lvm', volume: 'vm-100-disk-0', size: '32G', format: 'qcow2', ssd: true,
        backup: false, discard: true, iothread: true })
    expect(parseProxmoxDisk('none,media=cdrom')).toMatchObject({ storage: '', volume: 'none', backup: true })
    expect(parseProxmoxDisk('')).toBeNull()
  })

  it('parses NIC strings', () => {
    expect(parseProxmoxNIC('virtio=AA:BB:CC:DD:EE:FF,bridge=vmbr0,tag=10,firewall=1,rate=100'))
      .toMatchObject({ model: 'virtio', mac: 'AA:BB:CC:DD:EE:FF', bridge: 'vmbr0', vlan: '10', firewall: true, rate: '100' })
    expect(parseProxmoxNIC(null)).toBeNull()
  })

  it('formats bytes, uptime and CPU', () => {
    expect(formatBytes(0)).toBe('0 B')
    expect(formatBytes(1536)).toBe('1.50 KB')
    expect(formatBytes(5 * 1024 ** 4)).toBe('5.00 TB')
    expect(formatBytes(undefined)).toBe('N/A')
    expect(formatUptime(0)).toBe('0m')
    expect(formatUptime(90061)).toBe('1d 1h 1m')
    expect(cpuPercent({ cpu: 0.023 })).toBe(2.3)
    expect(cpuPercent({ cpu: 45.67 })).toBe(45.7)
    expect(cpuPercent(null)).toBe(0)
  })

  it('labels task types, including termproxy paths', () => {
    expect(formatTaskType({ type: 'qmstart' })).toBe('Start VM')
    expect(formatTaskType({ type: '/usr/bin/termproxy 5900 --path /vms/130 --perm VM.Console -- /' })).toBe('Console (VM 130)')
    expect(formatTaskType({ type: '/usr/bin/foo bar' })).toBe('foo')
    expect(formatTaskType({ upid: 'UPID:x' })).toBe('UPID:x')
  })
})

describe('osIcons', () => {
  it('detects distributions and template details', () => {
    expect(detectOs('ubuntu-24.04-standard').name).toBe('Ubuntu')
    expect(detectOs('rockylinux-9').name).toBe('Enterprise Linux')
    expect(detectOs('something').name).toBe('Linux')
    expect(parseTemplateVersion('debian-12-standard_12.7-1_amd64.tar.zst')).toBe('12.7')
    expect(templateDisplayName('local:vztmpl/alpine-3.20-default_20240908_amd64.tar.xz')).toBe('alpine-3.20-default_20240908_amd64')
    expect(formatTemplateSize(3 * 1024 ** 3)).toBe('3.0 GB')
    expect(formatTemplateSize(null)).toBe('—')
  })
})

describe('tagColors', () => {
  it('is deterministic and picks readable text', () => {
    expect(tagColor('prod')).toBe(tagColor('prod'))
    expect(tagColor('prod')).toMatch(/^#[0-9a-f]{6}$/)
    expect(tagTextColor('#ffffff')).toBe('#1a2332')
    expect(tagTextColor('#000000')).toBe('#ffffff')
  })
})

describe('copyToClipboard', () => {
  afterEach(() => {
    delete navigator.clipboard
    delete document.execCommand
  })

  it('uses the async clipboard API when it works', async () => {
    const writeText = vi.fn().mockResolvedValue()
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    await expect(copyToClipboard('abc')).resolves.toBe(true)
    expect(writeText).toHaveBeenCalledWith('abc')
  })

  it('falls back to execCommand and reports its real result', async () => {
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: vi.fn().mockRejectedValue(new Error('denied')) }, configurable: true })
    document.execCommand = vi.fn(() => false)
    await expect(copyToClipboard('abc')).resolves.toBe(false)
    document.execCommand = vi.fn(() => true)
    await expect(copyToClipboard('abc')).resolves.toBe(true)
    expect(document.querySelectorAll('textarea')).toHaveLength(0)
  })
})
