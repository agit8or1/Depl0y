// Text chosen by Proxmox, guests or people who are not signed in must stay text.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { flushPromises } from '@vue/test-utils'

const apiMock = vi.hoisted(() => ({ current: null }))
vi.mock('@/services/api', async () => {
  const { createApiProxy } = await import('./helpers/apiProxy.js')
  apiMock.current = createApiProxy()
  return { default: apiMock.current.api, axiosInstance: apiMock.current.api, refreshAccessToken: vi.fn() }
})
vi.mock('vue-toastification', () => ({ useToast: () => ({ success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() }) }))

import { installBrowserStubs, mountView, USERS } from './helpers/viewHarness.js'
import VMSearch from '@/views/VMSearch.vue'
import { renderMarkdown, safeUrl } from '@/utils/markdown'
import { csvCell } from '@/utils/csv'
import { errorText } from '@/utils/apiError'
import { consoleSocketUrl } from '@/services/consoleSocket'

const parse = (html) => new DOMParser().parseFromString(html, 'text/html').body

describe('VM notes', () => {
  it('keeps the supported formatting', () => {
    const body = parse(renderMarkdown('# Title\n\n**bold** and `code`\n\n- one\n- two\n\n[docs](https://example.com/a?b=1&c=2)'))
    expect(body.querySelector('h1').textContent).toBe('Title')
    expect(body.querySelector('strong').textContent).toBe('bold')
    expect(body.querySelectorAll('li')).toHaveLength(2)
    expect(body.querySelector('a').getAttribute('href')).toBe('https://example.com/a?b=1&c=2')
  })

  it.each([
    '[x](https://example.com/" style="position:fixed)',
    "[x](https://example.com/' data-x='1)",
    '<b data-x="1">raw</b>',
    '`<i data-x="1">`',
  ])('adds no elements or attributes: %s', (text) => {
    const allowed = ['href', 'target', 'rel']
    for (const el of parse(renderMarkdown(text)).querySelectorAll('*')) {
      expect(['P', 'A', 'CODE']).toContain(el.tagName)
      for (const attr of el.attributes) expect(allowed).toContain(attr.name)
    }
  })

  it('links only to http, https and mailto', () => {
    for (const url of ['javascript:void(0)', ' JavaScript:void(0)', 'data:text/html,x', 'vbscript:x', '//example.com', '/logout']) {
      expect(safeUrl(url)).toBeNull()
      expect(parse(renderMarkdown(`[x](${url})`)).querySelector('a')).toBeNull()
    }
    expect(safeUrl('mailto:a@example.com')).toBe('mailto:a@example.com')
    expect(safeUrl(undefined)).toBeNull()
  })
})

describe('VM search', () => {
  let view
  beforeEach(() => { installBrowserStubs(); apiMock.current.reset() })
  afterEach(() => { view?.wrapper.unmount(); vi.unstubAllGlobals() })

  it.each(['', 'marker'])('shows a name with markup as text (query "%s")', async (q) => {
    view = await mountView(VMSearch, { location: '/vm-search', user: USERS.admin })
    const vm = view.wrapper.vm
    vm.searchQuery = q
    await flushPromises()
    const body = parse(vm.highlight('<i class="marker">web</i>'))
    expect(body.querySelector('i')).toBeNull()
    expect(body.textContent).toBe('<i class="marker">web</i>')
  })
})

describe('CSV exports', () => {
  it('turns formulas into text and leaves numbers alone', () => {
    for (const v of ['=1+1', '+cmd', '-cmd', '@x', '\tx']) expect(csvCell(v)).toBe(`"'${v}"`)
    expect(csvCell(-5)).toBe('"-5"')
    expect(csvCell('+1.5')).toBe('"+1.5"')
    expect(csvCell('a "b"')).toBe('"a ""b"""')
    expect(csvCell(null)).toBe('""')
  })
})

it('structured validation errors become readable text', () => {
  const error = { response: { data: { detail: [{ loc: ['body', 'name'], msg: 'too long' }, { msg: 'other' }] } } }
  expect(errorText(error, 'x')).toBe('name: too long; other')
  expect(errorText({}, 'Login failed')).toBe('Login failed')
})

it('the VNC ticket, which is the console password, is not in the socket URL', async () => {
  apiMock.current.reset()
  apiMock.current.fixture('pveConsole.wsTicket', { ticket: 'single-use' })
  const url = await consoleSocketUrl('vm', '1', 'pve1', '101', { vnc_ticket: 'PVEVNC:secret', vnc_port: 5900 })
  expect(url).toContain('ws_ticket=single-use')
  expect(url).not.toContain('secret')
  expect(apiMock.current.fn('pveConsole.wsTicket')).toHaveBeenCalledWith(
    expect.objectContaining({ vnc_ticket: 'PVEVNC:secret', vnc_port: 5900, vmid: 101 }))
})
