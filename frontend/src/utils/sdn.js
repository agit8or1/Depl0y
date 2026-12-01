// Proxmox returns SDN options with hyphenated names (vrf-vxlan, rt-import,
// dhcp-range, dhcp-dns-server ...); the SDN page and its forms use underscores.
// dhcp-range comes back as a list of "start-address=a,end-address=b" strings,
// which the page shows and edits as "a-b".

const ZONE_KEYS = ['vrf-vxlan', 'rt-import', 'rt-export', 'vlan-protocol', 'advertise-subnets',
  'disable-arp-nd-suppression', 'exitnodes-local-routing', 'exitnodes-primary', 'mac-prefix']

function underscore (obj, keys) {
  const out = { ...obj }
  for (const k of keys) {
    const u = k.replace(/-/g, '_')
    if (out[k] !== undefined && out[u] === undefined) out[u] = out[k]
  }
  return out
}

export function dhcpRangeText (range) {
  if (range === undefined || range === null || range === '') return ''
  const list = Array.isArray(range) ? range : [range]
  return list.map(r => {
    if (typeof r !== 'string') {
      return r && r['start-address'] ? `${r['start-address']}-${r['end-address'] || ''}` : ''
    }
    const parts = Object.fromEntries(r.split(',').map(p => p.split('=').map(s => s.trim())))
    return parts['start-address'] ? `${parts['start-address']}-${parts['end-address'] || ''}` : r
  }).filter(Boolean).join(', ')
}

export function normalizeZone (z) {
  return underscore(z || {}, ZONE_KEYS)
}

export function normalizeSubnet (s) {
  const out = { ...(s || {}) }
  if (out.dhcp_range === undefined && out['dhcp-range'] !== undefined) out.dhcp_range = dhcpRangeText(out['dhcp-range'])
  if (out.dns_nameservers === undefined && out['dhcp-dns-server'] !== undefined) out.dns_nameservers = out['dhcp-dns-server']
  return out
}
