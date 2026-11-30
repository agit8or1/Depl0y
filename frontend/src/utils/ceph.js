// Ceph helpers for CephManager.vue. The safety rules mirror
// backend/app/services/ceph.py so the UI can explain a refusal before the
// request is sent; the backend re-checks every one of them.

export const CEPH_RELEASES = ['squid', 'reef']
export const CEPH_REPOSITORIES = ['no-subscription', 'enterprise', 'test']

export function installCommand (version = 'squid', repository = 'no-subscription') {
  if (!CEPH_RELEASES.includes(version)) throw new Error(`unknown Ceph release ${version}`)
  if (!CEPH_REPOSITORIES.includes(repository)) throw new Error(`unknown repository ${repository}`)
  return `pveceph install --repository ${repository} --version ${version}`
}

const truthy = (v) => v === 1 || v === true || v === '1' || v === 'true'

// Every OSD in a GET ceph/osd answer ({ root: { children: [host…] } }), with
// `osd` (numeric id), `host`, `up` and `in` filled in. Also accepts a flat list.
export function flattenOsdTree (data) {
  const out = []
  const walk = (n, host) => {
    if (!n || typeof n !== 'object') return
    if (n.type === 'host') host = n.name || host
    if (n.type === 'osd' || (n.osd !== undefined && n.type === undefined)) {
      let id = n.id ?? n.osd
      if (id === undefined && typeof n.name === 'string' && n.name.startsWith('osd.')) id = Number(n.name.slice(4))
      out.push({
        ...n,
        osd: Number(id),
        host: n.host || host,
        up: n.status ? n.status === 'up' : truthy(n.up),
        in: truthy(n.in),
      })
    }
    for (const c of n.children || []) walk(c, host)
  }
  if (Array.isArray(data)) data.forEach(n => walk(n))
  else if (data && Array.isArray(data.nodes)) data.nodes.forEach(n => walk(n))
  else if (data) walk(data.root || data)
  return out
}

export function osdDestroyProblem (osd, node) {
  if (!osd) return 'This OSD is not in the OSD tree.'
  const id = `osd.${osd.osd}`
  if (osd.host && osd.host !== node) {
    return `${id} lives on node ${osd.host}, not ${node}. Destroying an OSD wipes its local disk, so select ${osd.host} first.`
  }
  if (osd.in) {
    return `${id} is still IN. Mark it OUT first and wait until Ceph has moved its data elsewhere (all placement groups active+clean), then stop it and destroy it.`
  }
  if (osd.up) {
    return `${id} is still UP (its daemon is running). Stop the OSD once its data has been migrated off, then destroy it.`
  }
  return null
}

export function monRemovalProblem (mons, name, node) {
  const list = (mons || []).filter(m => m && typeof m === 'object')
  const target = list.find(m => m.name === name)
  if (!target) return `Monitor ${name} does not exist.`
  if (list.length <= 1) {
    return 'This is the last Ceph monitor. Without a monitor the cluster has no map and every pool becomes unreachable; add another monitor first.'
  }
  if (target.host && target.host !== node) return `Monitor ${name} runs on node ${target.host}, not ${node}: select that node to remove it.`
  const remaining = list.length - 1
  const needed = Math.floor(remaining / 2) + 1
  const inQuorum = list.filter(m => m !== target && truthy(m.quorum)).length
  if (inQuorum < needed) {
    return `Removing monitor ${name} would break quorum: ${inQuorum} of the remaining ${remaining} monitors are in quorum and ${needed} are required. Bring the other monitors back into quorum first.`
  }
  return null
}

export function mgrRemovalProblem (mgrs, name, node) {
  const list = (mgrs || []).filter(m => m && typeof m === 'object')
  const target = list.find(m => m.name === name)
  if (!target) return `Manager ${name} does not exist.`
  if (target.host && target.host !== node) return `Manager ${name} runs on node ${target.host}, not ${node}: select that node to remove it.`
  if (list.length <= 1) {
    return 'This is the last Ceph manager. Without one, cluster status, usage statistics and the PG autoscaler stop working; add another manager first.'
  }
  return null
}

export function mdsRemovalProblem (mdss, filesystems, name, node) {
  const list = (mdss || []).filter(m => m && typeof m === 'object')
  const target = list.find(m => m.name === name)
  if (!target) return `Metadata server ${name} does not exist.`
  if (target.host && target.host !== node) return `Metadata server ${name} runs on node ${target.host}, not ${node}: select that node to remove it.`
  if ((filesystems || []).length && list.length <= 1) {
    const names = filesystems.map(f => f.name).join(', ')
    return `This is the last metadata server and CephFS (${names}) still exists: removing it would make the filesystem unavailable. Add another MDS first, or destroy the filesystem.`
  }
  return null
}

export const NAME_RE = /^[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$/

export function validCidr (value) {
  const m = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\/(\d{1,2})$/.exec(String(value || '').trim())
  if (m) return m.slice(1, 5).every(o => Number(o) <= 255) && Number(m[5]) <= 32
  const v6 = /^([0-9a-fA-F:]+)\/(\d{1,3})$/.exec(String(value || '').trim())
  return !!v6 && v6[1].includes(':') && Number(v6[2]) <= 128
}
