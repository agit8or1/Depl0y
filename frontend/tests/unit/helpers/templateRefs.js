// Names a view's template reads from the component instance (`_ctx.<name>`
// in the compiled render function). For a <script setup> view the template
// is compiled inline, so only names that are not declared in the script end
// up on `_ctx`.
import { parse, compileTemplate, compileScript } from 'vue/compiler-sfc'

export function templateContextRefs (source, filename) {
  const { descriptor } = parse(source, { filename })
  if (!descriptor.template) return []
  const id = 'x' + filename.length
  let code
  if (descriptor.scriptSetup) {
    code = compileScript(descriptor, { id, inlineTemplate: true }).content
  } else {
    code = compileTemplate({ source: descriptor.template.content, filename, id }).code
  }
  return [...new Set([...code.matchAll(/_ctx\.([A-Za-z_$][\w$]*)/g)].map(m => m[1]))].sort()
}
