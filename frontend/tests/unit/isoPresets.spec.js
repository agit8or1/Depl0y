import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { ISO_PRESETS } from '@/config/isoPresets'

describe('ISO presets', () => {
  it('are well-formed and unique', () => {
    expect(ISO_PRESETS.length).toBeGreaterThan(15)
    for (const p of ISO_PRESETS) {
      expect(p.download_url).toMatch(/^https:\/\/[^/]+\/.+\.iso(\.bz2|\.gz)?$/)
      expect(p.filename).toMatch(/\.iso$/)
      // the stored name is the URL's file name minus any compression suffix
      expect(p.download_url.split('/').pop().replace(/\.(bz2|gz)$/, '')).toBe(p.filename)
    }
    expect(new Set(ISO_PRESETS.map(p => p.name)).size).toBe(ISO_PRESETS.length)
    expect(new Set(ISO_PRESETS.map(p => p.filename)).size).toBe(ISO_PRESETS.length)
  })

  it('carry no end-of-life releases', () => {
    const urls = ISO_PRESETS.map(p => p.download_url).join(' ')
    for (const eol of ['20.04', 'leap/15.6', '/14.2/', '/41/', '_8.3', 'OPNsense-24', 'TrueNAS-13', 'pfSense', 'untangle', 'v3.21']) {
      expect(urls).not.toContain(eol)
    }
  })

  it('is the one list both views use', () => {
    for (const view of ['src/views/Images.vue', 'src/views/ISOImages.vue']) {
      const src = readFileSync(view, 'utf8')
      expect(src).toContain("import { ISO_PRESETS } from '@/config/isoPresets'")
      expect(src).toContain('const predefinedISOs = ref(ISO_PRESETS.map(')
    }
  })
})
