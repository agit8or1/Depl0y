import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'

const require = createRequire(import.meta.url)

test('js-beautify resolves the patched glob override', () => {
  const manifest = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'))
  const lock = JSON.parse(readFileSync(new URL('../package-lock.json', import.meta.url), 'utf8'))
  const expected = manifest.overrides['glob@^13.0.6']
  const locked = lock.packages['node_modules/js-beautify/node_modules/glob'] ?? lock.packages['node_modules/glob']
  assert.match(expected, /^\d+\.\d+\.\d+$/)
  const [major, minor, patch] = expected.split('.').map(Number)
  assert.ok(major > 15 || (major === 15 && (minor > 0 || patch >= 20)), 'glob must not regress below 15.0.20')
  assert.equal(locked.version, expected)
  const fromBeautify = createRequire(require.resolve('js-beautify'))
  assert.equal(fromBeautify('glob/package.json').version, expected)
  assert.equal(require('js-beautify').js('const x={a:1};'), 'const x = {\n    a: 1\n};')
})
