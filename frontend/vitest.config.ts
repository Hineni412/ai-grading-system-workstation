import { fileURLToPath, URL } from 'node:url'

import { configDefaults, defineConfig, mergeConfig } from 'vitest/config'

import viteConfig from './vite.config'

export default mergeConfig(
  viteConfig,
  defineConfig({
    test: {
      environment: 'jsdom',
      // 按组件导入的 TDesign 样式由 Vite 处理，避免 Node 直接加载 CSS。
      server: { deps: { inline: [/tdesign-vue-next/] } },
      maxWorkers: 4,
      exclude: [...configDefaults.exclude, 'e2e/**', 'demo/**', 'test-results/**'],
      root: fileURLToPath(new URL('./', import.meta.url)),
      setupFiles: ['./src/test/setup.ts'],
    },
  }),
)
