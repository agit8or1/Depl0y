// Smoke test for every view in src/views (picked up by glob, so new views are
// covered automatically). Each view is mounted with an api where every call
// resolves with empty data, a router and a signed-in admin; it must render
// without throwing and without Vue errors or warnings.
import { describe, it, expect, vi, beforeAll, afterEach } from 'vitest'
import { flushPromises } from '@vue/test-utils'

const apiMock = vi.hoisted(() => ({ current: null }))
vi.mock('@/services/api', async () => {
  const { createApiProxy } = await import('./helpers/apiProxy.js')
  apiMock.current = createApiProxy()
  return { default: apiMock.current.api, axiosInstance: apiMock.current.api, refreshAccessToken: vi.fn(() => Promise.resolve('t')) }
})
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn(), clear: vi.fn(), dismiss: vi.fn() }))
vi.mock('vue-toastification', () => ({ useToast: () => toast, default: { install () {} } }))

import { installBrowserStubs, mountView, USERS } from './helpers/viewHarness.js'
import { templateContextRefs } from './helpers/templateRefs.js'

const views = import.meta.glob('../../src/views/*.vue')
const sources = import.meta.glob('../../src/views/*.vue', { query: '?raw', import: 'default', eager: true })
const viewNames = Object.keys(views).map(p => p.split('/').pop().replace('.vue', '')).sort()

// Endpoints that return an object rather than a list get an empty object of
// the right shape. Every other call resolves with [] (an empty list).
const COMMON_FIXTURES = {
  'auth.getMe': { ...USERS.admin }
}
const FIXTURES = {
  Dashboard: {
    'dashboard.getResources': {
      total_cpu_cores: 0, used_cpu_cores: 0, total_memory_gb: 0, used_memory_gb: 0, total_disk_gb: 0, used_disk_gb: 0
    }
  },
  FederatedDashboard: {
    'proxmox.getFederationSummary': {
      hosts: [], online_hosts: 0, total_nodes: 0, total_vms: 0, total_lxc: 0,
      total_storage_total_gb: 0, total_storage_used_gb: 0, fetched_at: null
    }
  },
  HAZfsWizard: {
    'haZfsWizard.survey': { storage: { exists: false, nodes: [] }, nodes: [], notes: [], suggestions: [], busy: false }
  },
  Settings: {
    'system.health': { status: 'ok', checks: { db: 'ok', smtp: 'not_configured', hosts: 'ok', encryption: 'ok', disk_free_gb: 0 } }
  },
  SystemHealth: {
    'alerts.getSparkline': { labels: [], counts: [] }
  },
  Topology: {
    'topology.getGraph': { nodes: [], edges: [], errors: [], generated_at: null }
  }
}

// Views that are not mounted, each with the reason. Keep this empty unless a
// view cannot run in jsdom at all.
const EXCLUDED = {}

// Warnings that come from the test environment rather than the view.
const BENIGN_WARNINGS = []

beforeAll(() => installBrowserStubs())

let mounted
afterEach(() => {
  mounted?.wrapper.unmount()
  mounted = null
})

async function mountWithEmptyData (name, user) {
  apiMock.current.reset()
  installBrowserStubs()
  for (const [path, data] of Object.entries({ ...COMMON_FIXTURES, 'auth.getMe': { ...user }, ...FIXTURES[name] })) {
    apiMock.current.fixture(path, data)
  }
  const { default: View } = await views[`../../src/views/${name}.vue`]()
  mounted = await mountView(View, { user })
  await flushPromises()

  const errors = mounted.errors.map(e => `${e.info}: ${e.err?.stack || e.err}`)
  const warnings = mounted.warnings.filter(w => !BENIGN_WARNINGS.some(re => re.test(w)))
  expect(errors, 'Vue errors').toEqual([])
  expect(warnings, 'Vue warnings').toEqual([])
  // Rendered real markup, not just a placeholder comment.
  expect(mounted.wrapper.html()).toMatch(/<[a-z]/i)
  return mounted
}

const mountable = viewNames.filter(n => !EXCLUDED[n])

describe('every view mounts with empty data', () => {
  it('finds the views', () => {
    expect(viewNames.length).toBeGreaterThan(70)
    expect(viewNames).toContain('Dashboard')
  })

  it.each(mountable)('%s (admin)', (name) => mountWithEmptyData(name, USERS.admin), 20000)

  // Role-dependent templates (hidden admin controls) must also render cleanly.
  // A template may use a name the component never exposes (e.g. a handler
  // left out of setup()'s return); that only shows up when the branch renders.
  // Check every name the compiled template reads from the instance.
  it.each(mountable)('%s exposes everything its template uses', async (name) => {
    const path = `../../src/views/${name}.vue`
    const refs = templateContextRefs(sources[path], path)
    const { wrapper } = await mountWithEmptyData(name, USERS.admin)
    const instance = wrapper.vm.$.proxy // the template's _ctx
    const missing = refs.filter(r => !(r in instance))
    expect(missing, `${name}.vue template names not defined on the component`).toEqual([])
  }, 20000)

  it.each(mountable)('%s (viewer)', (name) => mountWithEmptyData(name, USERS.viewer), 20000)
})
