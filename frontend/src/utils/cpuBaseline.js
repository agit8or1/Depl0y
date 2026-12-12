// Mirrors app.services.cloudinit.required_x86_level / cpu_type_level_ok in the backend:
// the RHEL 10 family (Rocky Linux 10, CentOS Stream 10, AlmaLinux 10's standard build)
// needs an x86-64-v3 CPU type. The backend enforces it; this only warns early.
const EL_FAMILY = /rocky|alma|centos|rhel|oracle/
const EL10 = /(^|[^\d.])10(?!\d)/
const V2_BUILD = /x86[_-]64[_-]v2/
const BELOW_V3 = new Set([
  'kvm32', 'kvm64', 'qemu32', 'qemu64', '486', 'pentium', 'pentium2', 'pentium3',
  'coreduo', 'core2duo', 'athlon', 'phenom', 'conroe', 'penryn',
  'nehalem', 'nehalem-ibrs', 'westmere', 'westmere-ibrs',
  'sandybridge', 'sandybridge-ibrs', 'ivybridge', 'ivybridge-ibrs',
  'opteron_g1', 'opteron_g2', 'opteron_g3', 'opteron_g4', 'opteron_g5'
])

export function requiredX86Level (image) {
  if (!image) return 0
  const hay = `${image.name || ''} ${image.filename || ''}`.toLowerCase()
  const osType = (image.os_type || '').toLowerCase()
  if (!EL_FAMILY.test(osType) && !EL_FAMILY.test(hay)) return 0
  const versionHay = hay.replace(/x86[_-]64/g, ' ')
  return EL10.test(versionHay) && !V2_BUILD.test(hay) ? 3 : 0
}

export function cpuTypeMeetsLevel (cpuType, level) {
  if (level <= 1) return true
  const model = (cpuType || 'host').split(',')[0].trim().toLowerCase()
  if (model === 'host' || model === 'max') return true
  const m = model.match(/^x86-64-v(\d)(?:-aes)?$/)
  if (m) return Number(m[1]) >= level
  return level >= 3 ? !BELOW_V3.has(model) : true
}

export function cpuBaselineWarning (image, cpuType) {
  const level = requiredX86Level(image)
  if (!level || cpuTypeMeetsLevel(cpuType, level)) return ''
  return `${image.name} needs an x86-64-v${level} CPU. Choose CPU type "host" or "x86-64-v${level}" (or newer); ` +
    `the deploy refuses "${(cpuType || 'host').split(',')[0]}".`
}
