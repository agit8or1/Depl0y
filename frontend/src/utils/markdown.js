// VM notes come from Proxmox: anyone who can edit a VM there or here controls them.
// The text is escaped first, links are limited to safe schemes, and the result is
// sanitized once more before it reaches v-html.
import DOMPurify from 'dompurify'
import { escapeHtml } from './searchSnippet'

const SAFE_LINK = /^(?:https?:\/\/|mailto:)/i

export function safeUrl (url) {
  return SAFE_LINK.test(String(url ?? '').trim()) ? String(url).trim() : null
}

// `purifier` lets tests pass a DOMPurify instance bound to a jsdom window.
export function renderMarkdown (text, purifier = DOMPurify) {
  if (!text) return ''
  const html = escapeHtml(text)
    // Headings
    .replace(/^### (.+)$/gm, '<h3>$1</h3>')
    .replace(/^## (.+)$/gm, '<h2>$1</h2>')
    .replace(/^# (.+)$/gm, '<h1>$1</h1>')
    // Bold / italic
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/\*(.+?)\*/g, '<em>$1</em>')
    // Inline code
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    // Links: anything but http(s) and mailto stays text
    .replace(/\[([^\]]+)\]\(([^)]+)\)/g, (all, label, url) =>
      safeUrl(url) ? `<a href="${url.trim()}" target="_blank" rel="noopener noreferrer">${label}</a>` : all)
    // Unordered and ordered list items
    .replace(/^[-*] (.+)$/gm, '<li>$1</li>')
    .replace(/^\d+\. (.+)$/gm, '<li>$1</li>')
    // Horizontal rule
    .replace(/^---$/gm, '<hr/>')
    // Wrap consecutive <li> runs in <ul>
    .replace(/(<li>.*<\/li>(\n|$))+/g, (m) => `<ul>${m}</ul>`)
    // Double newlines → paragraph breaks, single newlines → <br>
    .replace(/\n\n/g, '</p><p>')
    .replace(/\n/g, '<br>')
  return purifier.sanitize(`<p>${html}</p>`, {
    ALLOWED_TAGS: ['p', 'h1', 'h2', 'h3', 'strong', 'em', 'code', 'a', 'ul', 'li', 'hr', 'br'],
    ALLOWED_ATTR: ['href', 'target', 'rel'],
  })
}
