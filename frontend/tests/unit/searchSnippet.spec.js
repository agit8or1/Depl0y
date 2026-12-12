import { describe, it, expect } from 'vitest'
import { htmlToText, escapeHtml, highlight } from '@/utils/searchSnippet'
import { uniqueId } from '@/utils/uniqueId'

// Elements a snippet would create when rendered with v-html.
const elementsIn = (html) => {
  const doc = new DOMParser().parseFromString(`<div id="r">${html}</div>`, 'text/html')
  return [...doc.getElementById('r').querySelectorAll('*')].map(e => e.tagName)
}

describe('search snippets', () => {
  // Nested and entity-encoded markup, as documentation code samples contain.
  const tricky = '<p>Run <<script>script>alert(1)<</script>/script> now &amp; then &lt;img src=x onerror=alert(1)&gt;</p>'

  it('htmlToText returns decoded plain text', () => {
    expect(htmlToText('<h2>Install <code>&lt;b&gt;</code> &amp; run</h2>')).toBe('Install <b> & run')
  })

  it('highlight output only ever contains <mark> elements', () => {
    for (const q of ['script', 'alert', '<', '&', 'then', 'x', 'img', 'onerror']) {
      const html = highlight(htmlToText(tricky), q)
      expect(elementsIn(html).every(t => t === 'MARK')).toBe(true)
    }
  })

  it('highlight marks every case-insensitive match and escapes the rest', () => {
    expect(highlight('A <b> a', 'a')).toBe('<mark>A</mark> &lt;b&gt; <mark>a</mark>')
    expect(highlight('x & y', '')).toBe('x &amp; y')
    expect(escapeHtml(`<'">&`)).toBe('&lt;&#39;&quot;&gt;&amp;')
  })
})

describe('uniqueId', () => {
  it('never repeats', () => {
    const ids = new Set(Array.from({ length: 1000 }, () => uniqueId('chart')))
    expect(ids.size).toBe(1000)
  })
})
