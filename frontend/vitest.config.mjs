// Unit and component tests (`npm test` runs these after the node:test files).
// Same Vue plugin and "@" alias as vite.config.js.
import { defineConfig } from 'vitest/config'
import vue from '@vitejs/plugin-vue'
import { fileURLToPath, URL } from 'node:url'

export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url))
    }
  },
  test: {
    environment: 'jsdom',
    include: ['tests/unit/**/*.spec.js'],
    restoreMocks: true,
    unstubGlobals: true,
    // `npm run test:coverage` (weekly audit). Every source file counts, tested or not,
    // so the figure cannot be raised by leaving untested files out.
    coverage: {
      provider: 'v8',
      include: ['src/**/*.{js,vue}'],
      all: true,
      reporter: ['text-summary', 'json-summary', 'cobertura'],
      reportsDirectory: 'coverage'
    }
  }
})
