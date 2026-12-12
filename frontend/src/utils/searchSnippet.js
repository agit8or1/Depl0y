// Plain text and highlighted search snippets from documentation HTML.
//
// The snippet is rendered with v-html, so it is built from escaped text, never by
// stripping tags with a regular expression (which can leave partial markup behind).

export function htmlToText (html) {
  // DOMParser builds an inert document: scripts do not run, resources do not load.
  const doc = new DOMParser().parseFromString(String(html ?? ''), 'text/html')
  return (doc.body.textContent || '').replace(/\s+/g, ' ').trim()
}

const ESCAPES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }

export function escapeHtml (text) {
  return String(text).replace(/[&<>"']/g, c => ESCAPES[c])
}

// HTML for `text` with every case-insensitive occurrence of `query` wrapped in <mark>.
export function highlight (text, query) {
  const q = String(query || '')
  if (!q) return escapeHtml(text)
  const lower = text.toLowerCase()
  const ql = q.toLowerCase()
  let out = ''
  let i = 0
  let j
  while ((j = lower.indexOf(ql, i)) !== -1) {
    out += escapeHtml(text.slice(i, j)) + '<mark>' + escapeHtml(text.slice(j, j + q.length)) + '</mark>'
    i = j + q.length
  }
  return out + escapeHtml(text.slice(i))
}
