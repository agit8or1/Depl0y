// ESLint 10 flat config. Replaces ESLint 8, which had no config file in this
// repository (so `npm run lint` always failed) and pulled in glob 7 through
// flat-cache -> rimraf 3 (Dependabot alert GHSA-c6wh-w8c3-cv3g).
// Starts from eslint-plugin-vue's "essential" rules: errors only, no style rules.
import pluginVue from 'eslint-plugin-vue'
import globals from 'globals'

export default [
  { ignores: ['dist/**', 'public/**', 'coverage/**'] },
  ...pluginVue.configs['flat/essential'],
  {
    files: ['**/*.{js,mjs,cjs,vue}'],
    languageOptions: {
      ecmaVersion: 'latest',
      sourceType: 'module',
      globals: { ...globals.browser },
    },
    rules: {
      // Project convention, reviewed 2026-12-17: routed views are single words
      // (Dashboard.vue, Tasks.vue) and the layout uses <Header>/<Line>. PascalCase
      // tags in SFC templates always resolve to components, so neither collides
      // with the HTML elements these rules guard against.
      'vue/multi-word-component-names': 'off',
      'vue/no-reserved-component-names': 'off',
      // v-html runs whatever it is given: every use is reviewed and listed below
      'vue/no-v-html': 'error',
    },
  },
  {
    // Reviewed v-html uses. Names, notes and output from Proxmox, guests and users go through
    // escapeHtml()/highlight() (utils/searchSnippet.js), renderMarkdown() (utils/markdown.js) or
    // sanitizeReportHtml(); the rest render constants from the source. Escape first, then add here.
    files: [
      'src/components/GlobalTaskBar.vue', 'src/components/layout/GlobalSearch.vue', 'src/views/About.vue',
      'src/views/AIReportDetail.vue', 'src/views/ApiExplorer.vue', 'src/views/Documentation.vue',
      'src/views/NetworkManagement.vue', 'src/views/StorageBrowser.vue', 'src/views/Support.vue',
      'src/views/Tasks.vue', 'src/views/VMDetail.vue', 'src/views/VMSearch.vue',
    ],
    rules: { 'vue/no-v-html': 'off' },
  },
  {
    files: ['tests/**', '*.config.{js,mjs}'],
    languageOptions: { globals: { ...globals.node } },
  },
]
