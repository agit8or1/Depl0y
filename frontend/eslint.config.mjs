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
    },
  },
  {
    files: ['tests/**', '*.config.{js,mjs}'],
    languageOptions: { globals: { ...globals.node } },
  },
]
