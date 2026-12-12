// Compile EVERY .vue file under src/ with the Vue SFC compiler, including components no
// entry point imports. `npm run build` only compiles what is reachable from main.js, so a
// broken but unused component (e.g. the removed components/NotificationBell.vue, whose
// `:class="{ has-unread: ... }"` was invalid JavaScript) went unnoticed.
import { describe, it, expect } from 'vitest'
import { readFileSync, readdirSync, statSync } from 'node:fs'
import { join, relative } from 'node:path'
import { parse, compileScript, compileTemplate } from 'vue/compiler-sfc'

const SRC = join(__dirname, '..', '..', 'src')

function vueFiles (dir) {
  return readdirSync(dir).flatMap((name) => {
    const p = join(dir, name)
    return statSync(p).isDirectory() ? vueFiles(p) : (name.endsWith('.vue') ? [p] : [])
  })
}

function compileErrors (file) {
  const source = readFileSync(file, 'utf8')
  const { descriptor, errors } = parse(source, { filename: file })
  const out = errors.map((e) => `parse: ${e.message}`)
  if (out.length) return out
  const id = relative(SRC, file)
  let bindings
  if (descriptor.script || descriptor.scriptSetup) {
    try {
      const script = compileScript(descriptor, { id, inlineTemplate: false })
      bindings = script.bindings
    } catch (e) {
      out.push(`script: ${e.message}`)
    }
  }
  if (descriptor.template) {
    const t = compileTemplate({
      source: descriptor.template.content,
      filename: file,
      id,
      scoped: descriptor.styles.some((s) => s.scoped),
      compilerOptions: { bindingMetadata: bindings },
    })
    out.push(...t.errors.map((e) => `template: ${typeof e === 'string' ? e : e.message}`))
  }
  return out
}

const files = vueFiles(SRC)

describe('every Vue component compiles', () => {
  it('finds the components', () => {
    expect(files.length).toBeGreaterThan(100)
  })

  it.each(files.map((f) => [relative(SRC, f), f]))('%s', (_name, file) => {
    expect(compileErrors(file)).toEqual([])
  })
})
