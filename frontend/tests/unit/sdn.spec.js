// SDN list responses use Proxmox's hyphenated option names; the page reads underscores.
import { describe, it, expect } from 'vitest'
import { dhcpRangeText, normalizeSubnet, normalizeZone } from '@/utils/sdn'

describe('SDN response normalisation', () => {
  it('exposes hyphenated zone options under the names the page reads', () => {
    const z = normalizeZone({ zone: 'evpn1', type: 'evpn', 'vrf-vxlan': 10000, 'rt-import': '65000:1' })
    expect(z.vrf_vxlan).toBe(10000)
    expect(z.rt_import).toBe('65000:1')
    expect(z['vrf-vxlan']).toBe(10000)
  })

  it('shows DHCP ranges as start-end', () => {
    expect(dhcpRangeText(['start-address=10.0.0.100,end-address=10.0.0.200'])).toBe('10.0.0.100-10.0.0.200')
    expect(dhcpRangeText(['start-address=10.0.0.10,end-address=10.0.0.20', 'start-address=10.0.0.30,end-address=10.0.0.40']))
      .toBe('10.0.0.10-10.0.0.20, 10.0.0.30-10.0.0.40')
    expect(dhcpRangeText({ 'start-address': '10.1.0.5', 'end-address': '10.1.0.9' })).toBe('10.1.0.5-10.1.0.9')
    expect(dhcpRangeText(undefined)).toBe('')
  })

  it('fills dhcp_range and dns_nameservers on subnets', () => {
    const s = normalizeSubnet({ subnet: 'zone1-10.0.0.0-24', vnet: 'v1', 'dhcp-range': ['start-address=10.0.0.100,end-address=10.0.0.200'], 'dhcp-dns-server': '10.0.0.1' })
    expect(s.dhcp_range).toBe('10.0.0.100-10.0.0.200')
    expect(s.dns_nameservers).toBe('10.0.0.1')
    expect(normalizeSubnet({ subnet: 'x' }).dhcp_range).toBeUndefined()
  })
})
