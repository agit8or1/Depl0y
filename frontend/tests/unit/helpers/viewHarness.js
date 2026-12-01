// Shared harness for mounting views: browser APIs jsdom lacks, a memory
// router that knows every real route name (so <router-link :to="{ name }">
// and router.push resolve), a Pinia with a signed-in user, and capture of
// Vue errors and warnings.
import { vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createRouter, createMemoryHistory } from 'vue-router'
import { createPinia, setActivePinia } from 'pinia'
import { defineComponent, h } from 'vue'
import appRouter from '@/router'
import { useAuthStore } from '@/store/auth'
import { loadMessages } from '@/i18n/index.js'
import en from '@/i18n/en.js'

loadMessages('en', en)

class FakeWebSocket {
  static CONNECTING = 0; static OPEN = 1; static CLOSING = 2; static CLOSED = 3
  constructor (url) { this.url = url; this.readyState = 0; this.binaryType = 'blob' }
  send () {}
  close () { this.readyState = 3 }
  addEventListener () {}
  removeEventListener () {}
}

class FakeEventSource {
  constructor (url) { this.url = url; this.readyState = 0 }
  close () { this.readyState = 2 }
  addEventListener () {}
  removeEventListener () {}
}

class FakeObserver {
  observe () {}
  unobserve () {}
  disconnect () {}
  takeRecords () { return [] }
}

class FakeXterm {
  constructor (options = {}) { this.options = { ...options }; this.cols = 80; this.rows = 24 }
  open () {}
  write () {}
  onData () { return { dispose () {} } }
  onResize () { return { dispose () {} } }
  loadAddon () {}
  focus () {}
  getSelection () { return '' }
  dispose () {}
}

// The terminal views load xterm.js from a CDN with <script> tags, which jsdom
// never executes. Pretend the scripts are already on the page and provide
// inert globals so the views' init code runs.
const CDN_SCRIPTS = [
  'https://cdn.jsdelivr.net/npm/xterm@5.3.0/lib/xterm.js',
  'https://cdn.jsdelivr.net/npm/xterm-addon-fit@0.8.0/lib/xterm-addon-fit.js'
]
const CDN_STYLES = ['https://cdn.jsdelivr.net/npm/xterm@5.3.0/css/xterm.css']

function installCdnStubs () {
  window.Terminal = FakeXterm
  window.FitAddon = { FitAddon: class { fit () {} dispose () {} } }
  for (const src of CDN_SCRIPTS) {
    if (!document.querySelector(`script[src="${src}"]`)) {
      const el = document.createElement('script')
      el.setAttribute('src', src)
      el.type = 'text/plain' // never fetched or run
      document.head.appendChild(el)
    }
  }
  for (const href of CDN_STYLES) {
    if (!document.querySelector(`link[href="${href}"]`)) {
      const el = document.createElement('link')
      el.setAttribute('href', href)
      document.head.appendChild(el)
    }
  }
}

/** Install stand-ins for browser APIs jsdom does not implement. */
export function installBrowserStubs () {
  vi.stubGlobal('WebSocket', FakeWebSocket)
  vi.stubGlobal('EventSource', FakeEventSource)
  vi.stubGlobal('ResizeObserver', FakeObserver)
  vi.stubGlobal('IntersectionObserver', FakeObserver)
  vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(new Response('{}', {
    status: 200, headers: { 'Content-Type': 'application/json' }
  }))))
  vi.stubGlobal('matchMedia', (query) => ({
    matches: false, media: query, onchange: null,
    addListener () {}, removeListener () {}, addEventListener () {}, removeEventListener () {}, dispatchEvent () { return false }
  }))
  window.scrollTo = () => {}
  Element.prototype.scrollIntoView = () => {}
  Element.prototype.scrollTo = () => {}
  // jsdom has no canvas; chart libraries get no context and draw nothing.
  HTMLCanvasElement.prototype.getContext = () => null
  installCdnStubs()
  if (!('Notification' in window)) {
    vi.stubGlobal('Notification', Object.assign(function () {}, { permission: 'denied', requestPermission: () => Promise.resolve('denied') }))
  }
}

const RouteStub = defineComponent({ name: 'RouteStub', render: () => h('div') })

/** The route views are mounted at: every param/query a view reads is set. */
export const TEST_ROUTE = {
  path: '/__view/:hostId/:node/:type/:vmid/:id',
  location: '/__view/1/pve1/qemu/100/1?hostId=1&node=pve1&vmid=100&type=qemu'
}

/**
 * A memory router with all application routes (components stubbed) plus the
 * test route, already navigated to `location`.
 */
export async function createTestRouter (location = TEST_ROUTE.location) {
  const routes = appRouter.options.routes.map(r => ({ ...r, component: RouteStub, children: undefined }))
  routes.unshift({ path: TEST_ROUTE.path, name: '__view', component: RouteStub })
  const router = createRouter({ history: createMemoryHistory(), routes })
  await router.push(location)
  await router.isReady()
  return router
}

export const USERS = {
  admin: { id: 1, username: 'admin', email: 'admin@example.test', role: 'admin', is_active: true, totp_enabled: true },
  operator: { id: 2, username: 'oper', email: 'oper@example.test', role: 'operator', is_active: true, totp_enabled: true },
  viewer: { id: 3, username: 'viewer', email: 'viewer@example.test', role: 'viewer', is_active: true, totp_enabled: true }
}

/** Fresh Pinia with the given user signed in. */
export function createSignedInPinia (user = USERS.admin) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const auth = useAuthStore()
  auth.user = { ...user }
  auth.isAuthenticated = true
  auth.initialized = true
  return pinia
}

/**
 * Mount a view with router, pinia and error/warning capture.
 * Returns { wrapper, router, errors, warnings }.
 */
export async function mountView (component, { user = USERS.admin, location, props, stubs = {}, attachTo } = {}) {
  const errors = []
  const warnings = []
  const pinia = createSignedInPinia(user)
  const router = await createTestRouter(location)
  const wrapper = mount(component, {
    props,
    attachTo,
    global: {
      plugins: [pinia, router],
      stubs: { teleport: true, ...stubs },
      config: {
        errorHandler: (err, _vm, info) => { errors.push({ err, info }) },
        warnHandler: (msg, _vm, trace) => { warnings.push(`${msg}\n${trace}`) }
      }
    }
  })
  await flushPromises()
  await flushPromises()
  return { wrapper, router, errors, warnings, pinia }
}
