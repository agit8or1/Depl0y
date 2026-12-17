// About.vue: the Security & Code Quality section describes practices and links to
// the live evidence on GitHub. It must never show a pass/fail state, score or scan
// result of its own (those would be static claims, not results).
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

const apiMock = vi.hoisted(() => ({ current: null }))
vi.mock('@/services/api', async () => {
  const { createApiProxy } = await import('./helpers/apiProxy.js')
  apiMock.current = createApiProxy()
  return { default: apiMock.current.api, axiosInstance: apiMock.current.api, refreshAccessToken: vi.fn() }
})

import { installBrowserStubs, mountView } from './helpers/viewHarness.js'
import About from '@/views/About.vue'

let view
beforeEach(() => {
  installBrowserStubs()
  apiMock.current.reset()
  apiMock.current.fixture('system.health', { status: 'healthy' })
  apiMock.current.fixture('system.getInfo', { version: '2.2.132' })
})
afterEach(() => { view?.wrapper.unmount(); view = null })

const section = async () => {
  view = await mountView(About)
  const s = view.wrapper.find('section[aria-labelledby="security-quality-title"]')
  expect(s.exists()).toBe(true)
  return s
}

describe('About: Security & Code Quality', () => {
  it('lists the eight practices', async () => {
    const s = await section()
    expect(s.find('#security-quality-title').text()).toBe('Security & Code Quality')
    const titles = s.findAll('.security-item-title').map(t => t.text())
    expect(titles).toEqual([
      'Automated Security Analysis', 'CVE & Dependency Monitoring', 'Code Quality Reviews',
      'Credential Protection', 'Regression Testing', 'Performance Reviews',
      'Routine Security Audits', 'AI-Assisted Code Review'
    ])
  })

  it('links to the policy, private reporting, the repository and the live checks', async () => {
    const links = (await section()).findAll('a.security-link')
    expect(links.map(a => [a.text(), a.attributes('href')])).toEqual([
      ['Security Policy', 'https://github.com/agit8or1/Depl0y/blob/main/SECURITY.md'],
      ['Report a Vulnerability', 'https://github.com/agit8or1/Depl0y/security/advisories/new'],
      ['GitHub Repository', 'https://github.com/agit8or1/Depl0y'],
      ['View Automated Checks', 'https://github.com/agit8or1/Depl0y/actions']
    ])
    for (const a of links) {
      expect(a.attributes('rel')).toBe('noopener noreferrer')
      expect(a.attributes('target')).toBe('_blank')
    }
  })

  it('makes no static claims of results', async () => {
    const text = (await section()).text().toLowerCase()
    for (const claim of ['passing', 'passed', 'score', '100%', 'vulnerability-free', 'certified', 'soc 2', 'iso 27001', 'penetration']) {
      expect(text).not.toContain(claim)
    }
    expect(text).toContain('no software can be guaranteed free of vulnerabilities')
  })

  it('renders without Vue errors or warnings', async () => {
    await section()
    expect(view.errors).toEqual([])
    expect(view.warnings).toEqual([])
  })
})
